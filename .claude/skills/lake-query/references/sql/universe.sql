-- How many stocks: active Alpaca listings by Yahoo sector, with options and with a bar on the newest priced session.
-- quote_type 'EQUITY' = common stocks (ETFs are 'ETF'; ~270 symbols have NULL/'NONE'); exchange 'OTC' is ~half of all
-- listings, so say whether OTC is in. security_master is a view over every source (~15 s).
WITH last AS (SELECT max(trade_date) AS d FROM lake.silver.prices WHERE symbol = 'SPY'),
p AS (SELECT symbol FROM lake.silver.prices, last WHERE trade_date = last.d AND adjustment = 'raw' AND feed = 'sip' AND volume > 0)
SELECT coalesce(nullif(m.sector, ''), '(none)') AS sector, count(*) AS stocks,
       count(*) FILTER (WHERE m.exchange <> 'OTC') AS listed_not_otc,
       count(*) FILTER (WHERE m.has_options) AS optionable,
       count(*) FILTER (WHERE m.symbol IN (SELECT symbol FROM p)) AS traded_last_session
FROM lake.security_master m
WHERE m.alpaca_status = 'active' AND m.quote_type = 'EQUITY'
GROUP BY ALL ORDER BY stocks DESC
