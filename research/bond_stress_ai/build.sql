-- Bond stress and AI stocks: TEMP tables only, read-only lake. {AS_OF} = last session used.
-- Statements are split on ";\n" by report.py.

-- Universe and flags from research/ai_infra_credit (as of 2026-12-03): high = >= 2 warning signs, elevated = 1.
-- ai_from: first session counted as an AI business (NBIS traded as Yandex and WULF as a shell before then).
CREATE OR REPLACE TEMP TABLE uni AS
SELECT symbol, grp, flag, CAST(ai_from AS DATE) AS ai_from FROM (VALUES
  ('CRWV', 'neocloud', 'high', '2016-01-01'), ('NBIS', 'neocloud', 'stale', '2024-10-21'),
  ('APLD', 'dc_host', 'high', '2016-01-01'), ('IREN', 'dc_host', 'high', '2016-01-01'),
  ('CIFR', 'dc_host', 'high', '2016-01-01'), ('WULF', 'dc_host', 'high', '2024-01-02'),
  ('CORZ', 'dc_host', 'high', '2016-01-01'), ('HUT', 'dc_host', 'high', '2016-01-01'),
  ('BTDR', 'dc_host', 'stale', '2016-01-01'), ('GLXY', 'dc_host', 'high', '2016-01-01'),
  ('ORCL', 'hyperscaler', 'elevated', '2016-01-01'), ('META', 'hyperscaler', 'low', '2016-01-01'),
  ('MSFT', 'hyperscaler', 'low', '2016-01-01'), ('GOOGL', 'hyperscaler', 'low', '2016-01-01'),
  ('AMZN', 'hyperscaler', 'low', '2016-01-01'),
  ('NVDA', 'hardware', 'low', '2016-01-01'), ('AMD', 'hardware', 'low', '2016-01-01'),
  ('AVGO', 'hardware', 'low', '2016-01-01'), ('MU', 'hardware', 'low', '2016-01-01'),
  ('SMCI', 'hardware', 'low', '2016-01-01'), ('DELL', 'hardware', 'elevated', '2016-01-01'),
  ('HPE', 'hardware', 'elevated', '2016-01-01'), ('ANET', 'hardware', 'low', '2016-01-01'),
  ('CLS', 'hardware', 'low', '2016-01-01'), ('CRDO', 'hardware', 'low', '2016-01-01'),
  ('ALAB', 'hardware', 'low', '2016-01-01'), ('COHR', 'hardware', 'low', '2016-01-01'),
  ('LITE', 'hardware', 'low', '2016-01-01'),
  ('VRT', 'power_cooling', 'low', '2016-01-01'), ('VST', 'power_cooling', 'low', '2016-01-01'),
  ('CEG', 'power_cooling', 'low', '2016-01-01'), ('TLN', 'power_cooling', 'high', '2016-01-01'),
  ('OKLO', 'power_cooling', 'elevated', '2016-01-01'), ('BE', 'power_cooling', 'low', '2016-01-01'),
  ('DLR', 'dc_reit', 'stale', '2016-01-01'), ('EQIX', 'dc_reit', 'low', '2016-01-01')
) t(symbol, grp, flag, ai_from);

-- week ends: the last session of each calendar week
CREATE OR REPLACE TEMP TABLE weeks AS
SELECT trade_date AS week_end, row_number() OVER (ORDER BY trade_date) AS wk
FROM lake.sessions
WHERE is_week_end AND trade_date BETWEEN DATE '2016-01-08' AND DATE '{AS_OF}';

-- weekly total returns: daily return_tr_clean compounded within each week (>= 3 traded sessions)
CREATE OR REPLACE TEMP TABLE wret AS
WITH d AS (
  SELECT symbol, trade_date, return_tr_clean AS r FROM lake.prices_adjusted
  WHERE symbol IN (SELECT symbol FROM uni UNION ALL SELECT unnest(['HYG', 'IEF', 'SPY']))
    AND traded AND return_tr_clean IS NOT NULL AND trade_date > DATE '2016-01-04' AND trade_date <= DATE '{AS_OF}'
)
SELECT d.symbol, w.week_end, w.wk, exp(sum(ln(1 + d.r))) - 1 AS ret, count(*) AS days
FROM d ASOF JOIN weeks w ON d.trade_date <= w.week_end
GROUP BY ALL HAVING count(*) >= 3;

-- factors per week: market, credit stress, rate shock (10-year par yield change, fraction)
CREATE OR REPLACE TEMP TABLE fac AS
WITH y AS (
  SELECT w.week_end, w.wk, r.r_10y FROM weeks w ASOF JOIN lake.rates_daily r ON w.week_end >= r.trade_date
)
SELECT w.week_end, w.wk,
       max(ret) FILTER (symbol = 'SPY') AS m,
       -(max(ret) FILTER (symbol = 'HYG') - 0.5 * max(ret) FILTER (symbol = 'IEF')) AS c,
       any_value(y.r_10y) - any_value(lag_y) AS r
FROM weeks w
JOIN wret USING (week_end, wk)
JOIN (SELECT week_end, r_10y, lag(r_10y) OVER (ORDER BY week_end) AS lag_y FROM y) y USING (week_end)
WHERE symbol IN ('SPY', 'HYG', 'IEF')
GROUP BY ALL
HAVING count(*) = 3;

-- AI names' weekly returns, only from their AI start
CREATE OR REPLACE TEMP TABLE ai AS
SELECT u.symbol, u.grp, u.flag, x.week_end, x.wk, x.ret
FROM wret x JOIN uni u USING (symbol)
WHERE x.week_end >= u.ai_from;

-- equal-weight group portfolios (and all_ai): mean return of the names trading that week
CREATE OR REPLACE TEMP TABLE grp_ret AS
SELECT grp, week_end, wk, avg(ret) AS ret, count(*) AS names FROM ai GROUP BY ALL
UNION ALL
SELECT 'all_ai', week_end, wk, avg(ret), count(*) FROM ai GROUP BY ALL
UNION ALL
SELECT 'levered_high', week_end, wk, avg(ret), count(*) FROM ai WHERE flag = 'high' GROUP BY ALL
UNION ALL
SELECT 'cash_rich_low', week_end, wk, avg(ret), count(*) FROM ai WHERE flag = 'low' GROUP BY ALL;

-- Part B: 4-week credit-stress and rate-shock sums at each week end, and forward all-AI minus SPY returns
CREATE OR REPLACE TEMP TABLE pred AS
WITH a AS (
  SELECT f.week_end, f.wk, f.c, f.r, f.m, g.ret AS ai, g.names
  FROM fac f JOIN grp_ret g ON g.grp = 'all_ai' AND g.wk = f.wk
)
SELECT week_end, wk, names,
       sum(c) OVER (ORDER BY wk ROWS BETWEEN 3 PRECEDING AND CURRENT ROW) AS s_c,
       sum(r) OVER (ORDER BY wk ROWS BETWEEN 3 PRECEDING AND CURRENT ROW) AS s_r,
       CASE WHEN count(*) OVER (ORDER BY wk ROWS BETWEEN 1 FOLLOWING AND 1 FOLLOWING) = 1
            THEN lead(ai, 1) OVER o - lead(m, 1) OVER o END AS ex1,
       CASE WHEN count(*) OVER (ORDER BY wk ROWS BETWEEN 1 FOLLOWING AND 4 FOLLOWING) = 4
            THEN exp(sum(ln(1 + ai)) OVER f4) - exp(sum(ln(1 + m)) OVER f4) END AS ex4,
       CASE WHEN count(*) OVER (ORDER BY wk ROWS BETWEEN 1 FOLLOWING AND 13 FOLLOWING) = 13
            THEN exp(sum(ln(1 + ai)) OVER f13) - exp(sum(ln(1 + m)) OVER f13) END AS ex13
FROM a
WINDOW o AS (ORDER BY wk),
       f4 AS (ORDER BY wk ROWS BETWEEN 1 FOLLOWING AND 4 FOLLOWING),
       f13 AS (ORDER BY wk ROWS BETWEEN 1 FOLLOWING AND 13 FOLLOWING);
