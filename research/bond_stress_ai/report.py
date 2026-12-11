"""Bond stress and AI stocks: weekly exposure to credit stress and rate shocks, and whether credit stress predicts
AI underperformance (read-only).

    .venv/bin/python research/bond_stress_ai/report.py                 # every table, writes betas.csv
    .venv/bin/python research/bond_stress_ai/report.py --train-only    # Part B on TRAIN only (run before HOLDOUT)

Lake access through the DuckDB Python SDK (research/_lake.py: READ_ONLY, sandboxed). build.sql builds the weekly
returns and factors as TEMP tables; every aggregation is DuckDB SQL; numpy only fits the 3-factor OLS (HC1 errors),
the Newey-West t and the permutation test. Plan: PLAN.md; results: README.md.
"""
import argparse
import csv
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect, show  # noqa: E402

HERE = Path(__file__).resolve().parent
AS_OF = '2026-12-03'
ERA = ('2023-01-06', AS_OF)              # Part A window ("AI era")
PRE = ('2016-01-08', '2022-12-30')       # context window
TRAIN = ('2016-01-08', '2022-12-30')     # Part B
HOLDOUT = ('2023-01-06', '2026-11-06')   # Part B (4-week outcomes end by AS_OF)
MIN_WEEKS = 52
RNG = np.random.default_rng(20261206)
db = None


def build():
    sql = (HERE / 'build.sql').read_text().replace('{AS_OF}', AS_OF)
    for stmt in sql.split(';\n'):
        if all(not ln.strip() or ln.strip().startswith('--') for ln in stmt.splitlines()):
            continue
        t = time.time()
        db.execute(stmt)
        head = next(ln for ln in stmt.splitlines() if ln.strip() and not ln.strip().startswith('--'))
        print(f'-- {head.strip()[:60]} ({time.time() - t:.1f}s)', flush=True)


def ols(y, x):
    """OLS with intercept; returns (coefs, HC1 t-stats, r2, n). x: n x k."""
    X = np.column_stack([np.ones(len(y)), x])
    n, k = X.shape
    xtx_inv = np.linalg.inv(X.T @ X)
    b = xtx_inv @ X.T @ y
    e = y - X @ b
    meat = (X * e[:, None]).T @ (X * e[:, None])
    cov = xtx_inv @ meat @ xtx_inv * n / (n - k)
    t = b / np.sqrt(np.diag(cov))
    r2 = 1 - (e @ e) / ((y - y.mean()) @ (y - y.mean()))
    return b, t, r2, n


def nw_dummy(y, d, lags):
    """Regress y on [1, d] (d = 0/1): (coefficient on d = mean difference, its Newey-West t with `lags` lags)."""
    X = np.column_stack([np.ones(len(y)), d.astype(float)])
    xtx_inv = np.linalg.inv(X.T @ X)
    b = xtx_inv @ X.T @ y
    u = X * (y - X @ b)[:, None]
    s = u.T @ u
    for k in range(1, lags + 1):
        g = u[k:].T @ u[:-k]
        s += (1 - k / (lags + 1)) * (g + g.T)
    cov = xtx_inv @ s @ xtx_inv
    return b[1], b[1] / np.sqrt(cov[1, 1])


def fetch(sql):
    cur = db.execute(sql)
    cols = [c[0] for c in cur.description]
    return cols, cur.fetchall()


def table(title, header, rows):
    print(f'\n### {title}\n')
    print('| ' + ' | '.join(header) + ' |')
    print('|' + '---|' * len(header))
    for r in rows:
        print('| ' + ' | '.join(str(c) for c in r) + ' |')


def fit(series_sql, lo, hi):
    """{key: (b, t, r2, n)} for each key in the series SQL (key, ret) joined to the factors over [lo, hi]."""
    _, rows = fetch(f"""SELECT s.key, s.ret, f.m, f.c, f.r FROM ({series_sql}) s JOIN fac f USING (wk)
                        WHERE f.week_end BETWEEN DATE '{lo}' AND DATE '{hi}' ORDER BY s.key, f.week_end""")
    out = {}
    keys = sorted({r[0] for r in rows})
    for k in keys:
        a = np.array([r[1:] for r in rows if r[0] == k], float)
        a = a[~np.isnan(a).any(axis=1)]   # the first week has no 10-year change
        if len(a) >= MIN_WEEKS:
            out[k] = ols(a[:, 0], a[:, 1:])
    return out


def f2(v, d=2):
    return '' if v is None else f'{v:.{d}f}'


def main(argv=None):
    global db
    ap = argparse.ArgumentParser()
    ap.add_argument('--train-only', action='store_true')
    a = ap.parse_args(argv)
    db = connect('6GB')
    build()
    show(db, """SELECT count(*) AS weeks, min(week_end) AS first, max(week_end) AS last,
                       round(stddev(c) * 100, 2) AS c_sd_pct, round(stddev(r) * 10000, 1) AS r_sd_bp,
                       round(corr(c, m), 2) AS corr_c_spy, round(corr(r, m), 2) AS corr_r_spy, round(corr(c, r), 2) AS corr_c_r
                FROM fac""")

    # ---------------------------------------------------------------- Part A: exposure
    grp_sql = 'SELECT grp AS key, wk, ret FROM grp_ret'
    name_sql = 'SELECT symbol AS key, wk, ret FROM ai'
    g_era, g_pre = fit(grp_sql, *ERA), fit(grp_sql, *PRE)
    n_era = fit(name_sql, *ERA)
    order = ['all_ai', 'levered_high', 'cash_rich_low', 'neocloud', 'dc_host', 'hyperscaler', 'hardware',
             'power_cooling', 'dc_reit']
    rows = []
    for g in order:
        for lab, res in (('2023-26', g_era), ('2016-22', g_pre)):
            if g in res:
                b, t, r2, n = res[g]
                rows.append([g, lab, n, f2(b[1]), f'{b[2]:+.2f} ({t[2]:+.1f})', f'{b[3] * 0.001 * 100:+.2f} ({t[3]:+.1f})',
                             f2(r2)])
    table('Part A: weekly factor betas, equal-weight groups (t in brackets, HC1)',
          ['Group', 'Window', 'Weeks', 'Market beta', 'Credit beta: % per 1% HY stress', 'Rate beta: % per +10 bp 10y',
           'R²'], rows)

    b, t, _, n = g_era['all_ai']
    h1 = b[2] < 0 and t[2] <= -2
    print(f'\nH1 (all-AI falls beyond its market beta on credit-stress weeks: credit beta < 0, t <= -2, 2023-26; see '
          f"PLAN variant 1 for the sign): bC = {b[2]:+.3f}, t = {t[2]:+.2f}, n = {n} -> {'PASS' if h1 else 'not shown'}")

    _, flags = fetch('SELECT symbol, grp, flag FROM uni')
    flag = {s: (g, f) for s, g, f in flags}
    rows = sorted(((s, *flag[s], r) for s, r in n_era.items()), key=lambda x: -x[3][0][2])
    table('Part A: per-name betas 2023-26 (names with >= 52 AI-era weeks), sorted by credit beta',
          ['Symbol', 'Group', 'Flag', 'Weeks', 'Market beta', 'Credit beta (t)', 'Rate beta per +10 bp (t)'],
          [[s, g, f, r[3], f2(r[0][1]), f'{r[0][2]:+.2f} ({r[1][2]:+.1f})',
            f'{r[0][3] * 0.001 * 100:+.2f} ({r[1][3]:+.1f})'] for s, g, f, r in rows])
    hi = np.array([r[0][2] for s, g, f, r in rows if f == 'high'])
    lo = np.array([r[0][2] for s, g, f, r in rows if f == 'low'])
    diff = hi.mean() - lo.mean()
    pool = np.concatenate([hi, lo])
    perm = np.array([(lambda p: p[:len(hi)].mean() - p[len(hi):].mean())(RNG.permutation(pool)) for _ in range(10000)])
    p = float((perm <= diff).mean())
    print(f'\nH2 (levered names hit harder: high-flag credit beta below low-flag): high mean {hi.mean():+.2f} (n {len(hi)}), '
          f'low mean {lo.mean():+.2f} (n {len(lo)}), diff {diff:+.2f}, one-sided permutation p = {p:.4f} -> '
          f"{'PASS' if diff < 0 and p < 0.05 else 'not shown'}")
    # market-beta difference too (context: are levered names just higher-beta?)
    hm = np.array([r[0][1] for s, g, f, r in rows if f == 'high'])
    lm = np.array([r[0][1] for s, g, f, r in rows if f == 'low'])
    print(f'Context: market beta high {hm.mean():.2f} vs low {lm.mean():.2f}')

    # stress weeks (top 5% of credit stress, 2016-2026): group return minus SPY, in SQL
    show(db, f"""
      WITH q AS (SELECT quantile_cont(c, 0.95) AS c95 FROM fac),
      s AS (SELECT f.wk, f.week_end, f.c, f.m FROM fac f, q WHERE f.c >= q.c95)
      SELECT g.grp, CASE WHEN s.week_end >= DATE '{ERA[0]}' THEN '2023-26' ELSE '2016-22' END AS era,
             count(*) AS stress_weeks, round(avg(s.c) * 100, 2) AS avg_hy_stress_pct, round(avg(s.m) * 100, 2) AS spy_pct,
             round(avg(g.ret) * 100, 2) AS grp_pct, round(avg(g.ret - s.m) * 100, 2) AS grp_minus_spy_pct
      FROM s JOIN grp_ret g USING (wk)
      WHERE g.grp IN ('all_ai', 'levered_high', 'cash_rich_low', 'hyperscaler', 'hardware', 'power_cooling', 'dc_host')
      GROUP BY ALL ORDER BY era DESC, grp_minus_spy_pct""")
    show(db, """WITH q AS (SELECT quantile_cont(c, 0.95) AS c95 FROM fac)
                SELECT f.week_end, round(f.c * 100, 2) AS hy_stress_pct, round(f.m * 100, 2) AS spy_pct,
                       round(f.r * 10000, 0) AS d10y_bp, round(g.ret * 100, 2) AS all_ai_pct, g.names
                FROM fac f, q JOIN grp_ret g ON g.grp = 'all_ai' AND g.wk = f.wk
                WHERE f.c >= q.c95 AND f.week_end >= DATE '2023-01-01' ORDER BY f.c DESC""")

    # ---------------------------------------------------------------- Part B: prediction
    thr_c, thr_r = db.execute(f"""SELECT quantile_cont(s_c, 0.8), quantile_cont(s_r, 0.8) FROM pred
                                   WHERE week_end BETWEEN DATE '{TRAIN[0]}' AND DATE '{TRAIN[1]}'""").fetchall()[0]
    print(f'\nPart B thresholds (TRAIN 80th percentile): 4-week HY stress {thr_c * 100:.2f}%, 4-week 10y change {thr_r * 10000:.0f} bp')
    windows = [('TRAIN', TRAIN)] + ([] if a.train_only else [('HOLDOUT', HOLDOUT)])
    rows = []
    for sig, thr in (('credit', thr_c), ('rates', thr_r)):
        col = 's_c' if sig == 'credit' else 's_r'
        for wname, (lo_d, hi_d) in windows:
            for h, lags in (('ex4', 4), ('ex1', 1), ('ex13', 13)):
                _, r = fetch(f"""SELECT {col} > {thr} AS st, {h} FROM pred
                                 WHERE week_end BETWEEN DATE '{lo_d}' AND DATE '{hi_d}' AND {h} IS NOT NULL ORDER BY wk""")
                st = np.array([x[0] for x in r], bool)
                y = np.array([x[1] for x in r], float)
                diff, se_t = nw_dummy(y, st, lags)   # overlapping outcomes: NW lags = the horizon
                rows.append([sig, wname, h.replace('ex', '') + ' w', int(st.sum()), int((~st).sum()),
                             f'{y[st].mean() * 100:+.2f}', f'{y[~st].mean() * 100:+.2f}', f'{diff * 100:+.2f}', f'{se_t:+.2f}',
                             'primary' if (sig, h) == ('credit', 'ex4') else 'context'])
    table('Part B: all-AI equal weight minus SPY after stressed vs other weeks (%, NW t)',
          ['Signal', 'Window', 'Horizon', 'Stressed weeks', 'Other weeks', 'After stress', 'Otherwise', 'Difference',
           'NW t', 'Cell'], rows)
    prim = {r[1]: r for r in rows if r[9] == 'primary'}
    if 'HOLDOUT' in prim:
        ho, tr = prim['HOLDOUT'], prim['TRAIN']
        dho, tho, dtr = float(ho[7]), float(ho[8]), float(tr[7])
        verdict = ('guard rail' if dho <= -1.0 and tho <= -2 and dtr < 0 else
                   'weak' if np.sign(dho) == np.sign(dtr) and abs(tho) >= 1 and abs(float(tr[8])) >= 1 else 'drop')
        print(f'\nPart B verdict (primary: credit, 4 weeks): HOLDOUT {dho:+.2f} pp (t {tho:+.2f}), TRAIN {dtr:+.2f} pp -> {verdict}')

    if not a.train_only:
        with open(HERE / 'betas.csv', 'w', newline='') as fh:
            w = csv.writer(fh)
            w.writerow(['symbol', 'group', 'flag', 'weeks', 'market_beta', 'credit_beta', 'credit_t', 'rate_beta_per_10bp',
                        'rate_t', 'r2'])
            for s, g, f, r in rows_names(n_era, flag):
                w.writerow([s, g, f, r[3], f'{r[0][1]:.4f}', f'{r[0][2]:.4f}', f'{r[1][2]:.3f}',
                            f'{r[0][3] * 0.001:.5f}', f'{r[1][3]:.3f}', f'{r[2]:.3f}'])
        print(f'\nwrote {HERE / "betas.csv"}')


def rows_names(n_era, flag):
    return sorted(((s, *flag[s], r) for s, r in n_era.items()), key=lambda x: x[0])


if __name__ == '__main__':
    main()
