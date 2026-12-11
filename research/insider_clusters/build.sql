-- Insider cluster-buy event study: build step (run by report.py). Read-only against lake.*; every table below is a
-- TEMP table in the reader connection's in-memory DuckDB (nothing is written to the lake).
-- Literals: trades 2015-09-01 .. 2026-09-30, events 2016-01-01 .. 2026-09-30. {AS_OF} (report.py --as-of, default
-- 2026-12-03 = the last session of the 2026-12-05 run) caps the price history, so exits never pass it and a rerun
-- reproduces the report; data that arrives later for old dates can still move the numbers slightly.

-- 1. Open-market purchase lines (code P, acquired), one copy of each trade (NOT is_duplicate), with a symbol
--    point in time (insider_activity.ticker = issuer_links symbol whose price history covers transaction_date).
CREATE OR REPLACE TEMP TABLE buy_lines AS
SELECT p.issuer_cik, p.ticker, p.reporting_owner_cik AS owner, p.accession_number, p.transaction_date,
       p.value_usd, p.shares, p.price_per_share
FROM lake.insider_activity p
WHERE p.transaction_code = 'P' AND p.acquired_disposed = 'A' AND NOT p.is_duplicate
  AND p.transaction_date BETWEEN DATE '2015-09-01' AND DATE '2026-09-30'
  AND NOT coalesce(p.is_future_dated, false);

-- 2. Filing date of each accession (when the market could know). sec_filings lists a Form 4 under the issuer AND
--    the insider: collapse to one row per accession.
CREATE OR REPLACE TEMP TABLE filing AS
SELECT accession_number, min(filing_date) AS filing_date, min(accepted_at) AS accepted_at,
       string_agg(DISTINCT form, ',') AS forms
FROM lake.sec_filings
WHERE accession_number IN (SELECT DISTINCT accession_number FROM buy_lines)
GROUP BY 1;

-- 3. Owner type proxy. The lake stores no officer/director/10%-owner relationship and no 10b5-1 flag, so an
--    owner whose EDGAR name looks like an entity (fund, LLC, LP, trust company, corp) is treated as a non-person
--    (mostly 10% holders and funds). Persons = officers/directors/individual 10% owners.
CREATE OR REPLACE TEMP TABLE owner_type AS
SELECT issuer_cik AS owner, name,
       regexp_matches(name, '(?i)(\bSE$|\bPENSION\b|\bLLC\b|\bL\.?P\.?$|\bLP\b|\bFUND\b|\bCAPITAL\b|\bPARTNERS\b|\bINC\b|\bCORP\b|\bHOLDINGS?\b|\bMANAGEMENT\b|\bADVISORS?\b|\bLTD\b|\bGROUP\b|\bINVESTMENTS?\b|\bFOUNDATION\b|\bBANK\b|\bCO\b|\bCOMPANY\b|\bL\.?L\.?C\.?\b|\bLIMITED\b|\bASSOCIATES\b|\bVENTURES?\b|\bEQUITY\b|\bTRUST CO|\bAG\b|\bS\.?A\.?$|\bPLC\b|\bN\.?V\.?$|\bB\.?V\.?$|\bOPPORTUNIT|\bMASTER\b|\bSTRATEG)') AS is_entity
FROM lake.sec_entities
WHERE issuer_cik IN (SELECT DISTINCT owner FROM buy_lines);

-- 4. One row per (issuer, owner, filing date): the owner's buys reported that day. Late filings (> 30 days after
--    the trade) and lines dated after the filing are dropped (stale or bad dates); lines >= $500M are source typos.
CREATE OR REPLACE TEMP TABLE owner_buys AS
SELECT b.issuer_cik, any_value(b.ticker) FILTER (WHERE b.ticker IS NOT NULL) AS ticker, b.owner,
       f.filing_date, min(b.transaction_date) AS first_trade, sum(b.value_usd) AS val, count(*) AS n_lines,
       NOT coalesce(any_value(o.is_entity), false) AS is_person
FROM buy_lines b
JOIN filing f USING (accession_number)
LEFT JOIN owner_type o ON o.owner = b.owner
WHERE f.filing_date BETWEEN b.transaction_date AND b.transaction_date + 30
  AND coalesce(b.value_usd, 0) < 5e8
GROUP BY b.issuer_cik, b.owner, f.filing_date;

-- 5. Cluster qualifying dates: a filing date on which >= 3 distinct PERSON owners have filed buys for the issuer in
--    the trailing 30 calendar days (filing dates d-29 .. d). Uses only filings on or before d: point in time.
CREATE OR REPLACE TEMP TABLE cluster_q AS
SELECT a.issuer_cik, a.filing_date, count(DISTINCT b.owner) AS n_owners, sum(b.val) AS val_window
FROM (SELECT DISTINCT issuer_cik, filing_date FROM owner_buys WHERE is_person) a
JOIN owner_buys b ON b.issuer_cik = a.issuer_cik AND b.is_person
 AND b.filing_date BETWEEN a.filing_date - 29 AND a.filing_date
GROUP BY 1, 2
HAVING count(DISTINCT b.owner) >= 3;

-- Same for all owners (persons + entities): robustness variant.
CREATE OR REPLACE TEMP TABLE cluster_q_all AS
SELECT a.issuer_cik, a.filing_date, count(DISTINCT b.owner) AS n_owners, sum(b.val) AS val_window
FROM (SELECT DISTINCT issuer_cik, filing_date FROM owner_buys) a
JOIN owner_buys b ON b.issuer_cik = a.issuer_cik
 AND b.filing_date BETWEEN a.filing_date - 29 AND a.filing_date
GROUP BY 1, 2
HAVING count(DISTINCT b.owner) >= 3;

-- 6. Events. An event = a qualifying date with no qualifying date for the same issuer in the previous 90 days
--    (the day the third buyer's filing lands, once per buying episode). Single large buy = one person's filing
--    with >= $250k of purchases, same 90-day de-duplication per issuer.
CREATE OR REPLACE TEMP TABLE events_raw AS
WITH large_q AS (
  SELECT issuer_cik, filing_date, count(*) AS n_owners, sum(val) AS val_window
  FROM owner_buys WHERE is_person AND val >= 250000 GROUP BY 1, 2),
q AS (
  SELECT 'cluster' AS kind, * FROM cluster_q
  UNION ALL SELECT 'cluster_all_owners', * FROM cluster_q_all
  UNION ALL SELECT 'large_buy', * FROM large_q),
d AS (
  SELECT *, lag(filing_date) OVER (PARTITION BY kind, issuer_cik ORDER BY filing_date) AS prev_q FROM q)
SELECT kind, issuer_cik, filing_date AS event_date, n_owners, val_window
FROM d WHERE prev_q IS NULL OR filing_date - prev_q > 90;

-- Ticker on the event date: the symbol on the issuer's buy filings in the window (most recent first).
CREATE OR REPLACE TEMP TABLE events AS
SELECT e.*, (SELECT ob.ticker FROM owner_buys ob
             WHERE ob.issuer_cik = e.issuer_cik AND ob.ticker IS NOT NULL
               AND ob.filing_date BETWEEN e.event_date - 29 AND e.event_date
             ORDER BY ob.filing_date DESC LIMIT 1) AS ticker
FROM events_raw e
WHERE e.event_date BETWEEN DATE '2016-01-01' AND DATE '2026-09-30';

-- Is a large-buy event also inside a cluster episode (cluster event within +-30 days)?
CREATE OR REPLACE TEMP TABLE events2 AS
SELECT e.*, EXISTS (SELECT 1 FROM cluster_q c WHERE c.issuer_cik = e.issuer_cik
                    AND c.filing_date BETWEEN e.event_date - 30 AND e.event_date + 30) AS near_cluster
FROM events e;

-- 7. Prices for every event symbol + SPY, with a cumulative log total return (clean: suspect >45% jumps = 0) and a
--    raw cumulative (close_tr). Restricted to symbols that appear in events.
CREATE OR REPLACE TEMP TABLE px AS
SELECT pa.symbol, pa.trade_date, s.session_index, pa.close, pa.close_adj, pa.open_adj, pa.volume, pa.close_tr,
       sum(ln(1 + coalesce(pa.return_tr_clean, 0))) OVER w AS cum_clean,
       avg(pa.close * pa.volume) OVER (PARTITION BY pa.symbol ORDER BY pa.trade_date ROWS BETWEEN 19 PRECEDING AND CURRENT ROW) AS dvol20,
       sum(CASE WHEN pa.suspect_jump THEN 1 ELSE 0 END) OVER w AS cum_jumps
FROM lake.prices_adjusted pa
JOIN lake.sessions s ON s.trade_date = pa.trade_date
WHERE pa.symbol IN (SELECT DISTINCT ticker FROM events WHERE ticker IS NOT NULL UNION SELECT 'SPY' UNION SELECT 'IWM')
  AND pa.trade_date >= DATE '2015-11-01'
WINDOW w AS (PARTITION BY pa.symbol ORDER BY pa.trade_date);

CREATE OR REPLACE TEMP TABLE sess AS
SELECT trade_date, session_index FROM lake.sessions WHERE trade_date BETWEEN DATE '2015-11-01' AND DATE '2026-12-31';
CREATE OR REPLACE TEMP TABLE last_sess AS
SELECT max(trade_date) AS d, max(session_index) AS i FROM px WHERE symbol = 'SPY' AND trade_date <= DATE '{AS_OF}';

-- 8. Placebo: for every symbol with an event, 5 random sessions per event of that symbol (2016-01-04 .. cutoff),
--    deterministic hash order. Same filters and returns machinery as the real events.
CREATE OR REPLACE TEMP TABLE placebo AS
WITH n AS (SELECT ticker, any_value(issuer_cik) AS cik, count(*) AS k FROM events WHERE kind IN ('cluster', 'large_buy') AND ticker IS NOT NULL GROUP BY 1),
c AS (
  SELECT px.symbol, px.trade_date, n.k, n.cik,
         row_number() OVER (PARTITION BY px.symbol ORDER BY hash(px.symbol || '|' || px.trade_date::VARCHAR || '|a3')) AS r
  FROM px JOIN n ON n.ticker = px.symbol
  WHERE px.trade_date BETWEEN DATE '2016-01-04' AND DATE '2026-09-30')
SELECT 'placebo' AS kind, cik AS issuer_cik, trade_date AS event_date, NULL::BIGINT AS n_owners,
       NULL::DOUBLE AS val_window, symbol AS ticker, false AS near_cluster
FROM c WHERE r <= 5 * k;

CREATE OR REPLACE TEMP TABLE all_events AS
SELECT kind, issuer_cik, event_date, n_owners, val_window, ticker, near_cluster FROM events2
UNION ALL SELECT * FROM placebo;

-- 9. Signal-time filters and entry. Signal bar = last bar on or before event_date (known when the filing lands).
--    Entry = close of the first session AFTER event_date (no same-day look-ahead even for 17:29 ET filings).
CREATE OR REPLACE TEMP TABLE ev_entry AS
SELECT e.*, sig.trade_date AS sig_date, sig.close AS sig_close, sig.close_adj AS sig_close_adj, sig.dvol20,
       es.trade_date AS entry_date, es.session_index AS entry_idx
FROM all_events e
ASOF JOIN px sig ON sig.symbol = e.ticker AND sig.trade_date <= e.event_date
ASOF JOIN sess es ON es.trade_date > e.event_date;

-- Entry bar must exist on the entry session (stock still trading).
CREATE OR REPLACE TEMP TABLE ev_ok AS
SELECT x.*, pe.cum_clean AS cum0, pe.close_tr AS tr0, pe.cum_jumps AS j0, spy0.cum_clean AS spy_cum0,
       iwm0.cum_clean AS iwm_cum0, sg.cum_clean AS sig_cum, spys.cum_clean AS spy_sig_cum,
       pe.open_adj / sg.close_adj - spy0.open_adj / spys.close_adj AS abn_gap,
       pe.close_adj / pe.open_adj - spy0.close_adj / spy0.open_adj AS abn_intraday,
       (x.event_date - x.sig_date) AS sig_age
FROM ev_entry x
JOIN px pe ON pe.symbol = x.ticker AND pe.trade_date = x.entry_date
JOIN px spy0 ON spy0.symbol = 'SPY' AND spy0.trade_date = x.entry_date
JOIN px iwm0 ON iwm0.symbol = 'IWM' AND iwm0.trade_date = x.entry_date
JOIN px sg ON sg.symbol = x.ticker AND sg.trade_date = x.sig_date
JOIN px spys ON spys.symbol = 'SPY' AND spys.trade_date = x.sig_date;

-- 10. Market cap at signal time: latest shares_outstanding filed BEFORE the event date (point in time), times the
--     split-adjusted signal close (shares are on today's basis, so close_adj x shares).
CREATE OR REPLACE TEMP TABLE ev_cap AS
SELECT x.*, so.shares, so.filed_date AS shares_filed,
       CASE WHEN so.filed_date >= x.event_date - 400 THEN so.shares * x.sig_close_adj END AS mcap
FROM ev_ok x
ASOF LEFT JOIN lake.shares_outstanding so ON so.issuer_cik = x.issuer_cik AND so.filed_date < x.event_date;

-- 11. Returns at horizons 21 / 63 / 126 sessions after entry. Stock leg: last bar on or before the exit session
--     (ASOF). If the stock stopped trading before the exit and delisting_returns has a terminal event between the
--     entry and the exit (+10 days), the terminal return is compounded in; otherwise the last available bar is used
--     and the row is flagged censored.
CREATE OR REPLACE TEMP TABLE ev_h AS
SELECT x.*, h.h, xs.trade_date AS exit_date
FROM ev_cap x
CROSS JOIN (VALUES (21), (63), (126)) h(h)
JOIN sess xs ON xs.session_index = x.entry_idx + h.h;

CREATE OR REPLACE TEMP TABLE ev_ret AS
SELECT y.*, xb.trade_date AS exit_bar, xb.cum_clean AS cum1, xb.close_tr AS tr1, xb.cum_jumps AS j1,
       spy1.cum_clean AS spy_cum1, iwm1.cum_clean AS iwm_cum1,
       dr.terminal_return, dr.kind AS delist_kind
FROM ev_h y
ASOF JOIN px xb ON xb.symbol = y.ticker AND xb.trade_date <= y.exit_date
JOIN px spy1 ON spy1.symbol = 'SPY' AND spy1.trade_date = y.exit_date
JOIN px iwm1 ON iwm1.symbol = 'IWM' AND iwm1.trade_date = y.exit_date
LEFT JOIN lake.delisting_returns dr ON dr.symbol = y.ticker
  AND dr.terminal_date > y.entry_date AND dr.terminal_date <= y.exit_date + 10
  AND xb.trade_date < y.exit_date - 7
WHERE y.exit_date <= (SELECT d FROM last_sess);

CREATE OR REPLACE TEMP TABLE results AS
SELECT kind, ticker, issuer_cik, event_date, entry_date, exit_date, h, n_owners, val_window, near_cluster,
       sig_close, dvol20, mcap,
       exp(cum1 - cum0) * (1 + coalesce(terminal_return, 0)) - 1 AS ret,
       tr1 / tr0 * (1 + coalesce(terminal_return, 0)) - 1 AS ret_raw,
       exp(spy_cum1 - spy_cum0) - 1 AS spy_ret,
       exp(cum1 - cum0) * (1 + coalesce(terminal_return, 0)) - exp(spy_cum1 - spy_cum0) AS abn,
       tr1 / tr0 * (1 + coalesce(terminal_return, 0)) - exp(spy_cum1 - spy_cum0) AS abn_raw,
       exp(cum1 - cum0) * (1 + coalesce(terminal_return, 0)) - exp(iwm_cum1 - iwm_cum0) AS abn_iwm,
       exp(cum0 - sig_cum) - exp(spy_cum0 - spy_sig_cum) AS abn_d0, abn_gap, abn_intraday,
       terminal_return IS NOT NULL AS delisted,
       (exit_bar < exit_date - 7 AND terminal_return IS NULL) AS censored,
       (j1 - j0) > 0 AS had_jump,
       sig_close >= 5 AND dvol20 >= 1e6 AND sig_age <= 7 AS passes,
       CASE WHEN n_owners >= 5 THEN '5+' ELSE n_owners::VARCHAR END AS owners,
       CASE WHEN event_date < DATE '2023-01-01' THEN '2016-2022' ELSE '2023-2026' END AS era,
       date_trunc('month', event_date) AS ev_month, year(event_date) AS ev_year,
       CASE WHEN mcap IS NULL THEN '9 unknown' WHEN mcap < 3e8 THEN '1 micro <300M' WHEN mcap < 2e9 THEN '2 small 300M-2B'
            WHEN mcap < 1e10 THEN '3 mid 2-10B' ELSE '4 large >10B' END AS size_bucket
FROM ev_ret;
