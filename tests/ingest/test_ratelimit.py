import pytest

import collectors as c


class Resp:
    def __init__(self, status, headers=None, text=''):
        self.status_code, self.headers, self.text = status, headers or {}, text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')


@pytest.fixture
def fake(monkeypatch, tmp_path):
    slept = []
    monkeypatch.setattr(c, 'COOLDOWN_DIR', tmp_path / 'rl')
    monkeypatch.setattr(c.time, 'sleep', lambda s: slept.append(s))

    def install(*responses):
        seq = list(responses)
        monkeypatch.setattr(c.requests, 'get', lambda *a, **k: seq.pop(0))
        return seq
    return install, slept


def test_429_then_success_sets_shared_cooldown(fake):
    install, slept = fake
    install(Resp(429, {'Retry-After': '7'}), Resp(200))
    assert c.http_get('https://data.alpaca.markets/v2/x').status_code == 200
    assert c.cooldown_until('alpaca') > c.time.time() + 5   # other workers will see it
    assert slept and slept[0] >= 7                          # honoured Retry-After


def test_persistent_429_raises_rate_limited(fake):
    install, _ = fake
    install(*[Resp(429)] * 3)
    with pytest.raises(c.RateLimited) as e:
        c.http_get('https://data.alpaca.markets/v2/x', attempts=3)
    assert e.value.source == 'alpaca' and e.value.wait >= 60


def test_sec_403_rate_block_backs_off_ten_minutes(fake):
    install, _ = fake
    install(Resp(403, text='Request Rate Threshold Exceeded'), Resp(200))
    c.http_get('https://data.sec.gov/submissions/x.json')
    assert c.cooldown_until('sec') >= c.time.time() + c.SEC_BLOCK_SECONDS - 5


def test_sec_403_other_reason_is_not_retried(fake):
    install, _ = fake
    install(Resp(403, text='Forbidden'))
    with pytest.raises(RuntimeError, match='403'):
        c.http_get('https://data.sec.gov/x')


def test_alpaca_low_remaining_budget_pauses_everyone(fake):
    install, _ = fake
    install(Resp(200, {'X-RateLimit-Remaining': '1', 'X-RateLimit-Reset': str(c.time.time() + 30)}))
    c.http_get('https://data.alpaca.markets/v2/x')
    assert c.cooldown_until('alpaca') > c.time.time() + 20


def test_jitter_bounds():
    for i in range(10):
        assert 1 <= c.jitter(i, 2, 60) <= 60


def test_yf_call_retries_rate_limit_then_gives_up(fake):
    _, slept = fake
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError('Too Many Requests. Rate limited. Try after a while.')
    with pytest.raises(c.RateLimited):
        c.yf_call(boom, attempts=3)
    assert len(calls) == 3 and slept


def test_yf_call_passes_other_errors_through(fake):
    with pytest.raises(KeyError):
        c.yf_call(lambda: {}['x'])


def test_defer_keeps_attempts(tmp_path):
    from queue_store import Queue
    q = Queue(tmp_path / 'jobs.sqlite')
    q.enqueue('profiles', 'profiles:X:2026-01-01', {'symbol': 'X'})
    job = q.claim()
    q.defer(job, 60, c.RateLimited('yfinance', 60))
    row = q.db.execute('SELECT status, attempts, next_run > updated_at FROM jobs').fetchone()
    assert tuple(row) == ('pending', 0, 1)


def test_trading_hosts_are_paced_as_alpaca():
    for host in ('paper-api.alpaca.markets', 'api.alpaca.markets', 'data.alpaca.markets'):
        assert c.source_of(f'https://{host}/v2/options/contracts') == 'alpaca'
