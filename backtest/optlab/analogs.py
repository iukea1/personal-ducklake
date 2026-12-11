"""'Similar setups': how short options like one on today's screen did on real historical quotes (Market tabs `ideas`
and `today`; docs/DEBUGGING.md §5b "Ideas").

Sources, each its own series (never pooled):
  optionsdx  lake.optionsdx_spx_quotes, SPX/SPXW 16:00 bid/ask 2010-2023 (no 2014, no 2021-01..06)
  dolthub    lake.dolthub_option_quotes, SPY end-of-day quotes 2019-05.. (thin: ~3 expiries x 11 strikes near spot)
Single stocks have no quote history in the lake: analog() returns None for them and the UI says "no quote history".

Outcome rows (one per quoted contract on each weekly entry date = the first quote date of each ISO week): every
two-sided quote (bid > 0, mid >= 0.05) with the vendor |delta| in [0.04, 0.56] and 5-80 DTE. The short option sells
at the BID. Two exits:
  expiry  hold to settlement: P&L = bid - intrinsic at settlement. SPX PM (SPXW) settles at the SPX close of the
          expiration day, AM monthlies at the SPX open of the settlement morning (the vendor dates AM monthlies on
          their Thursday last trading day until 2016-08: then the next session's open); SPY at its raw close on the
          expiration day (prices_adjusted.close; early exercise ignored).
  managed close at the 21-DTE session (the first quote date with expiration - date <= 21) at that day's ASK when
          entry DTE > 21, else hold to expiry; NULL when the contract has no quote that day.
P&L is a fraction of the premium (bid). VIX at entry = lake.market_regime_daily.vix that session.

The rows live in the local Market cache (market_cache.static for the closed OptionsDX source, market_cache.keyed on
max date / row count for DoltHub): only derived P&L fractions, DTE, |delta| and VIX, never a vendor price, and the
payload carries only aggregates (OptionsDX licence: personal use, aggregates only).

Matching (analog()): same kind, |delta| within DELTA_TOL, DTE within DTE_TOL and VIX in today's VIX_BUCKETS bucket; per
entry date only the one contract nearest the target (|delta| distance + DTE distance / 100), so one week counts once.
Stats per exit: n, share that kept >= 50% of the premium (P&L >= 0.5 x premium), median P&L % and the 5th percentile.
"""
from __future__ import annotations

import pandas as pd

from optlab import data, market_cache

VERSION = '1'
DELTA_TOL = 0.03
DTE_TOL = 7
MANAGE_DTE = 21
VIX_BUCKETS = [(0, 15, '< 15'), (15, 20, '15-20'), (20, 25, '20-25'), (25, 30, '25-30'), (30, 1000, '>= 30')]
SOURCES = {
    'optionsdx': {'label': 'SPX quotes (OptionsDX) 2010-2023', 'tickers': ('SPX', 'SPY')},
    'dolthub': {'label': 'SPY quotes (DoltHub) 2019-', 'tickers': ('SPY', 'SPX')},
}
COLS = ['entry', 'kind', 'dte', 'adelta', 'vix', 'pnl_exp', 'pnl_mgd']


def vix_bucket(v) -> str | None:
    if v is None or v != v:
        return None
    for lo, hi, lab in VIX_BUCKETS:
        if lo <= v < hi:
            return lab
    return None


def _bucket_sql(col: str) -> str:
    return 'CASE ' + ' '.join(f"WHEN {col} < {hi} THEN '{lab}'" for _, hi, lab in VIX_BUCKETS) + ' END'


OPTIONSDX_SQL = f"""
WITH qd AS (SELECT DISTINCT quote_date FROM lake.optionsdx_spx_quotes),
wk AS (SELECT min(quote_date) AS d FROM qd GROUP BY yearweek(quote_date)),
e AS (
  SELECT q.quote_date AS entry, q.expiration AS vexp, q.settlement_inferred AS settle, q.kind, q.strike, q.bid,
         abs(q.delta) AS adelta, (q.expiration - q.quote_date)::INTEGER AS dte
  FROM lake.optionsdx_spx_quotes q
  WHERE q.quote_date IN (SELECT d FROM wk) AND q.bid > 0 AND q.mid >= 0.05 AND abs(q.delta) BETWEEN 0.04 AND 0.56
    AND q.expiration - q.quote_date BETWEEN 5 AND 80),
st AS (
  SELECT DISTINCT e.vexp, e.settle,
         CASE WHEN e.settle = 'AM' AND e.vexp < DATE '2016-09-01' THEN s.next_session ELSE e.vexp END AS sdate
  FROM e JOIN lake.sessions s ON s.trade_date = e.vexp),
px AS (SELECT trade_date, open, close FROM lake.silver.index_prices WHERE symbol = 'SPX'),
sv AS (SELECT st.vexp, st.settle, CASE WHEN st.settle = 'AM' THEN px.open ELSE px.close END AS S
       FROM st JOIN px ON px.trade_date = st.sdate),
xd AS (SELECT DISTINCT e.vexp, (SELECT min(quote_date) FROM qd WHERE quote_date >= e.vexp - {MANAGE_DTE}) AS xdate
       FROM e),
z AS (SELECT quote_date, expiration AS vexp, settlement_inferred AS settle, kind, strike, any_value(ask) AS xask
      FROM lake.optionsdx_spx_quotes
      WHERE ask > 0 AND quote_date IN (SELECT xdate FROM xd) GROUP BY ALL),
x AS (
  SELECT e.*, sv.S, xd.xdate, z.xask
  FROM e JOIN sv USING (vexp, settle) JOIN xd USING (vexp)
  LEFT JOIN z ON z.quote_date = xd.xdate AND z.vexp = e.vexp AND z.settle = e.settle AND z.kind = e.kind
             AND z.strike = e.strike)
SELECT x.entry, x.kind, x.dte, x.adelta::FLOAT AS adelta, r.vix::FLOAT AS vix,
       ((x.bid - CASE WHEN x.kind = 'P' THEN greatest(x.strike - x.S, 0) ELSE greatest(x.S - x.strike, 0) END)
         / x.bid)::FLOAT AS pnl_exp,
       (CASE WHEN x.dte <= {MANAGE_DTE} THEN
               (x.bid - CASE WHEN x.kind = 'P' THEN greatest(x.strike - x.S, 0) ELSE greatest(x.S - x.strike, 0) END)
             WHEN x.xask IS NOT NULL AND x.xdate > x.entry THEN x.bid - x.xask END / x.bid)::FLOAT AS pnl_mgd
FROM x JOIN lake.market_regime_daily r ON r.trade_date = x.entry
ORDER BY 1, 2, 3"""

DOLTHUB_SQL = f"""
WITH d AS (SELECT quote_date, expiration, kind, strike, bid, ask, mid, delta FROM lake.dolthub_option_quotes
           WHERE symbol = 'SPY'),
qd AS (SELECT DISTINCT quote_date FROM d),
wk AS (SELECT min(quote_date) AS d FROM qd GROUP BY yearweek(quote_date)),
e AS (SELECT quote_date AS entry, expiration AS vexp, kind, strike, bid, abs(delta) AS adelta,
             (expiration - quote_date)::INTEGER AS dte
      FROM d WHERE quote_date IN (SELECT d FROM wk) AND bid > 0 AND mid >= 0.05 AND abs(delta) BETWEEN 0.04 AND 0.56
        AND expiration - quote_date BETWEEN 5 AND 80),
sv AS (SELECT trade_date AS vexp, close AS S FROM lake.prices_adjusted WHERE symbol = 'SPY' AND traded AND close > 0),
xd AS (SELECT DISTINCT e.vexp, (SELECT min(quote_date) FROM qd WHERE quote_date >= e.vexp - {MANAGE_DTE}) AS xdate
       FROM e),
x AS (SELECT e.*, sv.S, xd.xdate, z.ask AS xask
      FROM e JOIN sv USING (vexp) JOIN xd USING (vexp)
      LEFT JOIN (SELECT quote_date, expiration, kind, strike, any_value(ask) AS ask FROM d WHERE ask > 0
                 GROUP BY ALL) z
        ON z.quote_date = xd.xdate AND z.expiration = e.vexp AND z.kind = e.kind AND z.strike = e.strike)
SELECT x.entry, x.kind, x.dte, x.adelta::FLOAT AS adelta, r.vix::FLOAT AS vix,
       ((x.bid - CASE WHEN x.kind = 'P' THEN greatest(x.strike - x.S, 0) ELSE greatest(x.S - x.strike, 0) END)
         / x.bid)::FLOAT AS pnl_exp,
       (CASE WHEN x.dte <= {MANAGE_DTE} THEN
               (x.bid - CASE WHEN x.kind = 'P' THEN greatest(x.strike - x.S, 0) ELSE greatest(x.S - x.strike, 0) END)
             WHEN x.xask IS NOT NULL AND x.xdate > x.entry THEN x.bid - x.xask END / x.bid)::FLOAT AS pnl_mgd
FROM x JOIN lake.market_regime_daily r ON r.trade_date = x.entry
ORDER BY 1, 2, 3"""


def outcome_rows(source: str, q=data.q) -> pd.DataFrame:
    """The per-contract outcome rows of one source (COLS), from the local Market cache."""
    if source == 'optionsdx':
        return market_cache.static('analog_outcomes_optionsdx', lambda: q(OPTIONSDX_SQL), version=VERSION)
    if source == 'dolthub':
        k = q("SELECT max(quote_date)::VARCHAR AS d, count(*) AS n FROM lake.dolthub_option_quotes WHERE symbol = 'SPY'")
        return market_cache.keyed('analog_outcomes_dolthub', f'{k.d.iloc[0]}/{int(k.n.iloc[0])}',
                                  lambda: q(DOLTHUB_SQL), version=VERSION)
    raise ValueError(source)


STATS_SQL = f"""
WITH m AS (
  SELECT o.*, abs(o.adelta - t.adelta) + abs(o.dte - t.dte) / 100.0 AS dist FROM o, t
  WHERE o.kind = t.kind AND abs(o.adelta - t.adelta) <= {DELTA_TOL} AND abs(o.dte - t.dte) <= {DTE_TOL}
    AND ({_bucket_sql('o.vix')}) = t.vix_bucket
  QUALIFY row_number() OVER (PARTITION BY o.entry ORDER BY dist, o.dte) = 1)
SELECT count(*) AS n, min(entry) AS first, max(entry) AS last,
       count(pnl_exp) AS n_exp, avg((pnl_exp >= 0.5)::INT) AS keep50_exp, median(pnl_exp) AS med_exp,
       quantile_cont(pnl_exp, 0.05) AS p5_exp, avg((pnl_exp < 0)::INT) AS loss_exp,
       count(pnl_mgd) AS n_mgd, avg((pnl_mgd >= 0.5)::INT) FILTER (WHERE pnl_mgd IS NOT NULL) AS keep50_mgd,
       median(pnl_mgd) AS med_mgd, quantile_cont(pnl_mgd, 0.05) AS p5_mgd
FROM m"""


def _r(x, nd=4):
    return None if x is None or x != x else round(float(x), nd)


def analog(ticker: str, kind: str, adelta: float, dte: int, vix: float | None, q=data.q) -> list[dict] | None:
    """Analog stats per source for a short `kind` option at |delta| `adelta` and `dte` days in today's VIX bucket.
    None when the ticker has no quote history (single stocks); a source with no match reports n = 0."""
    srcs = [s for s, m in SOURCES.items() if ticker in m['tickers']]
    b = vix_bucket(vix)
    if not srcs or b is None:
        return None
    t = pd.DataFrame([{'kind': kind, 'adelta': float(abs(adelta)), 'dte': int(dte), 'vix_bucket': b}])
    out = []
    for s in srcs:
        r = q(STATS_SQL, o=outcome_rows(s, q), t=t).iloc[0].to_dict()
        out.append({'source': s, 'label': SOURCES[s]['label'], 'vix_bucket': b,
                    'n': int(r['n']), 'first': None if pd.isna(r['first']) else f"{pd.Timestamp(r['first']):%Y-%m-%d}",
                    'last': None if pd.isna(r['last']) else f"{pd.Timestamp(r['last']):%Y-%m-%d}",
                    'expiry': {'n': int(r['n_exp']), 'keep50': _r(r['keep50_exp']), 'median': _r(r['med_exp']),
                               'p5': _r(r['p5_exp']), 'loss': _r(r['loss_exp'])},
                    'managed': {'n': int(r['n_mgd']), 'keep50': _r(r['keep50_mgd']), 'median': _r(r['med_mgd']),
                                'p5': _r(r['p5_mgd'])}})
    return out
