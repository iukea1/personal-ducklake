import json
import time

import pytest

import apilog
import collectors as c
import duckpond_api


class Resp:
    def __init__(self, status, body=None, text=''):
        self.status_code, self.headers, self.text = status, {}, text
        self._content = json.dumps(body).encode() if body is not None else b''
        self._body = body

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')


@pytest.fixture
def logdir(monkeypatch, tmp_path):
    monkeypatch.setattr(apilog, 'DIR', tmp_path / 'apilog')
    monkeypatch.setattr(apilog, '_state', {'pid': None, 'fh': None, 'hour': None, 'size': 0})
    monkeypatch.setattr(c, 'COOLDOWN_DIR', tmp_path / 'rl')
    monkeypatch.setattr(c.time, 'sleep', lambda s: None)
    monkeypatch.setenv('ALPACA_API_KEY', 'k')
    monkeypatch.setenv('ALPACA_SECRET_KEY', 's')
    return tmp_path / 'apilog'


def lines(d):
    return [json.loads(x) for f in sorted(d.glob('*.jsonl')) for x in f.read_text().splitlines()]


def test_http_get_logs_each_attempt_with_batch_and_items(logdir, monkeypatch):
    seq = [Resp(429), Resp(200, {'bars': {'A': [1, 2], 'B': [3]}})]
    monkeypatch.setattr(c.requests, 'get', lambda *a, **k: seq.pop(0))
    apilog.STAGE = 'prices'
    try:
        c.alpaca(c.DATA_API + '/v2/stocks/bars', {'symbols': 'A,B,C'})
    finally:
        apilog.STAGE = None
    recs = lines(logdir)
    assert [r['outcome'] for r in recs] == ['rate_limit', 'ok']
    ok = recs[1]
    assert ok['source'] == 'alpaca' and ok['endpoint'] == '/v2/stocks/bars'
    assert ok['batch_size'] == 3 and ok['items'] == 3 and ok['stage'] == 'prices' and ok['bytes'] > 0


def test_rate_limit_give_up_and_yf_calls_are_logged(logdir, monkeypatch):
    monkeypatch.setattr(c.requests, 'get', lambda *a, **k: Resp(429))
    with pytest.raises(c.RateLimited):
        c.http_get('https://data.sec.gov/submissions/CIK0000320193.json', attempts=2)
    c.yf_call(lambda: 1, label='Ticker.actions')
    recs = lines(logdir)
    assert [r['outcome'] for r in recs] == ['rate_limit', 'rate_limit', 'gave_up', 'ok']
    assert recs[0]['endpoint'] == '/submissions/CIK{cik}.json'
    assert recs[3]['source'] == 'yfinance' and recs[3]['endpoint'] == 'Ticker.actions'


def test_log_write_never_raises(monkeypatch, tmp_path):
    blocker = tmp_path / 'file'
    blocker.write_text('x')
    monkeypatch.setattr(apilog, 'DIR', blocker / 'sub')  # can't mkdir under a file
    monkeypatch.setattr(apilog, '_state', {'pid': None, 'fh': None, 'hour': None, 'size': 0})
    apilog.write({'source': 'alpaca'})
    apilog.record('https://data.alpaca.markets/v2/x', None, time.monotonic(), object())


def test_traffic_tails_incrementally_and_aggregates(tmp_path):
    d = tmp_path / 'apilog'
    d.mkdir()
    now = time.time()
    f = d / '1-x.jsonl'
    rec = lambda ts, **k: json.dumps({'ts': ts, 'source': 'alpaca', 'endpoint': '/v2/stocks/bars', 'batch_size': 100,
                                      'outcome': 'ok', 'latency_ms': 100, 'pid': 1, **k}) + '\n'
    f.write_text(rec(now - 30) + rec(now - 2000) + rec(now - 10, outcome='rate_limit') + '{"ts": 1, "partial')
    t = duckpond_api.Traffic(d)
    s = t.snapshot(now)
    a = s['summary']['alpaca']
    assert a['rpm'] == 2 and a['rate_limits'] == 1 and a['batch_max'] == 100 and a['limit_rpm'] == 200
    assert s['endpoints'][0]['requests'] == 2 and sum(s['series']['alpaca']['n']) == 2
    off = t.files[f][1]
    with open(f, 'a') as fh:  # finish the partial line, add one more
        fh.write('}\n' + rec(now - 1, batch_size=7))
    s = t.snapshot(now)
    assert t.files[f][1] > off and s['summary']['alpaca']['requests'] == 3
    assert s['summary']['alpaca']['batch_latest'] == 7
