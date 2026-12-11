"""Per-panel freshness and study-verdict badges for the Market tabs (added 2026-12-06).

Every tab module optlab/market_<tab>.py may expose

    PANELS = {panel_id: {'sources': [source, ...], 'study': study_or_None}, ...}

('no_verdict': True instead of 'study' leaves the verdict chip out: for a panel whose rows each name their own
study, like Today's Signals box.)

market_tabs.get() adds `panels = meta(PANELS)` to the tab's payload, and the frontend's <Panel pid=...> (kit.tsx)
draws two chips in the panel's header from it:

  freshness  the panel's oldest source: "data to <date>", and the tone
               fresh    within the normal schedule (the source's newest date is at most 1 final session old)
               lagging  older than that but inside its freshness limit: by design (SEC's quarterly insider files,
                        Ken French's ~2-month lag) or a load that is a day late; `cadence` says which
               stale    (amber) the lake's own freshness check on the source's check table fails: the same rule as
                        `lake check` (stock_lake/core/contracts.py FRESHNESS), mirrored in FRESHNESS below
               static   closed vendor history (OptionsDX, DoltHub): no job refreshes it, so no check
  verdict    the study that tested the panel's numbers as a trade signal (research/<study>/README.md) and its
             verdict, from STUDIES: validated (act on it), context (shown, no tradable edge), noise (tested, predicts
             nothing), or `none` = no study: a description of the market, not a signal.

SOURCES: name -> (label, data-date SQL, check table in FRESHNESS or None, cadence note). The data date is what the
panel's numbers run to (for insider data the newest transaction, not the load time); the check table is the one
`lake check` watches for that source (a gold table's upstream when the gold table has no entry of its own).

FRESHNESS mirrors contracts.FRESHNESS for the check tables used here: backtest/ never imports stock-lake code
(lakeread.py), so tests/test_optlab_freshness_mirror.py (repo root) compares the two literals and fails when they
drift. FRESHNESS_NEWEST mirrors contracts.FRESHNESS_NEWEST the same way.

All freshness numbers come from one DuckDB query (memoized with the Market memo, 15 minutes); a failing query
leaves every badge out (the tabs still load).
"""
from __future__ import annotations

import logging

from optlab import data, market
from optlab.signals import STUDY_URL

log = logging.getLogger('uvicorn.error')

# table -> (column, basis, max_lag), the subset of stock_lake/core/contracts.py FRESHNESS the Market tabs depend on.
# Keep it a plain literal: the mirror test reads it with ast.literal_eval.
FRESHNESS = {
    'prices': ('trade_date', 'sessions', 1),
    'index_prices': ('trade_date', 'sessions', 1),
    'iv_daily': ('trade_date', 'sessions', 1),
    'option_greeks_daily': ('trade_date', 'sessions', 1),
    'market_breadth_daily': ('trade_date', 'sessions', 1),
    'spy_skew_daily': ('trade_date', 'sessions', 1),
    'implied_correlation_daily': ('trade_date', 'sessions', 1),
    'option_volume_daily': ('trade_date', 'sessions', 1),
    'news_mentions_daily': ('session_date', 'sessions', 1),
    'holdings_option_candidates': ('as_of_date', 'sessions', 1),
    'earnings_move': ('reaction_session', 'days', 14),
    'treasury_yields': ('rate_date', 'sessions', 2),
    'cboe_options_daily': ('trade_date', 'sessions', 2),
    'option_contract_observations': ('observed_at', 'sessions', 0),
    'options_eod': ('session_date', 'sessions', 1),
    'sec_filing_items': ('retrieved_at', 'days', 9),
    'dividends': ('retrieved_at', 'days', 9),
    'analyst_rating_changes': ('retrieved_at', 'days', 9),
    'earnings_events': ('observed_at', 'days', 9),
    'insider_transactions': ('transaction_date', 'days', 137),
    'sp500_constituents': ('retrieved_at', 'days', 10),
    'factor_returns': ('retrieved_at', 'days', 10),
}
FRESHNESS_NEWEST = {
    'insider_transactions': '(SELECT max(transaction_date) FROM lake.insider_transactions WHERE transaction_date <= current_date)',
    'option_contract_observations': """(SELECT max(observed_at) FROM (SELECT observed_at
        FROM lake.option_contract_observations GROUP BY 1 HAVING count(*) >= 100000))""",
}
LAST_FINAL = ("(SELECT max(trade_date) FROM lake.sessions "
              "WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now())")
NORMAL_LAG = 1   # sessions: a daily table one session behind is on schedule (the morning job loads the previous one)

INSIDER_CADENCE = ('SEC publishes the Form 3/4/5 data set quarterly: transactions run to the last published '
                   'quarter, months before today')
SOURCES = {
    'regime': ('SPX / VIX regime (market_regime_daily)', 'SELECT max(trade_date) FROM lake.market_regime_daily',
               'index_prices', None),
    'index_prices': ('Index closes (index_prices)', 'SELECT max(trade_date) FROM lake.index_prices', 'index_prices', None),
    'prices': ('Stock and ETF closes (prices_adjusted)', 'SELECT max(trade_date) FROM lake.prices', 'prices', None),
    'breadth': ('Breadth (market_breadth_daily)', 'SELECT max(trade_date) FROM lake.market_breadth_daily',
                'market_breadth_daily', None),
    'iv': ('30-day ATM IV (iv_daily)', 'SELECT max(trade_date) FROM lake.iv_daily', 'iv_daily', None),
    'iv_rank': ('IV rank (iv_rank_daily)', 'SELECT max(trade_date) FROM lake.iv_rank_daily', 'iv_daily', None),
    'spy_skew': ('SPY 30-day skew (spy_skew_daily)', 'SELECT max(trade_date) FROM lake.spy_skew_daily',
                 'spy_skew_daily', None),
    'implied_corr': ('Implied correlation (implied_correlation_daily)',
                     'SELECT max(trade_date) FROM lake.implied_correlation_daily', 'implied_correlation_daily', None),
    'option_volume': ('Option volume (option_volume_daily)', 'SELECT max(trade_date) FROM lake.option_volume_daily',
                      'option_volume_daily', None),
    'greeks': ('Option greeks (option_greeks_daily)', 'SELECT max(trade_date) FROM lake.option_greeks_daily',
               'option_greeks_daily', None),
    'open_interest': ('Open interest (option_contract_observations)',
                      'SELECT max(open_interest_date) FROM lake.option_contract_observations '
                      "WHERE observed_at >= now() - INTERVAL 30 DAY", 'option_contract_observations', None),
    'options_eod': ('Option quotes (options_eod)', 'SELECT max(session_date) FROM lake.options_eod', 'options_eod', None),
    'holdings': ('Holdings screener (holdings_option_candidates)',
                 'SELECT max(as_of_date) FROM lake.holdings_option_candidates', 'holdings_option_candidates', None),
    'cboe': ('Cboe put/call statistics (cboe_put_call_daily)', 'SELECT max(trade_date) FROM lake.cboe_put_call_daily',
             'cboe_options_daily', None),
    'rates': ('Treasury yields (rates_daily)', 'SELECT max(trade_date) FROM lake.rates_daily', 'treasury_yields', None),
    'macro': ('Macro calendar (macro_events; the date is the last scheduled release)',
              'SELECT max(event_date) FROM lake.macro_events', None, 'a published calendar of release dates'),
    'earnings_sec': ('8-K earnings releases (earnings_releases_sec)',
                     'SELECT max(reaction_session) FROM lake.earnings_releases_sec WHERE reaction_session <= current_date',
                     'sec_filing_items', 'SEC filing-item files land up to about a week after the filing'),
    'earnings_yahoo': ('Yahoo earnings calendar (earnings_latest)',
                       'SELECT max(observed_at)::DATE FROM lake.earnings_latest', 'earnings_events',
                       'refreshed weekly (Saturday)'),
    'earnings_move': ('Earnings implied vs realized (earnings_move)',
                      'SELECT max(reaction_session) FROM lake.earnings_move WHERE realized_move IS NOT NULL',
                      'earnings_move', 'one row per release; releases arrive up to a week late'),
    'dividends': ('Dividends (dividends_clean)',
                  'SELECT max(ex_date) FROM lake.dividends_clean WHERE ex_date <= current_date',
                  'dividends', 'refreshed weekly (Saturday)'),
    # the date the insider lines are COMPLETE to (market_sentiment's data_end rule), not the newest stray filing
    'insider': ('Insider transactions, complete to (insider_activity)', 'INSIDER_DATA_END',
                'insider_transactions', INSIDER_CADENCE),
    'analysts': ('Analyst rating changes (analyst_actions)', 'SELECT max(graded_at)::DATE FROM lake.analyst_actions',
                 'analyst_rating_changes', 'refreshed weekly (Saturday)'),
    'news': ('News (news_mentions_daily)', 'SELECT max(session_date) FROM lake.news_mentions_daily WHERE session_date <= current_date',
             'news_mentions_daily', None),
    'sp500': ('S&P 500 membership (sp500_membership)', 'SELECT max(derived_at)::DATE FROM lake.sp500_membership',
              'sp500_constituents', 'Wikipedia snapshot, weekly'),
    'factors': ('Fama-French factors (factor_returns_daily)', 'SELECT max(trade_date) FROM lake.factor_returns_daily',
                'factor_returns', 'Ken French publishes about two months after CRSP: data run ~2 months behind'),
    'optionsdx': ('SPX quotes, OptionsDX (optionsdx_spx_quotes)',
                  'SELECT max(quote_date) FROM lake.optionsdx_spx_quotes', None, 'closed vendor history, 2010-2023'),
    'dolthub': ('SPY quotes, DoltHub (dolthub_option_quotes)', 'SELECT max(quote_date) FROM lake.dolthub_option_quotes',
                None, 'loaded by hand (`lake dolthub`): no scheduled job, so no freshness check'),
}

# research/<study> -> (verdict, one line). Verdicts: validated | context | noise (see the module docstring).
STUDIES = {
    'exdiv_assignment': ('validated', 'Act: calls with an ex-date in life get assigned early for the dividend; '
                                      'the risk rises with dividend / spot'),
    'earnings_in_life': ('context', 'Flag only: earnings inside the option life did not change outcomes enough '
                                    'to exclude those expiries'),
    'insider_clusters': ('context', 'No tradable edge at the lake\'s latency (cluster - placebo +1.6 pp at 3 months, '
                                    't 1.5)'),
    'insider_roles': ('context', 'Paper only: officer/director non-10b5-1 buys +1.4 pp vs placebo at 3 months '
                                 '(t 1.9), but Form 4s reach the lake a median 107 days late'),
    'earnings_drift_sec': ('context', 'Paper only: post-earnings drift +0.9 pp at 60 sessions (t 2.0), gone in '
                                      '2025-26'),
    'spx_regime_signals': ('noise', 'No regime feature (VIX, VIX/VIX3M, skew, trend, drawdown) predicts the 45-DTE '
                                    '16-delta SPX put P&L (HOLDOUT t -1.13 to -0.09)'),
    'spx_put_real_quotes': ('context', 'Real quotes 2018-23: the outcome by VIX bucket, not a trigger; income does '
                                       'not reach $10k/month at $1M without tail risk'),
    'premium_iv_filters': ('noise', 'Dropped: sorting or gating on IV level / IV rank did not improve short-option '
                                    'picks out of sample'),
}
NO_STUDY = 'No study tested this as a signal: it describes the market, it does not predict it'


def _freshness_sql() -> str:
    checks = sorted({s[2] for s in SOURCES.values() if s[2]})
    from optlab import market_sentiment as ms   # lazy: market_sentiment imports this module's callers
    rows = []
    for name, (_, date_sql, chk, _) in SOURCES.items():
        if date_sql == 'INSIDER_DATA_END':
            date_sql = f'SELECT data_end FROM ({ms._data_end_sql(ms.insider_rows())})'
        rows.append(f"SELECT '{name}' AS src, ({date_sql})::DATE AS data_date, "
                    f"{'NULL' if chk is None else repr(chk)} AS chk")
    crows = []
    for t in checks:
        col, basis, lag = FRESHNESS[t]
        newest = FRESHNESS_NEWEST.get(t) or f'(SELECT max({col}) FROM lake.{t})'
        is_time = col.endswith('_at')
        if basis == 'days':
            stale = f"newest IS NULL OR newest < now() - INTERVAL {lag} DAY"
            behind = 'NULL::BIGINT'
        else:
            day = "(newest AT TIME ZONE 'America/New_York')::DATE" if is_time else 'newest'
            behind = (f"(SELECT count(*) FROM lake.sessions s WHERE s.trade_date > coalesce({day}, DATE '1900-01-01') "
                      f"AND s.trade_date <= {LAST_FINAL})")
            stale = f'{behind} > {lag}'
        crows.append(f"SELECT '{t}' AS chk, newest::VARCHAR AS chk_newest, '{basis}' AS basis, {lag} AS max_lag, "
                     f"({stale}) AS stale FROM (SELECT {newest} AS newest)")
    return f"""
WITH lf AS (SELECT {LAST_FINAL} AS d),
s AS ({' UNION ALL '.join(rows)}),
c AS ({' UNION ALL '.join(crows)})
SELECT s.src, s.data_date::VARCHAR AS data_date, lf.d::VARCHAR AS last_final,
       (SELECT count(*) FROM lake.sessions x WHERE x.trade_date > s.data_date AND x.trade_date <= lf.d) AS behind,
       s.chk, c.chk_newest, c.basis, c.max_lag, c.stale
FROM s CROSS JOIN lf LEFT JOIN c USING (chk)"""


def freshness(q=data.q) -> dict:
    """{source: {...}} for every SOURCES entry, memoized with the Market memo; {} when the query fails."""
    def build():
        try:
            df = q(_freshness_sql())
        except Exception as e:  # noqa: BLE001 - badges are optional; never break a tab
            log.warning('market freshness query failed: %s', e)
            return {}
        out = {}
        for r in df.astype(object).where(df.notna(), None).to_dict('records'):
            label, _, chk, cadence = SOURCES[r['src']]
            behind = None if r['behind'] is None else int(r['behind'])
            if chk is None:
                status = 'static' if r['src'] in ('optionsdx', 'dolthub') else ('lagging' if (behind or 0) > NORMAL_LAG
                                                                                 else 'fresh')
            elif r['stale']:
                status = 'stale'
            elif behind is not None and behind > NORMAL_LAG:
                status = 'lagging'
            else:
                status = 'fresh'
            out[r['src']] = {'source': r['src'], 'label': label, 'data_date': r['data_date'], 'behind': behind,
                             'last_final': r['last_final'], 'status': status, 'cadence': cadence,
                             'check': None if chk is None else {
                                 'table': chk, 'newest': r['chk_newest'], 'basis': r['basis'],
                                 'max_lag': None if r['max_lag'] is None else int(r['max_lag'])}}
        return out
    return market.memo(('market_freshness',), build)


# the chip shows the worst source; closed vendor history ranks below fresh (it is expected to end) so a panel mixing
# today's numbers with an OptionsDX percentile history does not read "closed history"
RANK = {'stale': 3, 'lagging': 2, 'fresh': 1, 'static': 0}


def verdict(study: str | None) -> dict:
    if not study:
        return {'status': 'none', 'study': None, 'study_url': None, 'note': NO_STUDY}
    status, note = STUDIES[study]
    return {'status': status, 'study': study, 'study_url': STUDY_URL.format(study), 'note': note}


def meta(panels: dict, q=data.q) -> dict:
    """The `panels` payload: per panel id, its sources' freshness (worst first) and its study verdict."""
    if not panels:
        return {}
    check_registry(panels)
    fr = freshness(q)
    out = {}
    for pid, spec in panels.items():
        srcs = [fr[s] for s in spec.get('sources', ()) if s in fr]
        srcs.sort(key=lambda x: (-RANK[x['status']], x['data_date'] or ''))
        out[pid] = {'sources': srcs, 'verdict': None if spec.get('no_verdict') else verdict(spec.get('study'))}
    return out


def check_registry(panels: dict) -> None:
    """Raise on an unknown source or study (used by the tests and at import of each tab module's PANELS)."""
    for pid, spec in panels.items():
        bad = [s for s in spec.get('sources', ()) if s not in SOURCES]
        if bad:
            raise KeyError(f'panel {pid}: unknown source(s) {bad}')
        if spec.get('study') and spec['study'] not in STUDIES:
            raise KeyError(f"panel {pid}: unknown study {spec['study']}")

