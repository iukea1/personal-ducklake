"""Silver layer: data rules over bronze, and the views generated from them.

Bronze (lake.main: prices, actions, ...) holds rows as received, only typed and with non-null keys. Silver
(lake.silver) is what analysis should read. For every bronze table, silver_views() generates a view
lake.silver.<table> that applies NORMALIZE (deterministic fixes such as trimmed upper-case symbols) and leaves
out the rows that break a `reject` Rule, plus lake.silver.quarantine, which lists exactly those left-out rows
with the rule they break. Nothing is stored or deleted: the views are always current, and the bronze rows stay.
lake_views.py puts these views in front of the gold views, and Lake._setup() syncs them like any other view.

  reject   the row is excluded from silver and listed in silver.quarantine (check_data.py: warn, a source quirk)
  flag     the row stays in silver and is reported by check_data.py (warn)

Rules on silver.events_alpaca / silver.events_yfinance apply to those silver TABLES, which scripts/derive.py
builds with the events.py adapters (not views); check_data.py and the issue detection report them.
LAKE_CHECKS are cross-table checks and FRESHNESS_CHECKS per-table staleness checks, run by check_data.py only.

A rule's `where` selects the BAD rows of alias `t` (the normalized row), using columns of `t`, constants,
current_date and now(). A bound on current_date alone drifts: a typo date (2026 for 2006) is rejected only until
the calendar reaches it, then the row enters silver. So a date that has a reference in the record itself (the
accession number's year, accepted_at) is checked against that, with current_date only as an outer bound.
"""

from __future__ import annotations

from lakekit import contracts as _kit
from lakekit.contracts import Context, Rule  # noqa: F401 - Rule(table, name, action, where)
from stock_lake.gold.events import CASH_TYPES, EVENT_TYPES
from stock_lake.core.sqlparts import GTH_ROOTS, RAW_SIP, sql_in

TICKER = "'[A-Z0-9]{1,6}([.][A-Z0-9]{1,5})?'"  # BRK.B, CETXP, NMZ.RT, GRX.PRACL (Alpaca's called preferreds)
GTH = sql_in(GTH_ROOTS)  # index roots with Cboe's overnight session
HAS_CALENDAR = "(SELECT count(*) FROM lake.trading_calendar) > 0"

# Gold tables (derived by scripts/derive.py from bronze/silver; iv_daily by scripts/build_iv_daily.py; the activity,
# market and minute-summary tables by activity.py, market_gold.py and minute_gold.py, called from derive.py): no
# silver view, no rules.
DERIVED_TABLES = ('split_history', 'eps_quarterly', 'shares_outstanding', 'corporate_events', 'data_issues',
                  'event_overrides', 'issuer_links', 'iv_daily', 'option_greeks_daily', 'insider_activity',
                  'analyst_actions', 'news_mentions_daily', 'market_breadth_daily', 'spy_skew_daily',
                  'implied_correlation_daily', 'option_volume_daily', 'option_split_successors', 'cik_lineage',
                  'option_intraday_daily', 'stock_bars_1h', 'quarantine_summary',
                  'holdings_option_candidates', 'earnings_move')

# Normalizers: column -> SQL expression over the bronze column, applied in the silver view (same name and
# position). Measured on prod 2026-11-08: one actions.symbol needed it and no CIK did, so no silver key collides;
# check_data.py runs a duplicate-key check over every silver view with a normalized key column.
SYM = {'symbol': 'upper(trim(symbol))'}
CIK = {'issuer_cik': "CASE WHEN regexp_full_match(trim(issuer_cik), '[0-9]{1,10}') THEN lpad(trim(issuer_cik), 10, '0') "
                     "ELSE issuer_cik END"}
NORMALIZE = {
    # Only small tables are rewritten: an expression over a filter column (symbol, issuer_cik) stops DuckLake
    # from skipping files by min/max stats (silver.prices by symbol went 0.10 s -> 0.57 s). Large tables instead
    # REJECT a malformed key (BIG_KEY_RULES below); prod had 0 such rows on 2026-11-08.
    **{t: SYM for t in ('securities', 'profiles', 'dividends', 'actions', 'earnings_events', 'yahoo_actions',
                        'analyst_rating_changes', 'analyst_consensus', 'top_holders', 'holder_breakdown',
                        'fund_profiles')},
    'dividend_events': {**SYM, 'currency': 'upper(trim(currency))'},
    'sp500_constituents': {**SYM, 'cik': "CASE WHEN regexp_full_match(trim(cik), '[0-9]{1,10}') THEN lpad(trim(cik), 10, '0') "
                                          "ELSE cik END"},
    'sp500_changes': {c: f"nullif(upper(trim(rtrim(trim({c}), '|'))), '')" for c in ('added_symbol', 'removed_symbol')},
    # issuer_ticker_map keeps SEC's ticker format (BRK-B) on purpose; only its CIK is padded.
    **{t: CIK for t in ('issuer_ticker_map', 'security_identity')},
    # Cboe product names -> short keys (the SPX block was renamed 'SPX + SPXW + SPXO' in 2026; spxpc.csv says 'SPX').
    # One spelling per session and source, so the silver key stays unique. Other products keep Cboe's name.
    'cboe_options_daily': {'product': "CASE WHEN product = 'SPX' OR starts_with(product, 'SPX + SPXW') THEN 'SPX' "
                                      "WHEN product = 'SUM OF ALL PRODUCTS' THEN 'TOTAL' "
                                      "WHEN product = 'INDEX OPTIONS' THEN 'INDEX' "
                                      "WHEN product = 'EQUITY OPTIONS' THEN 'EQUITY' "
                                      "WHEN product = 'EXCHANGE TRADED PRODUCTS' THEN 'ETP' "
                                      "WHEN product = 'CBOE VOLATILITY INDEX (VIX)' THEN 'VIX' ELSE product END"},
    # Ken French factor names -> short keys: 'Mkt-RF' -> 'mkt_rf', 'Mom' -> 'mom' (one spelling per name, key unique).
    'factor_returns': {'factor': "replace(lower(trim(factor)), '-', '_')"},
}
DERIVED_TABLES += ('sp500_membership',)  # sp500_gold.py, from scripts/derive.py
DERIVED_TABLES += ('lake_releases',)  # written by `lake deploy` (Lake.deploy); no silver view
# Large tables: keys must already be canonical in bronze (prices.symbol is covered by its symbol_invalid rule).
BIG_CIK_TABLES = ('financial_facts', 'sec_filings', 'insider_transactions', 'sec_entities', 'sec_filing_items',
                  'insider_owners')

# Sessions in a row of zero-volume bars from which silver.prices drops them (placeholder_run). Measured 2026-12-07:
# after runs of 5-35 bars the next traded close moves >50% in 2-4% of cases (a quiet name resuming), after 61+ bars in
# a third (another security or a restructured one); 20 sessions is twice the longest SEC trading suspension (10 days).
PLACEHOLDER_RUN = 20
# silver.prices context: zero-volume bars on consecutive trading_calendar sessions form one run; zero_volume_run is
# its length (NULL off the calendar). Only volume = 0 rows are windowed, so other rows and filters stay cheap.
CONTEXT = {'prices': Context(
    subset='t.volume = 0',
    sql="""SELECT * EXCLUDE (n, island),
  CASE WHEN n IS NOT NULL THEN count(*) OVER (PARTITION BY symbol, adjustment, feed, island) END AS zero_volume_run
FROM (SELECT z.*, c.n, c.n - row_number() OVER (PARTITION BY z.symbol, z.adjustment, z.feed ORDER BY z.trade_date) AS island
      FROM {src} AS z
      LEFT JOIN (SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS n FROM lake.main.trading_calendar) c
        USING (trade_date)
      WHERE z.volume = 0)""",
    columns={'zero_volume_run': 'BIGINT'})}

OHLC_NULL = 't.open IS NULL OR t.high IS NULL OR t.low IS NULL OR t.close IS NULL'
OUTSIDE = ('t.close > t.high * 1.0001 OR t.close < t.low * 0.9999 OR t.open > t.high * 1.0001 '
           'OR t.open < t.low * 0.9999')
# Year the accession number was assigned (0000919574-06-005011 -> 2006): SEC assigns it on submission, so a
# filing's dates can't be years after it. NULL for a malformed accession (the rule then doesn't fire).
_YY = 'try_cast(substr(t.accession_number, 12, 2) AS INTEGER)'
ACCESSION_YEAR = f'({_YY} + CASE WHEN {_YY} >= 90 THEN 1900 ELSE 2000 END)'
# SEC-issued documents (accession prefix 99999999xx: staff letters, orders, paper filings) are dated when SEC
# issues them, often years after acceptance (dozens of real rows in prod, e.g. APP ORDR, CT ORDER).
NOT_SEC_ISSUED = "left(t.accession_number, 8) <> '99999999'"
ET_DATE = "(t.ts AT TIME ZONE 'America/New_York')::DATE"
ET_TIME = "(t.ts AT TIME ZONE 'America/New_York')::TIME"

RULES = [
    *[Rule(_t, 'cik_not_canonical', 'reject', "NOT regexp_full_match(t.issuer_cik, '[0-9]{10}')")
      for _t in BIG_CIK_TABLES],
    Rule('prices', 'price_missing_or_nonpositive', 'reject', f'{OHLC_NULL} OR least(t.open, t.high, t.low, t.close) <= 0'),
    Rule('prices', 'high_below_low', 'reject', 't.high < t.low'),
    Rule('prices', 'open_close_outside_range', 'reject', OUTSIDE),
    Rule('prices', 'volume_negative', 'reject', 't.volume < 0'),
    Rule('prices', 'trade_date_out_of_range', 'reject', "t.trade_date < DATE '2016-01-01' OR t.trade_date > current_date"),
    Rule('prices', 'symbol_invalid', 'reject', f'NOT regexp_full_match(t.symbol, {TICKER})'),
    # Alpaca's placeholder bar (volume 0, OHLC = the last close) for halted, delisted or dormant symbols. A run of
    # PLACEHOLDER_RUN+ such bars on consecutive sessions is not a market (CORZ sat at $0.0751 for 265 sessions of its
    # 2023 bankruptcy): silver drops the whole run. Shorter runs (thin names, 1-5 day halts) stay, flagged.
    Rule('prices', 'placeholder_run', 'reject', f't.zero_volume_run >= {PLACEHOLDER_RUN}'),
    Rule('prices', 'volume_zero', 'flag', 't.volume = 0'),

    Rule('option_bars', 'trade_date_after_expiration', 'reject', 't.trade_date > t.expiration'),
    Rule('option_bars', 'contract_unparsed', 'reject', 't.underlying IS NULL'),
    # A low of 0 does occur (OPRA cabinet trades), so zero is a flag; negative or all-zero is corrupt.
    Rule('option_bars', 'price_missing_or_invalid', 'reject', f'{OHLC_NULL} OR least(t.open, t.high, t.low, t.close) < 0 OR t.high <= 0'),
    Rule('option_bars', 'high_below_low', 'reject', 't.high < t.low'),
    Rule('option_bars', 'open_close_outside_range', 'reject', OUTSIDE),
    Rule('option_bars', 'trade_date_out_of_range', 'reject', "t.trade_date < DATE '2024-02-01' OR t.trade_date > current_date"),
    Rule('option_bars', 'price_zero', 'flag', 'least(t.open, t.high, t.low, t.close) = 0'),

    # Minute bars. check_data.py scans these tables on sampled sessions only (SAMPLED below); session_date vs ts is
    # an error check in MINUTE_CHECKS (a load bug, not a source quirk), kept out of the silver views' per-row filter.
    Rule('option_bars_1m', 'contract_unparsed', 'reject', 't.underlying IS NULL'),
    Rule('option_bars_1m', 'price_missing_or_invalid', 'reject', f'{OHLC_NULL} OR least(t.open, t.high, t.low, t.close) < 0 OR t.high <= 0'),
    Rule('option_bars_1m', 'high_below_low', 'reject', 't.high < t.low'),
    Rule('option_bars_1m', 'open_close_outside_range', 'reject', OUTSIDE),
    Rule('option_bars_1m', 'session_after_expiration', 'reject', 't.session_date > t.expiration'),
    Rule('option_bars_1m', 'session_date_out_of_range', 'reject', "t.session_date < DATE '2024-01-18' OR t.session_date > current_date"),
    Rule('option_bars_1m', 'price_zero', 'flag', 'least(t.open, t.high, t.low, t.close) = 0'),
    # Equity/ETF options trade 09:30-16:00 ET (SPY/QQQ/IWM to 16:15); index roots also trade Cboe's overnight session.
    Rule('option_bars_1m', 'ts_outside_session', 'flag',
         f"t.underlying NOT IN {GTH} AND ({ET_TIME} < TIME '09:30' OR {ET_TIME} >= TIME '16:15')"),
    Rule('stock_bars_1m', 'price_missing_or_nonpositive', 'reject', f'{OHLC_NULL} OR least(t.open, t.high, t.low, t.close) <= 0'),
    Rule('stock_bars_1m', 'high_below_low', 'reject', 't.high < t.low'),
    Rule('stock_bars_1m', 'open_close_outside_range', 'reject', OUTSIDE),
    Rule('stock_bars_1m', 'volume_negative', 'reject', 't.volume < 0'),
    Rule('stock_bars_1m', 'symbol_invalid', 'reject', f'NOT regexp_full_match(t.symbol, {TICKER})'),
    Rule('stock_bars_1m', 'session_date_out_of_range', 'reject', "t.session_date < DATE '2024-01-01' OR t.session_date > current_date"),
    # Regular hours only (the loader drops pre/post bars): anything else is a loader regression.
    Rule('stock_bars_1m', 'outside_regular_hours', 'reject', "t.market_session IS DISTINCT FROM 'regular'"),
    Rule('stock_bars_1m', 'ts_outside_0930_1600', 'flag', f"{ET_TIME} < TIME '09:30' OR {ET_TIME} >= TIME '16:00'"),

    Rule('option_contract_observations', 'strike_or_oi_invalid', 'reject', 't.strike <= 0 OR t.open_interest < 0'),

    Rule('dividends', 'ex_date_out_of_range', 'reject',
         "t.ex_date < DATE '1900-01-01' OR t.ex_date > current_date + INTERVAL 1 YEAR"),
    Rule('dividend_events', 'amount_nonpositive', 'reject', 't.amount_per_share <= 0'),
    Rule('dividend_events', 'ex_date_over_2y_out', 'flag', 't.ex_date > current_date + INTERVAL 2 YEAR'),
    Rule('dividend_events', 'amount_over_1000', 'flag', 't.amount_per_share > 1000'),

    # Filed after the year after its accession year (a Dec 31 evening filing is dated in January) is a typo.
    Rule('financial_facts', 'filed_date_impossible', 'reject',
         f't.filed_date > current_date OR year(t.filed_date) > {ACCESSION_YEAR} + 1'),
    # Filers do tag EPS as 'pure', 'shares', 'GBP' (~1.2k of 2M facts): the value is usually right, so flag only.
    Rule('financial_facts', 'eps_unit_not_per_share', 'flag',
         "t.concept IN ('EarningsPerShareDiluted', 'EarningsPerShareBasic') AND t.unit NOT LIKE '%/shares'"),
    Rule('financial_facts', 'period_end_after_filed', 'flag', 't.period_end > t.filed_date + INTERVAL 30 DAY'),

    # Year-0016 style typos and future dates are impossible; pre-1990 grants on Form 5 are real. A transaction
    # can't follow its filing, so a date after the year after the accession year (2006 filing, 2016 or 2026
    # transaction) is a typo, whatever today's date is; the year after is allowed for late-December filings.
    # Nor can it follow the row's retrieval (closes that year of slack for rows already loaded).
    Rule('insider_transactions', 'transaction_date_impossible', 'reject',
         "t.transaction_date < DATE '1900-01-01' OR t.transaction_date > current_date + INTERVAL 1 MONTH "
         f'OR year(t.transaction_date) > {ACCESSION_YEAR} + 1 '
         'OR t.transaction_date > t.retrieved_at::DATE + INTERVAL 1 MONTH'),
    Rule('insider_transactions', 'transaction_date_before_1990', 'flag', "t.transaction_date < DATE '1990-01-01'"),
    # SEC's index dates some 2000 filings 2004-11-17; filer filings are dated within a business day or so of
    # acceptance, so a year past accepted_at or the accession year is wrong.
    Rule('sec_filings', 'filing_date_impossible', 'reject',
         f"t.filing_date > current_date OR ({NOT_SEC_ISSUED} AND (year(t.filing_date) > {ACCESSION_YEAR} + 1 "
         "OR t.filing_date > (t.accepted_at AT TIME ZONE 'America/New_York')::DATE + INTERVAL 1 YEAR))"),
    # SEC's index has placeholder 1980-01-02 dates on real filings; keep the filing, flag the date.
    Rule('sec_filings', 'filing_date_before_edgar', 'flag', "t.filing_date < DATE '1993-01-01'"),
    Rule('earnings_events', 'expected_date_over_2y_out', 'reject',
         't.expected_earnings_date > current_date + INTERVAL 2 YEAR'),
    Rule('news', 'created_at_out_of_range', 'reject',
         "t.created_at < TIMESTAMPTZ '2015-01-01' OR t.created_at > now() + INTERVAL 1 DAY"),
    Rule('treasury_yields', 'yield_out_of_range', 'reject', 't.yield_percent < -5 OR t.yield_percent > 25'),
    # Yahoo fund fees are fractions; the costliest US ETFs/ETNs run ~2-3%/yr. Above 10% is a unit or parsing error.
    Rule('fund_profiles', 'expense_ratio_out_of_range', 'flag', 't.expense_ratio < 0 OR t.expense_ratio > 0.10'),

    # Index levels (Yahoo): a missing or non-positive close is unusable, and so is a bar off the NYSE calendar (Yahoo
    # has VIX bars on 2026-05-25 and 2026-09-07; gold joins index_prices to lake.sessions). A bad open alone only
    # flags (the close is what term-structure and regime work reads). No volume_zero flag: index volume is 0 by
    # nature (VIX family, SKEW). Inside a lake.silver view, lake.x means lake.silver.x, so main tables are qualified.
    Rule('index_prices', 'close_missing_or_nonpositive', 'reject', 't.trade_date IS NULL OR t.close IS NULL OR t.close <= 0'),
    Rule('index_prices', 'trade_date_out_of_range', 'reject',
         "t.trade_date < DATE '2000-01-01' OR t.trade_date > current_date"),
    Rule('index_prices', 'not_a_session', 'reject',
         'EXISTS (SELECT 1 FROM lake.main.trading_calendar) '
         'AND NOT EXISTS (SELECT 1 FROM lake.main.trading_calendar c WHERE c.trade_date = t.trade_date)'),
    Rule('index_prices', 'high_below_low', 'reject', 't.high < t.low'),
    Rule('index_prices', 'close_outside_range', 'reject', 't.close > t.high * 1.0001 OR t.close < t.low * 0.9999'),
    Rule('index_prices', 'ohlc_missing_or_nonpositive', 'flag',
         't.open IS NULL OR t.high IS NULL OR t.low IS NULL OR least(t.open, t.high, t.low) <= 0'),
    Rule('index_prices', 'open_outside_range', 'flag', 't.open > t.high * 1.0001 OR t.open < t.low * 0.9999'),
    Rule('index_prices', 'volume_negative', 'flag', 't.volume < 0'),
    # Flags read silver (these run in check_data.py / derive.py over silver rows, never inside a view). Equity
    # indices don't move 25% in a day (worst SPX day since 2000: -12%); the VIX family does, so it is not checked.
    Rule('index_prices', 'close_jump_over_25pct', 'flag',
         "t.symbol IN ('SPX', 'NDX', 'RUT') AND abs(t.close / (SELECT p.close FROM lake.silver.index_prices p "
         'JOIN lake.main.sessions s ON p.trade_date = s.prev_session '
         'WHERE s.trade_date = t.trade_date AND p.symbol = t.symbol) - 1) > 0.25'),
    # First row after a gap: the symbol has earlier rows but none on the previous session (one row per gap).
    Rule('index_prices', 'session_gap_before', 'flag',
         't.trade_date > (SELECT min(p.trade_date) FROM lake.silver.index_prices p WHERE p.symbol = t.symbol) '
         'AND NOT EXISTS (SELECT 1 FROM lake.silver.index_prices p JOIN lake.main.sessions s '
         'ON p.trade_date = s.prev_session WHERE s.trade_date = t.trade_date AND p.symbol = t.symbol)'),

    # Cboe market statistics (stages cboe_options, cboe_pc_archive). A row off the NYSE calendar, a negative count or a
    # published volume ratio more than 0.02 from puts / calls (Cboe rounds to 2 decimals: honest rows are within 0.005)
    # is left out of silver; a total that is not calls + puts only flags.
    Rule('cboe_options_daily', 'not_a_session', 'reject',
         'EXISTS (SELECT 1 FROM lake.main.trading_calendar) '
         'AND NOT EXISTS (SELECT 1 FROM lake.main.trading_calendar c WHERE c.trade_date = t.trade_date)'),
    Rule('cboe_options_daily', 'trade_date_out_of_range', 'reject',
         "t.trade_date < DATE '2003-01-01' OR t.trade_date > (t.retrieved_at AT TIME ZONE 'America/New_York')::DATE"),
    Rule('cboe_options_daily', 'measure_unknown', 'reject', "t.measure NOT IN ('VOLUME', 'OPEN INTEREST')"),
    Rule('cboe_options_daily', 'negative_value', 'reject', 't.calls < 0 OR t.puts < 0 OR t.total < 0 OR t.pc_ratio < 0'),
    Rule('cboe_options_daily', 'ratio_inconsistent', 'reject',
         't.pc_ratio IS NOT NULL AND t.calls > 0 AND abs(t.puts / t.calls - t.pc_ratio) > 0.02'),
    Rule('cboe_options_daily', 'total_not_calls_plus_puts', 'flag', 't.total <> t.calls + t.puts'),

    # Ken French daily factor returns (stage ff_factors). French's missing-value markers and impossible values are
    # left out of silver. Alpaca's calendar lists some pre-1986 closures as sessions (1985-09-27, election days), so
    # dates are checked against it from 1986 only, where the two agree exactly; an off-calendar date only flags.
    Rule('factor_returns', 'missing_value', 'reject', 't.return_pct IN (-99.99, -999)'),
    Rule('factor_returns', 'trade_date_out_of_range', 'reject',
         "t.trade_date < DATE '1926-07-01' OR t.trade_date > (t.retrieved_at AT TIME ZONE 'America/New_York')::DATE"),
    Rule('factor_returns', 'return_implausible', 'reject', 'abs(t.return_pct) > 50'),
    Rule('factor_returns', 'rf_out_of_range', 'flag', "t.factor = 'rf' AND (t.return_pct < 0 OR t.return_pct > 0.1)"),
    Rule('factor_returns', 'not_a_session', 'flag',
         "t.trade_date >= DATE '1986-01-01' AND EXISTS (SELECT 1 FROM lake.main.trading_calendar) "
         'AND NOT EXISTS (SELECT 1 FROM lake.main.trading_calendar c WHERE c.trade_date = t.trade_date)'),

    # S&P 500 list and change history (Wikipedia, stage sp500). Each run is a full snapshot (as_of); gold reads the
    # newest. A row the walk cannot use is rejected; odd but usable values only flag. Tickers in changes are
    # normalized in silver (a stray wiki '|' as in 'ALLE |' is dropped; NORMALIZE below).
    Rule('sp500_constituents', 'symbol_missing', 'reject', "t.symbol IS NULL OR t.symbol = ''"),
    Rule('sp500_constituents', 'symbol_not_ticker', 'flag', f'NOT regexp_full_match(t.symbol, {TICKER})'),
    Rule('sp500_constituents', 'cik_malformed', 'flag', "t.cik IS NULL OR NOT regexp_full_match(t.cik, '[0-9]{10}')"),
    Rule('sp500_constituents', 'added_date_missing_or_out_of_range', 'flag',
         "t.added_date IS NULL OR t.added_date < DATE '1957-03-04' OR t.added_date > t.as_of"),
    Rule('sp500_changes', 'change_date_out_of_range', 'reject',
         "t.change_date IS NULL OR t.change_date < DATE '1957-03-04' OR t.change_date > t.as_of + INTERVAL 1 YEAR"),
    Rule('sp500_changes', 'no_ticker', 'reject', 't.added_symbol IS NULL AND t.removed_symbol IS NULL'),
    Rule('sp500_changes', 'ticker_malformed', 'flag',
         f'NOT regexp_full_match(t.added_symbol, {TICKER}) OR NOT regexp_full_match(t.removed_symbol, {TICKER})'),
    # Announced ahead of the effective date: the walk skips it until as_of reaches change_date.
    Rule('sp500_changes', 'change_after_as_of', 'flag', 't.change_date > t.as_of'),

    # OptionsDX SPX end-of-day quotes (static history, `lake optionsdx`). The vendor dates 12 non-sessions (2012-10-29/30
    # Sandy, 2018-12-05 national mourning, nine 2022 NYSE holidays) with the previous session's index close and
    # quotes that are not a 16:00 market: rejected. A crossed quote has no fill price. bid 0 is a real no-bid quote
    # (far OTM wings), so it stays with a flag; so does a side with no bid or ask (its greeks are still the vendor's).
    Rule('optionsdx_spx_eod', 'quote_date_not_a_session', 'reject',
         'EXISTS (SELECT 1 FROM lake.main.trading_calendar) '
         'AND NOT EXISTS (SELECT 1 FROM lake.main.trading_calendar c WHERE c.trade_date = t.quote_date)'),
    Rule('optionsdx_spx_eod', 'quote_date_out_of_range', 'reject',
         "t.quote_date < DATE '2005-01-01' OR t.quote_date > t.retrieved_at::DATE"),
    Rule('optionsdx_spx_eod', 'expiration_before_quote_date', 'reject', 't.expiration < t.quote_date'),
    Rule('optionsdx_spx_eod', 'strike_nonpositive', 'reject', 't.strike <= 0'),
    Rule('optionsdx_spx_eod', 'price_negative', 'reject', 't.bid < 0 OR t.ask < 0 OR t.last < 0'),
    Rule('optionsdx_spx_eod', 'quote_crossed', 'reject', 't.ask < t.bid'),
    Rule('optionsdx_spx_eod', 'bid_zero', 'flag', 't.bid = 0'),
    Rule('optionsdx_spx_eod', 'quote_missing', 'flag', 't.bid IS NULL OR t.ask IS NULL'),

    # DoltHub option_chain (`lake dolthub`): the source carries some non-session dates (2020-01-04, a Saturday;
    # 2020-01-20, MLK day): rejected, like crossed or negative quotes. bid 0 is a real no-bid quote: flag.
    Rule('dolthub_option_chain', 'quote_date_not_a_session', 'reject',
         'EXISTS (SELECT 1 FROM lake.main.trading_calendar) '
         'AND NOT EXISTS (SELECT 1 FROM lake.main.trading_calendar c WHERE c.trade_date = t.quote_date)'),
    Rule('dolthub_option_chain', 'quote_date_out_of_range', 'reject',
         "t.quote_date < DATE '2005-01-01' OR t.quote_date > t.retrieved_at::DATE"),
    Rule('dolthub_option_chain', 'expiration_before_quote_date', 'reject', 't.expiration < t.quote_date'),
    Rule('dolthub_option_chain', 'call_put_unknown', 'reject', "t.call_put NOT IN ('Call', 'Put')"),
    Rule('dolthub_option_chain', 'strike_nonpositive', 'reject', 't.strike <= 0'),
    Rule('dolthub_option_chain', 'price_negative', 'reject', 't.bid < 0 OR t.ask < 0'),
    Rule('dolthub_option_chain', 'quote_crossed', 'reject', 't.ask < t.bid'),
    Rule('dolthub_option_chain', 'bid_zero', 'flag', 't.bid = 0'),
    Rule('dolthub_option_chain', 'quote_missing', 'flag', 't.bid IS NULL OR t.ask IS NULL'),

    Rule('macro_events', 'event_type_unknown', 'reject', "t.event_type NOT IN ('FOMC', 'CPI', 'NFP')"),
    Rule('macro_events', 'event_date_out_of_range', 'reject',
         "t.event_date < DATE '1990-01-01' OR t.event_date > current_date + INTERVAL 2 YEAR"),
    Rule('macro_events', 'event_time_malformed', 'reject',
         "t.event_time_et IS NOT NULL AND NOT regexp_full_match(t.event_time_et, '([01][0-9]|2[0-3]):[0-5][0-9]')"),
    Rule('macro_events', 'event_on_weekend', 'flag', 'dayofweek(t.event_date) IN (0, 6)'),
]
for _t in ('silver.events_alpaca', 'silver.events_yfinance'):
    RULES += [
        Rule(_t, 'event_type_unknown', 'reject', f't.event_type IS NULL OR t.event_type NOT IN {sql_in(EVENT_TYPES)}'),
        # Alpaca also uses CUSIPs, ISINs and X_DELISTED as symbols: real ids, so they stay with a flag.
        Rule(_t, 'symbol_invalid', 'reject', "t.symbol IS NULL OR NOT regexp_full_match(t.symbol, '[A-Z0-9][A-Z0-9._-]{0,19}')"),
        Rule(_t, 'ex_date_invalid', 'reject',
             "t.ex_date IS NULL OR t.ex_date < DATE '1900-01-01' OR t.ex_date > current_date + INTERVAL 1 YEAR"),
        Rule(_t, 'share_ratio_invalid', 'reject', 't.share_ratio <= 0 OR t.share_ratio > 10000'),
        Rule(_t, 'cash_amount_invalid', 'reject',
             f't.event_type IN {sql_in(CASH_TYPES)} AND (t.cash_amount IS NULL OR t.cash_amount <= 0)'),
        Rule(_t, 'currency_invalid', 'reject', "t.currency IS NOT NULL AND NOT regexp_full_match(t.currency, '[A-Z]{3}')"),
        Rule(_t, 'symbol_not_ticker', 'flag', f'NOT regexp_full_match(t.symbol, {TICKER})'),
        Rule(_t, 'cash_amount_over_1000', 'flag', 't.cash_amount > 1000'),
        Rule(_t, 'ex_date_far_from_process_date', 'flag', 'abs(t.ex_date - t.process_date) > 30'),
        Rule(_t, 'currency_not_usd', 'flag', "t.currency <> 'USD'"),
    ]

# Rows whose retrieved_at is before the session close (early closes from the calendar) + 15 min, in ET.
_CLOSE_JOIN = """LEFT JOIN lake.trading_calendar c USING (trade_date)
    WHERE {a}.retrieved_at < ({a}.trade_date + coalesce(c.close_time, '16:00')::TIME + INTERVAL 15 MINUTE)
                             AT TIME ZONE 'America/New_York'"""

# A security_master row (alias m) that should have prices under its own ticker. Alpaca files a renamed company's
# history under renamed_to, so a plain rename is not a gap (SQ's bars are under XYZ; ticker_history maps it).
# It is when renamed_to has no prices either (bankruptcy renames to an OTC 'Q' ticker: VTNR -> VTNRQ), or when
# another company took the ticker after the rename: option bars under it more than 30 days after renamed_on
# (CTRA: Contura -> AMR in 2021, then Coterra). Used by the check below and scripts/seed_delisted_prices.py.
NEEDS_OWN_PRICES = """(m.renamed_to IS NULL
    OR NOT EXISTS (SELECT 1 FROM lake.security_master n WHERE n.symbol = m.renamed_to AND n.price_days > 0)
    OR EXISTS (SELECT 1 FROM lake.silver.option_bars o
               WHERE o.underlying = m.option_root AND o.trade_date > m.renamed_on + 30))"""

# Cross-table checks (name, severity, SQL selecting the offending rows), run by scripts/check_data.py only.
LAKE_CHECKS = [
    # Completeness: SPY trades every session, so a missing SPY bar means a gap in the prices load.
    ('prices: SPY missing on a trading day (2016..last session)', 'error',
     """SELECT c.trade_date FROM lake.trading_calendar c
         LEFT JOIN (SELECT trade_date FROM lake.prices WHERE symbol = 'SPY' AND adjustment = 'raw') p USING (trade_date)
         WHERE c.trade_date BETWEEN DATE '2016-01-04' AND (SELECT max(trade_date) FROM lake.prices) AND p.trade_date IS NULL"""),
    ('prices: bar on a non-trading day', 'error',
     f"""SELECT p.symbol, p.trade_date FROM lake.prices p ANTI JOIN lake.trading_calendar c USING (trade_date)
        WHERE {HAS_CALENDAR}"""),
    ('option_bars: bar on a non-trading day', 'error',
     f"""SELECT o.contract, o.trade_date, o.close FROM lake.option_bars o ANTI JOIN lake.trading_calendar c USING (trade_date)
        WHERE coalesce(o.underlying, '') NOT IN {GTH} AND {HAS_CALENDAR}"""),
    # Cboe's overnight (GTH) session for these roots trades Sunday evenings and holidays; Alpaca dates those
    # bars by the calendar day, though they belong to the next session.
    ('option_bars: index-root bar on a non-trading day (Cboe overnight session)', 'warn',
     f"""SELECT o.underlying, o.trade_date, count(*) AS bars FROM lake.option_bars o
        ANTI JOIN lake.trading_calendar c USING (trade_date)
        WHERE o.underlying IN {GTH} AND {HAS_CALENDAR} GROUP BY ALL"""),
    # A daily bar fetched before its session closed (+15 min) is partial; coverage would keep it forever.
    ('prices: bar retrieved before its session was final', 'error',
     f"SELECT p.symbol, p.trade_date, p.retrieved_at FROM lake.prices p {_CLOSE_JOIN.format(a='p')}"),
    ('option_bars: bar retrieved before its session was final', 'error',
     f"SELECT o.contract, o.trade_date, o.retrieved_at FROM lake.option_bars o {_CLOSE_JOIN.format(a='o')}"),
    # Yahoo's dividend history is split-adjusted; Alpaca's dividend_events are as declared.
    ('dividends: yfinance amount < 0.9 x the declared ordinary dividend (split-adjusted)', 'warn',
     """SELECT d.symbol, d.ex_date, d.amount, e.amount_per_share FROM lake.dividends d
        JOIN (SELECT symbol, ex_date, max(amount_per_share) AS amount_per_share FROM lake.dividend_events
              WHERE dividend_type = 'ordinary' GROUP BY ALL) e USING (symbol, ex_date)
        WHERE d.source = 'yfinance' AND d.amount < 0.9 * e.amount_per_share"""),
    ('dividend_events: same (symbol, ex_date, amount) under different event_ids', 'warn',
     """SELECT symbol, ex_date, amount_per_share, count(DISTINCT event_id) AS events FROM lake.dividend_events
        GROUP BY ALL HAVING count(DISTINCT event_id) > 1"""),
    ('silver.events_alpaca: same (symbol, ex_date, cash_amount) dividend under different source_ids', 'warn',
     f"""SELECT symbol, ex_date, cash_amount, count(DISTINCT source_id) AS events FROM lake.silver.events_alpaca
        WHERE event_type IN {sql_in(CASH_TYPES)} GROUP BY ALL HAVING count(DISTINCT source_id) > 1"""),
    # Survivorship: options on underlyings whose stock bars were never loaded. security_master maps OCC roots
    # to tickers (BRKB -> BRK.B) and leaves out index and adjusted roots. Fix: scripts/seed_delisted_prices.py.
    ('option_bars: underlying with no rows in prices', 'warn',
     f"""SELECT symbol, option_root, option_bar_count, alpaca_status, renamed_to FROM lake.security_master m
        WHERE option_bar_count > 0 AND price_days = 0 AND {NEEDS_OWN_PRICES}"""),
    # Incremental gold (activity.py) holds exactly the silver keys after a derive run. Rows that arrived after the
    # run, or left silver since (a new reject rule), show here until the next one; anything persistent is a bug.
    ('insider_activity: key not in silver.insider_transactions (non-derivative)', 'warn',
     """SELECT g.accession_number, g.transaction_index, g.derived_at FROM lake.insider_activity g
        ANTI JOIN (SELECT accession_number, transaction_index FROM lake.silver.insider_transactions
                   WHERE security_kind = 'non_derivative') s USING (accession_number, transaction_index)"""),
    ('insider_activity: silver non-derivative line not classified yet', 'warn',
     """SELECT s.accession_number, s.transaction_index, s.retrieved_at FROM lake.silver.insider_transactions s
        ANTI JOIN lake.insider_activity g USING (accession_number, transaction_index)
        WHERE s.security_kind = 'non_derivative' AND EXISTS (SELECT 1 FROM lake.insider_activity)"""),
    # insider_bulk / insider_filings load a filing's transactions and its owners in one job: a transaction filing
    # with no owner row came from code before insider_owners existed (`lake seed insider_bulk --reload`) or a
    # REPORTINGOWNER.tsv row without an owner CIK. Last 400 days only (the reload covers older quarters).
    ('insider_owners: transaction filing without an owner row (last 400 days)', 'warn',
     """SELECT DISTINCT t.issuer_cik, t.accession_number, t.retrieved_at FROM lake.insider_transactions t
        ANTI JOIN lake.insider_owners o USING (accession_number)
        WHERE t.transaction_date >= current_date - 400 AND EXISTS (SELECT 1 FROM lake.insider_owners)"""),
    ('analyst_actions: key not in silver.analyst_rating_changes', 'warn',
     """SELECT symbol, graded_at, firm FROM lake.analyst_actions
        ANTI JOIN lake.silver.analyst_rating_changes USING (symbol, graded_at, firm)"""),
    ('analyst_actions: silver rating change not classified yet', 'warn',
     """SELECT symbol, graded_at, firm, retrieved_at FROM lake.silver.analyst_rating_changes
        ANTI JOIN lake.analyst_actions USING (symbol, graded_at, firm)
        WHERE EXISTS (SELECT 1 FROM lake.analyst_actions)"""),
    # cik_lineage.py: a predecessor is a CIK that left the market. One back in SEC's ticker map, or one CIK claimed as
    # the primary predecessor of two successors, means a wrong link: suppress it in overrides/cik_lineage.csv.
    ('cik_lineage: predecessor has a ticker in SEC\'s current map', 'warn',
     """SELECT l.successor_cik, l.predecessor_cik, l.symbols, m.ticker FROM lake.cik_lineage l
        JOIN lake.silver.issuer_ticker_map m ON m.issuer_cik = l.predecessor_cik
        WHERE l.status = 'active' AND l.method = 'sec_succession'"""),
    ('cik_lineage: CIK is the primary predecessor of two successors', 'warn',
     """SELECT predecessor_cik, list(successor_cik ORDER BY successor_cik) AS successors FROM lake.cik_lineage
        WHERE status = 'active' AND is_primary AND hops = 1 GROUP BY 1 HAVING count(*) > 1"""),
]

# Minute tables (~1.4B option rows, ~1.4B stock rows) are too big for a full scan per check run. check_data.py runs
# their rules and MINUTE_CHECKS on a few sessions only: {sessions} becomes DATE literals (the newest loaded session
# plus random ones from the loaded range, read from file stats; see check_data.minute_sessions). Filtering the
# partition column session_date with literals prunes every other month's files.
SAMPLED = {t: 't.session_date IN ({sessions})'
           for t in ('option_bars_1m', 'stock_bars_1m', 'option_intraday_daily', 'stock_bars_1h')}
_ROLLUP = """WITH m AS (SELECT {id}, session_date, sum(volume) AS volume, max(high) AS high, min(low) AS low, count(*) AS bars
                FROM lake.silver.{table} WHERE session_date IN ({{sessions}}) {where} GROUP BY ALL),
     d AS (SELECT {id}, {day} AS session_date, volume, high, low FROM lake.silver.{daily}
           WHERE {day} IN ({{sessions}}) {dwhere})"""
# Minute rows per key on the sampled sessions, as minute_gold.py summarizes them (options: regular session =
# [open, close + 15 min) of lake.sessions; stocks: the minute table holds regular hours only).
_OPT_REG = 'o.ts >= c.open_at AND o.ts < c.close_at + INTERVAL 15 MINUTE'
_OPT_DAY = f"""WITH m AS (
  SELECT o.contract, o.session_date, count(*) AS minutes, sum(o.volume) AS volume, max(o.retrieved_at) AS arrived,
    count(*) FILTER (WHERE {_OPT_REG}) AS reg_minutes, max(o.high) FILTER (WHERE {_OPT_REG}) AS reg_high,
    min(o.low) FILTER (WHERE {_OPT_REG}) AS reg_low
  FROM lake.silver.option_bars_1m o JOIN lake.sessions c ON c.trade_date = o.session_date
  WHERE o.session_date IN ({{sessions}}) GROUP BY ALL)"""
_STK_DAY = """WITH m AS (
  SELECT symbol, session_date, count(*) AS minutes, sum(volume) AS volume, max(high) AS high, min(low) AS low,
    max(retrieved_at) AS arrived
  FROM lake.silver.stock_bars_1m WHERE session_date IN ({sessions}) GROUP BY ALL)"""
MINUTE_CHECKS = [
    ('option_bars_1m: session_date is not the ET date of ts (load bug)', 'error',
     f"SELECT contract, ts, session_date FROM lake.option_bars_1m t WHERE session_date IN ({{sessions}}) AND session_date <> {ET_DATE}"),
    ('stock_bars_1m: session_date is not the ET date of ts (load bug)', 'error',
     f"SELECT symbol, ts, session_date FROM lake.stock_bars_1m t WHERE session_date IN ({{sessions}}) AND session_date <> {ET_DATE}"),
    ('option_bars_1m: duplicate (contract, ts) on sampled sessions', 'error',
     'SELECT contract, ts, count(*) AS n FROM lake.option_bars_1m WHERE session_date IN ({sessions}) GROUP BY ALL HAVING count(*) > 1'),
    ('stock_bars_1m: duplicate (symbol, ts) on sampled sessions', 'error',
     'SELECT symbol, ts, count(*) AS n FROM lake.stock_bars_1m WHERE session_date IN ({sessions}) GROUP BY ALL HAVING count(*) > 1'),
    # Rolled up per contract-day the minute bars must match the daily bar: same volume (1% or 1 contract slack),
    # high/low inside the daily range. A shortfall means a lost page; no daily bar at all means a bad session_date.
    ('option_bars_1m: minute rollup disagrees with option_bars (volume, high/low)', 'warn',
     _ROLLUP.format(id='contract', table='option_bars_1m', where='', daily='option_bars', day='trade_date', dwhere='')
     + """ SELECT m.*, d.volume AS day_volume, d.high AS day_high, d.low AS day_low FROM m LEFT JOIN d USING (contract, session_date)
        WHERE d.volume IS NULL OR abs(m.volume - d.volume) > greatest(1, 0.01 * d.volume)
           OR m.high > d.high * 1.0001 OR m.low < d.low * 0.9999"""),
    # Contract-days with a daily bar but no minute bars, among the underlyings loaded for that session (so a month
    # still being backfilled does not count). Expected 0; a few can appear while a session is half loaded.
    ('option_bars_1m: daily option bar with no minute bars (loaded underlyings)', 'warn',
     """SELECT d.contract, d.trade_date, d.volume FROM lake.silver.option_bars d
        WHERE d.trade_date IN ({sessions})
          AND (d.underlying, d.trade_date) IN (SELECT DISTINCT underlying, session_date FROM lake.option_bars_1m
                                               WHERE session_date IN ({sessions}))
          AND NOT EXISTS (SELECT 1 FROM lake.option_bars_1m m WHERE m.session_date IN ({sessions})
                          AND m.contract = d.contract AND m.session_date = d.trade_date)"""),
    # Stocks: minute bars are regular hours only. The daily SIP bar's high/low are the regular session's (2025-03 pilot:
    # 0 regular minutes outside), but its volume also counts extended hours and trades the minute bars leave out, so
    # the minute volume may be well under the daily; above it is wrong.
    ('stock_bars_1m: minute rollup disagrees with prices (volume above daily, high/low outside)', 'warn',
     f"""WITH m AS (SELECT symbol, session_date, sum(volume) AS volume, max(high) AS high, min(low) AS low, count(*) AS bars
                FROM lake.silver.stock_bars_1m WHERE session_date IN ({{sessions}}) GROUP BY ALL),
          d AS (SELECT symbol, trade_date AS session_date, volume, high, low FROM lake.silver.prices
                WHERE trade_date IN ({{sessions}}) AND {RAW_SIP})
        SELECT m.*, d.volume AS day_volume, d.high AS day_high, d.low AS day_low FROM m LEFT JOIN d USING (symbol, session_date)
        WHERE d.volume IS NULL OR m.volume > d.volume * 1.001
           OR m.high > d.high * 1.0001 OR m.low < d.low * 0.9999"""),
    # Gold summaries of the minute bars (minute_gold.py), re-derived from the minutes on the sampled sessions. Minutes
    # that arrived after the last derive run are not summarized yet, so a missing key counts only when its minutes
    # arrived over 26 h ago (a daily derive has run since), and a disagreement only when the stored
    # source_max_retrieved_at still equals the minutes' newest retrieved_at (nothing re-loaded since).
    ('option_intraday_daily: duplicate (contract, session_date) on sampled sessions', 'error',
     """SELECT contract, session_date, count(*) AS n FROM lake.option_intraday_daily WHERE session_date IN ({sessions})
        GROUP BY ALL HAVING count(*) > 1"""),
    ('option_intraday_daily: contract-day with regular-hours minute bars not summarized (arrived over 26 h ago)', 'warn',
     _OPT_DAY + """ SELECT m.contract, m.session_date, m.reg_minutes, m.arrived FROM m
        WHERE m.reg_minutes > 0 AND m.arrived < now() - INTERVAL 26 HOUR
          AND NOT EXISTS (SELECT 1 FROM lake.option_intraday_daily g WHERE g.session_date IN ({sessions})
                          AND g.contract = m.contract AND g.session_date = m.session_date)"""),
    ('option_intraday_daily: row disagrees with its minute bars (volume, minutes, 30-min buckets, OHLC) or has none', 'warn',
     _OPT_DAY + """ SELECT g.contract, g.session_date, g.volume, g.pre_volume + g.post_volume AS ext_volume,
          m.volume AS minute_volume, g.minutes_traded, m.reg_minutes
        FROM lake.option_intraday_daily g LEFT JOIN m USING (contract, session_date)
        WHERE g.session_date IN ({sessions}) AND (m.contract IS NULL OR (g.source_max_retrieved_at = m.arrived AND (
          g.volume + g.pre_volume + g.post_volume <> m.volume OR g.minutes_traded <> m.reg_minutes
          OR g.minutes_traded + g.pre_minutes + g.post_minutes <> m.minutes
          OR len(g.volume_30m) <> 13 OR list_sum(g.volume_30m) <> g.volume
          OR g.high <> m.reg_high OR g.low <> m.reg_low OR g.open NOT BETWEEN g.low AND g.high
          OR g.close NOT BETWEEN g.low AND g.high OR g.high_et NOT BETWEEN g.first_trade_et AND g.last_trade_et)))"""),
    ('stock_bars_1h: duplicate (symbol, bar_start) on sampled sessions', 'error',
     """SELECT symbol, bar_start, count(*) AS n FROM lake.stock_bars_1h WHERE session_date IN ({sessions})
        GROUP BY ALL HAVING count(*) > 1"""),
    # Session-aligned: every bar starts at the open + whole hours (:30 ET), lasts at most an hour, ends by the close.
    ('stock_bars_1h: bar not aligned to its session (start not open + whole hours, or past the close)', 'error',
     """SELECT g.symbol, g.bar_start, g.bar_end FROM lake.stock_bars_1h g JOIN lake.sessions c ON c.trade_date = g.session_date
        WHERE g.session_date IN ({sessions}) AND (epoch(g.bar_start - c.open_at) % 3600 <> 0 OR g.bar_start < c.open_at
          OR g.bar_end > c.close_at OR g.bar_end <= g.bar_start OR g.bar_end - g.bar_start > INTERVAL 1 HOUR)"""),
    ('stock_bars_1h: symbol-day with minute bars not summarized (arrived over 26 h ago)', 'warn',
     _STK_DAY + """ SELECT m.symbol, m.session_date, m.minutes, m.arrived FROM m
        WHERE m.arrived < now() - INTERVAL 26 HOUR
          AND NOT EXISTS (SELECT 1 FROM lake.stock_bars_1h g WHERE g.session_date IN ({sessions})
                          AND g.symbol = m.symbol AND g.session_date = m.session_date)"""),
    ('stock_bars_1h: hours disagree with their minute bars (volume, minutes, high/low) or have none', 'warn',
     _STK_DAY + """, g AS (SELECT symbol, session_date, sum(volume) AS volume, sum(minutes_traded) AS minutes,
                          max(high) AS high, min(low) AS low, max(source_max_retrieved_at) AS arrived
                   FROM lake.stock_bars_1h WHERE session_date IN ({sessions}) GROUP BY ALL)
        SELECT g.*, m.volume AS minute_volume, m.minutes AS minute_rows FROM g LEFT JOIN m USING (symbol, session_date)
        WHERE m.symbol IS NULL OR (g.arrived = m.arrived AND (g.volume <> m.volume OR g.minutes <> m.minutes
          OR g.high <> m.high OR g.low <> m.low))"""),
]

# Freshness: one error check per scheduled table, failing when its newest row is too old, i.e. its stage stopped
# (2026-11-07..28 treasury, actions, SEC, Yahoo and the minute bars stalled while check_data passed). table ->
# (column, basis, max_lag):
#   'sessions'  fails when more than max_lag sessions (lake.sessions) after max(column) are final. The last final
#               session is the newest one whose 20:15 ET has passed (coverage.last_final_session). A *_at column
#               (a load time) counts from its ET date, so a run that loads nothing new (a holiday) costs nothing.
#   'days'      fails when max(column) is more than max_lag days before now().
# Lags pass the normal schedule at any hour (weekends, holidays, half days, Treasury's bond-market holidays) and
# fire once two runs in a row are missed (weekly tables: one Saturday). check_data.py runs them in --quick.
FRESHNESS = {
    # morning.sh, weekdays 09:05 ET: the previous session's bars, then derive.py / build_iv_daily.py on them.
    # 0 behind after the run, 1 from 20:15 ET until the next one.
    **{t: ('trade_date', 'sessions', 1) for t in ('prices', 'option_bars', 'index_prices', 'iv_daily',
                                                  'option_greeks_daily', 'market_breadth_daily', 'spy_skew_daily',
                                                  'implied_correlation_daily', 'option_volume_daily')},
    'news_mentions_daily': ('session_date', 'sessions', 1),
    # build_gold.py --tables holdings_option_candidates, after option_greeks_daily: a snapshot as of its newest session.
    'holdings_option_candidates': ('as_of_date', 'sessions', 1),
    # derive.py (earnings_move.py): one row per earnings release; releases arrive with SEC's filing-item files, up to
    # ~a week late, and no 5-day span since 2024-02 lacked one. 14 days = the releases or the build stopped.
    'earnings_move': ('reaction_session', 'days', 14),
    # No curve on bond-market holidays when NYSE is open (Columbus, Veterans Day): 2 behind the evening after one.
    'treasury_yields': ('rate_date', 'sessions', 2),
    # morning.sh fetches the previous session's Cboe statistics; 2 allows one late publication (that session fails the
    # job and is fetched again the next morning).
    'cboe_options_daily': ('trade_date', 'sessions', 2),
    # morning.sh load times (option_contract_observations: the full morning listing only, see FRESHNESS_NEWEST).
    # 0 while one run in two loads; corporate_events is rebuilt by every derive.py run.
    'option_contract_observations': ('observed_at', 'sessions', 0),
    'news': ('retrieved_at', 'sessions', 0),
    'actions': ('retrieved_at', 'sessions', 0),
    'trading_calendar': ('retrieved_at', 'sessions', 0),
    'corporate_events': ('derived_at', 'sessions', 0),
    # option_snapshots.sh, weekdays 15:30 ET: that session's quotes (0 behind at any hour).
    'options_eod': ('session_date', 'sessions', 1),
    # nightly.sh, weekdays 21:30 ET: that session's minute bars, then their gold summaries. 1 behind until it runs.
    **{t: ('session_date', 'sessions', 1) for t in ('option_bars_1m', 'stock_bars_1m', 'option_intraday_daily',
                                                    'stock_bars_1h')},
    # weekly.sh, Saturday 06:00 ET (Yahoo stages finish up to a day later): every row restamped. Over 9 days =
    # a missed Saturday, seen on Monday or Tuesday.
    **{t: ('retrieved_at', 'days', 9) for t in ('securities', 'security_identity', 'issuer_ticker_map',
                                                'sec_entities', 'financial_facts', 'sec_filings', 'sec_filing_items',
                                                'profiles',
                                                'dividends', 'yahoo_actions', 'analyst_rating_changes')},
    **{t: ('observed_at', 'days', 9) for t in ('earnings_events', 'analyst_consensus', 'top_holders',
                                               'holder_breakdown', 'fund_profiles')},
    # insider_bulk loads SEC's Form 345 data set for a quarter after it ends (weekly.sh seeds new files), so the
    # newest transaction_date sits near the last published quarter's end. 137 days = a 92-day quarter + 45 days for
    # SEC to publish the next one: it fails 45 days after a quarter ends if that quarter's set never loaded
    # (2027-02-14 for Q4 2026). insider_filings rows (per-filing XML) can only make it fresher.
    'insider_transactions': ('transaction_date', 'days', 137),
    # weekly.sh, Saturday: the Wikipedia S&P 500 snapshot (one run loads both). Over 10 days = a missed Saturday.
    **{t: ('retrieved_at', 'days', 10) for t in ('sp500_constituents', 'sp500_changes')},
    # weekly.sh, Saturday: Ken French's factor file, reloaded whole each run (every row gets a new retrieved_at), so
    # like sp500 this checks the load, not the data date: the file's newest date lags CRSP by ~2 months (2026-09-30
    # on 2026-12-06) and moves about monthly, which a trade_date check would only catch after months.
    'factor_returns': ('retrieved_at', 'days', 10),
}
# Not here on purpose: optionsdx_spx_eod is static vendor history (2010-2023) loaded by hand with `lake optionsdx`;
# no job refreshes it, so a staleness check would only ever fail.
# Same for dolthub_option_chain (`lake dolthub`, by hand) until a job refreshes it.
# Big tables: the newest value comes from the catalog's per-file max (DuckLake file column stats), not a scan.
# Small inserts kept inlined in the catalog are not counted; these tables only take big loads.
FRESHNESS_FROM_CATALOG = ('option_bars', 'option_bars_1m', 'stock_bars_1m', 'option_intraday_daily', 'stock_bars_1h',
                          'financial_facts', 'sec_filings', 'option_greeks_daily')
# The newest value where it isn't max(column): option_snapshots.sh also appends a few thousand observations at
# 15:30, which would hide a failed morning option_contracts (~2M contracts per observed_at).
FRESHNESS_NEWEST = {
    # transaction_date as filed: ~67 rows lie in the future (years like 2047), so cap it at today.
    'insider_transactions': '(SELECT max(transaction_date) FROM lake.insider_transactions WHERE transaction_date <= current_date)',
    'option_contract_observations': """(SELECT max(observed_at) FROM (SELECT observed_at
        FROM lake.option_contract_observations GROUP BY 1 HAVING count(*) >= 100000))"""}
_LAST_FINAL = ("(SELECT max(trade_date) FROM lake.sessions "
               "WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now())")
_FILE_MAX = _kit.file_max_template('lake')


def freshness_check(table: str, column: str, basis: str, max_lag: int):
    """(name, 'error', SQL) for one FRESHNESS entry (lakekit.contracts.freshness_check over lake.sessions). The SQL
    returns one row (newest value, last final session, sessions behind / age) when the table is stale, or empty; an
    empty table is stale."""
    return _kit.freshness_check(table, column, basis, max_lag, alias='lake', newest=FRESHNESS_NEWEST.get(table),
                                from_catalog=table in FRESHNESS_FROM_CATALOG, last_final=_LAST_FINAL)


FRESHNESS_CHECKS = [freshness_check(t, *spec) for t, spec in FRESHNESS.items()]


# The generator (lakekit.contracts.Silver) renders the silver SQL from the registries above; built per call so it
# always reads the live RULES / NORMALIZE / TABLES.
_NORMALIZED_NOTE = ' normalized (symbols trimmed and upper case, CIKs zero-padded to 10 digits)'
_QUARANTINE_DOC = ('Bronze rows that break a reject rule in contracts.py, and so are left out of their lake.silver view: '
                   'one row per (row, broken rule). Always current (a view over bronze, nothing is deleted). Every query '
                   'scans each bronze table with rules (option_bars ~183M rows), so filter on table_name. For counts per '
                   '(table, rule), read lake.quarantine_summary (rewritten by every derive.py run; option_bars and '
                   'financial_facts left out).')


def _tables():
    from stock_lake.core.lake import TABLES  # lazy: lake imports nothing from here, but keep the old load order
    return TABLES


def _docs():
    from stock_lake.core.lake_docs import COLUMN_DOCS, TABLE_DOCS
    return TABLE_DOCS, COLUMN_DOCS


def silver():
    """lakekit.contracts.Silver over the markets registries (alias lake)."""
    return _kit.Silver(_tables(), RULES, NORMALIZE, DERIVED_TABLES, alias='lake', docs=_docs,
                       normalized_note=_NORMALIZED_NOTE, quarantine_doc=_QUARANTINE_DOC, rules_ref='contracts.RULES',
                       context=CONTEXT)


def rules(table: str, action: str = 'reject'):
    return silver().rules(table, action)


def columns(table: str):
    return silver().columns(table)


def bronze_tables():
    """Tables that get a silver view: every lake.main table in lake.TABLES that a pipeline stage writes."""
    return silver().bronze_tables()


qualified_main = _kit.Silver.qualified_main


def source_sql(table: str):
    """FROM item (alias t) of the table's rows as silver sees them: bronze with NORMALIZE applied in place."""
    return silver().source_sql(table)


def any_broken(table: str):
    """SQL predicate over alias t: the row breaks at least one reject rule (NULL counts as not broken)."""
    return silver().any_broken(table)


def broken_rules(table: str):
    """SQL list expression over alias t: the names of the reject rules the row breaks (empty when clean)."""
    return silver().broken_rules(table)


def row_key(table: str):
    """SQL over alias t: the natural key values joined with '|'."""
    return silver().row_key(table)


def silver_sql(table: str):
    """SELECT of the silver rows of a bronze table: normalized, reject-rule rows left out."""
    return silver().silver_sql(table)


def quarantine_sql():
    """UNION ALL, one bronze scan per table with reject rules: (table_name, rule, row_key, row_json) per broken rule."""
    return silver().quarantine_sql()


def silver_views():
    """VIEWS-style specs for lake.silver: one view per bronze table, then silver.quarantine (dict order)."""
    return silver().views()
