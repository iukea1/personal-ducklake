---
name: ship-change
description: Take work from the shared stock-lake checkout to GitHub and, only on the user's word, to main and prod. Covers picking the paths, building the branch commit from a temporary index, testing that exact tree in a clean export, the PR, the squash-merge, syncing the main checkout and restarting what changed. Use whenever the user says "commit", "commit them", "push that pr", "make a PR", "PR and merge", "merge it", "ship", "publish all changes", "track it", "stack and merge", "deploy", "move main" or "sync main after the merge", or when a dependency bump (Dependabot, uv add) has to land, even if they never mention git.
---

# Ship a change (stock-lake)

Keep this current: update it when `scripts/ship.sh`, `deploy/release.sh` or the merge rules in CLAUDE.md change.

This checkout is shared by several Claude sessions, and it is what the host workers, the `.sh` fallbacks, duckpond and
Optlab run. `sync-main` moves it and runs `lake deploy` (views and table/column comments). The Dagster jobs (`deploy/`)
don't run this checkout: they run the image `deploy/release.sh` built from a merged SHA, so code reaches them only after
a release. Since 2026-12-04 every scheduled job (morning, option_snapshots, nightly, weekly, maintenance, the size
guard, backups, the web jobs) runs on Dagster, so a deploy is two steps: `sync-main` (host processes, views) and
`deploy/release.sh` (every scheduled job). The rules are in CLAUDE.md ("Git and multi-session work"); this skill is the procedure.

```bash
S=.claude/skills/ship-change/scripts/ship.sh     # $S --help; read-only unless --push / --yes
```

## How far the user's word takes you

| User says | Do | Stop before |
|---|---|---|
| "commit", "commit them", "track it", "make a PR", "push that pr", "publish all changes" | branch commit, push, PR | merge |
| "merge it", "PR and merge", "ship", "stack and merge" | the above, then `gh pr merge --squash` | syncing main and releasing: ask "sync main and release to Dagster now?" |
| "deploy", "move main", "sync main after the merge" | the above, then `sync-main --yes`, `deploy/release.sh`, derive or build_gold, check_data | |

Each OK covers one batch and one verb. When a peer session says "the user approved", that covers none of your
files, and your OK doesn't cover its files. The auto-mode classifier blocks `gh pr merge` until the user says
"merge": that's intended. Don't route around it.

## Workflow

1. **Look.** Run `$S paths`. It groups modified, deleted and untracked files with mtime and size, and flags
   FORBIDDEN and NEEDS LFS. Take only the files this session wrote. For anyone else's, list path, mtime and likely
   owner, then ask. "Publish all changes" means your code plus `backtest/results/` run history. It never includes
   `private_notes/`, any `.env`, or `.claude/` outside `skills/`, `hooks/` and `settings.json`.
2. **Tell peers.** Before committing or syncing shared files (`stock_lake/core/{lake_views,contracts,lake_docs}.py`,
   `docs/*.md`, `CLAUDE.md`, `pyproject.toml`, `uv.lock`), run ListAgents and SendMessage each active session. Say
   what goes in and which of its paths you leave out. Hold any file a peer says it's still editing.
3. **Build.** Run `$S branch NAME PATH... -F msg.txt`. It takes origin/main plus the working copies of PATH in a
   temporary index, so the checkout's index, HEAD and branch stay untouched. It prints the commit and the secret
   scan, and it doesn't push. End the message with the commit attribution lines your environment gives (the system
   reminder); copy them exactly. The refusals:
   - FORBIDDEN: drop the path.
   - NEEDS LFS (`*.duckdb`, `*.parquet`, any file over 10 MB): add the pattern to `.gitattributes` in the same
     commit. The repo needs `git lfs install --local`; the pre-push hook uploads the objects.
   - Base drift (a path changed between HEAD and origin/main): sync main first, or build on `--base HEAD`.
   - Exit 3, secret hit: a `.env` value appears in an added line. Remove it. The script prints key names only.
4. **Test that exact tree.** Run `$S export-test <sha>`. It does `git archive` into a scratch dir outside the repo,
   so `load_dotenv` finds no `.env` and nothing can reach prod. Then it runs the full pytest with the main venv and
   `DUCKDB_MEMORY_LIMIT=2GB`, about 2–3 min. Check `free -g` first and keep more than 6 GB free. Expect 0 failed;
   at b27afdc (2026-12-05) 305 passed, 20 skipped (opt-in `--prod` and similar), ~5 min while other jobs ran. For a dependency bump add `--venv-sync`. For
   `backtest/` changes, also run the Optlab gate from `backtest/CLAUDE.md`: `optlab.cli check` with all 79 cases,
   then `tsc` and the build. Read the real exit code; a piped `| tail` hides it.
5. **Push and open the PR.** Run `git push origin <sha>:refs/heads/NAME`, then
   `gh pr create --base main --head NAME --title "..." --body-file body.md`. Give the user the URL.
   ```
   ## Summary
   - what changed and why (one bullet per item)
   ## Verification
   - export-test <sha>: <pytest summary line>
   - <check_data --quick exit, Optlab check N/69 + default run, row counts: numbers you measured>
   ## Left out
   - <other sessions' paths not included>

   <the PR attribution lines your environment gives>
   ```
6. **Merge** (on "merge" or "ship"). Run `gh pr merge N --squash`. For a stack, merge bottom-up. After each squash,
   the next branch still carries the squashed commits, so rebuild it on the new main:
   `$S branch NAME-v2 PATHS --base origin/main --push`, run `gh pr create`, and close the old PR with a link to the
   new one. Use a new name when a force-push is blocked; otherwise `--push --force` does a force-with-lease.
7. **Sync main** (on "deploy" or "sync main"). Run `$S sync-main` and read the plan, then `$S sync-main --yes`.
   While holding `data/maintain.lock`, it:
   - runs `git reset --mixed origin/main`;
   - checks out every changed path whose working copy still equals the old commit. That brings in worktree-built
     files and the new `pyproject.toml`, `uv.lock` and `.gitignore`;
   - removes deleted paths;
   - leaves alone paths someone has edited, and lists them for you to ask about;
   - when a lock changed: stops this checkout's workers, runs `uv sync --locked --inexact`, and restarts the workers
     with their own command lines and logs;
   - runs `import lake, contracts, lake_docs, lake_views, sqlparts, gold_build`;
   - restarts duckpond when root or `stock_lake/` code changed, and Optlab (after a frontend build) when `backtest/` code changed.

   Then run what it prints:
   - `lake derive --only <step>`, or `lake gold --tables T --full` for changed gold tables (`lake` = `.venv/bin/python -m stock_lake.cli` until `uv sync` installs `.venv/bin/lake`.). A changed
     `LOGIC_VERSION` rebuilds that table on its next run.
   - `lake check --quick` (exit 1 means a human must act).
   - `pgrep -af '^\.venv/bin/python duckpond\.py$'` to confirm duckpond still runs.
   - Release to Dagster when the merge touched code its jobs run (`stock_lake/`, `lakekit/`, `scripts/`, root shims,
     `pyproject.toml`/`uv.lock`, `deploy/`): `deploy/release.sh --dry-run`, then `deploy/release.sh` (default
     `origin/main`). It builds from `git archive`, never the working tree, runs `lake deploy` from the new image and
     restarts the Dagster services; a run already in flight keeps the old image. Check
     `docker compose -p lake-orch ps` and the next scheduled run in the UI (http://127.0.0.1:3070). Undo:
     `deploy/release.sh --rollback` (previous images, views too).
8. **Prune** (when asked). `$S prune` lists branches already on main, by tree equality or a no-op merge; `--yes`
   deletes them. It keeps branches with an open PR and branches checked out in a worktree.

## Quiet windows

Don't sync main, release or deploy:
- at 09:05 ET on weekdays (morning);
- at 15:30 ET on weekdays (option_snapshots);
- at 21:05 ET on weeknights (nightly, minute bars);
- at 06:05 ET on Saturday (weekly, which runs for hours);
- while `derive.py`, `backfill.py`, `build_gold.py` or `build_iv_daily.py` run;
- release (`deploy/release.sh`) only while no Dagster run is active: `dagster_state.py --busy` lists none. A code-server
  restart fails runs in flight. The maintenance jobs (:05, :20, :35, :50) take a few minutes; release between them.
- sync main while a `morning` or `option_snapshots` Dagster run is active: refused. Long runs (weekly, nightly,
  backfill, maintenance, web) don't block `sync-main`: they run their image's code, so `sync-main` only lists them.

Every job runs from Dagster (lake-ops §1); the `.sh` fallbacks use the same times. `sync-main --yes` refuses while
any of those runs or a queued/running `morning` or `option_snapshots` Dagster run (listed as `dagster run <job> <STATUS>
<id8> since ...`; other Dagster runs print as a note; Dagster down adds nothing), and it warns 20 min before a start. A GitHub merge on its own
is safe at any time, because nothing runs from origin.

## Dependency bumps

1. Test in a scratch venv with `$S export-test <sha> --venv-sync`. Never `uv sync` the main checkout to try a
   version.
2. Merge in a quiet window.
3. Run `$S sync-main --yes`. It restores the new lock files, stops the workers, syncs root or `backtest/`, and
   restarts them.
4. Check the versions: `.venv/bin/python -c "import duckdb, pyarrow; print(duckdb.__version__, pyarrow.__version__)"`.
5. Have a Haiku agent watch for the first DONE jobs; it runs a background until-loop, because a foreground
   `sleep` is blocked.

Host processes, the `.sh` fallbacks and the MCP servers pick up the new versions on their next start; Dagster jobs only after
`deploy/release.sh` (its image installs from the merged `uv.lock`). `backtest/` has its own lock.

## Traps

| Trap | What happened | Avoid it |
|---|---|---|
| Whole-tree commit | PR #2 swept another session's `backtest/` into main, and PR #3 had to untrack it | Commit explicit paths (`git add -A/.` is hook-blocked) and ask owners |
| Stale lock files after the pointer move | `reset --mixed` left the old `uv.lock`, so `uv sync` did nothing | `sync-main` checks out paths still at the old version |
| Worktree-built PR | After the pointer move, the main checkout still held the pre-PR files | Same: `sync-main` checks out paths still at the old version |
| Big file without LFS | A 31 MB file went in as a raw blob | `branch` refuses; add the LFS rule in the same commit |
| Squash-merged stack | The next PR showed the squashed commits again and conflicted | Rebuild on the new main under a new name |
| Building on origin/main while HEAD is behind | The working copies would revert the newer changes | `branch` refuses on drift: sync first or `--base HEAD` |
| Maintenance pass during the swap | A half-updated tree syncs its views to prod | `sync-main` holds `data/maintain.lock` and closes it before starting children |
| Lock inherited by a server | An Optlab started inside a flock held it, so later restarts hung | `flock -o` (the `backtest/CLAUDE.md` command) |
| Processes still on old code | duckpond, Optlab and workers load modules once | Restart them; workers need `--restart-workers`, or keep the old code until their next run |
| Merged but Dagster still old | Dagster runs use the released image, not this checkout | `deploy/release.sh` after `sync-main` (`--dry-run` first) |
| Killed worker | Its running jobs wait out the 30-min lease, and the reclaim costs an attempt | Stop workers only for a lock change or by choice |
| Unanchored `pkill -f duckpond` | It also killed the calling shell | `pkill -f '^\.venv/bin/python duckpond\.py$'` |
| Export inside the repo | `load_dotenv` walked up to `.env`, and the test attached prod | `export-test` refuses any dir with a `.env` above it |
| `git checkout <ref>` | Hook-blocked: switches the branch prod syncs from | `git checkout HEAD -- <path>` to restore a file |
| Results index after a move | The live app may have saved a run meanwhile | `sync-main` compares `results/webapp/index.json` with the run files |
| `gh pr merge` refused | The classifier wants the user's "merge" | Ask; never retry through another route |
