"""Full backfill with a size cap.

Seeds every stage for the whole universe, runs workers per source, and stops them when the
lake (SeaweedFS data dir on the lake host) reaches --cap-gb or this box drops below --min-free-gb.
While workers run it also starts scripts/maintain_lake.py in the background: a full pass every
--maintain-minutes and a small-files-only pass every --compact-small-minutes in between
(output in data/logs/maintain.log). After each full pass it runs scripts/derive.py (one at a time,
output in data/logs/derive.log) so newly landed splits and dividends reach prices_adjusted within the hour.

    .venv/bin/python scripts/backfill.py                 # seed + run until done or capped
    .venv/bin/python scripts/backfill.py --no-seed       # just (re)start workers + guard
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]  # repo root
def data_dir():
    """DATA_DIR (absolute, or relative to the repo root that backfill runs from), else ROOT/data. Read per call so
    tests that repoint ROOT keep working."""
    d = Path(os.getenv('DATA_DIR') or 'data')
    return d if d.is_absolute() else ROOT / d
PY = str(ROOT / '.venv/bin/python')
LAKE_HOST, LAKE_DIR = 'ci-runners', '/srv/seaweedfs'
BIG = '100000'  # --limit for --from-lake: the whole universe

SEEDS = [
    ['identities'], ['sec_tickers'],
    ['treasury', '--start', '1990-01-01'],
    ['index_prices'],  # 8 Yahoo index series, 2000-01-01 onward (collectors.INDEX_START), one job
    ['ff_factors'],  # Ken French daily factors, whole history in one job (2 requests)
    ['actions', '--start', '2015-01-01'],
    # 100 symbols per Alpaca request, whole 2016+ history in one window
    ['prices', '--from-lake', '--limit', BIG, '--start', '2016-01-01', '--days', '4000', '--batch', '100'],
    # SEC nightly/quarterly bulk files instead of one request per company or filing
    ['sec_bulk_financials'], ['sec_bulk_filings'], ['insider_bulk'], ['sec_entities'],
    # Yahoo has no batch endpoint; batching still cuts lake commits 50x
    ['profiles', '--from-lake', '--limit', BIG, '--batch', '50'],
    ['earnings', '--from-lake', '--limit', BIG, '--batch', '50'],
    ['dividends', '--from-lake', '--limit', BIG, '--batch', '50'],
    ['analysts', '--from-lake', '--limit', BIG, '--batch', '50'],
    ['calendar'], ['option_contracts'],
    ['news', '--start', '2015-01-01'],
    # priced symbols missing from Alpaca's asset lists: one /v2/assets/{symbol} request each (names for CIK linking)
    ['asset_lookup', '--from-lake', '--limit', BIG, '--batch', '50'],
]
STAGES = ['identities', 'sec_tickers', 'treasury', 'index_prices', 'ff_factors', 'actions', 'prices', 'sec_bulk_financials', 'sec_bulk_filings',
          'insider_bulk', 'profiles', 'earnings', 'dividends', 'option_bars', 'analysts', 'calendar',
          'option_contracts', 'news', 'sec_entities', 'asset_lookup']
# 6 workers. Alpaca shares 200 req/min across its workers; bulk SEC is download-once then CPU,
# so two SEC workers stay far under SEC's request limit.
# SEC workers fall back to yfinance work when there is no SEC work (bulk SEC finishes fast). The yfinance pool also
# runs the one-job sources (french: ff_factors).
POOLS = {'alpaca': 'alpaca', 'sec': 'sec,treasury,yfinance', 'yfinance': 'treasury,yfinance,french'}
WORKERS = {
    'alpaca-1': 'alpaca', 'alpaca-2': 'alpaca', 'alpaca-3': 'alpaca',
    'sec-1': 'sec', 'sec-2': 'sec', 'yfinance': 'treasury,yfinance,french',
}


def log(*a: Any):
    print(time.strftime('%F %T'), *a, flush=True)


def seed(args: list[str]):
    out = subprocess.run([PY, 'pipeline.py', 'seed', *args], cwd=ROOT, capture_output=True, text=True)
    log('seed', args[0], (out.stdout or out.stderr).strip().splitlines()[-1:] or '')


def lake_bytes():
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes', LAKE_HOST, f'sudo du -sb {LAKE_DIR}'],
                         capture_output=True, text=True, timeout=300)
    return int(out.stdout.split()[0]) if out.returncode == 0 and out.stdout else None


def pending(stages: list[str]):
    db = sqlite3.connect(f'file:{data_dir()}/jobs.sqlite?mode=ro', uri=True, timeout=10)
    try:
        q = ','.join('?' * len(stages))
        return db.execute(f"SELECT count(*) FROM jobs WHERE stage IN ({q}) AND status IN ('pending','running')",
                          stages).fetchone()[0]
    finally:
        db.close()


def prune_bulk_cache():
    """Drop superseded SEC nightly zips (~1.4 GB each) that no queued job still needs."""
    from stock_lake.ingest.bulk import BULK_KIND, prune_cache
    db = sqlite3.connect(f'file:{data_dir()}/jobs.sqlite?mode=ro', uri=True, timeout=10)
    try:
        referenced = {(BULK_KIND[stage], key.split(':')[1]) for stage, key in db.execute(
            f"SELECT stage, job_key FROM jobs WHERE stage IN ({','.join(repr(s) for s in BULK_KIND)}) "
            "AND status IN ('pending','running','retry')")}
    finally:
        db.close()
    removed = prune_cache(referenced)
    if removed:
        log('pruned cache:', ', '.join(removed))


class Maintenance:
    """Starts maintain_lake.py in the background on a schedule; never two at once."""

    def __init__(self, full_minutes: float, small_minutes: float, small_mb: float, memory_gb: float,
                 derive_memory_gb: float = 8):
        self.full_s, self.small_s, self.small_mb = full_minutes * 60, small_minutes * 60, small_mb
        self.env = dict(os.environ, DUCKDB_MEMORY_LIMIT=f'{memory_gb:g}GB')
        self.derive_env = dict(os.environ, DUCKDB_MEMORY_LIMIT=f'{derive_memory_gb:g}GB')  # joins over all prices
        self.proc = None
        self.proc_full = False
        self.derive = None  # scripts/derive.py after each full pass, so new splits adjust prices within the hour
        self.last_full = self.last_small = time.time()  # workers just started: nothing to compact yet

    def start_derive(self):
        """Start derive.py unless one is still running (never two at once). Output in data/logs/derive.log."""
        if self.derive and self.derive.poll() is None:
            log('derive still running (pid', self.derive.pid, ') - skipping this one')
            return
        if self.derive and self.derive.returncode:
            log('previous derive exited', self.derive.returncode, '(see data/logs/derive.log)')
        f = open(data_dir() / 'logs' / 'derive.log', 'a')
        self.derive = subprocess.Popen([PY, 'scripts/derive.py'], cwd=ROOT, env=self.derive_env,
                                       stdout=f, stderr=subprocess.STDOUT)
        log('started derive pid', self.derive.pid)

    def tick(self):
        if self.proc and self.proc.poll() is None:
            return
        if self.proc:
            if self.proc.returncode:
                log('maintenance exited', self.proc.returncode, '(see data/logs/maintain.log)')
            if self.proc_full:
                self.start_derive()
            self.proc = None
        now = time.time()
        if self.full_s and now - self.last_full >= self.full_s:
            args, self.last_full, self.last_small = [], now, now
        elif self.small_s and now - self.last_small >= self.small_s:
            args, self.last_small = ['--small-only', f'{self.small_mb:g}'], now
        else:
            return
        f = open(data_dir() / 'logs' / 'maintain.log', 'a')
        self.proc = subprocess.Popen([PY, 'scripts/maintain_lake.py', *args], cwd=ROOT, env=self.env,
                                     stdout=f, stderr=subprocess.STDOUT)
        self.proc_full = not args
        log('started maintenance', 'full' if not args else f'small-only <{self.small_mb:g}MB', 'pid', self.proc.pid)

    def final(self):
        """After workers stop: let a running pass finish, then start one last full pass (left running)."""
        if not self.full_s:
            return
        if self.proc and self.proc.poll() is None:
            log('waiting for running maintenance before the final pass')
            self.proc.wait()
        self.proc, self.last_full = None, 0
        self.tick()


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--cap-gb', type=float, default=150)
    p.add_argument('--min-free-gb', type=float, default=10)
    p.add_argument('--check-seconds', type=int, default=300)
    p.add_argument('--no-seed', action='store_true')
    p.add_argument('--workers', default='alpaca=3,sec=2,yfinance=1',
                   help='source=count,... (alpaca shares 200 req/min; sec bulk is CPU-bound)')
    p.add_argument('--duckdb-memory-gb', type=float, default=16,
                   help='total DuckDB memory across all workers, split evenly')
    p.add_argument('--maintain-minutes', type=float, default=60,
                   help='full maintain_lake.py pass every N minutes (0 = never)')
    p.add_argument('--compact-small-minutes', type=float, default=15,
                   help='small-files-only compaction every N minutes between full passes (0 = never)')
    p.add_argument('--compact-small-mb', type=float, default=8, help='"small" file threshold for those passes')
    p.add_argument('--maintain-memory-gb', type=float, default=8, help='DuckDB memory for maintenance runs')
    p.add_argument('--derive-memory-gb', type=float, default=8, help='DuckDB memory for derive.py runs')
    a = p.parse_args()
    maintenance = Maintenance(a.maintain_minutes, a.compact_small_minutes, a.compact_small_mb,
                              a.maintain_memory_gb, a.derive_memory_gb)
    WORKERS.clear()
    for part in a.workers.split(','):
        src, n = part.split('=')
        for i in range(1, int(n) + 1):
            WORKERS[f'{src}-{i}'] = POOLS[src]
    per_worker_mb = int(a.duckdb_memory_gb * 1024 / max(1, len(WORKERS)))
    env = dict(os.environ, DUCKDB_MEMORY_LIMIT=f'{per_worker_mb}MB')
    log(f'DuckDB memory: {a.duckdb_memory_gb:g}GB total = {per_worker_mb}MB x {len(WORKERS)} workers')
    cap = a.cap_gb * 1e9

    if not a.no_seed:
        for s in SEEDS[:2]:  # universe first: later seeds read it --from-lake
            seed(s)
        subprocess.run([PY, 'pipeline.py', 'worker', '--stages', 'identities,sec_tickers', '--max-jobs', '0'], cwd=ROOT)
        for s in SEEDS[2:]:
            seed(s)

    procs = {}
    logs = data_dir() / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    for name, stages in WORKERS.items():
        f = open(logs / f'worker-{name}.log', 'a')
        procs[name] = subprocess.Popen([PY, 'pipeline.py', 'worker', '--stages', stages, '--loop', '--max-jobs', '0'],
                                       cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, env=env)
        log('started worker', name, 'pid', procs[name].pid, stages)

    def stop(reason: str):
        log('STOPPING:', reason)
        for pr in procs.values():
            pr.send_signal(signal.SIGTERM)
        for pr in procs.values():
            try:
                pr.wait(60)
            except subprocess.TimeoutExpired:
                pr.kill()
        maintenance.final()
        sys.exit(0)

    signal.signal(signal.SIGTERM, lambda *_: stop('signal'))
    while True:
        size, free = lake_bytes(), shutil.disk_usage(ROOT).free
        raw = sum(f.stat().st_size for f in (data_dir() / 'raw').rglob('*') if f.is_file())
        left = pending(STAGES)
        prune_bulk_cache()
        for d in ([] if os.getenv('DUCKDB_TEMP_DIR') else (data_dir() / 'duckdb_tmp').glob('*')):  # containers use own scratch
            if d.name.isdigit() and not Path(f'/proc/{d.name}').exists():
                shutil.rmtree(d, ignore_errors=True)
        log(f'lake={size and size / 1e9:.2f}GB raw={raw / 1e9:.2f}GB free_here={free / 1e9:.1f}GB jobs_left={left}')
        if size is not None and size >= cap:
            stop(f'lake reached {size / 1e9:.1f}GB cap')
        if free < a.min_free_gb * 1e9:
            stop(f'only {free / 1e9:.1f}GB free on this box')
        if left == 0:
            stop('everything seeded is done')
        for name, pr in procs.items():
            if pr.poll() is not None:
                log('worker', name, 'exited', pr.returncode, '- restarting')
                f = open(logs / f'worker-{name}.log', 'a')
                procs[name] = subprocess.Popen([PY, 'pipeline.py', 'worker', '--stages', WORKERS[name], '--loop',
                                                '--max-jobs', '0'], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT, env=env)
        maintenance.tick()
        time.sleep(a.check_seconds)


if __name__ == '__main__':
    main()
