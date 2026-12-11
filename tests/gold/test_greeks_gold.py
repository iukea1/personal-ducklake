"""greeks_gold.py: the numpy model (price -> IV -> price, put-call delta parity, NULL below intrinsic, greeks against
finite differences), then option_greeks_daily on a local lake: a full build from synthetic bars priced at a known
vol, the rows it skips, an incremental run after late bars that equals a full rebuild, and a late rate curve
re-deriving the sessions that had carried an older one forward."""
from datetime import date, datetime, timezone

import duckdb
import numpy as np
import pytest

import greeks_gold as G
import market_gold as mg
from lake import Lake, fields

T1 = '2026-11-01T12:00:00+00:00'
DAYS = ['2026-10-01', '2026-10-02', '2026-10-05', '2026-10-06', '2026-10-07', '2026-10-08']
SIG, R, SPOT = 0.25, 0.04, 100.0


def test_iv_round_trip_and_null_below_intrinsic():
    rng = np.random.default_rng(7)
    n = 5000
    S = np.full(n, 100.0)
    K = S * np.exp(rng.normal(0, 0.15, n))
    T = rng.uniform(3, 400, n) / 365
    q = rng.uniform(0, 0.03, n)
    sig = rng.uniform(0.08, 1.5, n)
    is_call = rng.random(n) < 0.5
    px = mg.bs_price(is_call, S, K, T, R, q, sig)
    iv = G.solve_iv(px, is_call, S, K, T, np.full(n, R), q)
    keep = px - mg.bs_price(is_call, S, K, T, R, q, mg.SIG_LO) > 1e-3  # time value that carries the vol
    assert np.isfinite(iv[keep]).all()
    assert np.allclose(mg.bs_price(is_call, S, K, T, R, q, iv)[keep], px[keep], atol=1e-7)
    assert np.allclose(iv[keep], sig[keep], atol=1e-4)
    assert np.allclose(iv[keep], mg.implied_vol(px, is_call, S, K, T, R, q)[keep], atol=1e-4)
    # below intrinsic (a put at 5 with K - S = 10), above the 400%-vol price, and a missing spot -> NaN everywhere
    out = G.price_arrays(np.array([5.0, 99.0, 2.0]), np.array([100.0, 100.0, np.nan]), np.array([110.0, 100.0, 100.0]),
                         np.array([30.0, 30.0, 30.0]), np.full(3, R), np.zeros(3), np.array([False, True, True]))
    assert all(np.isnan(o).all() for o in out)


def test_put_call_delta_parity_and_greeks():
    S, K, T, q = np.full(4, 100.0), np.array([90.0, 100.0, 110.0, 100.0]), np.array([0.1, 0.25, 0.5, 2.0]), 0.02
    c, p = np.ones(4, bool), np.zeros(4, bool)
    dc, gc, vc, tc = G.greeks(c, S, K, T, R, q, SIG)
    dp, gp, vp, tp = G.greeks(p, S, K, T, R, q, SIG)
    assert np.allclose(dc - dp, np.exp(-q * T))
    assert np.allclose(gc, gp) and np.allclose(vc, vp)
    for kind in (c, p):
        d, g, v, th = G.greeks(kind, S, K, T, R, q, SIG)
        h = 0.5  # wide steps: market_gold's normal CDF is a fit (~1e-7), which a tiny step would amplify
        price = lambda s=S, t=T, sg=SIG: mg.bs_price(kind, s, K, t, R, q, sg)
        assert np.allclose(d, (price(s=S + h) - price(s=S - h)) / (2 * h), atol=1e-3)
        assert np.allclose(g, (price(s=S + h) - 2 * price() + price(s=S - h)) / h ** 2, atol=1e-3)
        assert np.allclose(v, (price(sg=SIG + 0.01) - price(sg=SIG - 0.01)) / 0.02 / 100, atol=1e-3)
        assert np.allclose(th, price(t=T - 1 / 365) - price(), rtol=0.02, atol=1e-3)


# ------------------------------------------------------------------------------------------------- local lake build
@pytest.fixture
def lake(tmp_path, monkeypatch):
    monkeypatch.setattr(G, 'STAGE_DIR', tmp_path / 'stage')
    monkeypatch.setattr(G, 'MIN_FULL_ROWS', 1)
    monkeypatch.setattr(G, 'MIN_FULL_TICKERS', 1)
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


def occ(root, exp, kind, strike):
    return f'{root}{exp[2:4]}{exp[5:7]}{exp[8:10]}{kind}{int(strike * 1000):08d}'


def bar(root, exp, kind, strike, day, close=None, at=T1, spot=SPOT):
    """A daily bar; close defaults to the Black-Scholes price at SIG (r = R, q = 0)."""
    if close is None:
        dte = (date.fromisoformat(exp) - date.fromisoformat(day)).days
        close = float(mg.bs_price(kind == 'C', spot, strike, max(dte, 0.5) / 365, R, 0.0, SIG))
    return (occ(root, exp, kind, strike), root, exp, kind, strike, day, close, close, close, close, 10, close, 1,
            'historical', at)


def seed(lk, rate_days=DAYS[:-1]):
    lk.load('trading_calendar', [(d, '09:30', '16:00', False, '04:00', '20:00', d, T1) for d in DAYS])
    lk.load('treasury_yields', [(d, 'par_nominal', t, R * 100, 'us_treasury', T1)
                                for d in rate_days for t in ('1M', '3M', '1Y', '2Y')])  # default: the last session has no curve
    lk.load('issuer_links', [('KO', '0000021344', 'sec_ticker', 'high', 'COCA COLA CO', T1)])
    ev = dict.fromkeys(fields('corporate_events'))
    ev.update(event_id='e1', symbol='ZZZ', event_type='split', ex_date='2020-01-02', status='suppressed')
    lk.load('corporate_events', [tuple(ev.values())])
    lk.load('prices', [(s, d, SPOT, SPOT, SPOT, SPOT, 1000, 'raw', 'sip', T1) for s in ('AAA',) for d in DAYS])
    lk.load('index_prices', [('SPX', '^GSPC', d, 5000.0, 5000.0, 5000.0, 5000.0, 0, T1) for d in DAYS])
    lk.load('option_bars', [
        bar('AAA', '2026-11-20', 'C', 100.0, DAYS[0]), bar('AAA', '2026-11-20', 'P', 100.0, DAYS[0]),
        bar('AAA', '2026-11-20', 'C', 110.0, DAYS[1]), bar('AAA', '2026-11-20', 'P', 90.0, DAYS[5]),
        bar('AAA', '2026-11-20', 'P', 120.0, DAYS[1], close=5.0),   # below intrinsic (20): row, iv NULL
        bar('AAA', '2026-11-20', 'C', 105.0, DAYS[2], close=0.0),   # close 0: no row
        bar('AAA', '2029-01-19', 'C', 100.0, DAYS[0]),               # > 730 days out: no row
        bar('AAA1', '2026-11-20', 'C', 100.0, DAYS[0]),              # adjusted root: no row
        bar('VIX', '2026-11-18', 'C', 20.0, DAYS[0], close=1.0),     # VIX: no row
        bar('SPXW', '2026-10-30', 'C', 5000.0, DAYS[2], spot=5000.0),
        bar('BBB', '2026-11-20', 'C', 50.0, DAYS[0], close=1.0)])    # no price for BBB: row, spot and iv NULL
    lk.sync_views()


def rows(lk):
    cols = ', '.join(c for c in fields('option_greeks_daily') if c != 'built_at')
    return sorted(lk.db.execute(f'SELECT {cols} FROM lake.option_greeks_daily').fetchall(), key=str)


def test_full_then_incremental_equals_full(lake, monkeypatch):
    seed(lake)
    res = G.build_all(lake.db, log=lambda _m: None)['option_greeks_daily']
    assert res['mode'] == 'full' and not res.get('refused')
    got = {(r[0], str(r[1])): dict(zip(fields('option_greeks_daily'), r))
           for r in lake.db.execute('SELECT * FROM lake.option_greeks_daily').fetchall()}
    assert len(got) == 7 and not any(c.startswith(('AAA1', 'VIX')) or '29011' in c for c, _ in got)
    atm = got[(occ('AAA', '2026-11-20', 'C', 100.0), DAYS[0])]
    assert (atm['ticker'], atm['root'], atm['dte'], atm['spot'], atm['q']) == ('AAA', 'AAA', 50, SPOT, 0.0)
    assert atm['r'] == pytest.approx(R) and atm['iv'] == pytest.approx(SIG, abs=1e-6)
    put = got[(occ('AAA', '2026-11-20', 'P', 100.0), DAYS[0])]
    assert atm['delta'] - put['delta'] == pytest.approx(1.0)  # q = 0
    assert atm['gamma'] == pytest.approx(put['gamma']) and atm['theta'] < 0
    late = got[(occ('AAA', '2026-11-20', 'P', 90.0), DAYS[5])]  # no curve that session: the previous one is used
    assert late['r'] == pytest.approx(R) and late['iv'] == pytest.approx(SIG, abs=1e-6)
    assert got[(occ('AAA', '2026-11-20', 'P', 120.0), DAYS[1])]['iv'] is None
    bbb = got[(occ('BBB', '2026-11-20', 'C', 50.0), DAYS[0])]
    assert bbb['spot'] is None and bbb['iv'] is None and bbb['delta'] is None
    spx = got[(occ('SPXW', '2026-10-30', 'C', 5000.0), DAYS[2])]
    assert (spx['ticker'], spx['spot']) == ('SPX', 5000.0) and spx['iv'] == pytest.approx(SIG, abs=1e-6)

    # Late arrivals: a new bar for a stored session, a re-delivered bar with another close, and BBB's price.
    now = datetime.now(timezone.utc).isoformat()
    lake.load('option_bars', [bar('AAA', '2026-11-20', 'C', 95.0, DAYS[3], at=now),
                              bar('AAA', '2026-11-20', 'C', 110.0, DAYS[1], close=2.0, at=now)])
    lake.load('prices', [('BBB', DAYS[0], 50.0, 50.0, 50.0, 50.0, 10, 'raw', 'sip', now)])
    monkeypatch.setattr(G, 'CHUNK_BARS', 1)  # one key per computation, one staging file each
    res = G.build_all(lake.db, log=lambda _m: None)['option_greeks_daily']
    # BBB's DAYS[0] row is older than the redo window: its late price reaches it on --full only
    assert res['mode'] == 'incremental' and res['keys'] == 2 and res['rows'] == 2
    assert lake.db.execute("SELECT close FROM lake.option_greeks_daily WHERE contract = ? AND trade_date = ?",
                           [occ('AAA', '2026-11-20', 'C', 110.0), DAYS[1]]).fetchone() == (2.0,)
    incremental = rows(lake)
    assert len(incremental) == 8
    full = G.build_all(lake.db, full=True, log=lambda _m: None)['option_greeks_daily']
    assert full['mode'] == 'full'
    after = rows(lake)
    assert [r for r in after if r[2] != 'BBB'] == [r for r in incremental if r[2] != 'BBB']
    assert [r[8] for r in after if r[2] == 'BBB'] == [50.0]  # the full build sees BBB's late price


def test_spot_arrival_in_redo_window_and_partial_full_refused(lake, monkeypatch):
    seed(lake)
    G.build_all(lake.db, log=lambda _m: None)
    monkeypatch.setattr(G, 'REDO_SESSIONS', 10)  # every test session is "recent"
    now = datetime.now(timezone.utc).isoformat()
    lake.load('prices', [('BBB', DAYS[0], 50.0, 50.0, 50.0, 50.0, 10, 'raw', 'sip', now)])
    res = G.build_all(lake.db, log=lambda _m: None)['option_greeks_daily']
    assert (res['mode'], res['keys']) == ('incremental', 1)
    assert lake.db.execute("SELECT spot FROM lake.option_greeks_daily WHERE ticker = 'BBB'").fetchone() == (50.0,)
    before = rows(lake)
    monkeypatch.setattr(G, 'MIN_FULL_ROWS', 100)  # a full build this small looks partial: nothing is written
    res = G.build_all(lake.db, full=True, log=lambda _m: None)['option_greeks_daily']
    assert res['refused'] and rows(lake) == before


def test_late_rate_curve_rederives_carried_sessions(lake, monkeypatch):
    seed(lake, rate_days=DAYS[:1])  # Treasury lags: one curve, carried forward to every later session
    monkeypatch.setattr(G, 'LATE_RATE_DAYS', 100_000)  # the test sessions are in the past: keep them in the window
    G.build_all(lake.db, log=lambda _m: None)
    asof = lambda: {d: (a, r) for d, a, r in lake.db.execute(  # session -> (r_asof, one row's r)
        'SELECT trade_date::VARCHAR, any_value(r_asof)::VARCHAR, any_value(r) FROM lake.option_greeks_daily '
        'GROUP BY 1').fetchall()}
    before = asof()
    assert {d: a for d, (a, _r) in before.items()} == {d: DAYS[0] for d in (DAYS[0], DAYS[1], DAYS[2], DAYS[5])}
    old = rows(lake)
    now = datetime.now(timezone.utc).isoformat()
    lake.load('treasury_yields', [(DAYS[2], 'par_nominal', t, 5.0, 'us_treasury', now) for t in ('1M', '3M', '1Y', '2Y')])
    logs = []
    res = G.build_all(lake.db, log=logs.append)['option_greeks_daily']
    # DAYS[2] (its own curve now) and DAYS[5] (a nearer one) are redone whole; DAYS[0] and DAYS[1] are untouched
    assert (res['mode'], res['keys'], res['rows']) == ('incremental', 2, 2)
    assert any('2 sessions' in m and 'r_asof' in m for m in logs)
    after = asof()
    assert after[DAYS[2]][0] == after[DAYS[5]][0] == DAYS[2] and after[DAYS[2]][1] == pytest.approx(0.05)
    assert [r for r in rows(lake) if str(r[1]) in (DAYS[0], DAYS[1])] == \
        [r for r in old if str(r[1]) in (DAYS[0], DAYS[1])]
    assert G.build_all(lake.db, log=lambda _m: None)['option_greeks_daily']['keys'] == 0  # nothing stale left
    incremental = rows(lake)
    G.build_all(lake.db, full=True, log=lambda _m: None)
    assert rows(lake) == incremental


def test_parallel_chunks_equal_sequential(lake, monkeypatch):
    """GOLD_WORKERS=2 over one-root chunks (full) and one-key chunks (incremental) writes the rows workers=1 does."""
    seed(lake)
    monkeypatch.setattr(G, 'CHUNK_BARS', 1)
    got = {}
    for w in ('1', '2'):
        monkeypatch.setenv('GOLD_WORKERS', w)
        res = G.build_all(lake.db, full=True, log=lambda _m: None)['option_greeks_daily']
        assert res['mode'] == 'full' and res['rows'] == 7
        got[w] = rows(lake)
    assert got['1'] == got['2'] and len(got['2']) == 7
    now = datetime.now(timezone.utc).isoformat()
    lake.load('option_bars', [bar('AAA', '2026-11-20', 'C', 95.0, DAYS[3], at=now),
                              bar('AAA', '2026-11-20', 'C', 110.0, DAYS[1], close=2.0, at=now)])
    res = G.build_all(lake.db, log=lambda _m: None)['option_greeks_daily']  # 2 keys, 2 chunks, 2 workers
    assert (res['mode'], res['keys'], res['rows']) == ('incremental', 2, 2)
    incremental = rows(lake)
    monkeypatch.setenv('GOLD_WORKERS', '1')
    G.build_all(lake.db, full=True, log=lambda _m: None)
    assert rows(lake) == incremental
    assert not lake.db.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name LIKE 'gk_%'").fetchone()[0]
