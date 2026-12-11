"""Alpaca stages: assets, corporate actions, daily stock and option bars, contracts, snapshots, calendar, news."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import requests

from .. import collectors
from ..coverage import EASTERN

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


def flatten_actions(body: dict[str, Any]):
    raw = body.get('corporate_actions') or []
    if isinstance(raw, dict):
        # Alpaca groups actions by type key (cash_dividends, forward_splits, ...); records carry no 'type'.
        raw = [dict(r, type=r.get('type') or k) for k, v in raw.items() for r in (v if isinstance(v, list) else [v])]
    return raw


# ---------- Options helpers ----------

# option_contract_observations columns between (contract, observed_at) and retrieved_at
CONTRACT_FIELDS = ('underlying', 'expiration', 'strike', 'kind', 'open_interest', 'open_interest_date',
                   'prior_close', 'prior_close_date', 'status')


def contract_row(x: dict[str, Any], now: str, underlying: str | None = None):
    """One /v2/options/contracts item -> option_contract_observations row: (contract, observed_at, *CONTRACT_FIELDS,
    retrieved_at). Alpaca sends numbers as strings; None and '' are missing. `underlying` stands in for a missing
    underlying_symbol."""
    num = lambda v, f: f(v) if v not in (None, '') else None
    return (x['symbol'], now, x.get('underlying_symbol') or underlying, x.get('expiration_date'),
            num(x.get('strike_price'), float), collectors.option_kind(x.get('type')), num(x.get('open_interest'), int),
            x.get('open_interest_date'), num(x.get('close_price'), float), x.get('close_price_date'),
            x.get('status'), now)


def contract_observations(symbol: str, expiration: str | None, job_key: str, observed_at: str,
                          filters: dict[str, Any] | None = None):
    """{contract: CONTRACT_FIELDS dict} for one underlying and expiration, every page archived raw. Requests go through
    pages() like any Alpaca call (paced, retried, RateLimited). OI/close are dated observations, not historical facts.
    `filters` (chain snapshots) replaces expiration_date and may override underlying_symbols (SPXW -> SPX + root)."""
    out = {}
    # the request the alpaca-py client used to send (GetOptionContractsRequest defaults to status=active)
    params = {'underlying_symbols': symbol, 'expiration_date': expiration, 'status': 'active', 'limit': 10000}
    if filters:
        params = {k: v for k, v in dict(params, **filters).items() if k != 'expiration_date' or v}
    for page in collectors.pages(collectors.TRADE_API + '/v2/options/contracts', params):
        collectors.archive('option_contract_metadata', job_key, page)
        for x in page.get('option_contracts') or []:
            if x.get('symbol'):
                out[x['symbol']] = dict(zip(CONTRACT_FIELDS, contract_row(x, observed_at, symbol)[2:-1]))
    return out


def option_eod_rows(snaps: dict[str, Any], metadata: dict[str, Any], session: str, expiration: str, feed: str,
                    spot: float, collected_at: str, volume_by_contract: dict[str, Any] | None = None):
    """16 strikes nearest spot (both rights) joined with dated contract metrics.

    Returns (options_eod rows, option_contract_observations rows)."""
    strikes = {occ[2] for c in snaps if (occ := collectors.parse_occ(c)) and occ[0] == expiration}
    chosen = set(sorted(strikes, key=lambda s: (abs(s - spot), s))[:16])
    return eod_rows(snaps, metadata, session, feed, collected_at, lambda occ: occ[0] == expiration and occ[2] in chosen,
                    volume_by_contract)


def eod_rows(snaps: dict[str, Any], metadata: dict[str, Any], session: str, feed: str, collected_at: str,
             keep: Callable[[tuple[Any, ...]], bool], volume_by_contract: dict[str, Any] | None = None):
    """options_eod rows for the snapshots whose parsed OCC (expiration, kind, strike) passes keep(), and the
    option_contract_observations rows of every metadata contract. Returns (eod rows, observation rows)."""
    volume_by_contract = volume_by_contract or {}
    observations = [(c, collected_at, *(m[k] for k in CONTRACT_FIELDS), collected_at) for c, m in metadata.items()]
    eod = []
    for contract, snap in snaps.items():
        occ = collectors.parse_occ(contract)
        if not occ or not keep(occ):
            continue
        quote, meta = snap.get('latestQuote') or {}, metadata.get(contract, {})
        eod.append((contract, session, occ[0], occ[2], occ[1], quote.get('bp'), quote.get('ap'), quote.get('t'),
                    snap.get('impliedVolatility'), (snap.get('greeks') or {}).get('delta'),
                    volume_by_contract.get(contract), meta.get('open_interest'), meta.get('open_interest_date'),
                    meta.get('prior_close'), meta.get('prior_close_date'), feed, collected_at))
    return eod, observations


# Chain snapshots (payload 'dte'): Alpaca serves each index root as its own snapshot underlying ('SPXW' returns only
# SPXW contracts, 'SPX' only the AM-settled SPX root), but lists their contracts under underlying 'SPX' with a
# root_symbol. Spot for an index comes from lake.index_prices (the morning job's Yahoo ^GSPC close), not prices.
CHAIN_CONTRACTS = {'SPX': {'underlying_symbols': 'SPX', 'root_symbol': 'SPX'},
                   'SPXW': {'underlying_symbols': 'SPX', 'root_symbol': 'SPXW'}}
INDEX_SPOT = {'SPX': 'SPX', 'SPXW': 'SPX'}  # snapshot underlying -> lake.index_prices.symbol
SPOT_MAX_AGE_DAYS = 7  # a chain's strike band is cut around spot: refuse a close older than this


def snapshot_spot(lake: Lake, sym: str, session: str):
    """(close, trade_date) of the latest close on or before session: raw stock close, or the index close."""
    if sym in INDEX_SPOT:
        return lake.db.execute("""SELECT close, trade_date FROM lake.index_prices WHERE symbol = ? AND trade_date <= ?
                                  ORDER BY trade_date DESC LIMIT 1""", [INDEX_SPOT[sym], session]).fetchone()
    return lake.db.execute("""SELECT close, trade_date FROM lake.prices WHERE symbol = ? AND adjustment = 'raw'
                              AND trade_date <= ? ORDER BY trade_date DESC LIMIT 1""", [sym, session]).fetchone()


# ---------- Stage handlers: (payload, job_key, lake, now) -> rows loaded ----------

def h_identities(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Alpaca assets -> securities (current ticker view) + provider-scoped identities."""
    first_seen = dict(lake.db.execute('SELECT security_id, first_seen_at FROM lake.security_identity').fetchall())
    securities, identities, aliases = [], [], []
    for status in ('inactive', 'active'):  # active last, so it wins when a ticker was reused
        body = collectors.alpaca(collectors.TRADE_API + '/v2/assets', {'asset_class': 'us_equity', 'status': status})
        collectors.archive('identities', f'{key}:{status}', body)
        for x in body:
            if not x.get('id'):
                continue
            sid = f"alpaca:{x['id']}"
            identities.append((sid, None, x['id'], x.get('class') or 'us_equity', x.get('exchange'),
                               x.get('status'), first_seen.get(sid, now), now, now))
            if x.get('symbol'):
                sym = x['symbol'].upper()
                aliases.append((sid, 'ticker', sym, None, None, now, 'alpaca', now))
                securities.append((sym, x['id'], x.get('name'), x.get('exchange'), x.get('status'),
                                   'has_options' in (x.get('attributes') or []), now))
    return (lake.load('securities', securities) + lake.load('security_identity', identities)
            + lake.load('security_identifier_history', aliases))


def h_asset_lookup(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Alpaca /v2/assets/{symbol} one by one for symbols missing from both asset lists -> securities.

    A 404 means Alpaca has no asset for the symbol (a miss, not an error). Symbols already active in
    securities are skipped, and an answer for a different symbol is ignored, so the lists' rows win."""
    symbols = p.get('symbols') or [p['symbol']]
    active = {r[0] for r in lake.db.execute("""SELECT symbol FROM lake.securities WHERE status = 'active'
        AND symbol IN (SELECT unnest(?::VARCHAR[]))""", [symbols]).fetchall()}
    rows, found, misses = [], [], {}
    for sym in symbols:
        if sym in active:
            continue
        try:
            x = collectors.alpaca(collectors.TRADE_API + '/v2/assets/' + quote(sym, safe=''))
        except collectors.RateLimited:
            raise
        except requests.HTTPError as exc:
            misses[sym] = exc.response.status_code if exc.response is not None else str(exc)[:100]
            continue
        found.append(x)
        if (x.get('symbol') or '').upper() != sym or not x.get('id'):
            misses[sym] = f"answered for {x.get('symbol')!r}"
            continue
        rows.append((sym, x['id'], x.get('name'), x.get('exchange'), x.get('status'),
                     'has_options' in (x.get('attributes') or []), now))
    collectors.archive('asset_lookup', key, {'assets': found, 'misses': misses})
    errors = [m for m in misses.values() if m != 404]
    if errors and len(errors) == len(symbols):
        raise RuntimeError(f'all {len(symbols)} lookups failed, e.g. {errors[0]}')
    return lake.load('securities', rows)


def h_actions(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Bronze: every corporate-action record as received -> actions; cash dividends from the same pages ->
    dividend_events. Canonical events (silver.events_alpaca) are built from these by scripts/derive.py."""
    n = 0
    params = {'start': p['start'], 'end': p['end'], 'limit': 1000, 'data_quality': 'all'}
    for body in collectors.pages(collectors.DATA_API + '/v1/corporate-actions', params):
        collectors.archive('actions', key, body)
        n += lake.load('actions', [(x['id'], x.get('symbol'), x.get('type'), x.get('process_date'), json.dumps(x), now)
                                   for x in flatten_actions(body) if x.get('id')])
        n += lake.load('dividend_events', collectors.normalize_dividends(body, now))
    return n


def h_prices(p: dict[str, Any], key: str, lake: Lake, now: str):
    end = collectors.cap_recent_end(p['end']) if p['feed'] == 'sip' else p['end']  # only SIP rejects the last 15 minutes
    # Batched jobs: one request covers many symbols. Alpaca 400s the whole request on one malformed
    # symbol (CUSIP-like placeholders such as 929CNT012 in the inactive asset list), so leave those out.
    symbols = [s for s in p.get('symbols') or [p['symbol']] if ALPACA_STOCK.fullmatch(s)]
    if not symbols:
        return 0
    params = {'symbols': ','.join(symbols), 'timeframe': '1Day', 'start': p['start'], 'end': end,
              'feed': p['feed'], 'adjustment': p['adjustment'], 'limit': 10000}
    rows, final = [], collectors.last_final_session()
    for body in collectors.pages(collectors.DATA_API + '/v2/stocks/bars', params):
        collectors.archive('prices', key, body)
        # A bar for a session that hasn't finished is partial; job_scopes doesn't cover that day either.
        rows += [(s, b['t'][:10], b.get('o'), b.get('h'), b.get('l'), b.get('c'), b.get('v'),
                  p['adjustment'], p['feed'], now)
                 for s, bars in (body.get('bars') or {}).items() for b in bars if b['t'][:10] <= final]
    return lake.load('prices', rows)  # one commit per job, not per page


ALPACA_OCC = re.compile(r'[A-Z]{1,5}\d{6,7}[CP]\d{8}')  # Alpaca's accepted option symbol format
ALPACA_STOCK = re.compile(r'[A-Z]{1,6}(\.[A-Z]{1,3})?')  # every symbol with bars matches (BRK.B, PRPB.U)


def h_option_bars(p: dict[str, Any], key: str, lake: Lake, now: str):
    # Alpaca only serves standard OCC symbols; adjusted contracts (after splits/mergers, e.g. 1KO...)
    # are rejected with a 400 that would sink the whole batch, so leave them out.
    contracts = [x for x in p.get('contracts') or [p['contract']] if ALPACA_OCC.fullmatch(x)]
    if not contracts:
        return 0
    end = collectors.cap_recent_end(p['end'])  # OPRA (every option feed): the last 15 minutes are rejected
    rows, final = [], collectors.last_final_session()
    # One request per ~1,800 contracts (longer lists get a 414), so a short-window job (the daily refresh) can
    # carry 10,000 contracts and still commit once.
    for chunk in collectors.url_chunks(contracts):
        params = {'symbols': ','.join(chunk), 'timeframe': '1Day', 'start': p['start'], 'end': end,
                  'limit': 10000, 'sort': 'asc'}
        for body in collectors.pages(collectors.DATA_API + '/v1beta1/options/bars', params):
            collectors.archive('option_bars', key, body)
            rows += [(c, *collectors.occ_fields(c), b['t'][:10], b.get('o'), b.get('h'), b.get('l'), b.get('c'), b.get('v'),
                      b.get('vw'), b.get('n'), 'historical', now)
                     for c, bars in (body.get('bars') or {}).items() for b in bars
                     if b['t'][:10] <= final]  # unfinished session: partial bar (see h_prices)
    return lake.load('option_bars', rows)  # one commit per job, not per page or request


def h_calendar(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Alpaca market calendar, 1970 to three years out: trading days, early closes, settlement dates."""
    body = collectors.alpaca(collectors.TRADE_API + '/v2/calendar', {'start': '1970-01-01', 'end': f'{date.today().year + 3}-12-31'})
    collectors.archive('calendar', key, body)
    hhmm = lambda s: f'{s[:2]}:{s[2:]}' if s and ':' not in s else s
    return lake.load('trading_calendar', [(d['date'], d['open'], d['close'], d['close'] < '16:00',
                                           hhmm(d.get('session_open')), hhmm(d.get('session_close')),
                                           d.get('settlement_date'), now) for d in body if d.get('date')])


NEWS_START = '2015-01-01'  # earliest Alpaca news


def h_news(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Headlines and summaries for one date window (all symbols). Bodies are left out: they are large
    HTML and the url points at them."""
    params = {'start': f"{p['start']}T00:00:00Z", 'end': f"{p['end']}T23:59:59Z", 'limit': 50, 'sort': 'asc',
              'include_content': 'false'}
    rows = []
    for body in collectors.pages(collectors.DATA_API + '/v1beta1/news', params):
        collectors.archive('news', key, body)
        rows += [(x['id'], x.get('created_at'), x.get('updated_at'), x.get('headline'), x.get('summary') or None,
                  x.get('author') or None, x.get('source'), x.get('url'), ','.join(x.get('symbols') or []), now)
                 for x in body.get('news') or [] if x.get('id') is not None]
    return lake.load('news', rows)


def h_option_contracts(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Every active contract's open interest and prior close, as published that morning (OCC data for the
    previous session). Alpaca keeps no history of these, so this daily pass is the only way to build one.
    Not archived raw: ~150 pages of 10k contracts a day, all of it kept in the table."""
    # expiration_date_lte defaults to next weekend; ask for every listed expiry (LEAPS run ~3 years out)
    params = {'status': 'active', 'limit': 10000, 'expiration_date_lte': f'{date.today().year + 5}-12-31'}
    rows = [contract_row(x, now) for body in collectors.pages(collectors.TRADE_API + '/v2/options/contracts', params)
            for x in body.get('option_contracts') or [] if x.get('symbol')]
    return lake.load('option_contract_observations', rows, append=True)  # observed_at is new every run


def h_option_snapshots(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Indicative quotes, IV and delta for one underlying, taken live in the session (15:00-16:59 ET), with the
    contracts' dated OI and prior close. Two payload forms:
      {'expiration': D}               the 16 strikes nearest spot, both rights, of one expiration (the 8 stocks)
      {'dte': [lo, hi], 'strike_range': [a, b]}   every contract expiring lo..hi calendar days after the session
                                      with a strike within a*spot..b*spot (SPY, SPX, SPXW chains)."""
    sym, session = p['symbol'], p['session']
    eastern = datetime.now(EASTERN)
    if eastern.date().isoformat() != session or not 15 <= eastern.hour <= 16:
        raise RuntimeError('Snapshot jobs must run on their session date, 15:00-16:59 ET; latest quotes are not historical EOD')
    # Off a session (a holiday) the latest quotes are the previous session's: never stamp them with this date.
    if lake.db.execute("""SELECT count(*) > 0 AND count(*) FILTER (WHERE trade_date = ?) = 0
                          FROM lake.trading_calendar""", [session]).fetchone()[0]:
        print(f'{key}: {session} is not a trading session; nothing taken', flush=True)
        return 0
    # Spot is the previous session's close: bars for a session are only stored once it is final.
    spot = snapshot_spot(lake, sym, session)
    if not spot:
        raise ValueError(f'No close for {sym}; ingest {"index_prices" if sym in INDEX_SPOT else "prices"} first')
    spot = float(spot[0]) if 'dte' not in p else _fresh_spot(sym, spot, session)
    params = {'feed': p['feed'], 'limit': 1000}
    if 'dte' in p:
        first = date.fromisoformat(session)
        exp_lo, exp_hi = (str(first + timedelta(days=int(d))) for d in p['dte'])
        k_lo, k_hi = (round(spot * float(k), 2) for k in p['strike_range'])
        params.update(expiration_date_gte=exp_lo, expiration_date_lte=exp_hi, strike_price_gte=k_lo,
                      strike_price_lte=k_hi)
        keep = lambda occ: exp_lo <= occ[0] <= exp_hi and k_lo <= occ[2] <= k_hi  # noqa: E731
        filters = dict(CHAIN_CONTRACTS.get(sym, {}), expiration_date=None, expiration_date_gte=exp_lo,
                       expiration_date_lte=exp_hi, strike_price_gte=k_lo, strike_price_lte=k_hi)
    else:
        exp = p['expiration']
        params['expiration_date'] = exp
        keep, filters = (lambda occ: occ[0] == exp), None
    snaps = {}
    for body in collectors.pages(collectors.DATA_API + f'/v1beta1/options/snapshots/{sym}', params):
        collectors.archive('option_snapshots', key, body)
        snaps.update(body.get('snapshots') or {})
    if 'dte' in p and not snaps:
        raise ValueError(f'no {sym} snapshots expiring {exp_lo}..{exp_hi} with strikes {k_lo}..{k_hi}')
    metadata = contract_observations(sym, p.get('expiration'), key, now, filters)
    # Volume only when a same-session daily bar already exists; never defaulted to zero.
    matching = [c for c in snaps if (occ := collectors.parse_occ(c)) and keep(occ)]
    # The contract range lets DuckLake skip files by min/max (bars are sorted by contract). It comes from the
    # contracts themselves, not sym: OCC roots can differ from the ticker (BRK.B -> BRKB).
    volume = dict(lake.db.execute("""SELECT contract, volume FROM lake.option_bars
        WHERE trade_date = ? AND contract BETWEEN ? AND ? AND contract IN (SELECT unnest(?::VARCHAR[]))""",
        [session, min(matching), max(matching), matching]).fetchall()) if matching else {}
    if 'dte' in p:
        eod, observations = eod_rows(snaps, metadata, session, p['feed'], now, keep, volume)
    else:
        eod, observations = option_eod_rows(snaps, metadata, session, p['expiration'], p['feed'], spot, now, volume)
    lake.load('option_contract_observations', observations)
    return lake.load('options_eod', eod)


def _fresh_spot(sym: str, spot: tuple[Any, ...], session: str):
    close, day = spot
    if (date.fromisoformat(session) - (day if isinstance(day, date) else date.fromisoformat(str(day)))).days \
            > SPOT_MAX_AGE_DAYS:
        raise ValueError(f'{sym}: newest close is from {day}, over {SPOT_MAX_AGE_DAYS} days before {session}; '
                         'refresh prices / index_prices first')
    return float(close)
