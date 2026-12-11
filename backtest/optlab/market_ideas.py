"""Market tab `ideas` (GET /api/market/ideas): one trade card per row of the holdings screener
(lake.holdings_option_candidates, newest as_of_date; docs/ETL.md §7.7), with study-backed risk flags, 'similar
setups' analog stats and the builder config behind the card's "Backtest this" button (docs/DEBUGGING.md §5b "Ideas").

Per card:
  contract/price  contract, strike, expiry, DTE, delta, premium (the screener's option bar close = last trade on
                  as_of_date), yield. Quote: the contract's newest lake.options_eod snapshot (Alpaca indicative feed,
                  not OPRA; the 8 stocks have only next Friday's expiry there, SPY/SPX every expiry 0-60 days), else
                  None and the card says "bar close". mid = (bid + ask) / 2.
  ex-dividend     covered calls only (research/exdiv_assignment, verdict "act"). Next ex-date: a declared
                  lake.dividends_clean row after as_of_date, else projected = last ex-date + the median gap of the
                  last 8 (amount = the last payment), labelled. In life = ex-date <= expiration. Flag when in life and
                  (dividend >= the call's CURRENT extrinsic = mark - max(spot - strike, 0), mark = quote mid else bar
                  close; or dividend >= 0.5% of spot). Shows the study's at-risk rate for the dividend / spot bucket
                  (primary cell 0.30 delta / 30 DTE; HOLDOUT non-S&P and TRAIN S&P 500).
  earnings        research/earnings_in_life says "flag only". Next release: lake.earnings_latest when it has a
                  future reaction session (Yahoo calendar), else the 8-K cadence estimate = the last Item 2.02
                  reaction session (lake.earnings_releases_sec, second releases within 30 days dropped) + the median
                  gap of the last 8; both shown, `source` says which one counts. In life = reaction session <=
                  expiration.
  earnings_move   (added 2026-12-06) the ticker's implied vs realized history in lake.earnings_move, counted as the
                  lake.earnings_move_stats view counts it (market_events.earnings_hist_sql): n, median implied,
                  median realized, median move_ratio (realized / implied per event), share exceeded, last reaction
                  (`symbol` = whose rows: the issuer's other share class when the ticker has none, GOOGL -> GOOG).
                  moves_more_than_priced = n >= 6 and median move_ratio > 1. With earnings in life it is a flag
                  (kind 'earnings_move', study earnings_in_life, "flag only": context, not a trigger); otherwise the
                  card shows it as a quiet line. Under 6 events: "n too small", no flag.
  spread          (ask - bid) / mid of the quote, as a % of premium; None without a quote.
  coverage        optlab.coverage.check() on the card's backtest window (option bars for the ticker): first/last
                  session with bars and the missing sessions / gaps, one line per holding.
  analogs         optlab.analogs.analog(): SPY (and SPX) only; single stocks get None ("no quote history").
  backtest        a partial builder config: short put -> options mode (structure 'Short put', put_delta, target_dte,
                  dte window target -10/+15, weekly entries, start = the first option-bar session, end = as_of_date);
                  covered call -> portfolio mode (100% the holding, no rebalancing, dividends to cash, capital for
                  5 round lots) with a 'Covered call' overlay at the card's call delta and DTE.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pandas as pd

from optlab import analogs, coverage, data, market
from optlab.market_events import HIST_MIN_N, earnings_hist_sql

# Badges (optlab/market_panels.py). The cards' section has no single verdict: each flag names its own study (ex-div:
# exdiv_assignment, validated; earnings: earnings_in_life, flag only).
PANELS = {
    'ideas_cards': {'sources': ['holdings', 'options_eod', 'dividends', 'earnings_yahoo', 'earnings_sec',
                                'earnings_move'], 'no_verdict': True},
}

EXDIV_PCT = 0.005            # a payment >= 0.5% of spot is flagged whatever the extrinsic
# research/exdiv_assignment README, primary cell (0.30 delta, ~30 DTE): at-risk share of ex-date-in-life calls by
# dividend / spot. (lo, hi, label, HOLDOUT non-S&P, TRAIN S&P 500)
EXDIV_BUCKETS = [(0, 0.0025, '< 0.25%', 0.013, 0.037), (0.0025, 0.005, '0.25-0.5%', 0.054, 0.062),
                 (0.005, 0.01, '0.5-1%', 0.082, 0.119), (0.01, 9, '>= 1%', 0.152, 0.159)]
STUDY = 'https://github.com/iukea1/personal-ducklake/blob/main/research/{}/README.md'
CADENCE_N = 8
COVERAGE_MIN_MISSING = 0.02  # a card gets a coverage flag from 2% missing sessions or any gap of > 5 sessions

CANDIDATES_SQL = """
SELECT * FROM lake.holdings_option_candidates
WHERE as_of_date = (SELECT max(as_of_date) FROM lake.holdings_option_candidates)
ORDER BY symbol, kind DESC, target_dte, target_delta"""


def _lst(xs) -> str:
    return ','.join("'" + str(x).replace("'", "''") + "'" for x in sorted(set(xs))) or "''"


def quotes_sql(contracts) -> str:
    return f"""SELECT contract, session_date AS quote_date, bid, ask, iv AS quote_iv, delta AS quote_delta
               FROM lake.options_eod WHERE contract IN ({_lst(contracts)}) AND bid IS NOT NULL AND ask > 0
               QUALIFY row_number() OVER (PARTITION BY contract ORDER BY session_date DESC, collected_at DESC) = 1"""


def dividends_sql(symbols) -> str:
    return f"""SELECT symbol, ex_date, amount FROM lake.dividends_clean
               WHERE symbol IN ({_lst(symbols)}) AND status = 'applied' AND ex_date >= current_date - INTERVAL 1200 DAY
                 AND dividend_type IN ('ordinary', 'special')
               ORDER BY symbol, ex_date"""


def earnings_sql(symbols) -> str:
    return f"""
WITH s AS (SELECT symbol, reaction_session FROM lake.earnings_releases_sec
           WHERE symbol IN ({_lst(symbols)}) AND (days_since_prev IS NULL OR days_since_prev >= 30)
           QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY reaction_session DESC) <= {CADENCE_N + 1}),
g AS (SELECT symbol, reaction_session, reaction_session - lag(reaction_session) OVER (PARTITION BY symbol
             ORDER BY reaction_session) AS gap FROM s),
c AS (SELECT symbol, max(reaction_session) AS last_8k, median(gap)::INTEGER AS gap_days, count(gap) AS gaps
      FROM g GROUP BY 1),
y AS (SELECT symbol, min(reaction_session) AS yahoo_next, arg_min(timing, reaction_session) AS yahoo_timing
      FROM lake.earnings_latest WHERE symbol IN ({_lst(symbols)}) AND reaction_session > current_date - INTERVAL 3 DAY
        AND NOT coalesce(is_reported, false) GROUP BY 1)
SELECT coalesce(c.symbol, y.symbol) AS symbol, c.last_8k, c.gap_days, c.gaps,
       CASE WHEN c.gaps >= 3 THEN c.last_8k + c.gap_days END AS cadence_next, y.yahoo_next, y.yahoo_timing
FROM c FULL JOIN y USING (symbol)"""


def _d(x) -> str | None:
    return None if x is None or pd.isna(x) else f'{pd.Timestamp(x):%Y-%m-%d}'


def next_dividends(divs: pd.DataFrame, as_of) -> dict:
    """{symbol: {ex_date, amount, source 'declared'|'projected', gap_days, last_ex}} for symbols that pay."""
    out = {}
    as_of = pd.Timestamp(as_of)
    for sym, g in divs.groupby('symbol'):
        g = g.assign(ex_date=pd.to_datetime(g.ex_date)).sort_values('ex_date')
        fut = g[g.ex_date > as_of]
        past = g[g.ex_date <= as_of]
        if len(fut):
            r = fut.iloc[0]
            out[sym] = {'ex_date': _d(r.ex_date), 'amount': float(r.amount), 'source': 'declared',
                        'last_ex': _d(past.ex_date.iloc[-1]) if len(past) else None, 'gap_days': None}
            continue
        if len(past) < 3:
            continue
        gaps = past.ex_date.diff().dt.days.dropna().tail(CADENCE_N)
        gap = int(gaps.median())
        if not 20 <= gap <= 200:           # irregular payer: no projection
            continue
        nxt = past.ex_date.iloc[-1] + pd.Timedelta(days=gap)
        while nxt <= as_of:                # a missed payment: roll forward to the next one after as_of
            nxt += pd.Timedelta(days=gap)
        out[sym] = {'ex_date': _d(nxt), 'amount': float(past.amount.iloc[-1]), 'source': 'projected',
                    'last_ex': _d(past.ex_date.iloc[-1]), 'gap_days': gap}
    return out


def next_earnings(earn: pd.DataFrame) -> dict:
    """{symbol: {date, source 'yahoo'|'8-K cadence', yahoo_next, cadence_next, last_8k, gap_days}}."""
    out = {}
    for r in earn.itertuples():
        y, c = _d(r.yahoo_next), _d(r.cadence_next)
        if not (y or c):
            continue
        out[r.symbol] = {'date': y or c, 'source': 'yahoo' if y else '8-K cadence', 'yahoo_next': y,
                         'yahoo_timing': r.yahoo_timing if y else None, 'cadence_next': c, 'last_8k': _d(r.last_8k),
                         'gap_days': None if pd.isna(r.gap_days) else int(r.gap_days)}
    return out


def exdiv_bucket(ratio: float) -> dict:
    for lo, hi, lab, ho, tr in EXDIV_BUCKETS:
        if lo <= ratio < hi:
            return {'bucket': lab, 'at_risk_holdout': ho, 'at_risk_train': tr}
    return {}


def _coverage(sym: str, start: str, end: str) -> dict:
    cfg = SimpleNamespace(ticker=sym, quotes=None, quote_series='both', start=start, end=end)
    ws = coverage.safe_check(cfg)
    have = coverage.available('bars', sym) if not any(w['kind'] == 'error' for w in ws) else pd.DatetimeIndex([])
    return {'source': coverage.label('bars', sym), 'first': _d(have[0]) if len(have) else None,
            'last': _d(have[-1]) if len(have) else None, 'sessions': len(have),
            'warnings': [w['message'] for w in ws],
            'ok': not any(w['kind'] in ('gap', 'error') or w.get('pct_missing', 0) >= COVERAGE_MIN_MISSING for w in ws)}


def backtest_config(r, start: str, end: str) -> dict:
    """The partial config "Backtest this" loads into the builder."""
    dmin, dmax = max(7, int(r.target_dte) - 10), int(r.target_dte) + 15
    common = dict(ticker=r.symbol, target_dte=int(r.target_dte), dte_min=dmin, dte_max=dmax, monthly_only=False,
                  entry_freq='weekly', start=start, end=end)
    if r.kind == 'P':
        return {'mode': 'options', 'options': {**common, 'structure': 'Short put',
                                               'put_delta': round(float(r.target_delta), 2)}, 'portfolio': None}
    capital = float(max(50_000, round(float(r.spot) * 500 * 1.05, -3)))
    return {'mode': 'portfolio',
            'options': {**common, 'structure': 'Covered call', 'call_delta': round(float(r.target_delta), 2),
                        'exit_sessions_before_expiry': 0},
            'portfolio': {'holdings': [{'symbol': r.symbol, 'weight': 1.0}], 'start': start, 'end': end,
                          'capital': capital, 'rebalance': 'none', 'dividends': 'cash'}}


def earnings_move_hist(r: dict) -> dict:
    n = int(r['hist_n'])
    f = lambda x, k=4: None if x is None or pd.isna(x) else round(float(x), k)  # noqa: E731
    return {'n': n, 'symbol': r['hist_symbol'], 'implied': f(r['hist_implied'], 5), 'realized': f(r['hist_realized'], 5),
            'ratio': f(r['hist_ratio'], 3), 'exceeded': f(r['hist_exceeded'], 3), 'last': _d(r['hist_last']),
            'enough': n >= HIST_MIN_N,
            'moves_more_than_priced': bool(n >= HIST_MIN_N and r['hist_ratio'] is not None and r['hist_ratio'] > 1)}


def latest_vix(q=data.q) -> tuple[float | None, str | None]:
    v = q('SELECT trade_date, vix FROM lake.market_regime_daily WHERE vix IS NOT NULL ORDER BY trade_date DESC LIMIT 1')
    return (float(v.vix.iloc[0]), _d(v.trade_date.iloc[0])) if len(v) else (None, None)


def cards(q=data.q) -> dict:
    """The cards and the lookups they used (memoized for the Market memo period; the `today` tab reuses them)."""
    return market.memo(('ideas_cards',), lambda: _cards(q))


def _cards(q) -> dict:
    t0 = time.time()
    cand = q(CANDIDATES_SQL)
    if cand.empty:
        return {'as_of': None, 'cards': [], 'holdings': [], 'dividends': {}, 'earnings': {}, 'vix': None,
                'quote_date': None, 'timings': {}}
    syms = sorted(cand.symbol.unique())
    as_of = pd.Timestamp(cand.as_of_date.iloc[0])
    res, timings = market.parallel({'quotes': quotes_sql(cand.contract), 'divs': dividends_sql(syms),
                                    'earn': earnings_sql(syms), 'hist': earnings_hist_sql(syms),
                                    'vix': lambda: latest_vix(q)}, q)
    hist = {r['symbol']: earnings_move_hist(r) for r in res['hist'].to_dict('records')}
    qt = {r['contract']: r for r in res['quotes'].to_dict('records')}
    divs = next_dividends(res['divs'], as_of)
    earn = next_earnings(res['earn'])
    vix, vix_date = res['vix']
    start, end = data.OPTIONS_START, f'{as_of:%Y-%m-%d}'
    t1 = time.time()
    cov = {s: _coverage(s, start, end) for s in syms}
    timings['coverage'] = round(time.time() - t1, 2)
    t1 = time.time()
    an_memo: dict = {}
    out = []
    for r in cand.itertuples():
        exp = pd.Timestamp(r.expiration)
        quote = qt.get(r.contract)
        if quote:
            bid, ask = float(quote['bid']), float(quote['ask'])
            mid = (bid + ask) / 2
            quote = {'date': _d(quote['quote_date']), 'bid': bid, 'ask': ask, 'mid': round(mid, 4),
                     'spread': round(ask - bid, 4), 'spread_pct': round((ask - bid) / mid, 4) if mid > 0 else None,
                     'iv': None if pd.isna(quote['quote_iv']) else round(float(quote['quote_iv']), 4),
                     'delta': None if pd.isna(quote['quote_delta']) else round(float(quote['quote_delta']), 4),
                     'feed': 'Alpaca indicative'}
        mark = quote['mid'] if quote else float(r.premium)
        spot, strike = float(r.spot), float(r.strike)
        intrinsic = max(spot - strike, 0) if r.kind == 'C' else max(strike - spot, 0)
        extrinsic = round(mark - intrinsic, 4)
        flags = []
        # ex-dividend early assignment (covered calls)
        dv = divs.get(r.symbol)
        exdiv = None
        if r.kind == 'C' and dv:
            in_life = pd.Timestamp(dv['ex_date']) <= exp
            ratio = dv['amount'] / spot
            at_risk = in_life and (dv['amount'] >= extrinsic or ratio >= EXDIV_PCT)
            exdiv = {**dv, 'in_life': in_life, 'pct_spot': round(ratio, 5), 'extrinsic': extrinsic,
                     'at_risk': bool(at_risk), **exdiv_bucket(ratio)}
            if in_life:
                why = ('dividend >= extrinsic' if dv['amount'] >= extrinsic else
                       'dividend >= 0.5% of spot' if ratio >= EXDIV_PCT else 'below both thresholds')
                flags.append({'kind': 'exdiv', 'level': 'warn' if at_risk else 'info', 'study': 'exdiv_assignment',
                              'status': 'validated',
                              'text': f"Ex-dividend {dv['ex_date']} ({dv['source']}) ${dv['amount']:.2f} "
                                      f"= {ratio:.2%} of spot in life; extrinsic ${extrinsic:.2f}: {why}"
                                      + (' (exercise needs the call in the money the session before)'
                                         if at_risk and intrinsic == 0 else '')})
        # earnings in life
        ea = earn.get(r.symbol)
        earnings = None
        if ea:
            in_life = pd.Timestamp(ea['date']) <= exp
            earnings = {**ea, 'in_life': in_life}
            if in_life:
                flags.append({'kind': 'earnings', 'level': 'info', 'study': 'earnings_in_life', 'status': 'context',
                              'text': f"Earnings {ea['date']} ({ea['source']}) before expiry: flag only"})
        em = hist.get(r.symbol)
        if em and em['moves_more_than_priced'] and earnings and earnings['in_life']:
            flags.append({'kind': 'earnings_move', 'level': 'info', 'study': 'earnings_in_life', 'status': 'context',
                          'text': f"Moves more than priced: median realized / implied {em['ratio']:.2f}x over "
                                  f"{em['n']} earnings{'' if em['symbol'] == r.symbol else ' (' + em['symbol'] + ')'}, exceeded {em['exceeded']:.0%}. Context, not a trigger "
                                  f"(earnings_in_life: flag only)"})
        if quote and quote['spread_pct'] is not None and quote['spread_pct'] >= 0.10:
            flags.append({'kind': 'spread', 'level': 'warn', 'study': None, 'status': 'context',
                          'text': f"Spread {quote['spread_pct']:.0%} of premium"})
        if not cov[r.symbol]['ok']:
            flags.append({'kind': 'coverage', 'level': 'info', 'study': None, 'status': 'context',
                          'text': cov[r.symbol]['warnings'][0]})
        akey = (r.symbol, r.kind, round(abs(float(r.delta)), 2), int(r.dte))
        if akey not in an_memo:
            an_memo[akey] = analogs.analog(r.symbol, r.kind, abs(float(r.delta)), int(r.dte), vix, q)
        out.append({
            'symbol': r.symbol, 'kind': r.kind, 'structure': 'Short put' if r.kind == 'P' else 'Covered call',
            'target_dte': int(r.target_dte), 'target_delta': float(r.target_delta), 'contract': r.contract,
            'expiration': _d(exp), 'dte': int(r.dte), 'strike': strike, 'spot': spot,
            'premium': float(r.premium), 'premium_source': 'bar close (last trade) ' + _d(r.as_of_date),
            'delta': round(float(r.delta), 4), 'iv': None if pd.isna(r.iv) else round(float(r.iv), 4),
            'otm_pct': None if pd.isna(r.otm_pct) else round(float(r.otm_pct), 4),
            'yield_ann': None if pd.isna(r.yield_ann) else round(float(r.yield_ann), 4),
            'yield_on_strike_ann': None if pd.isna(r.yield_on_strike_ann) else round(float(r.yield_on_strike_ann), 4),
            'open_interest': None if pd.isna(r.open_interest) else int(r.open_interest),
            'volume': None if pd.isna(r.contract_volume) else int(r.contract_volume),
            'iv_rank': None if pd.isna(r.iv_rank_252) else round(float(r.iv_rank_252), 4),
            'quote': quote, 'extrinsic': extrinsic, 'exdiv': exdiv, 'earnings': earnings, 'earnings_move': em,
            'flags': flags, 'analogs': an_memo[akey],
            'backtest': backtest_config(r, start, end)})
    timings['analogs'] = round(time.time() - t1, 2)
    return {'as_of': _d(as_of), 'cards': out, 'holdings': syms, 'dividends': divs, 'earnings': earn,
            'coverage': cov, 'vix': vix, 'vix_date': vix_date,
            'vix_bucket': analogs.vix_bucket(vix),
            'quote_date': max((c['quote']['date'] for c in out if c['quote']), default=None),
            'timings': timings, 'seconds': round(time.time() - t0, 2)}


def build(q=data.q) -> dict:
    t0 = time.time()
    c = cards(q)
    return {**market.meta(t0, c.get('timings', {}), c['as_of']),
            'cards': c['cards'], 'holdings': c['holdings'], 'coverage': c.get('coverage', {}),
            'vix': c['vix'], 'vix_date': c.get('vix_date'), 'vix_bucket': c.get('vix_bucket'),
            'quote_date': c['quote_date'],
            'studies': {k: STUDY.format(k) for k in ('exdiv_assignment', 'earnings_in_life')},
            'hist_min_n': HIST_MIN_N,
            'exdiv_buckets': [{'bucket': lab, 'at_risk_holdout': ho, 'at_risk_train': tr}
                              for _, _, lab, ho, tr in EXDIV_BUCKETS],
            'analog_rules': {'delta_tol': analogs.DELTA_TOL, 'dte_tol': analogs.DTE_TOL,
                             'manage_dte': analogs.MANAGE_DTE,
                             'vix_buckets': [b[2] for b in analogs.VIX_BUCKETS]}}
