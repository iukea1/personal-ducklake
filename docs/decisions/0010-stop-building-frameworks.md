# 0010 · ✋ Stop building frameworks; delete instead

**Status:** accepted · **Date:** 2026-12-02 (#67)

## Context

After the platform rebuild (lakekit, per-domain catalogs, Dagster, modularity waves 1–2 in
#65 and #66), a third
wave was proposed: declarative incremental gold, a generic ingestion queue, Dagster resources, a domain scaffold. The
question asked was "is this over engineered and overbuilt?" The honest answer was "partly yes": one person, one box,
two domains, and the web domain had only smoke-test traffic.

## Decision

1. No wave 3. Build a framework only when a real third domain needs it.
2. Finish the Dagster cutover.
3. After a clean week on Dagster, a **removal pass** (target 2026-12-11): delete the cron `.sh` copies and their drift
   test, the maintenance loop, the alias shims, and the matching rules.
4. Decide whether the web domain gets real traffic; if not, stop its schedules so it costs nothing.

## Consequences

- 👍 Complexity now goes down instead of up; the removal pass is the step that actually simplifies the system.
- 👍 A standing rule for future work: before adding an abstraction, name the concrete current need. Prefer deleting.
