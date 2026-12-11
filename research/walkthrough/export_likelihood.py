"""Walkthrough datasets for the SPX put-income final answer (research/spx_put_likelihood) and the studies index.

    .venv/bin/python research/walkthrough/export_likelihood.py OUTDIR

Writes OUTDIR/spx_likelihood.json (from summary.csv; reshaping and units only) and OUTDIR/studies.json (the STUDIES
list in export.py, read without running export.py, which needs the lake reports).
"""
import ast
import csv
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = Path(sys.argv[1]); OUT.mkdir(parents=True, exist_ok=True)
SELF = Path(__file__).read_text()


def write(ds_id, rows, inputs):
    meta = [{'label': 'export_likelihood.py', 'value': SELF, 'type': 'code', 'lang': 'python'}]
    meta += [{'label': k, 'value': v} for k, v in inputs]
    (OUT / f'{ds_id}.json').write_text(json.dumps({'rows': rows, 'meta': meta}, ensure_ascii=False, indent=1))
    print(ds_id, len(rows))


LABEL = {'no take profit': 'No take profit', 'user roll': 'Your 21-DTE roll', 'roll + 2× stop': 'Roll + 2× stop',
         'martingale': 'Martingale'}
rows = []
for r in csv.DictReader(open(REPO / 'research/spx_put_likelihood/summary.csv')):
    s = r['series']
    if s.startswith('real ') and 'base (2010-26)' in s:
        name, group = s.split()[1].replace('Δ', ' delta'), 'Your rule by strike (real prices 2010-2026)'
    elif s.startswith('real 16Δ ') and 'base' not in s:
        name, group = LABEL[s[len('real 16Δ '):-len(' (2010-23)')]], 'Rule variants at 16 delta (real 2010-2023)'
    else:
        continue
    f = {k: float(v) for k, v in r.items() if k not in ('series', 'first', 'last', 'worst_month')}
    pc = lambda k: round(100 * f[k], 1)
    rows.append({'name': name, 'group': group, 'months': int(f['months']), 'first': r['first'], 'last': r['last'],
                 'mean': round(f['mean']), 'mean_lo': round(f['mean_lo']), 'mean_hi': round(f['mean_hi']),
                 'median': round(f['median']), 'p10_pct': pc('p_ge10'), 'p10_lo': pc('p_ge10_lo'),
                 'p10_hi': pc('p_ge10_hi'), 'p15_pct': pc('p_ge15'), 'neg_pct': pc('p_neg'),
                 'y1_p10_pct': pc('h12_ge10'), 'y3_p10_pct': pc('h36_ge10'), 'y5_p10_pct': pc('h60_ge10'),
                 'y5_p15_pct': pc('h60_ge15'), 'y1_loss_pct': pc('h12_lt0'), 'y5_mid': round(f['h60_avg_p50']),
                 'dd250_pct': pc('h60_dd250'), 'dd500_pct': pc('h60_dd500'), 'worst': round(f['worst']),
                 'worst_at': r['worst_month'], 'acct_10k': round(f['acct_mean10'], -4),
                 'acct_15k': round(f['acct_mean15'], -4)})
write('spx_likelihood', rows,
      [('Input', 'research/spx_put_likelihood/summary.csv (block bootstrap of rounds 1-3 monthly results, seed 20261206)')])

# 2024-02..2026-11 only (real SPY x10, the lake's own option data): actual months, no bootstrap
import duckdb  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
c = duckdb.connect()
r1 = c.sql(f"""select delta, month, net, mtm econ, gross from read_csv_auto('{REPO}/research/spx_put_income/monthly.csv')
  where engine = 'A' and underlying = 'SPY' and "window" = 'A_SPY' and schedule = 'S1' and pm_move = 0.15
    and month < '2026-12'""").df()
r2 = c.sql(f"""select variant, month, net, mtm econ, gross from read_csv_auto('{REPO}/research/spx_put_defense/monthly.csv')
  where underlying = 'SPY' and delta = 16 and partial = 0 and "window" in ('TRAIN', 'HOLDOUT')""").df()
SER = [(f'{d} delta', 'Your rule', r1[r1.delta == d]) for d in (4, 8, 16, 25, 32)]
SER += [(lab, 'Rule variant, 16 delta', r2[r2.variant == v]) for v, lab in
        (('uroll', 'Your 21-DTE roll'), ('mart', 'Martingale'), ('uroll+mart', 'Roll + martingale'))]
rows = []
for name, group, f in SER:
    f = f.sort_values('month').reset_index(drop=True)
    n = f.net.to_numpy(); t12 = pd.Series(n).rolling(12).mean().dropna()
    cum = np.cumsum(f.econ.to_numpy()); dd = (np.maximum.accumulate(np.maximum(cum, 0)) - cum).max()
    rows.append({'name': name, 'group': group, 'months': len(n), 'first': f.month.iloc[0], 'last': f.month.iloc[-1],
                 'mean': round(n.mean()), 'median': round(float(np.median(n))), 'gross': round(f.gross.mean()),
                 'p10_pct': round(100 * (n >= 10_000).mean(), 1), 'p15_pct': round(100 * (n >= 15_000).mean(), 1),
                 't12_best': round(t12.max()), 't12_p10_pct': round(100 * (t12 >= 10_000).mean(), 1),
                 'worst': round(n.min()), 'worst_at': f.month.iloc[int(n.argmin())], 'max_dd': round(dd)})
write('spx_recent', rows, [('Input', 'research/spx_put_income/monthly.csv (engine A, SPY x10, S1, PM 15%) and '
                                     'research/spx_put_defense/monthly.csv (16 delta variants), 2024-02..2026-11')])

# take-profit buyback: 2024-26 runs (research/spx_put_likelihood/tp_recent.py) + 2010-23 real SPX bid/ask, 16 delta
tp = pd.read_csv(REPO / 'research/spx_put_likelihood/tp_recent.csv')
rows = [{'window': '2024-2026', 'strike': f"{int(r.delta)} delta", 'rule': r.rule, 'variant': r.variant,
         'mean': int(r['mean']), 'median': int(r['median']), 'p10_pct': float(r.p10_pct), 't12_best': int(r.t12_best),
         't12_p10_pct': float(r.t12_p10_pct), 'worst': int(r.worst), 'worst_at': r.worst_at, 'max_dd': int(r.max_dd),
         'tp_exits': int(r.tp_exits), 'trades': int(r.trades)} for _, r in tp.iterrows()]
q = c.sql(f"""select variant, avg(net) mean, median(net) med, avg((net >= 10000)::int) p10, min(net) worst,
                     arg_min(month, net) worst_at
              from read_csv_auto('{REPO}/research/spx_put_real_quotes/monthly.csv')
              where excluded = 0 and delta = 16 and variant in ('base', 'notp') and run similar to '(TRAIN|HOLDOUT)_.*'
              group by variant""").df()
for _, r in q.iterrows():
    rows.append({'window': '2010-2023 (SPX bid/ask)', 'strike': '16 delta',
                 'rule': 'Buy back at 50% (your rule)' if r.variant == 'base' else 'No buyback: hold to 21 DTE',
                 'variant': r.variant, 'mean': round(r['mean']), 'median': round(r.med), 'p10_pct': round(100 * r.p10, 1),
                 'worst': round(r.worst), 'worst_at': r.worst_at})
write('spx_tp', rows, [('Input', 'research/spx_put_likelihood/tp_recent.csv (2024-02..2026-11, SPY x10, round 2 '
                                 'engine) and research/spx_put_real_quotes/monthly.csv (16 delta, 2010-2023)')])

tree = ast.parse((REPO / 'research/walkthrough/export.py').read_text())
studies = next(ast.literal_eval(n.value) for n in tree.body
               if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'STUDIES')
write('studies', studies, [('Input', 'docs/RESEARCH.md study table and each research/<study>/README.md (2026-12-06)')])
