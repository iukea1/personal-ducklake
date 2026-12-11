-- Ex-dividend early-assignment risk on screener covered calls: build step (run by report.py). Read-only against
-- lake.*; TEMP tables only. Weekly entries 2024-02-05..2026-10-26, expiries <= {AS_OF}. Universe label per entry:
-- 'sp500' (TRAIN) = S&P 500 member on the entry date; 'other' (HOLDOUT) = not a member (PLAN.md).

CREATE OR REPLACE TEMP TABLE sess AS
SELECT trade_date, session_index FROM lake.sessions WHERE trade_date BETWEEN DATE '2024-01-01' AND DATE '{AS_OF}';

CREATE OR REPLACE TEMP TABLE entries AS
SELECT min(trade_date) AS d FROM sess WHERE trade_date BETWEEN DATE '2024-02-05' AND DATE '2026-10-26'
GROUP BY yearweek(trade_date);

CREATE OR REPLACE TEMP TABLE mem AS
SELECT DISTINCT e.d, m.prices_symbol AS ticker
FROM entries e JOIN lake.sp500_membership m
  ON (m.start_date IS NULL OR m.start_date <= e.d) AND (m.end_date IS NULL OR e.d < m.end_date)
WHERE m.in_lake;

-- 1. Cash dividends as paid (ordinary and special, applied), ex-dates 2024-02..2027-01.
CREATE OR REPLACE TEMP TABLE divs AS
SELECT symbol AS ticker, ex_date, sum(amount) AS amount
FROM lake.dividends_clean
WHERE status = 'applied' AND dividend_type IN ('ordinary', 'special') AND amount > 0
  AND ex_date BETWEEN DATE '2024-02-01' AND DATE '2027-01-31'
GROUP BY ALL;

-- 2. Call candidates of dividend payers on entry dates (spot >= $10, close >= $0.10, fitted delta).
CREATE OR REPLACE TEMP TABLE cand AS
SELECT g.ticker, g.trade_date AS d, g.contract, g.expiration, g.strike, g.close, g.spot, g.dte, g.delta
FROM lake.option_greeks_daily g
WHERE g.trade_date IN (SELECT d FROM entries) AND g.kind = 'C' AND g.dte BETWEEN 14 AND 75
  AND g.close >= 0.10 AND g.delta IS NOT NULL AND g.spot >= 10
  AND g.ticker IN (SELECT DISTINCT ticker FROM divs);

-- 3. Expiration nearest each target DTE (30, 45) among those with >= 5 priced calls (ties shorter),
--    kept within 0.7x..1.5x the target; then the call with |delta| nearest each target (0.30, 0.15), within 0.10.
CREATE OR REPLACE TEMP TABLE exp_pick AS
SELECT * FROM (
  SELECT c.ticker, c.d, t.tdte, c.expiration, any_value(c.dte) AS dte,
         row_number() OVER (PARTITION BY c.ticker, c.d, t.tdte ORDER BY abs(any_value(c.dte) - t.tdte), any_value(c.dte)) AS r
  FROM cand c CROSS JOIN (VALUES (30), (45)) t(tdte)
  GROUP BY c.ticker, c.d, t.tdte, c.expiration HAVING count(*) >= 5)
WHERE r = 1 AND dte BETWEEN round(0.7 * tdte) AND round(1.5 * tdte);

CREATE OR REPLACE TEMP TABLE picks AS
SELECT * EXCLUDE (r) FROM (
  SELECT x.tdte, t.target, c.*,
         row_number() OVER (PARTITION BY x.tdte, t.target, c.ticker, c.d ORDER BY abs(c.delta - t.target), c.contract) AS r
  FROM cand c JOIN exp_pick x USING (ticker, d, expiration)
  CROSS JOIN (VALUES (0.30), (0.15)) t(target))
WHERE r = 1 AND abs(delta - target) <= 0.10;

-- 4. First ex-date in (entry, expiration]; pre_ex = the last cum-dividend session (the one before the ex-date).
--    Splits in life -> dropped.
CREATE OR REPLACE TEMP TABLE trades AS
WITH x AS (
  SELECT p.*, (SELECT min(ex_date) FROM divs v WHERE v.ticker = p.ticker AND v.ex_date > p.d AND v.ex_date <= p.expiration) AS ex_date,
         EXISTS (SELECT 1 FROM lake.split_events s WHERE s.symbol = p.ticker AND s.ex_date > p.d
                 AND s.ex_date <= p.expiration) AS split_in_life,
         EXISTS (SELECT 1 FROM mem WHERE mem.d = p.d AND mem.ticker = p.ticker) AS is_sp500
  FROM picks p WHERE p.expiration <= DATE '{AS_OF}')
SELECT x.*, v.amount AS dividend, s0.trade_date AS pre_ex, s1.trade_date AS pre_ex_1,
       CASE WHEN is_sp500 THEN 'sp500' ELSE 'other' END AS universe
FROM x
LEFT JOIN divs v ON v.ticker = x.ticker AND v.ex_date = x.ex_date
LEFT JOIN sess se ON se.trade_date = x.ex_date
LEFT JOIN sess s0 ON s0.session_index = se.session_index - 1
LEFT JOIN sess s1 ON s1.session_index = se.session_index - 2
WHERE NOT split_in_life;

-- 5. The call and the stock on pre_ex (the exercise decision), on pre_ex - 1 and on the ex-date (controls).
CREATE OR REPLACE TEMP TABLE obs AS
SELECT g.contract, g.trade_date, g.close, g.spot
FROM lake.option_greeks_daily g
WHERE g.kind = 'C' AND g.trade_date >= DATE '2024-02-01'
  AND (g.contract, g.trade_date) IN (
    SELECT (contract, pre_ex) FROM trades WHERE pre_ex IS NOT NULL
    UNION SELECT (contract, pre_ex_1) FROM trades WHERE pre_ex_1 IS NOT NULL
    UNION SELECT (contract, ex_date) FROM trades WHERE ex_date IS NOT NULL);

CREATE OR REPLACE TEMP TABLE px AS
SELECT symbol AS ticker, trade_date, close FROM lake.prices_adjusted
WHERE symbol IN (SELECT DISTINCT ticker FROM trades WHERE ex_date IS NOT NULL)
  AND trade_date BETWEEN DATE '2024-02-01' AND DATE '{AS_OF}';

CREATE OR REPLACE TEMP TABLE risk AS
SELECT t.*, sp.close AS spot_pre, o.close AS call_pre,
       o.close - greatest(sp.close - t.strike, 0) AS extrinsic_pre,
       sp.close > t.strike AS itm_pre, o.close IS NOT NULL AS has_bar_pre,
       (sp.close > t.strike AND o.close IS NOT NULL AND o.close - (sp.close - t.strike) < t.dividend) AS at_risk,
       (sp.close > t.strike AND (o.close IS NULL OR o.close - (sp.close - t.strike) < t.dividend)) AS at_risk_upper,
       CASE WHEN sp.close > t.strike AND o.close IS NOT NULL AND o.close - (sp.close - t.strike) < t.dividend
            THEN t.dividend - (o.close - (sp.close - t.strike)) END AS cost,
       (s1.close > t.strike AND o1.close IS NOT NULL AND o1.close - (s1.close - t.strike) < t.dividend) AS at_risk_prev,
       (sx.close > t.strike AND ox.close IS NOT NULL AND ox.close - (sx.close - t.strike) < t.dividend) AS at_risk_exday
FROM trades t
LEFT JOIN px sp ON sp.ticker = t.ticker AND sp.trade_date = t.pre_ex
LEFT JOIN obs o ON o.contract = t.contract AND o.trade_date = t.pre_ex
LEFT JOIN px s1 ON s1.ticker = t.ticker AND s1.trade_date = t.pre_ex_1
LEFT JOIN obs o1 ON o1.contract = t.contract AND o1.trade_date = t.pre_ex_1
LEFT JOIN px sx ON sx.ticker = t.ticker AND sx.trade_date = t.ex_date
LEFT JOIN obs ox ON ox.contract = t.contract AND ox.trade_date = t.ex_date;
