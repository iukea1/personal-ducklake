# 0002 · 📬 A SQLite job queue with a coverage ledger, and idempotent typed loads

**Status:** accepted · **Date:** 2026-11-08 (hardened 2026-11-28, #33)

## Context

Seven sources, each with its own rate limits and failure modes. A backfill can mean hundreds of thousands of
requests. Workers crash, sources throttle, and reruns must not duplicate rows or refetch what is already there.

## Decision

- Every unit of work is a **job** in `data/jobs.sqlite` with a deterministic key (e.g. `<scope>:<start>:<end>`).
- A **coverage ledger** records which date ranges of which scope are loaded. Seeding enqueues only the gaps.
  Coverage is recorded only on success.
- Loads are **idempotent**: delete the job's keys, then insert, or `append=True` when the keys are known to be new.
- Every load goes through `lake.load()` / `typed_batch()` with declared column types. DuckDB never infers a type
  (an inferred volume column once overflowed `INT`).
- Since #33, a job claim has a lease token and a 5-minute heartbeat, so a worker that lost its lease can't overwrite
  a job someone else finished.

## Consequences

- 👍 Any stage can be re-seeded or replayed safely; a killed backfill just resumes.
- 👍 "What do we have?" is a query against the ledger (`lake coverage`), not a guess.
- 👍 Raw API pages are archived content-addressed under `data/raw/`, so a bad parse can be replayed without
  refetching.
- 👎 Seed scripts have to compute the gaps correctly. One generator that was always truthy once re-queued all 500k
  option contracts instead of the 1,356 uncovered (#8).
