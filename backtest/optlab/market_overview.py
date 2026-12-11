"""Market tab `overview` (GET /api/market/overview): the summary band, the six tiles, the headline row that links
into the other tabs, and "What happened next".

Put/call headline cards (payload `putcall`, optlab/market_cboe.py stats only, added 2026-12-06): Cboe equity-option
and SPX + SPXW 10-day put/call with percentiles since 2003 / 2010 and over 5 years; they link to Sentiment / Options.

What happened next: every SPX session since 2001 is classified on four dimensions, all in DuckDB SQL over
lake.market_regime_daily (SPX, VIX, VIX3M, vix_pct_252):
  vix    VIX percentile in its trailing 252 sessions (vix_pct_252): < 25, 25-75, 75-90, >= 90
  term   VIX/VIX3M: contango (< 1) or backwardation (>= 1); unknown before VIX3M starts (2006-07-17)
  trend  SPX vs its 200-session average: above / below
  dd     SPX vs its 252-session closing high: 0 to -5%, -5 to -10%, -10 to -20%, -20% or worse
Past sessions are matched to the newest session on all four (set `all`), on at least three (`three`) and on at least
two (`two`); `base` is every classified session (the unconditional rate). Consecutive matching sessions are one
episode (gaps of up to GAP sessions are bridged) and an episode is measured from its first day, so a long
regime counts once. For each set: SPX forward price returns over 5/21/63/126 sessions (median, mean, share
positive, worst, best, quartiles, n), the worst close vs the entry close within 21 and 63 sessions, and VIX 21
sessions later. Python only reshapes the frames.

PANELS (badges, optlab/market_panels.py): the gauge tiles (S&P 500, VIX, VIX/VIX3M, VIX - RV, IV rank, 10Y; plus the
next-release card) carry spx_regime_signals (noise) because three of them are the regime features that study tested;
the headline cards are links with numbers, no study; What happened next = spx_regime_signals (same four gauges).
"""
from __future__ import annotations

import time

import pandas as pd

from optlab import data, engine, market, market_cboe

PANELS = {
    'overview_summary': {'sources': ['index_prices', 'regime', 'iv_rank', 'rates', 'macro'],
                         'study': 'spx_regime_signals'},
    'overview_headlines': {'sources': ['index_prices', 'regime', 'iv_rank', 'macro', 'cboe'], 'study': None},
    'overview_next': {'sources': ['regime'], 'study': 'spx_regime_signals'},
}

GAP = 5                 # sessions: matching days up to GAP sessions apart belong to one episode
SMALL_N = 10            # fewer independent episodes (with a 1M outcome) than this -> the page warns prominently
HORIZONS = [('f1w', '1W', 5), ('f1m', '1M', 21), ('f3m', '3M', 63), ('f6m', '6M', 126)]
BINS = {'f1w': 0.01, 'f1m': 0.02, 'f3m': 0.04, 'f6m': 0.05}      # histogram bin width per horizon
SETS = [('all', 4, 'All 4 conditions'), ('three', 3, 'At least 3 of 4'), ('two', 2, 'At least 2 of 4'),
        ('base', 0, 'All sessions (base rate)')]
DIMS = {
    'vix': {'label': 'VIX 1-year percentile', 'buckets': {'lt25': 'below 25th', '25-75': '25th-75th',
                                                         '75-90': '75th-90th', 'ge90': '90th or higher'}},
    'term': {'label': 'VIX term structure', 'buckets': {'contango': 'contango (VIX < VIX3M)',
                                                       'backwardation': 'backwardation (VIX >= VIX3M)'}},
    'trend': {'label': 'S&P 500 vs 200-day', 'buckets': {'above': 'above its 200-day average',
                                                        'below': 'below its 200-day average'}},
    'dd': {'label': 'S&P 500 from 52-week high', 'buckets': {'0-5': 'within 5%', '5-10': '5-10% below',
                                                            '10-20': '10-20% below', 'ge20': '20% or more below'}},
}

_lead = ',\n         '.join(f'lead(spx, {n}) OVER o / spx - 1 AS {k}' for k, _, n in HORIZONS)
_sets = ', '.join(f"('{s}', {k})" for s, k, _ in SETS)

# One row per (set, matching session) with its episode bookkeeping; the aggregates below run on this frame.
MATCH_SQL = f"""
WITH r AS (
  SELECT trade_date, spx, vix, vix_pct_252 AS vix_pct, vix_term,
         row_number() OVER o AS rn,
         CASE WHEN count(*) OVER w200 = 200 THEN spx / avg(spx) OVER w200 - 1 END AS vs200,
         CASE WHEN count(*) OVER w252 = 252 THEN spx / max(spx) OVER w252 - 1 END AS dd52,
         {_lead},
         CASE WHEN lead(spx, 21) OVER o IS NOT NULL THEN least(min(spx) OVER f21 / spx - 1, 0) END AS mae1m,
         CASE WHEN lead(spx, 63) OVER o IS NOT NULL THEN least(min(spx) OVER f63 / spx - 1, 0) END AS mae3m,
         lead(vix, 21) OVER o AS vix_1m
  FROM lake.market_regime_daily WHERE spx > 0
  WINDOW o AS (ORDER BY trade_date),
         w200 AS (ORDER BY trade_date ROWS 199 PRECEDING), w252 AS (ORDER BY trade_date ROWS 251 PRECEDING),
         f21 AS (ORDER BY trade_date ROWS BETWEEN 1 FOLLOWING AND 21 FOLLOWING),
         f63 AS (ORDER BY trade_date ROWS BETWEEN 1 FOLLOWING AND 63 FOLLOWING)),
c AS (
  SELECT *,
    CASE WHEN vix_pct IS NULL THEN NULL WHEN vix_pct < 0.25 THEN 'lt25' WHEN vix_pct < 0.75 THEN '25-75'
         WHEN vix_pct < 0.90 THEN '75-90' ELSE 'ge90' END AS d_vix,
    CASE WHEN vix_term IS NULL THEN NULL WHEN vix_term >= 1 THEN 'backwardation' ELSE 'contango' END AS d_term,
    CASE WHEN vs200 IS NULL THEN NULL WHEN vs200 >= 0 THEN 'above' ELSE 'below' END AS d_trend,
    CASE WHEN dd52 > -0.05 THEN '0-5' WHEN dd52 > -0.10 THEN '5-10' WHEN dd52 > -0.20 THEN '10-20'
         ELSE 'ge20' END AS d_dd
  FROM r WHERE dd52 IS NOT NULL),
t AS (SELECT * FROM c WHERE d_vix IS NOT NULL AND d_term IS NOT NULL AND d_trend IS NOT NULL
      QUALIFY row_number() OVER (ORDER BY trade_date DESC) = 1),
m AS (
  SELECT c.*, c.trade_date = t.trade_date AS is_today,
         coalesce(c.d_vix = t.d_vix, FALSE) AS m_vix, coalesce(c.d_term = t.d_term, FALSE) AS m_term,
         coalesce(c.d_trend = t.d_trend, FALSE) AS m_trend, coalesce(c.d_dd = t.d_dd, FALSE) AS m_dd
  FROM c, t),
s AS (
  SELECT v.name, m.*, m_vix::INT + m_term::INT + m_trend::INT + m_dd::INT AS k
  FROM m JOIN (VALUES {_sets}) v(name, min_k) ON m_vix::INT + m_term::INT + m_trend::INT + m_dd::INT >= v.min_k),
e AS (
  SELECT *, CASE WHEN name = 'base' THEN TRUE
                 ELSE coalesce(rn - lag(rn) OVER (PARTITION BY name ORDER BY rn) > {GAP} + 1, TRUE) END AS ep_start
  FROM s)
SELECT *, (sum(ep_start::INT) OVER (PARTITION BY name ORDER BY rn))::INT AS ep_id FROM e"""

_unpivot = f"""UNPIVOT (SELECT name, ep_start, {', '.join(k for k, _, _ in HORIZONS)} FROM e)
               ON {', '.join(k for k, _, _ in HORIZONS)} INTO NAME h VALUE ret"""

STATS_SQL = f"""
WITH l AS ({_unpivot}),
b AS (SELECT 'days' AS basis, * FROM l UNION ALL SELECT 'episodes', * FROM l WHERE ep_start)
SELECT name AS set, basis, h, count(*) AS n, round(median(ret), 5) AS median, round(avg(ret), 5) AS mean,
       round(avg((ret > 0)::INT), 4) AS pct_pos, round(min(ret), 5) AS worst, round(max(ret), 5) AS best,
       round(quantile_cont(ret, 0.25), 5) AS p25, round(quantile_cont(ret, 0.75), 5) AS p75
FROM b GROUP BY ALL ORDER BY set, basis, h"""

RISK_SQL = """
WITH b AS (SELECT 'days' AS basis, * FROM e UNION ALL SELECT 'episodes', * FROM e WHERE ep_start)
SELECT name AS set, basis,
       count(mae1m) AS n_1m, round(median(mae1m), 5) AS mae1m_median, round(min(mae1m), 5) AS mae1m_worst,
       count(mae3m) AS n_3m, round(median(mae3m), 5) AS mae3m_median, round(min(mae3m), 5) AS mae3m_worst,
       round(avg((mae3m <= -0.10)::INT), 4) AS mae3m_share_10,
       count(vix_1m) AS n_vix, round(median(vix_1m), 2) AS vix1m_median, round(avg(vix_1m), 2) AS vix1m_mean,
       round(median(vix_1m - vix), 2) AS vix_chg_median, round(avg((vix_1m < vix)::INT), 4) AS vix_lower_share
FROM b GROUP BY ALL ORDER BY set, basis"""

SETS_SQL = """
SELECT name AS set, count(*) AS days, sum(ep_start::INT)::INT AS episodes,
       count(*) FILTER (WHERE ep_start AND f1m IS NOT NULL) AS episodes_1m,
       min(trade_date) AS first, max(trade_date) AS last
FROM e GROUP BY ALL"""

EPISODES_SQL = """
SELECT name AS set, ep_id, min(trade_date) AS start, max(trade_date) AS "end", count(*) AS days,
       round(max(spx) FILTER (WHERE ep_start), 2) AS spx, round(max(vix) FILTER (WHERE ep_start), 2) AS vix,
       max(k) FILTER (WHERE ep_start) AS k,
       bool_or(m_vix AND ep_start) AS m_vix, bool_or(m_term AND ep_start) AS m_term,
       bool_or(m_trend AND ep_start) AS m_trend, bool_or(m_dd AND ep_start) AS m_dd,
       round(max(f1w) FILTER (WHERE ep_start), 5) AS f1w, round(max(f1m) FILTER (WHERE ep_start), 5) AS f1m,
       round(max(f3m) FILTER (WHERE ep_start), 5) AS f3m, round(max(f6m) FILTER (WHERE ep_start), 5) AS f6m,
       round(max(mae3m) FILTER (WHERE ep_start), 5) AS mae3m, bool_or(is_today) AS current
FROM e WHERE name <> 'base' GROUP BY ALL ORDER BY set, start"""

HIST_SQL = f"""
WITH l AS ({_unpivot}),
w AS (SELECT * FROM (VALUES {', '.join(f"('{k}', {w})" for k, w in BINS.items())}) v(h, w))
SELECT name AS set, h, round(floor(ret / w.w) * w.w, 4) AS lo, count(*) AS n
FROM l JOIN w USING (h) WHERE ep_start GROUP BY ALL ORDER BY set, h, lo"""

TODAY_SQL = """
SELECT trade_date AS date, round(spx, 2) AS spx, round(vix, 2) AS vix, round(vix_pct, 4) AS vix_pct,
       round(vix_term, 4) AS vix_term, round(vs200, 5) AS vs200, round(dd52, 5) AS dd52, d_vix, d_term, d_trend, d_dd
FROM e WHERE name = 'base' AND is_today"""


def _backtest_preset(today: dict) -> dict:
    """Which of today's conditions the options builder's regime guard rails (engine.Config) can express. A link is
    offered only when all four can; otherwise it is disabled with the reason. Nothing here adds engine features."""
    fields = set(engine.Config.__dataclass_fields__)
    cfg, missing = {}, []
    v = today.get('d_vix')
    if v == 'lt25' and 'vix_pct_max' in fields:
        cfg['vix_pct_max'] = 25
    elif v == 'lt25':
        missing.append('a VIX percentile maximum')
    else:
        missing.append(f"VIX percentile {DIMS['vix']['buckets'].get(v, v)} (the builder has a percentile maximum "
                       f"only, no minimum)")
    t = today.get('d_term')
    if t == 'contango' and 'require_contango' in fields:
        cfg['require_contango'] = True
    else:
        missing.append('VIX backwardation (the builder can only require contango)' if t == 'backwardation'
                       else 'VIX term structure')
    missing.append('S&P 500 vs its 200-day average (no such guard rail)')
    missing.append('S&P 500 drawdown from its 52-week high (no such guard rail)')
    return {'supported': not missing, 'config': cfg if not missing else None, 'partial': cfg, 'missing': missing,
            'reason': ('The options builder\'s regime guard rails cannot express: ' + '; '.join(missing) + '.')
            if missing else None}


def what_next(q=data.q) -> dict:
    t0 = time.time()
    e = q(MATCH_SQL)
    res, timings = market.parallel({
        'stats': lambda: q(STATS_SQL, e=e), 'risk': lambda: q(RISK_SQL, e=e), 'sets': lambda: q(SETS_SQL, e=e),
        'episodes': lambda: q(EPISODES_SQL, e=e), 'hist': lambda: q(HIST_SQL, e=e), 'today': lambda: q(TODAY_SQL, e=e),
    })
    today = market.records(res['today'])[0] if len(res['today']) else {}
    for k in ('date',):
        if today.get(k) is not None:
            today[k] = pd.Timestamp(today[k]).strftime('%Y-%m-%d')
    sets = {r['set']: r for r in market.records(res['sets'])}
    for r in sets.values():
        for k in ('first', 'last'):
            r[k] = pd.Timestamp(r[k]).strftime('%Y-%m-%d')
    eps = res['episodes']
    for c in ('start', 'end'):
        eps[c] = pd.to_datetime(eps[c]).dt.strftime('%Y-%m-%d')
    return {
        'today': today,
        'dims': DIMS,
        'sets': [{'id': s, 'min_k': k, 'label': lbl, **sets.get(s, {'days': 0, 'episodes': 0, 'episodes_1m': 0})}
                 for s, k, lbl in SETS],
        'horizons': [{'key': k, 'label': lbl, 'sessions': n} for k, lbl, n in HORIZONS],
        'stats': market.records(res['stats']),
        'risk': market.records(res['risk']),
        'episodes': market.records(eps),
        'hist': market.records(res['hist']),
        'bins': BINS,
        'gap': GAP,
        'small_n': SMALL_N,
        'backtest': _backtest_preset(today),
        'seconds': round(time.time() - t0, 2),
        'query_seconds': timings,
    }


def build(q=data.q) -> dict:
    t0 = time.time()
    res, timings = market.parallel({
        'history': lambda: market.shared('history', q), 'index': lambda: market.shared('index', q),
        'volstats': lambda: market.shared('volstats', q), 'breadth': lambda: market.shared('breadth', q),
        'events': lambda: market.shared('events', q), 'next': lambda: what_next(q),
        'putcall': lambda: market_cboe.subset(q, ('EQUITY', 'SPX'), history=False),
    }, q)
    h = res['history']
    last = h.iloc[-1].to_dict() if len(h) else {}
    idx = {r['symbol']: r for r in market.records(res['index'])}
    b = res['breadth']
    tail = h.tail(market.SPARK)
    return {
        **market.meta(t0, timings, last.get('date')),
        'state': market._state(last, idx),
        'indexes': [dict(idx[s], name=n) for s, n in market.INDEXES.items() if s in idx],
        'vol': {k: r for k, r in ((r['metric'], r) for r in market.records(res['volstats']))},
        'breadth': {'min_obs': market.IV_MIN_OBS, 'today': b.iloc[-1].to_dict() if len(b) else None,
                    'median_tail': b['median'].tail(market.SPARK).tolist()},
        'tail': market.cols(tail, ['date', 'spx', 'vix', 'vix_term', 'vrp20', 'r_10y', 'slope_10y_2y', 'vix_pct']),
        'spx': market.cols(h, ['date', 'spx']),
        'events': market.records(res['events'])[:3],
        'next': res['next'],
        'putcall': res['putcall'],
    }
