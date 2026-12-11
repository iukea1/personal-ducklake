-- Covered call vs buy-and-hold on dividend stocks: build step (run by report.py). Read-only against lake.*; TEMP
-- tables only. Contract pick = research/exdiv_assignment/build.sql unchanged (weekly entries 2024-02-05..2026-10-26,
-- expiries <= {AS_OF}, 0.30/0.15 delta x 30/45 DTE). Universe per entry: 'sp500' (TRAIN) / 'other' (HOLDOUT).

CREATE OR REPLACE TEMP TABLE sess AS
SELECT trade_date, session_index FROM lake.sessions WHERE trade_date BETWEEN DATE '2024-01-01' AND DATE '{AS_OF}';

CREATE OR REPLACE TEMP TABLE entries AS
SELECT min(trade_date) AS d FROM sess WHERE trade_date BETWEEN DATE '2024-02-05' AND DATE '2026-10-26'
GROUP BY yearweek(trade_date);

-- Every first-of-ISO-week session up to {AS_OF}: period boundaries for the rolling chain (no new calls after 2026-10-26).
CREATE OR REPLACE TEMP TABLE weeks AS
SELECT min(trade_date) AS d FROM sess WHERE trade_date BETWEEN DATE '2024-02-05' AND DATE '{AS_OF}'
GROUP BY yearweek(trade_date);

CREATE OR REPLACE TEMP TABLE mem AS
SELECT DISTINCT e.d, m.prices_symbol AS ticker
FROM entries e JOIN lake.sp500_membership m
  ON (m.start_date IS NULL OR m.start_date <= e.d) AND (m.end_date IS NULL OR e.d < m.end_date)
WHERE m.in_lake;

-- 1. Cash dividends as paid (ordinary and special, applied).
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

-- 3. Expiration nearest each target DTE among those with >= 5 priced calls (ties shorter), within 0.7x..1.5x;
--    then the call with delta nearest each target, within 0.10 (exdiv harness).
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
WHERE r = 1 AND abs(delta - target) <= 0.10 AND expiration <= DATE '{AS_OF}';

-- 4. Total-return index per ticker (compounded return_tr_clean; raw close_tr alongside) and raw close, for every
--    picked ticker plus SPY (regime control).
CREATE OR REPLACE TEMP TABLE tri AS
SELECT p.symbol AS ticker, p.trade_date, s.session_index, p.close,
       exp(sum(ln(greatest(1 + coalesce(p.return_tr_clean, 0), 1e-9)))
           OVER (PARTITION BY p.symbol ORDER BY p.trade_date)) AS idx,
       p.close_tr AS idx_raw
FROM lake.prices_adjusted p JOIN sess s USING (trade_date)
WHERE (p.symbol IN (SELECT DISTINCT ticker FROM picks) OR p.symbol = 'SPY')
  AND p.trade_date BETWEEN DATE '2024-02-01' AND DATE '{AS_OF}';

-- 5. Per-cycle trades: expiry session = last session <= expiration; S_0 / S_T raw closes; dividends with ex-date in
--    (entry, expiration]; first ex-date and its last cum-dividend session (exdiv at-risk test); split in life flag.
CREATE OR REPLACE TEMP TABLE trades AS
WITH x AS (
  SELECT p.*,
    (SELECT max(trade_date) FROM sess WHERE trade_date <= p.expiration) AS exp_sess,
    (SELECT sum(amount) FROM divs v WHERE v.ticker = p.ticker AND v.ex_date > p.d AND v.ex_date <= p.expiration) AS div_sum,
    (SELECT min(ex_date) FROM divs v WHERE v.ticker = p.ticker AND v.ex_date > p.d AND v.ex_date <= p.expiration) AS ex_date,
    EXISTS (SELECT 1 FROM lake.split_events s WHERE s.symbol = p.ticker AND s.ex_date > p.d
            AND s.ex_date <= p.expiration) AS split_in_life,
    EXISTS (SELECT 1 FROM mem WHERE mem.d = p.d AND mem.ticker = p.ticker) AS is_sp500
  FROM picks p)
SELECT x.*, coalesce(x.div_sum, 0) AS divs_in_life,
  CASE WHEN is_sp500 THEN 'sp500' ELSE 'other' END AS universe,
  a.close AS s0, b.close AS st, b.idx / a.idx - 1 AS hold_tr, b.idx_raw / a.idx_raw - 1 AS hold_tr_raw,
  sb.idx / sa.idx - 1 AS spy_tr, v.amount AS first_div, s0.trade_date AS pre_ex,
  0.97 * x.close - 0.0065 AS prem_net, x.close - 0.0065 AS prem_mid
FROM x
LEFT JOIN tri a ON a.ticker = x.ticker AND a.trade_date = x.d
LEFT JOIN tri b ON b.ticker = x.ticker AND b.trade_date = x.exp_sess
LEFT JOIN tri sa ON sa.ticker = 'SPY' AND sa.trade_date = x.d
LEFT JOIN tri sb ON sb.ticker = 'SPY' AND sb.trade_date = x.exp_sess
LEFT JOIN divs v ON v.ticker = x.ticker AND v.ex_date = x.ex_date
LEFT JOIN sess se ON se.trade_date = x.ex_date
LEFT JOIN sess s0 ON s0.session_index = se.session_index - 1;

-- 6. Early-assignment sensitivity: the exdiv at-risk condition on the last cum-dividend session (ITM and call
--    close - intrinsic < dividend, call has a bar that day).
CREATE OR REPLACE TEMP TABLE early AS
SELECT t.target, t.tdte, t.ticker, t.d, t.contract, sp.close AS spot_pre, g.close AS call_pre,
  (sp.close > t.strike AND g.close IS NOT NULL AND g.close - (sp.close - t.strike) < t.first_div) AS at_risk
FROM trades t
JOIN tri sp ON sp.ticker = t.ticker AND sp.trade_date = t.pre_ex
LEFT JOIN lake.option_greeks_daily g ON g.contract = t.contract AND g.trade_date = t.pre_ex AND g.kind = 'C'
  AND g.trade_date >= DATE '2024-02-01'
WHERE t.ex_date IS NOT NULL AND t.pre_ex > t.d;

-- 7. Per-cycle outcomes. Cash-dividend form (PLAN step 1); diff is the same in the TR form used by the rolling chain.
CREATE OR REPLACE TEMP TABLE cyc AS
WITH c AS (
SELECT t.*, coalesce(m.quote_type, '') AS quote_type,
  CASE WHEN m.quote_type = 'EQUITY' THEN 'stock' WHEN m.quote_type = 'ETF' THEN 'etf' ELSE 'other' END AS sectype,
  (st - s0 + divs_in_life) / s0 AS hold_ret,
  (least(st, strike) - s0 + prem_net + divs_in_life) / s0 AS cc_ret,
  (prem_net - greatest(st - strike, 0)) / s0 AS diff,
  (prem_mid - greatest(st - strike, 0)) / s0 AS diff_mid,
  st > strike AS assigned,
  coalesce(e.at_risk, false) AS early_risk,
  CASE WHEN coalesce(e.at_risk, false) THEN (strike - s0 + prem_net) / s0 - (st - s0 + divs_in_life) / s0
       ELSE (prem_net - greatest(st - strike, 0)) / s0 END AS diff_early,
  strftime(t.d, '%Y-%m') AS ev_month
FROM trades t
LEFT JOIN lake.security_master m ON m.symbol = t.ticker
LEFT JOIN early e USING (target, tdte, ticker, d, contract)
WHERE NOT split_in_life AND s0 IS NOT NULL AND st IS NOT NULL AND s0 > 0)
SELECT c.*,
  CASE WHEN hold_ret < -0.05 THEN '1 down >5%' WHEN hold_ret < 0 THEN '2 down 0-5%'
       WHEN hold_ret < 0.05 THEN '3 up 0-5%' WHEN hold_ret < 0.10 THEN '4 up 5-10%' ELSE '5 up >10%' END AS stock_move,
  CASE WHEN spy_tr < -0.02 THEN '1 SPY down >2%' WHEN spy_tr <= 0.02 THEN '2 SPY flat +-2%'
       ELSE '3 SPY up >2%' END AS spy_regime
FROM c;
