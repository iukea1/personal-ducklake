"""Lake reads for the options backtester: every query runs in place on the stock-lake DuckLake (READ_ONLY).

One DuckDB connection (lakeread.connect) is shared by the app; each query takes its own cursor. Option
bars are filtered on a contract range ('SPY0' <= contract < 'SPY:') as well as the ticker: option_bars is
stored sorted by contract (lake.SORTED_BY) and OCC symbols start with the root, so DuckLake's per-file
min/max stats skip every other underlying's files (a ticker-only filter scans all ~183M rows).

The first query on a new connection loads catalog and Parquet metadata (~15 s); after that a chain
query takes ~1-2 s. Results are memoized per Store for MEMO_TTL seconds, so parameter sweeps re-query
nothing; Store.refresh() drops them. Each Store records DuckLake's current_snapshot() id.
"""
from __future__ import annotations

import re
import threading
import time

import numpy as np
import pandas as pd

TICKER_RE = re.compile(r'^[A-Z][A-Z0-9.\-]{0,9}$')
INDEX_ROOTS = {'SPX': ['SPX', 'SPXW'], 'NDX': ['NDX', 'NDXP'], 'RUT': ['RUT', 'RUTW'], 'VIX': ['VIX', 'VIXW']}
OPTIONS_START = '2024-02-01'   # first option_bars session in the lake
MEMO_TTL = 900
# Index underlyings: no prices_adjusted rows. The underlying is lake.silver.index_prices; q is the proxy ETF's
# trailing-12-month dividend yield; close_tr (the benchmark) is the index price plus that yield accrued daily.
INDEX_UNDERLYINGS = {
    'SPX': {'name': 'S&P 500 Index (SPX/SPXW options)', 'options_start': '2026-01-30', 'q_proxy': 'SPY',
            'note': 'SPX/SPXW options are cash-settled and European. Full option chains from 2026-01-30 '
                    '(earlier bars are sparse); SPX IV rank needs 252 sessions, so it is missing before 2027. '
                    'Underlying: silver.index_prices; q = SPY trailing dividend yield; benchmark = SPX price '
                    'plus that yield accrued daily.'},
}
EVENT_KINDS = ('FOMC', 'CPI', 'NFP')
REGIME_COLS = ['vix', 'vix3m', 'vix9d', 'vvix', 'skew', 'spx', 'ndx', 'rut', 'vix_term', 'vix_contango',
               'vix_pct_252', 'spx_ret', 'spx_rv20', 'spx_rv60', 'spx_sma200', 'spx_vs_sma200', 'spx_drawdown', 'vrp20']

_con, _lock = None, threading.Lock()


def connection():
    """The shared READ_ONLY lake connection (created once per process)."""
    global _con
    with _lock:
        if _con is None:
            import lakeread
            _con = lakeread.connect()
            for s in ('SET enable_http_metadata_cache = true', 'SET parquet_metadata_cache = true'):
                try:
                    _con.execute(s)
                except Exception:  # noqa: BLE001 - setting names vary across DuckDB versions
                    pass
        return _con


def q(sql: str, **frames) -> pd.DataFrame:
    """Run one query on its own cursor. `frames` are pandas frames registered on that cursor under their keyword
    names (visible to this query only), e.g. q('SELECT ... FROM lake.x JOIN u ...', u=df)."""
    cur = connection().cursor()
    try:
        for name, df in frames.items():
            cur.register(name, df)
        return cur.execute(sql).df()
    finally:
        cur.close()


_gmemo: dict = {}


def _gmemoized(key, fn):
    """Process-wide memo (MEMO_TTL) for reads that don't belong to one ticker's Store."""
    hit = _gmemo.get(key)
    if hit and time.time() - hit[0] < MEMO_TTL:
        return hit[1]
    val = fn()
    _gmemo[key] = (time.time(), val)
    return val


def current_snapshot() -> int:
    return int(q('FROM lake.current_snapshot()').iloc[0, 0])


def sessions() -> pd.DataFrame:
    """lake.sessions (same frame as Store.sessions)."""
    def load():
        s = q("""SELECT trade_date, session_index, prev_session, next_session, is_monthly_expiry
                 FROM lake.sessions ORDER BY trade_date""")
        for c in ('trade_date', 'prev_session', 'next_session'):
            s[c] = pd.to_datetime(s[c])
        return s
    return _gmemoized(('sessions',), load)


def equity_prices(symbols, start) -> dict:
    """Traded closes for N symbols from two weeks before `start` to the newest session, in one query.

    Returns {'close_tr', 'close', 'close_adj', 'div'}: wide frames (trade_date x symbol, NaN where a symbol didn't
    trade), 'first'/'last': each symbol's first/last traded date in that range (missing = no prices), and
    'data_last': the newest date in the result.

    close_adj is split-adjusted only (dividends not reinvested). div is the cash paid per close_adj share on that
    session (its ex-date), backed out of the total-return series in SQL so that holding close_adj shares plus
    `div` cash equals holding close_tr exactly: div_t = close_adj_{t-1} x close_tr_t / close_tr_{t-1} - close_adj_t
    (over consecutive traded rows; float noise below 1e-9 x price and negative residues are 0). It therefore also
    carries cash-equivalent spin-off distributions that close_tr reinvests."""
    syms = tuple(sorted({s.strip().upper() for s in symbols}))
    bad = [s for s in syms if not TICKER_RE.match(s)]
    if bad:
        raise ValueError(f'bad symbol(s): {", ".join(bad)}')
    lo = (pd.Timestamp(start) - pd.Timedelta(days=14)).date()

    def load():
        df = q(f"""SELECT symbol, trade_date, close, close_tr, close_adj,
                          lag(close_adj) OVER w * close_tr / lag(close_tr) OVER w - close_adj AS x,
                          CASE WHEN x > 1e-9 * close_adj THEN x ELSE 0 END AS div
                   FROM lake.prices_adjusted
                   WHERE symbol IN ({','.join(f"'{s}'" for s in syms)}) AND trade_date >= DATE '{lo}'
                     AND traded AND close > 0 AND close_tr > 0 AND close_adj > 0
                   WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)""")
        df['trade_date'] = pd.to_datetime(df.trade_date)
        wide = {c: df.pivot_table(index='trade_date', columns='symbol', values=c, aggfunc='last')
                .reindex(columns=list(syms)).sort_index() for c in ('close_tr', 'close', 'close_adj', 'div')}
        g = df.groupby('symbol').trade_date
        return {**wide, 'first': g.min(), 'last': g.max(),
                'data_last': df.trade_date.max() if len(df) else pd.NaT}
    return _gmemoized(('equity', syms, lo), load)


# lake.rates_daily (gold view, one row per session from 1990, fractions) in long form: (trade_date, days, r) for the
# published tenors up to 5Y. UNPIVOT drops NULL tenors (2M before 2018-10-16, 4M before 2022-10-19, ...).
CURVE_SQL = """(SELECT trade_date, days::INTEGER AS days, r FROM (UNPIVOT (
      SELECT trade_date, r_1m AS "30", r_2m AS "61", r_3m AS "91", r_4m AS "122", r_6m AS "182", r_1y AS "365",
             r_2y AS "730", r_3y AS "1095", r_5y AS "1826" FROM lake.rates_daily)
    ON COLUMNS(* EXCLUDE trade_date) INTO NAME days VALUE r))"""


def curve_rate_sql(t: str) -> tuple[str, str]:
    """SQL joins + expression for the Treasury rate matched to each row's days to expiry: two ASOF joins pick the
    published tenors just below and above `{t}.dte` on `{t}.trade_date`, then interpolate linearly (flat beyond
    the ends). Returns (joins, expression)."""
    joins = (f" ASOF LEFT JOIN {CURVE_SQL} lo ON lo.trade_date = {t}.trade_date AND lo.days <= {t}.dte"
             f" ASOF LEFT JOIN {CURVE_SQL} hi ON hi.trade_date = {t}.trade_date AND hi.days >= {t}.dte")
    expr = ("CASE WHEN hi.days IS NULL THEN lo.r WHEN lo.days IS NULL OR hi.days = lo.days THEN hi.r "
            f"ELSE lo.r + (hi.r - lo.r) * ({t}.dte - lo.days) / (hi.days - lo.days) END")
    return joins, expr


def fund_fees(syms) -> dict:
    """{symbol: annual expense ratio (fraction)} from the latest lake.silver.fund_profiles snapshot (Yahoo). Only
    funds Yahoo profiles have a row; stocks and not-yet-fetched funds are absent."""
    syms = tuple(sorted(set(syms)))
    if not syms:
        return {}
    def load():
        f = q(f"""SELECT symbol, expense_ratio FROM lake.silver.fund_profiles
                  WHERE symbol IN ({','.join(f"'{s}'" for s in syms)}) AND expense_ratio IS NOT NULL
                  QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY observed_at DESC) = 1""")
        return dict(zip(f.symbol, f.expense_ratio.astype(float)))
    return _gmemoized(('fund_fees', syms), load)


# SEC SIC code ranges -> a coarse Yahoo-style sector, for names Yahoo has no profile for (mostly delisted: CELG, ATVI).
# First match wins, so the narrow ranges come before the broad ones.
SIC_SECTORS = [
    (1300, 1399, 'Energy'), (1000, 1499, 'Basic Materials'), (100, 999, 'Consumer Defensive'),
    (1500, 1799, 'Industrials'), (2000, 2199, 'Consumer Defensive'), (2200, 2399, 'Consumer Cyclical'),
    (2700, 2799, 'Communication Services'), (2400, 2699, 'Basic Materials'), (2830, 2836, 'Healthcare'),
    (2840, 2844, 'Consumer Defensive'), (2800, 2899, 'Basic Materials'), (2900, 2999, 'Energy'),
    (3000, 3399, 'Basic Materials'), (3570, 3579, 'Technology'), (3400, 3599, 'Industrials'),
    (3600, 3699, 'Technology'), (3710, 3716, 'Consumer Cyclical'), (3700, 3799, 'Industrials'),
    (3840, 3859, 'Healthcare'), (3800, 3839, 'Technology'), (3860, 3899, 'Industrials'),
    (3900, 3999, 'Consumer Cyclical'), (4800, 4899, 'Communication Services'), (4900, 4999, 'Utilities'),
    (4000, 4799, 'Industrials'), (5000, 5199, 'Industrials'), (5400, 5499, 'Consumer Defensive'),
    (5200, 5999, 'Consumer Cyclical'), (6798, 6798, 'Real Estate'), (6500, 6553, 'Real Estate'),
    (6000, 6799, 'Financial Services'), (7370, 7379, 'Technology'), (7800, 7899, 'Communication Services'),
    (7300, 7399, 'Industrials'), (7000, 7999, 'Consumer Cyclical'), (8000, 8099, 'Healthcare'),
    (8200, 8299, 'Consumer Defensive'), (8700, 8799, 'Industrials'),
]


def sic_sector(sic) -> str | None:
    try:
        n = int(str(sic).strip())
    except (TypeError, ValueError):
        return None
    return next((s for lo, hi, s in SIC_SECTORS if lo <= n <= hi), None)


def sectors(syms) -> dict:
    """{symbol: (sector, source)} for max_sector_exposure. Source 'yahoo': lake.security_master.sector (Yahoo
    profile); 'sic NNNN': no Yahoo sector, the issuer CIK's latest lake.silver.sec_entities.sic mapped by SIC_SECTORS;
    'none': neither, so the name is its own sector 'Unknown:<SYM>' (unknowns are never lumped together). Current
    classification; sector_history() / sector_as_of() add the dated evidence (and the fallback to this)."""
    syms = tuple(sorted(set(syms)))
    if not syms:
        return {}
    def load():
        # symbols come from configs (the web app's requests): pass them as a registered frame, never as SQL text
        f = q("""SELECT m.symbol, nullif(trim(m.sector), '') AS sector, e.sic FROM lake.security_master m
                  LEFT JOIN (SELECT issuer_cik, sic FROM lake.silver.sec_entities WHERE sic IS NOT NULL
                             QUALIFY row_number() OVER (PARTITION BY issuer_cik ORDER BY retrieved_at DESC) = 1) e
                    ON e.issuer_cik = m.issuer_cik
                  WHERE m.symbol IN (SELECT symbol FROM want_syms)""",
              want_syms=pd.DataFrame({'symbol': list(syms)}))
        got = {r.symbol: (r.sector, r.sic) for r in f.itertuples()}
        out = {}
        for s in syms:
            sec, sic = got.get(s, (None, None))
            if isinstance(sec, str) and sec:
                out[s] = (sec, 'yahoo')
            elif sic_sector(sic):
                out[s] = (sic_sector(sic), f'sic {int(str(sic).strip())}')
            else:
                out[s] = (f'Unknown:{s}', 'none')
        return out
    return _gmemoized(('sectors', syms), load)


NO_HISTORY = 'current (no history)'


def sector_history(syms) -> dict:
    """Point-in-time sector evidence for max_sector_exposure: {symbol: {'current': (sector, source) as sectors(),
    'dated': [(valid_from Timestamp, sector, source), ...] oldest first}}.

    Dated evidence = every stored observation of the CURRENT value's scheme with its load time (retrieved_at): an
    observation is evidence for sessions on or after the day it was fetched, never before. Yahoo labels come from
    lake.silver.profiles rows, SEC SIC codes from lake.silver.sec_entities rows of the symbol's issuer CIK (mapped by
    SIC_SECTORS). One scheme per symbol (the one sectors() picked), so a symbol never flips between Yahoo's and the
    coarse SIC map at an evidence date.

    What the lake keeps (checked 2026-11-09): both tables hold ONE row per key, overwritten on every load (profiles:
    one per symbol; sec_entities: one per CIK from the nightly submissions.zip), retrieved 2026-11 only; companyfacts
    carries no SIC (dei has only shares outstanding and public float); DuckLake snapshots are expired within hours.
    So every backtest session falls before the first observation and sector_as_of() falls back to the current value,
    marked NO_HISTORY. The code takes more rows per key as they appear."""
    syms = tuple(sorted(set(syms)))
    if not syms:
        return {}
    cur = sectors(syms)

    def load():
        y = q("""SELECT symbol, nullif(trim(sector), '') AS sector, retrieved_at FROM lake.silver.profiles
                 WHERE symbol IN (SELECT symbol FROM want_syms) AND nullif(trim(sector), '') IS NOT NULL""",
              want_syms=pd.DataFrame({'symbol': list(syms)}))
        s = q("""SELECT m.symbol, e.sic, e.retrieved_at FROM lake.security_master m
                 JOIN lake.silver.sec_entities e ON e.issuer_cik = m.issuer_cik
                 WHERE m.symbol IN (SELECT symbol FROM want_syms) AND e.sic IS NOT NULL""",
              want_syms=pd.DataFrame({'symbol': list(syms)}))
        out = {}
        for sym in syms:
            sec, src = cur.get(sym, (f'Unknown:{sym}', 'none'))
            dated = []
            if src == 'yahoo':
                dated = [(pd.Timestamp(r.retrieved_at).tz_localize(None).normalize(), r.sector, 'yahoo')
                         for r in y[y.symbol == sym].itertuples() if pd.notna(r.retrieved_at)]
            elif src.startswith('sic'):
                dated = [(pd.Timestamp(r.retrieved_at).tz_localize(None).normalize(), sic_sector(r.sic),
                          f'sic {int(str(r.sic).strip())}')
                         for r in s[s.symbol == sym].itertuples() if pd.notna(r.retrieved_at) and sic_sector(r.sic)]
            out[sym] = {'current': (sec, src), 'dated': sorted(dated, key=lambda x: x[0])}
        return out
    return _gmemoized(('sector_history', syms), load)


def sector_as_of(hist: dict, sym: str, d) -> tuple[str, str, pd.Timestamp | None]:
    """(sector, source, evidence date) of sym on session d from sector_history(): the latest dated observation on or
    before d; else the current value with source '<source>: current (no history)' and evidence date None; a symbol
    with no sector at all is its own 'Unknown:<SYM>' (source 'none')."""
    h = hist.get(sym)
    if h is None:
        return f'Unknown:{sym}', 'none', None
    d = pd.Timestamp(d)
    best = None
    for t, sec, src in h['dated']:
        if t <= d:
            best = (sec, f'{src} as of {t.date()}', t)
    if best is not None:
        return best
    sec, src = h['current']
    return sec, (src if src == 'none' else f'{src}: {NO_HISTORY}'), None


def rates() -> pd.Series:
    """Short rate (decimal) by session: lake.rates_daily.short_rate, the 1M par Treasury yield or the 3M before
    2001-07-31 (when Treasury first published a 1M). Cash interest, margin loans and the money market use it."""
    def load():
        r = q("SELECT trade_date, short_rate FROM lake.rates_daily ORDER BY 1")
        return pd.Series(r.short_rate.to_numpy(float), index=pd.to_datetime(r.trade_date)).dropna()
    return _gmemoized(('rates',), load)


def curve() -> dict:
    """The yield curve per session for marking open options at their own expiry's rate:
    {trade_date: (days array, rate array)}, tenors up to 5Y. ~9k sessions x <= 9 tenors, loaded once."""
    def load():
        c = q(f"SELECT trade_date, list(days ORDER BY days) AS d, list(r ORDER BY days) AS r FROM {CURVE_SQL} GROUP BY 1")
        return {pd.Timestamp(t): (np.asarray(d, float), np.asarray(r, float))
                for t, d, r in zip(c.trade_date, c.d, c.r)}
    return _gmemoized(('curve',), load)


def rates_on(days) -> pd.Series:
    """The latest short rate on or before each day (back-filled before the first)."""
    r = rates()
    idx = pd.DatetimeIndex(days)
    return r.reindex(r.index.union(idx)).ffill().bfill().reindex(idx).fillna(0.0)


def regime() -> pd.DataFrame:
    """lake.market_regime_daily (one row per session from 2000), indexed by trade_date."""
    def load():
        r = q(f"SELECT trade_date, {', '.join(REGIME_COLS)} FROM lake.market_regime_daily ORDER BY trade_date")
        r['trade_date'] = pd.to_datetime(r.trade_date)
        return r.set_index('trade_date')
    return _gmemoized(('regime',), load)


def macro() -> pd.DataFrame:
    """lake.macro_calendar_daily (one row per session), indexed by trade_date."""
    def load():
        m = q('SELECT * FROM lake.macro_calendar_daily ORDER BY trade_date')
        for c in m.columns:
            if c == 'trade_date' or c.startswith(('next_', 'prev_')):
                m[c] = pd.to_datetime(m[c])
        return m.set_index('trade_date')
    return _gmemoized(('macro',), load)


def event_dates() -> dict[str, np.ndarray]:
    """Sorted release dates per kind: scheduled FOMC decisions, CPI and NFP (from macro_calendar_daily's next_*
    columns, so a release on a market holiday is kept). Unscheduled FOMC meetings are left out: they are not
    known in advance."""
    def load():
        m = macro()
        cols = {'FOMC': 'next_fomc_scheduled', 'CPI': 'next_cpi', 'NFP': 'next_nfp'}
        return {k: np.sort(m[c].dropna().unique().astype('datetime64[ns]')) for k, c in cols.items()}
    return _gmemoized(('events',), load)


def iv_rank(ticker: str) -> pd.DataFrame:
    """lake.iv_rank_daily for one ticker (iv30, iv_rank_252, iv_pct_252 as fractions), indexed by trade_date."""
    t = ticker.strip().upper()
    if not TICKER_RE.match(t):
        raise ValueError(f'bad ticker {t!r}')

    def load():
        r = q(f"""SELECT trade_date, iv30, iv_rank_252, iv_pct_252 FROM lake.iv_rank_daily
                  WHERE ticker = '{t}' ORDER BY trade_date""")
        r['trade_date'] = pd.to_datetime(r.trade_date)
        return r.set_index('trade_date')
    return _gmemoized(('iv_rank', t), load)


def options_start(ticker: str) -> str:
    return INDEX_UNDERLYINGS.get(ticker, {}).get('options_start', OPTIONS_START)


def securities() -> pd.DataFrame:
    """lake.security_master: symbol, name, has_options, first/last price date, delisted_on."""
    def load():
        s = q("""SELECT symbol, name, coalesce(has_options, false) AS has_options, first_price_date,
                        last_price_date, delisted_on FROM lake.security_master""")
        s['_u'] = s.symbol.str.upper()
        s['_n'] = s.name.fillna('').str.lower()
        return s.sort_values('symbol').reset_index(drop=True)
    return _gmemoized(('securities',), load)


def index_rows(text: str) -> pd.DataFrame:
    """INDEX_UNDERLYINGS that match a search text (symbol prefix or name substring), as search_symbols rows."""
    tu, tl = (text or '').strip().upper(), (text or '').strip().lower()
    rows = [{'symbol': k, 'name': v['name'], 'has_options': True, 'first_price_date': None,
             'last_price_date': None, 'delisted_on': None, 'note': v['note'], 'options_start': v['options_start']}
            for k, v in INDEX_UNDERLYINGS.items() if tu and (k.startswith(tu) or tl in v['name'].lower())]
    return pd.DataFrame(rows)


def search_symbols(text: str, limit: int = 20, indexes: bool = False) -> pd.DataFrame:
    """Symbol-prefix matches first (exact, then shorter, then priced), then name matches. `indexes` adds the
    index underlyings (SPX) first: option underlyings only, they have no prices_adjusted rows."""
    s = securities()
    t = (text or '').strip()
    cols = ['symbol', 'name', 'has_options', 'first_price_date', 'last_price_date', 'delisted_on']
    if not t:
        return s.iloc[:0][cols]
    if indexes:
        ix = index_rows(t)
        rest = search_symbols(t, limit)
        return pd.concat([ix, rest.assign(note=None, options_start=None)] if len(ix) else [rest]).head(max(1, int(limit)))
    tu, tl = t.upper(), t.lower()
    pre = s[s._u.str.startswith(tu)]
    pre = pre.assign(_k=(pre._u != tu).astype(int), _l=pre._u.str.len(), _p=pre.first_price_date.isna().astype(int)) \
        .sort_values(['_k', '_l', '_p', 'symbol'], kind='stable')
    rest = s[~s._u.str.startswith(tu) & s._n.str.contains(tl, regex=False)]
    rest = rest.assign(_p=rest.first_price_date.isna().astype(int), _w=~rest._n.str.startswith(tl)) \
        .sort_values(['_p', '_w', 'symbol'], kind='stable')
    return pd.concat([pre[cols], rest[cols]]).head(max(1, int(limit)))


def contract_filter(ticker: str) -> str:
    roots = INDEX_ROOTS.get(ticker, [ticker.replace('.', '').replace('-', '')])
    rng = ' OR '.join(f"(contract >= '{r}0' AND contract < '{r}:')" for r in roots)
    return f"({rng}) AND ticker = '{ticker}'"


def _dates_sql(dates) -> str:
    return ','.join(f"DATE '{pd.Timestamp(d).date()}'" for d in dates)


# session_date is the first session on or after the bar's own date (bar_date), so a bar of session d has
# bar_date in (previous session, d]. Filtering bar_date too lets DuckLake skip files on their trade_date min/max
# (session_date comes from an ASOF join, so a filter on it alone is applied after the scan). 14 days covers any
# closure gap.
BAR_DATE_SLACK = 14


def _bar_dates_sql(lo, hi) -> str:
    lo = (pd.Timestamp(lo) - pd.Timedelta(days=BAR_DATE_SLACK)).date()
    return f"bar_date BETWEEN DATE '{lo}' AND DATE '{pd.Timestamp(hi).date()}'"


class Store:
    """Everything one ticker's backtests read, queried in place on the lake."""

    def __init__(self, ticker: str):
        ticker = ticker.strip().upper()
        if not TICKER_RE.match(ticker):
            raise ValueError(f'bad ticker {ticker!r}')
        self.ticker, self.cf = ticker, contract_filter(ticker)
        self.index = INDEX_UNDERLYINGS.get(ticker)       # None for stocks and ETFs
        self.options_start = options_start(ticker)
        self._memo: dict = {}
        self.refresh(reread=False)

    # regime data (process-wide memo; read only when a regime guard rail or the preview asks for it)
    @property
    def regime(self) -> pd.DataFrame:
        return regime()

    @property
    def events(self) -> dict:
        return event_dates()

    @property
    def iv_rank(self) -> pd.DataFrame:
        return iv_rank(self.ticker)

    def refresh(self, reread: bool = True):
        """(Re)load this ticker's data and drop its memo. reread=False (a new Store) takes lake.sessions from the
        process memo (sessions()); an explicit refresh re-reads it. The sessions frame is shared: never mutate it."""
        t0 = time.time()
        self._memo.clear()
        self.snapshot = int(q('FROM lake.current_snapshot()').iloc[0, 0])
        if reread:
            _gmemo.pop(('sessions',), None)
        self.sessions = sessions()
        self.underlying = self._index_underlying() if self.index else self._underlying()
        if self.underlying.empty:
            raise ValueError(f'{self.ticker}: no prices in ' +
                             ('lake.silver.index_prices' if self.index else 'lake.prices_adjusted'))
        for k in ('regime', 'macro', 'events', ('iv_rank', self.ticker)):     # a refresh re-reads these too
            _gmemo.pop(k if isinstance(k, tuple) else (k,), None)
        e = q(f"""SELECT DISTINCT coalesce(CAST(actual_announcement_at AS DATE), expected_earnings_date) AS d
                  FROM lake.earnings_events WHERE symbol = '{self.ticker}' AND d IS NOT NULL""")
        self.earnings = np.sort(pd.to_datetime(e.d).to_numpy()) if len(e) else np.array([], 'datetime64[ns]')
        # warm the catalog + Parquet metadata for this ticker's option files (the slow part of a first query)
        q(f"SELECT count(*) FROM lake.option_bars_clean WHERE {self.cf} "
          f"AND session_date = DATE '{self.underlying.index[-1].date()}'")
        self.loaded_at = pd.Timestamp.now(tz='UTC')
        self.meta = {'lake_snapshot': self.snapshot, 'pulled_at': self.loaded_at.isoformat(timespec='seconds'),
                     'source': 'lake (in place)', 'load_seconds': round(time.time() - t0, 1)}

    def _underlying(self) -> pd.DataFrame:
        u = q(f"""SELECT p.trade_date, p.open, p.high, p.low, p.close, p.close_tr, r.r,
                         coalesce((SELECT sum(amount) FROM lake.dividends_clean d WHERE d.symbol = p.symbol
                                   AND d.ex_date > p.trade_date - INTERVAL 365 DAY AND d.ex_date <= p.trade_date), 0)
                           / p.close AS q
                  FROM lake.prices_adjusted p
                  ASOF LEFT JOIN (SELECT trade_date AS rate_date, short_rate AS r FROM lake.rates_daily) r
                    ON r.rate_date <= p.trade_date
                  WHERE p.symbol = '{self.ticker}' AND p.traded AND p.close > 0 ORDER BY p.trade_date""")
        u['trade_date'] = pd.to_datetime(u.trade_date)
        u['r'] = u.r.ffill().bfill().fillna(0.0)
        return u.set_index('trade_date')

    def _index_underlying(self) -> pd.DataFrame:
        """An index (SPX): OHLC from silver.index_prices; q = the proxy ETF's trailing-12-month dividend yield
        (SPY for SPX); close_tr = the index compounded with its daily return plus q/252 (price + yield)."""
        proxy = self.index['q_proxy']
        u = q(f"""WITH y AS (
                      SELECT p.trade_date,
                             coalesce((SELECT sum(amount) FROM lake.dividends_clean d WHERE d.symbol = p.symbol
                                       AND d.ex_date > p.trade_date - INTERVAL 365 DAY AND d.ex_date <= p.trade_date), 0)
                               / p.close AS q
                      FROM lake.prices_adjusted p WHERE p.symbol = '{proxy}' AND p.traded AND p.close > 0)
                  SELECT i.trade_date, i.open, i.high, i.low, i.close, r.r, y.q
                  FROM lake.silver.index_prices i
                  ASOF LEFT JOIN (SELECT trade_date AS rate_date, short_rate AS r FROM lake.rates_daily) r
                    ON r.rate_date <= i.trade_date
                  LEFT JOIN y ON y.trade_date = i.trade_date
                  WHERE i.symbol = '{self.ticker}' AND i.close > 0 ORDER BY i.trade_date""")
        u['trade_date'] = pd.to_datetime(u.trade_date)
        u = u.set_index('trade_date')
        u['r'] = u.r.ffill().bfill().fillna(0.0)
        u['q'] = u.q.ffill().bfill().fillna(0.0)
        for c in ('open', 'high', 'low'):                   # some old index rows carry 0 for open/high/low
            u[c] = u[c].where(u[c] > 0)
        growth = (u.close / u.close.shift(1) + u.q.shift(1) / 252).fillna(1.0)
        u['close_tr'] = u.close.iloc[0] * growth.cumprod()
        return u[['open', 'high', 'low', 'close', 'close_tr', 'r', 'q']]

    def _memoized(self, key, fn):
        hit = self._memo.get(key)
        if hit and time.time() - hit[0] < MEMO_TTL:
            return hit[1]
        val = fn()
        self._memo[key] = (time.time(), val)
        return val

    memo = _memoized      # public: the engine memoizes the chain with its greeks here (engine.entry_chain)

    def chains(self, dates: list, dte_min: int, dte_max: int, kinds: list[str], min_volume: int) -> pd.DataFrame:
        """Every contract that traded (volume >= min_volume) on the given sessions, DTE in [dte_min, dte_max], with
        r_curve: the Treasury rate interpolated to the contract's own days to expiry (lake.rates_daily). Ordered by
        trade_date, expiration, kind, strike, then bar_date (an index contract can have an overnight and a regular
        bar on one session), so select()'s first-minimum picks are deterministic."""
        if not dates:
            return pd.DataFrame()
        key = ('chains', tuple(dates), dte_min, dte_max, tuple(kinds), min_volume)
        joins, rate = curve_rate_sql('c')
        return self._memoized(key, lambda: q(f"""
            WITH c AS (
              SELECT session_date AS trade_date, contract, expiration, kind, strike, open, high, low, close, volume,
                     expiration - session_date AS dte, bar_date
              FROM lake.option_bars_clean
              WHERE {self.cf} AND NOT is_adjusted AND close > 0 AND volume >= {int(min_volume)}
                AND {_bar_dates_sql(min(dates), max(dates))}
                AND session_date IN ({_dates_sql(dates)}) AND kind IN ({','.join(f"'{k}'" for k in kinds)})
                AND expiration - session_date BETWEEN {int(dte_min)} AND {int(dte_max)})
            SELECT c.trade_date, c.contract, c.expiration, c.kind, c.strike, c.open, c.high, c.low, c.close, c.volume,
                   {rate} AS r_curve
            FROM c{joins}
            ORDER BY trade_date, expiration, kind, strike, c.bar_date""").assign(
            trade_date=lambda x: pd.to_datetime(x.trade_date), expiration=lambda x: pd.to_datetime(x.expiration)))

    def entry_chains(self, dates: list, dte_min: int, dte_max: int, kinds: list[str], min_volume: int,
                     target_dte: int, monthly_only: bool) -> pd.DataFrame:
        """chains() reduced in SQL to the expiry engine.select() would trade on each session, with S, r, q joined.

        Per session: the expirations whose bars cover every kind in `kinds` (and are monthly expiries when
        monthly_only), then the one closest to target_dte, the earlier on a tie: the rule select() applies. Only
        that expiry's rows are returned, flagged pre=True. A session with bars but no such expiry keeps all its
        rows (pre=False), so select() still reports why it skipped it. S, r (short rate), q come from
        self.underlying, registered as a frame, so they are the exact values add_greeks would join; sessions
        without an underlying close drop out, as add_greeks drops them. r_curve: the Treasury rate at each
        contract's DTE (curve_rate_sql), computed on the reduced rows only.

        The choice is made before implied vols exist. A contract whose IV can't be solved is dropped later, which
        can strip a kind from the chosen expiry; engine.entry_chain detects that and re-reads those sessions in
        full, so picks are always those of the unreduced chain."""
        if not dates:
            return pd.DataFrame()
        kinds = sorted(set(kinds))
        key = ('entry_chains', tuple(dates), dte_min, dte_max, tuple(kinds), min_volume, int(target_dte),
               bool(monthly_only))
        joins, rate = curve_rate_sql('x')
        monthly = ('JOIN (SELECT trade_date AS expiration FROM lake.sessions WHERE is_monthly_expiry) m USING (expiration)'
                   if monthly_only else '')
        u = self.underlying[['close', 'r', 'q']].rename(columns={'close': 'S'}).reset_index()

        def load():
            return q(f"""
            WITH c0 AS (
              SELECT session_date AS trade_date, contract, expiration, kind, strike, open, high, low, close, volume,
                     expiration - session_date AS dte, bar_date
              FROM lake.option_bars_clean
              WHERE {self.cf} AND NOT is_adjusted AND close > 0 AND volume >= {int(min_volume)}
                AND {_bar_dates_sql(min(dates), max(dates))}
                AND session_date IN ({_dates_sql(dates)}) AND kind IN ({','.join(f"'{k}'" for k in kinds)})
                AND expiration - session_date BETWEEN {int(dte_min)} AND {int(dte_max)}),
            c AS (SELECT c0.*, u.S, u.r, u.q FROM c0 JOIN (SELECT CAST(trade_date AS DATE) AS trade_date, S, r, q FROM u) u
                  USING (trade_date)),
            e AS (SELECT trade_date, expiration FROM c {monthly}
                  GROUP BY trade_date, expiration, dte HAVING count(DISTINCT kind) = {len(kinds)}
                  QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY abs(dte - {int(target_dte)}), expiration) = 1),
            x AS (SELECT c.*, e.expiration IS NOT NULL AS pre FROM c LEFT JOIN e USING (trade_date)
                  WHERE e.expiration IS NULL OR c.expiration = e.expiration)
            SELECT x.trade_date, x.contract, x.expiration, x.kind, x.strike, x.open, x.high, x.low, x.close, x.volume,
                   x.S, x.r, x.q, x.pre, {rate} AS r_curve
            FROM x{joins}
            ORDER BY trade_date, expiration, kind, strike, x.bar_date""", u=u).assign(
                trade_date=lambda x: pd.to_datetime(x.trade_date), expiration=lambda x: pd.to_datetime(x.expiration))
        return self._memoized(key, load)

    def curve(self) -> dict:
        """The Treasury curve per session (data.curve), for marking open options at their own expiry's rate."""
        return curve()

    def paths(self, contracts: list[str], lo, hi) -> pd.DataFrame:
        """Daily bars of the picked contracts. Index roots (SPX/SPXW) can have two bars on one session: Cboe's
        overnight bar (dated Sunday/holiday) and the regular one. Rows are ordered by bar_date within a session, so
        simulate()'s {(contract, day): bar} keeps the regular session's bar (the last one)."""
        if not contracts:
            return pd.DataFrame(columns=['contract', 'd', 'open', 'high', 'low', 'close'])
        cs = tuple(sorted(set(contracts)))
        lo, hi = pd.Timestamp(lo).date(), pd.Timestamp(hi).date()
        return self._memoized(('paths', cs, lo, hi), lambda: q(f"""
            SELECT contract, session_date AS d, open, high, low, close FROM lake.option_bars_clean
            WHERE {self.cf} AND contract IN ({','.join(f"'{c}'" for c in cs)}) AND {_bar_dates_sql(lo, hi)}
              AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND close > 0
            ORDER BY contract, session_date, bar_date""").assign(
            d=lambda x: pd.to_datetime(x.d)))


# ------------------------------------------------------------------ splits and American pricing (DEBUGGING.md §4i)

SUCCESSOR_COLS = ['old_contract', 'ex_date', 'method', 'new_contract', 'new_strike', 'qty_multiplier',
                  'contract_multiplier', 'deliverable_shares', 'old_last_session', 'new_first_session', 'ratio']


def split_successors(ticker: str) -> dict:
    """lake.option_split_successors for one ticker (gold, ETL option_successors.py): {old_contract: [row dicts,
    ordered by ex_date]}, every split of the ticker (a long-dated contract can span several). Index underlyings
    (SPX) never split: {}. engine.simulate() reads it with split_handling='roll'."""
    t = ticker.strip().upper()
    if not TICKER_RE.match(t):
        raise ValueError(f'bad ticker {t!r}')
    if t in INDEX_UNDERLYINGS:
        return {}

    def load():
        df = q(f"""SELECT {', '.join(SUCCESSOR_COLS)} FROM lake.option_split_successors
                   WHERE ticker = '{t}' ORDER BY old_contract, ex_date""")
        out: dict = {}
        for r in df.to_dict('records'):
            for c in ('ex_date', 'old_last_session', 'new_first_session'):
                r[c] = pd.Timestamp(r[c]) if r[c] is not None and not pd.isna(r[c]) else None
            out.setdefault(r['old_contract'], []).append(r)
        return out
    return _gmemoized(('split_successors', t), load)


def dividend_history(ticker: str) -> pd.DataFrame:
    """Cash dividends of one ticker (lake.dividends_clean: ex_date, amount as paid), oldest first. The binomial
    pricer projects the next ones from it as of each session (engine.projected_dividends: no look-ahead)."""
    t = ticker.strip().upper()
    if not TICKER_RE.match(t):
        raise ValueError(f'bad ticker {t!r}')

    def load():
        d = q(f"""SELECT ex_date, sum(amount) AS amount FROM lake.dividends_clean
                  WHERE symbol = '{t}' AND amount > 0 GROUP BY ex_date ORDER BY ex_date""")
        d['ex_date'] = pd.to_datetime(d.ex_date)
        return d
    return _gmemoized(('dividend_history', t), load)
