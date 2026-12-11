"""Run named Optlab config variants (a base config + per-run overrides) and collect one JSON line of metrics per run.

    # from the repo root; Optlab reads the lake with backtest/.env (READ_ONLY). In a worktree add
    # --backtest /path/to/main-checkout/backtest (a worktree has no backtest/.env or .venv).
    .venv/bin/python research/short_put_robustness/harness.py research/short_put_robustness/configs/spec_variants.json \
        /tmp/variants.jsonl [-j 3]

SPEC = {"base": "<config JSON, relative to the spec file>",
        "runs": [{"name": "...", "window": ["YYYY-MM-DD", "YYYY-MM-DD"], "set": {"options.x": value, ...}}]}

Each run is `uv run python -m optlab.cli run <cfg> --json` in backtest/ (read-only lake access; nothing is saved to
the web app's results). The resolved per-run configs go to --cfg-dir (default: a temp folder), so a run can be
replayed by hand. Output lines append to OUT; `sharpe_excess` (net of the 1M T-bill) is the metric the study ranks on,
`sharpe_rf0` is the rf = 0 Sharpe the saved-runs index used to show. Study write-up: README.md here.
Use `optlab.cli sweep` instead when the variants are a plain product grid (it ranks with --target/--constraint).
"""
import argparse
import copy
import json
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKTEST = Path(__file__).resolve().parents[2] / 'backtest'


def setp(cfg, path, value):
    *head, last = path.split('.')
    d = cfg
    for k in head:
        d = d[k]
    d[last] = value


def one(base, run, cfg_dir, bt):
    c = copy.deepcopy(base)
    c['label'] = 'study ' + run['name']
    c['options']['start'], c['options']['end'] = run['window']
    for k, v in run.get('set', {}).items():
        setp(c, k, v)
    fn = cfg_dir / ('h_' + run['name'].replace('/', '_').replace(' ', '_') + '.json')
    fn.write_text(json.dumps(c, indent=1))
    p = subprocess.run(['uv', 'run', 'python', '-m', 'optlab.cli', 'run', str(fn), '--json'], cwd=bt,
                       capture_output=True, text=True)
    if p.returncode != 0:
        return {'name': run['name'], 'error': p.stderr[-800:]}
    o = json.loads(p.stdout)
    st, m = o['stats'], o['report']['metrics']
    wm = min(o['monthly'], key=lambda x: x['ret']) if o.get('monthly') else None
    return {'name': run['name'], 'window': run['window'], 'cfg': str(fn), 'snapshot': o.get('lake_snapshot'),
            'final_equity': st['final_equity'], 'total_return': st['total_return'], 'cagr': st['cagr'],
            'max_dd': st['max_drawdown'], 'sharpe_excess': st.get('sharpe_excess', m.get('sharpe')),
            'sharpe_rf0': st['sharpe'], 'rf': o['report'].get('rf'), 'vol': st['volatility'],
            'trades': st['trades'], 'win_rate': st['win_rate'],
            'options_pnl': st.get('options_pnl', sum(t['pnl'] for t in o['trades'])),
            'premium': st['premium'], 'fees': st['fees'],
            'worst_month': wm['ret'] if wm else None,
            'worst_month_at': f"{wm['year']}-{wm['month']:02d}" if wm else None,
            'worst_trade': st['worst_trade'], 'avg_bp_util': st['avg_bp_util'],
            'bench_total_return': st['bench_total_return'], 'bench_cagr': st['bench_cagr'],
            'bench_max_dd': st['bench_max_drawdown'], 'bench_sharpe_excess': st.get('bench_sharpe_excess'),
            'bench_sharpe_rf0': st['bench_sharpe'], 'exit_reasons': o['exit_reasons'],
            'warnings': o.get('warnings', [])}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('spec')
    ap.add_argument('out', help='JSONL file to append to')
    ap.add_argument('-j', type=int, default=3, help='parallel runs (~2 GB RSS each; default 3)')
    ap.add_argument('--backtest', default=str(BACKTEST),
                    help='Optlab project to run (default: this checkout\'s backtest/; it needs backtest/.env, which a '
                         'worktree lacks: point this at the main checkout\'s backtest/ there)')
    ap.add_argument('--cfg-dir', help='where the resolved per-run configs go (default: a temp folder)')
    a = ap.parse_args()
    spec_path = Path(a.spec).resolve()
    spec = json.loads(spec_path.read_text())
    base = json.loads((spec_path.parent / spec['base']).read_text())
    base.pop('expect', None)
    base.pop('source', None)
    cfg_dir = Path(a.cfg_dir or tempfile.mkdtemp(prefix='short_put_cfg_'))
    cfg_dir.mkdir(parents=True, exist_ok=True)
    print(f'configs -> {cfg_dir}', flush=True)
    with ThreadPoolExecutor(a.j) as ex, open(a.out, 'a') as f:
        for res in ex.map(lambda r: one(base, r, cfg_dir, a.backtest), spec['runs']):
            f.write(json.dumps(res) + '\n')
            f.flush()
            if 'error' in res:
                print(res['name'], 'ERROR', res['error'][-300:])
            else:
                print(f"{res['name']:<34} tr {res['trades']:>3} ret {res['total_return']:+.3f} cagr {res['cagr']:+.3f} "
                      f"dd {res['max_dd']:+.3f} shp xs {res['sharpe_excess'] or float('nan'):.2f} "
                      f"rf0 {res['sharpe_rf0'] or float('nan'):.2f} wm {res['worst_month'] or 0:+.4f} "
                      f"opnl {res['options_pnl']:,.0f}", flush=True)


if __name__ == '__main__':
    os.environ.setdefault('PYTHONUNBUFFERED', '1')
    main()
