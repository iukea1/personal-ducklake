# Holdings option screener (gold, holdings_gold.py, scripts/build_gold.py from morning)

## holdings_option_candidates
Covered-call and short-put candidates on the holdings listed in overrides/holdings.csv (symbol, shares), as of the
newest session lake.option_greeks_daily holds for them (gold; holdings_gold.py, fully replaced by
`scripts/build_gold.py --tables holdings_option_candidates` in the morning run, right after option_greeks_daily). Grain: one row per
(holding, kind, target DTE, target |delta|): kind 'C' (covered call) and 'P' (short put) x target DTE 30 and 45 x
target |delta| 0.15, 0.20 and 0.30 = up to 12 rows per holding; key (as_of_date, symbol, kind, target_dte,
target_delta). Only the latest snapshot is kept (no history: recompute a past day from option_greeks_daily). Per
kind and target DTE the expiration nearest the target is chosen among those with at least 5 priced contracts of
that kind (ties go to the shorter one), then on that expiration the contract whose |delta| is nearest the target
(the same contract can fill two targets on a thin chain: compare delta with target_delta). Prices are option bar
closes (the session's LAST TRADE, not a quote mid): thin contracts can carry stale prices, so check contract_volume
and open_interest before acting. A holding without an option chain that session (no optionable listing, or greeks not
built yet) gets no rows; a CSV with no holdings leaves the table empty. Sort by yield_ann and filter on
earnings_in_life to screen.

- as_of_date: Key part. Session the snapshot is for (newest option_greeks_daily trade_date over the holdings).
- symbol: Key part. Holding ticker as written in overrides/holdings.csv (upper case; option_greeks_daily.ticker).
- shares: Shares held, from the CSV.
- strategy: 'covered_call' (kind C) or 'short_put' (kind P).
- kind: Key part. 'C' or 'P'.
- target_dte: Key part. Target calendar days to expiry (30 or 45); dte is what the chosen expiration has.
- target_delta: Key part. Target absolute delta (0.15, 0.20 or 0.30); delta is the chosen contract's.
- contract: OCC symbol of the chosen contract.
- expiration: Expiration date.
- dte: Calendar days from as_of_date to expiration.
- strike: Strike, dollars.
- spot: Underlying raw close on as_of_date (option_greeks_daily.spot).
- otm_pct: Distance out of the money as a fraction of spot: strike / spot - 1 for calls, 1 - strike / spot for puts
  (negative = in the money).
- premium: Option close on as_of_date, dollars per share (x 100 per contract).
- premium_per_day: premium / dte, dollars per share per calendar day.
- yield_ann: Annualized premium yield on the underlying: premium / spot x 365 / dte (fraction).
- yield_on_strike_ann: Annualized yield on the strike (cash-secured basis for puts): premium / strike x 365 / dte.
- delta: Black-Scholes delta of the contract (option_greeks_daily; negative for puts).
- iv: Implied vol of the contract, fraction (option_greeks_daily.iv).
- theta: Theta, dollars per share per calendar day (option_greeks_daily.theta).
- contract_volume: Contracts traded in the contract on as_of_date (silver.option_bars, 0 when it has no bar).
- open_interest: Latest open interest on or before as_of_date (silver.option_contract_observations; the morning
  snapshot reports the session before, so it usually lags as_of_date by a session). NULL when none observed.
- open_interest_date: Session open_interest is for.
- round_lots: floor(shares / 100): calls the holding can cover.
- iv30: Underlying 30-day ATM implied vol on as_of_date, fraction (iv_rank_daily / iv_daily).
- iv_rank_252: IV rank over the trailing year, 0-1 (iv_rank_daily; NULL under 60 observations).
- iv_pct_252: IV percentile over the trailing year, 0-1 (iv_rank_daily).
- rv20: Realized vol over the last 20 sessions to as_of_date: sample stdev of daily log returns of
  prices_adjusted.close_adj x sqrt(252). NULL with fewer than 20 returns.
- next_earnings_date: Next earnings date whose reaction session (earnings_latest.reaction_session, else the date) is
  after as_of_date. NULL for funds and names without one scheduled.
- earnings_timing: earnings_latest.timing of that event ('before_open', 'during_market', 'after_close', 'unknown').
- earnings_in_life: True when that reaction session falls on or before expiration: the report lands inside this
  contract's life.
- logic_version: holdings_gold.LOGIC_VERSION of the SQL that wrote the row.
- derived_at: When holdings_gold.py computed the snapshot (UTC).
