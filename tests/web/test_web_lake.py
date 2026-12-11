"""The web domain on a local SQLite-catalog lake: buffer -> bronze (idempotent), silver rules and dedupe, gold.
The Postgres buffer is a local DuckDB table with the same columns (load_buffer takes any relation)."""
from datetime import datetime, timedelta, timezone

import duckdb
import pytest

import lakekit
from web_lake import DOMAINS_EXTRA, WEB, gold
from web_lake.loader import load_buffer

T0 = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def lake(tmp_path):
    try:
        lk = lakekit.Lake(tmp_path / 'web', domain=WEB)
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


@pytest.fixture
def buf():
    db = duckdb.connect(':memory:')
    db.execute("""CREATE SEQUENCE ids; CREATE TABLE events_buffer (id BIGINT DEFAULT nextval('ids'),
        event_id VARCHAR UNIQUE, app VARCHAR, received_at TIMESTAMPTZ, occurred_at TIMESTAMPTZ, user_key VARCHAR,
        session_key VARCHAR, name VARCHAR, payload JSON)""")
    yield db
    db.close()


def put(buf, rows):
    buf.executemany('INSERT INTO events_buffer (event_id, app, received_at, occurred_at, user_key, session_key, name, '
                    'payload) VALUES (?, ?, ?, ?, ?, ?, ?, ?)', rows)


def ev(i, minutes, session='s1', user='u1', app='optlab', name='page_view', payload='{"p": 1}', occurred=None):
    t = T0 + timedelta(minutes=minutes)
    return (f'e{i}', app, t, occurred or t, user, session, name, payload)


def load(lake, buf, batch=2):
    return load_buffer(lake, buf, batch=batch, relation='events_buffer', log=lambda *a: None)


def q(lake, sql):
    return lake.db.execute(sql).fetchall()


def test_domain_registry():
    assert DOMAINS_EXTRA == {'web': WEB} and WEB.alias == 'web' and WEB.env_prefix == 'WEB_'
    assert set(WEB.docs()[0]) == set(WEB.tables)
    assert list(WEB.views()) == ['silver.events', 'silver.quarantine']


def test_load_twice_no_duplicates(lake, buf):
    put(buf, [ev(1, 0), ev(2, 1), ev(3, 2, session='s2', user='u2')])
    r = load(lake, buf)
    assert (r['rows'], r['batches']) == (3, 2)
    assert q(lake, 'SELECT count(*) FROM web.bronze.events') == [(3,)]
    assert buf.execute('SELECT count(*) FROM events_buffer').fetchall() == [(0,)]
    # a crash after the lake commit but before the delete: the same rows come back
    put(buf, [ev(1, 0), ev(2, 1)])
    assert load(lake, buf)['rows'] == 2
    assert load(lake, buf)['rows'] == 0  # empty buffer
    assert q(lake, 'SELECT count(*), count(DISTINCT event_id) FROM web.bronze.events') == [(3, 3)]


def test_loader_deletes_only_rows_it_read(lake, buf):
    """A row that arrives after max(id) was read stays for the next run."""
    put(buf, [ev(1, 0)])
    calls = []
    real_execute = buf.execute

    class Proxy:
        def execute(self, sql, params=None):
            out = real_execute(sql, params) if params is not None else real_execute(sql)
            if sql.startswith('SELECT max(id)') and not calls:
                calls.append(1)
                put(buf, [ev(2, 1)])  # arrives after the max was read
            return out
    load_buffer(lake, Proxy(), relation='events_buffer', log=lambda *a: None)
    assert buf.execute('SELECT event_id FROM events_buffer').fetchall() == [('e2',)]


def test_silver_rules_and_dedupe(lake, buf):
    put(buf, [ev(1, 0, app=' OptLab '), ev(2, 1, payload=None), ev(3, 2, name=''),
              ev(4, 3, occurred=T0 + timedelta(days=3))])
    load(lake, buf)
    lake.db.execute("INSERT INTO web.bronze.events VALUES ('e5', 'optlab', now(), now(), 'u', 's', 'x', 'not json', now())")
    # a duplicate event_id in bronze (bypassing the upsert): silver keeps the newest loaded_at
    lake.db.execute("INSERT INTO web.bronze.events SELECT event_id, app, received_at, occurred_at, "
                    "user_key, session_key, 'dup', payload, loaded_at + INTERVAL 1 MINUTE FROM web.bronze.events WHERE event_id = 'e1'")
    rows = q(lake, 'SELECT event_id, app, name, json_extract(payload, \'$.p\')::INT FROM web.silver.events ORDER BY 1')
    assert rows == [('e1', 'optlab', 'dup', 1), ('e2', 'optlab', 'page_view', None)]
    assert q(lake, 'SELECT count(*), count(DISTINCT event_id) FROM web.silver.events') == [(2, 2)]
    assert sorted(q(lake, 'SELECT row_key, rule FROM web.silver.quarantine')) == [
        ('e3', 'missing_name'), ('e4', 'occurred_in_future'), ('e5', 'invalid_payload')]
    assert q(lake, "SELECT typeof(payload) FROM web.silver.events LIMIT 1") == [('JSON',)]


def test_gold_full_then_incremental(lake, buf):
    logs = []
    assert gold.build_all(lake.db, log=logs.append)['gold.sessions']['mode'] == 'skipped'  # requires silver rows
    put(buf, [ev(1, 0), ev(2, 5, name='run_backtest'), ev(3, 10, session='s2', user='u2'),
              ev(4, 11, session=None, user=None, app='duckpond')])
    load(lake, buf)
    out = gold.build_all(lake.db, log=logs.append)
    assert out['gold.sessions']['mode'] == 'full' and out['gold.daily_active']['mode'] == 'full'
    assert q(lake, 'SELECT app, session_key, user_key, events, duration_seconds, entry_name, exit_name '
                   'FROM web.gold.sessions ORDER BY 2') == [
        ('optlab', 's1', 'u1', 2, 300.0, 'page_view', 'run_backtest'), ('optlab', 's2', 'u2', 1, 0.0, 'page_view', 'page_view')]
    assert q(lake, 'SELECT activity_date::VARCHAR, app, users, sessions, events FROM web.gold.daily_active ORDER BY 2') == [
        ('2026-12-01', 'duckpond', 0, 0, 1), ('2026-12-01', 'optlab', 2, 2, 3)]

    # nothing new: the overlap hour is recomputed, same rows
    first = q(lake, 'SELECT * EXCLUDE (derived_at) FROM web.gold.sessions ORDER BY 2')
    assert gold.build_all(lake.db, log=logs.append)['gold.sessions']['mode'] == 'incremental'
    assert q(lake, 'SELECT * EXCLUDE (derived_at) FROM web.gold.sessions ORDER BY 2') == first

    # a late event of s1 (received now), a login mid-session, a new session; a re-delivered e1 changes nothing
    put(buf, [ev(1, 0), ev(5, 120, user='u9'), ev(6, 121, session='s3', user='u3')])
    load(lake, buf)
    out = gold.build_all(lake.db, log=logs.append)
    assert out['gold.sessions']['mode'] == 'incremental'
    assert q(lake, 'SELECT session_key, user_key, events FROM web.gold.sessions ORDER BY 1') == [
        ('s1', 'u9', 3), ('s2', 'u2', 1), ('s3', 'u3', 1)]
    assert q(lake, "SELECT users, sessions, events FROM web.gold.daily_active WHERE app = 'optlab'") == [(4, 3, 5)]
    assert q(lake, 'SELECT count(*) FROM web.gold.daily_active') == [(2,)]

    # --full gives the same tables
    before = q(lake, 'SELECT * EXCLUDE (derived_at) FROM web.gold.sessions ORDER BY 2')
    gold.build_all(lake.db, full=True, log=logs.append)
    assert q(lake, 'SELECT * EXCLUDE (derived_at) FROM web.gold.sessions ORDER BY 2') == before


def test_gold_refuses_when_silver_empties(lake, buf):
    put(buf, [ev(1, 0), ev(2, 1)])
    load(lake, buf)
    gold.build_all(lake.db, log=lambda *a: None)
    lake.db.execute('DELETE FROM web.bronze.events')
    out = gold.build_all(lake.db, full=True, log=lambda *a: None)
    assert out['gold.sessions']['refused'] and q(lake, 'SELECT count(*) FROM web.gold.sessions') == [(1,)]


def test_ingest_dsn(monkeypatch):
    from web_lake import loader
    monkeypatch.setenv('WEB_INGEST_PG', 'host=h dbname=web_ingest user=w')
    monkeypatch.setenv('WEB_INGEST_PGPASSWORD', "p'w")
    assert loader.ingest_dsn() == "host=h dbname=web_ingest user=w password='p\\'w'"
    monkeypatch.delenv('WEB_INGEST_PG')
    for k, v in (('HOST', 'h'), ('PORT', '5432'), ('DATABASE', 'web_ingest'), ('USER', 'w')):
        monkeypatch.setenv(f'WEB_INGEST_PG{k}', v)
    assert loader.ingest_dsn().startswith('host=h port=5432 dbname=web_ingest user=w password=')
    monkeypatch.delenv('WEB_INGEST_PGHOST')
    with pytest.raises(RuntimeError):
        loader.ingest_dsn()


def test_orchestration_defs():
    dg = pytest.importorskip('dagster')
    from web_lake import orchestration as o
    dg.Definitions.validate_loadable(o.defs)
    assert {j.name for j in (o.load_web_events, o.maintain_web)} == {'load_web_events', 'maintain_web'}
    assert o.load_web_events.tags['lake/job'] == 'load_web_events'
    assert o.load_web_events__gold.pool == 'web_gold' and o.maintain_web_op.pool == 'maintenance'
    assert all(s.default_status == dg.DefaultScheduleStatus.STOPPED for s in o.SCHEDULES)
    assert [s.cron_schedule for s in o.SCHEDULES] == ['*/10 * * * *', '45 * * * *']


def test_gold_watermark_is_loaded_at(lake, buf):
    """An event that sat in the buffer for hours (received_at far behind the gold watermark) still reaches gold."""
    put(buf, [ev(1, 0), ev(2, 60, session='s2')])
    load(lake, buf)
    gold.build_all(lake.db, log=lambda *a: None)
    put(buf, [ev(3, -360, session='s0', user='u0')])  # received 6 h before the first batch's events
    load(lake, buf)
    out = gold.build_all(lake.db, log=lambda *a: None)
    assert out['gold.sessions']['mode'] == 'incremental'
    assert q(lake, "SELECT events FROM web.gold.sessions WHERE session_key = 's0'") == [(1,)]
    assert q(lake, "SELECT events FROM web.gold.daily_active WHERE app = 'optlab'") == [(3,)]
    assert q(lake, 'SELECT count(DISTINCT loaded_at) FROM web.bronze.events') == [(2,)]  # one value per batch
