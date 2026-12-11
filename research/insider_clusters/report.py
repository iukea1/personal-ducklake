"""Insider cluster-buy event study: build the event table and print every statistic in the report (read-only).

    .venv/bin/python research/insider_clusters/report.py                  # full report to stdout (~1 min)
    .venv/bin/python research/insider_clusters/report.py --headline       # only the numbers README.md quotes
    .venv/bin/python research/insider_clusters/report.py --as-of 2026-12-31 --sql-log /tmp/q.sql

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py -> lakekit.reader.open). build.sql creates TEMP
tables in the connection's in-memory DuckDB; every statistic below is computed in SQL over TEMP `results`.
Method, results and caveats: README.md here; index of studies: docs/RESEARCH.md.
"""
import argparse
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect, show  # noqa: E402

HERE = Path(__file__).resolve().parent
db = None
qlog = None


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
    if qlog:
        qlog.write(f'-- {title}\n{sql};\n\n')
    show(db, sql, maxrows=200)


def stats(groups, where='passes', val='abn'):
    """n, mean, median, t (iid), t clustered by event month, t clustered by event year, hit rate, 1/99 winsorized mean."""
    g = ', '.join(groups)
    return f"""
WITH x AS (SELECT {g}, ev_month, ev_year, {val} AS v FROM results WHERE {where} AND {val} IS NOT NULL),
lim AS (SELECT {g}, quantile_cont(v, 0.01) lo, quantile_cont(v, 0.99) hi, avg(v) m, count(*) n FROM x GROUP BY ALL),
cm AS (SELECT {g}, ev_month, sum(v - lim.m) s FROM x JOIN lim USING ({g}) GROUP BY ALL),
cy AS (SELECT {g}, ev_year, sum(v - lim.m) s FROM x JOIN lim USING ({g}) GROUP BY ALL),
sm AS (SELECT {g}, count(*) gm, sum(s*s) ss FROM cm GROUP BY ALL),
sy AS (SELECT {g}, count(*) gy, sum(s*s) ss FROM cy GROUP BY ALL)
SELECT {g}, lim.n, round(100*lim.m, 2) AS mean_pct, round(100*median(x.v), 2) AS median_pct,
  round(100*avg(least(greatest(x.v, lim.lo), lim.hi)), 2) AS wins_mean_pct,
  round(lim.m / (stddev_samp(x.v) / sqrt(lim.n)), 2) AS t_iid,
  round(lim.m / (sqrt(any_value(sm.gm) / (any_value(sm.gm) - 1) * any_value(sm.ss)) / lim.n), 2) AS t_cl_month,
  round(lim.m / (sqrt(any_value(sy.gy) / (any_value(sy.gy) - 1) * any_value(sy.ss)) / lim.n), 2) AS t_cl_year,
  round(100*avg((x.v > 0)::INT), 1) AS hit_pct
FROM x JOIN lim USING ({g}) JOIN sm USING ({g}) JOIN sy USING ({g})
GROUP BY {g}, lim.n, lim.m ORDER BY {g}"""


KINDS = "kind IN ('cluster', 'large_buy', 'placebo')"


# Event mean minus placebo mean per horizon, with month-clustered SEs of both combined (independence assumed).
DIFF_SQL = """
WITH s AS (
  SELECT kind, h, ev_month, avg(abn) m_month, count(*) n_month, sum(abn) s_month FROM results WHERE passes GROUP BY ALL),
k AS (
  SELECT kind, h, sum(s_month) / sum(n_month) AS m, sum(n_month) AS n FROM s GROUP BY ALL),
v AS (
  SELECT s.kind, s.h, count(*) AS g, sum(power(s.s_month - k.m * s.n_month, 2)) AS ss, any_value(k.m) m, any_value(k.n) n
  FROM s JOIN k USING (kind, h) GROUP BY ALL),
se AS (SELECT kind, h, m, n, sqrt(g / (g - 1) * ss) / n AS se FROM v)
SELECT a.kind, a.h, round(100*a.m, 2) AS mean_pct, round(100*p.m, 2) AS placebo_pct, round(100*(a.m - p.m), 2) AS diff_pct,
  round((a.m - p.m) / sqrt(a.se*a.se + p.se*p.se), 2) AS t_diff
FROM se a JOIN se p ON p.kind = 'placebo' AND p.h = a.h
WHERE a.kind <> 'placebo' ORDER BY a.kind, a.h"""


def headline():
    """The numbers README.md and docs/RESEARCH.md quote: cluster vs placebo by horizon, and the one-session move."""
    q('HEADLINE: events minus same-stock placebo, abnormal vs SPY (mean %, month-clustered t of the difference)',
      DIFF_SQL)
    q('HEADLINE: overnight gap (signal close -> entry open), abnormal vs SPY',
      stats(['kind'], where='passes AND h = 21', val='abn_gap'))


def latency():
    # The lake gets insider transactions from SEC's quarterly Form 345 data sets, released about 10 days after the
    # filing's quarter ends: the same rule as Optlab's insider_clusters screen (backtest/optlab/universe.py
    # known_date, DATASET_LAG_DAYS = 10). insider_activity.source_retrieved_at is not a latency measure: every
    # quarter was reloaded at once (insider_bulk reload 2026-12-06).
    q('Data latency: filing date -> release of the quarterly SEC data set holding it (quarter end + 10 days), '
      'tradable events (1-month sample)', """
WITH e AS (SELECT kind, event_date,
             date_diff('day', event_date, last_day((date_trunc('quarter', event_date) + INTERVAL 2 MONTH)::DATE) + 10) AS lag
           FROM results WHERE passes AND h = 21 AND kind IN ('cluster', 'large_buy'))
SELECT kind, count(*) AS events, quantile_cont(lag, [0.1, 0.5, 0.9]) AS lag_p10_p50_p90, round(avg(lag), 1) AS lag_mean
FROM e GROUP BY kind ORDER BY kind""")
    q('Loaded through', """
SELECT (SELECT max(f.filing_date) FROM filing f JOIN (SELECT DISTINCT accession_number FROM lake.insider_activity
          WHERE transaction_code = 'P' AND NOT is_duplicate) p USING (accession_number)) AS latest_purchase_filing,
  (SELECT max(transaction_date) FROM lake.insider_activity WHERE transaction_code = 'P'
     AND transaction_date <= current_date) AS latest_purchase_trade,
  (SELECT max(filing_date) FROM lake.sec_filings WHERE form = '4') AS latest_form4_filing""")


def report():
    q('Event counts by year (all detected events; with a priced ticker; passing filters, 3m sample)', """
    SELECT year(e.event_date) AS yr,
      count(*) FILTER (WHERE e.kind = 'cluster') AS cluster_all,
      count(*) FILTER (WHERE e.kind = 'large_buy') AS large_all,
      (SELECT count(*) FROM results r WHERE r.kind = 'cluster' AND r.h = 63 AND r.passes AND r.ev_year = year(e.event_date)) AS cluster_tradable,
      (SELECT count(*) FROM results r WHERE r.kind = 'large_buy' AND r.h = 63 AND r.passes AND r.ev_year = year(e.event_date)) AS large_tradable,
      (SELECT count(*) FROM results r WHERE r.kind = 'placebo' AND r.h = 63 AND r.passes AND r.ev_year = year(e.event_date)) AS placebo_tradable
    FROM events e GROUP BY 1 ORDER BY 1""")

    q('Sample attrition per kind (6m horizon)', """
    SELECT e.kind, count(*) AS detected, count(e.ticker) AS with_symbol,
      (SELECT count(*) FROM results r WHERE r.kind = e.kind AND r.h = 126) AS priced_6m,
      (SELECT count(*) FROM results r WHERE r.kind = e.kind AND r.h = 126 AND r.passes) AS tradable_6m,
      (SELECT sum(delisted::INT) FROM results r WHERE r.kind = e.kind AND r.h = 126 AND r.passes) AS delisted_in_window,
      (SELECT sum(censored::INT) FROM results r WHERE r.kind = e.kind AND r.h = 126 AND r.passes) AS censored_in_window
    FROM events e GROUP BY 1 ORDER BY 1""")

    q('MAIN: abnormal return vs SPY (clean total return), tradable events ($5+, $1M/day)', stats(['kind', 'h']))
    q('Same, raw close_tr ratio (suspect jumps NOT neutralized)', stats(['kind', 'h'], val='abn_raw'))
    q('Abnormal vs IWM (Russell 2000 ETF: small-cap benchmark)', stats(['kind', 'h'], val='abn_iwm'))
    q('Signal-close to entry-close abnormal (the session skipped by entering the next day; h=21 rows = one per event)',
      stats(['kind'], where='passes AND h = 21', val='abn_d0'))
    q('Of which: overnight gap (signal close -> entry open), abnormal vs SPY', stats(['kind'], where='passes AND h = 21', val='abn_gap'))
    q('Of which: entry-day open -> close, abnormal vs SPY', stats(['kind'], where='passes AND h = 21', val='abn_intraday'))
    q('Overnight gap by era (pre-2023 closes can be extended-hours prints)',
      stats(['kind', 'era'], where="passes AND h = 21 AND kind IN ('cluster', 'large_buy', 'placebo')", val='abn_gap'))
    q('Raw stock total return (not market-adjusted)', stats(['kind', 'h'], val='ret'))
    q('No price/liquidity filter (includes sub-$5 and illiquid names)', stats(['kind', 'h'], where='true'))
    q('By size bucket (market cap at signal = shares_outstanding filed before event x close_adj)',
      stats(['kind', 'h', 'size_bucket'], where=f"passes AND h IN (63, 126) AND {KINDS}"))
    q('Cluster by number of distinct buyers in the 30-day window',
      stats(['h', 'owners'], where="passes AND kind = 'cluster' AND h IN (63, 126)"))
    q('Large single buys: inside a cluster episode (+-30 days) or alone', stats(['h', 'near_cluster'], where="passes AND kind = 'large_buy'"))
    q('Cluster events by year, 6m abnormal (stability)', stats(['ev_year'], where="passes AND kind = 'cluster' AND h = 126"))
    q('Cluster events by year, 3m abnormal', stats(['ev_year'], where="passes AND kind = 'cluster' AND h = 63"))
    q('Placebo by year, 6m abnormal', stats(['ev_year'], where="passes AND kind = 'placebo' AND h = 126"))

    q('Difference vs same-stock random-date placebo (month-clustered SEs combined, independence assumed)', DIFF_SQL)

    q('Non-overlapping calendar portfolio: monthly equal-weight cohorts, 3m horizon, mean of monthly cohort means', """
    WITH c AS (SELECT kind, ev_month, avg(abn) m FROM results WHERE passes AND h = 63 GROUP BY ALL)
    SELECT kind, count(*) AS months, round(100*avg(m), 2) AS mean_cohort_pct, round(100*median(m), 2) AS median_cohort_pct,
      round(avg(m) / (stddev_samp(m) / sqrt(count(*))), 2) AS t_months, round(100*avg((m > 0)::INT), 1) AS pct_months_pos
    FROM c GROUP BY 1 ORDER BY 1""")

    q('Robustness: all owners (entities and 10% holders included) clusters vs persons-only, 3m/6m',
      stats(['kind', 'h'], where="passes AND kind IN ('cluster', 'cluster_all_owners') AND h IN (63, 126)"))

    q('Sanity: sector-free check that SPY leg is sane (mean 6m SPY return per kind)', """
    SELECT kind, h, round(100*avg(spy_ret), 2) spy_mean_pct, round(100*avg(ret), 2) stock_mean_pct FROM results WHERE passes GROUP BY ALL ORDER BY ALL""")

    q('Sanity: biggest 6m cluster outliers (check for unrecorded splits)', """
    SELECT ticker, event_date, round(sig_close, 2) sig_close, round(100*ret, 1) ret_pct, round(100*ret_raw, 1) ret_raw_pct, had_jump, delisted
    FROM results WHERE kind = 'cluster' AND passes AND h = 126 ORDER BY abs(ret) DESC, ticker, event_date LIMIT 12""")

    q('Recent cluster events (latest 10 tradable, 1m horizon)', """
    SELECT ticker, event_date, n_owners, round(val_window/1e6, 2) AS val_musd, round(100*abn, 1) AS abn_1m_pct
    FROM results WHERE kind = 'cluster' AND passes AND h = 21 ORDER BY event_date DESC, ticker LIMIT 10""")


def main():
    global db, qlog
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for exits (default: the published run)')
    ap.add_argument('--headline', action='store_true', help='print only the headline tables')
    ap.add_argument('--memory', default='10GB', help='DuckDB memory_limit (default 10GB)')
    ap.add_argument('--sql-log', help='also write every report query to this file')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    qlog = open(a.sql_log, 'w') if a.sql_log else None
    try:
        build(a.as_of)
        if a.headline:
            headline()
        else:
            report()
        latency()
    finally:
        if qlog:
            qlog.close()
        db.close()


if __name__ == '__main__':
    main()
