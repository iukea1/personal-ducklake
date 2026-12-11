"""Views over the lake tables: cleaned, point-in-time-safe shapes for analysis and backtests.

Each entry is {'doc': what it is and when to use it, 'columns': {column: meaning}, 'sql': SELECT}.
Lake._setup() creates them in this order (later views read earlier ones) and stores doc + columns as the
view's comment, plus a hash of the SQL. A view is re-created only when that hash changes, so editing the
SQL here is all it takes. DuckLake keeps no comments on view columns, so they live in the view comment.
"""

from __future__ import annotations

from lakekit import views as _kit_views
from stock_lake.core import sqlparts
from stock_lake.core.sqlparts import CLASS_ROOT_MAP, LATER_EVENTS, OCC_ROOT, RAW_SIP, SEGMENT_GAP_DAYS

# Shared fragments live in sqlparts.py; these render them for the views below.
INDEX_ROOTS = sqlparts.sql_in(sqlparts.INDEX_ROOTS)  # Cboe index option roots: no stock bars exist for these
# option_bars_clean.ticker of an index root (SPXW -> SPX), laid out as the view always had it
INDEX_TICKER = sqlparts.index_ticker_case('o.underlying', 'o.underlying', per_line=3, indent=' ' * 45)
# Index roots with Cboe's overnight session: their bars dated Sundays/holidays share a session with the next bar.
GTH_ROOTS = sqlparts.sql_in(sqlparts.GTH_ROOTS)
GTH_TICKER = sqlparts.index_ticker_case('g.root', 'g.root', per_line=3, indent=' ' * 22)
SEC_TICKER = sqlparts.sec_ticker('ticker')
PERIODIC_ANY = sqlparts.sql_in(sqlparts.PERIODIC_FORMS_WITH_AMENDMENTS)
# Symbols Alpaca's bars endpoint accepts (CUSIP-like placeholders such as 929CNT012 get a 400).
STOCK_SYMBOL = r'^[A-Z]{1,6}(\.[A-Z]{1,3})?$'
ET = "'America/New_York'"

VIEWS = {
  'sessions': {
    'doc': ('Trading sessions (NYSE/Nasdaq) from lake.trading_calendar, 1970 to ~3 years out, with navigation '
            'helpers. Use it to step between sessions (prev_session/next_session), to count trading days '
            '(difference of session_index), to turn instants into sessions (open_at/close_at are UTC instants), '
            'and to find monthly option expiries. A date that is not in this view was not a trading day.'),
    'columns': {
      'trade_date': 'Session date (US/Eastern). Unique.',
      'session_index': 'Sequential session number from 1970; trading days between A and B = index(B) - index(A).',
      'prev_session': 'Previous session date; NULL for the first row.',
      'next_session': 'Next session date; NULL for the last row.',
      'open_at': 'Regular-session open as a TIMESTAMPTZ (09:30 ET).',
      'close_at': 'Regular-session close as a TIMESTAMPTZ (16:00 ET, 13:00 ET on early closes).',
      'open_time': "Regular open, ET 'HH:MM'.",
      'close_time': "Regular close, ET 'HH:MM' ('13:00' on early closes).",
      'early_close': 'True on shortened sessions (day before Independence Day, Black Friday, Christmas Eve).',
      'session_open': "Extended-hours start, ET 'HH:MM' ('04:00').",
      'session_close': "Extended-hours end, ET 'HH:MM' ('20:00'; '17:00' on early closes).",
      'settlement_date': 'Settlement date for trades on trade_date (T+n per the era).',
      'is_week_end': 'Last session of its ISO week.',
      'is_month_end': 'Last session of its calendar month.',
      'is_monthly_expiry': ('Standard monthly equity-option expiry: the third Friday of the month, or the session '
                            'before it when that Friday is a holiday.'),
    },
    'sql': f'''
      WITH c AS (
        SELECT *, row_number() OVER (ORDER BY trade_date) AS session_index,
          lag(trade_date) OVER (ORDER BY trade_date) AS prev_session,
          lead(trade_date) OVER (ORDER BY trade_date) AS next_session,
          -- third Friday of the month (dayofweek: Sunday = 0, Friday = 5)
          date_trunc('month', trade_date)::DATE
            + CAST((5 - dayofweek(date_trunc('month', trade_date)) + 7) % 7 + 14 AS INTEGER) AS third_friday
        FROM lake.silver.trading_calendar)
      SELECT trade_date, session_index, prev_session, next_session,
        (trade_date + open_time::TIME) AT TIME ZONE {ET} AS open_at,
        (trade_date + close_time::TIME) AT TIME ZONE {ET} AS close_at,
        open_time, close_time, early_close, session_open, session_close, settlement_date,
        next_session IS NULL OR yearweek(next_session) <> yearweek(trade_date) AS is_week_end,
        next_session IS NULL OR date_trunc('month', next_session) <> date_trunc('month', trade_date) AS is_month_end,
        trade_date <= third_friday AND (next_session IS NULL OR next_session > third_friday) AS is_monthly_expiry
      FROM c''',
  },

  'split_events': {
    'doc': ('Share-count changes per symbol (forward splits, reverse splits, stock dividends), read from the '
            'lake.split_history table that scripts/derive.py rebuilds daily from the APPLIED split-type rows of '
            'lake.corporate_events: recorded splits (Alpaca, Yahoo, overrides) with ex_date snapped to the observed '
            'price jump, plus unrecorded splits inferred from prices and corroborated outside price (source = '
            'inferred). Flagged events (no price move, weak inference, an adjustment that would make the ex-day '
            'move worse) are not here; see corporate_events and data_issues. One row per (symbol, ex_date); several '
            'events on one day are multiplied. ratio = new shares per old share (NVDA '
            '2024-06-10: 10; a 1-for-20 reverse split: 0.05; a 5% stock dividend: 1.05). prices_adjusted, '
            'eps_quarterly and shares_outstanding are all normalized with this one history.'),
    'requires': ['corporate_events'],
    'columns': {
      'symbol': 'Ticker.',
      'ex_date': 'First session on the new share basis (where the raw price jumped).',
      'ex_date_recorded': "The source's recorded ex_date; NULL for inferred splits.",
      'action_type': "'forward_splits', 'reverse_splits' or 'stock_dividends'.",
      'old_rate': 'Old shares in the ratio.',
      'new_rate': 'New shares in the ratio.',
      'ratio': 'new_rate / old_rate: shares after per share before. Divide earlier raw prices by the product of later ratios to adjust.',
      'source': "'alpaca', 'yfinance', 'inferred' or 'override' (overrides/corporate_events.csv).",
      'observed_jump': 'Raw close on ex_date / previous close (about 1/ratio); NULL when no jump was seen.',
      'process_date': 'When Alpaca processed the action; NULL for inferred.',
      'action_id': 'lake.actions.action_id; NULL for inferred.',
    },
    'sql': '''
      SELECT symbol, ex_date, ex_date_recorded, action_type, old_rate, new_rate, ratio, source, observed_jump,
        process_date, action_id
      FROM lake.split_history''',
  },

  'dividends_clean': {
    'doc': ('One row per resolved cash distribution (ordinary and special dividends, capital-gain distributions, '
            'return of capital) from lake.corporate_events: Alpaca (2016 on) merged with Yahoo (fills earlier years '
            'and anything Alpaca missed), duplicate source ids collapsed, amounts AS PAID on that day\'s share basis '
            '(same basis as raw prices; Yahoo\'s split-adjusted amounts are converted in silver.events_yfinance). '
            'status = applied rows feed prices_adjusted.dividend_factor; flagged rows (amount >= the previous close, '
            '> $1000, > 50% of the price for an ordinary dividend, non-USD, or no matching ex-day drop) are kept for '
            'review and listed in data_issues. Until a symbol\'s Yahoo history is in silver.events_yfinance, its '
            'pre-2016 Yahoo rows come straight from lake.silver.dividends, SPLIT-ADJUSTED (split_adjusted = true, '
            'status = \'unresolved\'): do not divide those by raw prices. Use WHERE status = \'applied\' for income '
            'and total-return work.'),
    'requires': ['corporate_events'],
    # Dates come from whichever events table has the row; either one may be empty (prod had no Yahoo events).
    'optional': ['silver.events_alpaca', 'silver.events_yfinance'],
    'columns': {
      'symbol': 'Ticker.',
      'ex_date': 'Ex-dividend date (US/Eastern).',
      'declared_date': 'Declaration date; usually NULL.',
      'record_date': 'Record date (Alpaca rows).',
      'payment_date': 'Payment date (Alpaca rows).',
      'amount': 'Dollars (currency) per share, as paid (split-adjusted on split_adjusted rows).',
      'currency': 'Currency when the source gives one; NULL means USD.',
      'dividend_type': "'ordinary', 'special', 'capital_gain' or 'return_of_capital'; 'unknown' on split_adjusted rows.",
      'source_events': 'Number of source records merged into this row (2 = listed twice, or by Alpaca and Yahoo).',
      'source': "First source: 'alpaca', 'yfinance' or 'override'.",
      'split_adjusted': 'True only for pre-2016 Yahoo rows not yet resolved (amount adjusted for later splits).',
      'status': "'applied' (in the total-return factor), 'flagged' (see data_issues) or 'unresolved' (split_adjusted rows).",
      'event_type': "corporate_events.event_type: 'cash_dividend', 'special_dividend', 'capital_gain', 'return_of_capital'.",
    },
    'sql': '''
      WITH c AS (
        SELECT *, split_part(source_ids, ',', 1) AS first_id FROM lake.corporate_events
        WHERE event_type IN ('cash_dividend', 'special_dividend', 'capital_gain', 'return_of_capital')
          AND status <> 'suppressed'),
      s AS (
        SELECT source_id, declared_date, record_date, payable_date FROM lake.silver.events_alpaca
        UNION ALL SELECT source_id, declared_date, record_date, payable_date FROM lake.silver.events_yfinance)
      SELECT c.symbol, c.ex_date, s.declared_date, s.record_date, s.payable_date AS payment_date, c.cash_amount AS amount,
        c.currency,
        CASE c.event_type WHEN 'cash_dividend' THEN 'ordinary' WHEN 'special_dividend' THEN 'special' ELSE c.event_type END
          AS dividend_type,
        len(string_split(c.source_ids, ',')) AS source_events, split_part(c.sources, ',', 1) AS source,
        false AS split_adjusted, c.status, c.event_type
      FROM c LEFT JOIN s ON s.source_id = c.first_id
      UNION ALL  -- pre-2016 fallback until the symbol's Yahoo history is resolved (bronze amounts, split-adjusted)
      SELECT d.symbol, d.ex_date, NULL, NULL, NULL, d.amount, NULL, 'unknown', 1, 'yfinance', true, 'unresolved',
        'cash_dividend'
      FROM lake.silver.dividends d
      WHERE d.source = 'yfinance' AND d.amount > 0 AND d.ex_date < DATE '2016-01-04'
        AND NOT EXISTS (SELECT 1 FROM lake.silver.events_yfinance y WHERE y.symbol = d.symbol)''',
  },

  'prices_adjusted': {
    'doc': ('Daily stock bars (raw SIP, lake.silver.prices) with split- and total-return-adjusted columns computed on read '
            'from the APPLIED rows of lake.corporate_events (scripts/derive.py resolves every source\'s splits, '
            'dividends and spin-offs against prices), so they never go stale after a new split. Adjusted values are '
            'on today\'s share basis (like Yahoo\'s Adj Close). Use *_adj columns for price charts and returns '
            'across splits, close_tr / return_tr for total return, and the raw columns for what actually traded '
            '(fills, option moneyness on the day). Some splits were never recorded and could not be confirmed, so '
            '~25k days still jump >45% (suspect_jump; each is listed in data_issues): for backtests use '
            'return_tr_clean and consider excluding is_penny names. Runs of 20+ zero-volume placeholder bars '
            '(halted, delisted or dormant symbols) are left out, and return_tr does not chain across a gap of more '
            'than 60 days. Coverage 2016-01-04 to the last finished '
            'session; delisted names only where prices were loaded. Filter by symbol: a full scan touches ~25M rows.'),
    'requires': ['corporate_events'],
    'columns': {
      'symbol': 'Ticker (current Alpaca ticker; see ticker_history for renames).',
      'trade_date': 'Session date (US/Eastern).',
      'open': 'Raw open, dollars.', 'high': 'Raw high.', 'low': 'Raw low.', 'close': 'Raw close (pre-2023 can be the last extended-hours trade).',
      'volume': 'Raw volume, shares.',
      'traded': ('False when volume is 0 (flat placeholder bar: no trades, do not fill). Runs of 20+ such bars are '
                 'not here at all (silver.prices drops them: rule placeholder_run).'),
      'split_factor': 'Multiply raw prices by this to get today\'s share basis (product of 1/ratio over later applied splits); 1 when none.',
      'open_adj': 'Split-adjusted open.', 'high_adj': 'Split-adjusted high.', 'low_adj': 'Split-adjusted low.', 'close_adj': 'Split-adjusted close.',
      'volume_adj': 'Split-adjusted volume (raw volume / split_factor).',
      'dividend_factor': 'Product of (1 - cash / previous raw close) over later applied cash distributions (dividends, specials, capital gains, return of capital); 1 when none.',
      'distribution_factor': 'Product of (1 - shares received x spun-off company first close / previous raw close) over later applied spin-offs; 1 when none.',
      'close_tr': 'Total-return adjusted close: close * split_factor * dividend_factor * distribution_factor.',
      'return_tr': ('Daily total return: close_tr / previous bar close_tr - 1. NULL on the first bar and on the first '
                    'bar after a gap of more than 60 calendar days (a new ticker_segments segment: another issuer, or '
                    'a relisting after a long halt or a placeholder run that silver.prices dropped).'),
      'is_penny': 'Raw close under $5. Most unrecorded reverse splits (fake jumps) are in these names.',
      'suspect_jump': ('abs(return_tr) > 45%. Usually a reverse split nobody recorded (mostly penny stocks and '
                       'leveraged ETNs like NRGD), occasionally a real move (biotech, buyout). See data_issues.'),
      'return_tr_clean': 'return_tr with suspect_jump days set to NULL. Use this for backtests.',
      'adj_confidence': ("Weakest confidence among the applied events adjusting this bar (those after it): 'confirmed' "
                         "(price-confirmed or override), 'source_only', 'inferred_high', 'conflict'; NULL when none."),
    },
    'sql': f'''
      WITH p AS (
        SELECT symbol, trade_date, open, high, low, close, volume FROM lake.silver.prices
        WHERE {RAW_SIP}),
      ev AS (
        SELECT symbol, ex_date,
          coalesce(sum(ln(price_factor)) FILTER (WHERE factor_kind = 'split'), 0) AS ln_split,
          coalesce(sum(ln(price_factor)) FILTER (WHERE factor_kind = 'dividend'), 0) AS ln_div,
          coalesce(sum(ln(price_factor)) FILTER (WHERE factor_kind = 'distribution'), 0) AS ln_dist,
          max(CASE confidence WHEN 'override' THEN 1 WHEN 'confirmed' THEN 1 WHEN 'source_only' THEN 2
                              WHEN 'inferred_high' THEN 3 ELSE 4 END) AS conf_rank
        FROM lake.corporate_events
        WHERE status = 'applied' AND factor_kind IS NOT NULL AND price_factor > 0
        GROUP BY ALL),
      cum AS (  -- factor for every bar before ex_date = product over this and all later events
        SELECT symbol, ex_date, exp(sum(ln_split) OVER w) AS split_factor, exp(sum(ln_div) OVER w) AS dividend_factor,
          exp(sum(ln_dist) OVER w) AS distribution_factor, max(conf_rank) OVER w AS conf_rank
        FROM ev WINDOW w AS ({LATER_EVENTS})),
      j AS (
        SELECT p.*, coalesce(c.split_factor, 1) AS split_factor, coalesce(c.dividend_factor, 1) AS dividend_factor,
          coalesce(c.distribution_factor, 1) AS distribution_factor, c.conf_rank
        FROM p ASOF LEFT JOIN cum c ON p.symbol = c.symbol AND p.trade_date < c.ex_date),
      r AS (
        SELECT symbol, trade_date, open, high, low, close, volume, volume > 0 AS traded, split_factor,
          open * split_factor AS open_adj, high * split_factor AS high_adj, low * split_factor AS low_adj,
          close * split_factor AS close_adj, volume / split_factor AS volume_adj, dividend_factor, distribution_factor,
          close * split_factor * dividend_factor * distribution_factor AS close_tr,
          CASE WHEN trade_date - lag(trade_date) OVER w <= {SEGMENT_GAP_DAYS} THEN
            close * split_factor * dividend_factor * distribution_factor
              / lag(close * split_factor * dividend_factor * distribution_factor) OVER w - 1 END AS return_tr,
          conf_rank
        FROM j WINDOW w AS (PARTITION BY symbol ORDER BY trade_date))
      SELECT * EXCLUDE (conf_rank), close < 5 AS is_penny, coalesce(abs(return_tr) > 0.45, false) AS suspect_jump,
        CASE WHEN abs(return_tr) > 0.45 THEN NULL ELSE return_tr END AS return_tr_clean,
        CASE conf_rank WHEN 1 THEN 'confirmed' WHEN 2 THEN 'source_only' WHEN 3 THEN 'inferred_high'
                       WHEN 4 THEN 'conflict' END AS adj_confidence
      FROM r''',
  },

  'delisting_returns': {
    'doc': ('One row per symbol that stopped trading through a terminal corporate event (cash merger, stock merger, '
            'stock-and-cash merger, worthless removal, redemption) in lake.corporate_events (latest such event per '
            'symbol): what a holder received, and the return from the last raw close. Use it to close out positions '
            'in a backtest instead of silently dropping delisted names (survivorship). terminal_value is NULL when '
            'it cannot be priced (acquirer has no close within 10 days, or no cash amount); data_issues lists '
            'those as merger_no_terminal.'),
    'requires': ['corporate_events'],
    'columns': {
      'symbol': 'Ticker that stopped trading (the acquiree).',
      'last_trade_date': 'Last raw bar on or before terminal_date; NULL when no prices were loaded.',
      'last_close': 'Raw close on last_trade_date, dollars.',
      'terminal_date': 'Effective date of the terminal event.',
      'kind': "'cash_merger', 'stock_merger', 'stock_cash_merger', 'worthless' or 'redemption'.",
      'acquirer_symbol': 'Acquirer ticker (mergers).',
      'ratio': 'Acquirer shares received per share (stock mergers).',
      'terminal_cash': 'Cash received per share (cash mergers, redemptions; 0 for worthless).',
      'acquirer_close': 'Acquirer raw close on the first session on or after terminal_date (within 10 days).',
      'terminal_value': 'Value received per share, dollars: cash + ratio x acquirer_close (0 for worthless).',
      'terminal_return': 'terminal_value / last_close - 1 (-1 for worthless).',
      'status': "corporate_events.status ('applied', or 'flagged').",
    },
    'sql': f'''
      WITH p AS (SELECT symbol, trade_date, close FROM lake.silver.prices WHERE {RAW_SIP}),
      t AS (
        SELECT * FROM lake.corporate_events
        WHERE event_type IN ('cash_merger', 'stock_merger', 'stock_cash_merger', 'worthless', 'redemption')
          AND status <> 'suppressed'
        QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY ex_date DESC, event_id) = 1),
      v AS (
        SELECT t.symbol, l.trade_date AS last_trade_date, l.close AS last_close, t.ex_date AS terminal_date,
          t.event_type AS kind, t.other_symbol AS acquirer_symbol, t.other_ratio AS ratio, t.terminal_cash,
          CASE WHEN a.trade_date - t.ex_date <= 10 THEN a.close END AS acquirer_close, t.status
        FROM t
        ASOF LEFT JOIN p l ON l.symbol = t.symbol AND l.trade_date <= t.ex_date
        ASOF LEFT JOIN p a ON a.symbol = t.other_symbol AND a.trade_date >= t.ex_date)
      SELECT symbol, last_trade_date, last_close, terminal_date, kind, acquirer_symbol, ratio, terminal_cash,
        acquirer_close,
        CASE kind WHEN 'worthless' THEN 0
                  WHEN 'stock_merger' THEN ratio * acquirer_close
                  WHEN 'stock_cash_merger' THEN coalesce(terminal_cash, 0) + ratio * acquirer_close
                  ELSE terminal_cash END AS terminal_value,
        CASE kind WHEN 'worthless' THEN 0
                  WHEN 'stock_merger' THEN ratio * acquirer_close
                  WHEN 'stock_cash_merger' THEN coalesce(terminal_cash, 0) + ratio * acquirer_close
                  ELSE terminal_cash END / nullif(last_close, 0) - 1 AS terminal_return,
        status
      FROM v''',
  },

  'ticker_history': {
    'doc': ('Ticker renames from Alpaca name-change actions (2017 onward): one row per span a symbol was used by '
            'one security, with what it was renamed from/to and the symbol that security uses today. Use it to '
            'translate a historical ticker to the symbol its prices are stored under (Alpaca files a renamed '
            'company\'s whole history under the new ticker: FB before 2022-06-09 is in prices as META), and to '
            'spot reused tickers (META was a different ETF until 2022-01-30). Symbols that never changed name '
            'are not listed; see security_master.'),
    'columns': {
      'symbol': 'The ticker during this span.',
      'valid_from': 'First day of the span; NULL = before our records start.',
      'valid_to': 'Last day of the span; NULL = still in use (or delisted later without a rename).',
      'renamed_from': 'Previous ticker of the same security, if this span began with a rename.',
      'renamed_to': 'Next ticker of the same security, if this span ended with a rename.',
      'current_symbol': 'Ticker the security uses at the end of its rename chain (the prices symbol for its full history).',
    },
    'sql': '''
      WITH RECURSIVE nc AS (
        SELECT DISTINCT payload::JSON->>'old_symbol' AS old_symbol, payload::JSON->>'new_symbol' AS new_symbol,
          process_date AS changed_on
        FROM lake.silver.actions WHERE action_type = 'name_changes'
          AND payload::JSON->>'old_symbol' <> payload::JSON->>'new_symbol'),
      ended AS (  -- spans that ended with a rename; start = the rename that introduced the symbol, if any
        SELECT e.old_symbol AS symbol, s.changed_on AS valid_from, e.changed_on - 1 AS valid_to,
          s.old_symbol AS renamed_from, e.new_symbol AS renamed_to
        FROM nc e ASOF LEFT JOIN nc s ON s.new_symbol = e.old_symbol AND e.changed_on > s.changed_on),
      started AS (  -- spans that began with a rename; end = the next rename away from the symbol, if any
        SELECT e.new_symbol AS symbol, e.changed_on AS valid_from, n.changed_on - 1 AS valid_to,
          e.old_symbol AS renamed_from, n.new_symbol AS renamed_to
        FROM nc e ASOF LEFT JOIN nc n ON n.old_symbol = e.new_symbol AND e.changed_on < n.changed_on),
      spans AS (SELECT * FROM ended UNION SELECT * FROM started),
      chain(symbol, valid_from, valid_to, at_symbol, at_valid_to, at_renamed_to, depth) AS (
        SELECT symbol, valid_from, valid_to, symbol, valid_to, renamed_to, 0 FROM spans
        UNION ALL
        SELECT c.symbol, c.valid_from, c.valid_to, s.symbol, s.valid_to, s.renamed_to, c.depth + 1
        FROM chain c JOIN spans s ON s.symbol = c.at_renamed_to AND s.valid_from = c.at_valid_to + 1
        WHERE c.depth < 20)
      SELECT s.symbol, s.valid_from, s.valid_to, s.renamed_from, s.renamed_to,
        (SELECT arg_max(at_symbol, depth) FROM chain c WHERE c.symbol = s.symbol
           AND c.valid_from IS NOT DISTINCT FROM s.valid_from AND c.valid_to IS NOT DISTINCT FROM s.valid_to) AS current_symbol
      FROM spans s''',
  },

  'security_master': {
    # issuer_links only adds CIKs for delisted names (LEFT JOIN): the view is correct without it.
    'optional': ['issuer_links'],
    'doc': ('One row per stock/ETF symbol seen anywhere in the lake: Alpaca\'s active and inactive asset lists, '
            'prices, option underlyings (OCC roots mapped to tickers, e.g. BRKB -> BRK.B; index and adjusted roots '
            'excluded), merger/worthless-removal targets and renamed tickers. Joins in names, Yahoo classification, '
            'SEC CIK (current ticker map, else issuer_links for delisted names), price coverage and how the symbol stopped trading. Start here to pick a universe without '
            'survivorship bias (include inactive and unlisted symbols up to last_price_date), to find a CIK for '
            'SEC tables, or to see why a symbol has no prices. Ticker reuse means one symbol can cover two '
            'securities over time; see ticker_history.'),
    'columns': {
      'symbol': 'Ticker in Alpaca format (BRK.B).',
      'name': 'Alpaca asset name; NULL when Alpaca does not list the symbol.',
      'exchange': "Alpaca exchange ('NASDAQ', 'NYSE', 'ARCA', 'BATS', 'AMEX', 'OTC', 'TXSE').",
      'alpaca_status': "'active', 'inactive' (Alpaca's asset lists, or found one by one by the asset_lookup stage), or 'unlisted' (Alpaca has no asset for it).",
      'has_options': 'Alpaca says options are listed today.',
      'option_root': 'OCC root its options trade under in lake.option_bars when it differs from symbol (BRKB for BRK.B), else symbol; NULL when no option bars.',
      'option_bar_count': 'Rows in lake.option_bars under option_root (0 when none).',
      'quote_type': "Yahoo type: 'EQUITY', 'ETF', 'MUTUALFUND', 'NONE' or NULL.",
      'sector': 'Yahoo sector (NULL for funds and unknowns).',
      'industry': 'Yahoo industry.',
      'issuer_cik': "10-digit SEC CIK: SEC's current ticker map first, else lake.issuer_links (delisted and renamed names matched by SEC ticker or company name); joins sec_filings, financial_facts, insider_transactions.",
      'cik_source': "How issuer_cik was found: 'sec_current' (SEC's current ticker map), 'sec_tickers' or 'name_match' (issuer_links; check issuer_links.confidence); NULL when no CIK.",
      'first_price_date': 'First bar in lake.prices (raw SIP); NULL = no prices loaded.',
      'last_price_date': 'Last bar in lake.prices; well before today = stopped trading or not refreshed.',
      'price_days': 'Number of daily bars in lake.prices (0 = none loaded).',
      'delisted_on': 'Effective date of the latest cash/stock merger in which it was the target, or its worthless removal.',
      'delisting_reason': "'cash_mergers', 'stock_mergers', 'stock_and_cash_mergers' or 'worthless_removals'; NULL when none recorded.",
      'acquirer_symbol': 'Acquirer ticker for stock mergers.',
      'renamed_to': 'Latest ticker this symbol was renamed to (see ticker_history).',
      'renamed_on': 'Date of that rename.',
      'bars_symbol_ok': "True when Alpaca's bars endpoint accepts the symbol format (CUSIP-like placeholders are rejected).",
    },
    'sql': f'''
      WITH px AS (
        SELECT symbol, min(trade_date) AS first_price_date, max(trade_date) AS last_price_date, count(*) AS price_days
        FROM lake.silver.prices WHERE {RAW_SIP} GROUP BY 1),
      roots AS (
        SELECT underlying AS root, count(*) AS bars FROM lake.silver.option_bars
        WHERE underlying IS NOT NULL AND NOT regexp_matches(underlying, '[0-9]$') AND underlying NOT IN {INDEX_ROOTS}
        GROUP BY 1),
      root_map AS (  -- OCC roots drop the class dot: BRKB -> BRK.B when BRKB itself is not a known symbol
        SELECT r.root, coalesce(
            CASE WHEN EXISTS (SELECT 1 FROM lake.silver.securities x WHERE x.symbol = r.root) THEN r.root END,
            (SELECT min(s.symbol) FROM lake.silver.securities s WHERE s.symbol LIKE '%.%' AND replace(s.symbol, '.', '') = r.root),
            r.root) AS symbol, r.bars
        FROM roots r),
      gone AS (
        SELECT symbol, delisted_on, delisting_reason, acquirer_symbol FROM (
          SELECT payload::JSON->>'acquiree_symbol' AS symbol,
            coalesce(TRY_CAST(payload::JSON->>'effective_date' AS DATE), process_date) AS delisted_on,
            action_type AS delisting_reason, payload::JSON->>'acquirer_symbol' AS acquirer_symbol
          FROM lake.silver.actions WHERE action_type IN ('cash_mergers', 'stock_mergers', 'stock_and_cash_mergers')
          UNION ALL
          SELECT symbol, process_date, action_type, NULL FROM lake.silver.actions WHERE action_type = 'worthless_removals')
        WHERE symbol IS NOT NULL AND symbol <> ''
        QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY delisted_on DESC) = 1),
      ren AS (
        SELECT payload::JSON->>'old_symbol' AS symbol, max(process_date) AS renamed_on,
          arg_max(payload::JSON->>'new_symbol', process_date) AS renamed_to
        FROM lake.silver.actions WHERE action_type = 'name_changes'
          AND payload::JSON->>'old_symbol' <> payload::JSON->>'new_symbol' GROUP BY 1),
      cik AS (
        SELECT {SEC_TICKER} AS symbol, min(issuer_cik) AS issuer_cik FROM lake.silver.issuer_ticker_map GROUP BY 1),
      ids AS (
        SELECT symbol FROM lake.silver.securities UNION SELECT symbol FROM px UNION SELECT symbol FROM root_map
        UNION SELECT symbol FROM gone UNION SELECT symbol FROM ren)
      SELECT i.symbol, s.name, s.exchange, coalesce(s.status, 'unlisted') AS alpaca_status,
        coalesce(s.has_options, false) AS has_options,
        rm.root AS option_root, coalesce(rm.bars, 0) AS option_bar_count,
        pr.quote_type, pr.sector, pr.industry, coalesce(c.issuer_cik, il.issuer_cik) AS issuer_cik,
        CASE WHEN c.issuer_cik IS NOT NULL THEN 'sec_current' ELSE il.method END AS cik_source,
        px.first_price_date, px.last_price_date, coalesce(px.price_days, 0) AS price_days,
        g.delisted_on, g.delisting_reason, g.acquirer_symbol, r.renamed_to, r.renamed_on,
        regexp_matches(i.symbol, '{STOCK_SYMBOL}') AS bars_symbol_ok
      FROM ids i
      LEFT JOIN lake.silver.securities s USING (symbol)
      LEFT JOIN px USING (symbol)
      LEFT JOIN (SELECT symbol, min(root) AS root, sum(bars) AS bars FROM root_map GROUP BY 1) rm USING (symbol)
      LEFT JOIN lake.silver.profiles pr USING (symbol)
      LEFT JOIN cik c USING (symbol)
      LEFT JOIN lake.issuer_links il USING (symbol)  -- delisted/renamed names (scripts/derive.py)
      LEFT JOIN gone g USING (symbol)
      LEFT JOIN ren r USING (symbol)
      WHERE i.symbol IS NOT NULL AND i.symbol <> '' ''',
  },

  'ticker_segments': {
    'optional': ['issuer_links'],  # only adds CIKs of delisted names, as in security_master
    'doc': ('A symbol\'s price history cut into segments at every gap of more than 60 calendar days between bars, '
            'one row per (symbol, segment). A reused ticker is two companies under one symbol in lake.prices (APC: '
            'Anadarko 2016-01-04..2019-08-08, ARKO Petroleum from 2026-02-12), and security_master gives the whole '
            'symbol only today\'s CIK. Join a (symbol, date) to its segment to screen per issuer and never carry a '
            'position, a return or a share count across two segments. issuer_cik is the symbol\'s security_master CIK '
            'on segments where that CIK filed a 10-K/10-Q/20-F/40-F (from 400 days before the segment to 120 after), '
            'and on every segment of a symbol with one segment; otherwise NULL (an earlier issuer whose CIK the lake '
            'does not know). issuer_key is issuer_cik, else symbol (one segment) or symbol@valid_from: the id to '
            'group share classes and dedupe issuers by. On 2026-11-09: 273 symbols have 2 segments; most are reused '
            'tickers (a different issuer), a few a long halt or a relisting of the same issuer (AHL, NBIS). Since '
            'silver.prices drops runs of 20+ zero-volume placeholder bars (2026-12-07), a long halt or dormancy is a '
            'gap too: 910 symbols have 2+ segments, most of them SPAC units and ETFs that trade a few weeks a year.'),
    'columns': {
      'symbol': 'Ticker as in lake.prices.',
      'segment': '1 = oldest segment.',
      'segments': 'Segments of this symbol (1 = no gap over 60 days).',
      'valid_from': 'First bar of the segment.',
      'valid_to': 'Last bar of the segment.',
      'sessions': 'Bars in the segment.',
      'gap_days_before': 'Calendar days from the previous segment\'s last bar to this one\'s first; NULL for segment 1.',
      'is_latest': 'The symbol\'s newest segment (the one today\'s security_master row describes).',
      'issuer_cik': 'CIK of the issuer in this segment when evidenced (see doc); NULL when unknown.',
      'issuer_key': 'issuer_cik, else symbol (single segment) or symbol@valid_from: a per-issuer key for this span.',
      'reused': 'The symbol has segments with different issuer_key values (ticker reuse, or an issuer the lake cannot tell apart).',
    },
    'sql': f'''
      WITH p AS (
        SELECT symbol, trade_date,
          trade_date - lag(trade_date) OVER (PARTITION BY symbol ORDER BY trade_date) AS gap
        FROM lake.silver.prices WHERE {RAW_SIP}),
      g AS (
        SELECT symbol, trade_date, gap,
          sum(CASE WHEN gap > {SEGMENT_GAP_DAYS} THEN 1 ELSE 0 END) OVER (PARTITION BY symbol ORDER BY trade_date) AS seg
        FROM p),
      s AS (
        SELECT symbol, (seg + 1)::INTEGER AS segment, min(trade_date) AS valid_from, max(trade_date) AS valid_to,
          count(*) AS sessions, max(gap) FILTER (WHERE gap > {SEGMENT_GAP_DAYS}) AS gap_days_before
        FROM g GROUP BY symbol, seg),
      n AS (
        SELECT *, count(*) OVER (PARTITION BY symbol)::INTEGER AS segments,
          segment = max(segment) OVER (PARTITION BY symbol) AS is_latest
        FROM s),
      m AS (  -- security_master.issuer_cik without the view: SEC's current map, else issuer_links
        SELECT x.symbol, coalesce(c.issuer_cik, il.issuer_cik) AS issuer_cik
        FROM (SELECT DISTINCT symbol FROM n) x
        LEFT JOIN (SELECT {SEC_TICKER} AS symbol, min(issuer_cik) AS issuer_cik
                   FROM lake.silver.issuer_ticker_map GROUP BY 1) c USING (symbol)
        LEFT JOIN lake.issuer_links il USING (symbol)),
      periodic AS (
        SELECT DISTINCT issuer_cik, filing_date FROM lake.silver.sec_filings
        WHERE form IN {PERIODIC_ANY}
          AND issuer_cik IN (SELECT m.issuer_cik FROM m JOIN n USING (symbol) WHERE n.segments > 1)),
      c AS (
        SELECT n.*, CASE WHEN n.segments = 1 OR EXISTS (
                      SELECT 1 FROM periodic f WHERE f.issuer_cik = m.issuer_cik
                        AND f.filing_date BETWEEN n.valid_from - 400 AND n.valid_to + 120)
                    THEN m.issuer_cik END AS issuer_cik
        FROM n LEFT JOIN m USING (symbol)),
      k AS (
        SELECT *, coalesce(issuer_cik, CASE WHEN segments = 1 THEN symbol
                                            ELSE symbol || '@' || strftime(valid_from, '%Y-%m-%d') END) AS issuer_key
        FROM c)
      SELECT symbol, segment, segments, valid_from, valid_to, sessions, gap_days_before, is_latest, issuer_cik,
        issuer_key, count(DISTINCT issuer_key) OVER (PARTITION BY symbol) > 1 AS reused
      FROM k''',
  },

  'earnings_latest': {
    'doc': ('One row per earnings event (symbol, earnings_date): the latest Yahoo observation from '
            'lake.earnings_events, plus when the market could first react. timing comes from the announcement '
            'time in US/Eastern: before 09:30 = before_open, 09:30-16:00 = during_market, after = after_close, '
            '00:00 = unknown. reaction_session is the first session whose prices reflect the news: the earnings '
            'date itself for before_open/during_market, the next session for after_close and unknown '
            '(conservative, avoids look-ahead). Estimates are Yahoo\'s final consensus, not a point-in-time history.'),
    'columns': {
      'symbol': 'Ticker.',
      'earnings_date': 'Announcement date (US/Eastern).',
      'announced_at': 'Announcement instant (UTC); scheduled time for future events.',
      'announced_time_et': 'Announcement wall-clock time in US/Eastern.',
      'timing': "'before_open', 'during_market', 'after_close' or 'unknown'.",
      'reaction_session': 'First session whose prices can reflect the report (see doc).',
      'estimated_eps': 'Consensus EPS estimate, dollars.',
      'reported_eps': 'Reported EPS, dollars; NULL until reported.',
      'eps_surprise_pct': "Yahoo's surprise, percent.",
      'is_reported': 'reported_eps is not NULL.',
      'observed_at': 'When this observation was fetched.',
      'observations': 'How many fetches saw this event.',
    },
    'sql': f'''
      WITH e AS (
        SELECT *, count(*) OVER (PARTITION BY symbol, expected_earnings_date) AS observations
        FROM lake.silver.earnings_events
        QUALIFY row_number() OVER (PARTITION BY symbol, expected_earnings_date ORDER BY observed_at DESC) = 1),
      t AS (
        SELECT *, (actual_announcement_at AT TIME ZONE {ET})::TIME AS et_time,
          CASE WHEN actual_announcement_at IS NULL OR (actual_announcement_at AT TIME ZONE {ET})::TIME = TIME '00:00' THEN 'unknown'
               WHEN (actual_announcement_at AT TIME ZONE {ET})::TIME < TIME '09:30' THEN 'before_open'
               WHEN (actual_announcement_at AT TIME ZONE {ET})::TIME < TIME '16:00' THEN 'during_market'
               ELSE 'after_close' END AS timing
        FROM e)
      SELECT t.symbol, t.expected_earnings_date AS earnings_date, t.actual_announcement_at AS announced_at,
        t.et_time AS announced_time_et, t.timing,
        CASE WHEN t.timing IN ('before_open', 'during_market') THEN s_on.trade_date ELSE s_after.trade_date END AS reaction_session,
        t.estimated_eps, t.reported_eps, t.eps_surprise_pct, t.reported_eps IS NOT NULL AS is_reported,
        t.observed_at, t.observations
      FROM t
      ASOF LEFT JOIN lake.silver.trading_calendar s_on ON t.expected_earnings_date <= s_on.trade_date
      ASOF LEFT JOIN lake.silver.trading_calendar s_after ON t.expected_earnings_date < s_after.trade_date''',
  },

  'earnings_releases_sec': {
    # sec_filing_items is filled by the weekly sec_bulk_filings run; ticker_segments reads issuer_links (optional
    # there) and earnings_events only feeds the Yahoo comparison columns.
    'requires': ['sec_filing_items', 'sec_filings', 'trading_calendar'],
    'optional': ['issuer_links', 'earnings_events'],
    'doc': ('One row per 8-K earnings release as filed on EDGAR: every 8-K whose item codes '
            '(lake.sec_filing_items) include 2.02 "Results of Operations and Financial Condition" (or its '
            'predecessor Item 12, 2003-03-28..2004-08-22), for every issuer, delisted and former index members '
            'included. Dated by accepted_at (EDGAR acceptance, the time the market could know): timing and '
            'reaction_session follow earnings_latest (before 09:30 ET or during the session = that session; after '
            '16:00 ET, or a non-trading day = the next session). symbol is the lake.prices symbol whose '
            'ticker_segments span covers the filing (point in time, NULL before prices start in 2016 or when the '
            'CIK maps to no priced symbol); ticker_at_filing is the ticker then (ticker_history: FB for META before '
            '2022-06-09). yahoo_* columns are the nearest earnings_latest event of that symbol within 10 days, to '
            'merge or audit the two sources. TRAPS: an issuer can furnish more than one 2.02 8-K a quarter '
            '(pre-announcements, updates): days_since_prev < 30 marks them; 8-K/A amendments are left out.'),
    'columns': {
      'issuer_cik': '10-digit CIK of the filer.',
      'accession_number': '8-K accession; joins sec_filings and sec_filing_items.',
      'items': "SEC's item codes as filed, e.g. '2.02,9.01'.",
      'item_code': "'2.02', or '12' for the 2003-2004 predecessor item.",
      'filing_date': 'SEC filing date (after 17:30 ET = the next business day).',
      'report_date': 'Event date the filer reported (usually the release date).',
      'accepted_at': 'EDGAR acceptance instant (UTC): when the market could know.',
      'accepted_time_et': 'Acceptance wall-clock time in US/Eastern.',
      'timing': "'before_open' (before 09:30 ET), 'during_market' (09:30-16:00) or 'after_close'.",
      'reaction_session': 'First session whose prices can reflect the filing (see doc).',
      'days_since_prev': "Calendar days since the issuer's previous 2.02 8-K; NULL for its first. Under 30 = a second release in the quarter.",
      'symbol': 'lake.prices symbol of the issuer at the filing (point in time); NULL when none.',
      'ticker_at_filing': 'Ticker the security traded under at the filing (ticker_history), else symbol.',
      'document_url': 'Primary document URL on sec.gov.',
      'yahoo_earnings_date': 'earnings_latest.earnings_date of the same symbol nearest the acceptance date (within 10 days); NULL when Yahoo has none.',
      'yahoo_reaction_session': "That Yahoo event's reaction_session.",
      'same_session': 'reaction_session = yahoo_reaction_session; NULL without a Yahoo match.',
    },
    'sql': f'''
      WITH f AS (
        SELECT i.issuer_cik, i.accession_number, i.items,
          CASE WHEN list_contains(string_split(replace(i.items, ' ', ''), ','), '2.02') THEN '2.02' ELSE '12' END AS item_code,
          s.filing_date, s.report_date, s.accepted_at, s.document_url,
          (s.accepted_at AT TIME ZONE {ET})::DATE AS accepted_date, (s.accepted_at AT TIME ZONE {ET})::TIME AS accepted_time_et
        FROM lake.silver.sec_filing_items i
        JOIN lake.silver.sec_filings s USING (issuer_cik, accession_number)
        WHERE i.form = '8-K' AND s.form = '8-K' AND s.accepted_at IS NOT NULL
          AND (list_contains(string_split(replace(i.items, ' ', ''), ','), '2.02')
               OR (list_contains(string_split(replace(i.items, ' ', ''), ','), '12')
                   AND s.accepted_at < TIMESTAMPTZ '2004-08-23 00:00:00-04'))),
      t AS (
        SELECT *, CASE WHEN accepted_time_et < TIME '09:30' THEN 'before_open'
                       WHEN accepted_time_et < TIME '16:00' THEN 'during_market' ELSE 'after_close' END AS timing,
          accepted_date - lag(accepted_date) OVER (PARTITION BY issuer_cik ORDER BY accepted_at, accession_number) AS days_since_prev
        FROM f),
      r AS (
        SELECT t.*, CASE WHEN t.timing = 'after_close' THEN s_after.trade_date ELSE s_on.trade_date END AS reaction_session
        FROM t
        ASOF LEFT JOIN lake.silver.trading_calendar s_on ON t.accepted_date <= s_on.trade_date
        ASOF LEFT JOIN lake.silver.trading_calendar s_after ON t.accepted_date < s_after.trade_date),
      sym AS (  -- the priced symbol whose span covers the filing: most sessions, then alphabetical (share classes)
        SELECT r.accession_number, r.issuer_cik, g.symbol
        FROM r JOIN lake.ticker_segments g ON g.issuer_cik = r.issuer_cik
          AND r.accepted_date BETWEEN g.valid_from - 10 AND g.valid_to + 10
        QUALIFY row_number() OVER (PARTITION BY r.issuer_cik, r.accession_number ORDER BY g.sessions DESC, g.symbol) = 1),
      y AS (  -- nearest Yahoo event of that symbol
        SELECT x.accession_number, x.issuer_cik, e.earnings_date, e.reaction_session
        FROM sym x JOIN r USING (issuer_cik, accession_number)
        JOIN lake.earnings_latest e ON e.symbol = x.symbol
          AND e.earnings_date BETWEEN r.accepted_date - 10 AND r.accepted_date + 10
        QUALIFY row_number() OVER (PARTITION BY x.issuer_cik, x.accession_number
                                   ORDER BY abs(e.earnings_date - r.accepted_date), e.earnings_date) = 1)
      SELECT r.issuer_cik, r.accession_number, r.items, r.item_code, r.filing_date, r.report_date, r.accepted_at,
        r.accepted_time_et, r.timing, r.reaction_session, r.days_since_prev, x.symbol,
        coalesce(h.symbol, x.symbol) AS ticker_at_filing, r.document_url,
        y.earnings_date AS yahoo_earnings_date, y.reaction_session AS yahoo_reaction_session,
        r.reaction_session = y.reaction_session AS same_session
      FROM r
      LEFT JOIN sym x USING (issuer_cik, accession_number)
      LEFT JOIN y USING (issuer_cik, accession_number)
      LEFT JOIN lake.ticker_history h ON h.current_symbol = x.symbol AND h.symbol <> x.symbol
        AND r.accepted_date BETWEEN coalesce(h.valid_from, DATE '1900-01-01') AND coalesce(h.valid_to, DATE '9999-12-31')''',
  },

  'open_interest_history': {
    'doc': ('Daily open interest per option contract, built from the morning snapshots in '
            'lake.option_contract_observations (Alpaca keeps no OI history, so coverage starts when the daily '
            'option_contracts run started, 2026-11). One row per (contract, open_interest_date): the latest '
            'observation of that day\'s figure. kind is normalized to C/P and root is the OCC root, so it joins '
            'lake.option_bars on (contract, open_interest_date = trade_date) or on root/expiration/strike/kind.'),
    'columns': {
      'contract': 'OCC symbol.',
      'root': "OCC root parsed from the contract (joins option_bars.underlying; 'BRKB', 'SPXW').",
      'underlying': "Alpaca's underlying ticker ('BRK.B', 'SPX').",
      'expiration': 'Expiration date.',
      'strike': 'Strike, dollars.',
      'kind': "'C' or 'P'.",
      'open_interest_date': 'Session the open interest is for (usually the session before observed_at).',
      'open_interest': 'Open contracts at the end of open_interest_date.',
      'prior_close': 'Last option close Alpaca had at observation, dollars.',
      'prior_close_date': 'Session of prior_close.',
      'observed_at': 'When the snapshot was taken (UTC).',
    },
    'sql': f'''
      SELECT contract, {OCC_ROOT} AS root, underlying, expiration, strike,
        CASE lower(kind) WHEN 'call' THEN 'C' WHEN 'put' THEN 'P' ELSE upper(kind) END AS kind,
        open_interest_date, open_interest, prior_close, prior_close_date, observed_at
      FROM lake.silver.option_contract_observations
      WHERE open_interest_date IS NOT NULL
      QUALIFY row_number() OVER (PARTITION BY contract, open_interest_date ORDER BY observed_at DESC) = 1''',
  },

  'cboe_put_call_daily': {
    'doc': ('Cboe U.S. options market statistics per session and product: call/put volume, open interest and put/call '
            'ratios (lake.silver.cboe_options_daily). One row per (trade_date, product), one source each: the daily '
            'JSON (2019-10-07 onward) over the put/call CSVs (2003-10-17..2019-10-04), and the newer CSV over its '
            '*archive file where both cover a day. Products: TOTAL, INDEX, EQUITY, ETP, VIX, SPX (SPX + SPXW, + SPXO '
            'since 2026; the 2010-2019 CSV is labelled SPX with the same volume level), plus small index products under '
            'Cboe\'s names (XSP, OEX, MRUT, DJX, ...). Open interest is in the daily JSON only. Counts are Cboe\'s own '
            'venue (scope = \'cboe_venue\'; the CSV header reads EXCHANGE: Cboe), not every U.S. exchange: SPX and VIX '
            'trade only on Cboe (OPRA / Cboe volume 0.97-0.98 in 2026), single-stock options mostly elsewhere (OPRA '
            'equity volume 8-9x Cboe EQUITY); put_call_opra_daily has the all-exchange counts from 2024-02. INDEX '
            'includes ETP options before 2006-11-01 (the *archive CSVs; definition = \'archive_index_incl_etp\'); EQUITY '
            'and TOTAL have no such seam, and the 2019-10-07 CSV -> JSON switch shows no volume break. For one '
            'contract\'s open interest use open_interest_history. Personal research use only: never redistribute.'),
    'requires': ['cboe_options_daily'],
    'columns': {
      'trade_date': 'Session date.',
      'product': "Short key: 'TOTAL', 'INDEX', 'EQUITY', 'ETP', 'VIX', 'SPX', or Cboe's name for a small product.",
      'call_volume': 'Call contracts traded.',
      'put_volume': 'Put contracts traded.',
      'total_volume': 'Contracts traded as Cboe publishes the total.',
      'volume_pc_ratio': ('put_volume / call_volume (4 decimals); Cboe\'s published ratio when the counts are '
                          'missing (XSP). NULL when there were no calls.'),
      'published_pc_ratio': "Cboe's own volume ratio (2 decimals), as published.",
      'call_oi': 'Call open interest (daily JSON only, else NULL).',
      'put_oi': 'Put open interest (daily JSON only, else NULL).',
      'total_oi': 'Open interest as Cboe publishes the total.',
      'oi_pc_ratio': 'put_oi / call_oi (4 decimals); NULL without open interest.',
      'source': "Where the row comes from: 'daily_json' or 'csv:<file>' (indexpc, spxpc, ...).",
      'scope': "'cboe_venue': contracts traded on Cboe's own exchange, not every U.S. exchange.",
      'definition': ("'archive_index_incl_etp' (INDEX rows before 2006-11-01: index plus ETP options, from the "
                     "*archive CSVs), else the source era: 'csv_cboe' (put/call CSVs, to 2019-10-04) or 'json_cboe' "
                     "(daily JSON, 2019-10-07 on)."),
    },
    'sql': '''
      WITH s AS (
        SELECT *, CASE WHEN source = 'daily_json' THEN 1 WHEN source LIKE '%archive' THEN 3 ELSE 2 END AS pref
        FROM lake.silver.cboe_options_daily
        QUALIFY pref = min(pref) OVER (PARTITION BY trade_date, product)),
      p AS (
        SELECT trade_date, product, any_value(source) AS source,
          any_value(calls) FILTER (WHERE measure = 'VOLUME') AS call_volume,
          any_value(puts) FILTER (WHERE measure = 'VOLUME') AS put_volume,
          any_value(total) FILTER (WHERE measure = 'VOLUME') AS total_volume,
          any_value(pc_ratio) FILTER (WHERE measure = 'VOLUME') AS published_pc_ratio,
          any_value(calls) FILTER (WHERE measure = 'OPEN INTEREST') AS call_oi,
          any_value(puts) FILTER (WHERE measure = 'OPEN INTEREST') AS put_oi,
          any_value(total) FILTER (WHERE measure = 'OPEN INTEREST') AS total_oi
        FROM s GROUP BY trade_date, product)
      SELECT trade_date, product, call_volume, put_volume, total_volume,
        coalesce(round(put_volume / nullif(call_volume, 0), 4),
                 CASE WHEN call_volume IS NULL THEN published_pc_ratio END) AS volume_pc_ratio,
        published_pc_ratio, call_oi, put_oi, total_oi, round(put_oi / nullif(call_oi, 0), 4) AS oi_pc_ratio, source,
        'cboe_venue' AS scope,
        CASE WHEN product = 'INDEX' AND trade_date < DATE '2006-11-01' THEN 'archive_index_incl_etp'
             WHEN source = 'daily_json' THEN 'json_cboe' ELSE 'csv_cboe' END AS definition
      FROM p''',
  },

  'put_call_opra_daily': {
    'doc': ('All-exchange (OPRA) option volume and put/call ratio per session and class, from option_volume_daily '
            '(2024-02-01 on), beside Cboe\'s own-venue counts for the same family (cboe_put_call_daily EQUITY / ETP / '
            'INDEX) as a cross-check. One row per (trade_date, class): equity (single stocks, delisted ones included), '
            'etp (ETFs/ETNs) and index (SPX, XSP, VIX, ...). opra_to_cboe is ~8-10 for equity and etp; index volume is '
            'effectively absent before 2026 (SPX OPRA / Cboe 0.000 in 2024, 0.008 in 2025, 0.974 in 2026), so read '
            'index rows from 2026 only. Known source gaps: 2024-03-15 (partial session, equity opra_to_cboe ~3), '
            '2024-03-18 and 2025-09-10 (tickers missing); see docs/DATA_GAPS.md.'),
    'requires': ['option_volume_daily', 'cboe_options_daily'],
    'columns': {
      'trade_date': 'Session date.',
      'class': "'equity', 'etp' or 'index' (option_volume_daily.class; 'etf' there is 'etp' here, 'other' is left out).",
      'call_volume': 'Call contracts traded on every U.S. exchange (OPRA bars).',
      'put_volume': 'Put contracts traded on every U.S. exchange.',
      'total_volume': 'call_volume + put_volume.',
      'pc_ratio': 'put_volume / call_volume (4 decimals); NULL when there were no calls.',
      'tickers': 'Underlying tickers with any volume that session.',
      'cboe_call_volume': 'Cboe-venue call contracts for the matching product (cboe_put_call_daily); NULL when missing.',
      'cboe_put_volume': 'Cboe-venue put contracts for the matching product.',
      'cboe_pc_ratio': 'Cboe-venue put/call ratio (cboe_put_call_daily.volume_pc_ratio).',
      'opra_to_cboe': 'total_volume / Cboe-venue call + put volume (4 decimals).',
    },
    'sql': '''
      WITH o AS (
        SELECT trade_date, CASE class WHEN 'etf' THEN 'etp' ELSE class END AS class,
          coalesce(sum(volume) FILTER (WHERE kind = 'C'), 0)::BIGINT AS call_volume,
          coalesce(sum(volume) FILTER (WHERE kind = 'P'), 0)::BIGINT AS put_volume,
          count(DISTINCT ticker)::INTEGER AS tickers
        FROM lake.option_volume_daily WHERE class IN ('equity', 'etf', 'index') GROUP BY ALL),
      c AS (
        SELECT trade_date, lower(product) AS class, call_volume, put_volume, volume_pc_ratio
        FROM lake.cboe_put_call_daily WHERE product IN ('EQUITY', 'ETP', 'INDEX'))
      SELECT o.trade_date, o.class, o.call_volume, o.put_volume, o.call_volume + o.put_volume AS total_volume,
        round(o.put_volume / nullif(o.call_volume, 0), 4) AS pc_ratio, o.tickers,
        c.call_volume AS cboe_call_volume, c.put_volume AS cboe_put_volume, c.volume_pc_ratio AS cboe_pc_ratio,
        round((o.call_volume + o.put_volume) / nullif(c.call_volume + c.put_volume, 0), 4) AS opra_to_cboe
      FROM o LEFT JOIN c USING (trade_date, class)''',
  },

  'factor_returns_daily': {
    'doc': ('Daily Fama-French factor returns from Ken French\'s data library (lake.silver.factor_returns), one row per '
            'session, as fractions (0.0123 = 1.23 %): the 5-factor 2x3 set (mkt_rf, smb, hml, rmw, cma, rf; from '
            '1963-07-01, NULL before) and momentum (mom; from 1926-11-03). Built by French from CRSP: the newest '
            'session lags ~2 months (crsp_vintage), and each weekly reload takes French\'s revisions of older days. '
            'Total market return = mkt_rf + rf. A value French marks missing (-99.99 / -999) is NULL. For a '
            'regression on lake returns, join prices_adjusted on trade_date and subtract rf.'),
    'requires': ['factor_returns'],
    'columns': {
      'trade_date': 'Session date (CRSP trading day).',
      'mkt_rf': 'Market excess return: value-weighted U.S. market (CRSP) minus rf.',
      'smb': 'Small minus big (size), 2x3 sorts of the 5-factor set.',
      'hml': 'High minus low book-to-market (value).',
      'rmw': 'Robust minus weak operating profitability.',
      'cma': 'Conservative minus aggressive investment.',
      'rf': 'Risk-free rate: the daily 1-month T-bill return.',
      'mom': 'Momentum: high minus low prior return (days -250 to -21), from French\'s momentum file.',
      'crsp_vintage': "CRSP month of the newest file behind the row ('YYYYMM').",
    },
    'sql': '''
      WITH f AS (
        SELECT trade_date, factor, return_pct / 100 AS r, crsp_vintage
        FROM lake.silver.factor_returns
        WHERE (dataset = 'F-F_Research_Data_5_Factors_2x3_daily' AND factor IN ('mkt_rf', 'smb', 'hml', 'rmw', 'cma', 'rf'))
           OR (dataset = 'F-F_Momentum_Factor_daily' AND factor = 'mom'))
      SELECT trade_date,
        round(any_value(r) FILTER (WHERE factor = 'mkt_rf'), 6) AS mkt_rf,
        round(any_value(r) FILTER (WHERE factor = 'smb'), 6) AS smb,
        round(any_value(r) FILTER (WHERE factor = 'hml'), 6) AS hml,
        round(any_value(r) FILTER (WHERE factor = 'rmw'), 6) AS rmw,
        round(any_value(r) FILTER (WHERE factor = 'cma'), 6) AS cma,
        round(any_value(r) FILTER (WHERE factor = 'rf'), 6) AS rf,
        round(any_value(r) FILTER (WHERE factor = 'mom'), 6) AS mom,
        max(crsp_vintage) AS crsp_vintage
      FROM f GROUP BY trade_date''',
  },

  'option_bars_clean': {
    'doc': ('Daily option bars (lake.option_bars, 2024-02 onward, ~183M rows) with the traps resolved: ticker '
            '(OCC root mapped to the stock/index symbol: BRKB -> BRK.B, SPXW and SPXO -> SPX), session_date (Cboe '
            'overnight-session bars that Alpaca dates on Sundays/holidays moved to the next trading session), '
            'is_adjusted (non-standard deliverable: do not use a 100x multiplier or the plain stock price) and '
            'is_index, plus calendar and trading-day DTE. One row per (contract, session_date): when several bars '
            'of an overnight-trading index root (SPX, SPXW, SPXO, XSP, VIX, VIXW) fall in one session, they are '
            'merged into one bar (open of the earliest, close of the latest, high/low/volume/trade_count over all, '
            'vwap volume-weighted; bar_date = the latest). Always filter by contract, root or ticker and a date '
            'range (a bar_date range prunes files; session_date alone does not).'),
    'columns': {
      'contract': 'OCC symbol.',
      'root': "OCC root as in the symbol ('AAPL', 'SPXW', 'BRKB', 'APO1').",
      'ticker': "Symbol of the underlying in lake.prices / security_master ('BRK.B'); index roots map to the index ('SPX' for SPX, SPXW and AM-settled SPXO: filter on root for one settlement).",
      'expiration': 'Expiration date.',
      'kind': "'C' or 'P'.",
      'strike': 'Strike, dollars.',
      'bar_date': 'Date Alpaca stamped on the bar (can be a Sunday or holiday for index roots); for a merged index session the latest bar_date (the session itself when it traded in the regular session).',
      'session_date': 'Trading session the bar belongs to (bar_date, or the next session when bar_date is not one). Unique per contract.',
      'open': 'Open, dollars per share of underlying (merged index session: open of the earliest bar, e.g. the Sunday-evening overnight open).',
      'high': 'High (merged: max over the bars).', 'low': 'Low (merged: min over the bars).',
      'close': 'Close (merged: close of the latest bar).',
      'volume': 'Contracts traded (always >= 1: no-trade days have no row; merged: sum over the bars).',
      'vwap': 'Volume-weighted average price (merged: weighted by each bar\'s volume).',
      'trade_count': 'Number of trades (merged: sum).',
      'is_adjusted': 'Root ends in a digit: adjusted contract after a split/merger, deliverable is not 100 shares.',
      'is_index': 'Cboe index root (SPX, SPXW, XSP, VIX, VIXW, NDX, RUT, ...); cash-settled, no stock bars.',
      'dte_days': 'Calendar days from session_date to expiration.',
      'dte_sessions': 'Trading sessions from session_date to the last session on or before expiration.',
    },
    # Two branches: every root without an overnight session, row for row (filters on contract, root and bar_date
    # push into the scan); and the GTH index roots (~2.9M of ~187M bars) grouped by (contract, session), so the
    # Sunday/holiday overnight bar and the session's own bar become one row.
    'sql': f'''
      SELECT o.contract, o.underlying AS root,
        coalesce(CASE WHEN NOT regexp_matches(o.underlying, '[0-9]$') AND o.underlying NOT IN {INDEX_ROOTS}
                      THEN m.ticker END,
                 {INDEX_TICKER}) AS ticker,
        o.expiration, o.kind, o.strike, o.trade_date AS bar_date, s.trade_date AS session_date,
        o.open, o.high, o.low, o.close, o.volume, o.vwap, o.trade_count,
        regexp_matches(o.underlying, '[0-9]$') AS is_adjusted, o.underlying IN {INDEX_ROOTS} AS is_index,
        o.expiration - s.trade_date AS dte_days, ex.session_index - s.session_index AS dte_sessions
      FROM lake.silver.option_bars o
      ASOF LEFT JOIN lake.sessions s ON o.trade_date <= s.trade_date
      ASOF LEFT JOIN lake.sessions ex ON o.expiration >= ex.trade_date
      LEFT JOIN {CLASS_ROOT_MAP} m ON m.root = o.underlying
      WHERE o.underlying NOT IN {GTH_ROOTS}
      UNION ALL
      SELECT g.contract, g.root,
        {GTH_TICKER} AS ticker,
        g.expiration, g.kind, g.strike, g.bar_date, g.session_date,
        g.open, g.high, g.low, g.close, g.volume, g.vwap, g.trade_count,
        regexp_matches(g.root, '[0-9]$') AS is_adjusted, g.root IN {INDEX_ROOTS} AS is_index,
        g.expiration - g.session_date AS dte_days, ex.session_index - g.session_index AS dte_sessions
      FROM (
        SELECT o.contract, o.underlying AS root, o.expiration, o.kind, o.strike, s.trade_date AS session_date,
          any_value(s.session_index) AS session_index, max(o.trade_date) AS bar_date,
          arg_min(o.open, o.trade_date) AS open, max(o.high) AS high, min(o.low) AS low,
          arg_max(o.close, o.trade_date) AS close, sum(o.volume)::BIGINT AS volume,
          CASE WHEN count(*) = 1 THEN any_value(o.vwap)
               ELSE sum(o.vwap * o.volume) FILTER (WHERE o.vwap IS NOT NULL AND o.volume > 0)
                    / nullif(sum(o.volume) FILTER (WHERE o.vwap IS NOT NULL AND o.volume > 0), 0) END AS vwap,
          sum(o.trade_count)::BIGINT AS trade_count
        FROM lake.silver.option_bars o
        ASOF LEFT JOIN lake.sessions s ON o.trade_date <= s.trade_date
        WHERE o.underlying IN {GTH_ROOTS}
        GROUP BY o.contract, o.underlying, o.expiration, o.kind, o.strike, s.trade_date) g
      ASOF LEFT JOIN lake.sessions ex ON g.expiration >= ex.trade_date''',
  },

  'consensus_latest': {
    'doc': ('Latest Yahoo analyst consensus per symbol (lake.analyst_consensus rows from that symbol\'s most recent '
            'observed_at; each Yahoo job stamps its own observed_at, so a global max(observed_at) misses most '
            'symbols). Four rows per symbol: period 0m (current month, with price targets) and -1m..-3m.'),
    'columns': {
      'symbol': 'Ticker.', 'observed_at': 'When this snapshot was fetched (UTC).',
      'period': "'0m' current month, '-1m'..'-3m' earlier months.",
      'strong_buy': 'Analysts at strong buy.', 'buy': 'At buy.', 'hold': 'At hold.', 'sell': 'At sell.',
      'strong_sell': 'At strong sell.',
      'recommendation_mean': '1 = strong buy ... 5 = strong sell (0m only).',
      'recommendation_key': "'strong_buy', 'buy', 'hold', 'underperform', 'sell', 'none' (0m only).",
      'analyst_count': 'Analysts with an opinion (0m only).',
      'target_mean': 'Mean price target, dollars (0m only).', 'target_median': 'Median price target (0m only).',
      'target_high': 'Highest target (0m only).', 'target_low': 'Lowest target (0m only).',
      'current_price': "Yahoo's price at observation (0m only).",
    },
    'sql': '''
      SELECT * FROM lake.silver.analyst_consensus
      QUALIFY observed_at = max(observed_at) OVER (PARTITION BY symbol)''',
  },

  'holders_latest': {
    'doc': ('Latest Yahoo top holders per symbol (lake.top_holders rows from that symbol\'s most recent observed_at): '
            'top 10 institutions and top 10 funds from 13F/N-PORT filings (report_date = filing period) plus listed '
            'insiders. pct_held and pct_change are fractions.'),
    'columns': {
      'symbol': 'Ticker.', 'observed_at': 'When this snapshot was fetched (UTC).',
      'holder_type': "'institution', 'fund' or 'insider'.", 'holder': 'Organization or insider name.',
      'report_date': 'Filing period (institutions/funds) or latest position/transaction date (insiders).',
      'shares': 'Shares held.', 'pct_held': 'Fraction of shares outstanding (institutions/funds).',
      'value': 'Position value, dollars.', 'pct_change': 'Fractional change since the prior report.',
      'relation': "Insider's role (insiders only).", 'last_transaction': "Insider's last transaction (insiders only).",
    },
    'sql': '''
      SELECT * FROM lake.silver.top_holders
      QUALIFY observed_at = max(observed_at) OVER (PARTITION BY symbol)''',
  },

  'eps_ttm': {
    'doc': ('Trailing-twelve-month diluted EPS per SEC filer as it was known on each filing date: the sum of the '
            'latest four fiscal quarters in lake.eps_quarterly filed on or before known_at, on TODAY\'s share basis '
            '(split-normalized, so it divides into prices_adjusted.close_adj). Only when four consecutive quarters '
            'exist (their period ends span <= 300 days). One row per (issuer_cik, known_at). For daily P/E use '
            'valuation_daily.'),
    'columns': {
      'issuer_cik': '10-digit SEC CIK.',
      'known_at': 'Filing date from which this TTM value is known (use from the next session on).',
      'latest_period_end': 'End of the most recent quarter in the sum.',
      'earliest_period_end': 'End of the oldest quarter in the sum.',
      'ttm_eps': "Sum of the four quarterly EPS values, dollars, today's share basis.",
    },
    'sql': '''
      WITH k AS (SELECT DISTINCT issuer_cik, filed_date AS known_at FROM lake.eps_quarterly),
      r AS (
        SELECT k.issuer_cik, k.known_at, q.period_end, q.eps,
          row_number() OVER (PARTITION BY k.issuer_cik, k.known_at ORDER BY q.period_end DESC) AS rn
        FROM k JOIN lake.eps_quarterly q ON q.issuer_cik = k.issuer_cik AND q.filed_date <= k.known_at
          AND q.period_end >= k.known_at - INTERVAL 500 DAY)
      SELECT issuer_cik, known_at, max(period_end) AS latest_period_end, min(period_end) AS earliest_period_end,
        sum(eps) AS ttm_eps
      FROM r WHERE rn <= 4 GROUP BY 1, 2
      HAVING count(*) = 4 AND max(period_end) - min(period_end) <= 300''',
  },

  'valuation_daily': {
    'doc': ('Daily valuation per stock on one consistent share basis: split-normalized close (prices_adjusted.'
            'close_adj), point-in-time trailing EPS (eps_ttm, only filings made before the session) and shares '
            '(shares_outstanding), giving P/E, earnings yield and market cap that do not break across splits. Only '
            'symbols with an SEC CIK (current SEC tickers) have EPS; ttm_eps is NULL when the latest quarter in it '
            'ended more than 220 days before the session (stale). pe is NULL for losses; average earnings_yield '
            'instead of pe across stocks, or use sum(market_cap) / sum(market_cap / pe) for a sector P/E. Always '
            'filter by symbol, sector or trade_date.'),
    'requires': ['corporate_events'],  # reads prices_adjusted, which is not created before corporate_events has rows
    'columns': {
      'symbol': 'Ticker.', 'trade_date': 'Session date.',
      'issuer_cik': '10-digit SEC CIK.', 'sector': 'Yahoo sector.', 'industry': 'Yahoo industry.',
      'close': 'Raw close, dollars.', 'close_adj': "Split-adjusted close on today's share basis.",
      'ttm_eps': "Trailing-twelve-month diluted EPS on today's basis, known before trade_date; NULL if stale or missing.",
      'eps_known_at': 'Filing date the ttm_eps value comes from.',
      'pe': 'close_adj / ttm_eps; NULL when ttm_eps <= 0 or missing.',
      'earnings_yield': 'ttm_eps / close_adj (negative for losses).',
      'shares': "Shares outstanding on today's basis from the latest filing before trade_date.",
      'market_cap': 'close_adj * shares, dollars.',
    },
    'sql': '''
      WITH m AS (SELECT symbol, issuer_cik, sector, industry FROM lake.security_master WHERE issuer_cik IS NOT NULL)
      SELECT p.symbol, p.trade_date, m.issuer_cik, m.sector, m.industry, p.close, p.close_adj,
        CASE WHEN t.latest_period_end >= p.trade_date - INTERVAL 220 DAY THEN t.ttm_eps END AS ttm_eps,
        t.known_at AS eps_known_at,
        CASE WHEN t.latest_period_end >= p.trade_date - INTERVAL 220 DAY AND t.ttm_eps > 0
             THEN p.close_adj / t.ttm_eps END AS pe,
        CASE WHEN t.latest_period_end >= p.trade_date - INTERVAL 220 DAY THEN t.ttm_eps / p.close_adj END AS earnings_yield,
        s.shares, p.close_adj * s.shares AS market_cap
      FROM lake.prices_adjusted p
      JOIN m ON m.symbol = p.symbol
      ASOF LEFT JOIN lake.eps_ttm t ON t.issuer_cik = m.issuer_cik AND p.trade_date > t.known_at
      ASOF LEFT JOIN lake.shares_outstanding s ON s.issuer_cik = m.issuer_cik AND p.trade_date > s.filed_date''',
  },

  'listing_risk_daily': {
    'doc': ('Exchange $1-rule status per stock per session, for backtest filters and exit/short signals. Nasdaq and '
            'NYSE send a deficiency notice after 30 consecutive closes under $1; the company then has 180 days to '
            'regain 10 consecutive closes at $1 or more, usually via a reverse split. Here a stock is in deficiency '
            'from its 30th straight close under $1 until 10 straight closes at $1 or more. 2016-2025 history: 38% of '
            'breaches were followed by a reverse split within a year and ~4.5% stopped trading. Uses raw closing '
            'trades (Nasdaq uses the closing bid, so streaks can be off by a day near $1). OTC stocks are not '
            'subject to the rule (listed = false, never in deficiency). Signals are known after the close: act on '
            'the next session. Typical filters: WHERE NOT deficiency (exclude), or WHERE deficiency_entry (signal).'),
    'columns': {
      'symbol': 'Ticker.', 'trade_date': 'Session date.', 'close': 'Raw close, dollars.',
      'listed': 'False for OTC symbols (exchange listing rules do not apply).',
      'is_penny': 'Raw close under $5.',
      'below_1_streak': 'Consecutive sessions (ending today) closing under $1; 0 when today closed at $1 or more.',
      'above_1_streak': 'Consecutive sessions (ending today) closing at $1 or more; 0 when today closed under $1.',
      'deficiency': 'In breach of the $1 rule: reached 30 straight closes under $1 and has not yet had 10 straight closes at $1+.',
      'deficiency_entry': 'True only on the session the stock entered deficiency (30th straight close under $1): the exit/short signal day.',
      'deficiency_since': 'Session the current deficiency began; NULL when not in deficiency.',
      'cure_deadline': 'deficiency_since + 180 calendar days (when a delisting determination typically follows).',
      'days_in_deficiency': 'Calendar days since deficiency_since.',
    },
    'sql': f'''
      WITH m AS (SELECT symbol, coalesce(exchange, '') <> 'OTC' AS listed FROM lake.security_master),
      p AS (SELECT symbol, trade_date, close, close < 1 AS below FROM lake.silver.prices WHERE {RAW_SIP}),
      g AS (
        SELECT *, sum(CASE WHEN below THEN 0 ELSE 1 END) OVER w AS run_below, sum(CASE WHEN below THEN 1 ELSE 0 END) OVER w AS run_above
        FROM p WINDOW w AS (PARTITION BY symbol ORDER BY trade_date)),
      s AS (
        SELECT *, count(*) FILTER (WHERE below) OVER (PARTITION BY symbol, run_below ORDER BY trade_date) AS below_1_streak,
          count(*) FILTER (WHERE NOT below) OVER (PARTITION BY symbol, run_above ORDER BY trade_date) AS above_1_streak
        FROM g),
      e AS (
        SELECT *, max(CASE WHEN below AND below_1_streak = 30 THEN trade_date END) OVER w AS last_entry,
          max(CASE WHEN NOT below AND above_1_streak = 10 THEN trade_date END) OVER w AS last_cure
        FROM s WINDOW w AS (PARTITION BY symbol ORDER BY trade_date ROWS UNBOUNDED PRECEDING)),
      d AS (
        SELECT e.*, coalesce(m.listed, true) AS listed,
          coalesce(m.listed, true) AND e.last_entry IS NOT NULL AND (e.last_cure IS NULL OR e.last_cure < e.last_entry) AS deficiency
        FROM e LEFT JOIN m USING (symbol))
      SELECT symbol, trade_date, close, listed, close < 5 AS is_penny, below_1_streak, above_1_streak, deficiency,
        deficiency AND trade_date = last_entry AS deficiency_entry,
        CASE WHEN deficiency THEN last_entry END AS deficiency_since,
        CASE WHEN deficiency THEN (last_entry + INTERVAL 180 DAY)::DATE END AS cure_deadline,
        CASE WHEN deficiency THEN trade_date - last_entry END AS days_in_deficiency
      FROM d''',
  },

  'options_derived': {
    'doc': ('Per-contract analytics for lake.options_eod snapshots (indicative feed, live runs only: 16 strikes '
            'near spot for 8 stocks, 0-60 DTE chains for SPY/SPX/SPXW): spot, DTE, moneyness, spread and the '
            'nearest par yield. Spot is the latest raw close on or '
            'before session_date for the underlying ticker (OCC root mapped to the ticker, so BRKB prices '
            'off BRK.B); contracts with no stock prices (index options, adjusted roots) are dropped. Volume comes '
            'from the same-session option bar when the snapshot has none.'),
    'columns': {
      'contract': 'OCC symbol.', 'session_date': 'Snapshot session.', 'snapshot_at': 'Quote time (UTC).',
      'underlying_price': 'Raw close on or before session_date, dollars.', 'dte': 'Calendar days to expiration.',
      'moneyness': 'underlying_price / strike.', 'bid_ask_spread': 'ask - bid, dollars.',
      'spread_pct': 'Spread / mid.', 'iv': 'Implied vol (fraction).', 'delta': 'Delta.',
      'volume_oi_ratio': 'volume / open_interest.',
      'risk_free_rate': 'Nearest 1M/3M/6M/1Y/2Y par yield to DTE, as a fraction.',
      'calculation_version': 'Version label of this calculation.',
    },
    'sql': f'''
    WITH e AS (
      SELECT *, {OCC_ROOT} AS underlying, (expiration - session_date) AS dte,
        CASE WHEN expiration - session_date <= 60 THEN '1M'
             WHEN expiration - session_date <= 136 THEN '3M'
             WHEN expiration - session_date <= 273 THEN '6M'
             WHEN expiration - session_date <= 547 THEN '1Y' ELSE '2Y' END AS rate_tenor
      FROM lake.silver.options_eod WHERE strike > 0)
    SELECT e.contract, e.session_date, e.quote_ts AS snapshot_at, p.close AS underlying_price,
      e.dte, p.close / e.strike AS moneyness, e.ask - e.bid AS bid_ask_spread,
      (e.ask - e.bid) / nullif((e.ask + e.bid) / 2, 0) AS spread_pct, e.iv, e.delta,
      e.bar_volume / nullif(e.open_interest, 0) AS volume_oi_ratio,
      t.yield_percent / 100 AS risk_free_rate, 'v3_sql_mapped_root' AS calculation_version
    FROM (SELECT e.*, coalesce(m.ticker, e.underlying) AS ticker, coalesce(e.volume, b.volume) AS bar_volume
          FROM e
          LEFT JOIN {CLASS_ROOT_MAP} m ON m.root = e.underlying
          LEFT JOIN lake.silver.option_bars b ON b.contract = e.contract AND b.trade_date = e.session_date) e
    ASOF JOIN (SELECT symbol, trade_date, close FROM lake.silver.prices WHERE {RAW_SIP}) p
      ON p.symbol = e.ticker AND p.trade_date <= e.session_date
    ASOF LEFT JOIN lake.silver.treasury_yields t
      ON t.tenor = e.rate_tenor AND t.rate_date <= e.session_date''',
  },

  'options_surface_summary': {
    'doc': ('Volatility-surface summary per (underlying, session_date, expiration) from lake.options_eod: ATM IV '
            '(strike with |delta| nearest 0.5), 25-delta put/call IV (nearest strike within +/-0.07 delta, else '
            'NULL), risk reversal, butterfly and put/call open-interest ratio. Only the snapshot strikes are '
            'included (16 near spot; SPY/SPX/SPXW chains 75-105% of spot), so the OI ratio is not chain-wide. '
            'SPX/SPXW snapshots carry no iv/delta, so their IV columns are NULL. Indicative feed.'),
    'columns': {
      'underlying': 'OCC root.', 'session_date': 'Snapshot session.', 'expiration': 'Expiration date.',
      'atm_iv': 'IV nearest 50 delta.', 'put_25d_iv': 'Put IV nearest 25 delta.', 'call_25d_iv': 'Call IV nearest 25 delta.',
      'risk_reversal_25d': 'call_25d_iv - put_25d_iv.', 'butterfly_25d': '(call_25d_iv + put_25d_iv) / 2 - atm_iv.',
      'put_call_oi_ratio': 'Put OI / call OI over the snapshot strikes.', 'calculation_version': 'Version label.',
    },
    'sql': f'''
    WITH g AS (
      SELECT {OCC_ROOT} AS underlying, session_date, expiration,
        arg_min(iv, abs(abs(delta) - 0.5)) FILTER (WHERE iv IS NOT NULL AND delta IS NOT NULL) AS atm_iv,
        arg_min(iv, abs(abs(delta) - 0.25)) FILTER (WHERE kind = 'P' AND iv IS NOT NULL
          AND abs(abs(delta) - 0.25) <= 0.07) AS put_25d_iv,
        arg_min(iv, abs(abs(delta) - 0.25)) FILTER (WHERE kind = 'C' AND iv IS NOT NULL
          AND abs(abs(delta) - 0.25) <= 0.07) AS call_25d_iv,
        coalesce(sum(open_interest) FILTER (WHERE kind = 'P'), 0)
          / nullif(sum(open_interest) FILTER (WHERE kind = 'C'), 0) AS put_call_oi_ratio
      FROM lake.silver.options_eod GROUP BY ALL)
    SELECT underlying, session_date, expiration, atm_iv, put_25d_iv, call_25d_iv,
      call_25d_iv - put_25d_iv AS risk_reversal_25d,
      (call_25d_iv + put_25d_iv) / 2 - atm_iv AS butterfly_25d,
      put_call_oi_ratio, 'v2_sql_nearest_delta' AS calculation_version
    FROM g''',
  },

  'rates_daily': {
    'doc': ('US Treasury par yield curve per trading session, as FRACTIONS (0.0525 = 5.25%), for cash interest, '
            'margin loans and option pricing. One row per lake.sessions session from 1990-01-02 to the latest Treasury '
            'date. Sessions when the bond market was closed but stocks traded (Columbus Day, Veterans Day; ~76 rows) '
            'carry the previous published curve: yield_date says which day it is from (at most 3 days back). '
            'short_rate is the 1-month bill, or the 3-month before 2001-07-31 when Treasury did not publish a 1M. '
            'A tenor Treasury did not publish that day is NULL: 2M starts 2018-10-16, 4M 2022-10-19, 20Y 1993-10-01, '
            'and 30Y is missing 2002-02-19 to 2006-02-08. For a rate matched to an option\'s expiry, interpolate '
            'linearly between the published tenors around its DTE.'),
    'requires': ['treasury_yields'],
    'columns': {
      'trade_date': 'Session date. Unique.',
      'yield_date': 'Treasury date the curve comes from (= trade_date except on bond-market holidays).',
      'short_rate': 'r_1m, else r_3m (before 2001-07-31). Never NULL. Use it for cash interest and margin rates.',
      'short_rate_tenor': "'1M' or '3M': which tenor short_rate is.",
      'r_1m': '1-month par yield.', 'r_2m': '2-month (from 2018-10-16).', 'r_3m': '3-month.',
      'r_4m': '4-month (from 2022-10-19).', 'r_6m': '6-month.', 'r_1y': '1-year.', 'r_2y': '2-year.',
      'r_3y': '3-year.', 'r_5y': '5-year.', 'r_7y': '7-year.', 'r_10y': '10-year.',
      'r_20y': '20-year (from 1993-10-01).', 'r_30y': '30-year (NULL 2002-02-19 to 2006-02-08).',
      'slope_10y_2y': 'r_10y - r_2y (negative = inverted curve).',
      'slope_10y_3m': 'r_10y - r_3m (the Fed\'s recession-signal spread).',
    },
    'sql': '''
      WITH y AS (
        PIVOT (SELECT rate_date, tenor, yield_percent / 100 AS y FROM lake.silver.treasury_yields
               WHERE curve_type = 'par_nominal')
        ON tenor IN ('1M', '2M', '3M', '4M', '6M', '1Y', '2Y', '3Y', '5Y', '7Y', '10Y', '20Y', '30Y')
        USING max(y) GROUP BY rate_date),
      s AS (
        SELECT trade_date FROM lake.sessions
        WHERE trade_date >= DATE '1990-01-02' AND trade_date <= (SELECT max(rate_date) FROM y))
      SELECT s.trade_date, y.rate_date AS yield_date,
        coalesce(y."1M", y."3M") AS short_rate, CASE WHEN y."1M" IS NOT NULL THEN '1M' ELSE '3M' END AS short_rate_tenor,
        y."1M" AS r_1m, y."2M" AS r_2m, y."3M" AS r_3m, y."4M" AS r_4m, y."6M" AS r_6m, y."1Y" AS r_1y,
        y."2Y" AS r_2y, y."3Y" AS r_3y, y."5Y" AS r_5y, y."7Y" AS r_7y, y."10Y" AS r_10y, y."20Y" AS r_20y,
        y."30Y" AS r_30y, y."10Y" - y."2Y" AS slope_10y_2y, y."10Y" - y."3M" AS slope_10y_3m
      FROM s ASOF LEFT JOIN y ON y.rate_date <= s.trade_date''',
  },

  'market_regime_daily': {
    'doc': ('Market regime per session for backtest filters: index closes (SPX, NDX, RUT, VIX, VIX3M, VIX9D, VVIX, SKEW, '
            'VIX6M, VIX1Y from lake.silver.index_prices) plus VIX term structure, VIX percentile, SPX realized vol, '
            'trend, drawdown and the variance risk premium. One row per lake.sessions session from 2000-01-03 to the '
            'latest index date. Windows count sessions (rows) and give NULL until the window is full (VIX3M starts '
            '2006-07-17, VIX9D 2011-01-03, VVIX 2007-01-03, VIX6M 2008-01-02, VIX1Y 2007-01-03). Values are end-of-day: a signal on trade_date can be acted on at the next '
            'session. Index closes keep Yahoo float32 precision (2386.1298828125); round for display.'),
    'requires': ['index_prices'],
    'columns': {
      'trade_date': 'Session date.',
      'spx': 'S&P 500 close.', 'ndx': 'Nasdaq-100 close.', 'rut': 'Russell 2000 close.',
      'vix': 'Cboe VIX close (30-day SPX implied vol, vol points).', 'vix3m': 'Cboe VIX3M close (3-month).',
      'vix9d': 'Cboe VIX9D close (9-day).', 'vvix': 'Cboe VVIX close (vol of VIX).', 'skew': 'Cboe SKEW close.',
      'vix_term': 'vix / vix3m: below 1 = contango (calm), above 1 = backwardation (stress).',
      'vix_contango': 'vix < vix3m; NULL when either is missing.',
      'vix_pct_252': ('VIX percentile in the trailing 252 sessions (this one included): share of the other 251 closes '
                      'below today\'s, 0 (lowest) to 1 (highest); NULL until 252 VIX closes exist.'),
      'spx_ret': 'SPX close / previous session close - 1.',
      'spx_rv20': 'Annualized realized vol: sample stdev of the last 20 daily SPX log returns x sqrt(252), a fraction.',
      'spx_rv60': 'Same over 60 returns.',
      'spx_sma200': 'Mean SPX close over the last 200 sessions (this one included).',
      'spx_vs_sma200': 'spx / spx_sma200 - 1 (trend filter: > 0 above the 200-day average).',
      'spx_drawdown': 'spx / highest SPX close since 2000-01-03 - 1 (0 at a new high; -0.34 on 2020-03-23).',
      'vrp20': 'vix / 100 - spx_rv20: implied minus realized vol (variance risk premium proxy); negative in panics.',
      'vix6m': 'Cboe VIX6M close (6-month SPX implied vol; Yahoo ^VIX6M), from 2008-01-02.',
      'vix1y': ('Cboe VIX1Y close (1-year SPX implied vol; Cboe daily CSV, yahoo_symbol cboe:VIX1Y), from 2007-01-03. '
                'Cboe gives close-only bars (O = H = L = C) until about 2018-03.'),
    },
    'sql': '''
      WITH ix AS (
        SELECT trade_date,
          max(close) FILTER (WHERE symbol = 'SPX') AS spx, max(close) FILTER (WHERE symbol = 'NDX') AS ndx,
          max(close) FILTER (WHERE symbol = 'RUT') AS rut, max(close) FILTER (WHERE symbol = 'VIX') AS vix,
          max(close) FILTER (WHERE symbol = 'VIX3M') AS vix3m, max(close) FILTER (WHERE symbol = 'VIX9D') AS vix9d,
          max(close) FILTER (WHERE symbol = 'VVIX') AS vvix, max(close) FILTER (WHERE symbol = 'SKEW') AS skew,
          max(close) FILTER (WHERE symbol = 'VIX6M') AS vix6m, max(close) FILTER (WHERE symbol = 'VIX1Y') AS vix1y
        FROM lake.silver.index_prices GROUP BY 1),
      b AS (
        SELECT s.trade_date, ix.spx, ix.ndx, ix.rut, ix.vix, ix.vix3m, ix.vix9d, ix.vvix, ix.skew, ix.vix6m, ix.vix1y
        FROM lake.sessions s LEFT JOIN ix USING (trade_date)
        WHERE s.trade_date >= DATE '2000-01-01'
          AND s.trade_date <= (SELECT max(trade_date) FROM lake.silver.index_prices)),
      r AS (
        SELECT *, spx / lag(spx) OVER (ORDER BY trade_date) - 1 AS spx_ret,
          ln(spx / lag(spx) OVER (ORDER BY trade_date)) AS spx_lr
        FROM b),
      w AS (
        SELECT *,
          list(vix) OVER (ORDER BY trade_date ROWS 251 PRECEDING) AS vix_252,
          stddev_samp(spx_lr) OVER (ORDER BY trade_date ROWS 19 PRECEDING) AS sd20,
          count(spx_lr) OVER (ORDER BY trade_date ROWS 19 PRECEDING) AS n20,
          stddev_samp(spx_lr) OVER (ORDER BY trade_date ROWS 59 PRECEDING) AS sd60,
          count(spx_lr) OVER (ORDER BY trade_date ROWS 59 PRECEDING) AS n60,
          avg(spx) OVER (ORDER BY trade_date ROWS 199 PRECEDING) AS sma200,
          count(spx) OVER (ORDER BY trade_date ROWS 199 PRECEDING) AS n200,
          max(spx) OVER (ORDER BY trade_date ROWS UNBOUNDED PRECEDING) AS spx_peak
        FROM r)
      SELECT trade_date, spx, ndx, rut, vix, vix3m, vix9d, vvix, skew,
        vix / vix3m AS vix_term, vix < vix3m AS vix_contango,
        CASE WHEN vix IS NOT NULL AND len(list_filter(vix_252, lambda x: x IS NOT NULL)) = 252
             THEN len(list_filter(vix_252, lambda x: x < vix)) / 251 END AS vix_pct_252,
        spx_ret,
        CASE WHEN n20 = 20 THEN sd20 * sqrt(252) END AS spx_rv20,
        CASE WHEN n60 = 60 THEN sd60 * sqrt(252) END AS spx_rv60,
        CASE WHEN n200 = 200 THEN sma200 END AS spx_sma200,
        CASE WHEN n200 = 200 THEN spx / sma200 - 1 END AS spx_vs_sma200,
        spx / spx_peak - 1 AS spx_drawdown,
        vix / 100 - CASE WHEN n20 = 20 THEN sd20 * sqrt(252) END AS vrp20,
        vix6m, vix1y
      FROM w''',
  },

  'macro_calendar_daily': {
    'doc': ('Macro event calendar per session (from lake.silver.macro_events: FOMC, CPI, NFP release dates, 2016 '
            'onward plus scheduled dates into 2027) for filters like "skip entries 2 sessions before FOMC". One row '
            'per session from the first to the last event. Each event belongs to its session: the event date, or the '
            'next session when the date is not one (the Sunday 2020-03-15 FOMC belongs to 2020-03-16). next_* is the '
            'next event whose session is on or after trade_date, so sessions_to_* = 0 exactly on is_*_day. FOMC '
            'includes unscheduled meetings and notation votes (2019-10-11, March 2020, 2020-08-27, 2025-08-22); the '
            '*_scheduled columns skip those (detail containing "unscheduled").'),
    'requires': ['macro_events'],
    'columns': {
      'trade_date': 'Session date.',
      'next_fomc': 'Date of the next FOMC event (any kind) on or after this session.',
      'sessions_to_fomc': 'Sessions from trade_date to that event\'s session (session_index difference; 0 = today).',
      'days_to_fomc': 'Calendar days to next_fomc (0 on the day; never negative).',
      'next_fomc_scheduled': 'Date of the next SCHEDULED FOMC decision (unscheduled meetings and notation votes skipped).',
      'sessions_to_fomc_scheduled': 'Sessions to next_fomc_scheduled.',
      'days_to_fomc_scheduled': 'Calendar days to next_fomc_scheduled.',
      'prev_fomc': 'Date of the latest FOMC event whose session is before trade_date.',
      'next_cpi': 'Date of the next CPI release on or after this session.',
      'sessions_to_cpi': 'Sessions to next_cpi.', 'days_to_cpi': 'Calendar days to next_cpi.',
      'next_nfp': 'Date of the next Employment Situation (NFP) release on or after this session.',
      'sessions_to_nfp': 'Sessions to next_nfp.', 'days_to_nfp': 'Calendar days to next_nfp.',
      'is_fomc_day': 'An FOMC event belongs to this session (statement 14:00 ET; unscheduled ones at other times).',
      'fomc_scheduled': 'On an FOMC day: true for a scheduled meeting, false for an unscheduled one or notation vote; NULL on other days.',
      'is_cpi_day': 'CPI is released this session (08:30 ET, before the open).',
      'is_nfp_day': 'Employment Situation is released this session (08:30 ET, before the open).',
    },
    'sql': '''
      WITH e AS (
        SELECT m.event_type, m.event_date, coalesce(m.detail, '') NOT ILIKE '%unscheduled%' AS scheduled,
          s.trade_date AS event_session, s.session_index AS event_index
        FROM lake.silver.macro_events m
        ASOF JOIN lake.sessions s ON m.event_date <= s.trade_date),
      fomc AS (SELECT * FROM e WHERE event_type = 'FOMC'),
      fomc_s AS (SELECT * FROM e WHERE event_type = 'FOMC' AND scheduled),
      cpi AS (SELECT * FROM e WHERE event_type = 'CPI'),
      nfp AS (SELECT * FROM e WHERE event_type = 'NFP'),
      d AS (
        SELECT trade_date, session_index FROM lake.sessions
        WHERE trade_date >= (SELECT min(event_date) FROM e) AND trade_date <= (SELECT max(event_session) FROM e))
      SELECT d.trade_date,
        f.event_date AS next_fomc, f.event_index - d.session_index AS sessions_to_fomc,
        greatest(f.event_date - d.trade_date, 0) AS days_to_fomc,
        fs.event_date AS next_fomc_scheduled, fs.event_index - d.session_index AS sessions_to_fomc_scheduled,
        greatest(fs.event_date - d.trade_date, 0) AS days_to_fomc_scheduled,
        pf.event_date AS prev_fomc,
        c.event_date AS next_cpi, c.event_index - d.session_index AS sessions_to_cpi,
        greatest(c.event_date - d.trade_date, 0) AS days_to_cpi,
        n.event_date AS next_nfp, n.event_index - d.session_index AS sessions_to_nfp,
        greatest(n.event_date - d.trade_date, 0) AS days_to_nfp,
        coalesce(f.event_session = d.trade_date, false) AS is_fomc_day,
        CASE WHEN f.event_session = d.trade_date THEN f.scheduled END AS fomc_scheduled,
        coalesce(c.event_session = d.trade_date, false) AS is_cpi_day,
        coalesce(n.event_session = d.trade_date, false) AS is_nfp_day
      FROM d
      ASOF LEFT JOIN fomc f ON d.trade_date <= f.event_session
      ASOF LEFT JOIN fomc_s fs ON d.trade_date <= fs.event_session
      ASOF LEFT JOIN fomc pf ON d.trade_date > pf.event_session
      ASOF LEFT JOIN cpi c ON d.trade_date <= c.event_session
      ASOF LEFT JOIN nfp n ON d.trade_date <= n.event_session''',
  },

  'iv_rank_daily': {
    'doc': ('IV rank and IV percentile per ticker per session over lake.iv_daily (30-day ATM implied vol, every '
            'optionable underlying plus SPX, 2024-02 onward), computed on read so they never go stale. Two windows, '
            'both ending at this row and counting only sessions the ticker has an iv_daily row (thin names skip '
            'days, so check the obs_ counts): _252 = the ticker\'s iv30 values within the last 365 calendar days '
            '(up to ~252), NULL while obs_252 < 60; _all = every value since the ticker\'s first row (expanding, '
            'from 2024-02), NULL while obs_all < 20, so a rank exists early on but over a shorter window. Typical '
            'filters: sell premium WHERE iv_rank_252 > 0.5, avoid WHERE iv_pct_252 < 0.2; add obs_252 >= 200 for '
            'a full year.'),
    'requires': ['iv_daily'],
    'columns': {
      'ticker': 'Underlying symbol (iv_daily.ticker).', 'trade_date': 'Session date.',
      'spot': 'Raw close of the underlying.', 'iv30': '30-day ATM implied vol, fraction (iv_daily.iv30).',
      'iv_min_252': 'Lowest iv30 in the 365-day window (NULL while obs_252 < 60).',
      'iv_max_252': 'Highest iv30 in the 365-day window (NULL while obs_252 < 60).',
      'iv_rank_252': '(iv30 - iv_min_252) / (iv_max_252 - iv_min_252): 0 at the low, 1 at the high; NULL while obs_252 < 60.',
      'iv_pct_252': 'Share of the other obs_252 - 1 window values below iv30: 0 (lowest) to 1 (highest); NULL while obs_252 < 60.',
      'obs_252': 'iv30 values in the window: this ticker\'s iv_daily rows in the last 365 calendar days, this one included (~252 when every session has one).',
      'iv_rank_all': '(iv30 - min) / (max - min) over every iv30 since the ticker\'s first row; NULL while obs_all < 20.',
      'iv_pct_all': 'Share of the other obs_all - 1 values since the first row below iv30; NULL while obs_all < 20.',
      'obs_all': 'iv30 values since the ticker\'s first iv_daily row, this one included.',
    },
    'sql': '''
      WITH w AS (
        SELECT ticker, trade_date, spot, iv30,
          min(iv30) OVER y AS y_min, max(iv30) OVER y AS y_max, count(iv30) OVER y AS obs_252,
          rank(ORDER BY iv30) OVER y AS y_rank,
          min(iv30) OVER a AS a_min, max(iv30) OVER a AS a_max, count(iv30) OVER a AS obs_all,
          rank(ORDER BY iv30) OVER a AS a_rank
        FROM lake.iv_daily
        WINDOW y AS (PARTITION BY ticker ORDER BY trade_date RANGE BETWEEN INTERVAL 364 DAYS PRECEDING AND CURRENT ROW),
               a AS (PARTITION BY ticker ORDER BY trade_date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW))
      SELECT ticker, trade_date, spot, iv30,
        CASE WHEN obs_252 >= 60 THEN y_min END AS iv_min_252,
        CASE WHEN obs_252 >= 60 THEN y_max END AS iv_max_252,
        CASE WHEN obs_252 >= 60 AND iv30 IS NOT NULL THEN (iv30 - y_min) / nullif(y_max - y_min, 0) END AS iv_rank_252,
        CASE WHEN obs_252 >= 60 AND iv30 IS NOT NULL THEN (y_rank - 1) / (obs_252 - 1) END AS iv_pct_252,
        obs_252,
        CASE WHEN obs_all >= 20 AND iv30 IS NOT NULL THEN (iv30 - a_min) / nullif(a_max - a_min, 0) END AS iv_rank_all,
        CASE WHEN obs_all >= 20 AND iv30 IS NOT NULL THEN (a_rank - 1) / (obs_all - 1) END AS iv_pct_all,
        obs_all
      FROM w''',
  },

  'news_symbols': {
    'doc': ('Alpaca news exploded to one row per (article, tagged ticker) from lake.silver.news, with the session '
            'each article can first affect and the ticker the company uses today. ~4.1M rows over ~2.19M articles '
            '(2015-01-01 on); the ~101k market-wide articles with no symbols are not here (use lake.silver.news). '
            'session_date = the first session whose close (sessions.close_at, 13:00 ET on early closes) is at or '
            'after created_at: news up to the close counts for that session, news after it or on a weekend/holiday '
            'for the next one. A decision at a session\'s close may use only rows with session_date <= that session. '
            'symbol is the ticker as tagged at publication, so renamed companies split (FB until 2022-06, then '
            'META); current_symbol maps it through lake.ticker_history (Alpaca name changes): the span the ticker was '
            'in use on the article\'s ET date gives that security\'s ticker today, following the whole rename chain '
            '(FB -> META, SQ -> XYZ, HCP -> PEAK -> DOC). After a ticker\'s last rename away, later tags are treated as '
            'legacy tags of the same company (FB in 2023 -> META) unless the ticker is a current SEC ticker of '
            'someone else (AI after 2020-10 is C3.ai, not Arlington/AAIC). Otherwise current_symbol = symbol. Ticker '
            'reuse that Alpaca recorded no rename for (DOC was Physicians Realty before 2024-03) and crypto tags '
            '(BTC, ETHUSD) are not resolved. An article tagged both FB and META gives two rows with current_symbol '
            'META: count(DISTINCT id) to count articles. Filter by current_symbol, or by created_at (the table is '
            'sorted by it, so a created_at range prunes files; session_date does not).'),
    'requires': ['news', 'trading_calendar', 'actions', 'issuer_ticker_map', 'issuer_links'],
    'columns': {
      'id': 'lake.news.id (article id); repeats once per tagged ticker.',
      'symbol': "Ticker as tagged at publication, trimmed ('FB' for 2015-2022 Facebook news; crypto tags like 'ETHUSD' kept).",
      'current_symbol': 'Ticker that security uses today (see doc); equals symbol when no rename applies.',
      'issuer_cik': "10-digit SEC CIK of current_symbol: SEC's current ticker map, else lake.issuer_links; NULL for funds, crypto and unmatched names.",
      'created_at': 'Publication instant (UTC), the point-in-time known-at.',
      'session_date': 'First session whose close is at or after created_at (see doc).',
      'headline': 'Article headline.',
      'author': "Byline or provider ('Benzinga Newsdesk', 'Benzinga'); NULL for fiscal.ai articles.",
      'source': "Provider as Alpaca sends it: '' before 2022, then 'benzinga'; 'fiscal.ai' from 2026.",
      'url': 'Link to the full article.',
    },
    'sql': f'''
      WITH a AS (
        SELECT id, created_at, (created_at AT TIME ZONE {ET})::DATE AS et_date, headline, author, source, url,
          unnest(list_distinct(list_filter(list_transform(string_split(symbols, ','), lambda x: trim(x)),
                                           lambda x: x <> ''))) AS symbol
        FROM lake.silver.news WHERE symbols <> ''),
      sec AS (SELECT {SEC_TICKER} AS symbol, min(issuer_cik) AS issuer_cik
              FROM lake.silver.issuer_ticker_map GROUP BY 1),
      th AS (  -- one span per (symbol, end): ticker_history repeats some spans with different starts
        SELECT symbol, coalesce(valid_to, DATE '9999-12-31') AS valid_to,
          min(coalesce(valid_from, DATE '0001-01-01')) AS valid_from, min(current_symbol) AS current_symbol
        FROM lake.ticker_history GROUP BY 1, 2),
      m AS (
        SELECT a.*, CASE
            WHEN c.valid_from <= a.et_date THEN c.current_symbol  -- the span in use on that day
            WHEN c.symbol IS NULL AND p.symbol IS NOT NULL         -- after its last rename away: a legacy tag,
                 AND a.symbol NOT IN (SELECT symbol FROM sec)      -- unless a current SEC registrant reuses it
              THEN p.current_symbol
            ELSE a.symbol END AS current_symbol
        FROM a
        ASOF LEFT JOIN th c ON c.symbol = a.symbol AND a.et_date <= c.valid_to  -- first span ending on/after the day
        ASOF LEFT JOIN th p ON p.symbol = a.symbol AND a.et_date > p.valid_to)  -- last span that ended before it
      SELECT m.id, m.symbol, m.current_symbol, coalesce(c.issuer_cik, l.issuer_cik) AS issuer_cik,
        m.created_at, s.trade_date AS session_date, m.headline, m.author, m.source, m.url
      FROM m
      ASOF LEFT JOIN (SELECT trade_date, close_at FROM lake.sessions) s ON m.created_at <= s.close_at
      LEFT JOIN sec c ON c.symbol = m.current_symbol
      LEFT JOIN lake.issuer_links l ON l.symbol = m.current_symbol''',
  },

  'optionsdx_spx_quotes': {
    'doc': ('SPX end-of-day option quotes from OptionsDX, 2010-2023 (no 2014, no 2021-01..06), one row per '
            '(quote_date, expiration, strike, kind): lake.silver.optionsdx_spx_eod (sessions only, no crossed or '
            'negative quotes) plus mid, spread, spread_pct and the inferred settlement style. Quotes are the 16:00 ET '
            'snapshot; greeks and IV are the vendor\'s. Use it to backtest SPX premium selling on real bid/ask. '
            'TRAPS: (1) one series per (expiration, '
            'strike): the standard monthly is the AM-settled SPX contract, dated by the vendor on its last trading '
            'day (Thursday) until 2016-08 and on its settlement Friday from 2016-09; its Friday rows repeat the '
            'Thursday quotes (deep ITM calls imply the Thursday close, a median 1.9 points off it), not the 16:00 '
            'index, so settle AM rows on the opening '
            'settlement value, never on the expiration-day 16:00 quote. Every other expiration is the PM-settled '
            'SPXW series (weeklies, end-of-month, Mon/Wed, and Tue/Thu dailies from 2022). settlement_inferred '
            'encodes this rule; 2023-10-20 looks PM-settled and is marked PM. settlement_date and settlement_value '
            'solve it: an AM row settles on Cboe\'s SPX special opening quotation (SET, index_prices symbol SET) of '
            'its settlement morning, a PM row on the SPX close of its expiration (NULL in a few cases, see the '
            'column). (2) bid = 0 is a real no-bid quote '
            '(bid_zero; 6.6% of rows): sell at the bid, not the mid. (3) No open interest. (4) Quote dates '
            'missing in the source: 31 sessions (e.g. 2011-01-19..25, 2022-06-17). (5) Personal-use license: never '
            'redistribute or export the rows. Filter by a quote_date range (prunes by year).'),
    'requires': ['optionsdx_spx_eod', 'trading_calendar', 'index_prices'],
    'columns': {
      'quote_date': 'Session of the quote (US/Eastern).',
      'expiration': "Expiration as the vendor dates it (see doc: AM monthlies on their Thursday until 2016-08).",
      'strike': 'Strike in index points.',
      'kind': "'C' or 'P'.",
      'quote_ts': 'Quote instant: 16:00 ET on quote_date.',
      'underlying_last': 'SPX level at the snapshot (within 0.1% of the official close on all but 10 sessions).',
      'dte_days': 'Calendar days from quote_date to expiration (integer).',
      'dte': "Vendor's fractional days to expiration (calendar days +-0.04).",
      'bid': 'Best bid, index points per unit (x100 per contract).',
      'ask': 'Best ask, index points per unit.',
      'mid': '(bid + ask) / 2; NULL when either side is missing.',
      'spread': 'ask - bid.',
      'spread_pct': 'spread / mid (2.0 when bid = 0); NULL when bid + ask = 0 or a side is missing.',
      'bid_zero': 'bid = 0: no bid (silver flag bid_zero).',
      'last': 'Last trade price as the vendor carries it (can be days old; 0 when never traded).',
      'bid_size': 'Contracts bid (vendor "B x A" size, first number).',
      'ask_size': 'Contracts offered (second number).',
      'volume': 'Contracts traded that session; NULL where the vendor left it empty.',
      'iv': 'Vendor implied volatility (fraction, 0.20 = 20%).',
      'delta': 'Vendor delta (calls 0..1, puts -1..0).',
      'gamma': 'Vendor gamma.',
      'vega': 'Vendor vega.',
      'theta': 'Vendor theta.',
      'rho': 'Vendor rho.',
      'settlement_inferred': ("'AM' (SPX monthly: settles on the next/same morning's opening value) or 'PM' (SPXW: "
                              'settles on the expiration-day close), from the dating rule in the doc.'),
      'source_file': "Vendor file the row came from ('spx_eod_202003.txt').",
      'settlement_date': ('Session whose value settles the row: PM = expiration; AM = expiration from 2016-09, '
                          'before that the Friday after the Thursday the vendor dates it on. NULL for the three '
                          '2010 Thursday AM expirations with no session the next day (2010-04-01, 2010-11-25, '
                          '2010-12-23: their settlement is unverified).'),
      'settlement_value': ('Index value the row settles on: AM = SET (Cboe special opening quotation, '
                           'lake.silver.index_prices symbol SET) on settlement_date; PM = the SPX close that day. '
                           'Payoff at expiry: greatest(settlement_value - strike, 0) for calls, '
                           'greatest(strike - settlement_value, 0) for puts. NULL when settlement_date is NULL, '
                           'when the value is not loaded (AM 2020-10-16: Cboe has no SET that day; expirations '
                           'after the latest index date) and for PM expirations that are not sessions (2018-12-05, '
                           'vendor Sunday dates in 2019).'),
    },
    'sql': '''
      WITH b AS (
      SELECT q.quote_date, q.expiration, q.strike, q.kind, q.quote_ts, q.underlying_last,
        (q.expiration - q.quote_date)::INTEGER AS dte_days, q.dte, q.bid, q.ask,
        (q.bid + q.ask) / 2 AS mid, q.ask - q.bid AS spread,
        CASE WHEN q.bid + q.ask > 0 THEN (q.ask - q.bid) / ((q.bid + q.ask) / 2) END AS spread_pct,
        q.bid = 0 AS bid_zero, q.last, q.bid_size, q.ask_size, q.volume, q.iv, q.delta, q.gamma, q.vega, q.theta, q.rho,
        CASE
          WHEN q.expiration = DATE '2023-10-20' THEN 'PM'  -- the one third Friday whose quotes look PM-settled
          -- from 2016-09 the monthly is dated on its settlement day (third Friday, or the session before a holiday)
          WHEN q.expiration >= DATE '2016-09-01' THEN CASE WHEN e.is_monthly_expiry THEN 'AM' ELSE 'PM' END
          -- until 2016-08 on its last trading day, the Thursday; in 2010 every Thursday expiration settles next morning
          WHEN dayofweek(q.expiration) = 4 AND (year(q.expiration) = 2010 OR e.is_monthly_expiry
               OR (n.is_monthly_expiry AND n.trade_date = q.expiration + 1)) THEN 'AM'
          ELSE 'PM' END AS settlement_inferred,
        q.source_file,
        e.next_session
      FROM lake.silver.optionsdx_spx_eod q
      LEFT JOIN lake.sessions e ON e.trade_date = q.expiration
      LEFT JOIN lake.sessions n ON n.trade_date = e.next_session),
      sv AS (  -- one row per session: Cboe SET (AM settlement) and the SPX close (PM settlement)
        SELECT trade_date, max(close) FILTER (WHERE symbol = 'SET') AS set_value,
          max(close) FILTER (WHERE symbol = 'SPX') AS spx_close
        FROM lake.silver.index_prices WHERE symbol IN ('SET', 'SPX') GROUP BY 1),
      d AS (
        SELECT * EXCLUDE (next_session),
          -- AM before 2016-09: the Friday after the Thursday the vendor dates it on; none when that is no session
          CASE WHEN settlement_inferred = 'PM' OR expiration >= DATE '2016-09-01' THEN expiration
               WHEN next_session = expiration + 1 THEN next_session END AS settlement_date
        FROM b)
      SELECT d.*, CASE d.settlement_inferred WHEN 'AM' THEN sv.set_value ELSE sv.spx_close END AS settlement_value
      FROM d LEFT JOIN sv ON sv.trade_date = d.settlement_date''',
  },

  'dolthub_option_quotes': {
    'doc': ('End-of-day option quotes, IV and greeks from the public DoltHub database post-no-preference/options '
            '(public domain per its README), loaded by hand with `lake dolthub` (SPY from 2020-01; more symbols '
            'later): lake.silver.dolthub_option_chain (sessions only, no crossed or negative quotes) with kind, '
            'dte, mid and spread. One row per (quote_date, symbol, expiration, strike, kind). TRAPS: (1) a narrow '
            'chain: a few expirations x ~11 strikes near spot per date (60-140 rows for SPY), so far-OTM or '
            '45 DTE strikes are often missing; (2) early dates are every other session (Mon/Wed/Fri in 2020-01), '
            'so a missing date is a source gap, not a holiday; (3) bid = 0 is a real no-bid quote (bid_zero): sell '
            'at the bid, not the mid; (4) the source states no snapshot time (end of day); (5) no volume or open '
            'interest. Filter by symbol and a quote_date range.'),
    'requires': ['dolthub_option_chain', 'trading_calendar'],
    'columns': {
      'quote_date': "Session of the quote (the source's `date`).",
      'symbol': "Underlying ticker (the source's act_symbol), e.g. 'SPY'.",
      'expiration': 'Expiration date.',
      'strike': 'Strike in dollars.',
      'kind': "'C' or 'P' (from the source's call_put 'Call'/'Put').",
      'dte_days': 'Calendar days from quote_date to expiration.',
      'bid': 'Best bid, dollars per share (x100 per contract).',
      'ask': 'Best ask, dollars per share.',
      'mid': '(bid + ask) / 2; NULL when either side is missing.',
      'spread': 'ask - bid.',
      'spread_pct': 'spread / mid; NULL when bid + ask = 0 or a side is missing.',
      'bid_zero': 'bid = 0: no bid (silver flag bid_zero).',
      'iv': "Source implied volatility (its `vol`), a fraction (0.20 = 20%).",
      'delta': 'Source delta (calls 0..1, puts -1..0).',
      'gamma': 'Source gamma.',
      'theta': 'Source theta.',
      'vega': 'Source vega.',
      'rho': 'Source rho.',
    },
    'sql': '''
      SELECT q.quote_date, q.act_symbol AS symbol, q.expiration, q.strike,
        CASE q.call_put WHEN 'Call' THEN 'C' WHEN 'Put' THEN 'P' END AS kind,
        (q.expiration - q.quote_date)::INTEGER AS dte_days, q.bid, q.ask,
        (q.bid + q.ask) / 2 AS mid, q.ask - q.bid AS spread,
        CASE WHEN q.bid + q.ask > 0 THEN (q.ask - q.bid) / ((q.bid + q.ask) / 2) END AS spread_pct,
        q.bid = 0 AS bid_zero, q.vol AS iv, q.delta, q.gamma, q.theta, q.vega, q.rho
      FROM lake.silver.dolthub_option_chain q''',
  },

  'insider_activity_roles': {
    'requires': ['insider_activity', 'insider_owners'],
    'doc': ('insider_activity (one row per classified Form 3/4/5 non-derivative line) with the reporting owner\'s '
            'role and the filing\'s Rule 10b5-1 box from lake.insider_owners, joined on (accession_number, '
            'reporting_owner_cik). Every insider_activity column is kept as is. role is the most senior flag: '
            'officer, then director, then ten_percent_owner, then other; NULL when the owner checked no box (~3% of '
            'buy lines) or the filing has no owner row (not reloaded yet). aff_10b5_one is the checkbox SEC added to Forms 4/5 on 2023-04-01: TRUE = the '
            'filing reports a trade under a Rule 10b5-1 plan, FALSE = not; NULL before 2023 or when the filer left '
            'it blank. It is per filing, not per line. Use it to split insider studies by officer vs director and '
            'to drop pre-planned sales.'),
    'columns': {
      'accession_number': 'Filing accession (insider_activity key part).',
      'transaction_index': 'Line in the filing (insider_activity key part).',
      'issuer_cik': 'Company CIK.',
      'ticker': 'insider_activity.ticker: lake.prices symbol as of the trade.',
      'ticker_method': 'insider_activity.ticker_method.',
      'reporting_owner_cik': 'Insider CIK (first owner on multi-owner filings).',
      'transaction_date': 'Trade date as reported.',
      'transaction_code': 'SEC code (P buy, S sale, ...).',
      'class': 'insider_activity.class (open_market_buy, open_market_sell, ...).',
      'shares': 'Shares.',
      'price_per_share': 'Dollars per share.',
      'value_usd': 'shares x price, dollars.',
      'security_kind': "'non_derivative'.",
      'acquired_disposed': "'A' or 'D'.",
      'ownership_type': "'D' direct or 'I' indirect.",
      'is_duplicate': 'insider_activity.is_duplicate.',
      'is_future_dated': 'insider_activity.is_future_dated.',
      'is_tiny': 'insider_activity.is_tiny.',
      'source_retrieved_at': 'insider_activity.source_retrieved_at.',
      'logic_version': 'insider_activity.logic_version.',
      'derived_at': 'insider_activity.derived_at.',
      'owner_name': 'Reporting owner name as filed.',
      'is_director': 'Owner checked Director.',
      'is_officer': 'Owner checked Officer.',
      'is_ten_percent_owner': 'Owner checked 10% Owner.',
      'is_other': 'Owner checked Other.',
      'officer_title': "Officer title as filed ('Chief Executive Officer', 'EVP, CFO', 'See Remarks'); NULL for non-officers.",
      'role': "'officer', 'director', 'ten_percent_owner' or 'other' (most senior flag); NULL when no box is checked or no owner row.",
      'aff_10b5_one': 'Rule 10b5-1 box of the filing (see doc); NULL before 2023-04 or when blank.',
      'filing_owners': 'Reporting owners on the filing (joint filings: > 1).',
    },
    'sql': '''
      SELECT a.*, o.owner_name, o.is_director, o.is_officer, o.is_ten_percent_owner, o.is_other, o.officer_title,
        CASE WHEN o.is_officer THEN 'officer' WHEN o.is_director THEN 'director'
             WHEN o.is_ten_percent_owner THEN 'ten_percent_owner' WHEN o.is_other THEN 'other' END AS role,
        o.aff_10b5_one, o.filing_owners
      FROM lake.insider_activity a
      LEFT JOIN (SELECT *, count(*) OVER (PARTITION BY accession_number) AS filing_owners
                 FROM lake.silver.insider_owners) o
        ON o.accession_number = a.accession_number AND o.owner_cik = a.reporting_owner_cik''',
  },

  'earnings_move_stats': {
    'requires': ['earnings_move'],
    'doc': ('Per symbol: how the options\' implied earnings move (ATM straddle / spot the session before the '
            'reaction) compared with the realized reaction-session move, over the events in lake.earnings_move '
            '(first 8-K 2.02 release of each quarter, 2024-02 onward). Only events with both moves and a straddle '
            'expiring at most 7 calendar days after the reaction session count (a monthly expiry weeks later also '
            'prices ordinary moves and overstates the event): far_events counts the ones left out. Option prices '
            'are bar closes (last trades, not quotes). One row per symbol with at least one counted event. '
            'realized_to_implied < 1 = the options overpriced the move on average (premium sellers\' side); '
            'filter on events (>= 6 for a stable mean) before ranking.'),
    'columns': {
      'symbol': 'Ticker (earnings_move.symbol).',
      'events': 'Counted events: implied and realized move present, expiry <= 7 days after the reaction session.',
      'far_events': 'Events with both moves left out because the nearest straddle expired later than that.',
      'first_reaction': 'Earliest counted reaction_session.',
      'last_reaction': 'Latest counted reaction_session.',
      'mean_implied_move': 'Mean implied_move (fraction of spot).',
      'mean_realized_move': 'Mean realized_move (absolute reaction-session return).',
      'median_implied_move': 'Median implied_move.',
      'median_realized_move': 'Median realized_move.',
      'realized_to_implied': 'mean_realized_move / mean_implied_move.',
      'share_exceeded': 'Share of counted events whose realized move exceeded the implied move.',
      'mean_move': 'Mean signed reaction-session return (move).',
      'share_up': 'Share of counted events with move > 0.',
      'last_implied_move': 'implied_move of the latest counted event.',
      'last_realized_move': 'realized_move of the latest counted event.',
    },
    'sql': '''
      WITH e AS (
        SELECT *, days_past_reaction <= 7 AS near FROM lake.earnings_move
        WHERE implied_move IS NOT NULL AND realized_move IS NOT NULL)
      SELECT symbol, count(*) FILTER (WHERE near) AS events, count(*) FILTER (WHERE NOT near) AS far_events,
        min(reaction_session) FILTER (WHERE near) AS first_reaction,
        max(reaction_session) FILTER (WHERE near) AS last_reaction,
        avg(implied_move) FILTER (WHERE near) AS mean_implied_move,
        avg(realized_move) FILTER (WHERE near) AS mean_realized_move,
        median(implied_move) FILTER (WHERE near) AS median_implied_move,
        median(realized_move) FILTER (WHERE near) AS median_realized_move,
        avg(realized_move) FILTER (WHERE near) / nullif(avg(implied_move) FILTER (WHERE near), 0) AS realized_to_implied,
        avg(exceeded::INTEGER) FILTER (WHERE near) AS share_exceeded,
        avg(move) FILTER (WHERE near) AS mean_move,
        avg((move > 0)::INTEGER) FILTER (WHERE near) AS share_up,
        arg_max(implied_move, reaction_session) FILTER (WHERE near) AS last_implied_move,
        arg_max(realized_move, reaction_session) FILTER (WHERE near) AS last_realized_move
      FROM e GROUP BY symbol HAVING count(*) FILTER (WHERE near) > 0''',
  },
}


def view_tag(name: str):
    """Short hash of a view's SQL; stored in its comment to detect definition changes (lakekit.views.view_tag)."""
    return _kit_views.view_tag(VIEWS, name)


def view_comment(name: str):
    """doc + columns + [definition <view_tag>]: the comment Lake.sync_views stores (lakekit.views.view_comment)."""
    return _kit_views.view_comment(VIEWS, name)


# Silver views (lake.silver.<bronze table> and silver.quarantine, generated from contracts.py) go first: gold views
# read them, and dict order is creation order. Merged in place, so a module that already holds VIEWS sees them.
from stock_lake.core.contracts import silver_views  # noqa: E402
_gold = dict(VIEWS)
VIEWS.clear()
VIEWS.update({**silver_views(), **_gold})
