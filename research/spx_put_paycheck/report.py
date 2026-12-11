"""Print the README tables of the paycheck study from its CSVs (runs, paycheck, smallest, historical, model_stress).

    .venv/bin/python research/spx_put_paycheck/report.py > /tmp/tables.md
"""
from pathlib import Path

import duckdb

HERE = Path(__file__).resolve().parent
db = duckdb.connect()
for t in ('runs', 'paycheck', 'smallest', 'historical', 'model_stress'):
    db.execute(f"CREATE VIEW {t} AS FROM read_csv_auto('{HERE / (t + '.csv')}')")


def md(sql, title):
    rel = db.sql(sql)
    cols, rows = rel.columns, rel.fetchall()
    print(f'\n### {title}\n')
    print('| ' + ' | '.join(cols) + ' |')
    print('|' + '---|' * len(cols))
    for r in rows:
        print('| ' + ' | '.join('' if v is None else (f'{v:,.4g}' if isinstance(v, float) else str(v)) for v in r) + ' |')


md("""SELECT run, round(final_equity/1e6, 2) AS final_m, round(cagr*100, 1) AS cagr_pct, round(max_drawdown*100, 1) AS maxdd_pct,
          round(sharpe_excess, 2) AS sharpe_x, round(options_pnl/1e3) AS options_pnl_k, trades, margin_calls,
          worst_month, round(worst_month_ret*100, 1) AS worst_month_pct, lake_snapshot
   FROM runs ORDER BY era DESC, config, margin, run""", 'Optlab runs (no withdrawals, premium reinvested, T-bill on cash)')
md("""SELECT series, horizon_years AS yrs,
          max(account) FILTER (variant = 'fixed' AND passes) IS NOT NULL AS any_pass,
          min(account) FILTER (variant = 'fixed' AND passes) AS smallest_fixed,
          min(account) FILTER (variant = 'esc3' AND passes) AS smallest_esc3,
          min(account) FILTER (variant = 'aftertax' AND passes) AS smallest_aftertax
   FROM paycheck GROUP BY ALL ORDER BY yrs DESC, series""", 'Smallest passing account (bars: P(paid all & end >= 75%) >= 80%, P(DD >= 40%) <= 10%)')
md("""SELECT series, account, round(p_ok*100) AS p_ok, round(p_paid_all*100) AS p_paid_all, round(p_end75*100) AS p_end75,
          round(p_dd40*100) AS p_dd40, round(p_below50*100) AS p_below50, round(median_end/1e6, 2) AS median_end_m,
          round(p05_end/1e6, 2) AS p05_end_m, passes
   FROM paycheck WHERE variant = 'fixed' AND horizon_years = 10 AND series IN ('base16_grid', 'spx', 'tbill')
   ORDER BY series, account""", '10-year bootstrap, fixed $10k: base16 (headline) and the controls')
md("""SELECT series, account, paid_all, round(end_equity/1e6, 2) AS end_m, round(low_equity/1e6, 2) AS low_m,
          round(max_dd*100, 1) AS maxdd_pct, ok_bar, worst_month, round(worst_month_ret*100, 1) AS worst_month_pct,
          worst_year, round(worst_year_ret*100, 1) AS worst_year_pct
   FROM historical WHERE series IN ('base16_grid', 'spx', 'tbill', 's6040') ORDER BY series, account""",
   'The one real path (all real-price sessions, gaps skipped)')
md("""SELECT config, account, paid_all, round(end_equity/1e6, 2) AS end_m, round(low_equity/1e6, 2) AS low_m,
          round(max_dd_monthly*100, 1) AS maxdd_pct, worst_month, round(worst_month_ret*100, 1) AS worst_month_pct
   FROM model_stress ORDER BY config, account""", 'Model stress 2007-2009 (round 1 engine B, model prices, monthly; not real quotes)')
