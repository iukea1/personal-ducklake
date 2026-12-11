# Tested lake recipes

Update this when a recipe's SQL or the view it reads changes: rerun the file read-only and refresh its "returned"
line with the date. A new recipe goes in `references/sql/` and gets a numbered entry here.

Each query below is also a file in `references/sql/`; every one ran against prod (read-only) on 2026-11-28/29,
and the line under it says what it returned. Run a file as is, with values bound (never pasted into the SQL):

```bash
L=".venv/bin/python .claude/skills/lake-query/scripts/lakecli.py"; Q=.claude/skills/lake-query/references/sql
$L -f $Q/div_cagr.sql --params '["MSFT"]'   # ? placeholders: a JSON list; $name placeholders: a JSON object
```

A list value binds as `IN (SELECT unnest(?::VARCHAR[]))` (ivrank.sql). To adapt a recipe, copy it to your
scratchpad and edit the copy.

1. P/E of a sector (TTM, point in time) (`pe_sector.sql`)
2. P/E of a sector from fiscal-year EPS (10-K) (`pe_fy.sql`)
3. Dividend history and yearly growth (`div_growth.sql`)
4. Dividend CAGR (1/5/10 years) (`div_cagr.sql`)
5. How many stocks (universe by sector) (`universe.sql`)
6. Option chain for one expiry on one session (`chain.sql`)
7. Minute-bar rows per month (catalog, no scan) (`minute_coverage.sql`)
8. Minute coverage of one symbol ("do we have intraday bars back to 2024?") (`minute_symbol.sql`)
9. Open data_issues by type and severity (`issues_open.sql`)
10. Newest issues with their override line (`issues_new.sql`)
11. Quarantine counts (rows left out of silver) (`quarantine.sql`)
12. Freshness at a glance (`freshness.sql`)
13. Storage: bytes, rows, files per table (`storage.sql`)
14. NVDA split canary (is prices_adjusted healthy?) (`canary.sql`)
15. SPX / VIX levels and regime (`regime.sql`)
16. IV rank for a list of tickers (`ivrank.sql`)
17. News for a ticker (`news.sql`)

## 1. P/E of a sector (TTM, point in time)

```sql
-- Sector P/E on one session from valuation_daily (point-in-time TTM diluted EPS on today's share basis).
-- pe is NULL for losses and stale EPS, so "eps > 0" is built in. Report median and a capped mean (outliers like
-- pe 3,000 on near-zero EPS dominate a plain mean) plus the cap-weighted aggregate sum(cap) / sum(earnings).
-- least() skips NULLs in DuckDB (least(NULL, 100) = 100): keep the FILTER, or losses count as P/E 100. ~16 s.
WITH v AS (
  SELECT v.symbol, v.pe, v.market_cap, v.ttm_eps
  FROM lake.valuation_daily v JOIN lake.security_master m USING (symbol)
  WHERE v.trade_date = ? AND v.sector = ? AND m.quote_type = 'EQUITY')
SELECT count(*) AS stocks, count(pe) AS with_pe, count(*) FILTER (WHERE ttm_eps <= 0) AS losses,
       round(median(pe), 1) AS median_pe, round(avg(least(pe, 100)) FILTER (WHERE pe IS NOT NULL), 1) AS mean_pe_capped_100,
       round(sum(market_cap) FILTER (WHERE pe IS NOT NULL) / sum(market_cap / pe), 1) AS cap_weighted_pe
FROM v
```

Run: `$L -f $Q/pe_sector.sql --params '["2026-11-25","Technology"]'`

Technology 2026-11-25: 805 stocks, 315 with a P/E, 240 losses; median 25.0, capped mean 33.4, cap-weighted 25.6. 16-85 s: valuation_daily builds prices_adjusted for every symbol, so filtering by symbol does not speed it up.

## 2. P/E of a sector from fiscal-year EPS (10-K)

```sql
-- Sector P/E from the latest fiscal-year diluted EPS (10-K), as an alternative to valuation_daily's TTM.
-- FY = a us-gaap EarningsPerShareDiluted fact whose period is 350-380 days (52/53-week years), first filed version,
-- filed on or before the session. EPS is on the filing's share basis: divide by the splits since (split_history).
WITH m AS (SELECT symbol, issuer_cik FROM lake.security_master
           WHERE sector = $sector AND quote_type = 'EQUITY' AND alpaca_status = 'active' AND issuer_cik IS NOT NULL),
fy AS (
  SELECT f.issuer_cik, f.period_end, arg_min(f.value, f.filed_date) AS eps, min(f.filed_date) AS filed_date
  FROM lake.silver.financial_facts f
  WHERE f.issuer_cik IN (SELECT issuer_cik FROM m) AND f.taxonomy = 'us-gaap' AND f.concept = 'EarningsPerShareDiluted'
    AND f.unit = 'USD/shares' AND f.period_end - f.period_start BETWEEN 350 AND 380 AND f.filed_date <= $day
  GROUP BY 1, 2),
latest AS (SELECT * FROM fy QUALIFY row_number() OVER (PARTITION BY issuer_cik ORDER BY period_end DESC) = 1),
px AS (SELECT symbol, close FROM lake.silver.prices WHERE trade_date = $day AND adjustment = 'raw' AND feed = 'sip'),
v AS (
  SELECT m.symbol, px.close, l.eps / coalesce((SELECT exp(sum(ln(s.ratio))) FROM lake.split_history s
                                               WHERE s.symbol = m.symbol AND s.ex_date > l.filed_date AND s.ex_date <= $day), 1) AS eps_now,
         l.period_end
  FROM m JOIN latest l USING (issuer_cik) JOIN px USING (symbol)
  WHERE l.period_end >= $day::DATE - INTERVAL 15 MONTH)   -- drop filers with no recent 10-K
SELECT count(*) AS stocks, count(*) FILTER (WHERE eps_now > 0) AS profitable,
       round(median(close / eps_now) FILTER (WHERE eps_now > 0), 1) AS median_pe,
       round(avg(least(close / eps_now, 100)) FILTER (WHERE eps_now > 0), 1) AS mean_pe_capped_100
FROM v
```

Run: `$L -f $Q/pe_fy.sql --params '{"sector":"Technology","day":"2026-11-25"}'`

Technology 2026-11-25: 660 stocks with a 10-K in the last 15 months, 325 profitable; median 28.9, capped mean 39.9. ~25 s.

## 3. Dividend history and yearly growth

```sql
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
```

Run: `$L -f $Q/div_growth.sql --params '["MSFT"]' --limit 40`

MSFT: 2025 paid 3.40 (+10.4%). Two traps show: 2004 carries the $3.00 special as ordinary (pre-2016 Yahoo rows have no type), and 2026 has 3 payments because the November ex-date is not loaded yet (actions stale since 11-07).

## 4. Dividend CAGR (1/5/10 years)

```sql
-- Latest regular dividend, its year-ago value and 1/5/10-year CAGR of the quarterly rate (robust to timing shifts).
WITH d AS (SELECT ex_date, amount FROM lake.dividends_clean
           WHERE symbol = ? AND status = 'applied' AND event_type = 'cash_dividend' AND dividend_type = 'ordinary'),
last AS (SELECT max(ex_date) AS ex_date, arg_max(amount, ex_date) AS amount FROM d),
ago AS (SELECT n, (SELECT arg_max(amount, ex_date) FROM d WHERE ex_date <= last.ex_date - INTERVAL (n * 12 - 1) MONTH) AS amount
        FROM last, (SELECT unnest([1, 5, 10]) AS n))
SELECT last.ex_date AS latest_ex, last.amount AS latest, n AS years, ago.amount AS then,
       round(100 * (power(last.amount / ago.amount, 1.0 / n) - 1), 2) AS cagr_pct
FROM ago, last ORDER BY n
```

Run: `$L -f $Q/div_cagr.sql --params '["MSFT"]'`

MSFT: latest 0.91 (ex 2026-08-20); 1y 9.64%, 5y 10.2%, 10y 9.72%.

## 5. How many stocks (universe by sector)

```sql
-- How many stocks: active Alpaca listings by Yahoo sector, with options and with a bar on the newest priced session.
-- quote_type 'EQUITY' = common stocks (ETFs are 'ETF'; ~270 symbols have NULL/'NONE'); exchange 'OTC' is ~half of all
-- listings, so say whether OTC is in. security_master is a view over every source (~15 s).
WITH last AS (SELECT max(trade_date) AS d FROM lake.silver.prices WHERE symbol = 'SPY'),
p AS (SELECT symbol FROM lake.silver.prices, last WHERE trade_date = last.d AND adjustment = 'raw' AND feed = 'sip' AND volume > 0)
SELECT coalesce(nullif(m.sector, ''), '(none)') AS sector, count(*) AS stocks,
       count(*) FILTER (WHERE m.exchange <> 'OTC') AS listed_not_otc,
       count(*) FILTER (WHERE m.has_options) AS optionable,
       count(*) FILTER (WHERE m.symbol IN (SELECT symbol FROM p)) AS traded_last_session
FROM lake.security_master m
WHERE m.alpaca_status = 'active' AND m.quote_type = 'EQUITY'
GROUP BY ALL ORDER BY stocks DESC
```

Run: `$L -f $Q/universe.sql`

~15 s (security_master). Technology: 910 active common stocks, 798 not OTC, 611 optionable, 792 traded on the newest session.

## 6. Option chain for one expiry on one session

```sql
-- One expiration's chain on one session, calls and puts side by side, with OI from the morning snapshots.
-- The contract range [ROOT0, ROOT:) makes DuckLake read only that root's files (SPX: also query SPXW0..SPXW:).
-- Closes are last trades (no quotes in the lake before options_eod); adjusted roots (MSFT1) are left out.
-- Params: $lo = root || '0', $hi = root || ':', $ticker, $day, $exp, $band (0.15 = strikes within 15% of spot).
WITH s AS (SELECT close AS spot FROM lake.silver.prices WHERE symbol = $ticker AND trade_date = $day AND adjustment = 'raw' AND feed = 'sip'),
o AS (
  SELECT o.contract, o.kind, o.strike, o.close, o.volume, o.trade_count
  FROM lake.option_bars_clean o, s
  WHERE o.contract >= $lo AND o.contract < $hi AND o.ticker = $ticker AND NOT o.is_adjusted
    AND o.session_date = $day AND o.bar_date BETWEEN $day::DATE - 7 AND $day AND o.expiration = $exp
    AND o.strike BETWEEN s.spot * (1 - $band) AND s.spot * (1 + $band)),
oi AS (SELECT contract, arg_max(open_interest, open_interest_date) AS oi FROM lake.open_interest_history
       WHERE contract IN (SELECT contract FROM o) AND open_interest_date <= $day GROUP BY 1)
SELECT o.strike, round(o.strike / any_value(s.spot) - 1, 3) AS moneyness,
       max(close) FILTER (WHERE kind = 'C') AS call_close, max(volume) FILTER (WHERE kind = 'C') AS call_vol,
       max(oi.oi) FILTER (WHERE kind = 'C') AS call_oi,
       max(close) FILTER (WHERE kind = 'P') AS put_close, max(volume) FILTER (WHERE kind = 'P') AS put_vol,
       max(oi.oi) FILTER (WHERE kind = 'P') AS put_oi
FROM o LEFT JOIN oi USING (contract), s GROUP BY o.strike ORDER BY o.strike
```

Run: `$L -f $Q/chain.sql --params '{"lo":"MSFT0","hi":"MSFT:","ticker":"MSFT","day":"2026-11-25","exp":"2026-12-18","band":0.06}' --limit 60`

~1 s, 21 strikes. Closes are not monotonic (497.5 put 28.20 between 19.35 and 21.79): last trades, not quotes. SPX: run it twice, SPX0..SPX: and SPXW0..SPXW:.

## 7. Minute-bar rows per month (catalog, no scan)

```sql
WITH f AS (
  SELECT t.table_name, f.data_file_id, f.record_count,
         max(CASE WHEN v.partition_key_index = 0 THEN v.partition_value END)::INT AS year,
         max(CASE WHEN v.partition_key_index = 1 THEN v.partition_value END)::INT AS month
  FROM __ducklake_metadata_lake.ducklake_data_file f
  JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = f.table_id AND t.end_snapshot IS NULL
  JOIN __ducklake_metadata_lake.ducklake_file_partition_value v ON v.data_file_id = f.data_file_id
  WHERE f.end_snapshot IS NULL AND t.table_name IN ('option_bars_1m', 'stock_bars_1m')
  GROUP BY ALL)
SELECT year, month,
       sum(record_count) FILTER (WHERE table_name = 'option_bars_1m') AS option_rows,
       sum(record_count) FILTER (WHERE table_name = 'stock_bars_1m') AS stock_rows
FROM f GROUP BY ALL ORDER BY year, month
```

Run: `$L -f $Q/minute_coverage.sql --limit 60`

Rows per (year, month) of option_bars_1m and stock_bars_1m, 2024-01 onward; 2026-10: 68.2M option, 36.9M stock rows. Counts include rows deleted later (delete files), so they are approximate.

## 8. Minute coverage of one symbol ("do we have intraday bars back to 2024?")

```sql
-- One symbol's minute coverage per month: sessions with bars vs sessions in the calendar (stock_bars_1m is sorted by
-- symbol inside each month partition, so this reads little). Options: use option_intraday_daily on the root range.
WITH b AS (SELECT session_date, count(*) AS bars FROM lake.silver.stock_bars_1m
           WHERE symbol = ? AND session_date >= ? GROUP BY 1),
s AS (SELECT trade_date FROM lake.sessions WHERE trade_date >= ?
      AND trade_date <= (SELECT max(trade_date) FROM lake.sessions WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now()))
SELECT date_trunc('month', s.trade_date)::DATE AS month, count(*) AS sessions, count(b.session_date) AS with_bars,
       min(b.bars) AS min_bars_per_day, median(b.bars) AS median_bars
FROM s LEFT JOIN b ON b.session_date = s.trade_date GROUP BY 1 ORDER BY 1
```

Run: `$L -f $Q/minute_symbol.sql --params '["AAPL","2024-01-01","2024-01-01"]' --limit 60`

AAPL: every session since 2024-01 has bars, 390 a day (210 on half days). ~1 s.

## 9. Open data_issues by type and severity

```sql
-- data_issues triage: open issues by type and severity, how many are new in the last 7 days, newest last_seen
-- (= the last derive.py run; older than ~1 day on a weekday means derive stopped).
SELECT issue_type, severity, count(*) AS open,
       count(*) FILTER (WHERE first_seen > now() - INTERVAL 7 DAY) AS new_7d,
       max(last_seen) AS last_seen
FROM lake.data_issues WHERE status = 'open'
GROUP BY ALL ORDER BY any_value(severity) = 'error' DESC, open DESC
```

Run: `$L -f $Q/issues_open.sql --limit 40`

2026-11-28: no open errors; unexplained_jump 10,247 warn (162 new in 7 days), source_conflict 4,764, inferred_low 1,031.

## 10. Newest issues with their override line

```sql
-- Newest open issues with their ready override line (paste into overrides/corporate_events.csv after checking the
-- source, then derive.py). Filter by issue_type / symbol as needed.
SELECT first_seen::DATE AS first_seen, severity, issue_type, symbol, event_date, suggested_override,
       left(details, 120) AS details
FROM lake.data_issues
WHERE status = 'open' AND severity IN ('error', 'warn')
ORDER BY first_seen DESC, severity, issue_type LIMIT 30
```

Run: `$L -f $Q/issues_new.sql --width 60`

## 11. Quarantine counts (rows left out of silver)

```sql
-- Rows left out of silver per (table, rule), and flagged rows kept, as of the last derive.py run (no scan).
-- option_bars and financial_facts are not counted here: check_data.py counts them; drill down with
-- SELECT ... FROM lake.silver.quarantine WHERE table_name = '<t>' AND rule = '<r>' LIMIT 20.
SELECT table_name, rule, action, rows, derived_at FROM lake.quarantine_summary WHERE rows > 0
ORDER BY action, rows DESC
```

Run: `$L -f $Q/quarantine.sql --limit 40`

2026-11-28: 8 reject rules with rows (insider_transactions.transaction_date_impossible 662, ...), 13 flag rules (prices.volume_zero 1.37M).

## 12. Freshness at a glance

```sql
-- Newest date per daily table vs the last final session (20:15 ET rule). For every scheduled table with its lag
-- rule, run scripts/check_data.py --quick (read-only; exit 1 = stale or broken). Big tables via catalog stats.
WITH lf AS (SELECT max(trade_date) AS last_final FROM lake.sessions
            WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now()),
fmax AS (  -- per-file max of a DATE column from the catalog (no scan), as contracts.FRESHNESS does
  SELECT t.table_name, max(s.max_value::DATE) AS newest
  FROM __ducklake_metadata_lake.ducklake_file_column_stats s
  JOIN __ducklake_metadata_lake.ducklake_data_file f USING (data_file_id, table_id)
  JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = s.table_id AND t.end_snapshot IS NULL
  JOIN __ducklake_metadata_lake.ducklake_column c ON c.table_id = s.table_id AND c.column_id = s.column_id AND c.end_snapshot IS NULL
  WHERE f.end_snapshot IS NULL AND c.column_name IN ('trade_date', 'session_date')
    AND t.table_name IN ('option_bars', 'option_bars_1m', 'stock_bars_1m', 'option_intraday_daily', 'stock_bars_1h')
  GROUP BY 1),
n AS (
  SELECT 'prices' AS tbl, (SELECT max(trade_date) FROM lake.prices WHERE symbol = 'SPY') AS newest
  UNION ALL SELECT 'index_prices', (SELECT max(trade_date) FROM lake.index_prices)
  UNION ALL SELECT 'treasury_yields', (SELECT max(rate_date) FROM lake.treasury_yields)
  UNION ALL SELECT 'iv_daily', (SELECT max(trade_date) FROM lake.iv_daily)
  UNION ALL SELECT 'options_eod', (SELECT max(session_date) FROM lake.options_eod)
  UNION ALL SELECT 'corporate_events (derived_at)', (SELECT max(derived_at)::DATE FROM lake.corporate_events)
  UNION ALL SELECT table_name, newest FROM fmax)
SELECT tbl, newest, last_final,
       (SELECT count(*) FROM lake.sessions s WHERE s.trade_date > n.newest AND s.trade_date <= last_final) AS sessions_behind
FROM n, lf ORDER BY sessions_behind DESC, tbl
```

Run: `$L -f $Q/freshness.sql`

sessions_behind above 1 on a daily table (2 for treasury_yields) means its schedule stopped. 2026-11-29: treasury_yields and the two minute summaries 14 behind, the rest 0-1.

## 13. Storage: bytes, rows, files per table

```sql
-- Live bytes, rows and file count per table (catalog only: no data read). Many small files = needs compaction.
SELECT CASE WHEN s.schema_name = 'main' THEN t.table_name ELSE s.schema_name || '.' || t.table_name END AS tbl,
       count(*) AS files, sum(f.record_count) AS rows, round(sum(f.file_size_bytes) / 1e9, 2) AS gb,
       count(*) FILTER (WHERE f.file_size_bytes < 8e6) AS files_under_8mb
FROM __ducklake_metadata_lake.ducklake_data_file f
JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = f.table_id AND t.end_snapshot IS NULL
JOIN __ducklake_metadata_lake.ducklake_schema s ON s.schema_id = t.schema_id AND s.end_snapshot IS NULL
WHERE f.end_snapshot IS NULL
GROUP BY 1 ORDER BY gb DESC
```

Run: `$L -f $Q/storage.sql --limit 60`

Catalog only. 2026-11-29: option_bars_1m 22.4 GB / 1.72B rows, stock_bars_1m 20.5 GB, financial_facts 739 of 747 files under 8 MB (compaction due).

## 14. NVDA split canary (is prices_adjusted healthy?)

```sql
-- NVDA 10:1 split canary (2024-06-10): close_adj on 2024-06-07 must be close / 10 (split_factor 0.1). Anything else
-- means prices_adjusted lost its factors (corporate_events empty or a bad view sync): stop and report.
SELECT trade_date, close, close_adj, split_factor,
       CASE WHEN abs(close_adj - close / 10) < 0.01 THEN 'OK' ELSE 'ADJUSTMENT BROKEN' END AS verdict
FROM lake.prices_adjusted WHERE symbol = 'NVDA' AND trade_date = DATE '2024-06-07'
```

Run: `$L -f $Q/canary.sql`

OK: close 1208.88, close_adj 120.888, split_factor 0.1.

## 15. SPX / VIX levels and regime

```sql
-- SPX and VIX levels: silver.index_prices (SPY is the ETF in prices; SPX is not there), or market_regime_daily for the
-- derived columns. XSP = SPX / 10.
SELECT trade_date, spx, vix, vix3m, vix_term, vix_contango, round(spx_rv20, 4) AS spx_rv20, round(spx_drawdown, 4) AS dd
FROM lake.market_regime_daily WHERE trade_date >= ? ORDER BY trade_date
```

Run: `$L -f $Q/regime.sql --params '["2026-11-18"]'`

2026-11-25: SPX 7182.78, VIX 28.29, VIX/VIX3M 1.076 (backwardation).

## 16. IV rank for a list of tickers

```sql
-- IV rank / percentile on the newest session for a list of tickers (bound as a list, never pasted into the SQL).
-- Trust a rank only with obs_252 >= ~200: thin names have rows on a fraction of sessions.
SELECT ticker, trade_date, round(iv30, 3) AS iv30, round(iv_rank_252, 2) AS rank_252, round(iv_pct_252, 2) AS pct_252, obs_252
FROM lake.iv_rank_daily
WHERE ticker IN (SELECT unnest(?::VARCHAR[])) AND trade_date = (SELECT max(trade_date) FROM lake.iv_daily)
ORDER BY rank_252 DESC
```

Run: `$L -f $Q/ivrank.sql --params '[["SPY","QQQ","AAPL","MSFT","NVDA","SPX"]]'`

2026-11-25: NVDA iv30 0.70, rank 0.83; SPY 0.232, rank 0.64.

## 17. News for a ticker

```sql
-- Headlines for a ticker, renames joined (FB news counts under META via current_symbol). session_date is the session
-- a headline can first be traded on (after the close -> next session). For daily counts read news_mentions_daily.
SELECT session_date, created_at, symbol, left(headline, 90) AS headline, source
FROM lake.news_symbols
WHERE current_symbol = ? AND created_at >= ?::TIMESTAMPTZ
ORDER BY created_at DESC LIMIT 20
```

Run: `$L -f $Q/news.sql --params '["MSFT","2026-11-20"]' --width 90`

Few MSFT headlines 11-20..11-26: news after ~09:15 ET was thin for 2026-11-08..11-27, only partly refetched (docs/ETL.md §11).

## Option strikes by delta

Use the bundled script rather than SQL (the IV inversion runs in numpy on the SQL-filtered chain):

```bash
D=".venv/bin/python .claude/skills/lake-query/scripts/delta_strikes.py"
$D --symbol MSFT --delta 0.30 --side put --dte 30,60,90
$D --symbol SPX --delta -0.30 --dte 45
$D --symbol AAPL --delta 0.20 --side strangle --dte 30,45 --dollar-premium
$D --symbol SPX --delta 0.30 --side put --dte 21,45 --monthly     # third-Friday expiries only
```

Results on 2026-11-25 (spot MSFT 489.93, SPX 7182.78, AAPL 355.58):

| Ask | Pick | IV | delta |
|---|---|---|---|
| MSFT 30-delta put, 30/60/90 DTE | 465P 2026-12-24 (29 d) / 460P 2027-01-15 (51 d) / 455P 2027-02-19 (86 d) | 0.38-0.39 | -0.29 / -0.29 / -0.30 |
| SPX 30-delta put, 45 DTE | 6900P 2027-01-08 (44 d), 124.38 | 0.256 | -0.295 |
| AAPL 20-delta strangle, 30 DTE | 335P 3.60 + 375C 2.33 = $593 a pair, breakevens 329.07 / 380.93 | 0.29 / 0.21 | -0.21 / +0.20 |
