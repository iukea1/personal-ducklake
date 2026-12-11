-- Earnings-in-life study: build step, run by report.py AFTER research/premium_iv_filters/build.sql (the shared
-- short-option trade harness: TEMP tables trades, earn, sess, entries, mem). Read-only against lake.*; TEMP tables only.

-- 1. Trades of tickers with Yahoo earnings coverage around the entry (>= 1 reaction session within 120 days either
--    side), demeaned within ticker x kind x target x window. Placebo flag: a fake reaction session 32 sessions after
--    each real one (mid-quarter), inside (entry, expiration].
CREATE OR REPLACE TEMP TABLE fake_earn AS
SELECT e.ticker, s2.trade_date AS fake_reaction
FROM earn e JOIN sess s1 ON s1.trade_date = e.reaction_session
JOIN sess s2 ON s2.session_index = s1.session_index + 32;

CREATE OR REPLACE TEMP TABLE et AS
SELECT t.*, capture - avg(capture) OVER (PARTITION BY target, kind, win, ticker) AS capture_dm,
       ret_notional - avg(ret_notional) OVER (PARTITION BY target, kind, win, ticker) AS ret_notional_dm,
       EXISTS (SELECT 1 FROM fake_earn f WHERE f.ticker = t.ticker AND f.fake_reaction > t.d
               AND f.fake_reaction <= t.expiration) AS fake_in_life,
       CASE WHEN in_life THEN 'top' ELSE 'bot' END AS g_real
FROM trades t WHERE earn_cov > 0;

-- 2. Mechanism: every earnings event of an S&P 500 member whose last pre-report session falls in a window.
--    pre = the session before reaction_session (the last close before the market can react).
CREATE OR REPLACE TEMP TABLE ev AS
SELECT e.ticker, e.earnings_date, e.timing, e.reaction_session, sp.trade_date AS pre,
       CASE WHEN sp.trade_date BETWEEN DATE '2025-01-06' AND DATE '2025-11-21' THEN 'HOLDOUT'
            WHEN sp.trade_date BETWEEN DATE '2024-02-05' AND DATE '2024-11-22'
              OR sp.trade_date BETWEEN DATE '2026-02-02' AND DATE '2026-10-26' THEN 'TRAIN' END AS win
FROM earn e JOIN sess sr ON sr.trade_date = e.reaction_session
JOIN sess sp ON sp.session_index = sr.session_index - 1
WHERE EXISTS (SELECT 1 FROM mem WHERE mem.ticker = e.ticker AND mem.d BETWEEN sp.trade_date - 7 AND sp.trade_date + 7);

-- Option rows on pre and reaction sessions for those tickers (greeks table: bar close, spot, expiration, strike).
CREATE OR REPLACE TEMP TABLE ev_opt AS
SELECT g.ticker, g.trade_date, g.contract, g.expiration, g.strike, g.kind, g.close, g.spot
FROM lake.option_greeks_daily g
WHERE g.trade_date >= DATE '2024-02-01' AND g.dte BETWEEN 0 AND 40
  AND (g.ticker, g.trade_date) IN (SELECT (ticker, pre) FROM ev WHERE win IS NOT NULL
                                   UNION SELECT (ticker, reaction_session) FROM ev WHERE win IS NOT NULL);

-- ATM straddle on pre: first expiration on or after the reaction session; strike nearest spot with both a call and
-- a put priced; its value again at the reaction-session close (same contracts).
CREATE OR REPLACE TEMP TABLE straddle AS
WITH pairs AS (
  SELECT ev.ticker, ev.pre, ev.reaction_session, ev.win, ev.timing, c.expiration, c.strike, c.spot,
         c.close AS c_pre, p.close AS p_pre, c.contract AS c_con, p.contract AS p_con,
         row_number() OVER (PARTITION BY ev.ticker, ev.pre ORDER BY c.expiration, abs(c.strike - c.spot), c.strike) AS r
  FROM ev
  JOIN ev_opt c ON c.ticker = ev.ticker AND c.trade_date = ev.pre AND c.kind = 'C' AND c.expiration >= ev.reaction_session
  JOIN ev_opt p ON p.ticker = ev.ticker AND p.trade_date = ev.pre AND p.kind = 'P' AND p.expiration = c.expiration
               AND p.strike = c.strike
  WHERE ev.win IS NOT NULL AND abs(c.strike / c.spot - 1) <= 0.05
    AND c.expiration <= ev.reaction_session + 14)
SELECT pairs.*, pc.close AS c_post, pp.close AS p_post, x1.close AS close_react, x0.close AS close_pre,
       (c_pre + p_pre) / pairs.spot AS implied_move,
       abs(x1.close / x0.close - 1) AS realized_move,
       (0.97 * (c_pre + p_pre) - 1.03 * (pc.close + pp.close) - 0.026) / pairs.spot AS short_straddle_ret
FROM pairs
LEFT JOIN ev_opt pc ON pc.contract = pairs.c_con AND pc.trade_date = pairs.reaction_session
LEFT JOIN ev_opt pp ON pp.contract = pairs.p_con AND pp.trade_date = pairs.reaction_session
LEFT JOIN px x0 ON x0.ticker = pairs.ticker AND x0.trade_date = pairs.pre
LEFT JOIN px x1 ON x1.ticker = pairs.ticker AND x1.trade_date = pairs.reaction_session
WHERE r = 1 AND NOT EXISTS (SELECT 1 FROM lake.split_events s WHERE s.symbol = pairs.ticker
                            AND s.ex_date > pairs.pre AND s.ex_date <= pairs.expiration);
