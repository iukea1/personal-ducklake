"""Domain: one DuckLake catalog (its alias, tables, views, docs and connection settings).

Several domains share one physical lake (the same Postgres server and S3 store) with a catalog each, and a reader can
attach them all in one DuckDB connection (lakekit.attach): each under its own alias, so SQL joins across them.

The registries are REFERENCES to the domain package's own objects, never copies: code (and tests) that change
TABLES or VIEWS in place are seen by every Lake of the domain. views, docs and derived_tables are zero-argument
loaders, so building a Domain imports none of its view or gold modules (they may import the table registry).

Connection settings come from env vars named with the domain's env_prefix ('' for markets, 'WEB_' for web):
  {prefix}DUCKLAKE_PG         libpq string of the Postgres catalog; unset/empty = a local SQLite catalog under root
  {prefix}DUCKLAKE_DATA_PATH  s3://bucket/... or a local folder; unset = <root>/parquet
  {prefix}PGPASSWORD          (prefixed domains only) appended as password= when the libpq string has none; the
                              unprefixed PGPASSWORD is read by libpq itself
  {prefix}S3_ENDPOINT, _ACCESS_KEY_ID, _SECRET_ACCESS_KEY, _REGION, _USE_SSL
                              the S3 store; a prefixed domain falls back to the unprefixed S3_* (the same store)
Catalog and data path never fall back: a domain without its own {prefix}DUCKLAKE_PG gets a local catalog, never
another domain's.
"""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from lakekit import schema, views as _views


def _no_views():
    return {}


def _no_docs():
    return {}, {}


def _no_tables():
    return ()


@dataclass(eq=False)
class Domain:
    name: str                       # 'markets', 'web': CLI --domain, lock and folder names
    alias: str                      # catalog alias in SQL: 'lake' (markets), 'web'
    tables: dict                    # {name: (key columns, DDL)}; 'schema.name' outside main
    env_prefix: str = ''
    sorted_by: dict = field(default_factory=dict)
    partitioned_by: dict = field(default_factory=dict)
    options: dict = field(default_factory=dict)          # DuckLake set_option values (GLOBAL scope)
    views: Callable[[], dict] = _no_views                 # () -> {view: spec}, creation order
    docs: Callable[[], tuple] = _no_docs                  # () -> (table_docs, column_docs)
    derived_tables: Callable[[], object] = _no_tables     # () -> table names a derive step fills (views wait on them)
    schemas: tuple = ('main',)                            # schemas SQL refers to (<alias>.<schema>.x); created
    depth: dict = field(default_factory=dict)             # {table: date column} for Lake.depth()
    tiered_tables: tuple = ()                             # high-churn tables lakekit.maintain compacts in tiers
    releases_table: str = schema.RELEASES_TABLE
    code_paths: tuple = ('lakekit/',)                     # repo paths whose edits mark a release '-dirty'

    def __post_init__(self):
        if not re.fullmatch(r'[a-z_][a-z0-9_]*', self.alias):
            raise ValueError(f'domain alias must be a lower-case identifier, not {self.alias!r}')

    # -- connection settings ------------------------------------------------------------------------------------
    def env(self, name, default=''):
        return (os.getenv(self.env_prefix + name) or default).strip()

    def pg_dsn(self, with_password=True):
        """libpq string of the Postgres catalog, or '' (a local SQLite catalog). with_password=False leaves out the
        prefixed domain's {prefix}PGPASSWORD (attach_domain passes it through a DuckDB secret instead, so it never
        shows in duckdb_databases().path)."""
        dsn = self.env('DUCKLAKE_PG')
        pw = self.pg_password()
        if dsn and with_password and pw and 'password=' not in dsn:
            dsn += " password='" + pw.replace('\\', '\\\\').replace("'", "\\'") + "'"
        return dsn

    def pg_password(self):
        """A prefixed domain's {prefix}PGPASSWORD ('' for markets, whose libpq reads PGPASSWORD itself)."""
        return os.getenv(self.env_prefix + 'PGPASSWORD', '') if self.env_prefix else ''

    def backend(self):
        """'postgres' when {prefix}DUCKLAKE_PG is set, else 'sqlite': the catalog backend attach_domain() picks."""
        return 'postgres' if self.pg_dsn() else 'sqlite'

    def metadata_db(self):
        """Name of the catalog database DuckLake attaches next to the alias (its ducklake_* tables)."""
        return f'__ducklake_metadata_{self.alias}'

    def data_path(self):
        """{prefix}DUCKLAKE_DATA_PATH, or '' (the lake root's parquet folder)."""
        return self.env('DUCKLAKE_DATA_PATH')

    def s3(self):
        """S3 settings {endpoint, key_id, secret, region, use_ssl}; a prefixed domain falls back to the unprefixed
        variables. Raises when endpoint or keys are missing."""
        def get(name, default=''):
            return (os.getenv(self.env_prefix + name) or os.getenv(name) or default) if self.env_prefix \
                else (os.getenv(name) or default)
        need = ('S3_ENDPOINT', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY')
        missing = [self.env_prefix + k for k in need if not get(k)]
        if missing:
            raise RuntimeError(f"s3:// {self.env_prefix}DUCKLAKE_DATA_PATH needs {', '.join(missing)}")
        return {'endpoint': get('S3_ENDPOINT'), 'key_id': get('S3_ACCESS_KEY_ID'),
                'secret': get('S3_SECRET_ACCESS_KEY'), 'region': get('S3_REGION', 'us-east-1'),
                'use_ssl': get('S3_USE_SSL', 'false').lower() == 'true'}

    # -- table map ----------------------------------------------------------------------------------------------
    def column_types(self, table):
        return schema.ddl_columns(self.tables[table][1])

    def fields(self, table):
        return [name for name, _ in self.column_types(table)]

    def create_table_sql(self, table, name=None, if_not_exists=False):
        return schema.create_table_sql(self.tables, table, name, if_not_exists, alias=self.alias,
                                       sorted_by=self.sorted_by, partitioned_by=self.partitioned_by)

    # -- views and release ----------------------------------------------------------------------------------------
    def view_comment(self, name):
        return _views.view_comment(self.views(), name)

    def view_requires(self, spec, derived=None):
        return _views.view_requires(spec, self.derived_tables() if derived is None else derived,
                                    alias=self.alias, schemas=self.schemas)

    def release_hash(self):
        table_docs, column_docs = self.docs()
        return _views.release_hash(self.views(), table_docs, column_docs)

    def release_git_sha(self, root=None):
        return _views.release_git_sha(root, self.code_paths)

    def local_root(self, base):
        """Default local lake folder under a data dir: markets keeps data/lake, others data/<alias>."""
        return Path(base) / ('lake' if self.alias == 'lake' else self.alias)
