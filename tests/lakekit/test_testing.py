"""lakekit.testing: test Domains, local lakes, and pinning every registered domain's shared-lake env."""
import duckdb
import pytest

from lakekit import RELEASES_TABLE
from lakekit.testing import local_lake, make_domain, pin_shared_env, shared_env_vars


def test_make_domain_defaults():
    d = make_domain('tiny')
    assert (d.name, d.alias, d.env_prefix) == ('tiny', 'tiny', 'TINY_')
    assert set(d.tables) == {'events', RELEASES_TABLE}
    v = make_domain('v', views={'n': {'doc': 'x', 'columns': {}, 'sql': 'SELECT 1 AS n'}}, releases=False)
    assert list(v.views()) == ['n'] and set(v.tables) == {'events'}


def test_registered_domains_are_pinned():
    """conftest pins every registered domain (not a hand-kept list)."""
    import os
    assert shared_env_vars() == ('DUCKLAKE_PG', 'DUCKLAKE_DATA_PATH', 'WEB_DUCKLAKE_PG', 'WEB_DUCKLAKE_DATA_PATH')
    assert all(os.environ.get(v) == '' for v in shared_env_vars())


def test_pin_shared_env_covers_a_new_domain():
    env = {'TINY_DUCKLAKE_PG': 'host=x', 'TINY_PGPASSWORD': 's', 'TINY_S3_ENDPOINT': 'e', 'DUCKLAKE_PG': 'host=y',
           'S3_ENDPOINT': 'keep', 'PATH': '/bin'}
    pinned = pin_shared_env([make_domain('markets', alias='lake', env_prefix=''), make_domain('tiny')], env)
    assert pinned == ('DUCKLAKE_PG', 'DUCKLAKE_DATA_PATH', 'TINY_DUCKLAKE_PG', 'TINY_DUCKLAKE_DATA_PATH')
    assert env == {'DUCKLAKE_PG': '', 'DUCKLAKE_DATA_PATH': '', 'TINY_DUCKLAKE_PG': '', 'TINY_DUCKLAKE_DATA_PATH': '',
                   'S3_ENDPOINT': 'keep', 'PATH': '/bin'}


def test_local_lake_round_trip(tmp_path, monkeypatch):
    d = make_domain('tiny')
    try:
        with local_lake(tmp_path / 'tiny', d) as lk:
            assert lk.load('events', [(1, '/a'), (2, '/b')]) == 2
            assert lk.db.execute('SELECT count(*) FROM tiny.events').fetchone() == (2,)
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    monkeypatch.setenv('TINY_DUCKLAKE_DATA_PATH', 's3://bucket/x')
    with pytest.raises(RuntimeError, match='shared lake'):
        with local_lake(tmp_path / 'tiny2', d):
            pass
