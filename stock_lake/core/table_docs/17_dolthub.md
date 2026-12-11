# DoltHub option chains (hand-run history)

## dolthub_option_chain
End-of-day option quotes, IV and greeks from the public DoltHub database post-no-preference/options, table
option_chain (https://www.dolthub.com/repositories/post-no-preference/options). License: the facts are public domain
per the repository README. Bronze: as the SQL API returned them, typed only (decimals as DOUBLE, call_put 'Call'/'Put'
as sent). Loaded by hand with `lake dolthub --symbol SPY` (stock_lake/ops/load_dolthub.py): one date per API query,
one month per delete + append, so a rerun is idempotent and a finished month is skipped; no stage, no schedule.
Today: SPY only (the source starts SPY in 2020-01). Grain: one row per (quote_date, act_symbol, expiration, strike,
call_put). A narrow chain: a few expirations x ~11 strikes near spot per date (60-140 rows for SPY). TRAPS: the
source carries some non-session dates (2020-01-04 Saturday, 2020-01-20 MLK day; rejected in silver); early dates
are every other session; bid 0 is a real no-bid quote; no volume, open interest or snapshot time. Read
lake.dolthub_option_quotes (kind, dte, mid, spread), not this table.

- quote_date: Key part. The source's `date`: the session of the end-of-day quote.
- act_symbol: Key part. Underlying ticker as the source spells it, e.g. 'SPY'.
- expiration: Key part. Expiration date.
- strike: Key part. Strike in dollars (source decimal(7,2)).
- call_put: Key part. 'Call' or 'Put', as sent (the view maps it to kind 'C'/'P').
- bid: Best bid, dollars per share (x100 per contract). 0 = no bid.
- ask: Best ask, dollars per share.
- vol: Source implied volatility as a fraction (decimal(5,4)).
- delta: Source delta (calls 0..1, puts -1..0).
- gamma: Source gamma.
- theta: Source theta (decimal(5,4)).
- vega: Source vega.
- rho: Source rho.
- source: 'dolthub:post-no-preference/options' (repository the row came from, branch master).
- retrieved_at: When `lake dolthub` loaded the row's month (UTC). Not a data date.
