# 0004 · ✂️ Never apply a split inferred from prices alone

**Status:** accepted · **Date:** 2026-11-08 (#2); rule audited 2026-12-05 (#78)

## Context

A stock that drops 50% overnight might have split 2-for-1, or it might have crashed. Sources miss some splits and
mis-date others. Inferring splits from price jumps fills those gaps, but if a real crash is "fixed" as a split, the
adjusted history erases a loss and every backtest on that stock looks better than reality.

## Decision

- `derive.py` merges Alpaca and Yahoo events into `corporate_events`, snaps a reported split to the observed price
  jump, and flags splits with no matching move.
- A split inferred from prices is applied **only with corroboration outside price** (another source or SEC share
  counts). A price-only crash is never smoothed away.
- Days that still move more than 45% after adjustment are marked `suspect_jump`, listed in `data_issues`, and zeroed in
  `return_tr_clean`, the return column backtests use.

## Consequences

- 👍 No invented gains from mistaken split adjustments.
- 👎 Some real splits stay unapplied until a human adds an override line.
- 🔬 The [`suspect_jump` audit](../../research/jump_rule_audit/README.md) checked the zeroing rule: about half of the
  flagged days that could be labelled were real moves, but every volume-based rule that kept most real moves also kept
  39–47% of the errors. Decision: keep zeroing, and list the real-looking days for opt-in.
