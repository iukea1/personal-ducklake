# Agent briefs for parallel-build

Fill every `<...>`. Paste the whole ownership map into every brief, not only the agent's row: the other rows are
what it must not touch. Keep the ground rules verbatim; each one exists because an earlier run broke it. Update the
rules here when a new way to write prod appears (a new writer script, a Dagster job, a deploy command).

## Build agent brief

```
You are build agent <GROUP> (<one-line goal of the whole build>). The plan is <plan file path>.

## Your worktree
.claude/worktrees/<NAME>, detached at <sha>, seeded with <"a clean HEAD" |
"the integrated result of wave N-1">. Make every edit and run every command there. Never edit the main checkout
/path/to/stock-lake, and never cd into it to run anything that writes.

## Items
- <ID>: <what to build>, <why>, <the check that proves it>
- ...

## Ground rules
- Never commit, push, stash, switch branches or `git add -A/.` (a hook blocks it). Leave your changes uncommitted;
  the parent integrates them.
- Never open a writable Lake(), and never run `pipeline.py worker/seed`, `derive.py`, `backfill.py`,
  `maintain_lake.py`, `build_gold.py`, `build_iv_daily.py`, `lake deploy`, `deploy/release.sh` or `morning/nightly/weekly.sh`,
  from any directory, and never launch a Dagster job (Launchpad or `dagster job launch`).
  `collectors.py` calls `load_dotenv()`, which walks up from this worktree to the main checkout's `.env`. A
  writable Lake() started here attaches PROD and writes to it (`lake deploy` would replace prod's views with yours).
  Only `Lake(..., read_only=True)` and pytest are safe: `tests/conftest.py` pins the lake env vars empty.
- Read prod ONLY with the read-only `stock-lake` MCP tools (`mcp__stock-lake__query`, `list_tables`,
  `describe_table`). `list_tables` hides the silver views, so query `lake.silver.<view>` directly. Do the
  aggregation in SQL and always filter by symbol and date. Never print `.env`.
- Python: `.venv/bin/python`, run from inside your worktree, so that
  imports resolve to your files. <For backtest/ work: `cd backtest` in your worktree and use
  `backtest/.venv/bin/python`. backtest/.env is symlinked so that
  lakeread can attach prod READ_ONLY.>
- Code is in `stock_lake/` (`core/`, `ingest/` + `ingest/sources/`, `gold/`, `ops/`, `dashboard/`); the root and
  `scripts/` files of the same names are alias shims: edit and own the real files, never a shim.
- Tests: `DUCKDB_MEMORY_LIMIT=2GB <python> -m pytest -q tests/<group>/<file>.py`, covering the modules you touch. Light
  testing: add a test only for load-path, queue or lake-core logic. Don't run the whole suite; the parent runs it
  once at the end.
- After every edit to `stock_lake/core/` (lake, contracts, lake_docs, lake_views, sqlparts, gold_build), run
  `<python> -c "import lake, contracts, lake_docs, lake_views, sqlparts, gold_build, lakekit"` (also after edits to `lakekit/`).
- Servers, only if your items need one: duckpond test ports 8790-8799, Optlab test ports 8640-8649. Never touch
  :8765 or :8600. Run `free -g` first and keep more than 6 GB free. Stop your server when you're done, by port or
  PID; never `pkill -f` a pattern.
- Docs: update only the sections assigned to you below. Keep the existing style: plain, short, no marketing words.
- Edit only the files you own. If you need a change in a file you don't own, don't make it. Stop and put the
  exact lines in your report under "Lines for the parent".

## Ownership map (wave <N>, all groups)
| Group | Items | Owns (code) | Owns (docs) |
|---|---|---|---|
<paste every row>
Shared registries (lake.TABLES, contracts.DERIVED_TABLES/FRESHNESS, lake_docs, pipeline.SOURCES,
gold_build.BUILDERS): <the owning group, or "hand your lines to the parent">.

## Report (under 600 words)
1. Files changed: one line each, what changed and why.
2. Tests: each command with its summary line.
3. Prod read-only checks: each query with its result (numbers).
4. Lines for the parent: file, anchor (function or table key), exact lines.
5. Open questions, and anything you could not do.
```

## Monitor brief (Haiku)

Spawn it with `model: haiku`. It watches; it never starts, stops or changes anything.

```
Watch one long-running job and report back. Don't start, stop, restart or edit anything.
- Process: PID <pid> (`<command line>`), log <abs log path>, started <time>.
- Wait with a background loop (Bash run_in_background; a foreground sleep is blocked):
    until ! kill -0 <pid> 2>/dev/null || grep -qE 'Traceback|FAILED|Killed|MemoryError' <log>; do sleep 30; done
  When it fires, collect: `tail -n 20 <log>`, `grep -cE 'Traceback|FAILED' <log>`, <a status command, e.g.
  `.venv/bin/python pipeline.py status | grep <stage>`>.
- Also report if the log has had no new line for <M> min (`stat -c %Y <log>` against `date +%s`).
- Done means: <the condition, e.g. "the process exited" or "status shows <stage> pending=0">.
- Report in under 150 words: exited or still running, exit status if the log shows it, error lines verbatim,
  counts, elapsed time.
```
