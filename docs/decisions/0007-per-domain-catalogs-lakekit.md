# 0007 · 🧰 A generic core (`lakekit`) and one catalog per data domain

**Status:** accepted · **Date:** 2026-12-02 (#55, web domain #60)

## Context

The ask on 2026-12-01: make the lake hold more than market data (app events from personal web apps), in the same
lake, with separate catalogs. The markets code had the generic machinery (attach, typed loads, retries, view sync,
contracts, gold builds) mixed in with market-specific tables and SQL.

## Decision

- Extract the domain-agnostic core into `lakekit/` (its own uv workspace package): `Domain`, an alias-parameterized
  `Lake`, `attach()` for one read-only connection over several catalogs, typed loads, transactions, view sync with the
  `requires` guard, the contracts generator, the deploy gate, maintenance.
- Each domain is a `lakekit.Domain` with its own Postgres catalog, S3 bucket and env prefix: `markets` (alias `lake`,
  unchanged) and `web`.
- App events arrive through a push collector (`web_collector/`) into a Postgres buffer, and a Dagster job loads them.
- Never point two domains at one catalog.

## Consequences

- 👍 Readers can join across domains in one query; a domain can't break another's catalog.
- 👍 Existing imports, scripts and the roughly 600 `lake.x` SQL literals kept working unchanged.
- 👎 Later judged partly ahead of the need (see [0010](0010-stop-building-frameworks.md)): one person, one box, and the
  web domain had only smoke-test traffic.
