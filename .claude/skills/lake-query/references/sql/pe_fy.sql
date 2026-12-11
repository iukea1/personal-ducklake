-- Sector P/E from the latest fiscal-year diluted EPS (10-K), as an alternative to valuation_daily's TTM.
-- FY = a us-gaap EarningsPerShareDiluted fact whose period is 350-380 days (52/53-week years), first filed version,
-- filed on or before the session. EPS is on the filing's share basis: divide by the splits since (split_history).
WITH m AS (SELECT symbol, issuer_cik FROM lake.security_master
           WHERE sector = $sector AND quote_type = 'EQUITY' AND alpaca_status = 'active' AND issuer_cik IS NOT NULL),
fy AS (
  SELECT f.issuer_cik, f.period_end, arg_min(f.value, f.filed_date) AS eps, min(f.filed_date) AS filed_date
  FROM lake.silver.financial_facts f
  WHERE f.issuer_cik IN (SELECT issuer_cik FROM m) AND f.taxonomy = 'us-gaap' AND f.concept = 'EarningsPerShareDiluted'
    AND f.unit = 'USD/shares' AND f.period_end - f.period_start BETWEEN 350 AND 380 AND f.filed_date <= $day
  GROUP BY 1, 2),
latest AS (SELECT * FROM fy QUALIFY row_number() OVER (PARTITION BY issuer_cik ORDER BY period_end DESC) = 1),
px AS (SELECT symbol, close FROM lake.silver.prices WHERE trade_date = $day AND adjustment = 'raw' AND feed = 'sip'),
v AS (
  SELECT m.symbol, px.close, l.eps / coalesce((SELECT exp(sum(ln(s.ratio))) FROM lake.split_history s
                                               WHERE s.symbol = m.symbol AND s.ex_date > l.filed_date AND s.ex_date <= $day), 1) AS eps_now,
         l.period_end
  FROM m JOIN latest l USING (issuer_cik) JOIN px USING (symbol)
  WHERE l.period_end >= $day::DATE - INTERVAL 15 MONTH)   -- drop filers with no recent 10-K
SELECT count(*) AS stocks, count(*) FILTER (WHERE eps_now > 0) AS profitable,
       round(median(close / eps_now) FILTER (WHERE eps_now > 0), 1) AS median_pe,
       round(avg(least(close / eps_now, 100)) FILTER (WHERE eps_now > 0), 1) AS mean_pe_capped_100
FROM v
