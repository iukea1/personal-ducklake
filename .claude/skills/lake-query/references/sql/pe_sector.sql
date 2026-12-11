-- Sector P/E on one session from valuation_daily (point-in-time TTM diluted EPS on today's share basis).
-- pe is NULL for losses and stale EPS, so "eps > 0" is built in. Report median and a capped mean (outliers like
-- pe 3,000 on near-zero EPS dominate a plain mean) plus the cap-weighted aggregate sum(cap) / sum(earnings).
-- least() skips NULLs in DuckDB (least(NULL, 100) = 100): keep the FILTER, or losses count as P/E 100. ~16 s.
WITH v AS (
  SELECT v.symbol, v.pe, v.market_cap, v.ttm_eps
  FROM lake.valuation_daily v JOIN lake.security_master m USING (symbol)
  WHERE v.trade_date = ? AND v.sector = ? AND m.quote_type = 'EQUITY')
SELECT count(*) AS stocks, count(pe) AS with_pe, count(*) FILTER (WHERE ttm_eps <= 0) AS losses,
       round(median(pe), 1) AS median_pe, round(avg(least(pe, 100)) FILTER (WHERE pe IS NOT NULL), 1) AS mean_pe_capped_100,
       round(sum(market_cap) FILTER (WHERE pe IS NOT NULL) / sum(market_cap / pe), 1) AS cap_weighted_pe
FROM v
