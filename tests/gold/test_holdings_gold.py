"""holdings_gold.py on a local SQLite domain (lakekit.testing): the expiration nearest each target DTE (thin chains and
adjusted roots skipped), the contract nearest each target |delta|, the earnings-in-life flag, liquidity lookups, the
empty-holdings and missing-CSV cases, and the stale-snapshot guard."""
from datetime import date, timedelta

import duckdb
import pytest

from lakekit.testing import local_lake, make_domain
from stock_lake.core.lake import TABLES
from stock_lake.gold import holdings_gold as H

ASOF = date(2026, 12, 3)
T = H.TABLE
SRC_TABLES = {
    'greeks': ('contract,trade_date', 'contract VARCHAR, trade_date DATE, ticker VARCHAR, root VARCHAR, '
                                      'expiration DATE, strike DOUBLE, kind VARCHAR, close DOUBLE, spot DOUBLE, '
                                      'dte INTEGER, iv DOUBLE, delta DOUBLE, theta DOUBLE'),
    'iv_rank': ('ticker,trade_date', 'ticker VARCHAR, trade_date DATE, iv30 DOUBLE, iv_rank_252 DOUBLE, '
                                     'iv_pct_252 DOUBLE'),
    'prices': ('symbol,trade_date', 'symbol VARCHAR, trade_date DATE, close_adj DOUBLE, traded BOOLEAN'),
    'earnings': ('symbol,earnings_date', 'symbol VARCHAR, earnings_date DATE, timing VARCHAR, reaction_session DATE'),
    'bars': ('contract,trade_date', 'contract VARCHAR, trade_date DATE, volume BIGINT'),
    'oi': ('contract,observed_at', 'contract VARCHAR, observed_at TIMESTAMPTZ, open_interest BIGINT, '
                                   'open_interest_date DATE'),
}
SRC = {k: f'tiny.{k}' for k in SRC_TABLES}
CALL_DELTAS = (0.50, 0.35, 0.28, 0.21, 0.14, 0.08)


def occ(root, exp, kind, strike):
    return f'{root}{exp:%y%m%d}{kind}{int(strike * 1000):08d}'


def chain(root, day, dte, deltas=CALL_DELTAS, ticker='AAA', spot=100.0):
    """One expiration: a call and a put per delta step (strikes 100 + 5i / 100 - 5i), premium falling with |delta|."""
    exp = day + timedelta(days=dte)
    rows = []
    for i, d in enumerate(deltas):
        for kind, k, sign in (('C', spot + 5 * i, 1), ('P', spot - 5 * i, -1)):
            rows.append((occ(root, exp, kind, k), day, ticker, root, exp, k, kind, round(10 * d, 2), spot, dte,
                         0.3, sign * d, -0.05))
    return rows


@pytest.fixture
def lk(tmp_path):
    d = make_domain('tiny', tables={**SRC_TABLES, T: TABLES[T]})
    try:
        with local_lake(tmp_path / 'lake', d) as lake:
            yield lake
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')


def seed(lk):
    g = []
    for dte in (21, 28, 35, 49):
        g += chain('AAA', ASOF, dte)
    g += chain('AAA', ASOF, 30, deltas=(0.30, 0.20))         # nearest 30 DTE, but only 4 contracts: skipped
    g += chain('AAA1', ASOF, 30)                              # adjusted root: skipped
    g += chain('AAA', ASOF - timedelta(days=1), 29)           # older session: not the as-of
    lk.load('greeks', g)
    lk.load('iv_rank', [('AAA', ASOF, 0.31, 0.6, 0.7)])
    lk.load('prices', [('AAA', ASOF - timedelta(days=i), 100 * (1.01 if i % 2 else 1.0), True) for i in range(30)])
    lk.load('earnings', [('AAA', ASOF - timedelta(days=20), 'after_close', ASOF - timedelta(days=19)),
                         ('AAA', ASOF + timedelta(days=40), 'after_close', ASOF + timedelta(days=41))])
    c30 = occ('AAA', ASOF + timedelta(days=28), 'C', 110.0)  # the 0.28-delta call at 28 DTE
    lk.load('bars', [(c30, ASOF, 42), (c30, ASOF - timedelta(days=1), 7)])
    lk.load('oi', [(c30, '2026-12-02 14:05:00+00', 300, ASOF - timedelta(days=2)),
                   (c30, '2026-12-03 14:05:00+00', 350, ASOF - timedelta(days=1))])
    return c30


def rows(lk):
    cur = lk.db.execute(f'SELECT * FROM tiny.{T} ORDER BY symbol, kind, target_dte, target_delta')
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def test_picks_nearest_dte_and_delta(lk):
    c30 = seed(lk)
    res = H.build(lk.db, gold=f'tiny.{T}', src=SRC, holdings=[('AAA', 250), ('BBB', 100)], log=lambda *a: None)
    assert res['rows'] == 12 and res['as_of'] == ASOF
    out = rows(lk)
    assert {r['symbol'] for r in out} == {'AAA'}  # BBB has no chain
    by = {(r['kind'], r['target_dte'], r['target_delta']): r for r in out}
    assert {r['dte'] for r in out if r['target_dte'] == 30} == {28}  # 30 DTE: thin chain and AAA1 skipped
    assert {r['dte'] for r in out if r['target_dte'] == 45} == {49}
    for kind in 'CP':
        assert [abs(by[(kind, 30, t)]['delta']) for t in (0.15, 0.20, 0.30)] == [0.14, 0.21, 0.28]
    c = by[('C', 30, 0.3)]
    assert c['contract'] == c30 and c['strike'] == 110.0 and c['strategy'] == 'covered_call'
    assert c['premium'] == 2.8 and c['premium_per_day'] == pytest.approx(0.1)
    assert c['yield_ann'] == pytest.approx(2.8 / 100 * 365 / 28)
    assert c['otm_pct'] == pytest.approx(0.10)
    assert by[('P', 30, 0.3)]['otm_pct'] == pytest.approx(0.10)
    assert (c['contract_volume'], c['open_interest'], c['open_interest_date']) == (42, 350, ASOF - timedelta(days=1))
    assert by[('C', 30, 0.15)]['contract_volume'] == 0 and by[('C', 30, 0.15)]['open_interest'] is None
    assert c['round_lots'] == 2 and c['iv30'] == 0.31 and c['iv_rank_252'] == 0.6
    assert c['rv20'] == pytest.approx(0.01 * 1.0 * 252 ** 0.5, rel=0.05)
    assert all(r['logic_version'] == H.LOGIC_VERSION[T] for r in out)


def test_earnings_flag(lk):
    seed(lk)
    H.build(lk.db, gold=f'tiny.{T}', src=SRC, holdings=[('AAA', 100)], log=lambda *a: None)
    out = rows(lk)
    assert {r['next_earnings_date'] for r in out} == {ASOF + timedelta(days=40)}  # the past one is ignored
    # reaction session = as-of + 41: after the 28-DTE expiry, before the 49-DTE one
    assert {r['target_dte']: r['earnings_in_life'] for r in out} == {30: False, 45: True}


def test_empty_holdings_missing_csv_and_stale_guard(lk, tmp_path, monkeypatch):
    seed(lk)
    quiet = lambda *a: None
    H.build(lk.db, gold=f'tiny.{T}', src=SRC, holdings=[('AAA', 100)], log=quiet)
    monkeypatch.setattr(H, 'HOLDINGS_CSV', tmp_path / 'nope.csv')  # missing CSV: nothing changes
    assert H.build(lk.db, gold=f'tiny.{T}', src=SRC, log=quiet)['mode'] == 'skipped' and len(rows(lk)) == 12
    # holdings whose chains are all missing: refused, table kept
    assert H.build(lk.db, gold=f'tiny.{T}', src=SRC, holdings=[('BBB', 100)], log=quiet)['refused']
    assert len(rows(lk)) == 12
    # a snapshot older than the stored one: refused
    lk.db.execute(f"DELETE FROM tiny.greeks WHERE trade_date = DATE '{ASOF}'")
    assert H.build(lk.db, gold=f'tiny.{T}', src=SRC, holdings=[('AAA', 100)], log=quiet)['refused']
    # an empty holdings list (CSV with a header only) empties the table
    csv = tmp_path / 'holdings.csv'
    csv.write_text('# none\nsymbol,shares\n')
    monkeypatch.setattr(H, 'HOLDINGS_CSV', csv)
    res = H.build(lk.db, gold=f'tiny.{T}', src=SRC, log=quiet)
    assert res['rows'] == 0 and not res.get('refused') and rows(lk) == []


def test_read_holdings(tmp_path):
    p = tmp_path / 'h.csv'
    p.write_text('# comment\nsymbol,shares\n aapl ,150\nMSFT,\nAAPL,300\n')
    assert H.read_holdings(p) == [('AAPL', 300.0), ('MSFT', 0.0)]
    assert H.read_holdings(tmp_path / 'missing.csv') is None
    assert [s for s, _ in H.read_holdings()] == ['SPY', 'AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META']
