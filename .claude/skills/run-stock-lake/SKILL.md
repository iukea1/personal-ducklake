---
name: run-stock-lake
description: Run, smoke-test, screenshot or test the stock-lake ETL - the duckpond dashboard (/, /lake, /issues, /stack, /api), the pipeline CLI's read-only checks, an isolated dashboard for code changes, and the pytest suite. Use when asked to run stock-lake, screenshot the dashboard, smoke-check the lake, or test a change to the pipeline or dashboard. For live status, freshness, workers, catch-ups and restarting the running dashboards, use lake-ops.
---

stock-lake is a Python ETL (job queue → DuckLake on a shared **production** Postgres + S3 lake) plus Duck Pond (`duckpond.py`, code in `stock_lake/dashboard/`; the root `duckpond*.py` files are alias shims), a web dashboard. Drive it with `.claude/skills/run-stock-lake/driver.py`: a read-only CLI smoke check, an isolated dashboard launch, and Playwright screenshots of every dashboard page. All paths are relative to the repo root.

Keep this current: update it when `driver.py`, a dashboard route or port, or the pytest baseline changes. How the
services are deployed lives in `deploy/README.md`; this skill only says how to run and screenshot them.

Operating the live pipeline (status, % done, stale tables, cron and Dagster results, adding workers, catch-ups, restarting :8765/:8600, lake size) is the **lake-ops** skill: `.venv/bin/python .claude/skills/lake-ops/scripts/status.py`.

**Safety first.** Any process that opens a *writable* `Lake()` syncs this working tree's views, comments and table DDL into the shared production lake (two prod incidents on 2026-11-08 came from that). The driver never does: it uses `Lake(read_only=True)`, HTTP, or a lake isolated in a temp dir.

| Safe (read-only) | Writes to prod: don't run from an agent unless asked |
|---|---|
| `pipeline.py status`, `pipeline.py coverage`, `scripts/check_data.py`, `mcp_lake.py`, the driver, browsing the Dagster UI (launching a job from it writes) | `pipeline.py worker/depth/seed --from-lake`, `scripts/derive.py`, `maintain_lake.py`, `backfill.py`, `migrate_*`; a duckpond started before 2026-11-08 03:05 (it opened a writer Lake) |

## Prerequisites
`uv`, Google Chrome (`/usr/bin/google-chrome`, used by Playwright via `channel='chrome'`; no browser download), `lsof`, and a `.env` with the lake keys (never print it).

## Setup
```bash
uv sync
```
Playwright is not a project dependency; the driver gets it from uv on each call (`--with playwright`, first run downloads ~46 MB).

## Run (agent path)
```bash
D=.claude/skills/run-stock-lake/driver.py
uv run --no-project --with playwright python $D smoke     # queue status + read-only prod lake checks (~5 s)
uv run --no-project --with playwright python $D shots     # screenshot the RUNNING dashboard on :8765 (HTTP only)
```
`smoke` must end with `catalog: postgres (prod)` and `NVDA ... OK`. `ADJUSTMENT BROKEN` means prod `prices_adjusted` lost its split factors: stop and report. `LOCAL sqlite` means `.env` was not loaded. `smoke` doesn't check freshness (a stalled stage still passes): run lake-ops `status.py` for that.

To test dashboard code changes, start your own duckpond on an **isolated, empty** lake (prod env stripped, temp `DATA_DIR`), screenshot it, stop it:
```bash
uv run --no-project --with playwright python $D launch --port 8799
uv run --no-project --with playwright python $D shots --url http://127.0.0.1:8799 --out /tmp/stock-lake-shots/isolated --allow-empty
uv run --no-project --with playwright python $D stop --port 8799
```
Screenshots: `/tmp/stock-lake-shots/{home,lake,issues,stack,api}.png` (or `--out`). `shots` waits for each page's first data answer (home: `/api/status`, ~5 s on a fresh server), prints each page's title, text length, the home page's `rows in the pond`, console errors, failed requests and HTTP 4xx/5xx, and exits 1 if there were any or the home page shows 0 rows (`--allow-empty` for an isolated lake). **Open the PNGs and look at them.**

| command | does |
|---|---|
| `smoke` | `pipeline.py status` + read-only lake: table/view counts, AAPL bars, NVDA split check |
| `launch [--port 8799]` | creates an empty local catalog in `DATA_DIR=<tmp>` (prod env pinned empty), starts duckpond on it, waits for HTTP; prints pid, data dir and log |
| `shots [--url] [--out] [--allow-empty]` | Chrome headless 1440x1000: `/`, `/lake`, `/issues`, `/stack`, `/api`, each after its data loaded |
| `stop [--port 8799]` | SIGTERM to the listener on that port (never `pkill -f duckpond`: that kills the user's instance) |

Ad-hoc SQL: use the `stock-lake` MCP tools (`list_tables`, `describe_table`, `query`); they are read-only.

## Run (human path)
`nohup .venv/bin/python duckpond.py &` → http://localhost:8765. It loads `.env` and attaches prod read-only.

## Dashboards and remote URLs (this machine)
Duck Pond and Optlab listen on 0.0.0.0, so they're reachable over Tailscale; the Dagster UI binds 127.0.0.1 only. The MagicDNS host is `lake-box.example.ts.net` (IP `100.64.0.10`).

| Dashboard | Port | Start | Notes |
|---|---|---|---|
| Duck Pond (lake status) | 8765 | `nohup .venv/bin/python duckpond.py &` | `/` (Fresh? board, cron runs, box health, coverage heatmap: `/api/health/*`), `/lake`, `/issues`, `/stack`, `/api` |
| Duck Pond Catalog Explorer | 8765 `/catalog` | (part of duckpond) | every markets and web table/view: docs, columns, view SQL, freshness, 20 sample rows |
| Dagster UI (scheduled jobs, runs, Launchpad) | 3070 (127.0.0.1 only) | `docker compose -p lake-orch -f deploy/compose.yaml up -d --no-build` (normally always up; `deploy/README.md`) | Schedules tab: every scheduled job (all on Dagster since 2026-12-04); Runs tab: step logs |
| SQL editor (DuckDB UI) | 4213 (127.0.0.1 only) | container `lake-orch-sql-ui-1` (`deploy/README.md` "SQL editor") | read-only lake attach |
| Front door portal | 8700 (127.0.0.1 only) | container `portal` (`deploy/compose.workspace.yaml`) | one card per UI with up/down badges |
| Notebooks (marimo) | 2718 (127.0.0.1 only) | container `notebooks` (`deploy/compose.workspace.yaml`) | read-only `lake_ro` credentials; token `NOTEBOOKS_TOKEN` (never print it) |
| Optlab backtester and AI assistant | 8600 | `cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &` | Local-only `backtest/`; runbook `backtest/docs/DEBUGGING.md` |

None of them has auth. That's the user's choice for a trusted LAN or tailnet.

Tailnet HTTPS (set up 2026-11-23 with `tailscale serve --bg`; persistent, tailnet only, never `funnel`):
- Duck Pond: `https://lake-box.example.ts.net:18765` → 127.0.0.1:8765
- Optlab: `https://lake-box.example.ts.net:18600` → 127.0.0.1:8600
- Dagster UI: `https://lake-box.example.ts.net:13070` → 127.0.0.1:3070 (`tailscale serve --bg --https=13070 http://127.0.0.1:3070`)
- SQL editor `:14213` → 4213, notebooks `:12718` → 2718, portal `:8443` → 8700 (all `tailscale serve`, 2026-12-05)

The HTTPS ports differ from the app ports because Duck Pond and Optlab bind 0.0.0.0, so tailscaled can't also bind :8765/:8600 (Dagster keeps the same 1xxxx pattern). Check with `tailscale serve status`; remove with `tailscale serve --https=18765 off`. The home page's `/api/status` takes about 5 s, so give the first load a moment before deciding it's empty.

## Test
```bash
.venv/bin/python -m pytest -q
```
About 3–5 min, offline; `tests/conftest.py` pins the prod env vars empty, so tests use a local SQLite lake. Baseline 2026-12-05 (b27afdc): 305 passed, 20 skipped (opt-in `--prod` tests among them).

## Gotchas
- **The running dashboard can be older than the code.** The :8765 instance only serves the routes it had when it started: `/issues` returns 404 `no ducks here` on an instance started before that page existed. `shots` reports it as `HTTP 404 ... (stale server? restart it)`. Restarting it is the user's call: it's their process, and a restart re-syncs views into prod.
- **duckpond attaches the lake READ_ONLY** (since 2026-11-08 03:05; before that, `Snapshot._lake_tables` opened a writable `Lake()`, which re-synced that process's views into prod on every reconnect). An older long-running instance is still a writer until it restarts: check `ps -o lstart= -p <pid>`.
- **A read-only attach can't create a catalog,** so a duckpond pointed at a fresh `DATA_DIR` returns 500 on every `/api/lake/*`, `/api/issues/*` and `/api/stack/*` call. `launch` creates the empty catalog first.
- **Testing dashboard code against prod data (read-only):** from a worktree, `DATA_DIR=<main checkout>/data DUCKDB_TEMP_DIR=<scratch dir> nohup .venv/bin/python duckpond.py --port 8799 --host 127.0.0.1 &`. duckpond only reads `DATA_DIR` (queue, logs, heartbeat) and attaches the lake read-only; `DUCKDB_TEMP_DIR` keeps its spill dir out of the main checkout. `shots` captures the first viewport only: the home page's Fresh?/cron panels sit above the pond, box health and the coverage heatmap below the machinery row, so take a full-page Playwright screenshot to see them. Stop it with `fuser -k 8799/tcp`.
- **The isolated dashboard still shows the real workers.** Workers, machinery and the stack come from `/proc`, `ss` and SSH, not the lake, so `launch` shows the host's real backfill next to "0 rows in the pond". `/stack` also starts an SSH `weed filer.meta.tail` on ci-runners, which stops 2 min after the last viewer.
- **The pages poll forever,** so Playwright's `networkidle` never settles. The driver waits for the page's first API answer (`PAGES` in driver.py), then 1.5 s of rendering; a body-text check alone captured the home page at "0 rows" before `/api/status` answered.
- **`shots` makes the dashboard load every page's data:** a freshly restarted duckpond grows from ~50 MB to ~4.6 GB. Check memory first (lake-ops `status.py`, keep > 6 GB available); on 2026-11-29, with 5 GB available, a maintenance pass was OOM-killed right after a `shots` run.
- **`pipeline.py coverage` prints about 19 million scopes.** Pipe it through `head`; `smoke` skips it.
- **The isolated `/lake` page labels its SQLite catalog "Catalog · Postgres".** The label is cosmetic; the bucket path shows `/tmp/duckpond-isolated-*/lake/parquet/`.

## Troubleshooting
- **`no answer from api/... in 90 s`** on one page: its API call hangs (duckpond overloaded, lake unreachable). `curl -s -m 60 localhost:8765/<api>`; a 404 page body means a stale server (checked first).
- **`shots` lists `500 .../api/lake/overview`, `/api/issues/summary`, `/api/stack/live`** on an isolated instance: it was started without the catalog bootstrap, e.g. `duckpond.py` run by hand with an empty `DATA_DIR`. Use `driver.py launch`.
- **`ModuleNotFoundError: No module named 'playwright'`**: you ran the driver with `.venv/bin/python`. Use `uv run --no-project --with playwright python ...`.
