# Earnings implied vs realized move (gold, earnings_move.py, refreshed by scripts/derive.py)

## earnings_move
The move the options priced into each earnings release against the move the stock made (gold, earnings_move.py,
updated incrementally by scripts/derive.py; scripts/build_gold.py --tables earnings_move runs it alone). Grain: one
row per (symbol, reaction_session): one 8-K Item 2.02 release per issuer and quarter from
lake.earnings_releases_sec (symbol not NULL): among releases less than 30 days apart, the one whose reaction session
Yahoo's earnings calendar shares (same_session), else the first (TSLA's delivery 8-K precedes its results by ~3
weeks; picked_by says which rule chose it), from pre_session 2024-02-01 on (option_bars history). implied_move
= ATM straddle / spot at the close of pre_session, the session before reaction_session: call + put bar closes at
one strike of the earliest expiration on or after reaction_session where both legs traded that session, within 10%
of spot, at the strike nearest spot. move = close_adj(reaction_session) / close_adj(pre_session) - 1 from
prices_adjusted; realized_move = |move|. Option prices are bar closes (the session's LAST TRADE, not a quote mid):
thin chains can carry stale legs, not synchronous with the 16:00 spot, so check call_volume/put_volume. When the
nearest listed expiry is weeks after the reaction (monthly-only chains), the straddle also prices those weeks of
ordinary moves: filter on days_past_reaction (lake.earnings_move_stats uses <= 7). A release without a straddle,
spot or reaction close keeps its row with those columns NULL; a reaction session not final yet has implied_move and
no realized_move until the next run.

- symbol: Key part. lake.prices symbol of the issuer at the filing (earnings_releases_sec.symbol).
- reaction_session: Key part. First session whose prices can reflect the release (earnings_releases_sec).
- issuer_cik: 10-digit CIK of the filer.
- accession_number: 8-K accession (joins earnings_releases_sec, sec_filings).
- accepted_at: EDGAR acceptance instant (UTC) of the 8-K.
- timing: 'before_open', 'during_market' or 'after_close' (acceptance time, US/Eastern).
- picked_by: 'first_of_quarter' (the issuer's first 2.02 release after a 30-day gap) or 'yahoo_date' (a later
  release of the same quarter that Yahoo's earnings calendar dates the earnings to).
- pre_session: Session before reaction_session: the straddle and spot are its closes.
- spot: Raw close on pre_session, dollars (prices_adjusted.close; NULL when the stock did not trade).
- reaction_close: Raw close on reaction_session, dollars; NULL until that session is loaded.
- move: Signed reaction-session return, close_adj(reaction_session) / close_adj(pre_session) - 1 (split-adjusted,
  not dividend-adjusted).
- realized_move: abs(move).
- expiration: Expiration of the straddle: the earliest on or after reaction_session with a traded call/put pair
  within 10% of spot.
- dte: Calendar days from pre_session to expiration.
- days_past_reaction: Calendar days from reaction_session to expiration (0 = expires on the reaction session).
- strike: Straddle strike, dollars (the pair's strike nearest spot; ties go to the lower).
- call_close: Call bar close on pre_session, dollars per share.
- put_close: Put bar close on pre_session, dollars per share.
- call_volume: Call contracts traded on pre_session.
- put_volume: Put contracts traded on pre_session.
- straddle: call_close + put_close, dollars per share.
- implied_move: straddle / spot, a fraction (0.08 = the options priced an 8% move); NULL without a straddle.
- move_ratio: realized_move / implied_move.
- exceeded: realized_move > implied_move; NULL when either is missing.
- iv30: 30-day ATM implied vol of the symbol on pre_session (iv_daily), for reference.
- logic_version: earnings_move.LOGIC_VERSION of the SQL that wrote the row; a change triggers a full rebuild.
- derived_at: Start of the run that computed this row (UTC); its max is the incremental watermark.
