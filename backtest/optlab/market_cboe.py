"""Cboe put/call ratios shared by several Market tabs (not a tab itself: market_tabs.TABS never lists it).

Source: lake.cboe_put_call_daily, Cboe's published options statistics for its own venue (not every exchange), one row per
(trade_date, product); docs/DEBUGGING.md (repo root) §27-§30. Products used here:
  TOTAL   every U.S. listed option                       2003-10-17 on (put/call CSV archives, daily JSON 2019-10-07 on)
  EQUITY  single-stock options                           2003-10-17 on (before 2012-06-11 also ETP options)
  INDEX   cash-settled index options                     2003-10-17 on (before 2012-06-11 also ETP options)
  ETP     ETF/ETN options                                2006-11-01 on
  VIX     VIX options                                    2006-02-24 on
  SPX     SPX + SPXW (+ SPXO since 2026)                  2010-07-06 on (spxpc.csv to 2019-10, then the daily JSON)
Open interest (call_oi / put_oi) is in the daily JSON only: 2019-10-07 on.

Per product (pc(), memoized for the 15-minute market memo; the rows behind it are cached with market_cache.keyed on
the view's max date and row count, so a new morning load shows without a restart):
  ratio      volume_pc_ratio = put volume / call volume (Cboe's published ratio when counts are missing)
  ratio_10d  the mean of the last 10 daily ratios (NULL until 10 sessions exist)
  oi_ratio   oi_pc_ratio = put OI / call OI (2019-10-07 on)
  pct        share of the product's sessions since its start at or below today's ratio (TOTAL/EQUITY/INDEX: since
             2003); pct_10d the same on the 10-day average; pct_5y over the last 5 years (1,260 sessions), a check on
             the pre-2012 ETP mixing and on level drift (the 2020-21 retail call boom pushed EQUITY down for years);
             oi_pct over the daily JSON's sessions only.
  coverage   per product: span, sessions, sessions missing vs lake.sessions (market_volatility.coverage_note).
Licence: Cboe's statistics are for personal research use; tabs show them as charts and numbers, never a download.
"""
from __future__ import annotations

import logging

import pandas as pd

from optlab import data, market, market_cache
from optlab.market_volatility import GAP_ROWS_SQL, coverage_note

VERSION = '1'          # bump when ROWS_SQL changes (the keyed cache rebuilds)
# The lake's measurement (docs/ETL.md section 6, 2026-12-08): only INDEX includes ETP options, and only before
# 2006-11-01 (the *archive CSVs); EQUITY never does. This date, NOTES and the frontend seam (kit.tsx CBOE_ETP_SPLIT)
# still follow Cboe's 2012-06-11 note: a UI follow-up.
ETP_SPLIT = '2012-06-11'
OI_START = '2019-10-07'
PRODUCTS = {
    'TOTAL': 'All U.S. options (Cboe TOTAL)',
    'EQUITY': 'Equity options (Cboe EQUITY)',
    'INDEX': 'Index options (Cboe INDEX)',
    'ETP': 'ETF/ETN options (Cboe ETP)',
    'VIX': 'VIX options (Cboe VIX)',
    'SPX': 'SPX + SPXW options (Cboe SPX)',
}
NOTES = {
    'EQUITY': f'before {ETP_SPLIT} Cboe counted ETP options in equity volume',
    'INDEX': f'before {ETP_SPLIT} Cboe counted ETP options in index volume',
    'SPX': 'spxpc.csv 2010-07..2019-10, then the daily statistics (SPX + SPXW; + SPXO since 2026)',
}
_IN = ', '.join(f"'{p}'" for p in PRODUCTS)
ROWS_SQL = f"""
SELECT trade_date, product, volume_pc_ratio AS ratio, oi_pc_ratio AS oi_ratio, total_volume AS vol, total_oi AS oi
FROM lake.cboe_put_call_daily WHERE product IN ({_IN}) AND volume_pc_ratio > 0 ORDER BY product, trade_date"""

HIST_SQL = """
SELECT trade_date AS date, ratio, CASE WHEN count(*) OVER w = 10 THEN avg(ratio) OVER w END AS ratio_10d, oi_ratio
FROM r WINDOW w AS (ORDER BY trade_date ROWS 9 PRECEDING) ORDER BY 1"""

# the payload's history: 3 decimals (stats are computed on the unrounded frame)
ROUND_SQL = "SELECT date, round(ratio, 3) AS ratio, round(ratio_10d, 3) AS ratio_10d, round(oi_ratio, 3) AS oi_ratio FROM h"

STATS_SQL = """
WITH l AS (SELECT * FROM h QUALIFY date = max(date) OVER ()),
p AS (SELECT * FROM h QUALIFY row_number() OVER (ORDER BY date DESC) = 2),
y AS (SELECT * FROM h QUALIFY row_number() OVER (ORDER BY date DESC) <= 1260)
SELECT l.date, l.ratio AS last, p.ratio AS prev, l.ratio_10d AS last_10d, l.oi_ratio AS oi_last,
       (SELECT avg((ratio <= l.ratio)::INT) FROM h) AS pct,
       (SELECT avg((ratio_10d <= l.ratio_10d)::INT) FROM h WHERE ratio_10d IS NOT NULL) AS pct_10d,
       (SELECT avg((ratio <= l.ratio)::INT) FROM y) AS pct_5y,
       (SELECT avg((ratio_10d <= l.ratio_10d)::INT) FROM y WHERE ratio_10d IS NOT NULL) AS pct_10d_5y,
       (SELECT avg((oi_ratio <= l.oi_ratio)::INT) FROM h WHERE oi_ratio IS NOT NULL) AS oi_pct,
       (SELECT count(oi_ratio) FROM h) AS oi_n, (SELECT min(date) FILTER (WHERE oi_ratio IS NOT NULL) FROM h) AS oi_since,
       (SELECT median(ratio) FROM h) AS med, (SELECT quantile_cont(ratio, 0.1) FROM h) AS p10,
       (SELECT quantile_cont(ratio, 0.9) FROM h) AS p90, (SELECT median(ratio) FROM y) AS med_5y,
       (SELECT count(*) FROM h) AS n, (SELECT min(date) FROM h) AS since
FROM l LEFT JOIN p ON true"""


def rows(q=data.q) -> pd.DataFrame:
    """The six products' daily rows, cached on the view's max date and row count. Empty without the view."""
    try:
        k = q(f"SELECT max(trade_date)::VARCHAR AS d, count(*) AS n FROM lake.cboe_put_call_daily WHERE product IN ({_IN})")
    except Exception as e:  # noqa: BLE001 - the view is not deployed: panels show without the Cboe series
        logging.getLogger('uvicorn.error').info('cboe_put_call_daily unavailable: %s', str(e).splitlines()[0])
        return pd.DataFrame(columns=['trade_date', 'product', 'ratio', 'oi_ratio', 'vol', 'oi'])
    return market_cache.keyed('cboe_pc_products', f'{k.d.iloc[0]}/{int(k.n.iloc[0])}', lambda: q(ROWS_SQL),
                              version=VERSION)


def _f(x, nd=4):
    return None if x is None or pd.isna(x) else round(float(x), nd)


def _d(x):
    return None if x is None or pd.isna(x) else f'{pd.Timestamp(x):%Y-%m-%d}'


def _build(q) -> dict:
    df = rows(q)
    out = {}
    for prod, label in PRODUCTS.items():
        r = df[df['product'] == prod]
        if r.empty:
            continue
        h = q(HIST_SQL, r=r)
        s = q(STATS_SQL, h=h).iloc[0]
        stats = {k: (_d(s[k]) if k in ('date', 'oi_since', 'since') else int(s[k]) if k in ('n', 'oi_n') else _f(s[k]))
                 for k in s.index}
        out[prod] = {'key': prod, 'label': label, 'note': NOTES.get(prod), 'stats': stats,
                     'history': market.cols(q(GAP_ROWS_SQL, h=q(ROUND_SQL, h=h))),
                     'coverage': coverage_note(label, h.date)}
    return out


def pc(q=data.q) -> dict:
    """{product: {key, label, note, stats, history, coverage}} for the products the view has; {} without it."""
    return market.memo(('cboe_pc',), lambda: _build(q))


def subset(q, products, history: bool = True, oi: bool = True) -> dict:
    """The payload a tab ships: `products` in order, history optional (stats-only for headline cards), OI columns
    dropped when oi is False (smaller payload)."""
    allp = pc(q)
    out = {'products': [], 'coverage': [], 'source': 'lake.cboe_put_call_daily (Cboe U.S. options statistics)',
           'etp_split': ETP_SPLIT, 'oi_start': OI_START}
    for p in products:
        x = allp.get(p)
        if not x:
            continue
        y = {k: v for k, v in x.items() if k not in ('history', 'coverage')}
        if history:
            hist = x['history']
            y['history'] = hist if oi else {k: v for k, v in hist.items() if k != 'oi_ratio'}
        out['products'].append(y)
        if x['coverage']:
            out['coverage'].append(x['coverage'])
    return out
