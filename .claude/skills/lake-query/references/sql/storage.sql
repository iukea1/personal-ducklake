-- Live bytes, rows and file count per table (catalog only: no data read). Many small files = needs compaction.
SELECT CASE WHEN s.schema_name = 'main' THEN t.table_name ELSE s.schema_name || '.' || t.table_name END AS tbl,
       count(*) AS files, sum(f.record_count) AS rows, round(sum(f.file_size_bytes) / 1e9, 2) AS gb,
       count(*) FILTER (WHERE f.file_size_bytes < 8e6) AS files_under_8mb
FROM __ducklake_metadata_lake.ducklake_data_file f
JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = f.table_id AND t.end_snapshot IS NULL
JOIN __ducklake_metadata_lake.ducklake_schema s ON s.schema_id = t.schema_id AND s.end_snapshot IS NULL
WHERE f.end_snapshot IS NULL
GROUP BY 1 ORDER BY gb DESC
