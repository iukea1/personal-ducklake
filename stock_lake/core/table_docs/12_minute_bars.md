# Minute bars (stages option_bars_1m, stock_bars_1m)

## option_bars_1m
1-minute option OHLCV from Alpaca /v1beta1/options/bars timeframe 1Min (stage option_bars_1m), OPRA trades. Grain:
one row per contract per minute WITH a trade; key (contract, ts). Coverage 2024-01-18 (Alpaca's first OPRA minute
bar; the daily option_bars starts 2024-02-01) to the last finished session, loaded newest month first, so early
months fill in last. TRADES ONLY: no quotes (Alpaca has no historical option quotes), no greeks, no open interest; a
thin contract has a handful of bars a day. Same OCC traps as option_bars: underlying is the OCC root (SPXW, BRKB),
digit-ending roots are adjusted contracts, index roots have Cboe overnight bars (session_date can be a Sunday).
Partitioned by year/month of session_date and sorted by (underlying, session_date, contract, ts): ALWAYS filter
session_date (prunes months) plus underlying or contract. Rolled up per (contract, session_date) the volume matches
option_bars.volume and the high/low lie within the daily bar (check_data.py samples this).

- contract: Key part. OCC option symbol, e.g. 'AAPL250321C00220000'. Joins option_bars.contract.
- underlying: OCC root parsed from contract (SPXW, BRKB, digit-ending = adjusted), as in option_bars.underlying.
- expiration: Expiration DATE parsed from the contract symbol.
- kind: 'C' (call) or 'P' (put), parsed from the symbol.
- strike: Strike in dollars (symbol's last 8 digits / 1000).
- ts: Key part. Bar START, TIMESTAMPTZ (UTC): the bar covers [ts, ts + 1 minute). A row exists only for a minute
  with at least one trade; a missing minute means no trade, not missing data. Equity options trade 09:30-16:00 ET
  (some ETF/index options to 16:15).
- session_date: US/Eastern calendar date of ts, (ts AT TIME ZONE 'America/New_York')::DATE. Partition key (year,
  month). Joins option_bars.trade_date (except Cboe overnight bars of index roots).
- open: First trade price in the minute, dollars per share of underlying (x100 per standard contract).
- high: High trade price in the minute, dollars per share.
- low: Low trade price in the minute, dollars per share.
- close: Last trade price in the minute, dollars per share. A trade, not a quote mid.
- volume: Contracts traded in the minute, >= 1.
- vwap: Volume-weighted average trade price in the minute, dollars per share.
- trade_count: Trades in the minute.
- feed: Always 'historical' (Alpaca historical option bars, OPRA-derived), as in option_bars.
- retrieved_at: @LOAD

## stock_bars_1m
1-minute stock OHLCV from Alpaca /v2/stocks/bars timeframe 1Min (stage stock_bars_1m), SIP feed, UNADJUSTED (raw,
like prices). Grain: one row per symbol per minute WITH a trade; key (symbol, ts). Coverage 2024-01-01 to the last
finished session for symbols with daily prices since 2024, loaded newest month first. REGULAR HOURS ONLY: bars
starting 09:30-15:59 ET (to 12:59 on early-close days); pre- and post-market bars are dropped at load. Versus the
daily prices bar: high/low lie within it, but prices.volume also counts extended hours (and trades minute bars leave
out), so the minute volume sums to less than the daily. Keyed by CURRENT ticker like prices (asof unset: META
includes the FB minutes). Raw prices jump on split days; scale by split_history yourself. Partitioned by year/month
of session_date and sorted by (symbol, ts): filter symbol and session_date.

- symbol: Key part. Current Alpaca ticker (BRK.B), as in prices.symbol.
- ts: Key part. Bar START, TIMESTAMPTZ (UTC): the bar covers [ts, ts + 1 minute). A row exists only for a minute
  with at least one trade; a missing minute means no trade, not missing data. Regular session only: 09:30-15:59 ET
  (12:59 on early closes).
- session_date: US/Eastern calendar date of ts, (ts AT TIME ZONE 'America/New_York')::DATE. Partition key (year,
  month). Joins prices.trade_date.
- market_session: Always 'regular' (open to close of that session's trading_calendar row). Pre/post-market bars are
  not loaded (decided 2026-11-09); the column stays so a future extended-hours load can be told apart.
- open: First trade price in the minute, dollars per share, unadjusted.
- high: High trade price in the minute, unadjusted.
- low: Low trade price in the minute, unadjusted.
- close: Last trade price in the minute, unadjusted.
- volume: Shares traded in the minute (SIP, the trades Alpaca counts in bars).
- vwap: Volume-weighted average price in the minute, unadjusted.
- trade_count: Trades in the minute.
- feed: Always 'sip' (consolidated tape).
- retrieved_at: @LOAD
