"""Test helpers for any domain: tiny Domains, local lakes, and pinning every domain's shared-lake settings empty.

    make_domain(name, tables=..., **kw)   a Domain with sensible test defaults (alias = name, env prefix NAME_,
                                          a lake_releases table, a one-table schema when tables is omitted)
    local_lake(root, domain)              context manager: a writable local (SQLite + folder) Lake, closed after;
                                          refuses a domain whose env points at a shared catalog or s3://
    shared_env_vars(domains)              env var names that would attach a domain's shared catalog
    pin_shared_env(domains, environ)      empty those vars (and drop every other var of a prefixed domain), so a
                                          later load_dotenv() can't refill them; returns the pinned names

Domains default to every registered one (lakekit.registry.domains()), so a new domain's env prefix is pinned in tests
the moment it is registered. Nothing here imports pytest.
"""
import os
from contextlib import contextmanager

from lakekit.domain import Domain
from lakekit.schema import RELEASES, RELEASES_TABLE

CATALOG_VARS = ('DUCKLAKE_PG', 'DUCKLAKE_DATA_PATH')


def make_domain(name='tiny', *, tables=None, alias=None, env_prefix=None, views=None, docs=None, releases=True, **kw):
    """A test Domain. tables: {name: (keys, DDL)}; default {'events': ('n', 'n INTEGER, path VARCHAR')}.
    views: {view: spec} (wrapped in a loader); docs: (table_docs, column_docs). Other kwargs go to Domain."""
    tables = dict(tables if tables is not None else {'events': ('n', 'n INTEGER, path VARCHAR')})
    if releases:
        tables.setdefault(RELEASES_TABLE, RELEASES)
    if views is not None:
        kw['views'] = lambda: views
    if docs is not None:
        kw['docs'] = lambda: docs
    return Domain(name=name, alias=alias or name, env_prefix=name.upper() + '_' if env_prefix is None else env_prefix,
                  tables=tables, **kw)


def _registered():
    from lakekit import registry
    return list(registry.domains().values())


def shared_env_vars(domains=None):
    """('DUCKLAKE_PG', 'DUCKLAKE_DATA_PATH', 'WEB_DUCKLAKE_PG', ...): each domain's catalog vars, in domain order."""
    out = []
    for d in _registered() if domains is None else domains:
        out += [d.env_prefix + v for v in CATALOG_VARS if d.env_prefix + v not in out]
    return tuple(out)


def pin_shared_env(domains=None, environ=None):
    """Delete every {prefix}* var of each prefixed domain (catalog, password, S3 overrides), then set each domain's
    catalog vars to '' (pinned: load_dotenv(override=False) leaves a set var alone). Returns the pinned names."""
    environ = os.environ if environ is None else environ
    domains = _registered() if domains is None else list(domains)
    prefixes = tuple(d.env_prefix for d in domains if d.env_prefix)
    for var in [v for v in environ if prefixes and v.startswith(prefixes)]:
        del environ[var]
    pinned = shared_env_vars(domains)
    for var in pinned:
        environ[var] = ''
    return pinned


@contextmanager
def local_lake(root, domain=None, read_only=False):
    """A local Lake of `domain` (default markets' generic Lake: lakekit.Lake) under root, closed on exit."""
    from lakekit.lake import Lake
    if domain is None:
        from lakekit import registry
        domain = registry.get('markets')
    if domain.pg_dsn() or domain.data_path().startswith('s3://'):
        raise RuntimeError(f'local_lake: {domain.env_prefix}DUCKLAKE_PG / _DATA_PATH point at a shared lake; '
                           'pin_shared_env() first')
    lk = Lake(root, read_only=read_only, domain=domain)
    try:
        yield lk
    finally:
        lk.close()
