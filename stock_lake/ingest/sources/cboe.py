"""Cboe U.S. options market statistics: daily volume, open interest and put/call ratios per product
(bronze lake.cboe_options_daily, one row per trade_date, product, measure, source).

Two stages, one table (both in the `cboe` source group, so one worker writes it):
  cboe_options      Cboe's daily market-statistics JSON (CBOE_DAILY_JSON), one request per session, 2019-10-07 onward
                    (earlier dates answer 403). Windowed: coverage per session window, final sessions only.
  cboe_pc_archive   Cboe's put/call CSV archives (CBOE_PC_FILES): daily volume and P/C ratio per product family,
                    2003-10-17 (archive files) / 2006-11-01 to 2019-10-04, where the daily JSON takes over. One job
                    fetches every file (9 requests); the files are frozen, so it is run by hand once.
Values are stored as received: product names keep Cboe's spelling ('SPX + SPXW' until 2026, then 'SPX + SPXW + SPXO';
'SPX' in spxpc.csv), silver maps them to short keys (contracts.NORMALIZE).
Terms: Cboe publishes these statistics for general information; the lake keeps them for personal research only and
never redistributes them. Requests carry http_get's generic User-Agent and are paced to about one a second.
"""

from __future__ import annotations

import csv
import io
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import requests

from .. import collectors

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

CBOE_DAILY_JSON = 'https://cdn.cboe.com/data/us/options/market_statistics/daily/{}_daily_options'
CBOE_JSON_START = '2019-10-07'  # first session with a daily JSON (2019-10-04 and earlier: 403)
CBOE_PC_CSV = 'https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/{}.csv'
# file -> product as Cboe names it in the daily JSON (spxpc.csv says just 'SPX'). The *archive files are Cboe-only
# volume 2003-10-17..2012-06-07; the others are OCC cleared volume from 2006-11-01, preliminary from 2012-06, to
# 2019-10-04. Before 2012-06-11, INDEX and EQUITY volume include exchange-traded products (ETPs).
CBOE_PC_FILES = {
    'totalpc': 'SUM OF ALL PRODUCTS', 'totalpcarchive': 'SUM OF ALL PRODUCTS',
    'indexpc': 'INDEX OPTIONS', 'indexpcarchive': 'INDEX OPTIONS',
    'equitypc': 'EQUITY OPTIONS', 'equitypcarchive': 'EQUITY OPTIONS',
    'etppc': 'EXCHANGE TRADED PRODUCTS', 'vixpc': 'CBOE VOLATILITY INDEX (VIX)', 'spxpc': 'SPX',
}
# 'X PUT/CALL RATIO' in the JSON's ratios list -> the product block it belongs to (others match by name)
RATIO_PRODUCT = {'TOTAL': 'SUM OF ALL PRODUCTS', 'INDEX': 'INDEX OPTIONS', 'EQUITY': 'EQUITY OPTIONS'}
CBOE_PAUSE = 1.0  # seconds between requests (Cboe's CDN has no published limit; stay polite)
RECENT_DAYS = 5  # a session this recent with no file yet fails the job (retried next run); older ones are logged gaps


def _int(v: Any):
    if v is None:
        return None
    s = str(v).replace(',', '').strip()
    return int(float(s)) if s else None


def _float(v: Any):
    if v is None:
        return None
    s = str(v).replace(',', '').strip()
    return float(s) if s else None


def parse_daily(day: str, doc: dict[str, Any], now: str):
    """One daily JSON -> cboe_options_daily rows: per product block a VOLUME and an OPEN INTEREST row (calls, puts,
    total), the published volume P/C ratio on the VOLUME row; a ratio without a block (XSP) gets a VOLUME row of its
    own with NULL counts. Raises when the document has no product blocks (a layout change must fail the job)."""
    rows: dict[tuple[str, str], list[Any]] = {}
    for product, block in doc.items():
        if product == 'ratios' or not isinstance(block, list):
            continue
        for m in block:
            if isinstance(m, dict) and m.get('name'):
                rows[(product, m['name'])] = [day, product, m['name'], _int(m.get('call')), _int(m.get('put')),
                                              _int(m.get('total')), None, 'daily_json', now]
    if not rows:
        raise ValueError(f'cboe_options {day}: no product blocks in {sorted(doc)[:8]}')
    for r in doc.get('ratios') or []:
        name = str(r.get('name', ''))
        if not name.endswith(' PUT/CALL RATIO'):
            continue
        stem = name[:-len(' PUT/CALL RATIO')]
        product = RATIO_PRODUCT.get(stem, stem)
        row = rows.setdefault((product, 'VOLUME'), [day, product, 'VOLUME', None, None, None, None, 'daily_json', now])
        row[6] = _float(r.get('value'))
    return [tuple(r) for r in rows.values()]


def _col(header: list[str], want: str, avoid: str = 'ratio'):
    hits = [i for i, h in enumerate(header) if want in h and avoid not in h]
    if len(hits) != 1:
        raise ValueError(f'Cboe CSV: no single {want!r} column in {header}')
    return hits[0]


def parse_pc_csv(name: str, text: str, now: str):
    """A put/call CSV (disclaimer lines, then a DATE/Trade_date header; columns differ per file, e.g. vixpc/spxpc
    put the ratio first and puts before calls) -> VOLUME rows for CBOE_PC_FILES[name], source 'csv:<name>'.
    Raises when the header is missing or ambiguous."""
    product, header, rows = CBOE_PC_FILES[name], None, []
    for rec in csv.reader(io.StringIO(text.lstrip('﻿'))):
        cells = [c.strip() for c in rec]
        if not cells or not cells[0]:
            continue
        if cells[0].lower() in ('date', 'trade_date'):
            header = [c.lower() for c in cells]
            ix = (_col(header, 'call'), _col(header, 'put'), _col(header, 'total'), _col(header, 'ratio', avoid='\0'))
            continue
        if header is None:
            continue
        try:
            day = datetime.strptime(cells[0], '%m/%d/%Y').date().isoformat()
        except ValueError:
            continue
        get = lambda i: cells[i] if i < len(cells) else ''  # noqa: E731
        rows.append((day, product, 'VOLUME', _int(get(ix[0])), _int(get(ix[1])), _int(get(ix[2])), _float(get(ix[3])),
                     f'csv:{name}', now))
    if header is None:
        raise ValueError(f'Cboe CSV {name}: no DATE header')
    return rows


def _weekdays(start: str, end: str):
    d, z = date.fromisoformat(start), date.fromisoformat(end)
    while d <= z:
        if d.weekday() < 5:
            yield d.isoformat()
        d += timedelta(days=1)


def h_cboe_options(p: dict[str, Any], key: str, lake: Lake, now: str):
    """The daily JSON for every session in [start, end] (final sessions only, from CBOE_JSON_START). Sessions come
    from lake.trading_calendar (weekdays when it is empty, e.g. a fresh local lake). A 403/404 is a day with no file:
    a holiday, a gap in Cboe's history (logged and skipped), or a session not published yet: one within RECENT_DAYS of
    the window's end fails the job after loading the rest, so coverage stays open and the next run fetches it."""
    start, end = max(p['start'], CBOE_JSON_START), min(p['end'], collectors.last_final_session())
    if start > end:
        return 0
    has_cal = lake.db.execute('SELECT count(*) > 0 FROM lake.trading_calendar').fetchone()[0]
    days = ([r[0].isoformat() for r in lake.db.execute(
        'SELECT trade_date FROM lake.trading_calendar WHERE trade_date BETWEEN ? AND ? ORDER BY 1',
        [start, end]).fetchall()] if has_cal else list(_weekdays(start, end)))
    rows, raw, missing = [], {}, []
    for day in days:
        try:
            r = collectors.http_get(CBOE_DAILY_JSON.format(day), pause=CBOE_PAUSE)
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code not in (403, 404):
                raise
            missing.append(day)
            time.sleep(CBOE_PAUSE)
            continue
        raw[day] = r.json()
        rows += parse_daily(day, raw[day], now)
    if raw:
        collectors.archive('cboe_options', key, raw)
    n = lake.load('cboe_options_daily', rows)
    recent = (date.fromisoformat(end) - timedelta(days=RECENT_DAYS)).isoformat()
    late = [d for d in missing if has_cal and d > recent]
    if missing:
        print(f'cboe_options: no daily file for {len(missing)} of {len(days)} day(s): {", ".join(missing[:10])}',
              flush=True)
    if late:
        raise RuntimeError(f'cboe_options: {", ".join(late)} not published yet ({n} rows loaded); retried next run')
    return n


def h_cboe_pc_archive(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Every CBOE_PC_FILES archive (one request each), whole history; overlapping files keep their own source, the
    gold view picks one per (date, product). Any file failing fails the job: a fixed list."""
    rows, raw = [], {}
    for name in CBOE_PC_FILES:
        text = collectors.http_get(CBOE_PC_CSV.format(name), pause=CBOE_PAUSE).content.decode('latin-1')
        got = parse_pc_csv(name, text, now)
        if not got:
            raise RuntimeError(f'Cboe CSV {name}: no rows')
        raw[name] = text
        rows += got
    collectors.archive('cboe_pc_archive', key, raw)
    return lake.load('cboe_options_daily', rows)
