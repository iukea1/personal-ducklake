-- Headlines for a ticker, renames joined (FB news counts under META via current_symbol). session_date is the session
-- a headline can first be traded on (after the close -> next session). For daily counts read news_mentions_daily.
SELECT session_date, created_at, symbol, left(headline, 90) AS headline, source
FROM lake.news_symbols
WHERE current_symbol = ? AND created_at >= ?::TIMESTAMPTZ
ORDER BY created_at DESC LIMIT 20
