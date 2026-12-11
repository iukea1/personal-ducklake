"""What the markets gold builders share: the logic_version check, the guarded one-transaction replace, the per-table runner.
The code is lakekit.gold_build (re-exported here); add_missing_columns is bound to lake.TABLES.

The incremental modules (activity.py, market_gold.py, minute_gold.py) keep their own SQL, watermark and scope rules
(docs/ETL.md 7.7) and expose BUILDERS: {table: fn(db, gold=, full=, log=, dry_run=[, src=])} returning a result dict
('mode', 'rows', ...; 'refused': True when a guard held). Their build_all() is build_all(BUILDERS, ...) below;
scripts/derive.py and scripts/build_gold.py call it. cik_lineage.py, resolve_events.rebuild() (the full-replace gold
tables) and scripts/build_iv_daily.py write through replace() too. greeks_gold.py and build_iv_daily.py compute their
chunks through run_chunks().

    needs_full(db, gold, version, watermark_col)   why a table needs a full rebuild: empty, or another logic_version
    replace(db, gold, select, where, ...)          size guard, then DELETE + INSERT in one transaction, commit
                                                   conflicts retried (lake.transaction)
    build_all(builders, db, ...)                   every table; one that fails is logged and left as it was
    stale_asof_keys(db, gold, key, asof, dates)    keys built on an input as-of date that a newer one now replaces
                                                   (late Treasury curves: a session priced on a carried-forward curve)
    add_missing_columns(db, gold, table)           append columns lake.TABLES declares but the gold table lacks
    run_chunks(work, chunks, db=db)                compute independent chunks on GOLD_WORKERS threads, results in
                                                   chunk order (compute only: every write stays one transaction)
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    import duckdb
from lakekit import gold_build as _kit
from lakekit.gold_build import (MIN_SHARE_OF_PREVIOUS, _Cancelled, build_all, fmt, gold_workers, needs_full,  # noqa: F401
                                replace, run_chunks, stale, stale_asof_keys)
from stock_lake.core.lake import column_types, transaction  # noqa: F401 - re-exports, as before the move


def add_missing_columns(db: duckdb.DuckDBPyConnection, gold: str, table: str, log: Callable[[str], Any] = print):
    """ALTER TABLE gold ADD COLUMN for every column lake.TABLES[table] declares that `gold` lacks (CREATE TABLE IF NOT
    EXISTS never adds one; ADD COLUMN appends, so new columns go at the END of the TABLES entry). Returns the names
    added."""
    return _kit.add_missing_columns(db, gold, table, log=log, column_types=column_types)
