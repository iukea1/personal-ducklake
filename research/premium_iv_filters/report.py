"""IV filters for the premium screener: build the short-option trades and print every statistic (read-only).

    .venv/bin/python research/premium_iv_filters/report.py                 # full report (~1-2 min)
    .venv/bin/python research/premium_iv_filters/report.py --headline      # only the numbers README.md quotes
    .venv/bin/python research/premium_iv_filters/report.py --as-of 2026-12-03

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py -> lakekit.reader.open). build.sql creates TEMP
tables in the connection's in-memory DuckDB. Plan, results and caveats: README.md; index: docs/RESEARCH.md.
The pick (the feature run on HOLDOUT) is fixed in PICK below: it was chosen on TRAIN by the rule in README.md.
"""
import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect, show  # noqa: E402

HERE = Path(__file__).resolve().parent
PICK = 'iv30'      # primary pick: largest min(t_P, t_C) on TRAIN (PLAN.md); runs on HOLDOUT under the original bars
S2 = 'iv_pct_252'  # secondary kind-specific test added after TRAIN, before HOLDOUT (PLAN.md amendment)


def snapshot(db):
    """Print the lake snapshot the run read (there is no pin: a refresh between runs can move numbers)."""
    sid, ts = db.execute("SELECT max(snapshot_id), max(snapshot_time) FROM ducklake_snapshots('lake')").fetchall()[0]
    print(f'lake snapshot {sid} ({ts})', flush=True)


def run_sql_file(db, path, as_of):
    sql = Path(path).read_text().replace('{AS_OF}', as_of)
    for stmt in sql.split(';\n'):
        if all(not ln.strip() or ln.strip().startswith('--') for ln in stmt.splitlines()):
            continue
        name = [ln for ln in stmt.splitlines() if 'TEMP TABLE' in ln][0].split('TEMP TABLE')[1].split()[0]
        t = time.time()
        db.execute(stmt)
        n = db.execute(f'SELECT count(*) FROM {name}').fetchall()[0][0]
        print(f'{name}: {n} rows ({time.time() - t:.1f}s)', flush=True)


def diff_sql(src, where, grp, val='capture', by='kind'):
    """Mean of `val` in group 'top' minus group 'bot' per `by`, t clustered by entry month (influence functions)."""
    return f"""
WITH x AS (SELECT {by} AS k, ev_month, {grp} AS g, {val} AS v FROM {src} WHERE {where}),
x2 AS (SELECT * FROM x WHERE g IS NOT NULL AND v IS NOT NULL),
m AS (SELECT k, g, avg(v) AS m, count(*) AS n, median(v) AS med FROM x2 GROUP BY ALL),
psi AS (SELECT x2.k, x2.ev_month, sum(CASE WHEN x2.g = 'top' THEN (x2.v - m.m) / m.n ELSE -(x2.v - m.m) / m.n END) AS s
        FROM x2 JOIN m USING (k, g) GROUP BY ALL),
se AS (SELECT k, count(*) AS months, sqrt(count(*) / (count(*) - 1) * sum(s * s)) AS se FROM psi GROUP BY k)
SELECT se.k AS grp, t.n AS n_top, b.n AS n_bot, round(100 * t.m, 1) AS top_pct,
  round(100 * b.m, 1) AS bot_pct, round(100 * (t.m - b.m), 1) AS diff_pp, round((t.m - b.m) / se.se, 2) AS t_month,
  se.months, round(100 * t.med, 1) AS top_med_pct, round(100 * b.med, 1) AS bot_med_pct
FROM se JOIN m t ON t.k = se.k AND t.g = 'top' JOIN m b ON b.k = se.k AND b.g = 'bot' ORDER BY 1"""


def tercile(src):
    return f"""(SELECT CASE WHEN {src}.fval >= c.q2 THEN 'top' WHEN {src}.fval <= c.q1 THEN 'bot' END FROM cuts c
        WHERE c.target = {src}.target AND c.kind = {src}.kind AND c.feature = {src}.feature)"""


def mean_sql(where, by):
    return f"""
WITH x AS (SELECT {by}, ev_month, capture AS v, ret_notional AS rn FROM trades WHERE {where}),
m AS (SELECT {by}, avg(v) AS m, count(*) AS n FROM x GROUP BY ALL),
cm AS (SELECT {by}, ev_month, sum(v - m.m) AS s FROM x JOIN m USING ({by}) GROUP BY ALL),
sm AS (SELECT {by}, count(*) AS g, sum(s * s) AS ss FROM cm GROUP BY ALL)
SELECT {by}, m.n, round(100 * m.m, 1) AS capture_pct, round(100 * median(x.v), 1) AS capture_med_pct,
  round(m.m / (sqrt(any_value(sm.g) / (any_value(sm.g) - 1) * any_value(sm.ss)) / m.n), 2) AS t_month,
  round(100 * avg((x.v > 0)::INT), 1) AS win_pct, round(100 * min(x.v), 0) AS worst_capture_pct,
  round(10000 * avg(x.rn), 1) AS ret_notional_bp, round(10000 * min(x.rn), 0) AS worst_ret_notional_bp
FROM x JOIN m USING ({by}) JOIN sm USING ({by}) GROUP BY {by}, m.n, m.m ORDER BY ALL"""


def q(db, title, sql):
    print(f'\n### {title}', flush=True)
    show(db, sql, maxrows=200)


def train_selection(db):
    q(db, 'TRAIN selection: top - bottom tercile capture per feature and kind (0.30 delta)',
      diff_sql('feat_long', "win = 'TRAIN' AND target = 0.30", tercile('feat_long'), by="feature || ' ' || kind"))


def headline(db):
    q(db, 'Unfiltered rule: mean capture (net P&L / premium) and P&L per notional by window and kind (0.30 delta)',
      mean_sql('target = 0.30', 'win, kind'))
    train_selection(db)
    for feat in (PICK, S2):
        w = f"target = 0.30 AND feature = '{feat}'"
        for win in ('HOLDOUT', 'TRAIN'):
            q(db, f'{win}: {feat}, top - bottom tercile capture (TRAIN cutpoints)',
              diff_sql('feat_long', f"win = '{win}' AND {w}", tercile('feat_long')))
            q(db, f'{win} placebo: same stock, feature from a random other entry week',
              diff_sql('feat_placebo', f"win = '{win}' AND {w}", tercile('feat_placebo')))
            q(db, f'{win}: within-week demeaned (cross-section only)',
              diff_sql('feat_long', f"win = '{win}' AND {w}", tercile('feat_long'), val='capture_wk'))


def report(db):
    q(db, 'Sample: trades per window, kind, target; dropped for split in life / no exit bar', """
    SELECT a.win, a.kind, a.target, count(*) AS picked, sum(a.split_in_life::INT) AS split_in_life,
      sum((a.exit_bar IS NULL OR a.exit_bar < a.expiration - 5)::INT) AS no_exit_bar,
      (SELECT count(*) FROM trades t WHERE t.win = a.win AND t.kind = a.kind AND t.target = a.target) AS kept,
      count(DISTINCT a.ticker) AS tickers, round(avg(a.dte), 1) AS avg_dte, round(avg(abs(a.delta)), 3) AS avg_abs_delta,
      round(100 * avg(a.premium / a.spot), 2) AS avg_prem_pct_spot
    FROM trades_all a GROUP BY ALL ORDER BY ALL""")
    q(db, 'Tercile cutpoints (TRAIN, 0.30 delta)', 'SELECT * FROM cuts WHERE target = 0.30 ORDER BY feature, kind')
    headline(db)
    for feat in (PICK, S2):
        w = f"target = 0.30 AND feature = '{feat}'"
        q(db, f'HOLDOUT: {feat}, mean capture by tercile (all three)', f"""
        SELECT kind, {tercile('feat_long')} AS terc, count(*) n, round(100 * avg(capture), 1) AS capture_pct,
          round(100 * median(capture), 1) AS med_pct, round(10000 * avg(ret_notional), 1) AS ret_notional_bp,
          round(100 * min(capture), 0) AS worst_pct
        FROM feat_long WHERE win = 'HOLDOUT' AND {w} GROUP BY ALL ORDER BY ALL""")
        q(db, f'TRAIN robustness: {feat} at 0.20 delta',
          diff_sql('feat_long', f"win = 'TRAIN' AND target = 0.20 AND feature = '{feat}'", tercile('feat_long')))
        q(db, f'TRAIN robustness: {feat}, earnings-free trades only',
          diff_sql('feat_long', f"win = 'TRAIN' AND {w} AND NOT in_life", tercile('feat_long')))
        q(db, f'HOLDOUT (descriptive, not the verdict): {feat}, earnings-free trades only',
          diff_sql('feat_long', f"win = 'HOLDOUT' AND {w} AND NOT in_life", tercile('feat_long')))
        q(db, f'HOLDOUT (descriptive): {feat}, P&L per notional (bp of strike for puts, spot for calls)',
          diff_sql('feat_long', f"win = 'HOLDOUT' AND {w}", tercile('feat_long'), val='100 * ret_notional'))
    q(db, 'Worst months (unfiltered, 0.30 delta): mean capture by entry month, 5 lowest per kind', """
    SELECT * FROM (SELECT kind, ev_month, win, count(*) n, round(100 * avg(capture), 1) capture_pct,
                   row_number() OVER (PARTITION BY kind ORDER BY avg(capture)) r
                   FROM trades WHERE target = 0.30 GROUP BY kind, ev_month, win) WHERE r <= 5 ORDER BY kind, r""")


def sanity(db):
    q(db, 'Sanity: worst 10 trades by capture (0.30 delta): check for unrecorded splits or bad prints', """
    SELECT win, ticker, contract, d, kind, strike, round(spot, 2) spot, premium, round(s_exp, 2) s_exp, exit_bar,
      round(100 * capture, 0) capture_pct, round(100 * s_exp / spot - 100, 1) AS move_pct
    FROM trades WHERE target = 0.30 ORDER BY capture LIMIT 10""")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for exits (default: the published run)')
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--train-only', action='store_true', help='print the TRAIN selection only (no HOLDOUT)')
    ap.add_argument('--memory', default='6GB', help='DuckDB memory_limit (default 6GB)')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    try:
        snapshot(db)
        run_sql_file(db, HERE / 'build.sql', a.as_of)
        if a.train_only:
            train_selection(db)
        elif a.headline:
            headline(db)
        else:
            report(db)
            sanity(db)
    finally:
        db.close()


if __name__ == '__main__':
    main()
