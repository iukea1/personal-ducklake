# Shared column texts

A column doc written as `@NAME` is replaced by the text below.

- LOAD: Load time: when this row was fetched (UTC, the job's start; same for every row of a job). Not a data date.
- ACT_VERSION: activity.LOGIC_VERSION of the classification that wrote the row; a change triggers a full rebuild.
- ACT_DERIVED: When activity.py (scripts/derive.py) classified this row (UTC).
- MG_VERSION: market_gold.LOGIC_VERSION of the method that wrote the row; a change triggers a full rebuild.
- MG_DERIVED: When market_gold.py (scripts/derive.py) computed this row (UTC).
- MIN_VERSION: minute_gold.LOGIC_VERSION of the SQL that wrote the row; a change rebuilds every month of the table.
- MIN_DERIVED: When minute_gold.py (scripts/derive.py) computed this row (UTC).
- MIN_SOURCE: Newest retrieved_at among the minute rows summarized (when they arrived). The incremental watermark is
  its max; a row whose value differs from its minutes' newest retrieved_at was re-loaded since.
