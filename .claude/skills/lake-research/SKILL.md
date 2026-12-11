---
name: lake-research
description: Use when the user asks whether a strategy, filter, signal or event "works", "is worth trading", "should I trade it", "find the best version", "does X predict returns", "is the edge real", "robustness check", "out of sample", or wants a study, event study or parameter search on the stock-lake data - anything that ends in a decision rather than one backtest run or one figure.
---

# Research studies on the lake

A study answers a question that feeds a decision. One backtest run is the backtesting-strategies skill; one figure
is lake-query. This skill is the study around them. The rules live in `docs/RESEARCH.md` "How to run a study" and the
finished studies under `research/<study>/`. Read both before planning; this page says what to produce from them.

## 1. Before any run: read what was already done

```bash
sed -n '/^## How to run a study/,/^## Studies/p' docs/RESEARCH.md      # the rules (6 steps)
sed -n '/^## Studies/,$p' docs/RESEARCH.md                             # every finished study, its windows, its verdict
```

- **If a finished study covers the same instrument or question** (e.g. any SPY/SPX short put, any insider-buy
  signal), open its `research/<study>/README.md`. Start from its result, its caveats and its harness, and say in the
  plan what your study adds. Don't repeat it under a new name.
- **If a study's README says a window is spent** (the short-put TEST window 2026-01-02..2026-12-03 is), your holdout
  must not overlap it. With too little unspent data for a holdout, say so: the honest output is then "can't be
  decided on this data", plus a paper-trade or forward-test rule.
- **Check `docs/DATA_GAPS.md`** for the inputs you need: what the lake holds, the known gaps and their free sources.
  When the study hits a gap it doesn't list, add a row there.

## 2. The study plan (write it before running anything)

Fill every slot. A plan with an empty slot isn't ready to run.

| Slot | What goes in it |
|---|---|
| Question + decision | The yes/no it feeds ("trade it at size / paper trade / drop") and what changes on each answer |
| Prior work | The RESEARCH.md rows read, what they found, what this study adds |
| Data coverage | Measured first-last dates and counts for the inputs (lake-query), and the regimes missing (crashes, rate cycles); gaps from `docs/DATA_GAPS.md`, and a new row there for any gap it doesn't list |
| Windows | TRAIN dates; HOLDOUT dates, unused by any earlier study; run the pick on HOLDOUT once |
| Criterion | Metric, constraints, tie-break, written before the first run. Strategies: `sharpe_excess`, with `options_pnl` > 0 required; never rf = 0 `sharpe`, CAGR or Calmar alone (a mostly-cash book wins those on T-bill interest) |
| Controls | Strategies: the unfiltered rule, zero-trade cash, buy & hold. Signals: same-stock random-date placebo through the same filters |
| Costs + risk | `slippage_pct` (2% per fill was used) on top of fees; risk equalized across cells (fixed `max_contracts` lets low-delta / short-DTE cells win on near-zero vol) |
| Variant budget | Count of every config, grid cell, rerun and fix-and-rerun against TRAIN; report it with the result |
| Verdict bars | The numbers that would mean "trade", "paper trade" and "drop", fixed now |
| Deliverable | `research/<study>/` (code, configs, README with "Rerun"), one row and section in `docs/RESEARCH.md` |

Answer "this afternoon" requests with the plan and whatever the prior studies already settle. A literature prior or
a guess is not a result: label it as such or leave it out.

## 3. Run

- Strategies: Optlab from `backtest/` (backtesting-strategies skill for configs and the run audit). Product grids:
  `optlab.cli sweep --target sharpe_excess`; named one-change variants: copy
  `research/short_put_robustness/harness.py` into your study folder. Never `run --save` study runs (it writes the
  web app's shared results store).
- Signals and event studies: read-only SQL through `research/_lake.py` (`connect()`, `show()`), built in TEMP tables,
  aggregated in DuckDB. Point-in-time dating, survivorship and clustered t-stats: RESEARCH.md step 5.
- Keep a running tally of variants as you go. Nothing records it for you.
- At the end, rerun the TRAIN baseline and compare. There is no snapshot pin; a lake refresh can move results.

## 4. Report

In this order:
1. The verdict against the bars fixed in the plan (trade / paper trade / drop / can't decide), in one sentence.
2. A table with HOLDOUT (once), TRAIN and controls: `sharpe_excess`, `options_pnl` or abnormal return, max drawdown,
   trades or events, the worst trade or month.
3. Variant count, windows, lake snapshot, the caveats that limit the verdict.
4. The `research/<study>/` path and the RESEARCH.md row you added. A study isn't finished until it reruns from that
   folder.

Then ship the folder and doc row with ship-change.

## Common mistakes

| Mistake | Fix |
|---|---|
| Holdout overlapping a spent window | Read the earlier study READMEs; pick dates after their HOLDOUT |
| Ranking on Calmar, CAGR or rf = 0 Sharpe | `sharpe_excess`, with `options_pnl` shown next to it |
| Choosing the criterion after seeing the grid | Write it in the plan; "plateau" picking still needs a stated rule |
| 72 cells reported as one result | Report the variant count; more cells need a stricter bar |
| Fee only, no slippage | `slippage_pct` 0.02, and `trigger: close` vs `intraday` for TP/SL |
| Answer lives only in chat | `research/<study>/` + RESEARCH.md row before reporting done |
