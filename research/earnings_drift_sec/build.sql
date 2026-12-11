-- Post-earnings drift on SEC 8-K Item 2.02 dates: build step (run by report.py). Read-only against lake.*; every
-- table below is a TEMP table in the reader connection's in-memory DuckDB. Returns machinery follows
-- research/insider_clusters/build.sql. Literals: reaction sessions 2016-02-01 .. 2026-09-30; {AS_OF} caps exits.

-- 1. Releases: one per (symbol, reaction session), point-in-time symbol, second releases in a quarter dropped.
CREATE OR REPLACE TEMP TABLE rel AS
SELECT symbol, reaction_session, any_value(issuer_cik) AS cik, any_value(timing) AS release_timing
FROM lake.earnings_releases_sec
WHERE symbol IS NOT NULL AND (days_since_prev IS NULL OR days_since_prev >= 30)
  AND reaction_session BETWEEN DATE '2016-02-01' AND DATE '2026-09-30'
GROUP BY symbol, reaction_session;

-- 2. Prices for release symbols + SPY: cumulative log total return (clean), raw close_tr, 20-day dollar volume.
CREATE OR REPLACE TEMP TABLE px AS
SELECT pa.symbol, pa.trade_date, s.session_index, pa.close, pa.close_tr,
       sum(ln(1 + coalesce(pa.return_tr_clean, 0))) OVER w AS cum_clean,
       avg(pa.close * pa.volume) OVER (PARTITION BY pa.symbol ORDER BY pa.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS dvol20
FROM lake.prices_adjusted pa
JOIN lake.sessions s ON s.trade_date = pa.trade_date
WHERE pa.symbol IN (SELECT DISTINCT symbol FROM rel UNION SELECT 'SPY')
  AND pa.trade_date >= DATE '2016-01-01'
WINDOW w AS (PARTITION BY pa.symbol ORDER BY pa.trade_date);

CREATE OR REPLACE TEMP TABLE sess AS
SELECT trade_date, session_index FROM lake.sessions WHERE trade_date BETWEEN DATE '2016-01-01' AND DATE '2026-12-31';
CREATE OR REPLACE TEMP TABLE last_sess AS
SELECT max(trade_date) AS d FROM px WHERE symbol = 'SPY' AND trade_date <= DATE '{AS_OF}';

-- 3. Placebo: per symbol, as many random sessions as it has releases, at least 11 sessions away from any of its
--    reaction sessions (deterministic md5 order), same date range.
CREATE OR REPLACE TEMP TABLE near_rel AS
SELECT DISTINCT r.symbol, s.session_index + o.o AS session_index
FROM rel r JOIN sess s ON s.trade_date = r.reaction_session
CROSS JOIN range(-10, 11) o(o);

CREATE OR REPLACE TEMP TABLE placebo AS
WITH n AS (SELECT symbol, count(*) AS k FROM rel GROUP BY 1),
c AS (
  SELECT p.symbol, p.trade_date, n.k,
         row_number() OVER (PARTITION BY p.symbol ORDER BY md5(p.symbol || '|' || p.trade_date::VARCHAR || '|pead')) AS r
  FROM px p JOIN n USING (symbol)
  ANTI JOIN near_rel nr ON nr.symbol = p.symbol AND nr.session_index = p.session_index
  WHERE p.trade_date BETWEEN DATE '2016-02-01' AND DATE '2026-09-30')
SELECT symbol, trade_date AS reaction_session FROM c WHERE r <= k;

CREATE OR REPLACE TEMP TABLE all_ev AS
SELECT 'event' AS src, symbol, reaction_session FROM rel
UNION ALL SELECT 'placebo', symbol, reaction_session FROM placebo;

-- 4. Reaction: the stock's bar on the reaction session and the session before (both must exist); abnormal return vs
--    SPY close-to-close. Universe filter on the pre-reaction bar ($5+, $1M+ 20-day dollar volume).
CREATE OR REPLACE TEMP TABLE react AS
SELECT e.src, e.symbol, e.reaction_session, s.session_index AS r_idx,
       exp(p1.cum_clean - p0.cum_clean) - exp(q1.cum_clean - q0.cum_clean) AS r_abn,
       p1.close_tr / p0.close_tr - q1.close_tr / q0.close_tr AS r_abn_raw,
       p0.close >= 5 AND p0.dvol20 >= 1e6 AS passes,
       CASE WHEN e.reaction_session < DATE '2021-01-01' THEN 'TRAIN' ELSE 'HOLDOUT' END AS split,
       date_trunc('month', e.reaction_session) AS ev_month, year(e.reaction_session) AS ev_year
FROM all_ev e
JOIN sess s ON s.trade_date = e.reaction_session
JOIN px p1 ON p1.symbol = e.symbol AND p1.session_index = s.session_index
JOIN px p0 ON p0.symbol = e.symbol AND p0.session_index = s.session_index - 1
JOIN px q1 ON q1.symbol = 'SPY' AND q1.session_index = s.session_index
JOIN px q0 ON q0.symbol = 'SPY' AND q0.session_index = s.session_index - 1;

-- 5. Quintile breakpoints per month from the previous 3 calendar months of universe reactions (point in time),
--    separately for events and placebo days.
CREATE OR REPLACE TEMP TABLE bp AS
WITH m AS (SELECT DISTINCT src, ev_month FROM react)
SELECT m.src, m.ev_month, quantile_cont(r.r_abn, [0.2, 0.4, 0.6, 0.8]) AS b, count(*) AS n_bp
FROM m JOIN react r ON r.src = m.src AND r.passes
  AND r.ev_month >= m.ev_month - INTERVAL 3 MONTH AND r.ev_month < m.ev_month
GROUP BY m.src, m.ev_month;

CREATE OR REPLACE TEMP TABLE ranked AS
SELECT r.*, 1 + (r.r_abn > b.b[1])::INT + (r.r_abn > b.b[2])::INT + (r.r_abn > b.b[3])::INT + (r.r_abn > b.b[4])::INT AS q
FROM react r JOIN bp b USING (src, ev_month)
WHERE r.passes AND b.n_bp >= 200 AND r.r_abn IS NOT NULL;

-- 6. Entry = close of the session after the reaction session; exits at +20 / +60 sessions; delisting returns
--    compounded when the stock stopped trading in the window.
CREATE OR REPLACE TEMP TABLE results AS
WITH e AS (
  SELECT k.*, h.h, es.trade_date AS entry_date, xs.trade_date AS exit_date
  FROM ranked k
  CROSS JOIN (VALUES (20), (60)) h(h)
  JOIN sess es ON es.session_index = k.r_idx + 1
  JOIN sess xs ON xs.session_index = k.r_idx + 1 + h.h),
r AS (
  SELECT e.*, pe.cum_clean AS cum0, pe.close_tr AS tr0, xb.trade_date AS exit_bar, xb.cum_clean AS cum1,
         xb.close_tr AS tr1, s0.cum_clean AS spy0, s1.cum_clean AS spy1, dr.terminal_return
  FROM e
  JOIN px pe ON pe.symbol = e.symbol AND pe.trade_date = e.entry_date
  ASOF JOIN px xb ON xb.symbol = e.symbol AND xb.trade_date <= e.exit_date
  JOIN px s0 ON s0.symbol = 'SPY' AND s0.trade_date = e.entry_date
  JOIN px s1 ON s1.symbol = 'SPY' AND s1.trade_date = e.exit_date
  LEFT JOIN lake.delisting_returns dr ON dr.symbol = e.symbol
    AND dr.terminal_date > e.entry_date AND dr.terminal_date <= e.exit_date + 10
    AND xb.trade_date < e.exit_date - 7
  WHERE e.exit_date <= (SELECT d FROM last_sess))
SELECT src, split, symbol, reaction_session, ev_month, ev_year, q, h, r_abn, entry_date, exit_date,
       exp(cum1 - cum0) * (1 + coalesce(terminal_return, 0)) - exp(spy1 - spy0) AS abn,
       tr1 / tr0 * (1 + coalesce(terminal_return, 0)) - exp(spy1 - spy0) AS abn_raw,
       terminal_return IS NOT NULL AS delisted
FROM r;

-- 7. Calendar-time portfolio (events, 60-session holding): daily abnormal return of every held position, days
--    entry+1 .. entry+60, split by the day's date. Delisting returns are not added here (the event-time table carries them).
CREATE OR REPLACE TEMP TABLE cal AS
WITH pos AS (
  SELECT k.q, k.symbol, k.r_idx + 1 AS e_idx FROM ranked k WHERE k.src = 'event' AND k.q IN (1, 5)),
dd AS (
  SELECT x.symbol, x.session_index, x.trade_date,
         exp(x.cum_clean - lag(x.cum_clean) OVER (PARTITION BY x.symbol ORDER BY x.session_index)) - 1 AS r
  FROM px x WHERE x.symbol IN (SELECT DISTINCT symbol FROM pos) OR x.symbol = 'SPY')
SELECT CASE WHEN dp.trade_date < DATE '2021-01-01' THEN 'TRAIN' ELSE 'HOLDOUT' END AS split, p.q, dp.trade_date,
       avg(dp.r - spy.r) AS abn_day, count(*) AS n_pos
FROM pos p
JOIN dd dp ON dp.symbol = p.symbol AND dp.session_index BETWEEN p.e_idx + 1 AND p.e_idx + 60
JOIN dd spy ON spy.symbol = 'SPY' AND spy.session_index = dp.session_index
WHERE dp.trade_date <= (SELECT d FROM last_sess) AND dp.r IS NOT NULL
GROUP BY 1, 2, 3;
