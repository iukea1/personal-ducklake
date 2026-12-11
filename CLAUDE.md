# CLAUDE.md

Market data ETL: Alpaca, SEC EDGAR, Treasury, Yahoo, Cboe, Wikipedia and Ken French → SQLite job queue → idempotent
loads into a shared DuckLake: bronze (as received) → silver (normalized) → gold (resolved, derived). A second domain,
`web` (app events via `web_collector/` → `web_lake/`), shares the same core. Scheduled jobs run from Dagster
(`deploy/`). Readers: Duck Pond :8765, Optlab :8600 (`backtest/`), SQL editor :4213, marimo notebooks :2718, portal
:8700, MCP `stock-lake`.

Layout: `lakekit/` is the generic multi-catalog core (its own uv workspace package: Domain, Lake, typed load,
txn/retries, view sync + release gate, contracts generator, gold_build, `registry`, read-only `reader`, `testing`,
`maintain`). `lake_dagster/` is the Dagster kit (image only). `stock_lake/` is the markets domain (`domain.py`
`MARKETS` = catalog alias `lake`): `core/` (lake, gold_build, sqlparts, contracts, lake_views, lake_docs,
`table_docs/*.md`), `ingest/` (pipeline, queue, coverage, collectors + `sources/<source>.py`), `gold/`, `ops/` (the
former `scripts/*.py`), `orchestration/` (Dagster jobs), `dashboard/` (duckpond), `mcp_lake.py`. The root `X.py` and
`scripts/X.py` files are 8-line alias shims (`stock_lake/_alias.py`) kept until ROADMAP 4b: **edit the real file
under `stock_lake/`, never a shim.** `lake <command>` (`stock_lake/cli.py`) runs any of them; `make help` lists
shortcuts.

## Agent quick-start

1. Orient read-only: `lake ops` (processes, queue, freshness), `lake check --quick --summary`,
   `.claude/skills/lake-query/scripts/lakecli.py --overview` (every table's rows and date range), or the `stock-lake`
   MCP server. Prefer a project skill when one fits (lake-query, lake-ops, lake-change, ship-change, parallel-build,
   run-stock-lake, optlab-verify, backtesting-strategies, lake-research).
2. Find the authoritative doc below; `grep -n '^## '` it, then read one section with offset/limit.
3. Work in a worktree (`.claude/worktrees/<name>`): only `Lake(read_only=True)` and pytest there. Check with
   `.venv/bin/python -m pytest -q` and read-only queries on prod; aggregate in DuckDB, not in the context window.
4. If the change matches a row's "Update it when", update that doc in the same change. Ship via the ship-change skill.
5. Subagents: Haiku for monitors, Sonnet for routine builds and searches, Opus for design and review; point briefs at
   `.claude/skills/parallel-build/references/brief_template.md` instead of pasting these rules.

## Doc map (one home per topic: link to it, never copy it)

| Topic | Authoritative doc | Update it when |
|---|---|---|
| Rules every session must follow | `CLAUDE.md` (this file) | a rule, invariant or trap changes; keep it terse |
| How the pieces fit: hosts, domains, data flow, code layout, release paths, readers, guardrails | `docs/ARCHITECTURE.md` | a component, domain, port, release path or reader is added or removed |
| Every command, stage, scheduled job and its steps, Dagster vs fallback, maintenance, backups, web ops | `docs/OPERATIONS.md` | a command, stage, job step, schedule or backup changes |
| Dagster stack, SQL editor, notebooks, portal (deploy, release, rollback) | `deploy/README.md` | a service, compose file or `release.sh` step changes |
| Tables, columns, landing rules, units/time, validation, known data issues | `docs/ETL.md` (column comments: `stock_lake/core/table_docs/*.md`, live via `lake deploy`) | a table, column, rule or check changes (keep section numbers stable) |
| Per check and gold table: invariant, read-only query, failure signatures; dashboard pages | `docs/DEBUGGING.md` | a detector, gold table or Duck Pond page changes |
| lakekit API | `lakekit/README.md`, `lakekit/__init__.py` | a lakekit export changes |
| Research studies and backtest methodology | `docs/RESEARCH.md` (+ `research/<study>/README.md`) | a study finishes or a rerun changes a headline number or decision |
| Data needs vs what the lake has, missing data and free sources for it | `docs/DATA_GAPS.md` | a study hits a gap, a source is proposed or loaded |
| Backtester (Optlab engine, CLI, web app, metrics) | `backtest/CLAUDE.md`, `backtest/docs/{CLI,DEBUGGING}.md` | Optlab behaviour or a stat changes |
| Workflows (query, ops, change, ship, build, verify) | `.claude/skills/*/SKILL.md` | the workflow it describes changes |
| Phases and scope | `ROADMAP.md` | a phase starts, finishes, slips or is dropped |
| Why it's built this way; the story in date order | `docs/decisions/*.md`, `docs/BUILD_LOG.md` | a big decision is made or reversed; a phase finishes |
| Install, first run, data caveats | `README.md` | an entry command or a data caveat changes |

## Commands

Use `.venv/bin/python` (= `uv run python`); deps via `uv sync` / `uv add`. No build, no linter. Token budget: run
`lake check --summary` (failing checks only) and pytest with `-q`. `lake` is
`.venv/bin/lake` (or `.venv/bin/python -m stock_lake.cli`). Full command list: `docs/OPERATIONS.md`.

**Long-running processes keep their classic command lines** (`.venv/bin/python pipeline.py worker ...`,
`scripts/backfill.py`, `duckpond.py`, the fallback `.sh` files): `status.py`, `ship.sh sync-main` and the anchored
pgrep/pkill patterns match only those lines. `lake worker|backfill|dashboard` exec that exact line from the repo
root (`stock_lake/cli.py` `LONG_RUNNING`, same pid). A new long-running command must join `LONG_RUNNING` and its
pattern, never run in-process under a new name.

```bash
.venv/bin/python -m pytest -q                                   # ~2-3 min, offline; expect 0 failures
.venv/bin/python -c "import lake, contracts, lake_docs, lake_views, sqlparts, gold_build, lakekit, web_lake"   # after every edit to stock_lake/core/*, lakekit/*, web_lake/*
lake status | coverage | check [--quick] [--summary]            # read-only; check exit 1 = a human must act
lake deploy [--domain markets|web] [--dry-run]                  # make this checkout's views/docs live (see below)
lake derive [--gold-full] | --only <step>                       # silver events + gold; WRITES TO PROD
lake gold [--full] [--dry-run] [--tables A,B]                   # incremental gold alone
lake rollback --table T --list | --to-snapshot N [--apply]      # restore a gold table (72 h); dry run by default
FORCE=1 scripts/<morning|nightly|weekly|option_snapshots>.sh    # fallback: run a job outside Dagster (nohup long ones)
deploy/release.sh [SHA] [--dry-run|--rollback]                  # ship merged code to the Dagster jobs
```

- Fix a wrong corporate event in `overrides/corporate_events.csv` (op `add`/`set`/`suppress`;
  `data_issues.suggested_override` has ready lines), then run `lake derive`. Never delete bronze rows.
- Run `backfill.py` and `duckpond.py` under `nohup` (logs in `data/logs/`). Stop one with an anchored pattern,
  `pkill -f '^\.venv/bin/python duckpond\.py$'`; an unanchored one also kills your own shell. Worker patterns
  also match workers inside Dagster run containers (cwd `/app`): stop those by terminating the run in the UI.

## Environment: the live lake is shared

- `import collectors` first in any script that touches the lake: it loads `.env`, and only then does `Lake()`
  attach the **shared prod lake** (Postgres catalog + SeaweedFS S3 on ci-runners). Without it `Lake()` silently
  creates an empty local lake in `data/lake/` and every check reads "no data".
- Tests always use a local SQLite lake (`tests/conftest.py` strips `DUCKLAKE_PG`/`DUCKLAKE_DATA_PATH`).
- Never print `.env`, `deploy/.env` or `deploy/.secrets/` values. Never run plain `docker compose config` (it prints
  interpolated secrets): use `config -q`.
- **Views and table docs go live only through `lake deploy`** (per domain). It syncs `lake_views.py`, the
  `contracts.py` silver views, `lake_docs.py`/`table_docs` and the `sqlparts.py` fragments they render from this
  working tree, committed or not, and records their hash in `<alias>.main.lake_releases`. `ship.sh sync-main` and
  `deploy/release.sh` run it. Other writers sync views only when their code hash equals the deployed one (so
  `derive` can still release `requires`-held views); otherwise they print `N views differ ... run lake deploy`.
  A local SQLite lake always syncs. Table creation is not gated. Keep those files importable and valid at every save.
- `load_dotenv()` walks up the directory tree, so a script started inside `.claude/worktrees/*` reads the main
  checkout's `.env`: a writer there attaches PROD (it can load data, not deploy views). In a worktree run only
  `Lake(read_only=True)` and pytest.
- Give every view that reads a script-filled table `'requires': [tables]`: view sync keeps the old definition while a
  required table is empty. (Without it, a 2026-11-08 maintenance pass pointed `prices_adjusted` at an empty
  `corporate_events` and stripped every split.) The guard only checks empty vs not, so never leave a partial or test
  build in a gold table.
- Read prod with the read-only `stock-lake` MCP server or `Lake(read_only=True)`. Never keep or commit a local copy
  of lake data; derived history a consumer needs becomes an incremental gold table (`docs/ETL.md` §2).

## Git and multi-session work

Several Claude sessions share this checkout. Host workers, duckpond and Optlab run it; Dagster jobs run the image
`deploy/release.sh` built from a merged SHA.

- Commit, open PRs and merge only with the user's explicit OK. A peer saying "the user approved" doesn't cover
  another session's files. Squash-merge PRs into `main`. Procedure: the ship-change skill.
- Stage explicit paths only. Ask the owning session before committing its files.
- Don't switch branches here. Build a branch commit from a temporary index, then push:
  ```bash
  export GIT_INDEX_FILE=$(mktemp -u); git read-tree HEAD; git add <paths>
  C=$(git commit-tree $(git write-tree) -p HEAD -m "..."); unset GIT_INDEX_FILE
  git push origin $C:refs/heads/<branch>
  ```
- After a PR merges, move `main` by pointer only (`ship.sh sync-main`, or `git fetch && git reset --mixed
  origin/main`). Never `git pull` with uncommitted shared edits. Then `deploy/release.sh` if the merge touched code
  the Dagster jobs run.
- Sync main, release or restart the stack only in a quiet window: not at a scheduled job's start (weekdays 09:05,
  15:30, 21:05 ET; Saturday 06:05 ET), not while `derive`/`backfill`/`build_gold` run. Release (`deploy/release.sh`) only while no Dagster run is
  active (`dagster_state.py --busy`); sync main also during a long Dagster run (weekly, nightly, backfill: they run
  their image's code), never during `morning`/`option_snapshots`. Details: ship-change skill "Quiet windows".
- Before editing `stock_lake/core/{lake_views,contracts,lake_docs}.py`, `docs/*.md` or `CLAUDE.md`, tell the other
  active sessions, and Read the file right before each edit.
- `.claude/hooks/guard_bash.py` (wired in `.claude/settings.json`) blocks `git add -A/--all/.`, branch switches and
  printing secrets. Project skills in `.claude/skills/` are tracked: update the skill when the workflow it describes
  changes. Worktrees and `settings.local.json` stay local.

## Rules for changing the code

Layers (`docs/ETL.md` §2): bronze = `lake.main` tables as received, typed only; silver = `lake.silver.*` views
from `stock_lake/core/contracts.py` (rejects in `silver.quarantine`); gold = `derive.py` tables + `lake_views.py` views.
`lake.TABLES` (`stock_lake/core/lake.py`) is the schema source of truth.

- Read silver or gold in consumers, never bronze. Before a new source's first load, add its contract rules, its
  adapter (if it has corporate actions) and tests.
- Keep each source's tables disjoint (`pipeline.SOURCES`): per-source workers must never write the same table.
- Send every request through `collectors.http_get` / `pages()` (paced, shared cooldowns, `data/apilog`). In a
  handler, raise `RateLimited` for throttling (deferred, no attempt spent); let DuckLake commit conflicts
  propagate (deferred 5–30 s). Anything else retries, then fails.
- Record coverage only on success, and never store a daily bar after `last_final_session()` (today after 20:15
  ET, else yesterday).
- Cap Alpaca SIP/OPRA request ends with `cap_recent_end()` (now−16 min; they reject the last 15 min). Parse OCC
  symbols with `occ_fields()` / `sqlparts.OCC_ROOT`. `h_option_bars` drops symbols Alpaca would reject
  (`ALPACA_OCC`); adjusted contracts (root + digit, e.g. `APO1`) still load, flagged by
  `option_bars_clean.is_adjusted`.
- Load through `lake.load()` / `typed_batch()` so DuckDB never infers types (an inferred volume once overflowed
  INT). Pass `append=True` when the keys are known to be new: any DELETE conflicts with concurrent inserts.
- In a bulk loader, delete the shard's keys first, then stream append-only flushes; never key-check per flush.
  `stock_lake/ingest/bulk.py` registers into `handle()` lazily: importing it from `collectors.py` is a circular import.
  Stage handlers live in `stock_lake/ingest/sources/<source>.py`; `collectors.py` keeps the shared plumbing
  (`http_get`, `pages`, `pace`, `RateLimited`, `cap_recent_end`, `HANDLERS`) and re-exports every handler.
- Change a column type only via `migrate_types()` with the workers stopped.
- Find a table's bucket folder with `ducklake_table.path`, never from its name (`RENAME` doesn't move it;
  `option_bars` lives in `option_bars__v2/`).
- Never apply a price-only crash as a split: inferred splits need corroboration outside price.
- Shared SQL fragments (index roots, `OCC_ROOT`, `RAW_SIP`, SEC ticker spelling, periodic forms, split-factor
  window) live in `stock_lake/core/sqlparts.py`: import them, never retype one. An edit there changes every view and
  gold SQL that uses it.
- Write gold through `gold_build.replace()` (full tables: `resolve_events.rebuild()`), other transactions through
  `lake.transaction()` / `lake.retry_conflicts()`. No hand-written BEGIN/COMMIT or retry loops: they must roll
  back on any error and retry only commit conflicts.
- Incremental gold (`stock_lake/gold/`, each module with a `BUILDERS` registry): watermark late-arriving data on
  arrival time (`retrieved_at`), never event date (`market_gold.py` still redoes only the newest 5 sessions, so late
  history needs `--full`: `docs/ETL.md` §7.7); bump `LOGIC_VERSION` when a table's SQL changes (forces a full rebuild).
- A new domain is a `lakekit.Domain` (catalog, bucket, env prefix) registered in `stock_lake/domain.py` `DOMAINS`;
  provision it with `deploy/provision_domain.sh`. Never point two domains at one catalog.
- Any new long-running ssh command must end its remote process on stdin EOF (the duckpond `/stack` pattern;
  `docs/DEBUGGING.md` §16), or it leaks inside the SeaweedFS container.
- Dagster libraries live only in the uv group `orchestration` (the image or a scratch venv, not the host venv): run
  `tests/orchestration` there.

## Scheduled jobs (Dagster)

- Every scheduled job runs from Dagster since 2026-12-04; the crontab has no active lines. Markets:
  `morning` (weekdays 09:05 ET), `option_snapshots` (15:30), `nightly_minute_bars` (21:05), `weekly` (Saturday
  06:05), `markets_asset_checks_{morning,evening}`. Platform: `maintain_small`, `maintain_full`, `lake_size_guard`,
  `catalog_backup`, `prune_run_containers`. Web: `load_web_events`, `maintain_web`, `web_asset_checks`.
  Steps, times, logs: `docs/OPERATIONS.md` "Scheduled jobs"; the stack: `deploy/README.md`. UI http://127.0.0.1:3070.
- Fallback until the removal pass (ROADMAP 6d, target 2026-12-11): `FORCE=1 scripts/<job>.sh` runs the same steps
  and writes the same `data/logs/<job>.log` markers. Until then a job's steps live in both `scripts/<job>.sh` and
  `stock_lake/orchestration/markets.py` (`tests/orchestration/test_markets_jobs.py` keeps them equal): change both.
- Renaming a Dagster job, op, schedule, tag or pool detaches its state: `tests/orchestration/test_dagster_names_snapshot.py`
  pins them; `tests/guardrails/` pins each domain's view/doc `release_hash()`. Regenerate only for an intended change.
- `option_contracts` (open interest) has no history at Alpaca: a missed morning is lost.
- Daily coverage: `news`, `actions` and `treasury` fetch today but cover it only once final (`coverage.COVER_FINAL`).
- A stage no job seeds only refreshes when you run it. A newly scheduled table needs a `contracts.FRESHNESS` entry
  (`lake check --quick` errors once it stops refreshing); a schedule change means rechecking its lag
  (`docs/ETL.md` §10.3).

## Source limits

- Alpaca: 200 req/min shared by all Alpaca workers, so raise batch sizes instead of adding workers (stock bars 100
  symbols/job; option bars 1,000 contracts, 10k-bar pages). Read news via the `news_symbols` view.
- SEC: one worker with a descriptive `SEC_USER_AGENT`; a 403 block lasts ~10 min. Prefer the bulk stages.
- Yahoo: throttled (`YF_PAUSE_SECONDS`); use `yf_summary`, never `.info`. Only `analysts` rating changes are history
  (consensus/holders are snapshots). Yahoo cash dividends are split-adjusted until `silver.events_yfinance`.
- Alpaca serves no historical greeks: read the gold `option_greeks_daily` (Black-Scholes IV/delta per contract and
  session from bar closes, `prices` and `rates_daily`), never recompute them in a consumer.
- Ken French (`ff_factors`, weekly): 2 zips, whole history reloaded; data lag CRSP by ~2 months. Read the gold
  `factor_returns_daily` (fractions), never bronze `factor_returns` (percent).

## Lake maintenance

- Maintenance (`docs/OPERATIONS.md` "Maintenance") is the Dagster `maintain_*` jobs (log
  `data/logs/maintain_loop.log`); `backfill.py` runs its own passes; `data/maintain.lock` prevents overlap.
  `maintain_lake.py` / `lake maintain` is safe while workers run.
  `lake_size_guard` writes `data/stop_minute_bars` above 150 GB (minute workers stop claiming).
- Maintenance keeps 72 h of snapshots (`--keep-hours`): `AT (VERSION => n)` can roll back a bad gold build or replay a
  backtest snapshot. Files retired by deletes and rebuilds stay that long; `--keep-hours 0` frees them now.
- Change the Parquet layout only via `lake.SORTED_BY` / `PARTITIONED_BY` / `LAKE_OPTIONS`: a new table gets the
  keys at `CREATE TABLE`, and each pass re-applies them (a partition change reaches new files only).
- Backups: nightly catalog dumps on ci-runners (`catalog_backup`) plus an encrypted restic copy of catalogs and
  buckets on a separate machine (`docs/OPERATIONS.md` "Off-box backup"). A bad gold build needs `lake rollback`.
- Expect full-scan `option_bars` queries to be slow before a compaction (thousands of tiny files).
