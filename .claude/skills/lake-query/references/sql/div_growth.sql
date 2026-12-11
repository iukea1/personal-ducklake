-- Dividend history and growth for one symbol: as-paid ordinary cash dividends (dividends_clean, status 'applied';
-- specials, capital gains and returns of capital left out), per calendar year, with YoY growth and the count of
-- payments (a 3-payment year is usually a timing shift or a late load, not a cut). Amounts are per share as paid:
-- across a split, compare split-adjusted amounts (divide by the split ratios since: split_events).
WITH d AS (
  SELECT year(ex_date) AS yr, sum(amount) AS paid, count(*) AS payments, max(ex_date) AS last_ex
  FROM lake.dividends_clean
  WHERE symbol = ? AND status = 'applied' AND event_type = 'cash_dividend' AND dividend_type = 'ordinary'
  GROUP BY 1)
SELECT yr, payments, round(paid, 4) AS paid, last_ex,
       round(100 * (paid / lag(paid) OVER (ORDER BY yr) - 1), 1) AS yoy_pct
FROM d ORDER BY yr
