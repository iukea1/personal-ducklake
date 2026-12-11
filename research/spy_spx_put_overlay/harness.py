"""Run named Optlab variants (a base config + dotted overrides + a window) and keep each run's full `run --json`
payload. Adapted from research/spx_put_paycheck/harness.py for the SPY + SPX put overlay study (PLAN.md here): runs one at a
time with backtest/.venv's python (no `uv run`, so it stays inside the caller's cgroup slice), a run may name its own
base config, and a window end of "latest" resolves to the last SPY option-bar session in the lake (read-only).

    # from the repo root, under the CPU cap:
    systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB OMP_NUM_THREADS=4 \
        nice -n 10 .venv/bin/python research/spy_spx_put_overlay/harness.py research/spy_spx_put_overlay/configs/spec_bars.json OUTDIR [NAME ...]

SPEC = {"base": "base.json", "runs": [{"name", "base"?, "window": [start, end|"latest"], "set": {...}}]}
OUTDIR/<name>.json = the payload (stats, daily series, trades: our own fills and marks, never vendor quote rows);
OUTDIR/<name>.cfg.json = the resolved config. Nothing is saved to the Optlab web app.
"""
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKTEST = Path(os.environ.get('OPTLAB_BACKTEST', REPO / 'backtest'))   # a worktree's backtest/ to run unmerged engine code
_LATEST = None


def latest():
    global _LATEST
    if _LATEST is None:
        sys.path.insert(0, str(REPO))
        from research._lake import connect
        db = connect('1GB')
        _LATEST = str(db.execute("SELECT max(session_date) FROM lake.option_bars_clean "
                                 "WHERE contract >= 'SPY0' AND contract < 'SPY:'").fetchall()[0][0])
        db.close()
    return _LATEST


def setp(cfg, path, value):
    *head, last = path.split('.')
    d = cfg
    for k in head:
        d = d.setdefault(k, {})
    d[last] = value


def resolve(spec_dir, base, run):
    c = copy.deepcopy(json.loads((spec_dir / run['base']).read_text()) if run.get('base') else base)
    c['label'] = 'study spy_spx_put_overlay ' + run['name']
    start, end = run['window']
    sect = 'portfolio' if c.get('kind') == 'portfolio' else 'options'   # a portfolio's overlay inherits its dates
    c[sect]['start'], c[sect]['end'] = start, latest() if end == 'latest' else end
    for k, v in run.get('set', {}).items():
        setp(c, k, v)
    return c


def main():
    spec_path, out = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
    only = set(sys.argv[3:])
    out.mkdir(parents=True, exist_ok=True)
    spec = json.loads(spec_path.read_text())
    base = json.loads((spec_path.parent / spec['base']).read_text())
    for run in spec['runs']:
        if only and run['name'] not in only:
            continue
        fn = out / (run['name'] + '.cfg.json')
        fn.write_text(json.dumps(resolve(spec_path.parent, base, run), indent=1))
        p = subprocess.run([str(BACKTEST / '.venv/bin/python'), '-m', 'optlab.cli', 'run', str(fn), '--json'],
                           cwd=BACKTEST, capture_output=True, text=True)
        if p.returncode != 0 or not p.stdout.lstrip().startswith('{'):
            print(f"{run['name']:<28} ERROR {p.stderr[-600:]}", flush=True)
            continue
        (out / (run['name'] + '.json')).write_text(p.stdout)
        st = json.loads(p.stdout)['stats']
        print(f"{run['name']:<28} trades {st['trades']:>4}  options P&L {(st.get('options_pnl') or 0):>12,.0f}  "
              f"maxDD {st['max_drawdown']:.3f}  sharpe_x {st.get('sharpe_excess')}  calls {st.get('margin_calls')}",
              flush=True)


if __name__ == '__main__':
    os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '2GB')
    main()
