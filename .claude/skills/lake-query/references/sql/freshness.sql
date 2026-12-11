-- Newest date per daily table vs the last final session (20:15 ET rule). For every scheduled table with its lag
-- rule, run scripts/check_data.py --quick (read-only; exit 1 = stale or broken). Big tables via catalog stats.
WITH lf AS (SELECT max(trade_date) AS last_final FROM lake.sessions
            WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now()),
fmax AS (  -- per-file max of a DATE column from the catalog (no scan), as contracts.FRESHNESS does
  SELECT t.table_name, max(s.max_value::DATE) AS newest
  FROM __ducklake_metadata_lake.ducklake_file_column_stats s
  JOIN __ducklake_metadata_lake.ducklake_data_file f USING (data_file_id, table_id)
  JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = s.table_id AND t.end_snapshot IS NULL
  JOIN __ducklake_metadata_lake.ducklake_column c ON c.table_id = s.table_id AND c.column_id = s.column_id AND c.end_snapshot IS NULL
  WHERE f.end_snapshot IS NULL AND c.column_name IN ('trade_date', 'session_date')
    AND t.table_name IN ('option_bars', 'option_bars_1m', 'stock_bars_1m', 'option_intraday_daily', 'stock_bars_1h')
  GROUP BY 1),
n AS (
  SELECT 'prices' AS tbl, (SELECT max(trade_date) FROM lake.prices WHERE symbol = 'SPY') AS newest
  UNION ALL SELECT 'index_prices', (SELECT max(trade_date) FROM lake.index_prices)
  UNION ALL SELECT 'treasury_yields', (SELECT max(rate_date) FROM lake.treasury_yields)
  UNION ALL SELECT 'iv_daily', (SELECT max(trade_date) FROM lake.iv_daily)
  UNION ALL SELECT 'options_eod', (SELECT max(session_date) FROM lake.options_eod)
  UNION ALL SELECT 'corporate_events (derived_at)', (SELECT max(derived_at)::DATE FROM lake.corporate_events)
  UNION ALL SELECT table_name, newest FROM fmax)
SELECT tbl, newest, last_final,
       (SELECT count(*) FROM lake.sessions s WHERE s.trade_date > n.newest AND s.trade_date <= last_final) AS sessions_behind
FROM n, lf ORDER BY sessions_behind DESC, tbl
