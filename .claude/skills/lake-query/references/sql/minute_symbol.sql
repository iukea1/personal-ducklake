-- One symbol's minute coverage per month: sessions with bars vs sessions in the calendar (stock_bars_1m is sorted by
-- symbol inside each month partition, so this reads little). Options: use option_intraday_daily on the root range.
WITH b AS (SELECT session_date, count(*) AS bars FROM lake.silver.stock_bars_1m
           WHERE symbol = ? AND session_date >= ? GROUP BY 1),
s AS (SELECT trade_date FROM lake.sessions WHERE trade_date >= ?
      AND trade_date <= (SELECT max(trade_date) FROM lake.sessions WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now()))
SELECT date_trunc('month', s.trade_date)::DATE AS month, count(*) AS sessions, count(b.session_date) AS with_bars,
       min(b.bars) AS min_bars_per_day, median(b.bars) AS median_bars
FROM s LEFT JOIN b ON b.session_date = s.trade_date GROUP BY 1 ORDER BY 1
