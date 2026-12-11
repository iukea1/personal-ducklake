# Intraday summaries of the minute bars (gold, minute_gold.py, maintained incrementally by scripts/derive.py)

## option_intraday_daily
One row per option contract per session with a regular-session trade, summarized from lake.silver.option_bars_1m
(gold, minute_gold.py, updated incrementally on every scripts/derive.py run). Use it for per-trade MAE/MFE (high/low
and when they happened), time-of-day entry and exit prices (px_1000 .. px_1545) and liquidity maps (volume_30m)
across thousands of contracts without scanning minutes; read option_bars_1m only for the path inside a day. Key
(contract, session_date); 2024-01-18 onward, as far as the minute backfill has loaded. REGULAR SESSION = [open,
close + 15 min) of lake.sessions: 09:30-16:15 ET (13:15 on early closes); equity options stop at 16:00, ETF and
index options trade to 16:15. open/high/low/close/vwap/volume/trade_count/minutes_traded and all times cover the
regular session only. Minutes outside it exist only for index roots (SPX, SPXW, SPXO, XSP, VIX, VIXW: Cboe's
overnight session, dated by its ET calendar day) and a few stray prints; they are counted in pre_volume/pre_minutes
(before the open, belong to this session) and post_volume/post_minutes (from close + 15 min: the NEXT session's
overnight trading), so volume + pre_volume + post_volume = option_bars.volume. Dates that are not sessions
(Sunday-dated overnight bars) and contract-days with no regular-session trade get no row. Trades only, RAW prices
per share of underlying (x100 per standard contract), never split-adjusted: carry positions across splits with
option_split_successors. Same OCC traps as option_bars: underlying is the OCC root (SPXW, BRKB), digit-ending roots
are adjusted contracts (map roots to tickers with option_bars_clean or security_master.option_root). Times (*_et)
are ET wall-clock TIMEs of minute-bar starts; a checkpoint price px_HHMM is the close of the last minute starting
before HH:MM, so it is known at HH:MM (point in time). Partitioned by year/month of session_date, sorted by
(contract, session_date): filter session_date plus contract or underlying.

- contract: Key part. OCC option symbol, as in option_bars_1m / option_bars.
- session_date: Key part. Session (US/Eastern date); joins option_bars.trade_date and sessions.trade_date.
- underlying: OCC root parsed from the contract (SPXW, BRKB; digit-ending = adjusted contract). Filter on it for a
  chain.
- expiration: Expiration DATE parsed from the contract.
- kind: 'C' or 'P'.
- strike: Strike in dollars.
- open: First regular-session trade price, dollars per share of underlying (raw).
- high: Highest regular-session trade price.
- low: Lowest regular-session trade price.
- close: Last regular-session trade price (up to 16:15 ET for ETF/index options; option_bars.close may differ for
  index roots, whose daily bar also holds overnight trades).
- vwap: Volume-weighted average price over the regular session: sum(minute vwap x volume) / volume.
- volume: Contracts traded in the regular session (= list_sum(volume_30m)).
- trade_count: Trades in the regular session.
- minutes_traded: Regular-session minutes with at least one trade (a liquidity measure; at most 405).
- first_trade_et: Start of the first traded regular-session minute. US/Eastern wall-clock TIME of a minute bar's
  START (the bar covers that minute); compare with your own ET times, or add session_date and AT TIME ZONE
  'America/New_York' for an instant.
- last_trade_et: Start of the last traded regular-session minute. US/Eastern wall-clock TIME of a minute bar's START
  (the bar covers that minute); compare with your own ET times, or add session_date and AT TIME ZONE
  'America/New_York' for an instant.
- high_et: Start of the minute where the high traded (the first one when the high repeats). US/Eastern wall-clock
  TIME of a minute bar's START (the bar covers that minute); compare with your own ET times, or add session_date and
  AT TIME ZONE 'America/New_York' for an instant.
- low_et: Start of the minute where the low traded (the first one when the low repeats). US/Eastern wall-clock TIME
  of a minute bar's START (the bar covers that minute); compare with your own ET times, or add session_date and AT
  TIME ZONE 'America/New_York' for an instant.
- px_1000: Last trade before 10:00 ET: close of the last regular minute starting before 10:00. NULL when none traded
  yet.
- px_1000_et: Start of that minute (<= 09:59). US/Eastern wall-clock TIME of a minute bar's START (the bar covers
  that minute); compare with your own ET times, or add session_date and AT TIME ZONE 'America/New_York' for an
  instant.
- px_1200: Last trade before 12:00 ET (close of the last regular minute starting before 12:00); NULL when none yet.
- px_1200_et: Start of that minute (<= 11:59). US/Eastern wall-clock TIME of a minute bar's START (the bar covers
  that minute); compare with your own ET times, or add session_date and AT TIME ZONE 'America/New_York' for an
  instant.
- px_1400: Last trade before 14:00 ET; NULL when none yet. On early-close days (13:00) the day's last trade.
- px_1400_et: Start of that minute (<= 13:59). US/Eastern wall-clock TIME of a minute bar's START (the bar covers
  that minute); compare with your own ET times, or add session_date and AT TIME ZONE 'America/New_York' for an
  instant.
- px_1545: Last trade before 15:45 ET; NULL when none yet. On early-close days the day's last trade.
- px_1545_et: Start of that minute (<= 15:44). US/Eastern wall-clock TIME of a minute bar's START (the bar covers
  that minute); compare with your own ET times, or add session_date and AT TIME ZONE 'America/New_York' for an
  instant.
- volume_30m: Regular-session volume per 30-minute bucket, a LIST of 13 BIGINTs (1-based): [1] 09:30-10:00, [2]
  10:00-10:30, ... [12] 15:00-15:30, [13] 15:30-16:15 (holds the 16:00-16:15 minutes of ETF/index options). Buckets
  with no trade are 0; list_sum = volume. Liquidity map: SELECT b, sum(v) FROM (SELECT unnest(range(1, 14)) AS b,
  unnest(volume_30m) AS v FROM ...) GROUP BY b.
- pre_volume: Contracts traded before the open on this ET date (index roots' Cboe overnight session); 0 otherwise.
- pre_minutes: Minutes with a trade before the open.
- post_volume: Contracts traded from close + 15 min on, same ET date (index roots: the start of the NEXT session's
  overnight trading); 0 otherwise.
- post_minutes: Minutes with a trade from close + 15 min on.
- source_max_retrieved_at: @MIN_SOURCE
- logic_version: @MIN_VERSION
- derived_at: @MIN_DERIVED

## stock_bars_1h
Hourly stock bars aligned to the session, summarized from lake.silver.stock_bars_1m (gold, minute_gold.py, updated
incrementally on every scripts/derive.py run). Key (symbol, bar_start); 2024 onward, as far as the minute backfill
has loaded. Bars start at the open and every whole hour after it: 09:30, 10:30, 11:30, 12:30, 13:30, 14:30, then the
15:30-16:00 HALF bar (bar_end = the close; on early closes the last bar is 12:30-13:00), so a session has at most 7
bars and the first one opens at the open. Regular hours only, like the minute table; a bar exists only for an hour
with at least one traded minute. RAW prices (unadjusted, as in prices and stock_bars_1m): multiply by the split
factor of split_history / prices_adjusted yourself across splits. Keyed by current ticker like prices. volume sums
the minute bars, so it is below prices.volume (the daily bar also counts extended hours). Partitioned by year/month
of session_date, sorted by (symbol, bar_start): filter symbol and session_date.

- symbol: Key part. Current Alpaca ticker, as in prices / stock_bars_1m.
- session_date: Session (US/Eastern date) the bar belongs to; joins prices.trade_date.
- bar_start: Key part. Bar start, TIMESTAMPTZ (UTC): the session open plus whole hours, i.e. 09:30, 10:30, ...,
  15:30 ET.
- bar_end: Bar end, exclusive: bar_start + 1 hour, or the session close for the last bar (16:00 ET; 13:00 on early
  closes).
- open: First trade price in the bar, dollars, raw.
- high: Highest trade price in the bar, raw.
- low: Lowest trade price in the bar, raw.
- close: Last trade price in the bar, raw.
- volume: Shares traded in the bar (sum of the minute bars).
- vwap: Volume-weighted average price in the bar: sum(minute vwap x volume) / volume, raw.
- trade_count: Trades in the bar.
- minutes_traded: Minutes with at least one trade (60 at most; 30 for the half bar).
- source_max_retrieved_at: @MIN_SOURCE
- logic_version: @MIN_VERSION
- derived_at: @MIN_DERIVED
