"""Catalog Explorer: every table and view of every configured domain, served by duckpond.py at /catalog.

    /catalog                                  domains -> tables and views by layer (bronze / silver / gold): full name,
                                              kind, ~rows, one-line doc, freshness badge; a search box filters rows
    /catalog/<domain>/<name>                  one table or view: doc, columns, key, view SQL, upstream / downstream,
                                              freshness, Dagster asset link, example query, sample rows on demand
    /api/catalog/freshness?domain=<domain>    {name: {newest, age, stale, rule}}, cached FRESH_TTL
    /api/catalog/<domain>/<name>/sample       first SAMPLE_ROWS rows, filtered to the freshest date where a date
                                              column exists, SAMPLE_TIMEOUT s at most, cells cut at CELL_CHARS

Read-only through one long-lived lakekit.reader.open(..., sandbox=True) connection (separate from the /lake
Inspector, which is not sandboxed); every request takes its own cursor. The list page reads catalog metadata only
(duckdb_tables / duckdb_views: no table scans); freshness is one batched query per domain (plus one cheap query for
the stale rule), fetched by the page after it loads. Names in a URL are checked against the domain's registry, and
errors are scrubbed with reader.scrub before they reach a page.

Layer rule: the same as lake_dagster.assets.layer (tests check they agree); lake_dagster imports dagster, which
duckpond's venv doesn't have.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import html
import json
import os
import re
import threading
import time
from datetime import date, datetime, timezone

import duckdb

from lakekit import contracts as kit_contracts
from lakekit import reader
from lakekit.views import ref_pattern
from stock_lake.dashboard.duckpond_lake import cell

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from pathlib import Path

    from lakekit.domain import Domain

LAYERS = ('bronze', 'silver', 'gold')
LIST_TTL = 60            # s: catalog metadata (names, ~rows, comments)
FRESH_TTL = 600          # s: freshness values
FRESH_TIMEOUT = 120      # s: the batched freshness query
SAMPLE_ROWS = 20
SAMPLE_TIMEOUT = 10      # s
CELL_CHARS = 80
DAGSTER_UI_URL = 'https://lake-box.example.ts.net:13070'
DATE_TYPES = ('DATE', 'TIMESTAMP WITH TIME ZONE', 'TIMESTAMP')


def dagster_base():
    return (os.getenv('DAGSTER_UI_URL') or DAGSTER_UI_URL).rstrip('/')


def configured_domains():
    """markets, plus every other registered domain whose shared catalog is configured ({prefix}DUCKLAKE_PG); the
    rule mcp_lake.py uses. A domain without one would attach as an empty local lake."""
    from stock_lake.domain import DOMAINS, MARKETS
    return [MARKETS] + [d for name, d in DOMAINS.items() if name != MARKETS.name and d.pg_dsn()]


# -- names and layers ---------------------------------------------------------------------------------------------
def split(name: str):
    """'silver.prices' -> ('silver', 'prices'); 'prices' -> ('main', 'prices')."""
    schema, _, bare = name.rpartition('.')
    return schema or 'main', bare


def layer(domain: Any, name: str, derived: Collection[str] | None = None):
    """bronze | silver | gold, as lake_dagster.assets.layer: the schema when it is a layer; in main, a table no build
    step fills is bronze, a derived table or a view gold."""
    schema, _ = split(name)
    if schema in LAYERS:
        return schema
    derived = set(domain.derived_tables()) if derived is None else derived
    return 'bronze' if name in domain.tables and name not in derived else 'gold'


def names(domain: Domain):
    """Every table and view name of a domain (registry order), lake_releases left out."""
    out = [n for n in domain.tables if n != domain.releases_table]
    return out + [n for n in domain.views() if n not in domain.tables]


def silver_base(domain: Domain, name: str):
    """The bronze table a silver view mirrors ('silver.prices' -> 'prices', web 'silver.events' -> 'bronze.events'),
    or None."""
    schema, bare = split(name)
    if schema != 'silver':
        return None
    return next((t for t in (bare, f'bronze.{bare}') if t in domain.tables), None)


def full_name(domain: Domain, name: str):
    return f'{domain.alias}.{name}'


def one_line(doc: Any, limit: int = 220):
    doc = ' '.join((doc or '').split())
    doc = doc.split('\n\nColumns:')[0]
    end = doc.find('. ')
    if 0 < end < limit:
        return doc[:end + 1]
    return doc if len(doc) <= limit else doc[:limit - 1].rstrip() + '…'


def sql_lit(text: Any):
    return "'" + str(text).replace("'", "''") + "'"


# -- freshness --------------------------------------------------------------------------------------------------------
def freshness_specs(domain: Domain):
    """{name: (column, newest SQL, rule or None)}. rule = (column, basis, max_lag, last_final SQL) for the stale
    check. markets: contracts.FRESHNESS (with its catalog-max and FRESHNESS_NEWEST variants). Other domains: max of
    loaded_at, or max_loaded_at in tables that keep it, no stale rule."""
    a = domain.alias
    out = {}
    if domain.name == 'markets':
        from stock_lake.core import contracts
        file_max = kit_contracts.file_max_template(a)
        last_final = getattr(contracts, '_LAST_FINAL', None)
        for t, (col, basis, lag) in contracts.FRESHNESS.items():
            if t not in domain.tables:
                continue
            newest = contracts.FRESHNESS_NEWEST.get(t) or (
                file_max.format(type='TIMESTAMPTZ' if col.endswith('_at') else 'DATE', table=t, column=col)
                if t in contracts.FRESHNESS_FROM_CATALOG else f'(SELECT max({col}) FROM {a}.{t})')
            out[t] = (col, newest, (col, basis, lag, last_final) if last_final or basis == 'days' else None)
        return out
    for t in domain.tables:
        if t == domain.releases_table:
            continue
        cols = dict(domain.column_types(t))
        col = 'loaded_at' if 'loaded_at' in cols else 'max_loaded_at' if 'max_loaded_at' in cols else None
        if col:
            schema, bare = split(t)
            out[t] = (col, f'(SELECT max({col}) FROM {a}.{schema}.{bare})', None)
    return out


def newest_literal(column: str, value: date | datetime | str | None):
    kind = 'TIMESTAMPTZ' if column.endswith('_at') else 'DATE'
    return f'NULL::{kind}' if value is None else f'{kind} {sql_lit(value)}'


def stale_sql(domain: Domain, name: str, rule: tuple[Any, ...], value: str | None):
    """SQL returning one row when the table is stale, with its newest value given as a literal (the stale query then
    only counts sessions)."""
    col, basis, lag, last_final = rule
    _, _, sql = kit_contracts.freshness_check(name, col, basis, lag, alias=domain.alias,
                                              newest=newest_literal(col, value), last_final=last_final)
    return sql


def rule_text(rule: tuple[Any, ...] | None):
    if not rule:
        return ''
    col, basis, lag, _ = rule
    if basis == 'days':
        return f'stale when max({col}) is over {lag} days old'
    return f'stale when {lag + 1}+ final sessions are after max({col})'


def age_text(value: date | datetime | str | None, now: datetime | None = None):
    """'3d', '5h', '12m' since a date or timestamp (a date counts from its midnight UTC); '' when unknown."""
    now = now or datetime.now(timezone.utc)
    if value is None:
        return ''
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace(' ', 'T')) if len(value) > 10 else date.fromisoformat(value)
        except ValueError:
            return ''
    if isinstance(value, date) and not isinstance(value, datetime):
        days = (now.date() - value).days
        return 'today' if days == 0 else f'{days}d'
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    secs = max(0, (now - value).total_seconds())
    if secs < 3600:
        return f'{int(secs // 60)}m'
    if secs < 86400 * 2:
        return f'{int(secs // 3600)}h'
    return f'{int(secs // 86400)}d'


def fmt_newest(value: date | datetime | str | None):
    """Newest value as shown: a date as is, a timestamp to the minute in UTC."""
    if value is None:
        return ''
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value.strftime('%Y-%m-%d %H:%M') + ' UTC'
    if isinstance(value, date):
        return value.isoformat()
    text = str(value)
    if len(text) > 10:
        try:
            return fmt_newest(datetime.fromisoformat(text.replace(' ', 'T')))
        except ValueError:
            return text
    return text


# -- example query --------------------------------------------------------------------------------------------------
def date_column(domain: Domain, name: str, cols: list[tuple[str, str]]):
    """The column a table is filtered by date on: Domain.depth, the freshness column, else the first DATE /
    TIMESTAMP column. cols: [(name, type)]."""
    types = dict(cols)
    base = silver_base(domain, name) or name
    fresh = freshness_specs_cached(domain).get(base)
    for c in (domain.depth.get(name), domain.depth.get(base), fresh and fresh[0]):
        if c and str(types.get(c, '')).upper() in DATE_TYPES:
            return c
    for c, t in cols:
        if str(t).upper() in DATE_TYPES:
            return c
    return None


_SPEC_CACHE = {}


def freshness_specs_cached(domain: Domain):
    if domain.name not in _SPEC_CACHE:
        _SPEC_CACHE[domain.name] = freshness_specs(domain)
    return _SPEC_CACHE[domain.name]


def example_query(domain: Domain, name: str, cols: list[tuple[str, str]], key: str = ''):
    """A sensible first SELECT: a symbol (or contract) filter when the table has one, the last week by its date
    column, newest first, LIMIT 100."""
    have = [c for c, _ in cols]
    types = dict(cols)
    where = []
    if 'symbol' in have:
        where.append("symbol = 'AAPL'")
    elif 'underlying' in have:
        where.append("underlying = 'AAPL'")
    elif 'contract' in have:
        where.append("contract LIKE 'AAPL%'")
    dc = date_column(domain, name, cols)
    if dc:
        where.append(f'{dc} >= current_date - INTERVAL 7 DAY' if str(types[dc]).upper() == 'DATE'
                     else f'{dc} >= now() - INTERVAL 1 DAY')
    order = [f'{dc} DESC'] if dc else [k.strip() for k in key.split(',') if k.strip() in have]
    sql = f'SELECT *\nFROM {full_name(domain, name)}'
    if where:
        sql += '\nWHERE ' + '\n  AND '.join(where)
    if order:
        sql += '\nORDER BY ' + ', '.join(order)
    return sql + '\nLIMIT 100'


# -- the explorer -----------------------------------------------------------------------------------------------------
class Catalog:
    """One sandboxed read-only connection over every configured domain; per-request cursors."""

    def __init__(self, domains: list[Domain] | None = None, roots: dict[str, str | Path] | None = None, memory_limit: str | None = None):
        self._domains = domains
        self.roots = roots or {}
        self.memory_limit = memory_limit or os.getenv('CATALOG_MEMORY_LIMIT') or '2GB'
        self.lock = threading.Lock()
        self.db = None
        self.list_cache, self.list_at = None, 0
        self.fresh = {}            # domain name -> (computed_at, {name: info}, error)
        self.fresh_locks = {}

    @property
    def domains(self):
        if self._domains is None:
            self._domains = configured_domains()
        return self._domains

    def domain(self, name: str):
        for d in self.domains:
            if d.name == name:
                return d
        raise KeyError(f'domain {name}')

    def check_name(self, domain: Domain, name: str):
        if name not in names(domain):
            raise KeyError(f'{domain.name}/{name}')
        return name

    def scrub(self, exc: BaseException):
        return reader.scrub(exc, self.domains)

    # -- connection ------------------------------------------------------------------------------------------
    def _connection(self):
        with self.lock:
            if self.db is None:
                self.db = reader.open(self.domains, sandbox=True, roots=self.roots, memory_limit=self.memory_limit)
            return self.db

    def run(self, fn: Callable[..., Any], *args: Any, timeout: float | None = None):
        """fn(cursor, *args) on a fresh cursor of the shared connection; interrupted after `timeout` s. A database
        error other than the interrupt drops the connection (reconnect next time). Errors come back as RuntimeError
        with secrets scrubbed."""
        try:
            db = self._connection()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(self.scrub(exc)) from None
        cur = db.cursor()
        timer = threading.Timer(timeout, cur.interrupt) if timeout else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            return fn(cur, *args)
        except duckdb.InterruptException:
            raise TimeoutError(f'query interrupted after {timeout} s') from None
        except duckdb.Error as exc:
            if not isinstance(exc, (duckdb.CatalogException, duckdb.BinderException, duckdb.ParserException,
                                    duckdb.ConversionException, duckdb.InvalidInputException)):
                with self.lock:
                    if self.db is db:
                        try:
                            db.close()
                        except Exception:  # noqa: BLE001
                            pass
                        self.db = None
            raise RuntimeError(f'{type(exc).__name__}: {self.scrub(exc)}'[:500]) from None
        finally:
            if timer:
                timer.cancel()
            try:
                cur.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    # -- metadata (catalog only) -----------------------------------------------------------------------------------
    def _meta(self, cur: duckdb.DuckDBPyConnection):
        """{alias: {(schema, name): {'kind', 'rows', 'comment', 'sql'}}} from duckdb_tables / duckdb_views."""
        aliases = [d.alias for d in self.domains]
        marks = ', '.join('?' * len(aliases))
        out = {a: {} for a in aliases}
        for db, schema, name, rows, comment in cur.execute(
                f'SELECT database_name, schema_name, table_name, estimated_size, comment FROM duckdb_tables() '
                f'WHERE database_name IN ({marks})', aliases).fetchall():
            out[db][schema, name] = {'kind': 'table', 'rows': rows, 'comment': comment, 'sql': None}
        for db, schema, name, comment, sql in cur.execute(
                f'SELECT database_name, schema_name, view_name, comment, sql FROM duckdb_views() '
                f'WHERE database_name IN ({marks}) AND NOT internal', aliases).fetchall():
            out[db][schema, name] = {'kind': 'view', 'rows': None, 'comment': comment, 'sql': sql}
        return out

    def meta(self):
        with self.lock:
            fresh = self.list_cache is not None and time.time() - self.list_at < LIST_TTL
            if fresh:
                return self.list_cache
        m = self.run(self._meta, timeout=60)
        with self.lock:
            self.list_cache, self.list_at = m, time.time()
        return m

    def entry(self, d: Domain, name: str, meta: Any):
        schema, bare = split(name)
        m = meta.get(d.alias, {}).get((schema, bare))
        views = d.views()
        is_view = name in views and name not in d.tables
        table_docs, _ = d.docs()
        doc = views[name].get('doc') if is_view else table_docs.get(name)
        doc = doc or (m and m['comment']) or ''
        return {'domain': d.name, 'name': name, 'full': full_name(d, name), 'layer': layer(d, name),
                'kind': 'view' if is_view else 'table', 'rows': m and m['rows'], 'deployed': m is not None,
                'doc': one_line(doc), 'url': f'catalog/{d.name}/{name}',
                'fresh': name in freshness_specs_cached(d)}

    def listing(self):
        """[{domain, alias, layers: {layer: [entry]}}] for every configured domain."""
        meta = self.meta()
        out = []
        for d in self.domains:
            groups = {lyr: [] for lyr in LAYERS}
            for n in names(d):
                e = self.entry(d, n, meta)
                groups[e['layer']].append(e)
            out.append({'domain': d.name, 'alias': d.alias, 'layers': groups})
        return out

    # -- freshness -----------------------------------------------------------------------------------------------------
    def _freshness(self, cur: Any, d: Domain, specs: dict[str, tuple[Any, ...]]):
        have = {(s, n) for s, n in cur.execute(
            'SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = ?', [d.alias]).fetchall()}
        todo = [t for t in specs if split(t) in have]
        if not todo:
            return {}
        row = cur.execute('SELECT ' + ', '.join(f'({specs[t][1]}) AS c{i}' for i, t in enumerate(todo))).fetchone()
        values = dict(zip(todo, row))
        now = datetime.now(timezone.utc)
        out = {t: {'column': specs[t][0], 'newest': fmt_newest(v), 'raw': None if v is None else str(v),
                   'age': age_text(v, now), 'stale': None, 'rule': rule_text(specs[t][2])}
               for t, v in values.items()}
        ruled = [t for t in todo if specs[t][2]]
        if ruled:
            arms = ' UNION ALL '.join(f'SELECT {i} AS i, EXISTS ({stale_sql(d, t, specs[t][2], out[t]["raw"])}) AS s'
                                      for i, t in enumerate(ruled))
            for i, stale in cur.execute(arms).fetchall():
                out[ruled[i]]['stale'] = bool(stale)
        return out

    def freshness(self, domain_name: str):
        """{name: {column, newest, age, stale, rule}} for a domain, cached FRESH_TTL; one batched query."""
        d = self.domain(domain_name)
        with self.lock:
            lk = self.fresh_locks.setdefault(d.name, threading.Lock())
        with lk:  # one computation per domain at a time; later callers get its result
            got = self.fresh.get(d.name)
            if got and time.time() - got[0] < FRESH_TTL:
                return {'domain': d.name, 'at': got[0], 'tables': got[1], 'error': got[2]}
            try:
                values, err = self.run(self._freshness, d, freshness_specs_cached(d), timeout=FRESH_TIMEOUT), None
            except (RuntimeError, TimeoutError) as exc:
                values, err = (got[1] if got else {}), str(exc)[:300]
            self.fresh[d.name] = (time.time(), values, err)
            return {'domain': d.name, 'at': self.fresh[d.name][0], 'tables': values, 'error': err}

    def cached_freshness(self, d: Domain):
        got = self.fresh.get(d.name)
        return got[1] if got else {}

    # -- detail ------------------------------------------------------------------------------------------------------
    def _columns(self, cur: duckdb.DuckDBPyConnection, d: Domain, name: str):
        schema, bare = split(name)
        return cur.execute('SELECT column_name, data_type, comment FROM duckdb_columns() WHERE database_name = ? '
                           'AND schema_name = ? AND table_name = ? ORDER BY column_index',
                           [d.alias, schema, bare]).fetchall()

    def refs(self, d: Domain, sql: str | None):
        """Names of the domain's tables and views a SQL text reads."""
        known = set(names(d))
        out = []
        for schema, bare in ref_pattern(d.alias, tuple(d.schemas)).findall(sql or ''):
            n = bare if schema in ('', 'main') else f'{schema}.{bare}'
            if n in known and n not in out:
                out.append(n)
        return out

    def base_tables(self, d: Domain, name: str, depth: int = 4):
        """The tables a name reads in the end: itself for a table; for a view, the tables its SQL names, following
        views it reads down to `depth` levels."""
        if name in d.tables:
            return [name]
        out = []
        if depth:
            for r in self.refs(d, (d.views().get(name) or {}).get('sql')):
                out += [t for t in self.base_tables(d, r, depth - 1) if t not in out]
        return out

    def detail(self, domain_name: str, name: str):
        d = self.domain(domain_name)
        self.check_name(d, name)
        meta = self.meta()
        e = self.entry(d, name, meta)
        m = meta.get(d.alias, {}).get(split(name))
        views = d.views()
        spec = views.get(name) if e['kind'] == 'view' else None
        table_docs, column_docs = d.docs()
        doc = (spec or {}).get('doc') if spec else table_docs.get(name)
        doc = doc or (m and (m['comment'] or '').split('\n\nColumns:')[0]) or ''
        cols = self.run(self._columns, d, name, timeout=30) if m else []
        if not cols and name in d.tables:
            cols = [(c, t, None) for c, t in d.column_types(name)]
        cdocs = (spec or {}).get('columns') or column_docs.get(name, {}) or {}
        base = silver_base(d, name)
        key = d.tables[name][0] if name in d.tables else (d.tables[base][0] if base else '')
        columns = [{'name': c, 'type': t, 'doc': cdocs.get(c) or (cm or '')} for c, t, cm in cols]
        sql = (spec or {}).get('sql') or (m and m['sql'])  # the code's formatted SQL; the catalog's when unknown
        upstream = [n for n in self.refs(d, (spec or {}).get('sql') or sql) if n != name] if e['kind'] == 'view' else []
        requires = d.view_requires(spec) if spec else []
        downstream = [v for v, s in views.items() if v != name and name in self.refs(d, s.get('sql'))]
        lyr = e['layer']
        fresh = self.cached_freshness(d).get(name)
        return {**e, 'doc_full': doc, 'columns': columns, 'key': key, 'sql': sql, 'upstream': upstream,
                'requires': requires, 'downstream': downstream, 'freshness': fresh,
                'freshness_rule': rule_text(freshness_specs_cached(d).get(name, (None, None, None))[2]),
                'dagster': f'{dagster_base()}/assets/{d.name}/{lyr}/{split(name)[1]}',
                'example': example_query(d, name, [(c['name'], c['type']) for c in columns], key)}

    # -- sample rows --------------------------------------------------------------------------------------------------
    def _file_max(self, cur: Any, d: Domain, tables: list[str], column: str, kind: str):
        """Newest value of `column` over the live Parquet files of `tables`, from the catalog's column stats (no
        scan). Rows still inlined in the catalog are not counted (small tables: no filter needed)."""
        m = d.metadata_db()
        best = None
        for t in tables:
            schema, bare = split(t)
            v = cur.execute(f"""SELECT max(TRY_CAST(s.max_value AS {kind})) FROM {m}.ducklake_file_column_stats s
                JOIN {m}.ducklake_data_file f ON f.data_file_id = s.data_file_id AND f.end_snapshot IS NULL
                JOIN {m}.ducklake_table tb ON tb.table_id = s.table_id AND tb.end_snapshot IS NULL
                JOIN {m}.ducklake_schema sc ON sc.schema_id = tb.schema_id AND sc.end_snapshot IS NULL
                JOIN {m}.ducklake_column c ON c.table_id = s.table_id AND c.column_id = s.column_id
                  AND c.end_snapshot IS NULL
                WHERE sc.schema_name = ? AND tb.table_name = ? AND c.column_name = ?""",
                            [schema, bare, column]).fetchone()[0]
            if v is not None and (best is None or v > best):
                best = v
        return best

    def _sample(self, cur: duckdb.DuckDBPyConnection, d: Domain, name: str):
        cols = self._columns(cur, d, name)
        types = {c: str(t).upper() for c, t, _ in cols}
        dc = date_column(d, name, [(c, t) for c, t, _ in cols])
        newest = None
        if dc:
            kind = 'DATE' if types[dc] == 'DATE' else 'TIMESTAMPTZ'
            src = [t for t in self.base_tables(d, name) if dc in dict(d.column_types(t))]
            fresh = self.cached_freshness(d).get(name)
            if fresh and fresh['column'] == dc and fresh['raw']:
                newest = fresh['raw']
            elif src:
                newest = self._file_max(cur, d, src, dc, kind)
        schema, bare = split(name)
        rel = f'{d.alias}."{schema}"."{bare}"'
        if newest is not None:
            if types[dc] == 'DATE':
                where, args, desc = f'WHERE "{dc}" = ?::DATE', [str(newest)], f'{dc} = {fmt_newest(newest)}'
            else:
                where, args, desc = (f'WHERE "{dc}" >= ?::TIMESTAMPTZ - INTERVAL 1 DAY', [str(newest)],
                                     f'{dc} within a day of {fmt_newest(newest)}')
        else:
            where, args, desc = '', [], 'no date filter'
        sql = f'SELECT * FROM {rel} {where} LIMIT {SAMPLE_ROWS}'
        cur.execute(sql, args)
        names_ = [x[0] for x in cur.description]
        rows = cur.fetchmany(SAMPLE_ROWS)
        return {'columns': names_, 'filter': desc,
                'rows': [[trunc(cell(v)) for v in r] for r in rows]}

    def sample(self, domain_name: str, name: str):
        d = self.domain(domain_name)
        self.check_name(d, name)
        t0 = time.time()
        try:
            out = self.run(self._sample, d, name, timeout=SAMPLE_TIMEOUT)
        except TimeoutError:
            raise TimeoutError(f'no sample: the read took over {SAMPLE_TIMEOUT} s (this view computes over whole '
                               'tables; run the example query with a filter instead)') from None
        return {**out, 'seconds': round(time.time() - t0, 2)}

    # -- HTTP --------------------------------------------------------------------------------------------------------
    def api(self, path: str, q: dict[str, list[str]]):
        """/api/catalog/freshness?domain=x, /api/catalog/list, /api/catalog/<domain>/<name>[/sample]."""
        parts = path.split('/')[3:]
        if parts == ['freshness']:
            return self.freshness((q.get('domain') or [''])[0])
        if parts == ['list']:
            return self.listing()
        if len(parts) == 3 and parts[2] == 'sample':
            return self.sample(parts[0], parts[1])
        if len(parts) == 2:
            return self.detail(parts[0], parts[1])
        raise KeyError(path)

    def list_page(self):
        try:
            body, err = self.listing(), None
        except (RuntimeError, TimeoutError) as exc:
            body, err = [], str(exc)
        return render_list(body, err)

    def detail_page(self, domain_name: str, name: str):
        return render_detail(self.detail(domain_name, name))


def trunc(v: Any):
    if isinstance(v, str) and len(v) > CELL_CHARS:
        return v[:CELL_CHARS - 1] + '…'
    return v


# -- HTML ---------------------------------------------------------------------------------------------------------
e = html.escape

CSS = r'''
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--good:#1a9e3a;--bad:#c0392b;--hl:#fff1b8;--code:#f4efe0}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 50%);min-height:100vh;overflow-x:hidden}
a{color:inherit}
header{text-align:center;padding:18px 16px 4px}
h1{margin:0;font-size:clamp(26px,5.5vw,46px);text-shadow:3px 3px 0 #ffd23f;overflow-wrap:anywhere}
.tag{color:var(--muted);margin:6px auto 0;max-width:760px}
.back{display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;box-shadow:3px 3px 0 var(--line)}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px 40px}
h2{margin:28px 0 8px}
h2 small,h3 small{font-weight:400;color:var(--muted);font-size:14px}
h3{margin:16px 0 6px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);min-width:0;margin-bottom:14px}
.muted{color:var(--muted);font-size:13px}
.err{color:var(--bad);font-size:13px}
.chip{font-size:11px;padding:1px 8px;border-radius:99px;border:2px solid var(--line);display:inline-block;color:#2b2350;white-space:nowrap;background:#eee}
.chip.bronze{background:#f0c28a}.chip.silver{background:#dfe3ea}.chip.gold{background:#ffd23f}
.chip.ok{background:#a6f0a0}.chip.stale{background:#ff9a8a}.chip.view{background:#d9b8ff}.chip.table{background:#9ad0ff}
.scroll{overflow-x:auto;max-width:100%}
table.data{border-collapse:collapse;font-size:13px;width:100%}
table.data th,table.data td{padding:4px 7px;border-bottom:1px solid #2b235022;text-align:left;vertical-align:top}
table.data th{background:var(--card);border-bottom:2px solid var(--line)}
table.data td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
table.data td.name{white-space:nowrap;font-weight:600}
table.data td.name a{text-decoration:none}
table.data td.name a:hover{text-decoration:underline}
table.data td.doc{color:var(--muted);min-width:220px}
table.data tr:hover td{background:#ffe3a0}
table.rows td,table.rows th{white-space:nowrap;font-size:12px}
.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:10px 0}
select,input{font:inherit;border:3px solid var(--line);border-radius:12px;padding:3px 10px;background:#fff;color:#2b2350;min-width:0}
input[type=search]{width:min(320px,100%)}
button{font:inherit;font-weight:600;border:3px solid var(--line);border-radius:12px;padding:2px 10px;background:#ffd23f;color:#2b2350;cursor:pointer;box-shadow:2px 2px 0 var(--line)}
button:active{transform:translate(2px,2px);box-shadow:none}
pre{margin:4px 0;background:var(--code);border:2px solid #2b235033;border-radius:10px;padding:8px;font-size:12px;overflow:auto;max-height:420px;white-space:pre-wrap;overflow-wrap:anywhere}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 12px;font-size:14px}
.kv b{color:var(--muted);font-weight:600}
.kv div{min-width:0;overflow-wrap:anywhere}
.doc{white-space:pre-wrap;line-height:1.4}
@media (max-width:640px){table.list td.doc,table.list th.doc,table.list td.kind,table.list th.kind{display:none}
  table.list td.name{white-space:normal;overflow-wrap:anywhere}.kv{grid-template-columns:1fr}}
'''

HEAD = '''<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>📚</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@400;600;700&display=swap" rel="stylesheet">
<style>{css}</style></head><body>
'''


def _rows(n: int | float | None):
    if n is None:
        return ''
    n = int(n)
    for div, suf in ((1e9, 'B'), (1e6, 'M'), (1e3, 'k')):
        if n >= div:
            return f'~{n / div:.1f}{suf}'
    return f'~{n}'


def render_list(listing: list[dict[str, Any]], err: str | None = None):
    out = [HEAD.format(title='Catalog · Duck Pond', css=CSS),
           '<header><h1>📚 Catalog</h1><div class="tag">Every table and view in the lake, by domain and layer. '
           'Click a name for its columns, SQL, an example query and sample rows.</div>'
           '<a class="back" href="./">🦆 Duck Pond</a> <a class="back" href="lake">🔬 Under the pond</a></header>'
           '<div class="wrap"><div class="controls"><input type="search" id="q" placeholder="filter: name, doc, layer…" '
           'autofocus> <label class="muted"><input type="checkbox" id="stale"> stale only</label> '
           '<span class="muted" id="count"></span></div>']
    if err:
        out.append(f'<div class="card err">{e(err)}</div>')
    for dom in listing:
        n = sum(len(v) for v in dom['layers'].values())
        out.append(f'<h2>{e(dom["domain"])} <small>catalog <code>{e(dom["alias"])}</code> · {n} tables and views'
                   f' · <span class="fstate" data-domain="{e(dom["domain"])}">freshness loading…</span></small></h2>')
        for lyr, items in dom['layers'].items():
            if not items:
                continue
            out.append(f'<div class="card"><h3><span class="chip {lyr}">{lyr}</span> <small>{len(items)}</small></h3>'
                       '<div class="scroll"><table class="data list"><thead><tr><th>name</th><th class="kind">kind'
                       '</th><th>~rows</th><th>freshness</th><th class="doc">doc</th></tr></thead><tbody>')
            for it in items:
                search = f'{it["full"]} {it["kind"]} {lyr} {it["doc"]}'.lower()
                missing = '' if it['deployed'] else ' <span class="chip" title="not in the catalog yet">not deployed</span>'
                out.append(
                    f'<tr data-s="{e(search)}" data-d="{e(it["domain"])}" data-n="{e(it["name"])}">'
                    f'<td class="name"><a href="{e(it["url"])}">{e(it["full"])}</a>{missing}</td>'
                    f'<td class="kind"><span class="chip {it["kind"]}">{it["kind"]}</span></td>'
                    f'<td class="num">{_rows(it["rows"])}</td>'
                    f'<td class="fr">{"…" if it["fresh"] else ""}</td>'
                    f'<td class="doc">{e(it["doc"])}</td></tr>')
            out.append('</tbody></table></div></div>')
    out.append('</div>' + LIST_JS + '</body></html>')
    return ''.join(out)


LIST_JS = r'''<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function badge(f){if(!f)return'';const b=f.stale===true?'<span class="chip stale">stale</span>':f.stale===false?'<span class="chip ok">ok</span>':'';
  return `${b} <span title="${esc(f.column+': '+f.newest+(f.rule?' · '+f.rule:''))}">${esc(f.age||f.newest||'empty')}</span>`}
function filter(){const q=$('q').value.toLowerCase().trim().split(/\s+/).filter(Boolean),st=$('stale').checked;let n=0;
  document.querySelectorAll('tr[data-s]').forEach(tr=>{const ok=q.every(w=>tr.dataset.s.includes(w))&&(!st||tr.dataset.stale==='1');
    tr.style.display=ok?'':'none';n+=ok});
  document.querySelectorAll('.card').forEach(c=>{const rs=c.querySelectorAll('tr[data-s]');if(rs.length)c.style.display=[...rs].some(r=>r.style.display!=='none')?'':'none'});
  $('count').textContent=n+' shown'}
$('q').addEventListener('input',filter);$('stale').addEventListener('change',filter);filter();
document.querySelectorAll('.fstate').forEach(async el=>{const d=el.dataset.domain;
  try{const r=await (await fetch('api/catalog/freshness?domain='+encodeURIComponent(d))).json();
    if(r.error&&!r.tables){el.textContent='freshness: '+r.error;return}
    let stale=0;document.querySelectorAll(`tr[data-d="${d}"]`).forEach(tr=>{const f=(r.tables||{})[tr.dataset.n];
      if(f){tr.querySelector('.fr').innerHTML=badge(f);if(f.stale){tr.dataset.stale='1';stale++}}});
    el.textContent=r.error?'freshness error: '+r.error:`freshness as of ${new Date(r.at*1000).toLocaleTimeString()}`+(stale?` · ${stale} stale`:'');filter()}
  catch(e){el.textContent='freshness: '+e}});
</script>'''


def render_detail(t: dict[str, Any]):
    root = '../../'  # /catalog/<domain>/<name> -> the pond's root, kept relative like the other pages
    out = [HEAD.format(title=f'{t["full"]} · Catalog', css=CSS),
           f'<header><h1>{e(t["full"])}</h1><div class="tag"><span class="chip {t["layer"]}">{t["layer"]}</span> '
           f'<span class="chip {t["kind"]}">{t["kind"]}</span> domain <b>{e(t["domain"])}</b>'
           f'{" · " + _rows(t["rows"]) + " rows" if t["rows"] is not None else ""}</div>'
           f'<a class="back" href="{root}catalog">📚 Catalog</a> <a class="back" href="{e(t["dagster"])}" '
           f'target="_blank" rel="noopener">🧭 Dagster asset</a></header><div class="wrap">']
    out.append(f'<div class="card"><div class="doc">{e(t["doc_full"] or "(no doc)")}</div></div>')
    kv = [('full name', f'<code>{e(t["full"])}</code>'), ('key', f'<code>{e(t["key"])}</code>' if t['key'] else '—')]
    f = t['freshness']
    kv.append(('freshness', f'<span id="fresh" data-domain="{e(t["domain"])}" data-name="{e(t["name"])}">'
                            + (e(f'{f["column"]}: {f["newest"]} ({f["age"]})') if f else
                               ('loading…' if t['fresh'] else '— (no freshness column)')) + '</span>'
                            + (f' <span class="muted">{e(t["freshness_rule"])}</span>' if t['freshness_rule'] else '')))
    if t['kind'] == 'view':
        link = lambda n: f'<a href="{root}catalog/{e(t["domain"])}/{e(n)}">{e(n)}</a>'  # noqa: E731
        kv.append(('reads', ', '.join(map(link, t['upstream'])) or '—'))
        kv.append(('requires', ', '.join(map(link, t['requires'])) or '—'))
    if t['downstream']:
        kv.append(('read by', ', '.join(f'<a href="{root}catalog/{e(t["domain"])}/{e(n)}">{e(n)}</a>'
                                        for n in t['downstream'])))
    kv.append(('dagster', f'<a href="{e(t["dagster"])}" target="_blank" rel="noopener">{e(t["dagster"])}</a>'))
    out.append('<div class="card"><div class="kv">' + ''.join(f'<b>{k}</b><div>{v}</div>' for k, v in kv)
               + '</div></div>')
    out.append(f'<h2>Columns <small>{len(t["columns"])}</small></h2><div class="card"><div class="scroll">'
               '<table class="data"><thead><tr><th>name</th><th>type</th><th>comment</th></tr></thead><tbody>')
    keys = {k.strip() for k in t['key'].split(',')}
    for c in t['columns']:
        out.append(f'<tr><td class="name">{e(c["name"])}{" 🔑" if c["name"] in keys else ""}</td>'
                   f'<td><code>{e(c["type"])}</code></td><td class="doc">{e(c["doc"] or "")}</td></tr>')
    out.append('</tbody></table></div></div>')
    out.append('<h2>Example query <button id="copy">copy</button></h2>'
               f'<div class="card"><pre id="example">{e(t["example"])}</pre></div>')
    out.append(f'<h2>Sample rows <button id="sample">show {SAMPLE_ROWS} rows</button></h2>'
               '<div class="card"><div id="rows" class="muted">Read on demand: the freshest date only, '
               f'{SAMPLE_TIMEOUT} s at most.</div></div>')
    if t['sql']:
        out.append(f'<h2>View SQL</h2><div class="card"><pre>{e(t["sql"])}</pre></div>')
    api = f'{root}api/catalog/{t["domain"]}/{t["name"]}'
    out.append('</div><script>const API=' + json.dumps(api) + ',ROOT=' + json.dumps(root) + ';' + DETAIL_JS
               + '</script></body></html>')
    return ''.join(out)


DETAIL_JS = r'''
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
$('copy').onclick=async()=>{const t=$('example').textContent;try{await navigator.clipboard.writeText(t);$('copy').textContent='copied'}
  catch(e){const r=document.createRange();r.selectNode($('example'));getSelection().removeAllRanges();getSelection().addRange(r);
  document.execCommand('copy');$('copy').textContent='copied'}setTimeout(()=>$('copy').textContent='copy',1500)};
$('sample').onclick=async()=>{const el=$('rows');el.textContent='reading…';
  try{const r=await (await fetch(API+'/sample')).json();if(r.error){el.innerHTML='<span class="err">'+esc(r.error)+'</span>';return}
    el.innerHTML=`<div class="muted">${r.rows.length} rows · ${esc(r.filter)} · ${r.seconds} s</div><div class="scroll"><table class="data rows"><thead><tr>`
      +r.columns.map(c=>`<th>${esc(c)}</th>`).join('')+'</tr></thead><tbody>'
      +r.rows.map(row=>'<tr>'+row.map(v=>`<td>${v===null?'<span class="muted">NULL</span>':esc(v)}</td>`).join('')+'</tr>').join('')
      +'</tbody></table></div>'}
  catch(e){el.textContent='error: '+e}};
const fr=$('fresh');if(fr&&fr.textContent==='loading…'){fetch(ROOT+'api/catalog/freshness?domain='+encodeURIComponent(fr.dataset.domain))
  .then(r=>r.json()).then(r=>{const f=(r.tables||{})[fr.dataset.name];
    fr.innerHTML=f?(f.stale===true?'<span class="chip stale">stale</span> ':f.stale===false?'<span class="chip ok">ok</span> ':'')+esc(`${f.column}: ${f.newest||'empty'} (${f.age})`):esc(r.error||'—')})}
'''


def route(path: str):
    """('list',) for /catalog, ('detail', domain, name) for /catalog/<domain>/<name>, else None."""
    path = path.rstrip('/') if path != '/' else path
    if path == '/catalog':
        return ('list',)
    m = re.fullmatch(r'/catalog/([a-z_][a-z0-9_]*)/([a-z_][a-z0-9_.]*)', path)
    return ('detail', m.group(1), m.group(2)) if m else None


__all__ = ['Catalog', 'layer', 'route', 'example_query', 'fmt_newest', 'age_text', 'freshness_specs']
