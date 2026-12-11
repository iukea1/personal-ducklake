"""Tests run local and offline by default; `pytest --prod` adds read-only checks against the shared lake.

Default: the shared-lake env is emptied at import (before any fixture of any scope runs) and pinned empty, so a
later load_dotenv() (collectors.py calls it at import) can't refill it. Lake() refuses a Postgres catalog or
s3:// data path, and sockets may only reach localhost (no APIs, no S3, no Postgres). A module-scoped fixture
once wrote to the production lake (2026-11-08); these guards make that impossible.

`--prod`: tests marked `prod` get the `prod_lake` fixture: the shared lake attached READ_ONLY with the real
.env, and the network opened only to its catalog and S3 hosts. A writable Lake against the shared lake is still
refused, so prod tests can query but never change anything. Without --prod they are skipped.
"""
import os
import socket
from pathlib import Path
from urllib.parse import urlparse

import pytest

from lakekit.testing import pin_shared_env

# Every registered domain's catalog settings (lakekit.registry: markets with no prefix, web with WEB_, and any domain
# registered later): each prefixed domain's vars all go, and every {prefix}DUCKLAKE_PG / _DATA_PATH is pinned empty.
_PINNED = pin_shared_env()

_connect = socket.socket.connect
_ALLOWED = {'127.0.0.1', '::1', 'localhost'}  # plus the shared lake's hosts while a prod test runs


def _local_only(sock, address):
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(host, str) and host not in _ALLOWED and not host.startswith('/'):
        raise RuntimeError(f'tests must not use the network (tried {host})')
    return _connect(sock, address)


socket.socket.connect = _local_only


def pytest_addoption(parser):
    parser.addoption('--prod', action='store_true', help='also run read-only tests against the shared prod lake')


def pytest_configure(config):
    config.addinivalue_line('markers', 'prod: read-only test against the shared lake (needs --prod)')


def pytest_collection_modifyitems(config, items):
    if not config.getoption('--prod'):
        skip = pytest.mark.skip(reason='needs --prod (read-only queries against the shared lake)')
        for item in items:
            if 'prod' in item.keywords:
                item.add_marker(skip)


@pytest.fixture(autouse=True)
def _local_lake_only(request, monkeypatch):
    if 'prod' not in request.keywords:
        for var in _PINNED:
            monkeypatch.setenv(var, '')


@pytest.fixture(autouse=True, scope='session')
def _no_shared_lake():
    import lake
    import lakekit
    from stock_lake.domain import MARKETS
    patched = {cls: cls.__init__ for cls in (lake.Lake, lakekit.Lake)}  # markets Lake and the generic one (any domain)

    def guard(init):
        def guarded(self, root, read_only=False, domain=None, **kw):
            d = domain or MARKETS
            shared = d.pg_dsn() or d.data_path().startswith('s3://')
            if shared and not read_only:
                raise RuntimeError('tests may only attach the shared lake read-only (prod_lake fixture)')
            return init(self, root, read_only=read_only, domain=domain, **kw)
        return guarded
    for cls, init in patched.items():
        cls.__init__ = guard(init)
    yield
    for cls, init in patched.items():
        cls.__init__ = init


def _host(value):
    """Host from a libpq string ('host=10.0.0.10 ...') or a URL."""
    for part in value.split():
        if part.startswith('host='):
            return part[5:]
    return urlparse(value if '://' in value else f'//{value}').hostname


@pytest.fixture(scope='session')
def prod_lake():
    """The shared lake, READ_ONLY, with the real .env. Only for tests marked `prod` (run with --prod)."""
    from dotenv import dotenv_values
    import lake
    env = {k: v for k, v in dotenv_values(Path(__file__).resolve().parent.parent / '.env').items() if v}
    if not env.get('DUCKLAKE_PG'):
        pytest.skip('no DUCKLAKE_PG in .env')
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    hosts = {h for h in (_host(env.get('DUCKLAKE_PG', '')), _host(env.get('S3_ENDPOINT', ''))) if h}
    _ALLOWED.update(hosts)
    try:
        lk = lake.Lake(Path(__file__).resolve().parent.parent / 'data' / 'lake', read_only=True)
    except Exception:
        _ALLOWED.difference_update(hosts)
        raise
    yield lk
    lk.close()
    _ALLOWED.difference_update(hosts)
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
