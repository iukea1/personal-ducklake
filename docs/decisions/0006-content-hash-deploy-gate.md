# 0006 · 🚦 Views and docs go live only through `lake deploy`

**Status:** accepted · **Date:** 2026-12-02 (#53)

## Context

Several processes write to the lake: host workers, `derive`, maintenance, Dagster run containers, and checkouts in
agent worktrees. Before this change, any writer synced view definitions from whatever code it was running. An old
container or a work-in-progress worktree could quietly roll a view back or forward.

## Decision

- `lake deploy [--domain]` syncs views, silver contracts and table/column docs from the working tree and records their
  **content hash** in `<alias>.main.lake_releases`.
- Any other writer syncs views only if its own code hash equals the deployed one. Otherwise it changes nothing and
  prints `N views differ ... run lake deploy`.
- `ship.sh sync-main` and `deploy/release.sh` run `lake deploy` as part of shipping. A local SQLite lake (tests) always
  syncs.

## Consequences

- 👍 There's exactly one path for a view change to reach prod, and it's recorded.
- 👍 Guardrail tests pin each domain's `release_hash()`, so a refactor that silently changes rendered SQL fails CI.
  The lakekit refactor (#55) was verified byte-identical this way.
- 👎 One more step to remember; the docs and the ship-change skill carry it.
