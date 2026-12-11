"""Catalog Explorer (duckpond_catalog.py) against a local SQLite-catalog domain."""
import importlib.util
from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from lakekit.testing import local_lake, make_domain
from stock_lake.dashboard import duckpond_catalog as cat

SECRET = 'hunter2-catalog-secret-value'
TABLES = {
    'bronze.hits': ('hit_id', 'hit_id VARCHAR, symbol VARCHAR, hit_date DATE, note VARCHAR, loaded_at TIMESTAMPTZ'),
    'gold.daily': ('hit_date', 'hit_date DATE, hits BIGINT, max_loaded_at TIMESTAMPTZ'),
    'plain': ('n', 'n INTEGER, path VARCHAR'),
}
VIEWS = {
    'silver.hits': {'doc': 'Hits, cleaned. Second sentence.', 'columns': {'hit_id': 'Hit id.'},
                    'sql': 'SELECT * FROM tiny.bronze.hits WHERE note IS NOT NULL'},
    'recent': {'doc': 'Recent hits per day.', 'columns': {}, 'requires': ['gold.daily'],
               'sql': 'SELECT d.hit_date, d.hits FROM tiny.gold.daily d JOIN tiny.silver.hits h USING (hit_date)'},
}
DOCS = ({'bronze.hits': 'Raw hits as received. Loaded by the test.', 'gold.daily': 'Hits per day.',
         'plain': 'A plain main table.', 'lake_releases': 'Releases.'},
        {'bronze.hits': {'symbol': 'Ticker.', 'hit_date': 'Day of the hit.'}})


def domain():
    return make_domain('tiny', tables=TABLES, views=VIEWS, docs=DOCS, schemas=('main', 'bronze', 'silver', 'gold'),
                       derived_tables=lambda: ('gold.daily',), depth={'bronze.hits': 'hit_date'})


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setenv('TINY_PGPASSWORD', SECRET)  # a credential in env: must never reach any output
    d = domain()
    root = tmp_path / 'tiny'
    now = datetime.now(timezone.utc)
    rows = [(f'h{i}', 'AAPL' if i % 2 else 'MSFT', date(2026, 11, 1) + timedelta(days=i % 5),
             'x' * 200 if i == 0 else f'n{i}', now) for i in range(60)]
    try:
        with local_lake(root, d) as lk:
            lk.load('bronze.hits', rows)
            lk.load('gold.daily', [(date(2026, 11, 1) + timedelta(days=i), 12, now) for i in range(5)])
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    c = cat.Catalog(domains=[d], roots={d.name: root})
    yield c
    c.close()


def test_layer_rule():
    d = domain()
    assert [cat.layer(d, n) for n in ('bronze.hits', 'silver.hits', 'gold.daily', 'plain', 'recent')] == \
        ['bronze', 'silver', 'gold', 'bronze', 'gold']
    assert 'lake_releases' not in cat.names(d)


def test_layer_agrees_with_dagster_assets(monkeypatch):
    """lake_dagster.assets.layer is the rule; duckpond's venv has no dagster, so a stub stands in for the import."""
    import sys
    from unittest import mock
    if importlib.util.find_spec('dagster') is None:
        monkeypatch.setitem(sys.modules, 'dagster', mock.MagicMock())
        for m in ('lake_dagster.assets', 'lake_dagster.plan', 'lake_dagster'):
            monkeypatch.setitem(sys.modules, m, None)  # registered for restore (or removal) after the test
            del sys.modules[m]
    from lake_dagster import assets
    from stock_lake.domain import DOMAINS
    for d in [domain(), *DOMAINS.values()]:
        for n in cat.names(d):
            assert cat.layer(d, n) == assets.layer(d, n), (d.name, n)


def test_listing_groups_by_layer(catalog):
    [dom] = catalog.listing()
    got = {lyr: [e['full'] for e in items] for lyr, items in dom['layers'].items()}
    assert got == {'bronze': ['tiny.bronze.hits', 'tiny.plain'], 'silver': ['tiny.silver.hits'],
                   'gold': ['tiny.gold.daily', 'tiny.recent']}
    hits = dom['layers']['bronze'][0]
    assert hits['kind'] == 'table' and hits['rows'] == 60 and hits['doc'] == 'Raw hits as received.'
    assert hits['fresh'] and hits['url'] == 'catalog/tiny/bronze.hits'
    assert dom['layers']['silver'][0]['kind'] == 'view' and dom['layers']['silver'][0]['doc'] == 'Hits, cleaned.'
    page = catalog.list_page()
    assert 'tiny.recent' in page and 'id="q"' in page and SECRET not in page


def test_detail_table_and_view(catalog):
    t = catalog.detail('tiny', 'bronze.hits')
    assert t['key'] == 'hit_id' and [c['name'] for c in t['columns']][:3] == ['hit_id', 'symbol', 'hit_date']
    assert {c['name']: c['doc'] for c in t['columns']}['symbol'] == 'Ticker.'
    assert t['downstream'] == ['silver.hits'] and t['sql'] is None
    assert t['dagster'].endswith('/assets/tiny/bronze/hits')
    v = catalog.detail('tiny', 'recent')
    assert v['kind'] == 'view' and 'JOIN tiny.silver.hits' in v['sql']
    assert v['upstream'] == ['gold.daily', 'silver.hits'] and v['requires'] == ['gold.daily']
    s = catalog.detail('tiny', 'silver.hits')
    assert s['key'] == 'hit_id' and s['downstream'] == ['recent']
    page = catalog.detail_page('tiny', 'recent')
    for text in ('tiny.recent', 'Recent hits per day.', 'View SQL', 'id="copy"', '/sample', 'gold.daily'):
        assert text in page
    assert SECRET not in page
    with pytest.raises(KeyError):
        catalog.detail('tiny', 'nope')
    with pytest.raises(KeyError):
        catalog.detail('other', 'plain')


def test_dagster_url_env(catalog, monkeypatch):
    monkeypatch.setenv('DAGSTER_UI_URL', 'http://dag.example:3000/')
    assert catalog.detail('tiny', 'gold.daily')['dagster'] == 'http://dag.example:3000/assets/tiny/gold/daily'


def test_example_query(catalog):
    q = catalog.detail('tiny', 'bronze.hits')['example']
    assert q.startswith('SELECT *\nFROM tiny.bronze.hits\nWHERE symbol = ')
    assert 'hit_date >= current_date - INTERVAL 7 DAY' in q and 'ORDER BY hit_date DESC' in q and q.endswith('LIMIT 100')
    q2 = catalog.detail('tiny', 'plain')['example']
    assert q2 == 'SELECT *\nFROM tiny.plain\nORDER BY n\nLIMIT 100'
    catalog.run(lambda cur: cur.execute('EXPLAIN ' + q).fetchall())  # valid SQL


def test_sample_limits_filter_and_truncation(catalog):
    s = catalog.sample('tiny', 'bronze.hits')
    assert len(s['rows']) <= cat.SAMPLE_ROWS and s['columns'][0] == 'hit_id'
    assert s['filter'] == 'hit_date = 2026-11-05'
    date_i = s['columns'].index('hit_date')
    assert {r[date_i] for r in s['rows']} == {'2026-11-05'}
    view = catalog.sample('tiny', 'silver.hits')  # a view: freshest date from its base table's file stats
    assert view['filter'] == 'hit_date = 2026-11-05'
    plain = catalog.sample('tiny', 'plain')
    assert plain['rows'] == [] and plain['filter'] == 'no date filter'
    all_rows = catalog.run(lambda cur: cur.execute(
        "SELECT * FROM tiny.bronze.hits WHERE hit_id = 'h0'").fetchall())
    assert len(all_rows[0][3]) == 200
    assert cat.trunc('y' * 500) == 'y' * (cat.CELL_CHARS - 1) + '…'
    with pytest.raises(KeyError):
        catalog.sample('tiny', 'tiny.bronze.hits; DROP')


def test_api_routes(catalog):
    assert catalog.api('/api/catalog/tiny/plain', {})['full'] == 'tiny.plain'
    assert catalog.api('/api/catalog/tiny/plain/sample', {})['columns'] == ['n', 'path']
    with pytest.raises(KeyError):
        catalog.api('/api/catalog/tiny/plain/x/y', {})
    assert cat.route('/catalog') == ('list',)
    assert cat.route('/catalog/web/bronze.events') == ('detail', 'web', 'bronze.events')
    assert cat.route('/catalog/web/../../etc') is None


def test_freshness_values_and_formatting(catalog):
    f = catalog.freshness('tiny')
    assert f['error'] is None
    assert set(f['tables']) == {'bronze.hits', 'gold.daily'}
    hits = f['tables']['bronze.hits']
    assert hits['column'] == 'loaded_at' and hits['newest'].endswith(' UTC') and hits['stale'] is None
    assert hits['age'] in ('0m', '1m')
    assert f['tables']['gold.daily']['column'] == 'max_loaded_at'
    assert catalog.freshness('tiny')['at'] == f['at']  # cached
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert cat.fmt_newest(date(2026, 12, 2)) == '2026-12-02'
    assert cat.fmt_newest(datetime(2026, 12, 2, 14, 5, 33, tzinfo=timezone.utc)) == '2026-12-02 14:05 UTC'
    assert cat.fmt_newest('2026-12-02 09:05:00-05:00') == '2026-12-02 14:05 UTC'
    assert cat.fmt_newest(None) == ''
    assert cat.age_text(date(2026, 12, 3), now) == 'today'
    assert cat.age_text(date(2026, 11, 30), now) == '3d'
    assert cat.age_text(datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc), now) == '3h'
    assert cat.age_text('2026-12-03 11:50:00+00:00', now) == '10m'
    assert cat.age_text(None, now) == ''


def test_markets_freshness_specs_and_stale_rule():
    from stock_lake.core import contracts
    from stock_lake.domain import MARKETS
    specs = cat.freshness_specs(MARKETS)
    assert set(specs) == {t for t in contracts.FRESHNESS if t in MARKETS.tables}
    assert specs['prices'][1] == '(SELECT max(trade_date) FROM lake.prices)'
    assert 'ducklake_file_column_stats' in specs['option_bars'][1]
    assert specs['option_contract_observations'][1] == contracts.FRESHNESS_NEWEST['option_contract_observations']
    sql = cat.stale_sql(MARKETS, 'prices', specs['prices'][2], '2026-12-01')
    assert "DATE '2026-12-01' AS newest" in sql and 'behind > 1' in sql
    sql = cat.stale_sql(MARKETS, 'news', specs['news'][2], None)
    assert 'NULL::TIMESTAMPTZ AS newest' in sql
    assert cat.rule_text(specs['securities'][2]) == 'stale when max(retrieved_at) is over 9 days old'


def test_no_secret_in_errors_or_connection(catalog):
    db = catalog._connection()
    paths = ' '.join(str(p) for (p,) in db.execute('SELECT path FROM duckdb_databases()').fetchall())
    assert SECRET not in paths and 'password' not in paths.lower()
    assert catalog.scrub(RuntimeError(f"connect failed: password={SECRET} host=x")) == \
        'connect failed: password=*** host=x'
    settings = dict(db.execute("SELECT name, value FROM duckdb_settings() WHERE name IN "
                               "('enable_external_access', 'lock_configuration')").fetchall())
    assert settings == {'enable_external_access': 'false', 'lock_configuration': 'true'}
