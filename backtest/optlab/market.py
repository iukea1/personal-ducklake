"""Market dashboard data (GET /api/market): the US equity and volatility complex, computed in DuckDB on the lake.

Every number is computed in SQL (window functions, ASOF joins, QUALIFY, UNPIVOT, gaps-and-islands); Python only
runs the queries in parallel, turns frames into compact column lists, and writes the one-line market state from
the SQL-derived numbers. Reads are READ_ONLY through optlab.data.q.

This module is the Market core: the SQL shared by several tabs, memo()/invalidate()/shared()/parallel() and the
legacy one-payload build() behind GET /api/market. The tabbed page (GET /api/market/<tab>) is built per tab by
optlab/market_<tab>.py, registered in optlab/market_tabs.py; heavy history goes through optlab/market_cache.py.

Sources:
  lake.market_regime_daily  SPX/NDX/RUT, VIX9D/VIX/VIX3M, VVIX, SKEW, SPX realized vol, VRP (one row per session, 2000+)
  lake.silver.index_prices  SPX/NDX/RUT closes (price return) for the index table
  lake.prices_adjusted      ETFs: close_tr (total return, dividends reinvested) for the sector/style/cross-asset table
  lake.iv_rank_daily        30-day ATM IV rank per optionable underlying (breadth, movers, key ETFs)
  lake.rates_daily          Treasury curve per session (fractions)
  lake.macro_events         FOMC/CPI/NFP release dates
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import pandas as pd

from optlab import data

INDEXES = {'SPX': 'S&P 500', 'NDX': 'Nasdaq-100', 'RUT': 'Russell 2000'}
ETFS = {
    'style': {'SPY': 'S&P 500', 'RSP': 'S&P 500 equal weight', 'QQQ': 'Nasdaq-100', 'DIA': 'Dow 30',
              'IWM': 'Russell 2000', 'SMH': 'Semiconductors'},
    'sector': {'XLK': 'Technology', 'XLC': 'Communication', 'XLY': 'Cons. discretionary', 'XLF': 'Financials',
               'XLI': 'Industrials', 'XLV': 'Health care', 'XLP': 'Cons. staples', 'XLE': 'Energy',
               'XLB': 'Materials', 'XLU': 'Utilities', 'XLRE': 'Real estate'},
    'cross': {'TLT': '20Y+ Treasuries', 'HYG': 'High-yield credit', 'GLD': 'Gold', 'UUP': 'US dollar',
              'USO': 'Crude oil'},
}
KEY_IV = ['SPX', 'SPY', 'QQQ', 'IWM', 'DIA', 'SMH', 'XLF', 'XLE', 'TLT', 'GLD']
IV_MIN_OBS = 200          # breadth universe: names with 200+ IV observations in the trailing 365 days
MOVER_MIN_SPOT = 5.0      # movers: skip sub-$5 names (their ATM IV is noisy)
SPARK = 63                # sparkline length (sessions)
HORIZONS = {'r1d': 1, 'r1w': 5, 'r1m': 21, 'r3m': 63, 'r1y': 252}   # trading sessions back


def _sym_list(syms) -> str:
    return ','.join(f"'{s}'" for s in syms)


def _cols(df: pd.DataFrame) -> dict:
    """A frame as {column: list} (dates as YYYY-MM-DD), the compact form charts read."""
    out = {}
    for c in df.columns:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s) or c.endswith('date'):
            out[c] = [None if pd.isna(v) else pd.Timestamp(v).strftime('%Y-%m-%d') for v in s]
        else:
            out[c] = s.tolist()
    return out


# ------------------------------------------------------------------------------------------- SQL

HISTORY_SQL = """
WITH r AS (
  SELECT trade_date, spx, ndx, rut, vix, vix3m, vix9d, vvix, skew, vix_term, vix_pct_252, spx_rv20, vrp20,
         spx_sma200,
         CASE WHEN count(spx) OVER w50 = 50 THEN avg(spx) OVER w50 END AS spx_sma50,
         spx / max(spx) OVER (ORDER BY trade_date ROWS 251 PRECEDING) - 1 AS spx_dd52
  FROM lake.market_regime_daily WHERE spx > 0
  WINDOW w50 AS (ORDER BY trade_date ROWS 49 PRECEDING))
SELECT r.trade_date AS date,
       round(spx, 2) AS spx, round(ndx, 2) AS ndx, round(rut, 2) AS rut,
       round(spx_sma50, 2) AS spx_sma50, round(spx_sma200, 2) AS spx_sma200, round(spx_dd52, 4) AS spx_dd52,
       round(vix, 2) AS vix, round(vix9d, 2) AS vix9d, round(vix3m, 2) AS vix3m, round(vvix, 2) AS vvix,
       round(skew, 2) AS skew, round(vix_term, 4) AS vix_term, round(vix_pct_252, 4) AS vix_pct,
       round(vvix / nullif(vix, 0), 3) AS vvix_vix,
       round(spx_rv20, 4) AS rv20, round(vrp20, 4) AS vrp20,
       round(rt.r_3m, 5) AS r_3m, round(rt.r_2y, 5) AS r_2y, round(rt.r_10y, 5) AS r_10y,
       round(rt.slope_10y_2y, 5) AS slope_10y_2y, round(rt.slope_10y_3m, 5) AS slope_10y_3m
FROM r ASOF LEFT JOIN lake.rates_daily rt ON rt.trade_date <= r.trade_date
ORDER BY r.trade_date"""

# backwardation episodes (VIX >= VIX3M): gaps-and-islands over sessions with both quotes
EPISODES_SQL = """
WITH t AS (
  SELECT trade_date, vix_term, vix_term >= 1 AS inv,
         row_number() OVER (ORDER BY trade_date) - row_number() OVER (PARTITION BY vix_term >= 1 ORDER BY trade_date) AS g
  FROM lake.market_regime_daily WHERE vix_term IS NOT NULL)
SELECT min(trade_date) AS start, max(trade_date) AS "end", count(*) AS sessions, round(max(vix_term), 3) AS peak
FROM t WHERE inv GROUP BY g ORDER BY start"""


def _returns_sql(px: str) -> str:
    """Per symbol, the newest row's returns over HORIZONS sessions, YTD, distance to the 50/200-session SMA,
    drawdown from the 252-session high, 20-session realized vol (annualized, close-to-close log returns) and a
    SPARK-session sparkline. `px` yields (grp, symbol, trade_date, px)."""
    lags = ',\n'.join(f'px / lag(px, {n}) OVER w - 1 AS {k}' for k, n in HORIZONS.items())
    return f"""
WITH px AS ({px}),
a AS (
  SELECT grp, symbol, trade_date, px, {lags},
         CASE WHEN count(*) OVER (w ROWS 49 PRECEDING) = 50 THEN px / avg(px) OVER (w ROWS 49 PRECEDING) - 1 END AS vs_sma50,
         CASE WHEN count(*) OVER (w ROWS 199 PRECEDING) = 200 THEN px / avg(px) OVER (w ROWS 199 PRECEDING) - 1 END AS vs_sma200,
         px / max(px) OVER (w ROWS 251 PRECEDING) - 1 AS dd_52w,
         ln(px / lag(px) OVER w) AS lr
  FROM px WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)),
b AS (
  SELECT *, CASE WHEN count(lr) OVER v = 20 THEN stddev_samp(lr) OVER v * sqrt(252) END AS rv20,
         row_number() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS k
  FROM a WINDOW v AS (PARTITION BY symbol ORDER BY trade_date ROWS 19 PRECEDING)),
ye AS (SELECT symbol, year(trade_date) + 1 AS y, arg_max(px, trade_date) AS ye_px FROM px GROUP BY ALL),
sp AS (SELECT symbol, list(round(px, 2) ORDER BY trade_date) AS spark FROM b WHERE k <= {SPARK} GROUP BY symbol)
SELECT b.grp, b.symbol, b.trade_date AS date, round(b.px, 2) AS last,
       round(r1d, 5) AS r1d, round(r1w, 5) AS r1w, round(r1m, 5) AS r1m, round(r3m, 5) AS r3m, round(r1y, 5) AS r1y,
       round(b.px / ye.ye_px - 1, 5) AS ytd,
       round(vs_sma50, 5) AS vs_sma50, round(vs_sma200, 5) AS vs_sma200, round(dd_52w, 5) AS dd_52w,
       round(rv20, 4) AS rv20, sp.spark
FROM b LEFT JOIN ye ON ye.symbol = b.symbol AND ye.y = year(b.trade_date)
JOIN sp ON sp.symbol = b.symbol
WHERE k = 1"""


def _index_px() -> str:
    return (f"SELECT 'index' AS grp, symbol, trade_date, close AS px FROM lake.silver.index_prices "
            f"WHERE symbol IN ({_sym_list(INDEXES)}) AND close > 0 AND trade_date >= current_date - INTERVAL 900 DAY")


def _etf_px() -> str:
    parts = [f"SELECT '{g}' AS grp, unnest([{_sym_list(s)}]) AS symbol" for g, s in ETFS.items()]
    return f"""SELECT g.grp, p.symbol, p.trade_date, p.close_tr AS px
               FROM lake.prices_adjusted p JOIN ({' UNION ALL '.join(parts)}) g USING (symbol)
               WHERE p.traded AND p.close_tr > 0 AND p.trade_date >= current_date - INTERVAL 900 DAY"""


# 1Y context for the volatility gauges: last value, its percentile among the last 252 sessions, min/median/max
VOLSTATS_SQL = """
WITH r AS (
  SELECT trade_date, vix, vix9d, vix3m, vvix, skew, vix_term, vvix / nullif(vix, 0) AS vvix_vix,
         spx_rv20 * 100 AS rv20, vrp20 * 100 AS vrp20
  FROM lake.market_regime_daily WHERE vix IS NOT NULL
  QUALIFY row_number() OVER (ORDER BY trade_date DESC) <= 252),
l AS (UNPIVOT r ON COLUMNS(* EXCLUDE trade_date) INTO NAME metric VALUE v),
x AS (SELECT *, arg_max(v, trade_date) OVER (PARTITION BY metric) AS last FROM l)
SELECT metric, max(trade_date) AS date, round(any_value(last), 4) AS last,
       round(avg((v <= last)::INT), 4) AS pct_1y, round(min(v), 4) AS min_1y, round(median(v), 4) AS med_1y,
       round(max(v), 4) AS max_1y, count(*) AS n
FROM x GROUP BY metric"""

# VIX term structure on the newest session and 5 / 21 sessions earlier (sessions with a VIX close)
TERM_SQL = """
SELECT CASE k WHEN 1 THEN 'today' WHEN 6 THEN '1W ago' ELSE '1M ago' END AS label, trade_date AS date,
       round(vix9d, 2) AS vix9d, round(vix, 2) AS vix, round(vix3m, 2) AS vix3m, round(vix_term, 4) AS vix_term
FROM (SELECT *, row_number() OVER (ORDER BY trade_date DESC) AS k FROM lake.market_regime_daily WHERE vix IS NOT NULL)
WHERE k IN (1, 6, 22) ORDER BY k"""

# Treasury curve on the newest session, 1M (21 sessions) and 1Y (252) earlier
CURVE_SQL = """
WITH d AS (SELECT *, row_number() OVER (ORDER BY trade_date DESC) AS k FROM lake.rates_daily WHERE r_10y IS NOT NULL
           QUALIFY k IN (1, 22, 253)),
l AS (UNPIVOT (SELECT k, trade_date, r_1m AS "1M", r_3m AS "3M", r_6m AS "6M", r_1y AS "1Y", r_2y AS "2Y",
                      r_5y AS "5Y", r_7y AS "7Y", r_10y AS "10Y", r_20y AS "20Y", r_30y AS "30Y" FROM d)
      ON COLUMNS(* EXCLUDE (k, trade_date)) INTO NAME tenor VALUE r)
SELECT CASE k WHEN 1 THEN 'today' WHEN 22 THEN '1M ago' ELSE '1Y ago' END AS label, trade_date AS date,
       list(tenor ORDER BY tenor_ix) AS tenors, list(round(r, 5) ORDER BY tenor_ix) AS rates
FROM (SELECT *, list_position(['1M','3M','6M','1Y','2Y','5Y','7Y','10Y','20Y','30Y'], tenor) AS tenor_ix FROM l)
GROUP BY k, trade_date ORDER BY k"""

# IV-rank breadth per session over the well-observed universe; from the first session with 300+ such names
BREADTH_SQL = f"""
WITH b AS (
  SELECT trade_date AS date, count(*) AS n, round(median(iv_rank_252), 4) AS median,
         round(avg((iv_rank_252 >= 0.8)::INT), 4) AS share_hi, round(avg((iv_rank_252 <= 0.2)::INT), 4) AS share_lo,
         round(median(iv30), 4) AS median_iv30
  FROM lake.iv_rank_daily WHERE obs_252 >= {IV_MIN_OBS} AND iv_rank_252 IS NOT NULL GROUP BY 1)
SELECT * FROM b WHERE date >= (SELECT min(date) FROM b WHERE n >= 300) ORDER BY date"""

HIST_SQL = f"""
WITH d AS (SELECT max(trade_date) AS d FROM lake.iv_rank_daily)
SELECT least(floor(iv_rank_252 * 10), 9)::INT AS bin, count(*) AS n
FROM lake.iv_rank_daily, d WHERE trade_date = d.d AND obs_252 >= {IV_MIN_OBS} AND iv_rank_252 IS NOT NULL
GROUP BY 1 ORDER BY 1"""

# 1-week IV-rank movers: newest IV session vs the 5th IV session before it, both well observed, spot >= $5
MOVERS_SQL = f"""
WITH ds AS (SELECT DISTINCT trade_date FROM lake.iv_rank_daily WHERE trade_date >= current_date - INTERVAL 30 DAY),
k AS (SELECT trade_date, row_number() OVER (ORDER BY trade_date DESC) AS k FROM ds QUALIFY k IN (1, 6)),
x AS (
  SELECT ticker, k.k, iv30, iv_rank_252, spot FROM lake.iv_rank_daily JOIN k USING (trade_date)
  WHERE obs_252 >= {IV_MIN_OBS} AND iv_rank_252 IS NOT NULL AND spot >= {MOVER_MIN_SPOT}),
p AS (
  SELECT a.ticker, round(a.iv30, 4) AS iv30, round(a.iv_rank_252, 4) AS rank,
         round(a.iv_rank_252 - b.iv_rank_252, 4) AS d_rank, round(a.iv30 - b.iv30, 4) AS d_iv30,
         round(a.spot / b.spot - 1, 4) AS d_spot
  FROM x a JOIN x b ON a.ticker = b.ticker AND a.k = 1 AND b.k = 6)
(SELECT 'up' AS side, * FROM p ORDER BY d_rank DESC, ticker LIMIT 8)
UNION ALL
(SELECT 'down' AS side, * FROM p ORDER BY d_rank ASC, ticker LIMIT 8)"""

KEY_IV_SQL = f"""
WITH r AS (
  SELECT ticker, trade_date, iv30, iv_rank_252, iv_pct_252,
         iv30 - lag(iv30, 5) OVER (PARTITION BY ticker ORDER BY trade_date) AS d_iv30_1w,
         row_number() OVER (PARTITION BY ticker ORDER BY trade_date DESC) AS k
  FROM lake.iv_rank_daily WHERE ticker IN ({_sym_list(KEY_IV)}) AND trade_date >= current_date - INTERVAL 60 DAY)
SELECT ticker, trade_date AS date, round(iv30, 4) AS iv30, round(iv_rank_252, 4) AS rank,
       round(iv_pct_252, 4) AS pct, round(d_iv30_1w, 4) AS d_iv30_1w
FROM r WHERE k = 1"""

EVENTS_SQL = """
SELECT e.event_date AS date, e.event_type AS kind, e.event_time_et AS time_et, e.detail,
       (SELECT count(*) FROM lake.sessions s WHERE s.trade_date >= current_date AND s.trade_date < e.event_date) AS sessions,
       e.event_date - current_date AS days
FROM lake.macro_events e WHERE e.event_date >= current_date ORDER BY e.event_date LIMIT 8"""


# ------------------------------------------------------------------------------------------- state

def _state(last: dict, idx: dict) -> dict:
    """A plain-language market state from the newest regime row and the SPX stats row (all SQL-derived)."""
    vix, term, pct = last.get('vix'), last.get('vix_term'), last.get('vix_pct')
    spx = idx.get('SPX', {})
    vs200, dd = spx.get('vs_sma200'), spx.get('dd_52w')
    if vix is None:
        vol = 'Unknown volatility'
    else:
        vol = ('Calm' if vix < 15 else 'Normal-volatility' if vix < 20 else 'Elevated-volatility' if vix < 30
               else 'Stressed')
    if vs200 is None or dd is None:
        trend = 'market'
    elif dd <= -0.20:
        trend = 'bear market'
    elif vs200 < 0:
        trend = 'downtrend'
    elif dd <= -0.05:
        trend = 'pullback in an uptrend'
    else:
        trend = 'uptrend'
    curve = None if term is None else ('backwardation' if term >= 1 else 'contango')
    headline = f'{vol} {trend}'
    bits = []
    if vs200 is not None:
        bits.append(f"S&P 500 {abs(vs200) * 100:.1f}% {'above' if vs200 >= 0 else 'below'} its 200-day average"
                    + (f', {abs(dd) * 100:.1f}% off its 52-week high' if dd is not None and dd < -0.005 else ', at a 52-week high'))
    if vix is not None and pct is not None:
        bits.append(f'VIX {vix:.1f} ({pct * 100:.0f}th percentile of the past year)')
    if curve:
        bits.append(f'VIX term structure in {curve} (VIX/VIX3M {term:.2f})')
    tone = 'neg' if (vix or 0) >= 30 or trend in ('bear market', 'downtrend') or curve == 'backwardation' else \
        'warn' if (vix or 0) >= 20 or trend.startswith('pullback') else 'pos'
    return {'headline': headline[0].upper() + headline[1:], 'detail': '; '.join(bits) + '.', 'tone': tone,
            'trend': trend, 'vol': vol, 'curve': curve}




# ------------------------------------------------------------------------------------------- memo and shared queries
# Every Market tab (optlab/market_<tab>.py, registry optlab/market_tabs.py) and the legacy /api/market payload use
# these. memo() keeps a value in data._gmemo for MEMO_TTL (15 min) and only while it was built after the last refresh
# (invalidate() moves _epoch), so ?refresh=true on one tab makes every other tab and shared query stale too: each
# rebuilds on its next request. One lock per key, so concurrent first requests build a value once.

_epoch = 0.0
_locks: dict = {}
_locks_guard = threading.Lock()


def _key_lock(key) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def memo(key, fn: Callable[[], Any]) -> Any:
    with _key_lock(key):
        hit = data._gmemo.get(key)
        if hit and time.time() - hit[0] < data.MEMO_TTL and hit[0] >= _epoch:
            return hit[1]
        val = fn()
        data._gmemo[key] = (time.time(), val)
        return val


def invalidate() -> None:
    """Mark every memoized Market value stale (tabs, shared queries, the legacy payload)."""
    global _epoch
    _epoch = time.time()


def memo_age(key) -> float | None:
    hit = data._gmemo.get(key)
    return None if not hit else round(time.time() - hit[0], 1)


# Queries more than one tab reads: run once per memo period, whichever tab asks first.
SHARED: dict[str, Callable[[], str]] = {
    'history': lambda: HISTORY_SQL, 'episodes': lambda: EPISODES_SQL, 'index': lambda: _returns_sql(_index_px()),
    'etf': lambda: _returns_sql(_etf_px()), 'volstats': lambda: VOLSTATS_SQL, 'term': lambda: TERM_SQL,
    'curve': lambda: CURVE_SQL, 'breadth': lambda: BREADTH_SQL, 'hist': lambda: HIST_SQL, 'movers': lambda: MOVERS_SQL,
    'key_iv': lambda: KEY_IV_SQL, 'events': lambda: EVENTS_SQL,
}


def shared(name: str, q: Callable[..., pd.DataFrame] | None = None) -> pd.DataFrame:
    """One SHARED query's frame, memoized under ('market_q', name). Treat it as read-only (copy before mutating)."""
    return memo(('market_q', name), lambda: (q or data.q)(SHARED[name]()))


def parallel(jobs: dict[str, str | Callable[[], Any]], q: Callable[..., pd.DataFrame] | None = None):
    """Run jobs in threads (one DuckDB cursor each): a value is SQL text (run with q) or a zero-argument callable
    (e.g. lambda: shared('history')). Returns ({name: result}, {name: seconds})."""
    q = q or data.q
    timings: dict[str, float] = {}

    def run(k):
        t = time.time()
        v = jobs[k]
        out = q(v) if isinstance(v, str) else v()
        timings[k] = round(time.time() - t, 2)
        return out

    with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as ex:
        res = dict(zip(jobs, ex.map(run, jobs)))
    return res, timings


def cols(df: pd.DataFrame, keep: list[str] | None = None) -> dict:
    """Public alias of _cols (optionally only `keep` columns): a frame as {column: list}, dates as YYYY-MM-DD."""
    return _cols(df[keep] if keep else df)


def records(df: pd.DataFrame) -> list[dict]:
    return df.to_dict('records')


def meta(t0: float, timings: dict, as_of=None) -> dict:
    """The fields every tab payload starts with."""
    return {'as_of': as_of, 'snapshot': data.current_snapshot(),
            'built_at': pd.Timestamp.now(tz='UTC').isoformat(timespec='seconds'),
            'seconds': round(time.time() - t0, 2), 'query_seconds': timings}


# ------------------------------------------------------------------------------------------- legacy payload

def build() -> dict:
    """The original one-payload dashboard (GET /api/market, kept for scripts and the assistant). The tabbed page
    uses GET /api/market/<tab> instead; both read the same memoized SHARED queries."""
    t0 = time.time()
    res, timings = parallel({k: (lambda k=k: shared(k)) for k in SHARED})
    h = res['history']
    last = h.iloc[-1].to_dict() if len(h) else {}
    idx = {r['symbol']: r for r in records(res['index'])}
    names = {s: n for g in ETFS.values() for s, n in g.items()}
    etf = res['etf'].assign(name=lambda d: d.symbol.map(names))
    order = {s: i for i, s in enumerate(s for g in ETFS.values() for s in g)}
    etf = etf.assign(_o=etf.symbol.map(order)).sort_values('_o').drop(columns='_o')
    breadth = res['breadth']
    return {
        **meta(t0, timings, last.get('date')),
        'state': _state(last, idx),
        'history': _cols(h),
        'backwardation': records(res['episodes']),
        'indexes': [dict(idx[s], name=n) for s, n in INDEXES.items() if s in idx],
        'etfs': records(etf),
        'vol': {'stats': {r['metric']: r for r in records(res['volstats'])}, 'term': records(res['term'])},
        'rates': {'curve': records(res['curve'])},
        'breadth': {'min_obs': IV_MIN_OBS, 'history': _cols(breadth),
                    'today': (breadth.iloc[-1].to_dict() if len(breadth) else None),
                    'histogram': records(res['hist']),
                    'movers': records(res['movers']),
                    'key': sorted(records(res['key_iv']), key=lambda r: KEY_IV.index(r['ticker']))},
        'events': records(res['events']),
    }


def market(refresh: bool = False) -> dict:
    """The memoized legacy payload; refresh=true marks every Market memo stale first."""
    if refresh:
        invalidate()
    return memo(('market',), build)
