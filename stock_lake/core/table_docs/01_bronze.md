# Bronze tables (as received from each source stage)

## securities
Current Alpaca US-equity asset list (stage identities, Alpaca /v2/assets, active and inactive lists). Grain: one row
per ticker as Alpaca lists it today; key symbol. ~33.3k rows: ~14.4k active, ~18.9k inactive; about half are OTC. It
is a snapshot of today, rewritten each run, with no history. It is NOT survivorship-free: some delisted names (AVB,
BLD, APLS, GPS) are missing from both lists (stage asset_lookup adds the priced ones one by one from
/v2/assets/{symbol}, usually as inactive), and a reused ticker shows only its current asset (active wins over
inactive). Only active symbols have rows in prices; no inactive symbol has price history. Ticker format uses a dot
for share classes (BRK.B); SEC issuer_ticker_map uses a dash (BRK-B) and OCC option roots drop it (BRKB). Joins:
symbol = prices.symbol, profiles.symbol, dividend_events.symbol, option_contract_observations.underlying; alpaca_id
= security_identity.alpaca_asset_id. Prefer the security_master view for a one-row-per-symbol universe with status,
delisting, CIK, sector and price coverage.

- symbol: Key. Alpaca ticker, upper case, dot for share classes (BRK.B, not BRK-B). Current ticker only; when a
  ticker is in both Alpaca lists the active asset wins.
- alpaca_id: Alpaca asset uuid (no 'alpaca:' prefix). Joins security_identity.alpaca_asset_id.
- name: Company or fund name as Alpaca lists it, e.g. 'Meta Platforms, Inc. Class A Common Stock'.
- exchange: Listing venue: OTC (~half of rows), NASDAQ, NYSE, ARCA, BATS, AMEX, TXSE.
- status: 'active' (~14.4k, tradable today) or 'inactive' (~18.9k, delisted or retired). Only active symbols have
  prices.
- has_options: TRUE when Alpaca lists the 'has_options' attribute for the asset (~6.3k), i.e. listed options exist
  today.
- retrieved_at: @LOAD

## profiles
Yahoo Finance classification per symbol (stage profiles, one quoteSummary request with modules
assetProfile,quoteType). Grain: one row per symbol; key symbol. ~13.9k rows, current values only: each run
overwrites the row, so there is no sector history and no point-in-time classification (a backtest that groups by
sector uses today's sector). quote_type is EQUITY (~7.9k), ETF (~5.8k), MUTUALFUND (3), the literal string 'NONE'
(~160) or NULL (~100). sector and industry are Yahoo's GICS-like labels and are NULL for ETFs, funds and ~230
equities. Join on symbol to securities, prices and the other symbol tables (Alpaca ticker format, e.g. BRK.B).
Prefer the security_master view, which already carries sector next to status, CIK and price coverage.

- symbol: Key. Alpaca-format ticker (BRK.B) the profile was requested for.
- sector: Yahoo sector label (GICS-like), e.g. 'Technology', 'Healthcare'. NULL for ETFs, funds and ~230 equities.
  Current value, no history.
- industry: Yahoo industry label, e.g. 'Consumer Electronics'. NULL for ETFs, funds and some equities. Current
  value, no history.
- quote_type: Yahoo instrument type: 'EQUITY', 'ETF', 'MUTUALFUND'; the literal string 'NONE' or NULL when Yahoo has
  no type (~270 symbols together).
- retrieved_at: @LOAD

## dividends
Yahoo Finance dividend history (stage dividends, yfinance Ticker.dividends). Grain: one row per symbol per ex-date;
key (symbol, ex_date, source); source is always 'yfinance'. Coverage 1962-01-16 to today, ~417k rows, ~7.7k symbols,
~173k rows before 2016. TRAP: amounts are SPLIT-ADJUSTED for every later split (AAPL ex 2020-02-07 shows 0.1925; the
cash actually paid was 0.77), while prices is raw. Never combine this table with raw prices for yields or total
returns. From 2016 use dividend_events (Alpaca, amounts as paid). Use this table only for pre-2016 history, and only
together with split-adjusted prices. Prefer the dividends_clean view: deduped Alpaca dividends plus pre-2016 Yahoo
rows flagged as split-adjusted. Join: symbol (current Alpaca ticker) and ex_date to prices.trade_date.

- symbol: Key part. Current Alpaca ticker the history was requested for.
- ex_date: Key part. Ex-dividend date (DATE, US/Eastern exchange date). 1962-01-16 onward.
- amount: Dollars per share, ADJUSTED FOR ALL LATER SPLITS (Yahoo convention): AAPL 2020-02-07 shows 0.1925, paid
  0.77. Do not divide by raw prices.close.
- source: Key part. Always 'yfinance'.
- retrieved_at: @LOAD

## actions
Every Alpaca corporate action (stage actions, /v1/corporate-actions). Grain: one row per Alpaca action; key
action_id. ~390k rows, process_date 2016-01-04 to today; ~372k are cash_dividends (the same records, with event_id =
action_id, are in dividend_events). Filter by action_type. TRAP: symbol is set only for cash_dividends,
forward/reverse_splits, stock_dividends, worthless_removals, capital_gains_distributions, reorganizations,
partial_calls and redemptions. It is NULL for stock_mergers, cash_mergers, stock_and_cash_mergers, name_changes,
spin_offs, unit_splits and rights_distributions; their symbols are in payload: acquiree_symbol/acquirer_symbol
(mergers), old_symbol/new_symbol (name changes, unit splits), source_symbol/new_symbol (spin-offs, rights). Split
ratio = new_rate/old_rate in payload (AAPL 2020-08-31: old_rate 1, new_rate 4; reverse 1-for-20: old_rate 20,
new_rate 1). Spin-offs are sometimes recorded as splits. Prefer split_events for splits and ticker_history for
renames. Parse payload with payload->>'key' or json_extract.

- action_id: Key. Alpaca corporate-action uuid. For cash dividends equals dividend_events.event_id.
- symbol: Affected ticker for splits, dividends, stock dividends, worthless removals, capital-gains distributions,
  reorganizations, partial calls, redemptions. NULL for mergers, spin-offs, name changes, unit splits, rights: see
  payload.
- action_type: Alpaca group: cash_dividends, reverse_splits, name_changes, stock_mergers, cash_mergers,
  forward_splits, unit_splits, worthless_removals, capital_gains_distributions, stock_dividends,
  stock_and_cash_mergers, spin_offs, rights_distributions, reorganizations, partial_calls, redemptions.
- process_date: DATE Alpaca processed the action (about the effective date; for splits usually equal to payload
  ex_date). 2016-01-04 to today.
- payload: Full Alpaca JSON record as text. Keys vary by type: old_rate/new_rate (splits; ratio =
  new_rate/old_rate), ex_date, rate (cash per share), acquiree_symbol/acquirer_symbol, old_symbol/new_symbol,
  source_symbol/new_symbol. Read with payload->>'key'.
- retrieved_at: @LOAD

## prices
Daily stock OHLCV bars from Alpaca /v2/stocks/bars (stage prices), SIP feed, UNADJUSTED. Grain: one row per symbol
per session; key (symbol, trade_date, adjustment, feed). Only adjustment='raw' and feed='sip' are loaded, but always
filter adjustment='raw' AND feed='sip' so a future load cannot double rows. Coverage 2016-01-04 to the last finished
session, ~20.2M rows, ~13.6k symbols, every row on a trading_calendar session. Survivorship: only currently active
Alpaca symbols have rows; delisted stocks have none. Raw prices jump on split days; for returns use the
prices_adjusted view (split- and total-return-adjusted) and split_events. Keyed by CURRENT ticker: META includes the
FB years, FB carries META's history to 2022-06-08 and then a different security (an ETF), SQ has no rows (Block is
XYZ). Use ticker_history for old tickers. Before 2023 volume runs 2-17% above consolidated and some closes are the
last extended-hours trade, not the closing auction. ~1.38M rows have volume 0 with open=high=low=close: no trades
that day (Alpaca's placeholder for a halted, delisted or dormant symbol); runs of 20+ sessions are left out of
silver.prices (rule placeholder_run). Joins: symbol to securities/profiles/dividend_events; trade_date to trading_calendar or sessions.

- symbol: Key part. Current Alpaca ticker (BRK.B). History follows the current ticker: META includes the FB years; a
  reused ticker (FB) mixes two securities.
- trade_date: Key part. US/Eastern session date (DATE), always a trading_calendar session, 2016-01-04 onward. Close
  is known after 16:00 ET that day.
- open: Session open, dollars per share, UNADJUSTED (raw) for adjustment='raw'.
- high: Session high, dollars per share, unadjusted.
- low: Session low, dollars per share, unadjusted.
- close: Session close, dollars per share, unadjusted (jumps on split days). Before 2023 sometimes the last
  extended-hours trade, not the closing auction.
- volume: Shares traded (all trades Alpaca counted). 0 with open=high=low=close means no trades. Pre-2023 runs 2-17%
  above consolidated volume.
- adjustment: Key part. Price adjustment: always 'raw' in practice ('split', 'dividend', 'all' are allowed but never
  loaded). Always filter adjustment='raw'.
- feed: Key part. Market-data feed: always 'sip' (consolidated tape; 'iex' allowed, not loaded). Always filter
  feed='sip'.
- retrieved_at: Load time: when this row was fetched (UTC, the job's start; same for every row of a job). Not a data
  date. Always after the session was final.

## option_bars
Daily option OHLCV from Alpaca /v1beta1/options/bars (stage option_bars), OPRA-derived trades. Grain: one row per
contract per session WITH at least one trade (no zero-volume rows); key (contract, trade_date, feed), feed always
'historical'. Coverage 2024-02-01 to the last finished session, ~183M rows, ~11.6M contracts, ~8.1k roots; depth
varies by root (SPXW from 2025-06-20, VIX from 2025-08-29). No quotes, greeks or open interest: see options_eod and
open_interest_history, or derive greeks with Black-Scholes from close plus prices and treasury_yields. TRAPS:
underlying is the OCC ROOT, not always a ticker: SPXW = SPX weeklies, BRKB = BRK.B in prices; roots ending in a
digit (APO1; ~960 roots, ~400k rows) are adjusted contracts whose deliverable is not 100 shares, so exclude them
(NOT regexp_matches(underlying, '[0-9]$')). SPX/SPXW/SPXO/XSP/VIX/VIXW have no rows in prices and ~53k Cboe
overnight bars dated Sundays/holidays; join trading_calendar or sessions to drop or remap them. kind is 'C'/'P'
(same in every option table). Filter by underlying+expiration or contract; one trade_date across all contracts scans
every file and is slow.

- contract: Key part. OCC option symbol: root + YYMMDD + C/P + strike*1000 as 8 digits, e.g. 'AAPL261204P00330000'.
  Joins option_contract_observations.contract and options_eod.contract.
- underlying: OCC root parsed from contract, not always a ticker: 'SPXW' (SPX weeklies), 'BRKB' (BRK.B in prices),
  'APO1' (digit-ending = adjusted contract, deliverable not 100 shares). Never NULL.
- expiration: Expiration DATE parsed from the contract symbol (YYMMDD).
- kind: 'C' (call) or 'P' (put), parsed from the symbol.
- strike: Strike in dollars (symbol's last 8 digits / 1000), e.g. 330.0.
- trade_date: Key part. US/Eastern session date (DATE), 2024-02-01 onward, <= expiration. SPX/SPXW/SPXO/XSP/VIX/VIXW
  also have Sunday/holiday dates (Cboe overnight session).
- open: First trade price, dollars per share of underlying (x100 per standard contract).
- high: High trade price, dollars per share of underlying.
- low: Low trade price, dollars per share of underlying (2 one-cent bars have 0).
- close: Last trade price of the session, dollars per share of underlying (x100 per standard contract). A trade, not
  a bid/ask mid.
- volume: Contracts traded, always >= 1 (sessions without trades have no row).
- vwap: Volume-weighted average trade price, dollars per share. ~250 bars fall slightly outside [low, high].
- trade_count: Number of trades in the session.
- feed: Key part. Always 'historical' (Alpaca historical option bars, OPRA-derived).
- retrieved_at: @LOAD

## option_contract_observations
Daily snapshots of Alpaca option contract metadata (stage option_contracts from scripts/morning.sh, weekdays 09:05
ET, every active contract; also stage option_snapshots for the snapshot expiry). Grain: one row per contract per
run; key (contract, observed_at). Each morning run adds a full new snapshot (~1M+ rows) with one observed_at. Main
use: daily open interest, which Alpaca keeps no history of, so a missed morning is lost. ~2.0M rows per run; first
full run 2026-11-08 (history starts there). It is a snapshot table: for an OI history take the latest observed_at
per (contract, open_interest_date), or use the open_interest_history view. TRAP: underlying is Alpaca's ticker
(BRK.B), not the OCC root (BRKB) used by option_bars.underlying. Join on contract (OCC symbol) to option_bars and
options_eod.

- contract: Key part. OCC option symbol, e.g. 'AAPL261204P00330000'. Joins option_bars.contract and
  options_eod.contract.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the run; one value per run, each run adds a full snapshot. Take the
  latest per (contract, open_interest_date).
- underlying: Alpaca's underlying_symbol, a stock ticker like 'BRK.B' (not the OCC root 'BRKB' used in
  option_bars.underlying).
- expiration: Expiration DATE.
- strike: Strike in dollars.
- kind: 'C' (call) or 'P' (put), mapped from Alpaca's type at load (rows before 2026-11-08 were converted).
- open_interest: Open interest in contracts as of open_interest_date (OCC figure, usually the previous session).
  NULL when Alpaca has none.
- open_interest_date: US/Eastern session DATE the open_interest figure is for, usually the session before
  observed_at.
- prior_close: Last option close Alpaca has, dollars per share (x100 per contract). NULL when the contract has never
  traded.
- prior_close_date: Session DATE of prior_close.
- status: Alpaca contract status, 'active' for morning runs.
- retrieved_at: Load time: when this row was fetched (UTC, the job's start; same for every row of a job). Not a data
  date. Equals observed_at.

## options_eod
End-of-day option quote and greek snapshots (stage option_snapshots via scripts/option_snapshots.sh, weekdays 15:30
ET), from Alpaca /v1beta1/options/snapshots with feed 'indicative'. On the Basic plan bid/ask/iv/delta are Alpaca's
INDICATIVE values, not OPRA NBBO. Grain: one row per contract per session per feed; key (contract, session_date,
feed). Two kinds of rows: for the 8 stocks (AAPL, MSFT, KO, NVDA, AMZN, GOOGL, META, TSLA) the 16 strikes nearest
spot (calls and puts, up to 32 contracts) of next Friday's expiry; for the chains SPY, SPX (AM-settled root) and SPXW
(from 2026-12) every expiry 0-60 calendar days out with strikes 75-105% of the previous close (~15k contracts a
day). SPX/SPXW rows likely have NO iv or delta (none in the indicative feed on 2026-12-06, SPY had them): derive them
from the mid. Rows exist only from live runs taken 15:00-16:59 ET on a session; there is no historical backfill
(5,120 rows over 20 sessions on 2026-12-06). No underlying column: the OCC root is the contract prefix
(regexp_extract(contract, '^(.+?)[0-9]{6}[CP][0-9]{8}$', 1)). kind is 'C'/'P'. Prefer the options_derived view (adds
spot, DTE, moneyness, spread, risk-free rate; drops roots without prices) and options_surface_summary (ATM and
25-delta IV, skew, put/call OI ratio per expiry).

- contract: Key part. OCC symbol: a snapshot strike (16 nearest spot, or a chain's 75-105% band). Root
  = regexp_extract(contract, '^(.+?)[0-9]{6}[CP][0-9]{8}$', 1).
- session_date: Key part. US/Eastern session DATE the snapshot was taken in (between 15:00 and 16:59 ET).
- expiration: Expiration DATE (from the OCC symbol).
- strike: Strike in dollars.
- kind: 'C' (call) or 'P' (put).
- bid: Latest bid, dollars per share (x100 per contract). Indicative feed on the Basic plan, not OPRA NBBO. NULL
  when no quote.
- ask: Latest ask, dollars per share (x100 per contract). Indicative feed, not OPRA NBBO. NULL when no quote.
- quote_ts: TIMESTAMPTZ (UTC) of the latest quote.
- iv: Implied volatility as a FRACTION, annualized (0.25 = 25%), from Alpaca's indicative snapshot. NULL when not
  provided.
- delta: Option delta, -1..1 (calls positive, puts negative), from Alpaca's indicative snapshot. NULL when not
  provided.
- volume: Same-session option_bars volume (contracts) if already loaded at snapshot time, else NULL. Never defaulted
  to 0.
- open_interest: Open interest in contracts from contract metadata, as of open_interest_date (usually the previous
  session).
- open_interest_date: Session DATE the open_interest figure is for.
- prior_close: Last option close from contract metadata, dollars per share.
- prior_close_date: Session DATE of prior_close.
- feed: Key part. Snapshot feed: 'indicative' on the Basic plan (Alpaca-derived quotes and greeks).
- collected_at: TIMESTAMPTZ (UTC) when the snapshot was collected.

## issuer_ticker_map
SEC ticker-to-CIK map from https://www.sec.gov/files/company_tickers.json (stage sec_tickers). Grain: one row per
(issuer_cik, ticker); key (issuer_cik, ticker). ~10.4k rows, ~8.0k CIKs; current tickers only, no history. Each
ticker maps to exactly one CIK, but a CIK can have several tickers (share classes, units, warrants, preferreds):
GOOG, GOOGL share 0001652044. A CIK identifies an issuer, not a share class. TRAP: SEC writes share classes with a
dash (BRK-B, BRK-A) while Alpaca tables (prices, securities) use a dot (BRK.B); join with replace(ticker, '-', '.')
= symbol. This is the bridge from symbol tables to SEC tables (sec_filings, financial_facts, insider_transactions)
via issuer_cik. Delisted companies are absent, so historical names may not map. Prefer the security_master view,
which already carries the CIK per symbol.

- issuer_cik: Key part. SEC CIK as a 10-digit zero-padded string, e.g. '0000320193' (Apple). One CIK can have
  several tickers.
- ticker: Key part. SEC ticker, upper case, DASH for share classes ('BRK-B'); Alpaca tables use a dot ('BRK.B').
  Join with replace(ticker, '-', '.').
- company_name: SEC conformed company name, e.g. 'BERKSHIRE HATHAWAY INC'.
- retrieved_at: @LOAD

## security_identity
One row per Alpaca asset ever listed by /v2/assets (stage identities), keyed by a permanent id. Grain: one row per
Alpaca asset uuid; key security_id ('alpaca:<uuid>'). ~33.5k rows: ~14.4k active, ~19.2k inactive. More rows than
securities because a reused ticker keeps one securities row but each asset keeps its own identity row. issuer_cik is
not populated yet (NULL in every row); use issuer_ticker_map or security_master for CIKs. first_seen_at/last_seen_at
describe when THIS system saw the asset (first run 2026-11-07), not listing or delisting dates. Joins:
alpaca_asset_id = securities.alpaca_id; security_id = security_identifier_history.security_id. Prefer
security_master for the universe and ticker_history for renames.

- security_id: Key. Permanent id 'alpaca:<asset uuid>'.
- issuer_cik: Intended 10-digit SEC CIK. NOT populated yet: NULL in every row. Use issuer_ticker_map or
  security_master.
- alpaca_asset_id: Alpaca asset uuid (security_id without the 'alpaca:' prefix). Joins securities.alpaca_id.
- security_type: Alpaca asset class; always 'us_equity'.
- exchange: Listing venue: OTC, NASDAQ, NYSE, ARCA, BATS, AMEX, TXSE.
- status: 'active' or 'inactive' (delisted or retired).
- first_seen_at: TIMESTAMPTZ (UTC) this system first saw the asset (first run 2026-11-07). Not a listing date.
- last_seen_at: TIMESTAMPTZ (UTC) of the most recent run that saw the asset. Not a delisting date.
- retrieved_at: @LOAD

## security_identifier_history
Identifiers observed per Alpaca asset on each identities run (stage identities). Grain: one row per (asset,
identifier, observation); key (security_id, identifier_type, identifier_value, observed_at). ~67k rows from 2 runs;
identifier_type is always 'ticker' and source always 'alpaca'. valid_from/valid_to are NOT populated (NULL
everywhere), and so far no asset has shown more than one ticker, so this table is not yet a dated ticker map.
Pairings accumulate per run going forward, so a ticker change shows up as a new identifier_value for the same
security_id. For renames use the ticker_history view (valid_from/valid_to built from name-change actions); for the
universe use security_master. Join security_id to security_identity.

- security_id: Key part. 'alpaca:<asset uuid>'; joins security_identity.security_id.
- identifier_type: Key part. Kind of identifier; always 'ticker'.
- identifier_value: Key part. The ticker seen for the asset on that run, Alpaca format (BRK.B).
- valid_from: Intended first date the identifier was valid. NOT populated: NULL in every row. Use the ticker_history
  view.
- valid_to: Intended last date the identifier was valid. NOT populated: NULL in every row. Use the ticker_history
  view.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the identities run that saw this pairing.
- source: Always 'alpaca'.
- retrieved_at: @LOAD

## financial_facts
XBRL company facts from SEC companyfacts (stages sec_bulk_financials from the nightly companyfacts.zip, and
sec_financials per CIK). Grain: one reported value per (CIK, taxonomy, concept, unit, period, filing, frame); key
fact_id. ~130.5M rows, ~18k CIKs, filed_date 2009-04-15 to today; taxonomies us-gaap (~94%), ifrs-full, dei, srt,
... Every filing's values are kept, including restated comparatives, so one period appears once per filing that
reported it (Apple FY2023 revenue: 3 rows, fiscal_year 2023, 2024, 2025). TRAPS: fiscal_year/fiscal_period describe
the FILING, not the period; never group by fiscal_year. Pick periods by period_start/period_end, and for
point-in-time use the earliest filed_date <= the as-of date. 10-Q facts include both 3-month and year-to-date
durations (check period_end - period_start); standalone Q4 is rarely reported (FY minus 9-month YTD). frame (CY2023,
CY2023Q4, CY2023Q4I) marks SEC's one chosen fact per calendar period, often from the latest filing, so it is
as-restated. Values are in unit (USD, shares, USD/shares, pure, foreign currencies). Join issuer_cik to
issuer_ticker_map / security_master, accession_number to sec_filings.

- fact_id: Key. sha256 hex of (cik, taxonomy, concept, unit, start, end, accession, frame); stable across reloads.
- issuer_cik: 10-digit zero-padded CIK of the reporting company, e.g. '0000320193'.
- taxonomy: XBRL taxonomy: 'us-gaap' (~94%), 'ifrs-full', 'dei', 'ffd', 'srt', 'ecd', 'invest', ...
- concept: XBRL tag, e.g. 'Revenues', 'RevenueFromContractWithCustomerExcludingAssessedTax', 'NetIncomeLoss',
  'EntityCommonStockSharesOutstanding'. Companies differ in which tag they use.
- unit: Unit of value: 'USD', 'shares', 'USD/shares' (EPS), 'pure' (ratios), foreign currencies ('CNY', 'EUR', ...),
  'segment', ...
- period_start: Start DATE of a duration fact (income/cash-flow items). NULL for instant facts (balance-sheet items,
  share counts).
- period_end: End DATE of the period, or the instant date. Use this, not fiscal_year, to pick a period.
- fiscal_year: SEC 'fy' of the FILING that reported the value, NOT of the period: Apple FY2023 revenue appears with
  2023, 2024 and 2025. Never group by it. NULL for ~0.8M rows.
- fiscal_period: SEC 'fp' of the FILING: 'FY', 'Q1', 'Q2', 'Q3' (rarely 'Q4', 'H1', 'CY'...). NULL or '' when
  missing. Describes the filing, not the period.
- value: Reported value in unit (dollars for USD, shares for shares, a ratio for pure). Not scaled.
- form: Form that reported the fact: '10-Q', '10-K', '8-K', '10-K/A', '20-F', '40-F', ...
- filed_date: DATE the reporting filing was filed: the point-in-time 'known at'. Use the earliest filed_date per
  period for backtests.
- accession_number: Accession of the reporting filing, '0000320193-23-000106' (with dashes). Joins
  sec_filings.accession_number.
- frame: SEC calendar frame on the one fact SEC picked per period, e.g. 'CY2023' (year), 'CY2023Q4' (quarter),
  'CY2023Q4I' (instant); '' (empty string, not NULL) for all other facts (~55%).
- retrieved_at: @LOAD

## sec_filings
Every EDGAR filing index entry (stages sec_bulk_filings from the nightly submissions.zip, and sec_filings per CIK).
Grain: one row per (CIK, filing) pair; key (issuer_cik, accession_number). ~27.4M rows, ~991k CIKs, ~18.9M distinct
accessions, filing_date 1993 to today (9 placeholder rows dated 1980-01-02; exclude them). TRAP: issuer_cik is the
CIK whose EDGAR submissions history lists the filing, not necessarily the issuer: a Form 4 appears under the company
AND under the reporting insider's CIK, so count distinct accession_number, and filter by the company's CIK. Forms: 4
(~9.7M), 8-K, 424B2, 3, SC 13G/A, 10-Q, 6-K, 13F-HR, 10-K, ...; amendments end in /A. For event studies use
accepted_at (UTC) as the time the market could know, not filing_date. Joins: issuer_cik to issuer_ticker_map /
security_master; accession_number to financial_facts and insider_transactions.

- issuer_cik: Key part. 10-digit CIK whose EDGAR submissions history lists the filing: the company, but also a
  reporting insider or filer agent. The same accession can appear under several CIKs.
- accession_number: Key part. EDGAR accession, '0000320193-26-000026' (with dashes). Unique per filing, not per row.
- form: EDGAR form type: '4', '8-K', '10-Q', '10-K', '3', 'SC 13G/A', '13F-HR', 'S-1', '6-K', ...; amendments end in
  '/A'.
- filing_date: SEC filing DATE (filings accepted after 17:30 ET get the next business day). 9 placeholder rows are
  1980-01-02.
- report_date: Period-of-report DATE (quarter end for 10-Q, event date for 8-K). NULL when the form has none (~1/3
  of rows).
- accepted_at: EDGAR acceptance TIMESTAMPTZ in UTC, e.g. Apple 8-K at 20:30 UTC = 16:30 ET. Use as 'known at' for
  event studies. Rarely NULL.
- document_url: URL of the primary document on sec.gov/Archives. NULL when EDGAR lists no primary document.
- retrieved_at: @LOAD

## dividend_events
Alpaca cash dividends with amounts AS PAID (stage actions; the cash_dividends records of /v1/corporate-actions,
event_id = actions.action_id). Grain: one row per Alpaca dividend record; key (event_id, source), source always
'alpaca'. ~372k rows, ~17.5k symbols, ex_date 2016-01-04 to a few weeks ahead. Use this table, not dividends, for
2016 onward. TRAPS: ~659 (symbol, ex_date, amount) groups appear under two event_ids; dedupe on (symbol, ex_date,
amount_per_share) or use the dividends_clean view. One typo row (YOKEY, ex_date 3026-03-31) should be excluded.
declared_date and currency are NULL in every row; record_date/payment_date are NULL in ~100k ordinary rows.
amount_per_share has extreme outliers (max ~200929), so sanity-check against price. Amounts are not split-adjusted:
compare to raw prices.close on the same symbol. Joins: symbol and ex_date to prices (symbol, trade_date).

- event_id: Key part. Alpaca corporate-action uuid; equals actions.action_id. Duplicate events (~659 groups) have
  different ids.
- symbol: Ticker as Alpaca recorded it at the event (Alpaca format, BRK.B). Never NULL.
- declared_date: Declaration DATE. NULL in every row (Alpaca rarely provides it; never fabricated).
- ex_date: Ex-dividend DATE (US/Eastern). 2016-01-04 to a few weeks ahead; one typo 3026-03-31 (YOKEY).
- record_date: Record DATE. NULL for ~100k ordinary dividends.
- payment_date: Payable DATE. NULL for ~100k ordinary dividends.
- amount_per_share: Cash per share in dollars AS PAID (not split-adjusted). Always > 0; a few extreme outliers (up
  to ~200929), so sanity-check against price.
- currency: Currency code. NULL in every row (USD implied).
- dividend_type: 'ordinary' (~369k) or 'special' (~2.5k), from Alpaca's special flag.
- source: Key part. Always 'alpaca'.
- payload: Full Alpaca JSON record as text (keys cusip, ex_date, rate, record_date, payable_date, special, foreign,
  ...). Read with payload->>'key'.
- retrieved_at: @LOAD

## treasury_yields
US Treasury daily par yield curve (stage treasury, Treasury daily_treasury_yield_curve XML, one request per year).
Grain: one row per date per tenor; key (rate_date, curve_type, tenor, source); curve_type is always 'par_nominal'
and source 'us_treasury'. Coverage 1990-01-02 to the last published day, ~100k rows, 14 tenors. yield_percent is in
PERCENT (4.12 = 4.12%); divide by 100 for a rate. These are bond-equivalent PAR yields, not zero/spot rates. Tenors
start later than 1990: 20Y 1993-10, 1M 2001-07, 2M 2018-10, 4M 2022-10, 1.5M 2025-02; 30Y has no values 2002 to
early 2006. Missing values (N/A) have no row, never NULL. rate_date follows the bond-market calendar, not NYSE: ~14
dates are not stock sessions (e.g. Good Friday) and ~76 stock sessions have no curve (Columbus/Veterans Day), so
join to sessions with an ASOF join on rate_date <= date. Always filter one tenor (and curve_type='par_nominal').

- rate_date: Key part. Curve DATE (Treasury/bond-market business day, not identical to NYSE sessions). 1990-01-02
  onward.
- curve_type: Key part. Always 'par_nominal' (nominal par yield curve).
- tenor: Key part. Maturity: '1M', '1.5M', '2M', '3M', '4M', '6M', '1Y', '2Y', '3Y', '5Y', '7Y', '10Y', '20Y',
  '30Y'. Short tenors start late (1M 2001, 2M 2018, 4M 2022, 1.5M 2025).
- yield_percent: Bond-equivalent PAR yield in PERCENT (4.12 = 4.12%); divide by 100 for a fraction. Not a zero rate.
  Range ~0 to ~9.2. Missing values have no row.
- source: Key part. Always 'us_treasury'.
- retrieved_at: @LOAD

## earnings_events
Yahoo earnings dates with EPS estimate, actual and surprise (stage earnings, yfinance get_earnings_dates(limit=40)).
Grain: one row per (symbol, earnings date, observation run); key (symbol, expected_earnings_date, observed_at).
~164k rows, ~5.3k symbols, dates 1998 to ~6 months ahead (~4.4k future, scheduled rows). It is a snapshot table:
each run adds rows, and ~750 events already appear twice, so take the latest observed_at per (symbol,
expected_earnings_date), or use the earnings_latest view (also adds reaction_session, the first session whose price
reflects the news). TRAP: estimated_eps is the final consensus as Yahoo shows it on observed_at (all observations so
far are from 2026-11-07), not a point-in-time estimate history. Timing: actual_announcement_at is mostly 16:00 ET
(after close) or 06:00-08:00 ET (before open); convert from UTC with AT TIME ZONE 'America/New_York'. Join symbol to
prices; expected_earnings_date to sessions.

- symbol: Key part. Ticker requested from Yahoo (Alpaca format).
- expected_earnings_date: Key part. US/Eastern DATE of the report (past or scheduled); equals the ET date of
  actual_announcement_at.
- actual_announcement_at: TIMESTAMPTZ (UTC) of Yahoo's event time; scheduled time for future dates. Mostly 16:00 ET
  (after close) or 06:00-08:00 ET (before open). Convert with AT TIME ZONE 'America/New_York'.
- estimated_eps: Consensus EPS in dollars per share as Yahoo shows it on observed_at (final consensus, not as of the
  event). NULL when Yahoo has none.
- reported_eps: Reported EPS in dollars per share. NULL until reported (and for future dates).
- eps_surprise_pct: Surprise in PERCENT (5.75 = 5.75%), Yahoo's figure from unrounded estimates, so it may not match
  the two EPS columns. NULL until reported.
- source: Always 'yfinance'.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the run that saw the row. Take the latest per (symbol,
  expected_earnings_date) or use earnings_latest.

## insider_transactions
Insider transactions from SEC Forms 3/4/5 (stage insider_bulk from SEC quarterly Form 345 data sets, plus
insider_filings parsing per-filing XML). Grain: one row per transaction line in a filing; key (issuer_cik,
accession_number, security_kind, transaction_index). ~10.1M rows, ~18k issuers, ~4.1M filings; reliable from 2003
(the data sets start then). Only transactions are stored, not holdings-only lines. Multi-owner filings are
attributed to the first reporting owner. TRAPS: transaction_date is as reported and can be wrong: ~148 rows before
1990 (including years like 0012-0025) and ~67 more than a month in the future; exclude them. The market learns of a
trade at the filing (sec_filings.accepted_at via accession_number), not on transaction_date. Open-market buys are
transaction_code 'P', sales 'S'; grants (A), option exercises (M) and tax withholding (F) are not trading signals.
Join issuer_cik to issuer_ticker_map / security_master.

- issuer_cik: Key part. 10-digit CIK of the company whose securities were traded.
- accession_number: Key part. Filing accession '0000320193-26-000012' (dashes). Join sec_filings (with issuer_cik)
  for accepted_at.
- security_kind: Key part. 'non_derivative' (~7.4M, common stock lines) or 'derivative' (~2.8M,
  options/RSUs/warrants lines).
- transaction_index: Key part. 0-based position of the line within its filing and security_kind, in document order.
- reporting_owner_cik: 10-digit CIK of the insider; the first owner on multi-owner filings. Rarely NULL.
- transaction_date: Trade DATE as reported; can be wrong (years like 0012 or 2047; ~215 rows before 1990 or >1 month
  ahead). Not when the market learned of it.
- transaction_code: SEC code: P open-market buy, S open-market sale, A grant/award, M option exercise, F tax
  withholding, G gift, D disposition to issuer, J other, C conversion, X exercise, ... NULL in 28 rows.
- shares: Number of shares (or derivative units) in the transaction; DOUBLE because filings report fractional
  shares.
- price_per_share: Price in dollars per share; 0 or NULL for grants, gifts and other non-market lines.
- acquired_disposed: 'A' acquired or 'D' disposed.
- ownership_type: 'D' direct (~8.6M) or 'I' indirect (~1.5M, e.g. via trust or family).
- retrieved_at: @LOAD

## trading_calendar
Exchange trading calendar from Alpaca /v2/calendar (stage calendar). Grain: one row per NYSE/Nasdaq trading session;
key trade_date. ~15.1k rows, 1970-01-02 to 2029-12-24 (about three years ahead), ~250 sessions a year. Days that are
not sessions (weekends, holidays) have no row. ~81 early closes (13:00 ET) around July 3, Black Friday and Christmas
Eve. All times are US/Eastern wall-clock 'HH:MM' strings. This table defines what counts as a session for every
check in the lake: prices has bars only on these dates; option_bars has extra Sunday/holiday bars for
SPX/SPXW/SPXO/XSP/VIX/VIXW (Cboe overnight session) that a join here removes. Prefer the sessions view, which adds a
session index, prev/next session and expiry flags (use it for 'N sessions later' logic instead of date arithmetic).
Join trade_date to prices.trade_date, option_bars.trade_date, options_eod.session_date.

- trade_date: Key. A NYSE/Nasdaq session DATE (US/Eastern). Non-session days have no row. 1970-01-02 to 2029-12-24.
- open_time: Regular-session open, US/Eastern 'HH:MM' text; always '09:30'.
- close_time: Regular-session close, US/Eastern 'HH:MM' text: '16:00', or '13:00' on early-close days.
- early_close: TRUE when close_time is before 16:00 (~81 days: around July 3, Black Friday, Christmas Eve).
- session_open: Extended-hours session start, US/Eastern 'HH:MM'; always '04:00'.
- session_close: Extended-hours session end, US/Eastern 'HH:MM': '20:00', or '17:00' on early-close days.
- settlement_date: Settlement DATE for trades on trade_date (T+1 since 2024-05-28, T+2 before, longer historically).
- retrieved_at: @LOAD

## news
Alpaca news headlines and summaries (stage news, /v1beta1/news, Benzinga and other providers). Grain: one row per
article; key id. Bodies are NOT stored (url points at the article). ~2.29M rows, 2015-01-01 to today (as of
2026-11-08), ~1-2k articles a day. TRAPS: source is '' before 2022, then 'benzinga' ('fiscal.ai' from 2026, with
author NULL); author holds the provider or byline. summary is NULL for ~73% of rows. symbols is a comma-separated
string of tickers AS TAGGED AT PUBLICATION ('' for ~101k articles with none; renamed companies split: FB until
2022-06, then META). Prefer the news_symbols view: one row per (article, ticker) with session_date (the session the
article can first affect) and current_symbol (FB -> META). Otherwise explode with unnest(string_split(symbols,
',')); do not use LIKE '%AAPL%' (matches AAPLX-style tickers). Point-in-time: created_at (UTC) is when the article
was known. updated_at differs from created_at for ~48% of rows.

- id: Key. Alpaca news article id (integer).
- created_at: Publication TIMESTAMPTZ (UTC): the point-in-time 'known at'. Convert with AT TIME ZONE
  'America/New_York' for session logic.
- updated_at: TIMESTAMPTZ (UTC) of the last edit; differs from created_at for ~48% of rows.
- headline: Article headline text.
- summary: Short summary when the provider sends one, else NULL (~73% of rows). Article bodies are not stored.
- author: Byline as Alpaca sends it ('Benzinga Newsdesk', 'Benzinga', a reporter's name); NULL when empty (all
  fiscal.ai rows).
- source: Provider as Alpaca sends it: '' (empty string) before 2022, then 'benzinga'; 'fiscal.ai' from 2026.
- url: Link to the full article on the provider's site, e.g. 'https://www.benzinga.com/...'.
- symbols: Comma-separated tickers as tagged at publication, e.g. 'EPP,EWJ'; '' (empty, not NULL) for ~4% with none.
  Prefer the news_symbols view (one row per article and ticker, with session_date and current_symbol).
- retrieved_at: @LOAD

## analyst_rating_changes
Broker rating changes (upgrades, downgrades, initiations, price-target moves) from Yahoo quoteSummary module
upgradeDowngradeHistory (stage analysts). REAL history, unlike the other three analyst tables. Grain: one row per
(symbol, timestamp, firm); key (symbol, graded_at, firm). Append-only: each run adds only keys not stored yet. ~160k
rows and growing (analysts stage still running), ~1.5k+ symbols, graded_at 2011-12 to today. Covers active EQUITY
symbols only (no ETFs). action: main (maintain, ~65%), init, down, up, reit. from_grade is NULL for ~40%
(initiations and maintains). Grades are each broker's own wording (Buy, Overweight, Outperform...), not a common
scale. Point-in-time: graded_at (UTC) is when the change was known. Join symbol to prices; for the current consensus
see analyst_consensus.

- symbol: Key part. Ticker (Alpaca format), active EQUITY symbols only.
- graded_at: Key part. TIMESTAMPTZ (UTC, from Yahoo's epoch) when the rating change was published: the 'known at'.
- firm: Key part. Broker name, e.g. 'Morgan Stanley'; '' (empty string, not NULL) when Yahoo has none (a handful of
  rows).
- action: 'main' (maintain, ~65%), 'init' (initiate), 'down' (downgrade), 'up' (upgrade), 'reit' (reiterate).
- from_grade: Previous rating in the broker's own words ('Buy', 'Overweight', 'Neutral', ...). NULL when not given
  (~40%, e.g. initiations).
- to_grade: New rating in the broker's own words ('Buy', 'Overweight', 'Outperform', ...). Not a common scale across
  brokers.
- price_target_action: 'Raises', 'Lowers', 'Announces', 'Maintains', 'Removes', 'Adjusts' as Yahoo spells it (one
  row 'LOwers'); NULL when no target news (~9%).
- price_target: New price target in dollars per share. NULL when not given.
- prior_price_target: Previous price target in dollars per share. NULL when not given.
- retrieved_at: @LOAD

## analyst_consensus
SNAPSHOT of Yahoo analyst consensus (stage analysts; quoteSummary recommendationTrend plus financialData). Grain:
one row per symbol per observation per period; key (symbol, observed_at, period). period '0m' = current month,
'-1m', '-2m', '-3m' = earlier months' counts. Price targets, recommendation_mean/key, analyst_count and
current_price are only on '0m' (NULL on the other periods). ~4.6k rows and growing, ~1.5k symbols, all observed
2026-11-08; active EQUITY symbols only. It is a snapshot, not history: filter period='0m' and take the latest
observed_at PER SYMBOL (each job stamps its own observed_at, so a global max(observed_at) returns only one batch).
History builds forward with each analysts run. Join symbol to prices and profiles.

- symbol: Key part. Ticker (Alpaca format), active EQUITY symbols only.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the job that took the snapshot; differs between job batches, so take
  the latest per symbol.
- period: Key part. '0m' current month; '-1m', '-2m', '-3m' earlier months (counts only). Filter period='0m' for the
  current consensus.
- strong_buy: Number of analysts rating Strong Buy in the period.
- buy: Number of analysts rating Buy in the period.
- hold: Number of analysts rating Hold in the period.
- sell: Number of analysts rating Sell in the period.
- strong_sell: Number of analysts rating Strong Sell in the period.
- recommendation_mean: Mean rating, 1 = strong buy ... 5 = strong sell. '0m' only; NULL on other periods and for
  some symbols.
- recommendation_key: Yahoo's label: 'strong_buy', 'buy', 'hold', 'underperform', 'sell', or 'none'. '0m' only, NULL
  on other periods.
- analyst_count: Number of analyst opinions behind the targets and mean. '0m' only.
- target_mean: Mean analyst price target, dollars per share. '0m' only; NULL when no targets.
- target_median: Median analyst price target, dollars per share. '0m' only.
- target_high: Highest analyst price target, dollars per share. '0m' only.
- target_low: Lowest analyst price target, dollars per share. '0m' only.
- current_price: Yahoo's share price in dollars at observation time. '0m' only.

## top_holders
SNAPSHOT of Yahoo top holders (stage analysts; quoteSummary institutionOwnership, fundOwnership, insiderHolders).
Grain: one row per symbol per observation per holder; key (symbol, observed_at, holder_type, holder). holder_type:
'institution' and 'fund' (top 10 each, from 13F / N-PORT; report_date = filing period, pct_held/value/pct_change
set) or 'insider' (relation, last_transaction set; pct_held/value/pct_change NULL). ~55k rows, ~2.6k symbols, all
observed 2026-11-08; active EQUITY symbols only. Not history: take the latest observed_at per symbol (each job has
its own observed_at). pct_held and pct_change are FRACTIONS (0.0321 = 3.21%). Top 10 only, so it cannot give total
institutional ownership; use holder_breakdown for that. Join symbol to prices; insiders are names, not CIKs (no join
to insider_transactions).

- symbol: Key part. Ticker (Alpaca format), active EQUITY symbols only.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the job that took the snapshot; take the latest per symbol.
- holder_type: Key part. 'institution' (top 10 from 13F), 'fund' (top 10 mutual funds/ETFs from N-PORT) or
  'insider'.
- holder: Key part. Organization name (institutions, funds) or insider's name as Yahoo shows it, e.g. 'Blackrock
  Inc.'. Not a CIK.
- report_date: DATE of the holdings report (13F/N-PORT period end) for institutions and funds; insider's latest
  position or transaction date for insiders.
- shares: Shares held (position). NULL for some insiders.
- pct_held: FRACTION of shares outstanding held (0.0321 = 3.21%). Institutions and funds only; NULL for insiders.
- value: Position market value in dollars. Institutions and funds only; NULL for insiders.
- pct_change: FRACTION change in position since the prior report (0.05 = +5%). Institutions and funds only.
- relation: Insider's role, e.g. 'Chief Executive Officer', 'Director'. Insiders only; NULL otherwise.
- last_transaction: Insider's last transaction description, e.g. 'Stock Award(Grant)', 'Sale', 'Purchase', 'Stock
  Gift'. Insiders only; NULL otherwise.

## holder_breakdown
SNAPSHOT of Yahoo's ownership breakdown (stage analysts; quoteSummary majorHoldersBreakdown). Grain: one row per
symbol per observation; key (symbol, observed_at). ~2.6k rows, ~2.6k symbols, all observed 2026-11-08; active EQUITY
symbols only. Percent columns are FRACTIONS (0.65 = 65%) and can exceed 1 because Yahoo's 13F aggregation double
counts (max institutions_float_pct ~13.5); cap or flag values above 1. Not history: take the latest observed_at per
symbol (each job has its own observed_at). Join symbol to prices, profiles, top_holders.

- symbol: Key part. Ticker (Alpaca format), active EQUITY symbols only.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the job that took the snapshot; take the latest per symbol.
- insiders_pct: FRACTION of shares held by insiders (0.05 = 5%). Can exceed 1 on bad Yahoo data.
- institutions_pct: FRACTION of shares outstanding held by institutions (0.65 = 65%); can exceed 1 (Yahoo 13F
  aggregation).
- institutions_float_pct: FRACTION of the float held by institutions; can exceed 1 (max ~13.5 seen), so flag values
  above 1.
- institution_count: Number of institutions reporting a position. NULL for some symbols.

## fund_profiles
SNAPSHOT of Yahoo fund data for ETFs and mutual funds (stage fund_profiles; one quoteSummary request with modules
fundProfile,defaultKeyStatistics,summaryDetail per active symbol whose profiles.quote_type is ETF or MUTUALFUND).
Grain: one row per symbol per observation; key (symbol, observed_at). Values are today's, not history: take the
latest observed_at per symbol; history builds forward with each run. expense_ratio is the fund's annual operating
expense ratio as a FRACTION (SPY 0.000945 = 0.0945%). It is already netted out of the fund's NAV and so out of
prices/close_tr: do NOT subtract it again from a price-based return; use it to report how much of the return the
fund kept. Symbols Yahoo has no fund profile for have no row. Join symbol to prices, profiles.

- symbol: Key part. Ticker (Alpaca format) of an ETF or mutual fund.
- observed_at: Key part. TIMESTAMPTZ (UTC) of the job that took the snapshot; take the latest per symbol.
- fund_family: Issuer, e.g. 'SPDR State Street Global Advisors', 'iShares'.
- category: Morningstar-style category, e.g. 'Large Blend', 'Trading--Leveraged Equity'.
- legal_type: Yahoo legal type, e.g. 'Exchange Traded Fund'.
- expense_ratio: Annual report expense ratio, FRACTION (0.000945 = 0.0945%/yr). Already inside the fund's NAV and
  prices.
- net_expense_ratio: Net expense ratio after waivers, FRACTION. Usually NULL for ETFs.
- gross_expense_ratio: Gross expense ratio before waivers, FRACTION. Usually NULL for ETFs.
- twelve_b1: 12b-1 distribution fee, FRACTION. Mutual funds; NULL for ETFs.
- front_load: Maximum front-end sales load, FRACTION. Mutual funds; NULL for ETFs.
- deferred_load: Maximum deferred sales load, FRACTION. Mutual funds; NULL for ETFs.
- turnover: Annual holdings turnover, FRACTION (0.03 = 3% of the portfolio traded per year).
- total_assets: Fund total assets in dollars (summaryDetail.totalAssets; SPY ~7.97e11 on 2026-11-09).
- inception_date: Fund inception date.
- trailing_yield: Yahoo's trailing 12-month distribution yield, FRACTION.
