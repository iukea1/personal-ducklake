"""Market tab `equities` (GET /api/market/equities): index chart, index scorecard, sector/style/cross-asset ETF table,
relative-strength ratios, a sector rotation map (RRG style) and S&P 500 seasonality.

Every number is computed in DuckDB; Python only reshapes and writes the one-line takeaways from SQL-derived values.
Shared SQL lives in optlab/market.py; heavy history goes through optlab/market_cache.incremental().

Sources: lake.prices_adjusted.close_tr (ETF total return, dividends reinvested; 2016+), lake.silver.index_prices
(SPX price return, 2000+), lake.sessions (exchange calendar, used to find market holidays).

PANELS (badges, optlab/market_panels.py): all descriptive (no study). Index chart = index_prices + regime (its
backwardation shading reads market_regime_daily); scorecard = index_prices; ETF table, relative strength and the
rotation map = prices; seasonality = index_prices.
"""
from __future__ import annotations

import time

from optlab import data, market

PANELS = {
    'equities_index_chart': {'sources': ['index_prices', 'regime'], 'study': None},
    'equities_scorecard': {'sources': ['index_prices'], 'study': None},
    'equities_etfs': {'sources': ['prices'], 'study': None},
    'equities_rs': {'sources': ['prices'], 'study': None},
    'equities_rrg': {'sources': ['prices'], 'study': None},
    'equities_seasonality': {'sources': ['index_prices'], 'study': None},
}

HISTORY_COLS = ['date', 'spx', 'ndx', 'rut', 'spx_sma50', 'spx_sma200', 'spx_dd52']

# Relative-strength pairs: (id, numerator, denominator, label, what a rising ratio means)
RS_PAIRS = [
    ('rsp_spy', 'RSP', 'SPY', 'Equal weight vs cap weight', 'the average stock beats the mega-caps (broadening)'),
    ('iwm_spy', 'IWM', 'SPY', 'Small vs large caps', 'small caps lead (risk-on)'),
    ('qqq_spy', 'QQQ', 'SPY', 'Nasdaq-100 vs S&P 500', 'growth/tech leadership'),
    ('iwf_iwd', 'IWF', 'IWD', 'Growth vs value', 'growth beats value'),
    ('xly_xlp', 'XLY', 'XLP', 'Discretionary vs staples', 'consumers spending on wants over needs (risk-on)'),
    ('hyg_ief', 'HYG', 'IEF', 'Junk bonds vs Treasuries', 'credit appetite (risk-on)'),
    ('smh_spy', 'SMH', 'SPY', 'Semiconductors vs S&P 500', 'cyclical tech leadership (risk-on)'),
    ('cper_gld', 'CPER', 'GLD', 'Copper vs gold', 'growth metal over haven metal (risk-on)'),
]
SECTORS = list(market.ETFS['sector'])
RRG_TAIL = 8            # weeks of tail behind the current point
RRG_TREND = 10          # weeks: RS vs its own 10-week mean
RRG_NORM = 52           # weeks: z-score window for RS-Ratio and RS-Momentum
RRG_MOM_LAG = 4         # weeks: RS-Momentum = 4-week change of RS-Ratio (z-scored)
SEASON_START = '2000-01-01'


def _syms(s) -> str:
    return ','.join(f"'{x}'" for x in s)


def _rs_sql() -> str:
    pairs = ' UNION ALL '.join(f"SELECT '{i}' AS id, '{a}' AS a, '{b}' AS b" for i, a, b, *_ in RS_PAIRS)
    syms = sorted({x for _, a, b, *_ in RS_PAIRS for x in (a, b)})
    return f"""
WITH pr AS ({pairs}),
px AS (SELECT symbol, trade_date, close_tr FROM lake.prices_adjusted
       WHERE symbol IN ({_syms(syms)}) AND traded AND close_tr > 0),
r AS (SELECT pr.id, a.trade_date, a.close_tr / b.close_tr AS ratio
      FROM pr JOIN px a ON a.symbol = pr.a JOIN px b ON b.symbol = pr.b AND b.trade_date = a.trade_date)
SELECT id, trade_date AS date, ratio,
       ratio / lag(ratio, 21) OVER w - 1 AS chg_1m, ratio / lag(ratio, 63) OVER w - 1 AS chg_3m,
       CASE WHEN count(*) OVER (w ROWS 49 PRECEDING) = 50 THEN ratio / avg(ratio) OVER (w ROWS 49 PRECEDING) - 1 END AS vs_sma50
FROM r WINDOW w AS (PARTITION BY id ORDER BY trade_date)
ORDER BY id, trade_date"""


# Weekly RRG (JdK-style approximation; the exact JdK formula is proprietary). Per sector, on the last session of each
# week: RS = 100 * sector / SPY (total return); T = RS / mean(RS, 10 weeks); RS-Ratio = 100 + z-score of T over 52
# weeks; RS-Momentum = 100 + z-score over 52 weeks of the 4-week change in RS-Ratio. Returns the last 9 weeks.
RRG_SQL = f"""
WITH w AS (
  SELECT symbol, trade_date, close_tr FROM lake.prices_adjusted
  WHERE symbol IN ({_syms(SECTORS + ['SPY'])}) AND traded AND close_tr > 0 AND trade_date >= current_date - INTERVAL 1200 DAY
  QUALIFY row_number() OVER (PARTITION BY symbol, date_trunc('week', trade_date) ORDER BY trade_date DESC) = 1),
r AS (SELECT s.symbol, s.trade_date, 100 * s.close_tr / b.close_tr AS rs
      FROM w s JOIN w b ON b.symbol = 'SPY' AND b.trade_date = s.trade_date WHERE s.symbol <> 'SPY'),
t AS (SELECT *, rs / avg(rs) OVER (PARTITION BY symbol ORDER BY trade_date ROWS {RRG_TREND - 1} PRECEDING) AS tr FROM r),
x AS (SELECT *, 100 + (tr - avg(tr) OVER k) / stddev_samp(tr) OVER k AS rs_ratio
      FROM t WINDOW k AS (PARTITION BY symbol ORDER BY trade_date ROWS {RRG_NORM - 1} PRECEDING)),
m AS (SELECT *, rs_ratio - lag(rs_ratio, {RRG_MOM_LAG}) OVER (PARTITION BY symbol ORDER BY trade_date) AS mo FROM x),
y AS (SELECT *, 100 + (mo - avg(mo) OVER k) / stddev_samp(mo) OVER k AS rs_mom
      FROM m WINDOW k AS (PARTITION BY symbol ORDER BY trade_date ROWS {RRG_NORM - 1} PRECEDING))
SELECT symbol, list(trade_date::VARCHAR ORDER BY trade_date) AS dates,
       list(round(rs_ratio, 3) ORDER BY trade_date) AS ratio, list(round(rs_mom, 3) ORDER BY trade_date) AS mom,
       CASE WHEN arg_max(rs_ratio, trade_date) >= 100 AND arg_max(rs_mom, trade_date) >= 100 THEN 'Leading'
            WHEN arg_max(rs_ratio, trade_date) >= 100 THEN 'Weakening'
            WHEN arg_max(rs_mom, trade_date) >= 100 THEN 'Improving' ELSE 'Lagging' END AS quadrant,
       round(arg_max(rs, trade_date) / arg_min(rs, trade_date) - 1, 5) AS rs_chg_tail
FROM (SELECT * FROM y QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY trade_date DESC) <= {RRG_TAIL + 1})
GROUP BY symbol"""

# SPX month-end closes -> calendar-month returns since 2000 (complete months only), plus the current month's
# month-to-date and, for each past year, the return over the same number of sessions into that month.
SEASON_SQL = f"""
WITH p AS (SELECT trade_date, close FROM lake.silver.index_prices
           WHERE symbol = 'SPX' AND close > 0 AND trade_date >= DATE '{SEASON_START}' - INTERVAL 10 DAY),
last AS (SELECT max(trade_date) AS d FROM p),
s AS (SELECT trade_date, close, date_trunc('month', trade_date) AS mo,
             row_number() OVER (PARTITION BY date_trunc('month', trade_date) ORDER BY trade_date) AS k FROM p),
me AS (SELECT mo, arg_max(close, trade_date) AS c, count(*) AS sessions FROM s GROUP BY mo),
mr AS (SELECT mo, c / lag(c) OVER (ORDER BY mo) - 1 AS r, lag(c) OVER (ORDER BY mo) AS prev_c, sessions FROM me),
cur AS (SELECT mo, k FROM s, last WHERE trade_date = last.d),
done AS (SELECT * FROM mr, cur WHERE mr.mo >= DATE '{SEASON_START}' AND mr.mo < cur.mo AND r IS NOT NULL),
mtd_hist AS (SELECT s.mo, s.close / mr.prev_c - 1 AS r_k FROM s JOIN mr USING (mo), cur
             WHERE s.k = cur.k AND month(s.mo) = month(cur.mo) AND s.mo < cur.mo AND s.mo >= DATE '{SEASON_START}')
SELECT month(mo) AS m, count(*) AS n, round(avg(r), 5) AS mean, round(median(r), 5) AS median,
       round(avg((r > 0)::INT), 4) AS up, round(max(r), 5) AS best, year(arg_max(mo, r)) AS best_y,
       round(min(r), 5) AS worst, year(arg_min(mo, r)) AS worst_y,
       (SELECT month(mo) FROM cur) AS cur_m, (SELECT k FROM cur) AS cur_k,
       (SELECT round(s.close / mr.prev_c - 1, 5) FROM s JOIN mr USING (mo), last WHERE s.trade_date = last.d) AS cur_mtd,
       (SELECT round(median(r_k), 5) FROM mtd_hist) AS hist_mtd_median,
       (SELECT round(avg(r_k), 5) FROM mtd_hist) AS hist_mtd_mean,
       (SELECT round(avg((r_k > 0)::INT), 4) FROM mtd_hist) AS hist_mtd_up,
       (SELECT count(*) FROM mtd_hist) AS hist_mtd_n,
       (SELECT min(year(mo)) FROM done) AS y0, (SELECT max(mo) FROM done) AS last_full_month
FROM done GROUP BY month(mo) ORDER BY m"""

# Market holidays = weekdays with no session between the first and last SPX session since 2000 (plus upcoming ones from
# the calendar). Each closure is named from its date; SPX price return on the session before and after it.
HOLIDAY_NAME = """CASE
  WHEN month(d) = 1 AND day(d) <= 3 OR month(d) = 12 AND day(d) = 31 THEN 'New Year'
  WHEN month(d) = 1 AND dayofweek(d) = 1 AND day(d) BETWEEN 15 AND 21 THEN 'MLK Day'
  WHEN month(d) = 2 AND dayofweek(d) = 1 AND day(d) BETWEEN 15 AND 21 THEN 'Presidents Day'
  WHEN month(d) IN (3, 4) AND dayofweek(d) = 5 THEN 'Good Friday'
  WHEN month(d) = 5 AND dayofweek(d) = 1 AND day(d) >= 25 THEN 'Memorial Day'
  WHEN month(d) = 6 AND day(d) BETWEEN 18 AND 20 THEN 'Juneteenth'
  WHEN month(d) = 7 AND day(d) BETWEEN 3 AND 5 THEN 'Independence Day'
  WHEN month(d) = 9 AND dayofweek(d) = 1 AND day(d) <= 7 THEN 'Labor Day'
  WHEN month(d) = 11 AND dayofweek(d) = 4 AND day(d) BETWEEN 22 AND 28 THEN 'Thanksgiving'
  WHEN month(d) = 12 AND day(d) BETWEEN 24 AND 26 THEN 'Christmas'
  ELSE 'Other closure' END"""

HOLIDAY_SQL = f"""
WITH p AS (SELECT trade_date, close / lag(close) OVER (ORDER BY trade_date) - 1 AS r
           FROM lake.silver.index_prices WHERE symbol = 'SPX' AND close > 0 AND trade_date >= DATE '{SEASON_START}' - INTERVAL 10 DAY),
rng AS (SELECT min(trade_date) AS lo, max(trade_date) AS hi FROM p WHERE trade_date >= DATE '{SEASON_START}'),
ss AS (SELECT trade_date FROM lake.sessions),
wd AS (SELECT d::DATE AS d FROM rng, generate_series(rng.lo, rng.hi + INTERVAL 400 DAY, INTERVAL 1 DAY) g(d)
       WHERE dayofweek(d) BETWEEN 1 AND 5),
gap AS (SELECT d, (SELECT max(trade_date) FROM ss WHERE ss.trade_date < d) AS before,
               (SELECT min(trade_date) FROM ss WHERE ss.trade_date > d) AS after
        FROM wd ANTI JOIN ss ON ss.trade_date = wd.d),
-- a multi-day closure (e.g. 2001-09-11..14) is one event: its first missing weekday names it
cl AS (SELECT min(d) AS d, before, after, arg_min({HOLIDAY_NAME}, d) AS holiday
       FROM gap GROUP BY before, after),
past AS (SELECT cl.holiday, cl.d, b.r AS r_before, a.r AS r_after
         FROM cl JOIN p b ON b.trade_date = cl.before JOIN p a ON a.trade_date = cl.after),
base AS (SELECT avg(r) AS mean, avg((r > 0)::INT) AS up, count(*) AS n FROM p WHERE trade_date >= DATE '{SEASON_START}' AND r IS NOT NULL),
nxt AS (SELECT holiday, d FROM cl, rng WHERE d > rng.hi ORDER BY d LIMIT 1)
SELECT holiday, count(*) AS n, min(d) AS first, max(d) AS last,
       round(avg(r_before), 5) AS before_mean, round(median(r_before), 5) AS before_median, round(avg((r_before > 0)::INT), 4) AS before_up,
       round(avg(r_after), 5) AS after_mean, round(median(r_after), 5) AS after_median, round(avg((r_after > 0)::INT), 4) AS after_up,
       (SELECT round(mean, 5) FROM base) AS all_mean, (SELECT round(up, 4) FROM base) AS all_up, (SELECT n FROM base) AS all_n,
       (SELECT holiday FROM nxt) AS next_holiday, (SELECT d FROM nxt) AS next_date
FROM past GROUP BY holiday ORDER BY min(month(d) * 100 + day(d))"""

DOW_SQL = f"""
WITH p AS (SELECT trade_date, close / lag(close) OVER (ORDER BY trade_date) - 1 AS r
           FROM lake.silver.index_prices WHERE symbol = 'SPX' AND close > 0 AND trade_date >= DATE '{SEASON_START}' - INTERVAL 10 DAY)
SELECT dayofweek(trade_date) AS dow, count(*) AS n, round(avg(r), 5) AS mean, round(median(r), 5) AS median,
       round(avg((r > 0)::INT), 4) AS up, round(stddev_samp(r), 5) AS sd
FROM p WHERE trade_date >= DATE '{SEASON_START}' AND r IS NOT NULL GROUP BY 1 ORDER BY 1"""


def _pct(x: float | None, d: int = 1, signed: bool = True) -> str:
    if x is None:
        return '—'
    return f"{'+' if signed and x > 0 else ''}{x * 100:.{d}f}%"


def _rs_payload(df, q) -> dict:
    """Per pair: the newest row's 1M/3M change and distance to its 50-day, plus one wide series for the chart
    (daily for the last 2 years, the last session of each week before that)."""
    if df.empty:
        return {'pairs': [], 'series': {}, 'takeaway': None}
    ids = [p[0] for p in RS_PAIRS]
    wide = q(f"""
        WITH c2 AS (SELECT * FROM c WHERE date >= (SELECT max(date) FROM c) - INTERVAL 730 DAY
                    OR date IN (SELECT max(date) FROM c GROUP BY date_trunc('week', date)))
        PIVOT c2 ON id IN ({_syms(ids)}) USING first(round(ratio, 6)) GROUP BY date ORDER BY date""", c=df[['id', 'date', 'ratio']])
    last = q("SELECT * FROM c QUALIFY row_number() OVER (PARTITION BY id ORDER BY date DESC) = 1", c=df)
    meta = {i: (a, b, lab, mean) for i, a, b, lab, mean in RS_PAIRS}
    pairs = []
    for r in market.records(last):
        a, b, lab, mean = meta[r['id']]
        f = lambda v: None if v is None or v != v else round(float(v), 5)  # noqa: E731 - NaN -> None
        pairs.append({'id': r['id'], 'num': a, 'den': b, 'label': lab, 'rising': mean, 'date': str(r['date'])[:10],
                      'ratio': f(r['ratio']), 'chg_1m': f(r['chg_1m']), 'chg_3m': f(r['chg_3m']), 'vs_sma50': f(r['vs_sma50'])})
    pairs.sort(key=lambda p: ids.index(p['id']))
    series = market.cols(wide)
    up = [p for p in pairs if (p['vs_sma50'] or 0) > 0]
    risk_on = [p for p in pairs if p['id'] in ('iwm_spy', 'xly_xlp', 'hyg_ief', 'smh_spy', 'cper_gld')]
    on = sum(1 for p in risk_on if (p['vs_sma50'] or 0) > 0)
    tone = 'risk-on' if on >= 4 else 'risk-off' if on <= 1 else 'mixed'
    take = (f"{on} of {len(risk_on)} risk-appetite ratios are above their 50-day averages: a {tone} tape. "
            f"{len(up)} of {len(pairs)} ratios are trending up overall.")
    return {'pairs': pairs, 'series': series, 'takeaway': take}


def _rrg_payload(df) -> dict:
    rows = market.records(df)
    for r in rows:
        r['dates'], r['ratio'], r['mom'] = list(r['dates']), [float(x) for x in r['ratio']], [float(x) for x in r['mom']]
        r['name'] = market.ETFS['sector'].get(r['symbol'], r['symbol'])
    rows.sort(key=lambda r: SECTORS.index(r['symbol']))
    by = {q: [r['symbol'] for r in rows if r['quadrant'] == q] for q in ('Leading', 'Weakening', 'Lagging', 'Improving')}
    bits = [f"{q}: {', '.join(v)}" for q, v in by.items() if v]
    take = ('; '.join(bits) + '.') if bits else None
    asof = rows[0]['dates'][-1] if rows else None
    return {'sectors': rows, 'quadrants': by, 'takeaway': take, 'as_of': asof,
            'params': {'tail': RRG_TAIL, 'trend': RRG_TREND, 'norm': RRG_NORM, 'mom_lag': RRG_MOM_LAG}}


def _season_payload(mon, hol, dow) -> dict:
    months = market.records(mon)
    names = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    cur = None
    if months:
        h = months[0]
        cm = int(h['cur_m'])
        row = next((r for r in months if r['m'] == cm), None)
        cur = {k: h[k] for k in ('cur_m', 'cur_k', 'cur_mtd', 'hist_mtd_median', 'hist_mtd_mean', 'hist_mtd_up', 'hist_mtd_n', 'y0')}
        cur['last_full_month'] = str(h['last_full_month'])[:7]
        if row:
            cur.update(month_mean=row['mean'], month_median=row['median'], month_up=row['up'], month_n=row['n'])
        for r in months:
            for k in ('cur_m', 'cur_k', 'cur_mtd', 'hist_mtd_median', 'hist_mtd_mean', 'hist_mtd_up', 'hist_mtd_n', 'y0', 'last_full_month'):
                r.pop(k, None)
    hols = market.records(hol)
    nxt = None
    if hols:
        nxt = {'holiday': hols[0]['next_holiday'], 'date': None if hols[0]['next_date'] is None else str(hols[0]['next_date'])[:10],
               'all_mean': hols[0]['all_mean'], 'all_up': hols[0]['all_up'], 'all_n': hols[0]['all_n']}
        for r in hols:
            r['first'], r['last'] = str(r['first'])[:10], str(r['last'])[:10]
            for k in ('next_holiday', 'next_date', 'all_mean', 'all_up', 'all_n'):
                r.pop(k, None)
    take = None
    if cur and cur.get('cur_mtd') is not None and cur.get('hist_mtd_median') is not None:
        mn = names[int(cur['cur_m']) - 1]
        diff = cur['cur_mtd'] - cur['hist_mtd_median']
        cmp = 'ahead of' if diff > 0.0025 else 'behind' if diff < -0.0025 else 'in line with'
        take = (f"{mn} so far: S&P 500 {_pct(cur['cur_mtd'])} after {cur['cur_k']} sessions, {cmp} the "
                f"{_pct(cur['hist_mtd_median'])} median at this point of {mn} since {cur['y0']} "
                f"(full-month median {_pct(cur.get('month_median'))}, up {round((cur.get('month_up') or 0) * 100)}% of years).")
    return {'months': months, 'current': cur, 'holidays': hols, 'next_holiday': nxt, 'dow': market.records(dow),
            'takeaway': take}


def build(q=data.q) -> dict:
    t0 = time.time()
    jobs = {k: (lambda k=k: market.shared(k, q)) for k in ('history', 'episodes', 'index', 'etf')}
    jobs.update(rs=_rs_sql(), rrg=RRG_SQL, season=SEASON_SQL, holidays=HOLIDAY_SQL, dow=DOW_SQL)
    res, timings = market.parallel(jobs, q)
    h = res['history']
    idx = {r['symbol']: r for r in market.records(res['index'])}
    names = {s: n for g in market.ETFS.values() for s, n in g.items()}
    order = {s: i for i, s in enumerate(s for g in market.ETFS.values() for s in g)}
    etf = res['etf'].assign(name=lambda d: d.symbol.map(names), _o=lambda d: d.symbol.map(order))
    etf = etf.sort_values('_o').drop(columns='_o')
    return {
        **market.meta(t0, timings, h['date'].iloc[-1] if len(h) else None),
        'history': market.cols(h, HISTORY_COLS),
        'backwardation': market.records(res['episodes']),
        'indexes': [dict(idx[s], name=n) for s, n in market.INDEXES.items() if s in idx],
        'etfs': market.records(etf),
        'rs': _rs_payload(res['rs'], q),
        'rrg': _rrg_payload(res['rrg']),
        'season': _season_payload(res['season'], res['holidays'], res['dow']),
    }
