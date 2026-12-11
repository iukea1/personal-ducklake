"""Under the Pond: read-only views of how the DuckLake works, served by duckpond.py at /lake.

A DuckLake is a catalog database (Postgres here, SQLite in tests) that knows what exists, plus
Parquet files in a bucket that hold the rows. Everything below reads the catalog tables directly
(the `__ducklake_metadata_lake` database DuckDB attaches) and the Parquet files they point at:

    events(after)        snapshots committed after `after`, with the files each added or retired
    overview()           catalog tables and sizes, live Parquet files per lake table (the file wall)
    table(name, value)   schema, sort keys, files with key min/max, rows, files a key lookup opens
    parquet(table, id)   one file's row groups, column chunks and first rows
    catalog(name)        latest rows of one catalog table

Every name a request supplies is checked against TABLES or the catalog's own table list, file ids are
resolved to paths through the catalog, and lookup values are bound parameters.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import math
import threading
import time
from decimal import Decimal

import duckdb

from lakekit import reader
from stock_lake.core.lake import SORTED_BY, TABLES, column_types
from stock_lake.domain import MARKETS

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

A = MARKETS.alias           # the catalog in SQL ('lake')
M = MARKETS.metadata_db()   # its DuckLake catalog database ('__ducklake_metadata_lake')

# Catalog tables worth looking at, in reading order, with what they hold.
CATALOG = {
    'ducklake_snapshot': 'One row per commit. The lake "as of" any moment is just a snapshot id.',
    'ducklake_snapshot_changes': 'What each commit did: inserted_into_table:6, inlined_insert:2, merge_adjacent:21 ...',
    'ducklake_data_file': 'Every Parquet data file: path, rows, bytes, and the snapshot range it is live for.',
    'ducklake_delete_file': 'Parquet files listing deleted row positions of a data file (DELETE without rewriting).',
    'ducklake_file_column_stats': 'min / max / nulls per column per file. Queries read this to skip files.',
    'ducklake_files_scheduled_for_deletion': 'Files no snapshot needs any more, waiting for cleanup_old_files.',
    'ducklake_inlined_data_tables': 'Tiny inserts (< 10 rows) live in catalog tables instead of Parquet until flushed.',
    'ducklake_table': 'Tables, with the snapshot range each version is valid for.',
    'ducklake_column': 'Columns and types for each table version.',
    'ducklake_table_stats': 'Row count and bytes per table.',
    'ducklake_table_column_stats': 'min / max per column across a whole table.',
    'ducklake_sort_info': 'SET SORTED BY, per table.',
    'ducklake_sort_expression': 'The sort keys themselves.',
    'ducklake_metadata': 'Lake-wide settings: data_path, parquet_compression, format version.',
    'ducklake_schema': 'Schemas (just "main" here) and their folder in the bucket.',
    'ducklake_view': 'View definitions (options_derived, options_surface_summary).',
}
# Newest-first column for catalog tables that grow.
NEWEST = {'ducklake_snapshot': 'snapshot_id', 'ducklake_snapshot_changes': 'snapshot_id',
          'ducklake_data_file': 'data_file_id', 'ducklake_delete_file': 'delete_file_id',
          'ducklake_file_column_stats': 'data_file_id', 'ducklake_files_scheduled_for_deletion': 'data_file_id',
          'ducklake_column': 'column_id', 'ducklake_table': 'table_id'}
WALL_TILES = 150  # newest files per table on the file wall
TABLE_FILES = 400  # files listed in the table explorer
OVERVIEW_TTL = 3


def cell(v: Any):
    """JSON-safe value: no NaN/inf (JSON.parse rejects them), dates and decimals as text."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (bytes, bytearray)):
        return v.hex()[:64]
    return str(v)


def result(cur: duckdb.DuckDBPyConnection, sql: str, args: Sequence[Any] = ()):
    cur.execute(sql, list(args))
    cols = [d[0] for d in cur.description]
    return cols, [[cell(v) for v in row] for row in cur.fetchall()]


def split_changes(text: str | None, names: dict[int, str]):
    """'inserted_into_table:6,deleted_from_table:6' -> [{'kind':..., 'table':...}]."""
    out = []
    for part in (text or '').split(','):
        kind, _, arg = part.partition(':')
        arg = arg.strip().strip('"')
        table = names.get(int(arg)) if arg.isdigit() else (arg.split('.')[-1].strip('"') or None)
        out.append({'kind': kind.strip(), 'table': table})
    return [c for c in out if c['kind']]


class Inspector:
    def __init__(self, root: str | Path):
        self.root, self.lock, self.db = root, threading.Lock(), None
        self.cache, self.cache_at = None, 0

    def _connection(self):
        with self.lock:
            if self.db is None:
                # Not sandboxed: the explorer reads the catalog database and Parquet footers by path.
                self.db = reader.open(MARKETS, sandbox=False, roots={MARKETS.name: self.root})
            return self.db

    def run(self, fn: Callable[..., Any], *args: Any):
        db = self._connection()
        cur = db.cursor()  # one connection per request; they share the attached lake
        try:
            return fn(cur, *args)
        except duckdb.Error:
            with self.lock:  # reconnect next time (catalog restart, network blip)
                if self.db is db:
                    try:
                        db.close()
                    except Exception:
                        pass
                    self.db = None
            raise
        finally:
            try:
                cur.close()
            except Exception:
                pass

    # -- helpers ------------------------------------------------------------------------------
    @staticmethod
    def _names(cur: duckdb.DuckDBPyConnection):
        """table_id -> name for the lake's tables (latest version)."""
        return dict(cur.execute(f'''SELECT table_id, arg_max(table_name, begin_snapshot) FROM {M}.ducklake_table
                                    GROUP BY 1''').fetchall())

    @staticmethod
    def _backend(cur: duckdb.DuckDBPyConnection):
        return MARKETS.backend()  # the rule attach uses

    @staticmethod
    def _table_id(cur: duckdb.DuckDBPyConnection, name: str):
        row = cur.execute(f'SELECT table_id FROM {M}.ducklake_table WHERE table_name = ? AND end_snapshot IS NULL',
                          [name]).fetchone()
        return row and row[0]

    @staticmethod
    def _file_path(cur: duckdb.DuckDBPyConnection, file_id: int):
        """Full path of a data file: data_path / schema path / table path / file path (each may be absolute)."""
        row = cur.execute(f'''SELECT f.path, f.path_is_relative, t.path, t.path_is_relative, s.path, s.path_is_relative,
                (SELECT value FROM {M}.ducklake_metadata WHERE key = 'data_path' AND scope IS NULL), t.table_name
            FROM {M}.ducklake_data_file f JOIN {M}.ducklake_table t ON t.table_id = f.table_id AND t.end_snapshot IS NULL
            JOIN {M}.ducklake_schema s ON s.schema_id = t.schema_id AND s.end_snapshot IS NULL
            WHERE f.data_file_id = ?''', [file_id]).fetchone()
        if not row:
            return None, None
        f, f_rel, t, t_rel, s, s_rel, data_path, table = row
        if not f_rel:
            return f, table
        schema_dir = data_path + s if s_rel else s
        table_dir = schema_dir + t if t_rel else t
        return table_dir + f, table

    @staticmethod
    def _sort_keys(cur: duckdb.DuckDBPyConnection):
        keys = {}
        for table, expr in cur.execute(f'''
                SELECT t.table_name, e.expression FROM {M}.ducklake_sort_info s
                JOIN {M}.ducklake_sort_expression e USING (sort_id, table_id)
                JOIN {M}.ducklake_table t USING (table_id)
                WHERE s.end_snapshot IS NULL AND t.end_snapshot IS NULL
                ORDER BY t.table_name, e.sort_key_index''').fetchall():
            keys.setdefault(table, []).append(expr)
        return keys

    @staticmethod
    def _inlined_rows(cur: duckdb.DuckDBPyConnection):
        """Live rows per table still inlined in the catalog (not yet in Parquet)."""
        tabs = cur.execute(f'SELECT table_id, table_name FROM {M}.ducklake_inlined_data_tables').fetchall()
        if not tabs:
            return {}
        sql = ' UNION ALL '.join(
            f'SELECT {int(tid)} AS table_id, count(*) AS n FROM {M}.{name} WHERE _ducklake_end_snapshot IS NULL'
            for tid, name in tabs if name.replace('_', '').isalnum())
        out = {}
        for tid, n in cur.execute(f'SELECT table_id, sum(n) FROM ({sql}) GROUP BY 1').fetchall():
            out[tid] = int(n)
        return out

    # -- endpoints ----------------------------------------------------------------------------
    def events(self, cur: Any, after: int = -1, limit: int = 150):
        head, oldest, count = cur.execute(
            f'SELECT max(snapshot_id), min(snapshot_id), count(*) FROM {M}.ducklake_snapshot').fetchone()
        scheduled = cur.execute(f'SELECT count(*) FROM {M}.ducklake_files_scheduled_for_deletion').fetchone()[0]
        base = {'head': head, 'oldest': oldest, 'snapshots': count, 'scheduled': scheduled, 'events': []}
        if head is None:
            return base
        first = after is None or after < 0
        rows = cur.execute(f'''SELECT s.snapshot_id, s.snapshot_time, c.changes_made, c.author, c.commit_message,
                s.next_file_id FROM {M}.ducklake_snapshot s LEFT JOIN {M}.ducklake_snapshot_changes c USING (snapshot_id)
            WHERE s.snapshot_id > ? ORDER BY 1 DESC LIMIT ?''', [-1 if first else after, 40 if first else limit]).fetchall()
        rows.reverse()
        if not rows:
            return base
        lo, hi = rows[0][0], rows[-1][0]
        # A commit creates the file ids between the previous snapshot's next_file_id and its own. (begin_snapshot
        # can't say: compaction output keeps its inputs' earliest begin_snapshot so time travel still works.)
        prev = cur.execute(f'SELECT max_by(next_file_id, snapshot_id) FROM {M}.ducklake_snapshot WHERE snapshot_id < ?',
                           [lo]).fetchone()[0]
        made, start = [], prev if prev is not None else 0
        for sid, *_, next_id in rows:
            made.append((start, next_id, sid))
            start = next_id
        names = self._names(cur)
        files = {}

        def add(snap: int, side: str, tid: int, kind: str, n: int | None, size: int | None):
            agg = files.setdefault(snap, {}).setdefault(side, {}).setdefault(
                names.get(tid, f'table {tid}'), {'files': 0, 'rows': 0, 'bytes': 0, 'deletes': 0})
            agg['files'] += kind == 'data'
            agg['deletes'] += kind == 'delete'
            agg['rows'] += n or 0
            agg['bytes'] += size or 0

        first_id = made[0][0]
        for kind, fid, tid, ended, n, size in cur.execute(f'''
                SELECT 'data', data_file_id, table_id, end_snapshot, record_count, file_size_bytes FROM {M}.ducklake_data_file
                WHERE data_file_id >= ? OR end_snapshot BETWEEN ? AND ?
                UNION ALL
                SELECT 'delete', delete_file_id, table_id, end_snapshot, delete_count, file_size_bytes FROM {M}.ducklake_delete_file
                WHERE delete_file_id >= ? OR end_snapshot BETWEEN ? AND ?''', [first_id, lo, hi] * 2).fetchall():
            for a, b, sid in made:
                if a <= fid < b:
                    add(sid, 'added', tid, kind, n, size)
                    break
            if ended is not None and lo <= ended <= hi:
                add(ended, 'removed', tid, kind, n, size)
        base['events'] = [{'id': sid, 'at': cell(at), 'changes': split_changes(changes, names), 'author': author,
                           'message': message, **files.get(sid, {})} for sid, at, changes, author, message, _ in rows]
        base['history'] = first
        return base

    def overview(self, cur: Any):
        with self.lock:
            if self.cache and time.time() - self.cache_at < OVERVIEW_TTL:
                return self.cache
        names = self._names(cur)
        live = {n for (n,) in cur.execute(
            f'SELECT table_name FROM {M}.ducklake_table WHERE end_snapshot IS NULL').fetchall()}
        backend = self._backend(cur)
        catalog = []
        if backend == 'postgres':
            stats = {r[0]: r[1:] for r in cur.execute(f'''SELECT * FROM postgres_query('{M}',
                'SELECT relname::text, n_live_tup::bigint, pg_total_relation_size(relid)::bigint FROM pg_stat_user_tables')''').fetchall()}
            inl = [(k, v) for k, v in stats.items() if k.startswith('ducklake_inlined_data_') and k != 'ducklake_inlined_data_tables']
            for name, about in CATALOG.items():
                if name in stats:
                    catalog.append({'name': name, 'rows': stats[name][0], 'bytes': stats[name][1], 'about': about,
                                    'approx': True})
            if inl:
                catalog.append({'name': 'ducklake_inlined_data_*', 'rows': sum(v[0] for _, v in inl),
                                'bytes': sum(v[1] for _, v in inl), 'approx': True,
                                'about': f'{len(inl)} per-table inline stores: rows waiting to be flushed to Parquet.'})
        else:
            for name, about in CATALOG.items():
                try:
                    n = cur.execute(f'SELECT count(*) FROM {M}.{name}').fetchone()[0]
                except duckdb.Error:
                    continue
                catalog.append({'name': name, 'rows': n, 'bytes': None, 'about': about, 'approx': False})
        inlined = self._inlined_rows(cur)
        sort_keys = self._sort_keys(cur)
        agg = {tid: (n, size, rows) for tid, n, size, rows in cur.execute(f'''
            SELECT table_id, count(*), sum(file_size_bytes), sum(record_count) FROM {M}.ducklake_data_file
            WHERE end_snapshot IS NULL GROUP BY 1''').fetchall()}
        dels = dict(cur.execute(f'''SELECT table_id, count(*) FROM {M}.ducklake_delete_file
            WHERE end_snapshot IS NULL GROUP BY 1''').fetchall())
        tiles = {}
        for tid, fid, size, rows, began in cur.execute(f'''
                SELECT table_id, data_file_id, file_size_bytes, record_count, begin_snapshot FROM (
                  SELECT *, row_number() OVER (PARTITION BY table_id ORDER BY data_file_id DESC) AS rn
                  FROM {M}.ducklake_data_file WHERE end_snapshot IS NULL) WHERE rn <= ?''', [WALL_TILES]).fetchall():
            tiles.setdefault(tid, []).append([fid, size, rows, began])
        tables = []
        for tid, name in names.items():
            if name not in TABLES or name not in live:
                continue
            n, size, rows = agg.get(tid, (0, 0, 0))
            tables.append({'table': name, 'files': n, 'bytes': int(size or 0), 'rows': int(rows or 0),
                           'deletes': dels.get(tid, 0), 'inlined': inlined.get(tid, 0),
                           'sorted_by': sort_keys.get(name, []), 'tiles': tiles.get(tid, [])})
        tables.sort(key=lambda t: -t['bytes'])
        options = {k: v for k, v in cur.execute(
            f"SELECT option_name, value FROM ducklake_options('{A}') WHERE scope = 'GLOBAL'").fetchall()}
        out = {'backend': backend, 'catalog': catalog, 'tables': tables, 'options': options,
               'data_path': options.get('data_path'), 'at': time.time()}
        with self.lock:
            self.cache, self.cache_at = out, time.time()
        return out

    def table(self, cur: duckdb.DuckDBPyConnection, name: str, value: str | None = None):
        if name not in TABLES:
            raise KeyError(name)
        tid = self._table_id(cur, name)
        types = dict(column_types(name))
        sort = self._sort_keys(cur).get(name, []) or list(SORTED_BY.get(name, ()))
        keys = TABLES[name][0].split(',')
        lookup = next((c for c in sort + keys if c in types), keys[0])
        cur.execute(f'''CREATE OR REPLACE TEMP TABLE pond_files AS
            SELECT f.data_file_id AS id, f.record_count AS rows, f.file_size_bytes AS bytes, f.begin_snapshot AS snapshot,
                   f.row_group_count AS row_groups, st.min_value AS lo, st.max_value AS hi, coalesce(d.n, 0) AS deletes
            FROM {M}.ducklake_data_file f
            LEFT JOIN {M}.ducklake_column c ON c.table_id = f.table_id AND c.column_name = ? AND c.end_snapshot IS NULL
            LEFT JOIN {M}.ducklake_file_column_stats st ON st.data_file_id = f.data_file_id AND st.column_id = c.column_id
            LEFT JOIN (SELECT data_file_id, count(*) AS n FROM {M}.ducklake_delete_file WHERE end_snapshot IS NULL
                       GROUP BY 1) d ON d.data_file_id = f.data_file_id
            WHERE f.table_id = ? AND f.end_snapshot IS NULL''', [lookup, tid])
        files = cur.execute('SELECT * FROM pond_files ORDER BY id DESC').fetchall()
        out = {'table': name, 'columns': [[c, t] for c, t in column_types(name)], 'keys': keys, 'sorted_by': sort,
               'lookup': lookup, 'file_count': len(files),
               'files': [{'id': f[0], 'rows': f[1], 'bytes': f[2], 'snapshot': f[3], 'row_groups': f[4],
                          'min': cell(f[5]), 'max': cell(f[6]), 'deletes': f[7]} for f in files[:TABLE_FILES]],
               'total_rows': sum(f[1] or 0 for f in files), 'total_bytes': sum(f[2] or 0 for f in files)}
        sql_type = types[lookup]
        where, args = '', []
        if value not in (None, ''):
            where, args = f' WHERE {lookup} = TRY_CAST(? AS {sql_type})', [value]
            # File pruning, as the planner does it: skip files whose [min, max] for the column excludes the value.
            # Stats are stored as text, so compare in the column's type. A file without stats can't be skipped.
            out['matched'] = [r[0] for r in cur.execute(f'''
                WITH v AS (SELECT TRY_CAST(? AS {sql_type}) AS hit)
                SELECT id FROM pond_files, v WHERE hit IS NOT NULL
                  AND (lo IS NULL OR TRY_CAST(lo AS {sql_type}) IS NULL OR TRY_CAST(lo AS {sql_type}) <= hit)
                  AND (hi IS NULL OR TRY_CAST(hi AS {sql_type}) IS NULL OR hit <= TRY_CAST(hi AS {sql_type}))
                ORDER BY id DESC''', [value]).fetchall()]
            out['lookup_value'] = value
        t = time.time()
        out['row_cols'], out['rows'] = result(cur, f'SELECT * FROM {A}.{name}{where} LIMIT 50', args)
        out['query_ms'] = round((time.time() - t) * 1000)
        return out

    def parquet(self, cur: Any, name: str, file_id: int):
        if name not in TABLES:
            raise KeyError(name)
        path, owner = self._file_path(cur, int(file_id))
        if path is None or owner != name:
            raise KeyError(file_id)
        meta = cur.execute(f'''SELECT f.record_count, f.file_size_bytes, f.footer_size, f.begin_snapshot, f.end_snapshot,
            f.row_group_count FROM {M}.ducklake_data_file f WHERE f.data_file_id = ?''', [int(file_id)]).fetchone()
        info_cols, info = result(cur, 'SELECT created_by, num_rows, num_row_groups, format_version FROM parquet_file_metadata(?)',
                                 [path])
        rg_cols, groups = result(cur, '''SELECT row_group_id, any_value(row_group_num_rows) AS rows,
            any_value(row_group_bytes) AS bytes, sum(total_compressed_size) AS compressed,
            sum(total_uncompressed_size) AS uncompressed FROM parquet_metadata(?) GROUP BY 1 ORDER BY 1 LIMIT 200''', [path])
        chunk_cols, chunks = result(cur, '''SELECT row_group_id, path_in_schema AS column, type, compression, encodings,
            stats_min, stats_max, stats_null_count AS nulls, total_compressed_size AS compressed,
            total_uncompressed_size AS uncompressed FROM parquet_metadata(?) WHERE row_group_id < 40
            ORDER BY row_group_id, column_id''', [path])
        row_cols, rows = result(cur, 'SELECT * FROM read_parquet(?) LIMIT 20', [path])
        return {'table': name, 'id': int(file_id), 'path': path,
                'catalog': dict(zip(['rows', 'bytes', 'footer', 'begin_snapshot', 'end_snapshot', 'row_groups'],
                                    [cell(v) for v in meta])),
                'file': dict(zip(info_cols, info[0])) if info else {},
                'groups': {'cols': rg_cols, 'rows': groups}, 'chunks': {'cols': chunk_cols, 'rows': chunks},
                'sample': {'cols': row_cols, 'rows': rows}}

    def catalog(self, cur: duckdb.DuckDBPyConnection, name: str):
        inlined = {n for (n,) in cur.execute(f'SELECT table_name FROM {M}.ducklake_inlined_data_tables').fetchall()}
        if name not in CATALOG and name not in inlined:
            raise KeyError(name)
        order = NEWEST.get(name)
        if order:  # filter first so the scan pushes down to the catalog database
            sql = (f'SELECT * FROM {M}.{name} WHERE {order} >= (SELECT max({order}) FROM {M}.{name}) - 500 '
                   f'ORDER BY {order} DESC LIMIT 30')
        else:
            sql = f'SELECT * FROM {M}.{name} LIMIT 30'
        cols, rows = result(cur, sql)
        return {'name': name, 'about': CATALOG.get(name, 'Inlined rows for one table (catalog-side storage).'),
                'cols': cols, 'rows': rows}


PAGE = r'''<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Under the Pond</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🔬</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--good:#1a9e3a;--bad:#c0392b;--hl:#fff1b8;--deep1:#1f7fd1;--deep2:#0d3f78;--pg:#d6e8ff;--s3:#ffe8c7}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 50%);min-height:100vh;overflow-x:hidden}
a{color:inherit}
header{text-align:center;padding:18px 16px 4px}
h1{margin:0;font-size:clamp(26px,5.5vw,46px);text-shadow:3px 3px 0 #ffd23f}
.tag{color:var(--muted);margin:6px auto 0;max-width:760px}
.back{display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;box-shadow:3px 3px 0 var(--line)}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px 40px}
h2{margin:28px 0 8px}
h2 small{font-weight:400;color:var(--muted);font-size:14px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);min-width:0}
.muted{color:var(--muted);font-size:13px}
.chip{font-size:11px;padding:1px 8px;border-radius:99px;border:2px solid var(--line);display:inline-block;color:#2b2350;white-space:nowrap}
.alpaca{background:#ffe066}.sec{background:#9ad0ff}.treasury{background:#a6f0a0}.yfinance{background:#d9b8ff}.other{background:#eee}.maint{background:#ffb8a8}
.steps{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.steps .card{padding:10px 12px;font-size:14px}
.steps b{display:block;font-size:15px;margin-bottom:2px}
@media (max-width:820px){.steps{grid-template-columns:1fr 1fr}}
@media (max-width:480px){.steps{grid-template-columns:1fr}}
/* wiring diagram */
.flowwrap{position:relative;margin-top:12px}
.flow{display:grid;grid-template-columns:1fr 1.25fr 1.25fr;gap:26px;align-items:stretch}
@media (max-width:760px){.flow{grid-template-columns:1fr}}
.writers{display:flex;flex-direction:column;gap:8px}
.node{background:var(--card);border:3px solid var(--line);border-radius:16px;padding:8px 10px;box-shadow:3px 4px 0 var(--line);transition:transform .2s}
.node.hit{animation:hit .5s}
@keyframes hit{40%{transform:scale(1.06) rotate(-1deg)}}
.wnode{display:flex;align-items:center;gap:8px;font-weight:600}
.wnode svg{width:38px;height:33px;flex-shrink:0}
.wnode.on svg{animation:paddle .3s ease-in-out infinite}
@keyframes paddle{50%{transform:translateY(-3px) rotate(4deg)}}
.wnode .n{margin-left:auto;font-weight:400}
.store{display:flex;flex-direction:column;justify-content:center;min-height:200px;text-align:center}
.store .ico{font-size:46px;line-height:1}
.store h3{margin:4px 0 2px}
.store.pg{background:var(--pg)}.store.s3{background:var(--s3)}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:8px;text-align:left}
.stat{background:#ffffffaa;border:2px solid var(--line);border-radius:10px;padding:3px 8px;font-size:12px;min-width:0}
.stat b{display:block;font-size:17px}
.stat b.tick{animation:tick .5s}
@keyframes tick{40%{transform:scale(1.25);color:var(--good)}}
.packet{position:absolute;left:0;top:0;z-index:20;pointer-events:none;background:#fff;border:2px solid var(--line);border-radius:10px;padding:1px 7px;font-size:12px;font-weight:600;white-space:nowrap;box-shadow:2px 2px 0 var(--line);color:#2b2350}
.packet.toS3{background:#ffe8c7}.packet.toPg{background:#d6e8ff}.packet.maintp{background:#ffd5cc}.packet.inl{background:#e5ffd6}
.quiet{margin-top:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
button{font:inherit;font-weight:600;background:#ffd23f;border:3px solid var(--line);border-radius:12px;padding:3px 12px;cursor:pointer;box-shadow:2px 3px 0 var(--line);color:#2b2350}
button:active{transform:translateY(2px);box-shadow:0 1px 0 var(--line)}
.log{margin-top:12px;max-height:260px;overflow:auto;font-size:13px;border-top:2px dashed #2b235033;padding-top:6px}
.log div{padding:2px 0;border-bottom:1px dashed #2b235018;overflow-wrap:anywhere}
.log div.fresh{animation:fresh 2s}
@keyframes fresh{from{background:var(--hl)}}
.log .id{font-family:ui-monospace,monospace;color:var(--muted)}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;margin-top:8px;font-size:12px;color:var(--muted)}
/* file wall */
.wallrow{padding:8px 0;border-bottom:2px dashed #2b235022}
.wallrow:last-child{border-bottom:none}
.wallhead{display:flex;flex-wrap:wrap;gap:6px 10px;align-items:baseline}
.wallhead .nm{font-weight:700;cursor:pointer;text-decoration:underline dotted}
.tiles{display:flex;flex-wrap:wrap;gap:3px;align-items:flex-end;margin-top:6px;min-height:8px}
.tile{border:1.5px solid var(--line);border-radius:3px;cursor:pointer;transition:transform .15s}
.tile:hover{transform:scale(1.3);z-index:2}
.tile.new{animation:tilein .8s}
@keyframes tilein{0%{transform:scale(0) rotate(-40deg)}70%{transform:scale(1.5)}}
.tile.gone{animation:tileout .8s forwards}
@keyframes tileout{to{transform:scale(0) translateY(-12px);opacity:0}}
/* tables */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}
.ccard{cursor:pointer;font-size:13px;padding:8px 10px}
.ccard h4{margin:0 0 2px;font-size:14px;overflow-wrap:anywhere}
.ccard.sel{outline:4px solid #ffd23f}
.scroll{overflow-x:auto;max-width:100%}
table.data{border-collapse:collapse;font-size:12px;width:100%}
table.data th,table.data td{padding:3px 7px;border-bottom:1px solid #2b235022;text-align:left;white-space:nowrap;max-width:280px;overflow:hidden;text-overflow:ellipsis}
table.data th{position:sticky;top:0;background:var(--card);border-bottom:2px solid var(--line)}
table.data td.num{text-align:right;font-variant-numeric:tabular-nums}
table.data tr.hit td{background:var(--hl)}
table.data tr.click{cursor:pointer}
table.data tr.click:hover td{background:#ffe3a0}
table.data tr.dim td{opacity:.45}
.tall{max-height:420px;overflow:auto}
.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:4px 0 10px}
select,input{font:inherit;border:3px solid var(--line);border-radius:12px;padding:3px 10px;background:#fff;color:#2b2350;min-width:0}
input{width:min(260px,100%)}
.cols{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0}
.verdict{border:3px solid var(--line);border-radius:14px;padding:6px 10px;margin:8px 0;background:var(--hl);font-size:14px;color:#2b2350}
.facts{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0}
.path{font-family:ui-monospace,monospace;font-size:12px;overflow-wrap:anywhere}
.err{color:var(--bad);font-size:13px}
.two{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px}
.two>div,.flow>*{min-width:0}
@media (max-width:760px){.two{grid-template-columns:minmax(0,1fr)}}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:30px}
@media (prefers-color-scheme:dark){:root{--sky1:#0f1636;--sky2:#2a2350;--ink:#f3eeff;--card:#2b2650;--line:#0b0820;--muted:#b8b0e0;--hl:#5a4b14;--pg:#24345a;--s3:#4a3a22}
  .stat{background:#ffffff14}select,input{background:#1b1638;color:#f3eeff}table.data tr.click:hover td{background:#4a3f2a}.packet{color:#2b2350}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:0s!important;animation-iteration-count:1!important}}
</style></head>
<body>
<header><h1>🔬 Under the Pond</h1>
<div class="tag">A DuckLake is two things: a <b>catalog</b> database that knows what exists, and a <b>bucket of Parquet files</b> that holds the rows. Watch them talk.</div>
<a class="back" href="./">← back to the pond</a> <a class="back" href="stack">🏗️ the whole stack, live</a> <a class="back" href="issues">🩺 data issues</a> <a class="back" href="api">📡 API traffic</a></header>
<div class="wrap">
  <h2>How one write works</h2>
  <div class="steps">
    <div class="card"><b>1 · 🐥 a worker builds rows</b>An API page becomes an Arrow table inside the worker's own DuckDB.</div>
    <div class="card"><b>2 · 📄 Parquet into the bucket</b>DuckDB writes a new immutable Parquet file to SeaweedFS (S3). Nothing is visible yet.</div>
    <div class="card"><b>3 · 📝 one snapshot in the catalog</b>A Postgres transaction adds the file's row plus a new snapshot id. Now readers see it.</div>
    <div class="card"><b>🧩 tiny writes skip step 2</b>Under 10 rows are <i>inlined</i>: stored in catalog tables until maintenance flushes them to Parquet.</div>
  </div>

  <h2>🔌 Live wiring <small id="flowsub"></small></h2>
  <div class="card">
    <div class="flowwrap" id="flowwrap">
      <div class="flow">
        <div class="writers" id="writers"></div>
        <div class="node store s3" id="s3"><div class="ico">🪣</div><h3>Bucket · SeaweedFS S3</h3><div class="muted path" id="s3path"></div>
          <div class="stats"><div class="stat">live Parquet files<b id="s3files">…</b></div><div class="stat">bytes<b id="s3bytes">…</b></div>
          <div class="stat">rows in Parquet<b id="s3rows">…</b></div><div class="stat">compression<b id="s3codec">…</b></div></div></div>
        <div class="node store pg" id="pg"><div class="ico">🐘</div><h3>Catalog · Postgres</h3><div class="muted">the metastore: lists, not data</div>
          <div class="stats"><div class="stat">latest snapshot<b id="pghead">…</b></div><div class="stat">snapshots kept<b id="pgkept">…</b></div>
          <div class="stat">rows inlined here<b id="pginl">…</b></div><div class="stat">files awaiting cleanup<b id="pgsched">…</b></div></div></div>
      </div>
    </div>
    <div class="quiet"><span class="muted" id="quiet"></span><button id="replay">▶ replay recent commits</button></div>
    <div class="legend"><span>📄 Parquet written</span><span>📝 snapshot committed</span><span>🧩 rows inlined in catalog</span><span>🗑️ delete file</span><span>📚 files read for a merge</span><span>⌛ snapshots expired</span><span>🧹 files deleted from bucket</span></div>
    <div class="log" id="log"></div>
  </div>

  <h2>🪣 The bucket, file by file <small>one tile per live Parquet file (newest 150 per table), area ∝ bytes · click a tile to open it</small></h2>
  <div class="card" id="wall"></div>

  <h2>🐘 The catalog (metastore) <small id="catsub">its tables, row counts and sizes · click one to see its rows</small></h2>
  <div class="grid" id="catalog"></div>
  <div class="card" id="catdetail" style="margin-top:12px;display:none"></div>

  <h2>🔎 Table explorer <small>schema, files, and how a lookup skips files</small></h2>
  <div class="card">
    <div class="controls"><select id="tsel"></select><label class="muted" for="tval" id="tlbl"></label><input id="tval" placeholder="value"><button id="tgo">Look up</button></div>
    <div id="tout" class="muted">Pick a table.</div>
  </div>

  <h2 id="fh" style="display:none">📄 Inside one Parquet file</h2>
  <div class="card" id="fout" style="display:none"></div>
  <footer>read-only · catalog polled every 1.5 s · file wall every 4 s · <span id="ts"></span></footer>
</div>
<script>
const $=id=>document.getElementById(id);
const fmt=n=>n==null?'—':Number(n).toLocaleString();
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const bytes=b=>b==null?'—':b<1024?b+' B':b<1048576?(b/1024).toFixed(1)+' KB':b<1073741824?(b/1048576).toFixed(1)+' MB':(b/1073741824).toFixed(2)+' GB';
const COLORS={alpaca:'#ffd23f',sec:'#7cc4ff',treasury:'#8be38a',yfinance:'#c9a2ff',other:'#ddd',maint:'#ff9f8a'};
const ICON={alpaca:'🦙',sec:'🏛️',treasury:'🏦',yfinance:'🟣',maint:'🧹'};
const MAINT_KINDS=new Set(['merge_adjacent','rewrite_delete','flushed_inlined','flush_inlined','compacted_table','altered_table','created_table','dropped_table','created_view','created_schema']);
let SRC={}, head=null, oldest=null, sched=null, history=[], lastEventAt=0, workersBy={}, maintPid=null;
async function get(u){const r=await fetch(u);const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j}
function duckling(c){return `<svg viewBox="0 0 46 40"><ellipse cx="22" cy="28" rx="16" ry="10" fill="${c}" stroke="#2b2350" stroke-width="2.5"/><circle cx="32" cy="15" r="9" fill="${c}" stroke="#2b2350" stroke-width="2.5"/><circle cx="35" cy="13" r="2" fill="#2b2350"/><path d="M40 16 q7 1 0 5 z" fill="#ff8c1a" stroke="#2b2350" stroke-width="2"/></svg>`}
function grid(cols,rows,opt={}){
  if(!rows.length)return '<div class="muted">no rows</div>';
  const isNum=rows[0].map((_,i)=>rows.every(r=>r[i]==null||typeof r[i]==='number'));
  return `<div class="scroll ${opt.tall?'tall':''}"><table class="data"><tr>${cols.map(c=>`<th>${esc(c)}</th>`).join('')}</tr>${rows.map((r,k)=>`<tr${opt.rowAttr?opt.rowAttr(r,k):''}>${r.map((v,i)=>`<td class="${isNum[i]?'num':''}" title="${esc(v)}">${v==null?'<span class="muted">NULL</span>':esc(isNum[i]&&typeof v==='number'&&Math.abs(v)>=1e4?fmt(v):String(v).slice(0,140))}</td>`).join('')}</tr>`).join('')}</table></div>`}
function bump(id,val){const el=$(id);if(el.textContent!==String(val)){el.textContent=val;el.classList.remove('tick');void el.offsetWidth;el.classList.add('tick')}}
function hit(el){if(!el)return;el.classList.remove('hit');void el.offsetWidth;el.classList.add('hit')}

/* ---------- packets flying between nodes ---------- */
function center(el){const w=$('flowwrap').getBoundingClientRect(),r=el.getBoundingClientRect();return[r.left-w.left+r.width/2,r.top-w.top+r.height/2]}
function fly(from,to,html,cls,delay=0){
  if(!from||!to)return;
  const p=document.createElement('div');p.className='packet '+cls;p.innerHTML=html;p.style.visibility='hidden';$('flowwrap').appendChild(p);
  const [x0,y0]=center(from),[x1,y1]=center(to),dx=p.offsetWidth/2,dy=p.offsetHeight/2;p.style.visibility='';
  const a=p.animate([{transform:`translate(${x0-dx}px,${y0-dy}px) scale(.5)`,opacity:0},{opacity:1,offset:.12},
    {transform:`translate(${x1-dx}px,${y1-dy}px) scale(1)`,opacity:1,offset:.88},{transform:`translate(${x1-dx}px,${y1-dy}px) scale(.6)`,opacity:0}],
    {duration:1500,delay,easing:'ease-in-out',fill:'both'});
  a.onfinish=()=>{p.remove();hit(to)};
}
function writerNode(src){return $('w-'+src)||$('w-other')}
function sourceOf(e){const c=e.changes||[];if(c.some(x=>MAINT_KINDS.has(x.kind)))return 'maint';const t=c.find(x=>x.table)?.table;return SRC[t]||'other'}
function sumSide(side){let f=0,r=0,b=0,d=0;Object.values(side||{}).forEach(x=>{f+=x.files;r+=x.rows;b+=x.bytes;d+=x.deletes});return{f,r,b,d}}
function animate(e,delay){
  const src=sourceOf(e), w=writerNode(src), add=sumSide(e.added), rem=sumSide(e.removed), kinds=(e.changes||[]).map(c=>c.kind);
  if(src==='maint'&&rem.f){fly($('s3'),w,`📚 read ${fmt(rem.f)} file${rem.f>1?'s':''}`,'maintp',delay);delay+=500}
  if(add.f)fly(w,$('s3'),`📄 ${add.f>1?add.f+' files · ':''}${bytes(add.b)}`,src==='maint'?'maintp':'toS3',delay);
  if(add.d)fly(w,$('s3'),`🗑️ delete file`,'toS3',delay);
  const inl=kinds.some(k=>k.startsWith('inlined'));
  fly(w,$('pg'),inl?`🧩 inlined → #${e.id}`:`📝 snapshot #${e.id}`,inl?'inl':'toPg',delay+(add.f||add.d?650:0));
  hit(w);
}
function describe(e){
  const src=sourceOf(e), add=sumSide(e.added), rem=sumSide(e.removed);
  const what=(e.changes||[]).map(c=>`<b>${esc(c.kind)}</b>${c.table?' '+esc(c.table):''}`).join(', ')||'<b>commit</b>';
  const bits=[];if(add.f)bits.push(`+${fmt(add.f)} file${add.f>1?'s':''} (${fmt(add.r)} rows, ${bytes(add.b)})`);if(add.d)bits.push(`+${add.d} delete file${add.d>1?'s':''} (${fmt(add.r)} rows gone)`);
  if(rem.f)bits.push(`−${fmt(rem.f)} file${rem.f>1?'s':''} retired`);
  if(!add.f&&!add.d&&(e.changes||[]).some(c=>c.kind.startsWith('inlined')))bits.push('rows kept in the catalog, no Parquet');
  const t=String(e.at||'').slice(11,19);
  return `<span class="id">#${e.id}</span> ${t} ${ICON[src]||'🐥'} ${what}${bits.length?' · '+bits.join(' · '):''}`}
function logLine(html,fresh=true){const d=document.createElement('div');d.innerHTML=html;if(fresh)d.className='fresh';$('log').prepend(d);while($('log').children.length>150)$('log').lastChild.remove()}

/* ---------- writers column ---------- */
function renderWriters(){
  const srcs=['alpaca','sec','treasury','yfinance','maint','other'];
  const box=$('writers');
  if(!box.children.length)box.innerHTML=srcs.map(s=>`<div class="node wnode" id="w-${s}" ${s==='other'?'style="display:none"':''}>${duckling(COLORS[s])}<span>${ICON[s]||'❔'} ${s==='maint'?'maintenance':s}</span><span class="n muted"></span></div>`).join('');
  srcs.forEach(s=>{const el=$('w-'+s),n=s==='maint'?(maintPid?1:0):(workersBy[s]||0);
    el.classList.toggle('on',n>0);el.querySelector('.n').textContent=s==='maint'?(maintPid?'running':'idle'):n?`${n} worker${n>1?'s':''}`:'idle'});
}

/* ---------- catalog polling ---------- */
async function pollEvents(){
  const d=await get('api/lake/events?after='+(head??-1));
  SRC=d.source_of||SRC; workersBy=d.workers_by_source||{}; maintPid=d.maintenance_pid; renderWriters();
  if(d.history){history=d.events;d.events.forEach(e=>logLine(describe(e),false))}
  else{const evs=d.events;if(evs.length)lastEventAt=Date.now();
    evs.slice(-25).forEach((e,i)=>animate(e,i*140));evs.forEach(e=>{logLine(describe(e));history.push(e)});history=history.slice(-60);
    if(evs.length>25)logLine(`<span class="muted">… ${evs.length-25} more commits in that burst (animated the last 25)</span>`)}
  if(oldest!=null&&d.oldest>oldest){const n=d.oldest-oldest;fly(writerNode('maint'),$('pg'),`⌛ expired ${fmt(n)}`,'maintp');logLine(`⌛ <b>expire_snapshots</b> · catalog forgot ${fmt(n)} old snapshot${n>1?'s':''} (time travel before #${d.oldest} is gone)`)}
  if(sched!=null&&d.scheduled<sched){const n=sched-d.scheduled;fly(writerNode('maint'),$('s3'),`🧹 deleted ${fmt(n)} files`,'maintp');logLine(`🧹 <b>cleanup_old_files</b> · ${fmt(n)} retired file${n>1?'s':''} deleted from the bucket`)}
  else if(sched!=null&&d.scheduled>sched)logLine(`🗂️ ${fmt(d.scheduled-sched)} file${d.scheduled-sched>1?'s':''} no snapshot needs any more → scheduled for deletion`);
  head=d.head;oldest=d.oldest;sched=d.scheduled;
  if(d.head!=null)bump('pghead','#'+fmt(d.head));bump('pgkept',fmt(d.snapshots));bump('pgsched',fmt(d.scheduled));
  const nw=Object.values(workersBy).reduce((a,b)=>a+b,0);
  $('quiet').textContent=Date.now()-lastEventAt<15000?'🔴 live traffic':nw||maintPid?'writers are up; waiting for their next commit…':'The lake is quiet: no workers running. Replay the last commits to see how they flowed.';
  $('flowsub').textContent=nw?`${nw} worker${nw>1?'s':''} running`:'';
}

/* ---------- file wall + catalog cards ---------- */
const tileEls={};let OV=null;
async function pollOverview(){
  const d=OV=await get('api/lake/overview');
  const t=d.tables, files=t.reduce((a,x)=>a+x.files,0), b=t.reduce((a,x)=>a+x.bytes,0), r=t.reduce((a,x)=>a+x.rows,0), inl=t.reduce((a,x)=>a+x.inlined,0);
  bump('s3files',fmt(files));bump('s3bytes',bytes(b));bump('s3rows',fmt(r));bump('pginl',fmt(inl));
  $('s3codec').textContent=d.options.parquet_compression||'snappy (default)';$('s3path').textContent=d.data_path||'';
  const maxB=Math.max(1,...t.flatMap(x=>x.tiles.map(f=>f[1])));
  const wall=$('wall');
  t.forEach(x=>{let row=$('wall-'+x.table);
    if(!row){row=document.createElement('div');row.className='wallrow';row.id='wall-'+x.table;row.innerHTML='<div class="wallhead"></div><div class="tiles"></div>';wall.appendChild(row)}
    const src=SRC[x.table]||'other';
    row.querySelector('.wallhead').innerHTML=`<span class="nm" data-t="${esc(x.table)}">${esc(x.table)}</span><span class="chip ${src}">${src}</span>
      <span class="muted">${fmt(x.files)} file${x.files==1?'':'s'} · ${bytes(x.bytes)} · ${fmt(x.rows)} rows${x.files?` · avg ${bytes(x.bytes/x.files)}/file`:''}${x.inlined?` · 🧩 ${fmt(x.inlined)} rows inlined in catalog`:''}${x.deletes?` · 🗑️ ${x.deletes} delete files`:''}${x.sorted_by.length?` · sorted by ${esc(x.sorted_by.join(', '))}`:''}</span>`;
    const tiles=row.querySelector('.tiles'), want=new Set(x.tiles.map(f=>f[0]));
    [...tiles.querySelectorAll('.tile')].forEach(el=>{if(!want.has(+el.dataset.id)&&!el.classList.contains('gone')){el.classList.add('gone');setTimeout(()=>el.remove(),800);delete tileEls[el.dataset.id]}});
    x.tiles.slice().reverse().forEach(([id,sz,rows,snap])=>{if(tileEls[id])return;
      const px=Math.round(6+24*Math.sqrt(sz/maxB)),el=document.createElement('div');el.className='tile'+(Object.keys(tileEls).length?' new':'');
      el.dataset.id=id;el.dataset.t=x.table;el.style.width=el.style.height=px+'px';el.style.background=COLORS[src];
      el.title=`${x.table} · file #${id}\n${fmt(rows)} rows · ${bytes(sz)}\ncommitted in snapshot #${snap}`;
      tiles.prepend(el);tileEls[id]=el});
    let more=row.querySelector('.more');const extra=x.files-x.tiles.length;
    if(extra>0){if(!more){more=document.createElement('span');more.className='muted more';tiles.appendChild(more)}more.textContent=` +${fmt(extra)} older files`}else more?.remove();
  });
  $('catalog').innerHTML=d.catalog.map(c=>`<div class="card ccard${curCat===c.name?' sel':''}" data-c="${esc(c.name==='ducklake_inlined_data_*'?'ducklake_inlined_data_tables':c.name)}"><h4>${esc(c.name)}</h4>
    <div><b>${c.approx?'≈':''}${fmt(c.rows)}</b> rows${c.bytes!=null?' · '+bytes(c.bytes):''}</div><div class="muted">${esc(c.about)}</div></div>`).join('');
  $('catsub').textContent=d.backend==='postgres'?'live Postgres tables (row counts are Postgres estimates) · click one to see its newest rows':'catalog tables · click one to see its rows';
  const sel=$('tsel');if(!sel.options.length){sel.innerHTML=t.map(x=>`<option>${esc(x.table)}</option>`).join('');loadTable()}
  $('ts').textContent='updated '+new Date().toLocaleTimeString();
}
let curCat=null;
async function loadCatalog(name){curCat=name;document.querySelectorAll('.ccard').forEach(c=>c.classList.toggle('sel',c.dataset.c===name));
  const box=$('catdetail');box.style.display='';box.innerHTML='<div class="muted">loading…</div>';
  try{const d=await get('api/lake/catalog?name='+encodeURIComponent(name));
    box.innerHTML=`<h3 style="margin:0 0 4px">${esc(d.name)}</h3><div class="muted" style="margin-bottom:6px">${esc(d.about)} Showing up to 30 rows${d.rows.length&&d.cols[0].endsWith('_id')?', newest first':''}.</div>${grid(d.cols,d.rows,{tall:true})}`;
  }catch(e){box.innerHTML=`<div class="err">${esc(e.message)}</div>`}}

/* ---------- table explorer ---------- */
let TBL=null;
async function loadTable(){
  const name=$('tsel').value, v=$('tval').value.trim();
  $('tout').innerHTML='<div class="muted">reading the catalog…</div>';
  try{const d=TBL=await get(`api/lake/table?name=${encodeURIComponent(name)}&value=${encodeURIComponent(v)}`);
    $('tlbl').textContent=d.lookup+' =';$('tval').placeholder=d.lookup==='symbol'?'e.g. KO':d.lookup==='contract'?'e.g. KO251219C00060000':d.lookup==='issuer_cik'?'e.g. 0000021344':'value';
    const matched=new Set(d.matched||[]), lk=d.lookup_value!=null;
    const cols=d.columns.map(([c,t])=>`<span class="chip other" title="${esc(t)}">${d.keys.includes(c)?'🔑 ':''}${d.sorted_by.includes(c)?'↕ ':''}${esc(c)} <span class="muted">${esc(t)}</span></span>`).join('');
    let verdict='';
    if(lk){const n=matched.size,mr=d.files.filter(f=>matched.has(f.id)).reduce((a,f)=>a+f.rows,0);
      verdict=`<div class="verdict">🔎 <b>${esc(d.lookup)} = ${esc(d.lookup_value)}</b>: the catalog's min/max stats let DuckDB skip <b>${fmt(d.file_count-n)} of ${fmt(d.file_count)}</b> files before touching the bucket. It opens ${fmt(n)} (${fmt(mr)} rows), then skips row groups inside each one by their own min/max (see a file below). Query took <b>${d.query_ms} ms</b>, ${fmt(d.rows.length)} row${d.rows.length==1?'':'s'} shown.
        ${n>1&&n>d.file_count/2?'<br><span class="muted">Most files span the whole key range: compaction sorts <i>inside</i> each merged file, not across files, so file-level skipping is weak here and row-group skipping does the work.</span>':''}</div>`}
    $('tout').innerHTML=`<div class="cols">${cols}</div><div class="muted">🔑 natural key · ↕ sort key · ${fmt(d.file_count)} live files · ${fmt(d.total_rows)} rows · ${bytes(d.total_bytes)}</div>${verdict}
      <div class="two"><div><h3 style="margin:10px 0 4px">Rows ${lk?'matching':'(first 50)'}</h3>${grid(d.row_cols,d.rows,{tall:true})}</div>
      <div><h3 style="margin:10px 0 4px">Parquet files <span class="muted">min / max of ${esc(d.lookup)} from the catalog · click to open</span></h3>
      ${grid(['file','rows','size','row groups','snapshot',`min ${d.lookup}`,`max ${d.lookup}`,'deletes'],d.files.map(f=>[f.id,f.rows,bytes(f.bytes),f.row_groups,f.snapshot,f.min,f.max,f.deletes]),
        {tall:true,rowAttr:(r)=>` class="click ${lk?(matched.has(r[0])?'hit':'dim'):''}" data-f="${r[0]}"`})}
      ${d.file_count>d.files.length?`<div class="muted">showing newest ${fmt(d.files.length)}</div>`:''}</div></div>`;
  }catch(e){$('tout').innerHTML=`<div class="err">${esc(e.message)}</div>`}}

/* ---------- file inspector ---------- */
async function loadFile(table,id){
  $('fh').style.display='';const box=$('fout');box.style.display='';box.innerHTML='<div class="muted">reading the Parquet footer from the bucket…</div>';
  box.scrollIntoView({behavior:'smooth',block:'start'});
  try{const d=await get(`api/lake/file?table=${encodeURIComponent(table)}&id=${id}`);
    const c=d.catalog,f=d.file,codecs=[...new Set(d.chunks.rows.map(r=>r[3]))].join(', ');
    const g=d.groups.rows, totC=g.reduce((a,r)=>a+(r[3]||0),0), totU=g.reduce((a,r)=>a+(r[4]||0),0);
    let rgNote='';
    if(TBL&&TBL.table===table&&TBL.lookup_value!=null){const ci=d.chunks.rows.filter(r=>r[1]===TBL.lookup),v=TBL.lookup_value;
      const keep=ci.filter(r=>(r[5]==null||String(r[5])<=v)&&(r[6]==null||v<=String(r[6]))).length;
      if(ci.length)rgNote=`<div class="verdict">🔎 For <b>${esc(TBL.lookup)} = ${esc(v)}</b>, ${fmt(ci.length-keep)} of ${fmt(ci.length)} row groups${g.length>40?' (of the first 40)':''} can be skipped by their min/max; DuckDB reads only the other ${fmt(keep)}.</div>`}
    box.innerHTML=`<div class="path">${esc(d.path)}</div>
      <div class="facts"><span class="chip other">table ${esc(d.table)}</span><span class="chip other">file #${d.id}</span><span class="chip other">${fmt(c.rows)} rows</span><span class="chip other">${bytes(c.bytes)}</span>
      <span class="chip other">${fmt(f.num_row_groups)} row groups</span><span class="chip other">footer ${bytes(c.footer)}</span><span class="chip other">${esc(codecs)}</span>
      <span class="chip other">compressed ${totU?(totU/Math.max(1,totC)).toFixed(1)+'×':'—'}</span><span class="chip other">committed in snapshot #${c.begin_snapshot}</span><span class="chip other">${esc(f.created_by||'')}</span></div>
      <div class="muted">The <b>catalog row</b> (left side of the lake) only knows path, size, row count and per-column min/max. Everything below comes from the <b>file's own footer</b> in the bucket.</div>
      ${rgNote}
      <div class="two"><div><h3 style="margin:10px 0 4px">Row groups</h3>${grid(d.groups.cols,g,{tall:true})}</div>
      <div><h3 style="margin:10px 0 4px">Column chunks <span class="muted">min / max per row group</span></h3>${grid(d.chunks.cols,d.chunks.rows,{tall:true})}</div></div>
      <h3 style="margin:10px 0 4px">First rows of this file <span class="muted">(_ducklake_internal_row_id: the row id delete files point at)</span></h3>${grid(d.sample.cols,d.sample.rows,{tall:true})}`;
  }catch(e){box.innerHTML=`<div class="err">${esc(e.message)}</div>`}}

/* ---------- wiring up ---------- */
document.addEventListener('click',e=>{
  const tile=e.target.closest('.tile');if(tile){loadFile(tile.dataset.t,tile.dataset.id);return}
  const nm=e.target.closest('.wallhead .nm');if(nm){$('tsel').value=nm.dataset.t;$('tval').value='';loadTable();$('tsel').scrollIntoView({behavior:'smooth',block:'center'});return}
  const cc=e.target.closest('.ccard');if(cc){loadCatalog(cc.dataset.c);return}
  const fr=e.target.closest('tr[data-f]');if(fr&&TBL){loadFile(TBL.table,fr.dataset.f)}});
$('tsel').addEventListener('change',()=>{$('tval').value='';loadTable()});
$('tgo').addEventListener('click',loadTable);$('tval').addEventListener('keydown',e=>{if(e.key==='Enter')loadTable()});
$('replay').addEventListener('click',()=>{const evs=history.slice(-25);if(!evs.length){$('quiet').textContent='nothing to replay yet';return}
  logLine(`<span class="muted">▶ replaying ${evs.length} commits (#${evs[0].id} – #${evs[evs.length-1].id})</span>`);evs.forEach((e,i)=>animate(e,i*650))});
renderWriters();
let b1=false,b2=false;
async function loop1(){if(b1)return;b1=true;try{await pollEvents()}catch(e){$('quiet').textContent='⚠️ '+e.message}finally{b1=false}}
async function loop2(){if(b2)return;b2=true;try{await pollOverview()}catch(e){$('wall').innerHTML=`<div class="err">${esc(e.message)}</div>`}finally{b2=false}}
loop2().then(loop1);setInterval(loop1,1500);setInterval(loop2,4000);
</script></body></html>'''
