"""Gold market history: breadth, SPY skew, implied correlation and option volume per session, the heavy history the
Optlab Market dashboard used to cache locally (backtest/optlab/market_*.py; the rules here are copied from there so
the numbers match). scripts/derive.py calls build_all() on every run; scripts/build_gold.py runs it alone.

    market_breadth_daily       one row per session: US common stock universe, advancers/decliners/unchanged, above
                               the 50/200-day average, new 52-week highs/lows (prices_adjusted, 2016 on)
    spy_skew_daily             SPY 30-day 25-delta put / call IV, ATM IV, skew, put/ATM (Black-Scholes IV solved from
                               option bar closes, 2024-02 on)
    implied_correlation_daily  SPY 30-day IV vs the cap-weighted top-50 basket (implied correlation, dispersion,
                               coverage), plus the 20-session realized correlation of the 11 sector ETFs (2019 on)
    option_volume_daily        contract volume per (session, underlying ticker, kind) with the ticker's class

Incremental rule: these come from prices and option bars, which arrive by session, so the watermark is the newest
stored trade_date: a run recomputes the last REDO_SESSIONS sessions stored (late bars, a session finished after the
last run, iv_daily refreshed after derive) plus anything newer, reading the lookback each needs (breadth: all of
it), and replaces that range in ONE transaction (delete trade_date >= since, insert). market_breadth_daily also
watermarks on arrival (ARRIVALS): prices that arrived since its last build (max derived_at - OVERLAP) for an older
session move `since` back to that session, and everything from there forward is recomputed. An incremental run gives the
same rows as a full one for those sessions (floating-point sums may differ in the last bits). Full rebuild: --full, an empty table, or a
stored logic_version that differs from LOGIC_VERSION; built in a temp table first and written only when it holds at
least gold_build.MIN_SHARE_OF_PREVIOUS of the current rows. Older sessions keep the values of the run that wrote
them: a split or dividend recorded later changes prices_adjusted history (on today's basis) and a backfill of old
bars adds data, and both reach stored sessions only on --full (docs/ETL.md section 7.7).
The version check, the guarded write and build_all() are gold_build.py's.
"""
from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import date
from functools import partial
from typing import TYPE_CHECKING, Any

import numpy as np

from stock_lake.core import gold_build
from stock_lake.core.lake import column_types
from stock_lake.core.sqlparts import (CLASS_ROOT_MAP, INDEX_TICKERS, RAW_SIP, VOLUME_ROOT_TICKER, cum_factor,
                                      index_ticker_case, sql_in)

if TYPE_CHECKING:
    import duckdb

# option_volume_daily 2: SPXO (Cboe AM-settled SPX weeklies) classed 'index' (sqlparts.INDEX_TICKERS); 3: SPXO volume
# counted under ticker SPX (sqlparts.INDEX_ROOT_TICKER); 4: class by security type whatever the listing status today
# (VOLUME_CLASS: delisted, acquired and renamed names were 'other'), plus volume_adj (split-adjusted contracts) and
# premium_usd (contracts x VWAP x 100) and listed (the ticker is listed today: LISTED_EXPR).
# market_breadth_daily 2: silver.prices drops runs of 20+ zero-volume placeholder bars (contracts.placeholder_run), so
# halted / delisted names leave the universe and the unchanged counts.
LOGIC_VERSION = {'market_breadth_daily': 2, 'spy_skew_daily': 1, 'implied_correlation_daily': 1,
                 'option_volume_daily': 4}
REDO_SESSIONS = 5
OPTIONS_START = '2024-02-01'

# ------------------------------------------------------------------------------------------- market_breadth_daily
# backtest/optlab/market_breadth.py (version 1): universe and per-session counts, unchanged.
MIN_PRICE = 5.0
MIN_DV20 = 1e6
NAME_EXCLUDE = (r'(?i)warrant|\bwts?\b|\brights?\b|preferred|\bnotes?\b|debenture|\bbonds?\b|\betf\b|\betn\b|\bfund\b'
                r'|ishares|proshares|direxion|\bspdr\b|invesco|vaneck|wisdomtree|powershares|\btest\b|blank check'
                r'|\bacquisition (corp|co\b|company|ltd|inc|holdings)|\bunits?\b'
                r'|depositary shares, each representing (1/|a 1/|one[- ])')
BREADTH_UNIVERSE = f"""
SELECT m.symbol FROM lake.security_master m
WHERE coalesce(m.quote_type, 'EQUITY') IN ('EQUITY', 'NONE')
  AND regexp_full_match(m.symbol, '[A-Z]{{1,5}}(\\.[A-TV-Z])?')
  AND NOT (length(m.symbol) = 5 AND right(m.symbol, 1) IN ('W', 'U', 'R') AND coalesce(m.exchange, 'NASDAQ') = 'NASDAQ')
  AND NOT regexp_matches(coalesce(m.name, ''), '{NAME_EXCLUDE}')
  AND NOT (m.quote_type IS NULL AND coalesce(m.exchange, '') IN ('ARCA', 'BATS'))
  AND coalesce(m.industry, '') <> 'Shell Companies'
  AND m.symbol NOT IN (SELECT symbol FROM lake.silver.fund_profiles)"""


def breadth_sql(since: date | str | None):
    """Every run reads the whole price history (2016 on, ~4 s) and keeps sessions >= since. The dashboard cache read
    420 days back instead, which drops symbols whose last 200/252 bars span more than that (halted or thinly traded
    names): its incremental sessions differ from a full build (79 of 2,728 sessions on 2026-11-09; 2026-11-06 above
    the 200-day 48.83% vs 48.89% here). Reading everything keeps an incremental run equal to a full one."""
    out = '' if since is None else f"AND trade_date >= DATE '{since}'"
    return f"""
WITH u AS ({BREADTH_UNIVERSE}),
p AS (
  SELECT p.symbol, p.trade_date, p.close, p.close_adj, p.traded,
    avg(p.close * p.volume) OVER (w ROWS 19 PRECEDING) AS dv20,
    CASE WHEN count(*) OVER (w ROWS 49 PRECEDING) = 50 THEN avg(p.close_adj) OVER (w ROWS 49 PRECEDING) END AS sma50,
    CASE WHEN count(*) OVER (w ROWS 199 PRECEDING) = 200 THEN avg(p.close_adj) OVER (w ROWS 199 PRECEDING) END AS sma200,
    CASE WHEN count(*) OVER (w ROWS 251 PRECEDING) = 252 THEN max(p.close_adj) OVER (w ROWS 251 PRECEDING) END AS hi252,
    CASE WHEN count(*) OVER (w ROWS 251 PRECEDING) = 252 THEN min(p.close_adj) OVER (w ROWS 251 PRECEDING) END AS lo252,
    lag(p.close_adj) OVER w AS prev
  FROM lake.prices_adjusted p SEMI JOIN u USING (symbol)
  WHERE p.close_adj > 0
  WINDOW w AS (PARTITION BY p.symbol ORDER BY p.trade_date))
SELECT trade_date, count(*)::INTEGER AS universe,
  count(*) FILTER (WHERE close_adj > prev)::INTEGER AS advancers,
  count(*) FILTER (WHERE close_adj < prev)::INTEGER AS decliners,
  count(*) FILTER (WHERE close_adj = prev)::INTEGER AS unchanged,
  count(sma50)::INTEGER AS n50, count(*) FILTER (WHERE close_adj > sma50)::INTEGER AS above50,
  count(sma200)::INTEGER AS n200, count(*) FILTER (WHERE close_adj > sma200)::INTEGER AS above200,
  count(hi252)::INTEGER AS n252, count(*) FILTER (WHERE close_adj >= hi252)::INTEGER AS new_highs,
  count(*) FILTER (WHERE close_adj <= lo252)::INTEGER AS new_lows,
  count(*) FILTER (WHERE close_adj > sma50) / nullif(count(sma50), 0) AS pct_above50,
  count(*) FILTER (WHERE close_adj > sma200) / nullif(count(sma200), 0) AS pct_above200
FROM p WHERE traded AND close >= {MIN_PRICE} AND dv20 >= {MIN_DV20} {out}
GROUP BY 1"""


# ------------------------------------------------------------------------------------------------ spy_skew_daily
# backtest/optlab/market_volatility.py (version 1) and optlab/bs.py, ported: no scipy here, so the normal CDF is
# erfc's Chebyshev fit (Numerical Recipes erfcc, fractional error < 1.2e-7: IVs agree to ~1e-6).
SIG_LO, SIG_HI = 0.005, 4.0

# Treasury par curve per session as (days, rate) points, from rates_daily (fractions)
CURVE_SQL = """(SELECT trade_date, days::INTEGER AS days, r FROM (UNPIVOT (
      SELECT trade_date, r_1m AS "30", r_2m AS "61", r_3m AS "91", r_4m AS "122", r_6m AS "182", r_1y AS "365",
             r_2y AS "730", r_3y AS "1095", r_5y AS "1826" FROM lake.rates_daily)
    ON COLUMNS(* EXCLUDE trade_date) INTO NAME days VALUE r))"""


def _ndtr(x: np.ndarray | float):
    z = np.abs(x) / math.sqrt(2.0)
    t = 1.0 / (1.0 + 0.5 * z)
    erfc = t * np.exp(-z * z - 1.26551223 + t * (1.00002368 + t * (0.37409196 + t * (0.09678418 + t * (
        -0.18628806 + t * (0.27886807 + t * (-1.13520398 + t * (1.48851587 + t * (-0.82215223 + t * 0.17087277)))))))))
    return np.where(x >= 0, 1.0 - 0.5 * erfc, 0.5 * erfc)


def _d1(S: np.ndarray | float, K: np.ndarray | float, T: np.ndarray | float, r: np.ndarray | float, q: np.ndarray | float, sig: np.ndarray | float):
    return (np.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * np.sqrt(T))


def bs_price(is_call: np.ndarray | bool, S: np.ndarray | float, K: np.ndarray | float, T: np.ndarray | float, r: np.ndarray | float, q: np.ndarray | float, sig: np.ndarray | float):
    T = np.maximum(T, 1e-6)
    d1 = _d1(S, K, T, r, q, sig)
    d2 = d1 - sig * np.sqrt(T)
    call = S * np.exp(-q * T) * _ndtr(d1) - K * np.exp(-r * T) * _ndtr(d2)
    put = K * np.exp(-r * T) * _ndtr(-d2) - S * np.exp(-q * T) * _ndtr(-d1)
    return np.where(is_call, call, put)


def bs_delta(is_call: np.ndarray | bool, S: np.ndarray | float, K: np.ndarray | float, T: np.ndarray | float, r: np.ndarray | float, q: np.ndarray | float, sig: np.ndarray | float):
    T = np.maximum(T, 1e-6)
    d1 = _d1(S, K, T, r, q, sig)
    return np.where(is_call, np.exp(-q * T) * _ndtr(d1), -np.exp(-q * T) * _ndtr(-d1))


def implied_vol(px: np.ndarray | float, is_call: np.ndarray | bool, S: np.ndarray | float, K: np.ndarray | float, T: np.ndarray | float, r: np.ndarray | float, q: np.ndarray | float, iters: int = 60):
    """Vectorized bisection on [SIG_LO, SIG_HI]; NaN where the price is outside the model's range (below intrinsic)."""
    px, S, K, T, r, q = (np.asarray(a, float) for a in (px, S, K, T, r, q))
    is_call = np.asarray(is_call, bool)
    lo, hi = np.full_like(px, SIG_LO), np.full_like(px, SIG_HI)
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        above = bs_price(is_call, S, K, T, r, q, mid) > px
        hi, lo = np.where(above, mid, hi), np.where(above, lo, mid)
    ok = (px > bs_price(is_call, S, K, T, r, q, lo * 0 + SIG_LO)) & (px < bs_price(is_call, S, K, T, r, q, hi * 0 + SIG_HI))
    return np.where(ok, 0.5 * (lo + hi), np.nan)


def skew_chain_sql(since: date | str | None):
    lo = f"DATE '{since or OPTIONS_START}'"
    rate = ("CASE WHEN hi.days IS NULL THEN lo.r WHEN lo.days IS NULL OR hi.days = lo.days THEN hi.r "
            "ELSE lo.r + (hi.r - lo.r) * (c.dte - lo.days) / (hi.days - lo.days) END")
    return f"""
WITH u AS (
  SELECT p.trade_date, p.close AS S,
         coalesce((SELECT sum(amount) FROM lake.dividends_clean d WHERE d.symbol = 'SPY'
                   AND d.ex_date > p.trade_date - INTERVAL 365 DAY AND d.ex_date <= p.trade_date), 0) / p.close AS q
  FROM lake.prices_adjusted p WHERE p.symbol = 'SPY' AND p.traded AND p.close > 0 AND p.trade_date >= {lo}),
c AS (
  SELECT o.session_date AS trade_date, o.expiration, o.kind, o.strike, o.close, o.volume,
         o.expiration - o.session_date AS dte, u.S, u.q
  FROM lake.option_bars_clean o JOIN u ON u.trade_date = o.session_date
  WHERE (contract >= 'SPY0' AND contract < 'SPY:') AND ticker = 'SPY' AND NOT o.is_adjusted AND o.close >= 0.05
    AND o.volume >= 1 AND o.bar_date >= {lo} - INTERVAL 14 DAY AND o.session_date >= {lo}
    AND o.expiration - o.session_date BETWEEN 7 AND 75
    AND ((o.kind = 'P' AND o.strike <= 1.02 * u.S) OR (o.kind = 'C' AND o.strike >= 0.98 * u.S)))
SELECT c.trade_date, c.expiration, c.kind, c.strike, c.close, c.dte, c.S, c.q, {rate} AS r
FROM c ASOF LEFT JOIN {CURVE_SQL} lo ON lo.trade_date = c.trade_date AND lo.days <= c.dte
       ASOF LEFT JOIN {CURVE_SQL} hi ON hi.trade_date = c.trade_date AND hi.days >= c.dte"""


# Per (session, expiry): IV at |delta| 0.25 and 0.50 per kind (linear in |delta| between bracketing contracts), then
# per session the 30-day value interpolated in total variance between the expiries around 30 DTE (14-60).
SKEW_AGG_SQL = """
WITH g AS (
  SELECT trade_date, expiration, dte, kind, abs(delta) AS ad, iv FROM temp.mg_chain WHERE iv IS NOT NULL),
tg AS (SELECT unnest([0.25, 0.5]) AS tgt),
b AS (
  SELECT trade_date, expiration, dte, kind, tgt,
         max(ad) FILTER (WHERE ad <= tgt) AS a0, arg_max(iv, ad) FILTER (WHERE ad <= tgt) AS v0,
         min(ad) FILTER (WHERE ad >= tgt) AS a1, arg_min(iv, ad) FILTER (WHERE ad >= tgt) AS v1
  FROM g, tg WHERE ad BETWEEN tgt - 0.15 AND tgt + 0.15 GROUP BY ALL),
p AS (
  SELECT trade_date, expiration, dte, kind, tgt,
         CASE WHEN a1 = a0 THEN v0 ELSE v0 + (v1 - v0) * (tgt - a0) / (a1 - a0) END AS iv
  FROM b WHERE a0 IS NOT NULL AND a1 IS NOT NULL),
e AS (
  SELECT trade_date, expiration, any_value(dte) AS dte,
         any_value(iv) FILTER (WHERE kind = 'P' AND tgt = 0.25) AS put25,
         any_value(iv) FILTER (WHERE kind = 'C' AND tgt = 0.25) AS call25,
         avg(iv) FILTER (WHERE tgt = 0.5) AS atm,
         count(*) FILTER (WHERE tgt = 0.5) AS atm_n
  FROM p GROUP BY ALL HAVING put25 IS NOT NULL AND call25 IS NOT NULL AND atm_n = 2),
lo AS (SELECT * FROM e WHERE dte BETWEEN 14 AND 30 QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY dte DESC) = 1),
hi AS (SELECT * FROM e WHERE dte BETWEEN 30 AND 60 QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY dte) = 1),
j AS (
  SELECT coalesce(lo.trade_date, hi.trade_date) AS trade_date, lo.dte AS dte_lo, hi.dte AS dte_hi,
         CASE WHEN lo.dte IS NULL OR hi.dte IS NULL OR lo.dte = hi.dte THEN NULL
              ELSE (hi.dte - 30.0) / (hi.dte - lo.dte) END AS wl,
         lo.put25 AS p0, hi.put25 AS p1, lo.call25 AS c0, hi.call25 AS c1, lo.atm AS a0, hi.atm AS a1
  FROM lo FULL JOIN hi USING (trade_date)),
k AS (
  SELECT trade_date, dte_lo, dte_hi,
         CASE WHEN wl IS NULL THEN coalesce(p0, p1) ELSE sqrt((wl * p0 * p0 * dte_lo + (1 - wl) * p1 * p1 * dte_hi) / 30) END AS put25,
         CASE WHEN wl IS NULL THEN coalesce(c0, c1) ELSE sqrt((wl * c0 * c0 * dte_lo + (1 - wl) * c1 * c1 * dte_hi) / 30) END AS call25,
         CASE WHEN wl IS NULL THEN coalesce(a0, a1) ELSE sqrt((wl * a0 * a0 * dte_lo + (1 - wl) * a1 * a1 * dte_hi) / 30) END AS atm
  FROM j),
n AS (SELECT trade_date, count(*) AS n FROM temp.mg_chain WHERE iv IS NOT NULL GROUP BY 1)
SELECT k.trade_date::DATE AS trade_date, k.dte_lo::INTEGER AS dte_lo, k.dte_hi::INTEGER AS dte_hi, put25, call25, atm,
       put25 - call25 AS skew, put25 / atm AS put_atm, coalesce(n.n, 0)::INTEGER AS contracts
FROM k LEFT JOIN n USING (trade_date)"""


def spy_skew(db: duckdb.DuckDBPyConnection, since: date | str | None):
    """temp.mg_rows: chain SQL, IV + delta in numpy, the per-session interpolation in SQL."""
    ch = db.execute(skew_chain_sql(since)).df()
    T = np.maximum(ch.dte.to_numpy(float), 0.5) / 365.0
    is_call = (ch.kind == 'C').to_numpy()
    args = [ch.S.to_numpy(float), ch.strike.to_numpy(float), T, ch.r.fillna(0).to_numpy(float), ch.q.to_numpy(float)]
    iv = implied_vol(ch.close.to_numpy(float), is_call, *args) if len(ch) else np.array([])
    delta = bs_delta(is_call, *args, np.nan_to_num(iv, nan=0.2)) if len(ch) else np.array([])
    chain = ch.assign(iv=iv, delta=np.where(np.isnan(iv), np.nan, delta))[
        ['trade_date', 'expiration', 'dte', 'kind', 'delta', 'iv']]
    db.register('mg_chain_df', chain)
    try:
        db.execute('CREATE OR REPLACE TEMP TABLE mg_chain AS SELECT * FROM mg_chain_df')
    finally:
        db.unregister('mg_chain_df')
    return SKEW_AGG_SQL


# ------------------------------------------------------------------------------------- implied_correlation_daily
BASKET_N = 50
SECTORS = ('XLK', 'XLC', 'XLY', 'XLF', 'XLI', 'XLV', 'XLP', 'XLE', 'XLB', 'XLU', 'XLRE')


def corr_sql(since: date | str | None):
    lo = f"DATE '{since or OPTIONS_START}'"
    rlo = f"DATE '{since}' - INTERVAL 60 DAY" if since else "DATE '2018-11-01'"
    rout = f"DATE '{since}'" if since else "DATE '2019-01-02'"
    return f"""
WITH px AS (
  SELECT p.symbol, p.trade_date, p.close_adj, p.close * p.volume AS dv, sm.issuer_cik
  FROM lake.prices_adjusted p JOIN lake.security_master sm USING (symbol)
  WHERE sm.quote_type = 'EQUITY' AND p.traded AND p.close >= 5 AND p.trade_date >= {lo} - INTERVAL 100 DAY),
d AS (SELECT *, avg(dv) OVER (PARTITION BY symbol ORDER BY trade_date ROWS 59 PRECEDING) AS adv FROM px),
s AS (SELECT symbol, filed_date, shares,
             count(*) OVER (PARTITION BY symbol ORDER BY filed_date
                            RANGE BETWEEN INTERVAL 400 DAY PRECEDING AND CURRENT ROW) AS nf
      FROM lake.shares_outstanding WHERE shares > 0),
m AS (SELECT d.symbol, d.trade_date, d.issuer_cik, s.shares * d.close_adj AS mcap, d.adv
      FROM d ASOF JOIN s ON s.symbol = d.symbol AND s.filed_date <= d.trade_date
      WHERE d.trade_date >= {lo} AND s.filed_date >= d.trade_date - INTERVAL 200 DAY AND s.nf >= 3
        AND d.adv >= 0.0005 * s.shares * d.close_adj),
iv AS (SELECT ticker AS symbol, trade_date, iv30 FROM lake.iv_daily
       WHERE trade_date >= {lo} AND iv30 BETWEEN 0.03 AND 3),
k AS (SELECT m.*, iv.iv30 FROM m JOIN iv USING (symbol, trade_date)
      QUALIFY row_number() OVER (PARTITION BY trade_date, issuer_cik ORDER BY adv DESC) = 1),
t AS (SELECT * FROM k QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY mcap DESC, symbol) <= {BASKET_N}),
gap AS (  -- the 60 most traded common stocks with an IV whose issuer has no usable share count that session
  SELECT d.trade_date, d.issuer_cik FROM d JOIN iv USING (symbol, trade_date)
  WHERE d.trade_date >= {lo}
  QUALIFY row_number() OVER (PARTITION BY d.trade_date, d.issuer_cik ORDER BY d.adv DESC) = 1
      AND row_number() OVER (PARTITION BY d.trade_date ORDER BY d.adv DESC) <= 60),
gaps AS (SELECT trade_date, count(*) AS n FROM gap ANTI JOIN m USING (issuer_cik, trade_date) GROUP BY 1),
w AS (SELECT trade_date, iv30, mcap / sum(mcap) OVER (PARTITION BY trade_date) AS w FROM t),
a AS (SELECT trade_date, count(*) AS n, sum(w * iv30) AS avg_iv, sum(w * w * iv30 * iv30) AS s2 FROM w GROUP BY 1),
ic AS (
  SELECT a.trade_date, a.n, x.iv30 AS index_iv, a.avg_iv,
         (x.iv30 * x.iv30 - a.s2) / nullif(a.avg_iv * a.avg_iv - a.s2, 0) AS implied_corr, a.avg_iv - x.iv30 AS dispersion
  FROM a JOIN lake.iv_daily x ON x.ticker = 'SPY' AND x.trade_date = a.trade_date),
r AS (
  SELECT symbol, trade_date, ln(close_tr / lag(close_tr) OVER (PARTITION BY symbol ORDER BY trade_date)) AS lr
  FROM lake.prices_adjusted
  WHERE symbol IN ({', '.join(f"'{s}'" for s in SECTORS)}) AND traded AND close_tr > 0 AND trade_date >= {rlo}),
pr AS (
  SELECT a.trade_date, corr(a.lr, b.lr) OVER (PARTITION BY a.symbol, b.symbol ORDER BY a.trade_date ROWS 19 PRECEDING) AS c,
         count(a.lr * b.lr) OVER (PARTITION BY a.symbol, b.symbol ORDER BY a.trade_date ROWS 19 PRECEDING) AS n
  FROM r a JOIN r b ON a.trade_date = b.trade_date AND a.symbol < b.symbol),
rc AS (SELECT trade_date, avg(c) AS realized_corr, count(*) AS pairs FROM pr
       WHERE n = 20 AND trade_date >= {rout} GROUP BY 1 HAVING count(*) = {len(SECTORS) * (len(SECTORS) - 1) // 2})
SELECT coalesce(ic.trade_date, rc.trade_date) AS trade_date, ic.n::INTEGER AS basket_n,
  CASE WHEN ic.trade_date IS NOT NULL THEN coalesce(gaps.n, 0) END::INTEGER AS basket_gaps,
  ic.index_iv, ic.avg_iv, ic.implied_corr, ic.dispersion, rc.realized_corr, rc.pairs::INTEGER AS realized_pairs
FROM ic FULL JOIN rc USING (trade_date) LEFT JOIN gaps ON gaps.trade_date = ic.trade_date"""


# ------------------------------------------------------------------------------------------- option_volume_daily
# backtest/optlab/market_options.py volume_sql (version 1), per kind, with the class assigned at build time. Index
# roots map to their index ticker (SPXW, SPXO -> SPX; DJXW -> DJX: sqlparts.INDEX_ROOT_TICKER); class 'index' = sqlparts.INDEX_TICKERS.
VOLUME_TICKER = index_ticker_case('s.root', 'coalesce(mp.ticker, s.root)', VOLUME_ROOT_TICKER, per_line=4,
                                  indent=' ' * 21)
# Fund names (Alpaca asset names) for a ticker Yahoo no longer profiles: delisted, merged or renamed ETFs/ETNs.
FUND_NAME = (r'(?i)\betf\b|\betn\b|\bfund\b|ishares|proshares|direxion|\bspdr\b|invesco|vaneck|wisdomtree'
             r'|graniteshares')
# Class by security type, whatever its listing status today (LOGIC_VERSION 4), first match wins: index ticker; Yahoo
# quote_type of the ticker, else of the symbol it was renamed to (ticker_history: SQ -> XYZ, FI -> FISV); SEC SIC 6221
# (commodity pools) or a fund name -> 'etf'; any other SEC SIC, CIK or Alpaca name -> 'equity' (delisted and acquired
# companies: WBD, WBA, X, KVUE); a bankrupt 'Q' symbol (SAVE -> SAVEQ) -> 'equity'; else 'other'.
VOLUME_CLASS = f"""CASE WHEN v.ticker IN {sql_in(INDEX_TICKERS)} THEN 'index'
       WHEN k.quote_type = 'ETF' THEN 'etf' WHEN k.quote_type = 'EQUITY' THEN 'equity'
       WHEN se.sic = '6221' OR regexp_matches(k.name, '{FUND_NAME}') THEN 'etf'
       WHEN se.sic IS NOT NULL OR k.issuer_cik IS NOT NULL OR k.name IS NOT NULL THEN 'equity'
       WHEN regexp_matches(v.ticker, '^[A-Z]{{4}}Q$') OR regexp_matches(k.cur, '^[A-Z]{{4}}Q$') THEN 'equity'
       ELSE 'other' END"""
# listed (LOGIC_VERSION 4): the ticker is listed today, i.e. the option ticker ITSELF is still the traded symbol: it has
# a raw SIP price (security_master.last_price_date) within the LISTED_SESSIONS newest price sessions, and no merger,
# worthless removal or rename dated on or after that last price. Alpaca's 'active' flag is not used: it lags (ROKU,
# UTZ, PCRX were still 'active' weeks after their mergers). A renamed ticker (SQ -> XYZ) is not listed: its prices
# are filed under the new symbol. Index tickers are always listed. Rewritten on every row of a ticker whose status
# changed (build_table: LISTED_REFRESH), so old sessions never carry a stale flag.
LISTED_SESSIONS = 10
LISTED_REF = """SELECT min(trade_date) AS d FROM (SELECT trade_date FROM lake.sessions
         WHERE trade_date <= (SELECT max(last_price_date) FROM {src}) ORDER BY trade_date DESC LIMIT """ + str(LISTED_SESSIONS) + ')'
LISTED_EXPR = ("({t} IN " + sql_in(INDEX_TICKERS) + " OR coalesce({m}.last_price_date >= lr.d"
               " AND ({m}.delisted_on IS NULL OR {m}.delisted_on < {m}.last_price_date)"
               " AND ({m}.renamed_on IS NULL OR {m}.renamed_on < {m}.last_price_date), false))")


def listed_select(tickers: str):
    """SELECT ticker, listed for the tickers the SQL `tickers` returns (one column, ticker): LISTED_EXPR."""
    return f"""
WITH lt AS ({tickers}),
lm AS (SELECT symbol, last_price_date, delisted_on, renamed_on FROM lake.security_master
       WHERE symbol IN (SELECT ticker FROM lt)),
lr AS ({LISTED_REF.format(src='lm')})
SELECT lt.ticker, {LISTED_EXPR.format(t='lt.ticker', m='lm')} AS listed
FROM lt LEFT JOIN lm ON lm.symbol = lt.ticker CROSS JOIN lr"""


def volume_sql(since: date | str | None):
    lo = f"DATE '{since or OPTIONS_START}'"
    return f"""
WITH b AS (
  SELECT trade_date AS bar_date, underlying AS root, kind, sum(volume) AS volume, count(*) AS bars,
         sum(volume * coalesce(vwap, close)) * 100 AS premium
  FROM lake.silver.option_bars WHERE trade_date >= {lo} - INTERVAL 14 DAY AND NOT regexp_matches(underlying, '[0-9]$')
  GROUP BY ALL),
s AS (SELECT b.*, ss.trade_date FROM b ASOF LEFT JOIN lake.sessions ss ON b.bar_date <= ss.trade_date),
mp AS {CLASS_ROOT_MAP},
v AS (
  SELECT s.trade_date,
         {VOLUME_TICKER} AS ticker,
         s.kind, coalesce(sum(s.volume), 0)::BIGINT AS volume, sum(s.bars)::INTEGER AS bars,
         sum(s.premium) AS premium_usd
  FROM s LEFT JOIN mp USING (root)
  WHERE s.trade_date >= {lo}
  GROUP BY ALL),
th AS (SELECT symbol, arg_max(current_symbol, coalesce(valid_to, DATE '9999-12-31')) AS cur FROM lake.ticker_history
       WHERE current_symbol IS NOT NULL AND current_symbol <> symbol GROUP BY 1),
sm AS MATERIALIZED (SELECT symbol, name, issuer_cik, quote_type, last_price_date, delisted_on, renamed_on
       FROM lake.security_master WHERE symbol IN (SELECT ticker FROM v) OR symbol IN (SELECT cur FROM th)),
lr AS ({LISTED_REF.format(src='sm')}),
k AS (
  SELECT t.ticker, th.cur, coalesce(a.quote_type, c.quote_type) AS quote_type, coalesce(a.name, c.name) AS name,
         coalesce(a.issuer_cik, c.issuer_cik) AS issuer_cik,
         a.last_price_date, a.delisted_on, a.renamed_on  -- the ticker's own status, never its rename target's
  FROM (SELECT DISTINCT ticker FROM v) t LEFT JOIN sm a ON a.symbol = t.ticker
  LEFT JOIN th ON th.symbol = t.ticker LEFT JOIN sm c ON c.symbol = th.cur),
se AS (SELECT issuer_cik, nullif(sic, '') AS sic FROM lake.silver.sec_entities
       WHERE issuer_cik IN (SELECT issuer_cik FROM k)),
sf AS (  -- prices_adjusted.split_factor: product of applied split price factors on or after ex_date
  SELECT symbol, ex_date, {cum_factor('f')} AS split_factor FROM (
    SELECT symbol, ex_date, exp(sum(ln(price_factor))) AS f FROM lake.corporate_events
    WHERE status = 'applied' AND factor_kind = 'split' AND price_factor > 0 GROUP BY ALL))
SELECT v.trade_date, v.ticker, v.kind, v.volume, v.bars,
  {VOLUME_CLASS} AS class,
  v.volume / coalesce(sf.split_factor, 1) AS volume_adj, v.premium_usd,
  {LISTED_EXPR.format(t='v.ticker', m='k')} AS listed
FROM v LEFT JOIN k USING (ticker) LEFT JOIN se ON se.issuer_cik = k.issuer_cik CROSS JOIN lr
ASOF LEFT JOIN sf ON sf.symbol = v.ticker AND v.trade_date < sf.ex_date"""


# --------------------------------------------------------------------------------------------------------- runner

SELECTS = {  # table -> function(db, since) returning a SELECT of the table's columns minus logic_version, derived_at
    'market_breadth_daily': lambda db, since: breadth_sql(since),
    'spy_skew_daily': spy_skew,
    'implied_correlation_daily': lambda db, since: corr_sql(since),
    'option_volume_daily': lambda db, since: volume_sql(since),
}


# Arrival watermark (docs/ETL.md 7.7): the earliest session among input rows that arrived after the last build, so
# a late load for an old session (the 2026-11-23 prices job that filled 11-09..11-20 after a stall) is recomputed
# from there forward (breadth's 50/200-day averages and 52-week highs carry it into later sessions). The last build
# is max(derived_at) of the gold table: every run stamps the sessions it writes, and the redo window is never empty.
# retrieved_at is a job's START time, so a job that committed after a build started is reread through OVERLAP.
OVERLAP = '6 hours'
ARRIVALS = {  # table -> SELECT min(session) of input rows with retrieved_at > {wm}
    'market_breadth_daily': f"SELECT min(trade_date) FROM lake.silver.prices WHERE {RAW_SIP} "
                            f"AND retrieved_at > TIMESTAMPTZ '{{wm}}' - INTERVAL '{OVERLAP}'",
}


def late_since(db: duckdb.DuckDBPyConnection, table: str, gold: str):
    """Earliest session whose input arrived since the last build of `table` (ARRIVALS), or None."""
    if table not in ARRIVALS:
        return None
    wm = db.execute(f'SELECT max(derived_at) FROM {gold}').fetchone()[0]
    return None if wm is None else db.execute(ARRIVALS[table].replace('{wm}', str(wm))).fetchone()[0]


def build_table(db: duckdb.DuckDBPyConnection, table: str, gold: str | None = None, full: bool = False, log: Callable[..., None] = print,
                dry_run: bool = False, since: date | str | None = None):
    """Recompute sessions >= since (default: the REDO_SESSIONS-th newest stored session; everything on a full
    rebuild) into temp.mg_new and replace them in one transaction."""
    gold = gold or f'lake.{table}'
    t = time.time()
    reason, n_old, last = gold_build.needs_full(db, gold, LOGIC_VERSION[table], 'trade_date')
    reason = '--full' if full else reason
    if reason:
        since = None
    elif since is None:
        since = db.execute('SELECT min(trade_date) FROM (SELECT trade_date FROM lake.sessions WHERE trade_date <= ? '
                           'ORDER BY trade_date DESC LIMIT ?)', [last, REDO_SESSIONS]).fetchone()[0]
        late = late_since(db, table, gold)
        if late is not None and late < since:
            log(f'{table}: input arrived since the last build for sessions >= {late}')
            since = late
    log(f'{table}: ' + (f'full rebuild ({reason})' if reason else f'sessions >= {since} (newest stored {last})'))
    if not dry_run:  # columns appended after the table existed (option_volume_daily.volume_adj, LOGIC_VERSION 4)
        gold_build.add_missing_columns(db, gold, table, log=log)
    sql = SELECTS[table](db, since)
    db.execute(f'CREATE OR REPLACE TEMP TABLE mg_new AS SELECT *, {LOGIC_VERSION[table]} AS logic_version, '
               f'now() AS derived_at FROM ({sql})')
    where = f" WHERE trade_date >= DATE '{since}'" if since else ''
    if since is not None and table in LISTED_REFRESH:
        where += refresh_listed(db, gold, since, log)
    new, lo, hi = db.execute('SELECT count(*), min(trade_date), max(trade_date) FROM temp.mg_new').fetchone()
    old = n_old if since is None else db.execute(f'SELECT count(*) FROM {gold}{where}').fetchone()[0]
    log(f'  computed {new:,} rows {lo} .. {hi} ({time.time() - t:.1f}s); replaces {old:,}')
    mode = 'full' if since is None else 'incremental'
    cols = ', '.join(c for c, _ in column_types(table))  # the table's column order: gold inserts are by position
    if not gold_build.replace(db, gold, f'SELECT {cols} FROM temp.mg_new ORDER BY ALL', where, rows=new, replaces=old,
                              empty_ok=since is not None, what=table, log=log, dry_run=dry_run):
        return {'mode': mode, 'refused': True, 'rows': new}
    return {'mode': mode, 'since': since, 'rows': new, 'seconds': time.time() - t}


LISTED_REFRESH = ('option_volume_daily',)


def refresh_listed(db: duckdb.DuckDBPyConnection, gold: str, since: date | str, log: Callable[..., None]):
    """Incremental run of a table with a `listed` column: today's listed per ticker (listed_select) for every
    ticker stored or computed now; the new rows take it, and the older rows (trade_date < since) of a ticker whose
    stored flag differs are copied into temp.mg_new with the new flag. Returns the extra WHERE clause that makes the
    replace delete those rows too (one DELETE + INSERT transaction, no UPDATE)."""
    db.execute('CREATE OR REPLACE TEMP TABLE mg_listed AS ' + listed_select(
        f'SELECT ticker FROM {gold} UNION SELECT ticker FROM temp.mg_new'))
    db.execute('UPDATE temp.mg_new n SET listed = l.listed FROM temp.mg_listed l WHERE l.ticker = n.ticker')
    db.execute(f"""CREATE OR REPLACE TEMP TABLE mg_flip AS SELECT DISTINCT g.ticker FROM {gold} g
                   JOIN temp.mg_listed l USING (ticker)
                   WHERE g.trade_date < DATE '{since}' AND g.listed IS DISTINCT FROM l.listed""")
    n = db.execute('SELECT count(*) FROM temp.mg_flip').fetchone()[0]
    if not n:
        return ''
    db.execute(f"""INSERT INTO temp.mg_new BY NAME SELECT g.* REPLACE (l.listed AS listed) FROM {gold} g
                   JOIN temp.mg_listed l USING (ticker)
                   WHERE g.trade_date < DATE '{since}' AND g.ticker IN (SELECT ticker FROM temp.mg_flip)""")
    log(f'  listed changed for {n:,} tickers: their older rows are rewritten')
    return ' OR ticker IN (SELECT ticker FROM temp.mg_flip)'


BUILDERS = {table: partial(build_table, table=table) for table in SELECTS}


def build_all(db: duckdb.DuckDBPyConnection, **kw: Any):
    """gold_build.build_all over BUILDERS (full, tables, log, dry_run, gold_schema). Returns {table: result}."""
    return gold_build.build_all(BUILDERS, db, **kw)
