---
name: parallel-build
description: Plan a multi-part stock-lake change, then build it with parallel subagents in isolated git worktrees under a file-ownership map. Integrate their work file by file against the seed, verify the merged tree once, and hand it to ship-change. Use whenever the user says "use multiple sub agents", "dispatch parallel sub agents", "parallel subagent build out", "build waves 1-3", "have agents implement" or "make sure they know what not to touch", or when a change spans several modules that can be built independently.
---

# Parallel build with subagents (stock-lake)

```bash
W=.claude/skills/parallel-build/scripts/wt.sh          # $W --help
SNAP=<scratchpad>/base-w1                              # seed snapshots live outside the repo
```

Keep this current: update it when `scripts/wt.sh`, the brief template's ground rules or the box's memory limits
change; the git rules themselves live in CLAUDE.md and the ship-change skill.

The model for all of this is `/home/you/.claude/plans/i-want-you-to-tidy-platypus.md` (waves 1–3, 24 items,
13 agents, merged as PR #33).

## 1. Plan first

The user wants every fix planned up front and one verification pass at the end, not rounds of exploratory
queries. Write the plan in plan mode with:
- **Items:** ID, what, why, and the check that proves it.
- **Waves:** an item that needs another group's output goes in a later wave.
- **File-ownership map:** one per wave, disjoint within the wave. Each file and each docs section has one owner
  (the format is below).
- **Shared registries:** `lake.TABLES`, `SORTED_BY`, `PARTITIONED_BY`; `contracts.RULES`, `DERIVED_TABLES`,
  `FRESHNESS`; `lake_docs`; `pipeline.SOURCES`; `gold_build.BUILDERS`; test table counts; docs section numbers.
  Assign each one to a single group. Every other group puts the exact lines it needs in its report, and you patch
  them in.
- **Verification budget:** each agent runs targeted tests. You run imports, one full suite in a clean export, one
  read-only `check_data`, and one re-derived number per report.

| Group | Items | Owns (code) | Owns (docs) |
|---|---|---|---|
| 1A `w1-1A` (example from before the 2026-11-30 package move; own `stock_lake/...` paths now) | F1 schedule stale stages | `scripts/morning.sh`, new `scripts/weekly.sh`, `coverage.py` | `README.md` Run; `docs/ETL.md` §3, §12 |
| 1B `w1-1B` | F2 freshness checks | `contracts.py` (checks only), `scripts/check_data.py` | `docs/ETL.md` §10.3; `docs/DEBUGGING.md` §21 (new) |
| 2A `w2-2A` | wave 2, seeded after wave 1 is integrated | `lake.py`, `tests/test_lake.py` | `docs/ETL.md` §4 |

## 2. Set up the worktrees

```bash
INT=.claude/worktrees/review-int
$W seed review-int                      # integration tree at HEAD; you edit it, agents never do
$W snapshot $INT $SNAP                  # the seed state this wave is diffed against
$W seed w1-1A --from $INT               # one per group, at INT's HEAD plus INT's changes
$W seed w2-2F --from $INT --backtest-env   # a group that reads prod via backtest/lakeread.py needs backtest/.env
```

Worktrees sit in `.claude/worktrees/`, which git excludes. Watch the `load_dotenv` trap: it walks up from a
worktree to the main checkout's `.env`. A writable `Lake()` or any writer started in a worktree attaches PROD (it
can load data and create tables there; `lake deploy` from it would replace prod's views with the worktree's).
Agents stay read-only.

## 3. Brief and dispatch

- Fill `references/brief_template.md` for each group. Read it when you write the briefs. Give every agent the
  whole ownership map, so it knows what not to touch.
- Keep briefs short. Tell each agent to read `references/brief_template.md` for the ground rules instead of pasting
  them. Give it only its own task, its files and the ownership map. Have it query prod with `lakecli.py` (aggregate
  in SQL) and run `check_data.py --summary`, so neither returns raw rows.
- Pick the model per agent. Use Sonnet (`model: sonnet`) for routine builds, explorers and doc passes, and Opus for
  design-heavy or risky work such as schema changes, gold refactors and reviews.
- Send the whole wave in one message as parallel Agent calls.
- Run at most 3 agents that start servers at once. Servers include a duckpond test port (8790–8799), an Optlab test
  port (8640–8649), `npm run build` and Playwright. The box has about 42 GB, and resident services take about
  11 GB. Check `free -g` first and keep more than 6 GB free. Code-only agents don't count toward the 3.
- Hand long jobs to a Haiku agent (`model: haiku`), using the monitor brief in the same reference: backfills,
  exports, the 69-case `optlab.cli check`, a 15-min minute-gold build. Don't poll them yourself.
- While the agents work, run `$W changed $SNAP .claude/worktrees/w1-*`. It lists each tree's changes and any
  OVERLAP. Message an agent that strays outside its files.

## 4. Integrate

For each agent, after its report:

```bash
$W integrate .claude/worktrees/w1-1A $INT $SNAP --dry-run   # preview
$W integrate .claude/worktrees/w1-1A $INT $SNAP
```

| Result | Meaning | Your move |
|---|---|---|
| copied / deleted | INT still held the seed version, so the agent's version was taken | nothing |
| merged | both sides changed the file and `git merge-file` merged them cleanly | spot-check the diff |
| CONFLICT | INT is left untouched; the `.seed`, `.agent`, `.integration` and `.merged` versions are in `$SNAP/conflicts-<agent>/` | resolve in INT by hand |

- Patch in the registry lines each agent handed back as soon as you integrate it.
- Never copy whole files over INT. When another group changed the same file, a copy silently drops their edits.
  `integrate` creates no `.orig`/`.rej` files and reports any leftovers.
- Next wave: run `$W snapshot $INT <scratchpad>/base-w2`, then seed wave 2 `--from $INT`.

## 5. Verify the merged tree once

Run all of this from INT, with `PY=.venv/bin/python`:
1. Imports: `$PY -c "import lake, contracts, lake_docs, lake_views, sqlparts, gold_build"`.
2. Targeted tests per touched area: `DUCKDB_MEMORY_LIMIT=2GB $PY -m pytest -q tests/<group>/test_<x>.py`.
3. Full suite on the exact tree. Inside INT, run
   `ship.sh branch <name> $(git status --porcelain | cut -c4-) --base HEAD -F msg`, then
   `ship.sh export-test <sha>` (ship.sh is `.claude/skills/ship-change/scripts/ship.sh`). Expect 0 failed.
4. Prod, read-only: `DATA_DIR=data $PY -m stock_lake.cli check --quick`.
   It uses `Lake(read_only=True)`. Compare it with the last `data/logs/morning.log` result.
5. Re-derive one number from each agent's report yourself, with an MCP query or a rerun of its test, before you
   relay it. An agent's mistakes come back in the same confident tone as its findings.
6. After the batch, confirm duckpond is still alive and the Dagster stack is up (`docker compose -p lake-orch ps`):
   OOM took duckpond and the maintenance loop when 4 agents ran servers. Stop any test server an agent left behind.

## 6. Hand off and clean up

- Ship with the ship-change skill: commit from INT with `--base HEAD`, test, open the PR, and merge only on the
  user's word. `sync-main` then checks out the PR's files, which the main checkout never held.
- Run `$W remove <name>` for each wave worktree once it's integrated. Remove INT after the merge and sync. `remove`
  refuses locked worktrees (the Agent harness's `agent-*` ones).

## Traps

| Trap | What happened | Avoid it |
|---|---|---|
| Writer in a worktree | `load_dotenv` walked up to prod and synced the worktree's views | Read prod only with the MCP tools or `Lake(read_only=True)` |
| Too many servers | 3–4 agents with servers, builds and Playwright filled RAM; OOM took the maintenance pass and duckpond (2026-11-09) | At most 3 such agents; check `free -g` |
| Copy-over integration | One group's file overwrote another group's edits | `wt.sh integrate`, which merges 3-way against the seed |
| Patch leftovers | `patch` left `.orig` files that looked like new files | `integrate` never writes them and skips the agent's |
| Wave 2 seeded from main | It lost wave 1's uncommitted work | `seed --from $INT` after a fresh `snapshot` |
| Agent edits a file it doesn't own | It overlapped another group | `wt.sh changed`; the brief says to stop and report instead |
| Agent runs the full suite | Four agents ran ~90 s suites and filled memory | Agents run targeted tests; you run the full suite once |
| Unverified report | A wrong figure got relayed as fact | Re-derive one number per report |
