"""Read-only MCP server for the DuckLake: lets any MCP client (e.g. Claude Code) query the lake.

    .venv/bin/python mcp_lake.py        # stdio transport; registered in .mcp.json

Tools: list_tables, describe_table, query (SELECT/WITH/DESCRIBE/SUMMARIZE/EXPLAIN only).
The lake is attached READ_ONLY, and statements are type-checked before running. DuckDB memory_limit 2GB (unless
DUCKDB_MEMORY_LIMIT is set).
Results follow DuckDB CLI agent mode (https://duckdb.org/docs/2.0/clients/cli/agent_mode), which the Python
client lacks: compact Markdown tables, shown whole up to 1,000 rows and 10,000 bytes, else the first and last
rows; a footer with the row count; cells cut at 500 characters; errors as JSON.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
import json
import os
import threading
from collections import deque

from stock_lake.ingest import collectors  # (loads .env -> shared lake)
import duckdb
from mcp.server.fastmcp import FastMCP
from lakekit import reader
from stock_lake.core.lake import TABLES
from stock_lake.domain import DOMAINS, MARKETS

# Every Claude session starts its own server and they idle for hours: 2 GB each (6 GB until 2026-11-29) keeps a few
# of them from crowding out workers on the ~42 GB box. Big scans spill or fail; aggregate in SQL and filter by date.
MEMORY_LIMIT = os.getenv('DUCKDB_MEMORY_LIMIT') or '2GB'
A = MARKETS.alias  # catalog alias in SQL ('lake')
# Every registered domain whose shared catalog is configured ({prefix}DUCKLAKE_PG in .env), markets first. A domain
# without one is left out rather than attached as an empty local lake.
ATTACHED = [MARKETS] + [d for name, d in DOMAINS.items() if name != MARKETS.name and d.pg_dsn()]
OTHERS = [d for d in ATTACHED if d is not MARKETS]

ALLOWED = {duckdb.StatementType.SELECT, duckdb.StatementType.EXPLAIN}
MAX_ROWS = 1000         # agent mode .maxrows: a result this short (and within MAX_BYTES) is shown whole
MAX_BYTES = 10000       # agent mode .maxbytes; past either cap, the first and last rows are shown
MAX_CELL = 500          # agent mode .maxcellwidth
READ_CAP = 1_000_000    # rows read to count a result; past it the count is a lower bound and no tail is shown
TIMEOUT_S = 120         # interrupt runaway scans
mcp = FastMCP('stock-lake', instructions=(
    'Read-only SQL (DuckDB 2.0 dialect) over the stock-lake DuckLake. Tables live in the `lake` schema, '
    'e.g. SELECT * FROM lake.prices. Option contracts are OCC symbols (AAPL261204P00330000) in '
    'lake.option_bars.contract. Start with list_tables, then describe_table on the tables you need: the '
    'descriptions say how to filter, join and avoid known data traps. Prefer the views (security_master for '
    'universes and CIKs, prices_adjusted for split/total-return prices, sessions for trading days, '
    'dividends_clean, earnings_latest, ticker_history, open_interest_history) over raw tables. Aggregate in '
    'SQL rather than pulling raw rows, and always filter by symbol and date. Output follows DuckDB CLI agent '
    'mode (https://duckdb.org/docs/2.0/clients/cli/agent_mode): a Markdown table shown whole up to 1,000 rows '
    'and 10,000 bytes, else the first and last rows; a footer with the row count; cells cut at 500 characters; '
    'errors as JSON {"error_type", "message"}. DESCRIBE <query> gives a result\'s columns without running it, '
    'SUMMARIZE <query> gives column statistics (on a filtered query: whole big tables time out after 120 s), '
    'and duckdb_functions() describes functions.'
    + (' Other domains are attached too, each as its own catalog: '
       + '; '.join(f'`{d.alias}` ({d.name}: e.g. {d.alias}.{next(iter(d.tables), "?")})' for d in OTHERS)
       + '. Their tables are listed by list_tables with the catalog prefix; join across catalogs freely.'
       if OTHERS else '')))
_db, _lock = None, threading.Lock()
# Catalog name as clients write it after 'lake.': 'prices', or 'silver.prices' outside the main schema.
NAME = "CASE WHEN schema_name = 'main' THEN {n} ELSE schema_name || '.' || {n} END"


def db():
    global _db
    if _db is None:
        # Sandbox (lakekit.reader): only the lake's own storage is reachable (no reading .env or other local files),
        # and queries cannot change these settings back. Attach errors come back with secrets masked.
        override = os.getenv('DUCKDB_DATA_PATH_OVERRIDE')
        _db = reader.open(ATTACHED, memory_limit=MEMORY_LIMIT,
                          roots={d.name: d.local_root(collectors.ROOT) for d in ATTACHED},
                          allowed=[override.rstrip('/') + '/'] if override else None)
    return _db


def cell(v: Any):
    if v is None:
        return 'NULL'
    if isinstance(v, float):
        return f'{v:.10g}'
    t = str(v).replace('\r', ' ').replace('\n', ' ').replace('|', '\\|')
    return t if len(t) <= MAX_CELL else t[:MAX_CELL] + '…'


def md_row(values: Iterable[str]):
    return '| ' + ' | '.join(values) + ' |'


def error(error_type: str, message: str):
    """Errors as JSON, as in agent mode."""
    return json.dumps({'error_type': error_type, 'message': message[:1000]})


def db_error(exc: Exception):
    """A DuckDB exception as error(): its text starts with the type ('Binder Error: ...'). Secrets are masked."""
    text = reader.scrub(exc, ATTACHED)
    kind, sep, msg = text.partition(': ')
    return error(kind, msg) if sep and kind.endswith('Error') else error(type(exc).__name__, text)


def rows(n: int):
    return f'{n:,} row' + ('' if n == 1 else 's')


def table_text(cur: duckdb.DuckDBPyConnection, max_rows: int):
    """Agent-mode rendering: the whole result when it fits max_rows and MAX_BYTES, else as many first and last
    rows as fit (alternating), a '…' row between them, and the total row count."""
    cols = [d[0] for d in cur.description]
    head, tail, total, complete = [], deque(maxlen=max_rows), 0, True
    while chunk := cur.fetchmany(10_000):
        for r in chunk:
            (head.append((total, r)) if total < max_rows else tail.append((total, r)))
            total += 1
        if total >= READ_CAP:
            complete = False  # the rows after READ_CAP were never read: no tail, the count is a lower bound
            break
    known = head + ([] if not complete else list(tail))
    lines = [md_row(cols), md_row(['---'] * len(cols))]
    rendered = [md_row([cell(v) for v in r]) for _, r in known]
    budget = MAX_BYTES - sum(len(x) + 1 for x in lines)
    if complete and total <= max_rows and sum(len(x) + 1 for x in rendered) <= budget:
        return '\n'.join(lines + rendered + [rows(total)])
    lo, hi, top, bottom = 0, len(known) - 1, [], []
    while lo <= hi and len(top) + len(bottom) < max_rows:
        take_top = not complete or len(top) <= len(bottom)
        line = rendered[lo if take_top else hi]
        if len(line) + 1 > budget:
            break
        budget -= len(line) + 1
        if take_top:
            top.append(line)
            lo += 1
        else:
            bottom.append(line)
            hi -= 1
    lines += top + [md_row(['…'] * len(cols))] + bottom[::-1]
    count = rows(total) if complete else f'more than {READ_CAP:,} rows (stopped reading)'
    shown = f'the first {len(top):,}' + (f' and last {len(bottom):,}' if bottom else '')
    return '\n'.join(lines + [f'{count}, showing {shown}; aggregate in SQL, select fewer columns, or add LIMIT'])


def first_sentence(text: str | None, limit: int = 220):
    text = ' '.join((text or '').split())
    end = text.find('. ')
    text = text[:end + 1] if 0 < end < limit else text
    return text if len(text) <= limit else text[:limit - 1] + '…'


@mcp.tool()
def list_tables() -> str:
    """List lake tables (with row counts) and views, each with a one-line summary. Views are cleaned,
    point-in-time-safe shapes (security_master, prices_adjusted, sessions, ...); prefer them over raw tables.
    Names with a schema (silver.prices) are queried as lake.silver.prices: silver.<table> is the bronze table
    lake.<table> normalized, with rows breaking a data rule left out (listed in silver.quarantine).
    Call describe_table for the full description and per-column notes before querying."""
    with _lock:
        tables = db().execute(f"""SELECT {NAME.format(n='table_name')}, estimated_size, comment FROM duckdb_tables()
                                  WHERE database_name=? ORDER BY schema_name <> 'main', 1""", [A]).fetchall()
        views = db().execute(f"""SELECT {NAME.format(n='view_name')}, comment FROM duckdb_views()
                                 WHERE database_name=? ORDER BY schema_name <> 'main', 1""", [A]).fetchall()
        other = {}
        for d in OTHERS:  # other catalogs: names carry their catalog prefix (web.bronze.events)
            full = f"{d.alias} || '.' || schema_name || '.' || {{n}}".replace(d.alias, "'" + d.alias + "'", 1)
            other[d.alias] = (
                db().execute(f"SELECT {full.format(n='table_name')}, estimated_size, comment FROM duckdb_tables() "
                             "WHERE database_name=? ORDER BY 1", [d.alias]).fetchall(),
                db().execute(f"SELECT {full.format(n='view_name')}, comment FROM duckdb_views() "
                             "WHERE database_name=? ORDER BY 1", [d.alias]).fetchall())
    lines = ['TABLES (name, ~rows: summary)']
    lines += [f'{t} ({n:,}): {first_sentence(c)}' for t, n, c in tables]
    lines += ['', 'VIEWS (name: summary)'] + [f'{v}: {first_sentence(c)}' for v, c in views]
    for alias, (ot, ov) in other.items():
        lines += ['', f'CATALOG {alias} (query as written)']
        lines += [f'{t} ({n:,}): {first_sentence(c)}' for t, n, c in ot]
        lines += [f'{v} (view): {first_sentence(c)}' for v, c in ov]
    return '\n'.join(lines)


@mcp.tool()
def describe_table(table: str) -> str:
    """Full description of one lake table or view: what it holds, grain and key, date coverage, how to
    filter and join it, known traps, then every column with its type and meaning."""
    table = table.strip()
    dom = next((d for d in OTHERS if table.startswith(d.alias + '.')), MARKETS)
    alias = dom.alias
    table = table[len(alias) + 1:] if table.startswith(alias + '.') else table
    schema, _, name = table.rpartition('.')
    key = [alias, schema or 'main', name]
    with _lock:
        tc = db().execute("SELECT comment FROM duckdb_tables() WHERE database_name=? AND schema_name=? "
                          "AND table_name=?", key).fetchone()
        vc = None if tc else db().execute(
            "SELECT comment FROM duckdb_views() WHERE database_name=? AND schema_name=? AND view_name=?",
            key).fetchone()
        cols = db().execute("""SELECT column_name, data_type, comment FROM duckdb_columns()
                               WHERE database_name=? AND schema_name=? AND table_name=?
                               ORDER BY column_index""", key).fetchall()
    if not (tc or vc or cols):
        return f'no table or view named {table!r}; call list_tables'
    if vc:  # a view's comment already lists its columns
        types = ', '.join(f'{c} {t}' for c, t, _ in cols)
        return f'VIEW {alias}.{table}\n{vc[0] or ""}\n\nTypes: {types}'
    keys = (TABLES if dom is MARKETS else dom.tables).get(table, (None,))[0]
    out = [f'TABLE {alias}.{table}' + (f'  (key: {keys})' if keys else ''), (tc[0] or '') if tc else '', '', 'Columns:']
    out += [f'- {c} {t}: {d or ""}' for c, t, d in cols]
    return '\n'.join(out)


@mcp.tool()
def query(sql: str, max_rows: int = MAX_ROWS) -> str:
    """Run one read-only SQL statement (SELECT / WITH / DESCRIBE / SUMMARIZE / EXPLAIN) against the lake.
    Returns a Markdown table (DuckDB agent mode): whole up to max_rows (default and max 1000) and 10,000 bytes,
    else the first and last rows, with the row count in a footer; errors come back as JSON. Do the work in SQL
    (GROUP BY, window functions, LIMIT, only needed columns) instead of fetching rows."""
    try:
        stmts = duckdb.extract_statements(sql)
    except duckdb.Error as exc:
        return db_error(exc)
    if len(stmts) != 1:
        return error('Invalid Input Error', f'send exactly one statement, got {len(stmts)}')
    if stmts[0].type not in ALLOWED:
        return error('Permission Error', f'{stmts[0].type.name} statements are not allowed (read-only server)')
    with _lock:
        con = db()
        timer = threading.Timer(TIMEOUT_S, con.interrupt)
        timer.start()
        try:
            return table_text(con.execute(sql), max(1, min(int(max_rows), MAX_ROWS)))
        except duckdb.InterruptException:
            return error('Interrupt Error', f'query exceeded {TIMEOUT_S}s and was cancelled; filter by symbol/date '
                                            'or aggregate')
        except duckdb.Error as exc:
            return db_error(exc)
        finally:
            timer.cancel()


if __name__ == '__main__':
    mcp.run()
