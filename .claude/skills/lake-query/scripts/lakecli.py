#!/usr/bin/env python3
"""Read-only SQL against the prod stock-lake, for agents and long results. Nothing here can write.

    .venv/bin/python .claude/skills/lake-query/scripts/lakecli.py "SELECT ..."              # table, first 50 rows
    .venv/bin/python .claude/skills/lake-query/scripts/lakecli.py -f q.sql --format csv --limit 0
    .venv/bin/python .claude/skills/lake-query/scripts/lakecli.py \
        "SELECT * FROM lake.prices_adjusted WHERE symbol = ? AND trade_date >= ?" --params '["MSFT", "2026-11-01"]'
    .venv/bin/python .claude/skills/lake-query/scripts/lakecli.py --tables silver     # names + one-line summaries
    .venv/bin/python .claude/skills/lake-query/scripts/lakecli.py --describe silver.index_prices

Attaches the lake READ_ONLY and sandboxed via lakekit.reader.open(MARKETS) after `import collectors` (which loads
.env), from any cwd. One statement per call: SELECT / WITH / DESCRIBE / SUMMARIZE / EXPLAIN / FROM / SHOW / VALUES.
Rows go to stdout; the footer (row count, elapsed time) to stderr. Exit 1 on a SQL error, 2 on a refused statement
or a missing prod catalog.
"""
import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path


def repo_root():
    for p in Path(__file__).resolve().parents:
        if (p / 'stock_lake' / 'core' / 'lake.py').exists():  # the real module (root lake.py is a shim)
            return p
    sys.exit('lakecli: no stock-lake checkout (stock_lake/core/lake.py) above this script')


REPO = repo_root()
sys.path.insert(0, str(REPO))
ALLOWED_FIRST = ('SELECT', 'WITH', 'DESCRIBE', 'SUMMARIZE', 'EXPLAIN', 'FROM', 'SHOW', 'VALUES', '(')
# Masked on top of every domain's connection settings (lakekit.reader.scrub).
SECRET_KEYS = ('ALPACA_API_KEY', 'ALPACA_SECRET_KEY', 'APCA_API_KEY_ID', 'APCA_API_SECRET_KEY')
A = 'lake'  # catalog alias in SQL; set from MARKETS.alias in connect()


def scrub(text):
    """Error text with every secret-looking env value masked (a failed ATTACH can echo the connection string)."""
    from lakekit import reader
    from stock_lake.domain import MARKETS
    return reader.scrub(text, [MARKETS], extra=SECRET_KEYS)


def first_keyword(sql):
    s = sql.lstrip()
    while s.startswith('--') or s.startswith('/*'):  # skip leading comments
        s = s.split('\n', 1)[1].lstrip() if s.startswith('--') else s.split('*/', 1)[-1].lstrip()
    return s[:1] if s.startswith('(') else s.split(None, 1)[0].upper() if s else ''


def check_sql(duckdb, sql):
    try:
        stmts = duckdb.extract_statements(sql)
    except duckdb.Error as exc:
        sys.exit(f'lakecli: parse error: {exc}')
    if len(stmts) != 1:
        sys.exit(f'lakecli: send exactly one statement, got {len(stmts)}')
    kw = first_keyword(sql)
    if stmts[0].type not in (duckdb.StatementType.SELECT, duckdb.StatementType.EXPLAIN) or kw not in ALLOWED_FIRST:
        print(f'lakecli: refused {stmts[0].type.name} statement (read-only: {", ".join(ALLOWED_FIRST)})',
              file=sys.stderr)
        sys.exit(2)


def connect(memory_gb):
    global A
    import collectors  # noqa: F401  loads .env: without it the attach would be an empty local lake
    from lakekit import reader
    from stock_lake.domain import MARKETS
    A = MARKETS.alias
    scratch = Path(tempfile.gettempdir()) / 'stock-lake-ro'
    spill = scratch / 'duckdb_tmp'
    os.environ['DUCKDB_TEMP_DIR'] = str(spill)
    try:
        # Same sandbox as mcp_lake.py: only the lake's own storage is reachable, settings locked.
        db = reader.open(MARKETS, require_shared=True, roots={MARKETS.name: scratch / 'lake'},
                         memory_limit=f'{memory_gb}GB' if memory_gb else os.getenv('DUCKDB_MEMORY_LIMIT') or '4GB')
    except RuntimeError as exc:  # attach failure: exit 1; no prod catalog configured: exit 2
        text = scrub(exc)
        if text.startswith('attach failed'):
            sys.exit(f'lakecli: {text}')
        print(f'lakecli: {text}', file=sys.stderr)
        sys.exit(2)
    return db, spill / str(os.getpid())


def cell(v, width):
    if v is None:
        return 'NULL'
    t = f'{v:.10g}' if isinstance(v, float) else str(v)
    t = t.replace('\n', ' ').replace('\r', ' ')
    return t if len(t) <= width else t[:width - 1] + '…'


def render_table(cols, rows, width):
    cells = [[cell(v, width) for v in r] for r in rows]
    w = [max([len(c)] + [len(r[i]) for r in cells]) for i, c in enumerate(cols)]
    line = lambda vals: '  '.join(v.ljust(w[i]) for i, v in enumerate(vals)).rstrip()
    out = [line(cols), line(['-' * x for x in w])] + [line(r) for r in cells]
    return '\n'.join(out)


def jsonable(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return str(v)


def list_objects(db, pattern):
    like = f'%{pattern}%' if pattern else '%'
    rows = db.execute("""
        SELECT kind, name, comment FROM (
          SELECT 'table' AS kind, CASE WHEN schema_name = 'main' THEN table_name ELSE schema_name || '.' || table_name END AS name,
                 comment FROM duckdb_tables() WHERE database_name = $alias
          UNION ALL
          SELECT 'view', CASE WHEN schema_name = 'main' THEN view_name ELSE schema_name || '.' || view_name END, comment
          FROM duckdb_views() WHERE database_name = $alias)
        WHERE name ILIKE $like ORDER BY kind, name LIKE 'silver.%', name""", {'alias': A, 'like': like}).fetchall()
    for kind, name, comment in rows:
        text = ' '.join((comment or '').split())
        end = text.find('. ')
        print(f'{kind:5}  {name}: {text[:end + 1] if 0 < end < 160 else text[:160]}')
    sys.stdout.flush()
    print(f'{len(rows)} objects', file=sys.stderr)


def describe(db, name):
    name = name[len(A) + 1:] if name.startswith(A + '.') else name
    schema, _, obj = name.rpartition('.')
    key = [A, schema or 'main', obj]
    c = db.execute("""SELECT comment FROM duckdb_tables() WHERE database_name = ? AND schema_name = ? AND table_name = ?
                      UNION ALL SELECT comment FROM duckdb_views() WHERE database_name = ? AND schema_name = ?
                      AND view_name = ?""", key + key).fetchone()
    cols = db.execute("""SELECT column_name, data_type, coalesce(comment, '') FROM duckdb_columns()
                         WHERE database_name = ? AND schema_name = ? AND table_name = ? ORDER BY column_index""",
                      key).fetchall()
    if not c and not cols:
        sys.exit(f'lakecli: no table or view {A}.{name}')
    print(f'{A}.{name}\n{(c[0] if c else "") or ""}\n')
    for col, typ, doc in cols:
        print(f'- {col} {typ}' + (f': {doc}' if doc else ''))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('sql', nargs='?', help='one read-only statement (or use -f)')
    ap.add_argument('-f', '--file', help='read the statement from this file')
    ap.add_argument('--format', choices=('agent', 'table', 'csv', 'json'), default='agent',
                    help='agent (default): tab-separated, no padding, fewest tokens; table: aligned for humans')
    ap.add_argument('--limit', type=int, default=20, help='rows to print (0 = all); the footer still counts every row')
    ap.add_argument('--overview', action='store_true',
                    help='every table: rows and date range from the catalog alone (no Parquet read), one line each')
    ap.add_argument('--params', help='bound parameters as JSON: a list for ? / $1, an object for $name')
    ap.add_argument('--width', type=int, default=60, help='max cell width in table format')
    ap.add_argument('--timeout', type=int, default=300, help='interrupt the query after N seconds')
    ap.add_argument('--memory-gb', type=int, help='DuckDB memory_limit (default 4)')
    ap.add_argument('--tables', nargs='?', const='', metavar='PATTERN',
                    help='list tables and views (silver included) whose name contains PATTERN')
    ap.add_argument('--describe', metavar='NAME', help='comment and columns of one table or view (silver.x ok)')
    a = ap.parse_args()

    import duckdb
    sql = None
    if a.tables is None and not a.describe and not a.overview:
        sql = Path(a.file).read_text() if a.file else a.sql
        if not sql or not sql.strip():
            ap.error('give SQL, -f FILE, --tables or --describe')
        sql = sql.strip().rstrip(';')
        check_sql(duckdb, sql)
    params = json.loads(a.params) if a.params else None

    t0 = time.time()
    db, spill = connect(a.memory_gb)
    try:
        if a.overview:
            from duckpond import catalog_counts
            print('table\trows\tfirst\tlast')
            for t, (n, lo, hi) in sorted(catalog_counts(db).items()):
                print(f'{t}\t{n}\t{lo or ""}\t{hi or ""}')
            return 0
        if a.tables is not None:
            return list_objects(db, a.tables)
        if a.describe:
            return describe(db, a.describe)
        timer = threading.Timer(a.timeout, db.interrupt)
        timer.start()
        t1 = time.time()
        try:
            cur = db.execute(sql, params) if params is not None else db.execute(sql)
            cols = [d[0] for d in cur.description]
            limit = a.limit if a.limit > 0 else None
            shown, total = [], 0
            while chunk := cur.fetchmany(10_000):
                if limit is None or len(shown) < limit:
                    shown += chunk[:None if limit is None else limit - len(shown)]
                total += len(chunk)
        except duckdb.InterruptException:
            print(f'lakecli: cancelled after {a.timeout}s; filter by symbol/contract range and date, or aggregate',
                  file=sys.stderr)
            return 1
        except duckdb.Error as exc:
            print(f'lakecli: {scrub(exc)}', file=sys.stderr)
            return 1
        finally:
            timer.cancel()
        if a.format == 'agent':
            print('\t'.join(cols))
            for r in shown:
                print('\t'.join('' if v is None else str(v)[:a.width] for v in r))
        elif a.format == 'table':
            print(render_table(cols, shown, a.width))
        elif a.format == 'csv':
            w = csv.writer(sys.stdout)
            w.writerow(cols)
            w.writerows(shown)
        else:
            print(json.dumps([{c: jsonable(v) for c, v in zip(cols, r)} for r in shown], indent=1))
        sys.stdout.flush()
        more = f', showing {len(shown):,}' if len(shown) < total else ''
        print(f'{total:,} rows{more} | query {time.time() - t1:.2f}s, total {time.time() - t0:.2f}s', file=sys.stderr)
        return 0
    finally:
        shutil.rmtree(spill, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
