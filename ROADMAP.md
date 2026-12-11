# Roadmap

Code layout and platform phases, status as of 2026-12-05. Update this when a phase starts, finishes, slips or is
dropped. Open data and pipeline work from the 2026-11-28 review is tracked, with statuses,
in the Claude Doc "stock-lake review: changes and tracker". How the result fits together today:
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

| Phase | What | Status |
|---|---|---|
| 1 | `lake` command (`stock_lake/cli.py`) over the existing scripts, `make` shortcuts, short README | done |
| 2 | Root modules and `scripts/*.py` moved into `stock_lake/{core,ingest,gold,ops,dashboard}`; alias shims (`stock_lake/_alias.py`) at the old paths keep imports, cron, worker restarts and pgrep patterns working | done |
| 3 | `collectors.py` split into `ingest/sources/<source>.py`; duckpond under `dashboard/` | done |
| 4a | Package-qualified imports inside `stock_lake/`; table docs as data files (`core/table_docs/`); `tests/` mirrors the packages; docs and skills point at the real files and use `lake ...` for one-shot commands | done (docs refreshed 2026-12-02) |
| 5 | `lakekit/` generic core (`Domain`, alias-parameterized `Lake`, `attach()`, release gate, contracts generator, gold_build); markets as `stock_lake/domain.py` `MARKETS`; `--domain` on `lake deploy` and `lake maintain` (PR #55) | done |
| 5b | Deploy gate: views and table docs reach a shared catalog only through `lake deploy`, recorded in `lake_releases` (PR #53) | done |
| 5c | Web domain: `web_lake/` catalog `web`, push collector `web_collector/`, Dagster `load_web_events` / `maintain_web` (PR #60–62) | done, live |
| 6a | Dagster stack `lake-orch` (`deploy/`): webserver, daemon, code servers `markets` / `platform` / `web`, one container per run, `deploy/release.sh` (PR #56–58) | done |
| 6b | Platform jobs on Dagster: maintenance, 150 GB size guard, catalog backups, run-container pruning; `maintain_loop.sh` stopped, kept as fallback (PR #59) | done 2026-12-02 |
| 6c | Cron jobs to Dagster, one at a time: nightly, option_snapshots (2026-12-02), weekly and morning (2026-12-04); crontab has no active lines | done 2026-12-04 (weekly's first Dagster run in progress 2026-12-05) |
| 6d | **Removal pass, target 2026-12-11** (one week after morning moved to Dagster on Fri 2026-12-04; slips day for day if a fallback run is needed): delete the cron `scripts/{morning,nightly,weekly,option_snapshots}.sh` copies and their drift test (`tests/orchestration/test_markets_jobs.py` script comparison), the commented crontab lines, `maintain_loop.sh`, and the matching CLAUDE.md rules | after 6c + a clean week |
| 4b | Same removal pass (target 2026-12-11): remove the root and `scripts/*.py` shims; move worker and duckpond command lines and every pgrep pattern (`cli.py` `LONG_RUNNING`, `status.py`, `ship.sh`) to `lake ...` in the same change; skill scripts that import through the shims (`lake-ops` `status.py`, `lake_size.py`, `run-stock-lake/driver.py`) move to `stock_lake.*` imports too | after 6c + a clean week |
| 7 | Modularity waves 1-2 (PR #65/#66): `lakekit.registry`/`reader`/`testing`/`maintain`, `lakekit` as a uv workspace package, `lake_dagster` kit with `domain_jobs` and generated location files, guardrail tests | done 2026-12-01 |
| 8 | Readers: SQL editor, Dagster lineage + asset checks, MCP attaches `web` (PR #68); Catalog Explorer, front-door portal, marimo notebooks with read-only credentials (PR #69) | done 2026-12-02; asset-check schedules RUNNING |
| 9 | Off-box backup: restic on a separate machine, nightly (`docs/OPERATIONS.md` "Off-box backup") | done 2026-12-05 |

Rules that constrain every phase (CLAUDE.md): merged code reaches host processes at once, so each phase lands in one
`sync-main` in a quiet window and imports cleanly at every save; views move only with `lake deploy`, Dagster runs
only with `deploy/release.sh`; old command lines keep working until phase 4b.

## Scope decision (2026-12-02)

No more frameworks: wave 3 of the modularity plan (declarative incremental gold, generic ingestion queue, Dagster
resources, domain scaffold) is not planned. Build one only when a real third domain needs it. Until then: small fixes,
then the removal pass (6d + 4b), which is what makes the system simpler. If no app posts web events soon,
stop the `load_web_events_10min` and `maintain_web_hourly` schedules until it does.
