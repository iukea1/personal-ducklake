WITH f AS (
  SELECT t.table_name, f.data_file_id, f.record_count,
         max(CASE WHEN v.partition_key_index = 0 THEN v.partition_value END)::INT AS year,
         max(CASE WHEN v.partition_key_index = 1 THEN v.partition_value END)::INT AS month
  FROM __ducklake_metadata_lake.ducklake_data_file f
  JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = f.table_id AND t.end_snapshot IS NULL
  JOIN __ducklake_metadata_lake.ducklake_file_partition_value v ON v.data_file_id = f.data_file_id
  WHERE f.end_snapshot IS NULL AND t.table_name IN ('option_bars_1m', 'stock_bars_1m')
  GROUP BY ALL)
SELECT year, month,
       sum(record_count) FILTER (WHERE table_name = 'option_bars_1m') AS option_rows,
       sum(record_count) FILTER (WHERE table_name = 'stock_bars_1m') AS stock_rows
FROM f GROUP BY ALL ORDER BY year, month
