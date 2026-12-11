# Market history (gold, market_gold.py, refreshed by scripts/derive.py)

## market_breadth_daily
Market breadth per session over US common stocks (gold, market_gold.py, refreshed by scripts/derive.py: the newest 5
stored sessions are recomputed every run). Grain: one row per session; key trade_date; 2016-01-04 onward (Alpaca
prices). Universe per session: lake.security_master symbols that are common stock (quote_type EQUITY or NONE;
ETFs/ETNs/funds, warrants, units, rights, preferreds, notes, SPACs and test symbols out by quote_type,
fund_profiles, name and symbol patterns; 1-5 letters plus an optional class letter, BRK.B in), traded that day, raw
close >= $5 and 20-session average dollar volume >= $1M. Counts compare prices_adjusted.close_adj with the previous
bar (advancers/decliners/unchanged) and with the symbol's own 50/200-session simple averages and 252-session
high/low (only symbols with that much history count: n50, n200, n252). 50/200-day series start in 2016, 52-week
highs/lows in 2017; the Optlab dashboard blanks percentages while n50/n200/n252 < 500. Derived series (A/D line =
running sum of advancers - decliners, McClellan, percentiles) are left to readers. The universe is today's
classification (security_master), applied to every session.

- trade_date: Key. Session date.
- universe: Common stocks in the universe that session (traded, close >= $5, 20-session $ volume >= $1M).
- advancers: Universe stocks whose close_adj rose vs their previous bar.
- decliners: Universe stocks whose close_adj fell vs their previous bar.
- unchanged: Universe stocks whose close_adj equals their previous bar (a first bar has none and counts in no
  group).
- n50: Universe stocks with 50 bars of history (the 50-day average exists).
- above50: Of those, closes above their 50-session simple average of close_adj.
- n200: Universe stocks with 200 bars of history.
- above200: Of those, closes above their 200-session simple average.
- n252: Universe stocks with 252 bars of history (52-week high/low exist).
- new_highs: Closes at or above their 252-session high (the window includes today).
- new_lows: Closes at or below their 252-session low.
- pct_above50: above50 / n50, a fraction (the dashboard shows it only when n50 >= 500).
- pct_above200: above200 / n200, a fraction (the dashboard shows it only when n200 >= 500).
- logic_version: @MG_VERSION
- derived_at: @MG_DERIVED

## spy_skew_daily
SPY 30-day implied volatility skew per session (gold, market_gold.py, refreshed by scripts/derive.py). Grain: one
row per session with a skew; key trade_date; 2024-02-01 onward (option_bars history). Each session, every SPY option
bar with volume >= 1, close >= $0.05, 7-75 DTE and out of the money (puts K <= 1.02 S, calls K >= 0.98 S) gets a
Black-Scholes-Merton IV and delta from its close, with S = SPY's raw close, r = the Treasury curve (rates_daily)
interpolated at the contract's DTE, q = SPY's trailing-12-month dividends / close. Per expiry, IV is interpolated
linearly in |delta| at 0.25 (put and call) and 0.50 (ATM = mean of put and call); then the 30-day value is
interpolated in total variance between the nearest expiries on each side of 30 days (14-60 DTE; one side alone when
the other is missing). Bar closes are last trades, not quotes, so values are approximate. IVs are fractions (0.20 =
20 vol points).

- trade_date: Key. Session date.
- dte_lo: Days to the expiry used at or below 30 (14-30); NULL when none qualified.
- dte_hi: Days to the expiry used at or above 30 (30-60); NULL when none qualified.
- put25: 30-day IV of the 25-delta put, fraction.
- call25: 30-day IV of the 25-delta call, fraction.
- atm: 30-day ATM IV (50-delta, mean of put and call), fraction.
- skew: put25 - call25, vol points as a fraction (0.08 = 8 vol points).
- put_atm: put25 / atm.
- contracts: SPY option bars with a solved IV that session (all expiries 7-75 DTE).
- logic_version: @MG_VERSION
- derived_at: @MG_DERIVED

## implied_correlation_daily
S&P implied correlation and dispersion per session, and realized sector correlation (gold, market_gold.py, refreshed
by scripts/derive.py). Grain: one row per session; key trade_date. Implied columns from 2024-02 (iv_daily): index IV
= SPY's iv30; basket = the 50 largest US common stocks by market cap (shares_outstanding filed within 200 days by a
quarterly filer x close_adj; one listing per issuer, the most traded; 60-session average dollar volume >= 0.05% of
the cap per day) that have an iv30 (0.03-3); weights = market cap. implied_corr = (sI^2 - sum w^2 s^2) / ((sum w
s)^2 - sum w^2 s^2) (Cboe-style), dispersion = sum w s - sI. Names without a usable share count (JPM, V, BRK.B, XOM
on 2026-11-06) are missing from the basket: basket_gaps counts them among the 60 most traded. realized_corr from
2019: the average of the 55 pairwise 20-session correlations of the 11 SPDR sector ETFs' daily log total returns
(close_tr), only on sessions with all 55 pairs. Rows before 2024-02 have only the realized columns. iv_daily is
refreshed after derive in morning.sh, so the newest session's implied columns land on the next run.

- trade_date: Key. Session date.
- basket_n: Stocks in the basket (up to 50); NULL before 2024-02 or when SPY has no iv30 that session.
- basket_gaps: Among the 60 most traded common stocks with an iv30, issuers with no usable share count (left out of
  the basket).
- index_iv: SPY's 30-day ATM IV (iv_daily.iv30), fraction.
- avg_iv: Market-cap-weighted average iv30 of the basket, fraction.
- implied_corr: Implied correlation (see the table comment); roughly 0..1.
- dispersion: avg_iv - index_iv, vol points as a fraction.
- realized_corr: Average pairwise 20-session correlation of daily log returns of the 11 sector ETFs; NULL before
  2019 or when a pair is incomplete.
- realized_pairs: Pairs averaged (55 when present).
- logic_version: @MG_VERSION
- derived_at: @MG_DERIVED

## option_volume_daily
Option contract volume per session, underlying ticker and kind (gold, market_gold.py, refreshed by
scripts/derive.py), summed over lake.silver.option_bars from 2024-02-01. Grain: key (trade_date, ticker, kind). A
bar counts for the first session on or after its own date (index roots have Sunday/holiday overnight bars); roots
map to tickers (SPXW, SPXO -> SPX, VIXW -> VIX, NDXP -> NDX, RUTW -> RUT, DJXW -> DJX, BRKB -> BRK.B); adjusted
roots (APO1) are left out. class, by security type whatever the listing status today: 'index' (cash-settled index
tickers SPX, XSP, VIX, NDX, RUT, DJX, OEX, XEO, MRUT; index volume is effectively absent before 2026: SPX OPRA /
Cboe volume 0.000 in 2024, 0.008 in 2025, 0.974 in 2026, so leave index out of ratios before 2026), 'etf' / 'equity'
(Yahoo quote_type of the ticker or of the symbol it was renamed to; for delisted, acquired and bankrupt names SEC
SIC 6221 or a fund name -> 'etf', else 'equity'), 'other' (unclassified roots). Delisted names (WBD, WBA, X, KVUE)
keep their class for their whole history. listed says whether the ticker trades today. Each counts on every U.S. exchange (OPRA): equity volume is ~8-9x Cboe's
own venue counts in cboe_put_call_daily. Put/call ratio per session and class: the view put_call_opra_daily;
unusual volume: a ticker's volume vs its trailing average.

- trade_date: Key part. Session the bars count for.
- ticker: Key part. Underlying ticker (root mapped: SPXW, SPXO -> SPX, BRKB -> BRK.B).
- kind: Key part. 'C' call or 'P' put.
- volume: Contracts traded (sum of bar volume over every contract of the ticker and kind).
- bars: Option bars summed (contracts that traded).
- class: 'equity', 'etf', 'index' or 'other' (see the table comment); as classified when the row was computed.
- logic_version: @MG_VERSION
- derived_at: @MG_DERIVED
- volume_adj: Split-adjusted contracts: volume / the underlying's prices_adjusted.split_factor on trade_date, i.e.
  contracts on today's share basis (a pre-split contract counts k times after a k:1 split, as prices_adjusted.volume_adj
  does for shares); = volume when no split. Share-equivalent, not smoothed: raw counts rose less than k-fold (median
  30 sessions after vs before: CMG 50:1 12x, NVDA 10:1 2.9x, AVGO 10:1 1.7x), so volume_adj steps down at the split.
- premium_usd: Premium traded in dollars: sum of bar volume x VWAP (close when VWAP is missing) x 100.
- listed: The ticker is listed today: a raw SIP price (security_master.last_price_date) within the 10 newest price
  sessions and no merger, worthless removal or rename dated on or after that price; index tickers always. A renamed
  ticker (SQ -> XYZ) is not listed. The same value on every row of a ticker (rewritten when it changes). Filter it
  for lists as of today; keep every row for history and point-in-time screens (no survivorship bias).
