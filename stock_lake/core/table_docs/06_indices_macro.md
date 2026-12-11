# Market indices and the macro calendar

## index_prices
Daily OHLC of market indices (stage index_prices): from Yahoo (yfinance Ticker.history, auto_adjust=False), VIX
(^VIX), VIX3M (^VIX3M), VIX6M (^VIX6M), VVIX (^VVIX), VIX9D (^VIX9D), SPX (^GSPC), NDX (^NDX), RUT (^RUT), SKEW
(^SKEW), DJI (^DJI), OEX (^OEX), MOVE (^MOVE, the ICE BofA MOVE index: 1-month implied volatility of Treasury
options, in basis points; from 2002-11-12, and most bars are close-only with O = H = L = C); from Cboe's daily CSVs, VIX1Y (Yahoo has no ^VIX1Y history; yahoo_symbol
'cboe:VIX1Y', volume NULL, close-only bars with O = H = L = C until about 2018-03; one 2018-12-03 bar has high < low
and is rejected in silver) and SET, the SPX special opening quotation (yahoo_symbol 'cboe:SET', one value per
session stored as O = H = L = C, volume NULL; Cboe has it from 1998-07-09). SET is computed from each component's
opening trade: on a standard monthly SPX expiration it is the AM settlement value; on other days it is only an
opening-print level, not a tradable price, and not the open of the Yahoo SPX bar (a median 3.8 points apart on the
2010-2025 monthly expirations, up to 50). Cboe skips some sessions (~120 since 2000, mostly 2000-2009; 2020-10-16, a
monthly expiration, is missing), each flagged session_gap_before in silver. Grain: one row per index per session;
key (symbol, trade_date). Stored from 2000-01-01 only (Yahoo goes back to 1927 for ^GSPC, 1990 for ^VIX) to keep the
table small. ~78k rows: SPX/NDX/RUT/VIX/SKEW from 2000-01-03 (~6.7k each; SKEW misses ~70 sessions), VVIX from
2007-01-03, VIX3M from 2006-07-17, VIX9D from 2011-01-03, MOVE from 2002-11-12 (~6k), VIX6M from 2008-01-02, VIX1Y from 2007-01-03 (Cboe
back-calculated it before its 2010s launch), SET from 2000-01-04 (~6.65k). Read SET for option settlement through
lake.optionsdx_spx_quotes.settlement_value. Only final bars (sessions finished per coverage.last_final_session).
TRAP: Yahoo has a few VIX bars on NYSE holidays (2026-05-25, 2026-09-07); join to trading_calendar when you need
NYSE sessions only. Index levels, not tradable prices: no splits or dividends, so no adjustment. symbol is the plain
name without Yahoo's caret; it does NOT join to prices/securities (SPY is the ETF, SPX the index). Joins: trade_date
to prices.trade_date or trading_calendar.trade_date; SPX/VIX also match option_bars.underlying ('SPX', 'VIX').

- symbol: Key part. Index name without Yahoo's caret: 'VIX', 'VIX3M', 'VIX6M', 'VIX1Y', 'VVIX', 'VIX9D', 'SPX',
  'NDX', 'RUT', 'SKEW', 'DJI', 'OEX', 'MOVE' (Treasury implied vol, Yahoo ^MOVE), and 'SET' (SPX special opening quotation, Cboe).
- yahoo_symbol: Source of the row: the Yahoo ticker ('^VIX', '^GSPC', ...), or 'cboe:VIX1Y' / 'cboe:SET' for Cboe's
  daily CSVs.
- trade_date: Key part. Session DATE (exchange local date). 2000-01-03 onward.
- open: Opening index level (as Yahoo returns it, float32-style precision such as 7376.85986328125; round to 2
  decimals for display).
- high: Session high index level.
- low: Session low index level.
- close: Closing index level (VIX: 16:15 ET settlement-style close; SPX/NDX/RUT: 16:00 ET; SET: the special opening
  quotation, the same value as open/high/low). Always > 0 in silver.
- volume: Yahoo's volume figure. 0 for the VIX family and SKEW (indices do not trade), NULL for VIX1Y and SET (Cboe
  CSV); for SPX/NDX/RUT it is an exchange-aggregate share count, not index volume. Do not use for liquidity.
- retrieved_at: @LOAD

## sp500_constituents
S&P 500 members as listed on Wikipedia's 'List of S&P 500 companies' (stage sp500, weekly), one full snapshot per
run. Grain: one row per (symbol, as_of); ~503 rows per snapshot (500 companies, a few with two share classes:
GOOGL/GOOG, FOXA/FOX, NWSA/NWS, BRK.B only). Community-edited: usually updated on the effective day, sometimes days
later. Read gold sp500_membership for membership on a date; this is the walk's starting point. Joins: symbol to
securities.symbol / prices.symbol (Wikipedia uses BRK.B, BF.B like the lake); cik to security_master.issuer_cik.

- symbol: Key part. Ticker as Wikipedia lists it (BRK.B, BF.B); silver trims and upper-cases it.
- name: Company name (Wikipedia "Security" column).
- cik: SEC CIK from Wikipedia, 10 digits zero-padded (silver pads shorter ones).
- added_date: Wikipedia's 'Date added' for the current spell. Not always the change's effective date (OKTA
  2026-11-04 vs 2026-10-30 in the changes table) and sometimes the date of an earlier listing (GOOGL shows
  2006-04-03, Google's own add); gold uses it only to link renames the lake cannot.
- as_of: Key part. ET date of the run that fetched the page; each run is a full snapshot.
- retrieved_at: @LOAD

## sp500_changes
S&P 500 additions and removals as listed in the changes table of Wikipedia's 'Historical components of the S&P 500'
(stage sp500, weekly; the table moved off the list page in 2026), one full snapshot per run. Grain: one row per
table row per as_of; key (as_of, row_index). One row is one announced change: an addition, a removal or both (X
replaces Y). INCOMPLETE before about 2010: 414 rows on 2026-11-29 from 1976-07-01, with 0 rows for 2001-2002 and
under 15 a year before 2009 (S&P makes 20-30 changes a year). Bronze keeps the cells as received (a stray '|' in
'ALLE |'); silver trims and upper-cases the tickers. Joins: tickers are as of change_date (FB in 2013, META today):
resolve them through ticker_history / gold sp500_membership.

- change_date: Effective date as Wikipedia lists it (the first session the change applies to).
- added_symbol: Ticker added, as of change_date; NULL for a removal only (silver: trimmed, upper case, a trailing
  '|' dropped).
- added_name: Company added (Wikipedia "Security"); NULL for a removal only.
- removed_symbol: Ticker removed, as of change_date; NULL for an addition only (a spin-off added on its own).
- removed_name: Company removed; NULL for an addition only.
- reason: Wikipedia's reason text (acquisition, market cap change, spin-off); free text.
- as_of: Key part. ET date of the run that fetched the page; each run is a full snapshot.
- row_index: Key part. Position in the page's table (0 = top, the newest change).
- retrieved_at: @LOAD

## sp500_membership
Point-in-time S&P 500 membership (gold; sp500_gold.py, rebuilt in full by scripts/derive.py from the newest silver
sp500_constituents / sp500_changes snapshot). Grain: one row per membership spell; a company that left and came back
has two. Built by walking the changes back from today's list: past 'X added, Y removed on D', X stops being a member
and Y becomes one. Member on day d: start_date <= d AND (end_date IS NULL OR d < end_date), with a NULL start_date
counting as before any date. start_date NULL = a member since before the first change the list records (unknown,
never guessed). The change list is thin before about 2010, so the set for 2000-2009 is only approximate (count
503-505 there, but some names wrong). On 2026-11-29: 902 spells, 503 current members (248 with a recorded start), up
to 507 members on a day (2020-04-03..05: OTIS and CARR spun off two sessions before RTN and M left). Tickers are
linked through renames with ticker_history (FB 2013-12-23 -> META) and, when the lake cannot, Wikipedia's 'Date
added' (HRS 2008 -> LHX); 11 adds that link to nothing keep end_date = start_date (never counted) and a note. Use
prices_symbol to read prices; in_lake false = the lake has no security for it (mostly names delisted before 2016).
cik is the issuer on the spell's end date (ticker_history.py: lake symbol, SEC ticker maps, cik_lineage, then the
company name against SEC's names; cik_method says which): on 2026-11-29 873 of 902 spells have one; the 29 without
are pre-EDGAR, banks that file with the FDIC (FRC, SBNY), ties between two filers (BRCM, ACE) or filers in arrears
(MXIM 2007). Joins: prices_symbol to prices.symbol / security_master.symbol; cik to sec_filings /
financial_facts.issuer_cik (security_master.issuer_cik is today's CIK: the two differ after a CIK change, see
cik_lineage).

- symbol: Key part. Ticker S&P used for the spell: today's for current members, the removed ticker for ended ones.
- prices_symbol: Symbol its prices are stored under in the lake (ticker_history.current_symbol: META for FB); else,
  for a spell that ended before the lake's bars, the one lake symbol of its CIK (Ambac ABK -> OSG); else symbol.
- cik: Issuer CIK: Wikipedia's for current members, else the issuer that used the ticker on end_date
  (ticker_history.py, see cik_method); NULL when unresolved.
- name: Company name as the list or the change row gives it.
- start_date: Key part. First day of membership (the add's effective date). NULL = before the first recorded change.
  When start_known is false, the earliest day it could have begun (see note).
- end_date: Key part. Effective date of the removal (first day NOT a member); NULL = a member today.
- start_known: True when start_date is a recorded add; false when NULL or a lower bound (a re-add the list does not
  record).
- start_reason: Reason text of the add (Wikipedia).
- end_reason: Reason text of the removal (Wikipedia).
- wiki_added_date: Wikipedia's 'Date added' (current members only).
- in_lake: prices_symbol is a lake security (security_master).
- note: How the walk linked or failed to link this spell (Date-added match, unknown end or start); NULL when clean.
- as_of: The silver snapshot (as_of) the spell was built from.
- derived_at: When scripts/derive.py built this row (UTC).
- cik_method: How cik was found: 'wikipedia' (the list), else ticker_history.py's method: 'lake_symbol',
  'sec_ticker_map', 'sec_entity_tickers', 'cik_lineage' (the predecessor of today's CIK), 'name' or 'name_prefix'
  (company name vs SEC names; check these by eye); NULL = no CIK.

## macro_events
US macro release calendar, hand-maintained in overrides/macro_events.csv (from federalreserve.gov and bls.gov) and
fully replaced by scripts/load_macro_events.py. Grain: one row per release; key (event_type, event_date).
event_type: 'FOMC' (rate decision / statement day; the second day of a two-day meeting), 'CPI' (BLS Consumer Price
Index release), 'NFP' (BLS Employment Situation release). Dates are release dates (US/Eastern), past and scheduled.
Joins: event_date to prices.trade_date / index_prices.trade_date (a release before the open moves that session; FOMC
at 14:00 ET moves it intraday).

- event_date: Key part. Release DATE (US/Eastern).
- event_type: Key part. 'FOMC', 'CPI' or 'NFP'.
- event_time_et: Release time US/Eastern as 'HH:MM' (CPI and NFP 08:30, FOMC statement 14:00); NULL when unknown.
- detail: Free text from the CSV, e.g. the reference month ('CPI for September 2026') or meeting notes ('SEP',
  'unscheduled').
- source_url: Page the date was taken from (federalreserve.gov or bls.gov).
- loaded_at: When scripts/load_macro_events.py loaded the CSV (UTC); same for every row of a load.
