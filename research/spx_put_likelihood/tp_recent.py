"""Take-profit buyback on 2024-02..2026-11 (real SPY x10, round 2's engine A, unchanged): the user's rule buys back at
50% of the credit; compare with 25%, 75% and none (hold to the 21-DTE close), every strike. Read-only lake.

    DUCKDB_MEMORY_LIMIT=6GB .venv/bin/python research/spx_put_likelihood/tp_recent.py   # -> tp_recent.csv
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'spx_put_defense'))
import defense as D  # noqa: E402

LO, HI = '2024-02-01', '2026-11-30'
db = D.connect()
mkt = D.load_market(db)
book = D.RealBook(D.load_chain(db, 'SPY', LO, HI), 'SPY')
db.close()
rows = []
for d in (4, 8, 16, 25, 32):
    for v, label in (('base', 'Buy back at 50% (your rule)'), ('tp25', 'Buy back at 25%'),
                     ('tp75', 'Buy back at 75%'), ('notp', 'No buyback: hold to 21 DTE')):
        months, trades, daily, info = D.simulate(book, mkt, LO, HI, d / 100, D.rule_of(v))
        m = pd.DataFrame(months)
        m = m[m.month < '2026-12']
        n = m.net.to_numpy(); t12 = pd.Series(n).rolling(12).mean().dropna()
        cum = np.cumsum(m.mtm.to_numpy()); dd = (np.maximum.accumulate(np.maximum(cum, 0)) - cum).max()
        tp = sum(1 for t in trades if str(t.get('exit_reason', '')).startswith('take_profit'))
        rows.append({'delta': d, 'variant': v, 'rule': label, 'months': len(n), 'mean': round(n.mean()),
                     'median': round(float(np.median(n))), 'p10_pct': round(100 * (n >= 1e4).mean(), 1),
                     'p15_pct': round(100 * (n >= 1.5e4).mean(), 1), 't12_best': round(t12.max()), 't12_p10_pct': round(100 * (t12 >= 1e4).mean(), 1),
                     'worst': round(n.min()), 'worst_at': m.month.iloc[int(n.argmin())], 'max_dd': round(dd),
                     'trades': len(trades), 'tp_exits': tp})
        print(rows[-1], flush=True)
pd.DataFrame(rows).to_csv(HERE / 'tp_recent.csv', index=False)
