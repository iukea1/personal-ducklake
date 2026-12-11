# 0009 · 🦙 Scale by batch size, not by worker count

**Status:** accepted · **Date:** 2026-11-08 onward

## Context

Alpaca allows 200 requests a minute, shared by every Alpaca worker. It also rejects SIP/OPRA requests for the most
recent 15 minutes. SEC blocks clients for about 10 minutes after a 403. Yahoo throttles.

## Decision

- Every request goes through `collectors.http_get` / `pages()`: paced per source, with shared cooldowns across
  processes, and logged to `data/apilog` (that log feeds Duck Pond's API traffic page).
- To go faster, **raise batch sizes instead of adding workers**: 100 symbols per stock-bars job, 1,000 contracts per
  option-bars job, 10k-bar pages.
- Throttling raises `RateLimited`: the job is deferred without spending an attempt. Commit conflicts are deferred
  5–30 s. Anything else retries, then fails.
- Request ends are capped at now − 16 minutes (`cap_recent_end()`). One SEC worker with a descriptive user agent;
  prefer SEC's bulk files.
- Each source's tables are disjoint, so per-source workers never write the same table.

## Consequences

- 👍 More workers can't blow through a limit; throughput comes from fewer, bigger requests.
- 👍 Throttling never burns retries or marks jobs failed.
- 👎 Big batches make each job heavier; bulk loaders delete a shard's keys once, then stream append-only flushes.
