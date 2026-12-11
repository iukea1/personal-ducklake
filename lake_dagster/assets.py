"""The lake as Dagster assets: a catalog (lineage, docs, checks) over tables the classic commands write.

    asset_key(domain, name)          AssetKey [domain, layer, table]: ['markets', 'gold', 'option_greeks_daily'],
                                     ['markets', 'silver', 'prices'] (the view lake.silver.prices), ['web', 'bronze',
                                     'events']. `name` is a Domain.tables / views key ('silver.prices', 'gold.sessions')
    layer(domain, name)              bronze | silver | gold: the schema prefix when there is one; in main, a table a
                                     build step fills (Domain.derived_tables) or a view is gold, any other table bronze
    asset_specs(domain)              external AssetSpecs for every table and view (not lake_releases): group = layer,
                                     description from the table docs / view doc, deps from the tables a view's SQL names
    materializations(domain, names, **metadata)   AssetMaterialization events for written tables (lake_dagster.plan)
    Check(name, severity, sql, table) / checks_for(domain, checks)   contract checks mapped onto their tables
    check_job(domain, checks, job, ...)   (multi_asset_check, asset job): every check evaluated READ-ONLY through
                                     lakekit.reader.open([domain]); a check passes when its SQL returns no rows

Nothing here runs a command or writes: the assets are external (the classic commands materialize them, the ops report
it), so the asset graph exists before any run. Check severities: 'error' -> ERROR, 'warn' -> WARN.
"""
import re
import time
from dataclasses import dataclass

import dagster as dg

from lake_dagster.plan import job_tags

LAYERS = ('bronze', 'silver', 'gold')
SAMPLE_ROWS = 3


def _domain(domain):
    if isinstance(domain, str):
        from lakekit import registry
        return registry.get(domain)
    return domain


def _split(name):
    schema, _, bare = name.rpartition('.')
    return schema or 'main', bare


def _derived(d):
    return set(d.derived_tables())


def layer(domain, name, derived=None):
    d = _domain(domain)
    schema, _ = _split(name)
    if schema in LAYERS:
        return schema
    if name in d.tables and name not in (_derived(d) if derived is None else derived):
        return 'bronze'
    return 'gold'


def asset_key(domain, name, derived=None):
    d = _domain(domain)
    return dg.AssetKey([d.name, layer(d, name, derived), _split(name)[1]])


def asset_names(domain):
    """Every table and view name of the domain (Domain.tables + views keys), lake_releases left out."""
    d = _domain(domain)
    return [n for n in [*d.tables, *d.views()] if n != d.releases_table]


def _refs(d, sql, known):
    """Domain names a SQL text reads: <alias>.x, <alias>.main.x, <alias>.<schema>.x."""
    out = []
    for schema, bare in re.findall(rf'\b{d.alias}\.(?:(main|bronze|silver|gold)\.)?([a-z_][a-z0-9_]*)\b', sql or ''):
        name = bare if schema in ('', 'main') else f'{schema}.{bare}'
        if name in known and name not in out:
            out.append(name)
    return out


def _table_schema(d, name, column_docs):
    docs = column_docs.get(name, {}) if isinstance(column_docs, dict) else {}
    return dg.TableSchema(columns=[dg.TableColumn(c, t, description=docs.get(c)) for c, t in d.column_types(name)])


def asset_specs(domain):
    """External AssetSpecs for every table and view of the domain."""
    d = _domain(domain)
    views = d.views()
    table_docs, column_docs = d.docs()
    known = set(asset_names(d))
    derived = _derived(d)
    specs = []
    for name in asset_names(d):
        is_view = name in views and name not in d.tables
        key = asset_key(d, name, derived)
        meta = {'lake/relation': f'{d.alias}.{name}', 'lake/kind': 'view' if is_view else 'table'}
        if is_view:
            spec = views[name]
            deps = [asset_key(d, r, derived) for r in _refs(d, spec.get('sql'), known) if r != name]
            for r in spec.get('requires') or ():
                r = r.split('.', 1)[1] if r.startswith(d.alias + '.') else r
                if r in known and asset_key(d, r, derived) not in deps:
                    deps.append(asset_key(d, r, derived))
            desc = spec.get('doc')
        else:
            deps = []
            desc = table_docs.get(name)
            try:
                meta['dagster/column_schema'] = _table_schema(d, name, column_docs)
            except Exception:  # noqa: BLE001  (a DDL the parser can't split: no column schema, still an asset)
                pass
        specs.append(dg.AssetSpec(key, deps=deps, description=desc, group_name=key.path[1],
                                  metadata=meta, kinds={'ducklake', 'view' if is_view else 'table'}))
    return specs


def materializations(domain, names, **metadata):
    """AssetMaterialization events for the tables `names` of the domain (after the command that writes them ran)."""
    d = _domain(domain)
    unknown = [n for n in names if n not in d.tables]
    if unknown:
        raise ValueError(f'{d.name}: writes names tables the domain does not have: {", ".join(unknown)}')
    derived = _derived(d)
    meta = {k: v for k, v in metadata.items() if v is not None}
    return [dg.AssetMaterialization(asset_key(d, n, derived), metadata=meta) for n in names]


# -- checks ------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Check:
    """One read-only check: fails when `sql` returns rows. `table`: the Domain table/view name it is attached to."""
    name: str
    severity: str     # 'error' | 'warn'
    sql: str
    table: str
    check_name: str = ''

    @property
    def dagster_name(self):
        return self.check_name or _slug(self.name)


def _slug(text):
    return re.sub(r'[^a-z0-9]+', '_', text.lower()).strip('_')[:90].rstrip('_')


def table_of(domain, check_name):
    """The table a contract check belongs to: the text before ':' in its name ('prices: ...', 'silver.events_alpaca:
    ...'), when that is a table or view of the domain; else None."""
    d = _domain(domain)
    head = check_name.split(':', 1)[0].strip()
    head = head.split('.', 1)[1] if head.startswith(d.alias + '.') else head
    return head if head in set(asset_names(d)) else None


def checks_for(domain, checks, check_name=None):
    """[Check] for (name, severity, sql) tuples whose table is mappable (table_of), others dropped. check_name(name)
    gives the Dagster check name (default a slug of the check's text). Names stay unique per table."""
    d = _domain(domain)
    out, seen = [], set()
    for name, severity, sql in checks:
        table = table_of(d, name)
        if not table:
            continue
        cn = check_name(name) if check_name else _slug(name.split(':', 1)[1] if ':' in name else name)
        base, i = cn, 2
        while (table, cn) in seen:
            cn, i = f'{base}_{i}', i + 1
        seen.add((table, cn))
        out.append(Check(name, severity, sql, table, cn))
    return out


SEVERITY = {'error': dg.AssetCheckSeverity.ERROR, 'warn': dg.AssetCheckSeverity.WARN}


def evaluate(db, d, check, derived=None, missing=()):
    """Run one check on an open read-only connection: AssetCheckResult (passed = no rows). A missing table, view or
    column (`missing` exception types) is a pass marked skipped, as check_data.py skips it; any other error fails."""
    key = asset_key(d, check.table, derived)
    sev = SEVERITY.get(check.severity, dg.AssetCheckSeverity.WARN)
    t = time.time()
    meta = {'check': check.name}
    try:
        n = db.execute(f'SELECT count(*) FROM ({check.sql})').fetchall()[0][0]
        rows = db.execute(f'SELECT * FROM ({check.sql}) LIMIT {SAMPLE_ROWS}').fetchall() if n else []
    except missing as e:
        meta.update(skipped=str(e).splitlines()[0][:200], seconds=round(time.time() - t, 2))
        return dg.AssetCheckResult(asset_key=key, check_name=check.dagster_name, passed=True, severity=sev,
                                   metadata=meta, description='skipped: table, view or column not created yet')
    except Exception as e:  # noqa: BLE001
        from lakekit.reader import scrub
        meta.update(error=f'{type(e).__name__}: {scrub(e, [d])}'[:500], seconds=round(time.time() - t, 2))
        return dg.AssetCheckResult(asset_key=key, check_name=check.dagster_name, passed=False, severity=sev,
                                   metadata=meta, description='check query failed')
    meta.update(rows=n, seconds=round(time.time() - t, 2))
    if rows:
        meta['sample'] = dg.MetadataValue.md('\n'.join('- ' + ', '.join(str(v)[:60] for v in r) for r in rows))
    return dg.AssetCheckResult(asset_key=key, check_name=check.dagster_name, passed=n == 0, severity=sev,
                               metadata=meta)


def run_checks(db, d, checks, log=None):
    """AssetCheckResults for every check, in order, on one connection."""
    import duckdb
    missing = (duckdb.CatalogException, duckdb.BinderException)
    derived = _derived(d)
    for c in checks:
        r = evaluate(db, d, c, derived, missing)
        if log:
            log(f"{'ok' if r.passed else c.severity.upper():>5}  {c.name} ({r.metadata.get('seconds').value}s)")
        yield r


def check_job(domain, checks, job, *, op_name=None, description='', max_runtime=None, open_db=None,
              memory_limit='4GB', load_env=None):
    """(AssetChecksDefinition, job) evaluating `checks` (lazy: a zero-argument callable returning [Check], so the
    check SQL is read when the location loads; called once). The op opens lakekit.reader.open([domain],
    require_shared=...) READ-ONLY (open_db(domain) instead in tests), runs every check, closes. load_env: called
    first (the run container's /app/.env)."""
    d = _domain(domain)
    items = list(checks())
    specs = [dg.AssetCheckSpec(c.dagster_name, asset=asset_key(d, c.table), description=c.name,
                               metadata={'severity': c.severity}) for c in items]

    @dg.multi_asset_check(name=op_name or f'{job}_op', specs=specs, description=description)
    def _checks(context):
        if load_env:
            load_env()
        if open_db:
            db = open_db(d)
        else:
            from lakekit import reader
            db = reader.open([d], require_shared=True, memory_limit=memory_limit)
        try:
            yield from run_checks(db, d, items, log=context.log.info)
        finally:
            db.close()

    j = dg.define_asset_job(job, selection=dg.AssetSelection.checks(_checks), description=description,
                            tags=job_tags(job, max_runtime))
    return _checks, j
