"""Run named Optlab variants (a base config + dotted overrides + a window) and keep each run's full `run --json`
payload. Adapted from research/short_put_robustness/harness.py for the real-quote SPX study (README.md here).

    # from the repo root; Optlab reads the lake READ_ONLY with backtest/.env
    .venv/bin/python research/spx_put_real_quotes/harness.py research/spx_put_real_quotes/configs/spec_train.json \
        OUTDIR [-j 2]

SPEC = {"base": "base.json", "runs": [{"name": "...", "window": ["YYYY-MM-DD", "YYYY-MM-DD"], "set": {...}}]}
OUTDIR/<name>.json = the payload (stats, options_monthly, daily series, trades: our own fills and marks, never vendor
quote rows); OUTDIR/<name>.cfg.json = the resolved config. Nothing is saved to the Optlab web app.
"""
import argparse
import copy
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKTEST = Path(__file__).resolve().parents[2] / 'backtest'


def setp(cfg, path, value):
    *head, last = path.split('.')
    d = cfg
    for k in head:
        d = d[k]
    d[last] = value


def resolve(base, run):
    c = copy.deepcopy(base)
    c['label'] = 'study ' + run['name']
    c['options']['start'], c['options']['end'] = run['window']
    for k, v in run.get('set', {}).items():
        setp(c, k, v)
    return c


def one(base, run, out):
    fn = out / (run['name'] + '.cfg.json')
    fn.write_text(json.dumps(resolve(base, run), indent=1))
    dest = out / (run['name'] + '.json')
    p = subprocess.run(['uv', 'run', 'python', '-m', 'optlab.cli', 'run', str(fn), '--json'], cwd=BACKTEST,
                       capture_output=True, text=True)
    if p.returncode != 0:
        return run['name'], 'ERROR ' + p.stderr[-500:]
    dest.write_text(p.stdout)
    st = json.loads(p.stdout)['stats']
    return run['name'], (f"trades {st['trades']:>4}  options P&L {st['options_pnl']:>12,.0f}  "
                         f"calls {st.get('margin_calls')}"
                         f"  max BP {st.get('max_bp_util', 0):.2f}  spread {st.get('quote_spread_cost', 0):,.0f}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('spec')
    ap.add_argument('outdir')
    ap.add_argument('-j', type=int, default=2)
    a = ap.parse_args()
    spec_path = Path(a.spec).resolve()
    spec = json.loads(spec_path.read_text())
    base = json.loads((spec_path.parent / spec['base']).read_text())
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(a.j) as ex:
        for name, msg in ex.map(lambda r: one(base, r, out), spec['runs']):
            print(f'{name:<34} {msg}', flush=True)


if __name__ == '__main__':
    os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '6GB')
    main()
