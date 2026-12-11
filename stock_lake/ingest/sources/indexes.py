"""index_prices: Yahoo index history plus Cboe CSVs for indices Yahoo lacks (VIX1Y, SET)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from .. import collectors

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


INDEX_SYMBOLS = {'VIX': '^VIX', 'VIX3M': '^VIX3M', 'VVIX': '^VVIX', 'VIX9D': '^VIX9D', 'VIX6M': '^VIX6M',
                 'SPX': '^GSPC', 'NDX': '^NDX', 'RUT': '^RUT', 'SKEW': '^SKEW',
                 'DJI': '^DJI', 'OEX': '^OEX', 'MOVE': '^MOVE'}  # lake symbol -> Yahoo symbol
INDEX_START = '2000-01-01'  # Yahoo has ^GSPC from 1927 and ^VIX from 1990; older history is left out on purpose
# Indices Yahoo has no history for: Cboe's own daily CSV (OHLC; VIX1Y bars are flat O=H=L=C until about 2018-03).
# Stored with yahoo_symbol 'cboe:<name>' as the source tag. The URL 307-redirects to cdn-api.cboe.com (requests
# follows it). SET is the SPX special opening quotation (DATE,SET: one value per session, the AM settlement value of
# the standard monthly SPX options on their settlement morning), stored as a flat bar O = H = L = C = SET.
CBOE_INDEX_CSV = 'https://cdn.cboe.com/api/global/us_indices/daily_prices/{}_History.csv'
CBOE_SYMBOLS = {'VIX1Y': 'VIX1Y', 'SET': 'SET'}  # lake symbol -> Cboe index name
# First bar each source has; a window that ends before it may come back empty without failing the job.
INDEX_FIRST = {'VIX3M': '2006-07-17', 'VVIX': '2007-01-03', 'VIX9D': '2011-01-03', 'VIX6M': '2008-01-02',
               'VIX1Y': '2007-01-03', 'SET': '1998-07-09', 'MOVE': '2002-11-12'}


def index_rows(sym: str, ysym: str, frame: Any, start: str, end: str, now: str):
    """Ticker.history frame -> index_prices rows for sessions in [start, end] (exchange local dates)."""
    if frame is None or getattr(frame, 'empty', True):
        return []
    rows = []
    for ts, r in frame.iterrows():
        day = ts.date().isoformat()
        if start <= day <= end:
            rows.append((sym, ysym, day, r.get('Open'), r.get('High'), r.get('Low'), r.get('Close'), r.get('Volume'), now))
    return rows


def cboe_index_rows(sym: str, text: str, start: str, end: str, now: str, name: str | None = None):
    """Cboe daily_prices CSV -> index_prices rows for [start, end]. Two layouts (dates MM/DD/YYYY):
    DATE,OPEN,HIGH,LOW,CLOSE, or DATE,<name> with one value per day (SET), stored as O = H = L = C = value.
    Values are kept as received (silver judges them); volume is NULL. Raises on any other header, so a layout
    change fails the job instead of loading nothing. name is the Cboe index name (default: sym)."""
    import csv
    import io
    reader = csv.reader(io.StringIO(text.lstrip('\ufeff')))
    header = [h.strip().upper() for h in next(reader, [])]
    if header[:5] == ['DATE', 'OPEN', 'HIGH', 'LOW', 'CLOSE']:
        cols = (1, 2, 3, 4)
    elif header == ['DATE', (name or sym).upper()]:
        cols = (1, 1, 1, 1)
    else:
        raise ValueError(f'{sym}: unexpected Cboe CSV header {header[:6]}')
    num = lambda v: float(v) if v.strip() else None  # noqa: E731
    rows = []
    for rec in reader:
        if not rec or not rec[0].strip():
            continue
        day = datetime.strptime(rec[0].strip(), '%m/%d/%Y').date().isoformat()
        if start <= day <= end:
            rows.append((sym, f'cboe:{sym}', day, *(num(rec[i]) for i in cols), None, now))
    return rows


def h_index_prices(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Daily OHLC for the INDEX_SYMBOLS from Yahoo (one Ticker.history request per index) and the CBOE_SYMBOLS from
    Cboe's daily CSV (one http_get each, whole history). Only final sessions are kept (last_final_session, like
    prices); overlapping dates are replaced (lake.load upserts on symbol, trade_date). Any index failing fails the
    job: a fixed list, so a partial load would be covered and leave a silent hole."""
    import yfinance as yf
    start, end = max(p['start'], INDEX_START), min(p['end'], collectors.last_final_session())
    if start > end:
        return 0
    stop = (date.fromisoformat(end) + timedelta(days=1)).isoformat()  # history's end is exclusive

    def check(sym: str, label: str, got: list[Any]):  # yfinance logs, never raises; an empty CSV slice is just as silent
        lo = max(start, INDEX_FIRST.get(sym, INDEX_START))
        if not got and lo <= end and (date.fromisoformat(end) - date.fromisoformat(lo)).days > 10:
            raise RuntimeError(f'{label}: no bars for {lo}..{end}')

    rows, raw = [], {}
    for sym, ysym in INDEX_SYMBOLS.items():
        frame = collectors.yf_call(lambda: yf.Ticker(ysym).history(start=start, end=stop, interval='1d', auto_adjust=False),
                        label='Ticker.history (index)')
        got = index_rows(sym, ysym, frame, start, end, now)
        check(sym, f'{ysym} (Yahoo)', got)
        raw[ysym] = [r[2:8] for r in got]
        rows += got
    for sym, name in CBOE_SYMBOLS.items():
        got = cboe_index_rows(sym, collectors.http_get(CBOE_INDEX_CSV.format(name)).text, start, end, now, name)
        check(sym, f'{name} (Cboe CSV)', got)
        raw[f'cboe:{sym}'] = [r[2:8] for r in got]
        rows += got
    collectors.archive('index_prices', key, {'start': start, 'end': end, 'bars': raw})
    return lake.load('index_prices', rows)
