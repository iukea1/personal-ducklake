# 0008 · 🐙 From cron to Dagster, one job at a time

**Status:** accepted · **Date:** stack 2026-12-02 (#56, #59); last job moved 2026-12-04

## Context

Scheduled work ran as cron shell scripts and host processes coordinated with `pgrep`/`pkill`, plus a maintenance
loop. That didn't scale: no run history or retries in one place, no lineage, and pattern-based `pkill` could hit the
wrong process.

## Decision

- Run a Dagster stack (`deploy/`, compose project `lake-orch`) on the dev box: webserver, daemon and three code
  locations (`markets`, `platform`, `web`), with **one Docker container per run** built from a merged commit.
- Dagster's metadata lives in a `dagster` database on the existing catalog Postgres.
- Port each cron script step by step, with the same commands and the same `== step exit N` log markers. A drift test
  keeps the job and the old `.sh` identical while both exist.
- Ship schedules **stopped** and cut over one job at a time: platform jobs first, then `nightly` and `option_snapshots`
  (2026-12-02), then `weekly`, and `morning` last (2026-12-04), because a missed morning loses that day's open
  interest for good.
- Code reaches the jobs only through `deploy/release.sh` (build → `lake deploy` → recreate, keep 2 images,
  `--rollback`).

## Consequences

- 👍 Run history, schedules, asset lineage and asset checks in one UI.
- 👍 Each run is isolated; a stuck run is terminated in the UI, not with `pkill`.
- 👍 Job and op names are pinned by a snapshot test, because renaming one detaches its Dagster state.
- 👎 Until the removal pass, every markets job's steps live in two places, kept equal by the drift test.
