"""Market tab `breadth` (GET /api/market/breadth): how many US common stocks take part in the index's move.

Panels: % of stocks above their 50/200-day averages (with the S&P 500), the advance/decline line, new 52-week highs
minus new lows, the McClellan oscillator and summation index, summary tiles with percentiles vs history, the size of
the universe per session, and a one-line "breadth vs index" divergence takeaway.

The heavy part (window functions per symbol over ~24M prices_adjusted rows, then one aggregate row per session) is the
gold table lake.market_breadth_daily, built incrementally by the ETL (scripts/derive.py -> market_gold.py; it replaced
the local cache 'breadth_daily' on 2026-11-29). Every derived series (A/D line, EMAs, summation, percentiles) is
computed in DuckDB over that per-session frame (daily_rows()).

Universe (point in time, per session; defined in market_gold.py): US common stocks from security_master. Out:
ETFs/ETNs/funds (Yahoo quote_type ETF/MUTUALFUND, any symbol in silver.fund_profiles, unclassified symbols listed on
ARCA/BATS), warrants, units, rights, preferreds, notes, SPACs (name patterns, Yahoo industry 'Shell Companies', NASDAQ 5th-letter W/U/R),
test symbols, and symbols that are not 1-5 letters with an optional one-letter class suffix (BRK.B stays; TFC.PRI goes).
In on a session: traded that day, raw close >= $5, 20-session average dollar volume (close * volume) >= $1M.
Prices start 2016-01-04 (Alpaca), so 50/200-day series start in 2016 and 52-week highs/lows in 2017.

PANELS (badges, optlab/market_panels.py): all descriptive (no study tested breadth as a signal); source breadth,
plus index_prices where the S&P 500 is drawn or quoted (summary tiles/headline, % above, A/D line).
"""
from __future__ import annotations

import json
import time

from optlab import data, market

PANELS = {
    'breadth_summary': {'sources': ['breadth', 'index_prices'], 'study': None},
    'breadth_pct_above': {'sources': ['breadth', 'index_prices'], 'study': None},
    'breadth_ad_line': {'sources': ['breadth', 'index_prices'], 'study': None},
    'breadth_highs_lows': {'sources': ['breadth'], 'study': None},
    'breadth_mcclellan': {'sources': ['breadth'], 'study': None},
    'breadth_universe': {'sources': ['breadth'], 'study': None},
}

MIN_PRICE = 5.0                        # universe thresholds, applied by market_gold.py (reported in `params` only)
MIN_DV20 = 1e6
EMA_FAST, EMA_SLOW = 19, 39            # McClellan: 10% and 5% exponential averages of ratio-adjusted net advances


def daily_rows(q=data.q):
    """One row per session from the gold table lake.market_breadth_daily (built by the ETL's market_gold.py with the
    universe and formulas described above), renamed to the columns SERIES_SQL reads: n, adv, dec, nh, nl plus the
    window counts n50/above50, n200/above200, n252."""
    return q("""SELECT trade_date, universe AS n, n50, above50, n200, above200, advancers AS adv, decliners AS dec,
                       n252, new_highs AS nh, new_lows AS nl
                FROM lake.market_breadth_daily ORDER BY trade_date""")


# Derived series over the per-session frame `c` (+ SPX from index_prices). x = ratio-adjusted net advances (RANA) =
# 1000 * (adv - dec) / (adv + dec). EMAs start from 0 the session before the first one and are computed in closed form,
# set-based: EMA_t = a * sum_{i<=t} (1-a)^(t-i) * x_i = a * (1-a)^t * cumsum((1-a)^-i * x_i), a = 2 / (N + 1).
# Oscillator = EMA19 - EMA39; summation index = its running sum (which equals 19*EMA39 - 9*EMA19, so it does not
# depend on where the history starts once the EMAs have warmed up).
SERIES_SQL = f"""
WITH b AS (
  SELECT c.*, adv - dec AS net, 1000.0 * (adv - dec) / (adv + dec) AS rana,
         row_number() OVER (ORDER BY trade_date) - 1 AS i
  FROM c WHERE adv + dec > 0),
e AS (
  SELECT *,
    2 / {EMA_FAST + 1} * pow(1 - 2 / {EMA_FAST + 1}, i) * sum(rana * pow(1 - 2 / {EMA_FAST + 1}, -i)) OVER o AS ema_f,
    2 / {EMA_SLOW + 1} * pow(1 - 2 / {EMA_SLOW + 1}, i) * sum(rana * pow(1 - 2 / {EMA_SLOW + 1}, -i)) OVER o AS ema_s,
    sum(net) OVER o AS ad_line
  FROM b WINDOW o AS (ORDER BY trade_date ROWS UNBOUNDED PRECEDING)),
f AS (
  SELECT e.*, ema_f - ema_s AS osc, sum(ema_f - ema_s) OVER (ORDER BY e.trade_date ROWS UNBOUNDED PRECEDING) AS summation,
         x.close AS spx
  FROM e LEFT JOIN (SELECT trade_date AS xd, close FROM lake.silver.index_prices WHERE symbol = 'SPX') x ON x.xd = e.trade_date)
SELECT trade_date AS date, n,
  round(CASE WHEN n50 >= 500 THEN above50 / n50 END, 4) AS pct50,
  round(CASE WHEN n200 >= 500 THEN above200 / n200 END, 4) AS pct200,
  adv, dec, net, ad_line,
  CASE WHEN n252 >= 500 THEN nh END AS nh, CASE WHEN n252 >= 500 THEN nl END AS nl,
  round(CASE WHEN n252 >= 500 THEN (nh - nl) / n252 END, 4) AS nhnl_pct,
  -- the EMAs need ~100 sessions to forget their zero start: blank the oscillator and summation before that
  CASE WHEN i >= 100 THEN round(osc, 2) END AS osc, CASE WHEN i >= 100 THEN round(summation, 1) END AS summation,
  round(rana, 1) AS rana, round(spx, 2) AS spx
FROM f ORDER BY trade_date"""

# Newest values, their percentile in history and the numbers the divergence takeaway uses (all over `s`, the series).
# net_1m / net_3m: average daily (adv - dec) / (adv + dec) over 21 / 63 sessions.
SUMMARY_SQL = """
WITH s2 AS (
  SELECT *, row_number() OVER (ORDER BY date DESC) AS k,
    spx / max(spx) OVER (ORDER BY date ROWS 251 PRECEDING) - 1 AS spx_dd52,
    spx / lag(spx, 63) OVER (ORDER BY date) - 1 AS spx_3m,
    CASE WHEN count(*) OVER (ORDER BY date ROWS 20 PRECEDING) = 21 THEN avg(rana) OVER (ORDER BY date ROWS 20 PRECEDING) / 1000 END AS net_1m,
    CASE WHEN count(*) OVER (ORDER BY date ROWS 62 PRECEDING) = 63 THEN avg(rana) OVER (ORDER BY date ROWS 62 PRECEDING) / 1000 END AS net_3m,
    pct200 - lag(pct200, 21) OVER (ORDER BY date) AS d_pct200_1m,
    spx / avg(spx) OVER (ORDER BY date ROWS 199 PRECEDING) - 1 AS spx_vs200
  FROM s),
hi AS (SELECT arg_max(date, spx) AS spx_hi, arg_max(date, ad_line) AS ad_hi FROM s2 WHERE k <= 252),
l AS (UNPIVOT (SELECT date, k, pct50, pct200, nhnl_pct, osc, summation, net_1m FROM s2)
      ON pct50, pct200, nhnl_pct, osc, summation, net_1m INTO NAME metric VALUE v),
x AS (SELECT *, arg_min(v, k) OVER (PARTITION BY metric) AS last FROM l)
SELECT metric, round(any_value(last), 4) AS last, round(avg((v <= last)::INT), 4) AS pct_hist, count(*) AS n,
       min(date) AS since, round(min(v), 4) AS min, round(median(v), 4) AS med, round(max(v), 4) AS max,
       (SELECT to_json(t) FROM (SELECT strftime(date, '%Y-%m-%d') AS date, n, adv, dec, nh, nl,
                round(spx_dd52, 5) AS spx_dd52, round(spx_3m, 5) AS spx_3m, round(net_3m, 4) AS net_3m,
                round(d_pct200_1m, 4) AS d_pct200_1m, round(spx_vs200, 5) AS spx_vs200,
                strftime(hi.spx_hi, '%Y-%m-%d') AS spx_hi, strftime(hi.ad_hi, '%Y-%m-%d') AS ad_hi,
                (SELECT count(*) FROM s2 WHERE s2.date > hi.spx_hi) AS spx_hi_ago,
                (SELECT count(*) FROM s2 WHERE s2.date > hi.ad_hi) AS ad_hi_ago
              FROM s2, hi WHERE k = 1) t) AS today
FROM x GROUP BY metric"""

# Universe size per week (last session) since 2016, to show coverage changes are not breadth changes.
UNIVERSE_WEEKLY_SQL = """
SELECT max(date) AS date, arg_max(n, date) AS n FROM s GROUP BY date_trunc('week', date) ORDER BY 1"""


def _pct(x, d=1, signed=True):
    if x is None:
        return '—'
    return f"{'+' if signed and x > 0 else ''}{x * 100:.{d}f}%"


def _takeaway(t: dict, tiles: dict) -> tuple[str, str]:
    """The breadth-vs-index sentence and its tone (pos/neg/warn/neutral), from SQL-derived numbers."""
    p200 = tiles.get('pct200', {}).get('last')
    vs200, dd, spx3m, net3m = t.get('spx_vs200'), t.get('spx_dd52'), t.get('spx_3m'), t.get('net_3m')
    spx_ago, ad_ago = t.get('spx_hi_ago'), t.get('ad_hi_ago')
    if p200 is None or vs200 is None:
        return 'Not enough history for a breadth reading.', 'neutral'
    lead = (f"{p200 * 100:.0f}% of stocks are above their 200-day while the S&P 500 is "
            f"{abs(vs200) * 100:.1f}% {'above' if vs200 >= 0 else 'below'} its own")
    if dd is not None and dd > -0.02 and spx_ago is not None and ad_ago is not None and ad_ago - spx_ago >= 21:
        return lead + (f'. The S&P set its 52-week high {spx_ago} sessions ago but the A/D line peaked {ad_ago} '
                       'sessions ago: fewer stocks are carrying the index (negative divergence).'), 'warn'
    if vs200 > 0 and p200 < 0.5:
        return lead + ': the index is in an uptrend but most stocks are not, a narrow market.', 'warn'
    if spx3m is not None and net3m is not None and spx3m > 0.02 and net3m < 0:
        return lead + f'. Over 3 months the S&P rose {_pct(spx3m)} while decliners outnumbered advancers: breadth is not confirming.', 'warn'
    if spx3m is not None and net3m is not None and spx3m < -0.02 and net3m > 0:
        return lead + f'. Over 3 months the S&P fell {_pct(spx3m)} while advancers outnumbered decliners: a positive divergence.', 'pos'
    if vs200 > 0 and p200 >= 0.6:
        return lead + ': broad participation confirms the uptrend.', 'pos'
    if vs200 < 0 and p200 < 0.4:
        return lead + ': the weakness is broad, not just in the index heavyweights.', 'neg'
    return lead + ': breadth and the index roughly agree.', 'neutral'


def build(q=data.q) -> dict:
    t0 = time.time()
    tc = time.time()
    daily = daily_rows(q)
    source_s = round(time.time() - tc, 2)
    s = q(SERIES_SQL, c=daily)
    res, timings = market.parallel({
        'summary': lambda: q(SUMMARY_SQL, s=s),
        'universe': lambda: q(UNIVERSE_WEEKLY_SQL, s=s),
    }, q)
    timings['source'] = source_s
    summ = market.records(res['summary'])
    today = summ[0]['today'] if summ else {}
    if isinstance(today, str):
        today = json.loads(today)
    tiles = {r['metric']: {k: r[k] for k in ('last', 'pct_hist', 'n', 'since', 'min', 'med', 'max')} for r in summ}
    for v in tiles.values():
        v['since'] = str(v['since'])[:10]
    take, tone = _takeaway(today, tiles)
    return {
        **market.meta(t0, timings, str(s['date'].iloc[-1])[:10] if len(s) else None),
        'series': market.cols(s, ['date', 'pct50', 'pct200', 'ad_line', 'nh', 'nl', 'nhnl_pct', 'osc', 'summation', 'spx']),
        'universe': market.cols(res['universe']),
        'tiles': tiles,
        'today': today,
        'takeaway': take,
        'tone': tone,
        'params': {'min_price': MIN_PRICE, 'min_dv20': MIN_DV20, 'ema_fast': EMA_FAST, 'ema_slow': EMA_SLOW,
                   'first_date': str(s['date'].iloc[0])[:10] if len(s) else None,
                   'source': 'lake.market_breadth_daily', 'source_rows': len(daily)},
    }
