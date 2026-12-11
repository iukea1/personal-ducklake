---
name: lake-ops
description: Operate the running stock-lake pipeline - status and % done, stale tables, whether the morning/nightly/weekly runs (cron or Dagster) worked, the Dagster UI and schedules, workers and backfill (add workers, DuckDB memory, Alpaca rate caps), catch-ups and re-seeds, restarting the duckpond (8765) or Optlab (8600) dashboards and their URLs, lake size, small/orphan files and maintenance, and watching long jobs. Use whenever the user asks "check status", "what is going on", "where are we at", "are the backfill jobs still running", "is the lake fresh", "what's stale", "did the nightly run work", "give me the url", "restart the dashboard", "add N workers", "give duckdb 16gb", "limit it to 30 requests a minute", "do we have more data to seed", "catch up", "size of the data lake", "optimize ducklake", "orphan files" or "monitor this run", even if they name no script.
---

# lake-ops

Keep this current: update it when a schedule, job, port, worker command line or `scripts/status.py` output changes.
Where each job runs and the stack itself are documented in `docs/OPERATIONS.md` and `deploy/README.md`; link, don't copy.

Answer from `scripts/status.py` (this skill's) first; it is read-only and covers most questions in one call. Everything else
here writes (seed, worker, derive, requeue, restart, maintenance): run it only when the user asked for that
action: they write to the shared prod lake (views only change through `lake deploy`, CLAUDE.md). When a terse request is
ambiguous ("more workers": for which stage? "restart it": which process?), ask once, then act.

```bash
S=.claude/skills/lake-ops/scripts      # run everything from the repo root
```

## 1. Status

```bash
.venv/bin/python $S/status.py              # 3-25 s: processes, ports + URLs, memory, queue, freshness, cron logs, crontab
.venv/bin/python $S/status.py --no-lake    # 1-2 s, no lake attach;  --json;  --since <UTC ISO> sets the done/% window
```

Reply with a short table: what runs (role, pid, uptime, stages), progress (done, %, jobs/min, ETA), STALE tables
and why, problems. How to read it:

| Field | Means |
|---|---|
| queue `ready` / `deferred` | claimable now / waiting out a rate limit or commit conflict (no attempt spent) |
| `stale lease` | `running`, but its worker died: reclaimed after the 30-min lease, costing an attempt (§3 requeues it free) |
| `retry` / `failed` | handler errors; `last error` shows the newest; `lake retry-failed` requeues failed (on request) |
| `%` | done since `--since` (default 24 h) / (done + left); per run only if the run started inside the window |
| `ETA` `no progress 10m` | jobs queued, none finished in 10 min: no worker for the stage, the worker is on older jobs of another stage (oldest first), or a blackout |
| freshness `STALE` | newest value older than `contracts.FRESHNESS` allows: its schedule missed runs (§2). Trust max dates, not "jobs done" |
| cron `ended without its final line` | the script (or its Dagster run) died, was killed or hit `max_runtime`; `nonzero exits` lists failed steps |
| maintain_loop `Killed` | an OOM-killed maintenance pass (box memory); the Dagster maintenance jobs log to the same file |
| memory < 6 GB available | don't start servers, builds or Playwright; old `mcp_lake` processes can hold GBs (the user's, never kill) |

status.py's `## Dagster` section lists active runs (job, status, started, run id, container) and every location's
schedules, RUNNING vs STOPPED (`web` included). Ports probes 3070 (dagster) and 8780 (web-collector `/readyz`).
A process inside a run container shows cwd `dagster:<job>`. "Last cron runs" counts a job as RUNNING while its `.sh`
or its Dagster job (morning, nightly_minute_bars → nightly, weekly, option_snapshots) runs. The maintenance line reads
`maintenance: Dagster schedules (RUNNING: ...)`, `maintain_loop.sh`, or NOTHING / unknown (Dagster down). Read-only
helper: `.venv/bin/python stock_lake/ops/dagster_state.py [--busy|--json]` (GraphQL at `DAGSTER_GRAPHQL_URL`, else
`http://127.0.0.1:${DAGSTER_UI_PORT:-3070}/graphql`; prints nothing active if Dagster is down). Since 2026-12-04
every scheduled job runs from Dagster and `crontab -l` has no active lines; the `.sh` scripts stay as a manual
fallback until the 2026-12-11 removal pass (ROADMAP). Raw checks:

```bash
DX='docker exec lake-orch-dagster-webserver-1 dagster'; W='-w /opt/dagster/dagster_home/workspace.yaml'
$DX schedule list $W -l markets      # morning, option_snapshots, nightly_minute_bars, weekly + 2 asset-check schedules: all RUNNING
$DX schedule list $W -l platform     # maintain_small/full, lake_size_guard, catalog_backup, prune: all RUNNING
$DX schedule list $W -l web          # load_web_events, maintain_web, web_asset_checks: all RUNNING
docker ps --filter label=dagster/run_id --format '{{.Names}}\t{{.Status}}\t{{.Label "dagster/job_name"}}'   # runs in flight
docker compose -p lake-orch ps       # webserver, daemon, markets-code, platform-code all Up
```
Run history, step logs and failures: the UI (§4 URLs), Runs tab. A STOPPED schedule, or an uncommented
`crontab -l` line for the same job (it would double-run), is a problem to report.

Deeper reads: `docs/OPERATIONS.md` "Scheduled jobs" (where each job runs, cutover and fallback), `deploy/README.md` (the stack: release, rollback, schedule start/stop); `docs/DEBUGGING.md` §21 (freshness), §16 (dashboard pages), §25.2 (Dagster run failures), §26 (web domain); `docs/ETL.md` §3 (job lifecycle, who
runs what). `pipeline.py coverage` prints ~19M lines (pipe it to `head` or use `--scope`) and never
`count(*)` the coverage table (63M rows in a 22 GB `jobs.sqlite`).

## 2. Freshness and catch-up

Before catching up, check Processes and Dagster runs in flight (§1): a running nightly/weekly *is* the catch-up, and
its tables stay STALE until it ends (minute gold is built last). Catch up by launching the job from the UI
(Launchpad, job `morning` / `option_snapshots` / `nightly_minute_bars` / `weekly`): one run per job at a time, so it
can't double up. The `FORCE=1` scripts below are the fallback (until 2026-12-11); never start one while a Dagster run
of the same job is active.

| STALE group (status.py `schedule`) | Catch up, on request | Notes |
|---|---|---|
| morning: prices, option_bars, index_prices, treasury_yields, actions, news, trading_calendar, option_contract_observations | Launchpad, job `morning` (~25 min); fallback `FORCE=1 scripts/morning.sh >> data/logs/morning.log 2>&1`, or one stage: `pipeline.py seed treasury --start <newest>` then `pipeline.py worker --stages treasury --max-jobs 0` | seeds look back 10 days (bars), 30 (treasury, actions), 7 (news): an older gap needs `--start`. Open interest (`option_contract_observations`) has no history: a missed day is lost |
| morning gold: iv_daily, market_breadth_daily, spy_skew_daily, implied_correlation_daily, option_volume_daily, news_mentions_daily, corporate_events, option_greeks_daily, holdings_option_candidates | `scripts/derive.py`; `scripts/build_iv_daily.py --days N`; `scripts/build_gold.py --tables T` | fix their inputs first; `build_gold.py --dry-run` is read-only |
| snapshots: options_eod | Launchpad, job `option_snapshots`; fallback `FORCE=1 scripts/option_snapshots.sh >> data/logs/option_snapshots.log 2>&1` | works only 15:00-16:59 ET on the session day; a missed day is lost |
| nightly: option_bars_1m, stock_bars_1m, option_intraday_daily, stock_bars_1h | Launchpad, job `nightly_minute_bars`; fallback `FORCE=1 nohup scripts/nightly.sh >> data/logs/nightly.log 2>&1 &` (only with no Dagster run of it active) | stops at the 08:50 ET blackout and resumes the next night; minute gold runs at its end (`derive.py --only option_intraday_daily,stock_bars_1h`) |
| weekly: securities, SEC tables, Yahoo tables | Launchpad, job `weekly`; fallback `FORCE=1 nohup scripts/weekly.sh >> data/logs/weekly.log 2>&1 &` | 15-20 h, capped at 48 h, mostly Yahoo |

Afterwards: `lake check --quick --summary` (`lake` = `.venv/bin/python -m stock_lake.cli` until `uv sync` installs it;
one-shot only: workers, backfill and duckpond keep their old command lines, which the patterns below match) (read-only; only failing checks print; exit 1 =
a human must act), then status.py. Confirm the new session in the tables (max dates) and an empty `retry`/`failed`
queue: a worker exits 0 even when every job 403'd into retry, and the gold steps after it then rebuild on old inputs.

Seed traps:
- `--start` defaults to 1970; only option_bars, the minute stages, news and index_prices have floors. Always pass `--start` to actions, treasury and prices.
- `--from-lake` takes `--limit 100` ids by default: pass `--limit 100000` and a batch (`--batch 100` prices, `50` Yahoo and asset_lookup, `10000` option_bars).
- `seed --from-lake`, `worker` and `depth` open a writable Lake (a deploy). `seed_minute_bars.py --dry-run` only counts jobs.
- `worker` stops after 25 jobs by default: pass `--max-jobs 0`. Without `--loop` it also exits when only deferred jobs remain.
- "Do we have more data to seed?": seeds enqueue only uncovered windows, so re-seeding is safe; compare the depth wanted (prices 2016+, option_bars 2024-02+, minute bars 2024+) with the lake's (`pipeline.py depth --symbol X` is a writer; prefer an MCP `min()/max()` query).

## 3. Workers and backfill: add, retune, restart

Facts that decide the answer:
- Alpaca allows 200 requests/min per account, shared by every Alpaca process (`collectors.pace`, `ALPACA_MAX_RPM=195`). More Alpaca workers add nothing: raise batch sizes or `--threads` (overlaps fetch and load in one process). Cap one process with `ALPACA_PROCESS_RPM=30` in its env; lowering `ALPACA_MAX_RPM` instead slows every worker (it is the shared slot gap).
- SEC: one worker (rate limit; a 403 block lasts ~10 min). Yahoo: throttled, ~2 s a call; weekly runs two workers.
- DuckDB memory is per process (`DUCKDB_MEMORY_LIMIT`, default 4GB). `backfill.py --duckdb-memory-gb` is a **total** split evenly across its workers. The box has ~42 GB, ~11 GB resident: check memory first.
- Minute stages aren't claimed during `pipeline.MINUTE_BLACKOUT` (weekdays 08:50-09:40 and 15:20-17:05 ET); a worker without `--loop` exits there.
- The weekly job's drain steps (`lake_dagster/plan.py` `drain`, like weekly.sh's) rerun a worker 60 s after it exits while its stages have jobs, so killing one weekly worker only restarts it.

Steps (each on the user's request):
1. Record the baseline: status.py (pids, jobs/min, ETA).
2. Stop, with anchored patterns only (an unanchored `pkill -f` matches your own shell). **These host patterns also
   match workers inside Dagster run containers** (same uid 1000, argv relative to `/app`): run `pgrep -af <pattern>`
   first and check each pid's cwd (`readlink /proc/<pid>/cwd`: `/app` = a Dagster run; status.py shows `dagster:<job>`).
   Stop a Dagster run's workers by terminating the run, not by `pkill`:
   - one worker: `pkill -f '^\.venv/bin/python pipeline\.py worker --stages option_bars_1m,stock_bars_1m'`
   - backfill: `pkill -f '^\.venv/bin/python scripts/backfill\.py'` (it stops its workers, then starts a final maintenance pass)
   - a whole weekly run started from the `.sh` fallback: `kill -TERM -- -$(pgrep -f '^timeout --kill-after=5m 48h bash scripts/weekly\.sh')` (its process group)
   - a Dagster run (any job, incl. `backfill`): UI → Runs → Terminate. Its workers run in the run's container: never
     `pkill` them from the host (the run would retry or fail without a record of why).

   Workers don't trap SIGTERM. A job loads in one DuckLake commit, so it landed or didn't; its queue row stays `running`.
3. Requeue those rows without spending an attempt (what `Queue.defer` does), once `pgrep` shows no worker left for the stages:
   ```bash
   .venv/bin/python - option_bars_1m,stock_bars_1m <<'EOF'
   import sqlite3, sys
   st = sys.argv[1].split(',')
   db = sqlite3.connect('data/jobs.sqlite', timeout=30, isolation_level=None)
   now = "strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')"
   print('requeued', db.execute(f"""UPDATE jobs SET status='pending', attempts=max(attempts-1, 0), leased_until=NULL,
       lease_token=NULL, next_run={now}, updated_at={now}
       WHERE status='running' AND stage IN ({','.join('?' * len(st))})""", st).rowcount)
   EOF
   ```
   Alternatively, wait 30 min: the expired lease is reclaimed at the cost of one of 5 attempts.
4. Restart under nohup:
   - backfill pools (`alpaca`; `sec` = sec,treasury,yfinance; `yfinance` = treasury,yfinance):
     `nohup .venv/bin/python scripts/backfill.py --no-seed --workers alpaca=1,sec=1,yfinance=2 --duckdb-memory-gb 16 >> data/logs/backfill.log 2>&1 &`,
     or the Dagster job `backfill` from the Launchpad (config `ops: {backfill_plan: {config: {workers: "alpaca=1,sec=1,yfinance=2", seed: false, duckdb_memory_gb: 16}}}`;
     no maintenance of its own, the platform jobs do it; worker logs `data/logs/worker-<pool>-<n>.log`)
   - one worker: `DUCKDB_MEMORY_LIMIT=8GB nohup .venv/bin/python pipeline.py worker --stages <stages> --loop --max-jobs 0 >> data/logs/worker-<name>.log 2>&1 &` (prefix `ALPACA_PROCESS_RPM=30` to throttle it)
   - minute bars: keep the command line's prefix (status.py and the fallback maintain_loop's guard match it): `nohup .venv/bin/python pipeline.py worker --stages option_bars_1m,stock_bars_1m --threads 10 --loop --max-jobs 0 >> data/logs/minute_bars.log 2>&1 &`
5. About 10 min later, rerun status.py and report the pid, log, jobs/min, rows/min and ETA against the baseline.

## 4. Dashboards

URLs come from status.py Ports. On the tailnet, duckpond is `https://lake-box.example.ts.net:18765` and Optlab is
`:18600`, and the Dagster UI (`deploy/`) is `:13070` (local `http://127.0.0.1:3070`). On the LAN, use `http://<host>:8765` and `:8600`. More in the run-stock-lake skill. duckpond has died
to OOM before, so check it's alive after heavy batches. Restart live only when asked:

```bash
# duckpond: attaches the lake READ_ONLY, so a restart deploys nothing
pkill -f '^\.venv/bin/python duckpond\.py$'; nohup .venv/bin/python duckpond.py >> data/logs/duckpond.log 2>&1 &
curl -s -m 90 -o /dev/null -w '%{http_code}\n' localhost:8765/api/status     # first answer ~5 s
# Optlab: backtest/CLAUDE.md's command; without flock -o every later restart hangs
flock -o /tmp/optlab-restart2.lock bash -c 'fuser -k 8600/tcp; sleep 1; cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &'
curl -s -m 60 -o /dev/null -w '%{http_code}\n' localhost:8600/api/meta
```
Then confirm real data with run-stock-lake's `driver.py shots` (the home page must show rows > 0).

Dagster stack (`deploy/README.md`): status `docker compose -p lake-orch ps`, daemon log
`docker compose -p lake-orch logs -f dagster-daemon`. Restart only when asked, and only with no run in flight (§1):
`docker compose -p lake-orch -f deploy/compose.yaml stop` / `... up -d --no-build` (runs in flight fail; queued
runs wait). New code reaches it only through `deploy/release.sh` (ship-change), never by restarting.

## 5. Storage

```bash
.venv/bin/python $S/lake_size.py [--disk] [--top 15] [--json]   # catalog only (1-2 s); --disk adds SeaweedFS du on ci-runners
```
- Maintenance runs on its own, as Dagster `platform` jobs: `maintain_small` merges files under 8 MB at :20/:35/:50 and `maintain_full` does a full pass at :05 (rewrite delete files, expire snapshots older than 72 h, clean up, delete orphans older than 2 h, SeaweedFS vacuum); both log to `data/logs/maintain_loop.log`. `backfill.py` does the same while it runs, and `data/maintain.lock` prevents overlap (a Dagster pass that finds it held exits 0). `maintain_loop.sh` is stopped; fallback (on request, after stopping the three platform maintenance/guard schedules): `nohup scripts/maintain_loop.sh >> data/logs/maintain_loop.log 2>&1 &`.
- For "optimize ducklake", there is usually nothing to do: small files right after a load (e.g. `financial_facts` during weekly) merge within 15 min. A manual full pass is `.venv/bin/python scripts/maintain_lake.py` (safe while workers run; exits if the lock is held).
- `maintain_lake.py --dry-run` still opens a **writable** Lake, so it isn't a read-only check. Use lake_size.py.
- Disk above catalog live + retired means orphans, unvacuumed volumes and volume overhead; the next full pass frees most of it. `--keep-hours 0` frees retired files at once but ends time travel (`scripts/rollback_gold.py`, backtest replays), so ask first.
- Above 150 GB on `/srv/seaweedfs`, `lake_size_guard` (every 15 min) writes `data/stop_minute_bars` (`created-by: lake_size_guard`), so minute workers stop claiming, and removes it once back under; backfill.py stops on its own cap.
- Catalog backups: `catalog_backup` dumps `ducklake`, `dagster`, `web_lake` and `web_ingest` daily at 02:30 ET to `ci-runners:/srv/ducklake-backups/daily/` (verified, 14 kept); restore in `docs/OPERATIONS.md` "Catalog backups and restore".

### Catalog Postgres (major upgrades, restarts)
The catalog is `postgres:19` in container `ducklake-postgres-1` on ci-runners. The compose file is
`/opt/ducklake/docker-compose.yml` (root-only) and the data is in `/srv/ducklake-pg19`. It went from 17 to 19 on 2026-11-29.

For a major upgrade, run `sudo scripts/pg_major_upgrade.sh MAJOR --check` first: it takes backups and rehearses the
restore, with no downtime. Then run it without `--check`. Before the cutover, stop every writer on this host:
0. Stop the Dagster schedules that write (platform maintenance, and any markets job already cut over) and wait for
   runs in flight to end (§1), or stop the stack (`docker compose -p lake-orch -f deploy/compose.yaml stop`).
1. Hold the maintenance lock: `nohup flock data/maintain.lock sleep 3600 &`. To release it later, kill the `sleep`, not the
   `flock`: the lock fd lives in the child.
2. Freeze any running weekly/nightly drain loop on the host (cron runs) with `kill -STOP <drain bash pids>` so it can't start workers against a
   half-restored catalog.
3. Stop the `pipeline.py worker` processes.

After the cutover:
- `kill -CONT` the drain loops; they restart their workers by themselves.
- Restart duckpond and Optlab.
- The MCP servers reconnect on their next query.

Backups are in `/srv/ducklake-backups/<UTC timestamp>/`. To roll back, copy back the saved compose file and run
`docker compose up -d`; the old data dir is never touched.

## 6. Watching long jobs

- Up to 10 min inline: `$S/wait_job.sh [-m 9] PID|PATTERN LOG [REGEX_DONE]` (exit 0 done, 1 error lines, 2 still running, 3 not found). For a longer wait, run it with `run_in_background` and `-m 600`.
- A Dagster run: watch its job's log (`data/logs/<script>.log`, the same markers) or the UI's run page; it has ended when its container leaves `docker ps --filter label=dagster/run_id`.
- Hours (weekly, nightly catch-up, backfill): spawn a Haiku agent with `references/monitor_brief.md` filled in. It only reads; relay its report.

## 7. Quiet windows (ET)

| When | Runs | Implication |
|---|---|---|
| weekdays 08:50-09:40 | minute blackout; morning 09:05 (~25 min) | no restarts, merges, releases or heavy jobs |
| weekdays 15:00-17:05 | option_snapshots 15:30 (works only until 16:59); minute blackout from 15:20 | same |
| weekdays 21:05 until done (at the latest 08:50) | nightly minute bars | a restart of its worker ends the night's run |
| Saturday 06:05, up to 48 h | weekly | its workers restart themselves (drain) |
| :05, :20, :35, :50 | Dagster maintenance pass (writable Lake); `catalog_backup` 02:30 | a writer syncs views only when its code is the newest `lake deploy` release |
| any active Dagster run | `docker ps --filter label=dagster/run_id` | no `deploy/release.sh`, no stack restart |

Every job runs from Dagster (§1); the `.sh` fallbacks use the same times.

The quietest times are weekdays 10:00-15:00 and 17:05-21:00 ET.
