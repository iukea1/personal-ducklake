# 🐙 deploy/: the Dagster stack runbook (lake-orch)

> *Where the ducks clock in. Every scheduled job, every release, every "oops, roll it back".*

How to provision, release, roll back, stop and start the Dagster stack, and where its secrets live.

**Read this when** you ship merged code to the Dagster jobs, roll a release back, stop or start the stack, start or
stop a schedule, or need a port, service or secret name. The job list and steps, the cron fallback, maintenance,
backups and the web domain are in [docs/OPERATIONS.md](../docs/OPERATIONS.md).

**Update this when** you change a file in `deploy/`, a service, port, schedule or secret name.

| 🐙 Dagster jobs | 🚪 The front-door portal |
|---|---|
| ![Dagster jobs](../docs/screenshots/dagster-jobs.png) | ![Lake workspace portal](../docs/screenshots/portal.png) |
| ⏰ **Schedules** | 🌅 **A morning run** |
| ![Dagster schedules](../docs/screenshots/dagster-schedules.png) | ![A morning run](../docs/screenshots/dagster-morning-run.png) |

**Contents:** [What runs](#what-runs) · [Secrets layout](#secrets-layout) · [Provision](#provision) ·
[Release](#release) · [Rollback](#rollback) · [SQL editor](#sql-editor) ·
[Workspace](#workspace-front-door--notebooks) · [Stop, start, status, logs](#stop-start-status-logs) ·
[Schedules](#schedules) · [How it fits](#how-it-fits)

## What runs

Compose project `lake-orch` on this box (other projects, e.g. ledgerlight, share the Docker host, so everything here
is named `lake-orch` / `lake-*`):

| Service | Image | What |
|---|---|---|
| `dagster-webserver` | `lake-dagster:<sha>` | UI on 127.0.0.1:3070 (`DAGSTER_UI_PORT`; :3000 is ledgerlight's) |
| `dagster-daemon` | `lake-dagster:<sha>` | schedules, run queue, run monitoring; launches runs |
| `markets-code` :4000 | `lake-markets:<sha>` | location `markets` (`stock_lake/orchestration/markets.py`) |
| `platform-code` :4001 | `lake-markets:<sha>` | location `platform` (`stock_lake/orchestration/platform.py`) |
| `web-code` :4002 | `lake-markets:<sha>` | location `web` (`web_lake/orchestration.py`) |
| `web-collector` :8780 | `lake-collector:<sha>` | push collector for app events (`deploy/compose.collector.yaml`, rolls separately) |
| `sql-ui` :4213 | `lake-markets:<sha>` | read-only SQL editor (DuckDB UI) over `lake` + `web` (`deploy/compose.sqlui.yaml`, only with `SQLUI=1`; [SQL editor](#sql-editor)) |
| `notebooks` :2718 | `lake-markets:<sha>` | marimo notebooks with READ-ONLY lake credentials (`deploy/compose.workspace.yaml`, only with `WORKSPACE=1`; [Workspace](#workspace-front-door--notebooks)) |
| `portal` :8700 | `lake-markets:<sha>` | front door: links to every UI with up/down badges and key facts (same file and gate) |

- Every run gets its own container from `lake-markets:<sha>` (DockerRunLauncher) on the `lake-orch` network,
  labelled `dagster/run_id`, `dagster/job_name` and `stock-lake.project=lake-orch`, with its location's container context: `data/` and the repo `.env` (read-only) mounted, a
  memory ceiling (`MARKETS_MEM_LIMIT` 24g, `PLATFORM_MEM_LIMIT` 12g, `WEB_MEM_LIMIT` 4g); platform runs also get
  the Docker socket and the ci-runners ssh key. The container exits when its run ends.
- Isolation: every container of this stack is in compose project `lake-orch` on its own `lake-orch` bridge
  network (no other project's container joins it); on ci-runners the catalog (`ducklake`) and SeaweedFS
  (`seaweedfs`) are separate projects with their own networks. The exception that remains by design: the Dagster
  daemon, webserver and platform run containers mount `/var/run/docker.sock` (DockerRunLauncher and the prune job
  need the Docker API), which can reach every container on the host.
- Dagster's run/event/schedule storage is the `dagster` database on the ci-runners Postgres (the catalog's server).
  Compute logs: `data/dagster/compute_logs`.
- UI: http://127.0.0.1:3070 on this box; on the tailnet https://lake-box.example.ts.net:13070
  (`tailscale serve --bg --https=13070 http://127.0.0.1:3070`; off with `tailscale serve --https=13070 off`).
- Dagster libraries are only in the uv group `orchestration` (installed in the images, not in the host `.venv`).

| File | What |
|---|---|
| `compose.yaml` | webserver, daemon, the three code servers and their container contexts |
| `compose.collector.yaml` | `web-collector` (same project and network) |
| `compose.sqlui.yaml` | `sql-ui`, the SQL editor (same project and network; runs `LAKE_IMAGE`) |
| `compose.workspace.yaml` | `notebooks` + `portal` (same project and `lake-orch` network; runs `LAKE_IMAGE`) |
| `dagster.yaml`, `workspace.yaml` | instance config (queue limits, pools, run launcher, run monitoring) and code locations, baked into `lake-dagster:<sha>` |
| `Dockerfile.dagster` | webserver/daemon image; dagster versions come from that commit's `uv.lock` |
| `Dockerfile.lake` | lake image: code servers and every run |
| `Dockerfile.collector` | collector image |
| `release.sh` | build, `lake deploy`, pools, roll the stack and collector, prune images; `--rollback`; `--dry-run` |
| `provision_domain.sh` | Postgres role + database (+ bucket + S3 identity) on ci-runners; `--db-only`; `--dry-run` |
| `provision_readonly.sh` | read-only Postgres role + S3 identity `lake_ro` over the `ducklake`/`web_lake` catalogs and `lake`/`web-lake` buckets; `--dry-run` |
| `notebooks_env.py` | writes `notebooks.env` (gitignored, mode 600) from the repo `.env`'s non-secret settings + the `lake_ro` creds; `--token` adds `NOTEBOOKS_TOKEN` to `deploy/.env` |
| `ssh_config` | mounted into platform run containers as `/home/app/.ssh/config` |
| `.env.example` | names of every `deploy/.env` setting |

## Secrets layout

Names only; never print a value. `.claude/hooks/guard_bash.py` blocks printing `.env`, `deploy/.env` and
`deploy/.secrets/*`, and plain `docker compose ... config` (it prints secrets interpolated): validate with
`docker compose -p lake-orch -f deploy/compose.yaml --env-file deploy/.env config -q`.

| File | Holds | Read by |
|---|---|---|
| repo `.env` | lake catalog and S3 (`DUCKLAKE_PG`, `DUCKLAKE_DATA_PATH`, `PGPASSWORD`, `S3_*`), API keys, web catalog (`WEB_DUCKLAKE_PG`, `WEB_DUCKLAKE_DATA_PATH`, `WEB_PGPASSWORD`, `WEB_S3_*`), `WEB_INGEST_PG` + `WEB_INGEST_PGPASSWORD` (for the loader) | host processes; mounted read-only at `/app/.env` in every run container and in `release.sh`'s `lake deploy` |
| `deploy/.env` (mode 600) | `DAGSTER_POSTGRES_*`, `LAKE_REPO`, `SSH_DIR`, `DOCKER_GID`, `*_MEM_LIMIT`; `LAKE_IMAGE`, `DAGSTER_IMAGE`, `COLLECTOR_IMAGE` and their `_PREVIOUS` (written by `release.sh`); collector: `COLLECTOR_KEYS`, `COLLECTOR_BIND`, `WEB_INGEST_PG`, `WEB_INGEST_PGPASSWORD`; SQL editor: `SQLUI=1` (gate), optional `SQLUI_ORIGINS`, `SQLUI_BIND`, `SQLUI_MEM_LIMIT`, `SQLUI_MEMORY_LIMIT`; workspace: `WORKSPACE=1` (gate), `NOTEBOOKS_TOKEN`, optional `NOTEBOOKS_ORIGINS`, `NOTEBOOKS_BIND`, `NOTEBOOKS_MEM_LIMIT`, `PORTAL_BASE`, `PORTAL_PORT` | compose interpolation, `release.sh` |
| `deploy/notebooks.env` (mode 600) | the notebooks container's lake settings with the READ-ONLY `lake_ro` credentials (written by `notebooks_env.py`) | `notebooks` (compose `env_file`) |
| `deploy/.secrets/NAME.env` (mode 600) | new credentials from `provision_domain.sh` | you: move the lines into the right `.env`, then delete the file |

No quotes around values (`docker run --env-file` keeps them literally). Secrets never go through Dagster run config
or container contexts: runs read the mounted `.env`.

## Provision

First setup of the stack (done 2026-12; redo on a new host):

1. `deploy/provision_domain.sh dagster --db-only --dry-run`, read the plan, then run it without `--dry-run`. It
   writes `deploy/.secrets/dagster.env` (the `DAGSTER_POSTGRES_*` lines).
2. `cp deploy/.env.example deploy/.env; chmod 600 deploy/.env`; move in the lines of `deploy/.secrets/dagster.env`
   and delete that file. Set `LAKE_REPO` (this checkout), `SSH_DIR` (holds `ci-runners_ed25519` and `known_hosts`),
   `DOCKER_GID` (`getent group docker`), optionally the `*_MEM_LIMIT`s.
3. First release on a host: `docker builder prune` (the build cache held ~21 GB), then
   `deploy/release.sh --dry-run` and `deploy/release.sh`.

A new domain's lake: `deploy/provision_domain.sh NAME` creates role `NAME`, database `NAME_lake`, bucket
`NAME-lake` and an S3 identity `NAME` limited to that bucket; `--db-only` creates only role and database `NAME`.
It is idempotent and rotates nothing. Then:

- move `deploy/.secrets/NAME.env` into the repo `.env` (catalog settings under the domain's env prefix, see
  `lakekit/domain.py`) or `deploy/.env`, and delete it;
- register the domain: an entry in `[project.entry-points."lakekit.domains"]` (and `lakekit.registry.BUILTIN`),
  then `lake deploy --domain NAME` (release.sh deploys every registered domain whose `{PREFIX}DUCKLAKE_PG` is set);
- add a `DomainOps` spec in `lake_dagster/domain_jobs.py` (maintain jobs, and its databases for `catalog_backup`;
  a missing database fails the backup, so provision first);
- regenerate the code location files: `python -m lake_dagster.manifest workspace --write` and
  `python -m lake_dagster.manifest compose --write` (pin a port in `lake_dagster/locations.py` `PINNED` if needed);
  `tests/deploy` fails if they are stale. Services and pools reach `release.sh` from the manifest.

The web domain was set up this way (`provision_domain.sh web` and `provision_domain.sh web_ingest --db-only`); see
[OPERATIONS "Web domain (app events)"](../docs/OPERATIONS.md#web-domain-app-events).

## Release

```bash
deploy/release.sh --dry-run     # the plan, nothing changed
deploy/release.sh [SHA|REF]     # default origin/main (after git fetch); release only merged commits
```

What a release does, in order:

1. `git archive` the commit into a scratch dir outside the repo (never the shared working tree).
2. Build `lake-markets:<sha12>`, `lake-dagster:<sha12>` (dagster versions from that commit's `uv.lock`) and
   `lake-collector:<sha12>`.
3. Run `lake deploy` and `lake deploy --domain web` from the new image (views and comments; web only once
   `WEB_DUCKLAKE_PG` is set).
4. Set the pools `maintenance`, `gold_writer`, `web_gold` to 1 (`dagster instance concurrency set`).
5. Record the images in `deploy/.env` (old ones become `_PREVIOUS`).
6. `docker compose up -d --no-build` the code servers, webserver and daemon.
7. Start `web-collector` if `deploy/.env` has `COLLECTOR_KEYS` and `WEB_INGEST_PG`.
8. Start `sql-ui` on the new lake image if `deploy/.env` has `SQLUI=1`.
9. Remove release-tagged images other than current and previous.

Rules around a release:

- Dagster runs use the released image, not this checkout. A merged change reaches Dagster jobs only after a
  release; `ship.sh sync-main` updates this checkout (and runs `lake deploy`) for host processes (workers,
  duckpond, Optlab).
- Release when no run is active (`docker ps --filter label=dagster/run_id`, or the UI's Runs) and outside the
  long jobs' windows (nightly 21:05 ET until the 08:50 blackout; morning 09:05 ET; weekly from Saturday 06:05 ET).
  A code-server restart fails runs in flight.
- Schedules started or stopped by hand keep that state across releases; `default_status` applies only to a
  schedule never touched.

## Rollback

```bash
deploy/release.sh --rollback [--dry-run]
```

What a rollback does, in order:

1. Run `lake deploy` from the previous image (views go back too).
2. Swap `LAKE_IMAGE` / `DAGSTER_IMAGE` with their `_PREVIOUS` values and restart the stack.
3. Roll the collector back too when `COLLECTOR_IMAGE_PREVIOUS` is set (skipped otherwise).

- Only one step back is kept.
- To move a single job back to cron instead, see
  [OPERATIONS "Cutover and fallback, per job"](../docs/OPERATIONS.md#cutover-and-fallback-per-job).

## SQL editor

`sql-ui` serves the DuckDB UI (notebooks, catalog browser, result grid) over one long-lived DuckDB connection with
the markets catalog as `lake` and the web catalog as `web`, both attached READ_ONLY (`stock_lake/sqlui.py`). A
catalog whose `{PREFIX}DUCKLAKE_PG` is unset in the repo `.env` is skipped (logged).

```bash
mkdir -p data/sqlui                                                      # notebooks; once, as uid 1000
echo SQLUI=1 >> deploy/.env                                              # gate: release.sh rolls it from now on
docker compose -p lake-orch -f deploy/compose.sqlui.yaml --env-file deploy/.env up -d --no-build sql-ui   # start / restart
docker compose -p lake-orch -f deploy/compose.sqlui.yaml --env-file deploy/.env stop sql-ui              # stop
docker compose -p lake-orch logs -f sql-ui
docker exec lake-orch-sql-ui-1 python -m stock_lake.sqlui --check       # KO price rows, web events, .env refused
tailscale serve --bg --https=14213 http://127.0.0.1:4213                 # tailnet; off: tailscale serve --https=14213 off
```

- URL: http://127.0.0.1:4213 on this box; on the tailnet https://lake-box.example.ts.net:14213.
- The `ui` extension listens on localhost only (container port 4214; it has no bind-address setting) and refuses
  any POST whose Origin isn't `http://localhost:<its port>`. sqlui.py puts a small proxy in front on :4213 that
  rewrites Origin (and Referer) to the UI's own, only for the origins in `SQLUI_ORIGINS` (default the tailnet URL
  above) and localhost/127.0.0.1:4213; any other site's request reaches the UI unchanged and gets 401. Serving it
  under another hostname or port means adding that origin to `SQLUI_ORIGINS`.
- The page itself comes from https://ui.duckdb.org (the extension proxies its GETs there, `ui_remote_url`), so the
  editor needs internet; queries run in the container.
- Notebooks: `~/.duckdb/extension_data/ui/ui.db` in the container = `data/sqlui/ui.db` on the host. Copy that file to
  back them up.
- Sandbox: the extensions (`ui`, `autocomplete`, `icu`, `json`, `httpfs`; pre-installed in the lake image) load
  first, then `allowed_directories` = the catalogs' data paths + the notebook folder, `enable_external_access =
  false`, `lock_configuration = true`. `read_csv('/app/.env')`, any other local file, a new ATTACH and any SET of
  those settings fail; writes to `lake`/`web` fail (read-only attach). The memory database is writable (scratch
  tables vanish on restart).
- One process for every browser tab: a heavy query slows the others. `mem_limit` 6g (`SQLUI_MEM_LIMIT`), DuckDB
  `memory_limit` 4GB (`SQLUI_MEMORY_LIMIT`).
- `release.sh --rollback` doesn't restart `sql-ui` (it has no image of its own); run the `up -d` above after a
  rollback to put it on the previous lake image.

## Workspace (front door + notebooks)

Two services in `deploy/compose.workspace.yaml`, both on `LAKE_IMAGE`, rolled by `release.sh` once `deploy/.env` has
`WORKSPACE=1` and `deploy/notebooks.env` exists.

- `portal` (`stock_lake/portal.py`, stdlib): one page on 127.0.0.1:8700 with a card per UI (Dagster, SQL editor,
  Notebooks, Duck Pond incl. /catalog and /lake, Optlab, web collector) and the docs on GitHub. Each card has an
  up/down badge from a server-side check (`/server_info`, `/info`, `/health`, `/readyz` on the stack's service
  names; `/` of duckpond and Optlab through `host.docker.internal`), cached 30 s. The facts strip: lake size (the last `lake_size_guard` measurement in
  `data/logs/maintain_loop.log`), Dagster schedules RUNNING/STOPPED, the newer of the last Dagster run and the last
  cron run (`data/logs/morning.log`, `nightly.log`) of morning and nightly, and `data/check_data_last.json`'s errors.
  On the `lake-orch` network like the rest of the stack (host network until 2026-12-06), published on
  127.0.0.1:8700 only; read-only root and `data/` mount, no inputs. Links use `PORTAL_BASE`
  (default the tailnet host) plus each tailnet port; `PORTAL_<KEY>_URL` / `_CHECK` override one.
- `notebooks` (`stock_lake/notebooks.py`): `marimo edit` on `data/notebooks/` (bind), 127.0.0.1:2718, `mem_limit` 8g,
  DuckDB `memory_limit` 4GB. Login with `NOTEBOOKS_TOKEN` (handed to marimo on stdin and removed from the env before
  marimo starts). `NOTEBOOKS_ORIGINS` (default the :12718 tailnet origin) is the WebSocket origin allow-list. The
  tracked starters in `notebooks/` (`lake_starter.py`: markets, web, a cross-catalog join, time travel) are copied
  into `data/notebooks/` when absent; an edited copy is never overwritten.

Security model: a notebook runs arbitrary Python, so DuckDB's sandbox can't keep it from reading files or env vars.
The container therefore never sees the repo `.env` (read-write catalog and S3 keys, API keys). It gets only
`deploy/notebooks.env`: the catalogs' host/port/dbname and data paths plus the credentials of the Postgres role
`lake_ro` (CONNECT, USAGE, SELECT and default SELECT on future tables in `ducklake` and `web_lake`;
`default_transaction_read_only = on`) and the SeaweedFS identity `lake_ro` (only `Read` + `List` on `lake` and
`web-lake`). A write through any path (DuckDB, psycopg, boto) is refused by Postgres or S3.

Integrator steps (once):

```bash
deploy/provision_readonly.sh --dry-run          # read the plan: role, grants per database, s3.json identity
deploy/provision_readonly.sh                    # creds -> deploy/.secrets/lake_ro.env (mode 600)
python3 deploy/notebooks_env.py --token         # deploy/notebooks.env (mode 600) + NOTEBOOKS_TOKEN in deploy/.env
echo WORKSPACE=1 >> deploy/.env                 # gate
deploy/release.sh --dry-run && deploy/release.sh   # or, on the current LAKE_IMAGE:
mkdir -p data/notebooks && docker compose -p lake-orch -f deploy/compose.workspace.yaml --env-file deploy/.env up -d --no-build notebooks portal
tailscale serve --bg --https=12718 http://127.0.0.1:2718   # notebooks; off: tailscale serve --https=12718 off
tailscale serve --bg --https=8443 http://127.0.0.1:8700    # portal;    off: tailscale serve --https=8443 off
```

Then prove the credentials are read-only (each write must fail with a permission error, the reads must work):

```bash
docker exec -i lake-orch-notebooks-1 python - <<'PY'
import os, duckdb
from lakekit import reader
from stock_lake.domain import DOMAINS
db = reader.open([d for d in DOMAINS.values() if d.pg_dsn()], sandbox=False, require_shared=True)
print('read KO rows:', db.execute("SELECT count(*) FROM lake.prices WHERE symbol = 'KO'").fetchall()[0][0])
print('read web events:', db.execute('SELECT count(*) FROM web.bronze.events').fetchall()[0][0])
pg = duckdb.connect()   # the markets catalog database itself, as lake_ro (libpq takes PGPASSWORD from the env)
pg.execute('INSTALL postgres; LOAD postgres')
pg.execute(f"ATTACH '{os.environ['DUCKLAKE_PG']}' AS pg (TYPE postgres)")
for con, sql in ((pg, 'CREATE TABLE pg.public.ro_probe (x INT)'),
                 (pg, 'DELETE FROM pg.public.ducklake_metadata WHERE false'),
                 (db, "COPY (SELECT 1 AS x) TO 's3://lake/ro_probe.parquet'")):
    try:
        con.execute(sql)
        print('NOT REFUSED:', sql)
    except Exception as e:  # noqa: BLE001
        print('refused:', sql[:45], '->', str(e).splitlines()[0][:100])
PY
```

The S3 write runs on `db` (sandbox off), whose S3 secret holds the `lake_ro` keys. Expect three
`refused` lines (Postgres: permission denied / read-only transaction; S3: 403 AccessDenied) and no `NOT REFUSED`.

- URLs: portal https://lake-box.example.ts.net:8443, notebooks …:12718 (log in with `NOTEBOOKS_TOKEN`
  from `deploy/.env`).
- Back up `data/notebooks/` like `data/sqlui/` (plain `.py` files; they can also be committed under `notebooks/`).
- `release.sh --rollback` doesn't restart the workspace; run the `up -d` above after a rollback.
- Rotating the read-only password: `ALTER ROLE lake_ro PASSWORD ...` on ci-runners, update the line in
  `deploy/.secrets/lake_ro.env`, rerun `notebooks_env.py`, then `up -d --force-recreate notebooks`.

## Stop, start, status, logs

Status and logs, stop, start (one block; run the lines you need):

```bash
docker compose -p lake-orch ps                                     # services
docker ps -a --filter label=dagster/run_id                         # run containers (exited ones live 24 h)
docker compose -p lake-orch logs -f dagster-daemon                 # daemon; step output is in the UI
docker compose -p lake-orch -f deploy/compose.yaml --env-file deploy/.env stop          # runs in flight fail; queued ones wait
docker compose -p lake-orch -f deploy/compose.yaml --env-file deploy/.env up -d --no-build
docker compose -p lake-orch -f deploy/compose.collector.yaml --env-file deploy/.env up -d --no-build web-collector
curl -s 127.0.0.1:8780/readyz                                       # collector + its database
```

Stopping the stack stops every scheduled job (they all run on Dagster). Before a long stop, put the markets jobs
back on cron ([OPERATIONS "Cutover and fallback, per job"](../docs/OPERATIONS.md#cutover-and-fallback-per-job)).

## Schedules

All schedules run in America/New_York. Each location's list, with its default status in code. The live state is
what the CLI shows: on 2026-12-05 **every schedule below was RUNNING** (started by hand; a schedule once started or
stopped keeps that state across releases). Job details: [OPERATIONS "Scheduled jobs"](../docs/OPERATIONS.md#scheduled-jobs).

| Location | Schedule → job | When (ET) | Default |
|---|---|---|---|
| markets | `morning_schedule` → `morning` | weekdays 09:05, max 90 min | stopped |
| markets | `option_snapshots_schedule` → `option_snapshots` | weekdays 15:30, max 2 h | stopped |
| markets | `nightly_minute_bars_schedule` → `nightly_minute_bars` | weekdays 21:05, max 14 h | stopped |
| markets | `weekly_schedule` → `weekly` | Saturday 06:05, max 48 h | stopped |
| markets | (none) → `backfill` | Launchpad only | |
| platform | `maintain_small_15min` → `maintain_small` | :20 :35 :50, max 30 min | stopped |
| platform | `maintain_full_hourly` → `maintain_full` | :05, max 3 h | stopped |
| platform | `lake_size_guard_15min` → `lake_size_guard` | :10 :25 :40 :55, max 10 min | stopped |
| platform | `catalog_backup_daily` → `catalog_backup` | 02:30, max 1 h | running |
| platform | `prune_run_containers_hourly` → `prune_run_containers` | :17, max 15 min | running |
| web | `load_web_events_10min` → `load_web_events` | every 10 min, max 30 min | stopped |
| web | `maintain_web_hourly` → `maintain_web` | :45, max 1 h | stopped |
| markets | `markets_asset_checks_morning` / `_evening` → `markets_asset_checks` | weekdays 09:50 / 22:15, max 30 min | stopped |
| web | `web_asset_checks_hourly` → `web_asset_checks` | :25, max 15 min | stopped |

The asset-check jobs are read-only and need no pool.

Start or stop a schedule from the CLI:

```bash
W='-w /opt/dagster/dagster_home/workspace.yaml'
docker exec lake-orch-dagster-webserver-1 dagster schedule list  $W -l markets     # or platform, web
docker exec lake-orch-dagster-webserver-1 dagster schedule start <schedule> $W -l <location>
docker exec lake-orch-dagster-webserver-1 dagster schedule stop  <schedule> $W -l <location>
```

The UI's Schedules tab does the same; Launchpad runs a job by hand (with run config, e.g. `backfill`'s `workers`).

## How it fits

- One run per job at a time: every job carries a `lake/job` tag and `dagster.yaml` limits each value to one run
  (`applyLimitPerUniqueValue`), so morning never queues behind weekly; at most 8 runs overall.
- Pools work per op (`granularity: op`, default limit 1): `gold_writer` (markets `derive`, `build_gold`,
  `build_iv_daily`), `maintenance` (maintain_small/full, maintain_web) and `web_gold` (web gold, so it never waits
  on markets derive). A blocked op waits inside its run.
- `dagster/max_runtime` is set per job; run monitoring fails a run whose container died (no resume).
- Each location's `container_kwargs` replace the launcher's per key (shallow merge), so each lists its full
  `volumes`. `mem_limit` is a ceiling; DuckDB memory per step is `DUCKDB_MEMORY_LIMIT`.

- `prune_run_containers` (hourly) removes exited run containers older than 24 h, only those labelled
  `dagster/run_id` that belong to this stack (`stock-lake.project=lake-orch`, or on the `lake-orch` network), and
  dangling lake images; `release.sh` keeps the current and previous release images.

When a run misbehaves: [docs/DEBUGGING.md](../docs/DEBUGGING.md) §25.2 (Dagster runs), §25.1 (release gate), §26 (web
domain, collector).
