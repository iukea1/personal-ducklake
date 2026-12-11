from datetime import datetime, timezone
import collectors


def test_option_eod_join_preserves_dates_and_nulls():
    observed = datetime(2026, 11, 6, 20, 55, tzinfo=timezone.utc)
    c = 'AAPL261120C00150000'
    p = 'AAPL261120P00150000'
    snaps = {c: {'latestQuote': {'bp': 3.1, 'ap': 3.3, 't': '2026-11-06T20:54:00Z'},
                 'impliedVolatility': .32, 'greeks': {'delta': .54}},
             p: {'latestQuote': {'bp': 2.1, 'ap': 2.4}}}
    meta = {c: {'underlying': 'AAPL', 'expiration': '2026-11-20', 'strike': 150.0,
                'kind': 'call', 'open_interest': 141, 'open_interest_date': '2026-11-05',
                'prior_close': 3.05, 'prior_close_date': '2026-11-05', 'status': 'active'},
            p: {'underlying': 'AAPL', 'expiration': '2026-11-20', 'strike': 150.0,
                'kind': 'put', 'open_interest': None, 'open_interest_date': None,
                'prior_close': None, 'prior_close_date': None, 'status': 'active'}}
    eod, observations = collectors.option_eod_rows(
        snaps, meta, '2026-11-06', '2026-11-20', 'indicative', 151.0, observed, {c: 44})
    assert len(eod) == 2 and len(observations) == 2
    by_contract = {r[0]: r for r in eod}
    assert by_contract[c][10:15] == (44, 141, '2026-11-05', 3.05, '2026-11-05')
    assert by_contract[p][10:15] == (None, None, None, None, None)


def test_metadata_fetch_paginates_and_preserves_zero(monkeypatch, tmp_path):
    """contract_observations pages /v2/options/contracts through http_get (paced, retried, RateLimited)."""
    monkeypatch.setattr(collectors, 'ROOT', tmp_path)
    monkeypatch.setattr(collectors, 'COOLDOWN_DIR', tmp_path / 'rl')
    monkeypatch.setenv('ALPACA_API_KEY', 'k')
    monkeypatch.setenv('ALPACA_SECRET_KEY', 's')
    calls = []

    class Resp:
        status_code, headers, text = 200, {}, ''
        def __init__(self, body): self.body = body
        def json(self): return self.body
        def raise_for_status(self): pass

    def get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params)))
        n = len(calls)
        return Resp({'option_contracts': [
            {'symbol': f'AAPL261120C0015{n}000', 'underlying_symbol': None if n == 2 else 'AAPL',
             'expiration_date': '2026-11-20', 'strike_price': '150', 'type': 'call',
             'open_interest': '0', 'open_interest_date': '2026-11-05',
             'close_price': '0' if n == 1 else '', 'close_price_date': '2026-11-05', 'status': 'active'}],
            'next_page_token': 'next' if n == 1 else None})
    monkeypatch.setattr(collectors.requests, 'get', get)
    data = collectors.contract_observations('AAPL', '2026-11-20', 'job', datetime.now(timezone.utc))
    assert [u for u, _ in calls] == [collectors.TRADE_API + '/v2/options/contracts'] * 2
    assert calls[0][1] == {'underlying_symbols': 'AAPL', 'expiration_date': '2026-11-20', 'status': 'active',
                           'limit': 10000}
    assert calls[1][1]['page_token'] == 'next'
    assert collectors.source_of(calls[0][0]) == 'alpaca'  # pace() and the Alpaca cooldown apply
    first, second = data['AAPL261120C00151000'], data['AAPL261120C00152000']
    assert first['open_interest'] == 0 and first['prior_close'] == 0.0  # zero is kept, not treated as missing
    assert second['prior_close'] is None and second['underlying'] == 'AAPL'  # '' is missing; underlying falls back
    assert first['strike'] == 150.0 and first['kind'] == 'C'
    assert len(list((tmp_path / 'raw' / 'option_contract_metadata').rglob('*.json.gz'))) == 2  # pages archived
