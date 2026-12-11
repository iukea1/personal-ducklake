"""Run the famous-portfolio presets (PLAN.md here) through Optlab, one at a time, and keep each run's `run --json`.

Adapted from research/spy_spx_put_overlay/harness.py: the same SPEC idea, but every run names an exported preset
config (configs/*.json, from `optlab.cli presets --export`), the plan's overrides are applied to all of them
(capital $1M, yearly rebalance, no options overlay), and a window end of "latest" resolves to the latest session in
lake.prices_adjusted (read-only). Each Optlab job is started in the CPU-capped slice itself, after a free-memory check.

    # from the repo root (any python with the repo's deps; the Optlab job runs with backtest/.venv):
    .venv/bin/python research/famous_portfolios/harness.py research/famous_portfolios/configs/spec.json OUTDIR [NAME ...]

OUTDIR/<name>.json = the payload; OUTDIR/<name>.cfg.json = the resolved config. Nothing is saved to the web app.
"""
import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKTEST = Path(os.environ.get('OPTLAB_BACKTEST', REPO / 'backtest'))
CAP = ['systemd-run', '--user', '--scope', '--slice=stocklake-cap.slice', '-q', 'env', 'DUCKDB_MEMORY_LIMIT=2GB',
       'OMP_NUM_THREADS=4', 'nice', '-n', '10']
MIN_FREE_GB = 6
_LATEST = None


def latest():
    global _LATEST
    if _LATEST is None:
        sys.path.insert(0, str(REPO))
        from research._lake import connect
        db = connect('1GB')
        _LATEST = str(db.execute('SELECT max(trade_date) FROM lake.prices_adjusted').fetchall()[0][0])
        db.close()
    return _LATEST


def free_gb():
    for line in open('/proc/meminfo'):
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) / 1024 ** 2
    return 0.0


def setp(cfg, path, value):
    *head, last = path.split('.')
    d = cfg
    for k in head:
        d = d.setdefault(k, {})
    d[last] = value


def resolve(spec_dir, spec, run):
    c = copy.deepcopy(json.loads((spec_dir / run['config']).read_text()))
    c['label'] = 'study famous_portfolios ' + run['name']
    start, end = run['window']
    c['portfolio']['start'], c['portfolio']['end'] = start, latest() if end == 'latest' else end
    for k, v in {**spec.get('overrides', {}), **run.get('set', {})}.items():
        setp(c, k, v)
    return c


def main():
    spec_path, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    only = set(sys.argv[3:])
    out.mkdir(parents=True, exist_ok=True)
    spec = json.loads(spec_path.read_text())
    for run in spec['runs']:
        if only and run['name'] not in only:
            continue
        fn = out / (run['name'] + '.cfg.json')
        fn.write_text(json.dumps(resolve(spec_path.parent, spec, run), indent=1))
        while free_gb() <= MIN_FREE_GB:
            print(f'waiting: {free_gb():.1f} GB available', flush=True)
            time.sleep(30)
        t = time.time()
        p = subprocess.run(CAP + [str(BACKTEST / '.venv/bin/python'), '-m', 'optlab.cli', 'run', str(fn), '--json'],
                           cwd=BACKTEST, capture_output=True, text=True)
        if p.returncode != 0 or not p.stdout.lstrip().startswith('{'):
            print(f"{run['name']:<26} ERROR {p.stderr[-600:]}", flush=True)
            continue
        (out / (run['name'] + '.json')).write_text(p.stdout)
        st = json.loads(p.stdout)['stats']
        print(f"{run['name']:<26} {time.time() - t:5.0f}s  final {st['final_equity']:>12,.0f}  cagr {st['cagr']:.4f}  "
              f"maxDD {st['max_drawdown']:.3f}  sharpe_x {st.get('sharpe_excess'):.3f}  rebal {st.get('rebalance_count')}",
              flush=True)


if __name__ == '__main__':
    main()
