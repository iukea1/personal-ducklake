# Implied volatility (gold, scripts/build_iv_daily.py)

## iv_daily
30-day ATM implied volatility per optionable ticker per session, from daily option bar closes (gold; built by
scripts/build_iv_daily.py: full rebuild by default, `--days N` refreshes the last N sessions daily from
scripts/morning.sh, for every ticker). Universe: every underlying with option bars, OCC root mapped to its ticker as
option_bars_clean does (BRKB -> BRK.B), adjusted roots (ending in a digit) and index roots excluded, plus SPX (SPX +
SPXW). Grain: one row per (ticker, session) where an IV could be computed; key (ticker, trade_date); 2024-02-01
onward (option_bars history). Thin names are sparse: a session has a row only when some 7-90 DTE expiration traded
both a call and a put at one strike within 10% of spot that day (and the ticker has a close), so check
iv_rank_daily.obs_252 / obs_all before trusting a rank; ~1.6k optionable tickers never get a row. Method
'atm_straddle_approx': for each expiration 7-90 calendar days out, the strike nearest spot where both the call and
the put have a bar with close > 0 (within 10% of spot; spot exactly between two strikes takes the lower), sigma =
(call + put) / (0.8 * spot * sqrt(dte/365)) (Brenner-Subrahmanyam); the nearest expirations at or below and at or
above 30 days are interpolated in total variance (sigma^2 * T) to 30 days; with only one side, that expiration's
sigma is used. Approximate: bar closes are last trades (not quotes, not synchronous with the 16:00 spot). Against
exact Black-Scholes IVs of the same call and put (1M T-bill r, trailing dividend q) it matches their average within
~0.003 (SPY 2024-06-03: 0.1175 vs 0.1177; 2025-04-08 at ~46% vol: 0.4597 vs 0.4624); the formula's error grows with
sigma*sqrt(T) at 100%+ vol. SPX rows start 2026-01-30 (no 7-90 DTE SPX/SPXW bars before that). About half of all
rows use one expiration (thin names; ~2% for the 200 most active), and thin names' stale last trades give noisy
values (iv30 > 2 on ~0.6% of rows; p99 ~1.8). ~1.3M rows, ~5.6k tickers. Use for ranking and regime filters
(iv_rank_daily), not pricing.

- ticker: Key part. Underlying symbol as in prices / option_bars_clean.ticker ('SPY', 'BRK.B'); 'SPX' for the S&P
  500 index.
- trade_date: Key part. Session date.
- spot: S: raw close on trade_date (prices_adjusted.close; SPX from silver.index_prices), dollars / index points.
- iv30: Annualized 30-calendar-day ATM implied volatility as a fraction (0.15 = 15 vol points).
- iv_lo_dte: Calendar days to the expiration at or below 30 days used (7-30); NULL when none qualified.
- iv_lo: ATM straddle sigma of that expiration.
- iv_hi_dte: Calendar days to the expiration at or above 30 days used (30-90); NULL when none qualified.
- iv_hi: ATM straddle sigma of that expiration.
- method: 'atm_straddle_approx' (see the table comment).
- built_at: When scripts/build_iv_daily.py wrote the row (UTC).
