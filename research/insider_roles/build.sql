-- Insider buys by role and 10b5-1 plan: build step (run by report.py). Read-only against lake.*; every table below is
-- a TEMP table in the reader connection's in-memory DuckDB. Machinery copied from research/insider_clusters/build.sql.
-- Literals: trades 2015-09-01 .. 2026-09-30, events 2016-01-01 .. 2026-09-30. {AS_OF} caps exits.

-- 1. Open-market purchase lines with the owner's SEC relationship flags, title and the filing's 10b5-1 box.
CREATE OR REPLACE TEMP TABLE buy_lines AS
SELECT p.issuer_cik, p.ticker, p.reporting_owner_cik AS owner, p.accession_number, p.transaction_date,
       p.value_usd, p.role, p.is_officer, p.is_director, p.is_ten_percent_owner, p.officer_title, p.aff_10b5_one
FROM lake.insider_activity_roles p
WHERE p.transaction_code = 'P' AND p.acquired_disposed = 'A' AND NOT p.is_duplicate
  AND p.transaction_date BETWEEN DATE '2015-09-01' AND DATE '2026-09-30'
  AND NOT coalesce(p.is_future_dated, false);

-- 2. Filing date per accession (sec_filings lists a Form 4 under issuer and insider: one row per accession).
CREATE OR REPLACE TEMP TABLE filing AS
SELECT accession_number, min(filing_date) AS filing_date
FROM lake.sec_filings
WHERE accession_number IN (SELECT DISTINCT accession_number FROM buy_lines)
GROUP BY 1;

-- 3. One row per (issuer, owner, filing date). Role group = most senior: CEO/CFO title > other officer > director >
--    10% owner only > other/none. plan = any line's filing has the 10b5-1 box TRUE; plan_known = box filled.
CREATE OR REPLACE TEMP TABLE owner_buys AS
SELECT b.issuer_cik, any_value(b.ticker) FILTER (WHERE b.ticker IS NOT NULL) AS ticker, b.owner, f.filing_date,
       sum(b.value_usd) AS val,
       bool_or(b.is_officer) AS officer, bool_or(b.is_director) AS director, bool_or(b.is_ten_percent_owner) AS tenpct,
       bool_or(b.is_officer AND regexp_matches(coalesce(b.officer_title, ''),
               '(?i)(\bceo\b|\bcfo\b|chief\s+exec|chief\s+financial|principal\s+exec|principal\s+financial)')) AS ceo_cfo,
       coalesce(bool_or(b.aff_10b5_one), false) AS plan,
       bool_or(b.aff_10b5_one IS NOT NULL) AS plan_known
FROM buy_lines b
JOIN filing f USING (accession_number)
WHERE f.filing_date BETWEEN b.transaction_date AND b.transaction_date + 30
  AND coalesce(b.value_usd, 0) < 5e8
GROUP BY b.issuer_cik, b.owner, f.filing_date;

-- 4. Qualifying (issuer, filing date, kind) rows. 8 pre-registered kinds (PLAN.md).
CREATE OR REPLACE TEMP TABLE q AS
WITH o AS (
  SELECT *, CASE WHEN ceo_cfo THEN 'ceo_cfo' WHEN officer THEN 'other_officer' WHEN director THEN 'director'
                 WHEN tenpct THEN 'ten_pct' END AS grp,
         filing_date >= DATE '2023-04-01' AS era23
  FROM owner_buys),
k AS (
  SELECT 'od_nonplan' AS kind, * FROM o WHERE (officer OR director) AND NOT plan
  UNION ALL SELECT grp, * FROM o WHERE grp IS NOT NULL AND NOT plan
  UNION ALL SELECT 'od_plan', * FROM o WHERE (officer OR director) AND plan AND era23
  UNION ALL SELECT 'od_nonplan_2023', * FROM o WHERE (officer OR director) AND NOT plan AND plan_known AND era23
  UNION ALL SELECT 'od_nonplan_250k', * FROM o WHERE (officer OR director) AND NOT plan AND val >= 250000)
SELECT kind, issuer_cik, filing_date, count(DISTINCT owner) AS n_owners, sum(val) AS val,
       any_value(ticker) FILTER (WHERE ticker IS NOT NULL) AS ticker
FROM k GROUP BY 1, 2, 3;

-- 5. Events: a qualifying filing date with no qualifying date of the same kind for the issuer in the previous 30 days.
--    Split by issuer: md5 first hex digit 0-7 = TRAIN, 8-f = HOLDOUT.
CREATE OR REPLACE TEMP TABLE events AS
WITH d AS (SELECT *, lag(filing_date) OVER (PARTITION BY kind, issuer_cik ORDER BY filing_date) AS prev_q FROM q)
SELECT kind, issuer_cik, filing_date AS event_date, n_owners, val, ticker,
       CASE WHEN left(md5(issuer_cik), 1) < '8' THEN 'TRAIN' ELSE 'HOLDOUT' END AS split
FROM d
WHERE (prev_q IS NULL OR filing_date - prev_q > 30)
  AND filing_date BETWEEN DATE '2016-01-01' AND DATE '2026-09-30' AND ticker IS NOT NULL;

-- 6. Prices for event symbols + SPY: cumulative log total return (clean), raw close_tr, 20-day dollar volume.
CREATE OR REPLACE TEMP TABLE px AS
SELECT pa.symbol, pa.trade_date, s.session_index, pa.close, pa.close_adj, pa.open_adj, pa.close_tr,
       sum(ln(1 + coalesce(pa.return_tr_clean, 0))) OVER w AS cum_clean,
       avg(pa.close * pa.volume) OVER (PARTITION BY pa.symbol ORDER BY pa.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS dvol20
FROM lake.prices_adjusted pa
JOIN lake.sessions s ON s.trade_date = pa.trade_date
WHERE pa.symbol IN (SELECT DISTINCT ticker FROM events UNION SELECT 'SPY')
  AND pa.trade_date >= DATE '2015-11-01'
WINDOW w AS (PARTITION BY pa.symbol ORDER BY pa.trade_date);

CREATE OR REPLACE TEMP TABLE sess AS
SELECT trade_date, session_index FROM lake.sessions WHERE trade_date BETWEEN DATE '2015-11-01' AND DATE '2026-12-31';
CREATE OR REPLACE TEMP TABLE last_sess AS
SELECT max(trade_date) AS d FROM px WHERE symbol = 'SPY' AND trade_date <= DATE '{AS_OF}';

-- 7. Placebo per kind: 3 random sessions per event in the same ticker (deterministic hash order), same split, drawn
--    from the kind's own era (2023-04 on for the 10b5-1 kinds).
CREATE OR REPLACE TEMP TABLE placebo AS
WITH n AS (SELECT kind, ticker, any_value(issuer_cik) AS cik, any_value(split) AS split, count(*) AS k
           FROM events GROUP BY 1, 2),
c AS (
  SELECT n.kind, px.symbol, px.trade_date, n.k, n.cik, n.split,
         row_number() OVER (PARTITION BY n.kind, px.symbol
                            ORDER BY md5(n.kind || '|' || px.symbol || '|' || px.trade_date::VARCHAR || '|roles')) AS r
  FROM px JOIN n ON n.ticker = px.symbol
  WHERE px.trade_date BETWEEN CASE WHEN n.kind IN ('od_plan', 'od_nonplan_2023') THEN DATE '2023-04-03'
                                   ELSE DATE '2016-01-04' END AND DATE '2026-09-30')
SELECT 'placebo' AS src, kind, cik AS issuer_cik, trade_date AS event_date, NULL::BIGINT AS n_owners,
       NULL::DOUBLE AS val, symbol AS ticker, split
FROM c WHERE r <= 3 * k;

CREATE OR REPLACE TEMP TABLE all_events AS
SELECT 'event' AS src, kind, issuer_cik, event_date, n_owners, val, ticker, split FROM events
UNION ALL SELECT * FROM placebo;

-- 8. Signal bar = last bar on or before the event date; entry = close of the first session AFTER the event date.
CREATE OR REPLACE TEMP TABLE ev_entry AS
SELECT e.*, sig.trade_date AS sig_date, sig.close AS sig_close, sig.dvol20,
       es.trade_date AS entry_date, es.session_index AS entry_idx
FROM all_events e
ASOF JOIN px sig ON sig.symbol = e.ticker AND sig.trade_date <= e.event_date
ASOF JOIN sess es ON es.trade_date > e.event_date;

CREATE OR REPLACE TEMP TABLE ev_ok AS
SELECT x.*, pe.cum_clean AS cum0, pe.close_tr AS tr0, spy0.cum_clean AS spy_cum0,
       pe.open_adj / sg.close_adj - spy0.open_adj / spys.close_adj AS abn_gap,
       (x.event_date - x.sig_date) AS sig_age
FROM ev_entry x
JOIN px pe ON pe.symbol = x.ticker AND pe.trade_date = x.entry_date
JOIN px spy0 ON spy0.symbol = 'SPY' AND spy0.trade_date = x.entry_date
JOIN px sg ON sg.symbol = x.ticker AND sg.trade_date = x.sig_date
JOIN px spys ON spys.symbol = 'SPY' AND spys.trade_date = x.sig_date;

-- 9. Returns at 21 / 63 / 126 sessions; delisting returns compounded when the stock stopped trading in the window.
CREATE OR REPLACE TEMP TABLE ev_h AS
SELECT x.*, h.h, xs.trade_date AS exit_date
FROM ev_ok x
CROSS JOIN (VALUES (21), (63), (126)) h(h)
JOIN sess xs ON xs.session_index = x.entry_idx + h.h;

CREATE OR REPLACE TEMP TABLE results AS
WITH r AS (
  SELECT y.*, xb.trade_date AS exit_bar, xb.cum_clean AS cum1, xb.close_tr AS tr1, spy1.cum_clean AS spy_cum1,
         dr.terminal_return
  FROM ev_h y
  ASOF JOIN px xb ON xb.symbol = y.ticker AND xb.trade_date <= y.exit_date
  JOIN px spy1 ON spy1.symbol = 'SPY' AND spy1.trade_date = y.exit_date
  LEFT JOIN lake.delisting_returns dr ON dr.symbol = y.ticker
    AND dr.terminal_date > y.entry_date AND dr.terminal_date <= y.exit_date + 10
    AND xb.trade_date < y.exit_date - 7
  WHERE y.exit_date <= (SELECT d FROM last_sess))
SELECT src, kind, split, ticker, issuer_cik, event_date, entry_date, exit_date, h, n_owners, val, sig_close, dvol20,
       exp(cum1 - cum0) * (1 + coalesce(terminal_return, 0)) - exp(spy_cum1 - spy_cum0) AS abn,
       tr1 / tr0 * (1 + coalesce(terminal_return, 0)) - exp(spy_cum1 - spy_cum0) AS abn_raw,
       abn_gap,
       terminal_return IS NOT NULL AS delisted,
       sig_close >= 5 AND dvol20 >= 1e6 AND sig_age <= 7 AS passes,
       date_trunc('month', event_date) AS ev_month, year(event_date) AS ev_year
FROM r;
