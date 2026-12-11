"""Insider buys by role and 10b5-1 plan: build the event table and print the report (read-only).

    .venv/bin/python research/insider_roles/report.py --train-only     # TRAIN issuers only (run before HOLDOUT)
    .venv/bin/python research/insider_roles/report.py --headline       # headline tables, both splits
    .venv/bin/python research/insider_roles/report.py                  # every table + writes summary.csv

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py). build.sql creates TEMP tables in the in-memory
DuckDB; every statistic is SQL over TEMP `results`. Plan: PLAN.md; results: README.md; index: docs/RESEARCH.md.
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
KINDS = ['od_nonplan', 'ceo_cfo', 'other_officer', 'director', 'ten_pct', 'od_plan', 'od_nonplan_2023',
         'od_nonplan_250k']
db = None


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


def diff_sql(where, val='abn'):
    """Event mean − same-kind placebo mean per (split, kind, h): month-clustered SEs combined, plus the event mean's
    year-clustered t and the placebo-difference t using year clusters."""
    return f"""
WITH base AS (SELECT src, split, kind, h, ev_month, ev_year, {val} AS v FROM results WHERE passes AND {where} AND {val} IS NOT NULL),
k AS (SELECT src, split, kind, h, avg(v) m, count(*) n FROM base GROUP BY ALL),
cm AS (SELECT b.src, b.split, b.kind, b.h, b.ev_month, sum(b.v - k.m) s FROM base b JOIN k USING (src, split, kind, h) GROUP BY ALL),
cy AS (SELECT b.src, b.split, b.kind, b.h, b.ev_year, sum(b.v - k.m) s FROM base b JOIN k USING (src, split, kind, h) GROUP BY ALL),
sm AS (SELECT src, split, kind, h, count(*) g, sum(s*s) ss FROM cm GROUP BY ALL),
sy AS (SELECT src, split, kind, h, count(*) g, sum(s*s) ss FROM cy GROUP BY ALL),
se AS (SELECT k.*, sqrt(sm.g / (sm.g - 1) * sm.ss) / k.n AS se_m, sqrt(sy.g / (sy.g - 1) * sy.ss) / k.n AS se_y
       FROM k JOIN sm USING (src, split, kind, h) JOIN sy USING (src, split, kind, h))
SELECT a.split, a.kind, a.h, a.n, round(100*a.m, 2) AS event_pct, round(a.m / a.se_y, 2) AS t_year_event,
  p.n AS n_placebo, round(100*p.m, 2) AS placebo_pct, round(100*(a.m - p.m), 2) AS diff_pct,
  round((a.m - p.m) / sqrt(a.se_m*a.se_m + p.se_m*p.se_m), 2) AS t_diff_month,
  round((a.m - p.m) / sqrt(a.se_y*a.se_y + p.se_y*p.se_y), 2) AS t_diff_year
FROM se a JOIN se p ON p.src = 'placebo' AND p.split = a.split AND p.kind = a.kind AND p.h = a.h
WHERE a.src = 'event'
ORDER BY a.split DESC, list_position({KINDS}, a.kind), a.h"""


def gap_sql(where):
    return f"""
SELECT split, kind, src, count(*) n, round(100*avg(abn_gap), 2) AS gap_pct,
  round(avg(abn_gap) / (stddev_samp(abn_gap) / sqrt(count(*))), 2) AS t_iid
FROM results WHERE passes AND h = 21 AND {where} AND abn_gap IS NOT NULL
GROUP BY split, kind, src ORDER BY split DESC, list_position({KINDS}, kind), src"""


def main():
    global db
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for exits')
    ap.add_argument('--train-only', action='store_true', help="restrict every table to TRAIN issuers")
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--memory', default='8GB')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    where = "split = 'TRAIN'" if a.train_only else 'true'
    try:
        build(a.as_of)
        rows = q('HEADLINE: event − same-stock placebo, abnormal vs SPY, entry = close of the session after filing',
                 diff_sql(where))
        q('HEADLINE: overnight gap (signal close → entry open), abnormal vs SPY', gap_sql(where))
        if not a.headline:
            q('Event counts by split and kind (tradable, 63-session sample)', f"""
            SELECT split, kind, count(*) FILTER (WHERE src = 'event') events, count(*) FILTER (WHERE src = 'placebo') placebo,
              count(DISTINCT issuer_cik) FILTER (WHERE src = 'event') issuers,
              min(event_date) FILTER (WHERE src = 'event') first_event, max(event_date) FILTER (WHERE src = 'event') last_event
            FROM results WHERE passes AND h = 63 AND {where} GROUP BY split, kind ORDER BY split DESC, list_position({KINDS}, kind)""")
            q('Raw close_tr check (suspect jumps not neutralized)', diff_sql(where, 'abn_raw'))
            q('Calendar cohorts: monthly mean of the event − placebo difference, 63 sessions (non-overlap check)', f"""
            WITH c AS (SELECT split, kind, ev_month, avg(abn) FILTER (WHERE src = 'event') e, avg(abn) FILTER (WHERE src = 'placebo') p
                       FROM results WHERE passes AND h = 63 AND {where} GROUP BY ALL),
            d AS (SELECT split, kind, ev_month, e - p AS d FROM c WHERE e IS NOT NULL AND p IS NOT NULL)
            SELECT split, kind, count(*) n_months, round(100*avg(d), 2) mean_diff_pct,
              round(avg(d) / (stddev_samp(d) / sqrt(count(*))), 2) t_months
            FROM d GROUP BY split, kind ORDER BY split DESC, list_position({KINDS}, kind)""")
            q('Primary by era (pre / post 2023-04), 63 sessions', f"""
            SELECT split, event_date >= DATE '2023-04-01' AS post_2023_04, src, count(*) n, round(100*avg(abn), 2) abn_pct
            FROM results WHERE passes AND h = 63 AND kind = 'od_nonplan' AND {where} GROUP BY ALL ORDER BY ALL""")
            # The lake gets insider transactions from SEC's quarterly Form 345 data sets, released about 10 days
            # after the filing's quarter ends: Optlab's rule (backtest/optlab/universe.py known_date,
            # DATASET_LAG_DAYS = 10). source_retrieved_at is no latency measure: every quarter was reloaded at once
            # (insider_bulk reload 2026-12-06).
            q('Data latency: filing date → release of the quarterly SEC data set holding it (quarter end + 10 days), '
              'tradable events (63-session sample)', f"""
            WITH e AS (SELECT kind, event_date,
                         date_diff('day', event_date, last_day((date_trunc('quarter', event_date) + INTERVAL 2 MONTH)::DATE) + 10) AS lag
                       FROM results WHERE src = 'event' AND passes AND h = 63 AND {where})
            SELECT kind, count(*) events, quantile_cont(lag, [0.1, 0.5, 0.9]) AS lag_p10_p50_p90, round(avg(lag), 1) lag_mean
            FROM e GROUP BY kind ORDER BY list_position({KINDS}, kind)""")
            if not a.train_only:
                out = HERE / 'summary.csv'
                with open(out, 'w', newline='') as fh:
                    w = csv.writer(fh)
                    w.writerow(['split', 'kind', 'h', 'n', 'event_pct', 't_year_event', 'n_placebo', 'placebo_pct',
                                'diff_pct', 't_diff_month', 't_diff_year'])
                    w.writerows(rows)
                print(f'\nwrote {out.relative_to(HERE.parents[1])}')
    finally:
        db.close()


if __name__ == '__main__':
    main()
