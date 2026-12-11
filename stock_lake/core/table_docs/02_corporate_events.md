# Corporate events: bronze yahoo_actions, silver events_*, gold overrides / corporate_events / data_issues

## silver.events_alpaca
Canonical corporate events from Alpaca /v1/corporate-actions (stage actions), 2016 on (SILVER, schema lake.silver).
Rebuilt in full by scripts/derive.py from bronze lake.actions (full JSON payloads) with the alpaca_event adapter in
events.py; rows breaking a contracts.py reject rule are left out (counted in data_issues as 'bronze_excluded' and in
quarantine_summary). Every source uses this same schema (lake.EVENT_DDL): one row per source record, key source_id.
Amounts are AS PAID on that day's share basis, the basis of raw prices. Mergers, spin-offs, name changes, unit
splits and rights get symbol from the payload, so symbol is never NULL here (it is in lake.actions). ~659 dividends
appear under two source_ids (an Alpaca duplication; merged in corporate_events). share_ratio = new shares per old
(10 = 10-for-1, 0.05 = 1-for-20, 1.05 = 5% stock dividend). event_type is one of events.EVENT_TYPES. This is
per-source input, not the answer: the same event can appear here and in the other source, and nothing has been
checked against prices. For analysis use lake.corporate_events (merged, price-checked, with factors), split_events,
dividends_clean, prices_adjusted and delisting_returns.

- source_id: Key. Alpaca corporate-action uuid (= lake.actions.action_id; for cash dividends also
  dividend_events.event_id).
- source: Always 'alpaca'.
- symbol: Ticker the event happens to, upper case, Alpaca format (BRK.B). From the payload for types where
  lake.actions.symbol is NULL: acquiree (mergers), parent (spin-offs, rights), old ticker (name changes, unit
  splits). Can be a CUSIP or 'X_DELISTED' when Alpaca has no ticker (flag rule symbol_not_ticker).
- event_type: One of events.EVENT_TYPES: split, reverse_split, stock_dividend, unit_split, cash_dividend,
  special_dividend, capital_gain, return_of_capital, spin_off, rights, cash_merger, stock_merger, stock_cash_merger,
  worthless, redemption, partial_call, reorganization, name_change. Splits take their type from the ratio (> 1
  split, < 1 reverse_split).
- ex_date: Ex-date (US/Eastern): Alpaca ex_date, else effective_date, else process_date (see ex_date_source). Not
  yet snapped to prices; corporate_events.ex_date is.
- ex_date_source: Which Alpaca field ex_date came from: 'ex_date', 'effective_date' or 'process_date'.
- share_ratio: New shares per old share for split, reverse_split and stock_dividend (new_rate/old_rate; a
  stock-dividend rate is already new per old, 1.05 = 5%). NULL for other types.
- cash_amount: Cash per share AS PAID, in currency (NULL = USD): dividend rate; long_term_rate + short_term_rate for
  capital gains; call price for partial calls. NULL for other types.
- currency: ISO currency code when Alpaca sends one; NULL means USD (Alpaca sends none for dividends).
- flags: Comma-separated, sorted: foreign, special, return_of_capital, ratio_type_mismatch (Alpaca's split group
  disagrees with the ratio's direction, or the ratio is 1), rate_as_fraction (a stock-dividend rate below 1 was
  turned into 1 + rate), cusip_changed (name changes), self_merger (Alpaca merged the symbol into itself; with a
  ratio away from 1 the row is a split / reverse_split), self_merger_cash (that split also paid cash, kept in
  cash_amount and not applied), or Alpaca's dividend sub_type. NULL when none.
- other_symbol: Spun-off company (spin_off), acquirer (mergers), new ticker (name_change, unit_split, a split with a
  new symbol), rights symbol, or the first stock_movements symbol (reorganization).
- other_ratio: Shares of other_symbol per share of symbol: new_rate/source_rate (spin-offs),
  acquirer_rate/acquiree_rate (stock mergers), rate (rights), new_rate/old_rate (unit splits).
- terminal_cash: Cash per share received when symbol stops trading: rate (cash mergers, redemptions),
  cash_rate/acquiree_rate (stock-and-cash mergers), cash_rate (reorganizations), 0 (worthless).
- declared_date: Declaration DATE when Alpaca sends one (rarely).
- record_date: Record DATE (dividends).
- payable_date: Payable DATE (dividends).
- process_date: DATE Alpaca processed the action (lake.actions.process_date).
- known_at: Earliest time the event was knowable (point-in-time): declared_date, else process_date.
- payload: The full Alpaca record as JSON text (sorted keys), including 'type' (the Alpaca group key).
- retrieved_at: retrieved_at of the bronze lake.actions row.

## silver.events_yfinance
Canonical corporate events from Yahoo Ticker.actions (stage dividends): splits, dividends, capital gains, back to
1962 (SILVER, schema lake.silver). Rebuilt in full by scripts/derive.py from bronze lake.yahoo_actions with the
yahoo_events_from_rows adapter in events.py; rows breaking a contracts.py reject rule are left out (counted in
data_issues as 'bronze_excluded' and in quarantine_summary). Every source uses this same schema (lake.EVENT_DDL):
one row per source record, key source_id. Amounts are AS PAID on that day's share basis, the basis of raw prices:
Yahoo's split-adjusted cash amounts are multiplied back by the product of the later split ratios in the same
response (payload keeps yahoo_amount and split_factor). Yahoo is the only corporate-action source before 2016.
share_ratio = new shares per old (10 = 10-for-1, 0.05 = 1-for-20, 1.05 = 5% stock dividend). event_type is one of
events.EVENT_TYPES. This is per-source input, not the answer: the same event can appear here and in the other
source, and nothing has been checked against prices. For analysis use lake.corporate_events (merged, price-checked,
with factors), split_events, dividends_clean, prices_adjusted and delisting_returns.

- source_id: Key. '<SYMBOL>:<event_type>:<ex_date>', e.g. 'AAPL:cash_dividend:2020-02-07'.
- source: Always 'yfinance'.
- symbol: Ticker requested from Yahoo, upper case, Alpaca format (BRK.B).
- event_type: 'split' or 'reverse_split' (from Yahoo's ratio), 'cash_dividend' or 'capital_gain'. Yahoo does not
  distinguish special dividends.
- ex_date: Ex-date (US/Eastern) as Yahoo lists it. Not yet snapped to prices; corporate_events.ex_date is.
- ex_date_source: Always 'ex_date'.
- share_ratio: New shares per old share as Yahoo reports it (4.0 = 4-for-1, 0.05 = 1-for-20); NULL for cash rows.
- cash_amount: Cash per share AS PAID: Yahoo's split-adjusted amount x product of the later split ratios in the same
  response, rounded to 6 decimals. NULL for splits.
- currency: Always NULL (USD implied).
- flags: 'yahoo_price_factor' on a split row whose ratio is not a clean p:q (Yahoo books spin-offs and foreign stock
  dividends as splits, e.g. GE 1.281, TSM 1.23): a price-adjustment factor, never applied as a share split on its
  own. NULL otherwise.
- other_symbol: Always NULL.
- other_ratio: Always NULL.
- terminal_cash: Always NULL.
- declared_date: Always NULL.
- record_date: Always NULL.
- payable_date: Always NULL.
- process_date: Always NULL.
- known_at: ex_date: Yahoo's history is retrospective, so no earlier knowledge time is known.
- payload: JSON: {'yahoo_amount', 'split_factor'} for cash rows (as_paid = yahoo_amount x split_factor),
  {'yahoo_split'} for splits.
- retrieved_at: Latest retrieved_at among the symbol's bronze lake.yahoo_actions rows.

## yahoo_actions
Yahoo Finance corporate actions exactly as yfinance Ticker.actions returns them (bronze; stage dividends, one
history request per symbol; the dividends are also written to lake.dividends). Grain: one row per symbol, date and
action type; key (symbol, action_date, action_type). action_type: 'dividend', 'split', 'capital_gain' (funds). Days
with value 0 are not stored. TRAP: dividend and capital_gain values are SPLIT-ADJUSTED for every later split (AAPL
2020-02-07: 0.1925; 0.77 was paid), while lake.prices is raw; split values are new shares per old. Do not use this
table for yields or total returns: read lake.silver.events_yfinance (converted to as paid) or, better,
corporate_events / dividends_clean. Empty until the dividends stage reruns with the Ticker.actions handler (0 rows
on 2026-11-08).

- symbol: Key part. Ticker the history was requested for (Alpaca format, BRK.B).
- action_date: Key part. Ex-date of the action (DATE, US/Eastern), as Yahoo lists it.
- action_type: Key part. 'dividend', 'split' or 'capital_gain' (Yahoo columns Dividends, Stock Splits, Capital
  Gains).
- value: As Yahoo returns it. dividend / capital_gain: dollars per share ADJUSTED FOR EVERY LATER SPLIT (not as
  paid). split: new shares per old share (4.0 = 4-for-1, 0.05 = 1-for-20). Never 0 (no-event days are not stored).
- retrieved_at: @LOAD

## event_overrides
GOLD: manual corrections to corporate events, reloaded in full by scripts/derive.py on every run from
overrides/corporate_events.csv (in git; that file, not this table, is what to edit). Grain: one row per CSV line;
key (symbol, ex_date, event_type, op), last line wins. op 'add' creates a missing event; 'set' replaces share_ratio
/ cash_amount / other_symbol / other_ratio / terminal_cash of the source or inferred event with the same symbol and
event_type within 3 days of ex_date (empty fields keep the source value); 'suppress' removes that event from every
factor and view. Overrides beat every source (precedence override > Alpaca > Yahoo) and make the event confidence
'override'. A data_issues row with an override for its symbol within 3 days becomes status 'overridden'.

- symbol: Key part. Ticker, upper-cased on load.
- ex_date: Key part. Ex-date of the event. set/suppress match a source or inferred event within 3 days.
- event_type: Key part. One of events.EVENT_TYPES; must equal the event's type for set/suppress to match.
- op: Key part. 'add' (new event), 'set' (replace values of the matching event), 'suppress' (remove it from all
  factors).
- share_ratio: New shares per old share (add / set); NULL keeps the source value on set.
- cash_amount: Cash per share as paid, dollars (add / set); NULL keeps the source value on set.
- other_symbol: Spun-off company or acquirer (add / set); NULL keeps the source value on set.
- other_ratio: Shares of other_symbol per share (add / set); NULL keeps the source value on set.
- terminal_cash: Cash per share at delisting (add / set); NULL keeps the source value on set.
- note: Why: cite the filing, notice or news the correction rests on.
- loaded_at: When scripts/derive.py loaded the line (UTC). For add rows it is also corporate_events.known_at.

## corporate_events
GOLD: resolved corporate events, rebuilt by scripts/derive.py (daily, and hourly during a backfill). Inputs:
silver.events_alpaca + silver.events_yfinance + splits inferred from raw prices + event_overrides. Duplicate ids
collapse; Alpaca and Yahoo events with the same symbol and family within 3 days and values within 2% (cash: or
within $0.0005, Yahoo's 3-decimal rounding) merge into one row (sources 'alpaca,yfinance'); precedence override >
Alpaca > Yahoo. Split-type events are checked against the raw close-to-close jump within 14 days and ex_date is
snapped to it (ex_date_recorded keeps the source date). Unrecorded splits are inferred only with corroboration
outside price (volume scaling, an adjusted option root, split news, a CUSIP change) and no disqualifier (earnings,
bad news; for down moves also an ex-day volume spike), so real crashes are not smoothed away. Grain: one row per
resolved event; key event_id. ONLY status='applied' rows adjust prices: price_factor feeds prices_adjusted
(factor_kind split / dividend / distribution) and split-type rows feed split_history. 'flagged' rows are open
questions, each with a data_issues row; 'suppressed' rows were removed by an override. Terminal events (mergers,
worthless, redemptions) have no factor and feed delisting_returns. For dividends use dividends_clean, for splits
split_events.

- event_id: Key. md5 of (symbol, event_type, recorded ex_date, first source id); stable while the source record
  exists.
- symbol: Ticker the event happens to (Alpaca format, BRK.B). For mergers: the acquiree; spin-offs: the parent.
- event_type: One of events.EVENT_TYPES (split, reverse_split, stock_dividend, cash_dividend, special_dividend,
  capital_gain, return_of_capital, spin_off, rights, cash_merger, stock_merger, stock_cash_merger, worthless,
  redemption, unit_split, partial_call, reorganization, name_change).
- ex_date: First session on the new basis (US/Eastern). Split-type events: snapped to the raw price jump that
  matches the ratio (within 14 days; within 7 for a ratio mismatch).
- ex_date_recorded: The source's ex_date before snapping; NULL for inferred splits and for non-split events.
- share_ratio: New shares per old share (split types; after a set override, or Yahoo's ratio when only Yahoo's
  matched prices).
- cash_amount: Cash per share AS PAID in currency (cash types, partial calls); after a set override.
- currency: ISO code when the source gave one; NULL means USD. Non-USD cash events are flagged, not applied.
- flags: Source flags carried from silver (foreign, special, return_of_capital, ratio_type_mismatch, ...).
- other_symbol: Spun-off company, acquirer, new ticker or rights symbol.
- other_ratio: Shares of other_symbol received per share of symbol.
- terminal_cash: Cash per share received when the symbol stops trading (0 for worthless).
- factor_kind: Which prices_adjusted factor the event feeds: 'split', 'dividend', 'distribution' (spin-offs); NULL
  for events without a price factor (mergers, name changes, rights, ...).
- price_factor: Multiplier on raw prices before ex_date: split 1/share_ratio; dividend 1 - cash_amount/prev_close;
  distribution 1 - other_ratio x spun-off first close / prev_close. NULL when it cannot be computed (no prior close,
  cash >= price).
- prev_close: Last raw close before ex_date, dollars (cash events, spin-offs, inferred splits); NULL otherwise.
- expected_jump: 1 / share_ratio: the close-to-close move a split should cause (split types only).
- observed_jump: Raw close / previous close on the snapped ex_date; NULL when no matching jump was found.
- confidence: How the event was established: override, confirmed (source and price jump agree; for cash, both
  sources agree), source_only (nothing in prices to check), inferred_high (unrecorded split, corroborated), conflict
  (sources or prices disagree, or demoted because it made the move worse), no_move (recorded split, prices did not
  move), inferred_low (weak inference or unpriced spin-off), outlier (implausible cash amount).
- status: 'applied' (adjusts prices and split_history), 'flagged' (not applied; see data_issues), 'suppressed'
  (removed by an override).
- sources: 'alpaca', 'yfinance', 'alpaca,yfinance' (both agree), 'inferred' (from prices) or 'override'.
- source_ids: Comma list of the silver source_ids merged into this event (Alpaca duplicates included), or
  'inferred:<SYMBOL>:<date>' / 'override:<SYMBOL>:<type>:<date>'.
- evidence: JSON: the price-check outcome and bars on each side, Yahoo's disagreeing value, yahoo_gross and
  withholding_rate (ADR dividends: Alpaca's foreign amounts are net of withholding, Yahoo's gross; the net amount is
  applied), a corroborating yahoo_price_factor, inference evidence (residual, levels held, volume ratio,
  corroborations, disqualifiers, required count), override note, and demotion details. Read with evidence->>'key'.
- known_at: Point-in-time: Alpaca declared_date else process_date; Yahoo ex_date; override load time; derive run
  time for inferred splits.
- derived_at: When scripts/derive.py built this row (UTC).

## data_issues
GOLD: every anomaly found by scripts/derive.py's corporate-event resolution and contract counts, one row per issue,
merged with the previous run so first_seen survives and issues no longer found become 'resolved'. Key issue_id (hash
of issue_type, symbol or rule, event_date, table_name). severity: 'error' = a human must act now (factor_sanity
involving an override: an adjustment that breaks prices); 'warn' = review queue (split_no_move,
split_ratio_mismatch, split_makes_worse, factor_makes_worse, source_conflict, inferred_low, dividend_ge_price,
yahoo_nonshare_factor, dividend_outlier, spin_off_unpriced, merger_no_terminal, prices_after_delisting,
ticker_reuse, unexplained_jump, bronze_excluded); 'info' = for reference (split_no_prices, inferred_high,
special_dividend_large, contract_flag). status: 'open', 'auto_applied' (inferred split applied), 'overridden' (an
override line covers it), 'resolved'. suggested_override is a ready line for overrides/corporate_events.csv (verify
first). An open 'error' row makes scripts/check_data.py exit 1. Duck Pond /issues shows this table; new rows are
also appended to data/logs/issues.log. Filter WHERE status = 'open' for the current queue.

- issue_id: Key. md5 of (issue_type, symbol or rule, event_date, table_name); stable across runs.
- issue_type: What was found, e.g. split_no_move, split_ratio_mismatch, source_conflict, inferred_low,
  inferred_high, unexplained_jump, dividend_outlier, factor_sanity, bronze_excluded (see the table comment and
  docs/ETL.md section 10.4).
- severity: 'error' (a human must act now; check_data.py exits 1 while one is open), 'warn' (review), 'info'
  (reference).
- symbol: Affected ticker; NULL for per-table contract counts (bronze_excluded, contract_flag).
- event_date: Ex-date of the event, or first day of the anomaly; NULL for contract counts.
- table_name: Where it shows: 'corporate_events', 'prices', 'prices_adjusted', or the table of a contract rule
  ('prices', 'silver.events_alpaca', ...).
- details: JSON with the evidence (event_id, ratios, observed jump, returns, rule and row count, ...). Read with
  details->>'key'.
- suggested_override: A ready line for overrides/corporate_events.csv when one fits, else NULL. A starting point:
  verify the ratio, amount and date before pasting.
- status: 'open', 'auto_applied' (inferred_high: applied without review), 'overridden' (an override line for the
  symbol within 3 days of event_date), 'resolved' (no longer found).
- first_seen: When a derive run first found the issue (UTC); kept across runs.
- last_seen: Last derive run that found it (UTC).
- resolved_at: When it stopped being found (UTC); NULL while it is still found.

## quarantine_summary
GOLD: rows per contracts.py rule, one row per (table_name, rule), replaced in full by every scripts/derive.py run
from the same counts that feed data_issues (bronze_excluded, contract_flag), zero counts included. action 'reject':
rows left out of the silver view (the counts of lake.silver.quarantine); 'flag': rows kept with a flag.
silver.events_* rows count the rejects of the silver events build (rule 'untypable' included). NOT counted:
option_bars, financial_facts, option_bars_1m and stock_bars_1m (too big to scan every run; scripts/check_data.py
counts their rules, the minute tables on sampled sessions), and a table whose rule SQL failed to bind that run
(logged). Read this for counts (instant); read lake.silver.quarantine, filtered on table_name and rule, for the rows
themselves.

- table_name: Key part. Table the rule checks: a bronze table ('prices', 'option_contracts', ...) or
  'silver.events_alpaca' / 'silver.events_yfinance'.
- rule: Key part. contracts.py rule name (Rule.name), or 'untypable' (silver events build: a record that could not
  be typed).
- action: 'reject' (rows left out of silver; listed in lake.silver.quarantine) or 'flag' (rows kept in silver).
- rows: Rows breaking the rule when derive.py ran; 0 = the rule was checked and nothing broke it.
- derived_at: When scripts/derive.py counted (UTC); the same for every row of a run.
