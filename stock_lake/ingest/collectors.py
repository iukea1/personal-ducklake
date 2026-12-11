"""Shared ingest plumbing and the stage registry. Each job archives raw source data, then upserts into DuckLake.

Here: settings, paced/retried HTTP (http_get, pages, pace, cooldowns, RateLimited), raw archives, OCC/CIK parsing,
recent-data caps, the Yahoo call wrappers, HANDLERS and handle(). The handlers live in sources/<source>.py and are
re-exported below, so `collectors.<name>` works for all of them."""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import random
import re
import sys
import threading
import tempfile
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

import requests
from dotenv import load_dotenv

from . import apilog
from .apilog import source_of
from .coverage import EASTERN, last_final_session

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

load_dotenv()
ROOT = Path(os.getenv('DATA_DIR', 'data')).resolve()
DATA_API = os.getenv('ALPACA_DATA_URL', 'https://data.alpaca.markets').rstrip('/')
TRADE_API = os.getenv('ALPACA_TRADING_URL', 'https://paper-api.alpaca.markets').rstrip('/')
SEC_DATA = 'https://data.sec.gov'
SEC_ARCHIVES = 'https://www.sec.gov/Archives/edgar/data'
TREASURY_XML = 'https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml'
TREASURY_TENORS = {
    'BC_1MONTH': '1M', 'BC_1_5MONTH': '1.5M', 'BC_2MONTH': '2M', 'BC_3MONTH': '3M',
    'BC_4MONTH': '4M', 'BC_6MONTH': '6M', 'BC_1YEAR': '1Y', 'BC_2YEAR': '2Y',
    'BC_3YEAR': '3Y', 'BC_5YEAR': '5Y', 'BC_7YEAR': '7Y', 'BC_10YEAR': '10Y',
    'BC_20YEAR': '20Y', 'BC_30YEAR': '30Y',
}
INSIDER_FORMS = ('4', '4/A', '5', '5/A')


# ---------- HTTP ----------

def alpaca_headers():
    key, secret = os.getenv('ALPACA_API_KEY', ''), os.getenv('ALPACA_SECRET_KEY', '')
    if not (key and secret):
        raise RuntimeError('Alpaca API keys required')
    return {'APCA-API-KEY-ID': key, 'APCA-API-SECRET-KEY': secret}


def sec_headers():
    agent = os.getenv('SEC_USER_AGENT', '').strip()
    if '@' not in agent:
        raise ValueError('Set SEC_USER_AGENT="MarketResearch you@example.com" (SEC access policy)')
    return {'User-Agent': agent, 'Accept-Encoding': 'gzip, deflate'}


class RateLimited(RuntimeError):
    """Source is throttling us. Workers defer the job without spending one of its attempts."""
    def __init__(self, source: str, wait: float):
        super().__init__(f'{source} rate limited; retry in {wait:.0f}s')
        self.source, self.wait = source, wait


# Cooldowns are shared through files so every worker process backs off together,
# not just the one that got the 429.
COOLDOWN_DIR = ROOT / 'ratelimit'
SEC_BLOCK_SECONDS = 600  # SEC's "Request Rate Threshold Exceeded" block lasts about 10 minutes


def jitter(attempt: int, base: float, cap: float):
    """Full-jitter exponential backoff: uniform(0, min(cap, base * 2**attempt)), at least 1s."""
    return max(1.0, random.uniform(0, min(cap, base * 2 ** attempt)))


def cooldown_until(source: str):
    try:
        return float((COOLDOWN_DIR / source).read_text() or 0)
    except (OSError, ValueError):
        return 0.0


def set_cooldown(source: str, seconds: float):
    until = time.time() + seconds
    if until > cooldown_until(source):
        COOLDOWN_DIR.mkdir(parents=True, exist_ok=True)
        # mkstemp: unique across containers sharing one data/ (PIDs repeat between them)
        fd, name = tempfile.mkstemp(dir=COOLDOWN_DIR, prefix=f'.{source}.')
        with os.fdopen(fd, 'w') as fh:
            fh.write(str(until))
        os.replace(name, COOLDOWN_DIR / source)


def wait_cooldown(source: str):
    left = cooldown_until(source) - time.time()
    if left > 0:
        time.sleep(left + random.uniform(0, 2))  # spread workers out when the window reopens


ALPACA_MAX_RPM = float(os.getenv('ALPACA_MAX_RPM', '195'))  # Alpaca allows 200/min per account, shared by every worker
# Optional cap for THIS process only (e.g. a backfill at 30/min leaves the rest of the account to other workers).
# Never lower ALPACA_MAX_RPM for that: it sets the gap each request reserves in the shared pace file, so a low value
# in one process would slow every other worker too.
ALPACA_PROCESS_RPM = float(os.getenv('ALPACA_PROCESS_RPM', '0'))
_own_pace = {'next': 0.0}
_own_lock = threading.Lock()


def pace(source: str):
    """Space Alpaca requests evenly across every process: each request takes the next free slot, 60/ALPACA_MAX_RPM s
    after the previous one, from data/ratelimit/alpaca.pace (under a file lock). Several workers together then run
    at the account limit without bursting past it; the cooldown files still handle any 429 that gets through.
    With ALPACA_PROCESS_RPM set, this process (all its threads) first waits for its own slot, at most that many a
    minute."""
    if source != 'alpaca' or ALPACA_MAX_RPM <= 0 or 'pytest' in sys.modules:  # tests never take a live worker's slot
        return
    if ALPACA_PROCESS_RPM > 0:
        with _own_lock:
            now = time.time()
            mine = max(now, _own_pace['next'])
            _own_pace['next'] = mine + 60 / ALPACA_PROCESS_RPM
        if mine > now:
            time.sleep(mine - now)
    COOLDOWN_DIR.mkdir(parents=True, exist_ok=True)
    with open(COOLDOWN_DIR / f'{source}.pace', 'a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try:
            nxt = float(f.read() or 0)
        except ValueError:
            nxt = 0.0
        now = time.time()
        slot = max(now, nxt)
        f.seek(0)
        f.truncate()
        f.write(str(slot + 60 / ALPACA_MAX_RPM))
    if slot > now:
        time.sleep(slot - now)


def retry_after(r: requests.Response):
    """Seconds the server asked us to wait: Retry-After, or Alpaca's X-RateLimit-Reset (epoch)."""
    try:
        if r.headers.get('Retry-After'):
            return float(r.headers['Retry-After'])
        if r.headers.get('X-RateLimit-Reset'):
            return max(1.0, float(r.headers['X-RateLimit-Reset']) - time.time())
    except ValueError:
        pass
    return None


RETRY_5XX = (500, 502, 503, 504)  # http_get retries these; bulk.download retries every 5xx


def classify(r: requests.Response, source: str):
    """A response's apilog outcome: 'rate_limit' (429, or SEC's 403 "Request Rate Threshold Exceeded" block),
    'server_error' (5xx), 'http_error' (other 4xx) or 'ok'."""
    code = r.status_code
    if code == 429 or (code == 403 and source == 'sec' and 'rate' in r.text[:2000].lower()):
        return 'rate_limit'
    return 'server_error' if code >= 500 else 'http_error' if code >= 400 else 'ok'


def back_off(r: requests.Response, source: str, wait: float, where: str = ''):
    """After a rate-limit response, pause every worker of `source` through its cooldown file: SEC's 403 block for
    SEC_BLOCK_SECONDS, anything else for `wait` s. Returns the wait."""
    wait = SEC_BLOCK_SECONDS if r.status_code == 403 else wait
    set_cooldown(source, wait)
    print(f'RATE LIMIT {source} ({r.status_code}){where}: backing off {wait:.0f}s', flush=True)
    return wait


def http_get(url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
             pause: float = 0.0, attempts: int = 8, log_items: bool = False):
    """GET with shared, jittered backoff on rate limits; jittered retry on 5xx/network errors.

    Raises RateLimited when the source is still throttling after `attempts`, so the worker
    can defer the job instead of failing it. `pause` throttles after each success.
    Every attempt is logged to data/apilog (apilog.py). With log_items=True the success record
    waits on the response (r.apilog) for apilog.finish() to add the page's item count."""
    headers = headers or {'User-Agent': 'MarketDataArchive/1.0 (research)'}
    source = source_of(url)
    wait = 0.0
    for i in range(attempts):
        wait_cooldown(source)
        pace(source)
        t0 = time.monotonic()
        try:
            r = requests.get(url, params=params, headers=headers, timeout=90)
        except (requests.Timeout, requests.ConnectionError) as exc:
            apilog.record(url, params, t0, outcome='network_error', attempt=i, error=type(exc).__name__)
            if i == attempts - 1:
                raise
            time.sleep(jitter(i, 2, 60))
            continue
        outcome = classify(r, source)
        apilog.record(url, params, t0, r, outcome, attempt=i, defer=log_items and outcome == 'ok')
        if outcome == 'rate_limit':
            wait = back_off(r, source, max(retry_after(r) or 0, jitter(i, 2, 120)))
            continue  # wait_cooldown sleeps at the top of the next attempt
        if r.status_code in RETRY_5XX:
            time.sleep(retry_after(r) or jitter(i, 2, 60))
            continue
        r.raise_for_status()
        # Alpaca tells us how much budget is left; pause everyone before we hit the wall.
        if source == 'alpaca' and r.headers.get('X-RateLimit-Remaining', '').isdigit() \
                and int(r.headers['X-RateLimit-Remaining']) <= 2:
            set_cooldown(source, retry_after(r) or 5)
        if pause:
            time.sleep(pause)
        return r
    if wait:
        apilog.gave_up(source, max(wait, 60), apilog.endpoint(url))
        raise RateLimited(source, max(wait, 60))
    raise RuntimeError(f'retries exhausted: {url}')


YF_PAUSE = float(os.getenv('YF_PAUSE_SECONDS', '1.0'))  # per call, plus up to the same again in jitter


def is_yf_rate_limit(exc: BaseException):
    text = f'{type(exc).__name__} {exc}'
    return 'RateLimit' in text or '429' in text or 'Too Many Requests' in text or 'Rate limited' in text


def yf_call(fn: Callable[[], Any], attempts: int = 6, label: str | None = None):
    """Run a yfinance call with shared jittered backoff when Yahoo throttles us.

    Each call is logged to data/apilog as one Yahoo request (batch_size 1, endpoint = label). The
    yfinance library may make more than one HTTP request inside a call (the cookie/crumb handshake
    on first use, Ticker.info's three requests); the log counts the call, not those."""
    label = label or getattr(fn, '__name__', 'yfinance')
    for i in range(attempts):
        wait_cooldown('yfinance')
        t0 = time.monotonic()
        try:
            out = fn()
            apilog.call('yfinance', label, t0, attempt=i)
            time.sleep(YF_PAUSE + random.uniform(0, YF_PAUSE))  # stay under Yahoo's radar
            return out
        except Exception as exc:
            limited = is_yf_rate_limit(exc)
            apilog.call('yfinance', label, t0, 'rate_limit' if limited else 'error', attempt=i,
                        error=f'{type(exc).__name__}: {exc}')
            if not limited:
                raise
            wait = jitter(i, 15, 600)
            set_cooldown('yfinance', wait)
            print(f'RATE LIMIT yfinance: backing off {wait:.0f}s', flush=True)
    apilog.gave_up('yfinance', 900, label)
    raise RateLimited('yfinance', 900)


def alpaca(url: str, params: dict[str, Any] | None = None):
    r = http_get(url, params, alpaca_headers(), log_items=True)
    body = None
    try:
        body = r.json()
        return body
    finally:
        apilog.finish(r, body)  # the request's log record, with the page's item count


def sec(url: str):
    return http_get(url, headers=sec_headers(), pause=0.15)  # single worker stays under SEC limit


def pages(url: str, params: dict[str, Any] | None = None, token: str | None = None):
    """Every page of an Alpaca list endpoint, following next_page_token (from `token` when resuming)."""
    while True:
        body = alpaca(url, dict(params or {}, **({'page_token': token} if token else {})))
        yield body
        nxt = body.get('next_page_token')
        if not nxt or nxt == token:
            break
        token = nxt


def archive(stage: str, job_key: str, page: Any):
    """Immutable gzipped raw payload, content-addressed so replays don't duplicate."""
    payload = json.dumps(page, sort_keys=True, default=str).encode()
    target = ROOT / 'raw' / stage / date.today().isoformat()
    target.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(job_key.encode()).hexdigest()[:12] + '-' + hashlib.sha256(payload).hexdigest()[:20]
    path = target / f'{name}.json.gz'
    if not path.exists():
        with gzip.open(path, 'wb') as f:
            f.write(payload)
    return path


# ---------- Parsing helpers ----------

def occ_fields(symbol: str):
    """(underlying, expiration, kind 'C'/'P', strike) from an OCC symbol; Nones if it doesn't parse."""
    m = re.fullmatch(r'(.+?)(\d{6})([CP])(\d{8})', symbol)
    if not m:
        return None, None, None, None
    return m[1], datetime.strptime(m[2], '%y%m%d').date().isoformat(), m[3], int(m[4]) / 1000


def parse_occ(symbol: str):
    """(expiration, kind, strike) from an OCC symbol; None if it doesn't parse."""
    fields = occ_fields(symbol)
    return fields[1:] if fields[0] else None


def option_kind(alpaca_type: Any):
    """Alpaca contract type 'call'/'put' -> 'C'/'P', the form option_bars and options_eod use."""
    return {'call': 'C', 'put': 'P'}.get(str(alpaca_type).lower(), alpaca_type) if alpaca_type else None


def cik10(cik: str | int):
    return str(int(str(cik).replace('CIK', ''))).zfill(10)


def local(tag: str):
    return tag.rsplit('}', 1)[-1].upper()


def recent_cutoff():
    """now - 16 min (UTC): on our plan SIP and OPRA reject request windows ending in the last 15 minutes."""
    return datetime.now(timezone.utc) - timedelta(minutes=16)


def cap_recent_end(end: str):
    """Cap a request end ('YYYY-MM-DD' or a timestamp) at recent_cutoff().

    Alpaca reads a date-only end as the end of that day in New York, so a date counts as recent from its ET
    start: comparing with the UTC date let a 20:46 ET Sunday seed (end = that Sunday, already past in UTC)
    through uncapped, and every SIP/OPRA request got 403 'recent SIP data' (2026-11-29)."""
    recent = recent_cutoff()
    capped = recent.strftime('%Y-%m-%dT%H:%M:%SZ')
    if len(end) == 10:
        return capped if end >= recent.astimezone(EASTERN).date().isoformat() else end
    ts = datetime.fromisoformat(end.replace('Z', '+00:00'))
    return capped if (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)) > recent else end


def yf_batch(p: dict[str, Any], key: str, stage: str, fetch: Callable[[str], list[Any]]):
    """Run fetch(symbol) -> rows for each symbol in the job. A symbol Yahoo doesn't know is
    recorded as a miss; a whole-batch failure only happens when every symbol fails.
    RateLimited propagates so the worker defers the job."""
    symbols = p.get('symbols') or [p['symbol']]
    rows, misses = [], {}
    for sym in symbols:
        try:
            rows += fetch(sym)
        except RateLimited:
            raise
        except Exception as exc:
            misses[sym] = f'{type(exc).__name__}: {exc}'[:200]
    archive(stage, key, {'symbols': symbols, 'rows': len(rows), 'misses': misses})
    if misses and len(misses) == len(symbols):
        raise RuntimeError(f'all {len(symbols)} symbols failed, e.g. {next(iter(misses.items()))}')
    return rows


YF_SUMMARY = 'https://query2.finance.yahoo.com/v10/finance/quoteSummary/'


def yf_ticker(sym: str):
    """Lake symbol -> Yahoo symbol. Yahoo writes share classes with a dash (BRK-B); asked for BRK.B it returns an
    empty result, so all ~511 dotted symbols silently got no Yahoo data. Rows keep the lake symbol."""
    return sym.replace('.', '-')


def yf_summary(sym: str, modules: str):
    """One Yahoo quoteSummary request for several modules -> {module: data}. Uses yfinance's client
    for Yahoo's cookie/crumb handshake (ImportError/AttributeError if that internal API moves)."""
    from yfinance.data import YfData
    r = YfData().get(YF_SUMMARY + yf_ticker(sym), params={'modules': modules})
    if r.status_code == 429:
        raise RuntimeError('Too Many Requests')  # yf_call backs off
    if r.status_code == 404:
        raise LookupError(f'Quote not found for symbol: {sym}')
    r.raise_for_status()
    return ((r.json().get('quoteSummary') or {}).get('result') or [{}])[0]


# S&P 500 list sanity bounds (sources/wikipedia.py; kept here so tests can patch collectors.SP500_*)
SP500_MIN_MEMBERS, SP500_MAX_MEMBERS, SP500_MIN_CHANGES = 480, 520, 300  # sanity bounds: outside them = layout change


# ---------- Stage handlers by source (stock_lake/ingest/sources/) ----------
# Re-exported so collectors.<name> keeps working; the sources reach shared plumbing (and anything a test
# monkeypatches) through `collectors.<name>`, so patching collectors.<name> still reaches every handler.
from .sources.alpaca import (  # noqa: E402
    ALPACA_OCC, ALPACA_STOCK, CONTRACT_FIELDS, NEWS_START, contract_observations, contract_row, flatten_actions,
    h_actions, h_asset_lookup, h_calendar, h_identities, h_news, h_option_bars, h_option_contracts,
    h_option_snapshots, h_prices, option_eod_rows)
from .sources.alpaca_minute import (  # noqa: E402
    MAX_SYMBOLS_CHARS, MinuteClock, OPTION_BARS_1M_START, STOCK_BARS_1M_START, clear_rerun, h_option_bars_1m,
    h_stock_bars_1m, minute_window, option_minute_pages, sdk_params, url_chunks)
from .sources.sec import (  # noqa: E402
    _xmlval, h_insider_filings, h_sec_filings, h_sec_financials, h_sec_tickers, normalize_companyfacts,
    normalize_submissions, parse_ownership_xml)
from .sources.treasury import (  # noqa: E402
    h_treasury, parse_treasury)
from .sources.yahoo import (  # noqa: E402
    ANALYST_MODULES, ANALYST_TABLES, FUND_MODULES, YF_ACTION_COLUMNS, analyst_rows, fund_rows, h_analysts,
    h_dividends, h_earnings, h_fund_profiles, h_profiles, normalize_dividends, normalize_earnings,
    yahoo_action_rows, yf_epoch_date, yf_profile, yf_raw, yf_whole)
from .sources.indexes import (  # noqa: E402
    CBOE_INDEX_CSV, CBOE_SYMBOLS, INDEX_FIRST, INDEX_START, INDEX_SYMBOLS, cboe_index_rows, h_index_prices,
    index_rows)
from .sources.cboe import (  # noqa: E402
    CBOE_DAILY_JSON, CBOE_JSON_START, CBOE_PC_CSV, CBOE_PC_FILES, h_cboe_options, h_cboe_pc_archive, parse_daily,
    parse_pc_csv)
from .sources.french import (  # noqa: E402
    FF_FILES, FRENCH_URL, h_ff_factors, parse_french_csv, zip_text)
from .sources.wikipedia import (  # noqa: E402
    WIKI_SP500, WIKI_SP500_CHANGES, WIKI_USER_AGENT, _wiki_date, h_sp500, html_table, parse_sp500_changes,
    parse_sp500_constituents)


HANDLERS = {
    'index_prices': h_index_prices, 'sp500': h_sp500,
    'identities': h_identities, 'asset_lookup': h_asset_lookup, 'sec_tickers': h_sec_tickers, 'sec_financials': h_sec_financials,
    'sec_filings': h_sec_filings, 'insider_filings': h_insider_filings, 'actions': h_actions,
    'treasury': h_treasury, 'prices': h_prices, 'option_bars': h_option_bars,
    'option_snapshots': h_option_snapshots, 'profiles': h_profiles, 'dividends': h_dividends,
    'earnings': h_earnings, 'calendar': h_calendar, 'news': h_news, 'option_contracts': h_option_contracts,
    'analysts': h_analysts, 'fund_profiles': h_fund_profiles,
    'option_bars_1m': h_option_bars_1m, 'stock_bars_1m': h_stock_bars_1m,
    'cboe_options': h_cboe_options, 'cboe_pc_archive': h_cboe_pc_archive,
    'ff_factors': h_ff_factors,
}


def handle(stage: str, payload: dict[str, Any], job_key: str, lake: Lake, now: str):
    if stage not in HANDLERS:  # bulk.py builds on this module, so register it lazily
        from .bulk import BULK_HANDLERS
        HANDLERS.update(BULK_HANDLERS)
    if stage not in HANDLERS:
        raise ValueError(f'unknown or retired stage {stage}')
    apilog.STAGE = apilog.LOCAL.stage = stage  # tags this job's request log records (LOCAL: per worker thread)
    try:
        return HANDLERS[stage](payload, job_key, lake, now)
    finally:
        apilog.STAGE = apilog.LOCAL.stage = None
