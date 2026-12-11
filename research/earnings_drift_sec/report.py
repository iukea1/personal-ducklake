"""Post-earnings drift on SEC 8-K dates: build the event table and print the report (read-only).

    .venv/bin/python research/earnings_drift_sec/report.py --train-only   # TRAIN (2016-2020) only: run before HOLDOUT
    .venv/bin/python research/earnings_drift_sec/report.py --headline     # headline tables, both windows
    .venv/bin/python research/earnings_drift_sec/report.py                # every table + writes summary.csv

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py). build.sql creates TEMP tables in the in-memory
DuckDB; every statistic is SQL over TEMP `results` / `cal`. Plan: PLAN.md; results: README.md; index:
docs/RESEARCH.md.
"""
import argparse
import csv
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect, show  # noqa: E402

HERE = Path(__file__).resolve().parent
db = None

# Contrasts: name -> [(src, quintile, sign)]. Value = sum(sign * mean of that group).
CONTRASTS = {
    'LS_Q5_minus_Q1': [('event', 5, 1), ('event', 1, -1)],
    'long_Q5': [('event', 5, 1)],
    'short_Q1': [('event', 1, -1)],
    'placebo_LS': [('placebo', 5, 1), ('placebo', 1, -1)],
    'LS_minus_placebo_LS': [('event', 5, 1), ('event', 1, -1), ('placebo', 5, -1), ('placebo', 1, 1)],
}


def build(as_of):
    sql = (HERE / 'build.sql').read_text().replace('{AS_OF}', as_of)
    for stmt in sql.split(';\n'):
        if all(not ln.strip() or ln.strip().startswith('--') for ln in stmt.splitlines()):
            continue
        name = [ln for ln in stmt.splitlines() if 'TEMP TABLE' in ln][0].split('TEMP TABLE')[1].split()[0]
        t = time.time()
        db.execute(stmt)
        n = db.execute(f'SELECT count(*) FROM {name}').fetchall()[0][0]
        print(f'{name}: {n} rows ({time.time() - t:.1f}s)', flush=True)


def q(title, sql):
    print(f'\n### {title}', flush=True)
    return show(db, sql, maxrows=300)


def contrast_sql(where, val='abn'):
    """Each contrast's value with cluster-robust t by event month and by year: influence psi_i = sign (v_i - m_g) / n_g,
    SE = sqrt(G/(G-1) * sum_c (sum_{i in c} psi_i)^2). Covariance between groups in the same cluster is kept."""
    spec = ' UNION ALL '.join(f"SELECT '{c}' AS contrast, '{s}' AS src, {qq} AS q, {sg} AS sign"
                              for c, groups in CONTRASTS.items() for s, qq, sg in groups)
    order = list(CONTRASTS)
    return f"""
WITH spec AS ({spec}),
x AS (SELECT split, h, src, q, ev_month, ev_year, {val} AS v FROM results WHERE {where} AND {val} IS NOT NULL),
g AS (SELECT split, h, src, q, avg(v) m, count(*) n FROM x GROUP BY ALL),
val AS (SELECT s.contrast, g.split, g.h, sum(s.sign * g.m) AS est,
               sum(g.n) FILTER (WHERE s.src = 'event') AS n_event, sum(g.n) FILTER (WHERE s.src = 'placebo') AS n_placebo
        FROM spec s JOIN g USING (src, q) GROUP BY ALL),
psi AS (SELECT s.contrast, x.split, x.h, x.ev_month, x.ev_year, s.sign * (x.v - g.m) / g.n AS p
        FROM spec s JOIN x USING (src, q) JOIN g USING (split, h, src, q)),
cm AS (SELECT contrast, split, h, ev_month, sum(p) s FROM psi GROUP BY ALL),
cy AS (SELECT contrast, split, h, ev_year, sum(p) s FROM psi GROUP BY ALL),
sm AS (SELECT contrast, split, h, sqrt(count(*) / (count(*) - 1) * sum(s*s)) se FROM cm GROUP BY ALL),
sy AS (SELECT contrast, split, h, sqrt(count(*) / (count(*) - 1) * sum(s*s)) se FROM cy GROUP BY ALL)
SELECT v.split, v.h, v.contrast, v.n_event, v.n_placebo, round(100*v.est, 2) AS pct,
       round(v.est / sm.se, 2) AS t_month, round(v.est / sy.se, 2) AS t_year
FROM val v JOIN sm USING (contrast, split, h) JOIN sy USING (contrast, split, h)
ORDER BY v.split DESC, v.h DESC, list_position({order}, v.contrast)"""


def main():
    global db
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for exits')
    ap.add_argument('--train-only', action='store_true', help='restrict every table to TRAIN (2016-2020)')
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--memory', default='8GB')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    where = "split = 'TRAIN'" if a.train_only else 'true'
    try:
        build(a.as_of)
        rows = q('HEADLINE: drift after the reaction session, abnormal vs SPY (pct), entry = close of reaction + 1',
                 contrast_sql(where))
        cal = q('HEADLINE: calendar-time Q5 − Q1 (60-session holding, equal weight, daily abnormal vs SPY), by month',
                f"""
            WITH d AS (SELECT split, trade_date, avg(abn_day) FILTER (WHERE q = 5) - avg(abn_day) FILTER (WHERE q = 1) AS ls
                       FROM cal WHERE {where} GROUP BY ALL HAVING count(*) = 2),
            m AS (SELECT split, date_trunc('month', trade_date) mo, sum(ls) ls FROM d GROUP BY ALL)
            SELECT split, count(*) AS n_months, round(100*avg(ls), 3) AS mean_month_pct,
              round(avg(ls) / (stddev_samp(ls) / sqrt(count(*))), 2) AS t_months,
              round(100*avg((ls > 0)::INT), 1) AS pct_months_pos, round(100*min(ls), 2) AS worst_month_pct
            FROM m GROUP BY 1 ORDER BY 1 DESC""")
        if not a.headline:
            q('Sample: releases, universe, ranked, by split', f"""
            SELECT split, src, count(*) FILTER (WHERE h = 60) n_60, count(DISTINCT symbol) symbols,
              count(*) FILTER (WHERE h = 60 AND delisted) delisted_60, min(reaction_session) first, max(reaction_session) last
            FROM results WHERE {where} GROUP BY ALL ORDER BY 1 DESC, 2""")
            q('Mean abnormal by quintile (events), with the mean reaction', f"""
            SELECT split, h, q, count(*) n, round(100*avg(r_abn), 2) react_pct, round(100*avg(abn), 2) drift_pct,
              round(100*median(abn), 2) median_drift_pct
            FROM results WHERE src = 'event' AND {where} GROUP BY ALL ORDER BY 1 DESC, 2 DESC, 3""")
            q('Raw close_tr check', contrast_sql(where, 'abn_raw'))
            q('L/S by year, 60 sessions (stability)', f"""
            SELECT ev_year, round(100*(avg(abn) FILTER (WHERE q = 5) - avg(abn) FILTER (WHERE q = 1)), 2) ls_pct,
              round(100*(avg(abn) FILTER (WHERE q = 5)), 2) q5_pct, round(100*(avg(abn) FILTER (WHERE q = 1)), 2) q1_pct,
              count(*) FILTER (WHERE q IN (1, 5)) n
            FROM results WHERE src = 'event' AND h = 60 AND {where} GROUP BY 1 ORDER BY 1""")
            if not a.train_only:
                out = HERE / 'summary.csv'
                with open(out, 'w', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(['split', 'h', 'contrast', 'n_event', 'n_placebo', 'pct', 't_month', 't_year'])
                    w.writerows(rows)
                    for r in cal:
                        w.writerow([r[0], 60, 'calendar_time_LS_month', r[1], '', r[2], r[3], ''])
                print(f'\nwrote {out.relative_to(HERE.parents[1])}')
    finally:
        db.close()


if __name__ == '__main__':
    main()
