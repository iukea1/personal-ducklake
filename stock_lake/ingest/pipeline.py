"""Small, resumable market data pipeline. See README for examples."""
from __future__ import annotations

import argparse
import json
import os
import random
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .collectors import (CBOE_JSON_START, INDEX_START, NEWS_START, OPTION_BARS_1M_START, ROOT, STOCK_BARS_1M_START, RateLimited, handle,
                        parse_occ)
from .coverage import WINDOWED, schedule
from .queue_store import LeaseLost, Queue, utcnow

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

# stage -> what --ids / --from-lake supply (None = no identifiers)
STAGE_IDS = {
    'identities': None, 'sec_tickers': None, 'actions': None, 'treasury': None, 'index_prices': None, 'asset_lookup': 'symbol',
    'cboe_options': None, 'cboe_pc_archive': None,  # Cboe market statistics: daily JSON (windowed), CSV archives (once)
    'sp500': None,  # Wikipedia S&P 500 list + change history, one snapshot job per day
    'ff_factors': None,  # Ken French daily factor returns (two zips, whole history), one snapshot job per day
    'prices': 'symbol', 'profiles': 'symbol', 'dividends': 'symbol', 'earnings': 'symbol', 'analysts': 'symbol',
    'fund_profiles': 'symbol',
    'calendar': None, 'news': None, 'option_contracts': None,
    'option_snapshots': 'symbol', 'option_bars': 'contract',
    # 1-minute bars; full-scope seeding is scripts/seed_minute_bars.py (monthly windows packed by expected rows)
    'option_bars_1m': 'contract', 'stock_bars_1m': 'symbol',
    'sec_financials': 'cik', 'sec_filings': 'cik', 'insider_filings': 'cik',
    # Bulk stages: one download per job group instead of one request per id (see bulk.py)
    'sec_bulk_financials': None, 'sec_bulk_filings': None, 'insider_bulk': None, 'sec_entities': None,
}
BATCHABLE = {'prices', 'option_bars', 'option_bars_1m', 'stock_bars_1m', 'profiles', 'earnings', 'dividends', 'analysts', 'asset_lookup', 'fund_profiles'}  # handlers accept id lists
BULK_PARTS = {'sec_bulk_financials': 48, 'sec_bulk_filings': 96, 'sec_entities': 48}  # shard jobs per nightly zip
# Source groups for `worker --stages`. Each group writes its own tables, so one worker
# per group never contends on a table. Keep SEC to one worker (rate limit).
SOURCES = {
    'alpaca': ['identities', 'asset_lookup', 'actions', 'prices', 'option_bars', 'option_snapshots', 'option_contracts',
               'calendar', 'news', 'option_bars_1m', 'stock_bars_1m'],
    'sec': ['sec_tickers', 'sec_filings', 'sec_financials', 'insider_filings',
            'sec_bulk_financials', 'sec_bulk_filings', 'insider_bulk', 'sec_entities'],
    'treasury': ['treasury'],
    'yfinance': ['profiles', 'dividends', 'earnings', 'analysts', 'index_prices', 'fund_profiles'],
    'wikipedia': ['sp500'],
    'cboe': ['cboe_options', 'cboe_pc_archive'],
    'french': ['ff_factors'],
}
LAKE_IDS = {
    'symbol': "SELECT symbol FROM lake.securities WHERE status = 'active' ORDER BY symbol LIMIT ?",
    'cik': 'SELECT DISTINCT issuer_cik FROM lake.issuer_ticker_map ORDER BY 1 LIMIT ?',
}
# --from-lake universe for stages that only make sense for some symbols
STAGE_LAKE_IDS = {
    # stocks only: ETFs and funds have no analyst coverage
    'analysts': """SELECT s.symbol FROM lake.securities s JOIN lake.profiles p USING (symbol)
                    WHERE s.status = 'active' AND p.quote_type = 'EQUITY' ORDER BY 1 LIMIT ?""",
    # funds only: expense ratio, loads, turnover
    'fund_profiles': """SELECT s.symbol FROM lake.securities s JOIN lake.profiles p USING (symbol)
                    WHERE s.status = 'active' AND p.quote_type IN ('ETF', 'MUTUALFUND') ORDER BY 1 LIMIT ?""",
    # priced symbols missing from both Alpaca asset lists: /v2/assets/{symbol} still knows many of them
    'asset_lookup': """SELECT symbol FROM lake.security_master WHERE alpaca_status = 'unlisted' AND price_days > 0
                       AND bars_symbol_ok ORDER BY 1 LIMIT ?""",
    # daily refresh: every contract alive during the window, from the morning open-interest snapshots
    # (option_contracts lists all active contracts each weekday). Params: --start, --start, --limit.
    'option_bars': """SELECT DISTINCT contract FROM lake.option_contract_observations
                       WHERE expiration >= CAST(? AS DATE) AND retrieved_at >= CAST(? AS DATE) - INTERVAL 7 DAY
                       ORDER BY 1 LIMIT ?""",
}
CONFLICTS = ('Transaction conflict', 'Exceeded the maximum retry count')  # DuckLake commit contention
OPTION_BARS_START = '2024-02-01'  # earliest Alpaca historical option bars
# Weekday ET windows in which a stage is not claimed, so the cron jobs get Alpaca's whole 200/min: morning.sh
# (09:05, option_contracts open interest: a missed day is lost) and option_snapshots.sh (15:30, 15:00-16:59 only).
MINUTE_BLACKOUT = (('08:50', '09:40'), ('15:20', '17:05'))
BLACKOUTS = {'option_bars_1m': MINUTE_BLACKOUT, 'stock_bars_1m': MINUTE_BLACKOUT}
HEARTBEAT_SECONDS = 300  # a running job renews its 30-minute lease this often (queue_store.LEASE_MINUTES)


MINUTE_STAGES = ('option_bars_1m', 'stock_bars_1m')
_stop_logged = False


def stop_minute_file():
    return Path(os.getenv('DATA_DIR', 'data')).resolve() / 'stop_minute_bars'


def minute_stopped(stage: str):
    """True while <DATA_DIR>/stop_minute_bars exists and stage is a minute-bar stage (logs once per state change)."""
    global _stop_logged
    if stage not in MINUTE_STAGES:
        return False
    p = stop_minute_file()
    on = p.exists()
    if on and not _stop_logged:
        print(f'minute bars stopped by {p}', flush=True)
    _stop_logged = on
    return on


def blacked_out(stage: str, now: datetime | None = None):
    from datetime import datetime
    from .coverage import EASTERN
    et = (now or datetime.now(EASTERN)).astimezone(EASTERN)
    hhmm = et.strftime('%H:%M')
    return et.weekday() < 5 and any(a <= hhmm < b for a, b in BLACKOUTS.get(stage, ()))


def resolve_ids(args: argparse.Namespace):
    kind = STAGE_IDS[args.stage]
    if kind is None:
        return []
    if kind == 'contract' and not args.from_lake:
        if not args.contracts:
            raise ValueError('--contracts file (one OCC symbol per line) or --from-lake is required for option_bars')
        lines = Path(args.contracts).read_text().splitlines()
        ids = {x.split(',')[0].strip() for x in lines if x.strip()} - {'contract', 'symbol', 'Contract', 'Symbol'}
        if any(parse_occ(c) is None for c in ids):
            raise ValueError('manifest contains invalid OCC symbols')
        return sorted(ids)
    if args.from_lake:
        from stock_lake.core.lake import Lake
        lake = Lake(ROOT / 'lake')
        try:
            sql = STAGE_LAKE_IDS.get(args.stage, LAKE_IDS.get(kind))
            if sql is None:
                raise ValueError(f'--from-lake is not supported for {args.stage}')
            params = [args.start, args.start, args.limit] if args.stage == 'option_bars' else [args.limit]
            ids = [r[0] for r in lake.db.execute(sql, params).fetchall()]
        finally:
            lake.close()
        if kind == 'contract':
            from .collectors import ALPACA_OCC
            ids = [x for x in ids if ALPACA_OCC.fullmatch(x)]  # adjusted contracts: Alpaca rejects them
    else:
        ids = [x.strip() for x in args.ids.split(',') if x.strip()]
    if not ids:
        raise ValueError(f'{args.stage} needs --ids or --from-lake')
    return [str(int(x)).zfill(10) for x in ids] if kind == 'cik' else [x.upper() for x in ids]


def seed_bulk(q: Queue, args: argparse.Namespace, today: str):
    # --reload: a new key suffix, so files whose job already ran load again (from data/cache: no new download)
    tag = f':reload-{today}' if getattr(args, 'reload', False) else ''
    if args.stage == 'insider_bulk':
        from .bulk import FORM345_PAGE, form345_links
        from .collectors import sec
        links = [(qtr, url) for qtr, url in form345_links(sec(FORM345_PAGE).text) if qtr >= args.start[:4]]
        return sum(q.enqueue('insider_bulk', f'insider_bulk:{qtr}:{url.rsplit("/", 1)[-1]}{tag}',
                             {'quarter': qtr, 'url': url}) for qtr, url in links)
    parts = getattr(args, 'parts', 0) or BULK_PARTS[args.stage]
    as_of = getattr(args, 'as_of', None) or today  # an older date reuses that day's cached zip
    return sum(q.enqueue(args.stage, f'{args.stage}:{as_of}:{i}of{parts}{tag}',
                         {'as_of': as_of, 'part': i, 'parts': parts}) for i in range(parts))


def seed(q: Queue, args: argparse.Namespace):
    today = date.today().isoformat()
    if args.stage in BULK_PARTS or args.stage == 'insider_bulk':
        return seed_bulk(q, args, today)
    batch = getattr(args, 'batch', 1) or 1
    if batch > 1 and args.stage not in BATCHABLE:
        raise ValueError(f'--batch is supported for {", ".join(sorted(BATCHABLE))}')
    ids = resolve_ids(args)
    if args.stage in WINDOWED:
        floor = {'option_bars': OPTION_BARS_START, 'news': NEWS_START, 'index_prices': INDEX_START,
                 'option_bars_1m': OPTION_BARS_1M_START, 'stock_bars_1m': STOCK_BARS_1M_START,
                 'cboe_options': CBOE_JSON_START}.get(args.stage, args.start)
        start = max(args.start, floor)
        extra = {'adjustment': args.adjustment, 'feed': args.feed} if args.stage == 'prices' else {}
        return schedule(q, args.stage, start, args.end, ids, args.days or None, batch=batch, **extra)
    if not ids:  # global daily snapshot
        return q.enqueue(args.stage, f'{args.stage}:{today}', {})
    kind = STAGE_IDS[args.stage]
    if args.stage == 'option_snapshots':
        if bool(args.expiration) == bool(getattr(args, 'dte', None)):
            raise ValueError('option_snapshots needs --expiration (16 strikes near spot) or --dte (a chain), not both')
        if args.expiration:
            return sum(q.enqueue(args.stage, f'option_snapshots:{s}:{today}:{args.expiration}:{args.option_feed}',
                                 {'symbol': s, 'session': today, 'expiration': args.expiration,
                                  'feed': args.option_feed}) for s in ids)
        dte, band = snapshot_chain_args(args.dte, args.strike_range)
        return sum(q.enqueue(args.stage, f'option_snapshots:{s}:{today}:dte{dte[0]}-{dte[1]}:{args.option_feed}',
                             {'symbol': s, 'session': today, 'dte': dte, 'strike_range': band,
                              'feed': args.option_feed}) for s in ids)
    if batch > 1:  # many ids per job: one commit per batch (handlers accept '<kind>s' lists)
        chunks = [ids[i:i + batch] for i in range(0, len(ids), batch)]
        return sum(q.enqueue(args.stage, f'{args.stage}:batch:{c[0]}:{len(c)}:{today}', {kind + 's': c}) for c in chunks)
    return sum(q.enqueue(args.stage, f'{args.stage}:{x}:{today}', {kind: x}) for x in ids)


def snapshot_chain_args(dte: str, strike_range: str):
    """'30-60', '0.75,1.05' -> ([30, 60], [0.75, 1.05]): calendar days to expiration and strike bounds as fractions
    of spot (option_snapshots chains)."""
    try:
        lo, hi = (int(x) for x in dte.split('-'))
        a, b = (float(x) for x in strike_range.split(','))
    except ValueError:
        raise ValueError(f'--dte MIN-MAX and --strike-range LOW,HIGH (fractions of spot), got {dte!r} {strike_range!r}')
    if not (0 <= lo <= hi <= 3650 and 0 < a < 1 < b <= 10):
        raise ValueError(f'bad chain bounds: --dte {dte} --strike-range {strike_range}')
    return [lo, hi], [a, b]


def expand_stages(text: str | None):
    """'sec,treasury' or 'prices,earnings' -> stage list; empty -> None (all stages)."""
    stages = []
    for name in (x.strip() for x in (text or '').split(',') if x.strip()):
        if name not in SOURCES and name not in STAGE_IDS:
            raise ValueError(f'unknown stage or source {name!r}; sources: {", ".join(SOURCES)}')
        stages += SOURCES.get(name, [name])
    return sorted(set(stages)) or None


def worker(q: Queue, args: argparse.Namespace):
    """Claim and run jobs. --threads N runs N claim/fetch/load loops in this one process: each thread has its own
    queue connection and its own DuckDB connection (a cursor on the shared lake attach, so temp tables and
    transactions stay separate), while requests share collectors.pace() and the cooldown files. Fetching overlaps
    across jobs; every job still loads in one commit."""
    import copy
    from stock_lake.core.lake import Lake
    stages = expand_stages(args.stages)
    lake = Lake(ROOT / 'lake')
    threads = max(1, getattr(args, 'threads', 1) or 1)
    lock, done = threading.Lock(), [0]

    def take(refund: bool = False):  # reserve one job slot under --max-jobs (or hand one back)
        with lock:
            if refund:
                done[0] -= 1
                return True
            if args.max_jobs and done[0] >= args.max_jobs:
                return False
            done[0] += 1
            return True

    def run():  # one thread: its own queue connection (sqlite is per thread) and DuckDB connection
        tq, tlake = Queue(ROOT / 'jobs.sqlite'), copy.copy(lake)
        tlake.db = lake.db.cursor()
        try:
            _work(tq, tlake, stages, args, take)
        finally:
            tq.db.close()
            tlake.db.close()
    try:
        if threads == 1:
            _work(q, lake, stages, args, take)
        else:
            pool = []
            for _ in range(threads):
                pool.append(threading.Thread(target=run, daemon=True))
                pool[-1].start()
            for t in pool:
                t.join()
    finally:
        lake.close()
    return done[0]


@contextmanager
def heartbeat(path: str | Path, job: dict[str, Any], every: float = HEARTBEAT_SECONDS):
    """Renew the job's lease every `every` seconds while the block runs, so a long job keeps it. The thread opens its
    own Queue (sqlite connections are per thread), only once the job outlives the first interval."""
    stop = threading.Event()

    def beat():
        hq = None
        try:
            while not stop.wait(every):
                try:
                    hq = hq or Queue(path)
                    if not hq.renew(job):
                        print(f"LEASE LOST {job['job_key']}: another worker reclaimed it", flush=True)
                        return
                except Exception as exc:  # e.g. sqlite busy: try again next beat, the lease still has 25 min
                    print(f"HEARTBEAT {job['job_key']}: {exc}", flush=True)
        finally:
            if hq is not None:
                hq.db.close()
    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join()


def _work(q: Queue, lake: Lake, stages: list[str] | None, args: argparse.Namespace, take: Callable[..., bool]):
    while True:
        # Stages in a blackout (BLACKOUTS) are left out of the claim; a worker with only those waits it out.
        allowed = [s for s in (stages or list(STAGE_IDS)) if not blacked_out(s) and not minute_stopped(s)]
        if stages is None and len(allowed) == len(STAGE_IDS):
            allowed = None  # no blackout: claim any stage, as before (also bulk stages outside STAGE_IDS)
        if not take():
            return
        job = q.claim(stages=allowed) if allowed != [] else None
        if not job:
            take(refund=True)  # nothing claimed: give the --max-jobs slot back
            if args.loop:
                time.sleep(args.poll_seconds)
                continue
            return
        key = job['job_key']
        try:
            with heartbeat(q.path, job):
                count = handle(job['stage'], json.loads(job['payload']), key, lake, utcnow())
            q.complete(job, count)
            print(f"DONE {key}: {count} rows", flush=True)
        except LeaseLost as exc:  # another worker reclaimed the job; its outcome stands (our commit already landed)
            print(f"LEASE LOST {key}: {exc}", flush=True)
        except RateLimited as exc:
            print(f"{'DEFERRED' if q.defer(job, exc.wait, exc) else 'LEASE LOST'} {key}: {exc}", flush=True)
        except Exception as exc:
            if any(m in str(exc) for m in CONFLICTS):  # other workers' commits won the race
                deferred = q.defer(job, random.uniform(5, 30), exc)
                print(f"{'DEFERRED' if deferred else 'LEASE LOST'} {key}: DuckLake commit conflict", flush=True)
            else:
                print(f"{(q.fail(job, exc) or 'lease lost').upper()} {key}: {exc}", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('seed', help='Enqueue jobs; date-window stages only enqueue uncovered windows')
    s.add_argument('stage', choices=list(STAGE_IDS))
    s.add_argument('--ids', '--symbols', '--ciks', dest='ids', default='', help='Comma-separated tickers or SEC CIKs')
    s.add_argument('--from-lake', action='store_true', help='Use active symbols or SEC CIKs already in the lake')
    s.add_argument('--limit', type=int, default=100, help='Max ids taken with --from-lake')
    s.add_argument('--contracts', help='File of OCC contract symbols (option_bars)')
    s.add_argument('--start', default='1970-01-01')
    s.add_argument('--end', default=date.today().isoformat())
    s.add_argument('--days', type=int, default=0, help='Max calendar days per job (stage default if 0)')
    s.add_argument('--adjustment', choices=['raw', 'split', 'dividend', 'all'], default='raw')
    s.add_argument('--feed', choices=['iex', 'sip'], default=os.getenv('ALPACA_STOCK_FEED', 'iex'))
    s.add_argument('--option-feed', default=os.getenv('ALPACA_OPTION_FEED', 'indicative'))
    s.add_argument('--expiration', help='YYYY-MM-DD (option_snapshots: the 16 strikes nearest spot)')
    s.add_argument('--dte', help='MIN-MAX calendar days (option_snapshots chain: every expiration in the range)')
    s.add_argument('--strike-range', default='0.75,1.05',
                   help='LOW,HIGH strike bounds as fractions of spot (option_snapshots --dte; default 0.75,1.05)')
    s.add_argument('--batch', type=int, default=1, help='ids per job (prices, profiles, earnings, dividends, analysts, asset_lookup)')
    s.add_argument('--parts', type=int, default=0, help='shard jobs for sec_bulk_* and sec_entities')
    s.add_argument('--as-of', help='YYYY-MM-DD nightly SEC zip for sec_bulk_* and sec_entities (default today; '
                                   'a date already in data/cache/sec skips the download)')
    s.add_argument('--reload', action='store_true',
                   help='sec_bulk_*, sec_entities, insider_bulk: enqueue again files whose job already ran (new key '
                        'suffix :reload-<today>); cached zips are re-parsed, not downloaded again')
    w = sub.add_parser('worker')
    w.add_argument('--max-jobs', type=int, default=25)
    w.add_argument('--loop', action='store_true')
    w.add_argument('--poll-seconds', type=int, default=30)
    w.add_argument('--threads', type=int, default=1,
                   help='claim/fetch/load loops in this process (minute bars: 10, paced to ALPACA_MAX_RPM)')
    w.add_argument('--stages', default='', help=f"Only these stages or sources ({', '.join(SOURCES)}); default all")
    sub.add_parser('status')
    sub.add_parser('retry-failed')
    sub.add_parser('coverage', help='Show successful scan intervals').add_argument('--scope')
    sub.add_parser('depth', help='Earliest/latest date per table').add_argument('--symbol')
    args = p.parse_args()
    ROOT.mkdir(exist_ok=True, parents=True)
    q = Queue(ROOT / 'jobs.sqlite')
    try:
        if args.command == 'seed':
            print(f'Enqueued {seed(q, args)} jobs')
        elif args.command == 'worker':
            print(f'Processed {worker(q, args)} jobs')
        elif args.command == 'retry-failed':
            q.retry_failed()
            print('Failed jobs requeued')
        elif args.command == 'coverage':
            for scope, intervals in q.coverage_summary(args.scope).items():
                print(scope, ' | '.join(f'{a}..{b}' for a, b in intervals))
        elif args.command == 'depth':
            from stock_lake.core.lake import Lake
            lake = Lake(ROOT / 'lake')
            try:
                for table, lo, hi, n in lake.depth(args.symbol and args.symbol.upper()):
                    print(f'{table:22} {str(lo or "-"):>10} .. {str(hi or "-"):<10} rows={n}')
            finally:
                lake.close()
        elif args.command == 'status':
            for r in q.status():
                print(f"{r['stage']:19} {r['status']:8} jobs={r['n']} rows={r['records'] or 0}")
    finally:
        q.db.close()


if __name__ == '__main__':
    main()
