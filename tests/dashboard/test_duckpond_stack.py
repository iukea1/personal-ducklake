"""The Stack (duckpond_stack.py): event parsing, byte meter, endpoints, bucket audit. No ssh, no network."""
import duckdb
import pytest

import duckpond_stack as st
from duckpond_lake import Inspector
from lake import Lake

NOW = '2026-11-07T00:00:00+00:00'


def entry(name, size, vol=7, is_dir=False):
    return {'name': name, 'isDirectory': is_dir, 'attributes': {'fileSize': str(size)},
            'chunks': [{'fid': {'volumeId': vol}}]}


def test_parse_meta_event_kinds_and_batches():
    create = {'directory': '/buckets/lake/lake/main/prices', 'tsNs': '1794092143806661694',
              'eventNotification': {'oldEntry': None, 'newEntry': entry('ducklake-a.parquet', 1325, 28)}}
    delete = {'directory': '/buckets/lake/lake/main/option_bars', 'tsNs': '1794092143906661694',
              'eventNotification': {'oldEntry': entry('ducklake-b-delete.parquet', 942, 19), 'newEntry': None}}
    rename = {'directory': '/buckets/lake/lake/main/x', 'eventNotification': {
        'oldEntry': entry('a', 1), 'newEntry': entry('b', 1), 'newParentPath': '/buckets/lake/lake/main/x'}}
    out = st.parse_meta_event({**create, 'events': [delete, rename]})
    assert [(e['kind'], e['table'], e['bytes'], e['volumes']) for e in out] == [
        ('create', 'prices', 1325, [28]), ('delete', 'option_bars', 942, [19]), ('rename', 'x', 1, [7])]
    assert out[0]['ts'] == 1794092143806 and out[1]['delete_file'] and not out[0]['delete_file']
    mkdir = st.parse_meta_event({'directory': '/buckets/lake', 'eventNotification': {'newEntry': entry('main', 0, is_dir=True)}})
    assert mkdir[0]['kind'] == 'mkdir' and mkdir[0]['table'] is None


def test_tail_dedupes_replayed_history():
    tail = st.S3Tail('/buckets/lake/lake/main')
    ev = {'ts': 1, 'kind': 'create', 'path': '/p', 'name': 'p', 'table': None, 'bytes': 1, 'volumes': [], 'delete_file': False}
    tail._add([ev, ev, {**ev, 'ts': 2}])  # a reconnect replays a few seconds of history
    got = tail.since(0)
    assert got['seq'] == 2 and [e['ts'] for e in got['events']] == [1, 2]
    assert tail.since(1)['events'][0]['seq'] == 2


def test_socket_meter_survives_reconnects():
    m = st.SocketMeter()
    sock = lambda port, sent, recv: {'pid': 9, 'lport': port, 'to': 's3', 'sent': sent, 'recv': recv, 'state': 'ESTAB'}
    assert m.update([sock(1, 100, 1000)])[(9, 's3')] == [100, 1000]
    assert m.update([sock(1, 150, 1500)])[(9, 's3')] == [150, 1500]
    assert m.update([sock(2, 10, 20)])[(9, 's3')] == [160, 1520]  # socket 1 closed; totals never go down


def test_endpoints_and_filer_root(monkeypatch):
    monkeypatch.setenv('S3_ENDPOINT', '10.1.2.3:8333')
    monkeypatch.setenv('DUCKLAKE_PG', 'host=10.1.2.4 port=5433 dbname=ducklake user=ducklake')
    monkeypatch.setenv('DUCKLAKE_DATA_PATH', 's3://lake/lake/')
    assert st.endpoints() == {'s3': ('10.1.2.3', 8333), 'pg': ('10.1.2.4', 5433)}
    assert st.filer_root() == '/buckets/lake/lake/main'
    monkeypatch.setenv('DUCKLAKE_DATA_PATH', 's3://bucket')
    assert st.filer_root() == '/buckets/bucket/main'


def test_audit_groups_bucket_objects_against_the_catalog(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    rows = lambda sym: [(sym, f'2026-01-{d:02d}', 1, 1, 1, 1, 1, 'raw', 'iex', NOW) for d in range(1, 13)]
    lk.load('prices', rows('AAA'), append=True)
    lk.load('prices', rows('BBB'), append=True)
    # 2 files -> 1; merge drops the inputs from the catalog and schedules them for deletion at once
    lk.db.execute("CALL ducklake_merge_adjacent_files('lake', 'prices')").fetchall()
    ins = Inspector(tmp_path / 'lake')
    M = '__ducklake_metadata_lake'
    live = [p for (p,) in ins.run(lambda c: c.execute(f'SELECT path FROM {M}.ducklake_data_file').fetchall())]
    scheduled = [p for (p,) in ins.run(lambda c: c.execute(
        f'SELECT path FROM {M}.ducklake_files_scheduled_for_deletion').fetchall())]

    class FakeBucket:
        def listing(self, table):
            assert table == 'prices'
            return {**{p.rsplit('/', 1)[-1]: 100 for p in live + scheduled}, 'ducklake-stray.parquet': 5}

    a = ins.run(st.audit, FakeBucket(), 'prices')
    assert a['groups']['live data']['files'] == len(live) == 1
    assert a['groups']['awaiting cleanup']['files'] == len(scheduled) == 2
    assert a['groups']['orphan (not in catalog)']['examples'] == [['ducklake-stray.parquet', 5]]
    assert a['missing_count'] == 0
    lk.close()
