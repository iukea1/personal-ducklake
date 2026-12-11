# Cboe U.S. options market statistics

## cboe_options_daily
Cboe's published options market statistics for its own venue: daily contract volume, open interest and put/call ratios per product
family (stage cboe_options: the daily market-statistics JSON at cdn.cboe.com, one request per session, 2019-10-07
onward, refreshed by the morning job; stage cboe_pc_archive: Cboe's put/call CSV archives, loaded once, 2003-10-17 to
2019-10-04). Bronze: as received, typed only. Grain: one row per (trade_date, product, measure, source). Products are
Cboe's names: 'SUM OF ALL PRODUCTS', 'INDEX OPTIONS', 'EQUITY OPTIONS', 'EXCHANGE TRADED PRODUCTS', 'CBOE VOLATILITY
INDEX (VIX)', 'SPX + SPXW' (renamed 'SPX + SPXW + SPXO' in 2026), 'SPX' (spxpc.csv), plus ~20 small index products
(OEX, XSP, MRUT, DJX, MXEA, ...). Silver maps the big ones to short keys (TOTAL, INDEX, EQUITY, ETP, VIX, SPX).
Counts are Cboe's own venue (the CSV header reads EXCHANGE: Cboe), not every U.S. exchange: SPX ~1:1 with OPRA,
single-stock equity ~1/8-1/9 of OPRA. Both CSV sets are Cboe-venue and overlap 2006-11..2012-06 (EQUITY and TOTAL
agree within ~0.5%), but *archive INDEX includes ETP options (= newer INDEX + ETP); the gold view uses the archive
files only to 2006-10-31. Aggregate statistics only: no contract-level open
interest (that is option_contract_observations). Read gold cboe_put_call_daily (one row per date and product, one
source picked), never this table. Personal research use only (Cboe's terms): never redistribute.

- trade_date: Key part. Session DATE the statistics are for (US/Eastern).
- product: Key part. Product family as Cboe names it (see above); silver maps it to a short key.
- measure: Key part. 'VOLUME' (contracts traded that session) or 'OPEN INTEREST' (contracts open; daily JSON only).
- calls: Call contracts (volume or open interest per measure). NULL on a ratio-only row (XSP has a ratio but no
  block in the JSON).
- puts: Put contracts (volume or open interest per measure).
- total: calls + puts as Cboe publishes it.
- pc_ratio: Cboe's published volume put/call ratio (puts / calls, 2 decimals), VOLUME rows only; NULL on OPEN
  INTEREST rows. 0.00 when there was no volume.
- source: Key part. 'daily_json' (daily market-statistics JSON) or 'csv:<file>' (indexpc, indexpcarchive, totalpc,
  totalpcarchive, equitypc, equitypcarchive, etppc, vixpc, spxpc).
- retrieved_at: @LOAD
