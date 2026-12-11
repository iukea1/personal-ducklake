# 0003 · 🥉🥈🥇 Bronze as received, cleaning in silver, gold reads silver

**Status:** accepted · **Date:** 2026-11-08 (#2)

## Context

Market data sources disagree and are often wrong: Alpaca records some splits on the wrong date or with the wrong
ratio, Yahoo's dividends are split-adjusted, spin-offs show up as splits. If cleaning happens while loading, a wrong
cleaning rule destroys the evidence and the only fix is a reload.

## Decision

- **Bronze** (`lake.main.<table>`): rows exactly as the source sent them, typed, one row per key. No content rules,
  no deletes of bad rows, no basis conversion.
- **Silver** (`lake.silver.*`): views generated from `contracts.py` put every concept in one standard form. Rows that
  break a reject rule are left out and listed in `silver.quarantine`.
- **Gold**: resolved and derived tables and views (corporate events, adjusted prices, greeks...) that read silver only.
- Consumers read silver or gold, never bronze.
- Every anomaly becomes a tracked row in `data_issues` (with a ready-made `suggested_override`) instead of a silent fix.
  Humans correct events in `overrides/corporate_events.csv`. Bronze rows are never deleted.

## Consequences

- 👍 A wrong rule is fixed by editing the rule and rebuilding, never by reloading years of data.
- 👍 The data-issues page (the "Pond Inspector") is the quality queue: every warning has a type, severity and
  lifecycle.
- 👍 Shared SQL fragments (index roots, OCC parsing, the split-factor window) live once in `sqlparts.py`.
- 👎 More moving parts: views must be redeployed when rules change (see [0006](0006-content-hash-deploy-gate.md)), and
  silver views over big tables must stay cheap.
