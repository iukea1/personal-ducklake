---
name: optlab-verify
description: Optlab's definition of done for any change under backtest/optlab or backtest/webapp (engine, API, UI) - baseline suite, tsc, build, a click-through on a test port at desktop and phone size - then, only when the user asks to ship, the rebuild and restart of the live app on :8600. Use whenever the user says "test the ui and check that logic flows", "verify the backtester", "build and ship", "keep building this out", "mobile friendly", "add a tab", "restart 8600" or asks "is the backtest app working", and after any edit under backtest/optlab or backtest/webapp, even if they don't mention testing.
---

# Optlab: verify, then ship

Keep this current: update it when `gate.sh`, `optlab_driver.py`, the case count or a default-run baseline changes.
Per-feature baselines live in `backtest/docs/DEBUGGING.md`; this skill is the gate and the ship procedure.

A `backtest/` change is done when the gate below passes, in order. Shipping (the live UI rebuild + the :8600 restart)
is a separate step that needs the user's word ("ship", "deploy", "restart 8600", "build and ship"). Runbook depth:
`backtest/docs/DEBUGGING.md` (§0 rules, §5 API, §8 frontend, §10 suite); commands: `backtest/CLAUDE.md`.

```bash
S=.claude/skills/optlab-verify/scripts                       # from the repo root
D="uv run --no-project --with playwright python $S/optlab_driver.py"   # Playwright from uv, system Chrome
```

## Where the change lives

The live :8600 server runs from the main checkout's `backtest/` and serves `webapp/frontend/dist/` fresh on every
request, so a build in the main checkout swaps the live UI under the old in-process API at once.

- **Not shipping yet:** work in a worktree. Link `backtest/.env` and `backtest/.tools` from the main checkout, run
  `npm ci` in `webapp/frontend`, then pass `--dir <wt>/backtest` to `gate.sh` and `--backtest-dir` to `launch`.
  In the main checkout `gate.sh` builds into a temp dir (dist/ untouched) unless you pass `--ship`.
- **Test servers** started from the main checkout save runs into the same `results/webapp/` (index, analysis store,
  journals) as :8600. Delete them (step 5) before stopping the server.

## Gate

1. **Suite, tsc, build:** `$S/gate.sh [--dir DIR]`. Runs `optlab.cli check -j 2` (84 cases, ~200-400 s), `tsc --noEmit`
   on `tsconfig.app.json` and `tsconfig.node.json`, then the build under `flock /tmp/optlab-build.lock`. Each
   step's exit code is captured separately and the script prints a PASS/FAIL table. Expect `84/84 cases passed,
   0 failed`, except the known drift: on 2026-12-05 `struct-box-spx-long` / `-short` missed only on Sharpe (3rd
   decimal, Treasury-rate revisions; `backtest/docs/DEBUGGING.md` §10), so 82/84 with those two; since 2026-12-06 `pf-acwi-aapl-fund-fees` also misses on `fund_expenses` /
   `avg_expense_ratio` (9,173.83 → 8,600.47: a lake expense-ratio refresh, the same on unchanged code; final equity
   unchanged), so 81/84 is the baseline (since 2026-12-06 incl. the 5 `quotes-*` cases); `opt-spy-put-default` and `defaults-options-empty` give $162,277.38 / 23 trades. Logs: `check.log`,
   `tsc.log` and `build.log` in the printed dir. `--skip-check` is only for UI-only edits; `-k` runs a partial
   suite that never counts as the gate.
2. **Memory:** `free -g` must show at least 8 GB available (`launch` refuses below that). While a prod refresh
   runs (a weekly or nightly Dagster run, a backfill), use `-j 1` for the suite, so a test run never OOM-kills an ETL
   worker. On 2026-11-29 a weekly SEC worker was killed while a test server ran. Run at most 3 agents with
   servers at once.
3. **Test server:** `$D launch --port 8641 [--backtest-dir DIR]` on ports 8640-8649. It binds 127.0.0.1, waits
   for `/api/meta` (SPY preloads in the background) and warns when `dist/` is older than the UI source.
4. **Click-through:** `$D shots --url http://127.0.0.1:8641 --out <scratchpad>/optlab-shots`.
   - Covers desktop 1440x900 and phone 390x844, in dark and light themes. For each target it reports console
     errors, failed requests, HTTP 4xx/5xx, horizontal scroll and the applied theme, and saves one PNG. It exits 1
     on any problem.
   - Default targets: `options,run,result:Equity,result:Trades,result:Journal,portfolio,market/overview`.
   - Add the tab you built (`result:<Label>`, `market/<id>`), or use `result:*,market/*` for a full pass.
   - `run` presses Ctrl+Enter once and asserts `$162,277`. Every later context restores that run.
   - **Logic flows:** `--config F` loads an `optlab.cli` config (options or portfolio) into the builder, and
     `run` must then show the config's `expect.final_equity` as the UI prints it. CLI and UI agree when
     `--config backtest/checks/baselines/ko-cc-rebuy.json` shows `$93,188`. For a new feature, run its config
     with `optlab.cli run` first, then pass the same file here.
   - **Open every PNG and look at it.** Check for a dimmed builder (a run still in flight), empty charts, clipped
     or overlapping text on the phone, unreadable light-theme colors, and 40 px touch targets.
5. **Delete the test runs:** `$D cleanup --url http://127.0.0.1:8641 --from <out>` reads `created_runs.json`.
   `--since ISO --dry-run` lists what a manual session created.
6. **Stop:** `$D stop --port 8641` stops the listener on that port only.

Report a table: suite (passed/total, snapshot), tsc, build, shots (screenshots, problems), runs deleted, server
stopped.

## Ship (only on the user's word)

1. Get the code into the main checkout: merged, with `main` moved by pointer. The `ship-change` skill and the root
   `CLAUDE.md` git rules cover the commit, PR and merge, each only on the user's word.
2. Run `$S/gate.sh --ship`, which writes the real `dist/` in the main checkout. From this moment :8600 serves the
   new UI, so go straight to step 3.
3. Run `$D deploy`. It runs the exact restart from `backtest/CLAUDE.md`:
   `flock -o /tmp/optlab-restart2.lock bash -c 'fuser -k 8600/tcp; sleep 1; cd …/backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &'`.
   It then waits for `/api/meta` and prints `status`; expect `fresh`. Use `--dry-run` to print the command, and
   `deploy --port 8642` to rehearse it on a test port.
4. Run `$D shots --url http://127.0.0.1:8600 --out <dir>`. On :8600 the driver never runs a backtest; result tabs
   show the newest saved run.

`$D status` is read-only and answers "is the backtest app working". It reports the `/api/meta` time and code, the
server's start time, `STALE API` (Python code newer than the process: restart) and `STALE UI` (source newer than
`dist/`: rebuild).

## Baselines that move

- Never edit an `expect` to make a case pass. A moved baseline is a finding: list each one (case, want, got,
  diff) from `check.log` and explain it from the trades (`optlab.cli check -k NAME -v`, `optlab.cli journal`).
- Don't predict which cases a change will move. Run the suite and report what moved. On 2026-11-09 the
  prediction was 1 case and 12 moved.
- "Off by default" can still move numbers through shared code paths; the suite is the proof, not the flag.
- A deliberate default change, with the user's OK, updates only the cases that moved. Keep each old value in
  the case's `description` and add a table in that feature's `DEBUGGING.md` section. Example: `split_handling`
  stale → roll; the minute-bar session window moved `minute-spy-ic-tpsl` from $183,617.68 to $183,044.91.
- Many cases off by small amounts at once usually means the lake snapshot moved (a data reload): compare the
  snapshot ids in the summary line (§10). The suite still passes while a prod refresh adds snapshots mid-run.
- Minute-bar logic must keep the regular session (09:30-16:14 ET, `Intraday._load`); `option_bars_1m` has
  pre-market and overnight prints.

## Traps

| Trap | What happens | Do instead |
|---|---|---|
| `npx tsc … \| tail`, `npm run build 2>&1 \| tail` | the pipe returns tail's exit 0, so a type error passes | `gate.sh`, or check `$?` before any pipe |
| `flock` restart without `-o` | the server inherits the lock fd; every later restart hangs (`/tmp/optlab-restart.lock` has been stuck since 2026-11-09) | `deploy`, which uses `-o` and `optlab-restart2.lock` |
| test runs not deleted | they show in the Runs drawer, `index.json` and the tracked `analysis.duckdb`, and Improve ranks them | `cleanup --from <out>` before `stop` |
| build in the main checkout without a restart | :8600 serves the new UI on its old API: new calls 404 or 500 | `gate.sh` scratch-builds unless `--ship`; ship = build + `deploy` |
| :8600 older than the code | `/api/meta` works but new features fail | `status` (`STALE API` / `STALE UI`), then ship |
| `pkill -f webapp`, `pkill -f python` | kills the user's :8600, duckpond and other sessions | `stop --port N` (refuses 8600) |
| builder dimmed in a screenshot | caught mid-run | the driver waits for `optlab.lastRun`; rerun |
| waiting for `networkidle` | never settles (preview, Market tabs) | the driver waits for 0.8 s with no request in flight and nothing `aria-busy` |
| `data-testid` selectors | none exist | roles and labels: `get_by_role('tab', name=…)`, `[role=tablist][aria-label=Results]` |
| build fails in another session's half-done files | your change is blocked by theirs | `npx tsc -b 2>&1 \| grep -v <their dir>` and `npx vite build` (DEBUGGING §8); tell the user |
| `ModuleNotFoundError: playwright` | the driver ran under `.venv/bin/python` | `uv run --no-project --with playwright python …` |
| several parallel agents each with a server and a build | OOM kills duckpond and the maintenance pass | at most 3; check `free -g`; then `pgrep -af '^\.venv/bin/python duckpond\.py$'` |
