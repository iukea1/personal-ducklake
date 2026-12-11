"""Market tab `options` (GET /api/market/options): IV-rank breadth across optionable names (distribution, history,
key index/macro ETFs, weekly movers), put/call volume ratios, unusual option volume, dealer gamma exposure, and the
SPX quotes section: SPX put/call volume ratio (Cboe statistics to the latest session, OptionsDX quotes 2010-2023),
bid/ask spread by source, the latest SPY/SPX chain snapshot.

Option volume (gold table lake.option_volume_daily, built by the ETL in market_gold.py): contract volume per
(session, underlying ticker, kind), summed over every lake.silver.option_bars row since 2024-02-01, pivoted here to
one row per (session, ticker) with call and put volume. A bar is assigned to the first session on or after its own
date (index roots have Sunday/holiday overnight bars), roots map to tickers like option_bars_clean (SPXW -> SPX,
BRKB -> BRK.B), adjusted roots (APO1) are dropped. Classes (gold `class`, fixed when the ETL builds the row):
  index   cash-settled index roots (SPX, XSP, VIX, NDX, RUT, DJX, OEX, XEO, MRUT): left out of every ratio, because the
          lake's SPX/SPXW chains are only complete from 2026 (SPXW from 2026-05), which would shift the level
  etf     funds/ETPs: security_master.quote_type = 'ETF' (or the renamed symbol's; delisted funds by SEC SIC / name)
  equity  single stocks, delisted, acquired and renamed ones included (class by security type, gold LOGIC_VERSION 4)
  other   anything else (unclassified roots); counted in `total` only
Ratios: total = all stock + ETF options; equity = single stocks only; index ETFs = SPY + QQQ. 10-day = the mean of the
last 10 daily ratios; percentile = share of sessions since 2024-02 at or below today.

Unusual volume: on the newest session, tickers whose total option volume is >= UNUSUAL_X times their average over the
previous 20 sessions (a missing session counts as 0) and >= UNUSUAL_MIN contracts; top 20 by that multiple. Listed
tickers only (gold `listed`: a price in the newest 10 price sessions, no merger or rename since); the put/call ratios
above keep every ticker on the sessions it traded, delisted ones included (no survivorship bias in the history).

Dealer gamma (GEX): for SPY, QQQ and SPX on every open-interest date with a full chain (>= GEX_MIN_CONTRACTS
contracts with OI in lake.silver.option_contract_observations; sparse, one more per weekday). Per contract:
Black-Scholes gamma at the OI date's close (spot: prices_adjusted close, SPX from index_prices), IV solved from that
contract's own close when it traded that day (volume >= 1, close >= $0.05), else the ticker's 30-day ATM IV
(lake.iv_daily) as a fallback; GEX = gamma x OI x 100 x S^2 x 1% (dollars of delta per 1% move), calls positive and
puts negative under the textbook ASSUMPTION that dealers are long calls and short puts (customers sell calls, buy
puts). The zero-gamma level re-prices every gamma at hypothetical spots (IVs fixed) and finds where the total turns
from negative to positive nearest the spot.

SPX quotes (payload `spx_quotes`, derived aggregates of lake.optionsdx_spx_quotes only: personal-use licence, never
vendor rows in a table or download; caches spx_quotes_putcall / spx_quotes_spread via market_cache.static, ~3 s once):
  put/call   per session 2010-2023, SPX + SPXW put volume / call volume over every strike and expiry (vendor volume,
             NULL = 0; sessions without put or call volume dropped); 10-day = sum of puts / sum of calls over 10
             sessions. Its own series: index options stay out of the lake ratios above (complete only from 2026).
  spread     per month, puts 35-55 DTE with vendor |delta| 0.10-0.30 and bid > 0: median, 25th and 75th percentile of
             (ask - bid) / mid at the 16:00 snapshot.
Both have no 2014 and no 2021-01..06 (gap rows break the lines).
  putcall_sources  the SPX put/call panel's series, each its own line: OptionsDX (the put/call above), and from the gold
             view lake.cboe_put_call_daily (Cboe's published statistics for its own venue, not every exchange; cboe_rows, cached
             with market_cache.keyed on the view's max date and row count, so a morning load shows without a restart;
             empty until the view is deployed): 'cboe_spx' SPX + SPXW daily JSON 2019-10-07 on, with the open-interest
             ratio; 'cboe_spx_archive' spxpc.csv 2010-07..2019-10; 'cboe_index' all index options 2003 on (archives,
             then the daily JSON; before 2006-11-01 Cboe's index volume includes ETP options). 10-day = sum of puts /
             sum of calls over 10 sessions. Coverage per source in sessions (market_volatility.coverage_note), stats on
             the newest Cboe session, and the median OptionsDX / Cboe SPX volume share on common sessions (~0.16: the
             vendor's volume is a fraction of the exchange's). Cboe data: personal research use, never a download.
  spread_sources  the same spread rule per source, each its own series: OptionsDX SPX, DoltHub SPY quotes and Alpaca
             options_eod SPX / SPY snapshots (delta solved from the mid; caches eod_<source>_spread via
             market_cache.keyed on the source's max date and row count), with a per-source coverage note in months.

Cboe put/call (payload `cboe_pc`, optlab/market_cboe.py, added 2026-12-06): Cboe TOTAL / EQUITY / ETP / INDEX
  put/call volume ratios (2003 on; ETP 2006-11; before 2006-11-01 index volume includes ETP options; Cboe-venue counts), each a
  labelled series next to the lake's own ratios above (never mixed in), 10-day mean of daily ratios, percentile since
  the product starts and over 5 years; plus the open-interest put/call ratio per product (daily JSON, 2019-10-07 on).

Latest quotes (payload `latest_quotes`, {} until the first SPY/SPX chain snapshot): the newest lake.options_eod
session per ticker (SPY; SPX = SPX + SPXW roots), the expiries nearest 30 and 45 DTE, strikes within 6% of spot
(SPY close / SPX index close on or before the session), bid/ask and IV; IV = the feed's, else BSM from the mid with
r = curve, q = SPY's trailing yield (the indicative feed has no SPX IVs).

Coverage rows (putcall_sources / spread_sources) carry the series' source `key`, so the two by-source charts shade
each source's span and draw a labelled line where the next source starts (kit.tsx sourceSeams). PANELS (badges,
optlab/market_panels.py): the IV-rank panels carry premium_iv_filters (noise: IV level / rank as a filter); the flow,
GEX, spread and chain panels had no study.
"""
from __future__ import annotations

import logging
import time

import numpy as np
import pandas as pd

from optlab import bs, data, market, market_cache, market_cboe
from optlab.market_volatility import (EOD_SOURCES, EOD_VERSION, GAP_ROWS_SQL, SPX_Q_HI, SPX_Q_LO, SPX_Q_VERSION,
                                     _solve, coverage_note, eod_chain_sql, eod_key)

INDEX_ETFS = ('SPY', 'QQQ')
UNUSUAL_X = 3.0
UNUSUAL_MIN = 10000
GEX_TICKERS = ('SPY', 'QQQ', 'SPX')
GEX_MIN_CONTRACTS = 1000

# Panel badges (optlab/market_panels.py): pid -> sources the panel's numbers read and the study that tested them.
# premium_iv_filters tested IV level / IV rank as a short-option filter (noise); nothing else here has a study.
PANELS = {
    'iv_rank_hist': {'sources': ['iv_rank'], 'study': 'premium_iv_filters'},
    'iv_rank_breadth': {'sources': ['iv_rank'], 'study': 'premium_iv_filters'},
    'iv_key_etfs': {'sources': ['iv_rank', 'iv'], 'study': 'premium_iv_filters'},
    'iv_rank_movers': {'sources': ['iv_rank', 'prices'], 'study': 'premium_iv_filters'},
    'lake_putcall': {'sources': ['option_volume'], 'study': None},
    'cboe_putcall': {'sources': ['cboe'], 'study': None},
    'cboe_putcall_oi': {'sources': ['cboe'], 'study': None},
    'unusual_volume': {'sources': ['option_volume', 'prices', 'iv_rank'], 'study': None},
    'gex': {'sources': ['open_interest', 'prices', 'index_prices', 'iv', 'rates'], 'study': None},
    'spx_putcall_sources': {'sources': ['optionsdx', 'cboe'], 'study': None},
    'spx_spread_sources': {'sources': ['optionsdx', 'dolthub', 'options_eod'], 'study': None},
    'latest_chain': {'sources': ['options_eod', 'prices', 'index_prices', 'rates'], 'study': None},
}


def _sq(xs) -> str:
    return ','.join(f"'{x}'" for x in xs)


# ------------------------------------------------------------------------------------------- put/call, unusual volume

# per session and class; the ratios with their 10-day mean
PC_SQL = f"""
WITH c AS (SELECT trade_date, cv, pv, cls, ticker IN ({_sq(INDEX_ETFS)}) AS idx_etf FROM vol),
d AS (
  SELECT trade_date,
         sum(pv) FILTER (WHERE cls <> 'index') AS put_total, sum(cv) FILTER (WHERE cls <> 'index') AS call_total,
         sum(pv) FILTER (WHERE cls = 'equity') AS put_eq, sum(cv) FILTER (WHERE cls = 'equity') AS call_eq,
         sum(pv) FILTER (WHERE idx_etf) AS put_ix, sum(cv) FILTER (WHERE idx_etf) AS call_ix
  FROM c GROUP BY 1),
r AS (SELECT trade_date, put_total + call_total AS vol_total, put_total / call_total AS total,
             put_eq / call_eq AS equity, put_ix / call_ix AS index_etf FROM d WHERE call_total > 0)
SELECT trade_date AS date, vol_total, round(total, 4) AS total, round(equity, 4) AS equity, round(index_etf, 4) AS index_etf,
       round(avg(total) OVER w, 4) AS total_10d, round(avg(equity) OVER w, 4) AS equity_10d,
       round(avg(index_etf) OVER w, 4) AS index_etf_10d
FROM r WINDOW w AS (ORDER BY trade_date ROWS 9 PRECEDING) ORDER BY trade_date"""

PC_TODAY_SQL = """
WITH x AS (SELECT * FROM h QUALIFY row_number() OVER (ORDER BY date DESC) = 1),
l AS (UNPIVOT h ON total, equity, index_etf, total_10d, equity_10d, index_etf_10d INTO NAME k VALUE v),
lx AS (UNPIVOT x ON total, equity, index_etf, total_10d, equity_10d, index_etf_10d INTO NAME k VALUE v)
SELECT lx.k, any_value(lx.date) AS date, any_value(lx.v) AS last, round(avg((l.v <= lx.v)::INT), 4) AS pct,
       round(median(l.v), 4) AS med, round(min(l.v), 4) AS min, round(max(l.v), 4) AS max, count(*) AS n
FROM lx JOIN l USING (k) GROUP BY lx.k"""

UNUSUAL_SQL = f"""
WITH ds AS (SELECT DISTINCT trade_date FROM vol),
k AS (SELECT trade_date, row_number() OVER (ORDER BY trade_date DESC) AS k FROM ds QUALIFY k <= 21),
v AS (SELECT vol.ticker, k.k, vol.cv, vol.pv, vol.cv + vol.pv AS tv FROM vol JOIN k USING (trade_date)
      WHERE vol.cls <> 'index' AND vol.listed),
a AS (SELECT ticker, coalesce(sum(tv) FILTER (WHERE k > 1), 0) / 20.0 AS avg20,
             any_value(tv) FILTER (WHERE k = 1) AS vol, any_value(cv) FILTER (WHERE k = 1) AS calls,
             any_value(pv) FILTER (WHERE k = 1) AS puts
      FROM v GROUP BY 1)
SELECT (SELECT max(trade_date) FROM ds) AS date, ticker, vol::BIGINT AS vol, round(avg20)::BIGINT AS avg20,
       round(vol / nullif(avg20, 0), 2) AS mult, calls::BIGINT AS calls, puts::BIGINT AS puts,
       round(calls / vol, 4) AS call_share
FROM a WHERE vol >= {UNUSUAL_MIN} AND vol >= {UNUSUAL_X} * avg20
ORDER BY vol / nullif(avg20, 0) DESC NULLS FIRST, vol DESC LIMIT 20"""


def _unusual_enrich_sql(tickers: list[str], d) -> str:
    """The day's stock move (close_adj vs the previous traded close) and 30-day IV rank for the unusual tickers."""
    ts = _sq(tickers) or "''"
    day = f"DATE '{pd.Timestamp(d):%Y-%m-%d}'"
    return f"""
WITH px AS (SELECT symbol AS ticker, trade_date,
                   close_adj / lag(close_adj) OVER (PARTITION BY symbol ORDER BY trade_date) - 1 AS r1d
            FROM lake.prices_adjusted WHERE symbol IN ({ts}) AND traded AND close_adj > 0
              AND trade_date BETWEEN {day} - INTERVAL 10 DAY AND {day}
            QUALIFY trade_date = {day})
SELECT t.ticker, round(px.r1d, 4) AS r1d, round(ir.iv30, 4) AS iv30, round(ir.iv_rank_252, 4) AS iv_rank,
       sm.quote_type AS type
FROM (SELECT unnest([{ts}]) AS ticker) t LEFT JOIN px USING (ticker)
LEFT JOIN (SELECT ticker, iv30, iv_rank_252 FROM lake.iv_rank_daily WHERE ticker IN ({ts}) AND trade_date = {day}) ir USING (ticker)
LEFT JOIN lake.security_master sm ON sm.symbol = t.ticker"""


UNUSUAL_COUNT_SQL = f"""
WITH ds AS (SELECT DISTINCT trade_date FROM vol),
k AS (SELECT trade_date, row_number() OVER (ORDER BY trade_date DESC) AS k FROM ds QUALIFY k <= 21),
a AS (SELECT ticker, sum(cv + pv) FILTER (WHERE k > 1) / 20.0 AS avg20, sum(cv + pv) FILTER (WHERE k = 1) AS vol
      FROM vol JOIN k USING (trade_date) WHERE cls <> 'index' AND listed GROUP BY 1)
SELECT (SELECT max(trade_date) FROM ds) AS date, count(*) FILTER (WHERE vol >= {UNUSUAL_MIN} AND vol >= {UNUSUAL_X} * avg20) AS n_unusual,
       count(*) FILTER (WHERE vol >= {UNUSUAL_MIN}) AS n_active FROM a"""


# ------------------------------------------------------------------------------------------- dealer gamma

def _gex_chain_sql() -> str:
    """Every contract with OI on each full-chain OI date for GEX_TICKERS, with its bar that session, S, r, q and the
    fallback IV."""
    roots = {'SPX': ('SPX', 'SPXW')}
    rng = ' OR '.join(f"(contract >= '{r}0' AND contract < '{r}:')" for t in GEX_TICKERS for r in roots.get(t, (t,)))
    joins, rate = data.curve_rate_sql('c')
    tick = "CASE WHEN o.underlying IN ('SPX', 'SPXW') THEN 'SPX' ELSE o.underlying END"
    return f"""
WITH o AS (
  SELECT o.contract, {tick} AS ticker, o.expiration, o.kind, o.strike, o.open_interest AS oi, o.open_interest_date AS d
  FROM lake.silver.option_contract_observations o
  WHERE ({rng}) AND o.open_interest > 0 AND o.open_interest_date IS NOT NULL AND o.expiration > o.open_interest_date
  QUALIFY row_number() OVER (PARTITION BY o.contract, o.open_interest_date ORDER BY o.observed_at DESC) = 1),
dd AS (SELECT ticker, d FROM o GROUP BY ALL HAVING count(*) >= {GEX_MIN_CONTRACTS}),
sp AS (
  SELECT symbol AS ticker, trade_date AS d, close AS S FROM lake.prices_adjusted
  WHERE symbol IN ('SPY', 'QQQ') AND traded AND close > 0 AND trade_date IN (SELECT d FROM dd)
  UNION ALL
  SELECT 'SPX', trade_date, close FROM lake.silver.index_prices WHERE symbol = 'SPX' AND close > 0 AND trade_date IN (SELECT d FROM dd)),
dv AS (
  SELECT p.symbol AS ticker, p.trade_date AS d,
         coalesce((SELECT sum(amount) FROM lake.dividends_clean x WHERE x.symbol = p.symbol
                   AND x.ex_date > p.trade_date - INTERVAL 365 DAY AND x.ex_date <= p.trade_date), 0) / p.close AS q
  FROM lake.prices_adjusted p WHERE p.symbol IN ('SPY', 'QQQ') AND p.traded AND p.close > 0 AND p.trade_date IN (SELECT d FROM dd)),
b AS (
  SELECT contract, session_date AS d, close, volume FROM lake.option_bars_clean
  WHERE ({rng}) AND bar_date >= (SELECT min(d) FROM dd) - INTERVAL 14 DAY AND session_date IN (SELECT d FROM dd)
  QUALIFY row_number() OVER (PARTITION BY contract, session_date ORDER BY bar_date DESC) = 1),
c AS (
  SELECT o.*, o.d AS trade_date, o.expiration - o.d AS dte, sp.S,
         coalesce(dv.q, (SELECT q FROM dv WHERE dv.ticker = 'SPY' AND dv.d = o.d)) AS q,
         b.close, coalesce(b.volume, 0) AS volume, iv.iv30 AS iv_fb
  FROM o JOIN dd USING (ticker, d) JOIN sp USING (ticker, d) LEFT JOIN dv USING (ticker, d)
  LEFT JOIN b USING (contract, d) LEFT JOIN lake.iv_daily iv ON iv.ticker = o.ticker AND iv.trade_date = o.d)
SELECT c.ticker, c.d, c.contract, c.expiration, c.kind, c.strike, c.oi, c.dte, c.S, c.q, c.close, c.volume, c.iv_fb,
       {rate} AS r
FROM c{joins}"""


# gamma (BSM) at the spot and at a grid of hypothetical spots, all in SQL; phi(d1) = exp(-d1^2/2)/sqrt(2 pi)
GEX_BASE = """
WITH g AS (
  SELECT ticker, d, kind, strike, oi, S, q, r, iv, src, greatest(dte, 0.5) / 365.0 AS T,
         CASE WHEN kind = 'C' THEN 1 ELSE -1 END AS sgn FROM ch WHERE iv IS NOT NULL)"""

GEX_DATES_SQL = GEX_BASE + """,
x AS (SELECT *, (ln(S / strike) + (r - q + iv * iv / 2) * T) / (iv * sqrt(T)) AS d1 FROM g),
y AS (SELECT *, exp(-q * T) * exp(-d1 * d1 / 2) / sqrt(2 * pi()) / (S * iv * sqrt(T)) * oi * 100 * S * S * 0.01 AS gex FROM x)
SELECT ticker, d AS date, any_value(S) AS spot, sum(sgn * gex) AS net, sum(gex) FILTER (WHERE kind = 'C') AS calls,
       -sum(gex) FILTER (WHERE kind = 'P') AS puts, count(*) AS contracts, sum(oi) AS oi,
       sum(gex) FILTER (WHERE src = 'fallback') / sum(gex) AS fb_share,
       count(*) FILTER (WHERE src = 'fallback') / count(*) AS fb_count_share
FROM y GROUP BY ALL ORDER BY ticker, date"""

# per-strike profile on each ticker's newest OI date, strikes within +-12% of spot
GEX_STRIKES_SQL = GEX_BASE + """,
l AS (SELECT * FROM g QUALIFY d = max(d) OVER (PARTITION BY ticker)),
x AS (SELECT *, (ln(S / strike) + (r - q + iv * iv / 2) * T) / (iv * sqrt(T)) AS d1 FROM l),
y AS (SELECT *, exp(-q * T) * exp(-d1 * d1 / 2) / sqrt(2 * pi()) / (S * iv * sqrt(T)) * oi * 100 * S * S * 0.01 AS gex FROM x)
SELECT ticker, strike, round(sum(gex) FILTER (WHERE kind = 'C')) AS calls, round(-sum(gex) FILTER (WHERE kind = 'P')) AS puts,
       round(sum(sgn * gex)) AS net
FROM y WHERE strike BETWEEN 0.88 * S AND 1.12 * S GROUP BY ALL ORDER BY ticker, strike"""

# total GEX at hypothetical spots (85%-115% of spot, 0.25% steps) on each ticker's newest date; the flip = the
# sign change from - to + nearest the spot (linear between grid points)
GEX_FLIP_SQL = GEX_BASE + """,
l AS (SELECT * FROM g QUALIFY d = max(d) OVER (PARTITION BY ticker)),
grid AS (SELECT 0.85 + 0.0025 * i AS m FROM range(0, 121) t(i)),
x AS (SELECT l.ticker, l.d, l.S, grid.m, l.S * grid.m AS s1, l.*  EXCLUDE (ticker, d, S),
             (ln(l.S * grid.m / l.strike) + (l.r - l.q + l.iv * l.iv / 2) * l.T) / (l.iv * sqrt(l.T)) AS d1
      FROM l, grid),
p AS (SELECT ticker, d, any_value(S) AS S, m, any_value(s1) AS s1,
             sum(sgn * exp(-q * T) * exp(-d1 * d1 / 2) / sqrt(2 * pi()) / (s1 * iv * sqrt(T)) * oi * 100 * s1 * s1 * 0.01) AS net
      FROM x GROUP BY ticker, d, m),
z AS (SELECT *, lag(net) OVER w AS pn, lag(s1) OVER w AS ps FROM p WINDOW w AS (PARTITION BY ticker ORDER BY m))
SELECT ticker, d AS date, any_value(S) AS spot,
       arg_min(ps + (s1 - ps) * (0 - pn) / (net - pn), abs(m - 1)) FILTER (WHERE pn < 0 AND net >= 0) AS flip,
       list(round(s1, 2) ORDER BY m) AS grid_spot, list(round(net) ORDER BY m) AS grid_net
FROM z GROUP BY ALL ORDER BY ticker"""


def _gex(q) -> dict:
    ch = q(_gex_chain_sql())
    if ch.empty:
        return {'dates': [], 'strikes': [], 'flip': []}
    T = np.maximum(ch.dte.to_numpy(float), 0.5) / 365.0
    ok = (ch.volume.to_numpy() >= 1) & (ch.close.fillna(0).to_numpy(float) >= 0.05)
    iv = np.full(len(ch), np.nan)
    if ok.any():
        iv[ok] = bs.implied_vol(ch.close.to_numpy(float)[ok], (ch.kind == 'C').to_numpy()[ok], ch.S.to_numpy(float)[ok],
                                ch.strike.to_numpy(float)[ok], T[ok], ch.r.fillna(0).to_numpy(float)[ok],
                                ch.q.fillna(0).to_numpy(float)[ok])
    own = ~np.isnan(iv)
    ch = ch.assign(iv=np.where(own, iv, ch.iv_fb.to_numpy(float)), src=np.where(own, 'own', 'fallback'))
    ch = ch[['ticker', 'd', 'kind', 'strike', 'oi', 'S', 'q', 'r', 'iv', 'src', 'dte']].assign(
        q=lambda x: x.q.fillna(0), r=lambda x: x.r.fillna(0))
    res, _ = market.parallel({'dates': lambda: q(GEX_DATES_SQL, ch=ch), 'strikes': lambda: q(GEX_STRIKES_SQL, ch=ch),
                              'flip': lambda: q(GEX_FLIP_SQL, ch=ch)}, q)
    st = res['strikes']
    return {'dates': market.records(res['dates']), 'flip': market.records(res['flip']),
            'strikes': {t: market.cols(st[st.ticker == t].drop(columns='ticker')) for t in st.ticker.unique()}}


# ------------------------------------------------------------------------------------------- SPX (quotes), 2010-2023
# Derived aggregates of lake.optionsdx_spx_quotes only (personal-use licence: never vendor rows in a table or download).

SPX_PC_SQL = f"""
WITH d AS (
  SELECT quote_date AS trade_date, sum(volume) FILTER (WHERE kind = 'P') AS pv, sum(volume) FILTER (WHERE kind = 'C') AS cv
  FROM lake.optionsdx_spx_quotes WHERE quote_date BETWEEN DATE '{SPX_Q_LO}' AND DATE '{SPX_Q_HI}' GROUP BY 1)
SELECT trade_date, pv::BIGINT AS pv, cv::BIGINT AS cv FROM d WHERE cv > 0 AND pv > 0 ORDER BY 1"""

# ~45 DTE (35-55 days) 10-30 delta puts with a bid, median spread as a share of the mid per month
SPREAD_DTE = (35, 55)
SPREAD_DELTA = (0.10, 0.30)
SPX_SPREAD_SQL = f"""
SELECT date_trunc('month', quote_date)::DATE AS month, median(spread_pct) AS med, quantile_cont(spread_pct, 0.25) AS p25,
       quantile_cont(spread_pct, 0.75) AS p75, median(spread) AS med_pts, count(*) AS n
FROM lake.optionsdx_spx_quotes
WHERE quote_date BETWEEN DATE '{SPX_Q_LO}' AND DATE '{SPX_Q_HI}' AND kind = 'P'
  AND dte_days BETWEEN {SPREAD_DTE[0]} AND {SPREAD_DTE[1]} AND abs(delta) BETWEEN {SPREAD_DELTA[0]} AND {SPREAD_DELTA[1]}
  AND bid > 0 AND mid > 0
GROUP BY 1 ORDER BY 1"""


# ------------------------------------------------------------------------------------------- Cboe market statistics
# lake.cboe_put_call_daily (gold view over Cboe's published statistics: daily JSON from 2019-10-07, put/call CSV
# archives 2003-2019). Personal research use only: aggregates on a chart, never rows in a download.

CBOE_VERSION = '1'
CBOE_PRODUCTS = ('SPX', 'INDEX')
CBOE_SQL = f"""
SELECT trade_date, product, source, call_volume::BIGINT AS cv, put_volume::BIGINT AS pv, call_oi::BIGINT AS coi,
       put_oi::BIGINT AS poi
FROM lake.cboe_put_call_daily WHERE product IN ({_sq(CBOE_PRODUCTS)}) AND call_volume > 0 AND put_volume > 0
ORDER BY trade_date"""
# key -> (label, product, source filter): each its own line; the SPX archive (spxpc.csv, 2010-07..2019-10) and the
# daily JSON (2019-10-07 on) meet with no missing session but are different files, so they stay separate series.
CBOE_SERIES = {
    'cboe_spx': ('SPX + SPXW (Cboe)', 'SPX', "source = 'daily_json'"),
    'cboe_spx_archive': ('SPX (Cboe archive)', 'SPX', "source <> 'daily_json'"),
    'cboe_index': ('All index options (Cboe)', 'INDEX', 'true'),
}


def cboe_rows(q=data.q) -> pd.DataFrame:
    """SPX and all-index volume and open interest per session from lake.cboe_put_call_daily, cached with
    market_cache.keyed on the view's max date and row count (a new morning load shows without a restart). Empty
    until the view exists (it is deployed with the Cboe stage)."""
    try:
        k = q(f"SELECT max(trade_date)::VARCHAR AS d, count(*) AS n FROM lake.cboe_put_call_daily "
              f"WHERE product IN ({_sq(CBOE_PRODUCTS)})")
    except Exception as e:  # noqa: BLE001 - the view is not deployed yet: the panel keeps its other series
        logging.getLogger('uvicorn.error').info('cboe_put_call_daily unavailable: %s', str(e).splitlines()[0])
        return pd.DataFrame(columns=['trade_date', 'product', 'source', 'cv', 'pv', 'coi', 'poi'])
    return market_cache.keyed('cboe_putcall', f'{k.d.iloc[0]}/{int(k.n.iloc[0])}', lambda: q(CBOE_SQL),
                              version=CBOE_VERSION)


def _putcall_sources(dx: pd.DataFrame, q) -> dict:
    """Payload spx_quotes.putcall_sources: the SPX put/call volume ratio per source, each its own series (daily,
    10-day = sum of puts / sum of calls over 10 sessions; the Cboe daily JSON also the open-interest ratio), with gap
    rows, a per-source coverage note from lake.sessions, and stats on the newest Cboe session."""
    cb = cboe_rows(q)
    frames = [('optionsdx', 'SPX quotes (OptionsDX)',
               q("SELECT trade_date, pv, cv, NULL::BIGINT AS poi, NULL::BIGINT AS coi FROM dx", dx=dx) if len(dx) else dx)]
    for key, (label, product, where) in CBOE_SERIES.items():
        frames.append((key, label, q(f"SELECT trade_date, pv, cv, poi, coi FROM cb WHERE product = '{product}' AND {where}",
                                     cb=cb) if len(cb) else cb))
    series, cov = [], []
    for key, label, df in frames:
        if df is None or df.empty:
            continue
        h = q("""SELECT trade_date AS date, round(pv / cv, 4) AS ratio,
                        round(sum(pv) OVER w / sum(cv) OVER w, 4) AS ratio_10d,
                        round(poi / nullif(coi, 0), 4) AS oi_ratio, pv + cv AS vol
                 FROM df WINDOW w AS (ORDER BY trade_date ROWS 9 PRECEDING) ORDER BY 1""", df=df)
        series.append({'key': key, 'label': label, 'start': f'{pd.Timestamp(h.date.iloc[0]):%Y-%m-%d}',
                       'end': f'{pd.Timestamp(h.date.iloc[-1]):%Y-%m-%d}', 'sessions': len(h),
                       'has_oi': bool(h.oi_ratio.notna().any()),
                       'history': market.cols(q(GAP_ROWS_SQL, h=h))})
        cov.append(coverage_note(label, h.date, key=key))
    stats = None
    spx = cb[(cb['product'] == 'SPX') & (cb.source == 'daily_json')] if len(cb) else cb
    if len(spx):
        st = q("""WITH h AS (SELECT trade_date, pv / cv AS r, sum(pv) OVER w / sum(cv) OVER w AS r10,
                                   poi / nullif(coi, 0) AS oir, pv + cv AS vol
                            FROM spx WINDOW w AS (ORDER BY trade_date ROWS 9 PRECEDING))
                  SELECT max(trade_date) AS date, arg_max(r, trade_date) AS last, arg_max(r10, trade_date) AS last_10d,
                         arg_max(oir, trade_date) AS oi_last, median(r) AS med, quantile_cont(r, 0.1) AS p10,
                         quantile_cont(r, 0.9) AS p90, arg_max(vol, trade_date) AS vol_last, count(*) AS n FROM h""", spx=spx)
        stats = market.records(st)[0]
        stats['date'] = f"{pd.Timestamp(stats['date']):%Y-%m-%d}"
    # OptionsDX volume vs Cboe's on the sessions both have (the vendor's volume is a fraction of the exchange's)
    share = None
    if len(dx) and len(cb):
        r = q("""SELECT median((d.pv + d.cv) / (c.pv + c.cv)) AS m, count(*) AS n FROM dx d
                 JOIN cb c ON c.trade_date = d.trade_date AND c.product = 'SPX'""", dx=dx, cb=cb)
        if int(r.n.iloc[0]):
            share = {'median': float(r.m.iloc[0]), 'sessions': int(r.n.iloc[0])}
    return {'series': series, 'coverage': [c for c in cov if c], 'cboe': stats, 'optionsdx_volume_share': share}


def _spx_quotes_panels(q) -> dict:
    """SPX put/call volume ratio per session and the monthly bid/ask spread, both 2010-2023 (cached once)."""
    pc = market_cache.static('spx_quotes_putcall', lambda: q(SPX_PC_SQL), version=SPX_Q_VERSION)
    sp = market_cache.static('spx_quotes_spread', lambda: q(SPX_SPREAD_SQL), version=SPX_Q_VERSION)
    out = {'putcall': None, 'spread': None}
    if len(pc):
        h = q("""SELECT trade_date AS date, round(pv / cv, 4) AS ratio,
                        round(sum(pv) OVER w / sum(cv) OVER w, 4) AS ratio_10d, pv + cv AS vol
                 FROM pc WINDOW w AS (ORDER BY trade_date ROWS 9 PRECEDING) ORDER BY 1""", pc=pc)
        st = q("""SELECT min(date) AS start, max(date) AS end, count(*) AS n, median(ratio) AS med,
                         quantile_cont(ratio, 0.1) AS p10, quantile_cont(ratio, 0.9) AS p90,
                         median(vol) FILTER (WHERE year(date) = 2010) AS vol_2010,
                         median(vol) FILTER (WHERE year(date) = 2023) AS vol_2023 FROM h""", h=h)
        out['putcall'] = {'history': market.cols(q(GAP_ROWS_SQL, h=h)), 'stats': market.records(st)[0]}
    if len(sp):
        h = q("""SELECT month AS date, round(med, 4) AS med, round(p25, 4) AS p25, round(p75, 4) AS p75,
                        round(med_pts, 2) AS med_pts, n FROM sp ORDER BY 1""", sp=sp)
        st = q("""SELECT min(date) AS start, max(date) AS end, count(*) AS months,
                         arg_min(med, date) AS first, arg_max(med, date) AS last, max(med) AS worst,
                         arg_max(date, med) AS worst_date FROM h""", h=h)
        out['spread'] = {'history': market.cols(q(GAP_ROWS_SQL.replace('> 20', '> 40'), h=h)), 'stats': market.records(st)[0],
                         'dte': list(SPREAD_DTE), 'delta': list(SPREAD_DELTA)}
    out['spread_sources'] = _spread_sources(sp, q)
    out['putcall_sources'] = _putcall_sources(pc, q)
    return out


def eod_spread_rows(key: str, q=data.q) -> pd.DataFrame:
    """A growing source's monthly put spread, the OptionsDX panel's rule: puts SPREAD_DTE days out, |delta|
    SPREAD_DELTA (delta solved from the mid by BSM: the Alpaca SPX rows carry none), bid > 0; median and quartiles of
    (ask - bid) / mid. Cached with market_cache.keyed on the source's max date and row count."""
    def build():
        ch = q(eod_chain_sql(key, *SPREAD_DTE))
        ch = ch[ch.kind == 'P']
        if ch.empty:
            return pd.DataFrame(columns=['month', 'med', 'p25', 'p75', 'med_pts', 'n'])
        ch = _solve(ch)[['trade_date', 'bid', 'ask', 'mid', 'delta']]
        return q(f"""SELECT date_trunc('month', trade_date)::DATE AS month, median((ask - bid) / mid) AS med,
                            quantile_cont((ask - bid) / mid, 0.25) AS p25, quantile_cont((ask - bid) / mid, 0.75) AS p75,
                            median(ask - bid) AS med_pts, count(*) AS n
                     FROM ch WHERE abs(delta) BETWEEN {SPREAD_DELTA[0]} AND {SPREAD_DELTA[1]} AND bid > 0 AND mid > 0
                     GROUP BY 1 ORDER BY 1""", ch=ch)
    return market_cache.keyed(f'eod_{key}_spread', eod_key(key, q), build, version=EOD_VERSION)


def _month_coverage(label: str, months, key: str | None = None) -> dict | None:
    """A monthly series' span and its runs of missing months (`key` = the series' source key, for the chart's seams)."""
    m = pd.DatetimeIndex(sorted(pd.to_datetime(pd.Index(months).dropna().unique())))
    if not len(m):
        return None
    allm = pd.date_range(m[0], m[-1], freq='MS')
    miss = [x for x in allm if x not in set(m)]
    gaps, run = [], []
    for x in miss:
        if run and (x.year * 12 + x.month) - (run[-1].year * 12 + run[-1].month) != 1:
            gaps.append(run)
            run = []
        run.append(x)
    if run:
        gaps.append(run)
    return {**({'key': key} if key else {}), 'label': label, 'start': f'{m[0]:%Y-%m}', 'end': f'{m[-1]:%Y-%m}', 'months': len(m),
            'gaps': [{'start': f'{g[0]:%Y-%m}', 'end': f'{g[-1]:%Y-%m}', 'months': len(g)}
                     for g in sorted(sorted(gaps, key=len, reverse=True)[:6], key=lambda g: g[0])],
            'more_gaps': max(0, len(gaps) - 6)}


def _spread_sources(sp: pd.DataFrame, q) -> dict:
    """Payload spx_quotes.spread_sources: the monthly median spread per source (OptionsDX SPX, DoltHub SPY, Alpaca
    SPX / SPY), each its own series with gap rows, and the coverage note computed from them."""
    rows = [('optionsdx', 'SPX quotes (OptionsDX)', sp)]
    for k in EOD_SOURCES:
        try:
            rows.append((k, EOD_SOURCES[k][0], eod_spread_rows(k, q)))
        except Exception as e:  # noqa: BLE001 - a growing source must not break the tab
            logging.getLogger('uvicorn.error').warning('market spread source %s failed: %s', k, e)
    series, cov = [], []
    for key, label, df in rows:
        if df is None or df.empty:
            continue
        h = q("""SELECT month AS date, round(med, 4) AS med, round(p25, 4) AS p25, round(p75, 4) AS p75, n
                 FROM df ORDER BY 1""", df=df)
        series.append({'key': key, 'label': label, 'start': f'{pd.Timestamp(h.date.iloc[0]):%Y-%m}',
                       'end': f'{pd.Timestamp(h.date.iloc[-1]):%Y-%m}', 'months': len(h),
                       'history': market.cols(q(GAP_ROWS_SQL.replace('> 20', '> 40'), h=h))})
        cov.append(_month_coverage(label, h.date, key=key))
    return {'series': series, 'coverage': cov}


# ------------------------------------------------------------------------------------------- latest SPY/SPX quotes

LATEST_TARGETS = (30, 45)
LATEST_BAND = 0.06            # strikes within +-6% of spot
def _latest_sql() -> str:
    """The newest options_eod snapshot per ticker (SPY; SPX = SPX + SPXW roots), on the expiries nearest LATEST_TARGETS
    DTE, strikes within LATEST_BAND of spot, with S, r (Treasury curve at the DTE) and q (SPY trailing-12-month
    dividend yield, used for SPX too)."""
    joins, rate = data.curve_rate_sql('c')
    return f"""
WITH o AS (
  SELECT CASE WHEN regexp_extract(contract, '^(.+?)[0-9]{{6}}[CP][0-9]{{8}}$', 1) IN ('SPX', 'SPXW') THEN 'SPX' ELSE 'SPY' END AS ticker,
         contract, session_date, expiration, strike, kind, bid, ask, iv
  FROM lake.options_eod
  WHERE (contract >= 'SPY0' AND contract < 'SPY:') OR (contract >= 'SPX0' AND contract < 'SPX:')
     OR (contract >= 'SPXW0' AND contract < 'SPXW:')),
l AS (SELECT * FROM o QUALIFY session_date = max(session_date) OVER (PARTITION BY ticker)),
sp AS (
  SELECT 'SPY' AS ticker, close AS S FROM lake.prices_adjusted
  WHERE symbol = 'SPY' AND traded AND trade_date <= (SELECT max(session_date) FROM l WHERE ticker = 'SPY')
  QUALIFY trade_date = max(trade_date) OVER ()
  UNION ALL
  SELECT 'SPX', close FROM lake.silver.index_prices
  WHERE symbol = 'SPX' AND close > 0 AND trade_date <= (SELECT max(session_date) FROM l WHERE ticker = 'SPX')
  QUALIFY trade_date = max(trade_date) OVER ()),
dq AS (
  SELECT coalesce((SELECT sum(amount) FROM lake.dividends_clean WHERE symbol = 'SPY'
                   AND ex_date > p.trade_date - INTERVAL 365 DAY AND ex_date <= p.trade_date), 0) / p.close AS q
  FROM lake.prices_adjusted p WHERE p.symbol = 'SPY' AND p.traded AND p.close > 0
  QUALIFY p.trade_date = max(p.trade_date) OVER ()),
ex AS (SELECT DISTINCT ticker, session_date, expiration, expiration - session_date AS dte FROM l),
pick AS (
  SELECT t.tgt, ex.* FROM ex, (SELECT unnest([{','.join(map(str, LATEST_TARGETS))}]) AS tgt) t
  QUALIFY row_number() OVER (PARTITION BY ex.ticker, t.tgt ORDER BY abs(ex.dte - t.tgt), ex.dte) = 1),
c AS (
  SELECT l.ticker, min(pick.tgt) AS tgt, l.session_date AS trade_date, l.expiration, any_value(pick.dte) AS dte,
         any_value(sp.S) AS S, l.strike, l.kind, any_value(l.bid) AS bid, any_value(l.ask) AS ask, any_value(l.iv) AS iv
  FROM l JOIN pick USING (ticker, session_date, expiration) JOIN sp USING (ticker)
  WHERE l.strike BETWEEN (1 - {LATEST_BAND}) * sp.S AND (1 + {LATEST_BAND}) * sp.S
  GROUP BY l.ticker, l.session_date, l.expiration, l.strike, l.kind)
SELECT c.ticker, c.tgt, c.trade_date AS date, c.expiration, c.dte, c.S, c.strike, c.kind, c.bid, c.ask, c.iv,
       coalesce({rate}, 0) AS r, coalesce((SELECT q FROM dq), 0) AS q
FROM c{joins}
ORDER BY c.ticker, c.tgt, c.strike, c.kind"""


def _latest_quotes(q) -> dict:
    """Per ticker (SPY, SPX = SPX + SPXW roots) the newest options_eod snapshot's expiries nearest 30 and 45 DTE:
    bid/ask/IV by strike within +-6% of spot (one expiry when both targets pick the same). IV = the feed's when
    present, else solved from the mid by BSM (SPX/SPXW rows carry none). {} when there is no SPY/SPX snapshot yet."""
    df = q(_latest_sql())
    if df.empty:
        return {}
    mid = (df.bid + df.ask) / 2
    ok = (df.bid > 0) & (df.ask >= df.bid)
    T = np.maximum(df.dte.to_numpy(float), 0.5) / 365.0
    solved = bs.implied_vol(np.where(ok, mid, np.nan), (df.kind == 'C').to_numpy(), df.S.to_numpy(float),
                            df.strike.to_numpy(float), T, df.r.to_numpy(float), df.q.to_numpy(float))
    df = df.assign(iv=df.iv.where(df.iv.notna(), pd.Series(np.where(ok, solved, np.nan), index=df.index)))
    out = {}
    for (tk, tgt), g in df.groupby(['ticker', 'tgt'], sort=True):
        w = q("""SELECT strike,
                        any_value(bid) FILTER (WHERE kind = 'C') AS c_bid, any_value(ask) FILTER (WHERE kind = 'C') AS c_ask,
                        round(any_value(iv) FILTER (WHERE kind = 'C'), 4) AS c_iv,
                        any_value(bid) FILTER (WHERE kind = 'P') AS p_bid, any_value(ask) FILTER (WHERE kind = 'P') AS p_ask,
                        round(any_value(iv) FILTER (WHERE kind = 'P'), 4) AS p_iv
                 FROM g GROUP BY strike ORDER BY strike""", g=g)
        r0 = g.iloc[0]
        out.setdefault(tk, []).append({'target': int(tgt), 'date': f'{pd.Timestamp(r0.date):%Y-%m-%d}',
                                       'expiration': f'{pd.Timestamp(r0.expiration):%Y-%m-%d}', 'dte': int(r0.dte),
                                       'spot': float(r0.S), 'strikes': market.cols(w)})
    return out


# ------------------------------------------------------------------------------------------- build

# payload cboe_pc (optlab/market_cboe.py): the long Cboe put/call history next to the lake's own ratios, each product
# its own labelled series; also the open-interest put/call panel (daily JSON, 2019-10-07 on)
CBOE_FLOW_PRODUCTS = ('TOTAL', 'EQUITY', 'ETP', 'INDEX')


def option_volume_rows(q=data.q) -> pd.DataFrame:
    """Call and put contract volume per (session, ticker) since 2024-02 with the ticker's class, from the gold table
    lake.option_volume_daily (one row per kind there). Columns: trade_date, ticker, cls, listed, cv, pv. The one data
    source of the put/call and unusual-volume panels. Only sessions with stock options: index roots trade overnight and
    on holidays, so the newest session can hold just those bars until its daily bars load (2026-11-27 had 8 tickers).
    listed = the ticker is listed today (gold LOGIC_VERSION 4); the market-wide put/call history keeps every row
    (delisted names on the sessions they traded), the ticker lists (unusual volume) keep listed tickers only. A gold
    table built before the column existed reads as all listed."""
    has_listed = len(q("SELECT 1 FROM duckdb_columns() WHERE database_name = 'lake' AND table_name = "
                       "'option_volume_daily' AND column_name = 'listed'")) > 0
    listed = 'coalesce(bool_and(listed), true)' if has_listed else 'true'  # NULL: added, not yet built
    return q(f"""WITH v AS (
                  SELECT trade_date, ticker, any_value(class) AS cls, {listed} AS listed,
                         coalesce(sum(volume) FILTER (WHERE kind = 'C'), 0)::BIGINT AS cv,
                         coalesce(sum(volume) FILTER (WHERE kind = 'P'), 0)::BIGINT AS pv
                  FROM lake.option_volume_daily GROUP BY trade_date, ticker)
                SELECT * FROM v WHERE trade_date IN (SELECT trade_date FROM v WHERE cls = 'equity')""").astype(
        {'cls': 'category'})


def _volume_panels(q) -> dict:
    """The per-(session, ticker) volume, then put/call and unusual volume aggregated on it in DuckDB."""
    vol = option_volume_rows(q)
    pc = q(PC_SQL, vol=vol)
    pc_today = q(PC_TODAY_SQL, h=pc)
    un = q(UNUSUAL_SQL, vol=vol)
    if len(un):
        ex = q(_unusual_enrich_sql(un.ticker.tolist(), un.date.iloc[0]))
        un = q('SELECT u.* EXCLUDE (date), e.* EXCLUDE (ticker) FROM un u LEFT JOIN ex e USING (ticker) '
               'ORDER BY u.mult DESC, u.vol DESC', un=un, ex=ex)
    ucount = q(UNUSUAL_COUNT_SQL, vol=vol)
    return {
        'putcall': {'history': market.cols(pc), 'stats': {r['k']: r for r in market.records(pc_today)}},
        'unusual': {'rows': market.records(un), **(market.records(ucount)[0] if len(ucount) else {}),
                    'min_volume': UNUSUAL_MIN, 'multiple': UNUSUAL_X},
    }


def build(q=data.q) -> dict:
    t0 = time.time()
    jobs = {k: (lambda k=k: market.shared(k, q)) for k in ('breadth', 'hist', 'movers', 'key_iv')}
    jobs['volume'] = lambda: _volume_panels(q)
    jobs['gex'] = lambda: _gex(q)
    jobs['spx_quotes'] = lambda: _spx_quotes_panels(q)
    jobs['latest'] = lambda: _latest_quotes(q)
    jobs['cboe'] = lambda: market_cboe.subset(q, CBOE_FLOW_PRODUCTS)
    res, timings = market.parallel(jobs, q)
    b = res['breadth']
    return {
        **market.meta(t0, timings, b['date'].iloc[-1] if len(b) else None),
        'breadth': {'min_obs': market.IV_MIN_OBS, 'history': market.cols(b),
                    'today': b.iloc[-1].to_dict() if len(b) else None,
                    'histogram': market.records(res['hist']), 'movers': market.records(res['movers']),
                    'key': sorted(market.records(res['key_iv']), key=lambda r: market.KEY_IV.index(r['ticker']))},
        **res['volume'],
        'gex': {**res['gex'], 'min_contracts': GEX_MIN_CONTRACTS},
        'spx_quotes': res['spx_quotes'],
        'latest_quotes': res['latest'],
        'cboe_pc': res['cboe'],
    }
