# Architecture

How the pieces fit, as of 2026-12-05. This is the map.

**Read this when** you need to know where a component, domain, host, port, release path, reader or guardrail sits
and how it connects to the rest.

**Update this when** a component, domain, host, port, release path, reader or guardrail is added, moved or removed.

The details live elsewhere:

- [OPERATIONS.md](OPERATIONS.md): commands, jobs, cutover, backups;
- [ETL.md](ETL.md): tables, landing rules, validation;
- [DEBUGGING.md](DEBUGGING.md): checks and failure signatures;
- [deploy/README.md](../deploy/README.md): the Dagster stack runbook.

**Contents**

- [The pieces](#the-pieces)
- [Domains and lakekit](#domains-and-lakekit)
- [Markets data flow](#markets-data-flow)
- [Web data flow](#web-data-flow)
- [Code layout](#code-layout)
- [Orchestration](#orchestration)
- [Releases: how code reaches prod](#releases-how-code-reaches-prod)
- [Readers](#readers)
- [Guardrails for refactors](#guardrails-for-refactors)

## The pieces

```
                 this box (dev box: repo checkout, data/, Docker)                           ci-runners (10.0.0.10)
 ┌──────────────────────────────────────────────────────────────────────────────┐  ┌───────────────────────────┐
 │  scheduler: Dagster stack `lake-orch` (deploy/; scripts/*.sh = fallback)     │  │ Postgres                  │
 │                                       webserver :3070, daemon, code servers  │  │  ducklake   (markets)     │
 │                    │                  markets / platform / web               │  │  web_lake   (web)         │
 │                    │                  one container per run ─┐               │  │  web_ingest (buffer)      │
 │                    ▼                                         ▼               │  │  dagster    (run history) │
 │  markets: seed ─▶ data/jobs.sqlite ─▶ pipeline.py workers ──────────────────────▶│ SeaweedFS S3              │
 │           (queue + coverage)          (Alpaca, SEC, Yahoo, Treasury,         │  │  s3://lake/   Parquet     │
 │                                        Cboe, Wikipedia via http_get)         │  │  s3://web-lake/ Parquet   │
 │           derive.py / build_gold.py ─▶ silver + gold ───────────────────────────▶│                           │
 │                                                                              │  │ /srv/ducklake-backups     │
 │  web:     apps ─POST─▶ web_collector :8780 ─▶ web_ingest.ingest.events_buffer ──▶│  (catalog_backup dumps)   │
 │           load_web_events (Dagster, 10 min) ─▶ web.bronze/silver/gold ──────────▶│                           │
 │                                                                              │  └───────────────────────────┘
 │  readers (read-only): duckpond :8765, Optlab :8600, SQL editor :4213, notebooks :2718, portal :8700, MCP   │
 └──────────────────────────────────────────────────────────────────────────────┘
```

- This box: everything that computes runs here.
- ci-runners: only the stored lake (Postgres catalogs and Parquet on SeaweedFS) and the catalog backups live there.
  Setting up that shared store: [OPERATIONS.md](OPERATIONS.md#shared-lake-postgres-catalog--s3-storage-optional).
- Off-box backup: a separate machine pulls the catalog dumps and both buckets nightly into an encrypted restic
  repository: [OPERATIONS.md](OPERATIONS.md#off-box-backup).

## Domains and lakekit

The lake is one physical store holding one DuckLake catalog per data domain. `lakekit/` is the generic core every
domain uses; a domain package supplies the content (tables, views, rules, docs, gold SQL).

| Domain | Package | SQL alias | Postgres db | Bucket | Env prefix |
|---|---|---|---|---|---|
| `markets` | `stock_lake/` (`stock_lake/domain.py` `MARKETS`) | `lake` | `ducklake` | `s3://lake/` | none (`DUCKLAKE_PG`, `S3_*`) |
| `web` | `web_lake/` (`web_lake/domain.py` `WEB`) | `web` | `web_lake` | `s3://web-lake/` | `WEB_` (`WEB_DUCKLAKE_PG`, ...) |

`stock_lake/domain.py` `DOMAINS` lists both; `--domain` on `lake deploy` and `lake maintain` picks one.

What `lakekit/` provides (its `__init__.py` has the list):

- `Domain` (`domain.py`): one catalog's alias, tables, views, docs, layout and env prefix. A domain without its own
  `{prefix}DUCKLAKE_PG` gets a local SQLite catalog, never another domain's; S3 keys fall back to the unprefixed ones.
- `Lake(root, read_only, domain)` and `attach(domains)` (`lake.py`): a DuckDB connection with one catalog, or several
  attached side by side so SQL can join across them. Typed loads (`typed.py`), commit-conflict retries and
  transactions (`txn.py`), the view sync with its `requires` guard and the release gate (`views.py`, `lake.py`).
- `contracts.py`: the silver-view generator (reject rules, `silver.quarantine`, freshness checks).
- `docs.py`: table and column comments loaded from markdown (`stock_lake/core/table_docs/`, `web_lake/table_docs/`).
- `gold_build.py`: the guarded gold replace, `build_all`, chunked builds on `GOLD_WORKERS` threads.
- `maintain.py`: one domain's housekeeping (layout, flush, compaction, snapshot expiry, file cleanup);
  `maintain_lake.py` is its CLI.
- `registry.py`, `reader.py`, `testing.py`: see [Code layout](#code-layout).

`lakekit` is its own uv workspace package (`lakekit/pyproject.toml`, `lakekit/README.md`; deps duckdb and pyarrow
only).

`stock_lake/core/*` re-exports these for the markets domain, so `from stock_lake.core.lake import Lake` (and the old
`import lake`) keep working. Nothing in `web_lake/` imports `stock_lake`.

## Markets data flow

Bronze (as received) → silver (normalized views, rejects in `silver.quarantine`) → gold (resolved and derived).

1. **Seed**: `lake seed <stage>` (or a scheduled job) writes jobs into the SQLite queue `data/jobs.sqlite`.
2. **Work**: `pipeline.py worker` processes claim jobs, call the stage handler in
   `stock_lake/ingest/sources/<source>.py`, which fetches through `collectors.http_get` (paced, shared cooldowns,
   logged in `data/apilog`) and loads typed rows into a bronze table `lake.<table>`. Coverage is recorded in the
   same SQLite transaction that completes the job. Each source writes its own tables only.
3. **Silver**: `lake.silver.<table>` views generated from `stock_lake/core/contracts.py`.
4. **Gold**: `scripts/derive.py` (corporate events, splits, EPS, data issues, incremental gold) and
   `scripts/build_gold.py` / `build_iv_daily.py` write gold tables through `gold_build.replace()`; gold views come
   from `stock_lake/core/lake_views.py`.
5. **Checks and upkeep**: `check_data.py` (exit 1 = a human must act), `maintain_lake.py` (layout, compaction,
   snapshot expiry, SeaweedFS vacuum).
6. **Screener**: after `option_greeks_daily`, the `morning` job builds `holdings_option_candidates`
   (`stock_lake/gold/holdings_gold.py`): covered-call and short-put candidates at 30/45 DTE and 0.15/0.20/0.30
   |delta| for the holdings in `overrides/holdings.csv`, full replace each run (merged in #70; the table appears in
   prod at the first morning run after the release).
   - Read it in `notebooks/holdings_screener.py`.
   - Checks in
     [DEBUGGING.md §23a](DEBUGGING.md#23a-holdings_option_candidates-covered-call--short-put-screener-on-the-holdings).

The detailed diagram, every table and the landing rules: [ETL.md §1–4](ETL.md#1-the-pipeline-end-to-end).

## Web data flow

Personal apps send activity events to a push collector; a Dagster job moves them into the `web` catalog.

1. `web_collector/` (Starlette under uvicorn, container `web-collector`, `127.0.0.1:8780`): `POST /v1/events` with a
   per-app bearer key (hashes in `COLLECTOR_KEYS`; `python -m web_collector.keys new APP` makes one). Rows go to the
   Postgres buffer `ingest.events_buffer` in database `web_ingest`.
2. `load_web_events` (Dagster location `web`, every 10 min, pool `web_gold`) runs `python -m web_lake.loader all`:
   buffer → `web.bronze.events` (with `loaded_at`), then the incremental gold tables.
3. `web.silver.events` (typed, deduplicated, rejects in `web.silver.quarantine`) feeds `web.gold.sessions` and
   `web.gold.daily_active`, watermarked on `loaded_at`.
4. `maintain_web` (hourly :45) runs `maintain_lake.py --domain web`.

Tables and columns: [ETL.md §13](ETL.md#13-the-web-domain). Operating it (keys, smoke test, provisioning with
`deploy/provision_domain.sh`): [OPERATIONS.md](OPERATIONS.md#web-domain-app-events). Failure modes:
[DEBUGGING.md §26](DEBUGGING.md#26-web-domain-collector-buffer-loader-web-gold).

## Code layout

| Path | What |
|---|---|
| `lakekit/` | generic DuckLake core (above); `registry.py` finds domains (entry-point group `lakekit.domains`, built-in fallback), `reader.py` is the one read-only/sandboxed way in (MCP, duckpond, lakecli), `testing.py` gives `make_domain` / `local_lake` / `pin_shared_env` |
| `lake_dagster/` | shared Dagster kit (image / scratch venv only): `run_step`, `Plan`/`Step`/`Drain`, `build_job`, `command_job`, `et_schedule(skip_if_active=)`, `Pools`; `assets.py` (lineage, checks); `domain_jobs.py` (per-domain maintain and backup jobs); `locations.py` + `manifest.py` (code locations; generates `deploy/workspace.yaml` and `compose.locations.yaml`) |
| `stock_lake/core/` | markets schema (`lake.py` `TABLES` is the source of truth), `contracts.py`, `lake_views.py`, `lake_docs.py` + `table_docs/*.md`, `sqlparts.py`, `gold_build.py` |
| `stock_lake/ingest/` | `pipeline.py` (seed, worker, status), `queue_store.py`, `coverage.py`, `collectors.py` (shared HTTP plumbing), `bulk.py`, `sources/<source>.py` handlers |
| `stock_lake/gold/` | gold builders: `activity.py`, `market_gold.py`, `minute_gold.py`, `greeks_gold.py`, `holdings_gold.py`, events, splits, lineage |
| `stock_lake/ops/` | `derive`, `build_gold`, `check_data`, `maintain_lake`, `backfill`, `rollback_gold`, seeds, `dagster_state.py` (`DagsterClient`: runs, schedules, start/stop, launch) |
| `stock_lake/dashboard/` | Duck Pond (duckpond) on :8765 |
| `stock_lake/orchestration/` | Dagster code locations `markets` (the cron scripts as jobs) and `platform` (maintenance, size guard, backups, container cleanup) |
| `stock_lake/cli.py`, `mcp_lake.py` | the `lake` command; the read-only MCP server |
| `stock_lake/{sqlui,notebooks,portal}.py` | SQL editor proxy, marimo launcher, front-door page (containers from `deploy/compose.{sqlui,workspace}.yaml`) |
| `notebooks/` | starter marimo notebooks (`lake_starter.py`, `holdings_screener.py`), copied into `data/notebooks/` when absent |
| `overrides/` | hand-kept inputs: `corporate_events.csv`, `cik_lineage.csv`, `macro_events.csv`, `holdings.csv` |
| `research/` | rerunnable studies (read-only lake via `research/_lake.py` → `lakekit.reader`); index and results in [RESEARCH.md](RESEARCH.md) |
| `web_lake/`, `web_collector/` | the web domain and its push collector |
| `deploy/` | the Dagster stack and workspace UIs: compose files, Dockerfiles, `release.sh`, `provision_domain.sh`, `provision_readonly.sh` |
| `scripts/*.sh` | fallback copies of the scheduled jobs (`morning`, `option_snapshots`, `nightly`, `weekly`) and `maintain_loop.sh`; deleted in the removal pass (ROADMAP 6d) |
| root `X.py`, `scripts/X.py` | 8-line alias shims (`stock_lake/_alias.py`) for old imports and command lines; edit the file under `stock_lake/` |
| `backtest/` | separate uv project (Optlab, :8600); reads the lake read-only |
| `tests/` | mirrors the packages; always a local SQLite lake |

## Orchestration

Dagster runs every scheduled job since 2026-12-04 (the crontab has no active lines). Each job writes
`data/logs/<job>.log` with `== <step> exit N` markers, and `FORCE=1 scripts/<job>.sh` runs the same steps by hand as
a fallback until the removal pass (ROADMAP 6d).

![Dagster jobs: markets, platform and web locations](screenshots/dagster-jobs.png)

![Global asset lineage: bronze → silver → gold](screenshots/dagster-lineage-layers.png)

- **Dagster** (`deploy/`, compose project `lake-orch`): webserver (:3070) and daemon plus three gRPC code servers
  (`markets` :4000, `platform` :4001, `web` :4002).
  - The DockerRunLauncher starts one labelled container per run (`dagster/run_id`, `dagster/job_name`) from the lake
    image; it mounts `data/` and `.env`, so the scripts' relative command lines work unchanged.
  - One run per job (tag `lake/job`); pools `maintenance`, `gold_writer` and `web_gold` (1 each) serialize ops that
    would collide.
  - Run history lives in the `dagster` database on the catalog Postgres. Schedules run in America/New_York.
- Jobs (times and steps: [OPERATIONS.md](OPERATIONS.md#scheduled-jobs)):

  | Location | Jobs |
  |---|---|
  | `markets` | `morning`, `option_snapshots`, `nightly_minute_bars`, `weekly`, `backfill` (by hand) and the asset checks |
  | `platform` | `maintain_small`, `maintain_full`, `lake_size_guard`, `catalog_backup`, `prune_run_containers` |
  | `web` | `load_web_events`, `maintain_web` and its checks |

### Lineage and checks in Dagster

Each code location also publishes its domain as a catalog (`lake_dagster/assets.py`). Every table and view is an
external asset keyed `[domain, layer, table]` (`markets/gold/option_greeks_daily`, `markets/silver/prices`,
`web/bronze/events`), grouped by layer, described from the table docs, with view dependencies parsed from the view
SQL. Nothing is materialized by Dagster itself: a plan `Step(..., writes=(table, ...))` (or `Drain`) logs one
`AssetMaterialization` per table after its command exits 0, so the classic command lines are unchanged.
`stock_lake/orchestration/markets.py` `STAGE_TABLES` and `DERIVE_WRITES` say what each worker and gold step writes;
`load_web_events` reports `bronze.events` and the web gold tables.

Checks are read-only (`lakekit.reader.open`):

- `markets_asset_checks` runs `contracts.FRESHNESS_CHECKS`, `LAKE_CHECKS` (on the table named before `:`), every
  silver view binding and open error `data_issues` (~25 s on prod).
- `web_asset_checks` checks `web.bronze.events` freshness (warn), `silver.events` and unique keys.
- Severity `error` is a Dagster ERROR check, `warn` a WARN.
- Minute-bar sampling and reject-rule scans stay in `check_data.py`.
- Schedules (all RUNNING on 2026-12-05): `markets_asset_checks_morning` (weekdays 09:50 ET),
  `markets_asset_checks_evening` (weekdays 22:15 ET), `web_asset_checks_hourly` (:25).

## Releases: how code reaches prod

Three paths, each with a gate:

1. **Views and table docs** change on a shared catalog only through `lake deploy [--domain D]`. It syncs views and
   comments and records a content hash in `<alias>.main.lake_releases`.
   - Any other writer (a worker, `derive.py`) syncs views only when its own code hash equals the newest recorded
     one, so a worktree, an old image or a session with unmerged edits leaves prod views alone.
   - `derive.py` on released code can still create views whose `requires` tables it just filled.
   - A local SQLite lake always syncs. (Rules: [ETL.md §8](ETL.md#release-gate-and-requires).)
2. **Host processes** (workers, duckpond, Optlab, fallback scripts) run the main checkout. After a PR merges,
   `ship.sh sync-main` (skill `ship-change`) moves `main`, restarts the workers it stopped and runs `lake deploy`.
3. **Dagster jobs** run in images: `deploy/release.sh [SHA]` builds `lake-markets`, `lake-dagster` and
   `lake-collector` from a `git archive` of that commit, runs `lake deploy` for markets and web from the new image,
   sets the pools, rolls the services, starts the collector when `COLLECTOR_KEYS` and `WEB_INGEST_PG` are set, and
   prunes old images. `--rollback` returns to the previous images.

So a merge changes host processes at once, prod views at the next `lake deploy`, and Dagster runs at the next
`release.sh`. When a release or a Dagster run misbehaves:
[DEBUGGING.md §25](DEBUGGING.md#25-platform-release-gate-dagster-runs-sql-and-catalog-traps).

## Readers

All read-only. Consumers read silver and gold, never bronze. Derived history a consumer needs becomes an incremental
gold table, never a local copy ([ETL.md §2](ETL.md#2-layers-and-normalization)).

![The lake workspace portal links every reader](screenshots/portal.png)

| Reader | Where | Notes |
|---|---|---|
| `stock-lake` MCP server | `mcp_lake.py` | |
| lakecli | `.claude/skills/lake-query/scripts/lakecli.py` | |
| Python | `Lake(read_only=True)` / `lakekit.attach(...)` | |
| Duck Pond | :8765 | pages in [DEBUGGING.md §16](DEBUGGING.md#16-duckpond-dashboard-pages--lake-api-stack); `/catalog` browses every configured domain through its own sandboxed `lakekit.reader` connection |
| Optlab | :8600, `backtest/` | |
| SQL editor (DuckDB UI) | :4213, [deploy/README.md](../deploy/README.md#sql-editor) | attaches `lake` and `web` read-only |
| marimo notebooks (workspace) | :2718 ([deploy/README.md](../deploy/README.md#workspace-front-door--notebooks)) | attach every catalog with the read-only `lake_ro` role and S3 identity, never the repo `.env` |
| front-door page (workspace) | :8700 | links every reader UI with live health badges |

On the tailnet they are served on https :14213, :12718 and :8443.

### Optlab metrics

Optlab (`backtest/`) reports:

- `sharpe_excess` (QuantStats Sharpe net of the mean 1M T-bill over the run) as the headline Sharpe; `sharpe`
  (rf = 0) stays for old runs.
- `options_pnl`: the option positions' own P&L without cash interest.
- A run or holding that sells no option says why (run `warnings`, `cc_holdings.never_traded`).

Definitions and checks:
[backtest/docs/DEBUGGING.md §11](../backtest/docs/DEBUGGING.md#11-extended-stats-and-tear-sheets-optlabreportpy-quantstats).

## Guardrails for refactors

Run them with the suite (`tests/orchestration` needs the `orchestration` uv group: image or scratch venv). They make
sure a refactor can't silently change deployed views or detach live schedule state:

- `tests/guardrails/` pins every domain's `release_hash()` (markets must equal the deployed hash).
- `tests/orchestration/test_dagster_names_snapshot.py` pins every Dagster job, op, schedule, tag and pool name.

Regenerate a golden only for an intended change: `python -m tests.guardrails.update --i-mean-it`.
