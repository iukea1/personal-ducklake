# Per-contract implied vol and greeks (gold, greeks_gold.py, scripts/build_gold.py from morning.sh)

## option_greeks_daily
Black-Scholes implied vol and greeks per option contract per session, from the daily bar close (gold;
greeks_gold.py, updated incrementally by `scripts/build_gold.py --tables option_greeks_daily` in morning.sh). Use it
for delta-targeted strike picks ('30-delta put, 45 DTE') and per-contract IV without solving BS on read. Grain: one
row per (contract, trade_date) of option_bars_clean with close > 0 and 0-730 calendar days to expiry; key (contract,
trade_date); 2024-02-01 onward. Left out: adjusted roots (ending in a digit) and VIX / VIXW (priced off VIX
futures). Inputs: close = the bar's LAST TRADE (not a quote mid, not synchronous with the 16:00 spot: thin contracts
carry stale prices); spot = raw close (SPX from index_prices; XSP = SPX / 10); r = Treasury par curve (rates_daily,
latest curve on or before the session: its date in r_asof) interpolated to the expiry; q = trailing 365-day
dividends / close (index tickers use their ETF: SPX -> SPY). European model on American equity options: deep
in-the-money puts often trade below the European value and get iv NULL. iv (and every greek) is NULL when the close
is below intrinsic, above the 400%-vol price, or spot / r is missing; ~5-7% of rows on SPY, SPX, AAPL. Checked
2026-11: ATM IV interpolated to 30 days matches iv_daily.iv30 within 0.002 on SPY, AAPL, SPX. Filter by ticker (the
sort key) and a trade_date range; the table is partitioned by year(trade_date).

- contract: Key part. OCC symbol.
- trade_date: Key part. Session (option_bars_clean.session_date: Cboe overnight bars merged into their session).
- ticker: Underlying as in option_bars_clean.ticker ('BRK.B'; 'SPX' for SPX, SPXW and SPXO).
- root: OCC root ('SPXW', 'AAPL'); filter on it to pick one settlement.
- expiration: Expiration date.
- strike: Strike, dollars / index points.
- kind: 'C' or 'P'.
- close: Bar close (last trade of the session), dollars per share of underlying.
- spot: Underlying raw close on trade_date (prices_adjusted.close; SPX/NDX/RUT from silver.index_prices, XSP and
  MRUT a tenth). NULL when unknown.
- dte: Calendar days from trade_date to expiration (0-730). The model uses T = max(dte, 0.5) / 365.
- r: Risk-free rate, fraction: rates_daily par curve interpolated linearly in days to the expiry (flat beyond the 1M
  / 5Y ends).
- r_asof: Treasury date of the curve r came from (rates_daily.yield_date of the latest rates_daily row on or before
  trade_date; earlier than trade_date when Treasury lagged or the bond market was closed). NULL when there was none.
  A later curve arriving for the session makes the next incremental run re-derive it (last 90 days).
- q: Dividend yield, fraction: trailing 365-day applied non-special cash dividends / close (SPX, XSP: SPY; NDX: QQQ;
  RUT, MRUT: IWM). 0 when none.
- iv: Implied volatility, annualized fraction (0.15 = 15 vol points). NULL when the model cannot fit the close.
- delta: dPrice/dSpot, per share (calls 0..e^-qT, puts -e^-qT..0). NULL with iv.
- gamma: dDelta/dSpot, per dollar of spot. NULL with iv.
- vega: Price change per 1 vol point (0.01 of iv), dollars per share. NULL with iv.
- theta: Price change per calendar day (annual theta / 365), dollars per share; usually negative. NULL with iv.
- logic_version: greeks_gold.LOGIC_VERSION of the code that wrote the row; a change triggers a full rebuild.
- built_at: Start of the greeks_gold.py run that wrote the row (UTC). max(built_at) is the incremental watermark.
