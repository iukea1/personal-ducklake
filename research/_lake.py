"""Read-only prod lake connection for research studies (same sandbox as lakecli and the MCP server).

    from research._lake import REPO, connect, show
    db = connect('8GB')          # lakekit.reader.open(MARKETS, require_shared=True): READ_ONLY, sandboxed
    show(db, 'SELECT ...')       # prints tab-separated rows; returns them

Studies may create TEMP tables in the connection's in-memory DuckDB; nothing can be written to the lake. The
connection can't read local files either (sandbox), so pass SQL text in, never paths. Never print the env.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))


def connect(memory_limit='8GB'):
    """A read-only, sandboxed DuckDB connection with the prod markets lake attached as `lake`."""
    import collectors  # noqa: F401  loads .env (walks up from the checkout); without it the attach is an empty local lake
    from lakekit import reader
    from stock_lake.domain import MARKETS
    scratch = Path(tempfile.gettempdir()) / 'stock-lake-research'
    os.environ['DUCKDB_TEMP_DIR'] = str(scratch / 'duckdb_tmp' / str(os.getpid()))
    try:
        return reader.open(MARKETS, require_shared=True, memory_limit=memory_limit,
                           roots={MARKETS.name: scratch / 'lake'})
    except RuntimeError as exc:  # message is already scrubbed of connection secrets
        sys.exit(f'research: {exc}')


def show(db, sql, maxrows=200, out=print):
    """Run one statement; print a tab-separated result (or `-- ok`) with its row count and time. Returns the rows."""
    t = time.time()
    cur = db.execute(sql)
    if cur.description is None:
        out(f'-- ok ({time.time() - t:.1f}s)')
        return None
    rows = cur.fetchall()
    out('\t'.join(d[0] for d in cur.description))
    for r in rows[:maxrows]:
        out('\t'.join('' if v is None else (f'{v:.4f}' if isinstance(v, float) else str(v)) for v in r))
    out(f'-- {len(rows)} rows ({time.time() - t:.1f}s)')
    return rows
