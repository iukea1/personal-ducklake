"""Lake: one domain's DuckLake catalog in a DuckDB connection, attached under the domain's alias.

Postgres catalog + S3 data in prod ({prefix}DUCKLAKE_PG, {prefix}DUCKLAKE_DATA_PATH), else a SQLite catalog + local
Parquet under the lake root (tests, local runs). A writable Lake creates missing tables, and syncs views and comments
when the release gate allows (a local catalog, or this checkout's release_hash() is the domain's deployed release).
attach() gives readers one connection with several domains attached, so SQL can join across catalogs."""
import os
import re
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pyarrow as pa

from lakekit.schema import qualified, split_name, sql_str
from lakekit.txn import retry_conflicts, transaction
from lakekit.typed import typed_batch
from lakekit.views import view_comment


def configure(db, spill_root):
    """Per-connection DuckDB settings: memory limit, a spill folder of this process, temp cap."""
    # DuckDB defaults to 80% of RAM per process; with many workers that overcommits the box.
    db.execute(f"SET memory_limit='{os.getenv('DUCKDB_MEMORY_LIMIT', '4GB')}'")
    # In-memory databases can't spill without a temp directory; give each process its own.
    spill_root.mkdir(parents=True, exist_ok=True)
    db.execute(f"SET temp_directory='{spill_root.as_posix()}'")
    db.execute(f"SET max_temp_directory_size='{os.getenv('DUCKDB_MAX_TEMP', '8GB')}'")


def spill_dir(root, alias='lake'):
    """<DUCKDB_TEMP_DIR or the lake root's sibling duckdb_tmp>/<pid>, plus /<alias> for any catalog but 'lake' (two
    in-process connections must not share temp files). The pid folder is what backfill.py's cleanup removes."""
    base = Path(os.getenv('DUCKDB_TEMP_DIR') or Path(root).resolve().parent / 'duckdb_tmp') / str(os.getpid())
    return base if alias == 'lake' else base / alias


def attach_domain(db, domain, root, read_only=False):
    """ATTACH the domain's catalog to connection db as domain.alias. Returns True for a local (SQLite) catalog."""
    root = Path(root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # Catalog: Postgres when {prefix}DUCKLAKE_PG is set (libpq string), else SQLite under the lake root.
    pg = domain.pg_dsn(with_password=False)
    backend, catalog = ('postgres', pg) if pg else ('sqlite', root / 'catalog.sqlite')
    data = domain.data_path() or str(root / 'parquet')
    db.execute(f'INSTALL ducklake; LOAD ducklake; INSTALL {backend}; LOAD {backend};')
    if data.startswith('s3://'):
        s3_secret(db, domain, data)
    else:
        data = str(Path(data).resolve())
        Path(data).mkdir(parents=True, exist_ok=True)
    data = data.rstrip('/')
    ro = ', READ_ONLY' if read_only else ''
    # A prefixed domain's catalog password goes in a postgres secret ({alias}_pg, META_SECRET), not in the DSN: a
    # password in the DSN shows to every query in duckdb_databases().path. Quotes are doubled to stay SQL literals.
    meta = ''
    pw = domain.pg_password() if backend == 'postgres' and 'password=' not in pg else ''
    if pw:
        db.execute(f"CREATE OR REPLACE SECRET {domain.alias}_pg (TYPE postgres, PASSWORD '{pw.replace(chr(39), chr(39) * 2)}')")
        meta = f", META_SECRET '{domain.alias}_pg'"
    target = f'ducklake:{backend}:{catalog}'.replace("'", "''")
    db.execute(f"ATTACH '{target}' AS {domain.alias} (DATA_PATH '{str(data).replace(chr(39), chr(39) * 2)}/'{ro}{meta})")
    return backend == 'sqlite'


def s3_secret(db, domain, data):
    """In-memory S3 secret {alias}_s3 for an S3-compatible store (SeaweedFS, Garage, MinIO, AWS), scoped to the
    domain's bucket, so several domains' secrets live in one connection."""
    s3 = domain.s3()
    q = lambda v: v.replace("'", "''")  # noqa: E731
    bucket = data.split('/')[2]
    db.execute('INSTALL httpfs; LOAD httpfs;')
    db.execute(f"""CREATE OR REPLACE SECRET {domain.alias}_s3 (TYPE s3, KEY_ID '{q(s3['key_id'])}',
            SECRET '{q(s3['secret'])}', ENDPOINT '{q(s3['endpoint'])}', REGION '{q(s3['region'])}',
            URL_STYLE 'path', USE_SSL {'true' if s3['use_ssl'] else 'false'}, SCOPE 's3://{bucket}')""")


def attach(domains, roots=None, read_only=True):
    """One DuckDB connection with every domain attached under its alias, for readers that join across catalogs.
    roots: {domain name: lake root} for local (SQLite) catalogs and the spill folder; default data/<...> under the
    current directory (Domain.local_root). Returns the connection (close it when done)."""
    roots = roots or {}
    domains = list(domains)
    if len({d.alias for d in domains}) != len(domains):
        raise ValueError('attach: two domains with the same alias')
    root_of = {d.name: Path(roots.get(d.name) or d.local_root(Path('data'))) for d in domains}
    db = duckdb.connect(':memory:')
    try:
        first = domains[0] if domains else None
        configure(db, spill_dir(root_of[first.name], first.alias if len(domains) == 1 else 'attach')
                  if first else spill_dir(Path('data') / 'lake', 'attach'))
        for d in domains:
            attach_domain(db, d, root_of[d.name], read_only=read_only)
    except BaseException:
        db.close()
        raise
    return db


class Lake:
    def __init__(self, root, read_only=False, domain=None):
        if domain is None:
            raise TypeError('lakekit.Lake needs a domain')
        self.domain = domain
        self.alias = domain.alias
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = duckdb.connect(':memory:')
        configure(self.db, spill_dir(self.root, self.alias))
        # A local (SQLite) lake is this checkout's own: views and comments sync on every writable start. The shared
        # (Postgres) lake takes them only from the deployed release (see release_gate).
        self.local = attach_domain(self.db, domain, self.root, read_only=read_only)
        if read_only:  # readers never create tables or views
            return
        # Every commit takes the next catalog snapshot id, so many workers contend even on
        # different tables; DuckLake's default of 10 commit retries is too few for 16 writers.
        self.db.execute(f"SET ducklake_max_retry_count = {int(os.getenv('DUCKLAKE_MAX_RETRY', '100'))}")
        # parallel workers starting together can conflict on DDL
        retry_conflicts(self._setup, attempts=8, wait=0.2, jitter=0.3)

    # -- small helpers -------------------------------------------------------------------------------------------
    @property
    def tables(self):
        return self.domain.tables

    def _catalog(self, sql):
        """Rows of a duckdb_* catalog function filtered to this domain (sql uses {db} for the alias literal)."""
        return self.db.execute(sql.format(db=sql_str(self.alias))).fetchall()

    def _setup(self):
        """Create missing tables, then bring views and comments in line with the domain's views / docs (on a shared
        lake only when this checkout is the deployed release: release_gate).

        Each step reads the catalog first and writes only what differs (in one transaction), so a
        normal worker start is read-only here."""
        self._create_schemas(list(self.tables) + [f'{s}.x' for s in self.domain.schemas])
        have = {qualified(s, t) for s, t in self._catalog(
            'SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = {db}')}
        for table in self.tables:  # layout inline: partitioning applies to new files only, so it must precede any insert
            if table not in have:
                self.db.execute(self.domain.create_table_sql(table, if_not_exists=True))
        self.sync_views()
        self.sync_comments()

    def _in_transaction(self, statements):
        if statements:
            transaction(self.db, lambda: [self.db.execute(s) for s in statements])

    def _create_schemas(self, names):
        """CREATE SCHEMA for the schemas of schema-qualified names ('silver.x') that don't exist yet."""
        have = {r[0] for r in self._catalog('SELECT schema_name FROM duckdb_schemas() WHERE database_name = {db}')}
        for schema in sorted({split_name(n)[0] for n in names} - have - {'main'}):
            self.db.execute(f'CREATE SCHEMA IF NOT EXISTS {self.alias}.{schema}')

    def _has_rows(self, table):
        try:
            return self.db.execute(f'SELECT 1 FROM {self.alias}.{table} LIMIT 1').fetchone() is not None
        except duckdb.CatalogException:
            return False

    # -- release gate --------------------------------------------------------------------------------------------
    def deployed_release(self):
        """content_hash of the newest releases-table row, or None (no row yet, or no table: before the first deploy)."""
        try:
            row = self.db.execute(f'SELECT content_hash FROM {self.alias}.{self.domain.releases_table} '
                                  'ORDER BY deployed_at DESC LIMIT 1').fetchone()
        except duckdb.CatalogException:
            return None
        return row[0] if row else None

    def release_gate(self):
        """True when sync_views / sync_comments may change this catalog: a local (SQLite) lake, or this checkout's
        release_hash() equals the deployed release (the newest releases-table row). Any other writer (a worktree, an
        old image, a session with unmerged edits) leaves views and comments as deployed; `lake deploy` moves them."""
        return self.local or self.domain.release_hash() == self.deployed_release()

    def pending_views(self):
        """Views whose catalog comment differs from this checkout's view_comment (missing ones included). Read-only."""
        views = self.domain.views()
        have = {(s, v): c for s, v, c in self._catalog(
            "SELECT schema_name, view_name, coalesce(comment, '') FROM duckdb_views() WHERE database_name = {db}")}
        return [v for v in views if have.get(split_name(v)) != view_comment(views, v)]

    def _view_statements(self):
        """(statements, changed views) that bring the views in line with the domain's views, honouring the requires
        guard."""
        a, views, derived = self.alias, self.domain.views(), set(self.domain.derived_tables())
        tables = {tuple(r) for r in self._catalog(
            'SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = {db}')}
        have = {(s, v): c for s, v, c in self._catalog(
            "SELECT schema_name, view_name, coalesce(comment, '') FROM duckdb_views() WHERE database_name = {db}")}
        stmts, changed, filled, held = [], [], {}, []
        for view, spec in views.items():  # dict order: later views may read earlier ones
            comment = view_comment(views, view)
            if have.get(split_name(view)) == comment:
                continue
            requires = self.domain.view_requires(spec, derived)
            for t in requires:
                if t not in filled:
                    filled[t] = self._has_rows(t)
            # A view reading a held-back view is held back too: it may need that view's new definition.
            if not all(filled[t] for t in requires) or any(
                    re.search(rf'\b{re.escape(a)}\.{re.escape(h)}\b', spec['sql']) for h in held):
                held.append(view)
                continue
            if split_name(view) in tables:  # v3 stored derived datasets as tables
                stmts.append(f'DROP TABLE {a}.{view}')
            stmts += [f"CREATE OR REPLACE VIEW {a}.{view} AS {spec['sql']}",
                      f"COMMENT ON VIEW {a}.{view} IS {sql_str(comment)}"]
            changed.append(view)
        return stmts, changed

    def sync_views(self, force=False):
        """(Re)create views whose comment doesn't carry their current definition hash. Returns names changed.

        Release gate: on a shared lake this acts only when release_gate() holds (this checkout is the deployed
        release) or force=True (Lake.deploy); otherwise it changes nothing, prints one line to stderr when views
        differ, and returns []. A local (SQLite) lake always syncs.

        View names may carry a schema ('silver.prices' -> <alias>.silver.prices). Deploy guard: a view requires every
        derived table its SQL reads (domain.derived_tables()) plus any tables its spec lists in `requires`
        (domain.view_requires()); while any of them is empty or missing, that view is left exactly as it is (not
        created, not updated, its current definition kept), so a deploy never points a view at a table that has not
        been filled yet. A changed view whose SQL reads a held-back view (<alias>.<name>) is held back too. A derive
        step calls this again after filling them (on the released code, that releases them)."""
        if not (force or self.release_gate()):
            n = len(self.pending_views())
            if n:
                print(f'{self.alias}: {n} views differ from the deployed release; run `lake deploy`', file=sys.stderr)
            return []
        self._create_schemas(self.domain.views())
        stmts, changed = self._view_statements()
        self._in_transaction(stmts)
        return changed

    def _comment_statements(self):
        """COMMENT ON TABLE / COLUMN statements for every doc text that differs from the catalog. Read-only."""
        a = self.alias
        table_docs, column_docs = self.domain.docs()
        tables = {(s, t): c for s, t, c in self._catalog(
            "SELECT schema_name, table_name, coalesce(comment, '') FROM duckdb_tables() WHERE database_name = {db}")}
        cols = {(s, t, c): v for s, t, c, v in self._catalog(
            "SELECT schema_name, table_name, column_name, coalesce(comment, '') FROM duckdb_columns() "
            "WHERE database_name = {db}")}
        stmts = [f'COMMENT ON TABLE {a}.{t} IS {sql_str(doc)}'
                 for t, doc in table_docs.items() if tables.get(split_name(t), doc) != doc]
        stmts += [f'COMMENT ON COLUMN {a}.{t}.{c} IS {sql_str(doc)}'
                  for t, docs in column_docs.items() for c, doc in docs.items()
                  if cols.get((*split_name(t), c), doc) != doc]
        return stmts

    def sync_comments(self, force=False):
        """Set table and column comments from the domain's docs where they differ. Returns the number changed.
        Same release gate as sync_views: skipped (0, one stderr line) unless release_gate() or force=True."""
        stmts = self._comment_statements()
        if not (force or self.release_gate()):
            if stmts:
                print(f'{self.alias}: {len(stmts)} table/column comments differ from the deployed release; '
                      'run `lake deploy`', file=sys.stderr)
            return 0
        self._in_transaction(stmts)
        return len(stmts)

    def deploy(self, git_sha=None):
        """Make this checkout the deployed release: sync views (requires guard still applies) and comments, and
        record release_hash() in the releases table when the newest row has another hash, all in one transaction
        (rerun on commit conflicts). Returns {'hash', 'previous', 'views', 'comments', 'recorded'}."""
        content = self.domain.release_hash()
        sha = git_sha or self.domain.release_git_sha()

        def attempt():
            self._create_schemas(self.domain.views())
            previous = self.deployed_release()
            stmts, views = self._view_statements()
            comments = self._comment_statements()

            def body():
                for stmt in stmts + comments:
                    self.db.execute(stmt)
                if previous != content:
                    self.db.execute(f'INSERT INTO {self.alias}.{self.domain.releases_table} VALUES (?, ?, ?, ?)',
                                    [content, sha, datetime.now(timezone.utc), socket.gethostname()])
            transaction(self.db, body)
            return {'hash': content, 'previous': previous, 'views': views, 'comments': len(comments),
                    'recorded': previous != content}
        return retry_conflicts(attempt, attempts=8, wait=0.5, jitter=1.0)

    def close(self):
        self.db.close()

    # -- layout and types ------------------------------------------------------------------------------------------
    def apply_layout(self):
        """Bring sort orders, partition keys and catalog options in line with the domain's sorted_by / partitioned_by
        / options.

        Idempotent: each ALTER or set_option commits a snapshot, so only changed ones run. Tables created by
        _setup already have their layout, so on a new lake only the options change. Returns the changes made."""
        a, meta = self.alias, f'__ducklake_metadata_{self.alias}'
        changes = []
        have_opts = {name: value for name, value in self.db.execute(
            f"SELECT option_name, value FROM ducklake_options({sql_str(a)}) WHERE scope = 'GLOBAL'").fetchall()}
        for name, value in self.domain.options.items():
            if have_opts.get(name) != str(value):     # the catalog stores option values as text
                self.db.execute(f'CALL {a}.set_option(?, ?)', [name, value])
                changes.append(f'{name}={value}')
        current = {}
        for schema, table, expr in self.db.execute(f'''
            SELECT sc.schema_name, t.table_name, e.expression FROM {meta}.ducklake_sort_info s
            JOIN {meta}.ducklake_sort_expression e USING (sort_id, table_id)
            JOIN {meta}.ducklake_table t USING (table_id)
            JOIN {meta}.ducklake_schema sc ON sc.schema_id = t.schema_id AND sc.end_snapshot IS NULL
            WHERE s.end_snapshot IS NULL AND t.end_snapshot IS NULL
            ORDER BY sc.schema_name, t.table_name, e.sort_key_index''').fetchall():
            current.setdefault(qualified(schema, table), []).append(expr)
        for table, keys in self.domain.sorted_by.items():
            if tuple(current.get(table, ())) != keys:
                self.db.execute(f"ALTER TABLE {a}.{table} SET SORTED BY ({', '.join(f'{k} ASC' for k in keys)})")
                changes.append(f"{table} sorted by {', '.join(keys)}")
        parts = {}
        for schema, table, transform, column in self.db.execute(f'''
            SELECT sc.schema_name, t.table_name, pc.transform, c.column_name
            FROM {meta}.ducklake_partition_info pi
            JOIN {meta}.ducklake_partition_column pc USING (partition_id, table_id)
            JOIN {meta}.ducklake_table t ON t.table_id = pi.table_id AND t.end_snapshot IS NULL
            JOIN {meta}.ducklake_schema sc ON sc.schema_id = t.schema_id AND sc.end_snapshot IS NULL
            JOIN {meta}.ducklake_column c
              ON c.table_id = pc.table_id AND c.column_id = pc.column_id AND c.end_snapshot IS NULL
            WHERE pi.end_snapshot IS NULL ORDER BY sc.schema_name, t.table_name, pc.partition_key_index''').fetchall():
            parts.setdefault(qualified(schema, table), []).append(f'{transform}({column})')
        for table, keys in self.domain.partitioned_by.items():
            if tuple(parts.get(table, ())) != keys:
                self.db.execute(f"ALTER TABLE {a}.{table} SET PARTITIONED BY ({', '.join(keys)})")
                changes.append(f"{table} partitioned by {', '.join(keys)}")
        return changes

    def type_drift(self):
        """{table: [(column, stored type, declared type)]} where the lake differs from the domain's tables."""
        stored = {(qualified(s, t), c): ty for s, t, c, ty in self._catalog(
            "SELECT schema_name, table_name, column_name, data_type FROM duckdb_columns() "
            "WHERE database_name = {db} AND NOT internal")}
        alias = {'TIMESTAMP WITH TIME ZONE': 'TIMESTAMPTZ'}
        drift = {}
        for table in self.tables:
            for col, declared in self.domain.column_types(table):
                have = alias.get(stored.get((table, col)), stored.get((table, col)))
                if have is not None and have != declared:
                    drift.setdefault(table, []).append((col, have, declared))
        return drift

    def migrate_types(self, log=print):
        """Rewrite tables whose stored column types differ from the domain's tables (e.g. VARCHAR -> DOUBLE).

        DuckLake can't ALTER VARCHAR into a number, so each table is copied into a typed table (created with the
        table's partition and sort keys) and swapped in one transaction. Aborts (nothing changes) if a non-empty
        value fails to cast."""
        a = self.alias
        for table, cols in self.type_drift().items():
            changed = {c for c, *_ in cols}
            log(f'{table}: ' + ', '.join(f'{c} {x} -> {y}' for c, x, y in cols))
            exprs = []
            for col, sql_type in self.domain.column_types(table):
                if col in changed:
                    exprs.append(f"TRY_CAST(NULLIF(trim({col}::VARCHAR), '') AS {sql_type}) AS {col}")
                else:
                    exprs.append(col)
            bad = self.db.execute(f"SELECT count(*) FROM {a}.{table} WHERE " + ' OR '.join(
                f"(NULLIF(trim({c}::VARCHAR), '') IS NOT NULL AND TRY_CAST(trim({c}::VARCHAR) AS {t}) IS NULL)"
                for c, _, t in cols)).fetchone()[0]
            if bad:
                raise ValueError(f'{table}: {bad} values would not convert; nothing changed')

            def swap(table=table, exprs=exprs):
                self.db.execute(self.domain.create_table_sql(table, name=f'{table}__typed'))
                self.db.execute(f"INSERT INTO {a}.{table}__typed SELECT {', '.join(exprs)} FROM {a}.{table}")
                before = self.db.execute(f'SELECT count(*) FROM {a}.{table}').fetchone()[0]
                after = self.db.execute(f'SELECT count(*) FROM {a}.{table}__typed').fetchone()[0]
                if before != after:
                    raise RuntimeError(f'{table}: row count changed {before} -> {after}')
                self.db.execute(f'DROP TABLE {a}.{table}')
                self.db.execute(f'ALTER TABLE {a}.{table}__typed RENAME TO {split_name(table)[1]}')
                return after
            log(f'{table}: rewrote {transaction(self.db, swap):,} rows')

    # -- loads -----------------------------------------------------------------------------------------------------
    def delete_where_in(self, table, column, values):
        """Delete rows whose `column` is in `values` (one statement, retried on commit conflicts).
        Bulk jobs call this once for the ids they own, then load with append=True."""
        if table not in self.tables or column not in self.domain.fields(table):
            raise ValueError('invalid table or column')
        if not values:
            return
        retry_conflicts(lambda: self.db.execute(
            f'DELETE FROM {self.alias}.{table} WHERE {column} IN (SELECT unnest(?::VARCHAR[]))', [sorted(set(values))]),
            attempts=8, wait=0.5, jitter=1.0)

    def load(self, table, rows, append=False):
        """Atomic upsert by natural key. Within a batch, the last row for a key wins.

        append=True skips the existing-key check: only for callers that already removed any
        rows these keys could collide with (see delete_where_in)."""
        if table not in self.tables:
            raise ValueError('invalid table')
        a = self.alias
        cols, keys = self.domain.fields(table), self.tables[table][0].split(',')
        arrow = isinstance(rows, pa.Table)  # already typed: typed_batch() output (minute-bar handlers build it per page)
        if arrow:
            if rows.schema != typed_batch(table, [], self.tables).schema:
                raise ValueError('arrow schema does not match the declared table')
            if not rows.num_rows:
                return 0
        elif not rows:
            return 0
        elif any(len(r) != len(cols) for r in rows):
            raise ValueError('row shape mismatch')
        self.db.execute('DROP TABLE IF EXISTS temp.staged')
        self.db.execute(f'CREATE TEMP TABLE staged ({self.tables[table][1]})')
        # Rows become an Arrow table typed from the declared schema, so DuckDB never guesses a type
        # (API numbers arrive as a JSON mix of ints and floats). ~1000x faster than executemany.
        self.db.register('incoming_rows', rows if arrow else typed_batch(table, rows, self.tables))
        try:
            self.db.execute('INSERT INTO staged SELECT * FROM incoming_rows')
        finally:
            self.db.unregister('incoming_rows')
        for key in keys:
            if self.db.execute(f'SELECT COUNT(*) FROM staged WHERE {key} IS NULL').fetchone()[0]:
                raise ValueError(f'null natural key {key}')
        self.db.execute(f'''CREATE OR REPLACE TEMP TABLE clean AS SELECT {','.join(cols)} FROM staged
          QUALIFY row_number() OVER (PARTITION BY {','.join(keys)} ORDER BY rowid DESC) = 1''')
        match = ' AND '.join(f'target.{k} = src.{k}' for k in keys)

        def upsert():
            # DuckLake treats any DELETE as conflicting with concurrent inserts, even one that
            # matches nothing. Brand-new keys (the common case in a backfill) just append, and
            # concurrent appends don't conflict; overlapping keys still upsert.
            overlap = not append and self.db.execute(
                f'SELECT 1 FROM {a}.{table} AS target WHERE EXISTS (SELECT 1 FROM clean AS src WHERE {match}) LIMIT 1'
            ).fetchone()
            if overlap:
                self.db.execute(f'DELETE FROM {a}.{table} AS target WHERE EXISTS (SELECT 1 FROM clean AS src WHERE {match})')
            self.db.execute(f'INSERT INTO {a}.{table} SELECT * FROM clean')
        # retry commit conflicts with another writer on the same table
        transaction(self.db, upsert, attempts=5, wait=0.2, jitter=0.3)
        return self.db.execute('SELECT COUNT(*) FROM clean').fetchone()[0]

    def depth(self, symbol=None):
        """(table, min date, max date, rows) per table in the domain's depth map."""
        out = []
        for table, col in self.domain.depth.items():
            where, args = ('WHERE symbol = ?', [symbol]) if symbol and 'symbol' in self.domain.fields(table) else ('', [])
            if symbol and not where:
                continue
            lo, hi, n = self.db.execute(
                f'SELECT min({col}), max({col}), count(*) FROM {self.alias}.{table} {where}', args).fetchone()
            out.append((table, lo, hi, n))
        return out
