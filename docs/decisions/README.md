# 🧭 Decision records

The big calls behind stock-lake: what we chose, why, and what it cost. One page each, short on purpose.
For the story in date order, see the [build log](../BUILD_LOG.md).

**Read this when** you wonder "why is it built like this?" before changing it.
**Update this when** a decision is made, reversed or superseded: add a page, or mark the old one superseded.

| # | Decision | Date |
|---|---|---|
| [0001](0001-ducklake-shared-store.md) | 🦆 One shared DuckLake: Postgres catalog + Parquet on S3 | 2026-11-08 |
| [0002](0002-sqlite-job-queue.md) | 📬 A SQLite job queue with a coverage ledger, and idempotent typed loads | 2026-11-08 |
| [0003](0003-medallion-layers.md) | 🥉🥈🥇 Bronze as received, cleaning in silver, gold reads silver | 2026-11-08 |
| [0004](0004-no-price-only-splits.md) | ✂️ Never apply a split inferred from prices alone | 2026-11-08 |
| [0005](0005-requires-guard-on-views.md) | 🛡️ Views keep their old definition while a required table is empty | 2026-11-08 |
| [0006](0006-content-hash-deploy-gate.md) | 🚦 Views and docs go live only through `lake deploy` | 2026-12-02 |
| [0007](0007-per-domain-catalogs-lakekit.md) | 🧰 A generic core (`lakekit`) and one catalog per data domain | 2026-12-02 |
| [0008](0008-cron-to-dagster.md) | 🐙 From cron to Dagster, one job at a time | 2026-12-02 → 12-04 |
| [0009](0009-alpaca-batching-and-pacing.md) | 🦙 Scale by batch size, not by worker count | 2026-11-08 onward |
| [0010](0010-stop-building-frameworks.md) | ✋ Stop building frameworks; delete instead | 2026-12-02 |
| [0011](0011-research-ends-in-a-decision.md) | 🔬 Every study ends in a decision, and "no" is a fine answer | 2026-12-05 |
| [0012](0012-built-by-agents.md) | 🤖 Built by parallel Claude sessions under written rules | 2026-11-09 onward |

Format: **Context** (the problem and the forces), **Decision** (what we do), **Consequences** (👍 what it bought,
👎 what it costs).
