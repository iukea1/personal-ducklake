"""web_collector app tests with an in-memory store (no Postgres). Skipped where the collector group isn't installed."""
import json
import uuid
from datetime import datetime, timezone

import pytest

pytest.importorskip('starlette')
pytest.importorskip('httpx')
from starlette.testclient import TestClient  # noqa: E402

from web_collector.app import create_app  # noqa: E402
from web_collector.keys import KeyRing, digest, main as keys_main, new_key, parse_keys  # noqa: E402

KEY_A, KEY_B = 'key-for-app-a', 'key-for-app-b'
NOW = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)


class FakeStore:
    def __init__(self):
        self.rows, self.down = {}, False

    async def insert(self, app, received_at, events):
        if self.down:
            raise ConnectionError('down')
        n = 0
        for e in events:
            if e.event_id not in self.rows:
                self.rows[e.event_id] = (app, received_at, e)
                n += 1
        return n

    async def ping(self):
        if self.down:
            raise ConnectionError('down')

    async def close(self):
        pass


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    store, clock = FakeStore(), Clock()
    keys = KeyRing.from_spec(f'app_a:{digest(KEY_A)}, app_b:{digest(KEY_B)}')
    app = create_app(store, keys, rate=2, burst=3, max_body=4096, max_events=5, clock=clock, now=lambda: NOW)
    with TestClient(app) as c:
        yield c, store, clock


def post(c, body, key=KEY_A, **kw):
    headers = {'Authorization': f'Bearer {key}'} if key else {}
    if isinstance(body, (bytes, str)):
        return c.post('/v1/events', content=body, headers=headers, **kw)
    return c.post('/v1/events', json=body, headers=headers, **kw)


def test_health_and_ready(env):
    c, store, _ = env
    assert c.get('/healthz').json() == {'status': 'ok', 'keys': 2}
    assert c.get('/readyz').status_code == 200
    store.down = True
    assert c.get('/healthz').status_code == 200
    assert c.get('/readyz').status_code == 503


@pytest.mark.parametrize('key', [None, 'wrong', ''])
def test_auth_refused(env, key):
    c, store, _ = env
    r = post(c, {'name': 'x'}, key=key)
    assert r.status_code == 401 and r.headers['www-authenticate'] == 'Bearer'
    assert not store.rows


def test_basic_auth_scheme_refused(env):
    c, _, _ = env
    r = c.post('/v1/events', json={'name': 'x'}, headers={'Authorization': f'Basic {KEY_A}'})
    assert r.status_code == 401


def test_single_event_defaults_and_app_from_key(env):
    c, store, _ = env
    r = post(c, {'name': 'page_view', 'payload': {'path': '/'}}, key=KEY_B)
    assert r.status_code == 202
    body = r.json()
    assert body['accepted'] == 1 and body['duplicate'] == 0
    eid = body['event_ids'][0]
    uuid.UUID(eid)
    app, received, e = store.rows[eid]
    assert app == 'app_b' and received == NOW and e.occurred_at == NOW
    assert json.loads(e.payload) == {'path': '/'}


def test_batch_idempotent_retry(env):
    c, store, _ = env
    ids = [str(uuid.uuid4()) for _ in range(3)]
    batch = [{'event_id': i, 'name': 'click', 'occurred_at': '2026-12-01T10:00:00Z', 'user_key': 'u1',
              'session_key': 's1'} for i in ids]
    assert post(c, batch).json()['accepted'] == 3
    r = post(c, batch)
    assert r.status_code == 202 and r.json()['accepted'] == 0 and r.json()['duplicate'] == 3
    # upper-case form of the same UUID is the same event
    assert post(c, {'event_id': ids[0].upper(), 'name': 'click'}).json()['duplicate'] == 1
    assert len(store.rows) == 3
    e = store.rows[ids[0]][2]
    assert e.occurred_at == datetime(2026, 12, 1, 10, tzinfo=timezone.utc)


def test_duplicate_inside_one_batch(env):
    c, store, _ = env
    i = str(uuid.uuid4())
    r = post(c, [{'event_id': i, 'name': 'a'}, {'event_id': i, 'name': 'a'}])
    assert r.json()['accepted'] == 1 and r.json()['duplicate'] == 1


def test_naive_and_offset_times_to_utc(env):
    c, store, _ = env
    r = post(c, [{'name': 'a', 'occurred_at': '2026-12-01T10:00:00'},
                 {'name': 'b', 'occurred_at': '2026-12-01T05:00:00-05:00'}])
    times = {store.rows[i][2].occurred_at for i in r.json()['event_ids']}
    assert times == {datetime(2026, 12, 1, 10, tzinfo=timezone.utc)}


@pytest.mark.parametrize('event,fragment', [
    ({}, 'name is required'),
    ({'name': ''}, 'must not be empty'),
    ({'name': 'x' * 201}, 'longer than 200'),
    ({'name': 5}, 'must be a string'),
    ({'name': 'x', 'event_id': 'nope'}, 'not a UUID'),
    ({'name': 'x', 'occurred_at': 'yesterday'}, 'ISO 8601'),
    ({'name': 'x', 'session_key': 's' * 201}, 'longer than 200'),
    ({'name': 'x', 'payload': [1, 2]}, 'JSON object'),
    ({'name': 'x', 'app': 'spoof'}, 'unknown field'),
    ('just a string', 'JSON object'),
])
def test_validation(env, event, fragment):
    c, store, _ = env
    r = post(c, [{'name': 'ok'}, event])
    assert r.status_code == 400
    errs = r.json()['errors']
    assert errs[0]['index'] == 1 and fragment in errs[0]['error']
    assert not store.rows        # all or nothing


def test_payload_size_limit():
    store = FakeStore()
    app = create_app(store, KeyRing.from_spec(f'a:{digest(KEY_A)}'), max_body=1 << 20)
    with TestClient(app) as c:
        assert post(c, {'name': 'x', 'payload': {'k': 'v' * (32 * 1024 - 20)}}).status_code == 202
        r = post(c, {'name': 'x', 'payload': {'k': 'v' * (32 * 1024)}})
        assert r.status_code == 400 and 'larger than' in r.json()['errors'][0]['error']


def test_bad_json_and_empty(env):
    c, _, _ = env
    assert post(c, b'{not json').status_code == 400
    assert post(c, b'[]').status_code == 400
    assert post(c, b'42').status_code == 400


def test_limits_413(env):
    c, store, _ = env
    assert post(c, [{'name': 'x'}] * 6).status_code == 413               # max_events=5
    assert post(c, {'name': 'x' * 100, 'payload': {'k': 'v' * 5000}}).status_code == 413   # max_body=4096
    assert not store.rows


def test_rate_limit_per_key(env):
    c, _, clock = env
    assert [post(c, {'name': 'x'}).status_code for _ in range(3)] == [202] * 3      # burst 3
    r = post(c, {'name': 'x'})
    assert r.status_code == 429 and int(r.headers['retry-after']) >= 1
    assert post(c, {'name': 'x'}, key=KEY_B).status_code == 202                      # other key unaffected
    clock.t += 0.5                                                                    # rate 2/s -> one token
    assert post(c, {'name': 'x'}).status_code == 202
    assert post(c, {'name': 'x'}).status_code == 429


def test_store_down_is_503(env):
    c, store, _ = env
    store.down = True
    r = post(c, {'name': 'x'})
    assert r.status_code == 503 and r.headers['retry-after'] == '5'


def test_get_events_not_allowed(env):
    c, _, _ = env
    assert c.get('/v1/events').status_code == 405


def test_keys_parse_and_cli(capsys):
    key, entry = new_key('my-app')
    app, h = entry.split(':')
    assert app == 'my-app' and h == digest(key)
    assert KeyRing.from_spec(entry).app_for(key) == 'my-app'
    assert KeyRing.from_spec(entry).app_for(key + 'x') is None
    with pytest.raises(ValueError):
        parse_keys('app:nothex')
    with pytest.raises(ValueError):
        parse_keys('Bad App:' + '0' * 64)
    assert parse_keys(' , ') == {}
    assert keys_main(['new', 'shop']) == 0
    out = capsys.readouterr().out
    assert 'shop:' in out and 'wc_' in out
    assert keys_main(['new', 'BAD NAME']) == 2


def test_pg_settings():
    from web_collector.store import pg_settings
    kw = pg_settings({'WEB_INGEST_PG': 'host=db.example port=5432 dbname=web_ingest user=web_ingest',
                      'WEB_INGEST_PGPASSWORD': 'pw'})
    assert kw == {'host': 'db.example', 'port': 5432, 'database': 'web_ingest', 'user': 'web_ingest',
                  'password': 'pw'}
    kw = pg_settings({'WEB_INGEST_PGHOST': 'h', 'WEB_INGEST_PGPORT': '5433', 'WEB_INGEST_PGUSER': 'u',
                      'WEB_INGEST_PGDATABASE': 'd'})
    assert kw == {'host': 'h', 'port': 5433, 'user': 'u', 'database': 'd'}
    assert pg_settings({'WEB_INGEST_PG': 'postgresql://u@h/d'}) == {'dsn': 'postgresql://u@h/d'}
    with pytest.raises(ValueError):
        pg_settings({'WEB_INGEST_PG': 'host=h password=x'})
    with pytest.raises(ValueError):
        pg_settings({})
