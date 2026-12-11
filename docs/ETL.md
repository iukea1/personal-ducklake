# stock-lake ETL reference

How data gets from each source into the lake, what every table and column is supposed to contain, how it is normalized,
and how we check that it does.

**Read this when** you need the job lifecycle, the landing rules, units and time conventions, a table's columns, a
contract rule, the corporate-event logic or a validation check.

**Update this when** you add or change a table, column, stage, scheduled step, contract rule, freshness entry or check
(same change, same PR).

Keep the section numbers stable: other docs, skills and code comments link `ETL.md §N`. Debug recipes and baselines
belong in [`docs/DEBUGGING.md`](DEBUGGING.md), commands and schedules in [`docs/OPERATIONS.md`](OPERATIONS.md); link
them, don't copy.

Contents:

1. [The pipeline end to end](#1-the-pipeline-end-to-end)
2. [Layers and normalization](#2-layers-and-normalization)
3. [Jobs, the queue and coverage](#3-jobs-the-queue-and-coverage)
4. [How rows land](#4-how-rows-land)
5. [Conventions: types, time, units, ids](#5-conventions-types-time-units-ids)
6. [Sources: what we expect from each](#6-sources-what-we-expect-from-each)
7. [Tables and columns](#7-tables-and-columns)
8. [Views](#8-views)
9. [Corporate actions](#9-corporate-actions)
10. [Validation, data issues and alerts](#10-validation-data-issues-and-alerts)
11. [Known data issues](#11-known-data-issues)
12. [Adding a table, stage or source](#12-adding-a-table-stage-or-source)
13. [The web domain](#13-the-web-domain)

The code is the source of truth. When this doc and the code disagree, fix the doc.

| What | Where in the code |
|---|---|
| Schemas | `lake.TABLES` |
| Stages | `pipeline.SOURCES` |
| Windowed scheduling | `coverage.WINDOWED` |
| Data rules and silver views | `contracts.py` |
| Corporate-event adapters | `events.py` |
| Event resolution and issue detection | `resolve_events.py` |
| Checks | `scripts/check_data.py` |

This file covers the **markets** domain (catalog alias `lake`) in depth and the **web** domain in section 13. Elsewhere:

- System overview (domains, `lakekit`, the Dagster stack, the release gate, one diagram):
  [`docs/ARCHITECTURE.md`](ARCHITECTURE.md).
- Every command, schedule, cutover and fallback: [`docs/OPERATIONS.md`](OPERATIONS.md).
- Checks and failure signatures: [`docs/DEBUGGING.md`](DEBUGGING.md).

Where the code is: module names below (`lake.py`, `collectors.py`, `market_gold.py`, `derive.py`, ...) are files in the
`stock_lake/` package:

| Folder or file | Modules |
|---|---|
| `core/` | lake, gold_build, sqlparts, contracts, lake_views, lake_docs; table and column docs in `core/table_docs/*.md` |
| `ingest/` | pipeline, queue_store, coverage, apilog, heartbeat, bulk, collectors; stage handlers in `ingest/sources/<source>.py` |
| `gold/` | activity, market_gold, minute_gold, greeks_gold, sp500_gold, events, resolve_events, option_successors, cik_lineage, ticker_history |
| `ops/` | the former `scripts/*.py`: derive, build_gold, build_iv_daily, check_data, maintain_lake, backfill, rollback_gold, ... |
| `orchestration/` | Dagster code locations `markets` and `platform` |
| `dashboard/` | duckpond |
| `domain.py` | `MARKETS`, `DOMAINS` |

- `lakekit/`: the domain-independent machinery (typed load, transactions and retries, view sync with `requires` and the
  release gate, the contracts generator, the docs loader, `gold_build`) is the top-level `lakekit/` package.
  `stock_lake/core/*` re-exports it, so `lake.load`, `gold_build.replace()` and friends below are `lakekit` code.
- Web domain: `web_lake/` and `web_collector/`.
- Alias shims: the same names at the repo root and in `scripts/` are alias shims kept for old imports and command lines:
  edit the files under `stock_lake/`.

---

## 1. The pipeline end to end

```text
 Dagster job / backfill.py / you
          │  pipeline.py seed <stage>
          ▼
 ┌──────────────────────┐   claim (30-min lease)   ┌────────────────────────────┐
 │ data/jobs.sqlite     │ ───────────────────────▶ │ pipeline.py worker         │
 │  jobs     (queue)    │ ◀─────────────────────── │  collectors.handle(stage)  │
 │  coverage (ledger)   │   complete + coverage    └──────────────┬─────────────┘
 └──────────────────────┘   (one SQLite txn)                      │
                                                                  │ http_get: shared backoff,
                                                                  │ data/ratelimit cooldown files
                                   ┌──────────────────────────────┼─────────────────────────┐
                                   ▼                              ▼                         ▼
                           Alpaca / Yahoo /             raw archive (bronze)         SEC bulk zips
                           SEC JSON / Treasury XML      data/raw/<stage>/<day>/      data/cache/
                                   │                    *.json.gz                    (one download per host)
                                   ▼
                     handler maps source fields to columns (tuples in TABLES column order)
                                   │
                                   ▼
                     lake.typed_batch → Arrow, declared types only
                                   │
                                   ▼
                     Lake.load: natural-key upsert or append, one commit per job      → bronze: lake.<table>
                                   │
                                   ▼
   DuckLake "lake": Postgres catalog + Parquet on SeaweedFS S3 (ci-runners, 10.0.0.10)
                                   │
                                   ├── lake deploy: views + comments go live, release hash in lake.lake_releases (section 8)
                                   ├── silver views lake.silver.<table> (contracts.py): normalize, leave out reject-rule rows
                                   ├── derive.py: silver.events_*, corporate_events, split_history, eps, shares, quarantine_summary, data_issues, incremental gold (gold_build.py)
                                   ├── gold views (lake_views.py): prices_adjusted, dividends_clean, delisting_returns, ...
                                   ├── maintain_lake.py (Dagster maintain_small / maintain_full): layout (sort, zstd), flush, merge, expire, cleanup, vacuum
                                   ├── check_data.py: data-quality checks, exit 1 = a human must act
                                   └── readers: views, mcp_lake.py, duckpond (/issues), backtests
```

Everything runs on this box: the queue, the workers, the raw archive and the scheduled jobs. Only the lake itself
(catalog and Parquet) lives on ci-runners.

- Scheduled jobs: Dagster jobs `morning`, `option_snapshots`, `nightly_minute_bars`, `weekly`, each run in its own
  labelled container that mounts `data/`. The `scripts/<job>.sh` files run the same steps by hand as a fallback
  (section 3, "Who runs what").
- This is the markets domain. The web domain (section 13) has its own catalog, bucket and loader, and
  [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) draws both.

---

## 2. Layers and normalization

Workers store what the source sent. Everything that changes a value, drops a row or picks between sources happens on top
of that, in silver and gold. A wrong rule is then fixed by editing the rule, never by reloading data.

![Lineage of prices_adjusted: bronze prices → silver prices + gold corporate_events → gold prices_adjusted](screenshots/dagster-lineage-prices-adjusted.png)

| Layer | Where | Built by | Guarantees |
|---|---|---|---|
| Archive | `data/raw/<stage>/<YYYY-MM-DD>/*.json.gz`, `data/cache/sec/*.zip`, `data/cache/form345/*.zip` (this box only) | handlers (`archive()`), bulk downloads | Every API page exactly as received, content-addressed (`sha(job_key)-sha(payload)`) so replays don't duplicate. Not archived: `option_contracts` (~150 pages a day, all of it kept in the table) and Yahoo batches (only a summary of the symbols, row counts and misses). |
| Bronze | `lake.main.<table>`: every table a pipeline stage writes (`prices`, `actions`, `dividend_events`, `dividends`, `yahoo_actions`, ...) | `Lake.load()` from the handlers and `bulk.Loader` | Rows as received, with declared types (section 4), no NULL natural key and one row per key. Nothing else: no content rules, no deletes of bad rows, no basis conversion. Alpaca's typo dates and Yahoo's split-adjusted dividends are stored as they came. |
| Silver | `lake.silver.*` | generated views from `contracts.py`; `silver.events_*` tables from `scripts/derive.py` | One standard form per concept: symbols trimmed and upper case, CIKs 10 digits, corporate events in one schema on the as-paid basis. Rows that break a reject rule are left out and listed in `silver.quarantine`. Bronze is never modified. |
| Gold | `lake.main`, the names analysis always used | `scripts/derive.py` tables and the views in `lake_views.py` | Resolved and derived: one corporate-event history checked against prices, price factors, `split_history`, EPS and shares on today's share basis, and every anomaly as a tracked row in `data_issues`. Reads silver only. |

**The layer rule: consumers read silver or gold, never bronze.**

- Gold views read `lake.silver.prices`, not `lake.prices`.
- Backtests and MCP queries should use the gold views (`prices_adjusted`, `dividends_clean`, `security_master`, ...) or
  `lake.silver.<table>`.
- Bronze tables stay queryable for debugging a source.

**Shared SQL fragments live in `sqlparts.py`**, one definition each. `contracts.py`, `lake_views.py`, `derive.py` and
the gold builders import them rather than repeat the text:

- the index option roots (`INDEX_ROOTS`; `GTH_ROOTS`, the ones with Cboe's overnight session; `INDEX_TICKERS` after the
  root → ticker map);
- `CLASS_ROOT_MAP` (BRKB → BRK.B);
- `OCC_ROOT`;
- `RAW_SIP` (`adjustment = 'raw' AND feed = 'sip'`);
- `sec_ticker()` (BRK-B → BRK.B);
- the periodic SEC forms with and without amendments;
- the cumulative split-factor window.

Editing one changes every view that renders it (re-created on the next `lake deploy`) and every gold SQL using it (bump
the table's `LOGIC_VERSION`).

### Derived history for consumers

Consumers (the `backtest/` engine and Optlab dashboard, the MCP server, ad-hoc SQL) read the prod lake **READ_ONLY** and
never keep their own copies of lake data: tests and data pulls go to prod directly, and nothing rebuildable from the
lake is committed to git.

When a consumer needs derived history that is too slow to compute per request (classified insider trades, analyst
actions, news counts, market breadth, SPY skew, implied correlation, option volume per underlying), it becomes a **gold
table** built here, not a local cache. The rules for such tables:

- Built by `scripts/derive.py` (or a script it calls), incrementally: each run classifies or aggregates only what is
  new, then upserts by the table's natural key (delete the incoming keys, insert, one transaction). A `--full` path
  rebuilds everything, and a change to the classification logic forces it.
- **The watermark for "new" is arrival time**, not the event date, for data that can arrive late: `retrieved_at` for
  insider and analyst rows, `created_at`/`updated_at` for news. Late Form 4s and SEC quarterly bulk files land with old
  transaction dates, so an event-date watermark would skip them.
- Series computed from prices or option bars may use the trade date with a redo window of a few sessions, since bars for
  a session usually arrive within days. `market_breadth_daily` also recomputes from the oldest session whose prices
  arrived since its last build (a loader catching up after a stall).
- The usual gold rules apply: never leave a partial build in the table (build into a temp table, then insert in one
  transaction), and any view reading it declares `'requires'`.
- Each table gets its section in section 7, `table_docs/*.md` comments, a runbook entry in
  [`docs/DEBUGGING.md`](DEBUGGING.md), and a baseline that matches what the consumer showed before the move.

`insider_activity`, `analyst_actions`, `news_mentions_daily`, `market_breadth_daily`, `spy_skew_daily`,
`implied_correlation_daily` and `option_volume_daily` are such tables (the Optlab Market page reads them).

### Silver views (generated, `contracts.py`)

For every bronze table (`contracts.bronze_tables()`: every `lake.main` table in `lake.TABLES` except the derived ones in
`contracts.DERIVED_TABLES`), `contracts.silver_views()` generates `lake.silver.<table>`:

- **Normalize** (`contracts.NORMALIZE`): the same columns in the same order, with deterministic fixes applied in place,
  on the small tables only.
  - `symbol` is `upper(trim(symbol))` on `securities`, `profiles`, `dividends`, `dividend_events`, `actions`,
    `yahoo_actions`, `earnings_events` and the analyst tables.
  - `issuer_cik` is zero-padded to 10 digits on `issuer_ticker_map` and `security_identity`.
  - `dividend_events.currency` is upper-cased.
  - `issuer_ticker_map.ticker` keeps SEC's dash format (`BRK-B`) on purpose.
  - The large tables are **not** rewritten, because an expression over a filter column stops DuckLake from skipping
    files by min/max statistics (`silver.prices` by symbol went from 0.10 s to 0.57 s). Their keys must already be
    canonical in bronze, and a malformed one is rejected instead: `cik_not_canonical` on `financial_facts`,
    `sec_filings`, `insider_transactions` and `sec_entities`, `symbol_invalid` on `prices`.
  - Normalizing must never merge two bronze keys into one silver key (`check_data.py` checks this).
- **Leave out** every row that breaks a `reject` rule (`contracts.RULES`). Each rule is
  `Rule(table, name, action, where)`, and `where` selects the *bad* rows of alias `t` (the normalized row).
  - `reject`: the row is left out of silver and listed in `silver.quarantine` with the rule name.
  - `flag`: the row stays in silver; `check_data.py` reports it and `data_issues` counts it (`contract_flag`).

`lake.silver.quarantine (table_name, rule, row_key, row_json)` has one row per (bronze row, broken reject rule).

- It is a view too, so it is always current and stores nothing, but every query scans each bronze table that has reject
  rules, `option_bars` (~189M rows, 2026-12-05) included. Filter on `table_name` (and `rule`): it is the drill-down.
- For counts read the gold table `lake.quarantine_summary` (section 7.7), which every `derive.py` run rewrites; it
  leaves out `option_bars` and `financial_facts`.
- Duck Pond `/issues` shows its counts and scans the view in a background thread (cached 10 minutes) for sample rows and
  those two tables.

The rules (section 10.3 says how `check_data.py` reports them):

A rule that needs other rows reads a column added by the table's `contracts.CONTEXT` entry (`lakekit.contracts.Context`):
only the `subset` rows (`prices`: `volume = 0`) go through its window SQL, every other row gets NULL, and the silver view
leaves the column out (`silver.quarantine.row_json` keeps it). The windows partition by `symbol`, so a symbol filter on
`silver.prices` still reaches the scan (0.03 s for one symbol, as before; a one-session cross-section 0.1 s → 0.3 s;
measured 2026-12-07).

`placeholder_run`: Alpaca returns a flat bar (volume 0, OHLC = the last traded close) for every session of a halted,
delisted or dormant symbol. `prices.zero_volume_run` (context) is the number of zero-volume bars on consecutive
`trading_calendar` sessions around the row; at `contracts.PLACEHOLDER_RUN` = 20 or more the whole run leaves silver.
Measured 2026-12-07: 3,377 runs on 1,697 symbols, 482,040 bars (1.9% of `prices`), longest 2,142 sessions (ARMH after
its 2016 buyout). The threshold: after runs of 5-35 bars the next traded close moves > 50% in only 2-4% of cases (a
quiet name resuming), after 61-250 bars in 33% and after 251+ in 68%; and 20 sessions is twice the longest SEC trading
suspension (10 days). Runs of 1-19 (thin names, short halts) stay in silver with the `volume_zero` flag. A run still
growing at the end of the data enters silver until its 20th session, then leaves it whole. The gap it leaves is
handled by gap rules downstream: `ticker_segments` cuts at > 60 days (`sqlparts.SEGMENT_GAP_DAYS`) and
`prices_adjusted.return_tr` is NULL across such a gap (CORZ: $0.0751 on 2022-12-30, new shares $3.44 on 2024-01-24,
no return chained).

A date bound on `current_date` alone drifts: a typo (2026 for 2006) is rejected only until the calendar reaches it, then
the row enters silver. So dates that have a reference in the record are checked against it: the accession number's year
(`0000919574-06-005011` → 2006; `contracts.ACCESSION_YEAR`), `accepted_at`, `retrieved_at`.

| Table | Reject | Flag |
|---|---|---|
| `financial_facts`, `sec_filings`, `insider_transactions`, `sec_entities` | `cik_not_canonical`: issuer_cik isn't 10 digits | |
| `prices` | missing or non-positive price, high < low, open or close outside [low, high] (±0.01%), volume < 0, trade_date outside 2016-01-01..today, symbol not a ticker, `placeholder_run` (one of 20+ zero-volume bars on consecutive sessions: see below) | volume = 0 (placeholder bar in a run of 1-19) |
| `option_bars` | trade_date after expiration, contract not parsed, missing or negative price or high ≤ 0, high < low, open or close outside [low, high], trade_date outside 2024-02-01..today | a price of 0 |
| `option_contract_observations` | strike ≤ 0 or open interest < 0 | |
| `dividends` | ex_date before 1900 or more than a year out | |
| `dividend_events` | amount ≤ 0 | ex_date more than 2 years out, amount > $1,000 |
| `financial_facts` | `filed_date_impossible`: filed_date in the future, or after the year after the accession year | EPS concept with a unit that isn't `…/shares`, period_end > filed_date + 30 days |
| `insider_transactions` | `transaction_date_impossible`: transaction_date before 1900, more than a month out, after the year after the accession year, or more than a month after the row's `retrieved_at` | transaction_date before 1990 |
| `sec_filings` | `filing_date_impossible`: filing_date in the future; or, except SEC-issued documents (accession `99999999…`), after the year after the accession year or more than a year after `accepted_at` | filing_date before 1993 (SEC placeholder 1980-01-02) |
| `earnings_events` | expected date more than 2 years out | |
| `news` | created_at before 2015 or more than a day out | |
| `treasury_yields` | yield outside −5..25 % | |
| `fund_profiles` | | `expense_ratio_out_of_range`: expense_ratio < 0 or > 0.10 (a unit or parsing error) |
| `index_prices` | trade_date or close missing, close ≤ 0, trade_date outside 2000-01-01..today, `not_a_session` (trade_date not in `trading_calendar`: Yahoo's VIX bars on 2026-05-25 and 2026-09-07), high < low, close outside [low, high] (±0.01%) | open/high/low missing or ≤ 0, open outside [low, high], volume < 0, `close_jump_over_25pct` (SPX/NDX/RUT only, vs the previous session's close; the VIX family really jumps), `session_gap_before` (first row after sessions missing inside the symbol's range: 60 SKEW, 9 VVIX on 2026-11-08; SET adds 106, one per run of sessions Cboe's file skips). No `volume_zero` flag: index volume is 0 by nature |
| `cboe_options_daily` | `not_a_session` (trade_date not in `trading_calendar`), trade_date before 2003 or after its load date, measure not VOLUME / OPEN INTEREST, any count or ratio < 0, `ratio_inconsistent` (published pc_ratio more than 0.02 from puts / calls; Cboe rounds to 2 decimals, so honest rows are within 0.005: 0 rows of 25,825 on 2026-12-06) | `total_not_calls_plus_puts` (0 rows). Silver also maps `product` to short keys (TOTAL, INDEX, EQUITY, ETP, VIX, SPX) |
| `optionsdx_spx_eod` | `quote_date_not_a_session` (12 vendor dates that are not NYSE sessions: 2012-10-29/30, 2018-12-05 and nine 2022 holidays; 161,756 rows), quote_date before 2005 or after `retrieved_at`, expiration before quote_date, strike ≤ 0, a negative bid/ask/last, `quote_crossed` (ask < bid: 352 rows) | `bid_zero` (1,833,875 rows, 6.6%), `quote_missing` (bid or ask NULL: 21,889) |
| `dolthub_option_chain` | `quote_date_not_a_session` (source dates that are not NYSE sessions: 2019's Saturday chains, 2020-01-20, 2024-06-19), quote_date before 2005 or after `retrieved_at`, expiration before quote_date, `call_put` not `Call`/`Put`, strike ≤ 0, a negative bid/ask, `quote_crossed` (ask < bid) | `bid_zero`, `quote_missing` (bid or ask NULL) |
| `macro_events` | event_type not `FOMC`/`CPI`/`NFP`, event_date before 1990 or more than 2 years out, `event_time_malformed` (event_time_et not a 24-hour `HH:MM`) | event_date on a weekend (the Sunday 2020-03-15 FOMC is real) |
| `silver.events_alpaca`, `silver.events_yfinance` | event_type not in `events.EVENT_TYPES`; symbol NULL or not `[A-Z0-9][A-Z0-9._-]{0,19}`; ex_date NULL, before 1900 or more than a year out; share_ratio ≤ 0 or > 10,000; a cash event with no positive amount; currency not three letters | symbol not a plain ticker (Alpaca also uses CUSIPs, ISINs, `X_DELISTED`), cash_amount > $1,000, ex_date more than 30 days from process_date, currency not USD |

### Silver tables (`scripts/derive.py`, `events.py`)

`silver.events_alpaca` and `silver.events_yfinance` hold every source's corporate actions in one schema
(`lake.EVENT_DDL`, section 7.8). They are tables, not views, because the adapters are Python.

`events.build_silver_events()`:

1. reads bronze `actions` and `yahoo_actions`;
2. runs `events.rows_from_actions_table()` and `events.yahoo_events_from_rows()`;
3. leaves out rows that break the reject rules above (or can't be typed: counted as `untypable`);
4. replaces each table in one transaction.

The rows left out are counted in `data_issues` as `bronze_excluded` and in `quarantine_summary`. Section 9 has the
conversion rules.

### Gold

`scripts/derive.py` rebuilds the gold tables in one run: `issuer_links`, `silver.events_*`, `event_overrides`,
`corporate_events`, `split_history`, `eps_quarterly`, `shares_outstanding`, then `quarantine_summary` and `data_issues`.
Each table is replaced in one transaction (delete all, insert), so readers never see a half-built table.

In the same run it updates the **incremental gold tables** (section 7.7):

| Module | Tables | What each run recomputes |
|---|---|---|
| `activity.py` | `insider_activity`, `analyst_actions`, `news_mentions_daily` | only source rows that arrived since the last run are classified |
| `market_gold.py` | `market_breadth_daily`, `spy_skew_daily`, `implied_correlation_daily`, `option_volume_daily` | the newest sessions are recomputed |
| `minute_gold.py` | `option_intraday_daily`, `stock_bars_1h` | only the (contract or symbol, session) keys whose minute bars arrived since the last run |

Each of those replaces only the rows it recomputes, also in one transaction (per month or arrival chunk for the minute
summaries). The gold views read these tables and the silver views. Every gold build reads silver, not bronze.

After `derive.py`, the scheduled jobs build `iv_daily` (`build_iv_daily.py --days 5`), `implied_correlation_daily`
(again, on the fresh `iv_daily`) and `option_greeks_daily` (`build_gold.py --tables ...`), section 7.7. Section 9 covers
corporate events, section 10 the issues.

### Domains and the release gate

A **domain** (`lakekit.Domain`) is one DuckLake catalog with its own alias, Postgres database, S3 bucket, env prefix,
`TABLES`/`SORTED_BY`/`PARTITIONED_BY`, views, table docs and `lake_releases` table.

- `stock_lake/domain.py` defines `MARKETS` (alias `lake`, env `DUCKLAKE_PG` / `DUCKLAKE_DATA_PATH` / `S3_*`; everything
  in sections 1 to 12) and `DOMAINS` (`markets`, plus `web` from `web_lake`, section 13).
- `Lake()` defaults to `MARKETS`; `lakekit.attach()` gives a reader one connection with several domains attached, so SQL
  can join across catalogs.
- Each domain keeps the same layer rules (bronze as received, silver views with a quarantine, gold built from silver).
- Commands take `--domain`: `lake deploy --domain web`, `lake maintain --domain web`.

Views and table/column comments reach a shared catalog only through **`lake deploy`** (section 8, "Release gate and
`requires`"): a writer running other code (a worktree, an old image, an uncommitted edit) leaves prod views alone.
`deploy/release.sh` and `ship.sh sync-main` run it; [`docs/OPERATIONS.md`](OPERATIONS.md) has the procedure.

### Adding a source: checklist

A new source is wired in this order, and the contract rules, adapter and tests exist **before its first load**:

1. **Bronze table** in `lake.TABLES`: the source's own fields, typed, as received. The handler maps fields to columns
   and nothing more: no unit or basis conversion, no dropped rows (section 12 has the handler steps).
2. **Contract**: `contracts.RULES` entries for the table (`reject` for values that can't be true, `flag` for odd but
   possible ones), and `contracts.NORMALIZE` entries for its symbol or CIK columns. The silver view is generated from
   these; nothing else to write.
3. **Adapter**, if the source carries corporate actions: a pure function in `events.py` from source records to
   `EVENT_DDL` rows (as paid, `share_ratio` = new shares per old, `known_at` set), a `silver.events_<source>` table in
   `lake.TABLES` with `EVENT_DDL`, its build step in `events.build_silver_events()`, and its placeholder in
   `resolve_events.SOURCES` plus the `src` step's union.
4. **Tests** on fixed payloads: the adapter's output (`tests/test_events.py`, `tests/test_collectors.py`) and any new
   rule's reject/flag behavior (`tests/test_lake.py`).
5. **Consumers** read the new data through `lake.silver.<table>` or a gold view, never the bronze table.
6. **Docs**: a `stock_lake/core/table_docs/*.md` comment for every column, section 7 of this file, and the source's
   quirks in section 6.

---

## 3. Jobs, the queue and coverage

### Stage kinds

| Kind | Stages | Job key | Re-seeding |
|---|---|---|---|
| **Windowed** (date range) | `prices`, `option_bars`, `option_bars_1m`, `stock_bars_1m`, `actions`, `treasury`, `index_prices`, `news`, `insider_filings`, `cboe_options` | `<scope>:<start>:<end>` (batched: `<scope>+<n-1>:<start>:<end>`) | Only enqueues date ranges the coverage ledger doesn't already have, so re-running a seed is free. |
| **Daily snapshot** | `identities`, `asset_lookup`, `sec_tickers`, `calendar`, `option_contracts`, `profiles`, `earnings`, `dividends`, `analysts`, `fund_profiles`, `sec_financials`, `sec_filings`, `sp500` | `<stage>:<today>` or `<stage>:<id>:<today>` or `<stage>:batch:<first id>:<n>:<today>` | At most once per day per id (the key carries the date). |
| **Session snapshot** | `option_snapshots` | `option_snapshots:<sym>:<session>:<expiration>:<feed>` | Only succeeds on the session date, 15:00–16:59 ET. |
| **Bulk** | `sec_bulk_financials` (48 parts), `sec_bulk_filings` (96 parts), `sec_entities` (48 parts), `insider_bulk` (one per quarter) | `<stage>:<as_of>:<i>of<parts>`, `insider_bulk:<quarter>:<file>` | Once per day (SEC) or once per quarter file. `seed --as-of <date>` reuses that day's zip from `data/cache/sec` instead of downloading today's. |

Windowed scopes (one coverage ledger per scope):

| Stage | Scope | Default window | Floor |
|---|---|---|---|
| `prices` | `prices:<symbol>:<adjustment>:<feed>` | 365 days (backfill uses 4,000) | `--start` (backfill: 2016-01-01) |
| `option_bars` | `option_bars:<contract>:historical` | 90 days | 2024-02-01 (`OPTION_BARS_START`) |
| `option_bars_1m` | `option_bars_1m:<contract>` | one calendar month (`scripts/seed_minute_bars.py`) | 2024-01-18 (`OPTION_BARS_1M_START`) |
| `stock_bars_1m` | `stock_bars_1m:<symbol>` | one calendar month (`scripts/seed_minute_bars.py`) | 2024-01-01 (`STOCK_BARS_1M_START`) |
| `actions` | `actions:v3` | 90 days | 2015-01-01 |
| `treasury` | `treasury:par_nominal` | 365 days | 1990-01-01 |
| `index_prices` | `index_prices:v4` (all 13 indices in one job; a new symbol bumps the version, so the whole history is fetched once more; v4: SET) | 36,500 days | 2000-01-01 (`INDEX_START`) |
| `news` | `news:v1` | 7 days | 2015-01-01 (`NEWS_START`) |
| `cboe_options` | `cboe_options:v1` (one request per session in the window; final sessions only) | 31 days | 2019-10-07 (`CBOE_JSON_START`) |
| `insider_filings` | `insider_filings:<cik>` | 36,500 days | `--start` |

### Lifecycle of a job

1. **Seed** (`pipeline.py seed`): resolves ids (`--ids`, `--from-lake`, or a contracts file) and enqueues jobs.
   `ON CONFLICT(job_key) DO NOTHING`, so seeding twice is a no-op.
   - `--from-lake` takes active symbols from `lake.securities` (analysts: active `EQUITY` symbols only; fund_profiles:
     `ETF` and `MUTUALFUND` only; asset_lookup: priced symbols missing from Alpaca's asset lists; option_bars: contracts
     in the open-interest snapshots) or CIKs from `lake.issuer_ticker_map`.
   - Windowed stages scan for gaps from `--start` (default 1970-01-01). Only `option_bars`, the minute stages, `news`
     and `index_prices` have a floor, so the scheduled jobs pass `--start` for `actions` and `treasury`.
2. **Claim**: a worker takes the oldest runnable job for its stages, sets `status='running'`, increments `attempts` and
   leases the job for 30 minutes under a new `lease_token` (`jobs.lease_token`). An expired lease makes the job
   claimable again, with a new token, so a dead worker never strands a job.
3. **Handle**: `collectors.handle(stage, payload, job_key, lake, now)` fetches, archives raw pages, builds rows and
   calls `lake.load`. It returns the number of rows loaded. Meanwhile a heartbeat thread (`pipeline.heartbeat`, its own
   SQLite connection) renews the lease every 5 minutes, so a long job keeps it.
4. **Outcome**:

| What happened | Queue action | Attempt spent? |
|---|---|---|
| Rows loaded | `complete()`: `status='done'`, `row_count`, and coverage recorded in the same SQLite transaction. The DuckLake commit already happened. | — |
| `RateLimited` (429, SEC 403 block, or Yahoo throttling after retries) | `defer()` by the wait the source asked for | No |
| DuckLake commit conflict (`Transaction conflict`, `Exceeded the maximum retry count`) | `defer()` 5–30 s | No |
| Any other exception | `fail()`: `retry` with backoff of 2^attempts minutes (capped at 240), `failed` after 5 attempts | Yes |

`complete()`, `defer()`, `fail()` and `renew()` only change a row that is still `running` under the caller's token.

- If the lease was lost (the heartbeat failed for 30 minutes, or the process stalled) and another worker reclaimed the
  job, the old worker's `complete()` raises `LeaseLost` and the worker logs `LEASE LOST` without calling `fail()`; its
  `defer()`/`fail()` change nothing. The new owner's outcome stands.
- The old worker's DuckLake commit may already have landed, so the rerun must be idempotent (upsert by key, or
  `clear_rerun()` for append-only loads).

`pipeline.py retry-failed` requeues every failed job.

### Coverage ledger rules

- Coverage means **a successful API scan of the window**, not that every session in it has data. A symbol that didn't
  trade still gets its window covered.
- A failed job never records coverage. That is why `insider_filings` raises (instead of returning 0) when `sec_filings`
  for the CIK is older than the window end.
- **Only finished sessions are fetched or covered** (`prices`, `option_bars`, `index_prices`, `option_bars_1m`,
  `stock_bars_1m`; `coverage.FINAL_ONLY`). Seeds cap the window end at `last_final_session()`: today after 20:15 ET,
  otherwise yesterday. `job_scopes()` applies the same cap when it records coverage, so a job queued with an end of
  today never marks today as done. Without this, the 15:30 ET snapshot job would store a mid-session close as final and
  never re-fetch it.
- **`news`, `actions` and `treasury` fetch today but cover only finished days** (`coverage.COVER_FINAL`): the seed still
  asks for today (partial headlines are useful), `job_scopes()` caps the covered end at `last_final_session()`. The next
  run's gap starts at that day, so it is fetched again and the upsert by natural key replaces the partial rows. A second
  seed on the same day enqueues today alone once (its key then exists). News days are UTC days, all over by 20:15 ET.
  Older ledger rows from before this rule can still end on a partial day (section 11).
- Moving to an empty catalog requires migrating the data first. The ledger would otherwise say "already covered" and
  never refill it.

### Workers and sources

Each source writes its own tables, so workers for different sources never contend on a table:

| Source group | Stages | Tables |
|---|---|---|
| `alpaca` | identities, asset_lookup, actions, prices, option_bars, option_snapshots, option_contracts, calendar, news, option_bars_1m, stock_bars_1m | securities, security_identity, security_identifier_history, actions, dividend_events, prices, option_bars, options_eod, option_contract_observations, trading_calendar, news, option_bars_1m, stock_bars_1m |
| `sec` | sec_tickers, sec_filings, sec_financials, insider_filings, sec_bulk_financials, sec_bulk_filings, sec_entities, insider_bulk | issuer_ticker_map, sec_filings, sec_entities, financial_facts, insider_transactions |
| `treasury` | treasury | treasury_yields |
| `yfinance` | profiles, dividends, earnings, analysts, index_prices, fund_profiles | profiles, yahoo_actions, dividends, earnings_events, analyst_rating_changes, analyst_consensus, top_holders, holder_breakdown, index_prices, fund_profiles |
| `wikipedia` | sp500 | sp500_constituents, sp500_changes |
| `cboe` | cboe_options, cboe_pc_archive | cboe_options_daily |
| `french` | ff_factors | factor_returns |

Workers write bronze only. The silver tables (`silver.events_*`) and the gold tables are written by `scripts/derive.py`,
never by a stage.

#### Who runs what

Each scheduled job is a Dagster job in code location `markets` (`stock_lake/orchestration/markets.py`, one `Plan` per
job) that runs the same steps, in the same order, as its `scripts/<job>.sh` (a drift test keeps the two equal; both
write the same `data/logs/<job>.log` with `== <step> exit N` markers).

- Since 2026-12-04 every job runs on Dagster (the crontab has no active lines); the scripts are the manual
  `FORCE=1 scripts/<job>.sh` fallback until the removal pass (ROADMAP).
- Schedules and the fallback are in [`docs/OPERATIONS.md`](OPERATIONS.md) "Scheduled jobs". Times are ET.
- Gold-writing steps (`derive.py`, `build_iv_daily.py`, `build_gold.py`) share the Dagster pool `gold_writer`, so two
  jobs never build gold at once.

- `morning`, weekdays 09:05 ET (max 90 min). Only the open-interest steps can abort the run; every later step logs
  `== <step> exit N` and the run goes on (derive's exit 2 is its input gate). Steps:
  1. `option_contracts` (daily open interest) and `calendar` first, then (soft) `cboe_options`: Cboe's market
     statistics for any session of the last 10 days not covered yet (normally the previous one, one request).
  2. `treasury` and `actions` for uncovered days of the last 30 (so new splits and dividends reach `derive.py` the same
     morning).
  3. Daily `prices` (every active symbol, 100 per job) and `option_bars` (every contract in the open-interest snapshots
     since 7 days before the window, `seed option_bars --from-lake`, 10,000 per job: several requests, one commit) for
     any final session in the last 10 days not yet covered.
  4. The last 7 days of `news`; new `index_prices`; `scripts/load_macro_events.py`.
  5. `scripts/derive.py` (symbol → CIK links, silver events, resolved corporate events, split history, normalized EPS
     and shares, data issues, incremental gold).
  6. `scripts/build_iv_daily.py --days 5`; `scripts/build_gold.py --tables implied_correlation_daily`;
     `scripts/build_gold.py --tables option_greeks_daily`; `scripts/build_gold.py --tables holdings_option_candidates`.
  7. `scripts/check_data.py --quick` (`check_data --quick exit N`, the run's end marker).
- `option_snapshots`, weekdays 15:30 ET (max 2 h): refreshes recent `prices`, then `option_snapshots` for a fixed symbol
  list (`AAPL,MSFT,KO,NVDA,AMZN,GOOGL,META,TSLA` unless overridden) at next Friday's expiration, and (soft step) the
  `SPY,SPX,SPXW` chains: every expiry 0-60 DTE, strikes 75-105% of the previous close.
- `nightly_minute_bars` (fallback `nightly.sh`), weekdays 21:05 ET (max 14 h):
  1. `scripts/seed_minute_bars.py --start <first day of last month>` (ids with daily bars in those months, uncovered
     days through today).
  2. One minute worker (`--threads 10`, no `--loop`; it stops at the 08:50 ET blackout, so a long catch-up resumes the
     next night).
  3. `derive.py --only option_intraday_daily,stock_bars_1h`.

  Over 150 GB the `platform` job `lake_size_guard` writes `data/stop_minute_bars` and the worker stops claiming. A
  contract whose first daily bar of the month is today's joins the next night's run (its daily bar lands the next
  morning).
- `weekly`, Saturday 06:05 ET (max 48 h, so done by Monday 06:05 ET, before the 08:50 blackout and `morning`). On
  timeout unfinished jobs stay queued. Steps:
  1. `identities` and `sec_tickers` (their worker runs first: the next seeds read them).
  2. `sp500` (2 Wikipedia requests, run right after the universe worker), then `ff_factors` (Ken French's two daily
     factor zips, the whole history reloaded).
  3. Seeds: `sec_bulk_financials`/`sec_bulk_filings`/`sec_entities` for today's zips, `insider_bulk` files not loaded
     yet, `asset_lookup`/`profiles`/`earnings`/`dividends`/`analysts`/`fund_profiles` (`--from-lake --batch 50`, as
     `backfill.py`) and `news` for the last 30 days (only days the mornings missed).
  4. Three workers in parallel, as `backfill.py`'s pools: `asset_lookup,news` (Alpaca), `sec,yfinance` (the only SEC
     worker; it moves on to Yahoo jobs when the SEC jobs are done) and `yfinance` (treasury is fetched daily by
     `morning`); each is rerun while its stages still have pending, deferred or running jobs.
  5. Drops superseded SEC zips (`backfill.prune_bulk_cache()`), runs `derive.py` and `check_data.py --quick`.

  Size: ~3 GB of SEC zips (each downloaded once per `as_of` and shared by its parts), ~5 h of SEC loading with one
  worker (`financial_facts` ~127M rows, replaced shard by shard), ~57k Yahoo calls at ~2 s: ~15–20 h in all.
- `scripts/backfill.py` (by hand): seeds everything (universe first, then the rest from the lake), runs worker pools,
  restarts dead workers, and after each hourly maintenance pass runs `derive.py`, so a newly landed split or dividend
  reaches `prices_adjusted` within the hour.
  - The manual Dagster job `backfill` does the seeds and per-pool workers until drained, without the maintenance and
    derive loop (the `platform` schedules maintain; run `derive.py` after it).
- `platform` location: `maintain_small` / `maintain_full` (maintenance, section 4), `lake_size_guard` (the 150 GB cap),
  `catalog_backup`, `prune_run_containers`.
- Not scheduled at all: `sec_filings`, `sec_financials` and `insider_filings` (per CIK; the bulk stages replace them),
  and `option_snapshots` beyond the fixed symbols.

Each job runs only its own stages, so a backlog can't delay it. A job that hits its max runtime fails and leaves later
steps unrun, which the freshness checks (section 10.3) then show.

---

## 4. How rows land

This is the bronze write path. It types rows and enforces keys, and nothing more: content rules (dates in range, prices
positive, ...) live in `contracts.py` and act on read (section 2), so a bad value from a source is stored and then left
out of silver, never rejected here.

Every handler returns tuples **in the exact column order of `lake.TABLES[table]`**.
`Lake.load(table, rows, append=False)` (`lakekit/lake.py`, typing in `lakekit/typed.py`; the same path for every domain)
then:

1. **Shape check**: every row must have the declared number of columns, or the job fails (`row shape mismatch`).
2. **Typing** (`typed_batch`): each value is converted to its declared type through a fixed normalizer, so DuckDB never
   infers a type. A value that can't convert fails the whole job with `table.column: cannot store <value> as <TYPE>`.
   Rules:

   | Declared type | Accepts | Becomes NULL | Rejected |
   |---|---|---|---|
   | `VARCHAR` | anything (`str(v)`) | `None` only; empty strings stay `''` | — |
   | `DOUBLE` | int, float, Decimal, numpy, numeric strings | `None`, blank string, NaN, ±inf | non-numeric strings |
   | `BIGINT` / `INTEGER` | ints, whole floats, `'200.0'` | `None`, blank, NaN | bools, non-whole numbers (`200.5`), out of range |
   | `DATE` | `date`, `datetime` (date part), pandas Timestamp, ISO strings (first 10 chars) | `None`, blank | anything else |
   | `TIMESTAMPTZ` | `datetime`, pandas Timestamp, ISO strings (a trailing `Z` is UTC), `date` (midnight) | `None`, blank | anything else. Naive values are taken as **UTC**, aware ones converted to UTC. |
   | `BOOLEAN` | bool, `true/false/1/0/yes/no/t/f` | `None`, blank | anything else |

3. **Null keys**: any NULL in a natural-key column fails the job (`null natural key <col>`). If a source can be missing
   a key part, the handler substitutes a value (for example `firm = ''` in `analyst_rating_changes`).
4. **In-batch dedupe**: when a batch has the same key twice, the **last** row wins.
5. **Write**, in one transaction:
   - `append=False` (the default upsert): if any incoming key already exists, those rows are deleted first and then
     everything is inserted. The DELETE only runs when there's a real overlap, because any DuckLake DELETE conflicts
     with concurrent inserts on that table.
   - `append=True`: insert only. Used where the keys are new by construction: snapshot tables keyed by a fresh
     `observed_at`, bulk shards that already deleted what they own, and `analyst_rating_changes` after filtering out
     stored keys.
   - Commit conflicts are retried 5 times inside `load` (`lake.transaction`: any other error rolls back and fails the
     job), with DuckLake's own retry count at 100. After that the worker defers the job.
6. **One commit per job.** Handlers gather all pages first and call `load` once, except bulk jobs, which flush every 50k
   rows (`BULK_FLUSH_ROWS`) after their up-front delete.

**Bulk replace pattern** (SEC zips, Form 345): `delete_where_in(table, key_col, ids_this_shard_owns)` once, then
append-only flushes. Never check keys per flush; it scans the whole table every time.

**Physical layout**: a table's partition and sort keys (`lake.PARTITIONED_BY`, `lake.SORTED_BY`) are part of its
`CREATE TABLE` (`lake.create_table_sql`, one statement), so its first insert is already partitioned and sorted. After
landing, maintenance (not the loader) keeps the layout. Every pass:

- re-applies both key sets (an edited key reaches existing tables this way) and `lake.LAKE_OPTIONS` (zstd, level 9);
- merges small files (at most `--max-compacted-files` file groups per table per call, default 200, to bound memory; the
  minute tables `option_bars_1m` and `stock_bars_1m` are merged in size tiers, 5 MB → 32 MB → 128 MB, by the small
  pass);
- expires snapshots older than 72 h (`--keep-hours`).

The merge passes each table's schema, so the silver tables (`silver.events_*`) are compacted too. The Dagster `platform`
jobs `maintain_small` (:20/:35/:50) and `maintain_full` (:05) run it; [`docs/OPERATIONS.md`](OPERATIONS.md) has the
commands. Files are written sorted, so min/max statistics let symbol, contract and CIK lookups skip most files. A
partition change applies to new files only.

**Schema changes**:

- Add columns freely in `TABLES` (new tables are created on the next `Lake()` start).
- A type change needs the workers stopped and then `scripts/migrate_types.py`, which copies the table into a typed one
  created with the same partition and sort keys, and swaps it in one transaction.
- A column added to an existing table must be added with `ALTER TABLE` (or by a copy-and-swap rebuild, as
  `migrate_types.py` does); `CREATE TABLE IF NOT EXISTS` won't add it.

---

## 5. Conventions: types, time, units, ids

### Types

Only seven types are allowed: `VARCHAR`, `DOUBLE`, `BIGINT`, `INTEGER`, `DATE`, `TIMESTAMPTZ`, `BOOLEAN`.

- Prices, rates, amounts and percentages are `DOUBLE`.
- Share counts and volumes are `BIGINT`. One exception: `insider_transactions.shares` is `DOUBLE`, because SEC filings
  report fractional shares.
- Small counts (analyst counts, fiscal years, indexes) are `INTEGER`.
- Never `DECIMAL`, and never let DuckDB infer a type.
- Exception: the gold table `option_intraday_daily` also uses `TIME` (`*_et` columns) and `BIGINT[]` (`volume_30m`). SQL
  writes it (`minute_gold.py`), never `typed_batch`, which supports only the seven types. A table loaded through
  `lake.load` keeps to the seven.

### Time

| Kind | Type | Meaning |
|---|---|---|
| Trading/session dates (`trade_date`, `session_date`, `ex_date`, `expiration`, `rate_date`) | `DATE` | The **US/Eastern exchange date** the value belongs to. Alpaca daily bars are stamped at midnight ET (`04:00Z`/`05:00Z`), so the first 10 characters of the timestamp are the session date. |
| Event instants (`accepted_at`, `created_at`, `graded_at`, `actual_announcement_at`, `quote_ts`) | `TIMESTAMPTZ` | Stored in **UTC**. Convert with `AT TIME ZONE 'America/New_York'` for session logic. |
| Load stamps: `retrieved_at` | `TIMESTAMPTZ` | When this row was fetched (the job's start time). The same value for every row in a job. |
| Snapshot stamps: `observed_at`, `collected_at` | `TIMESTAMPTZ` | When a point-in-time snapshot was taken. Part of the key in snapshot tables, so each run adds a new snapshot instead of overwriting. Each job stamps its own value (one run of a batched stage has dozens), so take the latest per symbol or contract, never a global max. |
| Calendar times (`open_time`, `close_time`, `session_open`, `session_close`) | `VARCHAR 'HH:MM'` | US/Eastern wall-clock time. |

Point-in-time rule for backtests: a fact can be used at time *t* only if its "known at" column is before *t*.

- Those columns are `financial_facts.filed_date`, `sec_filings.accepted_at`, `news.created_at`,
  `analyst_rating_changes.graded_at`, `observed_at` on snapshot tables, and `prices.trade_date` (close known after 16:00
  ET).
- For corporate events it is `corporate_events.known_at`: the Alpaca declaration date, else its process date; the
  ex-date for Yahoo rows (Yahoo's history is retrospective); the override's load time; the derive run's time for
  inferred splits.
- Adjusted prices are always on **today's** share basis, so a filter on adjusted price levels (say, "close_adj under
  $5") uses splits that happened later. Filter on raw prices and use adjusted ones for returns.

### Units

| Column | Unit |
|---|---|
| `prices.*`, `option_bars.open..close/vwap`, `strike`, `amount`, `amount_per_share`, `cash_amount`, `terminal_cash`, `price_target`, `target_*`, EPS | US dollars per share or per contract share (option prices are per share; ×100 for a standard contract). Corporate-event amounts are in `currency` when one is given (NULL means USD), as paid on that day's share basis. |
| `share_ratio`, `split_history.ratio` | New shares per old share: 10 = 10-for-1, 0.05 = 1-for-20, 1.05 = 5% stock dividend |
| `price_factor`, `split_factor`, `dividend_factor`, `distribution_factor` | Multipliers on raw prices before the ex-date (section 9.7) |
| `treasury_yields.yield_percent` | **Percent** (4.12 means 4.12%). The `options_derived` view divides by 100. |
| `earnings_events.eps_surprise_pct` | **Percent** |
| `top_holders.pct_held`, `pct_change`, all `holder_breakdown.*_pct` | **Fraction** (0.0321 means 3.21%) |
| `options_eod.iv` | Fraction (annualized vol, 0.25 means 25%) |
| `financial_facts.value` | Whatever `unit` says (`USD`, `shares`, `USD/shares`, `pure`, ...) |
| `top_holders.value` | US dollars |

### Identifiers

| Id | Format | Notes |
|---|---|---|
| `symbol` | Alpaca ticker, upper case (`BRK.B`) | **Current** ticker; tickers get reused (see section 11). |
| `contract` | OCC symbol `ROOT` + `YYMMDD` + `C/P` + strike×1000 as 8 digits, e.g. `AAPL261204P00330000` | The root is the OCC root, not always the stock ticker: `SPXW` for SPX weeklies, `BRKB` for BRK.B, and a trailing digit for adjusted contracts (`APO1`). Parse it with `collectors.occ_fields()` (Python) or `sqlparts.OCC_ROOT` (SQL), not a new regex. |
| `issuer_cik`, `reporting_owner_cik` | 10-digit zero-padded string (`0000320193`) | `collectors.cik10()` |
| `accession_number` | `0000320193-26-000026` (with dashes) | |
| `security_id` | `alpaca:<asset uuid>` | Permanent for an Alpaca asset |
| `fact_id` | sha256 of (cik, taxonomy, concept, unit, start, end, accession, frame) | Stable across reloads |
| `dividend_events.event_id`, `action_id` | Alpaca corporate-action uuid | |
| `source_id` (`silver.events_*`) | Alpaca uuid; `<SYMBOL>:<event_type>:<ex_date>` for Yahoo | One per source record |
| `corporate_events.event_id` | md5 of (symbol, event_type, recorded ex_date, first source id) | Stable while the source record exists; inferred splits use `inferred:<SYMBOL>:<date>`, overrides `override:<SYMBOL>:<type>:<date>` as source id |
| `issue_id` | md5 of (issue_type, symbol or rule, event_date, table_name) | Stable across runs, so `first_seen` survives |

---

## 6. Sources: what we expect from each

### Alpaca (Basic plan)

Base URLs: `data.alpaca.markets` (market data) and `paper-api.alpaca.markets` (assets, calendar, contracts). Raw HTTP
everywhere (`collectors.http_get`: paced, retried, logged); the SDK (`alpaca-py`) only builds the minute-bar request
params (`sdk_params()`), it sends no requests.

| Endpoint | Stage | Expect |
|---|---|---|
| `/v2/assets?status=active\|inactive` | `identities` | ~14.4k active and ~19.2k inactive US equities. **The list is not complete**: some delisted names (AVB, BLD, APLS, GPS) are in neither list, but `/v2/assets/<sym>` and their bars still exist. |
| `/v2/assets/<sym>` | `asset_lookup` | One request per symbol for priced symbols missing from both lists (`security_master.alpaca_status = 'unlisted'`), ~2k symbols, 50 per job. Returns name, exchange and status (usually `inactive`); 404 when Alpaca has no asset. Loads `securities`, never over an active row. Gives delisted names a `name`, which `issuer_links` needs to find their CIK. |
| `/v2/stocks/bars` (1Day, `feed=sip`, `adjustment=raw`) | `prices` | 100 symbols per request, 10k bars per page, history since 2016-01-04. **Since 2023**, closes and volumes match the consolidated official values. **Before 2023**, volume runs 2–17% higher, and the close is sometimes the last extended-hours trade instead of the closing auction (SPY: 34 days in 2020, up to 2.9% off). Delisted symbols still return bars. Requests ending in the last 15 minutes are rejected on Basic, so handlers cap the end at now−16 min. |
| `/v1beta1/options/bars` (1Day) | `option_bars` | Up to 1,000 contracts per job in the backfill, 10,000 in the daily refresh (one request per ~1,800, one commit per job). History since 2024-02-01 only. OPRA-derived OHLCV, vwap and trade count. No quotes, no greeks, no open interest. Contains a bad print on Saturday 2024-06-01 (deleted 2026-11-08) and Cboe overnight-session bars for SPX/SPXW/SPXO/XSP/VIX/VIXW dated on Sundays and holidays. |
| `/v2/options/contracts` | `option_contracts` | Every active contract with **today's** open interest (OCC, previous session) and the previous close. `expiration_date_lte` defaults to the next weekend, so we always pass `<year+5>-12-31`. Expect ~1M+ contracts a day. Alpaca keeps no history, so a missed morning is lost for good. |
| `/v1beta1/options/snapshots/<sym>` (`feed=indicative`) | `option_snapshots` | Latest quote, implied vol and greeks. On Basic these are Alpaca's **indicative** values, not OPRA. Only meaningful during the session, which is why the job refuses to run outside 15:00–16:59 ET on its session date (and takes nothing on a non-session). 1,000 per page; filters `expiration_date(_gte/_lte)`, `strike_price_gte/lte`, `type`, `root_symbol`. Index roots are separate underlyings: `SPX` returns only the AM-settled SPX root, `SPXW` only SPXW (while `/v2/options/contracts` lists both under `underlying_symbols=SPX` with a `root_symbol`). SPX/SPXW snapshots came without IV or greeks (2026-12-06; SPY had them). Quotes stop updating at 16:00 ET for SPX/SPXW and equity options, 16:15 for SPY. |
| `/v1/corporate-actions` | `actions` | Grouped by type (`cash_dividends`, `forward_splits`, `reverse_splits`, `stock_mergers`, `cash_mergers`, `spin_offs`, `name_changes`, `worthless_removals`, ...). Cash dividends also go to `dividend_events`. History since 2016. Amounts are as paid. Declaration dates are usually missing. Mergers, spin-offs, name changes and similar types carry their symbols only in the payload. Some splits are recorded on the wrong date, with the wrong ratio, or not at all, and some spin-offs are recorded as splits; section 9 checks every one against prices. The same dividend sometimes appears under two ids (659 groups). |
| `/v2/calendar` | `calendar` | One request, 1970 to three years out. Early closes are 13:00 ET. |
| `/v1beta1/news` | `news` | Since 2015-01-01, ~1–2k articles a day, 50 per page, sorted ascending. Bodies excluded (`include_content=false`). About 11% of articles have no symbols. |

Limits: **200 requests a minute shared** by every Alpaca worker; `X-RateLimit-Remaining ≤ 2` pauses everyone. More
Alpaca workers don't add throughput; bigger batches do.

### SEC EDGAR

`SEC_USER_AGENT` must include a contact email. Bulk files are preferred over per-company calls.

| Source | Stage | Expect |
|---|---|---|
| `company_tickers.json` | `sec_tickers` | ~10k current ticker → CIK pairs. One CIK per ticker. |
| Nightly `submissions.zip`, main `CIK##########.json` files only | `sec_entities` | ~992k entities (companies, funds, people): current name, `formerNames` with dates, the tickers and exchanges SEC lists today (empty for nearly every delisted company) and SIC. |
| Nightly `submissions.zip` (main file plus `-submissions-N` history shards) | `sec_bulk_filings` (per CIK: `sec_filings`) | ~27M filings for every entity since 1993. A handful are dated 1980-01-02 (placeholder dates in the source). `acceptanceDateTime` is true UTC. The same files' `items` field (8-K item codes, also Form D and a few others) goes to `sec_filing_items`: ~3.37M filings, 2.19M of them 8-K/8-K/A. |
| Nightly `companyfacts.zip` | `sec_bulk_financials` (per CIK: `sec_financials`) | ~127M XBRL facts. Every value from every filing, including restated comparatives, so the same period appears once per filing that reported it. `fy`/`fp` describe the **filing**, not the period. |
| Quarterly Form 345 data sets | `insider_bulk` (per filing XML: `insider_filings`) | ~10M Form 3/4/5 transactions. Transaction dates can be wrong in the source: 148 rows before 1990 (some with years like 0012) and 67 more than a month in the future. Multi-owner filings are attributed to the first owner. Every owner, with `RPTOWNER_RELATIONSHIP`/`RPTOWNER_TITLE` and the filing's `AFF10B5ONE` (2023 sets on), goes to `insider_owners`: ~4.87M rows, 4.50M filings 2006..2026-Q3. |

Limits: about 10 requests a second. A "Request Rate Threshold Exceeded" 403 blocks for ~10 minutes and puts every SEC
worker into a shared 600 s cooldown.

### US Treasury

| Source | Stage | Expect |
|---|---|---|
| Daily par yield curve XML, one request per year | `treasury` | Par nominal yields since 1990 for 14 tenors. Some tenors start later: 1M in 2001, 2M in 2018, 4M in 2022, 1.5M in 2025, and 20Y in 1993-10. 30Y has no values from 2002 to early 2006, while Treasury had suspended the bond. `N/A` values are skipped (no row), not stored as NULL. |

### Yahoo Finance (via yfinance)

Unofficial, throttled hard, and best effort. Each request is paced by `YF_PAUSE_SECONDS` (+ jitter). In a batch, a
symbol Yahoo doesn't know is recorded as a miss; the job only fails if every symbol fails.

| Call | Stage | Expect |
|---|---|---|
| `quoteSummary` (`assetProfile,quoteType`) | `profiles` | Sector, industry, quote type. Current values only, no history. |
| `Ticker.actions` (one history request per symbol) | `dividends` | Dividends, splits and (funds) capital gains since 1962, stored as returned in `yahoo_actions`; the dividends also go to `dividends`. **Cash amounts are adjusted for every later split** (AAPL Feb 2020: 0.1925, actual 0.77); split values are new shares per old. `silver.events_yfinance` converts the cash back to as paid (section 9.3). Yahoo is the only corporate-action source before 2016 and fills events Alpaca missed. |
| `Ticker.get_earnings_dates(limit=40)` | `earnings` | ~40 quarters of past and scheduled earnings dates with estimate, actual and surprise. Not an estimate history: the estimate is the final consensus as Yahoo shows it today. |
| `quoteSummary` (7 modules) | `analysts` | Rating-change history (real history since ~2012), plus snapshots of consensus, top 10 institutions and funds, insiders, and the holder breakdown. Only for active `EQUITY` symbols. |
| `Ticker.history(interval='1d', auto_adjust=False)`, one per index | `index_prices` | Daily OHLC for ^VIX, ^VIX3M, ^VIX6M, ^VVIX, ^VIX9D, ^GSPC, ^NDX, ^RUT, ^SKEW, ^DJI, ^OEX, ^MOVE (12 requests per job, plus the Cboe CSVs below). Yahoo has ^GSPC from 1927 and ^VIX from 1990; only 2000-01-01 onward is stored. ^VIX6M starts 2008-01-02. Yahoo's ^VIX1Y has no history. Volume is 0 for the VIX family and SKEW. Yahoo also returns a few VIX bars on NYSE holidays (2026-05-25, 2026-09-07, 2026-11-26; silver drops them as `not_a_session`). yfinance logs instead of raising when a symbol has no data, so the handler fails the job when an index comes back empty for more than 10 days of a window on or after its first bar (`collectors.INDEX_FIRST`). |

### Cboe

| Source | Stage | Expect |
|---|---|---|
| `cdn.cboe.com/data/us/options/market_statistics/daily/YYYY-MM-DD_daily_options`, one `http_get` per session (~1 request/s, `CBOE_PAUSE`) | `cboe_options` (`stock_lake/ingest/sources/cboe.py`) | JSON: `ratios` (a list of `{name, value}`: 'TOTAL PUT/CALL RATIO', 'INDEX ...', 'SPX + SPXW + SPXO ...', 'XSP ...', ~27 names, values as 2-decimal strings) and one key per product ('SUM OF ALL PRODUCTS', 'INDEX OPTIONS', 'EXCHANGE TRADED PRODUCTS', 'EQUITY OPTIONS', 'CBOE VOLATILITY INDEX (VIX)', 'SPX + SPXW' (until 2026; then 'SPX + SPXW + SPXO'), OEX, MRUT, DJX, ... ~26 keys), each `[{name: 'VOLUME'|'OPEN INTEREST', call, put, total}]` with integer counts traded on Cboe's own venue, not every U.S. exchange (SPX and VIX trade only on Cboe: OPRA / Cboe volume 0.974 and 0.982 in 2026; single-stock equity options mostly elsewhere: OPRA 8.2-9.3x Cboe EQUITY, 2024-2026; the CSV header reads `EXCHANGE: Cboe`). First file 2019-10-07 (2019-10-04 and earlier, weekends and holidays answer 403 AccessDenied, not 404); the session's file was there two days later (2026-12-04 on 12-06). XSP has a ratio but no block. A layout without product blocks fails the job. 53 rows a session. |
| `cdn.cboe.com/resources/options/volume_and_call_put_ratios/<file>.csv`, 9 files, one `http_get` each, by hand once | `cboe_pc_archive` | A disclaimer line (and a `PRODUCT:` line), then a `DATE`/`Trade_date` header; columns found by name (vixpc and spxpc put the ratio first and puts before calls); `M/D/YYYY` dates. Ranges (2026-12-06): `totalpc`, `indexpc`, `equitypc`, `etppc` 2006-11-01..2019-10-04 (3,253 sessions); `totalpcarchive`, `indexpcarchive`, `equitypcarchive` 2003-10-17..2012-06-07 (~2,175); both sets are Cboe-venue counts (2006-11..2012-06 overlap: median archive / newer 0.997 for EQUITY, 0.995 for TOTAL), except that archive INDEX includes ETP options (archive INDEX / (newer INDEX + ETP) median 0.984, archive / newer INDEX 2.04); `vixpc` 2006-02-24..2019-10-04 (3,427); `spxpc` 2010-07-06..2019-10-04 (2,330; labelled SPX, same volume level as the JSON's SPX + SPXW at the 2019-10 seam: ~1.38M a session in 2019-09/10 vs 1.07-1.74M 2019-10-07..14). The gold view reads the archive files only to 2006-10-31 (before `etppc` starts), so its INDEX includes ETP options before 2006-11-01 (`definition = 'archive_index_incl_etp'`) and EQUITY never does. `spxpcarchive.csv` answers 403. 25,295 rows. |
| `cdn.cboe.com/api/global/us_indices/daily_prices/VIX1Y_History.csv` (redirects to `cdn-api.cboe.com`), one `http_get` per job, whole history | `index_prices` (`collectors.CBOE_SYMBOLS`) | `DATE,OPEN,HIGH,LOW,CLOSE` with `MM/DD/YYYY` dates: 5,002 rows from 2007-01-03 (back-calculated before launch) to the last session. Close-only bars (O = H = L = C) until about 2018-03. One bad bar: 2018-12-03 has high 19.16 < low 19.81 (silver rejects it). Stored as `symbol='VIX1Y'`, `yahoo_symbol='cboe:VIX1Y'`, volume NULL. Any other header fails the job. No key, no published rate limit. |
| `cdn.cboe.com/api/global/us_indices/daily_prices/SET_History.csv` (same CDN and redirect), one `http_get` per job, whole history | `index_prices` (`collectors.CBOE_SYMBOLS`) | `DATE,SET` with `MM/DD/YYYY` dates: the SPX special opening quotation (SOQ, ticker SET), one value per session, 6,987 rows 1998-07-09..2026-12-04 on 2026-12-06 (only 2000 onward is stored). On a standard monthly SPX expiration it is the AM settlement value. Cboe skips 121 sessions since 2000 (116 of them in 2000-2009; 2020-10-16, a monthly expiration, is one). Stored as `symbol='SET'`, `yahoo_symbol='cboe:SET'`, O = H = L = C = SET, volume NULL. A header other than `DATE,SET` (or the OHLC layout) fails the job. |

Terms (cboe.com/terms, updated 2022-11-16; read 2026-12-06): the site's materials are for "general informational and
educational purposes"; personal non-commercial use is allowed, while storing in "a database or retrieval system",
redistribution or derived products need Cboe's prior written consent. The lake keeps the market statistics for the
owner's personal research only and never redistributes them (Optlab shows them as charts, no download). Requests
send http_get's generic User-Agent, no personal details, about one a second.

### OptionsDX (files, no stage)

| Source | Loader | Expect |
|---|---|---|
| `spx_eod_YYYYMM.txt` monthly files the user downloaded by hand from optionsdx.com (free SPX end-of-day set; the `.7z` archives and the extracted files live in `/home/you/data/optionsdx/`, never in the repo). Personal use only, not for redistribution | `lake optionsdx --dir ...` (`stock_lake/ops/load_optionsdx.py`), by hand; no network | Comma-separated, space-padded cells, bracketed header `[QUOTE_UNIXTIME], ... [STRIKE_DISTANCE_PCT]` (33 columns; any other header fails the file). One line per (quote date, expiration, strike) with the call and put side by side; `C_SIZE`/`P_SIZE` are `'21 x 20'` (bid size x ask size); empty cells (IV, volume, some bids). Every quote is 16:00 ET (`QUOTE_UNIXTIME`, `QUOTE_READTIME` and `QUOTE_TIME_HOURS` agree on all 13.96M lines). On disk (2026-12-06): 150 files, 2010-01 to 2023-12 without 2014 and 2021-01..06, 13,960,563 lines, 3,127 quote dates. Quirks: 12 quote dates are not sessions (2012-10-29/30 Sandy, 2018-12-05, and nine 2022 holidays: 2022's 256 dates = 247 real sessions + 9 holidays; four 2022 sessions are missing: 05-11, 06-17, 06-24, 12-16). Each holiday row carries the previous session's official close as `UNDERLYING_LAST` and quotes near (not equal to) that session's; 2022-06-20 most likely holds the missing 2022-06-17. 31 sessions are missing in the covered months. One series per (expiration, strike): see `optionsdx_spx_quotes` (section 8) for the SPX (AM) vs SPXW (PM) dating. No open interest; greeks and IV are the vendor's. |

### DoltHub (SQL API, no stage)

| Source | Loader | Expect |
|---|---|---|
| `GET https://www.dolthub.com/api/v1alpha1/post-no-preference/options/master?q=<SQL>`, table `option_chain` (key `date, act_symbol, expiration, strike, call_put`; decimals sent as strings). Public domain per the repository README. No key, no published limit | `lake dolthub --symbol SPY` (`stock_lake/ops/load_dolthub.py`), by hand; one query per calendar day, ~1 request/s plus latency (measured ~3 s per day), generic User-Agent | JSON with `query_execution_status`; a failed or timed-out query also answers HTTP 200 with another status ("context deadline exceeded" after ~54 s). The key starts with `date`, so a one-date query is fast but `DISTINCT date` for one symbol over a month or a year often times out: the loader asks for every calendar day instead. SPY: weekly Saturday-dated chains in 2019 (2019-02-09 ...), then every other session from 2020 (Mon/Wed/Fri, Tue/Thu the next week: 13 dates in 2020-03, 12 in 2024-06), some on holidays (2020-01-20, 2024-06-19: rejected in silver). Per date 3 expirations (about 2, 4 and 7-9 weeks out: 14/28/60 DTE on 2020-03-16, 14/28/49 on 2024-06-14) and 14-30 strikes near spot, calls and puts: 60-140 rows. bid, ask, IV (`vol`) and greeks; no volume, open interest or snapshot time. |

### Wikipedia

| Source | Stage | Expect |
|---|---|---|
| `en.wikipedia.org/wiki/List_of_S%26P_500_companies` (table `id="constituents"`) and `.../Historical_components_of_the_S%26P_500` (table `id="changes"`), one `http_get` each per run | `sp500` | Today's ~503 members with CIK and 'Date added', and 414 change rows (2026-11-29) from 1976-07-01. The change list was moved to its own article in 2026. It is community-maintained and thin before about 2010 (none for 2001–2002, under 15 a year before 2009). Columns are found by header name; a missing column, a row count outside 480–520 members or under 300 changes, or an unparseable change date fails the job before anything loads. Requests send `WIKI_USER_AGENT` (`stock-lake/1.0 (...; repo URL)`), never an email. |

### Ken French data library

| Source | Stage | Expect |
|---|---|---|
| `mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/<dataset>_CSV.zip` for `F-F_Research_Data_5_Factors_2x3_daily` and `F-F_Momentum_Factor_daily`, one `http_get` each per run (`FRENCH_PAUSE` 1 s), generic User-Agent | `ff_factors` (`stock_lake/ingest/sources/french.py`), weekly | A zip holding one `<dataset>.csv`: description lines (the first says `created by using the YYYYMM CRSP database`), a header `,Mkt-RF,SMB,HML,RMW,CMA,RF` (momentum: `,Mom`), rows `YYYYMMDD,   -0.67, ...` in percent with 2 decimals, a blank line and a copyright line; CRLF line ends. Files of 2026-12-06 (vintage 202609): 5 factors 1963-07-01..2026-09-30 (15,918 sessions), momentum 1926-11-03..2026-09-30 (26,237; every 5-factor date is in it). The newest date lags ~2 months; French rebuilds the whole history from each CRSP vintage, so older values can change. Missing values would be `-99.99` or `-999` (none in these files). Trading days equal `trading_calendar` exactly from 1986; before that Alpaca's calendar lists closures CRSP skips (1985-09-27, election days, 1977-07-14). Any other header, row width or a non-numeric value fails the job before anything loads. 121,745 rows. No key, no published rate limit. |

The data library is free for research. Every run reloads both files whole (upsert on `dataset, factor, trade_date`).

---

## 7. Tables and columns

![Duck Pond /catalog: every table and view with freshness and docs](screenshots/duckpond-catalog.png)

Format:

- **key** = natural key (unique per row, enforced at load).
- **Grain** = what one row is.
- **Sorted by** = `lake.SORTED_BY`.
- Under "Expect" are the invariants; the ones enforced by a `contracts.py` rule or a `check_data.py` check are marked ✔.
- Tables are bronze unless the heading says otherwise (section 2); query them through `lake.silver.<table>` or a gold
  view.

### 7.1 Universe and identity

#### `securities`: current Alpaca asset list
Stage `identities` · key `symbol` · grain: one row per ticker as Alpaca lists it today.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker, upper case. When a ticker is in both lists, the active asset wins. |
| alpaca_id | VARCHAR | Alpaca asset uuid |
| name | VARCHAR | Company or fund name |
| exchange | VARCHAR | `OTC` (about half of all rows), `NASDAQ`, `NYSE`, `ARCA`, `BATS`, `AMEX`, `TXSE` |
| status | VARCHAR | `active` or `inactive` |
| has_options | BOOLEAN | Alpaca's `has_options` attribute |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: one row per symbol. Not survivorship-free: this is today's list, and it's missing some delisted names entirely.
Stage `asset_lookup` adds rows for priced symbols missing from both lists (one `/v2/assets/<sym>` request each).

#### `security_identity`: one row per Alpaca asset
Stage `identities` · key `security_id`.

| Column | Type | Meaning |
|---|---|---|
| security_id | VARCHAR | `alpaca:<asset uuid>` |
| issuer_cik | VARCHAR | Not populated yet (NULL) |
| alpaca_asset_id | VARCHAR | Asset uuid |
| security_type | VARCHAR | Alpaca class (`us_equity`) |
| exchange, status | VARCHAR | As in `securities` |
| first_seen_at | TIMESTAMPTZ | First time *this system* saw the asset (kept across runs) |
| last_seen_at | TIMESTAMPTZ | Most recent run that saw it |
| retrieved_at | TIMESTAMPTZ | Load time |

#### `security_identifier_history`: observed identifiers per asset
Stage `identities` · key `security_id, identifier_type, identifier_value, observed_at`.

| Column | Type | Meaning |
|---|---|---|
| security_id | VARCHAR | `alpaca:<uuid>` |
| identifier_type | VARCHAR | `ticker` |
| identifier_value | VARCHAR | The ticker |
| valid_from, valid_to | DATE | Not populated yet (NULL). No asset has more than one ticker here yet; use the `ticker_history` view for renames. |
| observed_at | TIMESTAMPTZ | When this pairing was seen |
| source | VARCHAR | `alpaca` |
| retrieved_at | TIMESTAMPTZ | Load time |

#### `issuer_ticker_map`: SEC ticker → CIK
Stage `sec_tickers` · key `issuer_cik, ticker`.

| Column | Type | Meaning |
|---|---|---|
| issuer_cik | VARCHAR | 10-digit CIK |
| ticker | VARCHAR | Upper case, SEC style: share classes use a dash (`BRK-B`), Alpaca tables use a dot (`BRK.B`) |
| company_name | VARCHAR | SEC title |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: each ticker maps to a single CIK (verified). A CIK identifies an issuer, not a share class: GOOG and GOOGL share
one.

#### `sec_entities`: every EDGAR entity
Stage `sec_entities` (bulk, main files of the nightly `submissions.zip`, 48 parts) · key `issuer_cik`.

| Column | Type | Meaning |
|---|---|---|
| issuer_cik | VARCHAR | 10-digit CIK |
| name | VARCHAR | Current EDGAR name, upper case, sometimes with a state tag (`APPLE INC /CA/`) |
| former_names | VARCHAR | JSON list of `{name, from, to}` (dates `YYYY-MM-DD`), newest first; NULL if never renamed |
| tickers | VARCHAR | Comma list of tickers SEC lists **today** (dash style, `BRK-B`); NULL for nearly every delisted company |
| exchanges | VARCHAR | Comma list aligned with `tickers` |
| sic | VARCHAR | 4-digit SIC code |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: ~992k rows, mostly people and funds. A snapshot as of the zip date; its use is finding the CIK of companies that
no longer trade (`issuer_links`).

#### `profiles`: Yahoo classification
Stage `profiles` · key `symbol` · overwritten on each run (no history).

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker |
| sector, industry | VARCHAR | Yahoo's GICS-like labels; NULL for ETFs and funds |
| quote_type | VARCHAR | `EQUITY`, `ETF`, `MUTUALFUND`; Yahoo's literal `NONE` or NULL when it has no type (~270 symbols) |
| retrieved_at | TIMESTAMPTZ | Load time |

### 7.2 Equity prices and corporate actions

#### `prices`: daily stock bars
Stage `prices` · key `symbol, trade_date, adjustment, feed` · sorted by `symbol, trade_date`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker as requested (current ticker; Alpaca maps older names, so META's history includes the FB years) |
| trade_date | DATE | ET session date |
| open, high, low, close | DOUBLE | Dollars, **unadjusted** for `adjustment='raw'` |
| volume | BIGINT | Shares, all trades Alpaca counted (see section 6 for pre-2023) |
| adjustment | VARCHAR | `raw` (the only value loaded). `split`, `dividend` and `all` are allowed by the CLI but not used: adjusted series go stale after each new split. |
| feed | VARCHAR | `sip` (the only value loaded; `iex` allowed) |
| retrieved_at | TIMESTAMPTZ | Load time; always after the session was final |

Expect:
- ✔ trade_date between 2016-01-01 and today.
- ✔ high ≥ low, close within [low, high], all prices > 0.
- ✔ volume ≥ 0.
- ✔ trade_date is a trading session.
- ✔ The bar was retrieved after that session's close.
- ✔ SPY has a bar on every calendar session.
- Raw prices jump on split days; that's expected (21k moves of more than 45% in raw data).
- ~1.38M bars have volume 0 with open = high = low = close (2026-12-07). Treat them as no trades. Runs of 20+ on
  consecutive sessions (482k bars) are not in `silver.prices` (rule `placeholder_run`, section 2).

#### `actions`: every Alpaca corporate action
Stage `actions` · key `action_id` · sorted by `symbol, process_date`.

| Column | Type | Meaning |
|---|---|---|
| action_id | VARCHAR | Alpaca uuid |
| symbol | VARCHAR | **NULL** for mergers, spin-offs, rights distributions, unit splits and name changes; their symbols are in `payload` (`acquiree_symbol`/`acquirer_symbol`, `old_symbol`/`new_symbol`, `source_symbol`/`new_symbol`). Set for the other types. |
| action_type | VARCHAR | Alpaca group key: `cash_dividends`, `forward_splits`, `reverse_splits`, `unit_splits`, `stock_dividends`, `spin_offs`, `stock_mergers`, `cash_mergers`, `stock_and_cash_mergers`, `name_changes`, `worthless_removals`, `rights_distributions`, `redemptions`, `partial_calls`, `reorganizations`, `capital_gains_distributions` |
| process_date | DATE | When Alpaca processed it (≈ effective date) |
| payload | VARCHAR | The full JSON record (ratios like `old_rate`/`new_rate`, cash amounts, new symbols). Parse with `json_extract`. |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: process_date between 2016 and today. Bronze: `scripts/derive.py` rebuilds `silver.events_alpaca` from these
payloads every run (section 9), so analysis never needs to parse `payload`.

#### `dividend_events`: Alpaca cash dividends (raw amounts)
Stage `actions` · key `event_id, source` · sorted by `symbol, ex_date`.

| Column | Type | Meaning |
|---|---|---|
| event_id | VARCHAR | Alpaca uuid |
| symbol | VARCHAR | Ticker |
| declared_date | DATE | NULL in every row so far (Alpaca doesn't send it) |
| ex_date, record_date, payment_date | DATE | record/payment dates are NULL on ~100k ordinary dividends |
| amount_per_share | DOUBLE | Dollars per share **as paid** (not split-adjusted) |
| currency | VARCHAR | NULL in every row so far (USD implied) |
| dividend_type | VARCHAR | `ordinary` or `special` |
| source | VARCHAR | `alpaca` |
| payload | VARCHAR | Full JSON record |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect:
- ✔ amount > 0 (reject rule: non-positive rows are left out of `silver.dividend_events`).
- ✔ ex_date no more than 2 years out and amounts above $1,000 are flagged (source outliers up to ~200k; one typo ex_date
  3026-03-31, YOKEY).
- ✔ The same (symbol, ex_date, amount) shouldn't appear under two event ids. 659 do; that duplication comes from Alpaca,
  and the resolution collapses it (section 9.4).

Still written by `h_actions` from the same pages as `actions`, and kept for compatibility. The resolved dividends are in
`corporate_events` and the `dividends_clean` view.

#### `dividends`: Yahoo dividend history (split-adjusted)
Stage `dividends` · key `symbol, ex_date, source`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker |
| ex_date | DATE | Ex-dividend date |
| amount | DOUBLE | Dollars per share, **adjusted for later splits** (Yahoo's convention) |
| source | VARCHAR | `yfinance` |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: ✔ Rows that are more than 10% below the matching `dividend_events` amount are flagged as split-adjusted (8.4k).

Bronze, kept for compatibility: the same dividends are in `yahoo_actions`, and `silver.events_yfinance` holds them as
paid. `dividends_clean` reads this table only for pre-2016 rows of symbols with no `silver.events_yfinance` rows yet,
marked `split_adjusted = true`.

#### `yahoo_actions`: Yahoo corporate actions as returned
Stage `dividends` (yfinance `Ticker.actions`) · key `symbol, action_date, action_type`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker requested (Alpaca format) |
| action_date | DATE | Ex-date of the action (US/Eastern) |
| action_type | VARCHAR | `dividend`, `split` or `capital_gain` (from the `Dividends`, `Stock Splits`, `Capital Gains` columns) |
| value | DOUBLE | As Yahoo returns it. Dividends and capital gains: dollars per share **adjusted for every later split**. Splits: new shares per old (4.0 = 4-for-1, 0.05 = 1-for-20). Days with 0 aren't stored. |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: one row per (symbol, day, type). Bronze: read `silver.events_yfinance` (as paid) instead. 0 rows on 2026-11-08;
it fills as the `dividends` stage reruns with the `Ticker.actions` handler.

#### `trading_calendar`: exchange sessions
Stage `calendar` · key `trade_date`.

| Column | Type | Meaning |
|---|---|---|
| trade_date | DATE | Every NYSE/Nasdaq session, 1970 to three years out |
| open_time, close_time | VARCHAR | Regular session, ET `HH:MM` (`09:30`, `16:00`; `13:00` on early closes) |
| early_close | BOOLEAN | close_time < 16:00 |
| session_open, session_close | VARCHAR | Extended session (`04:00`–`20:00`; `17:00` close on early-close days) |
| settlement_date | DATE | T+n settlement date for trades on trade_date |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: ~250 sessions a year, early closes around July 3, Black Friday and Christmas Eve. This table defines what counts
as a session for every other check.

### 7.3 Options

#### `option_bars`: daily option OHLCV
Stage `option_bars` · key `contract, trade_date, feed` · sorted by `contract, trade_date` · stored in bucket folder
`option_bars__v2/` since its 2026-11-08 rebuild.

| Column | Type | Meaning |
|---|---|---|
| contract | VARCHAR | OCC symbol |
| underlying | VARCHAR | OCC root parsed from the symbol (`SPXW`, `BRKB`, `APO1`), not necessarily a ticker in `prices` |
| expiration | DATE | Parsed from the symbol |
| kind | VARCHAR | `C` or `P` |
| strike | DOUBLE | Dollars (symbol's 8 digits / 1000) |
| trade_date | DATE | ET session date |
| open, high, low, close | DOUBLE | Dollars per share of underlying (×100 per standard contract) |
| volume | BIGINT | Contracts; never 0 (a day with no trades has no row) |
| vwap | DOUBLE | Volume-weighted average price |
| trade_count | BIGINT | Number of trades |
| feed | VARCHAR | `historical` |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect:
- ✔ trade_date between 2024-02-01 and today.
- ✔ trade_date ≤ expiration.
- ✔ underlying parsed (never NULL).
- The parsed columns match the symbol (audited on all 182.8M rows; not a standing check).
- ✔ OHLC consistent and > 0 (warn level: two one-cent bars have low = 0).
- ✔ trade_date is a session, except SPX/SPXW/SPXO/XSP/VIX/VIXW overnight bars (warned separately).
- ✔ Retrieved after the session was final.
- vwap within [low, high]; 253 bars violate this by more than 0.1%.
- Roots ending in a digit (959 roots, ~398k bars) are **adjusted contracts** whose deliverable isn't 100 shares. Don't
  price them with a ×100 multiplier or with the plain stock's close.

#### `option_bars_1m` and `stock_bars_1m`: 1-minute bars (2024 onward)
Stages `option_bars_1m` / `stock_bars_1m` (source `alpaca`) · keys `contract, ts` / `symbol, ts` · partitioned by
`year(session_date), month(session_date)` (bucket folders `year=YYYY/month=M/`) · sorted by
`underlying, session_date, contract, ts` / `symbol, ts`.

Queued by `scripts/seed_minute_bars.py`, not `backfill.py`; the `nightly_minute_bars` job runs it and the minute worker
each weeknight at 21:05 ET for the days not covered yet (section 3, "Who runs what").

| Column | Type | Meaning |
|---|---|---|
| contract / symbol | VARCHAR | OCC symbol (options) / current Alpaca ticker (stocks) |
| underlying, expiration, kind, strike | | Options only: parsed from the OCC symbol at load, exactly as in `option_bars` |
| ts | TIMESTAMPTZ | Bar **start** in UTC; the bar covers `[ts, ts + 1 min)` |
| session_date | DATE | ET calendar date of `ts` (partition key; joins `option_bars.trade_date` / `prices.trade_date`) |
| market_session | VARCHAR | Stocks only: always `regular`. Only bars starting in `[open_time, close_time)` of the session's `trading_calendar` row are loaded (09:30–16:00 ET; 13:00 close on early-close days) |
| open, high, low, close | DOUBLE | Trade prices in the minute, unadjusted; options per share of underlying (×100 per standard contract) |
| volume | BIGINT | Contracts / shares in the minute, ≥ 1 |
| vwap | DOUBLE | Volume-weighted average price in the minute |
| trade_count | BIGINT | Trades in the minute |
| feed | VARCHAR | `historical` (options, as in `option_bars`) / `sip` (stocks) |
| retrieved_at | TIMESTAMPTZ | Load time |

How they load:
- Requests mirror alpaca-py's `OptionBarsRequest` / `StockBarsRequest` (`timeframe=TimeFrame.Minute`; stocks `feed=SIP`,
  `adjustment=RAW`, `asof` unset like `prices`), built with the SDK model's `to_request_fields()` and sent through
  `pages()`/`http_get`, so the shared pacer, cooldowns, `RateLimited` deferral and `data/apilog` apply.
- One request carries the whole id list; each page holds up to 10k bars across ids.
- Raw pages are **not archived** (~1 MB per page; `data/raw` would fill the local disk).
- One job = one calendar month for up to 3,000 contracts / 500 symbols, packed to ~1M expected rows from the daily
  tables (`scripts/seed_minute_bars.py`), so nearly every page comes back full.
- Alpaca answers 414 above ~64 KB of URL, so `url_chunks()` sends a long contract list as ~1,800-contract requests (each
  paginated); the job still commits once.
- Run ONE worker process with `--threads 10`: each thread claims, fetches and loads its own job (own queue and DuckDB
  connection), so fetches overlap while every request goes through the shared pacer. One serial worker is latency-bound
  at ~76 req/min (0.66 s median per 10k-bar page).
- The 2024-02 option jobs start at 2024-01-18, Alpaca's first OPRA minute bar (the daily table starts 2024-02-01).
  Months are queued newest first.
- Window: ET midnight before `start` to the last second of `end` (ET), capped at `last_final_session()` and now−16 min
  (whole ET days: Alpaca has no regular-hours parameter, so stock pages also carry pre/post bars, which the handler
  drops). Both stages are in `coverage.FINAL_ONLY`.
- Loads use `append=True` (one commit per job). `collectors.clear_rerun()` first probes the job's ids and dates and
  deletes them if a re-run (commit landed, queue lease lost) would duplicate them.
- `pipeline.BLACKOUTS`: workers don't claim these stages on weekdays 08:50–09:40 and 15:20–17:05 ET, leaving Alpaca to
  the `morning` and `option_snapshots` jobs. A worker without `--loop` (the one `nightly_minute_bars` starts) exits at
  08:50; the next night's run picks up what is left.
- Rate: `collectors.pace()` spaces every Alpaca request of every process and thread through `data/ratelimit/alpaca.pace`
  (file lock) at `ALPACA_MAX_RPM` (default 195/min, off under pytest), so the minute worker runs at the account limit
  without bursting into 429s.
- Maintenance: the Dagster `platform` jobs `maintain_small` (15-min small-file pass) and `maintain_full` (hourly) run
  `maintain_lake.py`, and `lake_size_guard` writes `data/stop_minute_bars` above 150 GB, so the minute worker (the
  `nightly_minute_bars` job's included) stops claiming.
- `backfill.py` runs its own passes while it runs; `scripts/maintain_loop.sh` is the manual fallback
  ([`docs/OPERATIONS.md`](OPERATIONS.md)).

Expect:
- A row exists **only for a minute with a trade**. Thin contracts have a few bars a day; a missing minute is no trade,
  not missing data.
- **Trades only.** Alpaca has no historical option quotes (`/v1beta1/options/quotes` is 404), no greeks, no open
  interest.
- Stock bars are **regular hours only** (decided 2026-11-09): bars starting 09:30–15:59 ET (12:59 on early closes). Pre-
  and post-market bars are fetched (same pages) but not stored, ~45% of a liquid name's bars.
- Option bars of equity options run 09:30–16:00 ET (some ETF options to 16:15); index roots (SPX/SPXW/SPXO/XSP/VIX/VIXW)
  also have Cboe overnight bars, dated by the ET calendar day (can be a Sunday).
- Rolled up per contract-day, minute volume equals `option_bars.volume` exactly and minute high/low lie within the daily
  bar (2025-03 pilot: 182,052 contract-days, 0 differences).
- Stocks: minute high/low lie within `prices.high/low` (the daily bar's range is the regular session's), but
  `prices.volume` also counts extended hours and trades the minute bars leave out, so the minute volume sums to less
  than the daily (never more). `check_data.py` samples both (see below).
- ✔ Rules (`contracts.py`): OHLC present and consistent, `session_date` in range and ≤ expiration, symbol valid
  (reject); option price 0, option bar outside 09:30–16:15 ET (non-index roots), stock bar outside regular hours
  (`market_session` not `regular`: reject; ts outside 09:30–16:00 ET: flag).
- ✔ `check_data.py` runs these tables' rules and `contracts.MINUTE_CHECKS` on **sampled sessions only** (the newest
  loaded session plus 1 random one with `--quick`, 5 without), read from the catalog's file stats:
  - `session_date` = ET date of `ts` (error);
  - duplicate keys (error);
  - rollup vs the daily tables (warn);
  - daily option bar without minute bars among loaded underlyings (warn).

  They are left out of the full-table duplicate scan and the `silver.quarantine` count.
- Size: ~1.7B option rows and ~0.8B stock rows (regular hours only) when complete (estimates; see
  [`docs/DEBUGGING.md`](DEBUGGING.md) for measured bytes per row).
- **Summaries:** for MAE/MFE, time-of-day prices and liquidity across many contracts, read the gold tables
  `option_intraday_daily` (one row per contract and session) and `stock_bars_1h` (session-aligned hourly bars),
  section 7.7; read the minutes only for a path inside a day.

#### `option_contract_observations`: daily contract metadata snapshots
Stages `option_contracts` (every active contract, each morning) and `option_snapshots` (the snapshot expiry) · key
`contract, observed_at` · sorted by `contract, observed_at`.

| Column | Type | Meaning |
|---|---|---|
| contract | VARCHAR | OCC symbol |
| observed_at | TIMESTAMPTZ | Run time; every run adds a full new snapshot |
| underlying | VARCHAR | Alpaca's `underlying_symbol` (a ticker, e.g. `BRK.B`), unlike the OCC root in `option_bars` |
| expiration | DATE | |
| strike | DOUBLE | Dollars |
| kind | VARCHAR | `C` or `P`, mapped from Alpaca's `call`/`put` at load (older rows converted 2026-11-08) |
| open_interest | BIGINT | Contracts, as of `open_interest_date` |
| open_interest_date | DATE | The session the OI figure is for (usually the previous session) |
| prior_close | DOUBLE | Last close Alpaca has |
| prior_close_date | DATE | Session of that close |
| status | VARCHAR | `active` |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: about 1M+ rows per morning run, one `observed_at` per run. To build an open-interest history, take the latest
observation per (contract, open_interest_date).

#### `options_eod`: end-of-day quote snapshots (indicative)
Stage `option_snapshots` · key `contract, session_date, feed`.

| Column | Type | Meaning |
|---|---|---|
| contract | VARCHAR | OCC symbol; only the 16 strikes nearest spot (calls and puts) for the requested expiry |
| session_date | DATE | Session the snapshot was taken in |
| expiration | DATE | |
| strike | DOUBLE | Dollars |
| kind | VARCHAR | `C` or `P` |
| bid, ask | DOUBLE | Latest quote |
| quote_ts | TIMESTAMPTZ | Quote time (UTC) |
| iv | DOUBLE | Implied volatility, fraction |
| delta | DOUBLE | -1..1 |
| volume | BIGINT | Same-session `option_bars` volume if already loaded, else NULL (never defaulted to 0) |
| open_interest | BIGINT | From contract metadata |
| open_interest_date | DATE | |
| prior_close, prior_close_date | DOUBLE, DATE | From contract metadata |
| feed | VARCHAR | `indicative` on the Basic plan |
| collected_at | TIMESTAMPTZ | Snapshot time |

Two payloads: `expiration` (the 8 stocks: 16 strikes nearest spot of next Friday's expiry, key
`option_snapshots:<sym>:<session>:<expiration>:<feed>`) and `dte` + `strike_range` (chains, from 2026-12: SPY, SPX
and SPXW, every expiry 0-60 calendar days after the session with strikes 75-105% of the previous close; key
`option_snapshots:<sym>:<session>:dte0-60:<feed>`). Chain spot: `prices` raw close (SPY) or `index_prices` SPX
(SPX, SPXW), at most 7 days old. SPX (AM monthlies) and SPXW (PM) are distinct contracts, so the key still holds.

Expect: rows only from live runs between 15:00 and 16:59 ET on a session (empty until the `option_snapshots` job has
run). bid ≤ ask. iv > 0 where present; **SPX/SPXW rows have no iv or delta** (none sent on 2026-12-06): derive them from
the mid, spot and `rates_daily`. ~15k rows a day (~3.9M a year) once the chains run: on 2026-12-04, SPY 3,790, SPX
1,400, SPXW 10,362 contracts (28 expiries) in the band; the 8 stocks add 256. `options_derived` drops SPX/SPXW rows
(no stock price for the root; unchanged on purpose), `options_surface_summary` keeps them with NULL IVs. Rows dated
2026-11-26 (Thanksgiving, quotes from 11-25) predate the non-session guard and stay as loaded.
Possible follow-up: a 16:20 ET run to store closing quotes (`docs/OPERATIONS.md`, option_snapshots).

#### `optionsdx_spx_eod`: SPX end-of-day quotes from OptionsDX files, 2010-2023
Loader `lake optionsdx` (no stage, no schedule) · key `quote_date, expiration, strike, kind` · sorted by
`quote_date, expiration, strike` · partitioned by `year(quote_date)`. Read `lake.optionsdx_spx_quotes` (section 8).

| Column | Type | Meaning |
|---|---|---|
| quote_date | DATE | `QUOTE_DATE`, inside the source file's month (the loader refuses a file otherwise) |
| expiration | DATE | `EXPIRE_DATE` as the vendor dates it (AM monthlies on their Thursday until 2016-08) |
| strike | DOUBLE | Index points |
| kind | VARCHAR | `C` (the vendor's `C_*` columns) or `P` (`P_*`): long format, two rows per vendor line |
| quote_ts | TIMESTAMPTZ | `QUOTE_UNIXTIME`: 16:00 ET on quote_date |
| underlying_last | DOUBLE | SPX at the snapshot (within 0.1% of the official close on all but 10 sessions) |
| dte | DOUBLE | Vendor's fractional days (calendar days ±0.04) |
| bid, ask, last | DOUBLE | Index points per unit (×100 per contract); bid 0 = no bid |
| bid_size, ask_size | INTEGER | The two numbers of `C_SIZE`/`P_SIZE` |
| volume | BIGINT | Contracts that session (sent as decimals, always whole); NULL when empty |
| iv, delta, gamma, vega, theta, rho | DOUBLE | Vendor model values; iv a fraction |
| source_file | VARCHAR | `spx_eod_YYYYMM.txt` |
| retrieved_at | TIMESTAMPTZ | Load time of the run |

Not stored (redundant, checked on every line): `QUOTE_READTIME`, `QUOTE_TIME_HOURS`, `EXPIRE_UNIX` (always 16:00 ET of
`EXPIRE_DATE`), `STRIKE_DISTANCE`, `STRIKE_DISTANCE_PCT` (from strike and `UNDERLYING_LAST`). No OCC contract symbol:
the vendor gives none, the AM monthly's OCC date (the Saturday before 2015-02, the Friday after) differs from the
vendor's date until 2016-08, and the third-Friday rows are not reliably one root, so a built symbol would be a guess.

Expect: 27,921,126 rows from the 150 files (2 × 13,960,563 lines), no duplicate keys (✔ at load), every quote_date in
its file's month (✔ at load). Silver drops 162,108 rows (✔ rules, section 2); baselines per year in
[`docs/DEBUGGING.md`](DEBUGGING.md) §27. Idempotent per month: the loader deletes the month's quote dates, then appends.

#### `dolthub_option_chain`: option chains from DoltHub (SPY from 2019)
Loader `lake dolthub --symbol S` (no stage, no schedule) · key `quote_date, act_symbol, expiration, strike, call_put` ·
sorted by `act_symbol, quote_date, expiration, strike`. Read `lake.dolthub_option_quotes` (section 8). Public domain
per the source repository's README.

| Column | Type | Meaning |
|---|---|---|
| quote_date | DATE | The source's `date` (renamed: end-of-day quote session) |
| act_symbol | VARCHAR | Underlying ticker as sent (`SPY`) |
| expiration | DATE | |
| strike | DOUBLE | Dollars |
| call_put | VARCHAR | `Call` / `Put` as sent (the view maps it to `kind`) |
| bid, ask | DOUBLE | Dollars per share (×100 per contract); bid 0 = no bid |
| vol | DOUBLE | Implied volatility, fraction |
| delta, gamma, theta, vega, rho | DOUBLE | Source greeks (4 decimals) |
| source | VARCHAR | `dolthub:post-no-preference/options` |
| retrieved_at | TIMESTAMPTZ | Load time of the month |

How it loads: for each month of `--from..--to`, one query per calendar day (`SELECT * FROM option_chain WHERE
act_symbol = 'SPY' AND date = 'D'`); an answer that is not `Success` is retried 4 times with backoff, then the run
fails. Then one DELETE of the month's rows for the symbol and one append (`lake.load(..., append=True)`). A month that
already has rows loaded after it ended is skipped (`--reload` refetches it), so a rerun or a resumed run is
idempotent. Full SPY history: ~2,900 requests (one per calendar day 2019-01..2026-12), ~2.5-3 h at the measured
~3 s per request, and ~80-100k rows (~100 rows on ~130 dates a year; estimate from 2020-03 and 2024-06).

Expect ([`docs/DEBUGGING.md`](DEBUGGING.md) §28; local load of 2020-03 and 2024-06, 2026-12-06): 2,448 rows on 25 dates, no duplicate keys, 0 crossed quotes,
10 bid-zero rows; silver rejects 100 rows (`quote_date_not_a_session`: 2024-06-19); 5 of 5 sampled rows equal the
API's. Not refreshed by any job: no `contracts.FRESHNESS` entry. Follow-up (not done): a weekly stage once the history
is loaded (one query per day since the last loaded date, ~7 requests a week).

### 7.4 SEC filings and fundamentals

#### `sec_filings`: every EDGAR filing
Stages `sec_bulk_filings`, `sec_filings` · key `issuer_cik, accession_number` · sorted by `issuer_cik, filing_date`.

| Column | Type | Meaning |
|---|---|---|
| issuer_cik | VARCHAR | CIK whose EDGAR history lists the filing. A Form 4 appears under the company **and** under the insider, so ~27.4M rows hold ~18.9M distinct accessions. Filter `form` and dedupe on `accession_number` when counting filings. |
| accession_number | VARCHAR | |
| form | VARCHAR | `10-K`, `10-Q`, `8-K`, `4`, `13F-HR`, `S-1`, ... (amendments end in `/A`) |
| filing_date | DATE | SEC filing date (filings accepted after 17:30 ET get the next business day) |
| report_date | DATE | Period of report, when there is one |
| accepted_at | TIMESTAMPTZ | EDGAR acceptance time, UTC. Use this as "known at" for event studies. |
| document_url | VARCHAR | Primary document URL |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: filing_date 1993..today (✔ 9 placeholder rows dated 1980-01-02 are flagged).

#### `sec_filing_items`: 8-K item codes
Stages `sec_bulk_filings`, `sec_filings` (same files as `sec_filings`) · key `issuer_cik, accession_number` · sorted by
`issuer_cik, accession_number`. A side table, not a `sec_filings` column: `lake.load()` inserts by position, so a new
column there would need an `ALTER` with every writer stopped.

| Column | Type | Meaning |
|---|---|---|
| issuer_cik, accession_number | VARCHAR | Key, as in `sec_filings` |
| form | VARCHAR | As in `sec_filings` |
| items | VARCHAR | SEC's `items` field as sent: `2.02,9.01`. Only non-empty values are stored |

Expect (cached submissions.zip of 2026-12-05): 3,369,188 rows, 527k CIKs; 8-K 2,102,045, 8-K/A 86,663, Form D 493k
(Reg D items like `06b,3C.1`), `D/A`, `EFFECT`, `REGDEX`, `ABS-15G`. 8-K codes before 2004-08-23 use the old numbers
(`5`, `7`, `12` = results of operations from 2003-03-28). Read `earnings_releases_sec` for Item 2.02.

#### `financial_facts`: XBRL company facts
Stages `sec_bulk_financials`, `sec_financials` · key `fact_id` · sorted by `issuer_cik, concept`.

| Column | Type | Meaning |
|---|---|---|
| fact_id | VARCHAR | sha256 of (cik, taxonomy, concept, unit, start, end, accession, frame) |
| issuer_cik | VARCHAR | |
| taxonomy | VARCHAR | `us-gaap`, `dei`, `ifrs-full`, `srt`, ... |
| concept | VARCHAR | XBRL tag (`Revenues`, `NetIncomeLoss`, `EntityCommonStockSharesOutstanding`, ...) |
| unit | VARCHAR | `USD`, `shares`, `USD/shares`, `pure`, ... |
| period_start | DATE | NULL for instant facts (balance-sheet items) |
| period_end | DATE | |
| fiscal_year | INTEGER | Fiscal year **of the filing** that reported it (SEC `fy`), not of the period |
| fiscal_period | VARCHAR | `FY`, `Q1`..`Q4` **of the filing**; also `H1`, `H2`, `CY`, `T1`, `T3`, `M9` and `''` (~19k rows) |
| value | DOUBLE | In `unit` |
| form | VARCHAR | Form that reported it |
| filed_date | DATE | When it was filed: the point-in-time "known at" |
| accession_number | VARCHAR | |
| frame | VARCHAR | SEC's calendar frame (`CY2023`, `CY2023Q4I`) on the one fact SEC picked per period, else `''` |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect:

- No duplicate `fact_id` (✔ full scan).
- One period appears once per filing that reported it: Apple's FY2023 revenue has three rows, with fiscal_year 2023,
  2024 and 2025.
- For point-in-time fundamentals, pick by `period_start/period_end` and the earliest `filed_date` ≤ the backtest date.
  Never group by `fiscal_year`.

#### `insider_transactions`: Forms 3/4/5
Stages `insider_bulk`, `insider_filings` · key `issuer_cik, accession_number, security_kind, transaction_index` · sorted
by `issuer_cik, transaction_date`.

| Column | Type | Meaning |
|---|---|---|
| issuer_cik | VARCHAR | Company |
| accession_number | VARCHAR | Filing |
| security_kind | VARCHAR | `non_derivative` or `derivative` |
| transaction_index | INTEGER | Position in the filing (document order) |
| reporting_owner_cik | VARCHAR | Insider; first owner on multi-owner filings |
| transaction_date | DATE | As reported (can be wrong in the source) |
| transaction_code | VARCHAR | SEC code: `P` buy, `S` sale, `A` grant, `M` option exercise, `F` tax withholding, `G` gift, `D`, `J`, `C`, ... |
| shares | DOUBLE | Shares (fractional allowed) |
| price_per_share | DOUBLE | Dollars; 0 or NULL for grants and gifts |
| acquired_disposed | VARCHAR | `A` or `D` |
| ownership_type | VARCHAR | `D` direct or `I` indirect |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: ✔ transaction_date between 1990 and a month from today (215 bad dates are flagged: 148 too old, 67 in the
future). The filing date (from `sec_filings`) is when the market learned of the trade, not `transaction_date`.

#### `insider_owners`: reporting owners, roles and Rule 10b5-1
Stages `insider_bulk` (Form 345 `REPORTINGOWNER.tsv` + `SUBMISSION.tsv`), `insider_filings` (XML
`reportingOwnerRelationship`, `aff10b5One`) · key `issuer_cik, accession_number, owner_cik` · sorted by `issuer_cik,
accession_number`. Loaded in the same job as the filing's transactions; every filing of the data sets has rows
(Form 3s and holdings-only filings too).

| Column | Type | Meaning |
|---|---|---|
| issuer_cik | VARCHAR | Company, 10 digits |
| accession_number | VARCHAR | Filing |
| owner_cik | VARCHAR | Owner CIK as sent; joins `insider_transactions.reporting_owner_cik` |
| owner_index | INTEGER | Position in the filing; 0 = the owner `insider_transactions` attributes lines to |
| owner_name | VARCHAR | As filed |
| is_director, is_officer, is_ten_percent_owner, is_other | BOOLEAN | The relationship boxes (`RPTOWNER_RELATIONSHIP` list `Director,Officer`, or the XML `is*` elements); several can be true |
| officer_title | VARCHAR | Free text (`Chief Executive Officer`, `EVP, CFO`, `See Remarks`) |
| other_text | VARCHAR | Description of an Other relationship (`Trustee`) |
| aff_10b5_one | BOOLEAN | The filing's Rule 10b5-1 box (Forms 4/5 since 2023-04-01): TRUE = a reported trade was under a 10b5-1 plan. NULL before and when blank. SEC backfilled it into the 2023-2025 data sets in July 2025 |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect (cached data sets 2006q1..2026q3): 4,874,337 rows, 4,496,561 filings; officer 2.44M, director 2.39M, 10% owner
0.67M, other 0.13M, no box 64k (1.3% before 2023, ~0.05% since); `aff_10b5_one` set on 674,872 rows (66,079 TRUE).
Every `insider_activity` line has an owner row.

### 7.5 Rates, indices and the macro calendar

#### `treasury_yields`: daily par yield curve
Stage `treasury` · key `rate_date, curve_type, tenor, source`.

| Column | Type | Meaning |
|---|---|---|
| rate_date | DATE | |
| curve_type | VARCHAR | `par_nominal` |
| tenor | VARCHAR | `1M`, `1.5M`, `2M`, `3M`, `4M`, `6M`, `1Y`, `2Y`, `3Y`, `5Y`, `7Y`, `10Y`, `20Y`, `30Y` |
| yield_percent | DOUBLE | **Percent**, bond-equivalent par yield |
| source | VARCHAR | `us_treasury` |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect: values match Treasury's published curve (10Y 0.54 on 2020-03-09, 4.98 on 2023-10-19).

- These are par yields, not zero rates.
- `rate_date` follows the bond-market calendar (14 dates aren't stock sessions, 76 stock sessions have no curve), so
  join with an ASOF join on `rate_date <= session`.
- For per-session rates as fractions, read the `rates_daily` view (section 8), which already does that join and the
  1M→3M fallback.

#### `index_prices`: daily index levels (Yahoo, plus VIX1Y and SET from Cboe)
Stage `index_prices` (source `yfinance`) · key `symbol, trade_date` · sorted by `symbol, trade_date`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Index name without the caret: `VIX`, `VIX3M`, `VIX6M`, `VIX1Y`, `VVIX`, `VIX9D`, `SPX`, `NDX`, `RUT`, `SKEW`, `DJI`, `OEX`, `MOVE`, `SET` |
| yahoo_symbol | VARCHAR | Source tag: the Yahoo ticker `^VIX`, `^VIX3M`, `^VIX6M`, `^VVIX`, `^VIX9D`, `^GSPC`, `^NDX`, `^RUT`, `^SKEW`, `^DJI`, `^OEX`, `^MOVE` (`collectors.INDEX_SYMBOLS`), or `cboe:VIX1Y` / `cboe:SET` for Cboe's daily CSVs (`collectors.CBOE_SYMBOLS`) |
| trade_date | DATE | Session date |
| open, high, low, close | DOUBLE | Index levels as Yahoo returns them (float32-style precision, e.g. 7376.85986328125) |
| volume | BIGINT | Yahoo's figure: 0 for the VIX family and SKEW; NULL for VIX1Y and SET (Cboe); an exchange-aggregate share count for SPX/NDX/RUT. Not index liquidity |
| retrieved_at | TIMESTAMPTZ | Load time |

Stored from **2000-01-01** only, to keep the table small (71,230 rows for 12 symbols on 2026-12-05; ~6.8k per index that
starts in 2000); Yahoo goes back to 1927 for ^GSPC and 1990 for ^VIX.

- Series that start later begin later: VIX3M 2006-07-17, VVIX 2007-01-03, VIX9D 2011-01-03, MOVE 2002-11-12, VIX6M 2008-01-02, VIX1Y
  2007-01-03 (Cboe; Cboe back-calculated it before launch and gives close-only bars, O = H = L = C, until about 2018-03;
  its 2018-12-03 bar has high < low, so silver rejects it and flags the next session with `session_gap_before`).
- Read-only check on 2026-11-29: VIX6M ≥ VIX3M on 90.6% of 4,756 common sessions, VIX1Y ≥ VIX6M on 84.3%.
- `SET` (Cboe, from 2000-01-04, 6,651 rows to 2026-12-04) is the SPX special opening quotation: built from each component's
  opening trade, so on a standard monthly expiration it is the AM settlement value of the SPX options, on other
  days an opening level only. It is not the Yahoo SPX open: on the 214 monthly settlement mornings 2010-2025 with
  both, |SET - open| has a median of 3.8 points and a maximum of 50 (2016-01-15). Flat bars (O = H = L = C). Read it for settlement through `optionsdx_spx_quotes.settlement_value`
  (section 8). Checked against the file on 2026-12-06: 2020-01-17 3,326.19 and 2020-03-20 2,437.98. Cboe has no
  value for 2020-10-16 (a monthly expiration); `market_regime_daily` and the other readers filter by symbol and
  never see it.

- Symbols DJI (Dow, 6,767 bars from 2000-01-03) and OEX (S&P 100, same range) feed option_greeks_daily spot
  (`sqlparts.INDEX_SPOT`: DJX = DJI / 100, OEX and XEO = ^OEX; ^XEO on Yahoo has one bar, unused).
- Adding a symbol means bumping the coverage scope (`index_prices:v4` now, since SET), so the next seed queues one job from
  2000-01-01 and the new symbol gets its history; the old symbols are re-fetched and upserted too (Yahoo revisions
  replace old values).
- Only final sessions are stored (`last_final_session()`, as for `prices`), and a re-run upserts on
  `(symbol, trade_date)`, so overlapping dates are replaced.
- The `morning` job seeds the stage daily; coverage enqueues only the sessions since the last covered day.

Expect: VIX close 82.69 on 2020-03-16; SPX close 7376.86 on 2026-11-06.

- `symbol` does not join to `prices` (SPY is the ETF, SPX the index); join on `trade_date`.
- `lake.silver.index_prices` leaves out the 2 holiday VIX bars (`not_a_session`, section 2), so it has 47,774 of the
  47,776 rows; read it (or `market_regime_daily`, section 8) rather than the bronze table.

#### `cboe_options_daily`: Cboe U.S. options market statistics
Stages `cboe_options` (daily JSON) and `cboe_pc_archive` (CSV archives), source group `cboe` · key `trade_date, product,
measure, source` · sorted by `trade_date, product`.

| Column | Type | Meaning |
|---|---|---|
| trade_date | DATE | Session the statistics are for |
| product | VARCHAR | Cboe's name ('SPX + SPXW', 'INDEX OPTIONS', ...); silver maps the big ones to TOTAL, INDEX, EQUITY, ETP, VIX, SPX |
| measure | VARCHAR | `VOLUME` or `OPEN INTEREST` (daily JSON only) |
| calls, puts, total | BIGINT | Contracts; NULL on XSP's ratio-only row |
| pc_ratio | DOUBLE | Cboe's published volume put/call ratio (2 decimals), VOLUME rows only |
| source | VARCHAR | `daily_json` or `csv:<file>` |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect (checked against the JSON): 2026-12-04 SPX + SPXW + SPXO volume 2,785,890 calls / 3,339,665 puts (ratio 1.20),
open interest 10,891,423 / 14,819,310; INDEX OPTIONS 3,509,668 / 3,799,552 (1.08). 2026-11-20 SPX 3,282,041 /
4,615,033 (1.41).

- Read `cboe_put_call_daily` (section 8): one row per (session, product) with one source picked (daily JSON, then the
  newer CSV, then the *archive file) and both ratios.
- Cboe-venue counts (`scope = 'cboe_venue'` in the view), not every U.S. exchange: SPX ~1:1 with OPRA, single-stock
  equity ~1/8-1/9 of OPRA (`put_call_opra_daily` has both). No contract detail; contract-level open interest is
  `open_interest_history`.
- Overlaps: the *archive CSVs and the newer CSVs are both Cboe-venue and both cover 2006-11..2012-06; EQUITY and TOTAL
  agree within ~0.5%, but archive INDEX includes ETP options (= newer INDEX + ETP, median ratio 0.984). The gold view
  keeps the newer one, so the archive feeds it only to 2006-10-31 (`definition = 'archive_index_incl_etp'` on INDEX).
  The 2019-10-07 CSV -> JSON switch shows no volume break (Sept/Oct ratios in 2019 within the 2016-2021 range).
- The morning job fetches the previous session (`--start` 10 days back); a session not published yet fails its job,
  so the next morning fetches it again. Older missing files are logged and skipped (none seen so far).

#### `macro_events`: FOMC, CPI and NFP release dates
Hand-maintained `overrides/macro_events.csv` (from federalreserve.gov and bls.gov), loaded by
`scripts/load_macro_events.py` (also run daily by the `morning` job) · key `event_type, event_date`.

| Column | Type | Meaning |
|---|---|---|
| event_date | DATE | Release date (US/Eastern) |
| event_type | VARCHAR | `FOMC` (statement day), `CPI`, `NFP` (Employment Situation) |
| event_time_et | VARCHAR | `HH:MM` ET (CPI and NFP 08:30, FOMC 14:00); NULL when unknown |
| detail | VARCHAR | Free text, e.g. the reference month |
| source_url | VARCHAR | Page the date was taken from |
| loaded_at | TIMESTAMPTZ | Load time |

- The loader replaces the whole table in one transaction, so the table always matches the CSV: fix or delete a line and
  re-run.
- Lines starting with `#` are comments; the last line wins per key.
- A missing or empty CSV leaves the table as it is.
- It is a bronze table (it has a `lake.silver.macro_events` view and rules), not a gold one.

#### `sp500_constituents`: S&P 500 members (Wikipedia snapshot)
Stage `sp500` (source `wikipedia`, weekly) · key `symbol, as_of` · sorted by `as_of, symbol`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker as Wikipedia lists it (`BRK.B`, `BF.B`); silver trims and upper-cases it |
| name | VARCHAR | Company name ("Security") |
| cik | VARCHAR | SEC CIK, 10 digits (silver pads shorter ones) |
| added_date | DATE | Wikipedia's "Date added"; NULL when unparseable. Not always the effective date (OKTA 2026-11-04 vs 2026-10-30 in the changes table), and for a few it is an older listing's date (GOOGL 2006-04-03) |
| as_of | DATE | ET date of the run; every run stores a full snapshot |
| retrieved_at | TIMESTAMPTZ | Load time |

503 rows on 2026-11-29 (500 companies; GOOGL/GOOG, FOXA/FOX, NWSA/NWS have two share classes).

- Rules: reject an empty symbol; flag a non-ticker symbol, a malformed CIK, a missing or out-of-range `added_date`.
- `FRESHNESS`: `retrieved_at` within 10 days.

#### `sp500_changes`: S&P 500 additions and removals (Wikipedia snapshot)
Stage `sp500` · key `as_of, row_index` · sorted by `as_of, row_index`.

| Column | Type | Meaning |
|---|---|---|
| change_date | DATE | Effective date as listed |
| added_symbol, added_name | VARCHAR | Ticker and company added; NULL for a removal only |
| removed_symbol, removed_name | VARCHAR | Ticker and company removed; NULL for an addition only (a spin-off) |
| reason | VARCHAR | Wikipedia's reason text |
| as_of | DATE | ET date of the run (full snapshot per run) |
| row_index | INTEGER | Position in the page table, 0 = top (newest) |
| retrieved_at | TIMESTAMPTZ | Load time |

414 rows on 2026-11-29, 1976-07-01 to 2026-10-30. **Incomplete before about 2010**: 0 rows for 2001–2002, 7 for 2000, 8
for 2008, 13 for 2009, then 11–30 a year (S&P makes 20–30 changes a year).

- Tickers are as of `change_date` (FB in 2013).
- Bronze keeps cells as received (one `ALLE |`); silver trims, upper-cases and drops a trailing `|`.
- Rules: reject a NULL or out-of-range `change_date` and a row with no ticker; flag malformed tickers and changes dated
  after `as_of` (announced ahead; the walk skips them until they take effect).
- `FRESHNESS`: `retrieved_at` within 10 days.
- Read gold `sp500_membership` (section 7.7) for membership on a date.

#### `factor_returns`: Fama-French daily factor returns (Ken French)
Stage `ff_factors`, source group `french` · key `dataset, factor, trade_date` · sorted by `factor, trade_date`. Long
form so the two files' different date ranges and any later French file load without a schema change.

| Column | Type | Meaning |
|---|---|---|
| dataset | VARCHAR | The CSV inside French's zip: `F-F_Research_Data_5_Factors_2x3_daily` or `F-F_Momentum_Factor_daily` |
| factor | VARCHAR | French's column name: `Mkt-RF`, `SMB`, `HML`, `RMW`, `CMA`, `RF`, `Mom`; silver: `mkt_rf`, ..., `mom` |
| trade_date | DATE | Session (CRSP trading day) |
| return_pct | DOUBLE | Daily return in **percent** as published (2 decimals); `RF` is the daily 1-month T-bill return |
| crsp_vintage | VARCHAR | CRSP month the file was built from (`202609`) |
| retrieved_at | TIMESTAMPTZ | Load time |

Expect (files of 2026-12-06): 121,745 rows; 1987-10-19 Mkt-RF −17.44, SMB 6.08, Mom −4.68; 2020-03-16 Mkt-RF −12.01;
2026-09-30 HML −0.88, RF 0.01.

- Read gold `factor_returns_daily` (section 8): one row per session, fractions.
- Rules: reject French's missing markers (`-99.99`, `-999`), dates before 1926-07-01 or after the load date, and
  |return| > 50 %; flag `rf` outside 0..0.1 % a day and (from 1986) a date that is not a session.
- `FRESHNESS`: `retrieved_at` within 10 days (each weekly run reloads the whole file), like `sp500`: it checks the
  load, not the data date, which lags ~2 months by design.

### 7.6 Earnings, analysts, holders, news

#### `earnings_events`
Stage `earnings` · key `symbol, expected_earnings_date, observed_at`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | |
| expected_earnings_date | DATE | ET date of the report |
| actual_announcement_at | TIMESTAMPTZ | Yahoo's event time (scheduled time for future dates) |
| estimated_eps | DOUBLE | Consensus EPS as Yahoo shows it on `observed_at` |
| reported_eps | DOUBLE | NULL until reported |
| eps_surprise_pct | DOUBLE | **Percent**, Yahoo's figure (based on unrounded estimates, so it won't always match the two EPS columns) |
| source | VARCHAR | `yfinance` |
| observed_at | TIMESTAMPTZ | Run time; each run adds rows, so take the latest per event |

#### `analyst_rating_changes`: real history
Stage `analysts` · key `symbol, graded_at, firm` · sorted by `symbol, graded_at`. Append-only: each run adds only keys
not stored yet.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | |
| graded_at | TIMESTAMPTZ | When the rating changed (UTC, from Yahoo's epoch) |
| firm | VARCHAR | Broker; `''` when Yahoo has none |
| action | VARCHAR | `up`, `down`, `main` (maintain), `init`, `reit` |
| from_grade, to_grade | VARCHAR | Broker's own wording (`Buy`, `Overweight`, `Neutral`, ...) |
| price_target_action | VARCHAR | `Raises`, `Lowers`, `Announces`, `Maintains`, `Removes`, `Adjusts`, or NULL; as Yahoo spells it (one row says `LOwers`) |
| price_target, prior_price_target | DOUBLE | Dollars; NULL when not given |
| retrieved_at | TIMESTAMPTZ | Load time |

#### `analyst_consensus`: snapshot
Stage `analysts` · key `symbol, observed_at, period`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | |
| observed_at | TIMESTAMPTZ | Run time |
| period | VARCHAR | `0m` current month, `-1m`..`-3m` earlier months |
| strong_buy, buy, hold, sell, strong_sell | INTEGER | Analyst counts |
| recommendation_mean | DOUBLE | 1 = strong buy … 5 = strong sell (`0m` only) |
| recommendation_key | VARCHAR | `strong_buy`, `buy`, `hold`, `underperform`, `sell`, `none` (`0m` only) |
| analyst_count | INTEGER | (`0m` only) |
| target_mean, target_median, target_high, target_low | DOUBLE | Dollars (`0m` only) |
| current_price | DOUBLE | Yahoo's price at observation (`0m` only) |

#### `top_holders`: snapshot
Stage `analysts` · key `symbol, observed_at, holder_type, holder` · sorted by `symbol, observed_at`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | |
| observed_at | TIMESTAMPTZ | Run time |
| holder_type | VARCHAR | `institution`, `fund` (top 10 each, from 13F/N-PORT) or `insider` |
| holder | VARCHAR | Organization or insider name |
| report_date | DATE | Filing period (institutions, funds) or the insider's latest position/transaction date |
| shares | BIGINT | Position |
| pct_held | DOUBLE | **Fraction** of shares outstanding (institutions, funds) |
| value | DOUBLE | Dollars |
| pct_change | DOUBLE | **Fraction** change in position since the prior report |
| relation | VARCHAR | Insider's role (insiders only) |
| last_transaction | VARCHAR | Insider's last transaction description (insiders only) |

#### `holder_breakdown`: snapshot
Stage `analysts` · key `symbol, observed_at`.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | |
| observed_at | TIMESTAMPTZ | Run time |
| insiders_pct, institutions_pct, institutions_float_pct | DOUBLE | **Fractions**; Yahoo's values can exceed 1 (max ~13.5) |
| institution_count | INTEGER | |

#### `fund_profiles`: snapshot (fund fees)
Stage `fund_profiles` (source `yfinance`; one `quoteSummary` request, modules
`fundProfile,defaultKeyStatistics,summaryDetail`) · key `symbol, observed_at`.

Seeded with `pipeline.py seed fund_profiles --from-lake --limit 100000 --batch 50`: active symbols whose
`profiles.quote_type` is `ETF` or `MUTUALFUND` (~5.8k). About 2.5 min per 50 funds at the default Yahoo pacing.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | |
| observed_at | TIMESTAMPTZ | Run time; take the latest per symbol |
| fund_family, category, legal_type | VARCHAR | Issuer, Morningstar-style category, Yahoo legal type |
| expense_ratio | DOUBLE | **Fraction** per year (`annualReportExpenseRatio`; SPY 0.000945) |
| net_expense_ratio, gross_expense_ratio, twelve_b1, front_load, deferred_load | DOUBLE | **Fractions**; mutual funds, usually NULL for ETFs |
| turnover | DOUBLE | **Fraction** of holdings traded per year |
| total_assets | DOUBLE | Dollars (`summaryDetail.totalAssets`; SPY ~$797B on 2026-11-09). Not `fundProfile.totalNetAssets`, which is the category's figure in millions (TQQQ showed QQQ's) |
| inception_date | DATE | |
| trailing_yield | DOUBLE | **Fraction**, trailing 12-month distribution yield |

A fund's expense ratio is charged inside its NAV, so it is already in `prices` and `prices_adjusted.close_tr`: never
subtract it again from a price-based return. Symbols Yahoo has no fund profile for get no row. Values are today's;
history builds forward with each run.

#### `news`: Alpaca news headlines
Stage `news` · key `id` · sorted by `created_at`.

| Column | Type | Meaning |
|---|---|---|
| id | BIGINT | Alpaca article id |
| created_at | TIMESTAMPTZ | Publication time, UTC: the "known at" |
| updated_at | TIMESTAMPTZ | Last edit |
| headline | VARCHAR | |
| summary | VARCHAR | NULL when empty (~73% of rows) |
| author | VARCHAR | Provider or byline (`Benzinga Newsdesk`, `Benzinga`, a reporter); NULL on `fiscal.ai` rows |
| source | VARCHAR | Provider as Alpaca sends it: `''` before 2022, then `benzinga`; `fiscal.ai` from 2026 |
| url | VARCHAR | Article link (bodies aren't stored) |
| symbols | VARCHAR | Comma-separated tickers as tagged at publication, `''` when none (101,458 articles in silver on 2026-11-08). Read the `news_symbols` view (section 8) instead of splitting it yourself. |
| retrieved_at | TIMESTAMPTZ | Load time |

2,288,291 rows on 2026-11-08 (2015-01-01 to today). Tickers are as tagged when the article was published, so a renamed
company's news splits across tickers:

- FB has 10,806 articles (2015 to 2026-06; Benzinga kept tagging some Meta news FB after the 2022-06-09 rename);
- META 12,320 (from 2022-02, plus 14 in 2021 about the Roundhill META ETF, now METV);
- SQ 3,742 and XYZ 567 (from 2025-01-22).

`news_symbols.current_symbol` joins them.

---

### 7.7 Gold tables (built by `scripts/derive.py` and `build_gold.py`: weekdays from the `morning` job, Saturdays from `weekly`, hourly while `backfill.py` runs; the minute summaries nightly from `nightly_minute_bars`)

No pipeline stage writes these. Each one is replaced in a single transaction, and comments for every column are in
`stock_lake/core/table_docs/*.md` (loaded by `lake_docs.py`).

**Safety gate:** `derive.py` refuses to rebuild gold (exit 2, gold left as it was) when its inputs look incomplete:

- bronze `actions` under 300,000 rows (checked before anything is written);
- `silver.events_alpaca` under 100,000 rows or under 90% of the Alpaca-sourced rows in the current `corporate_events`
  (after the silver build);
- a resolution with under 90% of those Alpaca-sourced rows (before gold is replaced; a run whose `corporate_events` held
  only inferred rows once replaced the real table).

`--force` skips the gate for a deliberate fresh rebuild.

- `corporate_events`, `event_overrides` and `data_issues` are described column by column in 7.8; section 9 has the rules
  that fill them.
- Ten more gold tables (`insider_activity`, `analyst_actions`, `news_mentions_daily`, `market_breadth_daily`,
  `spy_skew_daily`, `implied_correlation_daily`, `option_volume_daily`, `option_intraday_daily`, `stock_bars_1h`,
  `earnings_move`) are updated incrementally in the same run, not replaced; they are described after `iv_daily` below.
- Every gold write goes through `gold_build.replace()` (incremental gold section below).
- To undo a bad build within 72 h, `scripts/rollback_gold.py` restores one derived table from an earlier snapshot
  (section 11).

| Table | Key | What |
|---|---|---|
| `event_overrides` | symbol, ex_date, event_type, op | `overrides/corporate_events.csv`, reloaded in full on every run (section 9.9). |
| `corporate_events` | event_id | One row per resolved corporate event: the silver events of every source merged, checked against raw prices, plus splits inferred from prices and the overrides, with the price factor each one applies and its `confidence` and `status`. |
| `data_issues` | issue_id | Every anomaly found by the resolution and the contract counts, merged with the previous run (section 10.4). |
| `quarantine_summary` | table_name, rule | Rows per `contracts.py` rule: `action` (`reject`, `flag`), `rows`, `derived_at`. Replaced in full right after issue detection from the same counts (`resolve_events.contract_counts`), zero counts included, so a table listed was scanned. `silver.events_*` rows are the silver build's rejects (`untypable` included). Not counted: `option_bars`, `financial_facts`, `option_bars_1m` and `stock_bars_1m` (`resolve_events.CONTRACT_SKIP`; their rule checks in `check_data.py` count them, the minute tables on sampled sessions), or a table whose rule SQL failed to bind (logged). An empty count leaves the table as it was. Read it for counts; read `silver.quarantine` filtered on `table_name` and `rule` for the rows. No `--only` step: the silver events' rejects come from the full run. |
| `issuer_links` | symbol | Symbol → SEC CIK, built first because `security_master` reads it. `method` in priority order: `sec_current` (`issuer_ticker_map`), `sec_tickers` (symbol in `sec_entities.tickers`), `name_match` (normalized Alpaca name = normalized SEC current or former name, and the CIK filed a 10-K/10-Q/20-F/40-F within a year of the symbol's price history; several qualifying CIKs → the one with a 25/25-NSE/15-12B/15-12G notice within 120 days of the last bar, else dropped). `confidence`: `high` for the first two and notice-confirmed name matches, else `medium`. `security_master.issuer_cik` = current map, else this (`cik_source` says which), so `eps_quarterly`, `shares_outstanding` and `valuation_daily` cover linked delisted names. |
| `split_history` | symbol, ex_date | Every share-count change: the `status = 'applied'` split-type rows of `corporate_events` (splits, reverse splits, stock dividends), several on one day multiplied into one row. Same columns as before the resolution existed, so `eps_quarterly`, `shares_outstanding` and `valuation_daily` didn't change. `ex_date` is the snapped date, `ex_date_recorded` the source's. `source`: `override` if any merged event is an override, else `alpaca` if Alpaca recorded it, `inferred`, or `yfinance`. Before the rework (2026-11-08) it was built from `actions` alone: 7,360 rows, 400 of them inferred from price alone. |
| `eps_quarterly` | issuer_cik, period_end | First-filed quarterly diluted EPS (basic if no diluted) since 2014 (two filings on the same first day: the lower `accession_number`, then the lower value, so a rebuild picks the same fact; 27 such periods on 2026-11-29): `eps_reported` (filing-time basis), `split_factor`, and `eps` on today's basis. Q4 = FY − Q1..Q3 on today's basis (`quarter_source='derived_q4'`). When two fiscal-year facts share a `period_end` with different starts (365 vs 371 days, or a restated start), only the first-filed one derives a Q4, so the key stays unique (before 2026-11-08, 37 duplicate keys failed `check_data`). 224k rows. |
| `shares_outstanding` | issuer_cik, filed_date | Shares per filing, as reported and on today's basis. `shares_source`: `dei` (cover-page count, classes summed) when it is within 3x of the nearest weighted-average count filed in the prior 200 days, else `weighted_diluted` / `weighted_basic` (us-gaap weighted average; also used for multi-class filers with no cover-page count). 297k rows before `shares_source` was added. |
| `option_split_successors` | old_contract, ex_date | Every option contract listed before a split, mapped to its successor contract. Built right after `split_history`; described below. |
| `cik_lineage` | successor_cik, predecessor_cik | Issuers whose SEC CIK changed while the ticker stayed: each successor CIK linked to the CIKs it replaced. Built right after `issuer_links`, incrementally; described below. |

#### `option_split_successors`: option contracts across splits (gold, `option_successors.py`)
Key `old_contract, ex_date` · sorted by `old_contract, ex_date` · rebuilt in full by `derive.py` right after
`split_history` (~40 s); `derive.py --only option_split_successors` runs that step alone.

Built in a temp table and written in one transaction; a build with no rows or under 90% of the current row count writes
nothing (logged), and a failure leaves the table as it was without stopping `derive.py`.

OCC adjusts listed options on a split in one of two ways, and the bars show which:
- **Whole forward split** (2:1, 10:1): same root, strike / ratio, contracts × ratio, deliverable still 100 shares.
  - The old symbol's last bar is the session before ex_date, and the successor symbol trades from ex_date:
    `NVDA240719P01000000` (last bar 2024-06-07) → `NVDA240719P00100000` (from 2024-06-10), 10 contracts per old one.
- **Any other ratio** (3:2, reverse splits, stock dividends; also some ADR whole splits, HDB and WIMI): a new **adjusted
  root** (root + digit, `APG1`), the same number of contracts, deliverable 100 × ratio shares.
  - Strikes are divided by the ratio for 3:2 splits and stock dividends, with the premium multiplier raised to 100 ×
    ratio so the aggregate strike is unchanged (`APG250815C00050000` → `APG1250815C00033330`, multiplier 150; `CBSH1`
    61.90 = 65 / 1.05).
  - Strikes are kept for reverse splits and share exchanges (`TSLY1`, deliverable 50 shares; CLBK's 2.2 second-step
    conversion).

| Column | Type | Meaning |
|---|---|---|
| ticker | VARCHAR | `split_history.symbol` |
| root | VARCHAR | Standard OCC root of the old contracts: the ticker without its dot (`BRK.B` → `BRKB`) |
| ex_date | DATE | `split_history.ex_date` (snapped to the price jump) |
| ratio | DOUBLE | New shares per old share (10, 0.1, 1.05) |
| split_source | VARCHAR | `split_history.source`: `alpaca`, `yfinance`, `override`, `inferred` |
| old_contract | VARCHAR | OCC symbol before the split |
| expiration, kind | DATE, VARCHAR | Of both contracts (a split never changes them) |
| old_strike | DOUBLE | Dollars |
| old_last_session | DATE | Last bar of `old_contract` before ex_date: where a pre-split position's mark ends |
| method | VARCHAR | `relisted` (whole forward split, successor on the same root traded), `adjusted_root` (successor on a new adjusted root traded), `unadjusted` (ratio within 1/1.2..1.2, no adjusted root appeared and the old symbol kept trading: OCC left it alone, as for SCCO's and PHG's small elective stock dividends), `none` (no successor traded within 45 days of ex_date) |
| new_contract | VARCHAR | Successor symbol. `unadjusted`: `old_contract` itself. `none`: the OCC-rule symbol (same root, strike / ratio rounded to the cent unless exact to 1/1000) for whole forward splits, else NULL |
| new_root | VARCHAR | Root of `new_contract` |
| new_strike | DOUBLE | Strike of `new_contract`, dollars |
| qty_multiplier | DOUBLE | New contracts per old: ratio for `relisted` and whole-split `none`, 1 for `adjusted_root` and `unadjusted`, NULL otherwise |
| deliverable_shares | DOUBLE | Shares per new contract on exercise: 100, or 100 × ratio on an adjusted root (OCC pays fractional shares in cash) |
| contract_multiplier | DOUBLE | Dollars per 1.00 of premium of `new_contract`: 100, or 100 × ratio on an adjusted root whose strikes were divided. Position value = contracts × `qty_multiplier` × close × `contract_multiplier` |
| new_first_session | DATE | First bar of `new_contract` on or after ex_date; NULL for `none` |
| derived_at | TIMESTAMPTZ | Build time |

- **Scope:** applied `split_history` rows with ratio ≠ 1 and ex_date after 2024-02-01 whose root (or an adjusted root of
  it) has option bars.
  - Old contracts are the standard root's contracts with a bar in the 45 calendar days before ex_date that expire on or
    after it.
  - Contracts of an earlier adjusted root (ITUB1 across ITUB's next stock dividend) are not mapped.
- **Matching:** strikes within $0.0051 (OCC rounds adjusted strikes to the cent: 50 / 1.5 → 33.33), nearest first.
  - A successor must first trade within 45 days of ex_date, and an adjusted-root successor must have no bar in the 45
    days before it.
  - When a split creates several adjusted roots (ITUB2, ITUB3) or both strike rules fit, the (root, rule) matching the
    most old contracts wins.
  - `relisted` is tried first, so a whole split OCC handled with an adjusted root (HDB, WIMI) can show both methods.
- **Reads:** `lake.silver.option_bars`, one query per split restricted to the contract range `[ROOT0, ROOT:)` (the
  standard and adjusted roots only: OCC symbols are root + yymmdd) and ex_date ± 45 days, so only that root's files are
  read (~0.03 s a split; 982 splits, 2.19M bars on 2026-11-09).
  - Splits whose root has no option bars are dropped up front with a DISTINCT over bronze `option_bars.underlying` (~0.2
    s).
- **Trap:** an old symbol can trade again after ex_date as a **different** contract.
  - After a 2:1 split the old 100 strike's symbol names the new 100 strike (the old 200), and after a reverse split the
    standard root lists new contracts with old strikes (EMKR240517C00002500 went from 0.03 to 0.28 across EMKR's 1:10).
  - Never read `old_contract` bars on or after ex_date as the same position; that is also why `unadjusted` is limited to
    ratios near 1.
- **Checked:** across the session before and the session of ex_date, old value (close × 100) vs new value (close ×
  `qty_multiplier` × `contract_multiplier`) has a median ratio of 0.976 for 16,202 `relisted` pairs, 0.987 for 3,073
  reverse-split `adjusted_root` pairs and 1.04 for 37 divided-strike ones (overnight moves widen the spread).
- **Expect (2026-11-09):** 115,872 rows, 754 splits, 699 with at least one mapped contract; no duplicate key; 1,369
  contracts span two or more splits.
  - By method: relisted 62,717, adjusted_root 18,583, unadjusted 3,024, none 31,548.
  - Whole forward splits: 157 (149 mapped), 62,717 relisted; reverse splits 559 (516 mapped), 18,140 adjusted_root;
    fractional forward 14 (10), 288 adjusted_root; stock dividends ≤ 20% 24 (24), 3,024 unadjusted (SCCO) and 114
    adjusted_root (CBSH, ITUB).
  - NVDA 2024-06-10: 7,650 rows, 7,335 relisted, 315 none; of 1,870 puts that traded on 2024-06-07, 1,808 are relisted
    (1,425 traded again on 2024-06-10).
  - A split less than 45 days old is still filling in (SOXX 2026-11-05: 1,456 of 3,080 `none`).
- **Issue:** `option_successor_missing` (section 10.4): 11 splits on 2026-11-09.

Backtest use: carry a held contract across a split.
```sql
SELECT new_contract, qty_multiplier, contract_multiplier, new_first_session
FROM lake.option_split_successors
WHERE old_contract = 'NVDA240719P01000000' AND ex_date > DATE '2024-06-01' AND method <> 'none';
-- 1 old contract -> 10 x NVDA240719P00100000 from 2024-06-10, 100 per point
```

#### `cik_lineage`: issuer CIK changes (gold, `cik_lineage.py`)
Key `successor_cik, predecessor_cik` · sorted by `successor_cik, predecessor_cik` · updated by `derive.py` right after
`issuer_links` (~20 s full, a few seconds incremental); `derive.py --only cik_lineage [--gold-full]` runs that step
alone.

- Built in temp tables, written in one transaction (the table is small, so it is replaced whole).
- A full build under 90% of the current rows writes nothing, and a failure leaves the table as it was without stopping
  `derive.py`.
- A malformed `overrides/cik_lineage.csv` line stops the run, as for `corporate_events.csv`.

Why: `security_master` gives a symbol only its current CIK, so share counts, EPS and facts filed under an earlier CIK
are not linked to the ticker.

- XOM before 2026-07 sits under Exxon Mobil Corp (0000034088), DIS before 2019-03 under TWDC Enterprises 18
  (0001001039), AVGO under Broadcom Pte (0001649338) and Avago (0001441634), GOOGL/GOOG before 2016 under Google Inc.
  (0001288776); `valuation_daily` has no market cap for them in those years.
- The backtest's universe screen (`backtest/optlab/universe.py` `fallback_caps()`) reads this table for those counts; it
  kept a hard-coded list before.

Evidence (`method = 'sec_succession'`), all from the lake:
1. The successor filed an **8-K12B / 8-K12G3** (successor-issuer registration, Rule 12g-3) on `succession_date` (its
   first one).
2. The predecessor filed a **delisting or deregistration notice** (25, 25-NSE, 15-12B, 15-12G, 15-15D) between 30 days
   before and 90 days after it, and has no ticker in SEC's current map.
3. **Identical XBRL:** at least 30 us-gaap USD facts of ≥ $1M for periods ending in the 1,100 days before
   `succession_date` have the same concept, period and value in both CIKs.
   - The successor's statements carry the predecessor's history (Alphabet/Google 665, Disney/TWDC 979, Broadcom Inc./Pte
     467, ExxonMobil Holdings/Exxon 190).
   - Unrelated companies that file a notice the same week match 0–20 by rounding coincidence.

- `is_primary`: per successor, the predecessor with the most matched facts when the runner-up has under half of it, i.e.
  the CIK whose shares the ticker carried. A merger of equals gets none (Pinnacle Financial 2026: Synovus 343 vs old
  Pinnacle 328).
- Chains are followed along active primary edges, so each earlier CIK of a successor has its own row: `hops = 2` for
  Avago under Broadcom Inc. (`via_cik` Broadcom Pte, `valid_to` 2016-02-01).
- `valid_to = succession_date − 1`: use the predecessor's filings for periods up to it.

Overrides, `overrides/cik_lineage.csv` (`successor_cik, predecessor_cik, succession_date, op, note`), reloaded in full
every run:

- `add` creates a link the evidence can't make (no XBRL overlap, no 8-K12B) and makes it its successor's primary edge
  (an automatic edge for that successor stays, not primary);
- `suppress` keeps an automatic link with `status = 'suppressed'`, out of every chain.

One line on 2026-11-09: Restaurant Brands' LP (QSP) suppressed as a second successor of Burger King (QSR keeps it).

**Incremental** (rules at the top of this section): the fact matching is the expensive part. A run re-matches only the
successors whose evidence can still change:

- an 8-K12B within the last 730 days (the successor's first 10-K with the comparatives may still come);
- any 8-K12B or notice that arrived (`retrieved_at`) after the table's watermark (`max(source_max_retrieved_at)`) − 6 h;
- every successor named in the overrides or holding an override or suppressed row.

Other successors keep their stored direct edges; the chains are recomputed over all edges. Full rebuild: `--gold-full`,
an empty table, or a stored `logic_version` other than `cik_lineage.LOGIC_VERSION` (bump it when the SQL changes).

**Expect (read-only dry run, 2026-11-09):** 123 rows:

- 120 direct edges (115 primary; 4 active but not primary: Broadcom Cayman L.P. under Broadcom Inc., NorthStar Asset
  Management under DigitalBridge, Synovus and old Pinnacle under Pinnacle Financial; 1 suppressed: the QSP line) and 3
  two-hop rows;
- 80 rows have a successor with a ticker today;
- 992 successors checked, ~20 s.

The four cases above resolve; `checks`: `cik_lineage: predecessor has a ticker in SEC's current map`,
`cik_lineage: CIK is the primary predecessor of two successors` (section 10.3), both 0.

| Column | Type | Meaning |
|---|---|---|
| successor_cik, predecessor_cik | VARCHAR | Key. Later and earlier CIK (10 digits); for hops > 1 the successor is the current end of the chain |
| hops | INTEGER | 1 direct; 2+ through `via_cik` |
| via_cik | VARCHAR | The CIK that directly replaced `predecessor_cik` |
| succession_date | DATE | `via_cik`'s first 8-K12B/8-K12G3 (or the override's date) |
| valid_from | DATE | Predecessor's first 10-K/10-Q/20-F/40-F |
| valid_to | DATE | `succession_date − 1` |
| is_primary | BOOLEAN | The predecessor whose shares carried the ticker (see above) |
| status | VARCHAR | `active` or `suppressed` |
| method | VARCHAR | `sec_succession` or `override` |
| symbols | VARCHAR | Successor's tickers in SEC's current map (`GOOG,GOOGL`), dot format; NULL when none |
| successor_name, predecessor_name | VARCHAR | `sec_entities.name` |
| facts_matched, facts_runner_up | INTEGER | Identical facts with this predecessor and with the next-best candidate |
| successor_form, notice_form, notice_date | VARCHAR, VARCHAR, DATE | The evidence filings |
| note | VARCHAR | Override note |
| source_max_retrieved_at | TIMESTAMPTZ | Watermark: newest `retrieved_at` among the 8-K12B and notice filings at build time |
| logic_version, derived_at | INTEGER, TIMESTAMPTZ | Build version and time |

```sql
-- every earlier CIK of a symbol's issuer, and how far its filings count
SELECT l.predecessor_cik, l.hops, l.valid_to FROM lake.cik_lineage l
JOIN lake.security_master m ON m.issuer_cik = l.successor_cik
WHERE m.symbol = 'AVGO' AND l.is_primary AND l.status = 'active';
-- 0001649338 (Broadcom Pte, hops 1, to 2018-04-03), 0001441634 (Avago, hops 2, to 2016-02-01)
```

#### `sp500_membership`: point-in-time S&P 500 membership (gold, `sp500_gold.py`)
Full replace by `scripts/derive.py` (also `derive.py --only sp500_membership`, ~25 s, nearly all of it the CIK
resolution) from the newest snapshot (`as_of`) present in both `silver.sp500_constituents` and `silver.sp500_changes` ·
key `symbol, start_date, end_date` · sorted by `prices_symbol, start_date`.

No snapshot, or fewer than 480 spells, leaves the table as it was.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker S&P used: today's for current members, the removed ticker for ended spells |
| prices_symbol | VARCHAR | Symbol the lake stores its prices under (`ticker_history.current_symbol`: META for FB); else, for a spell that ended before the lake's bars, the one lake symbol of its CIK (ABK 2008 → OSG); else `symbol` |
| cik | VARCHAR | Wikipedia's CIK for current members, else the issuer that used the ticker on `end_date` (`ticker_history.py`); NULL when unresolved |
| name | VARCHAR | Company name from the list or the change row |
| start_date | DATE | Effective date of the add. NULL = a member since before the first change the list records (unknown, not guessed). When `start_known` is false and it is not NULL: the earliest day it could have begun |
| end_date | DATE | Effective date of the removal (first day not a member); NULL = a member today |
| start_known | BOOLEAN | `start_date` is a recorded add |
| start_reason, end_reason | VARCHAR | Wikipedia reason text of the add / removal |
| wiki_added_date | DATE | Wikipedia's "Date added" (current members only) |
| in_lake | BOOLEAN | `prices_symbol` is in `security_master` |
| note | VARCHAR | How the walk linked (or failed to link) the spell; NULL when clean |
| as_of | DATE | Snapshot used |
| derived_at | TIMESTAMPTZ | Build time |
| cik_method | VARCHAR | `wikipedia`, or how `ticker_history.resolve()` found `cik`: `lake_symbol`, `sec_ticker_map`, `sec_entity_tickers`, `cik_lineage`, `name`, `name_prefix`; NULL = no CIK. Added 2026-11-29 (appended; the build adds the column) |

Member on day `d`: `(start_date IS NULL OR start_date <= d) AND (end_date IS NULL OR d < end_date)`.

How it is built (`sp500_gold.walk`):

1. Start from today's list (every spell open, start unknown) and go back through the changes, newest first.
2. On each date, adds are matched first: an added ticker closes the open spell with the same ticker or prices symbol
   (renames through `ticker_history`), else the one open spell with its CIK, else the one current member that no change
   ever adds whose "Date added" is within 7 days (renames the lake cannot link, e.g. HRS 2008-09-16 → LHX).
3. Then each removed ticker opens a spell that ends on that date.

Exceptions are kept and noted, never dropped:

- an add that matches nothing (11 on 2026-11-29: UA.C, FOX 2015, KORS, JOYG, TSO, LUK and 5 before 2000) gets
  `end_date = start_date` (never counted);
- a removal of a ticker that is a member again later (AT&T's T before 2005, MCK, AGN, AN, SUN) closes the later spell
  with `start_date` = the removal date and `start_known` false.

CIKs (`ticker_history.py`, reusable for any (ticker, date, company name)): one set-based query per strategy over every
ticker of the snapshot, first answer wins:

1. the lake symbol (through the rename chain) whose `ticker_segments` CIK filed a 10-K/10-Q/20-F/40-F from 400 days
   before to 120 after the date;
2. SEC's current ticker map;
3. the tickers SEC lists per entity;
4. then the company name, normalized (`norm_name`, the same macro as `issuer_links`), against SEC's current name and the
   former names in use on that date (±30 days);
5. then a whole-word name prefix ('Mead Johnson' → MEAD JOHNSON NUTRITION CO).

Rules across strategies:

- A ticker answer outside the lake's bars yields to a unique name answer when its CIK had no name starting with the same
  word on that date (SUN 2012 → Sunoco Inc, not Sunoco LP; CB 2010 → Chubb Corp, not ACE).
- Every candidate must pass the same filing check, a strategy answers only with exactly one CIK (two filers = no answer,
  never a guess), and a ticker CIK that `cik_lineage` replaced after the date resolves to its predecessor (HFC 2021 →
  HollyFrontier 0000048039, not HF Sinclair).
- The walk sees only the rename chain's symbol plus, with `sp500_gold.MATCH_BY_CIK` on (since PR #48), the resolved CIK,
  which links an add to an open spell when no ticker matches; `fill_cik()` then fills `cik`, `cik_method` and the CIK's
  prices symbol.

Read-only dry run 2026-11-29:

- spells with a CIK 735 → 873 (145 got one, 48 ended spells changed CIK, most of them reused tickers the old segment
  lookup gave today's owner: DOW 2017 was Dow Chemical 0000029915, not Dow Inc; SE 2017 Spectra Energy, not Sea Ltd);
- `cik_method` wikipedia 503, lake_symbol 184, name 170, name_prefix 12, cik_lineage 4, NULL 29 (pre-EDGAR spells ending
  1976, FDIC-filing banks FRC/SBNY, Fannie/Freddie, two-filer ties such as BRCM, ACE 'Chubb', DWDP 'DuPont', names SEC
  spells differently such as TFCF '21st Century Fox' and TSS 'TSYS', and MXIM 2007, which filed no 10-K that year);
- symbols with neither a CIK nor a lake security 118 → 14; `in_lake` spells 780 → 788.

`MATCH_BY_CIK` is on (PR #48): 8 adds link by CIK and the table has 898 spells: TSO 2007 → ANDV, KORS → CPRI, LUK → JEF,
JOYG → JOY, CCR → CFC (no longer EFX by 'Date added').

Read-only check on 2026-11-29 (live fetch, nothing written):

- 902 spells; 503 current members, 248 with a recorded start (196 equal Wikipedia's "Date added").
- TSLA starts 2020-12-21; LEH ends 2008-09-16; META starts 2013-12-23 (added as FB).
- 501–507 members on every change date since 2000. Days above 505 are spin-offs and share-class adds listed before the
  matching removal (2015-09-18 share-class change, 2019-03-19 FOXA/FOX, 2020-04-03 OTIS/CARR, 2020-10-09 VNT, 2021-06-03
  OGN, 2022-02-02 CEG).
- 118 of 871 prices symbols are not in the lake (`in_lake` false; all but 4 of their spells ended before 2020); every
  current member is in it.
- Before about 2010 the set is approximate because the change list is thin.

#### `iv_daily`: 30-day ATM implied vol (gold, `scripts/build_iv_daily.py`)
Key `ticker, trade_date` · sorted by `ticker, trade_date` · not built by `derive.py`.

- A full rebuild (no arguments, ~25 s wall) recomputes every ticker 2024-02-01 onward.
- `--days N` recomputes the last N sessions for every ticker (~20 s, nearly all of it the universe and spot lookups; the
  `morning` job runs `--days 5`).
- Both re-pick the universe, so a new optionable name gets rows from the refreshed sessions on; its earlier history (or
  option bars backfilled late, more than N sessions back) needs a full rebuild.
- `--dry-run` computes on a read-only lake and writes nothing; `--tickers A,B` computes only those (a dry run unless
  `--days` is given, which then replaces only their rows).
- Every run logs how many rebuilt rows match the current table, differ, or are new.

| Column | Type | Meaning |
|---|---|---|
| ticker | VARCHAR | Underlying as in `prices` / `option_bars_clean.ticker` (`BRK.B`); `SPX` for the index (roots SPX + SPXW; not SPXO: SPXW lists its expiries, PM-settled) |
| trade_date | DATE | Session |
| spot | DOUBLE | S: raw close (`prices_adjusted.close`; SPX from `silver.index_prices`) |
| iv30 | DOUBLE | 30-calendar-day ATM implied vol, a fraction |
| iv_lo_dte, iv_lo | INTEGER, DOUBLE | Expiration at or below 30 DTE (7–30) and its sigma; NULL when none qualified |
| iv_hi_dte, iv_hi | INTEGER, DOUBLE | Expiration at or above 30 DTE (30–90) and its sigma; NULL when none qualified |
| method | VARCHAR | `atm_straddle_approx` |
| built_at | TIMESTAMPTZ | Write time |

- **Universe:** every OCC root with bars in `silver.option_bars`, except adjusted roots (ending in a digit) and the
  index roots (`lake_views.INDEX_ROOTS`), mapped to its ticker as `option_bars_clean` does
  (`security_master.option_root` → symbol, BRKB → BRK.B; an unmapped root keeps its name), plus SPX (roots SPX + SPXW).
  - 7,180 tickers on 2026-11-08, of which 5,633 have at least one row. Until 2026-11-08 it was the top 200 by option
    volume plus SPX.
- **Sparse thin names:** a session gets a row only when some 7–90 DTE expiration traded both a call and a put at one
  strike within 10% of S that day and the ticker has a close.
  - Many small names have rows on a fraction of sessions, so read `obs_252` / `obs_all` in `iv_rank_daily` before
    trusting a rank.
  - Their last trades are often stale, so values are noisy: iv30 > 2 on ~0.6% of rows (800 tickers), p99 1.8.
- **Method:** for each expiration 7–90 calendar days out, the ATM strike is the strike nearest S where both the call and
  the put have a bar with close > 0, within 10% of S.
  - σ = (call + put) / (0.8 · S · √T), T = DTE / 365 (Brenner–Subrahmanyam).
  - The nearest expirations at or below and at or above 30 days are interpolated in total variance (σ²T) to 30 days;
    with only one side, its σ is used (~2% of rows for the 200 most active names, about half of all rows because thin
    names list few expirations).
  - Spot exactly halfway between two strikes takes the lower strike (before 2026-11-08 the choice was arbitrary, so a
    rebuild changed iv30 on 859 of the 130,679 old rows, all such ties).
  - Bars dated off-session (Cboe overnight index bars) are dropped by the join to the spot.
- **Reads:** set-based. The universe goes to a `memory.main` table (root, ticker, chunk; shared with the `run_chunks`
  cursors) and the spot of every ticker to another.
  - A full rebuild splits the sorted roots into chunks of ~12M bars (15 chunks) and runs one query per chunk with that
    chunk's contract range (`contract >= 'A' AND contract < 'AB:'`), so DuckLake skips other chunks' files and each
    aggregation stays small (~0.3 s a chunk, ~4 GB RSS).
  - `--days N` runs one query over every root with only the trade_date filter (<1 s).
  - A per-ticker loop measured ~0.09 s a ticker full and ~0.06 s for 5 days, ~11 min and ~7 min over 7.2k tickers, so it
    was dropped.
  - Setup (security_master's root map ~14 s, spot rows ~5 s) dominates both runs.
- **Writes:** built in a local temp table, then one transaction deletes the rebuilt range and inserts. A full build
  under 3,000 tickers or 1M rows writes nothing (exit 2): `iv_rank_daily`'s guard only tells empty from not empty.
- **Accuracy:** bar closes are last trades, not quotes, and not synchronous with the 16:00 spot.
  - Exact Black-Scholes IVs of the same ATM call and put (1M T-bill rate, trailing dividend yield) bracket the
    approximation, and their average matches it within about 0.003: SPY 2024-06-03 25 DTE gives 0.1175 vs 0.1177;
    2025-04-08 24 DTE at about 46% vol gives 0.4597 vs 0.4624.
  - (An earlier check with r = q = 0 on a single leg wrongly showed it reading 3–19 vol points low.)
  - The formula's error grows with σ√T, so names at 100%+ vol are less accurate. Use it to rank and filter, not to
    price.
- **Expect:** 1,317,260 rows, 5,633 tickers, 2024-02-01 to 2026-11-06 (2026-11-08); ~2,000 tickers a session lately.
  - A 5-session refresh rebuilds ~10.4k rows for ~3k tickers.
  - SPY iv30 0.10–0.17 in calm 2024, 0.43 on 2025-04-08.
  - SPX rows start 2026-01-30: `option_bars` has no 7–90 DTE SPX/SPXW bars before that.
  - A ticker that stops trading (WBD, cash merger 2026-10) stops getting rows.

#### Incremental gold: how `activity.py`, `market_gold.py` and `minute_gold.py` stay current

Nine gold tables are updated in place on every `derive.py` run (after `shares_outstanding`, before `data_issues`)
instead of being rebuilt:

- three classify sentiment sources (`activity.py`);
- four hold market history the Optlab Market dashboard used to cache locally (`market_gold.py`);
- two summarize the minute bars (`minute_gold.py`; their rules differ, see `option_intraday_daily` below).

`scripts/build_gold.py [--full] [--dry-run] [--tables a,b]` runs the same step alone; `--dry-run` attaches the lake
read-only and works on temp copies (the minute summaries read their lake table in place and skip every write).
`derive.py --gold-full` rebuilds them all.

Each module keeps its SQL, watermark and scope rules and a `BUILDERS` registry (table → builder). `gold_build.py` holds
what they share:

| Function | What it does |
|---|---|
| `needs_full()` | empty table or another `logic_version` |
| `replace()` | the size guard, then DELETE + INSERT in one transaction |
| `build_all()` | every table; one that fails is logged and the others run |
| `stale_asof_keys()` | see "Late inputs" below |
| `add_missing_columns()` | |
| `run_chunks()` | parallel chunked compute, below |

`run_chunks(work, chunks, db=db)` computes independent chunks on `GOLD_WORKERS` threads (env; default min(2, cpu / 2);
`GOLD_WORKERS=1` is the old sequential loop on `db` itself) and returns their results in chunk order.

- Each chunk gets its own `db.cursor()`: same DuckDB instance, so one `memory_limit` and one thread pool for all workers
  (not one budget each), the attached lake and `memory.main` tables are shared, temp tables are not (inputs every chunk
  reads go in `memory.main`).
- A chunk that raises interrupts the others and the error is re-raised.
- It only computes (queries, numpy, local staging files): the write stays one transaction in the caller.
- `greeks_gold.py` (full and incremental chunks) and `build_iv_daily.py` (full rebuild) use it.

`cik_lineage.py`, `resolve_events.rebuild()` (the full-replace gold tables) and `build_iv_daily.py` write through
`replace()` too. Transactions go through `lake.transaction()`: any error rolls back, so the connection is never left in
a failed transaction; only commit conflicts are retried (8 tries, 1, 2, ... s apart; `rebuild()` 6 tries, 5, 10, ... s).

- **Never a partial table.** Rows are computed into a temp table first, then one transaction deletes exactly the rows
  they replace and inserts them.
  - A full rebuild writes only when it has at least 90% of the current row count (`gold_build.MIN_SHARE_OF_PREVIOUS`);
    an `activity.py` incremental run refuses to drop more than 10% of a table (a broken or empty silver view must not
    wipe gold).
  - Refusals and failures are logged, leave that table as it was, and don't stop `derive.py`; `build_gold.py` exits 2.
- **Full rebuild triggers:** `--full` / `--gold-full`, an empty table, or a stored `logic_version` that differs from the
  module's `LOGIC_VERSION[table]`. **Bump that number whenever a table's SQL changes**; the next run then rebuilds it.
- **What incremental can't see:** rows keep the mapping of the run that wrote them.
  - `insider_activity.ticker` (from `issuer_links`) and `analyst_actions.current_symbol` (from `ticker_history`) reach
    older rows only on a full rebuild.
  - A news article whose symbols change on re-delivery is added to its new (session, ticker) groups and stays counted in
    the old ones.
  - A split or dividend recorded later changes `prices_adjusted` history and a late backfill of old option bars adds
    data, and both reach market rows older than the redo window only on a full rebuild (late *prices* do reach
    `market_breadth_daily`: its arrival watermark below).
  - Run `scripts/build_gold.py --full` after such changes (all seven take ~1 min together).

**Late inputs.** An arrival watermark follows the gold table's own source; an input joined *as of* a date (a Treasury
curve carried forward while Treasury lagged) can arrive after the rows it should have priced.

- A gold table that stores which input date each row used (`option_greeks_daily.r_asof`) asks
  `gold_build.stale_asof_keys(db, gold, key_col, asof_col, input_dates_sql, since=)` for the keys (sessions) where a
  newer input date <= the key now exists, or whose rows used none and one exists now, and redoes them whole.
- Bound it with `since` (the scan reads the as-of column of every row from `since` on).
- It does not see a revised value under a date that already existed.

**Watermarks.**

- `activity.py` uses **arrival time, never the event date**: late Form 4s and SEC's quarterly Form 345 files land with
  transaction dates months back, so a `transaction_date` watermark would miss them.
  - The watermark is `max(source_retrieved_at)` (`max(source_max_retrieved_at)` for news) of the gold table itself, so
    there is no side file.
  - A run re-reads source rows with `retrieved_at > watermark - 6 hours` (`activity.OVERLAP`: `retrieved_at` is a job's
    *start* time, so a long job can commit rows stamped earlier than a shorter job that committed first).
  - The keyed tables also pick up every key in silver but not in gold (a row that entered silver with an old
    `retrieved_at`, e.g. after a reject rule was loosened) and every key in gold no longer in silver.
- `market_gold.py` uses the event date: it recomputes from the 5th-newest stored session (`REDO_SESSIONS`) on, which
  covers late bars, a session completed after the last run and `iv_daily` (refreshed by `build_iv_daily.py` after
  `derive.py` in the `morning` job, which then runs `build_gold.py --tables implied_correlation_daily`).

#### `insider_activity`: classified Form 3/4/5 lines (gold, `activity.py`)
Key `accession_number, transaction_index` (unique among non-derivative silver lines) · sorted by
`transaction_date, issuer_cik`.

Incremental by arrival, in **groups**: the duplicate flag compares lines of one (issuer, owner, transaction_date), so
every group an arriving row touches (and the group its key sat in before) is reclassified whole.

| Column | Type | Meaning |
|---|---|---|
| accession_number, transaction_index | VARCHAR, INTEGER | Key, as in `silver.insider_transactions` (`security_kind = 'non_derivative'` only) |
| issuer_cik | VARCHAR | Company |
| ticker | VARCHAR | The CIK's `issuer_links` symbol whose raw SIP price span covers `transaction_date` ±30 days; then common stock (Yahoo `EQUITY`), the nearest span, the largest total dollar volume, `sec_current` before other link methods, alphabetical (BRK.B over BRK.A, GOOGL for Alphabet). The prices symbol to join on. NULL when the CIK has no link |
| ticker_method | VARCHAR | `issuer_links.method` of that symbol |
| reporting_owner_cik, transaction_date, transaction_code, shares, price_per_share, acquired_disposed, ownership_type, security_kind | | As in silver |
| class | VARCHAR | `open_market_buy` (P), `open_market_sell` (S), `grant_award` (A), `option_exercise` (M, X), `tax_withholding` (F), `gift` (G), `other` (D, J, C, L, I, U, W, Z, ...). By code only: 4,350 P lines are marked disposed and 5,317 S lines acquired; filter on `acquired_disposed` too when it matters |
| value_usd | DOUBLE | `shares × price_per_share`; NULL when no positive price (most grants and gifts). 5,074 lines exceed $500M: source data-entry errors |
| is_duplicate | BOOLEAN | The line repeats an identical line (issuer, owner, date, code, shares, price, A/D, ownership) of another accession. Per group and occurrence number, the accession with the most identical lines keeps them, ties to the earlier accession year, then accession number. `NOT is_duplicate` counts each trade once (the Optlab Sentiment tab's rule: identical lines count once per accession, the largest per-accession count is kept) |
| is_future_dated | BOOLEAN | `transaction_date` after the ET date the row was retrieved (silver already rejects more than a month out; 1 row on 2026-11-09) |
| is_tiny | BOOLEAN | `value_usd < $10,000`; NULL without a value |
| source_retrieved_at | TIMESTAMPTZ | The silver row's `retrieved_at`: the watermark |
| logic_version, derived_at | INTEGER, TIMESTAMPTZ | `activity.LOGIC_VERSION` and write time |

Expect (2026-11-09): 7,353,521 rows, 111,858 `is_duplicate` (exactly the Sentiment tab's dedupe).

- By class (all / not duplicate): open_market_sell 2,666,033 / 2,622,938; grant_award 1,264,967 / 1,249,809;
  option_exercise 992,681 / 976,179; open_market_buy 867,309 / 847,758; tax_withholding 831,867 / 824,914; other 540,372
  / 532,676; gift 190,292 / 187,389.
- Ticker coverage 69.6% of lines (6,825 of 17,807 issuers), 89–90% of lines dated 2016 on (prices start 2016; older
  delisted names have no link); methods: sec_current 4.33M, name_match 0.78M, sec_tickers 4.8k.
- **Coverage lags**: most lines come from SEC's quarterly Form 345 files, so the data can lag up to a quarter: on
  2026-11-09 it is dense through the week of 2026-09-21, thin in the week of 2026-09-28 (959 lines) and has ~20 lines
  after it. The backtester's `data_end` logic (last weekday with ≥ 60% of the median count) finds the usable end.
- `transaction_date` is the trade; the market learns of it at the filing (join `sec_filings` on `accession_number` for
  `filing_date`).
- Role and 10b5-1: the view `insider_activity_roles` adds the owner's `insider_owners` flags, title, `role` (most
  senior of officer > director > ten_percent_owner > other) and the filing's `aff_10b5_one` to every column here, read
  live, so the table's SQL and `LOGIC_VERSION` are unchanged and owners loaded later need no rebuild. Not duplicate,
  on prod with the cached data sets (2026-12-06): open-market buys 847,758 lines, 96.5% with a role (officer 33.4%,
  director 35.2%, 10% owner 21.4%, other 6.5%); sells 99.1%. Filed since 2023-04-01: the box is reported on 100% of
  buy and sell lines; 6.0% of buys and 54.0% of sells are under a 10b5-1 plan.

#### `analyst_actions`: classified rating changes (gold, `activity.py`)
Key `symbol, graded_at, firm` (the silver key) · sorted by `graded_at` · incremental by arrival, per key.

| Column | Type | Meaning |
|---|---|---|
| symbol, graded_at, firm | | Key, as in `silver.analyst_rating_changes` |
| current_symbol | VARCHAR | `symbol` through `ticker_history` on the **retrieval** date (the `news_symbols` rules otherwise): Yahoo files a company's whole history under its ticker at request time (META's rows start 2021-05, before FB → META), so `graded_at` would pick the wrong span (META in 2021 was the Roundhill ETF). 5 rows differ from `symbol` today |
| action | VARCHAR | `upgrade` (Yahoo `up`), `downgrade` (`down`), `initiate` (`init`), `target_only` (`main`/`reit` with a moved price target: both targets present and different, or no prior target and `price_target_action` Raises/Lowers/Adjusts), `maintain` (other `main`/`reit`), `other` (any other action) |
| source_action, price_target_action, from_grade, to_grade | VARCHAR | As received |
| from_rating, to_rating | VARCHAR | Grades on the 5-level scale `strong_sell`, `sell`, `hold`, `buy`, `strong_buy` |
| from_score, to_score, grade_change | INTEGER | 1..5 and `to_score - from_score` (NULL when a side is unmapped or missing) |
| price_target, prior_price_target | DOUBLE | Dollars |
| pt_change_pct | DOUBLE | `price_target / prior_price_target - 1`, a **fraction**; NULL unless both > 0 |
| source_retrieved_at, logic_version, derived_at | | As in `insider_activity` |

Grade vocabulary (`activity.GRADE_SCALE`; matched lower case with spaces, `-` and `_` collapsed, so `Equal-Weight`,
`Equal-weight` and `HOld` match):

| Scale | Grades |
|---|---|
| strong_buy (5) | Strong Buy, Top Pick, Conviction Buy, Action List Buy |
| buy (4) | Buy, Overweight, Outperform, Market Outperform, Sector Outperform, Positive, Outperformer, Accumulate, Speculative Buy, Long-Term Buy, Add, Gradually Accumulate, Above Average, Trading Buy |
| hold (3) | Neutral, Equal-Weight, Hold, Market Perform, Sector Perform, In-Line, Sector Weight, Peer Perform, Perform, Mixed, Fair Value, Market Weight, Sector Performer, Average, Hold Neutral, Speculative Hold, Performer |
| sell (2) | Underweight, Underperform, Sell, Reduce, Negative, Sector Underperform, Market Underperform, Underperformer, Trim, Below Average, Trading Sell, Sector Underweight, Cautious |
| strong_sell (1) | Strong Sell |
| unmapped (NULL) | Not Rated, Tender, Developing, Early-Stage Biotech: 5 of 709,852 non-null grades (0.0007%) |

Expect (2026-11-09): 438,098 rows, 4,645 symbols, 2011-12-08 to 2026-11-07.

- Actions: target_only 279,835, initiate 46,450, downgrade 39,509, upgrade 36,705, maintain 35,599.
- Upgrades average `grade_change` +1.02, downgrades −1.02.
- `to_rating`: buy 260,739, hold 151,288, sell 22,364, strong_buy 3,336, strong_sell 6, NULL 365.
- History is denser in later years (~11k rows in 2012, ~60k a year since 2024).

#### `news_mentions_daily`: news per session and ticker (gold, `activity.py`)
Key `session_date, ticker` · sorted by `session_date, ticker`.

Incremental by arrival (`silver.news.retrieved_at`) per **group**: the articles that arrived give their (session,
ticker) groups, and those groups are recounted from every article in them (the view is read by `created_at` over the
affected sessions only, ±10 days).

| Column | Type | Meaning |
|---|---|---|
| session_date | DATE | `news_symbols.session_date`: first session whose close is at or after the article |
| ticker | VARCHAR | `news_symbols.current_symbol` (FB and META news count for META; an article tagged both counts once) |
| articles | INTEGER | Distinct articles |
| broadcast_articles | INTEGER | Of those, articles tagging more than 10 distinct current tickers (wraps, movers lists). `articles - broadcast_articles` is what the Sentiment tab ranks |
| first_created_at, last_created_at | TIMESTAMPTZ | Earliest and latest article (`last_created_at` is the source max `created_at`) |
| source_max_updated_at, source_max_retrieved_at | TIMESTAMPTZ | Latest `news.updated_at` / `retrieved_at` among the articles; the watermark is `max(source_max_retrieved_at)` |
| logic_version, derived_at | | As above |

The watermark is `retrieved_at`, not `created_at`/`updated_at`: the morning job re-fetches a week of news, and a
backfill can load old articles today; both arrive with a new `retrieved_at` whatever their dates.

Expect (2026-11-09): 2,157,026 rows, 31,842 tickers, 4,098,349 mentions (1,103,882 broadcast), 2015-01-02 to 2026-11-09
(after-close news counts for the next session). META 2026-11-06: 15 articles, 7 broadcast. Market-wide articles with no
tickers are not counted.

#### `market_breadth_daily`: participation per session (gold, `market_gold.py`)
Key `trade_date` · 2016-01-04 on. Universe and counts are `backtest/optlab/market_breadth.py`'s (version 1).

- **Universe:** `security_master` common stocks (quote_type EQUITY or NONE; ETFs/ETNs/funds, `fund_profiles` symbols,
  unclassified ARCA/BATS listings, warrants, units, rights, preferreds, notes, SPACs, Yahoo industry 'Shell Companies'
  and test names out; symbols 1–5 letters plus an optional class letter, NASDAQ 5-letter W/U/R out), and per session:
  traded, raw close ≥ $5, 20-session average dollar volume ≥ $1M.
- **Columns:**
  - `universe`;
  - `advancers` / `decliners` / `unchanged` (close_adj vs the previous bar);
  - `n50`/`above50`, `n200`/`above200` (symbols with 50/200 bars and closes above their simple average);
  - `n252`/`new_highs`/`new_lows` (at or beyond the 252-session high/low, today included);
  - `pct_above50`, `pct_above200` (fractions; the dashboard blanks them while n < 500).

  The A/D line, McClellan oscillator and percentiles are left to readers.
- **Every run reads the whole price history** (~4 s) and keeps the recomputed sessions: the newest `REDO_SESSIONS` (5)
  stored sessions, or from the oldest session among `silver.prices` raw SIP rows with `retrieved_at` after the table's
  `max(derived_at)` − `OVERLAP` (6 h), whichever is older (`market_gold.ARRIVALS`).
  - A late bar changes later sessions' averages and 52-week highs too, so everything from there forward is recomputed;
    the 2026-11-23 prices job that filled 2026-11-09..11-20 after a stall is that case.
  - Reading all of it matters because the dashboard cache read only 420 days back, which drops symbols whose last
    200/252 bars span longer (halted or thin names), so its incrementally built sessions differ from a full build (79 of
    2,728).
- **Expect:** 2,728 sessions; 2026-11-06 universe 3,216, 1,636 up / 1,558 down / 22 unchanged, above 50-day 0.4714,
  above 200-day **0.4889** (the dashboard cache shows 0.4883, see above), 66 new highs, 100 new lows; 2020-03-23 above
  200-day 0.0555, 848 new lows.

#### `spy_skew_daily`: SPY 30-day skew (gold, `market_gold.py`)
Key `trade_date` · 2024-02-01 on. `backtest/optlab/market_volatility.py`'s method (version 1):

- **Input:** every SPY bar in `option_bars_clean` with volume ≥ 1, close ≥ $0.05, 7–75 DTE, out of the money (puts K ≤
  1.02 S, calls K ≥ 0.98 S).
- **IV:** Black-Scholes-Merton IV and delta from the close with S = raw SPY close, r = the `rates_daily` curve
  interpolated at the DTE, q = trailing-12-month dividends / close.
- **Skew points:** per expiry, IV at |Δ| 0.25 (put, call) and 0.50 (ATM = mean of both) by linear interpolation in |Δ|;
  then 30 days by total variance between the nearest expiries each side (14–60 DTE; one side alone when the other is
  missing).
- **Solver:** `market_gold.implied_vol` (vectorized bisection, 60 steps on 0.005–4); stock-lake has no scipy, so the
  normal CDF is Numerical Recipes' erfc fit (error < 1.2e-7): values match the dashboard cache within 7e-7 on all 694
  sessions.
- **Columns:** `dte_lo`, `dte_hi`, `put25`, `call25`, `atm`, `skew` (put25 − call25), `put_atm`, `contracts` (bars with
  an IV).
- **Expect:** 2026-11-06 put25 0.2485, call25 0.1652, atm 0.1977, skew 0.0834; 2025-04-08 put25 0.5146, atm 0.4196.

#### `implied_correlation_daily`: implied and realized correlation (gold, `market_gold.py`)
Key `trade_date` · realized from 2019-01-02, implied from 2024-02-01 (`market_volatility.py`, version 1).

- **Implied:** index IV = SPY `iv_daily.iv30`.
  - Basket = the 50 largest US common stocks by `shares_outstanding.shares` (filed within 200 days, 3+ filings in 400
    days, so 20-F/40-F ADRs drop out) × `close_adj`, one listing per issuer (most traded), 60-session dollar volume ≥
    0.05% of the cap a day, with iv30 in 0.03–3; market-cap weights.
  - `implied_corr = (σI² − Σw²σ²) / ((Σwσ)² − Σw²σ²)`, `dispersion = Σwσ − σI`.
  - `basket_n` (≤ 50), `basket_gaps` (issuers among the 60 most traded with an IV but no usable share count: JPM, V,
    BRK.B, XOM, ... on 2026-11-06), `index_iv`, `avg_iv`.
- **Realized:** the mean of the 55 pairwise 20-session correlations of the 11 SPDR sector ETFs' daily log total returns
  (`realized_corr`, `realized_pairs`; only sessions with all 55).
- Basket size and gaps match the dashboard cache on all 694 sessions.
- **Expect:** 1,974 rows; 2026-11-06 implied 0.2058, dispersion 0.2023, realized 0.297, basket 50 with 9 gaps;
  2025-04-08 implied 0.4927; 2020-03-23 realized 0.8697.

#### `option_volume_daily`: option volume per session, ticker and kind (gold, `market_gold.py`)
Key `trade_date, ticker, kind` · sorted by `trade_date, ticker` · 2024-02-01 on. `backtest/optlab/market_options.py`'s
volume cache (version 1) split by kind.

- **Sums:** `silver.option_bars` summed per root and kind; a bar counts for the first session on or after its date
  (index roots have Sunday/holiday overnight bars).
- **Roots → tickers:** `sqlparts.INDEX_ROOT_TICKER`: SPXW, SPXO → SPX, VIXW → VIX, NDXP → NDX, RUTW → RUT, DJXW → DJX;
  BRKB → BRK.B via `securities`; adjusted roots (APO1) are left out.
- **Columns:** `volume` (contracts), `bars` (contracts that traded), `class`, `volume_adj`, `premium_usd`, `listed`:
  - `class`, by security type whatever the listing status today (`LOGIC_VERSION` 4, `market_gold.VOLUME_CLASS`; before
    it, the class came from today's `security_master.quote_type`, so 1,053 delisted, acquired or renamed tickers such as
    WBD, WBA, X, SQ, KVUE, EA, CFLT, FI, CTRA, CMA, FL were `other` for their whole history):
    - `index` (`sqlparts.INDEX_TICKERS`: SPX, XSP, VIX, NDX, RUT, DJX, OEX, XEO, MRUT; SPXO, Cboe's AM-settled SPX
      Wednesday options from 2026-11-09, counts under SPX from `LOGIC_VERSION` 3). Index volume is effectively absent
      before 2026: SPX OPRA / Cboe venue volume 0.000 in 2024, 0.008 in 2025, 0.974 in 2026 (VIX 0.000 / 0.000 /
      0.982), so leave index out of ratios before 2026;
    - `etf` / `equity`: Yahoo `quote_type` of the ticker, else of the symbol it was renamed to (`ticker_history`:
      SQ → XYZ, FI → FISV, MPW → MPT); else SEC SIC 6221 or a fund name (`FUND_NAME`) → `etf`; else any SEC SIC, CIK
      or Alpaca name → `equity`; else a bankrupt `Q` symbol (SAVE → SAVEQ) → `equity`;
    - `other`: what is left (9 tickers, 79k contracts on 2026-12-08: BPT, LL, CBTXW, ...).

    The class is the one at write time. Change measured 2026-12-08 (read-only, new SQL vs the stored table): 803
    tickers `other` → `equity`, 241 `other` → `etf`, 9 stay `other`; 3,968 equity, 2,192 etf and 5 index tickers
    unchanged; 351,019 of 5,218,187 rows change class, volumes identical.
  - `volume_adj` = `volume` / the underlying's split factor on `trade_date` (`prices_adjusted.split_factor`: product of
    applied split `price_factor`s from `corporate_events` with ex_date after the session; 1 when none): contracts on
    today's share basis, as `prices_adjusted.volume_adj` does for shares. 299,184 rows on 717 tickers differ from
    `volume` (reverse splits included). Share-equivalent, not smoothed: raw counts rose less than k-fold at a k:1
    split (median 30 sessions after vs before: CMG 50:1 12.2x, NVDA 10:1 2.9x, AVGO 10:1 1.7x, NOW 5:1 6.6x, IBKR 4:1
    6.4x), so `volume_adj` steps down there.
  - `premium_usd` = sum of bar `volume` × `vwap` (`close` when NULL) × 100: dollars of premium traded.
  - `listed`: the ticker is listed today (`market_gold.LISTED_EXPR`): a raw SIP price (`security_master.last_price_date`)
    within the 10 newest price sessions, and no merger / worthless removal (`delisted_on`) or rename (`renamed_on`)
    dated on or after that last price; index tickers always. The ticker's own status, never its rename target's: SQ
    (→ XYZ) is not listed. Alpaca's `active` flag is not used: it lags (2026-12-08: ROKU, UTZ, PCRX, PLCE still
    `active` after their mergers or bankruptcy; 78 equity tickers `active` with no price in 10 sessions). Equal on every
    row of a ticker: an incremental run computes today's value for every stored ticker (`refresh_listed`) and rewrites
    the older rows of a ticker whose value changed (in the same DELETE + INSERT). Filter `listed` for lists as of today
    (Optlab unusual volume); keep every row for market-wide history and point-in-time screens. Measured 2026-12-08
    (read-only, LOGIC_VERSION 4 build): equity 3,878 listed / 893 not, etf 2,184 / 249, index 5 / 0, other 0 / 9; of
    5,594 tickers with volume in the newest 21 sessions, 41 are not listed (AES, TECH, PLCE, PSNL, CBTX, ROKU, ...).
  - All three were appended after the table existed: `market_gold.build_table` adds them
    (`gold_build.add_missing_columns`) and inserts in `lake.TABLES` column order.
- **Scope:** every U.S. exchange (OPRA bars): equity volume is ~8-9x Cboe's venue counts in `cboe_put_call_daily`.
  `put_call_opra_daily` (section 8) puts the two side by side per class.
- **Put/call:** `sum(volume) FILTER (WHERE kind = 'P') / sum(volume) FILTER (WHERE kind = 'C')` per session over the
  classes you want, or `put_call_opra_daily`.
- Matches the dashboard cache on all 2,917,463 (session, ticker) pairs.
- **Expect:** 5,072,933 rows, 7,183 tickers; 2026-11-06 SPY calls 5,517,142 / puts 6,615,666; put/call total (equity +
  etf + other) 0.8207, equity 0.6273, SPY + QQQ 1.2045 (LOGIC_VERSION 3). LOGIC_VERSION 4 on 2026-12-08 (read-only):
  5,218,187 rows, 7,218 tickers: equity 4,771 tickers / 21.39B contracts, etf 2,433 / 16.40B, index 5 / 1.03B, other
  9 / 79k.

#### `option_intraday_daily`: one row per option contract and session (gold, `minute_gold.py`)
Key `contract, session_date` · partitioned by `year(session_date), month(session_date)` · sorted by
`contract, session_date` · from `lake.silver.option_bars_1m` (2024-01-18 on, as far as the minute backfill has loaded).

For per-trade MAE/MFE (the high and low and when they traded), time-of-day entries and exits (checkpoint prices) and
liquidity maps across thousands of contracts without scanning minutes.

**Regular session** = `[open_at, close_at + 15 min)` of `lake.sessions`: 09:30–16:15 ET, 09:30–13:15 on early closes.
Equity options stop at 16:00; ETF (SPY, QQQ, IWM, ...) and index options trade to 16:15, so the window keeps their last
quarter hour. Every price, volume and time column covers the regular session only.

**Extended hours exist only for index roots** (SPX, SPXW, SPXO, XSP, VIX, VIXW: Cboe's overnight session, which Alpaca
dates by the ET calendar day) plus a few stray prints (3 non-index minutes after 16:15 in the week of 2026-10-05). They
are counted, not summarized:

- `pre_*` = before the open on that ET date (this session's overnight trading);
- `post_*` = from close + 15 min on (the NEXT session's overnight start).

Dates that are not sessions (Sunday-dated overnight bars) and contract-days with no regular-session trade (index
contracts that traded only overnight: ~290 a session) get no row.

| Column | Type | Meaning |
|---|---|---|
| contract, session_date | VARCHAR, DATE | Key |
| underlying, expiration, kind, strike | | Parsed OCC fields, as in `option_bars` (`underlying` is the root: SPXW, BRKB; digit-ending = adjusted) |
| open, high, low, close | DOUBLE | Regular-session first / highest / lowest / last trade, dollars per share of underlying, raw |
| vwap | DOUBLE | `sum(minute vwap × volume) / volume` over the regular session |
| volume, trade_count | BIGINT | Regular session |
| minutes_traded | INTEGER | Regular-session minutes with a trade (≤ 405) |
| first_trade_et, last_trade_et | TIME | ET wall-clock start of the first / last traded minute |
| high_et, low_et | TIME | Start of the minute where the high / low traded; the first one when it repeats |
| px_1000, px_1200, px_1400, px_1545 | DOUBLE | Close of the last regular minute **starting before** 10:00 / 12:00 / 14:00 / 15:45 ET, i.e. the last trade known at the checkpoint (point in time). NULL when none traded yet (63% of rows have no trade before 10:00). On early closes 14:00 and 15:45 give the day's last trade |
| px_1000_et ... px_1545_et | TIME | Start of that minute (≤ 09:59, 11:59, 13:59, 15:44) |
| volume_30m | BIGINT[] | 13 half-hour buckets (1-based): `[1]` 09:30–10:00 ... `[12]` 15:00–15:30, `[13]` 15:30–16:15 (holds the 16:00–16:15 minutes). 0 when nothing traded; `list_sum(volume_30m) = volume`. A list instead of 13 columns keeps the table narrow; `unnest(range(1, 14)), unnest(volume_30m)` turns it into rows |
| pre_volume, pre_minutes | BIGINT, INTEGER | Before the open, same ET date (index roots only); 0 otherwise |
| post_volume, post_minutes | BIGINT, INTEGER | From close + 15 min on, same ET date; 0 otherwise |
| source_max_retrieved_at | TIMESTAMPTZ | Newest `retrieved_at` of the minutes summarized: the watermark |
| logic_version, derived_at | INTEGER, TIMESTAMPTZ | `minute_gold.LOGIC_VERSION` and write time |

Raw prices, never split-adjusted (carry positions with `option_split_successors`). Times are ET `TIME`s of minute-bar
**starts**: a bar starting 15:44 covers 15:44:00–15:44:59.

Against the daily table (week of 2026-10-05, 1,633,061 rows):

- `volume + pre_volume + post_volume = option_bars.volume` on every non-index contract-day and on all but ~2% of index
  ones;
- `close` equals `option_bars.close` except index contracts that traded after 16:15 (the daily close is the ET day's
  last trade) and a handful of late equity prints (2 MS contracts traded 16:04 on 2026-10-07; the daily bar kept 16:00's
  close).

```sql
-- MAE/MFE of a long call bought at the 10:00 checkpoint and held to the close
SELECT contract, px_1000 AS entry, high - px_1000 AS mfe, low - px_1000 AS mae, high_et, low_et, close
FROM lake.option_intraday_daily
WHERE underlying = 'SPY' AND session_date = DATE '2026-10-07' AND px_1000 IS NOT NULL AND volume >= 1000;
-- liquidity map: share of SPY option volume per half hour
SELECT b, sum(v) / sum(sum(v)) OVER () AS share FROM (
  SELECT unnest(range(1, 14)) AS b, unnest(volume_30m) AS v FROM lake.option_intraday_daily
  WHERE underlying = 'SPY' AND session_date BETWEEN DATE '2026-10-01' AND DATE '2026-10-31') GROUP BY b ORDER BY b;
```

Caveat for MAE/MFE: `high`/`low` cover the whole session. For a trade entered intraday, take the extremes after entry
from `option_bars_1m`, or use `high_et`/`low_et` to see whether the extreme came before the entry.

**Incremental** (`minute_gold.py`; the same rules for `stock_bars_1h`). The watermark is arrival time: W =
`max(source_max_retrieved_at)` of the table (the backfill loads old months after new ones, so the session date can't be
the watermark). A run:
1. **Plans months** (one `DISTINCT month` scan of bronze, ~2 s): a month in the minute table but not in gold, a month
   whose rows carry another `logic_version`, or every month on `--full` / `--gold-full`, is **rebuilt**.
   - One aggregation of the whole month into a temp table (October 2026: 68M minutes → 7.2M rows in 24 s; the minute
     files are sorted by underlying, so smaller date slices read almost as much), then one transaction deletes the month
     and inserts it.
   - A rebuild under 90% of the month's stored rows writes nothing (`REFUSED` in the log).
2. **Arrivals** for the other months: the bronze keys whose minutes have `retrieved_at > W − 2 h` (`OVERLAP`), per
   (contract or symbol, session): newest `retrieved_at` and row count (~1 s for 65M minutes).
   - A key whose stored row already shows that newest stamp and count (`minutes_traded + pre_minutes + post_minutes`;
     `stock_bars_1h`: the day's `sum(minutes_traded)`) is skipped.
   - The rest are recomputed from **all** their silver minutes, in chunks of ~70M minute rows **in arrival order**, each
     chunk one transaction (delete its keys, insert). Arrival order makes a failure safe: every key not written yet
     arrived after every key written, so it stays above the next run's W − 2 h.
   - A run that would drop (delete without re-inserting) more than 10% of the table (and over 1,000 rows) refuses and
     stops.

- `OVERLAP` is 2 h, not activity.py's 6 h: `retrieved_at` is a job's start, and a minute job holds a 30-minute lease and
  runs 5–15 min; a run plus a job must fit in it (the first full build takes ~15–30 min).
- A key whose minutes came from two loads is recomputed (identically) on every run until its newer minutes leave the
  overlap: the scan sees only part of its rows.
- Not seen incrementally: minutes deleted without a re-load (a manual cleanup) leave their summary behind;
  `check_data.py` samples for that, and `--gold-full` clears it.
- Bump `minute_gold.LOGIC_VERSION[table]` when the SQL changes: the next run rebuilds every month of that table.

**Reads with the minute worker running:**

- The build only reads the minute tables (snapshot reads, no locks) and writes its own tables in short transactions,
  retried on a DuckLake commit conflict, so it never conflicts with the worker's appends.
- The month list and arrival scan read bronze (`lake.main.option_bars_1m`, keys and stamps only): through the silver
  view every reject rule's columns are read too, 53 s instead of 2 s for the month list over 660M rows.
- The summaries themselves read silver.

**Expect (read-only dry run, 2026-11-09, week of 2026-10-05):** 1,633,061 rows (626,840 contracts, 15.3M minutes, 9.4
minutes per row), 12,236 with pre and 6,061 with post minutes, 345.7M contracts regular volume; 37 B/row (zstd). Full
history ~1.7B minutes → ~180M rows, ~7 GB, ~10–25 min to build.

#### `stock_bars_1h`: session-aligned hourly stock bars (gold, `minute_gold.py`)
Key `symbol, bar_start` · partitioned by `year(session_date), month(session_date)` · sorted by `symbol, bar_start` ·
from `lake.silver.stock_bars_1m` (2024 on, as far as loaded), incremental exactly like `option_intraday_daily` (per
(symbol, session) key).

- **Alignment:** bars start at the open and every whole hour after it: 09:30, 10:30, 11:30, 12:30, 13:30, 14:30, then
  the **15:30–16:00 half bar** (`bar_end` = the close).
  - On early closes (13:00) the last bar is 12:30–13:00.
  - At most 7 bars a session (4 on early closes); a bar exists only for an hour with a traded minute.
  - Clock hours (10:00, 11:00) were not used: they would split the open's first 30 minutes into a bar of its own.
- **Regular hours only** (the minute table drops pre/post at load).
- **Raw prices** like `prices` and the minute table: across a split, scale with `split_history` / the `prices_adjusted`
  factors yourself.

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Key part; current Alpaca ticker |
| session_date | DATE | Session of the bar |
| bar_start | TIMESTAMPTZ | Key part; open + whole hours (UTC instant; 09:30, 10:30 ... ET) |
| bar_end | TIMESTAMPTZ | Exclusive: `bar_start + 1 h`, or the close for the last bar |
| open, high, low, close | DOUBLE | Raw |
| volume | BIGINT | Sum of the minute volumes (below `prices.volume`, which also counts extended hours) |
| vwap | DOUBLE | `sum(minute vwap × volume) / volume` |
| trade_count | BIGINT | Trades |
| minutes_traded | INTEGER | Minutes with a trade (≤ 60; ≤ 30 for the half bar) |
| source_max_retrieved_at, logic_version, derived_at | | As in `option_intraday_daily` |

**Expect (dry run, week of 2026-10-05):** 349,402 rows, 12,770 symbols, the 7 start times 09:30–15:30 ET only, never
more than 60 minutes in a bar.

- Per symbol-day the bars never hold more volume than `prices.volume`, and 182 of 59,446 symbol-days have a minute
  high/low outside the daily SIP bar (a property of the minute data: `check_data.py`'s minute rollup check tests the
  same condition).
- 25 B/row. Full history ~1.4B minutes → ~58M rows, ~1.5 GB, ~4–8 min to build.

#### `option_greeks_daily`: per-contract IV and greeks (gold, `greeks_gold.py`)
Key `contract, trade_date` · partitioned by `year(trade_date)` · sorted by `ticker, trade_date` · not built by
`derive.py`: the `morning` job runs `scripts/build_gold.py --tables option_greeks_daily` after `option_bars` and
`iv_daily`.

One row per `option_bars_clean` bar with close > 0 and 0–730 calendar days to expiry, 2024-02-01 on. Left out: adjusted
roots (ending in a digit) and VIX / VIXW (priced off VIX futures).

| Column | Type | Meaning |
|---|---|---|
| contract, trade_date | VARCHAR, DATE | Key; `trade_date` = `option_bars_clean.session_date` (overnight index bars merged into their session) |
| ticker, root | VARCHAR | As in `option_bars_clean` (`SPX` for SPX, SPXW and SPXO; filter on `root` for one settlement) |
| expiration, strike, kind | DATE, DOUBLE, VARCHAR | From the OCC symbol |
| close | DOUBLE | Bar close: the session's last trade |
| spot | DOUBLE | Raw close (`prices_adjusted.close`); SPX, NDX, RUT from `silver.index_prices`, XSP and MRUT a tenth of SPX / RUT; NULL when unknown (DJX, OEX, XEO, unmapped roots) |
| dte | INTEGER | Calendar days to expiration; the model uses T = max(dte, 0.5) / 365 |
| r | DOUBLE | `rates_daily` par curve (the latest on or before `trade_date`) interpolated linearly in days to expiry |
| q | DOUBLE | Trailing 365-day `applied`, non-special cash dividends / close; index tickers use their ETF (SPX, XSP → SPY; NDX → QQQ; RUT, MRUT → IWM); 0 when none |
| iv | DOUBLE | Black-Scholes implied vol (fraction); NULL below intrinsic, above the 400%-vol price, or when spot / r is missing |
| delta, gamma, vega, theta | DOUBLE | European BS at `iv`: vega per vol point (0.01), theta per calendar day; NULL with `iv` |
| logic_version, built_at | INTEGER, TIMESTAMPTZ | `greeks_gold.LOGIC_VERSION`; start of the run that wrote the row |
| r_asof | DATE | Treasury date of the curve `r` came from (`rates_daily.yield_date` of the latest row on or before `trade_date`); earlier than `trade_date` when Treasury lagged or the bond market was closed; NULL when there was none. Last column: appended to the existing table (`gold_build.add_missing_columns`, LOGIC_VERSION 2) |

- **Model:** European Black-Scholes on American equity options (no early exercise): deep in-the-money puts often trade
  below the European value and get `iv` NULL, and deep in-the-money IVs are not identifiable (vega below float noise).
  - The IV solver (`greeks_gold.solve_iv`) is Newton from the Manaster–Koehler start inside a bisection bracket over
    `market_gold.implied_vol`'s range [0.005, 4], puts solved as calls through put-call parity.
  - It agrees with `implied_vol` to 1e-4 wherever the price carries time value, and is ~4× faster than its 60 bisection
    steps (1.4 s per 2M rows).
- **Incremental:** watermark = `max(built_at)` (arrival time, not session). A run recomputes, and replaces exactly,
  these (contract, session) keys:
  - the keys of `option_bars` rows with `retrieved_at > watermark − 6 h`;
  - stored rows of the last 5 sessions without a spot whose price has arrived since;
  - every row of each session of the last 90 days (`LATE_RATE_DAYS`, env `GREEKS_LATE_RATE_DAYS`) whose `r_asof` a newer
    `rates_daily` curve on or before it now overtakes (`gold_build.stale_asof_keys`; logged as
    `N sessions ... re-derived whole`).

  So a Treasury lag heals on the first run after the curves arrive (2026-11-29: 14 sessions 2026-11-09 .. 11-27, ~4.2M
  rows, had been priced on the 2026-11-06 curve). Revised values under an existing curve date, late dividends or a
  recorded split reach old rows only on `--full`.
- **Full build:** `build_gold.py --tables option_greeks_daily --full` (also on an empty table or a new `LOGIC_VERSION`).
  - Roots are split into ~5M-bar chunks (38 on 2026-11-29) read by contract range, so DuckLake skips other chunks'
    files.
  - Each chunk is priced in numpy and written to a local Parquet staging file (`data/greeks_stage/`, `GREEKS_STAGE_DIR`;
    ~7.2 GB, removed after), `GOLD_WORKERS` chunks at a time (`gold_build.run_chunks`; incremental chunks too). One
    transaction then deletes the table and inserts the files one by one.
  - Compute time, read-only dry run 2026-11-30: 1 worker 5 min 46 s (peak RSS 7.3 GB, `DUCKDB_MEMORY_LIMIT=6GB`), 2
    workers 4 min 8 s (8.9 GB), 3 workers 4 min 32 s at 6GB (9.7 GB: the workers share one memory limit and spill) or 3
    min 35 s at 10GB (12.4 GB).
  - A chunk is ~2.5 s SQL, ~4 s numpy, ~2 s sort and Parquet write; numpy holds the GIL for part of each step, so
    threads give ~1.6x, not 3x.
  - Under 100M rows or 3,000 tickers, or under 90% of the current rows, nothing is written.
- **Expect (read-only full dry run 2026-11-29, `DUCKDB_MEMORY_LIMIT=4GB`):** 182,945,919 rows, 7,210 tickers, 11 min 17
  s, peak RSS 4.9 GB (tracks the memory limit); staging ~3.8 GB per 20 chunks → ~7.2 GB, ~40 B/row (a zstd-9 chunk in a
  local DuckLake: 38.6 B/row).
  - Over the 20 sessions to 2026-11-25, ATM IV interpolated to 30 days matched `iv_daily.iv30` within 2 vol points on 60
    of 60 ticker-sessions (SPY, AAPL, SPX; median difference 0.0006).
  - Median |call delta − put delta − e^(−qT)| at one strike and expiry: 0.013–0.015 (0.004–0.012 within 5% of spot): the
    two closes are separate last trades.
  - `iv` NULL on 5–7% of rows.
- **Read-only checks:** `greeks_gold.py --check [--tickers SPY,AAPL,SPX] [--sessions 20]` prints those three checks;
  `greeks_gold.py --time-chunk N --out file.parquet` times one full-build chunk. Both attach the lake read-only.

#### `holdings_option_candidates`: covered-call and short-put candidates on your holdings (gold, `holdings_gold.py`)
Key `as_of_date, symbol, kind, target_dte, target_delta` · not built by `derive.py`: the `morning` job runs
`scripts/build_gold.py --tables holdings_option_candidates` right after `option_greeks_daily` (soft step, ~6 s).

- **Holdings** come from the tracked `overrides/holdings.csv` (`symbol,shares`; `#` comments; last line wins per
  symbol); seeded 2026-12-05 with Optlab's most-run "all holdings" set (the Megacap tech preset AAPL, MSFT, NVDA, GOOGL,
  AMZN, META plus SPY), 100 shares each as placeholders.
- **Snapshot, full replace:** only the newest `as_of_date` is kept (= the newest `option_greeks_daily.trade_date` over
  the holdings); a past day can be recomputed from `option_greeks_daily`.
- **Selection:** per holding, kind (`C` covered call, `P` short put) and target DTE (30, 45): the expiration nearest the
  target among those with ≥ 5 priced contracts of that kind (ties: the shorter), no adjusted roots; per target |delta|
  (0.15, 0.20, 0.30): the contract on it with |delta| nearest the target. Up to 12 rows per holding.

| Column | Meaning |
|---|---|
| `premium` | bar close = last trade |
| `premium_per_day` | |
| `yield_ann` | premium / spot × 365 / dte |
| `yield_on_strike_ann` | cash-secured basis |
| `otm_pct`, `delta`, `iv`, `theta` | |
| `contract_volume` | `silver.option_bars` that session |
| `open_interest` + `open_interest_date` | newest `silver.option_contract_observations` figure on or before the session: usually one session behind |
| `round_lots` | shares // 100 |
| `iv30` / `iv_rank_252` / `iv_pct_252` | `iv_rank_daily` |
| `rv20` | 20 log returns of `close_adj`, × √252 |
| `next_earnings_date` / `earnings_timing` | `earnings_latest`, first event reacting after the session |
| `earnings_in_life` | its `reaction_session` ≤ expiration |

Guards: a missing CSV changes nothing; a CSV without holdings empties the table (and its freshness check then fails);
zero candidates for a non-empty CSV, or a snapshot older than the stored one, is REFUSED.

- Status 2026-12-05: merged in #70 but not yet in prod's catalog (the first writer start on the new code creates it; the
  first build is the next `morning` run).
- Expect (read-only dry run against prod, as of 2026-12-03): 84 rows, 7 holdings, every row with open interest, iv30 and
  rv20; top `yield_ann` NVDA 30-DTE 0.30-delta put NVDA261231P00140000 at $4.50 (39.0%).

#### `earnings_move`: implied vs realized earnings move (gold, `earnings_move.py`)
Key `symbol, reaction_session` · built incrementally by every `derive.py` run (`earnings move:` step, after the
market tables); `scripts/build_gold.py --tables earnings_move [--full]` runs it alone. Per-symbol summary: the view
`earnings_move_stats` (section 8).

- **Events:** one 8-K Item 2.02 release per issuer and quarter from `earnings_releases_sec` (symbol not NULL): releases
  less than 30 days after the issuer's previous one join its cluster, and per cluster the release whose
  `reaction_session` Yahoo's calendar shares (`same_session`) wins, else the first (`picked_by` = `yahoo_date` /
  `first_of_quarter`). The first-of-quarter rule alone picks TSLA's delivery 8-K (~3 weeks before results); 1,192
  events switch. Only events whose `pre_session` (the session before `reaction_session`) is on or after 2024-02-01.
- **Implied move:** `straddle / spot` at the `pre_session` close: call + put bar closes (`silver.option_bars`, the rows
  `option_bars_clean` shows for the symbol: own root plus a class-share root, never adjusted or index roots) at one
  strike, both traded that session, of the earliest expiration on or after `reaction_session` with such a pair within
  10% of spot; the strike nearest spot (ties: lower). `spot` = raw `prices_adjusted.close`.
- **Realized move:** `move = close_adj(reaction_session) / close_adj(pre_session) − 1` (split-adjusted),
  `realized_move = |move|`, `exceeded = realized_move > implied_move`. `iv30` = `iv_daily` on `pre_session`.
- **Traps:** option closes are last trades, not quotes, and not synchronous with the 16:00 spot (thin legs can be
  stale: check `call_volume`/`put_volume`; max `implied_move` 2.40 is such a pair). When the nearest expiry is weeks
  after the reaction (monthly-only chains: `days_past_reaction` 8-31 on 12,752 events, > 31 on 899), the straddle also
  prices weeks of ordinary moves, so compare like with like (`days_past_reaction <= 7`: 8,065 events). History starts
  2024-02 (option_bars). A release without a straddle, spot or reaction close keeps its row with those columns NULL.
- **Incremental rule:** watermark = arrival, never event date. `W = max(derived_at)` (every row of a run carries the
  run's start). A run recomputes the events new in the release list or whose accession/timing/sessions changed, the
  stored events gone from it (the list is diffed by key, not by `retrieved_at`: the weekly `sec_bulk_filings` run
  restamps every filing-item row), the events whose `pre_session` option bars, pre/reaction stock bars (raw SIP
  `silver.prices`) or `pre_session` `iv_daily` row arrived after `W − 6 h`, and every event with `reaction_session` in
  the last 10 days. Not seen incrementally: a split or dividend applied later across the two sessions (`--full`).
  Full build: one query, ~25 s on prod. An incremental run that would drop over 10% of the table refuses.
- Status 2026-12-06: built and proved read-only (`lake gold --dry-run --tables earnings_move`); not in prod's catalog
  yet (the first writer start on the new code creates it; the next `derive.py` fills it).
- Expect (read-only build against prod, 2026-12-06): 44,363 events, 4,419 symbols, reaction sessions 2024-02-02..
  2026-12-04; 21,716 with a straddle (49%), 44,093 with a realized move. With both: 21,699, median implied 9.9%,
  median realized 5.1%, realized > implied on 25.2%; with `days_past_reaction <= 7`: 8,060, median implied 8.7%,
  median realized 5.4%, realized > implied on 33.0%, mean realized / mean implied 0.82. NVDA reaction 2026-11-18:
  strike 155, straddle $12.65 on spot $155.46 (implied 8.1%), move −2.9%.

**The normalization rule:** prices, EPS and shares are all on **today's share basis**, via the same applied split
events. `split_history` is built from them, and `prices_adjusted` reads the same events from `corporate_events`.

- A value filed on date F is divided (EPS) or multiplied (shares) by the product of split ratios with `ex_date > F`.
- Prices before an ex_date are multiplied by the product of 1/ratio.
- So `close_adj / eps` and `close_adj × shares` are consistent across splits.

### 7.8 Corporate-event tables

#### `silver.events_alpaca`, `silver.events_yfinance`: canonical events per source (silver)
Built by `scripts/derive.py` from bronze `actions` and `yahoo_actions` (`events.build_silver_events`) · key `source_id`
· sorted by `symbol, ex_date` · schema `lake.EVENT_DDL`, the same for every source. Rows breaking a reject rule
(section 2) are left out.

| Column | Type | Meaning |
|---|---|---|
| source_id | VARCHAR | Alpaca action uuid (= `actions.action_id`); `<SYMBOL>:<event_type>:<ex_date>` for Yahoo |
| source | VARCHAR | `alpaca` or `yfinance` |
| symbol | VARCHAR | The company the event happens to, upper case, Yahoo's dash as a dot (`BRK.B`). Taken from the payload for the types where `actions.symbol` is NULL: the acquiree (mergers), the parent (spin-offs, rights), the old ticker (name changes, unit splits) |
| event_type | VARCHAR | One of `events.EVENT_TYPES` (section 9.1) |
| ex_date | DATE | Alpaca `ex_date`, else `effective_date`, else `process_date`; Yahoo's action date |
| ex_date_source | VARCHAR | Which field ex_date came from: `ex_date`, `effective_date`, `process_date` |
| share_ratio | DOUBLE | New shares per old share, for split-type events |
| cash_amount | DOUBLE | Cash per share **as paid** on that day's share basis (dividends, capital gains, partial calls) |
| currency | VARCHAR | ISO code when the source gives one; NULL means USD (Alpaca sends none) |
| flags | VARCHAR | Comma-separated, sorted: `foreign` (ADR dividends, net of withholding), `special`, `return_of_capital`, `ratio_type_mismatch` (a "forward split" whose ratio is below 1, or the reverse), `rate_as_fraction` (a stock-dividend rate like 0.05 turned into 1.05), `cusip_changed` (name changes), or Alpaca's dividend `sub_type`. Yahoo: `yahoo_price_factor` on a split whose ratio isn't a clean p:q |
| other_symbol | VARCHAR | Spun-off company, acquirer, new ticker (name change, unit split, split with a new symbol) or rights symbol |
| other_ratio | DOUBLE | Shares of `other_symbol` received per share of `symbol` |
| terminal_cash | DOUBLE | Cash per share received when the symbol stops trading: cash merger, the cash leg of a stock-and-cash merger, redemption; 0 for a worthless removal |
| declared_date, record_date, payable_date, process_date | DATE | As Alpaca sends them (Yahoo: NULL) |
| known_at | TIMESTAMPTZ | Earliest time the event was knowable: Alpaca declared_date, else process_date; Yahoo ex_date |
| payload | VARCHAR | The source record as JSON. Yahoo rows: `{"yahoo_amount", "split_factor"}` or `{"yahoo_split"}` |
| retrieved_at | TIMESTAMPTZ | Load time of the bronze row(s) it came from |

#### `corporate_events`: resolved events (gold)
Key `event_id` · sorted by `symbol, ex_date`.

| Column | Type | Meaning |
|---|---|---|
| event_id | VARCHAR | md5 of (symbol, event_type, recorded ex_date, first source id) |
| symbol, event_type | VARCHAR | As in silver |
| ex_date | DATE | First session on the new basis. For split-type events, snapped to the matching raw price jump (section 9.5) |
| ex_date_recorded | DATE | The source's ex_date before snapping; NULL for inferred splits and non-split events |
| share_ratio, cash_amount, currency, flags, other_symbol, other_ratio, terminal_cash | | As in silver, after `set` overrides; for a split resolved at Yahoo's ratio, Yahoo's ratio |
| factor_kind | VARCHAR | Which `prices_adjusted` factor the event feeds: `split`, `dividend`, `distribution`; NULL for events with no price factor (mergers, name changes, rights, ...) |
| price_factor | DOUBLE | Multiplier on raw prices before ex_date (section 9.7); NULL when it can't be computed |
| prev_close | DOUBLE | Last raw close before ex_date (cash events, spin-offs, inferred splits) |
| expected_jump | DOUBLE | 1 / share_ratio: the close-to-close move a split should cause |
| observed_jump | DOUBLE | The raw close-to-close move found on ex_date; NULL when none matched |
| confidence | VARCHAR | `override`, `confirmed`, `source_only`, `inferred_high`, `conflict`, `no_move`, `inferred_low`, `outlier` (section 9.8) |
| status | VARCHAR | `applied` (adjusts prices), `flagged` (open question, not applied), `suppressed` (an override removed it) |
| sources | VARCHAR | `alpaca`, `yfinance`, `alpaca,yfinance` (both agree), `inferred` or `override` |
| source_ids | VARCHAR | Comma list of the silver `source_id`s merged into the event (duplicates included) |
| evidence | VARCHAR | JSON with how the event was checked: the price-check outcome and bars on each side, Yahoo's disagreeing value, Yahoo's gross amount and the withholding rate (ADRs), a corroborating Yahoo price factor, inference evidence (residual, levels held, corroborations, disqualifiers), the override note, and the demotion details when an adjustment made the move worse |
| known_at | TIMESTAMPTZ | Point-in-time (section 5) |
| derived_at | TIMESTAMPTZ | When `derive.py` built the row |

#### `event_overrides`: manual corrections (gold)
Key `symbol, ex_date, event_type, op`. Loaded from `overrides/corporate_events.csv` on every run (section 9.9).

| Column | Type | Meaning |
|---|---|---|
| symbol | VARCHAR | Ticker, upper-cased on load |
| ex_date | DATE | Ex-date of the event; matches a source event within ±3 days |
| event_type | VARCHAR | One of `events.EVENT_TYPES` |
| op | VARCHAR | `add`, `set` or `suppress` |
| share_ratio, cash_amount, other_symbol, other_ratio, terminal_cash | | The values to add or set; empty fields keep the source's value on `set` |
| note | VARCHAR | Why (cite the filing or news) |
| loaded_at | TIMESTAMPTZ | When this run loaded the line |

#### `data_issues`: tracked anomalies (gold)
Key `issue_id`. Rebuilt every run by merging the issues found now with the stored ones (section 10.4).

| Column | Type | Meaning |
|---|---|---|
| issue_id | VARCHAR | md5 of (issue_type, symbol or rule, event_date, table_name) |
| issue_type | VARCHAR | Section 10.4 |
| severity | VARCHAR | `error` (a human must act now), `warn`, `info` |
| symbol | VARCHAR | Affected ticker; NULL for per-table issues (`bronze_excluded`, `contract_flag`) |
| event_date | DATE | Ex-date or first day of the anomaly |
| table_name | VARCHAR | Where it shows: `corporate_events`, `prices`, `prices_adjusted`, or the bronze table of a contract rule |
| details | VARCHAR | JSON with the evidence |
| suggested_override | VARCHAR | A ready line for `overrides/corporate_events.csv`, when one fits. Verify before pasting |
| status | VARCHAR | `open`, `auto_applied` (an inferred split that was applied), `overridden`, `resolved` |
| first_seen | TIMESTAMPTZ | First run that found it; kept across runs |
| last_seen | TIMESTAMPTZ | Last run that found it |
| resolved_at | TIMESTAMPTZ | When it stopped being found; NULL while it is still found (an overridden issue that is still detected keeps NULL) |

## 8. Views

Views are defined in `lake_views.py`. Each one has its SQL, a description and a note per column. The silver views
(`lake.silver.<table>` and `silver.quarantine`, section 2) are generated by `contracts.silver_views()` and placed first;
the gold views below follow.

- `Lake.sync_views()` creates them in dict order (later views read earlier ones) and stores the description and column
  notes as the view's comment, followed by `[definition <sha of the SQL>]`.
- A view is re-created only when that hash changes, so editing the SQL and running `lake deploy` is all a change needs.
- DuckLake keeps no comments on view columns, so the column notes live in the view comment.
- Gold views read `lake.silver.*` and the gold tables, never bronze; inside the `silver` schema, generated SQL names
  `lake.main.<table>` explicitly, because a bare `lake.prices` there would mean `lake.silver.prices`.

**Prefer these views over raw tables.** Each one fixes a trap from section 11.

| View | Grain | Use it for | Fixes |
|---|---|---|---|
| `sessions` | trading day | prev/next session, trading-day counts (`session_index`), `open_at`/`close_at` instants, week/month end, monthly expiry (third Friday, or the session before when it's a holiday) | Date arithmetic that ignores holidays |
| `split_events` | symbol × ex_date | The single split history (table `split_history`): the applied split-type events of `corporate_events` (Alpaca, Yahoo, overrides, and corroborated inferred splits), `ex_date` snapped to the observed price jump, several on one day multiplied. `ratio` = new shares per old (NVDA 2024: 10, 1-for-20: 0.05). Flagged events aren't here. | Ratios buried in `actions.payload`; recorded dates off by days; splits no source recorded |
| `eps_ttm` | CIK × filing date | Trailing-12-month diluted EPS as known on each filing date, on today's share basis | EPS reported on pre-split share counts |
| `valuation_daily` | symbol × session | `close_adj`, point-in-time `ttm_eps`, `pe`, `earnings_yield`, `shares`, `market_cap`, sector. Everything on one share basis, so P/E doesn't break across splits (NVDA 70.7 → 71.3 across its 10:1). | P/E mixing old and new share counts; look-ahead from unfiled earnings |
| `dividends_clean` | resolved cash event | Every cash distribution in `corporate_events` that isn't suppressed (ordinary, special, capital gain, return of capital), as paid, duplicate ids collapsed, Alpaca and Yahoo merged, with `status` (`applied` or `flagged`) and `source_events`. Pre-2016 Yahoo rows of symbols not yet in `silver.events_yfinance` come from bronze `dividends` with `split_adjusted = true`, `status = 'unresolved'`. Use `WHERE status = 'applied'` for income and total return. | Split-adjusted Yahoo amounts; 659 duplicate events; typo amounts and dates |
| `prices_adjusted` | symbol × session | Raw OHLCV, plus split-adjusted OHLCV (`*_adj`), `split_factor`, `dividend_factor`, `distribution_factor`, total-return close (`close_tr`), daily total return (`return_tr`), `suspect_jump` and `return_tr_clean`, `adj_confidence` and a `traded` flag. Factors come from the applied `corporate_events` (section 9.7). Computed on read, so it never goes stale. | Raw prices jumping on splits; dividends and spin-offs missing from returns; zero-volume placeholder bars |
| `delisting_returns` | symbol | What a holder got when the symbol stopped trading through a terminal event, and the return from the last raw close (section 9.10) | Survivorship: delisted names silently dropping out of a backtest |
| `ticker_history` | symbol × span | Ticker renames: each span a symbol was used, renamed from/to, and `current_symbol` (where prices are stored) | FB→META (FB's history is under META); reused tickers |
| `ticker_segments` | symbol × segment | A symbol's bars cut at every gap over 60 calendar days, with the issuer CIK per segment when evidenced (the symbol's CIK filed periodic reports in it; NULL otherwise) and `issuer_key` (CIK, else `symbol@valid_from`), `reused`. On 2026-11-09: 273 symbols with 2 segments, 261 `reused` (APC: Anadarko 2016-01-04..2019-08-08, then ARKO Petroleum from 2026-02-12), 12 same-issuer relistings or long halts (AHL, NBIS). Computed on read (~5 s) | Reused tickers: two companies' prices and share counts under one symbol (security_master gives the whole symbol today's CIK) |
| `security_master` | symbol | Every symbol from any source: Alpaca status (`active`/`inactive`/`unlisted`), option root (BRK.B→BRKB), Yahoo type and sector, SEC CIK (current map, else `issuer_links`; `cik_source`), price coverage, delisting (merger/worthless, acquirer), renames | Survivorship (picking universes from the active list only), finding CIKs |
| `earnings_latest` | symbol × earnings date | Latest observation per event, `timing` (before_open / during_market / after_close / unknown), `reaction_session` | Re-observed rows; look-ahead from after-close reports |
| `earnings_releases_sec` | CIK × 8-K accession | Every 8-K with Item 2.02 (or Item 12, 2003-03-28..2004-08-22) from `sec_filing_items`, for every filer: `accepted_at`, `timing` and `reaction_session` by `earnings_latest`'s rules, `days_since_prev` (< 30 = a second release in the quarter, e.g. AAPL's 2019-01-02 warning), the point-in-time prices `symbol` (`ticker_segments` span covering the filing; NULL before 2016) and `ticker_at_filing` (`ticker_history`: FB for META before 2022-06-09), and the nearest Yahoo event within 10 days (`yahoo_earnings_date`, `yahoo_reaction_session`, `same_session`). 8-K/A left out. On prod with the cached zip (2026-12-06): 454,163 rows, 13,595 CIKs, 162,485 with a symbol; same session as Yahoo on 92-96% of matched rows per year (the rest mostly Yahoo one session earlier: an 8-K accepted after the press release). Computed on read (~12 s). Requires `sec_filing_items` | Yahoo dropping delisted and former index members (former S&P 500 member-years: Yahoo 39-65%, 8-Ks 91-100%) |
| `open_interest_history` | contract × OI date | Daily OI from the morning snapshots, `kind` as C/P, `root` that joins `option_bars.underlying` | Snapshots vs history |
| `option_bars_clean` | contract × session (unique) | Option bars with `ticker` (BRKB→BRK.B, SPXW and SPXO→SPX: ticker SPX holds AM- and PM-settled roots, filter on `root` for one), `session_date` (overnight index bars moved to the next session), `is_adjusted`, `is_index`, `dte_days`, `dte_sessions`. For the overnight-trading roots (`sqlparts.GTH_ROOTS`: SPX, SPXW, SPXO, XSP, VIX, VIXW) every bar of one session (the Sunday/holiday overnight bar and the session's own) is merged into one row: open of the earliest bar, close of the latest, high max, low min, volume and trade_count summed, vwap volume-weighted, `bar_date` the latest. Other roots pass through row for row (a `UNION ALL` branch, so filters push into the scan). Filter by contract, root or ticker and a `bar_date` range (prunes files; `session_date` alone doesn't). Until 2026-11-29 the view kept both bars (57,514 extra rows; [`docs/DEBUGGING.md`](DEBUGGING.md) §22). | OCC roots ≠ tickers; Sunday-dated index bars and two bars per session; adjusted contracts |
| `consensus_latest` | symbol × period | Latest Yahoo consensus per symbol | `observed_at` differs per job, so a global max misses symbols |
| `holders_latest` | symbol × holder | Latest Yahoo top holders per symbol | Same |
| `listing_risk_daily` | symbol × session | Exchange $1 rule: `below_1_streak`, `deficiency` (30 straight closes under $1 until 10 straight at $1+), `deficiency_entry` (the signal day), `cure_deadline`, `is_penny`. Backtest with `WHERE NOT deficiency` or trade `deficiency_entry` on the next session. | Holding stocks heading for a reverse split or delisting (38% reverse-split within a year of a breach) |
| `rates_daily` | session (1990-01-02 onward) | Treasury par curve as **fractions** on every stock session: `short_rate` (1M, or 3M before 2001-07-31, never NULL) and `short_rate_tenor`, `r_1m` … `r_30y` (13 tenors, NULL where Treasury did not publish: 2M before 2018-10-16, 4M before 2022-10-19, 20Y before 1993-10-01, 30Y 2002-02-19 to 2006-02-08), `slope_10y_2y`, `slope_10y_3m`, and `yield_date` (the curve's own date: bond-market holidays such as Columbus and Veterans Day carry the previous curve, ≤ 3 days back, 76 sessions). Requires `treasury_yields`. Checked: 1995-01-03 short_rate 0.0595 (3M); 2001-07-31 first 1M 0.0367; 2023-10-09 uses 2023-10-06 | The 1M starting in 2001; Treasury holidays; percent vs fraction |
| `cboe_put_call_daily` | session × product | Cboe's own-venue options statistics (not every U.S. exchange), one source per (session, product): `call_volume`, `put_volume`, `total_volume`, `volume_pc_ratio` (puts / calls, 4 decimals; Cboe's ratio when the counts are missing, XSP), `published_pc_ratio`, `call_oi`, `put_oi`, `total_oi`, `oi_pc_ratio` (daily JSON only, from 2019-10-07), `source`, `scope` (`'cboe_venue'`), `definition` (`'archive_index_incl_etp'` for INDEX before 2006-11-01, else `'csv_cboe'` / `'json_cboe'` by source era). Products TOTAL, INDEX, EQUITY, ETP, VIX, SPX (SPX + SPXW; spxpc.csv 2010-07..2019-10, then the JSON) and Cboe's small index products. INDEX/TOTAL/EQUITY from 2003-10-17, VIX from 2006-02-24. Requires `cboe_options_daily`. Checked: 2026-12-04 SPX 1.1988 (published 1.20), OI 1.3606; definition rows: 766 `archive_index_incl_etp`, 20,299 `csv_cboe`, 26,316 `json_cboe` (2026-12-08) | Mixing the overlapping archive files; product renames (SPXO); the pre-2006-11-01 ETP inclusion in INDEX; reading Cboe-venue counts as market-wide |
| `put_call_opra_daily` | session × class (2024-02-01 on) | All-exchange (OPRA) `call_volume`, `put_volume`, `total_volume`, `pc_ratio`, `tickers` per class `equity` / `etp` / `index` from `option_volume_daily` (class `other` left out), beside Cboe's venue counts for the same family (`cboe_call_volume`, `cboe_put_volume`, `cboe_pc_ratio` from `cboe_put_call_daily` EQUITY / ETP / INDEX) and `opra_to_cboe`. Requires `option_volume_daily`, `cboe_options_daily`. Checked (2026-12-08, against the LOGIC_VERSION 4 build): 2,116 rows (equity 713, etp 713, index 690 from 2024-03-07); median opra_to_cboe equity 8.90, etp 9.50; index 0.000 (2024), 0.007 (2025), 0.959 (2026): use index rows from 2026 only. Source gaps 2024-03-15 (equity opra_to_cboe 3.09), 2024-03-18, 2025-09-10 (section 11) | Comparing OPRA and Cboe-venue ratios; index options missing before 2026 |
| `factor_returns_daily` | session (1926-11-03 onward) | Fama-French daily factors from Ken French as **fractions**: `mkt_rf`, `smb`, `hml`, `rmw`, `cma`, `rf` (the 5-factor 2x3 file, from 1963-07-01, NULL before), `mom` (from 1926-11-03), `crsp_vintage`. Ends ~2 months back (French's CRSP lag); market return = `mkt_rf + rf`. A value French marks missing is NULL. Requires `factor_returns`. Checked: 1987-10-19 mkt_rf −0.1744, mom −0.0468; 26,237 rows on the 2026-12-06 files | Percent vs fraction; the two files' different starts; French's column names |
| `market_regime_daily` | session (2000 onward) | Index closes (SPX, NDX, RUT, VIX, VIX3M, VIX9D, VVIX, SKEW from `silver.index_prices`; `vix6m` from 2008-01-02 and `vix1y` from 2007-01-03 as the last two columns), `vix_term` = vix/vix3m, `vix_contango`, `vix_pct_252` (VIX percentile in the trailing 252 sessions, 0–1), `spx_ret`, `spx_rv20`/`spx_rv60` (stdev of daily log returns × √252), `spx_sma200`, `spx_vs_sma200`, `spx_drawdown` (vs the running max since 2000), `vrp20` = vix/100 − spx_rv20. Windows count sessions and are NULL until full. Checked: 2020-03-16 vix 82.69, spx 2386.13, contango false (VIX3M 67.7); 2020 drawdown low −33.9% on 2020-03-23 (all-time low −56.8% on 2009-03-09) | Pivoting eight index series by hand; holiday bars; rolling windows over gaps |
| `macro_calendar_daily` | session (2016-01-08 to 2027-12-10) | `next_fomc`/`next_cpi`/`next_nfp`, `sessions_to_*` (by `session_index`), `days_to_*`, `prev_fomc`, `is_*_day`, plus `next_fomc_scheduled` / `sessions_to_fomc_scheduled` / `days_to_fomc_scheduled` that skip unscheduled meetings and notation votes (`detail` containing "unscheduled"), and `fomc_scheduled` on FOMC days. Each event belongs to its date's session, or the next session for a non-session date (Sunday 2020-03-15 → 2020-03-16), so `sessions_to_* = 0` exactly on `is_*_day`. Checked: 2022-03-14 → next_fomc 2022-03-16, 2 sessions | Counting sessions to an event across holidays; unscheduled FOMC actions |
| `iv_rank_daily` | ticker × session | Over `iv_daily`: `iv30`, `iv_min_252`, `iv_max_252`, `iv_rank_252` = (iv − min) / (max − min), `iv_pct_252` (share of the other `obs_252` − 1 values below today's), `obs_252`; `iv_rank_all`, `iv_pct_all`, `obs_all` the same over an expanding window. The `_252` window = the ticker's `iv_daily` rows in the last 365 calendar days, this one included (up to ~252), NULL while `obs_252` < 60; `_all` = every row since the ticker's first (2024-02 at the earliest), NULL while `obs_all` < 20. Windows count observations, not sessions: thin names skip days, so `obs_252` = 80 means 80 IV readings in a year. On 2026-11-08: `iv_rank_252` on 79.7% of rows (3,000 tickers), `iv_rank_all` on 93.2% (4,208). Before 2026-11-08 the window was the trailing 252 rows, NULL until full. Computed on read with framed `rank(ORDER BY iv30)`, never stale; the whole view over 1.3M rows takes ~0.5 s | Stale stored ranks |
| `news_symbols` | article × tagged ticker | `silver.news` exploded: `id`, `symbol` (as tagged, trimmed, deduped per article), `current_symbol`, `issuer_cik`, `created_at`, `session_date`, `headline`, `author`, `source`, `url`. **`session_date`** = the first session whose `close_at` is at or after `created_at` (ASOF join on `sessions`): news up to the close (16:00 ET, 13:00 on early closes) belongs to that session, news after it or on a weekend/holiday to the next one. A decision at a session's close may use only rows with `session_date` ≤ that session. **`current_symbol`** comes from `ticker_history` on the article's ET date: (1) the span in use that day gives its `current_symbol`, which already follows the whole rename chain (HCP → PEAK → DOC); (2) after the ticker's last rename away, a later tag is taken as a legacy tag of the same company (FB in 2023 → META) unless the ticker is in SEC's current ticker map, i.e. someone else uses it now (AI after 2020-10 is C3.ai, not AAIC); (3) otherwise `current_symbol = symbol`. Spans repeated with different starts are collapsed per (symbol, end) first. `issuer_cik` = SEC current map for `current_symbol`, else `issuer_links`. On 2026-11-08: 4,099,345 rows, 2,186,824 articles, 33,255 tagged tickers → 31,841 current; 339k rows (2,150 tickers) remapped; 101,458 market-wide articles (no symbols) are not in the view. `current_symbol = 'META'`: 23,126 rows (10,806 FB + 12,320 META, 23,095 articles); `'XYZ'`: 4,309 (3,742 SQ + 567 XYZ). ~1k articles carry two tags that map to one company (FB and META), so count articles with `count(DISTINCT id)`. Not resolved: ticker reuse with no recorded rename (DOC before 2024-03 is Physicians Realty, still DOC here), crypto tags (`BTC`, `ETHUSD`). Computed on read: whole view ~3.5 s, one `current_symbol` ~0.6 s (all columns ~3 s), one week by `created_at` ~0.7 s, by `session_date` ~2 s (news is sorted by `created_at`, so only that filter prunes files) | Renamed tickers splitting a company's news; after-close and weekend news leaking into the same session |
| `optionsdx_spx_quotes` | quote_date × expiration × strike × kind | SPX end-of-day bid/ask 2010-2023 (no 2014, no 2021-01..06) for premium-selling backtests: `lake.silver.optionsdx_spx_eod` plus `mid`, `spread`, `spread_pct` (spread / mid), `bid_zero`, `dte_days`, `settlement_inferred`, `settlement_date` and `settlement_value`. **One series per (expiration, strike)**: the standard monthly is the AM-settled SPX contract, dated by the vendor on its last trading day (the Thursday before the third Friday, or the session before a holiday Friday) until 2016-08 and on the settlement Friday from 2016-09; every other expiration is PM-settled SPXW (Friday weeklies from 2011, end-of-month, Monday/Wednesday from 2016, Tuesday/Thursday dailies from 2022). In 2010 every expiration is Thursday-dated and still carries a day of value at the Thursday 16:00 quote, so all 2010 Thursday expirations are `AM`. Checked against the 16:00 ATM straddle on the expiration day (≈ 0 for PM, about one day's straddle for AM): the rule agrees on 1,486 of 1,562 expirations; 2023-10-20 looks PM and is hard-coded `PM`; the other disagreements are PM expirations on volatile days (2018-02, 2018-Q4, 2020-03) whose 16:00 quotes are wide. 220 AM expirations, 10,877,428 AM rows (2026-12-06). Settle AM rows on the opening settlement value, PM rows on the SPX close, never on the expiration-day 16:00 quote: `settlement_value` does this, Cboe's SET (`index_prices` symbol `SET`) on `settlement_date` for AM rows (the expiration from 2016-09, the Friday after the vendor's Thursday before), the SPX close on the expiration for PM rows. It is NULL for the three 2010 Thursday AM expirations with no session the next day (2010-04-01, 2010-11-25, 2010-12-23: settlement unverified), AM 2020-10-16 (no SET in Cboe's file), PM expirations that are not sessions (2018-12-05, five vendor Sunday dates in 2019) and expirations after the latest index date. 212 of the 220 AM expirations get a value once SET is loaded (4 LEAPS expire 2026-2029). Before 2014, PM 30-45 DTE quotes exist on few days (2010: 30, 2011: 44, 2012: 133 sessions), so 30-45 DTE studies there use the AM monthlies. Requires `optionsdx_spx_eod`, `trading_calendar` and `index_prices` | The vendor's AM/PM dating; holidays dated as sessions; bid 0 wings priced at a mid |
| `dolthub_option_quotes` | quote_date × symbol × expiration × strike × kind | DoltHub end-of-day chains (SPY from 2019, public domain): `lake.silver.dolthub_option_chain` plus `kind` ('C'/'P'), `dte_days`, `mid`, `spread`, `spread_pct`, `bid_zero`, `iv` (the source's `vol`). Narrow chain (3 expirations, ~14-30 strikes near spot), every other session. Requires `dolthub_option_chain` and `trading_calendar` | Missing dates are source gaps, not holidays; bid 0 wings priced at a mid |
| `insider_activity_roles` | as `insider_activity` | `insider_activity` plus the owner's `is_director`/`is_officer`/`is_ten_percent_owner`/`is_other`, `officer_title`, `role`, the filing's `aff_10b5_one` and `filing_owners`, joined live from `silver.insider_owners` on (accession, owner CIK). Requires `insider_activity`, `insider_owners` | Insider studies that can't tell officers from 10% funds or planned sales from discretionary ones |
| `earnings_move_stats` | symbol | Per symbol over `earnings_move`: `events` (both moves present, straddle expiring ≤ 7 days after the reaction session; `far_events` = the ones left out), first/last reaction, mean and median implied and realized move, `realized_to_implied` (mean / mean), `share_exceeded`, mean signed `move`, `share_up`, the latest event's implied and realized move. 1,891 symbols on 2026-12-06 (read-only build); AAPL 12 events, implied 4.0% vs realized 2.4%. Requires `earnings_move` | Straddles from monthly expiries weeks after the event overstating the implied move |
| `options_derived` | contract × snapshot session | See below | |
| `options_surface_summary` | root × session × expiry | See below | |

### `options_derived` (`v2_sql_nearest_par_yield`)

One row per `options_eod` row with `strike > 0`, joined to:

- **underlying_price**: the latest **raw** `prices.close` on or before `session_date` for the OCC root. It's an inner
  ASOF join, so contracts whose root has no `prices` rows are **dropped**: index options (SPX, SPXW, XSP, VIX), adjusted
  roots (`APO1`), and roots that differ from the ticker (`BRKB` vs `BRK.B`).
- **risk_free_rate**: the par yield at the nearest of 1M/3M/6M/1Y/2Y to DTE, divided by 100 (a fraction), from the
  latest `rate_date` on or before the session.

Columns:
- `dte` = expiration − session_date (days)
- `moneyness` = spot / strike
- `bid_ask_spread`, and `spread_pct` = spread / mid
- `iv`, `delta` passed through
- `volume_oi_ratio`
- `snapshot_at` = quote_ts

### `options_surface_summary` (`v2_sql_nearest_delta`)

One row per (underlying, session_date, expiration) from `options_eod`:

- `atm_iv` = iv of the strike whose |delta| is nearest 0.5.
- `put_25d_iv` / `call_25d_iv` = iv nearest |delta| 0.25 within ±0.07, else NULL.
- `risk_reversal_25d` = call − put; `butterfly_25d` = wing average − ATM.
- `put_call_oi_ratio` is computed over **only the 16 snapshot strikes**, not the whole chain.

Both views are empty until `options_eod` has rows, and they inherit its indicative feed.

### Release gate and `requires`

Views deploy through `lake deploy [--domain NAME] [--dry-run]` (`Lake.deploy()`, `lakekit/lake.py`): it re-creates every
view whose SQL hash changed and syncs table/column comments from **this working tree**, then records the release's
content hash (sha256 of every view comment plus the docs) in
`<alias>.main.lake_releases (content_hash, git_sha, deployed_at, deployed_by)`, all in one transaction.
`deploy/release.sh` (the Dagster images) and `ship.sh sync-main` run it.

- Every writer still calls `sync_views()` from `_setup()`, but on a Postgres catalog the sync acts only when the
  writer's `release_hash()` equals the newest `lake_releases.content_hash`; otherwise it changes nothing and prints
  `lake: N views differ from the deployed release; run lake deploy`.
- So a worktree, an old Docker image or an uncommitted edit can no longer overwrite prod views, while derive on the
  released code can still release held-back views.
- Local SQLite lakes (tests) always sync.
- `lake deploy --dry-run` shows the hashes and the pending diff read-only.
- The gate is per catalog: the generic code is `lakekit/` (`Domain`, `Lake`, `attach()`), each domain
  (`stock_lake/domain.py`: `MARKETS`, alias `lake`) has its own `lake_releases` and hash, and
  `lake deploy --domain NAME` releases one catalog.

Why `requires` exists: a view synced while a table it reads is still empty serves wrong data (once, `prices_adjusted`
lost every split and dividend until `derive.py` refilled `corporate_events`).

The guard: a view requires every derived table its SQL names (`lake.x`, `lake.main.x`, `lake.silver.x` where x is in
`contracts.DERIVED_TABLES` or is a `silver.events_*` table), plus any table its spec lists in `'requires'`, minus those
listed in `'optional'` (read so that an empty table is still correct, e.g. one arm of a UNION; `dividends_clean` lists
both `silver.events_*`).

- `lake.view_requires(spec)` computes the set; bronze tables never hold a view.
- While any required table is empty or missing, `sync_views()` leaves that view exactly as it is (not created, not
  updated; its old definition keeps serving).
- A changed view whose SQL reads a held-back view (`lake.<name>`) is held back too.
- `derive.py` calls `sync_views()` again after it fills the gold tables and prints `views changed: ...`.

Which views require which tables:

| Views | Required tables | How |
|---|---|---|
| `split_events`, `dividends_clean`, `prices_adjusted`, `delisting_returns`, `valuation_daily` | `corporate_events` | `requires: ['corporate_events']` |
| `rates_daily` | `treasury_yields` | `requires` |
| `cboe_put_call_daily` | `cboe_options_daily` | `requires` |
| `put_call_opra_daily` | `option_volume_daily`, `cboe_options_daily` | `requires` |
| `market_regime_daily` | `index_prices` | `requires` |
| `macro_calendar_daily` | `macro_events` | `requires` |
| `iv_rank_daily` | `iv_daily`, which `scripts/build_iv_daily.py` fills and then syncs views | `requires` |
| `earnings_move_stats` | `earnings_move` (filled by `derive.py`, which syncs views after) | `requires` |
| `news_symbols` | `news`, `trading_calendar`, `actions`, `issuer_ticker_map`, `issuer_links` | `requires` |
| `optionsdx_spx_quotes` | `optionsdx_spx_eod` (filled by `lake optionsdx`, which syncs views after loading), `trading_calendar`, `index_prices` | `requires` |
| `dolthub_option_quotes` | `dolthub_option_chain` (filled by `lake dolthub`, which syncs views after loading), `trading_calendar` | `requires` |
| `split_events` | `split_history` | from its SQL |
| `security_master` | `issuer_links`, so on a fresh lake `security_master` and the views reading it appear after `derive.py` fills `issuer_links` | from its SQL |
| `eps_ttm` | `eps_quarterly` | from its SQL |
| `valuation_daily` | `shares_outstanding` | from its SQL |

Rules that follow from this:
- A view that starts reading a derived table is guarded automatically. A view that needs another table (or a view)
  filled first declares it in `requires`; a derived table it can read while empty goes in `optional`.
- The guard only tells an empty table from a non-empty one. A table that holds a partial or test build passes it, so
  never fill a gold table in the shared lake from a partial run.
- Edits to `stock_lake/core/lake_views.py`, `contracts.py` (silver views and their rules), `sqlparts.py` and
  `table_docs/*.md` (comments) reach production on the next `lake deploy` (a release), not on a writer start. Keep
  `main` deployable: a release takes whatever the checked-out tree holds.

---

## 9. Corporate actions

Every source's splits, dividends, spin-offs, mergers and delistings end up in one table, `corporate_events`, on one
basis, checked against prices. `prices_adjusted`, `split_history` (and through it `eps_quarterly`, `shares_outstanding`
and `valuation_daily`), `dividends_clean` and `delisting_returns` all read it.

- Code: adapters in `events.py`, resolution and issue detection in `resolve_events.py`, orchestration in
  `scripts/derive.py`.
- Tests: `tests/test_events.py`.

### 9.1 Event taxonomy

`events.EVENT_TYPES` is the full list; `contracts.py` leaves any other value out of silver. The family decides how an
event is checked and which price factor it feeds.

| event_type | Family | Factor | Columns set | From |
|---|---|---|---|---|
| `split`, `reverse_split` | split | split | `share_ratio` | Alpaca `forward_splits`/`reverse_splits`: `new_rate / old_rate`, the type re-derived from the ratio (a "forward split" with a ratio below 1 becomes `reverse_split`, flag `ratio_type_mismatch`). Yahoo `Stock Splits`. |
| `stock_dividend` | split | split | `share_ratio` | Alpaca `stock_dividends`: `rate` is already new per old (1.05 = 5%); a rate between 0 and 1 gets 1 added (flag `rate_as_fraction`) |
| `unit_split` | unit_split | none | `other_symbol`, `other_ratio` | Alpaca `unit_splits` (`old_symbol` → `new_symbol`) |
| `cash_dividend`, `special_dividend`, `return_of_capital` | cash | dividend | `cash_amount`, `currency` | Alpaca `cash_dividends` (`rate`; the `special` flag; `sub_type = return_of_capital`). Yahoo `Dividends`, converted to as paid. |
| `capital_gain` | cash | dividend | `cash_amount` | Alpaca `capital_gains_distributions` (`long_term_rate + short_term_rate`). Yahoo `Capital Gains`, converted to as paid. |
| `spin_off` | spin_off | distribution | `other_symbol`, `other_ratio` | Alpaca `spin_offs`: parent `source_symbol`, `new_symbol`, `new_rate / source_rate` |
| `rights` | rights | none, always flagged | `other_symbol`, `other_ratio` | Alpaca `rights_distributions` (`rate`) |
| `cash_merger` | terminal | none | `other_symbol`, `terminal_cash` | Alpaca `cash_mergers`: acquiree, acquirer, `rate` |
| `stock_merger` | terminal | none | `other_symbol`, `other_ratio` | Alpaca `stock_mergers`: `acquirer_rate / acquiree_rate` |
| `stock_cash_merger` | terminal | none | `other_symbol`, `other_ratio`, `terminal_cash` | Alpaca `stock_and_cash_mergers`: plus `cash_rate` (cash per old share, not per `acquiree_rate` shares: QGEN 2025-01-29, 36 → 35 shares + $1.26, paid ~$280M on ~222M shares) |
| `worthless` | terminal | none | `terminal_cash = 0` | Alpaca `worthless_removals` |
| `redemption` | terminal | none | `terminal_cash` | Alpaca `redemptions` (`rate`) |
| `partial_call` | partial_call | none | `cash_amount` | Alpaca `partial_calls` (`price`) |
| `reorganization` | reorganization | none | `other_symbol`, `other_ratio` (first stock movement), `terminal_cash` | Alpaca `reorganizations` |
| `name_change` | name_change | none | `other_symbol` (new ticker); flag `cusip_changed` | Alpaca `name_changes` |

**Self-mergers.** Alpaca books some recapitalizations and reverse splits as a merger of a symbol into itself
(`acquiree_symbol = acquirer_symbol`, new CUSIP): 87 rows in prod on 2026-11-08, e.g. SIRI 2024-09-10 1:10, AZN
2026-02-02 1:2, AIFU 2025-05-21 1:20, CLBK 2026-07-21 2.2:1, QGEN 2026-01-08 0.95 + $2.29.

- With a ratio away from 1 (more than 0.1%) the adapter emits `split` / `reverse_split` with
  `share_ratio = acquirer_rate / acquiree_rate` and flag `self_merger`, so the split is price-checked and applied
  instead of ending the symbol.
- Cash paid with it stays in `cash_amount` (one row per source id), flagged `self_merger_cash`; resolution keeps it in
  `evidence.self_merger_cash`, never applies it as a dividend, and raises the info issue `self_merger_cash` with a
  suggested `special_dividend` override.
- A ratio of ~1 (or none, `cash_mergers`) keeps the merger type with flag `self_merger`.

Conventions for every adapter:

- `share_ratio` is new shares per old share;
- `cash_amount` is dollars (or `currency`) per share as paid;
- `ex_date` is the source's ex-date, else its effective date, else its process date (`ex_date_source` says which);
- symbols are upper case with Yahoo's class dash as a dot;
- mergers, spin-offs and name changes take `symbol` from the payload, so it is never NULL for them (in bronze `actions`
  it is);
- event types Alpaca adds later keep their raw group key and are left out of silver (`event_type_unknown`) until the
  adapter maps them.

### 9.2 The flow

```text
bronze  actions (Alpaca JSON)      yahoo_actions (Yahoo, as returned)      overrides/corporate_events.csv
           │ events.alpaca_sql           │ events.yahoo_sql                         │ read_overrides
           ▼                             ▼                                          ▼
silver  silver.events_alpaca        silver.events_yfinance                  event_overrides (gold)
           └──────────────┬──────────────┘                                          │
                          ▼  resolve_events.STEPS (TEMP tables on derive.py's connection)
          src → merged → ev → split_check / inferred / cash_check / spin_check → ce0 → worse → ce_full
                          │
gold                      ├─▶ corporate_events ─▶ split_history ─▶ eps_quarterly, shares_outstanding
                          ├─▶ data_issues (ISSUE_STEPS + ISSUES_SQL, merged with the previous run)
                          └─▶ views: prices_adjusted, dividends_clean, delisting_returns, split_events, valuation_daily
```

`events.build_silver_events` builds both silver tables in DuckDB SQL, set-based over all of bronze (`alpaca_sql`: JSON
extraction and a CASE per action type; `yahoo_sql`: each symbol's later split ratios multiplied in date order). Rows
with a value that can't be typed (`untypable`) or that break a reject rule are counted and left out, then one row per
`source_id` is kept.

- The pure Python adapters (`events.alpaca_event`, `events.yahoo_events_from_rows`) define the rules and are what the
  tests use; the SQL reproduces them column for column (diffed on the full prod bronze on 2026-11-09: 389,851 Alpaca and
  429,104 Yahoo rows, no column differed). Change a rule in both, then diff them again.
- Alpaca's `payload` is bronze's text as stored, not re-serialized.

Every relation the resolution reads is a placeholder (`resolve_events.SOURCES`: `{ea}`, `{ey}`, `{ov}`, `{prices}` =
`lake.silver.prices`, `{news}`, `{earnings}`, `{option_bars}`, `{oco}`), so tests and read-only prototypes can point it
at their own tables.

### 9.3 Basis per source

- **Alpaca: as paid.** A dividend's `rate` is the cash per share on that day's share basis, the same basis as raw
  `prices`. Nothing is converted.
- **Yahoo: split-adjusted in bronze, as paid in silver.** `Ticker.actions` reports every dividend and capital gain
  divided by all splits after it (AAPL 2020-02-07: 0.1925; 0.77 was paid). Bronze `yahoo_actions` keeps that.
  - Each response is the symbol's full history on today's basis, so `h_dividends` replaces a symbol's `yahoo_actions`
    rows (delete, then append) whenever Yahoo returns rows for it; rows Yahoo dropped or re-dated don't linger. A miss
    or an empty response keeps what is stored.
  - `events.yahoo_events_from_rows()` multiplies each cash amount by the product of the split ratios **from the same
    response** dated strictly after its ex-date (one response, so the two always share a basis), and keeps Yahoo's value
    and the factor in `payload`.
  - Yahoo splits pass through as `split` or `reverse_split` with Yahoo's ratio.
  - `known_at` is the ex-date, because Yahoo's history is retrospective.
- **Yahoo "splits" that aren't splits.** Yahoo books spin-offs (GE 2023-01-04: 1.281) and foreign stock dividends (TSM
  1999–2009: 1.23, 1.005) as `Stock Splits` with a ratio that isn't a clean p:q.
  - `events.clean_split_ratio()` accepts p/q or q/p with q ≤ 10 and p ≤ 100 (any k:1 or 1:k), within 0.1%; anything else
    is a price-adjustment factor, not a share-count change.
  - It still divides the earlier cash amounts back to as paid (Yahoo applied it to its adjusted cash), but its split row
    carries the flag `yahoo_price_factor`, and the resolution never applies it as a share split on its own (9.4, 9.5).
- As a second safeguard, the resolution ignores any cash event flagged `split_adjusted`.
- Bronze `dividends` (Yahoo, split-adjusted) and `dividend_events` (Alpaca) are still written for compatibility. Nothing
  in gold reads them, except the `dividends_clean` fallback for pre-2016 Yahoo rows of symbols whose `yahoo_actions`
  aren't loaded yet (marked `split_adjusted`, `status = 'unresolved'`).

### 9.4 Merging sources and precedence

1. **Collapse duplicates within a source** (step `src`): rows of one source with the same symbol, event_type, ex_date,
   ratio, amount and other_symbol become one event; `source_ids` lists every id. This removes Alpaca's 659 dividend
   groups listed under two ids.
2. **Pair Alpaca with Yahoo** (step `merged`): same symbol and family, ex-dates within 3 days.
   - They **agree** when the values are within 2% (`share_ratio` for splits, `cash_amount` for cash, else `other_ratio`
     or `terminal_cash`). Cash amounts also agree within $0.0005: Yahoo rounds most amounts to 3 decimals (AFIF 0.0008
     arrives as 0.001), which is more than 2% on small payouts.
   - Each Alpaca event takes its best Yahoo partner (an agreeing one first, then the closest date).
   - Agree: one event, `sources = 'alpaca,yfinance'`, both ids in `source_ids`.
   - Disagree: Alpaca's value is used and Yahoo's is kept as the alternative, which the split check may still pick
     (9.5); issue `source_conflict`.
   - **ADR dividends:** Alpaca's `foreign` dividends are net of withholding tax and Yahoo's are gross (TSM: 0.41 ×
     0.79 = 0.3239). An Alpaca/Yahoo ratio between 0.55 and 1 counts as agreement for those; the net Alpaca amount is
     applied, and `evidence` keeps `yahoo_gross` and `withholding_rate`.
   - A Yahoo price factor (`yahoo_price_factor`) pairs with an Alpaca split-type row only when it agrees within 2%,
     never as the alternative ratio.
     - Otherwise, next to an Alpaca `spin_off` or `stock_dividend` within 5 days, it corroborates that event
       (`sources = 'alpaca,yfinance'`, `evidence.yahoo_price_factor`).
     - Alone, it stays a flagged split with issue `yahoo_nonshare_factor`, out of `split_history`.
     - A Yahoo 5% stock dividend (1.05, not clean) on the date of an Alpaca `stock_dividend` of 1.05 is the first case:
       one event, `sources = 'alpaca,yfinance'`, one factor.
   - Yahoo events with no Alpaca partner stand alone (`sources = 'yfinance'`). Yahoo is the only source before 2016 and
     fills events Alpaca missed.
3. **Overrides** (step `ev`): `add` lines become events of their own; `set` and `suppress` lines change the source event
   with the same symbol and event_type within ±3 days (section 9.9).

**Precedence: override > Alpaca > Yahoo.**

### 9.5 Snapping splits to prices

Each split-type event with `share_ratio > 0` is checked against the raw SIP closes within 14 days of its ex-date (step
`split_check`). `k` is close / previous close; a real split shows `k ≈ 1 / share_ratio`. Outcomes, in order:

| Outcome | Test | confidence | status | ex_date |
|---|---|---|---|---|
| override | an `add` or `set` override | `override` | applied | snapped to a matching jump if there is one |
| yahoo_nonshare_factor | a Yahoo-only price factor (`yahoo_price_factor`, 9.3) | `conflict` | **flagged, never applied** | as recorded (issue `yahoo_nonshare_factor`) |
| small | \|ln share_ratio\| < ln 1.3 (small stock dividends, 1.25-for-1): too small to see in prices | `source_only` | applied | as recorded |
| match | a bar with \|k × share_ratio − 1\| ≤ 25%; the closest one wins | `confirmed` | applied | **snapped** to that bar |
| no_prices | no bars before or after the ex-date (usually a delisted name never loaded) | `source_only` | applied | as recorded (issue `split_no_prices`) |
| no_move | prices on both sides but no move of 30% or more in the expected direction | `no_move` | **flagged, not applied** | as recorded (issue `split_no_move`; often a spin-off recorded as a split) |
| alt_match | Yahoo's disagreeing ratio matches a jump | `conflict` | applied **at Yahoo's ratio** | snapped (issue `split_ratio_mismatch`) |
| mismatch | a move in the right direction but of another size | `conflict` | applied at the source ratio | moved to the biggest move if within 7 days (issue `split_ratio_mismatch`) |

`ex_date_recorded` keeps the source's date, and `observed_jump` the matched `k`.

### 9.6 Inferring unrecorded splits

Alpaca never recorded many splits, mostly reverse splits of penny stocks and leveraged ETNs, and they show up as one-day
jumps in adjusted prices. The step `inferred` looks for them in raw prices.

**From prices alone a real crash (a failed trial, a bad quarter) looks exactly like a split, and applying it would
smooth away a real loss and make backtests look better than reality.** So price evidence only makes a candidate;
applying one needs evidence from outside prices.

**Candidates:** a close-to-close move of +35% or more, or −26% or more, that matches a standard ratio (`INFER_RATIOS`:
1.5, 2, 2.5, 3, 4, 5, 8, 10, 12, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 250, 500, 1000, forward or reverse) within
5% (log residual), with the open already at the new level (within 15%).

Skipped when a recorded split (its snapped or recorded date) or a spin-off is within 10 days.

**Price gate** (all required): at least 3 bars in each of the 5 sessions before and after; the median close after stays
at the new level and the median close before at the old one (each within half the jump, at most ×1.6).

**Disqualifiers** (any one keeps the event from being applied):

| Disqualifier | Applies to | Test |
|---|---|---|
| earnings | all | an `earnings_events` date within ±1 day |
| bad news | all | a headline within ±2 days matching offering, trial, FDA, bankrupt, delist, guidance or downgrade |
| deal news | reverse-split candidates (price up) | a headline within ±2 days matching acquir, merger, buyout, takeover or tender offer |
| volume spike | forward-split candidates (price down) | ex-day volume / ratio above 5× the 20-session median |

**The crash-vs-split safeguard.**

- Crashes move prices down, so down-move (forward-split) candidates face every disqualifier and always need
  corroboration outside price.
- Up-move (reverse-split) candidates skip the volume-spike rule: share normalization multiplies ex-day volume by the
  ratio on a real 1-for-10 or 1-for-20 reverse split, so the rule fired on exactly the splits it should accept.
- They keep the news rule, with deal words added, because a buyout is the up-move that looks like a reverse split.

**Corroboration outside price** (counted in `evidence.corroborations`):

| Evidence | Test | Read from |
|---|---|---|
| `volume_scaling` | median volume of the 10 sessions after / the 10 before, divided by the ratio, is within 0.5..1.5 | `silver.prices` |
| `adjusted_option_root` | an adjusted option root (the symbol + one digit, e.g. `XYZ1`) first appears within ±5 days, and wasn't already there when option coverage began | `silver.option_bars`, `silver.option_contract_observations` |
| `split_news` | a headline within ±10 days matching "split" or "consolidation" | `silver.news` |
| `cusip_change` | an Alpaca action with a different old and new CUSIP for the symbol within ±10 days | `silver.events_alpaca` payloads |

**Decision:**
- A candidate with a ratio under 5 (either way) and no corroboration at all isn't a candidate: it's just a price move.
- `inferred_high`, **applied**: no disqualifier, and at least 1 corroboration for a ratio of 5 or more, at least 2
  under 5. Issue `inferred_high` (info, status `auto_applied`) with a ready `suppress` line in case it was a real move.
- `inferred_low`, **flagged**: everything else. Issue `inferred_low` (warn) with the evidence and a ready `add` line.
- Each run prints what became of the splits the previous `split_history` had inferred
  (`previously inferred splits now: {...}`), so a change in status is never silent.

### 9.7 Price factors

`P` is the last raw close before the ex-date. Each applied event gets one `price_factor`; a bar's factor is the product
over every applied event with `ex_date > trade_date` (several events on one day multiply).

| factor_kind | Events | price_factor | Not applied when |
|---|---|---|---|
| `split` | split, reverse_split, stock_dividend | `1 / share_ratio` | status isn't applied |
| `dividend` | cash_dividend, special_dividend, capital_gain, return_of_capital | `1 − cash_amount / P` | cash ≥ P (flagged, issue `dividend_ge_price`); cash > $1,000, > 50% of P for an ordinary dividend or capital gain, or a non-USD currency (flagged, `dividend_outlier`); no prior close (factor NULL) |
| `distribution` | spin_off | `1 − other_ratio × spun-off company's first close (within 10 days) / P` | the spun-off company has no close within 10 days, or the factor is outside (0.05, 0.999) (flagged, `inferred_low`, issue `spin_off_unpriced`) |

`prices_adjusted` then computes, per bar:

- `split_factor`, `dividend_factor`, `distribution_factor` (each a product over later events);
- `*_adj = raw × split_factor` (volume: `raw / split_factor`);
- `close_tr = close × split_factor × dividend_factor × distribution_factor`;
- `return_tr` from `close_tr`;
- `suspect_jump = |return_tr| > 45%`;
- `return_tr_clean` (NULL on suspect days);
- `adj_confidence`, the weakest confidence among the events adjusting the bar.

`split_history` carries the same split events for EPS and shares (section 7.7).

**Adjustments that make things worse are demoted** (step `worse`). An applied event that is not an override, and that
leaves its ex-day adjusted move above 45% and bigger than the raw move, is set to `flagged` / `conflict`:

- every split-type event on that bar (issue `split_makes_worse`);
- cash or spin-off events whose own factor is at least 20% of the price (issue `factor_makes_worse`).

Whatever is still worse afterwards is a `factor_sanity` issue (section 10.4).

### 9.8 Confidence and status

| confidence | Meaning | status |
|---|---|---|
| `override` | from `overrides/corporate_events.csv` | applied (`suppressed` for `suppress`) |
| `confirmed` | splits: source ratio matches the price jump. Cash: Alpaca and Yahoo agree | applied |
| `source_only` | one source, nothing in prices to check (no bars, a ratio too small to see, cash with one source, a priced spin-off, a merger or other event without a factor) | applied (`rights` always flagged) |
| `inferred_high` | unrecorded split, price gate passed, corroborated, not disqualified | applied |
| `conflict` | the sources or the prices disagree on the value; or an adjustment that made the ex-day move worse (demoted) | applied at the best-supported value; **flagged** when demoted |
| `no_move` | a recorded split with prices on both sides and no matching move | **flagged** |
| `inferred_low` | an inferred candidate without enough corroboration, or a spin-off that can't be priced | **flagged** |
| `outlier` | a cash amount ≥ the price, > $1,000, > 50% of the price (ordinary), or non-USD | **flagged** |

- Only `applied` rows feed price factors and `split_history`.
- `flagged` rows stay in `corporate_events` with an open issue each.
- `suppressed` rows are ignored everywhere.
- `prices_adjusted.adj_confidence` ranks `confirmed` (overrides included) > `source_only` > `inferred_high` >
  `conflict`.

### 9.9 Overrides

`overrides/corporate_events.csv` is in git and is the permanent fix for any event a source got wrong.

- `derive.py` reads it on every run, rejects a malformed line (unknown `op` or `event_type`, missing symbol or date) by
  failing the run, and replaces `lake.event_overrides` with it (the last line wins per (symbol, ex_date, event_type,
  op)).
- Lines starting with `#` are comments.

```csv
symbol,ex_date,event_type,op,share_ratio,cash_amount,other_symbol,other_ratio,terminal_cash,note
XYZ,2024-03-15,reverse_split,add,0.1,,,,,"1-for-10 per 8-K 2024-03-12"
```

| op | Effect |
|---|---|
| `add` | A new event with these values: `sources = 'override'`, confidence `override`, applied (a split is still snapped to a matching jump). |
| `set` | Replaces `share_ratio`, `cash_amount`, `other_symbol`, `other_ratio` and `terminal_cash` of the event with the same symbol and event_type within ±3 days (source or inferred); empty fields keep the source's value. The event becomes confidence `override`, applied. |
| `suppress` | The matching event(s) get status `suppressed` and drop out of every factor, `split_history` and the views. |

Overrides are exempt from the "makes things worse" demotion, so a wrong override can't be hidden: if it worsens an
ex-day move, or pushes a symbol's cumulative factor out of range (a ratio typo like 1e9), it raises a `factor_sanity`
**error** and `check_data.py` exits 1.

**Workflow:**
1. Pick an open issue on Duck Pond `/issues` or from `lake.data_issues` (`WHERE status = 'open'`).
2. Copy its `suggested_override`. It's a starting point, not a verdict: confirm the ratio, amount and date in a filing,
   an exchange notice or the news first, and write the source in `note`.
3. Append the line to `overrides/corporate_events.csv` and run `.venv/bin/python scripts/derive.py` (or wait for the
   next run).
4. The issue's status becomes `overridden`: any override line for that symbol with an ex_date within 3 days of the
   issue's `event_date` marks it. Check the derive summary and the symbol's `prices_adjusted` around the date.
5. Commit the CSV.

### 9.10 Terminal returns: `delisting_returns`

One row per symbol whose latest terminal event (`cash_merger`, `stock_merger`, `stock_cash_merger`, `worthless`,
`redemption`, not suppressed) is in `corporate_events`. Use it to close positions in a backtest instead of letting
delisted names drop out.

| kind | terminal_value per share |
|---|---|
| `cash_merger`, `redemption` | `terminal_cash` |
| `stock_merger` | `other_ratio × acquirer close` (first session on or after the date, within 10 days) |
| `stock_cash_merger` | `terminal_cash + other_ratio × acquirer close` |
| `worthless` | 0 (return −100%) |

`terminal_return = terminal_value / last_close − 1`, where `last_close` is the last raw close on or before the terminal
date.

Many 2018–2020 mergers have no event from any source (Alpaca's merger actions start later), so `delisting_returns` has
no row and a backtest sells them at their last close.

`scripts/missing_terminal_values.sql` (read-only) lists former large caps (cap ≥ $10B or 30-day dollar volume ≥ $150M)
that stopped trading with no terminal value.

- On 2026-11-09 it found 51; overrides now add 23 with certain terms (CELG, SHPG, WCG, ESRX, PF, WP, GG, RTN, SCG, TSS,
  FDC, DATA, BMS, LPT, RHT, TSRO, LOXO, IDTI, ELLI, MDCO, ZAYO, FTSV, and APC, whose ticker was reused).
- Each was checked against the lake: cash + ratio × acquirer close lands within ~4% of the target's last close.
- Left out: elections with proration (ANDV, DVMT, TFCF/TFCFA, GGP), CVR-only remainders, liquidations and ADR delistings
  (AABA, CHL, CHU, ABBNY, CAJPY), and deals whose terms didn't reproduce the last close (INXN).

Related issues:

- `terminal_value` is NULL when the acquirer has no close within 10 days or the cash is missing; those are
  `merger_no_terminal` issues.
- Bars more than 5 days after a terminal event are `prices_after_delisting` (or `ticker_reuse` when the first later bar
  is over 60 days on, i.e. another security took the ticker).

---

## 10. Validation, data issues and alerts

Validation happens at five points:

1. at the request;
2. at load (bronze: types and keys only);
3. in the silver contracts (section 2);
4. in `scripts/check_data.py`;
5. in the daily corporate-event resolution, which writes every anomaly to `lake.data_issues`.

A rule that can only be true or false for one row belongs in `contracts.RULES`; the handlers and `Lake.load` never drop
rows for their content.

### 10.1 At the request (handlers)

- **Only finished sessions**: windows are capped at the last final session (section 3). Handlers also drop a bar dated
  today-ET while the session isn't final.
- **Recent-data block**: request ends are capped at now−16 min (SIP and OPRA reject the last 15 minutes on Basic) by one
  helper, `collectors.cap_recent_end()`.
- **Throttling**: every Alpaca, SEC and Treasury request goes through `collectors.http_get` (SEC zips: `bulk.download`,
  same helpers).
  - `pace()` spaces Alpaca requests.
  - `classify()` names the outcome (429 or SEC's 403 block = rate limit, 5xx, other 4xx) for the retry and
    `data/apilog`.
  - `back_off()` writes the source's shared cooldown file (SEC 403: 600 s), so every worker of that source waits.
  - 5xx and network errors retry with jitter. Still throttled after the retries: `RateLimited`, the job is deferred
    (section 3).
- **Contract filter**: `h_option_bars` only requests symbols matching `[A-Z]{1,5}\d{6,7}[CP]\d{8}`. Alpaca rejects
  others with a 400 that would sink the whole batch.
- **Window filter**: `treasury` keeps only rows inside the job window; `insider_filings` refuses to run on a stale
  filing list.
- **Session guard**: `option_snapshots` refuses to run outside 15:00–16:59 ET on its session date.
- **No invented values**: missing source fields stay NULL. Examples: no fabricated declaration dates, volume never
  defaulted to 0, Treasury `N/A` values skipped.

### 10.2 At load (`lake.load`)

- Row shape must match the declared columns.
- Every value converts to its declared type, or the job fails (section 4). NaN and inf become NULL, non-whole integers
  are errors, and naive timestamps are UTC.
- No NULL natural keys.
- Duplicate keys inside a batch collapse to the last row; existing keys are replaced (upsert).
- A failed load fails the job, and failed jobs never record coverage, so the window gets retried.
- Nothing else. There is no landing contract: content rules act on read, in the silver views.
- `scripts/migrate_types.py --check` compares stored column types with `lake.TABLES` (drift detection).

### 10.3 After load: `scripts/check_data.py`

```bash
.venv/bin/python scripts/check_data.py           # all checks (full duplicate-key scans: minutes) and the quarantine_summary counts
.venv/bin/python scripts/check_data.py --quick   # skip the duplicate-key scans and the quarantine_summary print
```

The same freshness and contract SQL also runs as Dagster asset checks (`markets_asset_checks`, schedules weekdays 09:50
and 22:15 ET, which start STOPPED until enabled; read-only, ~20 s; `contracts.FRESHNESS_CHECKS`, `LAKE_CHECKS`, silver
views bind, no open error issues).

They show per table in the Dagster UI; the minute checks and reject-rule scans run only here. Details:
[`docs/ARCHITECTURE.md`](ARCHITECTURE.md).

Read-only. Each check is `(name, severity, SQL returning the offending rows)`, and most are generated, so the script
never repeats logic that lives elsewhere:

| Checks | Severity | Where they come from |
|---|---|---|
| Every reject rule: `<table>: <rule> (bronze rows excluded from silver; source quirk)` | warn | `contracts.RULES` (section 2). The rows are already out of silver; the count says how many. |
| Every flag rule: `flag: <table>: <rule>` | warn | `contracts.RULES` |
| Reject rules on `silver.events_*`: `silver row breaking a reject rule` | warn | `contracts.RULES`; should be 0, since the silver build leaves those rows out |
| `<table>: stale (...)`, one per scheduled table | **error** | `contracts.FRESHNESS` (below): the table's newest row is too old, so its stage stopped |
| Cross-table checks | as listed below | `contracts.LAKE_CHECKS` |
| `silver.<table>: view does not bind` | **error** | every silver view; a missing or broken one fails |
| `lake: table in the catalog but not in lake.TABLES` | warn | catalog drift: a leftover table. A `VIEWS` name is allowed (a table that `sync_views` replaces with a view). |
| `data_issues: open error issues` | **error** | `lake.data_issues` with `severity = 'error'` and `status = 'open'` (section 10.4) |
| `<table>: duplicate natural key` (skipped by `--quick`) | **error** | every table in `lake.TABLES` except the minute tables and their summaries (`contracts.SAMPLED`), and every silver view whose key column is normalized (two bronze keys could merge) |
| Minute tables and their gold summaries, on sampled sessions | as listed | `contracts.MINUTE_CHECKS` (section 7.3). For `option_intraday_daily` / `stock_bars_1h`: duplicate key and (stocks) a bar not aligned to its session are **errors**; a key with minutes not summarized although they arrived over 26 h ago, and a row that disagrees with its unchanged minutes (volume incl. pre/post, minutes, buckets, high/low) or has none left, are warnings (section 7.7, [`docs/DEBUGGING.md`](DEBUGGING.md) §20) |
| Reject-rule rows per (table, rule), printed at the end (skipped by `--quick`) | info | `lake.quarantine_summary` as of its `derived_at` (a lookup; `option_bars` and `financial_facts` are in the rule checks above instead). While that table is empty or missing, a count of the `silver.quarantine` view (every bronze row; minutes) |

Cross-table checks (`contracts.LAKE_CHECKS`):

| Check | Level | Catches |
|---|---|---|
| prices: SPY missing on a trading day | error | Holes in the prices load (SPY trades every session) up to the newest loaded day. It is bounded by `max(trade_date)`, so a load that stopped leaves no hole and passes; `prices: stale` (freshness, below) catches that |
| prices: bar on a non-trading day | error | Misdated bars |
| option_bars: bar on a non-trading day (excluding index roots) | error | Bad prints like 2024-06-01 |
| option_bars: index-root bar on a non-trading day | warn | Cboe overnight-session bars (SPX, SPXW, SPXO, XSP, VIX, VIXW); 232 (root, date) groups on 2026-11-08 |
| prices / option_bars: bar retrieved before its session was final | error | Partial bars stored as final (session close from `trading_calendar` + 15 min, ET; early closes respected) |
| dividends: yfinance amount < 0.9 × declared ordinary dividend | warn | Split-adjusted Yahoo amounts in bronze (8,423) |
| dividend_events: same (symbol, ex_date, amount) under different event_ids | warn | Alpaca duplicates in bronze (659) |
| silver.events_alpaca: same (symbol, ex_date, cash_amount) dividend under different source_ids | warn | The same duplicates in silver (collapsed in gold) |
| option_bars: underlying with no rows in prices | warn | Survivorship gap, from `security_master`. Fix with `scripts/seed_delisted_prices.py`. A renamed ticker whose new ticker is priced is left out (SQ's bars are under XYZ; map through `ticker_history`). It stays in, and the seed script queues it, when the new ticker has no prices either (bankruptcy renames to an OTC `Q` ticker: VTNR → VTNRQ) or another company took the old ticker after the rename (option bars under it more than 30 days after `renamed_on`, e.g. CTRA, Contura then Coterra); both use `contracts.NEEDS_OWN_PRICES`. |
| insider_activity / analyst_actions: key not in silver; silver row not classified yet | warn | Incremental gold out of step with silver (section 7.7). Rows that arrived after the last `derive.py` (or left silver since) show until the next run; a count that persists across runs is a bug in `activity.py`. 0 right after a run |
| cik_lineage: predecessor has a ticker in SEC's current map; CIK is the primary predecessor of two successors | warn | A wrong automatic link (a predecessor must be gone; one CIK carries one ticker). Suppress it in `overrides/cik_lineage.csv` (section 7.7). 0 on the 2026-11-09 dry run, after suppressing Restaurant Brands' LP |

Freshness checks (`contracts.FRESHNESS`, all **error**: without them a stage that stops refreshing goes unnoticed while
`--quick` exits 0). One per scheduled table, declared as `table: (column, basis, max_lag)`:

- `sessions`: fails when more than `max_lag` sessions of `lake.sessions` after `max(column)` are final. The last final
  session is the newest one whose 20:15 ET has passed (as `coverage.last_final_session`). A `*_at` column (a load time)
  counts from its ET date. The sample row is `(newest, last_final, behind)`.
- `days`: fails when `max(column)` is more than `max_lag` days old. Sample `(newest, age)`.
- An empty table is stale. The lags pass the normal schedule at any hour (weekends, holidays, half days, Treasury's
  bond-market holidays) and fail once two runs in a row are missed (weekly tables: one Saturday).
- The newest value of `option_bars`, the minute tables and their summaries, `financial_facts` and `sec_filings` comes
  from the catalog's per-file max (`ducklake_file_column_stats`, no scan; equal to the real max). It leaves out rows
  still inlined in the catalog (small inserts, flushed by maintenance).
- `option_contract_observations` counts only an `observed_at` with ≥ 100,000 contracts (`contracts.FRESHNESS_NEWEST`),
  because `option_snapshots`' few thousand rows at 15:30 would hide a failed morning listing.
- `insider_transactions` takes the newest `transaction_date` on or before today (a scan of one column, ~0.2 s): ~67
  lines are dated in the future.

| Tables | Column | Basis, fails above | Refreshed by | Why that lag |
|---|---|---|---|---|
| prices, option_bars, index_prices, iv_daily, market_breadth_daily, spy_skew_daily, implied_correlation_daily, option_volume_daily, news_mentions_daily, holdings_option_candidates | trade_date (news_mentions_daily: session_date; holdings_option_candidates: as_of_date) | sessions, 1 | `morning` (loads, then `derive.py`, `build_iv_daily.py`, `build_gold.py`) | 0 behind after the morning run, 1 from 20:15 ET until the next |
| treasury_yields | rate_date | sessions, 2 | `morning` | No curve on Columbus and Veterans Day (NYSE open): 1 behind the next morning, 2 that evening |
| cboe_options_daily | trade_date | sessions, 2 | `morning` (`cboe_options`) | 0 behind after the morning run (it loads the previous session), 1 from 20:15 ET; 2 allows one session Cboe published after 09:05 (its job fails and the next morning fetches it) |
| option_contract_observations, news, actions, trading_calendar, corporate_events | observed_at / retrieved_at / derived_at (ET date) | sessions, 0 | `morning` (corporate_events: every `derive.py`) | A load dated today or on the last final session's day is 0 behind, so one failed morning passes and the second fails. A run that loads nothing new (a holiday) costs nothing |
| options_eod | session_date | sessions, 1 | `option_snapshots`, 15:30 ET | 0 at any hour; a missed day can't be fetched later |
| option_bars_1m, stock_bars_1m, option_intraday_daily, stock_bars_1h | session_date | sessions, 1 | `nightly_minute_bars`, 21:05 ET | 1 behind between 20:15 ET and the nightly run |
| securities, security_identity, issuer_ticker_map, sec_entities, financial_facts, sec_filings, profiles, dividends, yahoo_actions, analyst_rating_changes | retrieved_at | days, 9 | `weekly`, Saturday 06:05 ET | Every row is restamped weekly (Yahoo stages finish up to a day later); 9 days = one missed Saturday, seen Monday or Tuesday |
| earnings_events, analyst_consensus, top_holders, holder_breakdown, fund_profiles | observed_at | days, 9 | `weekly` | Snapshots appended weekly |
| insider_transactions | transaction_date (≤ today) | days, 137 | `weekly` (`insider_bulk`) | SEC publishes a quarter's Form 345 data set after it ends: 92 days + 45 for publication, so it fails 45 days after a quarter ends without its set (`contracts.FRESHNESS_NEWEST` drops future-dated lines) |
| factor_returns | retrieved_at | days, 10 | `weekly` (`ff_factors`) | Each run reloads the whole file, so this checks the load. Ken French's files end ~2 months back (2026-09-30 on 2026-12-06) and move about monthly: the data date is not checked |
| earnings_move | reaction_session | days, 14 | every `derive.py` (`morning`, `weekly`) | Releases arrive with the weekly `sec_bulk_filings` run (~8 days behind just before it); no 5-day span since 2024-02 lacked a release; 14 = one missed Saturday |

Not checked on purpose: `optionsdx_spx_eod` is static vendor history loaded by hand (`lake optionsdx`); nothing refreshes it.

"Refreshed by" names the Dagster job (section 3); its fallback script runs the same steps, so the lags hold either way.
A Dagster run that hits its `max_runtime` (morning 90 min, nightly 14 h, weekly 48 h) fails and leaves later steps
unrun, which shows up here as stale tables.

Each failing check prints its row count and up to 3 sample rows.

- The rule checks of one table run as one scan (`count(*) FILTER (WHERE <rule>)` per rule, side by side), not a count
  query plus a sample query per rule, so `option_bars` (~189M rows, 7 rules) is read once.
- Their samples are the first offending rows in the table's `lake.SORTED_BY` order, with `rowid` as the tie-break (the
  scan keeps `(sort columns, rowid)` and a second query reads those rows by `rowid`), or the natural key for the small
  `NORMALIZE` tables, which it reads as whole rows. So they are the same from run to run while the data doesn't change.
- The scan's time prints on the table's first rule line and `0.0s` on the others.
- The other checks run one query each and print the first 3 rows it returns (no fixed order for checks that `GROUP BY`).

**Exit status:** 1 when any `error` check finds rows, else 0.

- A check whose table doesn't exist yet is skipped (except silver views, where not binding is the error).
- Any other DuckDB error in a check (a failed cast, an S3 read error) prints `ERROR <check>: check failed: ...`, counts
  as a failing error check, and the run continues with the next check.
- When a table's grouped rule scan fails, its rules run one query each, so a skip or an error is reported against the
  rule that caused it.

**Severity rule: `error` means a human must act now.**

- `error`: our load, a view or an override is broken: a duplicate key, a partial bar, a silver view that no longer
  binds, an adjustment that makes prices worse. Find the cause (a job via `retrieved_at`, a view via `git diff`, an
  override line), fix it, and reload or re-run `derive.py`.
- `warn` means the source sent something odd, and it is either left out of silver (reject rules) or queued as an issue
  for review; it never blocks anything.

The `morning` job runs `check_data.py --quick` after the gold builds every weekday and logs the exit status (`weekly`
does too).

To add a check:

- A per-row condition on one table is a `Rule` in `contracts.RULES` (`reject` or `flag`), which also changes the silver
  view.
- A cross-table condition goes in `contracts.LAKE_CHECKS` as `(name, severity, SQL)`. Write the SQL to return the
  offending rows, with the tightest bound the source allows.
- A newly scheduled table gets a `contracts.FRESHNESS` entry; changing a stage's schedule means checking its lag.

### 10.4 Data issues (`lake.data_issues`)

Each `derive.py` run detects issues (`resolve_events.detect_issues`) and merges them with the stored ones
(`merge_issues`):
- `issue_id` is a hash of (issue_type, symbol or rule, event_date, table_name), so the same anomaly keeps its id and its
  `first_seen` across runs.
- Found now: status `open` (`auto_applied` for `inferred_high`, `overridden` when an override line for the symbol is
  within 3 days of `event_date`); `last_seen` = now.
- Not found any more: `resolved`, with `resolved_at` (or `overridden` if an override covers it). A resolved issue found
  again opens again and counts as reopened.
- Suppressed events raise no issues.

The issue catalog:

| issue_type | Severity | Meaning | Event status | Suggested override |
|---|---|---|---|---|
| `factor_sanity` | **error** / warn | (a) A symbol's cumulative price factor is outside [1e-12, 1e12]: **error** when an override is part of the chain (a typo in the CSV), else warn (serial real reverse splits reach it: WHLR, 19 price-confirmed splits, ~5e12). (b) An applied adjustment of 20% or more still leaves its ex-day move above 45% and bigger than the raw move after the demotion step: **error** when an override is on that bar, else warn (several small factors adding up, e.g. dividends mapped onto the first bar after a gap in prices). | applied | — |
| `split_no_move` | warn | A recorded split with prices on both sides and no matching move within 14 days. Often a spin-off or other event recorded as a split. | flagged | `suppress` |
| `split_ratio_mismatch` | warn | The price moved by a different amount than the ratio (or matched Yahoo's ratio instead) | applied | `set` with `1 / observed_jump` |
| `split_makes_worse` | warn | An applied split made its ex-day adjusted move bigger than the raw move and above 45% | flagged (demoted) | `set` from the ex-day jump, or `suppress` |
| `factor_makes_worse` | warn | The same for a cash event or spin-off whose factor is at least 20% of the price | flagged (demoted) | `suppress` |
| `source_conflict` | warn | Yahoo's value within 3 days differs from Alpaca's by more than 2% and, for cash, by more than $0.0005 (Yahoo's rounding), beyond the ADR withholding band; Alpaca's is used. Common remaining causes: foreign stocks whose Alpaca row lacks the `foreign` flag (net vs gross), and funds whose Yahoo dividend includes the capital gain distribution. | applied | `set` |
| `yahoo_nonshare_factor` | warn | A Yahoo "split" whose ratio isn't a clean p:q (a spin-off or foreign stock dividend booked as a split) with no Alpaca spin-off or stock dividend within 5 days | flagged | `suppress` |
| `inferred_low` | warn | A split candidate from prices without enough corroboration, or disqualified (could be a crash) | flagged | `add` (only if it really was a split) |
| `dividend_ge_price` | warn | Cash amount ≥ the previous close | flagged | `suppress` |
| `dividend_outlier` | warn | Cash > $1,000, > 50% of the price for an ordinary dividend or capital gain, or not USD | flagged | `set` (confirm the amount) or suppress |
| `spin_off_unpriced` | warn (info when `other_symbol` looks like a CUSIP) | The spun-off company has no close within 10 days, or the factor is outside (0.05, 0.999) | flagged | `suppress` |
| `merger_no_terminal` | warn | An applied merger of a symbol we have prices for with no cash amount, no acquirer ratio, or no acquirer close within 10 days; its `delisting_returns.terminal_value` is NULL | applied | — |
| `prices_after_delisting` | warn | Bars more than 5 days after the symbol's latest terminal event | applied | — |
| `ticker_reuse` | warn | The same, with the first later bar over 60 days on: another security reused the ticker | applied | — |
| `adr_ratio_change` | warn | An `unexplained_jump` of a single day on an ADR (a symbol with Alpaca cash dividends flagged `foreign`): most likely a change of the ADS:share ratio, which no source records. `details` has the `jump`, `implied_ratio` and the nearest standard ratio (`clean_ratio`, the inference ratios and their reciprocals). Never applied. | — | `add` a split / reverse split at `clean_ratio`, after checking the depositary notice |
| `self_merger_cash` | info | An Alpaca self-merger turned split (9.1) also paid cash; the cash is not applied. | — | `add` a `special_dividend` with the cash, if it was a distribution |
| `unexplained_jump` | warn | \|return_tr\| > 45% with no event within 10 sessions that could explain it (a flagged event, a split-type, spin-off, rights, unit split or reorganization, a special dividend, return of capital, capital gain or terminal event). Consecutive days are one issue. Not raised for warrants and rights (by `securities.name`), which swing that much on their own, nor for a bar whose previous close is under $1 (one tick can be 45%) unless it rose 90% or more, the size of a missed reverse split. ADRs are always checked. | — | `add` a split, for a single day over 40% (only if it was a split) |
| `bronze_excluded` | warn | Per (table, rule): bronze rows left out of silver by a reject rule, plus rows the silver events build left out (adapter rejects, `untypable`). `details`: rule, action, rows. The same counts, zeros included, are in `lake.quarantine_summary` (7.7). Not counted here for `option_bars` and `financial_facts` (too big to scan every run); `check_data.py` counts those. | — | — |
| `split_no_prices` | info | A split with no bars on one side, applied unchecked. Points at `scripts/seed_delisted_prices.py` (survivorship). Raised only when the ex-date falls between the symbol's first and last bar: splits of symbols with no bars at all (mostly OTC names in Alpaca's actions feed), or before prices start (2016; Yahoo's splits go back to 1962), are out of scope. | applied | — |
| `inferred_high` | info | An inferred split that was applied (status `auto_applied`) | applied | `suppress` (if it was a real move) |
| `option_successor_missing` | warn | A split in `option_split_successors` (14+ days old) where 5 or more old contracts traded in the 4 days before ex_date and not one has a successor (`relisted`, `adjusted_root` or `unadjusted`): OCC made no adjustment the bars can see, so the split's ratio, date or existence is suspect (2026-11-09: PARA's two Yahoo-only reverse splits, CIG at 1.69 where OCC's CIG1 strikes imply 1.3, RYAAY's 2.5 ADR change). `details`: ratio, split_source, old_contracts, traded_last_4_days. | applied | — (check the OCC memo; an override if the split is wrong) |
| `special_dividend_large` | info | An applied special dividend ≥ $12.50 (the OCC threshold for adjusting option strikes) or > 10% of the price | applied | — |
| `contract_flag` | info | Per (table, rule): rows kept in silver with a flag | — | — |

- `error` issues are the ones a human must act on now; `check_data.py` exits 1 while any is open.
- `warn` issues are the review queue: each one is either a source error to fix with an override or a real event to
  confirm.
- `info` issues are for reference.

### 10.5 Alerts

| Channel | What | Where |
|---|---|---|
| derive summary | Corporate events by event_type × confidence × status; inferred splits applied vs flagged; what became of previously inferred splits; `issues: N new, N reopened, N resolved`, then open/auto-applied/overridden counts per (severity, issue_type, status); views that went live (`views changed:`) | stdout: `data/logs/morning.log` / `weekly.log` (the job's log) and `data/logs/derive.log` (`backfill.py`'s hourly runs) |
| issues log | One line per **new** issue: `<time> NEW <severity> <issue_type> <symbol or table> <event_date> <details> \| override: <suggested line>` | `data/logs/issues.log` (appended) |
| exit code | `check_data.py` exits 1 on any failing error check, including an open `error` issue and a stale scheduled table (freshness, 10.3) | The `morning` job logs `check_data --quick exit N`. It runs only inside `morning` and `weekly`: if the job stops before it, nothing reports, so a missing `== ... check_data --quick exit` line in `data/logs/morning.log` is itself the alarm, and the heartbeat below shows it |
| check_data heartbeat | Every `check_data.py` run (quick or full, also a crash: exit 2) ends by writing `finished_at`, `mode`, `exit_code`, `errors`, `warnings`, `failing` (error check names) and `seconds` (`heartbeat.py`). Readers flag it when the file is missing, the last run exited non-zero, or it is older than 26 h (74 h on Saturday, Sunday and Monday ET; `morning` runs on weekday holidays too) | `data/check_data_last.json`; red badge on the Duck Pond home page and a red banner on `/issues`; a line in lake-ops `status.py` |
| Duck Pond `/issues` | Tiles and counts by issue_type × severity, issues new in the last 24 h, the issue list filterable by status, severity, type and symbol with the suggested override line, and quarantine counts from `lake.quarantine_summary` with its `derived_at`; sample rows, and the counts of the `CONTRACT_SKIP` tables (`option_bars`, `financial_facts`, the minute tables; marked `(view)`), from `silver.quarantine` in a background thread (cached 10 minutes; all counts come from there until `derive.py` first fills the table) | `duckpond_issues.py`, served by `duckpond.py` on :8765 |

### 10.6 Audits (manual, occasional)

Things a SQL check can't decide on its own, done by comparing against an outside source. Results go in section 11.
Repeat these when a source or plan changes:

- Spot-check raw closes against official closes (Yahoo unadjusted, exchange data) on split days and stress days.
- Compare Treasury values with the published curve on known dates.
- Make sure the parsed option columns match the contract symbol.
- List option underlyings with no stock prices (survivorship).
- Check each table's grain: one row per natural key, and no snapshot table being used as history.

---

## 11. Known data issues

Found by audits (section 10.6). Each line says how it is handled now, or how to work around it until it's fixed. Most of
the corporate-action issues are now handled by the silver and gold layers (sections 2 and 9) and stay in bronze as
received.

| Issue | Affects | Handling |
|---|---|---|
| Yahoo dividends are split-adjusted, prices are raw | bronze `dividends` and `yahoo_actions` (~8.5k rows visibly lower than Alpaca's, 2026-12-05) | Converted to as paid in `silver.events_yfinance` and merged into `corporate_events` (section 9.3). Use `dividends_clean`; its `split_adjusted = true` rows are the only ones still on Yahoo's basis (pre-2016, symbols not yet loaded into `yahoo_actions`). Never divide bronze `dividends` by raw prices. |
| Reverse splits Alpaca never recorded leave fake one-day jumps in adjusted prices | `prices_adjusted` (25,032 unexplained days with a move > 45% before the rework, ~80% of them under $5) | Inferred from prices and applied only with corroboration outside price (section 9.6); the rest stay `suspect_jump` and each is an `unexplained_jump` or `inferred_low` issue. Backtest on `return_tr_clean` (NULL on `suspect_jump` days) and consider excluding `is_penny` names. |
| Recorded splits that don't match prices: wrong date, wrong ratio, no move at all (often a spin-off recorded as a split) | `actions` (measured before the rework: 3,828 of 5,684 reverse splits and 452 of 967 forward splits had no matched jump, mostly because the symbol had no prices) | Snapped to the observed jump or flagged (section 9.5); `split_no_move`, `split_ratio_mismatch`, `split_no_prices` issues. Fix with an override. |
| Spin-offs, mergers, worthless removals and capital-gains distributions weren't modeled | `actions` (245 spin-offs, 5,576 mergers, 501 worthless removals, 419 capital-gains distributions) | Spin-offs and capital gains are factors in `prices_adjusted.close_tr`; terminal events give `delisting_returns`. |
| Pre-2023 Alpaca closes are sometimes the last extended-hours trade, and volume is 2–17% higher than consolidated | `prices` before 2023 | Don't model closing-auction fills on pre-2023 closes for names with heavy after-hours trading (SPY, QQQ, mega caps) without allowing for slippage. |
| Bad print: 205,052 option bars on Saturday 2024-06-01 (closes mostly 9–10) | `option_bars` | Deleted 2026-11-08. The non-session check catches a repeat. |
| No option bars for session 2024-02-02 (all roots) | `option_bars`, `iv_daily` | Alpaca's /v1beta1/options/bars returns nothing for that day at 1Day, 1Hour or 1Min, though /trades has the day (e.g. SPY240216P00490000: 2,330 trades). Source gap, not a coverage bug: all 24,976 option_bars jobs are done, and the windows include it. iv_daily is also missing 2024-02-02. |
| Partial or missing OPRA option bars on 2024-03-15, 2024-03-18 and 2025-09-10 (audit 2026-12-08) | `option_bars`, `option_volume_daily`, `put_call_opra_daily`, other per-session option gold | 2024-03-15: a partial session, ~44% of the expected volume, the 09:30-~11:00 bars missing (equity OPRA / Cboe venue volume 3.09 vs ~10 around it); 2025-09-10: 476 equity tickers missing (equity ratio 7.48 vs 8.9-9.9); 2024-03-18: 47 tickers missing. Source gaps, not yet refetched ([DATA_GAPS.md](DATA_GAPS.md)): drop or flag these sessions in volume, put/call and unusual-volume series; `opra_to_cboe` in `put_call_opra_daily` shows them. |
| Cboe statistics are Cboe-venue counts, not market-wide | `cboe_options_daily`, `cboe_put_call_daily` | `scope = 'cboe_venue'`: single-stock equity is ~1/8-1/9 of OPRA, SPX ≈ 1:1. INDEX includes ETP options before 2006-11-01 (`definition = 'archive_index_incl_etp'`). For all-exchange counts use `put_call_opra_daily` (2024-02 on). |
| Option contracts change symbol on a split | `option_bars` (old symbols stop the session before ex_date; some are reused afterwards for different contracts) | `option_split_successors` maps each pre-split contract to its successor (section 7.7). |
| Cboe overnight bars dated Sundays and holidays | `option_bars` for SPX, SPXW, SPXO, XSP, VIX, VIXW (~53k bars) | Real trades from the overnight session of the next trading day. Map them to the next session or filter by `trading_calendar`; `option_bars_clean` merges them into the next session's row (one row per contract and session). |
| Adjusted contracts (roots ending in a digit) | 965 roots, 400k `option_bars` rows | The deliverable isn't 100 shares; exclude them or price them from the contract terms. |
| Survivorship: delisted stocks have no prices | ~18.9k inactive symbols, plus delisted names missing from Alpaca's asset list. 1,087 option roots have no `prices`; some are only name mismatches (`BRKB` is `BRK.B` in `prices`). | Seed prices from every symbol ever seen: option roots, mergers and delistings in `actions`, SEC tickers. Alpaca still serves their bars. |
| Placeholder bars for halted, delisted or dormant symbols: volume 0, OHLC = the last close, for up to 2,142 sessions | bronze `prices` (3,377 runs of 20+ on 1,697 symbols, 482k bars, 2026-12-07); before the fix they made fake flat years and fake jumps in `prices_adjusted` (CORZ +4,481% on 2024-01-24) and glued reused tickers into one `ticker_segments` segment (DOW, SE, ADT, DNB) | Left out of `silver.prices` (rule `placeholder_run`, section 2); `return_tr` does not chain across a gap of more than 60 days. Bronze keeps them. |
| Prices are keyed by current ticker | `prices` (e.g. `FB` carries META's history to 2022-06-08, then another security) | `ticker_segments` (section 8) cuts a symbol's bars into per-issuer segments (`reused`, `issuer_key`), and `cik_lineage` (section 7.7) links issuers whose CIK changed. Join through them; `security_master` alone gives the whole symbol today's CIK. |
| Index options need index levels | SPX, XSP, VIX, NDX, RUT options | `index_prices` (Yahoo, 2000 on, section 7.5) has SPX, NDX, RUT, DJI, OEX and the VIX family; XSP is SPX / 10. Read `lake.silver.index_prices` or `market_regime_daily`. |
| News after ~09:15 ET partly missing for 2026-11-08..11-27 | `news`, `news_mentions_daily` | The morning run marked each day covered when it ran, before `coverage.COVER_FINAL`. Partly refetched: on 2026-12-02 the weekday median after 10:00 ET for those days was 656 articles, against 1,097 in October. To finish, trim those `news:v1` ledger rows (end at the last final session at `completed_at`), then `seed news --start 2026-11-08`. Count per day before trusting news-based signals in that window. |
| `fiscal_year`/`fiscal_period` describe the filing | `financial_facts` | Use `period_start`/`period_end` plus the earliest `filed_date`. |
| Duplicate dividend events under two ids | 659 groups in bronze `dividend_events` and `silver.events_alpaca` | Collapsed into one event in `corporate_events` and `dividends_clean` (`source_events` = 2). Deduplicate on (symbol, ex_date, amount) if you read bronze. |
| Re-observed earnings rows | `earnings_events` (~750) | Take the latest `observed_at` per (symbol, expected_earnings_date). |
| Placeholder or wrong source dates | `sec_filings` (9 rows on 1980-01-02), `insider_transactions` (148 rows before 1990, some with years like 0012; 67 more than a month ahead), `dividend_events` (YOKEY ex-date 3026-03-31) | Impossible dates (insider dates before 1900 or more than a month out; event ex-dates more than a year out) are left out of silver and counted in `silver.quarantine`. Possible but odd ones (SEC's 1980-01-02, insider dates before 1990, dividend ex-dates more than 2 years out) stay in silver with a flag; exclude them in analyses. |
| Cash amounts that can't be right | `dividend_events` (up to ~200k a share) | Flagged in `corporate_events` (`outlier`, not applied) when ≥ the price, > $1,000 or > 50% of the price for an ordinary dividend; `dividend_ge_price` / `dividend_outlier` issues. |
| Only 72 hours of time travel | the whole lake | Maintenance expires snapshots after `--keep-hours 72`. Within that window `AT (VERSION => n)` reads the lake as of snapshot n: roll back a bad gold build, or replay a backtest from its recorded snapshot id. Older than 72 h, export the inputs. `lake rollback` restores one gold table ([`docs/OPERATIONS.md`](OPERATIONS.md)); the next `derive.py` run rebuilds its tables, so fix the cause first. The Postgres catalogs are also backed up daily (Dagster `catalog_backup`, 14 kept), and catalogs plus buckets are copied off-box nightly ([`docs/OPERATIONS.md`](OPERATIONS.md) "Off-box backup"). |

---

## 12. Adding a table, stage or source

1. **Schema**: add `'<table>': ('<key cols>', '''<col> <TYPE>, ...''')` to `lake.TABLES`.
   - Use only the seven types, end with `retrieved_at TIMESTAMPTZ` (or `observed_at` in the key for snapshots), and make
     the key what makes a row unique.
   - Add the date column to `DEPTH`, sort keys to `SORTED_BY` if lookups filter by an id (bare column names, ascending),
     and `PARTITIONED_BY` keys only for a big table loaded by month.
   - Both go into the table's `CREATE TABLE` on the next `Lake()` start, so set them before the first load: a partition
     change later applies to new files only.
2. **Handler**: `h_<stage>(payload, job_key, lake, now)` in `stock_lake/ingest/sources/<source>.py`, re-exported from
   `collectors.py` (which registers it in `HANDLERS`).
   - Archive raw pages with `archive()`, build tuples in column order, and call `lake.load` once (with `append=True`
     only if the keys are new by construction).
   - Register it in `HANDLERS`.
3. **Wiring**: add the stage to `pipeline.STAGE_IDS` (what ids it takes) and to exactly one `pipeline.SOURCES` group
   (never two groups writing one table).
   - Add it to `BATCHABLE` if it takes id lists, and to `coverage.WINDOWED` if it's date-windowed (plus `FINAL_ONLY` if
     it returns daily bars, or `COVER_FINAL` if a partial day is worth loading but must be fetched again once final).
4. **Scheduling**: add its seed and a worker limited to its stages to the job for its cadence (`morning` daily,
   `nightly_minute_bars` minute data, `weekly` slow-moving reference data; a windowed seed needs `--start`, or it scans
   back to 1970).
   - Add it in both `stock_lake/orchestration/markets.py` (the Dagster `Plan`) and the matching `scripts/<job>.sh`
     (`tests/orchestration/test_markets_jobs.py` fails when they drift), and to `scripts/backfill.py` `SEEDS`/`STAGES`
     for a full history load.
   - Then add it to the Stages table in [`docs/OPERATIONS.md`](OPERATIONS.md) and to "Who runs what" (section 3).
   - A stage no script seeds goes stale silently, so give each scheduled table a `contracts.FRESHNESS` entry
     (section 10.3): `check_data.py --quick` then errors when it stops refreshing.
5. **Contract and checks**: add at least the date-bounds and value-sanity rules for the new table to `contracts.RULES`
   (`reject` for impossible values, `flag` for odd ones) and its symbol/CIK normalizers to `contracts.NORMALIZE`.
   - The `lake.silver.<table>` view and the `check_data.py` checks follow from them. A cross-table check goes in
     `contracts.LAKE_CHECKS`.
   - A derived (gold) table goes in `contracts.DERIVED_TABLES` instead, so it gets no silver view; it is written through
     `gold_build.replace()` (`resolve_events.rebuild()` for a full replace; an incremental table is a `BUILDERS` entry
     in its module, section 7.7), with SQL fragments from `sqlparts.py`.
   - For a new source, follow the checklist in section 2: the rules, adapter and tests exist before the first load.
6. **Docs**: add a `## <table>` block with a table comment and a `- column: comment` line for every column to the right
   `stock_lake/core/table_docs/NN_<group>.md` (format in `lake_docs.py`'s docstring).
   - `stock_lake/domain.py` asserts every table is documented at import, and these comments are what AI clients read
     through the MCP server.
   - Then add the table to section 7 of this file, its source to section 6, and any limits to `CLAUDE.md`. The
     dashboard's `SOURCE_OF`/`STAGE_TABLES` in `duckpond.py` need the new names too.
   - A new view goes in `lake_views.py` with `doc`, `columns`, `sql` and, if it reads a table that a script fills,
     `requires` (section 8). It reads `lake.silver.*` or gold, never bronze.
   - New tables are created by the next writable `Lake()`; the views and comments go live only with the next
     `lake deploy` after the merge (section 8).
7. Verify by running one real job (`lake seed <stage> --ids X && lake worker --stages <stage> --max-jobs 1`) and
   querying `lake.silver.<table>`. Unit tests are for load-path logic, contract rules and adapters.

---

## 13. The web domain

A second, independent domain on the same `lakekit` machinery: activity events that personal apps push to us, kept in
their own catalog (alias `web`, Postgres database `web_lake`, bucket `web-lake`, env prefix `WEB_`; provisioned by
`deploy/provision_domain.sh web`).

- Nothing in `web_lake/` imports `stock_lake`; `stock_lake/domain.py` lists it in `DOMAINS`, so
  `lake deploy --domain web` and `lake maintain --domain web` find it.
- Running it (keys, the collector service, the Dagster jobs, smoke test): [`docs/OPERATIONS.md`](OPERATIONS.md) "Web
  domain (app events)".
- The picture: [`docs/ARCHITECTURE.md`](ARCHITECTURE.md).

```text
app ──POST /v1/events (bearer key per app)──▶ web_collector (:8780)
        ──▶ Postgres buffer ingest.events_buffer (db web_ingest)
        ──▶ web_lake.loader (Dagster load_web_events, every 10 min, pool web_gold)
        ──▶ web.bronze.events ──▶ web.silver.events / web.silver.quarantine (views)
        ──▶ web.gold.sessions, web.gold.daily_active (incremental, watermark loaded_at)
```

| Layer | Table | Key | What it holds |
|---|---|---|---|
| Buffer (not the lake) | `ingest.events_buffer` | `event_id` (unique) | What the collector accepted, until the loader moves it. The collector validates shape only (name and keys ≤ 200 chars, payload ≤ 32 KB of JSON) and hashes the per-app keys (`COLLECTOR_KEYS`, made by `python -m web_collector.keys new APP`). |
| Bronze | `web.bronze.events` | `event_id` | `event_id, app, received_at, occurred_at, user_key, session_key, name, payload` (JSON as text), `loaded_at`. As received; a re-sent `event_id` replaces its row. |
| Silver | `web.silver.events` (view) | `event_id` | `app` lower-cased and trimmed, `name` trimmed, empty `user_key`/`session_key` → NULL, payload cast to JSON, one row per `event_id`. Reject rules (`web_lake/silver.py`): `missing_app`, `missing_name`, `missing_received_at`, `invalid_payload`, `occurred_in_future` (client clock more than a day past `received_at`); rejected rows are in `web.silver.quarantine`. |
| Gold | `web.gold.sessions` | `app, session_key` | Span (`started_at`, `ended_at`, `duration_seconds`), `events`, `entry_name`, `exit_name`, the last non-NULL `user_key`. Events without a session are left out. |
| Gold | `web.gold.daily_active` | `activity_date, app` | Distinct users and sessions, and events per UTC date. |
| Release log | `web.main.lake_releases` | | As `lake.lake_releases` (section 8). |

Rules, the same as the markets domain where they apply:

- **Event time** is `coalesce(occurred_at, received_at)`, in UTC; `activity_date` is its UTC date.
- **Loader:** reads the buffer up to the `max(id)` seen at start, in id order and batches, upserts each batch into
  bronze through `lake.load` with one `loaded_at`, and deletes exactly those ids from the buffer only after the DuckLake
  commit, so a crash in between reloads them as a no-op.
- **Gold watermark is arrival in the lake** (`loaded_at`), never the client's event time and not `received_at` (an event
  can sit in the buffer).
  - Each row stores `max_loaded_at`; a run recomputes, from all their events, every key with an event loaded after
    `max(max_loaded_at) − 1 hour`, and swaps them in one transaction (`gold_build.replace()`).
  - `--full`, an empty table or a new `LOGIC_VERSION` rebuilds; a builder writes nothing while `silver.events` is empty.
  - Known limit: an event re-sent with another `session_key` or date stays counted under its old key until `--full`.
- **Maintenance:** Dagster `maintain_web` (hourly at :45) runs `maintain_lake.py --domain web`.
- **Docs:** `web_lake/table_docs/*.md`, same format as the markets tables.
