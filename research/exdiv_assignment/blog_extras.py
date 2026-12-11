"""Descriptive extras for the Ledgerlight blog post on covered calls and ex-dividend dates (read-only).

    .venv/bin/python research/exdiv_assignment/blog_extras.py [--as-of 2026-12-03]

Runs build.sql like report.py, then prints, for the primary cell (|delta| ~0.30, ~30 DTE), how the at-risk share of
in-the-money calls (with a bar on the session before the ex-date) moves with depth in the money and with the days left
after the ex-date, plus the per-contract dollar cost. Descriptive only: no verdict rides on these tables.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import report as R  # noqa: E402  (same folder)
from research._lake import connect  # noqa: E402

P, q = R.P, R.q
BASE = "FROM risk WHERE target = 0.30 AND tdte = 30 AND ex_date IS NOT NULL"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03')
    a = ap.parse_args()
    db = connect('6GB')
    try:
        P.snapshot(db)
        P.run_sql_file(db, R.HERE / 'build.sql', a.as_of)
        q(db, 'Funnel, both universes pooled (primary cell)', """
        SELECT count(*) AS calls,
          round(100 * avg((ex_date IS NOT NULL)::INT), 1) AS exdiv_in_life_pct,
          round(100 * avg(itm_pre::INT) FILTER (WHERE ex_date IS NOT NULL), 1) AS itm_pre_pct,
          round(100 * avg(coalesce(at_risk, false)::INT) FILTER (WHERE ex_date IS NOT NULL), 2) AS at_risk_pct,
          round(100 * avg((at_risk AND extrinsic_pre >= 0)::INT) FILTER (WHERE ex_date IS NOT NULL), 2) AS at_risk_no_stale_pct,
          round(100 * sum(coalesce(cost, 0)) / sum(close), 2) AS drag_pct_all_premium
        FROM risk WHERE target = 0.30 AND tdte = 30""")
        q(db, 'ITM calls with a bar on the session before the ex-date: at-risk share by depth (spot / strike - 1)', f"""
        SELECT CASE WHEN spot_pre / strike - 1 < 0.02 THEN '1 0-2%' WHEN spot_pre / strike - 1 < 0.05 THEN '2 2-5%'
                    WHEN spot_pre / strike - 1 < 0.10 THEN '3 5-10%' ELSE '4 >=10%' END AS depth,
          count(*) AS itm_calls,
          round(100 * avg(at_risk::INT), 1) AS at_risk_pct,
          round(100 * avg(at_risk::INT) FILTER (WHERE extrinsic_pre >= 0), 1) AS at_risk_no_stale_pct
        {BASE} AND itm_pre AND has_bar_pre GROUP BY ALL ORDER BY ALL""")
        q(db, 'Same ITM calls: at-risk share by calendar days left after the ex-date (expiration - ex_date)', f"""
        SELECT CASE WHEN expiration - ex_date <= 3 THEN '1 0-3' WHEN expiration - ex_date <= 10 THEN '2 4-10'
                    WHEN expiration - ex_date <= 20 THEN '3 11-20' ELSE '4 21+' END AS days_left,
          count(*) AS itm_calls,
          round(100 * avg(at_risk::INT), 1) AS at_risk_pct,
          round(100 * avg(at_risk::INT) FILTER (WHERE extrinsic_pre >= 0), 1) AS at_risk_no_stale_pct
        {BASE} AND itm_pre AND has_bar_pre GROUP BY ALL ORDER BY ALL""")
        q(db, 'ITM with a bar, overall at-risk share by universe', f"""
        SELECT universe, count(*) AS itm_calls, round(100 * avg(at_risk::INT), 1) AS at_risk_pct,
          round(100 * avg(at_risk::INT) FILTER (WHERE extrinsic_pre >= 0), 1) AS at_risk_no_stale_pct
        {BASE} AND itm_pre AND has_bar_pre GROUP BY ROLLUP (universe) ORDER BY ALL""")
        q(db, 'Per-contract dollars (x100 shares) for at-risk calls, operating companies vs all (primary cell)', f"""
        SELECT universe, count(*) AS n,
          round(median(100 * dividend), 0) AS median_dividend_usd, round(median(100 * cost), 0) AS median_cost_usd,
          round(median(100 * close), 0) AS median_premium_usd
        {BASE} AND at_risk GROUP BY ROLLUP (universe) ORDER BY ALL""")
        q(db, 'Cost sensitivity: time value forgone measured on the ex-date (after the drop) instead of the day before', f"""
        WITH c AS (
          SELECT r.universe, r.dividend, r.close, r.cost,
            r.dividend - greatest(ox.close - greatest(sx.close - r.strike, 0), 0) AS cost_alt
          FROM risk r
          JOIN obs ox ON ox.contract = r.contract AND ox.trade_date = r.ex_date
          JOIN px sx ON sx.ticker = r.ticker AND sx.trade_date = r.ex_date
          WHERE r.target = 0.30 AND r.tdte = 30 AND r.at_risk)
        SELECT universe, count(*) AS n, round(median(100 * cost), 0) AS median_cost_usd,
          round(median(100 * cost_alt), 0) AS median_cost_alt_usd,
          round(100 * median(cost / close), 1) AS median_cost_pct_premium,
          round(100 * median(cost_alt / close), 1) AS median_cost_alt_pct_premium
        FROM c GROUP BY ROLLUP (universe) ORDER BY ALL""")
        q(db, 'At-risk calls by security type (both universes): median cost % premium, share with dividend > premium', f"""
        SELECT coalesce(m.quote_type, '?') AS quote_type, count(*) AS n,
          round(100 * median(r.cost / r.close), 1) AS median_cost_pct_premium,
          round(100 * avg((r.dividend > r.close)::INT), 1) AS div_gt_premium_pct
        FROM risk r LEFT JOIN lake.security_master m ON m.symbol = r.ticker
        WHERE r.target = 0.30 AND r.tdte = 30 AND r.at_risk GROUP BY ALL ORDER BY 2 DESC""")
        q(db, 'Ordinary dividends only: at-risk share when ex-dates carrying a special are dropped', f"""
        WITH sp AS (SELECT DISTINCT symbol AS ticker, ex_date FROM lake.dividends_clean
                    WHERE status = 'applied' AND dividend_type = 'special')
        SELECT universe, count(*) AS n_exdiv,
          round(100 * avg(coalesce(at_risk, false)::INT), 2) AS at_risk_pct,
          round(100 * avg((at_risk AND extrinsic_pre >= 0)::INT), 2) AS at_risk_no_stale_pct
        {BASE} AND (ticker, ex_date) NOT IN (SELECT (ticker, ex_date) FROM sp) GROUP BY ALL ORDER BY ALL""")
    finally:
        db.close()


if __name__ == '__main__':
    main()
