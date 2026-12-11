"""Fit the engine-B skew model (IV / VIX as a function of standardized moneyness, VIX level and DTE) on real SPY
option IVs, and check it out of sample on SPX puts.

    # from the repo root (read-only lake; ~1 min)
    .venv/bin/python research/spx_put_income/calibrate.py         # fit on SPY 2024-02..2025-12 -> skew_fit.json
    .venv/bin/python research/spx_put_income/calibrate.py --check    # also print the fit's error by delta, SPY and SPX

Model (PLAN.md): IV/VIX = c0 + c1 x + c2 x^2 + c3 L + c4 x L + c5 tau, x = ln(K/F) / (VIX/100 sqrt(T)),
L = ln(VIX/20), tau = ln(DTE/30). OTM options only (puts x <= 0, calls x > 0), 10-70 DTE, entry-day volume >= 10.
Fitted by weighted least squares on binned medians (weights sqrt(count)); the binning is done in DuckDB.
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from research._lake import connect, show  # noqa: E402

FIT = HERE / 'skew_fit.json'


def binned_sql(ticker, lo, hi, kinds="('P','C')"):
    lo_c, hi_c = (ticker + '0', ticker + ':') if ticker != 'SPX' else ('SPX', 'SPXZ')   # SPX, SPXW, SPXO roots
    return f"""
    WITH g AS (
      SELECT g.contract, g.trade_date, g.kind, g.strike, g.spot, g.r, g.q, g.iv, g.delta, g.dte
      FROM lake.option_greeks_daily g
      WHERE g.ticker = '{ticker}' AND g.trade_date BETWEEN DATE '{lo}' AND DATE '{hi}'
        AND g.dte BETWEEN 10 AND 70 AND g.iv IS NOT NULL AND g.kind IN {kinds}
        AND g.strike BETWEEN g.spot * 0.5 AND g.spot * 1.3),
    b AS (
      SELECT contract, session_date AS trade_date, volume FROM lake.option_bars_clean
      WHERE contract >= '{lo_c}' AND contract < '{hi_c}' AND ticker = '{ticker}'
        AND bar_date BETWEEN DATE '{lo}' - 7 AND DATE '{hi}' + 7
        AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND volume >= 10 AND dte_days BETWEEN 10 AND 70),
    j AS (
      SELECT g.*, m.vix / 100 AS v, g.dte / 365.0 AS t,
             ln(g.strike / (g.spot * exp((g.r - g.q) * g.dte / 365.0))) / (m.vix / 100 * sqrt(g.dte / 365.0)) AS x
      FROM g JOIN b USING (contract, trade_date) JOIN lake.market_regime_daily m USING (trade_date)),
    o AS (SELECT * FROM j WHERE (kind = 'P' AND x <= 0) OR (kind = 'C' AND x > 0))
    """


def fit():
    db = connect('6GB')
    sql = binned_sql('SPY', '2024-02-01', '2025-12-31') + """
    SELECT round(x * 4) / 4 AS xb, round(ln(v / 0.20) * 10) / 10 AS lb,
           CASE WHEN dte < 20 THEN 15 WHEN dte < 30 THEN 25 WHEN dte < 45 THEN 37 ELSE 55 END AS db,
           median(iv / v) AS ratio, median(x) AS xm, median(ln(v / 0.20)) AS lm, median(ln(dte / 30.0)) AS tm,
           count(*) AS n
    FROM o WHERE x BETWEEN -4.5 AND 1.5 GROUP BY ALL HAVING count(*) >= 20"""
    rows = db.execute(sql).fetchall()
    y = np.array([r[3] for r in rows])
    x, L, tau = (np.array([r[i] for r in rows]) for i in (4, 5, 6))
    w = np.sqrt(np.array([r[7] for r in rows], float))
    X = np.column_stack([np.ones_like(x), x, x * x, L, x * L, tau])
    c, *_ = np.linalg.lstsq(X * w[:, None], y * w, rcond=None)
    pred = X @ c
    rmse = float(np.sqrt(np.average((pred - y) ** 2, weights=w ** 2)))
    out = {'coef': [round(float(v), 6) for v in c], 'terms': ['1', 'x', 'x^2', 'L', 'x*L', 'tau'],
           'fit_window': ['2024-02-01', '2025-12-31'], 'ticker': 'SPY', 'bins': len(rows),
           'options': int(sum(r[7] for r in rows)), 'rmse_ratio': round(rmse, 4)}
    FIT.write_text(json.dumps(out, indent=1) + '\n')
    print(json.dumps(out))
    return db


def check(db=None):
    """Model vs real IV for puts by |delta| bucket and VIX bucket: SPY (in sample) and SPX 2026 (out of sample)."""
    db = db or connect('6GB')
    c = json.loads(FIT.read_text())['coef']
    model = (f"({c[0]} + {c[1]}*x + {c[2]}*x*x + {c[3]}*ln(v/0.2) + {c[4]}*x*ln(v/0.2) + {c[5]}*ln(dte/30.0)) * v")
    for tk, lo, hi in (('SPY', '2024-02-01', '2025-12-31'), ('SPY', '2026-01-02', '2026-12-03'),
                       ('SPX', '2026-03-02', '2026-12-03')):
        print(f'\n{tk} {lo}..{hi}: puts 30-60 DTE, model IV - real IV (vol points), by |delta|')
        show(db, binned_sql(tk, lo, hi, "('P')") + f"""
        SELECT CASE WHEN -delta < 0.06 THEN '04' WHEN -delta < 0.10 THEN '08' WHEN -delta < 0.14 THEN '12'
                    WHEN -delta < 0.18 THEN '16' WHEN -delta < 0.225 THEN '20' WHEN -delta < 0.285 THEN '25'
                    WHEN -delta < 0.36 THEN '32' ELSE '>36' END AS dbin,
               count(*) n, round(median(iv) * 100, 2) real_iv, round(median({model}) * 100, 2) model_iv,
               round(median(({model} - iv) * 100), 2) med_err, round(avg(abs({model} - iv) * 100), 2) mae,
               round(median(({model} - iv) * 100) FILTER (WHERE v >= 0.25), 2) med_err_vix25
        FROM o WHERE dte BETWEEN 30 AND 60 AND -delta BETWEEN 0.02 AND 0.45 GROUP BY 1 ORDER BY 1""")


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--check', action='store_true')
    ap.add_argument('--check-only', action='store_true', help='skip the fit; check the saved skew_fit.json')
    a = ap.parse_args()
    if a.check_only:
        check()
    else:
        d = fit()
        if a.check:
            check(d)
