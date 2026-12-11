-- Latest regular dividend, its year-ago value and 1/5/10-year CAGR of the quarterly rate (robust to timing shifts).
WITH d AS (SELECT ex_date, amount FROM lake.dividends_clean
           WHERE symbol = ? AND status = 'applied' AND event_type = 'cash_dividend' AND dividend_type = 'ordinary'),
last AS (SELECT max(ex_date) AS ex_date, arg_max(amount, ex_date) AS amount FROM d),
ago AS (SELECT n, (SELECT arg_max(amount, ex_date) FROM d WHERE ex_date <= last.ex_date - INTERVAL (n * 12 - 1) MONTH) AS amount
        FROM last, (SELECT unnest([1, 5, 10]) AS n))
SELECT last.ex_date AS latest_ex, last.amount AS latest, n AS years, ago.amount AS then,
       round(100 * (power(last.amount / ago.amount, 1.0 / n) - 1), 2) AS cagr_pct
FROM ago, last ORDER BY n
