"""What the gold builders of every domain share: the logic_version check, the guarded one-transaction replace, the per-table runner.

The incremental modules (activity.py, market_gold.py, minute_gold.py) keep their own SQL, watermark and scope rules
(docs/ETL.md 7.7) and expose BUILDERS: {table: fn(db, gold=, full=, log=, dry_run=[, src=])} returning a result dict
('mode', 'rows', ...; 'refused': True when a guard held). Their build_all() is build_all(BUILDERS, ...) below;
scripts/derive.py and scripts/build_gold.py call it. cik_lineage.py, resolve_events.rebuild() (the full-replace gold
tables) and scripts/build_iv_daily.py write through replace() too. greeks_gold.py and build_iv_daily.py compute their
chunks through run_chunks().

    needs_full(db, gold, version, watermark_col)   why a table needs a full rebuild: empty, or another logic_version
    replace(db, gold, select, where, ...)          size guard, then DELETE + INSERT in one transaction, commit
                                                   conflicts retried (lakekit.transaction)
    build_all(builders, db, ...)                   every table; one that fails is logged and left as it was
    stale_asof_keys(db, gold, key, asof, dates)    keys built on an input as-of date that a newer one now replaces
                                                   (late Treasury curves: a session priced on a carried-forward curve)
    add_missing_columns(db, gold, table, column_types=)  append declared columns the gold table lacks
    run_chunks(work, chunks, db=db)                compute independent chunks on GOLD_WORKERS threads, results in
                                                   chunk order (compute only: every write stays one transaction)
"""
import os
import threading
import time
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait as wait_futures

import duckdb

from lakekit.txn import transaction

# A full rebuild (or a rebuilt range) must hold at least this share of the rows it replaces: a broken or empty
# silver view must not wipe gold.
MIN_SHARE_OF_PREVIOUS = 0.9


def fmt(sql, src, **kw):
    """sql with each {name} replaced by src[name] or kw[name] (str.format would trip over SQL's own braces)."""
    for k, v in {**src, **kw}.items():
        sql = sql.replace('{' + k + '}', str(v))
    return sql


def stale(rows, versions, version):
    """Why `rows` stored rows written by logic_version(s) `versions` need a full rebuild under `version`, or None."""
    if not rows:
        return 'empty'
    if versions != [version]:
        return f'logic_version {versions} -> {version}'
    return None


def needs_full(db, gold, version, watermark_col):
    """(reason or None, rows, watermark) of a gold table: reason from stale(); watermark = max(watermark_col), the
    newest arrival or session it holds (None when empty). Watermarks live in the gold table itself: no state file."""
    n, versions, wm = db.execute(f'SELECT count(*), list(DISTINCT logic_version), max({watermark_col}) '
                                 f'FROM {gold}').fetchone()
    return stale(n, versions, version), n, wm


def replace(db, gold, select, where='', *, rows=None, replaces=0, empty_ok=False, min_share=MIN_SHARE_OF_PREVIOUS,
            what=None, log=print, dry_run=False, attempts=8, wait=1.0):
    """DELETE FROM <gold><where>, then INSERT INTO <gold> <select>, in one transaction (readers never see a half-written
    table); commit conflicts rerun it (attempts, wait: see lakekit.transaction), any other error rolls back and raises.

    where: the SQL after the table name ('' = every row, " AS t WHERE ..."). Guard, when `rows` (the new row count)
    is given: under min_share of the `replaces` rows it would replace, or no rows at all unless empty_ok, it writes
    nothing, logs REFUSED and returns False; 0 rows replacing 0 writes nothing. dry_run: the guard only.
    Returns False when refused, else True."""
    if rows is not None:
        if rows < min_share * replaces or (rows == 0 and not empty_ok):
            log(f'  REFUSED: {rows:,} rows is under {min_share:.0%} of the {replaces:,} it would replace; '
                f'{what or gold} left as it was')
            return False
        if rows == 0 and replaces == 0:
            return True
    if not dry_run:
        transaction(db, lambda: (db.execute(f'DELETE FROM {gold}{where}'), db.execute(f'INSERT INTO {gold} {select}')),
                    attempts=attempts, wait=wait, log=log)
    return True


def stale_asof_keys(db, gold, key_col, asof_col, input_dates, since=None):
    """Keys of `gold` that a late input has overtaken: the gold table stores, per row, the as-of date of the input it
    used (e.g. r_asof = the rate curve's date, the latest on or before the row's session), and `input_dates` (SQL
    yielding one DATE column) is the input's dates now. A key (a date column such as trade_date) is stale when the
    newest input date <= key is later than the oldest as-of date its rows used, or when some of its rows used none
    (NULL) and an input date <= key exists now. Keys >= `since` only (bounds the scan; None = all). An arrival
    watermark can't see this: the input (not the gold source) arrived late. Revised values under an as-of date that
    already existed are not detected. Returns the stale keys, ascending."""
    where = f" WHERE {key_col} >= DATE '{since}'" if since is not None else ''
    return [r[0] for r in db.execute(f"""
        WITH g AS (SELECT {key_col} AS k, CASE WHEN count(*) > count({asof_col}) THEN NULL
                                              ELSE min({asof_col}) END AS used
                   FROM {gold}{where} GROUP BY 1),
             i AS (SELECT DISTINCT d FROM ({input_dates}) t(d) WHERE d IS NOT NULL)
        SELECT g.k FROM g ASOF JOIN i ON i.d <= g.k
        WHERE g.used IS NULL OR i.d > g.used ORDER BY 1""").fetchall()]


def add_missing_columns(db, gold, table, log=print, *, column_types):
    """ALTER TABLE gold ADD COLUMN for every column column_types(table) (the domain's declared [(column, type)], e.g.
    Domain.column_types) lists that `gold` lacks (CREATE TABLE IF NOT EXISTS never adds one; ADD COLUMN appends, so
    new columns go at the END of the table-map entry). Returns the names added."""
    have = {r[0] for r in db.execute(f'DESCRIBE {gold}').fetchall()}
    added = [(c, t) for c, t in column_types(table) if c not in have]
    for col, sql_type in added:
        db.execute(f'ALTER TABLE {gold} ADD COLUMN {col} {sql_type}')
        log(f'{table}: added column {col} {sql_type}')
    return [c for c, _ in added]


class _Cancelled(RuntimeError):
    """A chunk that never started because another one failed."""


def gold_workers():
    """Chunk workers for run_chunks: env GOLD_WORKERS, default min(2, cpu // 2), at least 1. Workers share one DuckDB memory
    limit: 2 at 6GB measured best (greeks full build 5:46 -> 4:08); 3 needs ~10GB or it spills."""
    env = os.getenv('GOLD_WORKERS', '').strip()
    return max(1, int(env) if env else min(2, (os.cpu_count() or 2) // 2))


def run_chunks(work, chunks, db=None, workers=None, log=print):
    """[work(cur, chunk) for chunk in chunks], computed on `workers` threads (None: gold_workers()); results in chunk
    order. cur is a fresh db.cursor() per chunk: its own connection to the same DuckDB instance, so it sees the
    attached lake and tables in memory.main (the in-memory default database) but NOT the caller's temp tables or
    registered frames, and its own temp tables can't collide with another chunk's. All cursors share the instance's
    memory_limit and thread pool (one budget, not one per worker); DuckDB and most numpy ufuncs release the GIL.
    workers=1 (or a single chunk) runs in the calling thread on `db` itself, exactly the old sequential loop.
    A chunk that raises interrupts the running ones, cancels the rest and re-raises. work must only compute
    (query, numpy, local staging files): writes to the lake stay in the caller's one transaction."""
    chunks = list(chunks)
    workers = gold_workers() if workers is None else max(1, int(workers))
    if workers == 1 or len(chunks) <= 1:
        return [work(db, c) for c in chunks]
    if db is None:
        raise ValueError('run_chunks: workers > 1 needs db (each chunk gets a cursor of it)')
    lock, running, failed = threading.Lock(), set(), threading.Event()

    def one(chunk):
        cur = db.cursor()
        with lock:
            running.add(cur)
        try:
            if failed.is_set():  # checked after registering, so the interrupt pass can't miss a starting chunk
                raise _Cancelled('another chunk failed')
            return work(cur, chunk)
        except BaseException:
            failed.set()
            raise
        finally:
            with lock:
                running.discard(cur)
            cur.close()

    pool = ThreadPoolExecutor(max_workers=min(workers, len(chunks)), thread_name_prefix='gold-chunk')
    futures = [pool.submit(one, c) for c in chunks]
    try:
        wait_futures(futures, return_when=FIRST_EXCEPTION)
        errs = [f for f in futures if f.done() and not f.cancelled() and f.exception() is not None]
        bad = next((f for f in errs if not isinstance(f.exception(), _Cancelled)), errs[0] if errs else None)
        if bad is not None:
            exc = bad.exception()
            log(f'  chunk {futures.index(bad) + 1}/{len(chunks)} failed: {type(exc).__name__}: '
                f'{str(exc).splitlines()[0][:200] if str(exc) else ""}; the other chunks were stopped')
            raise exc
        return [f.result() for f in futures]
    finally:
        failed.set()  # a failure or the caller's KeyboardInterrupt: queued chunks start nothing, running ones stop
        for f in futures:
            f.cancel()
        # interrupt() only stops a query in flight: repeat until every started chunk has returned (a chunk between
        # two queries would otherwise start its next one)
        while not all(f.done() for f in futures):
            with lock:
                for cur in running:
                    cur.interrupt()
            wait_futures(futures, timeout=0.2)
        pool.shutdown(wait=True)


def build_all(builders, db, full=False, tables=None, log=print, dry_run=False, gold_schema='lake', **kw):
    """builders[table](db, gold=f'{gold_schema}.{table}', full=, log=, dry_run=, **kw) for every table (or those in
    `tables`). gold_schema='temp' is build_gold.py's --dry-run (temp copies). A table that raises duckdb.Error is
    logged and left as it was (its transaction rolled back), and the others still run. Returns {table: result}
    ({'error': message} for a failure)."""
    out = {}
    for table, fn in builders.items():
        if tables and table not in tables:
            continue
        t = time.time()
        try:
            out[table] = fn(db, gold=f'{gold_schema}.{table}', full=full, log=log, dry_run=dry_run, **kw)
        except duckdb.Error as exc:
            log(f'{table}: FAILED, left as it was: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}')
            out[table] = {'error': str(exc)}
        log(f'{table}: done in {time.time() - t:.1f}s')
    return out
