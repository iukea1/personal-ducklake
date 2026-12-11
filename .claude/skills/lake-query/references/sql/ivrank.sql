-- IV rank / percentile on the newest session for a list of tickers (bound as a list, never pasted into the SQL).
-- Trust a rank only with obs_252 >= ~200: thin names have rows on a fraction of sessions.
SELECT ticker, trade_date, round(iv30, 3) AS iv30, round(iv_rank_252, 2) AS rank_252, round(iv_pct_252, 2) AS pct_252, obs_252
FROM lake.iv_rank_daily
WHERE ticker IN (SELECT unnest(?::VARCHAR[])) AND trade_date = (SELECT max(trade_date) FROM lake.iv_daily)
ORDER BY rank_252 DESC
