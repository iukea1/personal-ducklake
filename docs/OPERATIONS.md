# Operations reference

Every command, stage, scheduled job and operating procedure that the short [README](../README.md) leaves out.

**Read this when** you need a command, a stage, a scheduled job's time, steps, log or fallback, maintenance flags,
backups and restore, the web domain's operation or the shared-lake setup.

**Update this when** you add or change a command, stage, scheduled job, maintenance flag, backup or the shared-lake
setup. It is the home for those. Elsewhere:

- how the parts fit: [ARCHITECTURE.md](ARCHITECTURE.md);
- the Dagster stack itself (services, ports, release, secrets), its runbook: [deploy/README.md](../deploy/README.md);
- failure signatures: [DEBUGGING.md](DEBUGGING.md).

**Contents**

- [All commands](#all-commands)
- [Stages](#stages)
- [Per-source workers](#per-source-workers)
- [Scheduled jobs](#scheduled-jobs)
- [Dagster](#dagster)
- [Maintenance](#maintenance)
- [Catalog backups and restore](#catalog-backups-and-restore)
- [Off-box backup](#off-box-backup)
- [Web domain (app events)](#web-domain-app-events)
- [Shared lake: Postgres catalog + S3 storage (optional)](#shared-lake-postgres-catalog--s3-storage-optional)

How commands are shown:

- One-shot commands: `lake <command> ...` (`lake` with no arguments lists them; before `uv sync` installs it, use
  `.venv/bin/python -m stock_lake.cli`).
- Workers: `python pipeline.py worker ...`. Long-running command lines must stay as they are, because pgrep/pkill
  patterns (`status.py`, `ship.sh sync-main`, the `maintain_loop.sh` fallback's guard) match them.
- `lake worker`, `lake backfill` and `lake dashboard` exec exactly those lines (same pid), so they are safe too.

## All commands

```bash
# Universe and identifiers
lake seed identities   # Alpaca assets -> securities + security_identity
lake seed sec_tickers   # SEC ticker -> CIK map
python pipeline.py worker

# SEC (sec_filings must finish before insider_filings for the same CIK)
lake seed sec_filings --from-lake --limit 100
lake seed sec_financials --from-lake --limit 100
python pipeline.py worker --max-jobs 250
lake seed insider_filings --from-lake --limit 100 --start 2020-01-01

# Market-wide history
lake seed actions --start 2015-01-01   # all corporate actions + dividend_events
lake seed treasury --start 1990-01-01
lake seed index_prices   # VIX, VIX3M, VIX6M, VIX1Y, VVIX, VIX9D, SPX, NDX, RUT, SKEW, DJI, OEX, MOVE from 2000
lake macro   # FOMC/CPI/NFP dates from overrides/macro_events.csv
lake dolthub --symbol SPY [--from 2020-01-01] [--to 2024-06-30] [--reload] [--dry-run]   # DoltHub post-no-preference/options chains -> dolthub_option_chain, one date per request (~1/s), per month delete + append (idempotent, finished months skipped); by hand, no schedule (ETL.md 7.3, DEBUGGING.md §28)
lake optionsdx --dir /home/you/data/optionsdx/extracted [--months 202003,202206] [--dry-run]   # OptionsDX SPX EOD quote files -> optionsdx_spx_eod, per month delete + append (idempotent); static history, no schedule (ETL.md 7.3, DEBUGGING.md §27)

# Derived (gold): the Dagster morning job runs these daily
lake derive   # issuer links, CIK lineage, corporate events, EPS, shares, quarantine summary, data issues
lake derive --only cik_lineage [--gold-full]   # just the CIK lineage step
lake derive --only option_intraday_daily,stock_bars_1h [--gold-full]   # minute summaries alone (first build ~15-30 min)
lake iv   # 30-day ATM IV, every optionable underlying (--days 5 for daily)
lake gold [--full] [--dry-run]   # incremental gold alone (derive.py runs it): insider/analyst/news, breadth, skew, correlation, option volume, minute summaries
lake rollback --table T --list | --to-snapshot N | --to-time ISO [--apply]   # undo a bad gold build from a snapshot (last 72 h); dry run unless --apply

# Per symbol
lake seed prices --from-lake --start 2016-01-01
lake seed earnings --from-lake
lake seed profiles --from-lake
lake seed option_bars --contracts contracts.txt --start 2024-02-01
lake seed option_bars --from-lake --limit 10000000 --batch 10000 --start 2026-11-07   # live contracts (open-interest snapshots); the morning job does this daily
lake seed option_snapshots --symbols AAPL --expiration 2026-11-20   # run 15:00–16:59 ET: 16 strikes near spot
lake seed option_snapshots --symbols SPY,SPX,SPXW --dte 0-60 --strike-range 0.75,1.05   # chains: every expiry 0-60 DTE, strikes 75-105% of spot

python pipeline.py worker --max-jobs 25     # restartable; --loop keeps polling, --stages sec limits it to one source
lake status   # jobs and rows per stage
lake coverage   # covered date windows
lake depth --symbol KO   # earliest/latest date per table

# Occasional
lake seed sec_entities [--as-of D]   # SEC names, former names, tickers per CIK (48 parts)
lake seed asset_lookup --from-lake --limit 100000 --batch 50   # Alpaca /v2/assets for unlisted priced symbols
lake seed-delisted [--dry-run]   # queue prices for unpriced security_master symbols (survivorship)
lake seed-options   # Alpaca contract list -> batched option_bars jobs
lake seed-minute [--stage options|stocks] [--start D --end D] [--dry-run]   # monthly 1-minute bar jobs from the daily tables
lake migrate --check   # stored column types vs lake.TABLES (stop workers before a migration)
lake deploy [--domain NAME] [--dry-run]   # make this checkout a catalog's release (default markets = lake): sync views + table/column comments, log it in its lake_releases
lake maintain [--domain NAME] [--small-only MB] [--keep-hours H] [--dry-run]   # compact/expire/clean one catalog (default markets); ssh du + SeaweedFS vacuum only on a markets full pass
# read-only: former large caps delisted with no terminal value (add overrides/corporate_events.csv lines)
#   scripts/missing_terminal_values.sql through the stock-lake MCP server or a read-only DuckDB CLI
# Duck Pond /catalog (http://localhost:8765/catalog): every table and view by domain and layer; detail pages give columns, view SQL, freshness, an example query, a Dagster link (DAGSTER_UI_URL) and 20 sample rows (sandboxed, 10 s cap)
python -m stock_lake.sqlui [--check]   # SQL editor (DuckDB UI, read-only, lake + web) on :4213; runs as sql-ui in lake-orch (deploy/README.md "SQL editor")
python -m stock_lake.portal [--once]   # front door :8700 (links + up/down badges + facts) and python -m stock_lake.notebooks (marimo :2718, read-only lake_ro creds): portal + notebooks in lake-orch, WORKSPACE=1 (deploy/README.md "Workspace")

# Scheduled jobs, run now by hand (fallback; normally Launchpad in the Dagster UI, see "Scheduled jobs")
FORCE=1 scripts/morning.sh
FORCE=1 scripts/option_snapshots.sh   # 15:00-16:59 ET only
FORCE=1 scripts/nightly.sh
FORCE=1 nohup scripts/weekly.sh >> data/logs/weekly.log 2>&1 &   # ~15-20 h, capped at 48 h
```

`--ids`, `--symbols` and `--ciks` are the same flag. CIKs are zero-padded automatically.

### Releases (lake deploy)

On the shared lake, views and table/column comments change only through `lake deploy` (ship.sh
`sync-main` runs it after the pointer move).

- A writer (worker, derive, maintenance) syncs them only when its `lake.release_hash()` (a hash of every view spec
  and doc) equals the newest `lake_releases` row; otherwise it leaves them alone and prints
  `lake: N views differ from the deployed release; run \`lake deploy\``.
- On the released code, derive still releases views the `requires` guard held back.
- A local (SQLite) lake syncs on every writable start.
- `lake deploy --dry-run` prints both hashes and the differing counts, read-only.
- `LAKE_RELEASE` sets the recorded git_sha (container images); otherwise it is the checkout's HEAD, `-dirty` with
  uncommitted `stock_lake/core/` edits.

### Windowed and snapshot stages

**Windowed stages** (`prices`, `option_bars`, `option_bars_1m`, `stock_bars_1m`, `actions`, `treasury`,
`index_prices`, `news`, `insider_filings`, `cboe_options`) only enqueue windows not already covered, so re-running a seed is safe.

- Coverage means the API scan succeeded, not that every session has data. Failed jobs never record coverage.
- A day is covered only once it is final (today after 20:15 ET, else yesterday): daily and minute bars aren't
  requested before that; `news`, `actions` and `treasury` fetch today's partial data and the next run fetches that
  day again.
- A seed scans for gaps back to `--start` (default 1970; floors only for option bars, minute bars, news and
  index_prices), so pass `--start` to `actions` and `treasury`.

**Snapshot stages** (everything else) use a date in the job key, so they run at most once per day per id. The SEC
bulk stages key on the zip date (`--as-of`), `insider_bulk` on the quarterly file, so a re-seed only adds new files.
`--reload` (bulk stages only) adds a `:reload-<today>` suffix to the keys, so files whose jobs already ran load again
from `data/cache` (no new download): the way to backfill a table a bulk stage gained (see "SEC 8-K items and insider
owners backfill" below).

## Stages

| Stage | Source | Writes | Refreshed by |
|---|---|---|---|
| `identities` | Alpaca assets (active + inactive) | `securities`, `security_identity`, `security_identifier_history` | weekly |
| `asset_lookup` | Alpaca `/v2/assets/{symbol}` for priced symbols missing from both asset lists | `securities` | weekly |
| `sec_tickers` | SEC company_tickers.json | `issuer_ticker_map` | weekly |
| `sec_entities` | SEC nightly submissions.zip (48 parts) | `sec_entities` | weekly |
| `sec_bulk_filings` | SEC nightly submissions.zip, all history shards (96 parts) | `sec_filings`, `sec_filing_items` | weekly |
| `sec_bulk_financials` | SEC nightly companyfacts.zip (48 parts) | `financial_facts` | weekly |
| `insider_bulk` | SEC quarterly Form 345 data sets (one job per file) | `insider_transactions`, `insider_owners` | weekly (new files) |
| `sec_filings` | SEC submissions + all history shards, per CIK | `sec_filings`, `sec_filing_items` | by hand |
| `sec_financials` | SEC XBRL company facts, per CIK | `financial_facts` | by hand |
| `insider_filings` | Form 4/5 XML for filings in `lake.sec_filings`, per CIK | `insider_transactions`, `insider_owners` | by hand |
| `actions` | Alpaca corporate actions (all types) | `actions`, `dividend_events` | morning |
| `treasury` | Treasury par yield XML | `treasury_yields` | morning |
| `index_prices` | yfinance `Ticker.history` for 11 indices (^VIX, ^VIX6M, ^GSPC, ^DJI, ^OEX, ...) and Cboe's VIX1Y CSV, 2000 onward | `index_prices` | morning |
| `sp500` | Wikipedia S&P 500 list and change history (2 requests); `derive.py` walks it into gold `sp500_membership` (point-in-time members; thin before ~2010) | `sp500_constituents`, `sp500_changes` | weekly |
| `ff_factors` | Ken French's daily Fama-French zips (5 factors 2x3 from 1963-07-01, momentum from 1926-11-03; 2 requests, the whole history reloaded each run); gold view `factor_returns_daily` | `factor_returns` | weekly |
| `calendar` | Alpaca trading calendar | `trading_calendar` | morning |
| `cboe_options` | Cboe daily market-statistics JSON (volume, open interest, put/call per product), one request per session, 2019-10-07+ | `cboe_options_daily` | morning |
| `cboe_pc_archive` | Cboe put/call CSV archives (9 files: total, index, equity, ETP, VIX, SPX), 2003-10-17..2019-10-04 | `cboe_options_daily` | by hand, once |
| `option_contracts` | Alpaca active option contracts: open interest, prior close | `option_contract_observations` | morning |
| `prices` | Alpaca daily bars | `prices` | morning |
| `option_bars` | Alpaca historical option bars (2024-02+) | `option_bars` | morning |
| `news` | Alpaca news headlines | `news` | morning (weekly fills missed days) |
| `option_bars_1m`, `stock_bars_1m` | Alpaca 1-minute bars: options (OPRA trades, 2024-01-18+) and stocks (SIP, raw, regular hours only, 2024+); queued by `scripts/seed_minute_bars.py` | `option_bars_1m`, `stock_bars_1m` | nightly |
| `option_snapshots` | Alpaca snapshots + contract metadata | `options_eod`, `option_contract_observations` | option_snapshots |
| `earnings` | yfinance (best effort) | `earnings_events` | weekly |
| `profiles` | yfinance | `profiles` | weekly |
| `dividends` | yfinance `Ticker.actions` (dividends, splits, capital gains) | `yahoo_actions`, `dividends` | weekly |
| `analysts` | yfinance rating changes, consensus, holders (equities only) | `analyst_rating_changes`, `analyst_consensus`, `top_holders`, `holder_breakdown` | weekly |
| `fund_profiles` | yfinance fund fees (ETFs and mutual funds only) | `fund_profiles` | weekly |

### Cboe market statistics backfill

`cboe_options_daily` (Cboe's published volume, open interest and put/call ratios per product) is refreshed by the
morning job for the previous session. Its history is two hand-run loads, from the main checkout on the released code
(source group `cboe`, so the worker never contends with another source):

```bash
lake seed cboe_pc_archive                       # 1 job: 9 CSV files (~25k rows, 2003-10-17..2019-10-04), ~15 s
lake seed cboe_options --start 2019-10-07       # ~85 jobs of 31 days: one request per session, ~1,800 requests
nohup lake worker --stages cboe_options,cboe_pc_archive --max-jobs 0 > data/logs/cboe_backfill.log 2>&1 &
```

The JSON backfill sends about one request a second (`CBOE_PAUSE`) plus latency: ~1,800 sessions in ~40-50 minutes,
~95k rows. Re-running a seed only queues uncovered windows. A session with no file (a 403) more than 5 days back is
logged (`no daily file for N day(s)`) and skipped. The gold view `cboe_put_call_daily` is held (`requires`) until the
table has rows; the next writer start on the released code (`lake deploy`, or the next `derive.py`) creates it.
Check: `SELECT product, source, count(*), min(trade_date), max(trade_date) FROM lake.cboe_put_call_daily WHERE product
IN ('SPX', 'INDEX') GROUP BY ALL` (docs/DEBUGGING.md section 30).

### SEC 8-K items and insider owners backfill

`sec_filing_items` (8-K item codes) and `insider_owners` (insider roles, 10b5-1) come from files the SEC stages
already download, so their history is a re-parse of the cached zips, with no SEC request beyond the one Form 345
page read by the seed. Run from the main checkout once the code is merged and released, outside a scheduled job:

```bash
# insider_owners: every cached quarter 2006q1.. (~4.87M owner rows; re-loads insider_transactions unchanged)
lake seed insider_bulk --start 2006-01-01 --reload
lake worker --stages insider_bulk --max-jobs 0                  # 83 jobs, ~1-2 min each
# sec_filing_items: the newest cached submissions zip (~2.6M rows; re-loads sec_filings, ~27.5M rows)
lake seed sec_bulk_filings --as-of "$(ls data/cache/sec/submissions-*.zip | tail -1 | grep -o '[0-9-]*\.zip' | cut -c1-10)" --reload
lake worker --stages sec_bulk_filings --max-jobs 0              # 96 jobs
lake derive --only insider_activity                             # not needed: insider_activity_roles reads owners live
```

The weekly run fills `sec_filing_items` on its own (it reloads every CIK from a fresh submissions.zip each Saturday);
`insider_bulk` there only adds new quarters, so `insider_owners` history needs the `--reload` run above.

## Per-source workers

Run one worker per data source so a slow source doesn't hold up the others:

```bash
python pipeline.py worker --stages alpaca   --loop &
python pipeline.py worker --stages sec      --loop &   # keep SEC to one worker (rate limit)
python pipeline.py worker --stages treasury,yfinance --loop &
```

| Source | Stages | Tables written |
|---|---|---|
| `alpaca` | identities, asset_lookup, actions, prices, option_bars, option_snapshots, option_contracts, calendar, news, option_bars_1m, stock_bars_1m | securities, security_identity, security_identifier_history, actions, dividend_events, prices, option_bars, options_eod, option_contract_observations, trading_calendar, news, option_bars_1m, stock_bars_1m |
| `sec` | sec_tickers, sec_filings, sec_financials, insider_filings, sec_bulk_financials, sec_bulk_filings, sec_entities, insider_bulk | issuer_ticker_map, sec_filings, sec_filing_items, sec_entities, financial_facts, insider_transactions, insider_owners |
| `treasury` | treasury | treasury_yields |
| `yfinance` | profiles, dividends, earnings, analysts, index_prices, fund_profiles | profiles, yahoo_actions, dividends, earnings_events, analyst_rating_changes, analyst_consensus, top_holders, holder_breakdown, index_prices, fund_profiles |

- No two sources write the same table, so parallel source workers don't conflict.
- `--stages` also takes single stage names (`--stages prices,earnings`).
- Commit conflicts on the same table are retried, but one worker per source is the intended setup.
- Alpaca's 200 requests a minute are shared by every Alpaca worker (`collectors.pace()`), so more Alpaca workers
  don't add throughput.
- Parallel workers work best with the Postgres catalog; with a local SQLite catalog, writes are serialized.

**Stopping minute workers.** Create `<DATA_DIR>/stop_minute_bars` (default `data/stop_minute_bars`) and no worker
claims `option_bars_1m` or `stock_bars_1m` while it exists, the same effect as the 08:50-09:40 / 15:20-17:05 ET
blackout.

- A worker with only those stages exits when not looping, and every worker prints `minute bars stopped by <path>`
  once.
- Delete the file to resume. Jobs already running finish.
- The Dagster job `lake_size_guard` writes this file (first line `created-by: lake_size_guard`) while the lake is
  over 150 GB and removes only its own file once back under; a file you create by hand stays until you delete it.

**Several containers on one `data/`.** All state under `data/` honours env `DATA_DIR` (relative values resolve
against the cwd).

- Names that used to carry only a PID are collision-safe: cooldown temp files come from `mkstemp`, API logs are
  `data/apilog/<hostname>-<pid>-<YYYYmmddHH>.jsonl` (readers also accept the old `<pid>-<hour>.jsonl`).
- `backfill.py` skips its stale `data/duckdb_tmp/<pid>` cleanup when `DUCKDB_TEMP_DIR` is set.

The scheduled jobs run workers limited to the stages they seeded and without `--loop`, so each exits when its jobs
are done (`weekly` reruns a worker while its stages still have deferred jobs).

## Scheduled jobs

Every scheduled job runs on Dagster (since 2026-12-04, when `morning` moved last); the crontab has no active
lines. Schedules run in America/New_York.

![Dagster schedules](screenshots/dagster-schedules.png)

![One morning run, step by step](screenshots/dagster-morning-run.png)

- Markets jobs (location `markets`, `stock_lake/orchestration/markets.py`) also exist as shell scripts in
  `scripts/` with the same steps (a drift test keeps them equal). The scripts are now only the by-hand fallback
  ([Cutover and fallback](#cutover-and-fallback-per-job)) and go away in the removal pass (ROADMAP 6d, target
  2026-12-11).
- Maintenance, the size guard, backups and container cleanup are in location `platform`, the web jobs in `web`.

State on 2026-12-05 (every schedule RUNNING; check the live state with
[the commands below](#is-a-job-on-cron-or-on-dagster)):

| Job (script → Dagster job) | When (ET) | Log (`data/logs/`) | Does |
|---|---|---|---|
| `morning.sh` → `morning` | weekdays 09:05, max 90 min | `morning.log` | open interest, calendar, treasury + actions (30 d), daily prices + option bars, news (7 d), index prices, macro events, derive, IV, correlation, greeks, `check_data --quick` |
| `option_snapshots.sh` → `option_snapshots` | weekdays 15:30, max 2 h | `option_snapshots.log` | `options_eod` for `SYMS` (default AAPL,MSFT,KO,NVDA,AMZN,GOOGL,META,TSLA) at the nearest expiration, plus the `CHAIN_SYMS` chains (default SPY,SPX,SPXW: 0-60 DTE, strikes 75-105% of spot) |
| `nightly.sh` → `nightly_minute_bars` | weekdays 21:05, max 14 h | `nightly.log` | minute-bar seeds from the 1st of last month, minute worker until the 08:50 blackout, minute gold |
| `weekly.sh` → `weekly` | Saturday 06:05, max 48 h | `weekly.log` | universe, sp500, ff_factors, SEC bulk, insider bulk, Yahoo stages, missed news; three parallel drains; derive, `check_data --quick` |
| (none) → `backfill` | Launchpad only | `worker-<pool>-<n>.log` | `backfill.py`'s seeds and per-pool workers until drained, no maintenance |
| (none) → `markets_asset_checks` | weekdays 09:50 and 22:15 | Dagster UI | read-only asset checks: `contracts.FRESHNESS_CHECKS` and `LAKE_CHECKS`, silver views bind, no open error `data_issues` (the SQL of `check_data --quick`) |
| `maintain_loop.sh` → `maintain_small` / `maintain_full` | :20 :35 :50 / :05 | `maintain_loop.log` | [Maintenance](#maintenance) (`maintain_loop.sh` is the stopped fallback) |
| → `lake_size_guard` | :10 :25 :40 :55 | `maintain_loop.log` | 150 GB cap, [Maintenance](#maintenance) |
| → `catalog_backup` | 02:30 | Dagster UI | [Catalog backups and restore](#catalog-backups-and-restore) |
| → `prune_run_containers` | :17 | Dagster UI | exited run containers > 24 h, dangling lake images |
| → `load_web_events`, `maintain_web`, `web_asset_checks` | every 10 min; :45; :25 | `web.log`, `maintain_web.log` | [Web domain](#web-domain-app-events) |

Not Dagster: the off-box backup runs on a separate machine from its own timer ([Off-box
backup](#off-box-backup)).

Nothing else is scheduled: a stage none of these seed refreshes only when you run it (or `backfill.py`). A newly
scheduled table needs a `contracts.FRESHNESS` entry
([`docs/ETL.md` §10.3](ETL.md#103-after-load-scriptscheck_datapy)).

The crontab (this box) keeps each moved job's line commented, with the date, as the fallback.

- Earlier versions are in `data/logs/crontab.before-*-2026120{2,3}`.
- The cron lines were listed at both UTC offsets (EDT/EST) because each script exits unless it's the right ET hour;
  `nightly.sh`'s line fires Tuesday to Saturday UTC (21:05 ET is 01:05/02:05 UTC the next day).

Run a job now by hand: Launchpad in the Dagster UI, or `FORCE=1 scripts/<job>.sh` (`weekly.sh` takes 15-20 h:
`FORCE=1 nohup scripts/weekly.sh >> data/logs/weekly.log 2>&1 &`). Never both, and not while its scheduled run is
going.

### Job steps

Both forms run the same steps in the same order. A hard step fails the job (Dagster: the run); a soft one logs
`== <ts> <step> exit N` and the job goes on. Both append to the same log with the same header and end markers, so
duckpond's cron card and `status.py` read cron and Dagster runs alike. A Dagster run stopped by `max_runtime` or
by hand fails (`weekly` then logs `weekly run stopped`). Steps marked (gold) hold pool `gold_writer`.

**morning**:

1. Seed `option_contracts`, `calendar`; worker for them (the only hard steps: open interest has no history, a missed
   day is lost).
2. Seed `cboe_options` (`--start` 10 days back), worker (soft; Cboe's statistics for the previous session).
3. Seed `treasury`, `actions` (`--start` 30 days back), worker.
4. Seed `prices`, `option_bars` (`--from-lake`, 10 days back), worker (`--threads 4`).
5. Seed `news` (7 days), worker.
6. Seed `index_prices`, worker.
7. `load_macro_events.py`.
8. `derive.py` (gold).
9. `build_iv_daily.py --days 5` (gold).
10. `build_gold.py --tables implied_correlation_daily` (gold).
11. `build_gold.py --tables option_greeks_daily` (gold).
12. `check_data.py --quick`.

**option_snapshots** (works only 15:00-16:59 ET on a session; indicative feed). Hard except step 3. Dagster takes
`SYMS` from the env or the run tag `lake/syms`, `CHAIN_SYMS` from the env.

1. Seed `prices` for `SYMS` (10 days).
2. Seed `option_snapshots` for `SYMS` at the expiration (16 strikes near spot).
3. Seed `option_snapshots` chains for `CHAIN_SYMS` (default SPY,SPX,SPXW): `--dte 0-60 --strike-range 0.75,1.05`
   (soft: a failure never costs the stock snapshots). Spot is the previous close from `prices` (SPY) or
   `index_prices` (SPX, refreshed by `morning`); a close over 7 days old fails the chain job. ~15k rows and ~25
   Alpaca requests a day (2026-12-04 chain: SPY 3,790, SPX 1,400, SPXW 10,362 contracts).
4. Worker.

Follow-up (not done): run at 16:20 ET instead of 15:30. Alpaca's indicative quotes stop at 16:00 for SPX/SPXW and
equity options and at 16:15 for SPY and stay in place after, so a 16:20 run stores closing quotes (as OptionsDX's
16:00 history) but leaves 39 min before the handler's 16:59 cutoff; it needs the script's hour check, the Dagster
cron, `duckpond_health` and the quiet-window times changed together.

**nightly_minute_bars**:

1. `seed_minute_bars.py --stage both --start <1st of last month>`.
2. Minute worker (`--threads 10`; exits at the 08:50 ET blackout or on `data/stop_minute_bars`).
3. `derive.py --only option_intraday_daily,stock_bars_1h` (gold).

**weekly**:

1. Seed `identities`, `sec_tickers`, worker.
2. Seed `sp500`, worker. Seed `ff_factors`, worker (soft; Ken French's daily factors, one job, 2 requests).
3. Seed `sec_bulk_financials`, `sec_bulk_filings`, `sec_entities` (`--as-of` today), `insider_bulk` (from Jan 1 of
   last year), `asset_lookup`, `profiles`, `earnings`, `dividends`, `analysts`, `fund_profiles`
   (`--from-lake --batch 50`), `news` (30 days).
4. Three parallel drains, each a worker rerun until its stages have no jobs left: `asset_lookup,news`,
   `sec,yfinance`, `yfinance`.
5. Prune the SEC bulk cache.
6. `derive.py` (gold; builds `sp500_membership`).
7. `check_data.py --quick`.

**backfill** (Dagster, manual):

- Run config: `workers` (default `alpaca=3,sec=2,yfinance=1`; pools from `backfill.POOLS`), `seed` (default true),
  `duckdb_memory_gb` (total, default 16).
- Workers run without `--loop` and are rerun until their pools' stages drain.
- The host `scripts/backfill.py` (under `nohup`) still works and also runs its own maintenance passes
  (`data/logs/maintain.log`).

## Dagster

The stack (compose project `lake-orch`: webserver, daemon, code servers `markets`, `platform`, `web`, one container
per run) and how to release, roll back, stop, start and toggle schedules: [deploy/README.md](../deploy/README.md).
Overview: [ARCHITECTURE.md "Orchestration"](ARCHITECTURE.md#orchestration).

![Dagster timeline: platform and web jobs through the day](screenshots/dagster-timeline.png)

- UI: http://127.0.0.1:3070 on this box; on the tailnet https://lake-box.example.ts.net:13070.
  Runs, Schedules and Launchpad (run a job by hand) are there.
- Run containers mount `data/` and the repo `.env`, so the scripts' relative command lines, locks and logs work
  as on the host. `docker ps -a --filter label=dagster/run_id` lists them.
- Dagster runs use the image `deploy/release.sh` built, not this checkout: a merged change reaches them only after
  a release. `ship.sh sync-main` still updates this checkout (and runs `lake deploy`) for the cron fallback and host
  processes, and its busy check, `status.py` and duckpond (`stock_lake/ops/dagster_state.py`) see Dagster runs.
- Failure signatures (skipped ticks, queued runs, pools, run monitoring, `max_runtime`, soft steps):
  [`docs/DEBUGGING.md` §25.2](DEBUGGING.md#252-dagster-runs); where each log lives:
  [§0](DEBUGGING.md#processes-and-logs).

### Is a job on cron or on Dagster?

Each markets job must run from exactly one of the two:

```bash
crontab -l | grep -n 'scripts/'        # an uncommented line = that script still runs from cron
W='-w /opt/dagster/dagster_home/workspace.yaml'
docker exec lake-orch-dagster-webserver-1 dagster schedule list $W -l markets    # RUNNING = runs from Dagster
docker exec lake-orch-dagster-webserver-1 dagster schedule list $W -l platform
docker exec lake-orch-dagster-webserver-1 dagster schedule list $W -l web
pgrep -af '^bash scripts/maintain_loop\.sh$'   # should print nothing: maintenance is on Dagster
```

Both on (an uncommented line and a `RUNNING` schedule) means two runs at once on one queue: stop one at once. Both
off means the job doesn't run.

### Cutover and fallback, per job

All cutovers are done: maintenance, guard, backups, prune and the web jobs first, then nightly and option_snapshots
(2026-12-02), weekly (2026-12-02, first run 2026-12-05) and morning (2026-12-03, first run 2026-12-04). The steps
below stay for a fallback and its return to Dagster.

Cutover, in a quiet hour well before the job's start:

1. Check that the cron script isn't running (`pgrep -af 'scripts/<script>\.sh'`) and that the code you want is
   released (`deploy/release.sh` has run since the last merge that touched the job).
2. `crontab -e`: comment out its line with a dated prefix (`# moved to Dagster <schedule> <date>: ...`).
3. `docker exec lake-orch-dagster-webserver-1 dagster schedule start <job>_schedule -w /opt/dagster/dagster_home/workspace.yaml -l markets`.
4. Watch the first run: green in the UI, `lake check --summary` clean, the job's `contracts.FRESHNESS` tables
   advance (`lakecli.py --overview`), duckpond's cron card shows its markers, no leftover run container. For
   `morning`: today's open interest (`option_contract_observations`) is loaded.
5. Keep the commented line and `FORCE=1 scripts/<script>.sh` as the fallback for a week, then delete the line.

Fallback (back to cron):

1. `docker exec lake-orch-dagster-webserver-1 dagster schedule stop <job>_schedule -w /opt/dagster/dagster_home/workspace.yaml -l markets`.
2. If a run of it is still going, terminate it (UI: Runs → Terminate) and wait for its container to exit.
3. Uncomment its crontab line.
4. If today's run was missed or failed: `FORCE=1 nohup scripts/<script>.sh >> data/logs/<script>.log 2>&1 &`.

Maintenance falls back to `maintain_loop.sh`:

1. Stop `maintain_small_15min`, `maintain_full_hourly` and `lake_size_guard_15min` (location `platform`).
2. Start the loop: `nohup scripts/maintain_loop.sh >> data/logs/maintain_loop.log
   2>&1 &`. Its guard `pkill`s the minute worker's command line instead of writing the stop file; remove a
   `data/stop_minute_bars` the Dagster guard left once the lake is back under the cap.

A stopped Dagster stack ([`deploy/README.md` "Stop, start"](../deploy/README.md#stop-start-status-logs)) stops every
schedule, so put live jobs on cron first.

## Maintenance

`scripts/maintain_lake.py` (`lake maintain`) expires snapshots, cleans up retired files, compacts small files and
vacuums SeaweedFS; it is safe while workers run. It takes `data/maintain.lock` (another catalog:
`data/maintain_<domain>.lock`), so passes never overlap.

- **Dagster** (location `platform`): `maintain_small` (`--small-only 8`, at :20 :35 :50) and `maintain_full` (full
  pass at :05, a superset of the small one). Both hold pool `maintenance`, write `data/logs/maintain_loop.log` and
  give DuckDB 3 GB per pass (op config `duckdb_memory_limit`). A pass that finds the lock held (`backfill.py`,
  `ship.sh sync-main`, a manual run) logs it and exits 0; a tick is skipped while a run of the same job (for the
  small pass, either job) is queued or running.
- **Size guard** `lake_size_guard` (:10 :25 :40 :55): `du -sb /srv/seaweedfs` on ci-runners against `CAP_GB` (150).
  Over the cap it writes `data/stop_minute_bars` (first line `created-by: lake_size_guard`), so minute-bar workers
  stop claiming ([Stopping minute workers](#per-source-workers)); back under, it removes its own file, never one
  without that line. A failed `du` fails the run and leaves the file as it was. Its `lake host: N bytes` line goes to
  `maintain_loop.log`.
- **Web catalog**: `maintain_web` (:45) runs `maintain_lake.py --domain web` (lock `data/maintain_web.lock`, log
  `data/logs/maintain_web.log`).
- **`backfill.py`** runs its own passes (full every 60 min, small every 15) into `data/logs/maintain.log`.
- **Fallback**: `scripts/maintain_loop.sh` ([Cutover and fallback](#cutover-and-fallback-per-job)).

Flags:

| Flag | Effect |
|---|---|
| `--keep-hours H` | default 72: snapshots kept for `AT (VERSION => n)` and `lake rollback`; files retired by deletes and rebuilds stay that long. `--keep-hours 0` frees them now. |
| `--max-compacted-files N` | default 200, env `MAINTAIN_MAX_COMPACTED_FILES`, 0 = unlimited: caps the file groups merged per table per call, so compaction memory stays bounded; the next pass continues. |
| `--small-only` | in this pass, `option_bars_1m` and `stock_bars_1m` (each domain's `Domain.tiered_tables`, set in `stock_lake/domain.py`) compact in tiers: files under 1 MiB merge into about 5 MB, 1-10 MiB into 32 MB, 10-64 MiB into 128 MB. Each tier sets a table-scoped `target_file_size` and resets it afterwards, so writers keep the global default; if a pass dies in between, the next one resets it (`ducklake_options('lake')` shows any leftover). |
| `--domain NAME` | (from `stock_lake.domain.DOMAINS`) maintains another catalog under its own alias and lock; the store-wide `du` and SeaweedFS vacuum run only in a markets full pass. |

Parquet layout changes go through `lake.SORTED_BY` / `PARTITIONED_BY` / `LAKE_OPTIONS`; each pass re-applies them.

## Catalog backups and restore

`catalog_backup` (Dagster, 02:30 ET) runs `pg_dump -Fc` of every database in `BACKUP_DBS` into
`/srv/ducklake-backups/daily/<db>-<YYYYmmddTHHMMZ>.dump` on ci-runners (root, mode 600) and keeps 14 of each.

- `BACKUP_DBS` (`stock_lake/orchestration/platform.py`) is collected from every `DomainOps` in
  `lake_dagster/domain_jobs.py`: `ducklake`, `dagster`, `web_lake`, `web_ingest`.
- Each dump is written under a temp name, checked with `pg_restore --list`, then renamed; any failure fails the run.

```bash
ssh ci-runners 'sudo ls -lt /srv/ducklake-backups/daily | head'     # check
# dry run: Launchpad, job catalog_backup, config  ops: {catalog_backup_op: {config: {dry_run: true}}}
```

This job dumps only the catalogs, and a catalog is useless without the Parquet files it points to (and the reverse).
The Parquet files in SeaweedFS (`/srv/seaweedfs` on ci-runners) are copied off the box together with these dumps
every night: see [Off-box backup](#off-box-backup). The full backups taken by
`pg_major_upgrade.sh` are in `/srv/ducklake-backups/<UTC timestamp>/`.

Restore on ci-runners, into a new database first. Before replacing a live one, stop every lake writer and the
Dagster stack (`docker compose -p lake-orch -f deploy/compose.yaml --env-file deploy/.env stop`):

```bash
F=/srv/ducklake-backups/daily/ducklake-20261202T0452Z.dump
sudo docker exec ducklake-postgres-1 psql -U ducklake -d postgres -c 'CREATE DATABASE ducklake_restore'
sudo cat $F | sudo docker exec -i ducklake-postgres-1 pg_restore -U ducklake -d ducklake_restore --no-owner
# check it, then: ALTER DATABASE ducklake RENAME TO ducklake_old; ALTER DATABASE ducklake_restore RENAME TO ducklake
```

The other databases restore the same way with `--role <owner>` (`dagster`, `web`, `web_ingest`), so their tables
stay owned by that role. The dumps hold no roles: `deploy/provision_domain.sh NAME --db-only` recreates a missing
one.

A bad gold build doesn't need a restore: `lake rollback --table T --list`, then `--to-snapshot N` (or `--to-time
ISO`) `--apply`, within the 72 h of kept snapshots.

## Off-box backup

The author copies the catalog dumps and buckets to an encrypted restic repository on a separate machine every night. The scripts and host details are not part of the public repository; any restic, rclone or borg setup that copies the Postgres dumps and the S3 buckets will do.

## Web domain (app events)

A second, separate DuckLake for app events, built on the same `lakekit` core: package `web_lake/`, catalog alias
`web`, Postgres database `web_lake`, bucket `s3://web-lake/`, env prefix `WEB_`. It never shares a catalog or table
with markets.

- Tables and rules: [`docs/ETL.md` §13](ETL.md#13-the-web-domain).
- Failure signatures (collector 503, collector not started, loader, gold):
  [`docs/DEBUGGING.md` §26](DEBUGGING.md#26-web-domain-collector-buffer-loader-web-gold).

Flow: apps `POST` events to the collector → Postgres buffer `web_ingest.ingest.events_buffer` → Dagster job
`load_web_events` → `web.bronze.events` → views `web.silver.*` → incremental gold `web.gold.*`.

**Collector** (`web_collector/`, service `web-collector`, `deploy/compose.collector.yaml`; listens on
`COLLECTOR_BIND`, default 127.0.0.1, port 8780):

- `POST /v1/events` with `Authorization: Bearer <key>`; the app name comes from the key. Body: one event object or
  an array (at most 500 events and 1 MB). Fields: `event_id` (UUID, generated if absent; resending the same id is a
  safe retry), `name` (required, ≤ 200 chars), `occurred_at` (ISO 8601, default now, naive = UTC), `user_key`,
  `session_key` (≤ 200), `payload` (JSON object ≤ 32 KB). Unknown fields are rejected.
- Answers: 202 `{accepted, duplicate, event_ids}`; 400 with per-event errors (nothing stored); 401; 413; 429
  (`COLLECTOR_RATE` 50 req/s per key, burst `COLLECTOR_BURST` 100); 503 with `Retry-After` while Postgres is down.
  `GET /healthz` checks the process, `GET /readyz` the database.
- New app key: `.venv/bin/python -m web_collector.keys new APP` prints the key once and an `app:sha256` entry;
  append the entry to `COLLECTOR_KEYS` (comma-separated) in `deploy/.env` and restart the service
  (`docker compose -p lake-orch -f deploy/compose.collector.yaml --env-file deploy/.env up -d --no-build web-collector`).
- Buffer schema: `web_collector/schema.sql`, applied at start or with `python -m web_collector.migrate`.

```bash
curl -sS -X POST http://127.0.0.1:8780/v1/events -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' -d '{"name":"page_view","payload":{"path":"/"}}'
```

**Loader:** `.venv/bin/python -m web_lake.loader [load|gold|all] [--full]`. `load` moves buffered rows into
`web.bronze.events` (stamping `loaded_at`) and deletes the buffered ids only after the DuckLake commit, so a rerun
never duplicates. Gold (`web.gold.sessions`, `web.gold.daily_active`) is incremental on `loaded_at` with a 1 h
overlap; bump `LOGIC_VERSION` in `web_lake/gold.py` when its SQL changes (forces a full rebuild).

**Dagster** (location `web`, both schedules RUNNING since 2026-12-02):

| Job | Schedule | When (ET) | Does |
|---|---|---|---|
| `load_web_events` | `load_web_events_10min` | every 10 min, max 30 min | buffer → bronze, then gold (pool `web_gold`); log `data/logs/web.log` |
| `maintain_web` | `maintain_web_hourly` | :45, max 1 h | `maintain_lake.py --domain web` (pool `maintenance`); log `data/logs/maintain_web.log` |

**Settings** (names only):

| File | Holds |
|---|---|
| repo `.env` | `WEB_DUCKLAKE_PG`, `WEB_DUCKLAKE_DATA_PATH` (`s3://web-lake/`), `WEB_PGPASSWORD`, `WEB_S3_ACCESS_KEY_ID`, `WEB_S3_SECRET_ACCESS_KEY` (the S3 endpoint falls back to `S3_*`) and `WEB_INGEST_PG` + `WEB_INGEST_PGPASSWORD` for the loader |
| `deploy/.env` | `COLLECTOR_KEYS`, `COLLECTOR_BIND` and `WEB_INGEST_PG` + `WEB_INGEST_PGPASSWORD` for the collector |

Provisioning and the secrets layout: [deploy/README.md](../deploy/README.md)
["Provision"](../deploy/README.md#provision) and ["Secrets layout"](../deploy/README.md#secrets-layout).
`lake deploy --domain web` (also run by `release.sh`) releases its views and comments.

## Shared lake: Postgres catalog + S3 storage (optional)

By default the catalog is a SQLite file and Parquet files are on local disk. `docker-compose.yml` instead runs
Postgres for the catalog and SeaweedFS (an S3-compatible store) for the Parquet files, so any machine on your network
can attach the whole lake.

```bash
# 1. .env
PGPASSWORD=<strong password>
S3_ACCESS_KEY_ID=<key>    S3_SECRET_ACCESS_KEY=<strong secret>
DUCKLAKE_PG=host=127.0.0.1 port=5432 dbname=ducklake user=ducklake
DUCKLAKE_DATA_PATH=s3://ducklake/lake
BIND_ADDR=127.0.0.1        # or this host's LAN IP to share it

# 2. Start Postgres + SeaweedFS (creates the bucket)
docker compose up -d

# 3. Check that it attaches
lake depth
```

**Querying from another machine** (DuckDB CLI or Python):

```sql
INSTALL ducklake; INSTALL postgres; INSTALL httpfs;
CREATE SECRET (TYPE s3, KEY_ID '<key>', SECRET '<secret>', ENDPOINT '<lake-host>:8333',
               URL_STYLE 'path', USE_SSL false);
-- Postgres password from the PGPASSWORD environment variable
ATTACH 'ducklake:postgres:host=<lake-host> dbname=ducklake user=ducklake' AS lake (READ_ONLY);
SELECT * FROM lake.options_derived LIMIT 10;
```

- **Run workers on one host.** The job queue (`jobs.sqlite`) and raw archives (`data/raw`) are local to the machine
  running the workers. Other machines can read the lake; they shouldn't run workers against a separate queue.
- **Keep the queue with its catalog.** The coverage ledger in `jobs.sqlite` marks old windows as done, so pointing it
  at an empty catalog never refetches them: copy the data over first, or start with a fresh `jobs.sqlite`.
- **Backups:** the catalogs are dumped nightly ([Catalog backups and restore](#catalog-backups-and-restore));
  catalogs and buckets are copied together to the off-box backup
  ([Off-box backup](#off-box-backup)); each is useless without the other.
- **Postgres major upgrades:** use `scripts/pg_major_upgrade.sh MAJOR [--check]`, run as root on the catalog host.
  The catalog dump is about 0.5 MB, so dump/restore beats `pg_upgrade`. Prod went 17 → 19 on 2026-11-29 with about
  30 s of downtime.
  - `--check` takes backups and rehearses a restore into a throwaway new-major container, with no downtime.
  - The cutover first refuses if the catalog moves during the dump. It then keeps the old data dir untouched,
    restores with the new port bound to localhost only, compares the `ducklake_*` counts, and rebinds to the LAN.
    Any failed check rolls back on its own.
  - Before it, stop every writer and hold `data/maintain.lock`.
  - 18+ images keep their data in `/var/lib/postgresql/<major>/docker`, so mount `/var/lib/postgresql`.
  - Prod backups are in `ci-runners:/srv/ducklake-backups/`.
- **SeaweedFS version:** `docker-compose.yml` pins `chrislusf/seaweedfs:4.50`, the tag prod runs (checked with
  `docker inspect` on ci-runners, 2026-12-02). Bump the tag deliberately, on the catalog host and in the compose file
  together.
- **Compaction and maintenance flags:** see [Maintenance](#maintenance).
- **Network:** SeaweedFS here is plain HTTP and Postgres has no TLS. Only set `BIND_ADDR` to a LAN IP on a trusted
  network, firewall ports 5432/8333 to your homelab subnet, and use strong passwords.
- **Small writes:** DuckLake may keep small batches inside the catalog (data inlining) instead of writing Parquet
  right away. That's expected.
- **Why not MinIO:** MinIO's community edition stopped publishing Docker images in October 2025 and its repository
  was archived in April 2026. Any S3-compatible store works with these settings (set `S3_ENDPOINT` and keys),
  including Garage or AWS S3 (`S3_USE_SSL=true`).
- Leave `DUCKLAKE_PG` and `DUCKLAKE_DATA_PATH` empty to use local SQLite and local Parquet again. Tests always use
  local SQLite.
