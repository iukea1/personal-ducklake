"""Ex-dividend early-assignment risk on screener covered calls: build the calls and print every statistic (read-only).

    .venv/bin/python research/exdiv_assignment/report.py               # full report (~1-2 min)
    .venv/bin/python research/exdiv_assignment/report.py --headline    # only the tables README.md quotes
    .venv/bin/python research/exdiv_assignment/report.py --as-of 2026-12-03

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py). build.sql creates TEMP tables only.
Plan (fixed before any outcome query): PLAN.md. Results and caveats: README.md.
"""
import argparse
import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect  # noqa: E402

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('premium_report', HERE.parent / 'premium_iv_filters' / 'report.py')
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)
q = P.q

HOLDINGS = "('AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META', 'SPY')"


def cell_sql(where, by):
    return f"""
SELECT {by}, count(*) AS calls, count(DISTINCT ticker) AS tickers,
  round(100 * avg((ex_date IS NOT NULL)::INT), 1) AS exdiv_in_life_pct,
  count(*) FILTER (WHERE ex_date IS NOT NULL) AS n_exdiv,
  round(100 * avg(itm_pre::INT) FILTER (WHERE ex_date IS NOT NULL), 1) AS itm_pre_pct,
  round(100 * avg(has_bar_pre::INT) FILTER (WHERE ex_date IS NOT NULL), 1) AS bar_pre_pct,
  round(100 * avg(coalesce(at_risk, false)::INT) FILTER (WHERE ex_date IS NOT NULL), 2) AS at_risk_pct,
  round(100 * avg(coalesce(at_risk_upper, false)::INT) FILTER (WHERE ex_date IS NOT NULL), 2) AS at_risk_upper_pct,
  round(100 * avg(coalesce(at_risk AND extrinsic_pre >= 0, false)::INT) FILTER (WHERE ex_date IS NOT NULL), 2)
    AS at_risk_no_stale_pct,
  count(*) FILTER (WHERE at_risk) AS n_at_risk,
  round(100 * avg(cost / close) FILTER (WHERE at_risk), 1) AS cost_pct_premium,
  round(100 * avg(dividend / close) FILTER (WHERE at_risk), 1) AS div_pct_premium,
  round(100 * sum(coalesce(cost, 0)) / sum(close), 2) AS drag_pct_all_premium,
  round(100 * avg(coalesce(at_risk_prev, false)::INT) FILTER (WHERE ex_date IS NOT NULL), 2) AS at_risk_prev_day_pct,
  round(100 * avg(coalesce(at_risk_exday, false)::INT) FILTER (WHERE ex_date IS NOT NULL), 2) AS cond_on_exday_pct
FROM risk WHERE {where} GROUP BY ALL ORDER BY ALL"""


def bucket(db, universe):
    r = db.execute(f"""
    SELECT 100 * avg(coalesce(at_risk, false)::INT) FILTER (WHERE ex_date IS NOT NULL),
           100 * avg(cost / close) FILTER (WHERE at_risk)
    FROM risk WHERE universe = '{universe}' AND target = 0.30 AND tdte = 30""").fetchall()[0]
    share, cost = r[0] or 0.0, r[1] or 0.0
    if share >= 5 and cost >= 10:
        b = 'act'
    elif share >= 1:
        b = 'note only'
    else:
        b = 'drop'
    return b, share, cost


def headline(db):
    q(db, 'Primary cell (0.30 delta, ~30 DTE): HOLDOUT = other (non-S&P 500), TRAIN = sp500',
      cell_sql('target = 0.30 AND tdte = 30', 'universe'))
    tr, ho = bucket(db, 'sp500'), bucket(db, 'other')
    order = ['drop', 'note only', 'act']
    verdict = ho[0] if ho[0] == tr[0] or ho[0] != 'act' else min(ho[0], tr[0], key=order.index)
    print(f'\nBUCKETS: HOLDOUT {ho[0]} (at risk {ho[1]:.2f}%, cost {ho[2]:.1f}% of premium); '
          f'TRAIN {tr[0]} (at risk {tr[1]:.2f}%, cost {tr[2]:.1f}%). VERDICT: {verdict}', flush=True)
    q(db, 'All four screener cells by universe (descriptive except the primary)',
      cell_sql('true', 'universe, target, tdte'))
    q(db, 'The 7 holdings (descriptive), all cells pooled', cell_sql(f'ticker IN {HOLDINGS}', 'ticker'))


def report(db):
    q(db, 'Sample: calls picked per universe and cell; dropped for a split in life', """
    SELECT universe, target, tdte, count(*) AS calls, round(avg(dte), 1) AS avg_dte, round(avg(delta), 3) AS avg_delta,
      round(100 * avg(close / spot), 2) AS prem_pct_spot
    FROM trades GROUP BY ALL ORDER BY ALL""")
    headline(db)
    q(db, 'HOLDOUT by security type (descriptive, primary cell)', """
    SELECT coalesce(m.quote_type, '?') AS quote_type, count(*) calls,
      round(100 * avg((r.ex_date IS NOT NULL)::INT), 1) AS exdiv_in_life_pct,
      round(100 * avg(coalesce(r.at_risk, false)::INT) FILTER (WHERE r.ex_date IS NOT NULL), 2) AS at_risk_pct,
      round(100 * avg(r.cost / r.close) FILTER (WHERE r.at_risk), 1) AS cost_pct_premium
    FROM risk r LEFT JOIN lake.security_master m ON m.symbol = r.ticker
    WHERE r.universe = 'other' AND r.target = 0.30 AND r.tdte = 30 GROUP BY ALL ORDER BY 2 DESC""")
    q(db, 'At-risk calls by dividend yield of the payment (dividend / spot at entry), primary cell, both universes', """
    SELECT universe, CASE WHEN dividend / spot < 0.0025 THEN '1 <0.25%' WHEN dividend / spot < 0.005 THEN '2 0.25-0.5%'
                          WHEN dividend / spot < 0.01 THEN '3 0.5-1%' ELSE '4 >=1%' END AS div_bucket,
      count(*) n_exdiv, round(100 * avg(itm_pre::INT), 1) itm_pct, round(100 * avg(coalesce(at_risk, false)::INT), 2) AS at_risk_pct,
      round(100 * avg(cost / close) FILTER (WHERE at_risk), 1) AS cost_pct_premium
    FROM risk WHERE target = 0.30 AND tdte = 30 AND ex_date IS NOT NULL GROUP BY ALL ORDER BY ALL""")
    q(db, 'Largest costs (sanity: dividend vs extrinsic, stale call prints?)', """
    SELECT universe, ticker, contract, d, ex_date, pre_ex, strike, round(spot_pre, 2) spot_pre, call_pre,
      round(extrinsic_pre, 3) extrinsic, dividend, round(100 * cost / close, 0) cost_pct_premium
    FROM risk WHERE at_risk AND target = 0.30 AND tdte = 30 ORDER BY cost / close DESC LIMIT 10""")
    q(db, 'Negative extrinsic on pre_ex (call last trade below intrinsic: stale print), share of ITM calls with a bar', """
    SELECT universe, count(*) FILTER (WHERE itm_pre AND has_bar_pre) AS itm_with_bar,
      round(100 * avg((extrinsic_pre < 0)::INT) FILTER (WHERE itm_pre AND has_bar_pre), 1) AS neg_extrinsic_pct
    FROM risk WHERE ex_date IS NOT NULL GROUP BY ALL ORDER BY ALL""")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for expiries (default: the published run)')
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--memory', default='6GB', help='DuckDB memory_limit (default 6GB)')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    try:
        P.snapshot(db)
        P.run_sql_file(db, HERE / 'build.sql', a.as_of)
        if a.headline:
            headline(db)
        else:
            report(db)
    finally:
        db.close()


if __name__ == '__main__':
    main()
