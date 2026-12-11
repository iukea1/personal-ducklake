-- Short-option trade harness for the premium screener studies (run by report.py here and by
-- research/earnings_in_life/report.py). Read-only against lake.*; every table is a TEMP table in the reader
-- connection's in-memory DuckDB. Literals: weekly entries 2024-02-05 .. 2026-10-26; TRAIN = 2024-02-05..2024-11-22
-- and 2026-02-02..2026-10-26, HOLDOUT = 2025-01-06..2025-11-21 (see PLAN in README.md). {AS_OF} caps exits.

-- 1. Sessions and weekly entry dates (first session of each ISO week), labelled by window.
CREATE OR REPLACE TEMP TABLE sess AS
SELECT trade_date, session_index FROM lake.sessions WHERE trade_date BETWEEN DATE '2023-01-01' AND DATE '{AS_OF}';

CREATE OR REPLACE TEMP TABLE entries AS
SELECT d, CASE WHEN d BETWEEN DATE '2025-01-06' AND DATE '2025-11-21' THEN 'HOLDOUT'
               WHEN d BETWEEN DATE '2024-02-05' AND DATE '2024-11-22'
                 OR d BETWEEN DATE '2026-02-02' AND DATE '2026-10-26' THEN 'TRAIN' END AS win
FROM (SELECT min(trade_date) AS d FROM sess WHERE trade_date BETWEEN DATE '2024-02-05' AND DATE '2026-10-26'
      GROUP BY yearweek(trade_date))
WHERE d BETWEEN DATE '2025-01-06' AND DATE '2025-11-21'
   OR d BETWEEN DATE '2024-02-05' AND DATE '2024-11-22'
   OR d BETWEEN DATE '2026-02-02' AND DATE '2026-10-26';

-- 2. Universe: point-in-time S&P 500 members on the entry date (lake symbol), single names only.
CREATE OR REPLACE TEMP TABLE mem AS
SELECT DISTINCT e.d, e.win, m.prices_symbol AS ticker
FROM entries e JOIN lake.sp500_membership m
  ON (m.start_date IS NULL OR m.start_date <= e.d) AND (m.end_date IS NULL OR e.d < m.end_date)
WHERE m.in_lake;

-- 3. Option candidates on entry dates: 14-60 DTE, a fitted IV and delta, close >= $0.10.
CREATE OR REPLACE TEMP TABLE cand AS
SELECT g.ticker, g.trade_date AS d, g.contract, g.expiration, g.strike, g.kind, g.close, g.spot, g.dte, g.iv, g.delta
FROM lake.option_greeks_daily g
JOIN mem ON mem.d = g.trade_date AND mem.ticker = g.ticker
WHERE g.trade_date IN (SELECT d FROM entries) AND g.dte BETWEEN 14 AND 60 AND g.close >= 0.10
  AND g.delta IS NOT NULL AND g.spot > 0;

-- 4. Expiration per (ticker, entry, kind): nearest 30 DTE among those with >= 5 priced contracts (ties: shorter),
--    as the screener picks it; kept only if 21-45 DTE.
CREATE OR REPLACE TEMP TABLE exp_pick AS
SELECT ticker, d, kind, expiration, dte FROM (
  SELECT ticker, d, kind, expiration, any_value(dte) AS dte,
         row_number() OVER (PARTITION BY ticker, d, kind ORDER BY abs(any_value(dte) - 30), any_value(dte)) AS r
  FROM cand GROUP BY ticker, d, kind, expiration HAVING count(*) >= 5)
WHERE r = 1 AND dte BETWEEN 21 AND 45;

-- 5. Contract per target |delta| (0.30 primary, 0.20 robustness): nearest, kept only within +-0.10 of the target.
CREATE OR REPLACE TEMP TABLE picks AS
SELECT * FROM (
  SELECT t.target, c.*, row_number() OVER (PARTITION BY t.target, c.ticker, c.d, c.kind
                                           ORDER BY abs(abs(c.delta) - t.target), c.contract) AS r
  FROM cand c JOIN exp_pick USING (ticker, d, kind, expiration)
  CROSS JOIN (VALUES (0.30), (0.20)) t(target))
WHERE r = 1 AND abs(abs(delta) - target) <= 0.10;

-- 6. Underlying prices (raw close for payoffs, close_adj for rv20) for every ticker picked.
CREATE OR REPLACE TEMP TABLE px AS
SELECT symbol AS ticker, trade_date, close, close_adj,
       ln(close_adj / lag(close_adj) OVER (PARTITION BY symbol ORDER BY trade_date)) AS lr
FROM lake.prices_adjusted
WHERE symbol IN (SELECT DISTINCT ticker FROM picks)
  AND trade_date BETWEEN DATE '2023-12-01' AND DATE '{AS_OF}';

CREATE OR REPLACE TEMP TABLE rv AS
SELECT ticker, trade_date,
       stddev_samp(lr) OVER (PARTITION BY ticker ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) * sqrt(252) AS rv20,
       count(lr) OVER (PARTITION BY ticker ORDER BY trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS n_rv
FROM px;

-- 7. IV features on the entry session (iv_rank_daily: 30-day ATM IV, its 252-session rank and percentile).
CREATE OR REPLACE TEMP TABLE ivr AS
SELECT ticker, trade_date AS d, iv30, iv_rank_252, iv_pct_252, obs_252
FROM lake.iv_rank_daily
WHERE ticker IN (SELECT DISTINCT ticker FROM picks) AND trade_date IN (SELECT d FROM entries);

-- 8. Splits during the option's life (the contract adjusts: payoff from raw prices would be wrong) -> dropped.
CREATE OR REPLACE TEMP TABLE split_in_life AS
SELECT DISTINCT p.contract, p.d FROM picks p
JOIN lake.split_events s ON s.symbol = p.ticker AND s.ex_date > p.d AND s.ex_date <= p.expiration;

-- 9. Next earnings reaction session after the entry (earnings_latest: realized Yahoo dates), and coverage.
CREATE OR REPLACE TEMP TABLE earn AS
SELECT symbol AS ticker, reaction_session, earnings_date, timing FROM lake.earnings_latest
WHERE symbol IN (SELECT DISTINCT ticker FROM picks)
  AND reaction_session BETWEEN DATE '2023-09-01' AND DATE '2027-03-31';

-- 10. Trades: payoff at the underlying's raw close on the last session <= expiration (that bar must be within 5
--     calendar days of expiry, else the stock stopped trading: dropped, counted in `dropped`).
CREATE OR REPLACE TEMP TABLE trades_all AS
SELECT p.target, p.ticker, p.d, e.win, p.contract, p.kind, p.expiration, p.dte, p.strike, p.close AS premium,
       p.spot, p.iv AS opt_iv, p.delta, xb.trade_date AS exit_bar, xb.close AS s_exp,
       r.rv20, r.n_rv, i.iv30, i.iv_rank_252, i.iv_pct_252, i.obs_252,
       (sl.contract IS NOT NULL) AS split_in_life,
       (SELECT min(reaction_session) FROM earn WHERE earn.ticker = p.ticker AND reaction_session > p.d) AS next_reaction,
       (SELECT count(*) FROM earn WHERE earn.ticker = p.ticker AND reaction_session BETWEEN p.d - 120 AND p.d + 120) AS earn_cov
FROM picks p
JOIN entries e ON e.d = p.d
ASOF LEFT JOIN px xb ON xb.ticker = p.ticker AND xb.trade_date <= p.expiration
LEFT JOIN rv r ON r.ticker = p.ticker AND r.trade_date = p.d
LEFT JOIN ivr i ON i.ticker = p.ticker AND i.d = p.d
LEFT JOIN split_in_life sl ON sl.contract = p.contract AND sl.d = p.d
WHERE p.expiration <= DATE '{AS_OF}';

CREATE OR REPLACE TEMP TABLE trades AS
SELECT *,
       CASE WHEN kind = 'P' THEN greatest(strike - s_exp, 0) ELSE greatest(s_exp - strike, 0) END AS intrinsic,
       0.97 * premium - 0.0065 - CASE WHEN kind = 'P' THEN greatest(strike - s_exp, 0) ELSE greatest(s_exp - strike, 0) END AS pnl,
       (0.97 * premium - 0.0065 - CASE WHEN kind = 'P' THEN greatest(strike - s_exp, 0) ELSE greatest(s_exp - strike, 0) END) / premium AS capture,
       (0.97 * premium - 0.0065 - CASE WHEN kind = 'P' THEN greatest(strike - s_exp, 0) ELSE greatest(s_exp - strike, 0) END)
         / CASE WHEN kind = 'P' THEN strike ELSE spot END AS ret_notional,
       iv30 / nullif(rv20, 0) AS iv_rv,
       coalesce(next_reaction <= expiration, false) AS in_life,
       date_trunc('month', d) AS ev_month
FROM trades_all
WHERE NOT split_in_life AND exit_bar >= expiration - 5;

-- 11. Long form: one row per (trade, feature). capture_wk = capture minus the mean capture of the same kind and
--     target on that entry date (pure cross-section: which names to sell on a given day).
CREATE OR REPLACE TEMP TABLE feat_long AS
WITH t AS (
  SELECT *, capture - avg(capture) OVER (PARTITION BY target, kind, d) AS capture_wk FROM trades)
SELECT t.target, t.kind, t.win, t.ticker, t.d, t.ev_month, t.contract, t.in_life, t.capture, t.capture_wk,
       t.ret_notional, f.feature, f.fval
FROM t CROSS JOIN LATERAL (VALUES ('iv30', t.iv30), ('iv_rank_252', t.iv_rank_252), ('iv_pct_252', t.iv_pct_252),
                                  ('iv_rv', t.iv_rv)) f(feature, fval)
WHERE f.fval IS NOT NULL AND (f.feature <> 'iv_rv' OR t.n_rv >= 20)
  AND (f.feature NOT IN ('iv_rank_252', 'iv_pct_252') OR t.obs_252 >= 60);

-- 12. Same-stock random-date placebo: each trade gets the feature value of the same ticker / kind / target on another
--     entry date of the same window (deterministic hash offset, never its own date).
CREATE OR REPLACE TEMP TABLE feat_placebo AS
WITH f AS (
  SELECT *, row_number() OVER w AS i, count(*) OVER w AS n
  FROM feat_long WINDOW w AS (PARTITION BY target, kind, win, ticker, feature ORDER BY d))
SELECT a.target, a.kind, a.win, a.ticker, a.d, a.ev_month, a.contract, a.in_life, a.capture, a.capture_wk,
       a.ret_notional, a.feature, b.fval
FROM f a JOIN f b ON b.target = a.target AND b.kind = a.kind AND b.win = a.win AND b.ticker = a.ticker
 AND b.feature = a.feature
 AND b.i = (a.i - 1 + 1 + hash(a.ticker || '|' || a.d::VARCHAR || '|plc') % (a.n - 1)) % a.n + 1
WHERE a.n > 1;

-- 13. Tercile cutpoints per (feature, kind, target), from TRAIN only; applied unchanged to HOLDOUT.
CREATE OR REPLACE TEMP TABLE cuts AS
SELECT target, kind, feature, quantile_cont(fval, 1/3) AS q1, quantile_cont(fval, 2/3) AS q2, count(*) AS n_train
FROM feat_long WHERE win = 'TRAIN' GROUP BY ALL;
