"""The markets domain's lake: its table registry (TABLES, SORTED_BY, PARTITIONED_BY, LAKE_OPTIONS, DEPTH) and
Lake, the generic lakekit.Lake bound to stock_lake.domain.MARKETS (alias `lake`). Postgres catalog + S3 (SeaweedFS)
data in prod (DUCKLAKE_PG, DUCKLAKE_DATA_PATH), else a SQLite catalog + local Parquet under the lake root (tests,
local runs).

The generic code (loading, typing, transactions, view sync, release gate) lives in lakekit/; this module re-exports
it under the old names, bound to the markets registries, so `import lake` and every call site keep working.
VIEWS, TABLE_DOCS, COLUMN_DOCS and view_comment are loaded on first use (module __getattr__)."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from lakekit import Domain
import time  # noqa: F401 - tests patch lake.time.sleep (lakekit.txn sleeps through the same module)
from pathlib import Path  # noqa: F401 - lake.Path is used by callers

import lakekit
from lakekit.schema import ddl_columns, qualified, split_name, sql_str  # noqa: F401 - re-exports
from lakekit.txn import _pause, retry_conflicts, transaction  # noqa: F401 - re-exports
from lakekit.typed import TYPED, _bool, _date, _fast_column, _float, _int, _timestamp  # noqa: F401 - re-exports
from lakekit import schema as _schema, typed as _typed, views as _views

EVENT_DDL = '''source_id VARCHAR, source VARCHAR, symbol VARCHAR, event_type VARCHAR, ex_date DATE, ex_date_source VARCHAR, share_ratio DOUBLE, cash_amount DOUBLE, currency VARCHAR, flags VARCHAR, other_symbol VARCHAR, other_ratio DOUBLE, terminal_cash DOUBLE, declared_date DATE, record_date DATE, payable_date DATE, process_date DATE, known_at TIMESTAMPTZ, payload VARCHAR, retrieved_at TIMESTAMPTZ'''

TABLES = {
  'securities': ('symbol', '''symbol VARCHAR, alpaca_id VARCHAR, name VARCHAR, exchange VARCHAR, status VARCHAR, has_options BOOLEAN, retrieved_at TIMESTAMPTZ'''),
  'profiles': ('symbol', '''symbol VARCHAR, sector VARCHAR, industry VARCHAR, quote_type VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'dividends': ('symbol,ex_date,source', '''symbol VARCHAR, ex_date DATE, amount DOUBLE, source VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'actions': ('action_id', '''action_id VARCHAR, symbol VARCHAR, action_type VARCHAR, process_date DATE, payload VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'prices': ('symbol,trade_date,adjustment,feed', '''symbol VARCHAR, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, adjustment VARCHAR, feed VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # underlying/expiration/kind/strike are parsed from the OCC contract symbol at load, so scans filter on
  # plain columns instead of running a regex per row. kind is 'C' or 'P', like options_eod.
  'option_bars': ('contract,trade_date,feed', '''contract VARCHAR, underlying VARCHAR, expiration DATE, kind VARCHAR, strike DOUBLE, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, vwap DOUBLE, trade_count BIGINT, feed VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Alpaca 1-minute bars from 2024 (stages option_bars_1m / stock_bars_1m): one row per minute WITH a trade. ts is the
  # bar start (UTC); session_date its US/Eastern date. Option OCC fields are parsed at load like option_bars;
  # market_session ('pre'|'regular'|'post') is set at load from trading_calendar's open/close for that session.
  'option_bars_1m': ('contract,ts', '''contract VARCHAR, underlying VARCHAR, expiration DATE, kind VARCHAR, strike DOUBLE, ts TIMESTAMPTZ, session_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, vwap DOUBLE, trade_count BIGINT, feed VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'stock_bars_1m': ('symbol,ts', '''symbol VARCHAR, ts TIMESTAMPTZ, session_date DATE, market_session VARCHAR, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, vwap DOUBLE, trade_count BIGINT, feed VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'option_contract_observations': ('contract,observed_at', '''contract VARCHAR, observed_at TIMESTAMPTZ, underlying VARCHAR, expiration DATE, strike DOUBLE, kind VARCHAR, open_interest BIGINT, open_interest_date DATE, prior_close DOUBLE, prior_close_date DATE, status VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'options_eod': ('contract,session_date,feed', '''contract VARCHAR, session_date DATE, expiration DATE, strike DOUBLE, kind VARCHAR, bid DOUBLE, ask DOUBLE, quote_ts TIMESTAMPTZ, iv DOUBLE, delta DOUBLE, volume BIGINT, open_interest BIGINT, open_interest_date DATE, prior_close DOUBLE, prior_close_date DATE, feed VARCHAR, collected_at TIMESTAMPTZ'''),
  # OptionsDX SPX end-of-day quotes (16:00 ET), 2010-2023 from the user's downloaded monthly files: no stage and no
  # network, loaded by stock_lake/ops/load_optionsdx.py (`lake optionsdx`), one source month per delete + append.
  # Long format: the vendor's call and put columns of one (quote_date, expiration, strike) row become two rows.
  'optionsdx_spx_eod': ('quote_date,expiration,strike,kind', '''quote_date DATE, expiration DATE, strike DOUBLE, kind VARCHAR, quote_ts TIMESTAMPTZ, underlying_last DOUBLE, dte DOUBLE, bid DOUBLE, ask DOUBLE, last DOUBLE, bid_size INTEGER, ask_size INTEGER, volume BIGINT, iv DOUBLE, delta DOUBLE, gamma DOUBLE, vega DOUBLE, theta DOUBLE, rho DOUBLE, source_file VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # DoltHub post-no-preference/options option_chain (public domain per its README): end-of-day bid/ask, IV and greeks,
  # one symbol at a time (SPY from 2020). No stage: stock_lake/ops/load_dolthub.py (`lake dolthub`), one month per
  # delete + append. quote_date = the source's `date`; call_put 'Call'/'Put' as received.
  'dolthub_option_chain': ('quote_date,act_symbol,expiration,strike,call_put', '''quote_date DATE, act_symbol VARCHAR, expiration DATE, strike DOUBLE, call_put VARCHAR, bid DOUBLE, ask DOUBLE, vol DOUBLE, delta DOUBLE, gamma DOUBLE, theta DOUBLE, vega DOUBLE, rho DOUBLE, source VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'issuer_ticker_map': ('issuer_cik,ticker', '''issuer_cik VARCHAR, ticker VARCHAR, company_name VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'security_identity': ('security_id', '''security_id VARCHAR, issuer_cik VARCHAR, alpaca_asset_id VARCHAR, security_type VARCHAR, exchange VARCHAR, status VARCHAR, first_seen_at TIMESTAMPTZ, last_seen_at TIMESTAMPTZ, retrieved_at TIMESTAMPTZ'''),
  'security_identifier_history': ('security_id,identifier_type,identifier_value,observed_at', '''security_id VARCHAR, identifier_type VARCHAR, identifier_value VARCHAR, valid_from DATE, valid_to DATE, observed_at TIMESTAMPTZ, source VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'financial_facts': ('fact_id', '''fact_id VARCHAR, issuer_cik VARCHAR, taxonomy VARCHAR, concept VARCHAR, unit VARCHAR, period_start DATE, period_end DATE, fiscal_year INTEGER, fiscal_period VARCHAR, value DOUBLE, form VARCHAR, filed_date DATE, accession_number VARCHAR, frame VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'sec_filings': ('issuer_cik,accession_number', '''issuer_cik VARCHAR, accession_number VARCHAR, form VARCHAR, filing_date DATE, report_date DATE, accepted_at TIMESTAMPTZ, document_url VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # 8-K item codes per filing, from the same submissions JSON as sec_filings (stages sec_bulk_filings, sec_filings):
  # only filings with a non-empty `items` field. A side table, not a sec_filings column: loads insert by position,
  # so a new column would need an ALTER with every writer stopped. items is SEC's comma list as sent ('2.02,9.01').
  'sec_filing_items': ('issuer_cik,accession_number', '''issuer_cik VARCHAR, accession_number VARCHAR, form VARCHAR, items VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Every EDGAR entity from the nightly submissions.zip (stage sec_entities). former_names is a JSON list of
  # {name, from, to}; tickers/exchanges are comma lists of what SEC lists today.
  'sec_entities': ('issuer_cik', '''issuer_cik VARCHAR, name VARCHAR, former_names VARCHAR, tickers VARCHAR, exchanges VARCHAR, sic VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Derived: symbol -> CIK links (SEC map, SEC tickers, name match), rebuilt by scripts/derive.py; security_master reads it.
  'issuer_links': ('symbol', '''symbol VARCHAR, issuer_cik VARCHAR, method VARCHAR, confidence VARCHAR, matched_name VARCHAR, derived_at TIMESTAMPTZ'''),
  'dividend_events': ('event_id,source', '''event_id VARCHAR, symbol VARCHAR, declared_date DATE, ex_date DATE, record_date DATE, payment_date DATE, amount_per_share DOUBLE, currency VARCHAR, dividend_type VARCHAR, source VARCHAR, payload VARCHAR, retrieved_at TIMESTAMPTZ'''),
  'treasury_yields': ('rate_date,curve_type,tenor,source', '''rate_date DATE, curve_type VARCHAR, tenor VARCHAR, yield_percent DOUBLE, source VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Yahoo daily index levels (stage index_prices, collectors.INDEX_SYMBOLS), 2000-01-01 onward, final bars only.
  'index_prices': ('symbol,trade_date', '''symbol VARCHAR, yahoo_symbol VARCHAR, trade_date DATE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, retrieved_at TIMESTAMPTZ'''),
  # Cboe U.S. options market statistics (stages cboe_options: daily JSON 2019-10-07 onward; cboe_pc_archive: put/call
  # CSV archives 2003-2019). One row per session, product (as Cboe names it), measure ('VOLUME' | 'OPEN INTEREST') and
  # source ('daily_json' | 'csv:<file>'); pc_ratio = Cboe's published volume put/call ratio (VOLUME rows only).
  'cboe_options_daily': ('trade_date,product,measure,source', '''trade_date DATE, product VARCHAR, measure VARCHAR, calls BIGINT, puts BIGINT, total BIGINT, pc_ratio DOUBLE, source VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Ken French daily factor returns (stage ff_factors, weekly): long form, one row per dataset (the CSV in French's
  # zip), factor (his column name) and session; return_pct in percent as received. Gold view factor_returns_daily.
  'factor_returns': ('dataset,factor,trade_date', '''dataset VARCHAR, factor VARCHAR, trade_date DATE, return_pct DOUBLE, crsp_vintage VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # S&P 500 from Wikipedia (stage sp500, weekly): the current list and the change history, a full snapshot per run
  # stamped as_of. Gold sp500_membership (scripts/derive.py, sp500_gold.py) walks the changes back from the list.
  'sp500_constituents': ('symbol,as_of', '''symbol VARCHAR, name VARCHAR, cik VARCHAR, added_date DATE, as_of DATE, retrieved_at TIMESTAMPTZ'''),
  'sp500_changes': ('as_of,row_index', '''change_date DATE, added_symbol VARCHAR, added_name VARCHAR, removed_symbol VARCHAR, removed_name VARCHAR, reason VARCHAR, as_of DATE, row_index INTEGER, retrieved_at TIMESTAMPTZ'''),
  'sp500_membership': ('symbol,start_date,end_date', '''symbol VARCHAR, prices_symbol VARCHAR, cik VARCHAR, name VARCHAR, start_date DATE, end_date DATE, start_known BOOLEAN, start_reason VARCHAR, end_reason VARCHAR, wiki_added_date DATE, in_lake BOOLEAN, note VARCHAR, as_of DATE, derived_at TIMESTAMPTZ, cik_method VARCHAR'''),
  # FOMC / CPI / NFP release dates from overrides/macro_events.csv (scripts/load_macro_events.py, full replace).
  'macro_events': ('event_type,event_date', '''event_date DATE, event_type VARCHAR, event_time_et VARCHAR, detail VARCHAR, source_url VARCHAR, loaded_at TIMESTAMPTZ'''),
  'earnings_events': ('symbol,expected_earnings_date,observed_at', '''symbol VARCHAR, expected_earnings_date DATE, actual_announcement_at TIMESTAMPTZ, estimated_eps DOUBLE, reported_eps DOUBLE, eps_surprise_pct DOUBLE, source VARCHAR, observed_at TIMESTAMPTZ'''),
  'insider_transactions': ('issuer_cik,accession_number,security_kind,transaction_index', '''issuer_cik VARCHAR, accession_number VARCHAR, security_kind VARCHAR, transaction_index INTEGER, reporting_owner_cik VARCHAR, transaction_date DATE, transaction_code VARCHAR, shares DOUBLE, price_per_share DOUBLE, acquired_disposed VARCHAR, ownership_type VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Reporting owners of each Form 3/4/5 (stages insider_bulk: Form 345 REPORTINGOWNER.tsv + SUBMISSION.tsv;
  # insider_filings: the XML), one row per (filing, owner): role flags, officer title and the filing's Rule 10b5-1
  # box (aff10b5One; reported only since 2023-04, NULL before). owner_cik as sent, like reporting_owner_cik.
  'insider_owners': ('issuer_cik,accession_number,owner_cik', '''issuer_cik VARCHAR, accession_number VARCHAR, owner_cik VARCHAR, owner_index INTEGER, owner_name VARCHAR, is_director BOOLEAN, is_officer BOOLEAN, is_ten_percent_owner BOOLEAN, is_other BOOLEAN, officer_title VARCHAR, other_text VARCHAR, aff_10b5_one BOOLEAN, retrieved_at TIMESTAMPTZ'''),
  # Alpaca market calendar (1970 to ~3 years out). Times are US/Eastern 'HH:MM'.
  'trading_calendar': ('trade_date', '''trade_date DATE, open_time VARCHAR, close_time VARCHAR, early_close BOOLEAN, session_open VARCHAR, session_close VARCHAR, settlement_date DATE, retrieved_at TIMESTAMPTZ'''),
  # Alpaca news (Benzinga and others) since 2015. symbols is comma-separated: join with
  # unnest(string_split(symbols, ',')). Article bodies are not stored.
  'news': ('id', '''id BIGINT, created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ, headline VARCHAR, summary VARCHAR, author VARCHAR, source VARCHAR, url VARCHAR, symbols VARCHAR, retrieved_at TIMESTAMPTZ'''),
  # Yahoo quoteSummary, one request per stock (stage `analysts`). Rating changes are real history;
  # the other three are snapshots stamped with observed_at, so re-running builds history going forward.
  'analyst_rating_changes': ('symbol,graded_at,firm', '''symbol VARCHAR, graded_at TIMESTAMPTZ, firm VARCHAR, action VARCHAR, from_grade VARCHAR, to_grade VARCHAR, price_target_action VARCHAR, price_target DOUBLE, prior_price_target DOUBLE, retrieved_at TIMESTAMPTZ'''),
  # period '0m' is the current month, '-1m'..'-3m' the months before; price targets are only on '0m'.
  'analyst_consensus': ('symbol,observed_at,period', '''symbol VARCHAR, observed_at TIMESTAMPTZ, period VARCHAR, strong_buy INTEGER, buy INTEGER, hold INTEGER, sell INTEGER, strong_sell INTEGER, recommendation_mean DOUBLE, recommendation_key VARCHAR, analyst_count INTEGER, target_mean DOUBLE, target_median DOUBLE, target_high DOUBLE, target_low DOUBLE, current_price DOUBLE'''),
  # Yahoo quoteSummary fundProfile per ETF / mutual fund (stage fund_profiles): fees and fund facts, snapshot per observed_at.
  'fund_profiles': ('symbol,observed_at', '''symbol VARCHAR, observed_at TIMESTAMPTZ, fund_family VARCHAR, category VARCHAR, legal_type VARCHAR, expense_ratio DOUBLE, net_expense_ratio DOUBLE, gross_expense_ratio DOUBLE, twelve_b1 DOUBLE, front_load DOUBLE, deferred_load DOUBLE, turnover DOUBLE, total_assets DOUBLE, inception_date DATE, trailing_yield DOUBLE'''),
  # holder_type: institution | fund (top 10 each, from 13F; report_date = filing period) | insider.
  'top_holders': ('symbol,observed_at,holder_type,holder', '''symbol VARCHAR, observed_at TIMESTAMPTZ, holder_type VARCHAR, holder VARCHAR, report_date DATE, shares BIGINT, pct_held DOUBLE, value DOUBLE, pct_change DOUBLE, relation VARCHAR, last_transaction VARCHAR'''),
  'holder_breakdown': ('symbol,observed_at', '''symbol VARCHAR, observed_at TIMESTAMPTZ, insiders_pct DOUBLE, institutions_pct DOUBLE, institutions_float_pct DOUBLE, institution_count INTEGER'''),
  # Canonical corporate events (silver). One schema for every source, written at landing by the source's adapter
  # in events.py; amounts are always AS PAID on that day's share basis. One table per source keeps workers on
  # disjoint tables. Key source_id (Alpaca action id; '<symbol>:<event_type>:<ex_date>' for Yahoo).
  # Bronze: Yahoo Ticker.actions exactly as returned (split-adjusted dividends and capital gains, splits).
  'yahoo_actions': ('symbol,action_date,action_type', '''symbol VARCHAR, action_date DATE, action_type VARCHAR, value DOUBLE, retrieved_at TIMESTAMPTZ'''),
  # Silver (schema lake.silver): built by scripts/derive.py from bronze (actions, yahoo_actions) via events.py adapters.
  'silver.events_alpaca': ('source_id', EVENT_DDL),
  'silver.events_yfinance': ('source_id', EVENT_DDL),
  # Derived (gold): rebuilt by scripts/derive.py from the events tables, prices and overrides/corporate_events.csv.
  'event_overrides': ('symbol,ex_date,event_type,op', '''symbol VARCHAR, ex_date DATE, event_type VARCHAR, op VARCHAR, share_ratio DOUBLE, cash_amount DOUBLE, other_symbol VARCHAR, other_ratio DOUBLE, terminal_cash DOUBLE, note VARCHAR, loaded_at TIMESTAMPTZ'''),
  'corporate_events': ('event_id', '''event_id VARCHAR, symbol VARCHAR, event_type VARCHAR, ex_date DATE, ex_date_recorded DATE, share_ratio DOUBLE, cash_amount DOUBLE, currency VARCHAR, flags VARCHAR, other_symbol VARCHAR, other_ratio DOUBLE, terminal_cash DOUBLE, factor_kind VARCHAR, price_factor DOUBLE, prev_close DOUBLE, expected_jump DOUBLE, observed_jump DOUBLE, confidence VARCHAR, status VARCHAR, sources VARCHAR, source_ids VARCHAR, evidence VARCHAR, known_at TIMESTAMPTZ, derived_at TIMESTAMPTZ'''),
  'data_issues': ('issue_id', '''issue_id VARCHAR, issue_type VARCHAR, severity VARCHAR, symbol VARCHAR, event_date DATE, table_name VARCHAR, details VARCHAR, suggested_override VARCHAR, status VARCHAR, first_seen TIMESTAMPTZ, last_seen TIMESTAMPTZ, resolved_at TIMESTAMPTZ'''),
  'quarantine_summary': ('table_name,rule', '''table_name VARCHAR, rule VARCHAR, action VARCHAR, rows BIGINT, derived_at TIMESTAMPTZ'''),
  # Derived: rebuilt daily by scripts/derive.py (no pipeline stage writes these). One split history normalizes
  # prices, EPS and shares to today's share basis.
  'split_history': ('symbol,ex_date', '''symbol VARCHAR, ex_date DATE, ex_date_recorded DATE, action_type VARCHAR, old_rate DOUBLE, new_rate DOUBLE, ratio DOUBLE, source VARCHAR, observed_jump DOUBLE, process_date DATE, action_id VARCHAR, derived_at TIMESTAMPTZ'''),
  'eps_quarterly': ('issuer_cik,period_end', '''issuer_cik VARCHAR, symbol VARCHAR, period_start DATE, period_end DATE, quarter_source VARCHAR, concept VARCHAR, eps_reported DOUBLE, split_factor DOUBLE, eps DOUBLE, filed_date DATE, form VARCHAR, accession_number VARCHAR, derived_at TIMESTAMPTZ'''),
  # shares_source is last: it was added after the table existed (ALTER ADD COLUMN appends; derive.py adds it).
  'shares_outstanding': ('issuer_cik,filed_date', '''issuer_cik VARCHAR, symbol VARCHAR, filed_date DATE, as_of DATE, shares_reported DOUBLE, split_factor DOUBLE, shares DOUBLE, accession_number VARCHAR, derived_at TIMESTAMPTZ, shares_source VARCHAR'''),
  # Derived (gold): option contracts before each split -> their successors, rebuilt by scripts/derive.py (option_successors.py).
  'option_split_successors': ('old_contract,ex_date', '''ticker VARCHAR, root VARCHAR, ex_date DATE, ratio DOUBLE, split_source VARCHAR, old_contract VARCHAR, expiration DATE, kind VARCHAR, old_strike DOUBLE, old_last_session DATE, method VARCHAR, new_contract VARCHAR, new_root VARCHAR, new_strike DOUBLE, qty_multiplier DOUBLE, deliverable_shares DOUBLE, contract_multiplier DOUBLE, new_first_session DATE, derived_at TIMESTAMPTZ'''),
  # Derived (gold): issuer CIK changes (successor CIK -> the CIKs it replaced), maintained by scripts/derive.py (cik_lineage.py).
  'cik_lineage': ('successor_cik,predecessor_cik', '''successor_cik VARCHAR, predecessor_cik VARCHAR, hops INTEGER, via_cik VARCHAR, succession_date DATE, valid_from DATE, valid_to DATE, is_primary BOOLEAN, status VARCHAR, method VARCHAR, symbols VARCHAR, successor_name VARCHAR, predecessor_name VARCHAR, facts_matched INTEGER, facts_runner_up INTEGER, successor_form VARCHAR, notice_form VARCHAR, notice_date DATE, note VARCHAR, source_max_retrieved_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  # Derived (gold): 30-day ATM implied vol per ticker per session, rebuilt by scripts/build_iv_daily.py (not derive.py).
  'iv_daily': ('ticker,trade_date', '''ticker VARCHAR, trade_date DATE, spot DOUBLE, iv30 DOUBLE, iv_lo_dte INTEGER, iv_lo DOUBLE, iv_hi_dte INTEGER, iv_hi DOUBLE, method VARCHAR, built_at TIMESTAMPTZ'''),
  # Derived (gold): per-contract Black-Scholes IV and greeks per session, maintained incrementally by greeks_gold.py
  # (scripts/build_gold.py, from morning.sh; not derive.py). Column order is greeks_gold.compute()'s. r_asof is last:
  # added after the table existed (greeks_gold appends it with gold_build.add_missing_columns).
  'option_greeks_daily': ('contract,trade_date', '''contract VARCHAR, trade_date DATE, ticker VARCHAR, root VARCHAR, expiration DATE, strike DOUBLE, kind VARCHAR, close DOUBLE, spot DOUBLE, dte INTEGER, r DOUBLE, q DOUBLE, iv DOUBLE, delta DOUBLE, gamma DOUBLE, vega DOUBLE, theta DOUBLE, logic_version INTEGER, built_at TIMESTAMPTZ, r_asof DATE'''),
  # Derived (gold): classified activity, maintained incrementally by activity.py (called from scripts/derive.py).
  # Column order is the SELECT order of the activity.py SQL (rows are inserted by position).
  'insider_activity': ('accession_number,transaction_index', '''accession_number VARCHAR, transaction_index INTEGER, issuer_cik VARCHAR, ticker VARCHAR, ticker_method VARCHAR, reporting_owner_cik VARCHAR, transaction_date DATE, transaction_code VARCHAR, class VARCHAR, shares DOUBLE, price_per_share DOUBLE, value_usd DOUBLE, security_kind VARCHAR, acquired_disposed VARCHAR, ownership_type VARCHAR, is_duplicate BOOLEAN, is_future_dated BOOLEAN, is_tiny BOOLEAN, source_retrieved_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  'analyst_actions': ('symbol,graded_at,firm', '''symbol VARCHAR, graded_at TIMESTAMPTZ, firm VARCHAR, current_symbol VARCHAR, action VARCHAR, source_action VARCHAR, price_target_action VARCHAR, from_grade VARCHAR, to_grade VARCHAR, from_rating VARCHAR, to_rating VARCHAR, from_score INTEGER, to_score INTEGER, grade_change INTEGER, price_target DOUBLE, prior_price_target DOUBLE, pt_change_pct DOUBLE, source_retrieved_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  'news_mentions_daily': ('session_date,ticker', '''session_date DATE, ticker VARCHAR, articles INTEGER, broadcast_articles INTEGER, first_created_at TIMESTAMPTZ, last_created_at TIMESTAMPTZ, source_max_updated_at TIMESTAMPTZ, source_max_retrieved_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  # Derived (gold): market history per session, maintained by market_gold.py (called from scripts/derive.py), which
  # recomputes the newest sessions each run. Column order is the SELECT order of the market_gold.py SQL, except
  # option_volume_daily.volume_adj / premium_usd / listed: appended after the table existed (market_gold add_missing_columns).
  'market_breadth_daily': ('trade_date', '''trade_date DATE, universe INTEGER, advancers INTEGER, decliners INTEGER, unchanged INTEGER, n50 INTEGER, above50 INTEGER, n200 INTEGER, above200 INTEGER, n252 INTEGER, new_highs INTEGER, new_lows INTEGER, pct_above50 DOUBLE, pct_above200 DOUBLE, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  'spy_skew_daily': ('trade_date', '''trade_date DATE, dte_lo INTEGER, dte_hi INTEGER, put25 DOUBLE, call25 DOUBLE, atm DOUBLE, skew DOUBLE, put_atm DOUBLE, contracts INTEGER, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  'implied_correlation_daily': ('trade_date', '''trade_date DATE, basket_n INTEGER, basket_gaps INTEGER, index_iv DOUBLE, avg_iv DOUBLE, implied_corr DOUBLE, dispersion DOUBLE, realized_corr DOUBLE, realized_pairs INTEGER, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  'option_volume_daily': ('trade_date,ticker,kind', '''trade_date DATE, ticker VARCHAR, kind VARCHAR, volume BIGINT, bars INTEGER, class VARCHAR, logic_version INTEGER, derived_at TIMESTAMPTZ, volume_adj DOUBLE, premium_usd DOUBLE, listed BOOLEAN'''),
  # Derived (gold): covered-call / short-put candidates on overrides/holdings.csv for the newest greeks session, fully
  # replaced by holdings_gold.py (scripts/build_gold.py, morning). Column order is holdings_gold.SELECT_SQL's.
  'holdings_option_candidates': ('as_of_date,symbol,kind,target_dte,target_delta', '''as_of_date DATE, symbol VARCHAR, shares DOUBLE, strategy VARCHAR, kind VARCHAR, target_dte INTEGER, target_delta DOUBLE, contract VARCHAR, expiration DATE, dte INTEGER, strike DOUBLE, spot DOUBLE, otm_pct DOUBLE, premium DOUBLE, premium_per_day DOUBLE, yield_ann DOUBLE, yield_on_strike_ann DOUBLE, delta DOUBLE, iv DOUBLE, theta DOUBLE, contract_volume BIGINT, open_interest BIGINT, open_interest_date DATE, round_lots INTEGER, iv30 DOUBLE, iv_rank_252 DOUBLE, iv_pct_252 DOUBLE, rv20 DOUBLE, next_earnings_date DATE, earnings_timing VARCHAR, earnings_in_life BOOLEAN, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  # Derived (gold): implied (ATM straddle / spot) vs realized move per earnings release, maintained incrementally by
  # earnings_move.py (called from scripts/derive.py). Column order is earnings_move.MOVE_SQL's.
  'earnings_move': ('symbol,reaction_session', '''symbol VARCHAR, reaction_session DATE, issuer_cik VARCHAR, accession_number VARCHAR, accepted_at TIMESTAMPTZ, timing VARCHAR, picked_by VARCHAR, pre_session DATE, spot DOUBLE, reaction_close DOUBLE, move DOUBLE, realized_move DOUBLE, expiration DATE, dte INTEGER, days_past_reaction INTEGER, strike DOUBLE, call_close DOUBLE, put_close DOUBLE, call_volume BIGINT, put_volume BIGINT, straddle DOUBLE, implied_move DOUBLE, move_ratio DOUBLE, exceeded BOOLEAN, iv30 DOUBLE, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  # Derived (gold): intraday summaries of the minute bars, maintained incrementally by minute_gold.py (called from
  # scripts/derive.py). Column order is the SELECT order of the minute_gold.py SQL. *_et columns are US/Eastern
  # wall-clock TIMEs of a minute bar's START; volume_30m holds 13 half-hour buckets from 09:30 (list index 1..13).
  'option_intraday_daily': ('contract,session_date', '''contract VARCHAR, session_date DATE, underlying VARCHAR, expiration DATE, kind VARCHAR, strike DOUBLE, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, vwap DOUBLE, volume BIGINT, trade_count BIGINT, minutes_traded INTEGER, first_trade_et TIME, last_trade_et TIME, high_et TIME, low_et TIME, px_1000 DOUBLE, px_1000_et TIME, px_1200 DOUBLE, px_1200_et TIME, px_1400 DOUBLE, px_1400_et TIME, px_1545 DOUBLE, px_1545_et TIME, volume_30m BIGINT[], pre_volume BIGINT, pre_minutes INTEGER, post_volume BIGINT, post_minutes INTEGER, source_max_retrieved_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  'stock_bars_1h': ('symbol,bar_start', '''symbol VARCHAR, session_date DATE, bar_start TIMESTAMPTZ, bar_end TIMESTAMPTZ, open DOUBLE, high DOUBLE, low DOUBLE, close DOUBLE, volume BIGINT, vwap DOUBLE, trade_count BIGINT, minutes_traded INTEGER, source_max_retrieved_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'''),
  # Release log, written only by Lake.deploy() (`lake deploy`): one row per deploy of a new view/doc content hash.
  # The newest row is the release every writer's sync_views / sync_comments compares itself with.
  'lake_releases': ('content_hash,deployed_at', '''content_hash VARCHAR, git_sha VARCHAR, deployed_at TIMESTAMPTZ, deployed_by VARCHAR'''),
}

# Derived datasets are views (lake_views.py) and table/column comments live in lake_docs.py; stock_lake/domain.py
# ties them to these tables as MARKETS (and checks that lake_docs documents every table).

# Date column per table, for the `depth` command.
DEPTH = {
  'prices': 'trade_date', 'dividends': 'ex_date', 'dividend_events': 'ex_date',
  'actions': 'process_date', 'treasury_yields': 'rate_date', 'option_bars': 'trade_date',
  'options_eod': 'session_date', 'sec_filings': 'filing_date', 'financial_facts': 'filed_date',
  'insider_transactions': 'transaction_date', 'earnings_events': 'expected_earnings_date',
  'trading_calendar': 'trade_date', 'news': 'created_at', 'analyst_rating_changes': 'graded_at',
  'option_contract_observations': 'observed_at', 'yahoo_actions': 'action_date',
  'index_prices': 'trade_date', 'sp500_changes': 'change_date', 'macro_events': 'event_date',
  'option_bars_1m': 'session_date', 'stock_bars_1m': 'session_date',
  'option_intraday_daily': 'session_date', 'stock_bars_1h': 'session_date',
  'optionsdx_spx_eod': 'quote_date', 'dolthub_option_chain': 'quote_date',
  'cboe_options_daily': 'trade_date',
  'factor_returns': 'trade_date',
}


# Physical layout: part of each table's CREATE (create_table_sql), and brought back in line by Lake.apply_layout()
# (scripts/maintain_lake.py runs it every pass). Inserts, compaction and inlined-data flushes write Parquet sorted
# by these keys, so per-file and per-row-group min/max stats let symbol/contract/CIK lookups skip most of the data.
# Keys are bare column names (ascending): the inline SORTED BY of CREATE TABLE rejects ASC/DESC.
SORTED_BY = {
  'prices': ('symbol', 'trade_date'),
  'index_prices': ('symbol', 'trade_date'),
  'cboe_options_daily': ('trade_date', 'product'),
  'factor_returns': ('factor', 'trade_date'),
  'sp500_constituents': ('as_of', 'symbol'),
  'sp500_changes': ('as_of', 'row_index'),
  'sp500_membership': ('prices_symbol', 'start_date'),
  'option_bars': ('contract', 'trade_date'),  # OCC symbols start with the underlying
  'financial_facts': ('issuer_cik', 'concept'),
  'sec_filings': ('issuer_cik', 'filing_date'),
  'insider_transactions': ('issuer_cik', 'transaction_date'),
  'sec_filing_items': ('issuer_cik', 'accession_number'),
  'insider_owners': ('issuer_cik', 'accession_number'),
  'dividend_events': ('symbol', 'ex_date'),
  'actions': ('symbol', 'process_date'),
  'news': ('created_at',),
  'analyst_rating_changes': ('symbol', 'graded_at'),
  'top_holders': ('symbol', 'observed_at'),
  'option_contract_observations': ('contract', 'observed_at'),
  'silver.events_alpaca': ('symbol', 'ex_date'),
  'silver.events_yfinance': ('symbol', 'ex_date'),
  'corporate_events': ('symbol', 'ex_date'),
  'iv_daily': ('ticker', 'trade_date'),
  'option_greeks_daily': ('ticker', 'trade_date'),
  'option_split_successors': ('old_contract', 'ex_date'),
  'cik_lineage': ('successor_cik', 'predecessor_cik'),
  'insider_activity': ('transaction_date', 'issuer_cik'),
  'analyst_actions': ('graded_at',),
  'news_mentions_daily': ('session_date', 'ticker'),
  'market_breadth_daily': ('trade_date',),
  'spy_skew_daily': ('trade_date',),
  'implied_correlation_daily': ('trade_date',),
  'option_volume_daily': ('trade_date', 'ticker'),
  'holdings_option_candidates': ('symbol', 'kind'),
  'earnings_move': ('symbol', 'reaction_session'),
  # Inside a month partition: one underlying's chain per session is contiguous (a chain-at-a-time query reads that
  # session's row groups), and within a session contracts are contiguous (one contract over a month reads about
  # one row group per session). OCC symbols start with the root, so contract-range jobs also land in narrow files.
  'option_bars_1m': ('underlying', 'session_date', 'contract', 'ts'),
  'stock_bars_1m': ('symbol', 'ts'),
  # minute_gold.py writes these a month (or an arrival chunk) at a time; inside a month partition one contract's /
  # symbol's sessions are contiguous, and OCC symbols start with the root, so a chain or a ticker reads few row groups.
  'option_intraday_daily': ('contract', 'session_date'),
  'stock_bars_1h': ('symbol', 'bar_start'),
  # One session's chain is contiguous (put-income studies pick a contract per quote_date by dte and delta).
  'optionsdx_spx_eod': ('quote_date', 'expiration', 'strike'),
  'dolthub_option_chain': ('act_symbol', 'quote_date', 'expiration', 'strike'),  # one symbol's sessions contiguous
}
# Partition keys (DuckLake folders year=YYYY/month=M), part of the table's CREATE (create_table_sql) and checked by
# apply_layout. Only partition tables that are big and loaded by month: a partition change applies to new files.
PARTITIONED_BY = {
  'option_bars_1m': ('year(session_date)', 'month(session_date)'),
  'stock_bars_1m': ('year(session_date)', 'month(session_date)'),
  'option_greeks_daily': ('year(trade_date)',),
  'option_intraday_daily': ('year(session_date)', 'month(session_date)'),
  'stock_bars_1h': ('year(session_date)', 'month(session_date)'),
  'optionsdx_spx_eod': ('year(quote_date)',),  # ~2M rows a year; loaded a month at a time
}
# Lake-wide DuckLake options. zstd is ~25-35% smaller than the snappy default on this data; level 9 is another
# 6-9% smaller than the default level 3 on the minute tables (measured 2026-11-10 on a day of option_bars_1m and a
# week of stock_bars_1m, ~1 s extra to write 147 MB). Parquet V2 encodings were 9-57% LARGER here: keep V1.
# Options apply to new writes and to every file compaction rewrites.
LAKE_OPTIONS = {'parquet_compression': 'zstd', 'parquet_compression_level': '9'}


SCHEMAS = ('main', 'silver')  # schemas SQL names as lake.<schema>.x (view_requires)
_LAZY = {'VIEWS': ('stock_lake.core.lake_views', 'VIEWS'), 'view_comment': ('stock_lake.core.lake_views', 'view_comment'),
         'TABLE_DOCS': ('stock_lake.core.lake_docs', 'TABLE_DOCS'),
         'COLUMN_DOCS': ('stock_lake.core.lake_docs', 'COLUMN_DOCS')}


def __getattr__(name: str):
    """VIEWS, view_comment, TABLE_DOCS, COLUMN_DOCS: loaded on first use (lake_views imports contracts, which reads
    TABLES from here, so this module can't import them at load)."""
    if name in _LAZY:
        import importlib
        mod, attr = _LAZY[name]
        return getattr(importlib.import_module(mod), attr)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def markets():
    """stock_lake.domain.MARKETS (imported on first use: it imports this module)."""
    from stock_lake.domain import MARKETS
    return MARKETS


def derived_tables():
    """Tables a derive step fills (gold tables and the silver.events_* tables), as TABLES keys. A view reading
    one must wait until it has rows (see view_requires)."""
    from stock_lake.core.contracts import DERIVED_TABLES
    return set(DERIVED_TABLES) | {t for t in TABLES if '.' in t}


def view_requires(spec: dict[str, Any]):
    """Tables a view must find non-empty before sync_views deploys it: the spec's explicit `requires` plus every
    derived table its SQL names (lake.x, lake.main.x, lake.silver.x), except those the spec lists in `optional`
    (read in a way that stays correct while the table is empty, e.g. one arm of a UNION). Bronze tables never
    hold a view."""
    return _views.view_requires(spec, derived_tables(), alias='lake', schemas=SCHEMAS)


_LAKE_REF = _views.ref_pattern('lake', SCHEMAS)


def release_hash():
    """Content hash of what sync_views / sync_comments deploy for the markets catalog: every view's name and comment
    plus TABLE_DOCS and COLUMN_DOCS (lakekit.views.release_hash). lake_releases records which hash prod runs."""
    return markets().release_hash()


CODE_PATHS = ('stock_lake/core/', 'lakekit/')  # uncommitted edits here mark a release git_sha '-dirty'


def release_git_sha(root: str | Path | None = None):
    """Code identity for a lake_releases row: env LAKE_RELEASE (container images set it), else `git rev-parse HEAD`
    of the repo (with '-dirty' if stock_lake/core/ or lakekit/ has uncommitted changes), else 'unknown'."""
    return _views.release_git_sha(root, CODE_PATHS)


def fields(table: str):
    return [name for name, _ in ddl_columns(TABLES[table][1])]


def column_types(table: str):
    return ddl_columns(TABLES[table][1])


def create_table_sql(table: str, name: str | None = None, if_not_exists: bool = False):
    """CREATE TABLE for a TABLES entry with its PARTITIONED_BY / SORTED_BY layout inline: one statement, one
    snapshot, so no insert can land before the layout is set. `name` overrides the target (e.g. 'x__typed')."""
    return _schema.create_table_sql(TABLES, table, name, if_not_exists, alias='lake', sorted_by=SORTED_BY,
                                    partitioned_by=PARTITIONED_BY)


def typed_batch(table: str, rows: Any):
    """Rows -> Arrow table with exactly the declared column types of TABLES[table]. Bad values fail loudly
    (lakekit.typed.typed_batch)."""
    return _typed.typed_batch(table, rows, TABLES)


class Lake(lakekit.Lake):
    """The markets catalog (alias `lake`) unless another domain is given. lakekit.Lake has the methods."""

    def __init__(self, root: str | Path, read_only: bool = False, domain: Domain | None = None):
        super().__init__(root, read_only=read_only, domain=domain or markets())
