"""Under the Pond inspector (duckpond_lake.py) against a local SQLite-catalog lake."""
import duckdb
import pytest

from duckpond_lake import Inspector
from lake import Lake

NOW = '2026-11-07T00:00:00+00:00'


def bars(sym, n=12):
    return [(sym, f'2026-01-{d:02d}', 1, 2, 1, 1.5, 100, 'raw', 'iex', NOW) for d in range(1, n + 1)]


@pytest.fixture
def pond(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    lk.apply_layout()
    lk.load('prices', bars('MMM'), append=True)  # 12 rows -> a Parquet file
    lk.load('prices', bars('AAA'), append=True)
    lk.load('profiles', [('KO', 'Consumer', 'Beverages', 'EQUITY', NOW)])  # 1 row -> inlined in the catalog
    ins = Inspector(tmp_path / 'lake')
    yield lk, ins
    lk.close()


def test_events_show_parquet_writes_and_inlined_inserts(pond):
    lk, ins = pond
    first = ins.run(ins.events, -1)
    assert first['history']
    kinds = [(c['kind'], c['table']) for e in first['events'] for c in e['changes']]
    assert ('inserted_into_table', 'prices') in kinds
    assert ('inlined_insert', 'profiles') in kinds
    writes = [e for e in first['events'] if 'added' in e and 'prices' in e['added']]
    assert len(writes) == 2 and writes[0]['added']['prices']['rows'] == 12

    lk.load('prices', bars('ZZZ'), append=True)
    nxt = ins.run(ins.events, first['head'])
    assert not nxt.get('history') and [e['id'] for e in nxt['events']] == [first['head'] + 1]
    assert nxt['events'][0]['added']['prices']['files'] == 1


def test_overview_counts_files_and_inlined_rows(pond):
    _, ins = pond
    ov = ins.run(ins.overview)
    by = {t['table']: t for t in ov['tables']}
    assert by['prices']['files'] == 2 and by['prices']['rows'] == 24 and len(by['prices']['tiles']) == 2
    assert by['prices']['sorted_by'] == ['symbol', 'trade_date']
    assert by['profiles']['files'] == 0 and by['profiles']['inlined'] == 1
    assert ov['options']['parquet_compression'] == 'zstd'
    assert 'ducklake_snapshot' in {c['name'] for c in ov['catalog']}


def test_lookup_skips_files_by_catalog_stats_and_opens_a_file(pond):
    _, ins = pond
    t = ins.run(ins.table, 'prices', 'AAA')
    assert t['lookup'] == 'symbol' and t['file_count'] == 2
    assert len(t['matched']) == 1  # the MMM file's [min, max] excludes AAA
    assert {r[0] for r in t['rows']} == {'AAA'} and len(t['rows']) == 12
    f = ins.run(ins.parquet, 'prices', t['matched'][0])
    assert f['catalog']['rows'] == 12 and f['groups']['rows'] and f['sample']['rows']
    assert {r[3] for r in f['chunks']['rows']} == {'ZSTD'}
    sym = f['sample']['cols'].index('symbol')
    assert {r[sym] for r in f['sample']['rows']} == {'AAA'}


def test_names_are_checked(pond):
    _, ins = pond
    file_id = ins.run(ins.table, 'prices')['files'][0]['id']
    with pytest.raises(KeyError):
        ins.run(ins.table, 'prices; DROP TABLE x')
    with pytest.raises(KeyError):
        ins.run(ins.parquet, 'profiles', file_id)  # a prices file is not reachable as another table's
    with pytest.raises(KeyError):
        ins.run(ins.catalog, 'sqlite_master')
    snap = ins.run(ins.catalog, 'ducklake_snapshot')
    assert snap['cols'][0] == 'snapshot_id' and snap['rows'][0][0] >= snap['rows'][-1][0]
