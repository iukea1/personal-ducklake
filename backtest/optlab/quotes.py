"""Quote-based option data for SPX: Config.quotes = 'optionsdx' (docs/DEBUGGING.md §4v, docs/CLI.md).

QuoteStore wraps the SPX data.Store (underlying, sessions, VIX, rates and dividends stay the Store's own) and answers
the option reads (chains, entry_chains, paths) from lake.optionsdx_spx_quotes, the vendor's 16:00 ET bid/ask
snapshot, 2010-2023 (no 2014, no 2021-01..06; 31 more sessions missing). The engine keeps its rules; what changes:

  - Contract ids are OCC-style, built here: root 'SPX' (AM-settled monthly) or 'SPXW' (PM), the settlement date,
    kind and strike x 1000 (8 digits), e.g. SPXW200320P02500000. `expiration` is the settlement date: the vendor
    dates AM monthlies on their Thursday last trading day until 2016-08, so those settle on the next session's
    morning (the Friday); from 2016-09 the vendor date is the settlement day itself.
  - close (the mark) = mid = (bid + ask) / 2, floored at intrinsic against the snapshot's underlying_last; open, high
    and low are the same number (no intraday range). Selection solves Black-Scholes IV and delta from that mark, as
    Optlab does from a bar close (vendor greeks are not used for selection). Rows need a bid (0 allowed) and ask > 0.
  - volume is the vendor's session volume (NULL -> 0); min_volume applies to it as to bar volume.
  - Settlement (engine): SPXW on the SPX close of the settlement session; AM monthlies on Cboe's SET of the settlement
    morning (am_settle: index_prices symbol 'SET'), the SPX open only when SET is missing (2020-10-16).
  - series: 'both' (default) | 'pm' (SPXW only) | 'am' (the AM monthlies only).
  - ba[(contract, session)] = (bid, ask, vendor IV) for every row paths() read: the engine fills on it (sell at the
    bid, buy at the ask) and reprices with the vendor IV (pm_grid, mark_missing 'model').

Coverage: optlab/coverage.py warns (run JSON `data_warnings`, CLI `WARNING: data coverage`, web banner) when the run's
sessions fall outside the quotes or in a gap of > 5 sessions; the run still goes ahead.

Personal-use license: rows are read in place and never exported or written anywhere (journal rows cite the table and
key only)."""
from __future__ import annotations

import re
import threading
import time

import numpy as np
import pandas as pd

from . import data

SOURCES = ['optionsdx']
SERIES = ['both', 'pm', 'am']
TABLE = 'lake.optionsdx_spx_quotes'
TICKERS = {'SPX'}
FIRST, LAST = '2010-01-04', '2023-12-29'      # the table's quote-date span (QuoteStore.quote_dates() has the exact set)
AM_DATING_CHANGE = '2016-09-01'               # vendor dates AM monthlies on the settlement day from here on
CONTRACT_RE = re.compile(r'^(SPXW?)(\d{6})([CP])(\d{8})$')
_lock = threading.Lock()


def problems(c) -> list[str]:
    """Config.problems() for quotes / quote_series (none when quotes is null and quote_series is valid)."""
    p = []
    if c.quote_series not in SERIES:
        p.append(f"quote_series must be one of: {', '.join(SERIES)}.")
    if c.quotes is None:
        return p
    if c.quotes not in SOURCES:
        return p + [f"quotes must be null or one of: {', '.join(SOURCES)}."]
    if c.ticker not in TICKERS:
        p.append(f"quotes 'optionsdx' has SPX quotes only: set ticker SPX (got {c.ticker}).")
    if c.trigger == 'intraday':
        p.append("quotes are one 16:00 snapshot a day (no high/low): use trigger 'close'.")
    if getattr(c, 'fill_resolution', 'daily') != 'daily':
        p.append("quotes are end-of-day: fill_resolution must be 'daily'.")
    if c.pricing_model != 'bs':
        p.append("quotes: SPX options are European; use pricing_model 'bs'.")
    return p


def contract_id(root: str, settle, kind: str, strike: float) -> str:
    return f'{root}{pd.Timestamp(settle):%y%m%d}{kind}{int(round(float(strike) * 1000)):08d}'


def parse(contract: str) -> tuple[str, pd.Timestamp, str, float] | None:
    """(root, settlement date, kind, strike) of an id built here, or None."""
    m = CONTRACT_RE.match(contract)
    if not m:
        return None
    return m.group(1), pd.Timestamp('20' + m.group(2)), m.group(3), int(m.group(4)) / 1000.0


def is_am(contract: str) -> bool:
    """An AM-settled SPX monthly (root SPX, not SPXW)."""
    return contract.startswith('SPX') and not contract.startswith('SPXW')


def fill_row(row: dict, r) -> str | None:
    """Quote mode: turn select()'s pick row (px = the mark) into a fill at the quote: a short leg sells at the bid, a
    long leg buys at the ask. Keeps the mark (mid) in 'mark', the quote in 'bid' / 'ask' and the vendor IV in
    'iv_vendor'. Returns a skip reason when a short leg has no bid (bid 0 never fills a sell)."""
    bid, ask = float(r.bid), float(r.ask)
    row.update(mark=float(row['px']), bid=bid, ask=ask, iv_vendor=float(r.iv_vendor) if r.iv_vendor == r.iv_vendor
               else np.nan)
    if row['side'] < 0:
        if not bid > 0:
            return f"no bid: {row['contract']} bid 0 (ask {ask:.2f}); a sell at bid 0 doesn't fill"
        row['px'] = bid
    else:
        row['px'] = ask
    return None


def wrap(store, cfg):
    """The store the engine reads for cfg: the QuoteStore over `store` when cfg.quotes is set (one per base Store and
    series, so its memo is shared by sweeps), else the plain Store (unwrapped if a QuoteStore came in)."""
    if store is None:
        return None
    base = store.base if isinstance(store, QuoteStore) else store
    src = getattr(cfg, 'quotes', None)
    if not src:
        return base
    series = getattr(cfg, 'quote_series', 'both')
    if isinstance(store, QuoteStore) and store.series == series:
        return store
    with _lock:
        cache = base.__dict__.setdefault('_quote_stores', {})
        qs = cache.get(series)
        if qs is None:
            qs = cache[series] = QuoteStore(base, series)
    return qs


def _dates_sql(dates) -> str:
    return ','.join(f"DATE '{pd.Timestamp(d).date()}'" for d in dates)


class QuoteStore:
    """A data.Store whose option reads come from lake.optionsdx_spx_quotes (see the module docstring). Everything else
    (underlying, sessions, regime, events, curve, earnings, meta) is the base Store's."""
    quote_mode = 'optionsdx'

    def __init__(self, base, series: str = 'both'):
        self.base, self.series = base, series
        self._memo: dict = {}
        self.ba: dict = {}        # (contract, session) -> (bid, ask, vendor IV)
        self.vol: dict = {}       # (contract, session) -> vendor volume
        self.meta = {**base.meta, 'source': f'{base.meta.get("source", "lake")}; option quotes: {TABLE} '
                                            f'(series {series})'}

    def __getattr__(self, k):     # underlying, sessions, regime, events, iv_rank, earnings, ticker, index, curve ...
        if k in ('base', '_memo', 'ba', 'vol', 'series', 'meta'):
            raise AttributeError(k)
        return getattr(self.base, k)

    @property
    def options_start(self) -> str:
        return FIRST

    def refresh(self, reread: bool = True):
        self.base.refresh(reread)
        self._memo.clear()
        self.ba.clear()
        self.vol.clear()

    def _memoized(self, key, fn):
        hit = self._memo.get(key)
        if hit and time.time() - hit[0] < data.MEMO_TTL:
            return hit[1]
        val = fn()
        self._memo[key] = (time.time(), val)
        return val

    memo = _memoized

    # ------------------------------------------------------------------ SQL
    def _series_sql(self) -> str:
        return {'pm': "AND q.settlement_inferred = 'PM'", 'am': "AND q.settlement_inferred = 'AM'"}.get(self.series, '')

    @staticmethod
    def _base_sql(where: str) -> str:
        """CTE c: quote rows with settlement-date expiration, contract id, dte and the mark (close)."""
        return f"""
            c0 AS (
              SELECT q.quote_date AS trade_date,
                     CASE WHEN q.settlement_inferred = 'AM' AND q.expiration < DATE '{AM_DATING_CHANGE}'
                          THEN s.next_session ELSE q.expiration END AS expiration,
                     q.kind, q.strike, q.bid, q.ask, q.mid, q.iv AS iv_vendor, q.delta AS delta_vendor,
                     coalesce(q.volume, 0) AS volume, q.settlement_inferred AS settle, q.underlying_last
              FROM {TABLE} q JOIN lake.sessions s ON s.trade_date = q.expiration
              WHERE q.bid IS NOT NULL AND q.ask > 0 AND {where}),
            c AS (
              SELECT c0.*, (expiration - trade_date)::INTEGER AS dte,
                     (CASE WHEN settle = 'AM' THEN 'SPX' ELSE 'SPXW' END) || strftime(expiration, '%y%m%d') || kind
                       || lpad(CAST(CAST(round(strike * 1000) AS BIGINT) AS VARCHAR), 8, '0') AS contract,
                     greatest(mid, CASE WHEN kind = 'P' THEN greatest(strike - underlying_last, 0)
                                        ELSE greatest(underlying_last - strike, 0) END) AS close
              FROM c0)"""

    def _chain_where(self, dates, kinds) -> str:
        lo, hi = min(dates), max(dates)
        return (f"q.quote_date BETWEEN DATE '{pd.Timestamp(lo).date()}' AND DATE '{pd.Timestamp(hi).date()}' "
                f"AND q.quote_date IN ({_dates_sql(dates)}) AND q.kind IN ({','.join(f'{chr(39)}{k}{chr(39)}' for k in kinds)}) "
                f'{self._series_sql()}')

    def chains(self, dates: list, dte_min: int, dte_max: int, kinds: list[str], min_volume: int) -> pd.DataFrame:
        """data.Store.chains() from the quotes: every quoted contract on the given sessions with settlement-date DTE in
        [dte_min, dte_max] and vendor volume >= min_volume, plus bid, ask, iv_vendor, delta_vendor, settle."""
        if not dates:
            return pd.DataFrame()
        key = ('chains', tuple(dates), dte_min, dte_max, tuple(kinds), min_volume)
        joins, rate = data.curve_rate_sql('x')
        return self._memoized(key, lambda: data.q(f"""
            WITH {self._base_sql(self._chain_where(dates, kinds))},
            x AS (SELECT * FROM c WHERE dte BETWEEN {int(dte_min)} AND {int(dte_max)} AND volume >= {int(min_volume)})
            SELECT x.trade_date, x.contract, x.expiration, x.kind, x.strike, x.close AS open, x.close AS high,
                   x.close AS low, x.close, x.volume, x.bid, x.ask, x.iv_vendor, x.delta_vendor, x.settle,
                   {rate} AS r_curve
            FROM x{joins}
            ORDER BY trade_date, expiration, kind, strike, contract""").assign(
            trade_date=lambda x: pd.to_datetime(x.trade_date), expiration=lambda x: pd.to_datetime(x.expiration)))

    def entry_chains(self, dates: list, dte_min: int, dte_max: int, kinds: list[str], min_volume: int,
                     target_dte: int, monthly_only: bool) -> pd.DataFrame:
        """data.Store.entry_chains() from the quotes: the same expiry rule in SQL (every kind present, monthly when
        monthly_only, nearest target_dte, the earlier on a tie), S / r / q joined from the base Store's underlying."""
        if not dates:
            return pd.DataFrame()
        kinds = sorted(set(kinds))
        key = ('entry_chains', tuple(dates), dte_min, dte_max, tuple(kinds), min_volume, int(target_dte),
               bool(monthly_only))
        joins, rate = data.curve_rate_sql('x')
        monthly = ('JOIN (SELECT trade_date AS expiration FROM lake.sessions WHERE is_monthly_expiry) m USING (expiration)'
                   if monthly_only else '')
        u = self.underlying[['close', 'r', 'q']].rename(columns={'close': 'S'}).reset_index()

        def load():
            return data.q(f"""
            WITH {self._base_sql(self._chain_where(dates, kinds))},
            c1 AS (SELECT c.*, u.S, u.r, u.q FROM c
                   JOIN (SELECT CAST(trade_date AS DATE) AS trade_date, S, r, q FROM u) u USING (trade_date)
                   WHERE c.dte BETWEEN {int(dte_min)} AND {int(dte_max)} AND c.volume >= {int(min_volume)}),
            e AS (SELECT trade_date, expiration FROM c1 {monthly}
                  GROUP BY trade_date, expiration, dte HAVING count(DISTINCT kind) = {len(kinds)}
                  QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY abs(dte - {int(target_dte)}), expiration) = 1),
            x AS (SELECT c1.*, e.expiration IS NOT NULL AS pre FROM c1 LEFT JOIN e USING (trade_date)
                  WHERE e.expiration IS NULL OR c1.expiration = e.expiration)
            SELECT x.trade_date, x.contract, x.expiration, x.kind, x.strike, x.close AS open, x.close AS high,
                   x.close AS low, x.close, x.volume, x.S, x.r, x.q, x.pre, x.bid, x.ask, x.iv_vendor, x.delta_vendor,
                   x.settle, {rate} AS r_curve
            FROM x{joins}
            ORDER BY trade_date, expiration, kind, strike, contract""", u=u).assign(
                trade_date=lambda x: pd.to_datetime(x.trade_date), expiration=lambda x: pd.to_datetime(x.expiration))
        return self._memoized(key, load)

    def paths(self, contracts: list[str], lo, hi) -> pd.DataFrame:
        """Daily marks of the given contracts from lo to hi (one row per quoted session; a session without a quote has
        no row: the engine carries the last mark). Also fills self.ba / self.vol for the engine's fills."""
        cols = ['contract', 'd', 'open', 'high', 'low', 'close']
        cs = tuple(sorted({c for c in contracts if parse(c) is not None}))
        if not cs:
            return pd.DataFrame(columns=cols)
        lo, hi = pd.Timestamp(lo).date(), pd.Timestamp(hi).date()
        ps = [parse(c) for c in cs]
        strikes = ','.join(sorted({repr(float(p[3])) for p in ps}))
        kinds = ','.join(sorted({f"'{p[2]}'" for p in ps}))

        def load():
            df = data.q(f"""
                WITH {self._base_sql(f"q.quote_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND q.kind IN ({kinds}) "
                                     f'AND q.strike IN ({strikes})')}
                SELECT contract, trade_date AS d, close AS open, close AS high, close AS low, close, bid, ask,
                       iv_vendor, volume
                FROM c WHERE contract IN ({','.join(f"'{c}'" for c in cs)})
                ORDER BY contract, trade_date""").assign(d=lambda x: pd.to_datetime(x.d))
            self.ba.update({(c, d): (float(b), float(a), float(v) if v == v and v is not None else np.nan)
                            for c, d, b, a, v in zip(df.contract, df.d, df.bid, df.ask, df.iv_vendor)})
            self.vol.update({(c, d): float(v) for c, d, v in zip(df.contract, df.d, df.volume)})
            return df
        df = self._memoized(('paths', cs, lo, hi), load)
        if any((c, d) not in self.ba for c, d in zip(df.contract.head(1), df.d.head(1))):   # ba cleared, memo kept
            self.ba.update({(c, d): (float(b), float(a), float(v) if v == v and v is not None else np.nan)
                            for c, d, b, a, v in zip(df.contract, df.d, df.bid, df.ask, df.iv_vendor)})
            self.vol.update({(c, d): float(v) for c, d, v in zip(df.contract, df.d, df.volume)})
        return df[cols]

    def vol_paths(self, contracts: list[str], lo, hi) -> dict:
        """engine._vol_paths() from the quotes: {(contract, session): vendor volume}."""
        df = self.paths(contracts, lo, hi)
        return {(c, d): self.vol.get((c, d), 0.0) for c, d in zip(df.contract, df.d)}

    def quote_dates(self) -> set:
        """Every session with at least one quote row (the source's gaps are the sessions missing from it)."""
        def load():
            d = data.q(f'SELECT DISTINCT quote_date FROM {TABLE}')
            return set(pd.to_datetime(d.quote_date))
        return self._memoized(('quote_dates',), load)

    def last_quote_date(self) -> pd.Timestamp:
        return max(self.quote_dates())

    def set_values(self) -> pd.Series:
        """Cboe's SET (the SPX special opening quotation, the official AM settlement value) by session, from
        lake.silver.index_prices symbol 'SET' (2000-01-04 on; Cboe skips a few sessions, e.g. 2020-10-16)."""
        def load():
            s = data.q("SELECT trade_date, close FROM lake.silver.index_prices WHERE symbol = 'SET' AND close > 0")
            return pd.Series(s.close.astype(float).values, index=pd.to_datetime(s.trade_date)).sort_index()
        return self._memoized(('set_values',), load)

    def am_settle(self, d) -> tuple[float, str, tuple]:
        """The AM settlement value of a monthly settling on the morning of session d: Cboe's SET that session
        (lake.silver.index_prices symbol 'SET'). Without a SET row (2020-10-16) it falls back to SPX's open that
        session; a missing open, or one equal to the prior close to the cent (a stale open print, common in
        2011-2013), falls back to the prior session's close. Returns (value, how, (symbol, session, field)) for
        the journal; how is 'SET' unless it fell back ('open', 'prior close (...)')."""
        d = pd.Timestamp(d)
        sv = self.set_values()
        v = float(sv.get(d, np.nan))
        if v == v:
            return v, 'SET', ('SET', d, 'close')
        u = self.underlying
        o = float(u.open.get(d, np.nan)) if d in u.index else np.nan
        prev = u.close.loc[:d - pd.Timedelta(days=1)]
        pc = float(prev.iloc[-1]) if len(prev) else np.nan
        if o == o and o > 0 and not (pc == pc and abs(o - pc) < 0.005):
            return o, 'open', ('SPX', d, 'open')
        if pc == pc:
            return pc, 'prior close' + (' (open = prior close)' if o == o else ' (no open)'), \
                ('SPX', prev.index[-1], 'close')
        return float(u.close.get(d, np.nan)), 'close (no open, no prior close)', ('SPX', d, 'close')
