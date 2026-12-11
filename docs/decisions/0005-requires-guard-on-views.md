# 0005 · 🛡️ Views keep their old definition while a required table is empty

**Status:** accepted · **Date:** 2026-11-08, after an incident

## Context

Gold views like `prices_adjusted` read tables that scripts fill (`corporate_events`). On 2026-11-08 a maintenance pass
re-synced views while `corporate_events` was empty, and `prices_adjusted` was pointed at it: every split adjustment
disappeared from the lake's adjusted prices at once.

## Decision

Every view that reads a script-filled table declares `'requires': [tables]`. View sync keeps the old definition while
any required table is empty.

## Consequences

- 👍 A half-finished rebuild can no longer take a core view down with it.
- 👎 The guard only checks empty vs not empty, so a partial or test build in a gold table is still dangerous. The rule
  in CLAUDE.md: never leave one there. Gold writes go through `gold_build.replace()`, which swaps a finished table in.
- This incident is also part of why view changes now ship only through a deploy step
  ([0006](0006-content-hash-deploy-gate.md)).
