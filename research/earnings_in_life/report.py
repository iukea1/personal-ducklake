"""Earnings inside a short option's life: build the trades and print every statistic (read-only).

    .venv/bin/python research/earnings_in_life/report.py                 # full report (~1-2 min)
    .venv/bin/python research/earnings_in_life/report.py --headline      # only the numbers README.md quotes
    .venv/bin/python research/earnings_in_life/report.py --as-of 2026-12-03

Runs the shared trade harness research/premium_iv_filters/build.sql, then build.sql here. Read-only, sandboxed
(research/_lake.py -> lakekit.reader.open); TEMP tables only. Plan, results, caveats: README.md here.
"""
import argparse
import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect  # noqa: E402

HERE = Path(__file__).resolve().parent
HARNESS = HERE.parent / 'premium_iv_filters'
_spec = importlib.util.spec_from_file_location('premium_report', HARNESS / 'report.py')
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)
diff_sql, q = P.diff_sql, P.q

REAL = "CASE WHEN in_life THEN 'top' ELSE 'bot' END"
PLACEBO = "CASE WHEN in_life THEN NULL WHEN fake_in_life THEN 'top' ELSE 'bot' END"


def mech_sql(where):
    return f"""
WITH x AS (SELECT *, date_trunc('month', pre) AS m FROM straddle WHERE {where} AND c_post IS NOT NULL AND p_post IS NOT NULL
           AND realized_move IS NOT NULL),
a AS (SELECT win, avg(short_straddle_ret) AS mu, count(*) AS n FROM x GROUP BY win),
cm AS (SELECT win, m, sum(short_straddle_ret - a.mu) AS s FROM x JOIN a USING (win) GROUP BY ALL),
se AS (SELECT win, count(*) AS g, sqrt(count(*) / (count(*) - 1) * sum(s * s)) / any_value(a.n) AS se
       FROM cm JOIN a USING (win) GROUP BY win)
SELECT x.win, count(*) AS events, count(DISTINCT x.ticker) AS tickers,
  round(100 * median(implied_move), 2) AS implied_med_pct, round(100 * median(realized_move), 2) AS realized_med_pct,
  round(avg(realized_move) / avg(implied_move), 3) AS realized_over_implied,
  round(100 * avg((realized_move > implied_move)::INT), 1) AS pct_move_beats_implied,
  round(10000 * avg(short_straddle_ret + (0.03 * (c_pre + p_pre) + 0.03 * (c_post + p_post) + 0.026) / spot), 1) AS gross_bp,
  round(10000 * any_value(a.mu), 1) AS short_straddle_bp, round(any_value(a.mu) / any_value(se.se), 2) AS t_month,
  round(100 * avg((short_straddle_ret > 0)::INT), 1) AS win_pct, round(10000 * min(short_straddle_ret), 0) AS worst_bp,
  round(avg(expiration - reaction_session), 1) AS avg_days_to_exp
FROM x JOIN a USING (win) JOIN se USING (win) GROUP BY x.win ORDER BY x.win"""


def headline(db):
    for win in ('HOLDOUT', 'TRAIN'):
        q(db, f'{win}: in-life minus other trades, capture within ticker (capture_dm), 0.30 delta',
          diff_sql('et', f"win = '{win}' AND target = 0.30", REAL, val='capture_dm'))
        q(db, f'{win} control: raw capture (no ticker demeaning)',
          diff_sql('et', f"win = '{win}' AND target = 0.30", REAL, val='capture'))
        q(db, f'{win} placebo: fake reaction 32 sessions later in life vs neither (real in-life trades excluded)',
          diff_sql('et', f"win = '{win}' AND target = 0.30", PLACEBO, val='capture_dm'))
    q(db, 'Mechanism: ATM straddle over the report (pre close -> reaction close), short side, net of costs',
      mech_sql('win IS NOT NULL'))


def report(db):
    q(db, 'Sample: trades with earnings coverage, share with a report in life, premium richness (0.30 delta)', """
    SELECT win, kind, count(*) AS trades, count(DISTINCT ticker) AS tickers, round(100 * avg(in_life::INT), 1) AS pct_in_life,
      round(100 * avg(premium / spot) FILTER (WHERE in_life), 2) AS prem_pct_spot_in_life,
      round(100 * avg(premium / spot) FILTER (WHERE NOT in_life), 2) AS prem_pct_spot_other,
      round(100 * avg(opt_iv) FILTER (WHERE in_life), 1) AS iv_in_life, round(100 * avg(opt_iv) FILTER (WHERE NOT in_life), 1) AS iv_other,
      (SELECT count(*) FROM trades t WHERE t.win = et.win AND t.kind = et.kind AND t.target = 0.30 AND t.earn_cov = 0) AS dropped_no_coverage
    FROM et WHERE target = 0.30 GROUP BY ALL ORDER BY ALL""")
    headline(db)
    q(db, 'Mean capture by group (0.30 delta): in life / other, both windows', """
    SELECT win, kind, in_life, count(*) n, round(100 * avg(capture), 1) AS capture_pct, round(100 * median(capture), 1) AS med_pct,
      round(100 * avg((capture > 0)::INT), 1) AS win_pct, round(10000 * avg(ret_notional), 1) AS ret_notional_bp,
      round(100 * min(capture), 0) AS worst_pct
    FROM et WHERE target = 0.30 GROUP BY ALL ORDER BY ALL""")
    q(db, 'TRAIN robustness: 0.20 delta, within ticker',
      diff_sql('et', "win = 'TRAIN' AND target = 0.20", REAL, val='capture_dm'))
    q(db, 'HOLDOUT (descriptive): P&L per notional within ticker (bp of strike for puts, spot for calls)',
      diff_sql('et', "win = 'HOLDOUT' AND target = 0.30", REAL, val='100 * ret_notional_dm'))
    q(db, 'Mechanism by timing (both windows)', """
    SELECT win, timing, count(*) n, round(100 * median(implied_move), 2) implied_med_pct,
      round(100 * median(realized_move), 2) realized_med_pct, round(avg(realized_move) / avg(implied_move), 3) AS realized_over_implied,
      round(10000 * avg(short_straddle_ret), 1) AS short_straddle_bp
    FROM straddle WHERE win IS NOT NULL AND c_post IS NOT NULL AND p_post IS NOT NULL AND realized_move IS NOT NULL
    GROUP BY ALL ORDER BY ALL""")
    q(db, 'Sanity: largest realized moves vs implied (check for splits or bad prints)', """
    SELECT ticker, pre, reaction_session, timing, round(spot, 2) spot, round(close_pre, 2) close_pre, round(close_react, 2) close_react,
      round(100 * implied_move, 1) implied_pct, round(100 * realized_move, 1) realized_pct, round(10000 * short_straddle_ret, 0) straddle_bp
    FROM straddle WHERE win IS NOT NULL AND realized_move IS NOT NULL ORDER BY realized_move DESC LIMIT 8""")
    q(db, 'Sanity: spot in greeks vs prices close on pre (should match)', """
    SELECT count(*) n, sum((abs(spot / close_pre - 1) > 0.001)::INT) AS mismatched FROM straddle WHERE close_pre IS NOT NULL""")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for exits (default: the published run)')
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--memory', default='6GB', help='DuckDB memory_limit (default 6GB)')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    try:
        P.snapshot(db)
        P.run_sql_file(db, HARNESS / 'build.sql', a.as_of)
        P.run_sql_file(db, HERE / 'build.sql', a.as_of)
        if a.headline:
            headline(db)
        else:
            report(db)
    finally:
        db.close()


if __name__ == '__main__':
    main()
