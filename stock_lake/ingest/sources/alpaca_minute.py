"""Alpaca 1-minute bars: option_bars_1m (OPRA) and stock_bars_1m (SIP)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from .. import collectors
from ..coverage import EASTERN

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


# ---------- Minute bars (stages option_bars_1m, stock_bars_1m; queued by scripts/seed_minute_bars.py) ----------

OPTION_BARS_1M_START = '2024-01-18'  # earliest OPRA minute bar Alpaca serves (the daily stage starts 2024-02-01)
STOCK_BARS_1M_START = '2024-01-01'


def sdk_params(request: Any):
    """alpaca-py request model -> the query params its client sends (TimeFrame -> '1Min', enums by value)."""
    return {k: getattr(v, 'value', v) for k, v in request.to_request_fields().items()}


def minute_window(p: dict[str, Any]):
    """Job window of session dates [start, end] (ET) -> (start, end) as UTC datetimes: ET midnight before start to
    the last second of end in ET, so extended-hours bars stay with their session. The end is capped at the last
    final session and at now-16 min (SIP/OPRA reject the last 15 minutes). None when nothing is final yet."""
    end = min(p['end'], collectors.last_final_session())
    if p['start'] > end:
        return None
    a, b = date.fromisoformat(p['start']), date.fromisoformat(end) + timedelta(days=1)
    start = datetime(a.year, a.month, a.day, tzinfo=EASTERN).astimezone(timezone.utc)
    stop = datetime(b.year, b.month, b.day, tzinfo=EASTERN).astimezone(timezone.utc) - timedelta(seconds=1)
    return start, min(stop, collectors.recent_cutoff())


class MinuteClock:
    """Bar time 'YYYY-MM-DDTHH:MM:SSZ' -> (UTC datetime, ET session date, ET 'HH:MM'), cached: one minute repeats
    across every symbol in a page, and the ET offset is whole hours, so the date is cached per UTC hour."""
    def __init__(self):
        self.ts, self.hour = {}, {}

    def __call__(self, t: str):
        ts = self.ts.get(t)
        if ts is None:
            ts = self.ts[t] = datetime.fromisoformat(t.replace('Z', '+00:00'))
        h = self.hour.get(t[:13])
        if h is None:
            et = ts.astimezone(EASTERN)
            h = self.hour[t[:13]] = (et.date(), et.hour)
        return ts, h[0], f'{h[1]:02d}:{t[14:16]}'


def clear_rerun(lake: Lake, table: str, col: str, ids: list[str], start: str, end: str):
    """Delete rows a re-run job would duplicate. Coverage makes a window's job run once, but a job whose commit
    landed while its queue lease was lost (or the process died before queue.complete) runs again; its rows are
    then removed first. The usual case is one cheap probe (month partition + file min/max on col) that finds
    nothing, and the load is a plain append."""
    where = (f'session_date BETWEEN ? AND ? AND {col} BETWEEN ? AND ? '
             f'AND {col} IN (SELECT unnest(?::VARCHAR[]))')
    args = [start, end, min(ids), max(ids), ids]
    if lake.db.execute(f'SELECT 1 FROM lake.{table} WHERE {where} LIMIT 1', args).fetchone():
        lake.db.execute(f'DELETE FROM lake.{table} WHERE {where}', args)
        print(f'{table}: replaced rows of a re-run job ({len(ids)} ids, {start}..{end})', flush=True)


def h_option_bars_1m(p: dict[str, Any], key: str, lake: Lake, now: str):
    """1-minute option bars for many contracts over one window (only minutes with a trade have a bar).
    Mirrors alpaca-py OptionBarsRequest(timeframe=TimeFrame.Minute) as OptionHistoricalDataClient.get_option_bars
    sends it (many contracts per request, 10k-bar pages; url_chunks() splits lists over ~1,800 contracts, which
    Alpaca rejects with 414), but goes through pages()/http_get so the
    shared pacer, cooldown files, RateLimited deferral and apilog apply. Raw pages are NOT archived (~1 MB per
    10k bars; data/raw would fill the local disk)."""
    import pyarrow as pa
    from alpaca.data.requests import OptionBarsRequest
    from alpaca.data.timeframe import TimeFrame
    from stock_lake.core.lake import typed_batch
    contracts = sorted({x for x in p.get('contracts') or [p['contract']] if collectors.ALPACA_OCC.fullmatch(x)})
    window = minute_window(p)
    if not contracts or not window:
        return 0
    clock, parts = MinuteClock(), []
    for chunk in url_chunks(contracts):
        params = dict(sdk_params(OptionBarsRequest(symbol_or_symbols=chunk, timeframe=TimeFrame.Minute,
                                                   start=window[0], end=window[1])), limit=10000, sort='asc')
        parts += option_minute_pages(params, clock, now, typed_batch)
    clear_rerun(lake, 'option_bars_1m', 'contract', contracts, p['start'], p['end'])
    # keys are new (coverage + clear_rerun), so append; one commit per job
    return lake.load('option_bars_1m', pa.concat_tables(parts) if parts else [], append=True)


MAX_SYMBOLS_CHARS = 40_000  # Alpaca answers 414 Request-URI Too Large above ~64 KB; a comma is sent as %2C


def url_chunks(symbols: Sequence[str]):
    """Split a symbol list so each request's encoded symbols param stays under MAX_SYMBOLS_CHARS (~1,800 OCC symbols)."""
    chunk, size = [], 0
    for sym in symbols:
        if chunk and size + len(sym) + 3 > MAX_SYMBOLS_CHARS:
            yield chunk
            chunk, size = [], 0
        chunk.append(sym)
        size += len(sym) + 3
    if chunk:
        yield chunk


def option_minute_pages(params: dict[str, Any], clock: MinuteClock, now: str, typed_batch: Callable[..., Any]):
    """All pages of one option minute-bar request -> typed Arrow tables (one per page)."""
    parts = []
    for body in collectors.pages(collectors.DATA_API + '/v1beta1/options/bars', params):
        rows = []
        for c, bars in (body.get('bars') or {}).items():
            occ = collectors.occ_fields(c)
            for b in bars:
                ts, session, _ = clock(b['t'])
                rows.append((c, *occ, ts, session, b.get('o'), b.get('h'), b.get('l'), b.get('c'), b.get('v'),
                             b.get('vw'), b.get('n'), 'historical', now))
        parts.append(typed_batch('option_bars_1m', rows))  # Arrow per page: ~10x less memory than row tuples
    return parts


def h_stock_bars_1m(p: dict[str, Any], key: str, lake: Lake, now: str):
    """1-minute SIP stock bars, raw (unadjusted), REGULAR session only (extended-hours bars are dropped at load).
    Mirrors alpaca-py StockBarsRequest(timeframe=TimeFrame.Minute, feed=DataFeed.SIP, adjustment=Adjustment.RAW)
    as StockHistoricalDataClient.get_stock_bars sends it, through pages()/http_get (see h_option_bars_1m). asof is
    left unset, like the daily prices stage: a symbol's bars follow Alpaca's current-ticker mapping (META includes
    FB), so minute and daily rows line up. Not archived raw."""
    import pyarrow as pa
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame
    from stock_lake.core.lake import typed_batch
    symbols = sorted({s for s in p.get('symbols') or [p['symbol']] if collectors.ALPACA_STOCK.fullmatch(s)})
    window = minute_window(p)
    if not symbols or not window:
        return 0
    params = dict(sdk_params(StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Minute,
                                              start=window[0], end=window[1], feed=DataFeed.SIP,
                                              adjustment=Adjustment.RAW)), limit=10000, sort='asc')
    hours = {d: (o, c) for d, o, c in lake.db.execute(
        'SELECT trade_date, open_time, close_time FROM lake.trading_calendar WHERE trade_date BETWEEN ? AND ?',
        [p['start'], p['end']]).fetchall()}

    # REGULAR HOURS ONLY (the user's decision, 2026-11-09): Alpaca has no regular-hours parameter, so the full-day
    # pages are fetched and only bars starting in [open, close) of that session's trading_calendar row are kept
    # (09:30-16:00 ET; 13:00 close on early-close days). Bars of a date with no calendar row are dropped too.
    clock, parts = MinuteClock(), []
    for body in collectors.pages(collectors.DATA_API + '/v2/stocks/bars', params):
        rows = []
        for s, bars in (body.get('bars') or {}).items():
            for b in bars:
                ts, session, hhmm = clock(b['t'])
                oc = hours.get(session)
                if oc and oc[0] <= hhmm < oc[1]:
                    rows.append((s, ts, session, 'regular', b.get('o'), b.get('h'), b.get('l'), b.get('c'),
                                 b.get('v'), b.get('vw'), b.get('n'), 'sip', now))
        parts.append(typed_batch('stock_bars_1m', rows))
    clear_rerun(lake, 'stock_bars_1m', 'symbol', symbols, p['start'], p['end'])
    return lake.load('stock_bars_1m', pa.concat_tables(parts) if parts else [], append=True)
