# Debugging guide: detectors, gold tables, scheduled runs and the platform

This guide is for agents verifying or debugging the features listed below.

**Read this when** you verify or debug a detector, gold table, check, scheduled run or platform piece listed below.
[`docs/ETL.md`](ETL.md) is the full reference for tables and checks. This file covers only how to verify and debug.

**Update this when** you add or change a detector, gold table, check or scheduled step: add or fix its section, re-run
its Check read-only and re-date its Expected figures. Keep section numbers stable (others link `DEBUGGING.md §N`); add
a new section as `§Na` rather than renumbering.

### Section layout

Each feature section uses the same `####` headings:

| Heading | What it holds |
|---|---|
| Purpose | What the feature is for. |
| Code | Where it lives, by symbol name (search for it). |
| Invariant | What must always be true. |
| Check | A read-only command or query that tests the invariant. |
| Expected | What a healthy result looks like. |
| Failure signatures → cause | What a wrong result means and where to look. |

For Code: files are in the `stock_lake/` package:

- `stock_lake/core/`: `lake.py`, `contracts.py`, `lake_views.py`, `lake_docs.py`, `sqlparts.py`, `gold_build.py`. The
  generic machinery they re-export, such as `Lake`, the release gate and `gold_build.replace`, lives in `lakekit/`.
- `stock_lake/ingest/`: `collectors.py`, `pipeline.py`, `bulk.py`, `coverage.py` (handlers in `ingest/sources/`).
- `stock_lake/gold/`: the gold modules.
- `stock_lake/ops/`: `scripts/*.py`.
- `stock_lake/dashboard/`: `duckpond*.py`.
- `stock_lake/orchestration/`: the Dagster jobs.

The root and `scripts/` copies are alias shims. Commands still work as written (`scripts/check_data.py ...`), or as
`lake check ...`.

### Contents

| § | Section |
|---|---|
| 0 | [Ground rules](#0-ground-rules) |
| 1 | [`data_issues` lifecycle](#1-data_issues-lifecycle) |
| 2 | [`source_conflict`: Yahoo cash rounding tolerance](#2-source_conflict-yahoo-cash-rounding-tolerance) |
| 3 | [`unexplained_jump`: noise filters](#3-unexplained_jump-noise-filters) |
| 3a | [`placeholder_run`: zero-volume placeholder runs left out of `silver.prices`](#3a-placeholder_run-zero-volume-placeholder-runs-left-out-of-silverprices) |
| 4 | [`split_no_prices`: only inside the priced span](#4-split_no_prices-only-inside-the-priced-span) |
| 5 | [Survivorship seeding: `NEEDS_OWN_PRICES`](#5-survivorship-seeding-needs_own_prices) |
| 6 | [MCP server output (DuckDB agent mode)](#6-mcp-server-output-duckdb-agent-mode) |
| 7 | [`eps_quarterly`: one derived Q4 per fiscal year end](#7-eps_quarterly-one-derived-q4-per-fiscal-year-end) |
| 8 | [Known open defects](#8-known-open-defects) |
| 9 | [`index_prices`: VIX family and equity index levels (Yahoo)](#9-index_prices-vix-family-and-equity-index-levels-yahoo) |
| 10 | [`macro_events`: FOMC, CPI and NFP dates (official sources)](#10-macro_events-fomc-cpi-and-nfp-dates-official-sources) |
| 11 | [Regime gold: `market_regime_daily`, `macro_calendar_daily`, `iv_daily` / `iv_rank_daily`](#11-regime-gold-market_regime_daily-macro_calendar_daily-iv_daily--iv_rank_daily) |
| 12 | [`news_symbols`: news per ticker, session and current symbol](#12-news_symbols-news-per-ticker-session-and-current-symbol) |
| 13 | [`rates_daily` and `fund_profiles`: rates per session, fund fees](#13-rates_daily-and-fund_profiles-rates-per-session-fund-fees) |
| 14 | [Incremental activity gold: `insider_activity`, `analyst_actions`, `news_mentions_daily`](#14-incremental-activity-gold-insider_activity-analyst_actions-news_mentions_daily) |
| 15 | [Market history gold: `market_breadth_daily`, `spy_skew_daily`, `implied_correlation_daily`, `option_volume_daily`](#15-market-history-gold-market_breadth_daily-spy_skew_daily-implied_correlation_daily-option_volume_daily) |
| 16 | [duckpond dashboard pages (`/`, `/lake`, `/api`, `/stack`)](#16-duckpond-dashboard-pages--lake-api-stack) |
| 17 | [`option_split_successors`: option contracts across splits](#17-option_split_successors-option-contracts-across-splits) |
| 18 | [Minute bars: `option_bars_1m`, `stock_bars_1m`](#18-minute-bars-option_bars_1m-stock_bars_1m) |
| 19 | [`cik_lineage` and `ticker_segments`: issuer identity over time](#19-cik_lineage-and-ticker_segments-issuer-identity-over-time) |
| 20 | [Minute summaries: `option_intraday_daily`, `stock_bars_1h`](#20-minute-summaries-option_intraday_daily-stock_bars_1h) |
| 21 | [Freshness checks: `contracts.FRESHNESS`](#21-freshness-checks-contractsfreshness) |
| 22 | [`option_bars_clean`: one row per contract and session](#22-option_bars_clean-one-row-per-contract-and-session) |
| 23 | [`option_greeks_daily`: per-contract IV and greeks](#23-option_greeks_daily-per-contract-iv-and-greeks) |
| 23a | [`holdings_option_candidates`: covered-call / short-put screener on the holdings](#23a-holdings_option_candidates-covered-call--short-put-screener-on-the-holdings) |
| 24 | [`ticker_history.py`: historical ticker → issuer CIK](#24-ticker_historypy-historical-ticker--issuer-cik) |
| 25 | [Platform: release gate, Dagster runs, SQL and catalog traps](#25-platform-release-gate-dagster-runs-sql-and-catalog-traps) |
| 26 | [Web domain: collector, buffer loader, web gold](#26-web-domain-collector-buffer-loader-web-gold) |

## 0. Ground rules

| Rule | Why |
|---|---|
| Run queries read-only: through the `stock-lake` MCP `query` tool, or `Lake(read_only=True)` after `import collectors`. | Any writable `Lake()` writes data to the shared prod lake, and if its checkout is the deployed release it also syncs views (§25.1). |
| Never start a writer (worker, `derive.py`, `build_gold.py`, `maintain_lake.py`) inside `.claude/worktrees/*`. | `load_dotenv()` walks up the tree to the main checkout's `.env`, so it attaches prod and writes the worktree's data there. The release gate keeps its views off prod (`N views differ`, §25.1), but not its rows. |
| Never run a Python script that skips `import collectors`. | Without `.env`, `Lake()` silently creates an empty local lake, and every check reads "no data". |
| Read silver (`lake.silver.*`) or gold, never bronze, when judging data quality. | Bronze holds data as received, and the rules are applied in silver. |
| Fix a wrong corporate event with `overrides/corporate_events.csv`, then `lake derive`. Never edit gold tables directly. | `data_issues` and `corporate_events` are rebuilt on every derive. |
| After `import lake, contracts, lake_docs, lake_views, sqlparts` fails, fix it before doing anything else. | Every writer and every Dagster run imports them; `lake deploy` (run by `ship.sh sync-main` and `deploy/release.sh`) renders them into prod's views (§25.1). |
| Test and pull data by reading prod READ_ONLY; never keep or commit a local copy of lake data. Derived history a consumer needs (the backtester, the Optlab Market page) becomes a gold table built incrementally by `derive.py`, with an arrival-time watermark for late-arriving data ([`docs/ETL.md`](ETL.md) §2 "Derived history for consumers"). | One computation every tool can read; the user's decision on 2026-11-09. |

### Tools

| Tool | Command | Use for |
|---|---|---|
| Lake checks | `lake check --quick [--summary]` (= `scripts/check_data.py`) | Pass/fail on every contracts rule, LAKE_CHECKS, MINUTE_CHECKS and FRESHNESS check (a scheduled table that stopped refreshing, §21). Read-only. Exit 1 means an error-severity failure. Each run writes `data/check_data_last.json` (§21, heartbeat). |
| Gold rebuild | `lake derive [--only T]` (= `scripts/derive.py`) | Re-runs issue detection and the gold steps. It writes to prod, so run it only on purpose. |
| Gold rollback | `lake rollback --table T --list`, then `--to-snapshot N` | Restore one derived table from a snapshot of the last 72 h. Dry run (counts, row diff) unless `--apply`, which writes prod. |
| Release state | `lake deploy --dry-run [--domain web]` | Deployed vs this checkout's content hash, views and comments that differ (§25.1). Read-only. |
| Scheduled runs | Dagster UI (127.0.0.1:3070, tailnet :13070), `scripts/status.py`, `stock_lake/ops/dagster_state.py` | Active runs, schedules, run containers (§0 "Processes and logs"). |
| Dashboard | `duckpond.py` on `:8765`, page `/issues` | Open issues by type and severity, and quarantine counts (`quarantine_summary`). |
| Ad-hoc SQL | MCP `stock-lake` → `query`, or `.claude/skills/lake-query/scripts/lakecli.py` | Every query in this file. |

### Processes and logs

Every scheduled job runs on Dagster since 2026-12-04 (the crontab has no active lines); the `scripts/<job>.sh` files are
the manual fallback (`FORCE=1`, [`docs/OPERATIONS.md`](OPERATIONS.md) "Scheduled jobs") until the removal pass
(ROADMAP). Both write the same log, so a check reads the same lines either way.

| What | Where to look |
|---|---|
| A job's steps and exit codes | `data/logs/<job>.log`: `morning`, `option_snapshots`, `nightly`, `weekly` (Dagster `run_step` or the fallback script, same `== <ts> <step> exit N` markers); `maintain_loop.log` (Dagster `maintain_small` / `maintain_full` and `lake_size_guard`), `web.log` / `maintain_web.log` (web jobs), `backfill.log`, `worker-*.log` (Dagster `backfill` drains). |
| The full output of one Dagster step | Dagster UI → the run → the step's stdout/stderr tab; on disk `data/dagster/compute_logs/` (container path `/app/data/dagster/compute_logs`). The event log holds only start, exit and the last 40 lines of a failure. |
| Whether a job is running now | Dagster: UI "Runs", `.venv/bin/python stock_lake/ops/dagster_state.py [--busy]`, `docker ps --filter label=dagster/run_id` (one container per run, labels `dagster/run_id`, `dagster/job_name`; it exits when its work drains). A manual fallback script: `pgrep -af 'scripts/(morning|nightly|weekly|option_snapshots)\.sh'`. `scripts/status.py` and duckpond's cron card and `/stack` show both (a process in a run container shows as `dagster:<job>`). |
| A run's DuckDB spill | `data/scratch/<run_id>/<step>/`, removed when the step ends; capped by `DUCKDB_MAX_TEMP` (default 8GB). A leftover folder = a killed run. |
| Derive output | Inside the log of the job that ran it (`morning.log`, `weekly.log`, `nightly.log` for the minute gold); `data/logs/derive.log` only for the hourly derive `backfill.py` starts. New issues also go to `data/logs/issues.log`. |
| A manual long-running process | `data/logs/<name>.log` under nohup (`minute_bars.log`, `backfill.log`, `duckpond.log`). |

Old run containers are removed by `prune_run_containers` (hourly, exited over 24 h ago), so read a failed run's
container logs within a day; the compute logs and `data/logs` stay.

## 1. `data_issues` lifecycle

![The Pond Inspector (/issues)](screenshots/duckpond-issues.png)

#### Purpose

Gold-layer data-quality findings shown on the `/issues` page.

#### Code

- `resolve_events.py`: `ISSUES_SQL` holds the detectors.
- `resolve_events.py`: `merge_issues()`, the merge with the previous run.

#### Invariant

- Each `derive.py` run re-detects every issue.
- An issue that is no longer detected gets `status = 'resolved'` and a `resolved_at`.
- An issue that is still detected keeps its `first_seen` and gets a new `last_seen`.
- New issues are also appended to `data/logs/issues.log`.

#### Schema

| Table | Columns |
|---|---|
| `data_issues` | `issue_id, issue_type, severity, symbol, event_date, table_name, details (JSON text), suggested_override, status, first_seen, last_seen, resolved_at`. |

#### Check

```sql
SELECT issue_type, severity, status, count(*) AS n
FROM lake.data_issues GROUP BY ALL ORDER BY status, n DESC;
```

#### Expected (baseline 2026-11-08)

- Open errors: 0.
- Open warnings: about 14,800 (down from 31,362 before the fixes in sections 2–4).
- `source_conflict` keeps rising slowly while the Yahoo dividends reload runs. This is expected.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Every issue was `resolved` at one timestamp, with nothing open | Derive ran against empty inputs (check the derive step in `morning.log`, and whether `import collectors` happened). |
| One `issue_type` suddenly jumps by thousands | A detector's input view changed. Diff `lake_views.py`, `contracts.py` and `resolve_events.py` with git. |
| `last_seen` older than the last weekday morning run | Derive didn't run or failed: check for a `derive exit N` line (N ≠ 0) in `data/logs/morning.log` (or the `morning` run in Dagster). Derive runs in `morning` and `weekly`, and hourly only while `backfill.py` runs (`data/logs/derive.log`). |

### `quarantine_summary`: rule counts without scanning `silver.quarantine`

#### Code

`scripts/derive.py` `quarantine_summary()` writes `temp.contract_counts` (`resolve_events.contract_counts`, built by
`detect_issues`) right before `merge_issues`; `duckpond_issues.py` and `check_data.py` read it.

#### Invariant

- Its rows with `rows > 0` are the open `bronze_excluded` (`action = 'reject'`) and `contract_flag` rows of
  `data_issues` from the same run (same `table_name`, `details->>'rule'`, `details->>'rows'`), and `derived_at` = that
  run's `data_issues.last_seen`, give or take seconds.
- Its bronze reject counts equal a `silver.quarantine` count for that table. `option_bars`, `financial_facts`,
  `option_bars_1m` and `stock_bars_1m` are never in it (`CONTRACT_SKIP`; check_data counts their rules, the minute
  tables on sampled sessions).

#### Check

```sql
SELECT coalesce(s.table_name, d.table_name) AS t, coalesce(s.rule, d.rule) AS rule, s.rows, d.rows AS issue_rows
FROM (SELECT * FROM lake.quarantine_summary WHERE rows > 0) s
FULL JOIN (SELECT table_name, details->>'rule' AS rule, (details->>'rows')::BIGINT AS rows FROM lake.data_issues
           WHERE issue_type IN ('bronze_excluded', 'contract_flag') AND status = 'open') d USING (table_name, rule)
WHERE s.rows IS DISTINCT FROM d.rows;
-- drill-down for one table (cheap: the filter prunes the other tables' scans)
SELECT rule, count(*) FROM lake.silver.quarantine WHERE table_name = 'insider_transactions' GROUP BY 1;
```

#### Expected (2026-11-28)

The first query returns 0 rows. 21 rules with rows (8 reject, 13 flag), e.g.
`insider_transactions.transaction_date_impossible` 662, `sec_filings.filing_date_impossible` 14,
`news.created_at_out_of_range` 9, `index_prices.not_a_session` 3, `silver.events_yfinance.cash_amount_invalid` 7; the
view gives the same bronze counts.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Empty table | No `derive.py` run since the deploy (`/issues` and `check_data.py` fall back to the view), or every run logged `quarantine_summary: no contract counts` / `quarantine_summary failed`. |
| A table missing that has rules | Its rule SQL failed to bind that run (`contract_counts: <table> skipped` in the derive output, §0). |
| `derived_at` older than `data_issues.last_seen` | The write failed (logged; derive goes on). |

## 2. `source_conflict`: Yahoo cash rounding tolerance

#### Purpose

Alpaca and Yahoo dividend amounts count as agreeing when they are within 2%, or, for cash, within $0.0005. Yahoo rounds
most cash amounts to 3 decimals (AFIF 0.0008 arrives as 0.001), which is more than 2% on small payouts.

#### Code

- `resolve_events.py`: `YAHOO_CASH_ROUNDING = 0.0005`.
- `resolve_events.py`: the `within_2pct` expression in `pairs0`, inside the `merged` step.
- `resolve_events.py`: `.replace('{YAHOO_CASH_ROUNDING}', ...)`. The `merged` SQL is not an f-string, so the constant
  has to be substituted by this `.replace` chain.

#### Invariant

No open `source_conflict` on a cash event where the two values differ by $0.0005 or less.

#### Check

Look at what remains. The `details` JSON carries both values.

```sql
SELECT symbol, event_date, details FROM lake.data_issues
WHERE issue_type = 'source_conflict' AND status = 'open'
ORDER BY random() LIMIT 20;
```

#### Expected

What remains falls into these known families. None of them is a rounding difference.

| Family | How to recognize it |
|---|---|
| Foreign stocks whose Alpaca row lacks the `foreign` flag | Net of withholding vs gross. |
| Funds whose Yahoo dividend includes the capital gain distribution | Yahoo's value is larger. |
| Whole-number multiples (about 569, not investigated by user decision) | One value is k× the other. |

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Pairs differing by about 0.0005 or less are still flagged | The `.replace` substitution was lost, or the SQL still contains a literal `{YAHOO_CASH_ROUNDING}`. A literal would fail to parse, and derive would error. |
| A derive error mentioning `YAHOO_CASH_ROUNDING` | Someone turned `merged` into an f-string, or removed the `.replace`. |

## 3. `unexplained_jump`: noise filters

#### Purpose

Flag daily moves of more than 45% that no corporate event explains, without flagging instruments that routinely move
that much.

#### Code

- `resolve_events.py`: `WARRANT_RIGHT_NAME`, the regex `warrant|\bwts?\b|\brights?\b` matched against the lowercase
  security name.
- `resolve_events.py` `ISSUES_SQL`: CTEs `px_span`, `adr` (symbols with any Alpaca cash event flagged `foreign`) and
  `wr` (warrants and rights, read from `lake.silver.securities`, which is the `securities` key in `SOURCES`).
- `resolve_events.py` `ISSUES_SQL`, the `unexplained_jump` arm: the filter. `adj_ret` must select `p.prev_close` for it
  to work.

#### Invariant

A move counts only if one of these holds:
- the symbol is an ADR;
- the symbol is not a warrant or right, and either the previous close is at least $1 or the move is +90% or more (the
  size of a 1:2 reverse split).

#### Deliberately not excluded

- Units. The pattern matched REIT/LP units and "Unit Corp".
- Sub-$1 moves of +90% or more. They may be missed reverse splits.

#### Check

A warrant or right that is not an ADR should never be flagged.

```sql
SELECT count(*) FROM lake.data_issues d
JOIN lake.silver.securities s USING (symbol)
WHERE d.issue_type = 'unexplained_jump' AND d.status = 'open'
  AND regexp_matches(lower(s.name), 'warrant|\bwts?\b|\brights?\b');
```

#### Expected

0, or only ADR symbols.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Warrants or rights show up | The `wr` CTE is empty. Check that `lake.silver.securities` has names and that `SOURCES['securities']` still exists. |
| Penny-stock noise (-50% / +60% on a $0.20 stock) shows up | The `prev_close` filter isn't applied. Check that `adj_ret` still selects `prev_close`. |
| An ADR one-day jump shows up as `unexplained_jump` | `adr` is empty. Alpaca's `foreign` flag is missing in `silver.events_alpaca.flags`. The ADR path uses the issue type `adr_ratio_change` instead. |

## 3a. `placeholder_run`: zero-volume placeholder runs left out of `silver.prices`

#### Purpose

Alpaca returns a flat bar (volume 0, OHLC = the last traded close) for each session a symbol is halted, delisted or
dormant. Long runs of them made fake flat stretches and, when a new security later used the ticker, a fake jump
(CORZ: $0.0751 for 265 sessions of its bankruptcy, then $3.44: +4,481% on 2024-01-24). Silver drops every run of 20+
such bars on consecutive sessions; bronze keeps them.

#### Code

- `stock_lake/core/contracts.py`: `PLACEHOLDER_RUN`, `CONTEXT['prices']` (the `zero_volume_run` window over the
  `volume = 0` rows only, sessions numbered from bronze `trading_calendar`), rule `placeholder_run`; flag
  `volume_zero` keeps reporting the shorter runs.
- `lakekit/contracts.py`: `Context`, `Silver.source_sql` (bronze rows outside the subset `UNION ALL BY NAME` the
  subset with its context columns), `Silver.silver_sql` (`* EXCLUDE` the context columns).
- Downstream gap handling: `sqlparts.SEGMENT_GAP_DAYS` (60) in `ticker_segments` and `prices_adjusted.return_tr`
  (NULL on the first bar after a longer gap).
- `stock_lake/ops/check_data.py` `_by_rowid`: a context table is read through a subquery (no rowid).

#### Invariant

- `silver.prices` has no zero-volume bar inside a run of 20+ consecutive sessions; it has every traded bar
  (`volume <> 0`) that breaks no other rule.
- `silver.quarantine` rows with `rule = 'placeholder_run'` = bronze bars in those runs; every one has volume 0.
- `prices_adjusted.return_tr` is NULL where the previous bar is more than 60 days earlier.
- A filter on `symbol` reaches the `prices` scan (EXPLAIN shows `Filters: symbol = ...` on both union arms).

#### Check

```sql
-- runs of 20+ placeholder bars in bronze (should equal the quarantined rows), longest first
WITH z AS (
  SELECT p.symbol, p.trade_date, c.n - row_number() OVER (PARTITION BY p.symbol ORDER BY p.trade_date) AS island
  FROM lake.prices p JOIN (SELECT trade_date, row_number() OVER (ORDER BY trade_date) AS n
                           FROM lake.trading_calendar) c USING (trade_date)
  WHERE p.volume = 0),
r AS (SELECT symbol, island, count(*) AS len, min(trade_date) AS a, max(trade_date) AS b FROM z GROUP BY ALL)
SELECT count(*) FILTER (WHERE len >= 20) AS runs, count(DISTINCT symbol) FILTER (WHERE len >= 20) AS symbols,
       sum(len) FILTER (WHERE len >= 20) AS bars, max(len) AS longest FROM r;
SELECT count(*) FROM lake.silver.quarantine WHERE table_name = 'prices' AND rule = 'placeholder_run';
SELECT trade_date, close, volume, return_tr FROM lake.prices_adjusted
WHERE symbol = 'CORZ' AND trade_date BETWEEN '2022-12-28' AND '2024-01-26' ORDER BY 1;
```

#### Expected

Computed read-only against prod 2026-12-07 with the new silver SQL (before `lake deploy`):

- 3,377 runs, 1,697 symbols, 482,040 bars (none traded), longest 2,142 (ARMH); quarantine `placeholder_run`
  482,040. `silver.prices` 25,681,111 → 25,199,071 rows; zero-volume bars left in silver 893,680 (runs of 1-19).
- CORZ: 2022-12-28, 12-29, 12-30, then 2024-01-24 with `return_tr` NULL (was +44.81 on 2024-01-24 after 265 flat
  bars).
- `prices_adjusted`: `suspect_jump` 30,907 → 30,410; `return_tr` NULL 18,980 → 20,187 (one per segment start).
- `ticker_segments`: 19,266 → 20,187 segments; symbols with 2+ segments 285 → 910 (most SPAC units and ETFs that
  trade a few weeks a year; S&P names now cut at the reuse: DOW, SE, ADT, DNB, EMC, CA, LLL, STR).
- Bars per session in `silver.prices`: 2018-06-01 7,671 → 7,477; 2023-06-01 10,485 → 10,305; 2026-12-01
  13,303 → 13,216.
- Timing: one symbol 0.03 s (unchanged), one session across all symbols 0.1 → 0.3 s, a full count 0.16 → 0.37 s.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Quarantine `placeholder_run` count 0 while bronze has long runs | `trading_calendar` is empty or misses the run's dates (`zero_volume_run` NULL: the rule fails open). Check `lake.trading_calendar` row count and range. |
| A real thin name loses bars | It had 20+ sessions in a row with no trades; that is the rule. Raise `PLACEHOLDER_RUN` only with a new measurement (ETL.md §2). |
| `silver.prices` by symbol slow (> 0.5 s) | The symbol filter stopped reaching the scan (EXPLAIN): a window in `CONTEXT['prices']` partitions by something without `symbol`. |
| A held position or return series stops for months, then resumes | A dropped run left a gap; past 60 days it is a new `ticker_segments` segment and `return_tr` starts NULL. Read `ticker_segments` before chaining. |

## 4. `split_no_prices`: only inside the priced span

#### Purpose

Info-level flag for a split whose ex-date falls inside the symbol's price history, yet no price bar sits on it. Splits
before the first bar or after the last bar are normal and are not flagged.

#### Code

The `split_no_prices` arm of `resolve_events.ISSUES_SQL`, which uses the `px_span` CTE (first and last bar per symbol).

#### Invariant

Every open `split_no_prices` has `event_date` between that symbol's first and last price bar.

#### Check

```sql
WITH span AS (SELECT symbol, min(trade_date) AS first_bar, max(trade_date) AS last_bar
              FROM lake.silver.prices GROUP BY 1)
SELECT count(*) FROM lake.data_issues d LEFT JOIN span s USING (symbol)
WHERE d.issue_type = 'split_no_prices' AND d.status = 'open'
  AND (s.symbol IS NULL OR d.event_date NOT BETWEEN s.first_bar AND s.last_bar);
```

#### Expected

0.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| A non-zero count | The `EXISTS (... px_span ...)` clause was removed, or `px` no longer reads the same price source as `silver.prices`. |

## 5. Survivorship seeding: `NEEDS_OWN_PRICES`

#### Purpose

Decide which unpriced symbols in `lake.security_master` need their own price history. Two consumers share one predicate,
so their counts always agree.

#### Code

- `contracts.py`: the `NEEDS_OWN_PRICES` SQL fragment, written against alias `m` (`lake.security_master`).
- `contracts.py`: the LAKE_CHECKS rule "option_bars: underlying with no rows in prices" (warn).
- `scripts/seed_delisted_prices.py`: `UNPRICED` queues Alpaca `prices` jobs for those symbols.

#### Rule

A symbol with `price_days = 0` needs its own prices when any of these holds:

| Condition | Meaning | Example |
|---|---|---|
| `renamed_to IS NULL` | Never renamed: its history can only be under this ticker. | Delisted names |
| `renamed_to` has no prices either | The rename target is unpriced too. | VTNR → VTNRQ |
| `option_bars` exist for `option_root` more than 30 days after `renamed_on` | Another company reused the ticker after the rename (ticker reuse). | CTRA |

Otherwise Alpaca files the history under the new ticker, which is already priced, and the symbol is skipped.

#### Check

```bash
.venv/bin/python scripts/seed_delisted_prices.py --dry-run   # prints the unpriced count, by Alpaca status
.venv/bin/python scripts/check_data.py --quick               # the "underlying with no rows in prices" line
```

```sql
SELECT count(*) FROM lake.security_master m
WHERE option_bar_count > 0 AND price_days = 0 AND (m.renamed_to IS NULL
  OR NOT EXISTS (SELECT 1 FROM lake.security_master n WHERE n.symbol = m.renamed_to AND n.price_days > 0)
  OR EXISTS (SELECT 1 FROM lake.silver.option_bars o
             WHERE o.underlying = m.option_root AND o.trade_date > m.renamed_on + 30));
```

#### Expected

- The count was 181 on 2026-11-08 (down from 421 before the predicate). It falls as the queued `prices` jobs complete.
- Symbols Alpaca has no bars for stay in the list. Their coverage window is still recorded, so re-seeding is a no-op.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| The seed count and the check count differ | One consumer stopped importing `NEEDS_OWN_PRICES`. Keep a single definition. |
| The count doesn't fall after a worker run | The jobs are failing or deferred. Run `lake status` and check the `prices` stage in `data/jobs.sqlite`. |
| A seeded window ends on a weekend | Known (§8): `coverage.last_final_session()` is not calendar-aware. Harmless. |

## 6. MCP server output (DuckDB agent mode)

#### Purpose

`mcp_lake.py` formats results the way the DuckDB 2.0 CLI's agent mode does
(https://duckdb.org/docs/2.0/clients/cli/agent_mode). The Python client has no agent mode, so the server reproduces the
format itself.

#### Code

`stock_lake/mcp_lake.py` (root `mcp_lake.py` is a shim):
- constants: `MAX_ROWS = 1000`, `MAX_BYTES = 10000`, `MAX_CELL = 500`, `READ_CAP = 1_000_000`, `TIMEOUT_S = 120`; DuckDB
  `memory_limit` 2GB (`DUCKDB_MEMORY_LIMIT` default: each Claude session runs its own server, so a big scan fails with
  an out-of-memory error instead of crowding the box; aggregate and filter by date);
- functions: `table_text`, `cell`, `error`, `db_error`.

#### Contract

| Case | Output |
|---|---|
| Result within 1,000 rows and 10,000 bytes | A whole Markdown table, then `N rows`. |
| Bigger result | The first and last rows within the byte budget, a `| … |` row between them, then `N rows, showing the first a and last b; …`. |
| More than 1,000,000 rows | Head only, then `more than 1,000,000 rows (stopped reading)`. |
| A cell longer than 500 characters | Cut, with `…` appended. NULL shows as `NULL`, `|` is escaped as `\|`, and newlines become spaces. |
| Any error | JSON `{"error_type": "...", "message": "..."}`. |

The error types:

| `error_type` | When |
|---|---|
| DuckDB's own type (`Parser Error`, `Binder Error`, …) | DuckDB rejected the query. |
| `Invalid Input Error` | Not exactly one statement. |
| `Permission Error` | The statement is not SELECT or EXPLAIN. DESCRIBE, SUMMARIZE and WITH parse as SELECT. |
| `Interrupt Error` | The query ran past 120 s. |

#### Check (direct call, no MCP client needed)

```bash
.venv/bin/python -c "
import mcp_lake as m
print(m.query('SELECT 1 AS a, NULL AS b, \'x|y\' AS c'))
print(m.query('SELECT nope FROM lake.prices'))
print(m.query('DELETE FROM lake.prices'))
print(m.query(\"SELECT * FROM lake.prices WHERE symbol = 'SPY'\")[-200:])"
```

#### Expected

- The first query returns a table with `NULL` and `x\|y`, and the footer `1 row`.
- The second returns JSON with `Binder Error`. The message must not repeat the type.
- The third returns JSON with `Permission Error`.
- The fourth ends with a footer showing the first and last rows of about 2,700.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| An MCP client still says "capped at 50 rows" | The client holds the old server process. Run `/mcp reconnect stock-lake` (exact name, no trailing punctuation). |
| A message reads `Parser Error: Parser Error: …` | `db_error` was bypassed and `str(exc)` was used directly. |
| A full-table query hangs | `READ_CAP` handling was removed. `table_text` must stop fetching at `READ_CAP`. |
| Local files are readable through SQL | The sandbox settings in `db()` were lost. These are `allowed_directories`, `enable_external_access = false` and `lock_configuration = true`. |

## 7. `eps_quarterly`: one derived Q4 per fiscal year end

#### Purpose

Quarterly EPS keyed `(issuer_cik, period_end)`. Q4 is derived as FY − (Q1 + Q2 + Q3).

#### Code

`scripts/derive.py` `EPS_QUARTERLY`, CTE `q4`, in this order:

| Step | SQL |
|---|---|
| 1 | `GROUP BY fy.issuer_cik, fy.period_start, fy.period_end` |
| 2, then | `QUALIFY row_number() OVER (PARTITION BY fy.issuer_cik, fy.period_end ORDER BY any_value(fy.filed_date), fy.period_start) = 1`. |

#### Why the `QUALIFY`

An issuer can report two fiscal-year facts that end on the same date with different starts (a 52/53-week year, 365 vs
371 days, or a restated start). Grouping by `period_start` alone gives one Q4 row per start and duplicate keys, which
`check_data.py` reports as an error; the first-filed fiscal year per `(issuer_cik, period_end)` wins.

#### Invariant

`(issuer_cik, period_end)` is unique.

#### Check

```sql
SELECT count(*) - count(DISTINCT (issuer_cik, period_end)) AS dupes FROM lake.eps_quarterly;
```

#### Expected

0. About 224,300 rows, about 30,800 of them `derived_q4`.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `dupes > 0` with `quarter_source = 'derived_q4'` | The `QUALIFY` in `q4` was removed. |
| `dupes > 0` with `quarter_source = 'reported'` | The `q` CTE lost its own `QUALIFY ... PARTITION BY issuer_cik, period_end`. |

To test a change without writing to prod, run the SQL read-only:
`WITH x AS (<derive.EPS_QUARTERLY>) SELECT count(*), count(DISTINCT (issuer_cik, period_end)) FROM x`.

## 8. Known open defects

| Defect | Signal | Proposed fix | Status |
|---|---|---|---|
| Weekend coverage windows | A `prices` window ends on a Saturday. | Make `last_final_session()` calendar-aware. | Harmless, not scheduled. |

## 9. `index_prices`: VIX family and equity index levels (Yahoo)

#### Purpose

Daily OHLC for VIX, VIX3M, VIX6M, VVIX, VIX9D, SPX (^GSPC), NDX, RUT, SKEW, DJI, OEX and MOVE (^MOVE, Treasury implied vol, from 2002-11-12) from Yahoo, and VIX1Y from
Cboe's daily CSV (`yahoo_symbol` `cboe:VIX1Y`; flat O=H=L=C bars until about 2018-03). SET, the SPX special opening
quotation (AM settlement value of the monthly SPX options), comes from Cboe's `DATE,SET` CSV as flat bars
(`cboe:SET`); `optionsdx_spx_quotes.settlement_value` reads it (§27). It feeds the regime views (§11)
and SPX option backtests ([`backtest/docs/DEBUGGING.md`](../backtest/docs/DEBUGGING.md) §3).

#### Code

- `stock_lake/ingest/sources/indexes.py`: `INDEX_SYMBOLS` (lake symbol → Yahoo symbol), `CBOE_SYMBOLS`,
  `INDEX_START = '2000-01-01'`, `INDEX_FIRST` (each series' first bar).
- `h_index_prices()` (same file): one `Ticker.history` call per Yahoo index, one CSV request per Cboe index. It keeps
  only final sessions (`last_final_session()`) and upserts on `(symbol, trade_date)`. If any one index returns nothing
  over more than 10 days after its first bar, the whole job fails, so it can't leave a silent hole.
- `pipeline.py`: the stage sits in `SOURCES['yfinance']`; `coverage` windows are floored at `INDEX_START`.
- `contracts.py`: rules on `index_prices`.
  - Rejects: `close_missing_or_nonpositive`, `trade_date_out_of_range`, `not_a_session`, `high_below_low`,
    `close_outside_range`.
  - Flags: `ohlc_missing_or_nonpositive`, `open_outside_range`, `volume_negative`, `close_jump_over_25pct` (SPX, NDX and
    RUT only), `session_gap_before`.
- The `morning` Dagster job: `pipeline.py seed index_prices`, then
  `pipeline.py worker --stages index_prices --max-jobs 0`.

#### Invariant

- Silver has one row per `(symbol, trade_date)`, only on NYSE sessions, with close > 0 and close within [low, high].
- Volume is 0 by nature for the VIX family and SKEW, so it is never flagged.

#### Check

```sql
SELECT symbol, count(*) AS n, min(trade_date) AS lo, max(trade_date) AS hi,
       max(close) FILTER (WHERE trade_date = DATE '2020-03-16') AS close_2020_03_16
FROM lake.silver.index_prices GROUP BY 1 ORDER BY 1;
SELECT rule, count(*) FROM lake.silver.quarantine WHERE table_name = 'index_prices' GROUP BY 1;
```

#### Expected (read-only check 2026-12-05, data through 2026-12-03)

- SPX, NDX, RUT, DJI, OEX and VIX: 6,771 silver rows each from 2000-01-03 (VIX: 6,774 in bronze). SKEW: 6,698 from
  2000-01-03.
- VIX3M: 5,129 from 2006-07-17. VVIX: 5,003 and VIX1Y: 5,005 from 2007-01-03. VIX6M: 4,761 from 2008-01-02. VIX9D: 4,004
  from 2011-01-03.
- SET, once loaded (Cboe file of 2026-12-06): 6,651 rows from 2000-01-04 to 2026-12-04, none off the calendar; 121
  sessions missing (116 in 2000-2009, then 2015-03-02, 2018-01-08, 2018-12-03, 2019-07-05, 2020-10-16), so 106 more
  `session_gap_before` flags. SET 2020-01-17 3,326.19, 2020-03-20 2,437.98.
- 2020-03-16 closes: VIX 82.69, SPX 2,386.13, NDX 7,020.38, VIX3M 67.7.
- Quarantine: 5 rows: 3 `not_a_session` (Yahoo VIX bars on the holidays 2026-05-25, 2026-09-07, 2026-11-26) and the
  VIX1Y 2018-12-03 bar (`high_below_low` + `close_outside_range`).
- Flags (`lake.quarantine_summary`, `action = 'flag'`): 79 `session_gap_before`, 1 `open_outside_range`, 0 jumps.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `max(trade_date)` lags the last session by more than 1 | The morning stage didn't run, or Yahoo throttled it. `RateLimited` defers jobs without failing them. Check `data/logs/morning.log` and `lake status`. |
| A job failed with `^XXX (Yahoo): no bars for D1..D2` (or `VIX1Y (Cboe CSV): ...`) | One source came back empty. That's often transient. Re-seed; if it persists, the symbol may have been renamed (check it in a browser). |
| `unexpected Cboe CSV header` | Cboe changed the file layout (VIX1Y: `DATE,OPEN,HIGH,LOW,CLOSE`; SET: `DATE,SET`). |
| No `SET` rows, or SET stops on a date | SET joined `CBOE_SYMBOLS` with the coverage scope bump to `index_prices:v4`: before that, the morning seed found 2000+ covered and never queued its history. Re-seed (`lake seed index_prices`). `contracts.FRESHNESS` watches the table's latest date, not each symbol, so a lagging SET shows only in the Check above. |
| New `not_a_session` rows | Yahoo published a bar on a market holiday again. Silver drops it; no action needed. |
| A `close_jump_over_25pct` flag on SPX, NDX or RUT | Almost certainly a bad Yahoo bar (the worst SPX day since 2000 is −12%). Compare with another source before trusting it. |

## 10. `macro_events`: FOMC, CPI and NFP dates (official sources)

#### Purpose

FOMC decision days, CPI release days and Employment Situation (NFP) release days, 2016 → the latest scheduled date. They
feed `macro_calendar_daily` (§11) and the backtester's event filters.

#### Code

- `overrides/macro_events.csv`, maintained by hand. Columns:
  `event_date, event_type, event_time_et, detail, source_url`. Every row cites the federalreserve.gov or bls.gov page it
  came from.
- `scripts/load_macro_events.py`: `read_csv()` validates dates and types; the last line wins per
  `(event_type, event_date)`. `main()` replaces the whole table in one transaction and refuses to empty it if the CSV
  has no rows. `--dry-run` parses and summarizes without opening the lake. The `morning` job runs it daily.
- `contracts.py`: a malformed `event_time_et` is rejected; a weekend date is flagged.

#### Invariant

- The key `(event_type, event_date)` is unique.
- Types are only `FOMC`, `CPI` and `NFP`.
- Every row has a `source_url` on federalreserve.gov or bls.gov.
- FOMC rows are the decision/statement day, the last day of a two-day meeting.
- Unscheduled actions and notation votes say so in `detail`; `macro_calendar_daily.scheduled` excludes them.

#### Check

```sql
SELECT event_type, count(*) AS n, min(event_date) AS lo, max(event_date) AS hi,
       count(*) FILTER (WHERE source_url NOT LIKE 'https://www.federalreserve.gov/%'
                         AND source_url NOT LIKE 'https://www.bls.gov/%') AS bad_source
FROM lake.silver.macro_events GROUP BY 1 ORDER BY 1;
```

#### Expected (baseline 2026-11-08)

- FOMC 103, CPI 143, NFP 143, from 2016-01-08 to 2027-12-10. `bad_source` is 0.
- FOMC has 8 a year, plus unscheduled actions: 9 in 2019, 13 in 2020, 9 in 2025.
- One weekend row: the Sunday 2020-03-15 emergency FOMC, which is real.
- 2025 has 11 CPI and 11 NFP: the October 2025 releases were never published, because of the shutdown.

#### To update

1. Add rows to the CSV from the official pages (keep `source_url`).
2. Run `.venv/bin/python scripts/load_macro_events.py --dry-run`.
3. Then run it without `--dry-run`.

Future FOMC dates are marked "tentative" in `detail`; confirm them once the Fed publishes the next year's calendar.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| The table is empty or old after a reload | The CSV was missing or unreadable; the loader prints that and leaves the table alone. Check `data/logs/morning.log`. |
| `ValueError: bad event_date on data line N` | Fix that CSV line. |
| The backtester skips every monthly entry under `avoid_events` with `before_expiry` | Expected: CPI lands inside almost every 30-DTE trade. Use an N-session window instead. |

## 11. Regime gold: `market_regime_daily`, `macro_calendar_daily`, `iv_daily` / `iv_rank_daily`

#### Purpose

Per-session features for the backtester's entry rules: VIX level and term structure, SPX trend and realized vol,
sessions to the next macro event, and per-ticker implied volatility and IV rank.

#### Code

- `lake_views.py` `market_regime_daily`: a view over `lake.sessions` (2000 onward) joined to `silver.index_prices`,
  built from window functions. It requires `index_prices`.
- `lake_views.py` `macro_calendar_daily`: a view over `lake.sessions` and `silver.macro_events`. It requires
  `macro_events`.
- `lake_views.py` `iv_rank_daily`: a view over `iv_daily`, computed on read so it never goes stale. It requires
  `iv_daily`.
- `lake.py` `TABLES['iv_daily']`: a gold table, listed in `contracts.DERIVED_TABLES`.
- `scripts/build_iv_daily.py`:
  - `build_universe()`: every optionable root except adjusted and index roots, plus SPX.
  - `SET_SQL` and `chunk_sql()`: one set-based query per contract-range chunk (`CHUNK_BARS` = 12M bars).
  - `write()`: writes a scratch table, then delete and insert in one transaction.
  - `main()`: `--days N` refreshes incrementally; the default is a full rebuild. A full build refuses to write fewer
    than `MIN_FULL_TICKERS` (3,000) tickers or `MIN_FULL_ROWS` (1M) rows.
- The `morning` job: `build_iv_daily.py --days 5`, run after `derive.py`.

#### Method (iv_daily)

1. Per ticker per session, find the expirations bracketing 30 calendar days within 7–90 DTE.
2. Take the listed strike nearest spot (the lower one on a tie) where both the call and the put have a bar close > 0.
   Drop it if it's more than 10% from spot.
3. Compute σ ≈ (call + put) / (0.8 · S · √T), the Brenner–Subrahmanyam approximation.
4. Interpolate the two expirations to 30 days in total variance; when only one expiration qualifies, use its σ.
5. S is the raw close (`prices_adjusted`); for SPX, `silver.index_prices`.

#### Invariant

- `iv_daily` is never partially written. A failed or test build leaves the previous table intact, because the `requires`
  guard only checks empty vs not empty.
- `iv_rank_252` is null while `obs_252` < 60, and `iv_rank_all` is null while `obs_all` < 20.
- Ranks and percentiles are fractions from 0 to 1 in the lake. The backtester's UI shows them as 0–100.
- `market_regime_daily` has one row per session through the latest index date.

#### Check

```sql
SELECT count(DISTINCT ticker) AS tickers, count(*) AS n, min(trade_date) AS lo, max(trade_date) AS hi,
       round(avg((iv_rank_252 IS NOT NULL)::int), 3) AS share_rank_252,
       round(avg((iv_rank_all IS NOT NULL)::int), 3) AS share_rank_all
FROM lake.iv_rank_daily;
SELECT trade_date, vix, vix3m, vix_contango, round(spx_drawdown, 3) AS dd FROM lake.market_regime_daily
WHERE trade_date IN (DATE '2020-03-16', DATE '2020-03-23');
SELECT trade_date, next_fomc, sessions_to_fomc FROM lake.macro_calendar_daily WHERE trade_date = DATE '2022-03-14';
```

#### Expected (baseline 2026-11-08)

- `iv_rank_daily`:
  - 5,633 tickers, 1,317,260 rows, 2024-02-01 → 2026-11-06;
  - `share_rank_252` 0.797 and `share_rank_all` 0.932;
  - SPY `iv_rank_252` from 2024-04-29; SPX IV from 2026-01-30, with `iv_rank_252` from 2026-04-27;
  - 2026-11-06 values: SPY iv30 0.204 (`iv_rank_252` 0.609), AAPL 0.272 (0.603), KO 0.229 (0.748).
- `market_regime_daily`: 6,753 rows. 2020-03-16 has VIX 82.69, VIX3M 67.7 and `vix_contango` false; `spx_drawdown`
  bottoms at −0.339 on 2020-03-23.
- `macro_calendar_daily`: 2,998 rows. On 2022-03-14, `next_fomc` is 2022-03-16 and `sessions_to_fomc` is 2.
- Build times: full build about 25 s (4.2 GB RSS); `--days 5` about 20 s, of which about 14 s is the `security_master`
  root lookup.
- Accuracy: on SPY, the average of exact Black-Scholes call and put IV (1M T-bill r, trailing dividend q) matches the
  approximation within about 0.003: 2024-06-03 gives 0.1175 vs 0.1177; 2025-04-08 at about 46% vol gives 0.4597 vs
  0.4624. A check with r = q = 0 on one leg shows a false "reads low" bias; don't repeat it.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `iv_daily` holds far fewer tickers than ~5,600 | A partial build slipped past the guard (impossible through `main()`, which refuses a full build under 3,000 tickers): roll it back (`lake rollback --table iv_daily`). |
| `max(trade_date)` of `iv_daily` lags `option_bars` | The morning refresh failed: `== <ts> build_iv_daily exit N` in `data/logs/morning.log`. |
| `iv30` above 2 | A thin name, an illiquid straddle print, or a single-expiration row. It affects about 0.6% of rows. Filter on `obs_252` and liquidity rather than trusting extreme values. |
| Columns `iv_rank_all` or `obs_252` are missing | Prod runs an older `lake_views.py` release: `lake deploy --dry-run` shows the deployed hash and the views that differ (§25.1). |
| `market_regime_daily` nulls in `vix3m`, `vvix` or `vix9d` | Before those series begin (2006-07-17, 2007-01-03, 2011-01-03), or a flagged `session_gap_before` day (§9). |
| `macro_calendar_daily.next_fomc` is null near the end | Past the last FOMC date in the CSV (2027-12). Add next year's dates (§10). |

## 12. `news_symbols`: news per ticker, session and current symbol

#### Purpose

One row per (article, tagged ticker) from `silver.news`, with the session the article can first affect (`session_date`)
and the ticker the company uses today (`current_symbol`), so news joins prices without look-ahead and without renames
splitting a company (FB + META, SQ + XYZ).

#### Code

- `lake_views.py` `news_symbols`: a view, computed on read. It requires `news`, `trading_calendar`, `actions`,
  `issuer_ticker_map` and `issuer_links`.
- CTE `a`: `symbols` split on commas, each part trimmed, empty parts dropped, duplicates in one article removed.
- `session_date`: `ASOF LEFT JOIN lake.sessions ON created_at <= close_at`, i.e. the first session whose close (13:00 ET
  on early closes) is at or after the article.
- `current_symbol` (CTEs `th`, `m`): over `lake.ticker_history`, collapsed to one span per (symbol, end). On the
  article's ET date: the span in use gives its `current_symbol` (whole rename chain); after the ticker's last rename
  away, the previous span's `current_symbol` (legacy tag), unless the ticker is in SEC's current ticker map; else the
  tagged symbol.
- `issuer_cik`: `silver.issuer_ticker_map` for `current_symbol`, else `issuer_links`.

#### Invariant

- One row per (`id`, `symbol`); every article with a non-empty `symbols` appears; articles with `symbols = ''` never do.
- `session_date` is never NULL, and `created_at <= sessions.close_at` of `session_date` < `close_at` of the next
  session.
- `current_symbol` is never NULL.
- A decision at a session's close uses only rows with `session_date` ≤ that session.

#### Check

```sql
SELECT count(*) AS n, count(DISTINCT id) AS articles, count(DISTINCT symbol) AS tagged,
       count(DISTINCT current_symbol) AS current, count(*) FILTER (WHERE session_date IS NULL) AS no_session
FROM lake.news_symbols;
SELECT count(*) FROM (SELECT id, symbol FROM lake.news_symbols GROUP BY ALL HAVING count(*) > 1);  -- 0
SELECT symbol, count(*), count(DISTINCT id) FROM lake.news_symbols WHERE current_symbol = 'META' GROUP BY 1;
SELECT symbol, count(*) FROM lake.news_symbols WHERE current_symbol = 'XYZ' GROUP BY 1;
SELECT id, created_at AT TIME ZONE 'America/New_York' AS et, session_date FROM lake.news_symbols
WHERE id IN (62481410, 62481485, 62577354, 49120626, 49120744);
```

#### Expected (baseline 2026-11-08)

- 4,099,345 rows, 2,186,824 articles, 33,255 tagged tickers → 31,841 current; `no_session` 0; duplicate (id, symbol) 0.
  `silver.news` has 101,458 articles with no symbols (market-wide), which are not in the view.
- 339k rows over 2,150 tagged tickers have `current_symbol <> symbol`.
- `current_symbol = 'META'`: FB 10,806 + META 12,320 = 23,126 rows, 23,095 articles (both tags on 31 articles). The 14
  META tags from 2021-06-30 to 2022-01-16 map to METV (the Roundhill ETF then held META). `issuer_cik` 0001326801.
- `current_symbol = 'XYZ'`: SQ 3,742 + XYZ 567.
- Session mapping: 62481410 (2026-10-20 15:59:59 ET) → 2026-10-20; 62481485 (16:01:09 ET, same day) → 2026-10-21;
  62577354 (Saturday 2026-10-24 03:28 ET) → 2026-10-26; early close 49120626 (2025-11-28 12:59:27 ET) → 2025-11-28 and
  49120744 (13:00:31 ET) → 2025-12-01.
- Read-only timings: whole view `count(*)` ~3.5 s; `WHERE current_symbol = 'META'` ~0.6 s for counts, ~3 s for all
  columns; one week by `created_at` ~0.7 s, by `session_date` ~2 s.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| The view is missing | One of its required tables is empty (`sync_views()` held it back), or `lake_views.py` doesn't import. |
| `current_symbol = symbol` everywhere | `ticker_history` returned nothing (`silver.actions` has no `name_changes`). |
| A few dozen rows switch `current_symbol` between runs (CLIN/ALCE → ADIS, BOWX/WE) | `ticker_history` itself is not deterministic where Alpaca recorded two renames for one ticker on one day; fix it there, not here. |
| A C3.ai-style reused ticker maps to the old company | The ticker isn't in SEC's current ticker map (delisted since), so rule (2) reads it as a legacy tag. Known for reuse without a recorded rename too (DOC before 2024-03 is Physicians Realty). |
| One-ticker queries over ~5 s | `news` grew or its files aren't compacted; check the maintenance runs (`data/logs/maintain_loop.log`, §0). Filter on `created_at` to prune files. |

## 13. `rates_daily` and `fund_profiles`: rates per session, fund fees

#### Purpose

`rates_daily` gives every stock session one Treasury curve as fractions, with a short rate that never goes NULL (1M, or
3M before 2001-07-31), so cash interest, margin loans and option pricing read the same rates. `fund_profiles` holds
Yahoo's ETF and mutual-fund fees (expense ratio, loads, turnover, total assets).

#### Code

- `lake_views.py` `rates_daily`: PIVOT of `silver.treasury_yields` (par_nominal) ASOF-joined to `lake.sessions` from
  1990-01-02 to the latest Treasury date. It requires `treasury_yields`.
- `stock_lake/ingest/sources/yahoo.py` `fund_rows` / `h_fund_profiles`; stage `fund_profiles` in `pipeline.py` (yfinance
  source, `STAGE_LAKE_IDS` = active ETF/MUTUALFUND symbols); rule `expense_ratio_out_of_range` (flag) in `contracts.py`.

#### Invariant

- `rates_daily`: one row per session, `short_rate` never NULL, `yield_date <= trade_date` and at most 3 days back.
- `fund_profiles`: `expense_ratio` is a fraction (well under 0.1); stocks have no row.

#### Check

```sql
SELECT count(*), count(short_rate), max(trade_date - yield_date), count(*) FILTER (WHERE yield_date < trade_date)
FROM lake.rates_daily;
SELECT trade_date, short_rate, short_rate_tenor, r_3m, r_10y FROM lake.rates_daily
WHERE trade_date IN ('1995-01-03', '2001-07-30', '2001-07-31', '2023-10-09');
SELECT count(*), count(DISTINCT symbol), median(expense_ratio), max(expense_ratio) FROM lake.silver.fund_profiles;
SELECT symbol, expense_ratio, total_assets FROM lake.silver.fund_profiles WHERE symbol IN ('SPY', 'QQQ', 'TQQQ')
QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY observed_at DESC) = 1;
```

#### Expected (baseline 2026-11-09)

- `rates_daily`: 9,281 rows through 2026-11-06, all with a short rate; 76 carried sessions, max 3 days. 1995-01-03
  0.0595 (3M); 2001-07-30 0.0357 (3M); 2001-07-31 0.0367 (1M); 2023-10-09 has the 2023-10-06 curve.
- `fund_profiles`: SPY 0.000945, QQQ 0.0018, TQQQ 0.0078; SPY total_assets ~7.97e11. First full run started 2026-11-09
  (~5.8k funds, ~4.5 h).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `rates_daily` missing | `treasury_yields` empty (the `requires` guard held it back) or `lake_views.py` doesn't import. |
| `short_rate` NULL before 2001 | The view lost its 3M fallback. |
| A big ETF with total_assets ~1000× too small or equal to another fund's | Reading `fundProfile.totalNetAssets` (category figure, millions) instead of `summaryDetail.totalAssets`. |
| Many `expense_ratio_out_of_range` flags | Yahoo switched to percent units. |

## 14. Incremental activity gold: `insider_activity`, `analyst_actions`, `news_mentions_daily`

#### Purpose

Classified insider lines (class, value, ticker as of the trade, amendment duplicates), analyst rating changes
(normalized action, 5-level grades, price-target change, current symbol) and news mentions per (session, ticker), stored
so the MCP server, the Optlab Sentiment tab and ad-hoc SQL read them instead of re-deriving them (the news count was a
~16 s scan).

#### Code

- `activity.py`: `INSIDER_SQL`, `ANALYST_SQL` (`GRADE_SCALE`), `NEWS_SQL`; `build_insider`, `build_analyst`,
  `build_news`; `_full` / `_incremental` / `_write` (one transaction via `gold_build.replace`); `BUILDERS`.
  `LOGIC_VERSION`, `OVERLAP` (6 h), `MAX_ORPHAN_SHARE` (0.1).
- `gold_build.py` (from `lakekit/gold_build.py`): `needs_full` (empty / other `logic_version`), `replace` (the 90% guard
  `MIN_SHARE_OF_PREVIOUS`, then delete + insert through `lake.transaction`), `build_all`.
- `scripts/derive.py` calls `activity.build_all()` after `shares_outstanding`; `scripts/build_gold.py` runs it alone
  (`--full`, `--dry-run`, `--tables`).
- Checks: `contracts.LAKE_CHECKS` (`insider_activity` / `analyst_actions` vs silver, warn).
- Test: `tests/core/test_lake.py::test_activity_incremental_equals_full_rebuild`.

#### Invariant

- After a `derive.py` run the keyed tables hold exactly the silver keys (`insider_activity`: non-derivative lines), one
  row each; an incremental run equals a full rebuild (except `derived_at`, and the mapping caveats in [ETL.md](ETL.md)
  7.7).
- The watermark is arrival time: `max(source_retrieved_at)` (news: `max(source_max_retrieved_at)`), never an event date.
  A late Form 4 dated months back is classified on the next run.
- No table is ever written partially: a full build under 90% of the stored rows, or an incremental run dropping over 10%
  of them, refuses and logs `REFUSED`.
- Every row carries the current `activity.LOGIC_VERSION[table]`.

#### Check

```sql
SELECT (SELECT count(*) FROM lake.insider_activity) AS gold,
       (SELECT count(*) FROM lake.silver.insider_transactions WHERE security_kind = 'non_derivative') AS silver,
       (SELECT count(*) FILTER (WHERE is_duplicate) FROM lake.insider_activity) AS dups,
       (SELECT round(avg((ticker IS NOT NULL)::INT), 4) FROM lake.insider_activity) AS ticker_share,
       (SELECT list(DISTINCT logic_version) FROM lake.insider_activity) AS versions;
SELECT class, count(*) FROM lake.insider_activity WHERE NOT is_duplicate GROUP BY 1 ORDER BY 2 DESC;
SELECT action, count(*), round(avg(grade_change), 2) FROM lake.analyst_actions GROUP BY 1 ORDER BY 2 DESC;
SELECT count(*) FILTER (WHERE from_grade IS NOT NULL AND from_rating IS NULL)
     + count(*) FILTER (WHERE to_grade IS NOT NULL AND to_rating IS NULL) AS unmapped FROM lake.analyst_actions;
SELECT count(*), sum(articles), sum(broadcast_articles), max(session_date) FROM lake.news_mentions_daily;
SELECT * FROM lake.news_mentions_daily WHERE ticker = 'META' AND session_date = DATE '2026-11-06';
```

Full re-classification of a sample equals the stored rows (read-only; any slice works the same way). Run it in Python
with `Lake(read_only=True)` after `import collectors`:

1. Create `temp.insider_activity` with `lake.TABLES` DDL.
2. Then run
    `activity.build_insider(lk.db, gold='temp.insider_activity', full=True, src={'insider': "(SELECT * FROM lake.silver.insider_transactions WHERE issuer_cik = '0000320193')"})`.
3. Compare with `SELECT * EXCLUDE (derived_at) FROM lake.insider_activity WHERE issuer_cik = '0000320193'` by
   `EXCEPT ALL` both ways (0 and 0).

`scripts/build_gold.py --dry-run` prints what the next real run would do (keys in scope, rows dropped).

#### Expected (baseline 2026-11-09, from read-only SELECTs over prod silver; counts have grown since)

- `insider_activity`: 7,353,521 rows = silver non-derivative lines; 111,858 duplicates; ticker share 0.6957 (0.89–0.90
  for 2016 on). Not-duplicate by class: open_market_sell 2,622,938, grant_award 1,249,809, option_exercise 976,179,
  open_market_buy 847,758, tax_withholding 824,914, other 532,676, gift 187,389. 1 `is_future_dated`.
- `analyst_actions`: 438,098 rows; target_only 279,835, initiate 46,450, downgrade 39,509 (−1.02), upgrade 36,705
  (+1.02), maintain 35,599; unmapped grades 5 of 709,852.
- `news_mentions_daily`: 2,157,026 rows, 4,098,349 mentions, 1,103,882 broadcast, through 2026-11-09; META 2026-11-06 15
  articles, 7 broadcast.
- Timings: full 6 s / 1 s / 3 s; incremental with nothing new ~0.5 s; after 20% new rows 1.3–1.8 s. Incremental equalled
  full on prod data (20% cutoff by `retrieved_at`).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `gold < silver` and check_data's "not classified yet" persists after a run | `activity.py` raised (`insider_activity: FAILED` in the derive output (§0)) or refused. A `REFUSED` line means silver looked partial (empty or broken view); fix silver, then `build_gold.py --full`. |
| `gold > silver` / "key not in silver" persisting | Rows left silver (a new reject rule) and the incremental run refused to drop them (> 10%), or the build failed. Run `build_gold.py --dry-run` to see the drop count. |
| Every run says `full rebuild (logic_version ...)` | Rows with two versions (an interrupted rebuild is impossible: it is one transaction), or `LOGIC_VERSION` edited between runs in two checkouts. One `--full` settles it. |
| Duplicate keys in `insider_activity` | A re-delivered line changed group (issuer, owner or date) and `delete_where` missed its old key; it deletes by group and by key, so check that clause first. |
| Insider ticker wrong or NULL for a known company | `issuer_links` lacks the CIK (no SEC ticker and no name match) or linked it after the row was written; `build_gold.py --full --tables insider_activity` remaps every row. |
| `analyst_actions.current_symbol` = an ETF for an old rating | The mapping used `graded_at` instead of the retrieval date (see `ANALYST_SQL`). |
| News counts too high for one (session, ticker) after an article was re-tagged | Known limit (old groups keep counting it until `--full`). |

## 15. Market history gold: `market_breadth_daily`, `spy_skew_daily`, `implied_correlation_daily`, `option_volume_daily`

#### Purpose

The Optlab Market dashboard's heavy history (breadth, SPY skew, implied correlation, option volume) as lake tables, so
every client reads the same numbers without local caches.

#### Code

- `market_gold.py`: `breadth_sql`, `spy_skew` (+ `skew_chain_sql`, `SKEW_AGG_SQL`, numpy `implied_vol` / `bs_delta`),
  `corr_sql`, `volume_sql` (`SELECTS`: table → SQL).
  - `build_table` (redo `REDO_SESSIONS` = 5 stored sessions; breadth also from the oldest session whose prices arrived
    since its last build, `ARRIVALS` / `late_since`, one-transaction replace of `trade_date >= since` via
    `gold_build.replace`).
  - The SQL is copied from `backtest/optlab/market_breadth.py`, `market_volatility.py`, `market_options.py` (cache
    version 1), except that breadth reads the whole price history (see [ETL.md](ETL.md) 7.7).
- `scripts/derive.py` (after the activity tables), `scripts/build_gold.py`; the `morning` job re-runs
  `implied_correlation_daily` after `build_iv_daily.py`.
- Checks: the `contracts.FRESHNESS` error checks for all four tables (§21): 1 session behind the last final session at
  most. The old "more than 3 sessions behind prices (SPY)" warnings were removed on 2026-11-29.
- Tests: `tests/core/test_lake.py::test_market_gold_implied_vol_round_trips` (the numpy solver),
  `::test_breadth_picks_up_late_prices_for_old_sessions` (arrival watermark: incremental equals full).

#### Invariant

- One row per session (`option_volume_daily`: per session, ticker, kind); an incremental run equals a full build for the
  sessions it recomputes (to ~1e-9).
- No partial write: a recompute that yields under 90% of the rows it replaces refuses.
- Values match the dashboard's caches (`backtest/cache/market/*.parquet`): skew within 7e-7, basket size and gaps and
  option volume exactly; breadth except the 79 sessions where the cache's 420-day lookback dropped thin symbols.

#### Check

```sql
SELECT trade_date, universe, advancers, decliners, round(pct_above200, 4), new_highs, new_lows
FROM lake.market_breadth_daily WHERE trade_date = DATE '2026-11-06';
SELECT trade_date, round(put25, 4), round(call25, 4), round(atm, 4), round(skew, 4), contracts
FROM lake.spy_skew_daily WHERE trade_date = DATE '2026-11-06';
SELECT trade_date, basket_n, basket_gaps, round(implied_corr, 4), round(dispersion, 4), round(realized_corr, 4)
FROM lake.implied_correlation_daily WHERE trade_date = DATE '2026-11-06';
SELECT round(sum(volume) FILTER (WHERE kind = 'P' AND class <> 'index') / sum(volume) FILTER (WHERE kind = 'C' AND class <> 'index'), 4)
FROM lake.option_volume_daily WHERE trade_date = DATE '2026-11-06';
SELECT 'breadth', max(trade_date) FROM lake.market_breadth_daily UNION ALL SELECT 'skew', max(trade_date) FROM lake.spy_skew_daily
UNION ALL SELECT 'corr', max(trade_date) FILTER (WHERE implied_corr IS NOT NULL) FROM lake.implied_correlation_daily
UNION ALL SELECT 'volume', max(trade_date) FROM lake.option_volume_daily;
```

#### Expected (baseline 2026-11-06 data, read-only build on 2026-11-09)

- Breadth: 2,728 sessions from 2016-01-04; 2026-11-06 universe 3,216, 1,636 up / 1,558 down / 22 unchanged, above
  200-day 0.4889 (the dashboard cache showed 0.4883), 66 new highs, 100 new lows.
- Skew: 694 sessions from 2024-02-01; 2026-11-06 put25 0.2485, call25 0.1652, atm 0.1977, skew 0.0834, 2,197 contracts.
- Correlation: 1,974 rows (realized from 2019-01-02, implied from 2024-02-01); 2026-11-06 implied 0.2058, dispersion
  0.2023, realized 0.297, basket 50 with 9 gaps.
- Option volume: 5,072,933 rows, 7,183 tickers; 2026-11-06 put/call (non-index) 0.8207, equity 0.6273, SPY + QQQ 1.2045.
  LOGIC_VERSION 4 (read-only build 2026-12-08): 5,218,187 rows, 7,218 tickers; class equity 4,771 / etf 2,433 / index 5
  / other 9 tickers (was 3,968 / 2,192 / 5 / 1,053); `volume_adj` differs from `volume` on 299,184 rows (717
  tickers): CMG x50 to 2024-06-25, NVDA x10 to 2024-06-07, IBKR x4 to 2025-06-17, NOW x5 to 2025-12-17. `listed`:
  equity 3,878 true / 893 false, etf 2,184 / 249, index 5 / 0, other 0 / 9; 41 of the 5,594 tickers with volume in
  the newest 21 sessions are not listed.
- Timings (full / incremental): breadth 18 s / 5 s, skew 10 s / 0.8 s, correlation 3 s / 2 s, volume 18 s / 1.5 s.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| A table stops advancing (its "stale" freshness error) | `derive.py` failed before the gold step or the table refused; read the derive output (§0) (`market_breadth_daily: REFUSED` or `FAILED`). |
| `implied_corr` NULL on the newest session only | `iv_daily` hadn't been refreshed when derive ran; the morning `build_gold.py --tables implied_correlation_daily` step fills it, or the next derive does. |
| `option_volume_daily` class `other` holds a known delisted or renamed stock | Its symbol has no Yahoo profile, no rename in `ticker_history`, no CIK and no Alpaca name (`market_gold.VOLUME_CLASS`); check `security_master` for the ticker and its successor. The class is written at build time: `build_gold.py --full --tables option_volume_daily` re-applies a fixed rule to history. |
| `option_volume_daily.listed` true for a ticker that stopped trading, or false for one that trades | `listed` follows `security_master.last_price_date` (10 newest price sessions) and `delisted_on` / `renamed_on` on or after it: a stalled price load makes every ticker look current relative to the newest price; a merger record dated before the last price (BN, NG on 2026-12-08) keeps a ticker listed. Values differ across a ticker's rows → a run failed between the refresh and the write; the next run rewrites them. |
| `option_volume_daily.volume_adj` jumps k-fold at a split | The split is missing or not `applied` in `corporate_events` (`split_events`); fix it there (override), then `--full`. A step down after the split is expected (counts rise less than k-fold). |
| Breadth jumps in `universe` with no market move | `security_master` classification changed (new Yahoo quote types, fund_profiles growing); the universe is today's classification, applied to every session; `--full` re-applies it to history. |
| Old sessions disagree with a fresh `--dry-run --full` | A split/dividend recorded later changed `prices_adjusted`, or option bars were backfilled older than the redo window; run `build_gold.py --full --tables <table>`. |
| Breadth `universe` in single digits on a few sessions | Derive ran while those sessions had partial prices. Since 2026-11-29 the next run recomputes them once the late prices arrive (log line `market_breadth_daily: input arrived since the last build for sessions >= D`); still wrong after that → the prices arrived with an old `retrieved_at` (more than `OVERLAP` = 6 h before the last build) or not at all (check `silver.prices` for the session); `build_gold.py --full --tables market_breadth_daily` repairs it. |
| Old breadth sessions recomputed on every run for ~6 h after a big price load | Expected: the arrival scan rereads `OVERLAP` before the last build. |
| Skew NaN / missing sessions | No expiry in 14–60 DTE with put25, call25 and both ATM legs (rare); or `rates_daily` missing for that session (r = 0 then, still solved). |

## 16. duckpond dashboard pages (`/`, `/lake`, `/api`, `/stack`)

`duckpond.py` (`stock_lake/dashboard/`) serves inline-HTML pages; it reads the queue, the lake (read-only), the logs in
`data/logs/` and the Dagster GraphQL API (`dagster_state.py`).

![Duck Pond home](screenshots/duckpond-home.png)

#### `/` table cards

`duckpond.catalog_counts`, every 10 s. The cards read only the catalog, no Parquet.

- Rows = live data files' `record_count` − live delete files' `delete_count` − inlined deletes + live inlined rows,
  equal to `count(*)` (`ducklake_table_stats.record_count` never drops on a delete).
- `from → to` is the `DEPTH` column's min/max over live files' column stats and inlined rows: it can be wider than the
  data after deletes until compaction rewrites the file.
- Check with `SELECT count(*), min(<col>), max(<col>) FROM lake.<table>`.

#### `/` health panels

`duckpond_health.py`, routes `/api/health/{fresh,cron,coverage,box}`, polled apart from `/api/status` so they never
slow it.

- Fresh?
  - Runs `contracts.freshness_check()` for every `FRESHNESS` entry with a lag that never filters (sessions -1, days 0),
    so each returns its newest value; the status then applies the real `max_lag` with the check's own predicate.
  - ⛔ stale on the board = an `ERROR ... stale` line in `check_data.py --quick` (checked 2026-11-29: the same 9
    tables).
  - ⚠️ at the limit = exactly `max_lag` sessions behind, or over 80% of a days lag.
  - A missing table shows ➖ skipped, as check_data skips it.
  - Background thread, cached 5 min (~2.5-8 s).
- Cron runs (`CRON` in `duckpond_health.py`)
  - Input: the last 768 KB of `data/logs/{morning,option_snapshots,nightly,weekly}.log`, split at each run's start
    marker (`morning refresh`, `snapshots for`, `nightly minute bars`, `weekly refresh`; the Dagster jobs and the
    fallback scripts write the same markers).
  - Failed = an `== [ts] <step> exit N` line with N ≠ 0 (incl. `check_data --quick exit 1`), `FAILED <job>` or
    `Traceback` lines, check_data `ERROR` lines, or no end marker while nothing runs it (option_snapshots logs none:
    judged by its lines only; weekly also ends on `weekly run stopped`).
  - Running = a process with `scripts/<name>.sh` in its command line, or an active Dagster run of that job that
    started before the log run (`DAGSTER_SLACK` 120 s); the card then shows the run id.
  - Overdue = last start older than `heartbeat.max_age_hours()` (weekly: 7 d + 8 h).
  - Timestamped `worker ... exit 0` lines are not failures.
  - Dagster down → only the script check counts, so a running Dagster job shows as "failed: no end marker" until it
    ends.
- Coverage
  - One `SELECT day, count(*) ... WHERE col >= <first session> - 1 GROUP BY 1` per table over the last 60 final
    sessions; exact counts (2026-11-29 prod: ~2.3 s for all 11 tables, option_bars ~2.4 s cold, minute tables < 1 s
    thanks to month partitions and session_date file stats). Cached 15 min.
  - `*_at` columns count on their ET date.
  - Gap = 0 rows; thin = under 50% of the median non-zero count; a 0 inside the table's freshness lag is "not due".
- Box health
  - `/proc/meminfo`, `disk_usage` of the data dir and `/`, the top 10 python/uv/node/duckdb/claude processes by RSS
    (all users).
  - Command lines drop credential-looking args (`--*key*/*token*/*secret*/*passw*` values, `NAME=value` with such
    names, long opaque tokens); environments are never read.
  - Amber under 8 GB available, red under 4 GB; ⚠️ old = up over 7 days with over 1 GB RSS (stale `mcp_lake.py`
    servers).
  - Read-only.

#### `/lake`

"Under the Pond", `duckpond_lake.py`: a read-only `Inspector` over the catalog (`__ducklake_metadata_lake.*`) and the
Parquet files it points at: live commits between writers, bucket and catalog, a tile per Parquet file, catalog rows, a
table explorer with min/max file skipping, Parquet footers.

![Under the Pond](screenshots/duckpond-under-the-pond.png)

Files a commit created are the ids between the previous snapshot's `next_file_id` and its own; never use
`begin_snapshot` (compaction output keeps its inputs' earliest one).

#### `/api`

"API traffic, live", `duckpond_api.py`.

- Every outbound request (`collectors.http_get`, `yf_call`, `bulk.download`) appends one JSON line via `apilog.py` to
  `data/apilog/<pid>-<hour>.jsonl` (rotated hourly or at 8 MB, pruned after 24 h, off under pytest): source, endpoint
  (ids folded), batch_size, items, status, outcome, latency.
- The page tails them: req/min per source vs the limits, a 15-min rate chart, batch sizes per endpoint.
- Workers log only after a restart.
- Logging must never raise into the request path.

#### `/stack`

"The Stack, live", `duckpond_stack.py`: lake client processes from `/proc`, their TCP connections from `ss -tinp`,
catalog sessions from `pg_stat_activity` (matched to local pids by client port), SeaweedFS volumes from the master's
`/vol/status`, folder sizes from `fs.du`, and a live object stream from `weed filer.meta.tail`.

![The Stack, live (host addresses and paths blurred)](screenshots/duckpond-stack.png)

- The stream is an ssh subprocess started on the first `/stack` poll and stopped after 2 min without viewers.
- `docker exec` doesn't kill its process when the client disconnects, so the remote side runs `cat >/dev/null` and
  kills the tail on stdin EOF. Keep that pattern for any new long-running remote command, or tails leak in the
  SeaweedFS container.
- `CLOSE-WAIT` S3 sockets (up to 100 per process) are DuckDB's keep-alive pool after SeaweedFS closed idle connections,
  not a leak.
- Readers end catalog transactions with `ROLLBACK`, so Postgres rollbacks are never 0.

## 17. `option_split_successors`: option contracts across splits

#### Purpose

Map every option contract listed before a split to the contract OCC turned it into, so a backtest holding an option
across a split (NVDA 10:1, 2024-06-10) carries the position instead of seeing it vanish or hand-rolling the rule.

#### Code

- `option_successors.py`: `SPLITS_SQL` (applied `split_history` rows since 2024-02-02 whose root has option bars),
  `BARS_SQL` (one `[ROOT0, ROOT:)` contract-range query per split, ex_date ± `WINDOW_DAYS` = 45), `MATCH_SQL` (relisted
  / adjusted_root / unadjusted / none), `build()` (temp tables only, so it runs read-only), `write()` (one-transaction
  full replace; refuses an empty build or one under 90% of the current rows).
- `scripts/derive.py`: `successors()` right after `split_history` (a failure leaves the table and doesn't stop derive);
  `derive.py --only option_split_successors` runs that step alone.
- Issue: `resolve_events.ISSUES_SQL` arm `option_successor_missing` (warn).

#### Invariant

- Key `(old_contract, ex_date)` is unique; `old_contract` repeats only for contracts that span several splits (SCCO's
  quarterly stock dividends).
- `old_last_session < ex_date <= new_first_session` for every mapped row; `expiration` and `kind` are the same on both
  sides.
- `relisted`: `new_root = root`, `new_strike ≈ old_strike / ratio` (± 0.0051), `qty_multiplier = ratio`, deliverable and
  multiplier 100. `adjusted_root`: `new_root` = root + digits, `qty_multiplier = 1`, `deliverable_shares = 100 × ratio`.
- Value continuity: old close × 100 ≈ new close × `qty_multiplier` × `contract_multiplier` across ex_date (up to the
  overnight move).

#### Check

```sql
SELECT method, count(*) FROM lake.option_split_successors GROUP BY 1 ORDER BY 1;
SELECT count(*) FROM (SELECT old_contract, ex_date FROM lake.option_split_successors GROUP BY ALL HAVING count(*) > 1);
SELECT count(*) FROM lake.option_split_successors
WHERE method <> 'none' AND NOT (old_last_session < ex_date AND new_first_session >= ex_date);
SELECT * FROM lake.option_split_successors WHERE old_contract = 'NVDA240719P01000000';
SELECT ticker, ex_date, round(ratio, 4), count(*) n, count(*) FILTER (WHERE method <> 'none') mapped
FROM lake.option_split_successors GROUP BY ALL ORDER BY n DESC LIMIT 10;
SELECT symbol, event_date, details FROM lake.data_issues
WHERE issue_type = 'option_successor_missing' AND status = 'open' ORDER BY symbol;
```

#### Expected (2026-11-09)

- 115,872 rows, 754 splits (699 with a mapped contract); 0 duplicate keys; 0 rows breaking the session order. Methods:
  relisted 62,717, adjusted_root 18,583, unadjusted 3,024, none 31,548.
- NVDA240719P01000000 → NVDA240719P00100000, `relisted`, `qty_multiplier` 10, old last 2024-06-07, new first 2024-06-10.
  NVDA 2024-06-10: 7,650 rows, 7,335 relisted, 315 none.
- APG250815C00050000 → APG1250815C00033330 (multiplier 150, deliverable 150); CBSH250516C00060000 → CBSH1250516C00057140
  (105); TSLY240517C00010000 → TSLY1240517C00010000 (strike kept, deliverable 50, multiplier 100).
- Value ratio (new / old, contracts that traded the session before and on ex_date, close > 0.20): median 0.976 relisted
  (16,202 pairs), 0.987 reverse-split adjusted_root (3,073).
- 11 open `option_successor_missing` issues: PARA 2024-09-19 and 2025-07-08 (Yahoo-only reverse splits; options kept
  trading unadjusted), RYAAY 2024-09-30 (2.5), LU, CISO, QVCGA, UPW, CIG 2024-05-24 (1.69 recorded; CIG1 strikes imply
  1.3), YI, FIXX, ZKIN.
- Build ~40 s: 982 splits with option roots, 2.19M bars read.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Table empty or stale `derived_at` | Derive's step failed or refused; read the derive output (§0) (`option_split_successors failed` / `refusing` / `built 0 rows`). Rerun with `derive.py --only option_split_successors`. |
| Many `none` on a whole forward split older than 45 days | `split_history.ex_date` is off from the OCC date (old contracts trade on or after the recorded ex_date) or the ratio is wrong; compare `old_last_session` with the first bar of the strike / ratio symbol. |
| `relisted` and `adjusted_root` mixed on one split | OCC used an adjusted root for a whole split (ADR ratio changes: HDB, WIMI) and some strike / ratio standard contracts were new listings; trust `adjusted_root` there. |
| Matches to the wrong adjusted root (ITUB2 vs ITUB3) | Two events created adjusted roots in one window; the root with the most matches wins, so check the other root's strikes. |
| Value ratio far from 1 on `adjusted_root` | The strike rule picked is wrong for that split (`contract_multiplier` 100 × ratio vs 100); the rule is per split, by match count. |
| `unadjusted` on a reverse split | Not possible by construction (ratio limited to 1/1.2..1.2); if a whole class of stock dividends shows up there, OCC adjusted with a root that never traded in 45 days. |
| A new `option_successor_missing` | A split OCC didn't adjust: check the split ratio, date and existence (OCC information memo), and add an override if the split record is wrong. |

## 18. Minute bars: `option_bars_1m`, `stock_bars_1m`

#### Purpose

1-minute OPRA option trades (2024-01-18 on) and SIP stock bars, regular hours only (2024 on) for intraday backtests:
entry/exit fills at a minute, intraday paths of a contract, regular vs extended session moves.

#### Code

- `stock_lake/ingest/sources/alpaca_minute.py`: `h_option_bars_1m`, `h_stock_bars_1m` (requests mirror alpaca-py
  `OptionBarsRequest` / `StockBarsRequest` via `sdk_params()`, sent through `pages()`), `minute_window()`,
  `MinuteClock`, `clear_rerun()`; `collectors.pace()` (cross-process Alpaca pacer, `ALPACA_MAX_RPM`, file
  `data/ratelimit/alpaca.pace`).
- `scripts/seed_minute_bars.py`: monthly jobs packed by expected rows from `option_bars` / `prices`, newest month first.
- The `nightly_minute_bars` Dagster job (fallback `FORCE=1 scripts/nightly.sh`; weekdays 21:05 ET,
  `data/logs/nightly.log`): `seed_minute_bars.py --start <1st of last month>`, one `--threads 10` worker without
  `--loop` (exits at the 08:50 blackout), then `derive.py --only option_intraday_daily,stock_bars_1h`. The only
  scheduled refresh of these tables.
- `pipeline.py`: `BLACKOUTS` / `blacked_out()` (no claims weekdays 08:50–09:40, 15:20–17:05 ET); a minute stage claims
  nothing while `data/stop_minute_bars` exists.
- `lake.py`: `TABLES`, `SORTED_BY`, `PARTITIONED_BY` (set at table creation, checked by `apply_layout`), `load()`
  accepts a typed Arrow table.
- `contracts.py`: rules, `SAMPLED`, `MINUTE_CHECKS`; `scripts/check_data.py`: `minute_sessions()`, `sampled()`.
- Dagster `platform` jobs `maintain_small` / `maintain_full` (maintenance every 15 min, full pass hourly) and
  `lake_size_guard` (150 GB cap: writes `data/stop_minute_bars`); `scripts/maintain_loop.sh` is their stopped fallback.

#### Invariant

- Key `(contract, ts)` / `(symbol, ts)` unique; `session_date = (ts AT TIME ZONE 'America/New_York')::DATE`.
- Per contract-day, `sum(volume)` = `option_bars.volume`, minute high/low within the daily bar; per symbol-day the same
  against `prices` (raw, sip).
- Every bar of a non-index option root is 09:30–16:15 ET; every stock bar starts inside its session's regular hours
  (09:30–15:59 ET, 12:59 on early closes), `market_session = 'regular'`; pre/post bars are dropped at load (decided
  2026-11-09).
- Files live under `year=YYYY/month=M/` partitions; no job ever re-appends rows it already loaded (`clear_rerun`).

#### Check

```sql
-- one session, rollup against the daily table
WITH m AS (SELECT contract, session_date, sum(volume) v, max(high) h, min(low) l FROM lake.silver.option_bars_1m
           WHERE session_date = DATE '2025-03-14' AND underlying = 'AAPL' GROUP BY ALL)
SELECT count(*) n, count(*) FILTER (WHERE m.v <> d.volume) vol_diff,
       count(*) FILTER (WHERE m.h > d.high * 1.0001 OR m.l < d.low * 0.9999) hl_out
FROM m JOIN lake.silver.option_bars d ON d.contract = m.contract AND d.trade_date = m.session_date
WHERE d.trade_date = DATE '2025-03-14';
-- stocks: regular hours only (expect one market_session, 'regular', and first/last bar 09:30 / 15:59 ET)
SELECT symbol, market_session, count(*) bars, sum(volume), min(ts AT TIME ZONE 'America/New_York')::TIME first_bar,
       max(ts AT TIME ZONE 'America/New_York')::TIME last_bar FROM lake.silver.stock_bars_1m
WHERE session_date = DATE '2025-03-14' AND symbol IN ('AAPL', 'NVDA') GROUP BY ALL ORDER BY ALL;
-- size per stored row
SELECT t.table_name, count(*) files, sum(f.record_count) rows, sum(f.file_size_bytes) / sum(f.record_count) bytes_per_row
FROM __ducklake_metadata_lake.ducklake_data_file f JOIN __ducklake_metadata_lake.ducklake_table t USING (table_id)
WHERE f.end_snapshot IS NULL AND t.end_snapshot IS NULL AND t.table_name LIKE '%_1m' GROUP BY 1;
```

```bash
.venv/bin/python scripts/check_data.py --quick 2>&1 | grep -E '1m|sample'     # sampled-session rules and MINUTE_CHECKS
lake status | grep _1m                                                             # jobs done / pending / failed
grep -c '"stage": *"option_bars_1m"' data/apilog/*.jsonl                         # requests per apilog file
```

#### Expected

See the pilot and launch numbers below (2026-11-09).

- Pilot 2025-03, AAPL/MSFT/NVDA/GOOGL/META (19 jobs, 1 serial worker, 6 min, 457 requests at 76/min, median 0.70 s per
  10k-bar page, 9,800 bars per request):
  - Options: 4,407,162 option rows over 182,052 contract-days; rollup vs `option_bars`: 0 volume differences, 0
    high/low outside, 0 contract-days missing on either side.
  - Minute bars per daily bar = 0.586 × min(trade_count, 390).
  - Stocks (loaded with extended hours, then cut to regular hours: 35,935 pre/post rows deleted, 40,950 kept): with
    extended hours the minute volume = 88–100% of `prices.volume` (never above), 74 of 105 symbol-days have
    extended-hours minutes outside the daily high/low, 0 with `market_session = 'regular'`; 600–960 bars a day.
- Stored size: options 12.6 B/row as job files, 13.5 B/row after compaction (one 59 MB file for the month); stocks 22
  B/row (daily `option_bars` 14.5, `prices` 15.4).
- `check_data.py --quick` with the minute checks: 43 s in total, the minute checks under 2 s.
- Full scope as queued 2026-11-09: 10,356 option jobs (31.0M contract-months, ~1.71B rows expected) and 3,201 stock jobs
  (395,735 symbol-months; the volume-based estimate of 3.2B rows is an upper bound, ~1.4B expected). Measured rate: 4
  processes or 1 process with `--threads 10`, ~195 req/min, 0 429s.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `duplicate (contract, ts)` | A job re-ran after its commit landed and `clear_rerun` missed it (ids or dates outside the probe), or two seeds queued overlapping windows with different job keys; delete the duplicated window and re-run that job. |
| `session_date is not the ET date of ts` | `MinuteClock` or the window logic changed; every row loaded since is wrong for that edge (late-evening UTC bars). |
| Rollup volume below daily on many contracts of one session | A lost page (pagination stopped early) or a window that ended early (the now−16 min cap on a job that ran before the session was final): check that job's `end` and `last_final_session()` at run time. |
| `daily option bar with no minute bars` in bulk | The month is still loading (expected during the backfill), the nightly catch-up hasn't reached it yet, or contracts were filtered (`ALPACA_OCC`) out of the job. A contract whose first daily bar of the month is the newest session joins the next night's run. |
| Newest `session_date` more than one session behind `option_bars` / `prices` | The nightly run didn't run or stopped early: check `data/logs/nightly.log` (`== ... exit N` lines), the `nightly_minute_bars` run in the Dagster UI (its `dagster/max_runtime` is 14 h), and whether `lake_size_guard` left `data/stop_minute_bars` (lake over 150 GB; its first line says who wrote it). |
| Stock rollup volume differs a lot on old dates | Compare with `prices` caveats (pre-2023 consolidated volume); high/low outside is a feed mismatch, not a load bug. |
| Sustained `RATE LIMIT alpaca (429)` in `data/logs/nightly.log` (or `minute_bars.log` for a manual worker) | Something outside `pace()` is spending the budget (every Alpaca request in this repo goes through `http_get` → `pace()`, so look for another process or machine using the same keys), or `ALPACA_MAX_RPM` is above Alpaca's limit. |
| Jobs pending but no progress between 08:50–09:40 or 15:20–17:05 ET on weekdays | The blackout, by design. |
| Thousands of small files / slow session queries | The Dagster maintenance jobs aren't running (schedules `maintain_small_15min`, `maintain_full_hourly` in the UI; passes log to `data/logs/maintain_loop.log`). |

## 19. `cik_lineage` and `ticker_segments`: issuer identity over time

#### Purpose

A ticker is not an issuer. `cik_lineage` links a CIK that replaced another while the ticker stayed (XOM, DIS, AVGO,
GOOGL/GOOG), so share counts under the old CIK can be priced with the ticker. `ticker_segments` splits a symbol whose
bars belong to two companies (APC: Anadarko, then ARKO Petroleum) so screens and positions never join them. Consumer:
`backtest/optlab/universe.py` (`lineage_ciks()`, `segments()`, `_segment_caps()`, `Universe._cut_segments()`).

#### Code

- `cik_lineage.py`: `statements()` (every step a TEMP table, so it runs read-only; `sql_script()` renders it for the
  DuckDB CLI), `build()` (full or incremental, see [`docs/ETL.md`](ETL.md) 7.7), `write()` (one-transaction replace;
  refuses an empty build or a full build under 90% of the current rows), `run()`; overrides `overrides/cik_lineage.csv`
  (`read_overrides()` raises on a bad line).
- `scripts/derive.py`: `lineage()` right after `issuer_links`; `derive.py --only cik_lineage [--gold-full]` runs it
  alone.
- `lake_views.py` `ticker_segments` (computed on read; `optional: issuer_links`). `backtest/optlab/universe.py` keeps a
  copy of its SQL (`SEGMENTS_SQL`) for a lake where the view isn't deployed yet: keep the two in step.
- Checks (`contracts.LAKE_CHECKS`): `cik_lineage: predecessor has a ticker in SEC's current map`,
  `cik_lineage: CIK is the primary predecessor of two successors`.
- Tests: `tests/gold/test_cik_lineage.py` (evidence, chain, suppress/add overrides, incremental = full).

#### Invariant

- `cik_lineage`: key unique; `predecessor_cik <> successor_cik`; no predecessor of an active `sec_succession` row has a
  ticker in SEC's current map; a predecessor is the primary of at most one successor (hops 1); `facts_matched >= 30` on
  `sec_succession` rows; chains only through active primary edges.
- `ticker_segments`: segments of a symbol don't overlap and are ordered; every bar of `silver.prices` (raw, sip) falls
  in exactly one; `issuer_key` is unique per (symbol, segment) and equal across segments only when one CIK filed in
  both.

#### Check

```sql
SELECT hops, is_primary, status, count(*) FROM lake.cik_lineage GROUP BY ALL ORDER BY ALL;
SELECT successor_cik, predecessor_cik, hops, valid_to, facts_matched, symbols FROM lake.cik_lineage
WHERE successor_cik IN ('0002115436', '0001744489', '0001730168', '0001652044') ORDER BY 1, hops;
SELECT * FROM lake.ticker_segments WHERE symbol IN ('APC', 'SIX', 'AHL') ORDER BY 1, 2;
SELECT count(*) FILTER (WHERE reused), count(DISTINCT symbol) FILTER (WHERE segments > 1) FROM lake.ticker_segments;
```

- Before the table exists: render the build and run it read-only,
  `.venv/bin/python -c "import cik_lineage as c; print(c.sql_script())" > /tmp/cl.sql` and feed it to a read-only
  DuckDB CLI.
- Backtest: `cd backtest && uv run python -m optlab.cli check -k univ`.

#### Expected (read-only dry run, 2026-11-09)

- `cik_lineage`: 123 rows (hops 1: 115 primary, 4 active non-primary, 1 suppressed; hops 2: 3). Both checks 0.
  - XOM: 0002115436 ← 0000034088 (190 facts, 25-NSE, valid_to 2026-06-30).
  - DIS: 0001744489 ← 0001001039 (979, valid_to 2019-03-19).
  - AVGO: 0001730168 ← 0001649338 (467; runner-up Broadcom Cayman L.P. 86, not primary) and ← 0001441634 (hops 2 via
    Pte, valid_to 2016-02-01).
  - GOOGL/GOOG: 0001652044 ← 0001288776 (665, 15-12G, valid_to 2015-10-01).
- With these rows the universe fallback caps equal the old hard-coded `PREDECESSOR_CIKS` ones exactly (XOM $322.5B, DIS
  $170.2B, GOOGL $523.6B, AVGO $39.3B on 2016-01-04), so `univ-*` baselines don't move.
- 2026-12-07, after silver dropped placeholder runs (§3a): 20,187 rows, 910 symbols with 2+ segments, 1,662 `reused`
  rows (most new ones SPAC units and ETFs; before: 19,266 rows, 285 symbols, 536). Earlier figures:
- `ticker_segments`: 17,999 rows; 273 symbols with 2 segments, 261 `reused`. APC: segment 1 2016-01-04..2019-08-08,
  issuer_cik NULL, issuer_key `APC@2016-01-04`; segment 2 from 2026-02-12, 0002080921 (ARKO). AHL (Aspen, re-IPO 2025)
  and NBIS keep one CIK across both. In the universe on 2018-12-31, APC screens as its own issuer `APC@2016-01-04` with
  no market cap from ARKO's CIK.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| A cap jumps or vanishes for a name with a holding-company reorganization | `cik_lineage` missing the edge (no 8-K12B in `sec_filings`, the notice outside −30..+90 days, or under 30 identical facts): add it in `overrides/cik_lineage.csv` with the source. |
| `predecessor has a ticker` warning | The old CIK still trades (a spin, a tracking class) or SEC reassigned the ticker: suppress the edge. |
| `primary predecessor of two successors` | Two entities co-registered as successors (an Up-C partnership next to the corporation, as Restaurant Brands' LP): suppress the one that didn't take the ticker. |
| Table empty after a run | The derive output (§0) shows `cik_lineage failed` / `refusing`; rerun `derive.py --only cik_lineage --gold-full`. |
| A held stock "sold when its segment ended" in a universe run although it is one company | A price gap over 60 days in `silver.prices` (a halt, bars missing, or a placeholder run silver dropped: §3a): check `ticker_segments.issuer_cik` (a CIK that filed in both segments keeps one `issuer_key`), and the bars. |

## 20. Minute summaries: `option_intraday_daily`, `stock_bars_1h`

#### Purpose

Per (contract, session) intraday summaries of `option_bars_1m` (regular-session OHLC, vwap, volume, the times of the
high and low, the last trade before 10:00 / 12:00 / 14:00 / 15:45 ET, volume per half hour, pre/post volume) and
session-aligned hourly stock bars from `stock_bars_1m`, so MAE/MFE over thousands of trades, time-of-day studies and
liquidity maps don't scan billions of minutes. Consumer: the Optlab intraday views (`backtest/`).

#### Code

- `minute_gold.py`: `OPTION_SQL`, `STOCK_SQL`, `SPECS` (id, key, skip-check stats per table), `_plan` (months to
  rebuild: new, other `logic_version`, `--full`), `_rebuild_month` (one aggregation per month, one-transaction replace,
  90% guard), `_incremental` (arrival scan over bronze keys with `retrieved_at > W − OVERLAP`, skip check,
  arrival-ordered chunks of `CHUNK_ROWS`, orphan guard), `_write` (delete + insert through `gold_build.replace`, retried
  on commit conflicts). `LOGIC_VERSION`, `OVERLAP` (2 h), `SLICE_DAYS` (31), `CHUNK_ROWS` (70M).
- `scripts/derive.py`: `minute_summaries()` after the market tables;
  `derive.py --only option_intraday_daily,stock_bars_1h [--gold-full]` runs it alone.
  `scripts/build_gold.py --tables ... [--dry-run]` too (a dry run reads the lake table in place and writes nothing).
- `lake.py`: `TABLES`, `SORTED_BY`, `PARTITIONED_BY` (year/month of `session_date`, set at creation); `contracts.py`:
  `DERIVED_TABLES`, `SAMPLED`, `MINUTE_CHECKS` (`_OPT_DAY`, `_STK_DAY`).
- Tests: `tests/gold/test_minute_gold.py` (exact rows from a synthetic minute set, incremental after late rows = full,
  logic-version rebuild, partial-month refusal).

#### Invariant

- Keys unique. Per contract-day: `volume + pre_volume + post_volume` = the minutes' volume (= `option_bars.volume` on
  non-index contracts), `minutes_traded + pre_minutes + post_minutes` = minute rows, `list_sum(volume_30m) = volume`,
  `len(volume_30m) = 13`, `low <= open, close <= high`, `first_trade_et <= high_et, low_et <= last_trade_et`,
  `px_HHMM_et < HH:MM`.
- Every `stock_bars_1h.bar_start` is the session's open + whole hours, `bar_end <= close_at`, at most 7 bars a session;
  per symbol-day the bars sum to the minutes.
- A key's row reflects its minutes as of `source_max_retrieved_at`; after a `derive.py` run every key whose minutes
  arrived before it is summarized (minutes arriving later wait for the next run).
- Each month's rows carry one `logic_version`, the module's; no month is ever half written (one transaction per month or
  chunk).

#### Check

```sql
-- coverage and versions per month (compare with the minute table's months)
SELECT date_trunc('month', session_date)::DATE m, count(*) rows_, list(DISTINCT logic_version) v,
       max(source_max_retrieved_at) newest_arrival FROM lake.option_intraday_daily GROUP BY 1 ORDER BY 1;
-- one session against the minutes and the daily bars (non-index: 0 volume differences expected)
WITH m AS (SELECT contract, session_date, sum(volume) v, count(*) n FROM lake.silver.option_bars_1m
           WHERE session_date = DATE '2026-10-07' GROUP BY ALL)
SELECT count(*) rows_, count(*) FILTER (WHERE g.volume + g.pre_volume + g.post_volume <> m.v) vol_diff,
       count(*) FILTER (WHERE g.minutes_traded + g.pre_minutes + g.post_minutes <> m.n) minute_diff,
       count(*) FILTER (WHERE list_sum(g.volume_30m) <> g.volume) bucket_diff
FROM lake.option_intraday_daily g JOIN m USING (contract, session_date) WHERE g.session_date = DATE '2026-10-07';
SELECT strftime(bar_start AT TIME ZONE 'America/New_York', '%H:%M') start_et, count(*) FROM lake.stock_bars_1h
WHERE session_date = DATE '2026-10-07' GROUP BY 1 ORDER BY 1;     -- 09:30 .. 15:30 only
SELECT * FROM lake.option_intraday_daily WHERE contract = 'SPY261007C00777000' AND session_date = DATE '2026-10-07';
```

```bash
.venv/bin/python scripts/check_data.py --quick 2>&1 | grep -E 'option_intraday_daily|stock_bars_1h'
.venv/bin/python scripts/build_gold.py --dry-run --tables option_intraday_daily,stock_bars_1h   # what the next run would do
```

#### Expected (read-only dry run on 2026-11-09 over the week of 2026-10-05)

- `option_intraday_daily`: 1,633,061 rows for the week (626,840 contracts; 15.3M minutes); 12,236 rows with pre and
  6,061 with post minutes (index roots); 63% of rows have no trade before 10:00 (`px_1000` NULL).
  - 2026-10-07 (312,454 rows): non-index `volume + pre + post = option_bars.volume` on all 299,561 contract-days,
    `close <> option_bars.close` on 2 (MS, prints at 16:04); index roots differ on 293 of 12,893 (volume) and 1,092
    (close: all traded after 16:15); 289 index contract-days traded only overnight (no row).
  - Spot checks against the minutes recomputed another way (ET wall clock, ordered lists) match on every field:
    SPY261007C00777000 (764,186 contracts, 405 minutes, high 1.17 at 13:20, low 0.17 at 10:50, px_1000 0.46 at 09:59),
    AAPL261009C00302500 (97 minutes, no trade before 10:00), MSFT261007C00502500 (5 minutes), SPXW261008C07800000 (pre
    314, post 1,239).
- `stock_bars_1h`: 349,402 rows for the week, 12,770 symbols, start times 09:30–15:30 ET only; AAPL 2026-10-07 seven
  bars (15:30–16:00: 30 minutes), a thin name (AAAP) six bars with the empty 10:30 hour absent; every bar equals the
  minutes regrouped by ET hour.
- Size: 37 B/row options, 25 B/row stocks (zstd).
- Timings: a month of options 24 s (68M minutes → 7.2M rows), of stocks ~6 s; arrival scan over 2 h of backfill (65M
  minutes, 7.3M keys) ~1 s. First full build ~15–30 min (the minute worker's S3 traffic doubles timings); full history
  ~180M + ~58M rows, ~7 + 1.5 GB.
- The 7 new `MINUTE_CHECKS` return 0 rows on 2026-10-07 (run against temp builds of that session).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| A month missing or behind in the per-month query while the minute table has it | The run refused (`REFUSED` in `nightly.log`'s minute gold step: the rebuilt month had under 90% of the stored rows, i.e. minutes vanished) or failed (`FAILED, left as it was`). Fix the source, then `derive.py --only option_intraday_daily,stock_bars_1h`. |
| `not summarized (arrived over 26 h ago)` warns | `derive.py` has not run since those minutes landed, or refused/failed; or the key's minutes are all outside regular hours on a session (they never get a row; the check excludes those). |
| `row disagrees with its minute bars` | The summary SQL changed without a `LOGIC_VERSION` bump (old months keep old values: bump it), or minutes were deleted and re-added with the same stamp (impossible through `clear_rerun`, which re-stamps). A row with no minutes left: a manual minute delete; `--gold-full` clears it. |
| `duplicate key` (error) | A chunk's delete missed keys: `_incremental`'s `delete_where` must match the chunk's (id, session_date) on the same dates it read. |
| `bar not aligned` (error) | `STOCK_SQL`'s hour arithmetic or `lake.sessions.open_at` changed (DST: open_at comes from the calendar per session, never a fixed UTC offset). |
| Every run rebuilds months (`logic_version [1, 2] -> 2`) | Two checkouts with different `LOGIC_VERSION` run derive alternately; settle on one. |
| A run spends minutes in `incremental` with nothing new | Keys loaded twice (re-seeded windows) are recomputed while in the 2 h overlap (by design, bounded); a large `arrived` count with few `changed` is the skip check working. |
| `close` differs from `option_bars.close` on index roots | Expected (daily bar = the ET day's last trade, overnight included); on equity options it is a print after 16:00 (rare). |

## 21. Freshness checks: `contracts.FRESHNESS`

#### Purpose

Turn `check_data.py` red (exit 1) when a scheduled table stops refreshing. Without them a stalled stage can go unnoticed
for weeks: the other checks are bounded by the newest loaded day or relative to SPY.

#### Code

- `contracts.py`: `FRESHNESS` (`table: (column, basis, max_lag)`), `FRESHNESS_FROM_CATALOG` (newest value from
  `ducklake_file_column_stats`, no scan), `FRESHNESS_NEWEST` (`option_contract_observations`: only an `observed_at` with
  ≥ 100,000 contracts; `insider_transactions`: the newest `transaction_date` on or before today), `freshness_check()`,
  `FRESHNESS_CHECKS`.
- `scripts/check_data.py`: `CHECKS` runs `FRESHNESS_CHECKS` right after the rule checks, in `--quick` too.
- Reference: [`docs/ETL.md`](ETL.md) 10.3 (bases, the lag of every table and why).

#### Invariant

- `sessions` basis: sessions of `lake.sessions` after `max(column)` (a `*_at` column: its ET date), up to the last final
  session (newest session whose 20:15 ET has passed), is at most `max_lag`. `days` basis: `max(column)` is at most
  `max_lag` days old. An empty table fails.
- On the normal schedule every check passes at any hour (weekends, NYSE holidays, half days, Columbus and Veterans Day
  without a Treasury curve); two missed runs in a row fail (weekly tables: one missed Saturday).
- The catalog's per-file max equals the real max for the `FRESHNESS_FROM_CATALOG` tables, except rows still inlined in
  the catalog (small inserts until maintenance flushes them).

| Tables | Refreshed by (ET) | Stages |
|---|---|---|
| prices, option_bars, index_prices, treasury_yields, option_contract_observations, news, actions, trading_calendar | `morning`, weekdays 09:05 | prices, option_bars, index_prices, treasury, option_contracts, news, actions, calendar |
| corporate_events, market_breadth_daily, spy_skew_daily, implied_correlation_daily, option_volume_daily, news_mentions_daily, iv_daily, option_greeks_daily, holdings_option_candidates | `morning`, after the loads | `derive.py`, `build_iv_daily.py`, `build_gold.py --tables implied_correlation_daily`, `--tables option_greeks_daily`, `--tables holdings_option_candidates` |
| options_eod | `option_snapshots`, weekdays 15:30 | option_snapshots |
| option_bars_1m, stock_bars_1m, option_intraday_daily, stock_bars_1h | `nightly_minute_bars`, weekdays 21:05 | option_bars_1m, stock_bars_1m, then the minute gold |
| securities, security_identity, issuer_ticker_map, sec_entities, financial_facts, sec_filings, insider_transactions, profiles, earnings_events, dividends, yahoo_actions, analyst_rating_changes, analyst_consensus, top_holders, holder_breakdown, fund_profiles, sp500_constituents, sp500_changes | `weekly`, Saturday 06:05 | identities, asset_lookup, sec_tickers, sp500, sec_bulk_financials, sec_bulk_filings, sec_entities, insider_bulk, profiles, earnings, dividends, analysts, fund_profiles |

Each job runs as a Dagster run (since 2026-12-04; `scripts/<job>.sh` is the manual fallback). Both write
`data/logs/<job>.log` (§0 "Processes and logs").

#### Check

```bash
.venv/bin/python scripts/check_data.py --quick 2>&1 | grep stale
# one check's SQL, to run through the MCP query tool
.venv/bin/python -c "import contracts; [print(q) for n, _, q in contracts.FRESHNESS_CHECKS if n.startswith('prices:')]"
```

```sql
-- the last final session the sessions basis counts up to
SELECT max(trade_date) FROM lake.sessions WHERE (trade_date + TIME '20:15') AT TIME ZONE 'America/New_York' <= now();
-- catalog max vs real max for a big table (they must agree)
SELECT max(s.max_value::DATE) FROM __ducklake_metadata_lake.ducklake_file_column_stats s
JOIN __ducklake_metadata_lake.ducklake_data_file f USING (data_file_id, table_id)
JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = s.table_id AND t.end_snapshot IS NULL
JOIN __ducklake_metadata_lake.ducklake_column c ON c.table_id = s.table_id AND c.column_id = s.column_id AND c.end_snapshot IS NULL
WHERE f.end_snapshot IS NULL AND t.table_name = 'option_bars_1m' AND c.column_name = 'session_date';
SELECT max(session_date) FROM lake.option_bars_1m;
-- the morning open-interest listings (one observed_at, ~2M contracts, per weekday)
SELECT observed_at, count(*) FROM lake.option_contract_observations
WHERE observed_at > now() - INTERVAL 10 DAY GROUP BY 1 HAVING count(*) >= 100000 ORDER BY 1;
```

#### Expected

- On the normal schedule, 0 of the 39 checks fail at any hour (baseline 2026-12-02 05:43 UTC: `--quick` exit 0, 0
  errors).
- Catalog max = real max for every `FRESHNESS_FROM_CATALOG` table.
- Cost: catalog lookups, or a max over one small column (largest: prices.trade_date 3.6 MB; option_contract_observations
  groups 32M `observed_at` values in one 0.4 MB column).

#### Failure signatures → cause

- A whole `morning` group stale → the run failed or never ran:
  - `data/logs/morning.log` (`seed prices exit`, `daily bars worker exit`, a traceback before
    `check_data --quick exit`);
  - the `morning` run in the Dagster UI (a STOPPED schedule or a run still in flight skips a tick: §25.2);
  - `lake status` for failed jobs.
  - With no `check_data --quick exit` line for a weekday, nothing ran the check at all.
  - Only the open-interest steps abort the run; later steps log `== <step> exit N` and it goes on.
- Only the derived tables stale while their sources are fresh → `derive.py` or `build_iv_daily.py` failed or a table
  refused a partial build (`REFUSED` / `FAILED` in `morning.log`).
- `option_contract_observations` stale while `options_eod` is fresh → the morning `option_contracts` listing failed (the
  15:30 snapshot rows don't count); every missed morning is open interest lost for good.
- `treasury_yields` alone → the Treasury XML request failed or its format changed (`lake status | grep treasury`, the
  job's error). 1 behind after Columbus or Veterans Day is normal.
- Minute tables stale → the nightly run failed or didn't start (`data/logs/nightly.log`, the `nightly_minute_bars` run,
  `data/stop_minute_bars`, §18); minutes fresh but `option_intraday_daily` / `stock_bars_1h` stale → the minute gold
  step refused or failed (§20).
- Weekly tables stale on Monday/Tuesday → the weekly run didn't run or a source blocked it (`data/logs/weekly.log`,
  three parallel drains `asset_lookup,news`, `sec,yfinance`, `yfinance`): SEC 403 (~10 min block, `SEC_USER_AGENT`),
  Yahoo throttling (`YF_PAUSE_SECONDS`; its stages can run into Sunday).
  - One source's tables stale together points at that stage.
- `insider_transactions` newest `transaction_date` over 137 days old (45 days after a quarter ended) → that quarter's
  Form 345 set never loaded: compare the SEC data set page with the quarters in the queue (`insider_bulk:<quarter>:...`
  jobs).
- A check red on a normal schedule (after a holiday, before the morning run) → its lag is wrong for that calendar case:
  fix `contracts.FRESHNESS` and its row in [`docs/ETL.md`](ETL.md) 10.3.
- Nothing is red but nothing ran → check the heartbeat: every `check_data.py` run writes `data/check_data_last.json`
  (`heartbeat.py`: `finished_at`, `mode`, `exit_code` (2 = crashed), `errors`, `warnings`, `failing`).
  - Duck Pond's home page (red pill) and `/issues` (red banner) and lake-ops `status.py` flag it when it is missing,
    the last run exited non-zero, or it is older than 26 h (74 h on Saturday, Sunday, Monday ET).
  - Stale → the morning run didn't reach `check_data` (`morning.log`, §0).
- `newest` NULL on a catalog-read table that has rows → all its rows are still inlined in the catalog (a tiny local
  lake; prod flushes them every maintenance pass).

## 22. `option_bars_clean`: one row per contract and session

#### Purpose

The daily option bars every consumer reads (Optlab, `spy_skew_daily`, the lake-query chain and delta scripts), with
tickers, sessions and DTE resolved. Cboe's index roots with an overnight (GTH) session trade from the evening before a
session; Alpaca dates those daily bars by the calendar day, so bronze `option_bars` has SPX/SPXW/SPXO/XSP/VIX/VIXW bars
dated Sundays and holidays (Thanksgiving 2026-11-26: 4,015). Both that bar and the session's own bar map to the same
`session_date`.

#### Code

- `lake_views.py` `VIEWS['option_bars_clean']`: two `UNION ALL` branches. Roots not in `sqlparts.GTH_ROOTS` pass row for
  row (filters on contract, root and `bar_date` push into the scan). GTH roots are grouped by (contract, session): open
  = open of the earliest bar, close = close of the latest, high max, low min, volume and trade_count summed, vwap
  volume-weighted (a single bar keeps its own vwap), `bar_date` = the latest bar's date.
- `sqlparts.py` `GTH_ROOTS`, `INDEX_ROOTS`, `INDEX_ROOT_TICKER`.
- `contracts.py` `LAKE_CHECKS`: the error check for non-session bars of other roots, the warn check listing the GTH
  ones.

#### Invariant

- `(contract, session_date)` is unique.
- Per (root, session), sum(volume) and sum(trade_count) equal those of `silver.option_bars` mapped to the next session
  (nothing dropped by the merge).
- Non-GTH rows equal the silver bars one to one (`bar_date = session_date`).

#### Check

```sql
-- duplicates (must be 0); the root filter keeps it to the ~2.9M index bars
SELECT count(*) FROM (SELECT contract, session_date FROM lake.option_bars_clean
  WHERE root IN ('SPX','SPXW','SPXO','XSP','VIX','VIXW') GROUP BY 1, 2 HAVING count(*) > 1);
-- rows merged away: silver index bars minus view rows (both over the same roots)
SELECT (SELECT count(*) FROM lake.silver.option_bars WHERE underlying IN ('SPX','SPXW','SPXO','XSP','VIX','VIXW'))
     - (SELECT count(*) FROM lake.option_bars_clean WHERE root IN ('SPX','SPXW','SPXO','XSP','VIX','VIXW')) AS merged;
-- one merged session: Labor Day 2026 (Sunday 09-06 + Monday 09-07 overnight + Tuesday 09-08)
SELECT bar_date, session_date, open, high, low, close, volume, trade_count FROM lake.option_bars_clean
WHERE contract = 'SPXW260908C07700000' AND bar_date BETWEEN DATE '2026-09-01' AND DATE '2026-09-08';
```

#### Expected (baseline 2026-11-29, bars through 2026-11-26)

- 0 duplicates. Before the fix: 54,721 duplicate (contract, session) groups, 57,514 extra rows over all history (30,445
  groups from 2026-08-01).
- Index-root rows (all 14 `INDEX_ROOTS`; only GTH roots merge): 2,894,694 → 2,837,180 (−57,514); volume 990,392,403 and
  trade_count 256,222,277 unchanged, and unchanged on each of 2,777 (root, session) pairs (225 had merges).
- Silver GTH bars: SPXW 1,415,191 (43,319 off-session, from 2025-07-04), SPX 816,615 (4,391, from 2024-03-17), XSP
  543,693 (16,169), VIX 87,275 (906), VIXW 23,358 (538), SPXO 1,234 (25).
- SPXW260908C07700000 on 2026-09-08: one row, open 27.27 (Sunday bar), high 31.0 (Monday), low 0.01, close 0.04
  (Tuesday), volume 215,665 = 121 + 1,278 + 214,266, trade_count 84,695, `bar_date` 2026-09-08.
- SPXW261204P06950000 on 2026-11-23: open 111.27 (Sunday 11-22), high 114.0, low 37.0, close 41.5, volume 8,911 = 5 +
  8,906, vwap 48.4208.
- SPX261218C06900000: the Thanksgiving bar (2026-11-26) is session 2026-11-27 on its own until the 11-27 half-day bar
  loads, then the two merge.
- Cost (warm, one process): one contract over 60 days 0.06 → 0.07 s (AAPL), 0.06 → 0.09 s (SPXW); a one-day chain by
  ticker with its contract ranges 0.04 → 0.06 s (AAPL), 0.05 → 0.14 s (SPX + SPXW); every bar of one `bar_date` 0.06 →
  0.24 s (the GTH branch groups all ~2.9M GTH bars: a `bar_date` filter can't pass the GROUP BY).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Duplicates again | A root with overnight bars that isn't in `sqlparts.GTH_ROOTS` (check `contracts.py`'s warn check for new roots), or bars of two feeds for one contract and day (bronze key is `(contract, trade_date, feed)`; only `historical` exists today). |
| Merged volume ≠ silver per session | A GTH bar on a date past the calendar's last session (session_date NULL groups every such bar of a contract), or a change in the ASOF join. |
| A filter on `bar_date` = a Sunday or holiday returns nothing for a contract that traded the next session | Expected: the merged row carries the latest `bar_date`. |
| Optlab index baselines moved after this change | Expected: Optlab's `Store.paths()`, `vol_paths()` and `market_options` kept the last bar of a session (regular-session OHLC and volume); they now get the merged open/high/low and the summed volume (close unchanged). |

## 23. `option_greeks_daily`: per-contract IV and greeks

#### Purpose

Black-Scholes IV, delta, gamma, vega and theta per option contract and session, so delta-targeted strike picks and
per-contract IV are a lookup instead of a solve on read (Optlab, lake-query).

#### Code

- `greeks_gold.py`: `spot_sql` (raw close, index levels, trailing dividend yield), `input_sql` (bars from
  `option_bars_clean`, rate per (session, dte)), `solve_iv` / `greeks` (numpy), `_full` (contract-range chunks → local
  Parquet staging → one transaction), `_incremental` (arrival watermark, plus sessions a late rate curve overtook:
  `gold_build.stale_asof_keys` on `r_asof`, last 90 days), the `--check` / `--time-chunk` read-only CLI.
- `scripts/build_gold.py` (`MODULES`), the `morning` job (the step after `iv_daily`), `contracts.FRESHNESS`
  (`'sessions', 1`).

#### Invariant

- `(contract, trade_date)` is unique; every row has `close > 0`, `dte` 0–730, a root not ending in a digit and not VIX /
  VIXW.
- `iv` NULL ⇔ every greek NULL. Where `iv` is set: calls 0 < delta < e^(−qT), puts −e^(−qT) < delta < 0, gamma and
  vega > 0.
- ATM IV interpolated to 30 days agrees with `iv_daily.iv30` (same strike rule) within 2 vol points on ≥ 90% of
  ticker-sessions.

#### Check

```sql
-- duplicates over the last 5 sessions (must be 0)
SELECT count(*) FROM (SELECT contract, trade_date FROM lake.option_greeks_daily
  WHERE trade_date >= (SELECT min(trade_date) FROM (SELECT trade_date FROM lake.sessions WHERE trade_date <= current_date
                       ORDER BY 1 DESC LIMIT 5)) GROUP BY 1, 2 HAVING count(*) > 1);
-- NULL rate, spot coverage and delta bounds for a few tickers over the last 20 sessions
SELECT ticker, count(*) AS rows, avg((iv IS NULL)::INT) AS iv_null, avg((spot IS NULL)::INT) AS no_spot,
       count(*) FILTER (WHERE (iv IS NULL) <> (delta IS NULL)) AS null_mismatch,
       count(*) FILTER (WHERE kind = 'C' AND NOT delta BETWEEN 0 AND 1 OR kind = 'P' AND NOT delta BETWEEN -1 AND 0) AS bad_delta
FROM lake.option_greeks_daily WHERE ticker IN ('SPY', 'AAPL', 'SPX') AND trade_date >= current_date - 30 GROUP BY 1;
```

```sql
-- sessions of the last 90 days priced on an older curve than rates_daily now has (must be 0 after a morning run)
SELECT g.trade_date, min(g.r_asof) AS used, any_value(r.yield_date) AS now_have, count(*) AS rows
FROM lake.option_greeks_daily g JOIN lake.rates_daily r USING (trade_date)
WHERE g.trade_date >= current_date - 90 GROUP BY 1 HAVING min(g.r_asof) IS DISTINCT FROM any_value(r.yield_date) ORDER BY 1;
```

Expected: 0 rows after a morning run.

Agreement with `iv_daily` and put-call delta parity:
`.venv/bin/python greeks_gold.py --check --tickers SPY,AAPL,SPX --sessions 20` (read-only; it computes from
`option_bars_clean`, so it tests the code, not the stored rows).

#### Expected (dry run 2026-11-29, sessions 2026-10-29 .. 2026-11-25)

- SPY 116,074 / AAPL 31,516 / SPX 264,887 rows; `iv` NULL 5.2% / 7.2% / 4.8% (AAPL calls 10.6%: deep in-the-money calls
  below the European value); no missing spot.
- 30-day ATM IV vs `iv_daily.iv30`: 20 of 20 sessions within 2 vol points for each, median |diff| 0.0006, max 0.0016.
- Median |call delta − put delta − e^(−qT)| per strike and expiry: AAPL 0.013, SPX 0.015, SPY 0.015 (0.004 / 0.012 /
  0.010 within 5% of spot); p90 0.08–0.10.
- Average q: SPY and SPX 0.0103, AAPL 0.0030. r ≈ 0.041 (`rates_daily` ended 2026-11-06 at the time: the latest curve is
  carried forward).
- Full build (read-only dry run, `DUCKDB_MEMORY_LIMIT=4GB`): 38 chunks, 182,945,919 rows, 7,210 tickers, 11 min 17 s,
  peak RSS 4.9 GB; ~40 B/row, ~7.2 GB.
  - 2026-11-30 (`build_gold.py --dry-run --full`, same rows and tickers): `GOLD_WORKERS=1` 5 min 46 s / 7.3 GB RSS at
    `DUCKDB_MEMORY_LIMIT=6GB`; `GOLD_WORKERS=3` 3 min 35 s / 12.4 GB at 10GB (4 min 32 s at 6GB: the workers share one
    limit).
  - A run far slower than that with workers > 1 → the memory limit is too small for that many chunks at once
    (spilling); lower `GOLD_WORKERS` or raise the limit.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `iv` NULL on most rows of a session | `spot` NULL (prices or `index_prices` not loaded for it yet: the next run retries the last 5 sessions) or `r` NULL (`rates_daily` empty before that session). |
| `iv` NULL on most rows of one ticker | No price under that symbol (an unmapped OCC root; `option_bars_clean.ticker` = the root) or an index whose level is missing from `index_prices` (the `sqlparts.INDEX_SPOT` symbol: DJI for DJX, OEX for OEX/XEO, loaded since wave 5). |
| IVs off by a constant for a ticker after a split | Its trailing dividends are on the pre-split basis (q too high) until a year has passed; rare, small. |
| An incremental run that scans all ~183M option bars, spills for long and fails (exit 2, temp-directory limit or full disk) | A bar-date bound became a TIMESTAMP and lost file pruning (§25.3). The bounds in `_incremental` and the `--check` path are computed in Python as DATEs; keep them so. |
| Stale table, freshness error | The morning step failed (`data/logs/morning.log`, `== <ts> build_gold option_greeks_daily exit N`); a REFUSED line means a build looked partial (full build under 100M rows / 3,000 tickers, or < 90% of what it replaces). |
| `r_asof` < the session's `rates_daily.yield_date` after a morning run | The late-rate refresh did not run (morning.log has no `sessions ... re-derived whole` line) or the session is older than 90 days (`GREEKS_LATE_RATE_DAYS`); a stale session within the window that persists across runs is a bug. |
| Old rows not updated after a change | Expected for revised `rates_daily` values under an existing date, dividends and splits (incremental runs follow `option_bars` arrivals, missing spots and newer curve dates): run `build_gold.py --tables option_greeks_daily --full`. |

## 23a. `holdings_option_candidates`: covered-call / short-put screener on the holdings

#### Purpose

A daily list of covered calls and short puts on the holdings in `overrides/holdings.csv`: per holding, kind, target DTE
(30, 45) and target |delta| (0.15, 0.20, 0.30) the nearest listed contract, with premium, yield, liquidity, the vol
regime and an earnings-in-life flag. Read it in `notebooks/holdings_screener.py` or the Catalog.

#### Code

- `stock_lake/gold/holdings_gold.py`: `read_holdings` (CSV), `PICK_SQL` (nearest expiry per target DTE with `MIN_CHAIN`
  priced contracts, then nearest |delta|), `SELECT_SQL` (volume, open interest, iv rank, rv20, earnings), `build`
  (guards, one-transaction replace).
- `scripts/build_gold.py` (`MODULES`), the `morning` job (`build_gold holdings_option_candidates`, after
  `option_greeks_daily`; the fallback `scripts/morning.sh` keeps the same line), `contracts.FRESHNESS` (`as_of_date`,
  `'sessions', 1`).

#### Invariant

- One `as_of_date` in the table, equal to the newest `option_greeks_daily.trade_date` for the holdings after a morning
  run; at most 12 rows per holding; `(symbol, kind, target_dte, target_delta)` unique.
- Every row: `dte > 0`, `premium > 0`, `sign(delta)` = +1 for `C`, −1 for `P`; `abs(delta)` is the nearest to
  `target_delta` among that expiry's priced contracts in `option_greeks_daily`.
- The symbols are a subset of the CSV's; a missing one has no option chain on `as_of_date` (the build logs
  `no option chain on <date> for ...`).

#### Check

```sql
SELECT as_of_date, count(*) AS rows, count(DISTINCT symbol) AS holdings, count(open_interest) AS with_oi,
       count(*) FILTER (WHERE kind = 'C' AND delta <= 0 OR kind = 'P' AND delta >= 0) AS bad_sign,
       max(abs(abs(delta) - target_delta)) AS worst_delta_gap, count(*) FILTER (WHERE earnings_in_life) AS earnings_in_life
FROM lake.holdings_option_candidates GROUP BY 1;
-- greeks' newest session for the holdings (must equal as_of_date after a morning run)
SELECT max(trade_date) FROM lake.option_greeks_daily
WHERE ticker IN ('SPY', 'AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META') AND trade_date >= current_date - 10;
```

#### Expected

Read-only dry run against prod 2026-12-05, as of 2026-12-03, the seeded 7 holdings. The table itself is not in prod
until the first `morning` run after #70, and until then `Table ... does not exist` is expected.

- 84 rows, 7 holdings, 84 with open interest (dated 2026-12-02), iv30 and rv20; 0 bad signs; worst delta gap 0.032.
- Every pick at 28 DTE (2026-12-31) or 43 DTE (2027-01-15).
- No earnings inside any life (next: MSFT and META 2027-01-27, AAPL 01-28).
- Top yield: NVDA NVDA261231P00140000 (−0.285 delta, $4.50, 39.0% annualized), NVDA261231C00165000 (0.302, $4.00,
  34.6%).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Stale `as_of_date`, freshness error | The morning step failed (`data/logs/morning.log`, `== <ts> build_gold holdings_option_candidates exit N`), or `option_greeks_daily` did not advance (its own section). |
| `REFUSED: no candidates` | No holding had greeks on the newest session (greeks build failed or the CSV lists symbols without options). |
| `REFUSED: as of ... is older` | `option_greeks_daily` lost its newest session (rollback). |
| Table empty | `overrides/holdings.csv` has no data lines (by design; the freshness check fails while it is empty). |
| `<csv> missing; table left as it was` | The CSV is not in the image or checkout (it is tracked under `overrides/`). |
| `contract_volume` 0 on a picked contract | Its greeks row exists, so a bar for that session should too: check `silver.option_bars` for the contract on `as_of_date` (Sunday/holiday-dated index bars are not counted). |
| A pick far from its target delta (`worst_delta_gap` > 0.05) | A thin chain at that expiry; compare `delta` with `target_delta` before trading it. |

## 24. `ticker_history.py`: historical ticker → issuer CIK

#### Purpose

Resolve (ticker, date, company name) to the SEC issuer that used the ticker on that date, and to the lake symbol of its
prices, for tickers the lake has no security for (delisted before 2016, reused, renamed). Consumer: `sp500_gold.py`
(`lake_resolver()`, `fill_cik()`); any script can call `ticker_history.resolve(db, rows)` on a read-only lake (temp
tables only).

#### Code

`ticker_history.py` `STEPS` (temp tables `th_chain` → `th_raw` → `th_lin` → `th_cand` → `th_out`), `run(db)` for a
caller that fills `temp.th_in` itself. Tests: `tests/gold/test_ticker_history.py` (each strategy, the two-filer tie,
former-name dates, pre-EDGAR).

#### Invariant

Every input row comes back once (by `qid`); `cik` NULL ⇔ `method` NULL; a returned CIK filed a periodic report from 400
days before to 120 after the date; `name` / `name_prefix` answers had exactly one such CIK.

#### Check (read-only; `import collectors` first, then `Lake(..., read_only=True)`)

```python
import collections, sp500_gold as G
spells, stats = G.build(lk.db, dry_run=True)        # logs cik_<method> counts and no_cik
collections.Counter(s['cik_method'] for s in spells)
```

```sql
SELECT cik_method, count(*), count(*) FILTER (WHERE NOT in_lake) FROM lake.sp500_membership GROUP BY 1 ORDER BY 2 DESC;
```

#### Expected (dry run 2026-11-29, 1,282 sp500 inputs, ~20 s)

- lake_symbol 1,006, name 213, name_prefix 15, cik_lineage 10, unresolved 38.
- Spells: 873 of 902 with a CIK (wikipedia 503, lake_symbol 184, name 170, name_prefix 12, cik_lineage 4).
- 6 ticker answers yielded to the name (`note` '... gave CIK X, a company of another name then': AGN 2015, SUN 2012, EP
  2012, CPWR 2011, CB 2010, AN 1998).
- 4 kept with 'name matches another CIK' (PCG vs the utility subsidiary, MAA vs its operating partnership, BKR, MPC).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| A wrong `name` CIK | Two companies with the same normalized name, one of them not filing in the window (a later issuer took the name): check `sec_entities.former_names` dates; fix the consumer with an override, never loosen the tie rule. |
| Many NULLs after a load | `silver.sec_filings` or `sec_entities` empty or stale (the filing check passes nothing), or the input dates are pre-1996. |
| `lake_symbol` gives today's owner of a reused ticker | Its CIK also filed near the old date (a long-lived second issuer): the `note` usually names the right CIK. |

## 25. Platform: release gate, Dagster runs, SQL and catalog traps

Failure modes of the machinery around the tables rather than of one table. Setup and procedures:
[`docs/OPERATIONS.md`](OPERATIONS.md) (commands, jobs, cutover, fallback) and [`deploy/README.md`](../deploy/README.md)
(the Dagster stack).

### 25.1 Release gate: `N views differ from the deployed release`

#### Purpose

Views and table/column comments on a shared catalog change only through `lake deploy [--domain D]`, never as a side
effect of some writer starting from a worktree, an old image or a checkout with unmerged edits.

#### Code

- `lakekit/lake.py` `Lake.release_gate()`, `deployed_release()`, `pending_views()`, `sync_views()`,
  `sync_comments()`, `deploy()`.
- `lakekit/views.py` `release_hash()` (hash of every view definition and the table and column docs).
- `stock_lake/cli.py` `deploy()`.
- The `<alias>.main.lake_releases` table (`content_hash, git_sha,
  deployed_at, deployed_by`). Callers: `ship.sh sync-main` and `deploy/release.sh` (markets, then web).

#### Invariant

- A shared-catalog writer syncs views and comments only when its `release_hash()` equals the newest `lake_releases` row;
  otherwise it changes nothing and prints one stderr line per kind. A local (SQLite) lake always syncs.
- The `requires` guard still applies under the gate: a deploy leaves a view whose required table is empty as it was, and
  the next `derive.py` on the released code creates it.

#### Check

```bash
lake deploy --dry-run                  # release hash, deployed hash ("(same)" when equal), views/comments differing
lake deploy --dry-run --domain web
```

```sql
SELECT content_hash, git_sha, deployed_at, deployed_by FROM lake.main.lake_releases ORDER BY deployed_at DESC LIMIT 5;
```

#### Expected

On the main checkout after a merge and `ship.sh sync-main`: `(same)` and 0 views differing (or only views held by
`requires`, listed by name).

#### Failure signatures → cause

- `lake: N views differ from the deployed release; run \`lake deploy\`` in a writer's output → that process runs other
  view or doc code than prod.
  - In a worktree or a session with unmerged edits: expected, nothing was changed.
  - On the main checkout or in a Dagster run container: the release step was skipped (`ship.sh sync-main` or
    `deploy/release.sh` failed before `lake deploy`, or `main` moved without it), or uncommitted edits to
    `lake_views.py` / `contracts.py` / `lake_docs.py` / `sqlparts.py` / `table_docs/*.md` sit in the main checkout.
  - Deploy only the merged code: `lake deploy` from the clean main checkout (or rerun `release.sh`).
- A new view or column is missing on prod after a merge → same cause; `lake deploy --dry-run` shows it differing.
- `N views held until their tables have rows` after a deploy → expected for a new view over a table its build fills; it
  appears after the first `derive.py` (or the table's build step) on the released code.
- Deployed hash `(none: lake_releases is empty or missing)` → that catalog was never deployed; every writer leaves views
  alone until someone runs `lake deploy` there.

### 25.2 Dagster runs

#### Purpose

A scheduled job either ran to its end marker, or its failure is visible in the UI and in `data/logs/<job>.log`.

#### Code

`stock_lake/orchestration/` (`markets.py` plans, `platform.py`, `run_step.py`), `web_lake/orchestration.py`,
`deploy/dagster.yaml` (run queue, `lake/job` limit 1 per job, pools at op granularity, run monitoring),
`stock_lake/ops/dagster_state.py`.

#### Check

```bash
.venv/bin/python stock_lake/ops/dagster_state.py            # active runs, run containers, schedules
docker ps -a --filter label=dagster/run_id --format '{{.Names}}\t{{.Status}}\t{{.Label "dagster/job_name"}}'
docker exec lake-orch-dagster-webserver-1 dagster schedule list -w /opt/dagster/dagster_home/workspace.yaml -l markets
grep -E '^== .* exit [1-9]' data/logs/morning.log | tail     # failed steps (same format from Dagster and the fallback scripts)
```

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| A schedule tick produced no run | The schedule is STOPPED (the platform and web schedules start stopped unless enabled), or a run of the same job is still queued or running (`lake/job` limit 1; `maintain_small` also skips while `maintain_full` runs). The UI's schedule page lists skipped ticks with the reason. |
| A run sits QUEUED | `max_concurrent_runs` (8) reached, or its `lake/job` tag already has a run in flight. |
| A step waits inside a STARTED run | Its pool (`gold_writer`, `maintenance`, `web_gold`, all 1) is held by another run's op; e.g. the morning `derive` waits for a weekly `derive`. The UI's concurrency (pools) page lists the holders. |
| A named pool without its limit after a rebuild | `release.sh` didn't reach `set_pools`. |
| A run marked failed with "container ... not running" or a start timeout | Run monitoring: the container died (OOM kill at the location's `mem_limit`, docker restart, manual kill) or didn't start in 300 s. The container stays for 24 h (`docker logs <name>`), then `prune_run_containers` removes it. |
| A run failed at `dagster/max_runtime` | The job ran over its cap (morning 90 min, nightly 14 h, weekly 48 h, load_web_events 30 min); a `weekly run stopped` marker is written for weekly. Look at the last `== ... exit` line before it in the job's log for the step that ran long. |
| A step's exit is non-zero but the run is green | A soft step (`soft=True`): only the open-interest steps of `morning` and the `option_snapshots` steps are hard. Judge the run by its log lines. |
| `data/scratch/<run_id>/` left behind | That run was killed mid-step; safe to delete once no run with that id is active. |

### 25.3 `DATE - INTERVAL` is a TIMESTAMP: lost file pruning

#### Invariant

A filter on a DATE column compares it with a DATE. In DuckDB `DATE 'x' - INTERVAL 7 DAY` is a TIMESTAMP, so
`bar_date >= DATE 'x' - INTERVAL 7 DAY` casts the column per row and DuckLake can no longer skip files by their min/max
stats: the query reads the whole table. `option_greeks_daily`'s incremental build hit this on 2026-11-30 and 12-01 (all
~183M option bars, spilled until the disk filled, exit 2; fixed in PR #54).

#### Check

Write `DATE 'x' - 7` (DATE − INTEGER is a DATE) or compute the bound in Python; to confirm pruning, `EXPLAIN ANALYZE`
the query and compare the rows scanned with a run without the bound.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| An incremental gold step that normally takes seconds runs for many minutes, spills (`data/scratch/...`) and fails at `DUCKDB_MAX_TEMP` (default 8GB) with an out-of-space / temp-directory error | Look for `- INTERVAL` or `+ INTERVAL` applied to a DATE in the step's WHERE clause. |

### 25.4 Catalog attach: a quoted DSN

#### Invariant

`lakekit.lake.attach_domain()` embeds the catalog DSN in `ATTACH '...'` with single quotes doubled. A prefixed domain's
DSN (web: `WEB_DUCKLAKE_PG` + `WEB_PGPASSWORD`) carries `password='...'`, which ended the string literal before PR #61.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `Parser Error` at `ATTACH` for one domain only (`lake deploy --domain web`, the web loader, `maintain_lake.py --domain web`) while markets attaches | The quoting was lost, or a DSN or `DATA_PATH` was spliced into SQL elsewhere without it. Never print the DSN to debug it; check that `WEB_DUCKLAKE_PG` has no password of its own and `WEB_PGPASSWORD` is set. |

## 26. Web domain: collector, buffer loader, web gold

#### Purpose

First-party web events: apps POST to the collector, which buffers them in Postgres; a Dagster job moves them into the
`web` catalog (bronze → silver → gold). Layout and setup: [`docs/ETL.md`](ETL.md) "The web domain",
[`docs/OPERATIONS.md`](OPERATIONS.md), [`deploy/README.md`](../deploy/README.md).

#### Code

- `web_collector/app.py`: `POST /v1/events` (bearer key per app, hashed in `COLLECTOR_KEYS`; all-or-nothing batch
  validation; idempotent on `event_id`), `GET /healthz` (process up), `GET /readyz` (Postgres reachable within 3 s).
  - `app_from_env()` keeps the process up when the Postgres settings are missing (pointed at 127.0.0.1:1), so
    `/healthz` stays 200 and `/readyz` and every POST answer 503.
  - Container `web-collector` (compose project `lake-orch`, `deploy/compose.collector.yaml`, 127.0.0.1:8780, JSON log
    lines, never payloads or keys).
- `web_lake/loader.py` `load_buffer()`: reads `ingest.events_buffer` (db `web_ingest`, env `WEB_INGEST_PG` +
  `WEB_INGEST_PGPASSWORD`) up to the `max(id)` it sees at start, upserts each batch into `web.bronze.events` on
  `event_id` with one `loaded_at` per batch, and deletes exactly those ids from the buffer only after the lake commit.
  Reads only the repo's own `.env` (a worktree run gets a local lake).
- `web_lake/silver.py` (`silver.events`: reject rules, one row per `event_id`, payload as JSON; `silver.quarantine`),
  `web_lake/gold.py` (`gold.sessions`, `gold.daily_active`; watermark `max(max_loaded_at)`, `OVERLAP` 1 h,
  `LOGIC_VERSION`, refusal under 90% on a full rebuild).
- `web_lake/orchestration.py`: `load_web_events` (every 10 min, gold op in pool `web_gold`, cap 30 min) and
  `maintain_web` (hourly :45); log `data/logs/web.log` / `maintain_web.log`.

#### Invariant

- An event accepted with 202 is in the buffer or in bronze, never lost and never in bronze twice (bronze key
  `event_id`).
- After a `load_web_events` run the buffer holds only events that arrived during the run.
- Gold keys whose events loaded before the last run are summarized from all of their events.

#### Check

```bash
curl -s 127.0.0.1:8780/healthz; curl -s 127.0.0.1:8780/readyz      # {"status": "ok", "db": "up"}
docker logs --tail 50 lake-orch-web-collector-1                    # JSON lines: status, app, events, accepted, duplicate
tail -20 data/logs/web.log                                         # `loaded N events ...` or `buffer empty`, `== ... web gold exit 0`
lake deploy --dry-run --domain web
```

```sql
-- through a read-only lakekit.Lake of web_lake.domain.WEB (the stock-lake MCP server attaches only `lake`)
SELECT app, count(*) AS events, max(received_at), max(loaded_at) FROM web.bronze.events GROUP BY 1;
SELECT rule, count(*) FROM web.silver.quarantine GROUP BY 1;
SELECT (SELECT max(max_loaded_at) FROM web.gold.sessions) AS sessions_wm,
       (SELECT max(max_loaded_at) FROM web.gold.daily_active) AS daily_wm,
       (SELECT max(loaded_at) FROM web.bronze.events) AS bronze_newest;   -- equal after a run
```

#### Expected

`/readyz` 200; `web.log` shows one `load` and one `gold` block every 10 min, each ending in `exit 0`; the gold
watermarks equal bronze's newest `loaded_at` after a run. (Smoke-tested end to end on 2026-12-02.)

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `/healthz` 200 but `/readyz` 503 `{"db": "down"}` (and POSTs 503 `buffer unavailable; retry later`) | The collector can't reach the `web_ingest` database: `WEB_INGEST_PG` / `WEB_INGEST_PGPASSWORD` missing or wrong in `deploy/.env` (log line `postgres settings: ...` at start), or the ci-runners Postgres is down. Clients retry; the events are not lost if they do. |
| The `web-collector` container doesn't exist after a release | `release.sh` starts it only when `COLLECTOR_KEYS` and `WEB_INGEST_PG` are set in `deploy/.env` (`web-collector not started: ...` in its output). |
| Every POST 401 | The key isn't in `COLLECTOR_KEYS` (a new key needs a collector restart); a log line `COLLECTOR_KEYS is empty` at start means none are configured. |
| `load_web_events` fails with `WEB_INGEST_PG (or WEB_INGEST_PGHOST + WEB_INGEST_PGUSER) is not set` | The run container's `/app/.env` lacks the buffer settings. |
| `Parser Error` at ATTACH | §25.4. |
| The buffer grows while runs succeed | Each run reads only up to the `max(id)` it saw at start, so a backlog drains over several runs; a run killed at its 30 min cap after a lake commit but before the delete reloads that batch next time (an upsert: no duplicates). |
| Gold behind bronze | The gold op failed (`web gold exit 1`, a `FAILED` or `REFUSED` line in `web.log`) or waited on pool `web_gold`; `python -m web_lake.loader gold --full` rebuilds it (writes the web catalog). |
| Events in `silver.quarantine` with `occurred_in_future` | A client clock more than a day ahead; bronze keeps them. |
| Counts too high for an old session after an event was re-sent with another `session_key` | Known limit (the old key keeps counting it until `--full`). |

## 27. `optionsdx_spx_eod` / `optionsdx_spx_quotes`: SPX end-of-day quotes from OptionsDX files

#### Purpose

Real SPX bid/ask at 16:00 ET for 2010-2023 (no 2014, no 2021-01..06), so the SPX put-income studies can sell at the
bid and buy at the ask, crash years included. Static history from files the user downloaded from optionsdx.com
(personal use, not for redistribution; never commit or copy the files). Read `lake.optionsdx_spx_quotes`.

#### Code

- `stock_lake/ops/load_optionsdx.py` (`lake optionsdx --dir D [--months YYYYMM,...] [--dry-run]`): `read_month` (DuckDB
  `read_csv` all_varchar, explicit casts, long format, the header/month/size/volume/duplicate checks), `main`
  (per month: DELETE the month's quote dates, `lake.load(..., append=True)`, then `sync_views()`).
- `lake.TABLES['optionsdx_spx_eod']`, `SORTED_BY`, `PARTITIONED_BY` (`year(quote_date)`); the `optionsdx_spx_eod` rules
  in `contracts.RULES`; the `optionsdx_spx_quotes` view in `lake_views.py` (`settlement_inferred`,
  `settlement_date`, `settlement_value` from Cboe's SET and the SPX close in `silver.index_prices`, §9);
  `table_docs/16_optionsdx.md`. No stage, no schedule, no `contracts.FRESHNESS` entry (static).

#### Invariant

- Bronze rows = 2 × the files' data lines, per `source_file`; no duplicate `(quote_date, expiration, strike, kind)`;
  every `quote_date` inside its file's month; one `retrieved_at` per load run.
- Silver = bronze minus `quote_date_not_a_session` and `quote_crossed` (and the other rejects, 0 on these files).
- `optionsdx_spx_quotes` has the silver row count; `settlement_inferred = 'AM'` only on monthly expirations (and 2010
  Thursdays).
- `settlement_value` is SET on `settlement_date` for AM rows and the SPX close on `expiration` for PM rows; NULL only
  for the listed cases (column comment).
- A rerun of any month changes nothing but that month's `retrieved_at`.

#### Check

```sql
SELECT year(quote_date) AS y, count(*) AS n_rows, count(DISTINCT quote_date) AS n_days,
       round(100 * avg((bid > 0)::INT), 2) AS pct_bid_pos, count(*) FILTER (WHERE ask < bid) AS crossed
FROM lake.optionsdx_spx_eod GROUP BY 1 ORDER BY 1;
SELECT rule, count(*) FROM lake.silver.quarantine WHERE table_name = 'optionsdx_spx_eod' GROUP BY 1;
SELECT count(*) FROM (SELECT 1 FROM lake.optionsdx_spx_eod GROUP BY quote_date, expiration, strike, kind HAVING count(*) > 1);
SELECT settlement_inferred, count(*), count(DISTINCT expiration) FROM lake.optionsdx_spx_quotes GROUP BY 1;
SELECT settlement_inferred, string_agg(DISTINCT expiration::VARCHAR, ' ') AS no_value
FROM lake.optionsdx_spx_quotes WHERE settlement_value IS NULL GROUP BY 1;
```

Raw side: `.venv/bin/python -m stock_lake.cli optionsdx --dir /home/you/data/optionsdx/extracted --dry-run` prints lines and rows per
file without opening the lake.

#### Expected

Full load of the 150 files into a local SQLite lake, 2026-12-06 (prod not loaded yet): 27,921,126 bronze rows, 3,127
quote dates; silver 27,759,018 rows, 3,115 dates; quarantine `quote_date_not_a_session` 161,756, `quote_crossed` 352;
flags `bid_zero` 1,833,875, `quote_missing` 21,889; 0 duplicate keys; view 27,759,018 rows, `AM` 10,840,786 rows on
217 expirations. Prod, 2026-12-06: view 27,759,018 rows; `AM` 10,877,428 rows on 220 expirations, `PM` 16,881,590 on
1,499. `settlement_value` NULL (with SET loaded) on 8 AM expirations: 2010-04-01, 2010-11-25, 2010-12-23 (no
settlement_date), 2020-10-16 (no SET), 4 LEAPS 2026-2029; and on 6 PM ones: 2018-12-05 and five Sunday dates in 2019.
Before SET is loaded every AM row is NULL.

| Year | Rows | Quote dates (silver) | % bid > 0 | Crossed |
|---|---|---|---|---|
| 2010 | 466,496 | 250 (250) | 90.00 | 0 |
| 2011 | 496,764 | 245 (245) | 90.64 | 0 |
| 2012 | 649,212 | 250 (248) | 89.36 | 0 |
| 2013 | 822,544 | 252 (252) | 89.29 | 0 |
| 2015 | 1,969,414 | 252 (252) | 92.06 | 1 |
| 2016 | 1,881,192 | 251 (251) | 91.40 | 1 |
| 2017 | 2,047,210 | 250 (250) | 91.53 | 1 |
| 2018 | 2,765,118 | 252 (251) | 94.02 | 0 |
| 2019 | 2,904,524 | 247 (247) | 92.80 | 0 |
| 2020 | 3,473,554 | 250 (250) | 94.31 | 0 |
| 2021 (07..12) | 2,243,712 | 123 (123) | 93.88 | 0 |
| 2022 | 4,183,220 | 256 (247) | 95.61 | 349 |
| 2023 | 4,018,166 | 249 (249) | 95.00 | 0 |

Load: ~112 s for all 150 files into a local lake (~1 s per 2022 month); 1.21 GB of Parquet (zstd 9, ~43 bytes a row;
2010: 19 MB, 2022: 185 MB).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `unexpected header` | Not an OptionsDX SPX EOD file, or the vendor changed its columns: compare with `RAW` in the loader. |
| `N rows with a quote date outside YYYYMM` | The file holds another month (renamed file): its delete would miss rows. Fix the file name. |
| `sizes not in 'B x A' form`, `fractional volumes`, `keys appear more than once` | New vendor format; nothing was written for that month. Inspect the lines, extend the loader. |
| A month's rows doubled | Not possible through the loader (delete then append); a second writer appended. Rerun the month. |
| Rows missing for a month after a failed run | The delete committed and the append failed: rerun `--months YYYYMM`. |
| `optionsdx_spx_quotes` missing after a prod load | View held (table was empty at `lake deploy`) and the loader's `sync_views()` ran on code other than the deployed release: run `lake deploy` from the main checkout. |
| Quarantine `quote_date_not_a_session` grows | A newly added month dates holidays (as 2022 does). Expected; read silver. |
| A backtest settles AM monthlies at the expiration-day 16:00 quote | Wrong: AM rows settle on the opening value (`settlement_value`); the Friday rows of AM monthlies (2016-09 on) repeat the Thursday quotes (deep ITM calls imply the Thursday close, a median 1.9 points off it on 74 expirations 2016-09..2023; 8.8 off SET). |
| `settlement_value` NULL on every AM row | SET not loaded in `index_prices` (§9), or the view sync held the old definition. |

## 28. `dolthub_option_chain` / `dolthub_option_quotes`: option chains from DoltHub

#### Purpose

Free, public-domain end-of-day bid/ask, IV and greeks for SPY from 2019 (DoltHub `post-no-preference/options`,
table `option_chain`), so SPY option studies can price fills on quotes instead of trades. Hand-run history; more
symbols (QQQ ...) later with the same command. Read `lake.dolthub_option_quotes`.

#### Code

- `stock_lake/ops/load_dolthub.py` (`lake dolthub --symbol S [--from D] [--to D] [--reload] [--dry-run]`): `query`
  (SQL API through `collectors.http_get`, generic User-Agent, 1 s pause, retries a non-`Success` answer),
  `date_rows` (one calendar day), `main` (per month: skip if loaded after the month ended, fetch every day, DELETE the
  month's rows for the symbol, `lake.load(..., append=True)`, then `sync_views()`).
- `lake.TABLES['dolthub_option_chain']`, `DEPTH`, `SORTED_BY`; the `dolthub_option_chain` rules in `contracts.RULES`; the
  `dolthub_option_quotes` view in `lake_views.py`; `table_docs/17_dolthub.md`. No stage, no schedule, no
  `contracts.FRESHNESS` entry.

#### Invariant

- No duplicate `(quote_date, act_symbol, expiration, strike, call_put)`; one `retrieved_at` per (symbol, month).
- Every bronze row equals the API's row for its key (decimals as DOUBLE, `call_put` as sent).
- Silver = bronze minus `quote_date_not_a_session` (and the other rejects, 0 so far); the view has the silver count.
- A rerun skips finished months; `--reload` of a month leaves its row count unchanged.

#### Check

```sql
SELECT act_symbol, year(quote_date) AS y, count(*) AS n_rows, count(DISTINCT quote_date) AS n_days,
       count(*) FILTER (WHERE bid = 0) AS bid0, count(*) FILTER (WHERE ask < bid) AS crossed
FROM lake.dolthub_option_chain GROUP BY ALL ORDER BY 1, 2;
SELECT rule, count(*) FROM lake.silver.quarantine WHERE table_name = 'dolthub_option_chain' GROUP BY 1;
SELECT count(*) FROM (SELECT 1 FROM lake.dolthub_option_chain
  GROUP BY quote_date, act_symbol, expiration, strike, call_put HAVING count(*) > 1);
```

Raw side: `lake dolthub --symbol SPY --from 2024-06-03 --to 2024-06-03 --dry-run` fetches one day without opening
the lake. One row: `curl -sG https://www.dolthub.com/api/v1alpha1/post-no-preference/options/master --data-urlencode
"q=SELECT * FROM option_chain WHERE date='2024-06-14' AND act_symbol='SPY' AND expiration='2024-08-02' AND strike=510 AND call_put='Put'"`
(bid 1.79, ask 1.82).

#### Expected

Local load of SPY 2020-03 and 2024-06, 2026-12-06 (prod not loaded yet): 2,448 bronze rows on 25 dates (2020-03: 1,094
rows, 13 dates; 2024-06: 1,354 rows, 12 dates: every other session), 3 expirations per date (14/28/60 DTE on 2020-03-16,
14/28/49 on 2024-06-14), 10 bid-zero rows, 0 crossed, 0 duplicate keys; silver 2,348 rows (`quote_date_not_a_session`
100: 2024-06-19); view median `spread_pct` 0.022; 5 of 5 sampled rows equal the API's; a rerun prints `already loaded`
with 0 requests. ~3 s per request (2020-03: 31 requests in 115 s).

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| `DoltHub query failed after 4 attempts (Error: context deadline exceeded)` | The query scanned too much: only per-date queries are fast (the key starts with `date`). DoltHub slow or down: rerun later; finished months are skipped. |
| `answer holds another date or symbol` | The SQL was not what the loader built, or the source changed its columns: inspect one answer. |
| HTTP 429 / 5xx in `data/apilog` | `http_get` backs off and retries; a run that still fails stops before its month's delete. |
| A month's rows missing after a failed run | The delete committed and the append failed: rerun that month with `--reload`. |
| `dolthub_option_quotes` missing after a prod load | View held (table empty at `lake deploy`) and the loader's `sync_views()` ran on code other than the deployed release: run `lake deploy` from the main checkout. |
| Quarantine `quote_date_not_a_session` grows | Source dates on Saturdays (2019) or holidays. Expected; read silver. |
| A month newer than the last run has no rows | The month was loaded before it ended and the source added days later: `--reload` that month. |

## 29. SEC fields: `sec_filing_items` / `earnings_releases_sec`, `insider_owners` / `insider_activity_roles`

#### Purpose

Two fields of files the SEC stages already read: 8-K item codes (Item 2.02 = earnings release, for every issuer,
delisted and former index members included, dated by EDGAR acceptance), and each Form 3/4/5 owner's role and the
filing's Rule 10b5-1 box (insider studies by officer vs director, planned vs discretionary sales).

#### Code

- `stock_lake/ingest/sources/sec.py`: `normalize_submission_items`, `parse_ownership_owners`; `h_sec_filings`,
  `h_insider_filings` load both tables. `stock_lake/ingest/bulk.py`: `h_sec_bulk_filings` (shard delete + append of
  `sec_filing_items`), `form345_owners`, `h_insider_bulk`. `pipeline.seed_bulk` `--reload` (key suffix
  `:reload-<today>`, cached zips re-parsed).
- `lake_views.py`: `earnings_releases_sec`, `insider_activity_roles`. `contracts.py`: `cik_not_canonical` on both
  tables, `FRESHNESS['sec_filing_items']` (9 days, weekly), check `insider_owners: transaction filing without an owner
  row (last 400 days)` (warn).
- Tests: `tests/ingest/test_batching.py::test_form345_owners_keep_every_owner_roles_and_10b5_1`,
  `tests/ingest/test_collectors.py::test_submission_items_*`, `test_parse_form4_owners_roles_and_10b5_1`.

#### Invariant

- Every `sec_filing_items` key is in `sec_filings` (same files, same job); `items` is never empty.
- Every `insider_transactions` filing has at least one `insider_owners` row, and its `reporting_owner_cik` is one of
  them (owner_index 0).
- `earnings_releases_sec.reaction_session` is never before the ET date of `accepted_at`, and is after it when
  `timing = 'after_close'`.
- `insider_activity_roles` has exactly the rows of `insider_activity` (a LEFT JOIN on a unique key).

#### Check (read-only)

```sql
SELECT count(*) FROM lake.sec_filing_items i ANTI JOIN lake.sec_filings f USING (issuer_cik, accession_number);  -- 0
SELECT count(*) FROM lake.insider_transactions t ANTI JOIN lake.insider_owners o
  ON o.accession_number = t.accession_number AND o.owner_cik = t.reporting_owner_cik;                           -- 0
SELECT count(*) FROM lake.earnings_releases_sec
  WHERE reaction_session < (accepted_at AT TIME ZONE 'America/New_York')::DATE
     OR (timing = 'after_close' AND reaction_session <= (accepted_at AT TIME ZONE 'America/New_York')::DATE);    -- 0
SELECT (SELECT count(*) FROM lake.insider_activity) = (SELECT count(*) FROM lake.insider_activity_roles);       -- true
-- coverage of S&P 500 member-years, Yahoo vs 8-K (former members)
WITH my AS (SELECT m.prices_symbol AS symbol, m.cik, m.end_date IS NULL AS cur, y.y FROM lake.sp500_membership m,
              range(2016, 2027) y(y)
            WHERE y.y BETWEEN year(greatest(m.start_date, DATE '2016-01-01')) AND year(coalesce(m.end_date, current_date)))
SELECT y, cur, count(*),
  avg((EXISTS (SELECT 1 FROM lake.earnings_latest e WHERE e.symbol = my.symbol AND year(e.earnings_date) = my.y
               AND e.earnings_date <= current_date))::INT) AS yahoo,
  avg((EXISTS (SELECT 1 FROM lake.earnings_releases_sec r WHERE r.issuer_cik = my.cik AND year(r.accepted_at) = my.y))::INT) AS sec
FROM my GROUP BY ALL ORDER BY cur DESC, y;
```

#### Expected (computed 2026-12-06 from the cached submissions zip of 2026-12-05 and Form 345 sets 2006q1..2026q3,
joined to prod read-only; refresh after the first prod load)

- `sec_filing_items` 3,369,188 rows (8-K 2,102,045). `earnings_releases_sec` 454,163 rows (2.02: 430,336; Item 12:
  23,827), 13,595 CIKs, 2003-04-25..2026-12-04; 162,485 with a symbol (from 2016: ~11.6k-16.6k a year); 34,039 with
  `days_since_prev` < 30.
- Yahoo match within 10 days on 111,506 rows; `same_session` on 104,507 (92-96% per year). Of the rest, Yahoo is
  mostly 1-6 sessions earlier (the press release went out before the 8-K was accepted).
- S&P 500 member-years with an earnings date: current members Yahoo 98.8-99.8%, 8-K 97.1-99.8%; former members
  Yahoo 38.9% (2016) to 65.4% (2024), 8-K 90.8-100%. 213 symbols removed since 2016-06: Yahoo has any earnings for
  106, 8-Ks for 203 (all with a CIK).
- `insider_owners` 4,874,337 rows, 4,496,561 filings; `aff_10b5_one` on 674,872 (66,079 TRUE). Buys (not duplicate):
  96.5% with a role; filed since 2023-04: box on 100%, 6.0% of buys and 54.0% of sells under a plan.
- Spot checks (EDGAR index pages / Form 4 XML, 2026-12-06): META 0001326801-22-000079 accepted 16:07:22 ET items
  2.02,9.01; CTXS 0001157523-16-005150 16:05:38 2.02,5.02,9.01; XLNX 0000743988-19-000009 16:32:00; ATVI
  0001104659-16-137046 16:23:26; AAPL 0000320193-21-000104 16:30:23. Owners: AMD 0000002488-24-000014 PENG VICTOR
  officer "President, AMD" 10b5-1 TRUE; 0000006769-24-000001 APACHE CORP + Apache Midstream LLC, both 10% owners;
  0000002178-24-000021 Roycraft Kevin J. director + officer "CEO & President"; XML and data set rows equal.

#### Failure signatures → cause

- `sec_filing_items` empty or stale (freshness error) → the weekly `sec_bulk_filings` ran old code, or never ran:
  `lake seed sec_bulk_filings --as-of <cached date> --reload` + worker (OPERATIONS "SEC 8-K items and insider owners
  backfill"). `earnings_releases_sec` stays HELD while the table is empty.
- `insider_owners: transaction filing without an owner row` warns for old quarters → the `--reload` backfill hasn't
  run; for new filings → a `REPORTINGOWNER.tsv` row without `RPTOWNERCIK`, or an `insider_filings` XML the owner
  parser rejected.
- `role` NULL on many recent lines → owners not loaded for those quarters (check `insider_owners` by accession year).
- `aff_10b5_one` NULL on 2023+ filings → a Form 345 file cached before SEC's July 2025 update of the 2023-2025 sets
  (delete it from `data/cache/form345` and `--reload` that quarter).
- `symbol` NULL on recent 2.02 filings of a listed issuer → its CIK has no `ticker_segments` issuer_cik (an
  `issuer_links` gap, or a reused ticker without periodic-filing evidence); see §19.

## 30. `cboe_options_daily` / `cboe_put_call_daily`: Cboe U.S. options market statistics

#### Purpose

Cboe's published daily options statistics for Cboe's own venue (`scope = 'cboe_venue'`; not every U.S. exchange):
call/put volume, open interest and put/call ratios per product family (total, index, equity, ETP, VIX, SPX + SPXW, small index products). The free source that carries
the SPX put/call ratio past OptionsDX's 2023-12-29 end (Optlab Options tab), and aggregate daily open interest per
product. Personal research use only (Cboe's terms, `docs/ETL.md` section 6 "Cboe"): never redistribute.

#### Code

- `stock_lake/ingest/sources/cboe.py`: `h_cboe_options` (daily JSON per session, `parse_daily`), `h_cboe_pc_archive`
  (9 CSV files, `parse_pc_csv`, columns found by header name). Registered in `collectors.HANDLERS`,
  `pipeline.STAGE_IDS` / `SOURCES['cboe']` (floor `CBOE_JSON_START` = 2019-10-07), `coverage.WINDOWED['cboe_options']`
  (31-day windows, final sessions only).
- `lake.TABLES['cboe_options_daily']`; `contracts.py`: `NORMALIZE` (product short keys), rules `not_a_session`,
  `trade_date_out_of_range`, `measure_unknown`, `negative_value`, `ratio_inconsistent` (reject),
  `total_not_calls_plus_puts` (flag); `FRESHNESS` (trade_date, sessions, 2). `lake_views.py`: `cboe_put_call_daily`
  (requires `cboe_options_daily`). Morning step: `scripts/morning.sh` and `stock_lake/orchestration/markets.py`
  (`seed cboe_options --start {d10}`, soft worker).

#### Invariant

- One silver row per (trade_date, product, measure, source); one gold row per (trade_date, product).
- A published `pc_ratio` is within 0.005 of puts / calls (Cboe rounds to 2 decimals); `total` = calls + puts.
- Daily JSON rows: 2019-10-07 onward, ~53 a session (26 products x 2 measures + XSP's ratio-only row).
- Gold SPX volume and open interest equal the JSON's 'SPX + SPXW' / 'SPX + SPXW + SPXO' block for that day.

#### Check (read-only)

```sql
SELECT source, count(*), min(trade_date), max(trade_date) FROM lake.cboe_options_daily GROUP BY 1 ORDER BY 1;
SELECT rule, count(*) FROM lake.silver.quarantine WHERE table_name = 'cboe_options_daily' GROUP BY 1;      -- none
SELECT * FROM lake.cboe_put_call_daily WHERE product IN ('SPX', 'INDEX') AND trade_date = DATE '2026-12-04';
-- sessions without a daily file since 2019-10-07 (a logged 403)
SELECT count(*) FROM lake.sessions s WHERE s.trade_date BETWEEN DATE '2019-10-07' AND current_date - 1
  AND NOT EXISTS (SELECT 1 FROM lake.cboe_options_daily c WHERE c.trade_date = s.trade_date AND c.source = 'daily_json');
```

Compare a day with `https://cdn.cboe.com/data/us/options/market_statistics/daily/<YYYY-MM-DD>_daily_options`.

#### Expected (local lake, 2026-12-06: the 9 CSVs plus the JSON for 2026-11-20..12-04; the prod backfill comes later)

- CSV rows 25,295: totalpc / indexpc / equitypc / etppc 3,253 each (2006-11-01..2019-10-04), *archive 2,175-2,176
  (2003-10-17..2012-06-07), vixpc 3,427 (2006-02-24..), spxpc 2,330 (2010-07-06..). JSON 530 rows for 10 sessions.
- Quarantine 0 rows; `ratio_inconsistent` 0 (max |puts/calls - ratio| 0.00500 in every file); totals all add up.
- 2026-12-04 SPX: 2,785,890 calls / 3,339,665 puts, volume_pc_ratio 1.1988 (published 1.20), OI 10,891,423 /
  14,819,310 = 1.3606; INDEX 1.0826 (1.08). 2026-11-20 SPX 1.4061 (1.41); 2026-11-24 SPX 1.1452 (1.15).
- OptionsDX's SPX quote volume is a median 16.0% of this SPX volume on the 2,061 sessions both have.
- Venue, not market (2026-12-08): OPRA (`option_volume_daily`) / Cboe volume, median by year: SPX 0.000 / 0.008 /
  0.974 (2024 / 2025 / 2026: the lake's SPX bars are complete only from 2026), VIX 0.000 / 0.000 / 0.982; equity
  8.2-9.3x, ETP 8.8-10.1x. So SPX ≈ 1:1 (SPX trades only on Cboe) and single-stock equity 8-9x.
- `definition`: 766 INDEX rows `archive_index_incl_etp` (2003-10-17..2006-10-31; archive INDEX = newer INDEX + ETP,
  median ratio 0.984 over the 2006-11..2012-06 overlap; EQUITY 0.997, TOTAL 0.995: no ETP seam), 20,299 `csv_cboe`,
  26,316 `json_cboe`. No break at the 2019-10-07 CSV -> JSON switch (TOTAL 20 sessions after / before 0.89, within
  0.92-1.40 for the same weeks of 2016-2021; EQUITY 0.98).

#### `put_call_opra_daily` (view over `option_volume_daily` + `cboe_put_call_daily`)

- Purpose: all-exchange put/call per session and class (equity / etp / index), 2024-02-01 on, with Cboe's venue
  counts beside it. Code: `lake_views.py` `put_call_opra_daily` (requires `option_volume_daily`, `cboe_options_daily`).
- Invariant: one row per (trade_date, class); `total_volume` = the class's `option_volume_daily` volume that session.
- Check: `SELECT class, year(trade_date), median(opra_to_cboe), corr(pc_ratio, cboe_pc_ratio) FROM
  lake.put_call_opra_daily GROUP BY ALL ORDER BY ALL;`
- Expected (read-only, 2026-12-08, LOGIC_VERSION 4 data): 2,116 rows (equity 713, etp 713, index 690 from
  2024-03-07); median opra_to_cboe equity 8.90, etp 9.50, index 0.008 overall (0.959 in 2026). Median pc_ratio
  equity 0.551 vs Cboe 0.57-0.60; corr 0.58-0.70 for equity by year.
- Failure signatures: equity opra_to_cboe far under ~8 on one session → an OPRA source gap (2024-03-15 3.09,
  2025-09-10 7.48: `docs/DATA_GAPS.md`); index ~0 before 2026 → expected (no SPX/VIX bars); the view missing after a
  deploy → held by `requires`.

#### Failure signatures → cause

- Morning log `== cboe_options worker exit 1` with `not published yet` → Cboe had not posted the previous session by
  09:05; the next morning fetches it (freshness allows 2 sessions).
- `no product blocks` / `no single 'call' column` → Cboe changed the JSON or a CSV layout; fix the parser, nothing
  loaded.
- A new SPX product name (like 2026's '+ SPXO') not mapped → `product` keeps Cboe's spelling in silver and the SPX line
  in Optlab stops; extend `contracts.NORMALIZE['cboe_options_daily']`.
- `cboe_put_call_daily` missing after the deploy → held by `requires` while the table is empty; load, then any
  writer start on the released code (or `lake deploy`) creates it.
- 403 on every request → Cboe blocked the client (check `data/apilog` for host `cdn.cboe.com`); stop and wait.

## 31. `factor_returns` / `factor_returns_daily`: Fama-French factors (Ken French)

#### Purpose

Daily Fama-French factor returns for factor regressions and attribution: the 5 factors 2x3 (Mkt-RF, SMB, HML, RMW,
CMA, RF) from 1963-07-01 and momentum (Mom) from 1926-11-03, from Kenneth French's data library at Dartmouth.

#### Code

- `stock_lake/ingest/sources/french.py`: `h_ff_factors` fetches the two zips in `FF_FILES` (`zip_text`), parses both
  (`parse_french_csv`: header checked against `FF_FILES`, values as received in percent, `crsp_vintage` from the first
  line) and loads the whole history in one upsert. Registered in `collectors.HANDLERS`, `pipeline.STAGE_IDS` /
  `SOURCES['french']` (one snapshot job per day, `ff_factors:<date>`), `backfill.SEEDS` / the `yfinance` pool.
- `lake.TABLES['factor_returns']` (key `dataset, factor, trade_date`); `contracts.py`: `NORMALIZE` (`Mkt-RF` ->
  `mkt_rf`), rules `missing_value`, `trade_date_out_of_range`, `return_implausible` (reject), `rf_out_of_range`,
  `not_a_session` from 1986 (flag); `FRESHNESS` (retrieved_at, days, 10). `lake_views.py`: `factor_returns_daily`
  (requires `factor_returns`). Weekly step: `scripts/weekly.sh` and `stock_lake/orchestration/markets.py`
  (`seed ff_factors`, soft worker, after `sp500`).

#### Invariant

- One bronze row per (dataset, factor, trade_date); one gold row per trade_date.
- Every 5-factor date has a momentum row; 6 factor rows per 5-factor date.
- `factor_returns_daily` values = silver `return_pct` / 100 (6 decimals).
- From 1986 every date is in `trading_calendar` and every session up to the newest date is present.

#### Check (read-only)

```sql
SELECT dataset, factor, count(*), min(trade_date), max(trade_date), max(crsp_vintage)
FROM lake.factor_returns GROUP BY ALL ORDER BY 1, 2;
SELECT rule, count(*) FROM lake.silver.quarantine WHERE table_name = 'factor_returns' GROUP BY 1;   -- none
SELECT * FROM lake.factor_returns_daily WHERE trade_date IN (DATE '1987-10-19', DATE '2020-03-16');
-- sessions since 1986 missing from the 5-factor file, up to its newest date
SELECT count(*) FROM lake.sessions s WHERE s.trade_date BETWEEN DATE '1986-01-01'
  AND (SELECT max(trade_date) FROM lake.factor_returns_daily WHERE mkt_rf IS NOT NULL)
  AND NOT EXISTS (SELECT 1 FROM lake.factor_returns_daily f WHERE f.trade_date = s.trade_date AND f.mkt_rf IS NOT NULL);
```

Compare a day with the CSV in the zip at
`https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/F-F_Research_Data_5_Factors_2x3_daily_CSV.zip`.

#### Expected (files of 2026-12-06, vintage 202609)

- 121,745 bronze rows: 5 factors 15,918 sessions x 6 (1963-07-01..2026-09-30), momentum 26,237 (1926-11-03..).
- `factor_returns_daily` 26,237 rows; 1987-10-19 mkt_rf -0.1744, smb 0.0608, hml 0.0117, mom -0.0468; 2020-03-16
  mkt_rf -0.1201; 2026-09-30 hml -0.0088, rf 0.0001.
- Quarantine 0 rows; `not_a_session` 0 (the 1986-2026-09 dates equal `trading_calendar` exactly).
- Missing sessions since 1986: 0.

#### Failure signatures → cause

- Weekly log `== ff_factors worker exit 1` with `header (...) expected` / `values, expected` / `no header line` →
  French changed the file layout (a new column, a renamed factor); fix `FF_FILES` or the parser, nothing loaded.
- `expected <dataset>.csv in the zip` → the zip's member was renamed; same fix.
- 404 → the file moved on French's site; update `FRENCH_URL` / `FF_FILES`.
- `lake check` freshness error on `factor_returns` (`retrieved_at` > 10 days) → the weekly `ff_factors` stage stopped
  loading: check its jobs in `lake ops`. French not publishing shows only as an old newest `crsp_vintage`.
- `factor_returns_daily` missing after the deploy → held by `requires` while the table is empty; run the stage, then
  any writer start on the released code (or `lake deploy`) creates it.
- Values changed for old dates → expected: French rebuilds the history from each CRSP vintage (`crsp_vintage` moves).

## 32. `earnings_move` / `earnings_move_stats`: implied vs realized earnings move

#### Purpose

Per earnings release since 2024-02, the move the options priced (ATM straddle / spot at the close before the reaction
session) against the stock's reaction-session move; `earnings_move_stats` summarizes it per symbol. For earnings
straddle/strangle studies and for judging whether a name's options over- or under-price its earnings.

#### Code

- `stock_lake/gold/earnings_move.py`: `EVENTS_SQL` (one release per issuer and quarter from `earnings_releases_sec`,
  Yahoo-dated release preferred), `ROOTS_SQL` (own root + class-share root), `MOVE_SQL` (straddle pick, moves, iv30),
  `_scope_sql` (incremental keys), `build` (full or incremental, guarded replace).
- `scripts/derive.py` (`earnings move:` step), `scripts/build_gold.py` (`MODULES`), `lake.TABLES` / `SORTED_BY`,
  `contracts.DERIVED_TABLES` / `FRESHNESS` (`reaction_session`, `'days', 14`), view `earnings_move_stats` in
  `lake_views.py` (`requires: ['earnings_move']`), `table_docs/21_earnings_move.md`; `docs/ETL.md` §7.7.

#### Invariant

- `(symbol, reaction_session)` unique; `pre_session` = `sessions.prev_session` of `reaction_session`.
- `implied_move` not NULL ⇒ `expiration >= reaction_session`, call and put both have a `silver.option_bars` row for
  that contract on `pre_session` with `close > 0`, `abs(strike / spot − 1) <= 0.1`, `straddle = call_close + put_close`.
- `realized_move = abs(move)`; `exceeded = realized_move > implied_move`.
- Every row has one `logic_version` = `earnings_move.LOGIC_VERSION`.

#### Check

```sql
SELECT count(*) AS events, count(DISTINCT symbol) AS symbols, count(implied_move) AS straddles,
       count(realized_move) AS realized, max(reaction_session) AS newest,
       count(*) FILTER (WHERE implied_move IS NOT NULL AND (expiration < reaction_session
                        OR abs(strike / spot - 1) > 0.1 OR abs(straddle - call_close - put_close) > 1e-9)) AS bad,
       count(*) - count(DISTINCT (symbol, reaction_session)) AS dup_keys
FROM lake.earnings_move;
-- one symbol, its last events
SELECT reaction_session, timing, picked_by, expiration, strike, spot, straddle, implied_move, move, realized_move
FROM lake.earnings_move WHERE symbol = 'NVDA' ORDER BY reaction_session DESC LIMIT 4;
```

#### Expected

Read-only build against prod 2026-12-06 (the table is not in prod until the first writer start on the merged code and
the next `derive.py`; until then `Table ... does not exist`, and `earnings_move_stats` is held):

- 44,363 events, 4,419 symbols, reaction sessions 2024-02-02..2026-12-04; 21,716 straddles, 44,093 realized; 0 bad,
  0 dup keys; `picked_by` = `yahoo_date` on 1,192.
- `days_past_reaction` of the straddles: ≤ 7 on 8,065, 8-31 on 12,752, > 31 on 899.
- Medians with both moves: implied 9.9%, realized 5.1%, realized > implied 25.2%; `days_past_reaction <= 7`:
  implied 8.7%, realized 5.4%, 33.0%.
- NVDA 2026-11-18: strike 155, straddle $12.65, spot $155.46, implied 8.1%, move −2.9%. AAPL 2026-11-03: straddle $15.10,
  implied 4.5%, move −1.9%. TSLA 2026-10-22: implied 5.6%, move −3.1%.
- `earnings_move_stats`: 1,891 symbols, 8,060 counted events, median `realized_to_implied` 0.74.

#### Failure signatures → cause

| Symptom | Cause and what to do |
|---|---|
| Freshness error (`reaction_session` > 14 days old) | `derive.py` failed (`data/logs/derive.log`, the `earnings move:` lines), or `sec_filing_items` stopped refreshing (weekly `sec_bulk_filings`): check `earnings_releases_sec` max `reaction_session`. |
| `FAILED, left as it was` in the derive log | A source view broke (`earnings_releases_sec`, `prices_adjusted`, `sessions`): run the Check queries on each. |
| `REFUSED: would drop ...` | The release list came out much smaller than the table (a partial `sec_filing_items` load); fix the load, then `build_gold.py --tables earnings_move --full`. |
| An event's quarter shows a pre-release (deliveries, preliminary results) | No Yahoo event on the results' session (`same_session` NULL): the cluster's first release won. Check `earnings_releases_sec` for the issuer; `picked_by` says which rule chose it. |
| `implied_move` absurd (> 0.5) | Stale legs on a thin chain (last trades from different times) or a strike far from spot; check `call_volume`/`put_volume` and `strike / spot`. |
| `realized_move` huge with a normal straddle | An unrecorded split or corporate action between the two sessions (`prices_adjusted.suspect_jump`); see `data_issues`. |
| Rows missing straddles for a liquid name | Option bars for `pre_session` not loaded (`silver.option_bars` count for the root and date), or the symbol's root is mapped elsewhere (class shares: `sqlparts.CLASS_ROOT_MAP`). |
