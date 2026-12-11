"""Market tab `volatility` (GET /api/market/volatility): VIX term structure, 1-year gauges, VIX and its percentile,
contango/backwardation, implied vs realized, VVIX/SKEW, implied correlation / dispersion, SPY put skew, and the
SPX (quotes) section: SPX 30-day skew / ATM IV and SPX ATM IV vs realized, 2010-2023.

Implied correlation and dispersion (cache `volatility_corr_basket`: the basket per session since 2024-02-01):
  index IV   SPY 30-day ATM IV (lake.iv_daily; SPX chains are only complete from 2026, SPY from 2024-02)
  basket     per session, the 50 largest US-listed common stocks by market cap = shares (lake.shares_outstanding,
             as filed, split-adjusted) x close_adj, one listing per issuer (the most traded), with a 30-day IV.
             Share counts must be recent (filed within 200 days) and from a quarterly filer (3+ filings in 400
             days: drops 20-F/40-F ADRs whose counts are not per listed share) and pass a sanity check (60-session
             average dollar volume >= 0.05% of the market cap/day: drops corrupt counts). Names the lake has no
             usable share count for (JPM, V, BRK.B, XOM on 2026-11-06) are missing; `basket_gaps` lists them.
  weights    market cap, normalized over the basket
  rho        (sI^2 - sum w^2 s^2) / ((sum w s)^2 - sum w^2 s^2)   (Cboe-style implied correlation)
  dispersion sum w s - sI (weighted average single-name IV minus index IV, vol points as fractions)
  realized   the average of the 55 pairwise 20-session correlations of daily log returns of the 11 SPDR sector
             ETFs (close_tr), since 2019 (XLC starts 2018-06)

SPY put skew (gold table lake.spy_skew_daily, built by the ETL in market_gold.py with this method): each session,
every SPY option bar with volume >= 1, close >= $0.05, 7-75 DTE, out of the money (puts K <= 1.02 S, calls
K >= 0.98 S). IV and delta by Black-Scholes-Merton (a port of optlab.bs, IVs within ~1e-6) with S = the raw SPY
close (prices_adjusted), r = the Treasury curve at the contract's DTE, q = SPY's trailing-12-month dividends / close
(as the engine does). Per expiry, IV is interpolated linearly in |delta| at 0.25 (put and call) and 0.50 (ATM: the
mean of the put and call values). Then the 30-day value is interpolated in total variance between the nearest
expiries on each side of 30 days (14-60 DTE; one side only when the other is missing). skew = put25 - call25;
ratio = put25 / atm.

SPX (quotes), 2010-2023 (payload `spx_quotes`; cache `spx_quotes_skew` via market_cache.static, computed once in
~50 s, since the source is closed): the same 30-day method on lake.optionsdx_spx_quotes, the OptionsDX SPX/SPXW
end-of-day quotes (16:00; no 2014, no 2021-01..06). The trades-only history above starts 2024 because the lake's SPX
chains are only complete from 2026 and SPY's option bars from 2024-02; the quotes extend SPX back to 2010 as a
separate series, never spliced into the SPY one. Inputs per session: every two-sided quote (bid > 0, mid >= 0.05)
14-60 DTE (the only expiries the 30-day step picks), OTM as above, pre-filtered on the vendor |delta| 0.05-0.75;
IV and delta solved from the MID (optlab.bs) with S = underlying_last, r = the curve at the DTE, q = SPY's
trailing-12-month dividends / (S / 10) (no SPY closes before 2016). Implied vs realized: that ATM IV against SPX
20-session realized vol (lake.market_regime_daily.spx_rv20). Gap rows (NULL the day after a > 20-day hole) break the
lines over 2014 and 2021-H1. Licence: personal use, so the payload carries only these per-session aggregates.

VIX-option put/call (payload `cboe_vix`, optlab/market_cboe.py, added 2026-12-06): Cboe product VIX, put/call volume
ratio 2006-02 on and open-interest ratio 2019-10 on, 10-day mean of daily ratios, percentile since 2006; the chart marks
the switch from Cboe's vixpc.csv archive (to 2019-10-04) to its daily statistics (2019-10-07 on).

One series per source (payload `skew_sources`: series + coverage): OptionsDX SPX, DoltHub SPY quotes
(lake.dolthub_option_quotes), Alpaca options_eod snapshots for SPX and SPY (indicative feed, not OPRA; empty until the
SPY/SPX chains land) and SPY trades (spy_skew_daily), never stitched. DoltHub and Alpaca go through the same solve and
SKEW_AGG_SQL (eod_chain_sql: S = SPY close / SPX index close, q = SPY trailing yield); a session needs
SKEW_MIN_POINTS IVs and quoted deltas on both sides of 25 and 50 delta (no extrapolation). Their caches
(eod_<source>_skew) use market_cache.keyed on the source's max date and row count, so new rows show on the next tab
build without a restart. coverage_note() gives each source's range and its runs of > 5 sessions without a value,
tagged with the series' source `key`: the two by-source charts shade each source's span and draw a labelled line where
the next source starts (kit.tsx sourceSeams; sources overlap, so the shading does too).

PANELS (badges, optlab/market_panels.py): the VIX level, VIX/VIX3M and SPX/SPY 30-day skew panels carry the
spx_regime_signals verdict (noise as entry features for SPX puts); VIX - realized, VVIX/SKEW, implied correlation and
the put/call panel had no study.
"""
from __future__ import annotations

import time

import numpy as np
import pandas as pd

from optlab import bs, data, market, market_cache

HISTORY_COLS = ['date', 'vix', 'vix9d', 'vix3m', 'vvix', 'skew', 'vix_term', 'vix_pct', 'vvix_vix', 'rv20', 'vrp20']
START = '2024-02-01'
BASKET_N = 50
SECTORS = ['XLK', 'XLC', 'XLY', 'XLF', 'XLI', 'XLV', 'XLP', 'XLE', 'XLB', 'XLU', 'XLRE']

# Panel badges (optlab/market_panels.py): pid -> sources the panel's numbers read and the study that tested them.
# spx_regime_signals tested VIX level / percentile, VIX/VIX3M (backwardation) and SPX 30-day put skew (put - call,
# put / ATM) as entry features for SPX puts; it did not test VIX - realized, VVIX or Cboe SKEW (those are None).
_SKEW_SOURCES = ['optionsdx', 'dolthub', 'options_eod', 'spy_skew']
PANELS = {
    'vol_term': {'sources': ['regime'], 'study': 'spx_regime_signals'},
    'vol_gauges': {'sources': ['regime'], 'study': 'spx_regime_signals'},
    'vix': {'sources': ['regime'], 'study': 'spx_regime_signals'},
    'vix_term': {'sources': ['regime'], 'study': 'spx_regime_signals'},
    'vix_vrp': {'sources': ['regime'], 'study': None},
    'vvix_skew': {'sources': ['regime'], 'study': None},
    'vix_putcall': {'sources': ['cboe'], 'study': None},
    'implied_corr': {'sources': ['iv', 'prices'], 'study': None},
    'spy_skew': {'sources': ['spy_skew', 'regime'], 'study': 'spx_regime_signals'},
    'corr_basket': {'sources': ['iv', 'prices'], 'study': None},
    'spx_skew_sources': {'sources': _SKEW_SOURCES, 'study': 'spx_regime_signals'},
    'spx_iv_rv_sources': {'sources': _SKEW_SOURCES + ['regime'], 'study': None},
}


# ------------------------------------------------------------------------------------------- implied correlation

def _basket_cte(lo: str) -> str:
    """CTEs ending in `t`: the per-session basket (symbol, trade_date, mcap, iv30) from sessions >= lo."""
    return f"""
px AS (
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
t AS (SELECT * FROM k QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY mcap DESC, symbol) <= {BASKET_N})"""


def basket_sql(since: str | None) -> str:
    """Cache rows per session: the basket members (member = true) and the 60 most traded common stocks with an IV
    that have no usable share count (member = false: the basket's blind spots)."""
    lo = f"DATE '{START}'" if since is None else since
    return f"""
WITH {_basket_cte(lo)},
gap AS (
  SELECT d.symbol, d.trade_date, d.issuer_cik, NULL::DOUBLE AS mcap, iv.iv30, d.adv FROM d JOIN iv USING (symbol, trade_date)
  WHERE d.trade_date >= {lo}
  QUALIFY row_number() OVER (PARTITION BY d.trade_date, d.issuer_cik ORDER BY d.adv DESC) = 1
      AND row_number() OVER (PARTITION BY d.trade_date ORDER BY d.adv DESC) <= 60)
SELECT trade_date, symbol, mcap, iv30, adv, true AS member FROM t
UNION ALL
SELECT g.trade_date, g.symbol, g.mcap, g.iv30, g.adv, false FROM gap g ANTI JOIN m USING (issuer_cik, trade_date)"""


# Per session from the cached basket: weights, the implied correlation and dispersion vs SPY's 30-day IV
IMPLIED_CORR_SQL = """
WITH w AS (SELECT trade_date, iv30, mcap / sum(mcap) OVER (PARTITION BY trade_date) AS w FROM bk WHERE member),
a AS (SELECT trade_date, count(*) AS n, sum(w * iv30) AS avg_iv, sum(w * w * iv30 * iv30) AS s2 FROM w GROUP BY 1)
SELECT a.trade_date, a.n, x.iv30 AS index_iv, a.avg_iv,
       (x.iv30 * x.iv30 - a.s2) / nullif(a.avg_iv * a.avg_iv - a.s2, 0) AS implied_corr,
       a.avg_iv - x.iv30 AS dispersion
FROM a JOIN lake.iv_daily x ON x.ticker = 'SPY' AND x.trade_date = a.trade_date
ORDER BY 1"""

# The newest session's basket (weights, IVs, contribution to the weighted IV) and its blind spots
BASKET_TODAY_SQL = """
WITH x AS (SELECT * FROM bk WHERE trade_date = (SELECT max(trade_date) FROM bk))
SELECT symbol, member, round(mcap / 1e9, 1) AS mcap_b, round(mcap / sum(mcap) OVER (), 5) AS w, round(iv30, 4) AS iv30,
       round(mcap / sum(mcap) OVER () * iv30, 5) AS contrib, round(adv / 1e9, 2) AS adv_b
FROM x ORDER BY member DESC, mcap DESC, adv DESC"""


# 20-session realized correlation: average over the 55 sector-ETF pairs (needs all 11 that session)
REALIZED_CORR_SQL = f"""
WITH r AS (
  SELECT symbol, trade_date, ln(close_tr / lag(close_tr) OVER (PARTITION BY symbol ORDER BY trade_date)) AS lr
  FROM lake.prices_adjusted
  WHERE symbol IN ({','.join(f"'{s}'" for s in SECTORS)}) AND traded AND close_tr > 0
    AND trade_date >= DATE '2018-11-01'),
pr AS (
  SELECT a.trade_date, a.symbol AS s1, b.symbol AS s2,
         corr(a.lr, b.lr) OVER (PARTITION BY a.symbol, b.symbol ORDER BY a.trade_date ROWS 19 PRECEDING) AS c,
         count(a.lr * b.lr) OVER (PARTITION BY a.symbol, b.symbol ORDER BY a.trade_date ROWS 19 PRECEDING) AS n
  FROM r a JOIN r b ON a.trade_date = b.trade_date AND a.symbol < b.symbol)
SELECT trade_date, avg(c) AS realized_corr, count(*) AS pairs
FROM pr WHERE n = 20 AND trade_date >= DATE '2019-01-02'
GROUP BY 1 HAVING count(*) = 55 ORDER BY 1"""


def _corr_panel(ic: pd.DataFrame, rc: pd.DataFrame, q) -> dict:
    """Join implied and realized per session, percentiles and today's row, all in SQL on the frames."""
    h = q(f"""
      WITH j AS (
        SELECT i.trade_date AS date, i.n, i.index_iv, i.avg_iv, i.implied_corr, i.dispersion, r.realized_corr
        FROM i LEFT JOIN rc r USING (trade_date))
      SELECT date, round(implied_corr, 4) AS implied_corr, round(realized_corr, 4) AS realized_corr,
             round(dispersion, 4) AS dispersion, round(index_iv, 4) AS index_iv, round(avg_iv, 4) AS avg_iv, n
      FROM j ORDER BY date""", i=ic, rc=rc)
    t = q("""
      WITH x AS (SELECT * FROM h QUALIFY row_number() OVER (ORDER BY date DESC) = 1)
      SELECT x.date, x.implied_corr, x.realized_corr, x.dispersion, x.index_iv, x.avg_iv, x.n,
             (SELECT avg((h.implied_corr <= x.implied_corr)::INT) FROM h) AS ic_pct,
             (SELECT avg((h.dispersion <= x.dispersion)::INT) FROM h) AS disp_pct,
             (SELECT avg((r.realized_corr <= x.realized_corr)::INT) FROM rc r) AS rc_pct,
             (SELECT min(trade_date) FROM rc) AS rc_start,
             (SELECT median(implied_corr) FROM h) AS ic_med, (SELECT median(dispersion) FROM h) AS disp_med,
             (SELECT median(realized_corr) FROM rc) AS rc_med,
             (SELECT implied_corr FROM h ORDER BY date DESC LIMIT 1 OFFSET 21) AS ic_1m
      FROM x""", h=h, rc=rc)
    return {'history': market.cols(h), 'today': market.records(t)[0] if len(t) else None}


# ------------------------------------------------------------------------------------------- SPY put skew

def _skew_panel(sk: pd.DataFrame, q) -> dict:
    h = q("""
      SELECT s.trade_date AS date, round(s.skew, 4) AS skew, round(s.put_atm, 4) AS put_atm, round(s.put25, 4) AS put25,
             round(s.call25, 4) AS call25, round(s.atm, 4) AS atm, s.dte_lo, s.dte_hi, s.n, r.skew AS skew_idx
      FROM sk s LEFT JOIN lake.market_regime_daily r USING (trade_date)
      WHERE s.skew IS NOT NULL ORDER BY s.trade_date""", sk=sk)
    t = q("""
      WITH x AS (SELECT * FROM h QUALIFY row_number() OVER (ORDER BY date DESC) = 1)
      SELECT x.*, (SELECT avg((h.skew <= x.skew)::INT) FROM h) AS skew_pct,
             (SELECT avg((h.put_atm <= x.put_atm)::INT) FROM h) AS ratio_pct,
             (SELECT avg((h.skew_idx <= x.skew_idx)::INT) FROM h WHERE h.skew_idx IS NOT NULL) AS skew_idx_pct,
             (SELECT median(skew) FROM h) AS skew_med, (SELECT median(put_atm) FROM h) AS ratio_med,
             (SELECT corr(skew, skew_idx) FROM h) AS corr_idx,
             (SELECT skew FROM h ORDER BY date DESC LIMIT 1 OFFSET 21) AS skew_1m
      FROM x""", h=h)
    keep = ['date', 'skew', 'put_atm', 'put25', 'call25', 'atm', 'skew_idx']
    return {'history': market.cols(h, keep), 'today': market.records(t)[0] if len(t) else None}


# ------------------------------------------------------------------------------------------- SPX (quotes), 2010-2023

SPX_Q_LO, SPX_Q_HI = '2010-01-01', '2023-12-31'
SPX_Q_VERSION = '1'


def spx_quotes_chain_sql() -> str:
    """The OptionsDX SPX quote rows the 30-day interpolation can use: 14-60 DTE (the only expiries SKEW_AGG_SQL picks),
    a two-sided quote (bid > 0, mid >= 0.05), out of the money as in spy_skew_daily (puts K <= 1.02 S, calls
    K >= 0.98 S), pre-filtered on the vendor's |delta| 0.05-0.75 (our own delta decides the interpolation). S = the
    vendor's underlying_last (16:00), r = the Treasury curve at the DTE, q = SPY's trailing-12-month dividends /
    (S / 10) (the lake has SPY closes only from 2016; SPY trades near SPX / 10)."""
    joins, rate = data.curve_rate_sql('c')
    return f"""
WITH c AS (
  SELECT quote_date AS trade_date, expiration, kind, strike, mid, dte_days AS dte, underlying_last AS S
  FROM lake.optionsdx_spx_quotes
  WHERE quote_date BETWEEN DATE '{SPX_Q_LO}' AND DATE '{SPX_Q_HI}' AND dte_days BETWEEN 14 AND 60
    AND bid > 0 AND mid >= 0.05 AND (delta IS NULL OR abs(delta) BETWEEN 0.05 AND 0.75)
    AND ((kind = 'P' AND strike <= 1.02 * underlying_last) OR (kind = 'C' AND strike >= 0.98 * underlying_last))),
dv AS (SELECT ex_date, amount FROM lake.dividends_clean WHERE symbol = 'SPY'),
u AS (SELECT trade_date, any_value(S) AS S FROM c GROUP BY 1),
uq AS (SELECT u.trade_date, coalesce((SELECT sum(amount) FROM dv WHERE dv.ex_date > u.trade_date - INTERVAL 365 DAY
                                     AND dv.ex_date <= u.trade_date), 0) / (u.S / 10) AS q FROM u)
SELECT c.trade_date, c.expiration, c.kind, c.strike, c.mid, c.dte, c.S, uq.q, {rate} AS r
FROM c JOIN uq USING (trade_date){joins}"""


# spy_skew_daily's per-session aggregation (stock_lake/gold/market_gold.py SKEW_AGG_SQL) on the frame `ch`
# (trade_date, expiration, dte, kind, delta, iv): IV at |delta| 0.25 and 0.50 per expiry, then 30 days in total variance.
SKEW_AGG_SQL = """
WITH g AS (SELECT trade_date, expiration, dte, kind, abs(delta) AS ad, iv FROM ch WHERE iv IS NOT NULL),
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
         avg(iv) FILTER (WHERE tgt = 0.5) AS atm, count(*) FILTER (WHERE tgt = 0.5) AS atm_n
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
n AS (SELECT trade_date, count(*) AS n FROM ch WHERE iv IS NOT NULL GROUP BY 1)
SELECT k.trade_date::DATE AS trade_date, k.dte_lo::INTEGER AS dte_lo, k.dte_hi::INTEGER AS dte_hi, put25, call25, atm,
       put25 - call25 AS skew, put25 / atm AS put_atm, coalesce(n.n, 0)::INTEGER AS n
FROM k LEFT JOIN n USING (trade_date) ORDER BY 1"""


SKEW_COLS = ['trade_date', 'dte_lo', 'dte_hi', 'put25', 'call25', 'atm', 'skew', 'put_atm', 'n']


def _solve(ch: pd.DataFrame) -> pd.DataFrame:
    """IV and delta (optlab.bs) from each row's mid with S, strike, dte, r, q."""
    T = np.maximum(ch.dte.to_numpy(float), 0.5) / 365.0
    is_call = (ch.kind == 'C').to_numpy()
    args = [ch.S.to_numpy(float), ch.strike.to_numpy(float), T, ch.r.fillna(0).to_numpy(float), ch.q.fillna(0).to_numpy(float)]
    iv = bs.implied_vol(ch.mid.to_numpy(float), is_call, *args)
    delta = bs.delta(is_call, *args, np.nan_to_num(iv, nan=0.2))
    return ch.assign(iv=iv, delta=np.where(np.isnan(iv), np.nan, delta))


def _skew_from_chain(ch: pd.DataFrame, q) -> pd.DataFrame:
    if ch.empty:
        return pd.DataFrame(columns=SKEW_COLS)
    ch = _solve(ch)[['trade_date', 'expiration', 'dte', 'kind', 'delta', 'iv']]
    return q(SKEW_AGG_SQL, ch=ch)


def _spx_quotes_skew(q) -> pd.DataFrame:
    return _skew_from_chain(q(spx_quotes_chain_sql()), q)


def spx_skew_rows(q=data.q) -> pd.DataFrame:
    """SPX 30-day skew per session 2010-2023 from OptionsDX mids (computed once, ~45 s; cache spx_quotes_skew)."""
    return market_cache.static('spx_quotes_skew', lambda: _spx_quotes_skew(q), version=SPX_Q_VERSION)


# A NULL row the day after each session followed by a > 20-day gap (no 2014, no 2021-01..06), so lines break there
GAP_ROWS_SQL = """
SELECT * FROM h
UNION ALL BY NAME
SELECT (date + INTERVAL 1 DAY)::DATE AS date FROM (SELECT date, lead(date) OVER (ORDER BY date) AS nx FROM h)
 WHERE date_diff('day', date, nx) > 20
ORDER BY date"""


def _spx_quotes_panel(sk: pd.DataFrame, q) -> dict:
    """SPX (quotes) skew/ATM history and its implied-vs-realized (SPX 20-session realized, lake.market_regime_daily)."""
    if sk.empty:
        return {'history': None, 'stats': None}
    h = q("""
      SELECT s.trade_date AS date, round(s.skew, 4) AS skew, round(s.put_atm, 4) AS put_atm, round(s.atm, 4) AS atm,
             round(s.put25, 4) AS put25, round(s.call25, 4) AS call25, round(r.spx_rv20, 4) AS rv20,
             round(s.atm - r.spx_rv20, 4) AS vrp
      FROM sk s LEFT JOIN lake.market_regime_daily r USING (trade_date)
      WHERE s.skew IS NOT NULL ORDER BY 1""", sk=sk)
    st = q("""
      SELECT min(date) AS start, max(date) AS end, count(*) AS n, median(skew) AS skew_med, median(put_atm) AS ratio_med,
             median(atm) AS atm_med, median(vrp) AS vrp_med, avg((vrp < 0)::INT) AS vrp_neg, median(rv20) AS rv_med,
             arg_max(date, skew) AS skew_max_date, max(skew) AS skew_max, arg_max(date, atm) AS atm_max_date, max(atm) AS atm_max
      FROM h""", h=h)
    return {'history': market.cols(q(GAP_ROWS_SQL, h=h)), 'stats': market.records(st)[0]}


# ------------------------------------------------------------------------------------------- growing quote sources
# DoltHub SPY end-of-day quotes (2020-, a narrow chain) and Alpaca options_eod snapshots (indicative feed, SPY and
# SPX/SPXW from 2026-12): the same 30-day skew method as the OptionsDX and spy_skew_daily series, each its own series
# (never stitched). A session counts only with >= SKEW_MIN_POINTS OTM contracts with an IV, and SKEW_AGG_SQL already
# interpolates 25 and 50 delta only between two quoted deltas (no extrapolation): a thin DoltHub day without a
# bracketing pair is skipped. Cached with market_cache.keyed on the source's max date and row count.

EOD_SOURCES = {     # key -> label, ticker, base SQL (trade_date, expiration, kind, strike, bid, ask, mid)
    'dolthub_spy': ('SPY quotes (DoltHub)', 'SPY',
                    "SELECT quote_date AS trade_date, expiration, kind, strike, bid, ask, mid "
                    "FROM lake.dolthub_option_quotes WHERE symbol = 'SPY'"),
    'alpaca_spx': ('SPX snapshot (Alpaca, indicative)', 'SPX',
                   "SELECT session_date AS trade_date, expiration, kind, strike, any_value(bid) AS bid, any_value(ask) AS ask, "
                   "(any_value(bid) + any_value(ask)) / 2 AS mid FROM lake.options_eod "
                   "WHERE ((contract >= 'SPX0' AND contract < 'SPX:') OR (contract >= 'SPXW0' AND contract < 'SPXW:')) "
                   "AND bid IS NOT NULL AND ask > 0 GROUP BY ALL"),
    'alpaca_spy': ('SPY snapshot (Alpaca, indicative)', 'SPY',
                   "SELECT session_date AS trade_date, expiration, kind, strike, bid, ask, (bid + ask) / 2 AS mid "
                   "FROM lake.options_eod WHERE contract >= 'SPY0' AND contract < 'SPY:' AND bid IS NOT NULL AND ask > 0"),
}
EOD_VERSION = '1'
SKEW_MIN_POINTS = 8


def eod_key(key: str, q=data.q) -> str:
    """The cache key of a growing source: its max date and row count (one cheap aggregate)."""
    r = q(f'SELECT max(trade_date)::VARCHAR AS d, count(*) AS n FROM ({EOD_SOURCES[key][2]})')
    return f'{r.d.iloc[0]}/{int(r.n.iloc[0])}'


def eod_chain_sql(key: str, lo_dte: int = 14, hi_dte: int = 60) -> str:
    """The source's OTM two-sided quotes lo_dte..hi_dte (puts K <= 1.02 S, calls K >= 0.98 S, bid > 0, mid >= 0.05)
    with S (SPY raw close / SPX index close that session), r (curve at the DTE), q (SPY trailing-12-month dividends /
    SPY close) and bid / ask."""
    _, tk, base = EOD_SOURCES[key]
    spot = ("SELECT trade_date, close AS S FROM lake.prices_adjusted WHERE symbol = 'SPY' AND traded AND close > 0"
            if tk == 'SPY' else
            "SELECT trade_date, close AS S FROM lake.silver.index_prices WHERE symbol = 'SPX' AND close > 0")
    joins, rate = data.curve_rate_sql('c')
    return f"""
WITH b AS ({base}),
sp AS ({spot}),
dv AS (SELECT ex_date, amount FROM lake.dividends_clean WHERE symbol = 'SPY'),
qy AS (SELECT p.trade_date, coalesce((SELECT sum(amount) FROM dv WHERE dv.ex_date > p.trade_date - INTERVAL 365 DAY
                                       AND dv.ex_date <= p.trade_date), 0) / p.close AS q
       FROM lake.prices_adjusted p WHERE p.symbol = 'SPY' AND p.traded AND p.close > 0
         AND p.trade_date IN (SELECT DISTINCT trade_date FROM b)),
c0 AS (SELECT b.trade_date, b.expiration, b.kind, b.strike, b.bid, b.ask, b.mid,
              (b.expiration - b.trade_date)::INTEGER AS dte, sp.S, coalesce(qy.q, 0) AS q
       FROM b JOIN sp USING (trade_date) LEFT JOIN qy USING (trade_date)),
c AS (SELECT * FROM c0 WHERE dte BETWEEN {lo_dte} AND {hi_dte} AND bid > 0 AND mid >= 0.05
        AND ((kind = 'P' AND strike <= 1.02 * S) OR (kind = 'C' AND strike >= 0.98 * S)))
SELECT c.*, {rate} AS r FROM c{joins}"""


def eod_skew_rows(key: str, q=data.q) -> pd.DataFrame:
    """One growing source's 30-day skew per session (SKEW_COLS), sessions with >= SKEW_MIN_POINTS IVs only."""
    def build():
        sk = _skew_from_chain(q(eod_chain_sql(key)), q)
        return sk[sk.n >= SKEW_MIN_POINTS] if len(sk) else sk
    return market_cache.keyed(f'eod_{key}_skew', eod_key(key, q), build, version=EOD_VERSION)


def coverage_note(label: str, dates, gap_sessions: int = 5, max_gaps: int = 6, key: str | None = None) -> dict | None:
    """A source's span on the chart and its runs of more than gap_sessions lake sessions without a value inside it (the
    max_gaps longest, in date order; more_gaps counts the rest). `key` (the series' source key) lets the chart shade
    the span and mark the handover (kit.tsx sourceSeams)."""
    d = pd.DatetimeIndex(sorted(pd.to_datetime(pd.Index(dates).dropna().unique())))
    if not len(d):
        return None
    s = data.sessions().trade_date
    win = pd.DatetimeIndex(s[(s >= d[0]) & (s <= d[-1])])
    miss = ~win.isin(d)
    gaps, i = [], 0
    while i < len(win):
        if miss[i]:
            j = i
            while j + 1 < len(win) and miss[j + 1]:
                j += 1
            if j - i + 1 > gap_sessions:
                gaps.append({'start': f'{win[i]:%Y-%m-%d}', 'end': f'{win[j]:%Y-%m-%d}', 'sessions': j - i + 1})
            i = j + 1
        else:
            i += 1
    top = sorted(sorted(gaps, key=lambda g: -g['sessions'])[:max_gaps], key=lambda g: g['start'])   # the longest
    return {**({'key': key} if key else {}), 'label': label, 'start': f'{d[0]:%Y-%m-%d}', 'end': f'{d[-1]:%Y-%m-%d}', 'sessions': len(d),
            'missing': int(miss.sum()), 'gaps': top, 'more_gaps': max(0, len(gaps) - max_gaps)}


def _source_series(label: str, sk: pd.DataFrame, q, gap_days: int = 10) -> dict | None:
    """One source's per-session skew / ATM / realized / IV - realized, with NULL rows that break the line after a
    > gap_days hole."""
    if sk is None or sk.empty:
        return None
    h = q("""
      SELECT s.trade_date AS date, round(s.skew, 4) AS skew, round(s.put_atm, 4) AS put_atm, round(s.atm, 4) AS atm,
             round(r.spx_rv20, 4) AS rv20, round(s.atm - r.spx_rv20, 4) AS vrp
      FROM sk s LEFT JOIN lake.market_regime_daily r USING (trade_date)
      WHERE s.skew IS NOT NULL ORDER BY 1""", sk=sk)
    if h.empty:
        return None
    return {'label': label, 'history': market.cols(q(GAP_ROWS_SQL.replace('> 20', f'> {gap_days}'), h=h)),
            'start': f'{pd.Timestamp(h.date.iloc[0]):%Y-%m-%d}', 'end': f'{pd.Timestamp(h.date.iloc[-1]):%Y-%m-%d}',
            'n': len(h), '_dates': h.date}


def _skew_sources(res: dict, q) -> dict:
    """Payload `skew_sources`: every source's series (OptionsDX SPX, DoltHub SPY, Alpaca SPX / SPY, SPY trades) and the
    coverage note computed from them."""
    rows = [('optionsdx', 'SPX quotes (OptionsDX)', res['spx_skew'], 20)]
    rows += [(k, EOD_SOURCES[k][0], res[f'eod_{k}'], 10) for k in EOD_SOURCES]
    rows.append(('trades', 'SPY (trades)', res['spy_skew'], 10))
    series, cov = [], []
    for key, label, sk, gd in rows:
        x = _source_series(label, sk, q, gd)
        if x is None:
            continue
        c = coverage_note(label, x.pop('_dates'), key=key)
        series.append({'key': key, **x})
        cov.append(c)
    return {'series': series, 'coverage': cov}


# ------------------------------------------------------------------------------------------- data sources
# One function per heavy history. The basket stays in the local cache: the gold table implied_correlation_daily
# keeps only the per-session aggregates, not the members the basket table shows.

def corr_rows(q=data.q) -> pd.DataFrame:
    """The correlation basket per session (basket_sql columns: trade_date, symbol, mcap, iv30, adv, member)."""
    return market_cache.incremental('volatility_corr_basket', basket_sql, version='1', q=q)


def skew_rows(q=data.q) -> pd.DataFrame:
    """SPY 30-day skew per session from the gold table lake.spy_skew_daily (columns: trade_date, dte_lo, dte_hi,
    put25, call25, atm, skew, put_atm, n = contracts with an IV)."""
    return q("""SELECT trade_date, dte_lo, dte_hi, put25, call25, atm, skew, put_atm, contracts AS n
                FROM lake.spy_skew_daily ORDER BY trade_date""")


# ------------------------------------------------------------------------------------------- build

def _cboe_vix(q) -> dict:
    """Payload cboe_vix: the VIX-option put/call ratio (Cboe product VIX, 2006-02 on; open interest 2019-10 on) from
    optlab/market_cboe.py (imported here: market_cboe imports this module)."""
    from optlab import market_cboe
    return market_cboe.subset(q, ('VIX',))


def build(q=data.q) -> dict:
    t0 = time.time()
    jobs = {k: (lambda k=k: market.shared(k, q)) for k in ('history', 'episodes', 'volstats', 'term')}
    jobs.update({
        'basket': lambda: corr_rows(q),
        'realized_corr': REALIZED_CORR_SQL,
        'spy_skew': lambda: skew_rows(q),
        'spx_skew': lambda: spx_skew_rows(q),
        **{f'eod_{k}': (lambda k=k: eod_skew_rows(k, q)) for k in EOD_SOURCES},
        'cboe_vix': lambda: _cboe_vix(q),
    })
    res, timings = market.parallel(jobs, q)
    h = res['history']
    bk = res['basket']
    corr = _corr_panel(q(IMPLIED_CORR_SQL, bk=bk), res['realized_corr'], q)
    today = q(BASKET_TODAY_SQL, bk=bk)
    corr['basket'] = market.records(today[today.member].drop(columns=['member', 'adv_b']))
    corr['basket_gaps'] = market.records(today[~today.member][['symbol', 'adv_b']])
    corr['basket_n'] = BASKET_N
    return {
        **market.meta(t0, timings, h['date'].iloc[-1] if len(h) else None),
        'history': market.cols(h, HISTORY_COLS),
        'backwardation': market.records(res['episodes']),
        'vol': {'stats': {r['metric']: r for r in market.records(res['volstats'])}, 'term': market.records(res['term'])},
        'corr': corr,
        'skew': _skew_panel(res['spy_skew'], q),
        'spx_quotes': _spx_quotes_panel(res['spx_skew'], q),
        'skew_sources': _skew_sources(res, q),
        'cboe_vix': res['cboe_vix'],
    }
