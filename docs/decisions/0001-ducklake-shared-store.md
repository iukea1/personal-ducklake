# 0001 · 🦆 One shared DuckLake: Postgres catalog + Parquet on S3

**Status:** accepted · **Date:** 2026-11-08 (#2), Postgres 17 → 19 on 2026-11-29 (#35)

## Context

The lake has to hold years of daily bars plus billions of minute bars for stocks and options, and be read by
several processes at once: workers, gold builds, Duck Pond, Optlab, notebooks, an MCP server. All the computing
happens on one dev box. A second host (`ci-runners`) can keep the storage.

## Decision

Store everything in a [DuckLake](https://ducklake.select/): table metadata in a Postgres catalog, rows in immutable
Parquet files on a SeaweedFS S3 bucket. Both live on `ci-runners`. Every process on the dev box attaches the same lake
through DuckDB.

## Consequences

- 👍 One copy of the data, many concurrent readers; each write is a snapshot, so `AT (VERSION => n)` gives time
  travel. Maintenance keeps 72 h of snapshots, which is what makes `lake rollback` of a bad gold build possible.
- 👍 Layout is just config: `lake.SORTED_BY` / `PARTITIONED_BY` / `LAKE_OPTIONS`, re-applied by every maintenance pass.
- 👎 Concurrent writers can hit commit conflicts. Every write goes through `lake.transaction()` /
  `retry_conflicts()`, and a loader that knows its keys are new appends instead of deleting first.
- 👎 Many small writes mean many small files: scheduled `maintain_small` / `maintain_full` jobs compact them, and a
  150 GB size guard pauses minute-bar loads.
- 👎 A script that forgets `import collectors` (which loads `.env`) silently gets an empty local lake. That trap is
  written down in CLAUDE.md.
- Backups: nightly `pg_dump` of the catalogs, plus an encrypted restic copy of catalogs and buckets on a third host.
