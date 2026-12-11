"""Market tab `today` (GET /api/market/today, the default Market tab): a one-screen brief of the newest session
(docs/DEBUGGING.md §5b "Today"). Context, not signals: only the Signals box's `validated` rows are study-backed triggers.

Regime (percentiles = share of 2010+ sessions at or below today):
  VIX          lake.market_regime_daily.vix, 2010-01-04 on.
  VIX/VIX3M    vix / vix3m (> 1 = backwardation), same rows.
  30-day skew  25-delta put IV - 25-delta call IV at 30 days. History: SPX quotes (OptionsDX) 2010-2023
               (market_volatility.spx_skew_rows, cached) then SPY trades 2024- (lake.spy_skew_daily); today's value is
               the newest SPY row. Two sources on one percentile, labelled: not one series.
  study line   research/spx_put_real_quotes trades.csv (HOLDOUT 2018-23, 16-delta ~45 DTE SPX puts on real bid/ask):
               trades entered in today's VIX bucket (market_regime_daily.vix at entry), base rule (TP 50% / 21 DTE) and
               no-TP: n, share with P&L > 0, median P&L % of premium, 5th percentile. Plus the analog recomputed from
               the quotes (optlab.analogs, SPX 2010-2023: |delta| 0.16 +-0.03, 45 +-7 DTE, same bucket).
  put/call     regime['putcall'] (added 2026-12-06): Cboe equity and SPX + SPXW 10-day put/call (optlab/market_cboe.py),
               percentiles against each product's own history (equity 2003+, SPX 2010+) and the last 5 years, not
               the 2010+ window above. Context: no study tests put/call as a trigger.
Changes since the previous session:
  unusual volume  market_options' rule on lake.option_volume_daily (>= 3x the 20-session average, >= 10k contracts).
  insider buys    new cluster buys: >= 3 distinct insiders buying (code P, >= $10k per insider-day) one issuer within
                  14 days, the cluster formed (3rd insider) in the last 5 sessions up to the insider data end
                  (market_sentiment's data_end: SEC files arrive quarterly, so this can be months behind today), from
                  lake.insider_activity_roles with each buyer's role and the filing's 10b5-1 box.
  earnings        holdings (the screener's symbols) with a release in (as_of, as_of + 14 days]: Yahoo date, else the
                  8-K cadence estimate (market_ideas.next_earnings).
  ex-dividend     holdings with an ex-date in the same window: declared, else projected (market_ideas.next_dividends).
Signals: optlab/signals.py SIGNALS (name, study link, status, rows).
As of: each source's newest date; `as_of` = the newest market session (market_regime_daily).
PANELS (badges, optlab/market_panels.py): regime tiles = spx_regime_signals (noise: no regime feature predicts the
put P&L); study line = spx_put_real_quotes; Signals box carries no verdict of its own (each line names its study);
unusual volume = no study; insider clusters = insider_clusters; holdings earnings = earnings_in_life; ex-dividend =
exdiv_assignment.
"""
from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

from optlab import analogs, data, market, market_cboe, market_ideas, market_options, market_sentiment, market_volatility, signals

ROOT = Path(__file__).resolve().parent.parent.parent          # the repo (backtest/..)
STUDY_TRADES = ROOT / 'research' / 'spx_put_real_quotes' / 'trades.csv'
WINDOW_DAYS = 14
NEW_SESSIONS = 5

PANELS = {
    'today_regime': {'sources': ['regime', 'spy_skew', 'optionsdx', 'cboe'], 'study': 'spx_regime_signals'},
    'today_study': {'sources': ['regime', 'optionsdx'], 'study': 'spx_put_real_quotes'},
    'today_signals': {'sources': ['holdings', 'insider', 'earnings_sec', 'regime', 'option_volume', 'dividends'],
                      'no_verdict': True},
    'today_unusual': {'sources': ['option_volume'], 'study': None},
    'today_insiders': {'sources': ['insider'], 'study': 'insider_clusters'},
    'today_earnings': {'sources': ['earnings_yahoo', 'earnings_sec'], 'study': 'earnings_in_life'},
    'today_exdiv': {'sources': ['dividends'], 'study': 'exdiv_assignment'},
}

REGIME_SQL = """
WITH r AS (SELECT trade_date, vix, vix3m, vix / nullif(vix3m, 0) AS term FROM lake.market_regime_daily
           WHERE trade_date >= DATE '2010-01-01' AND vix IS NOT NULL),
l AS (SELECT * FROM r QUALIFY trade_date = max(trade_date) OVER ()),
p AS (SELECT * FROM r QUALIFY row_number() OVER (ORDER BY trade_date DESC) = 2)
SELECT l.trade_date AS date, l.vix, l.vix3m, l.term, p.vix AS vix_prev, p.term AS term_prev,
       (SELECT avg((r.vix <= l.vix)::INT) FROM r) AS vix_pct,
       (SELECT avg((r.term <= l.term)::INT) FROM r WHERE r.term IS NOT NULL) AS term_pct,
       (SELECT median(vix) FROM r) AS vix_med, (SELECT median(term) FROM r) AS term_med,
       (SELECT count(*) FROM r) AS n, (SELECT min(trade_date) FROM r) AS since
FROM l, p"""


def _d(x) -> str | None:
    return None if x is None or pd.isna(x) else f'{pd.Timestamp(x):%Y-%m-%d}'


def _f(x, nd=4):
    return None if x is None or pd.isna(x) else round(float(x), nd)


def _skew(q) -> dict:
    odx = market_volatility.spx_skew_rows(q)[['trade_date', 'skew']].assign(src='SPX quotes (OptionsDX)')
    spy = market_volatility.skew_rows(q)[['trade_date', 'skew']].assign(src='SPY trades')
    h = pd.concat([odx, spy], ignore_index=True).dropna(subset=['skew'])
    if spy.dropna().empty:
        return {}
    last = spy.dropna().iloc[-1]
    prev = spy.dropna().iloc[-2] if len(spy.dropna()) > 1 else None
    r = q("""SELECT avg((skew <= $v)::INT) AS pct, median(skew) AS med, count(*) AS n,
                    avg((skew <= $v)::INT) FILTER (WHERE src = 'SPY trades') AS pct_spy,
                    avg((skew <= $v)::INT) FILTER (WHERE src <> 'SPY trades') AS pct_spx
             FROM h""".replace('$v', repr(float(last['skew']))), h=h).iloc[0]
    return {'date': _d(last.trade_date), 'value': _f(last['skew']), 'prev': _f(prev['skew']) if prev is not None else None,
            'pct': _f(r.pct), 'pct_spy_only': _f(r.pct_spy), 'pct_spx_2010_2023': _f(r.pct_spx),
            'median': _f(r.med), 'n': int(r.n), 'today_source': 'SPY trades (lake.spy_skew_daily)',
            'history': 'SPX quotes (OptionsDX) 2010-2023, then SPY trades 2024-',
            'spx_first': _d(odx.trade_date.min()), 'spx_last': _d(odx.trade_date.max()),
            'spy_first': _d(spy.trade_date.min())}


def regime(q=data.q) -> dict:
    r = q(REGIME_SQL)
    out = {}
    if len(r):
        x = r.iloc[0]
        out = {'date': _d(x.date), 'since': _d(x.since), 'n': int(x.n),
               'vix': {'value': _f(x.vix, 2), 'prev': _f(x.vix_prev, 2), 'pct': _f(x.vix_pct), 'median': _f(x.vix_med, 2),
                       'bucket': analogs.vix_bucket(x.vix)},
               'term': {'value': _f(x.term), 'prev': _f(x.term_prev), 'pct': _f(x.term_pct), 'median': _f(x.term_med),
                        'vix3m': _f(x.vix3m, 2)}}
    try:
        out['skew'] = _skew(q)
    except Exception as e:  # noqa: BLE001 - the skew history is a cache build; the rest of the brief still shows
        out['skew'] = {'error': str(e)}
    # context, not a signal: Cboe equity and SPX put/call (optlab/market_cboe.py), percentiles since each starts
    out['putcall'] = market_cboe.subset(q, ('EQUITY', 'SPX'), history=False)
    return out


def study_line(q=data.q) -> dict:
    """research/spx_put_real_quotes trades in today's VIX bucket, plus the quotes analog (see the docstring)."""
    return market.memo(('today_study_line',), lambda: _study_line(q))


def _study_line(q) -> dict:
    vix = market_ideas.latest_vix(q)[0]
    b = analogs.vix_bucket(vix)
    out = {'vix': _f(vix, 2), 'bucket': b, 'study': 'spx_put_real_quotes',
           'study_url': signals.STUDY_URL.format('spx_put_real_quotes'), 'runs': [], 'text': None}
    if STUDY_TRADES.exists() and b:
        tr = pd.read_csv(STUDY_TRADES, usecols=['run', 'entry_date', 'entry_premium', 'qty', 'pnl'])
        tr = tr[tr.run.str.startswith('HOLDOUT_16_')]
        r = q(f"""
          WITH t AS (SELECT t.run, t.pnl / (t.entry_premium * 100 * t.qty) AS p, v.vix
                     FROM tr t JOIN lake.market_regime_daily v ON v.trade_date = CAST(t.entry_date AS DATE)
                     WHERE t.entry_premium > 0)
          SELECT run, count(*) AS n, avg((p > 0)::INT) AS win, median(p) AS med, quantile_cont(p, 0.05) AS p5,
                 (SELECT count(*) FROM t t2 WHERE t2.run = t.run) AS n_all
          FROM t WHERE ({analogs._bucket_sql('vix')}) = '{b}' GROUP BY run ORDER BY run""", tr=tr)
        names = {'HOLDOUT_16_base': 'base rule (TP 50% / close 21 DTE)', 'HOLDOUT_16_notp': 'no take-profit (the pick)'}
        out['runs'] = [{'run': x.run, 'label': names.get(x.run, x.run), 'n': int(x.n), 'n_all': int(x.n_all),
                        'win': _f(x.win), 'median': _f(x.med), 'p5': _f(x.p5)} for x in r.itertuples()]
        base = next((x for x in out['runs'] if x['run'] == 'HOLDOUT_16_base'), None)
        if base:
            out['text'] = (f"VIX {b}: {base['n']} of {base['n_all']} HOLDOUT 2018-23 trades, {base['win']:.0%} profitable, "
                           f"median {base['median']:.0%} of premium, worst 5% {base['p5']:.0%}")
    out['analog'] = analogs.analog('SPX', 'P', 0.16, 45, vix, q)
    return out


def unusual_volume(q=data.q) -> dict:
    return market.memo(('today_unusual',), lambda: _unusual(q))


def _unusual(q) -> dict:
    vol = market_options.option_volume_rows(q)
    un = q(market_options.UNUSUAL_SQL, vol=vol)
    date = _d(un.date.iloc[0]) if len(un) else _d(vol.trade_date.max()) if len(vol) else None
    if len(un):
        ex = q(market_options._unusual_enrich_sql(un.ticker.tolist(), un.date.iloc[0]))
        un = q('SELECT u.* EXCLUDE (date), e.* EXCLUDE (ticker) FROM un u LEFT JOIN ex e USING (ticker) '
               'ORDER BY u.mult DESC, u.vol DESC LIMIT 10', un=un, ex=ex)
    return {'date': date, 'rows': market.records(un.where(un.notna(), None)) if len(un) else [],
            'rule': f'>= {market_options.UNUSUAL_X:g}x the 20-session average and >= {market_options.UNUSUAL_MIN:,} contracts'}


def _clusters_sql(de: str) -> str:
    return f"""
WITH b AS (
  SELECT issuer_cik, ticker, reporting_owner_cik AS owner, transaction_date AS d, role, officer_title, owner_name,
         aff_10b5_one, shares * price_per_share AS usd
  FROM lake.insider_activity_roles
  WHERE transaction_code = 'P' AND acquired_disposed = 'A' AND NOT coalesce(is_duplicate, false)
    AND NOT coalesce(is_future_dated, false) AND shares > 0 AND price_per_share > 0
    AND shares * price_per_share < {market_sentiment.LINE_MAX_USD}
    AND transaction_date > {de} - INTERVAL 60 DAY AND transaction_date <= {de}),
day AS (SELECT issuer_cik, owner, d, sum(usd) AS usd, any_value(ticker) AS ticker, any_value(role) AS role,
               any_value(owner_name) AS owner_name, bool_or(aff_10b5_one) AS plan
        FROM b GROUP BY issuer_cik, owner, d HAVING sum(usd) >= {market_sentiment.CLUSTER_MIN_USD}),
win AS (SELECT *, count(DISTINCT owner) OVER (PARTITION BY issuer_cik ORDER BY d
                  RANGE BETWEEN INTERVAL {market_sentiment.CLUSTER_WINDOW_DAYS - 1} DAY PRECEDING AND CURRENT ROW) AS k
        FROM day),
ss AS (SELECT trade_date FROM lake.sessions WHERE trade_date <= {de} ORDER BY trade_date DESC LIMIT {NEW_SESSIONS}),
f AS (SELECT issuer_cik, min(d) AS formed FROM win WHERE k >= {market_sentiment.CLUSTER_MIN_INSIDERS} GROUP BY 1
      HAVING min(d) >= (SELECT min(trade_date) FROM ss))
SELECT f.issuer_cik, any_value(day.ticker) AS symbol, f.formed, count(DISTINCT day.owner) AS insiders,
       round(sum(day.usd)) AS usd, min(day.d) AS first_buy, max(day.d) AS last_buy,
       string_agg(DISTINCT coalesce(day.role, 'unknown'), ', ') AS roles,
       count(DISTINCT day.owner) FILTER (WHERE day.role = 'officer') AS officers,
       count(DISTINCT day.owner) FILTER (WHERE day.role = 'director') AS directors,
       count(*) FILTER (WHERE day.plan) AS plan_days, count(*) FILTER (WHERE day.plan IS NULL) AS plan_blank,
       list(DISTINCT day.owner_name) AS names
FROM f JOIN day ON day.issuer_cik = f.issuer_cik
  AND day.d BETWEEN f.formed - INTERVAL {market_sentiment.CLUSTER_WINDOW_DAYS - 1} DAY AND {de}
GROUP BY f.issuer_cik, f.formed ORDER BY usd DESC"""


def insider_clusters(q=data.q) -> dict:
    return market.memo(('today_insiders',), lambda: _insiders(q))


def _insiders(q) -> dict:
    de_ts = q(market_sentiment._data_end_sql(market_sentiment.insider_rows()))['data_end'].iloc[0]
    if de_ts is None or pd.isna(de_ts):
        return {'data_end': None, 'rows': []}
    cl = q(_clusters_sql(f"DATE '{pd.Timestamp(de_ts):%Y-%m-%d}'"))
    rows = []
    for r in cl.itertuples():
        rows.append({'issuer_cik': r.issuer_cik, 'symbol': r.symbol, 'formed': _d(r.formed), 'insiders': int(r.insiders),
                     'usd': float(r.usd), 'first_buy': _d(r.first_buy), 'last_buy': _d(r.last_buy), 'roles': r.roles,
                     'officers': int(r.officers), 'directors': int(r.directors), 'plan_days': int(r.plan_days),
                     'plan_blank': int(r.plan_blank), 'names': list(r.names)[:6]})
    return {'data_end': _d(de_ts), 'rows': rows, 'sessions': NEW_SESSIONS,
            'rule': f'>= {market_sentiment.CLUSTER_MIN_INSIDERS} insiders buying within '
                    f'{market_sentiment.CLUSTER_WINDOW_DAYS} days, ${market_sentiment.CLUSTER_MIN_USD:,}+ per '
                    'insider-day, formed in the last 5 sessions to the data end'}


def _window(q):
    c = market_ideas.cards(q)
    lo = pd.Timestamp(c['as_of']) if c['as_of'] else pd.Timestamp.now().normalize()
    return c, lo, lo + pd.Timedelta(days=WINDOW_DAYS)


def holdings_earnings(q=data.q) -> list[dict]:
    c, lo, hi = _window(q)
    return sorted([{'symbol': s, **e} for s, e in c['earnings'].items() if lo < pd.Timestamp(e['date']) <= hi],
                  key=lambda r: r['date'])


def holdings_exdiv(q=data.q) -> list[dict]:
    c, lo, hi = _window(q)
    return sorted([{'symbol': s, **d} for s, d in c['dividends'].items() if lo < pd.Timestamp(d['ex_date']) <= hi],
                  key=lambda r: r['ex_date'])


def build(q=data.q) -> dict:
    t0 = time.time()
    res, timings = market.parallel({
        'regime': lambda: regime(q), 'study': lambda: study_line(q), 'unusual': lambda: unusual_volume(q),
        'insiders': lambda: insider_clusters(q), 'cards': lambda: market_ideas.cards(q),
        'eod': "SELECT max(session_date) AS d FROM lake.options_eod"}, q)
    t1 = time.time()
    sig = signals.run(q)
    timings['signals'] = round(time.time() - t1, 2)
    c = res['cards']
    rg = res['regime']
    as_of = {'market (VIX, regime)': rg.get('date'), 'skew (SPY trades)': rg.get('skew', {}).get('date'),
             'option volume': res['unusual']['date'], 'option quotes (Alpaca snapshot)': _d(res['eod'].d.iloc[0]),
             'put/call (Cboe)': next((p['stats']['date'] for p in rg.get('putcall', {}).get('products', [])), None),
             'screener': c['as_of'], 'insider filings (complete to)': res['insiders']['data_end']}
    return {**market.meta(t0, timings, rg.get('date')),
            'as_of_sources': as_of,
            'regime': rg, 'study': res['study'],
            'changes': {'unusual': res['unusual'], 'insiders': res['insiders'],
                        'earnings': holdings_earnings(q), 'exdiv': holdings_exdiv(q),
                        'window_days': WINDOW_DAYS, 'window_from': c['as_of'], 'holdings': c['holdings']},
            'signals': sig}
