# OptionsDX SPX end-of-day quotes (static history)

## optionsdx_spx_eod
SPX option quotes at 16:00 ET from OptionsDX's free end-of-day files (optionsdx.com, spx_eod_YYYYMM.txt), 2010-2023
without 2014 and 2021-01..06. Bronze: as the vendor sent them, typed only, in long format (the vendor's call and put
columns of one (quote_date, expiration, strike) row are two rows here). Loaded by hand with `lake optionsdx`
(stock_lake/ops/load_optionsdx.py) one source month at a time (delete that month's quote dates, then append), so a
rerun or a newly added month is idempotent; no stage, no schedule, no network. License: personal use only, not for
redistribution; never commit or copy the vendor files. ~27.9M rows. No open interest; greeks and IV are the vendor's
model values. TRAPS: 12 quote dates are not sessions (rejected in silver); one series per (expiration, strike), so the
AM-settled monthly and the PM SPXW third-Friday series never both appear (the vendor dates AM monthlies on their
Thursday last trading day until 2016-08, on the settlement Friday after); bid 0 is common in far wings. Read
lake.optionsdx_spx_quotes (mid, spread, settlement_inferred, and settlement_value: Cboe's SET for AM rows, the SPX
close for PM rows), not this table. Partitioned by year(quote_date).

- quote_date: Key part. QUOTE_DATE: the session of the snapshot (US/Eastern). Inside the source file's month.
- expiration: Key part. EXPIRE_DATE as the vendor dates it (AM monthlies on their Thursday until 2016-08; see the
  table comment). The vendor's EXPIRE_UNIX is always 16:00 ET of this date and is not stored.
- strike: Key part. STRIKE in index points (50 to 12,000).
- kind: Key part. 'C' (from the C_* columns) or 'P' (from the P_* columns).
- quote_ts: QUOTE_UNIXTIME as an instant: 16:00 ET on quote_date for every row (QUOTE_READTIME and QUOTE_TIME_HOURS
  say the same and are not stored).
- underlying_last: UNDERLYING_LAST: SPX at the snapshot. Within 0.1% of the official close on all but 10 sessions.
- dte: DTE as sent: fractional calendar days to expiration (expiration - quote_date, +-0.04).
- bid: C_BID / P_BID, index points per unit (x100 per contract). 0 = no bid; NULL when the cell was empty.
- ask: C_ASK / P_ASK, index points per unit. NULL when the cell was empty.
- last: C_LAST / P_LAST: last trade price the vendor carries (can be stale; 0 when never traded).
- bid_size: First number of C_SIZE / P_SIZE ('21 x 20' -> 21): contracts bid.
- ask_size: Second number of C_SIZE / P_SIZE: contracts offered.
- volume: C_VOLUME / P_VOLUME: contracts traded that session (sent as a decimal, always whole); NULL when empty.
- iv: C_IV / P_IV: vendor implied volatility as a fraction; NULL when empty (~12% of rows, mostly deep ITM).
- delta: C_DELTA / P_DELTA: vendor delta (calls 0..1, puts -1..0).
- gamma: C_GAMMA / P_GAMMA: vendor gamma.
- vega: C_VEGA / P_VEGA: vendor vega.
- theta: C_THETA / P_THETA: vendor theta.
- rho: C_RHO / P_RHO: vendor rho.
- source_file: Vendor file name the row came from, e.g. 'spx_eod_202003.txt'.
- retrieved_at: When `lake optionsdx` loaded the row (UTC, one value per run). Not a data date.
