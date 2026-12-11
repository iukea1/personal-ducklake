"""minute_gold.py on a local lake: exact option_intraday_daily / stock_bars_1h rows from a tiny synthetic minute set
(checkpoints, high/low times, 30-minute buckets, pre/post minutes, early close, hourly alignment), then an incremental
run after late-arriving rows (a new key, a re-delivered key, an older month loaded later) equal to a full rebuild."""
from datetime import time as T

import duckdb
import pytest

import minute_gold as MG
from lake import Lake, fields

T1, T2 = '2026-11-01T12:00:00+00:00', '2026-11-07T12:00:00+00:00'
A, B, C, D = 'SPY261009C00600000', 'SPXW261005P05000000', 'SPXW261005C06000000', 'QQQ251219C00500000'
OCC = {A: ('SPY', '2026-10-09', 'C', 600.0), B: ('SPXW', '2026-10-05', 'P', 5000.0),
       C: ('SPXW', '2026-10-05', 'C', 6000.0), D: ('QQQ', '2025-12-19', 'C', 500.0)}


@pytest.fixture
def lake(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


def opt(contract, session, utc, o, h, low, c, v, vwap=None, tc=1, at=T1):
    """One option minute; utc is the bar start 'YYYY-MM-DDTHH:MM' in UTC (EDT = ET + 4 h, EST = ET + 5 h)."""
    return (contract, *OCC[contract], f'{utc}:00+00:00', session, o, h, low, c, v, vwap if vwap is not None else c, tc,
            'historical', at)


def flat(contract, session, utc, px, v, at=T1):
    return opt(contract, session, utc, px, px, px, px, v, at=at)


def stk(symbol, session, utc, o, h, low, c, v, vwap, tc, at=T1):
    return (symbol, f'{utc}:00+00:00', session, 'regular', o, h, low, c, v, vwap, tc, 'sip', at)


def seed(lk):
    lk.load('trading_calendar', [
        (d, '09:30', close, close == '13:00', '04:00', '20:00' if close == '16:00' else '17:00', d, T1)
        for d, close in (('2025-11-28', '13:00'), ('2026-09-30', '16:00'), ('2026-10-05', '16:00'),
                         ('2026-10-06', '16:00'))])
    lk.load('option_bars_1m', [
        # A, 2026-10-05 (EDT): the high 1.50 at 11:00 and 13:00, the low 0.90 at 13:00 and 15:44; 16:05 is regular
        # (bucket 13), 16:20 is after close + 15 min (post)
        opt(A, '2026-10-05', '2026-10-05T13:30', 1.00, 1.10, 0.95, 1.05, 10, 1.02, 3),
        opt(A, '2026-10-05', '2026-10-05T13:59', 1.05, 1.20, 1.05, 1.15, 5, 1.10, 2),
        opt(A, '2026-10-05', '2026-10-05T14:00', 1.15, 1.15, 1.00, 1.00, 20, 1.05, 4),
        opt(A, '2026-10-05', '2026-10-05T15:00', 1.30, 1.50, 1.30, 1.40, 7, 1.40, 1),
        opt(A, '2026-10-05', '2026-10-05T17:00', 1.45, 1.50, 0.90, 0.95, 8, 1.20, 2),
        opt(A, '2026-10-05', '2026-10-05T19:44', 1.00, 1.00, 0.90, 0.92, 4, 0.95, 1),
        opt(A, '2026-10-05', '2026-10-05T19:45', 0.93, 0.95, 0.93, 0.94, 6, 0.94, 2),
        opt(A, '2026-10-05', '2026-10-05T20:05', 0.96, 0.97, 0.96, 0.97, 3, 0.965, 1),
        opt(A, '2026-10-05', '2026-10-05T20:20', 0.99, 0.99, 0.99, 0.99, 2),
        # B (index root): Cboe overnight before the open (pre), 16:10 (regular), 20:30 ET (post, next session's GTH);
        # a Sunday-dated overnight bar (not a session: no row)
        flat(B, '2026-10-04', '2026-10-05T00:15', 11.0, 1),
        flat(B, '2026-10-05', '2026-10-05T07:00', 12.0, 4),
        flat(B, '2026-10-05', '2026-10-05T13:31', 10.0, 1),
        flat(B, '2026-10-05', '2026-10-05T20:10', 9.0, 2),
        flat(B, '2026-10-05', '2026-10-06T00:30', 8.0, 5),
        # C: traded only before the open -> no row
        flat(C, '2026-10-05', '2026-10-05T12:00', 3.0, 1),
        # D on the 2025-11-28 early close (13:00, EST): regular to 13:15, 13:20 is post
        flat(D, '2025-11-28', '2025-11-28T14:35', 2.0, 1),
        flat(D, '2025-11-28', '2025-11-28T17:59', 2.5, 2),
        flat(D, '2025-11-28', '2025-11-28T18:10', 2.2, 3),
        flat(D, '2025-11-28', '2025-11-28T18:20', 2.4, 4),
    ])
    lk.load('stock_bars_1m', [
        stk('AAPL', '2026-10-05', '2026-10-05T13:30', 100, 101, 99, 100.5, 1000, 100.2, 10),
        stk('AAPL', '2026-10-05', '2026-10-05T14:29', 100.5, 102, 100, 101, 500, 101, 5),
        stk('AAPL', '2026-10-05', '2026-10-05T14:30', 101, 101.5, 100.8, 101.2, 300, 101.1, 3),
        stk('AAPL', '2026-10-05', '2026-10-05T19:30', 103, 103.5, 102.5, 103, 200, 103, 2),
        stk('AAPL', '2026-10-05', '2026-10-05T19:59', 103, 104, 103, 103.8, 800, 103.6, 8),
        stk('AAPL', '2025-11-28', '2025-11-28T14:30', 50, 50, 50, 50, 10, 50, 1),
        stk('AAPL', '2025-11-28', '2025-11-28T17:30', 51, 52, 51, 51.5, 20, 51.5, 2),
        stk('AAPL', '2025-11-28', '2025-11-28T17:59', 51.5, 51.6, 51, 51.2, 30, 51.3, 3),
    ])


def rows(lk, table):
    cols = ', '.join(c for c in fields(table) if c != 'derived_at')
    return sorted(lk.db.execute(f'SELECT {cols} FROM lake.{table}').fetchall(), key=str)


def quiet(_msg):
    pass


def test_exact_rows(lake):
    seed(lake)
    res = MG.build_all(lake.db, log=quiet)
    assert {t: (r['mode'], r['months']) for t, r in res.items()} == {
        'option_intraday_daily': ('full', 2), 'stock_bars_1h': ('full', 2)}
    got = {(r[0], str(r[1])): r for r in lake.db.execute('SELECT * FROM lake.option_intraday_daily').fetchall()}
    assert set(got) == {(A, '2026-10-05'), (B, '2026-10-05'), (D, '2025-11-28')}  # no Sunday row, no pre-only C
    a = dict(zip(fields('option_intraday_daily'), got[(A, '2026-10-05')]))
    assert (a['underlying'], str(a['expiration']), a['kind'], a['strike']) == ('SPY', '2026-10-09', 'C', 600.0)
    assert (a['open'], a['high'], a['low'], a['close'], a['volume'], a['trade_count'], a['minutes_traded']) == \
        (1.00, 1.50, 0.90, 0.97, 63, 16, 8)
    assert a['vwap'] == pytest.approx(68.435 / 63)
    assert (a['first_trade_et'], a['last_trade_et'], a['high_et'], a['low_et']) == \
        (T(9, 30), T(16, 5), T(11, 0), T(13, 0))  # first occurrence of a repeated high / low
    assert [(a[f'px_{c}'], a[f'px_{c}_et']) for c in ('1000', '1200', '1400', '1545')] == \
        [(1.15, T(9, 59)), (1.40, T(11, 0)), (0.95, T(13, 0)), (0.92, T(15, 44))]  # last minute STARTING before
    assert a['volume_30m'] == [15, 20, 0, 7, 0, 0, 0, 8, 0, 0, 0, 0, 13]
    assert (a['pre_volume'], a['pre_minutes'], a['post_volume'], a['post_minutes']) == (0, 0, 2, 1)
    assert (a['source_max_retrieved_at'].isoformat(), a['logic_version']) == ('2026-11-01T12:00:00+00:00', 1)

    b = dict(zip(fields('option_intraday_daily'), got[(B, '2026-10-05')]))
    assert (b['open'], b['high'], b['low'], b['close'], b['volume'], b['minutes_traded']) == (10.0, 10.0, 9.0, 9.0, 3, 2)
    assert (b['first_trade_et'], b['last_trade_et'], b['high_et'], b['low_et']) == (T(9, 31), T(16, 10), T(9, 31), T(16, 10))
    assert [b[f'px_{c}'] for c in ('1000', '1200', '1400', '1545')] == [10.0] * 4
    assert b['volume_30m'] == [1] + [0] * 11 + [2]
    assert (b['pre_volume'], b['pre_minutes'], b['post_volume'], b['post_minutes']) == (4, 1, 5, 1)

    d = dict(zip(fields('option_intraday_daily'), got[(D, '2025-11-28')]))
    assert (d['open'], d['high'], d['low'], d['close'], d['volume'], d['last_trade_et'], d['high_et']) == \
        (2.0, 2.5, 2.0, 2.2, 6, T(13, 10), T(12, 59))
    assert [(d[f'px_{c}'], d[f'px_{c}_et']) for c in ('1000', '1200', '1400', '1545')] == \
        [(2.0, T(9, 35)), (2.0, T(9, 35)), (2.2, T(13, 10)), (2.2, T(13, 10))]  # early close: the day's last trade
    assert d['volume_30m'] == [1, 0, 0, 0, 0, 0, 2, 3, 0, 0, 0, 0, 0]
    assert (d['post_volume'], d['post_minutes']) == (4, 1)

    bars = lake.db.execute("""SELECT session_date::VARCHAR, strftime(bar_start AT TIME ZONE 'America/New_York', '%H:%M'),
        strftime(bar_end AT TIME ZONE 'America/New_York', '%H:%M'), open, high, low, close, volume, round(vwap, 4),
        trade_count, minutes_traded FROM lake.stock_bars_1h ORDER BY bar_start""").fetchall()
    assert bars == [
        ('2025-11-28', '09:30', '10:30', 50.0, 50.0, 50.0, 50.0, 10, 50.0, 1, 1),
        ('2025-11-28', '12:30', '13:00', 51.0, 52.0, 51.0, 51.2, 50, 51.38, 5, 2),   # early close: half bar to 13:00
        ('2026-10-05', '09:30', '10:30', 100.0, 102.0, 99.0, 101.0, 1500, 100.4667, 15, 2),
        ('2026-10-05', '10:30', '11:30', 101.0, 101.5, 100.8, 101.2, 300, 101.1, 3, 1),
        ('2026-10-05', '15:30', '16:00', 103.0, 104.0, 102.5, 103.8, 1000, 103.48, 10, 2)]   # half bar to the close
    assert lake.db.execute("SELECT bar_start::VARCHAR FROM lake.stock_bars_1h WHERE session_date = DATE '2026-10-05' "
                           'ORDER BY 1 LIMIT 1').fetchone() == ('2026-10-05 13:30:00+00',)


def test_incremental_after_late_rows_equals_full(lake, monkeypatch):
    seed(lake)
    MG.build_all(lake.db, log=quiet)
    # Late arrivals: a new contract-day in a stored month, a re-delivered key (deleted and reloaded with another
    # price, like collectors.clear_rerun), one more minute for a stored stock day, and an older month loaded later.
    lake.db.execute(f"DELETE FROM lake.option_bars_1m WHERE contract = '{B}' AND session_date = DATE '2026-10-05'")
    lake.load('option_bars_1m', [
        flat(A, '2026-10-06', '2026-10-06T13:45', 1.30, 9, at=T2),
        flat(A, '2026-10-06', '2026-10-06T18:00', 1.10, 1, at=T2),
        flat(B, '2026-10-05', '2026-10-05T07:00', 12.0, 4, at=T2),
        flat(B, '2026-10-05', '2026-10-05T13:31', 11.0, 1, at=T2),
        flat(B, '2026-10-05', '2026-10-05T20:10', 9.0, 2, at=T2),
        flat(B, '2026-10-05', '2026-10-06T00:30', 8.0, 5, at=T2),
        flat(A, '2026-09-30', '2026-09-30T19:00', 0.50, 2, at=T2)])
    lake.load('stock_bars_1m', [stk('AAPL', '2026-10-05', '2026-10-05T13:45', 101, 101, 101, 101, 50, 101, 1, at=T2),
                                stk('AAPL', '2026-09-30', '2026-09-30T13:30', 90, 90, 90, 90, 5, 90, 1, at=T2)])
    monkeypatch.setattr(MG, 'CHUNK_ROWS', 2)  # several arrival-ordered chunks
    res = MG.build_all(lake.db, log=quiet)
    assert {t: r['mode'] for t, r in res.items()} == {'option_intraday_daily': 'incremental', 'stock_bars_1h': 'incremental'}
    assert res['option_intraday_daily']['months'] == res['stock_bars_1h']['months'] == 1   # 2026-09: new month
    # Changed keys only (unchanged ones inside the overlap are skipped); C and the Sunday bar have no summary row,
    # so they are recomputed (to nothing) while they sit in the overlap.
    assert res['option_intraday_daily']['keys'] == 4 and res['stock_bars_1h']['keys'] == 1
    assert not any(r.get('refused') for r in res.values())
    incremental = {t: rows(lake, t) for t in MG.BUILDERS}
    assert lake.db.execute(f"SELECT open, source_max_retrieved_at::VARCHAR FROM lake.option_intraday_daily "
                           f"WHERE contract = '{B}'").fetchall() == [(11.0, '2026-11-07 12:00:00+00')]
    assert lake.db.execute("SELECT volume, minutes_traded FROM lake.stock_bars_1h WHERE symbol = 'AAPL' "
                           "AND bar_start = TIMESTAMPTZ '2026-10-05 13:30:00+00'").fetchone() == (1550, 3)

    # Nothing new: every arrival in the overlap is already summarized and skipped. Only AAPL 2026-10-05, whose minutes
    # came from two loads, is recomputed (identically) while its newest minute sits in the overlap: the scan sees 1
    # of its 6 minutes there, so the count check can't confirm it.
    again = MG.build_all(lake.db, log=quiet)
    assert {t: (r['keys'], r['rows'], r['months']) for t, r in again.items()} == {
        'option_intraday_daily': (0, 0, 0), 'stock_bars_1h': (1, 3, 0)}
    assert incremental == {t: rows(lake, t) for t in MG.BUILDERS}
    assert {r['mode'] for r in MG.build_all(lake.db, full=True, log=quiet).values()} == {'full'}
    assert incremental == {t: rows(lake, t) for t in MG.BUILDERS}


def test_logic_version_rebuilds_and_partial_month_refused(lake, monkeypatch):
    seed(lake)
    MG.build_all(lake.db, log=quiet)
    before = rows(lake, 'option_intraday_daily')
    monkeypatch.setitem(MG.LOGIC_VERSION, 'stock_bars_1h', 2)
    res = MG.build_all(lake.db, log=quiet)
    assert (res['stock_bars_1h']['months'], res['option_intraday_daily']['months']) == (2, 0)
    assert lake.db.execute('SELECT list(DISTINCT logic_version) FROM lake.stock_bars_1h').fetchone() == ([2],)
    # A month whose minutes mostly vanished (a broken or half-deleted source) is not replaced by a full rebuild.
    lake.db.execute(f"DELETE FROM lake.option_bars_1m WHERE contract IN ('{A}', '{B}')")
    res = MG.build_all(lake.db, full=True, tables=['option_intraday_daily'], log=quiet)
    assert res['option_intraday_daily']['refused']
    assert rows(lake, 'option_intraday_daily') == before
