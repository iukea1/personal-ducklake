"""earnings_move.py on a local SQLite domain (lakekit.testing): the release picked per issuer and quarter (Yahoo's date
over a pre-release), the straddle (first expiration on or after the reaction session with a traded pair near spot,
strike nearest spot), a class-share root, an event without options, and the incremental scope (a late release, late
option bars, a release that disappeared)."""
from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from lakekit.testing import local_lake, make_domain
from stock_lake.core.lake import TABLES
from stock_lake.gold import earnings_move as E

T = E.TABLE
SRC_TABLES = {
    'releases': ('accession_number', 'issuer_cik VARCHAR, accession_number VARCHAR, accepted_at TIMESTAMPTZ, '
                                     'timing VARCHAR, reaction_session DATE, days_since_prev INTEGER, '
                                     'symbol VARCHAR, same_session BOOLEAN'),
    'sessions': ('trade_date', 'trade_date DATE, prev_session DATE'),
    'bars': ('contract,trade_date', 'contract VARCHAR, underlying VARCHAR, expiration DATE, kind VARCHAR, '
                                    'strike DOUBLE, trade_date DATE, close DOUBLE, volume BIGINT, '
                                    'retrieved_at TIMESTAMPTZ'),
    'securities': ('symbol', 'symbol VARCHAR'),
    'prices': ('symbol,trade_date', 'symbol VARCHAR, trade_date DATE, close DOUBLE, close_adj DOUBLE, traded BOOLEAN'),
    'raw_prices': ('symbol,trade_date', 'symbol VARCHAR, trade_date DATE, adjustment VARCHAR, feed VARCHAR, '
                                        'retrieved_at TIMESTAMPTZ'),
    'iv': ('ticker,trade_date', 'ticker VARCHAR, trade_date DATE, iv30 DOUBLE, built_at TIMESTAMPTZ'),
}
SRC = {k: f'tiny.{k}' for k in SRC_TABLES}
OLD = datetime(2025, 1, 1, tzinfo=timezone.utc)  # arrival time of everything seeded up front
D0 = date(2025, 4, 1)                            # sessions: weekdays from here
QUIET = lambda *a: None  # noqa: E731


def sessions(n=60):
    days, d = [], D0
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


S = sessions()


def occ(root, exp, kind, strike):
    return f'{root}{exp:%y%m%d}{kind}{int(strike * 1000):08d}'


def bar(root, exp, kind, strike, day, close, volume=10, at=OLD):
    return (occ(root, exp, kind, strike), root, exp, kind, strike, day, close, volume, at)


@pytest.fixture
def lk(tmp_path):
    d = make_domain('tiny', tables={**SRC_TABLES, T: TABLES[T]})
    try:
        with local_lake(tmp_path / 'lake', d) as lake:
            yield lake
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')


def seed(lk):
    lk.load('sessions', [(d, S[i - 1] if i else None) for i, d in enumerate(S)])
    lk.load('securities', [('AAA',), ('CCC',), ('BBB.B',)])
    pre, react = S[20], S[21]  # AAA: results after the close of pre (the 2.02 15 days earlier is a pre-release)
    lk.load('releases', [
        ('0001', 'a-pre', datetime(2025, 4, 15, 12, tzinfo=timezone.utc), 'before_open', S[10], None, 'AAA', None),
        ('0001', 'a-res', datetime(2025, 4, 29, 20, 30, tzinfo=timezone.utc), 'after_close', react, 14, 'AAA', True),
        ('0002', 'b-res', datetime(2025, 4, 29, 20, 30, tzinfo=timezone.utc), 'after_close', react, None, 'BBB.B', None),
        ('0003', 'c-res', datetime(2025, 4, 29, 12, tzinfo=timezone.utc), 'before_open', react, 90, 'CCC', None),
    ])
    lk.load('prices', [(s, d, 100.0, 50.0, True) for s in ('AAA', 'BBB.B', 'CCC') for d in S[:30]
                       if d not in (pre, react)]
            + [('AAA', pre, 101.0, 50.5, True), ('AAA', react, 92.0, 46.0, True),
               ('BBB.B', pre, 100.0, 100.0, True), ('BBB.B', react, 103.0, 103.0, True),
               ('CCC', pre, 50.0, 50.0, True), ('CCC', react, 51.0, 51.0, True)])
    lk.load('raw_prices', [(s, d, 'raw', 'sip', OLD) for s in ('AAA', 'BBB.B', 'CCC') for d in S[:30]])
    e_before, e1, e2 = S[19], S[22], S[27]
    lk.load('bars', [
        bar('AAA', e_before, 'C', 100, pre, 1.0), bar('AAA', e_before, 'P', 100, pre, 1.0),  # expires before reaction
        bar('AAA', e1, 'C', 100, pre, 5.0), bar('AAA', e1, 'P', 100, pre, 4.0),  # pair, 1 from spot
        bar('AAA', e1, 'C', 101.5, pre, 4.0),                                     # nearer, but no put traded
        bar('AAA', e1, 'P', 101.5, S[19], 5.0),                                   # its put traded the day before
        bar('AAA', e2, 'C', 101, pre, 7.0), bar('AAA', e2, 'P', 101, pre, 6.0),  # later expiry: not picked
        bar('AAA1', e1, 'C', 101, pre, 3.0), bar('AAA1', e1, 'P', 101, pre, 3.0),  # adjusted root: never
        bar('BBBB', e1, 'C', 100, pre, 2.0, volume=7), bar('BBBB', e1, 'P', 100, pre, 2.5, volume=9),  # class root
    ])
    lk.load('iv', [('AAA', pre, 0.45, OLD)])
    return pre, react, e1


def rows(lk):
    cur = lk.db.execute(f'SELECT * FROM tiny.{T} ORDER BY symbol, reaction_session')
    names = [c[0] for c in cur.description]
    return {r[0]: dict(zip(names, r)) for r in cur.fetchall()}


def test_full_build(lk):
    pre, react, e1 = seed(lk)
    res = E.build(lk.db, gold=f'tiny.{T}', src=SRC, log=QUIET)
    assert res['mode'] == 'full' and res['rows'] == 3
    out = rows(lk)
    a = out['AAA']
    assert (a['accession_number'], a['picked_by'], a['pre_session'], a['reaction_session']) == \
        ('a-res', 'yahoo_date', pre, react)
    assert (a['expiration'], a['strike'], a['call_close'], a['put_close']) == (e1, 100.0, 5.0, 4.0)
    assert a['straddle'] == 9.0 and a['implied_move'] == pytest.approx(9 / 101)
    assert a['move'] == pytest.approx(46 / 50.5 - 1) and a['realized_move'] == pytest.approx(1 - 46 / 50.5)
    assert a['exceeded'] is False and a['move_ratio'] == pytest.approx((1 - 46 / 50.5) / (9 / 101))
    assert (a['dte'], a['days_past_reaction'], a['iv30'], a['call_volume']) == ((e1 - pre).days, (e1 - react).days, 0.45, 10)
    b = out['BBB.B']  # options on the class root BBBB
    assert (b['picked_by'], b['straddle'], b['call_volume'], b['put_volume']) == ('first_of_quarter', 4.5, 7, 9)
    assert b['exceeded'] is False and b['realized_move'] == pytest.approx(0.03)
    c = out['CCC']  # no options: the row stays, implied NULL
    assert c['implied_move'] is None and c['exceeded'] is None and c['realized_move'] == pytest.approx(0.02)
    assert {r['logic_version'] for r in out.values()} == {E.LOGIC_VERSION[T]}


def test_incremental_scope(lk, monkeypatch):
    monkeypatch.setattr(E, 'MAX_ORPHAN_SHARE', 0.5)  # 1 of 3 rows dropped: the guard is for big tables
    pre, react, e1 = seed(lk)
    E.build(lk.db, gold=f'tiny.{T}', src=SRC, log=QUIET)
    first = rows(lk)
    assert E.build(lk.db, gold=f'tiny.{T}', src=SRC, log=QUIET)['scope'] == 0  # nothing arrived
    now = datetime.now(timezone.utc)
    # a late SEC release with an old date, late option bars for CCC, and BBB.B's release gone
    lk.load('releases', [('0004', 'd-res', datetime(2025, 4, 29, 12, tzinfo=timezone.utc), 'before_open', react, None,
                          'DDD', None)])
    lk.load('bars', [bar('CCC', e1, 'C', 50, pre, 2.0, at=now), bar('CCC', e1, 'P', 50, pre, 1.0, at=now)])
    lk.db.execute("DELETE FROM tiny.releases WHERE symbol = 'BBB.B'")
    res = E.build(lk.db, gold=f'tiny.{T}', src=SRC, log=QUIET)
    assert (res['mode'], res['scope'], res['rows'], res['dropped']) == ('incremental', 3, 2, 1)
    out = rows(lk)
    assert set(out) == {'AAA', 'CCC', 'DDD'}
    assert out['CCC']['implied_move'] == pytest.approx(3 / 50)
    assert out['AAA']['derived_at'] == first['AAA']['derived_at']  # untouched
    assert out['DDD']['spot'] is None and out['DDD']['implied_move'] is None
