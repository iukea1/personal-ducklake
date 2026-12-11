"""Two domains (catalogs) in one process: the markets lake (alias lake) and a tiny 'web' Domain (alias web).
Each has its own tables, views and release gate; lakekit.attach() puts both in one connection for joins."""
import duckdb
import pytest

import lakekit
from lakekit import RELEASES, RELEASES_TABLE, Domain

NOW = '2026-11-07T00:00:00+00:00'

WEB_TABLES = {
    'events': ('event_id', 'event_id VARCHAR, app VARCHAR, path VARCHAR, symbol VARCHAR, ts TIMESTAMPTZ'),
    RELEASES_TABLE: RELEASES,
}
WEB_VIEWS = {
    'page_views': {'doc': 'Events per app and path.', 'columns': {'app': 'App.', 'path': 'Path.', 'n': 'Events.'},
                   'sql': 'SELECT app, path, count(*) AS n FROM web.events GROUP BY ALL'},
}
WEB_DOCS = ({'events': 'Web events as received.', RELEASES_TABLE: 'Release log.'}, {'events': {'path': 'URL path.'}})


def web_domain():
    return Domain(name='web', alias='web', env_prefix='WEB_', tables=WEB_TABLES, views=lambda: WEB_VIEWS,
                  docs=lambda: WEB_DOCS, sorted_by={'events': ('ts',)})


@pytest.fixture
def lakes(tmp_path):
    import lake
    try:
        markets = lake.Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    web = lakekit.Lake(tmp_path / 'web', domain=web_domain())
    yield markets, web
    markets.close()
    web.close()


def test_two_domains_in_one_process(lakes):
    markets, web = lakes
    assert (markets.alias, web.alias) == ('lake', 'web')
    assert web.load('events', [('e1', 'optlab', '/run', 'KO', NOW), ('e2', 'optlab', '/run', 'SPY', NOW)]) == 2
    assert web.db.execute('SELECT * FROM web.page_views').fetchall() == [('optlab', '/run', 2)]
    # each catalog holds only its own domain's tables
    web_tables = {t for (t,) in web.db.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name = 'web'").fetchall()}
    assert web_tables == {'events', 'lake_releases'}
    assert markets.db.execute("SELECT count(*) FROM duckdb_tables() WHERE database_name = 'lake' "
                              "AND table_name = 'events'").fetchone() == (0,)
    assert web.db.execute("SELECT comment FROM duckdb_tables() WHERE database_name = 'web' AND table_name = 'events'"
                          ).fetchone() == ('Web events as received.',)
    assert web.apply_layout() == []  # created with its sort keys; no catalog options declared


def test_attach_joins_across_aliases(lakes, tmp_path):
    markets, web = lakes
    markets.load('prices', [('KO', '2026-11-06', 60.0, 61.0, 59.5, 60.5, 1000, 'raw', 'sip', NOW)])
    web.load('events', [('e1', 'optlab', '/run', 'KO', NOW), ('e2', 'optlab', '/run', 'ZZZ', NOW)])
    markets.close()
    web.close()
    from stock_lake.domain import MARKETS
    db = lakekit.attach([MARKETS, web_domain()], roots={'markets': tmp_path / 'lake', 'web': tmp_path / 'web'})
    try:
        assert db.execute('''SELECT e.event_id, p.close FROM web.events e JOIN lake.prices p USING (symbol)''').fetchall() \
            == [('e1', 60.5)]
        with pytest.raises(duckdb.Error):  # read-only
            db.execute("INSERT INTO web.events VALUES ('e3', 'x', '/', 'KO', now())")
    finally:
        db.close()


def test_release_gates_are_independent(lakes):
    markets, web = lakes
    markets.local = web.local = False  # act as shared (Postgres) catalogs
    probe = {'doc': 'probe', 'columns': {}, 'sql': 'SELECT 1 AS n'}
    WEB_VIEWS['gate_probe'] = probe
    try:
        assert not web.release_gate() and not markets.release_gate()
        r = web.deploy(git_sha='w1')
        assert r['recorded'] and 'gate_probe' in r['views']
        assert web.release_gate() and not markets.release_gate()
        assert web.deployed_release() == web.domain.release_hash() != markets.domain.release_hash()
        assert markets.deployed_release() is None
        assert markets.db.execute('SELECT count(*) FROM lake.lake_releases').fetchone() == (0,)
        probe['sql'] = 'SELECT 2 AS n'  # a web edit closes only the web gate
        assert not web.release_gate() and web.sync_views() == []
        assert markets.deploy(git_sha='m1')['recorded'] and markets.release_gate() and not web.release_gate()
        assert web.db.execute('SELECT n FROM web.gate_probe').fetchall() == [(1,)]
    finally:
        del WEB_VIEWS['gate_probe']
        probe['sql'] = 'SELECT 1 AS n'


def test_domain_env_is_prefixed(monkeypatch):
    from stock_lake.domain import MARKETS
    web = web_domain()
    monkeypatch.setenv('WEB_DUCKLAKE_PG', 'host=h dbname=web user=u')
    monkeypatch.setenv('WEB_PGPASSWORD', "p'w")
    monkeypatch.setenv('S3_ENDPOINT', 'h:8333')
    monkeypatch.setenv('S3_ACCESS_KEY_ID', 'k')
    monkeypatch.setenv('S3_SECRET_ACCESS_KEY', 's')
    monkeypatch.setenv('WEB_S3_ACCESS_KEY_ID', 'wk')
    assert web.pg_dsn() == "host=h dbname=web user=u password='p\\'w'"
    assert MARKETS.pg_dsn() == '' and web.data_path() == ''  # never falls back to another domain's catalog
    assert web.s3()['key_id'] == 'wk' and web.s3()['endpoint'] == 'h:8333'  # S3: same store unless overridden
    assert MARKETS.s3()['key_id'] == 'k'
    with pytest.raises(ValueError):
        Domain(name='x', alias='Bad-Alias', tables={})


def test_tests_cannot_write_a_shared_domain(tmp_path, monkeypatch):
    monkeypatch.setenv('WEB_DUCKLAKE_DATA_PATH', 's3://web/data')
    with pytest.raises(RuntimeError, match='read-only'):
        lakekit.Lake(tmp_path / 'web', domain=web_domain())
