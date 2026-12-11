# SPY/SPX short put: robustness study (Optlab)

Update this when the study is rerun or extended (new variants go in a new `configs/spec_*.json`, their results in a
new table here), or when Optlab renames a config field the specs set. The index of all studies is
[docs/RESEARCH.md](../../docs/RESEARCH.md).

**Question:** does any filter (events, IV, regime, management, costs) make the best saved SPY short-put config
robustly better, out of sample and net of the T-bill? **Run:** 2026-12-05, lake snapshots 65016-65075.
**Decision:** no. Net of the T-bill, every rule's test Sharpe was at or below buy & hold SPY; don't promote a short-put
rule from this data. The study produced Optlab's `sharpe_excess` / `options_pnl` stats and the `iv_rv_min` gate (PR #71).

## Rerun

```bash
# from the repo root of the main checkout (Optlab reads the lake READ_ONLY with backtest/.env)
.venv/bin/python research/short_put_robustness/harness.py research/short_put_robustness/configs/spec_variants.json \
    /tmp/variants.jsonl -j 3
# from a worktree: add --backtest <main checkout>/backtest (a worktree has no backtest/.env)
```

| spec (`configs/`) | base | runs | window | table below |
|---|---|---|---|---|
| `spec_variants.json` | `base_train.json` (B0) | 21: B0 + one-change variants a1-e4 | TRAIN | §2 |
| `spec_combo.json` | `base_train.json` | 4: e0 (2% slippage), k2-k4 | TRAIN | §2 |
| `spec_naive_train.json` | `naive.json` (N0) | 1 | TRAIN | §2 |
| `spec_grid.json` | `base_train.json` | 64: delta × DTE × filter set, 2% slippage | TRAIN | §3 |
| `spec_test_chosen.json` | `chosen.json` | 1: the chosen rule | TEST | §5 |
| `spec_test_base.json`, `spec_test_naive.json` | B0, N0 | 3 | TEST | §5 |
| `spec_test_x.json` | `chosen.json` | 3: QQQ, SPX $150k, SPX $1.5M | TEST | §5 |

- Each JSONL line has `sharpe_excess` (QuantStats Sharpe net of the mean 1M T-bill, the "Sharpe (rf)" column),
  `sharpe_rf0`, `options_pnl` (Σ trade P&L after fees and slippage, no cash interest), worst month, trades, snapshot.
- Checked 2026-12-05 on snapshot 65175: the B0 train run reproduced to the cent ($176,388.27, Sharpe (rf) 1.13,
  48 trades, options P&L $11,796). Optlab has no snapshot pin, so later lake refreshes can move results slightly.
- **The TEST window (2026-01-02..2026-12-03) is spent.** It was looked at once for the chosen rule. A new selection
  study needs a holdout that starts after 2026-12-03.
- The per-run configs the harness resolves go to a temp folder (`--cfg-dir` to keep them). The 9 runs saved to the
  Optlab web app during the study lived in a throwaway worktree and are not kept; rerun from the specs.

## 1. Setup

**Windows:** TRAIN 2024-02-01..2025-12-31 (481 sessions). TEST 2026-01-02..2026-12-03, run once for the chosen rule.
SPY and QQQ option bars cover 2024-02-01..2026-12-03; SPX from 2026-01-30 (its test runs start 2026-02-02).

**Baseline B0** (`configs/base_train.json`) is the best saved short-put run, `20261108-073849-715f` (Sharpe 1.60 at
rf = 0, 2024-11..2026-11), with only the dates changed. Its non-default fields:
- SPY 30Δ, target DTE 45 in 20-60, monthly expiries only, weekly entries;
- take profit 50% and stop loss 200%, both `trigger: intraday` (daily high/low); exit 10 sessions before expiry;
- PM margin (`pm_move` 0.26), `bp_pct` 0.13, `max_contracts` 2, `max_bp_util` 0.35, `max_open` 4;
- `iv_min` 0.16, `mark_missing: model`, `margin_call: flag`;
- cash earns the 1M T-bill, fees 1% of premium per fill, no slippage, $150k.

So B0 already carries a 50% TP and an IV filter: it is the product of earlier tuning on the same data.

**Naive N0** (`configs/naive.json`): Optlab defaults plus `put_delta` 0.30 and `target_dte` 45 (monthly entries,
held to 1 session before expiry, Reg-T margin, `bp_pct` 0.30, 1% fee, $150k).

**Key finding:** about half of B0's return is T-bill interest. With 0 trades (variant a1) the account makes +9.45%
over TRAIN from cash alone, against B0's +17.59% (rf 4.73%/yr). The saved 1.4-1.7 Sharpes were rf = 0 Sharpes on a
book using ~6% of buying power (3.5% annual vol). Net of the T-bill, B0's TRAIN Sharpe is 1.13.

## 2. Variants: one change from B0, TRAIN window

| variant | trades | total ret | CAGR | max DD | Sharpe (rf) | Sharpe (rf=0) | worst month | options P&L $ | win rate |
|---|---|---|---|---|---|---|---|---|---|
| **B0 baseline** | 48 | +17.59% | +8.84% | -3.85% | **1.13** | 2.46 | -0.67% (2025-03) | 11,796 | 90% |
| a1 avoid FOMC+CPI before expiry | 0 | +9.45% | +4.83% | 0 | n/a | n/a | n/a | 0 | n/a |
| a2 avoid FOMC+CPI in next 5 sessions | 30 | +12.33% | +6.27% | -4.17% | 0.48 | 1.94 | -1.17% (2025-03) | 4,162 | 83% |
| a3 avoid FOMC before expiry | 0 | +9.45% | +4.83% | 0 | n/a | n/a | n/a | 0 | n/a |
| b0 remove B0's `iv_min` 0.16 | 95 | +13.49% | +6.84% | -5.71% | 0.42 | 1.32 | -1.75% (2025-03) | 6,156 | 81% |
| b1 IV30 − RV20 ≥ 0 (new `iv_rv_min`) | 29 | +14.78% | +7.47% | -1.92% | 1.02 | 2.82 | -0.49% (2025-03) | 7,717 | 90% |
| b2 IV30 − RV20 ≥ 2 pts | 21 | +12.88% | +6.53% | -1.82% | 0.76 | 2.77 | -0.50% (2025-03) | 4,942 | 86% |
| b3 IV rank ≥ 30 | 18 | +11.51% | +5.86% | -3.89% | 0.40 | 2.02 | -0.22% (2025-04) | 2,908 | 78% |
| b4 IV rank ≥ 50 | 5 | +12.80% | +6.49% | -0.56% | 1.10 | 4.08 | +0.30% (2025-11) | 4,835 | 100% |
| c1 require VIX contango | 38 | +15.80% | +7.97% | -1.90% | 1.41 | 3.52 | -0.72% (2025-03) | 9,241 | 92% |
| c2 VIX 1y percentile ≤ 80 | 25 | +14.23% | +7.20% | -1.62% | 1.38 | 4.07 | -0.29% (2025-04) | 7,004 | 96% |
| c3 VIX ≤ 25 | 41 | +13.56% | +6.87% | -3.53% | 0.67 | 2.15 | -2.31% (2025-04) | 5,961 | 88% |
| c4 close > 200-SMA | 39 | +15.07% | +7.61% | -2.57% | 1.00 | 2.66 | -1.14% (2025-03) | 8,110 | 90% |
| d1 no take profit | 39 | +21.10% | +10.52% | -5.30% | 1.24 | 2.27 | -1.77% (2025-03) | 15,486 | 79% |
| d2 close at 21 DTE | 48 | +18.76% | +9.40% | -2.74% | 1.48 | 3.03 | -0.42% (2025-03) | 13,481 | 92% |
| d3 roll at 21 DTE | 52 | +18.68% | +9.36% | -3.59% | 1.30 | 2.65 | -0.67% (2025-03) | 13,381 | 90% |
| d4 no stop loss | 48 | +18.64% | +9.34% | -9.11% | 0.61 | 1.22 | -0.71% (2025-03) | 13,304 | 94% |
| e0 slippage 2% of price per fill | 48 | +15.61% | +7.87% | -3.99% | 0.89 | 2.24 | -0.71% (2025-03) | 8,868 | 88% |
| e1 slippage 5% | 48 | +14.64% | +7.40% | -4.20% | 0.75 | 2.07 | -0.78% (2025-03) | 7,452 | 88% |
| e2 slippage 10% | 48 | +12.03% | +6.11% | -4.30% | 0.43 | 1.86 | -1.36% (2025-03) | 3,612 | 85% |
| e3 TP/SL at the close (not intraday H/L) | 48 | +17.49% | +8.79% | -5.20% | 0.98 | 2.15 | -0.98% (2025-04) | 11,633 | 90% |
| e4 commission $0.65/contract | 48 | +17.55% | +8.81% | -3.85% | 1.12 | 2.45 | -0.68% (2025-03) | 11,730 | 90% |
| N0 naive baseline | 21 | +14.96% | +7.56% | -28.15% | 0.24 | 0.45 | -8.86% (2025-04) | 18,896 | 86% |
| k2 = e0 + close 21 DTE | 48 | +16.79% | +8.45% | -2.89% | 1.22 | 2.81 | -0.47% (2025-03) | 10,579 | 90% |
| k3 = e0 + contango | 39 | +14.41% | +7.29% | -1.92% | 1.19 | 3.43 | -0.73% (2025-03) | 7,179 | 90% |
| k4 = e0 + close 21 + contango | 39 | +14.35% | +7.26% | -1.92% | 1.21 | 3.51 | -0.73% (2025-03) | 7,086 | 90% |

SPY buy & hold, train: +42.84%, CAGR +20.48%, max DD -18.76%, Sharpe (rf) 0.93.

**Readings (train only):**
- **(a) Events:** any "before expiry" FOMC/CPI rule blocks every entry, since a 45-DTE put always spans one. The
  5-session version cuts trades and the Sharpe falls to 0.48.
- **(b) IV gates:** they cut trades (29 / 21 / 18 / 5) and lower drawdown, but none beats B0 on Sharpe (rf).
  Removing B0's existing `iv_min` doubles trades and the Sharpe drops to 0.42, so that filter is doing much of B0's work.
- **(c) Regime:** contango (1.41) and VIX percentile ≤ 80 (1.38, but 25 trades) help. The VIX cap and the 200-SMA don't.
- **(d) Management:** close at 21 DTE (1.48) is the best single change. Removing the stop loss more than doubles the
  max DD (-9.11%).
- **(e) Costs:**
  - A 2% slippage haircut takes the Sharpe from 1.13 to 0.89; 10% takes it to 0.43.
  - TP/SL at the close instead of the intraday high/low: max DD -3.85% → -5.20%, Sharpe 1.13 → 0.98. The
    intraday trigger flatters B0.
  - Choice of haircut: `optlab.cli calibrate --underlyings SPY --class etf` (2026-08-03..12-05, minute bars, no
    quotes) suggests slippage ≈ 0.00% [CI 0-0.13%], "confidence low". The DTE 22-45 bucket's Abdi-Ranaldo estimate
    is 3.34%. `options_eod` has no SPY quotes.
  - I used 2% per fill on top of the 1% fee for all selection runs as a conservative middle.
- **Combinations:** they don't stack. Contango + close-21 with 2% slippage (1.21) is no better than close-21 alone (1.22).

## 3. Delta x DTE grid (TRAIN, 2% slippage on every cell)

Each cell is B0 with these changes:
- `put_delta` d and `target_dte` t;
- `monthly_only` false (7/14 DTE need weeklies); DTE window [round(0.7t), round(1.3t)+2];
- `exit_sessions_before_expiry` = min(10, max(1, t//4)).

Four filter sets:
- F0: none.
- F1: close at round(0.47t) DTE (= 21 at 45 DTE).
- F2: require contango.
- F3: F1 + F2.

Cells show Sharpe (rf) [trades] {options P&L $}.

F0 (no extra filter)
| Δ \ DTE | 7 | 14 | 30 | 45 |
|---|---|---|---|---|
| 10 | **1.94 [48] {1,513}** | 0.69 [59] {702} | 1.09 [83] {4,137} | 0.76 [89] {4,528} |
| 15 | 1.36 [39] {1,505} | 0.79 [46] {1,546} | 0.86 [73] {3,789} | 0.81 [74] {5,621} |
| 20 | 1.28 [33] {1,883} | 0.62 [41] {1,390} | 0.80 [61] {4,506} | 0.95 [66] {7,327} |
| 30 | 0.87 [27] {1,915} | -0.34 [29] {-1,878} | 1.03 [41] {6,816} | 1.30 [47] {12,793} |

F1 (close at ~47% of DTE)
| Δ \ DTE | 7 | 14 | 30 | 45 |
|---|---|---|---|---|
| 10 | 1.94 [48] {1,513} | 0.55 [59] {486} | 1.02 [83] {3,808} | 0.74 [90] {4,396} |
| 15 | 1.36 [39] {1,505} | 0.45 [46] {610} | 0.80 [73] {3,484} | 0.88 [74] {5,987} |
| 20 | 1.28 [33] {1,883} | 0.26 [41] {295} | 0.90 [62] {5,015} | 1.04 [66] {7,856} |
| 30 | 0.87 [27] {1,915} | -0.54 [29] {-2,692} | 0.95 [41] {6,062} | 1.62 [47] {14,598} |

F2 (contango)
| Δ \ DTE | 7 | 14 | 30 | 45 |
|---|---|---|---|---|
| 10 | 1.61 [39] {740} | 0.64 [54] {507} | 1.20 [74] {3,562} | 0.85 [81] {4,544} |
| 15 | 0.93 [30] {654} | 0.77 [40] {970} | 0.65 [64] {2,150} | 0.81 [64] {4,197} |
| 20 | 0.95 [24] {884} | 0.71 [34] {1,125} | 0.78 [52] {3,257} | 0.99 [57] {5,806} |
| 30 | 0.41 [18] {380} | 0.69 [22] {1,449} | 1.08 [32] {5,202} | 1.58 [37] {10,129} |

F3 (both)
| Δ \ DTE | 7 | 14 | 30 | 45 |
|---|---|---|---|---|
| 10 | 1.61 [39] {740} | 0.48 [54] {291} | 1.11 [74] {3,233} | 0.83 [82] {4,413} |
| 15 | 0.93 [30] {654} | 0.54 [40] {563} | 0.57 [64] {1,845} | 0.94 [65] {4,735} |
| 20 | 0.95 [24] {884} | 0.51 [34] {703} | 0.91 [53] {3,766} | 1.12 [57] {6,335} |
| 30 | 0.41 [18] {380} | 0.39 [22] {634} | 0.99 [32] {4,449} | 1.58 [37] {10,129} |

- 54 of 64 cells pass the constraints. The grid median Sharpe (rf) is 0.88.
- The ridge is 30Δ/45 DTE (1.30-1.62 across the four filter sets).
- 14 DTE is the worst column in every set, and the only negative cells are 30Δ/14 DTE.

## 4. Chosen rule and why

**Criterion (fixed before the grid ran):** highest train Sharpe (rf), subject to ≥ 30 trades and max DD better than
-15%. Ties go to the rule with fewer filters.

**Result:** F0, 10Δ, 7 DTE (Sharpe 1.94, 48 trades). F1 ties exactly because its close-at-3-DTE never binds, so F0 wins
on fewer filters. Second is F1 30Δ/45 DTE at 1.62.

**Caveat on the pick:** it is degenerate. 10Δ 7-DTE with `max_contracts` 2 on $150k is nearly a cash account:
- annual vol 0.31%, max DD -0.09%, options P&L only $1,513 over 23 months;
- its Sharpe is a small excess return divided by a tiny vol;
- it sits next to 0.69 (14 DTE) and 1.36 (15Δ), so it is a spike, not a plateau.

I kept the pre-committed choice rather than re-pick after seeing this. A risk-equalized grid (sizing that doesn't let
low-delta cells run near-zero risk) would be the better design for a second study. That study would need a fresh
holdout, which this data does not have.

## 5. TEST window (2026-01-02..2026-12-03), chosen rule run once

| run | trades | total ret | CAGR | max DD | Sharpe (rf) | Sharpe (rf=0) | worst month | options P&L $ |
|---|---|---|---|---|---|---|---|---|
| **Chosen: SPY 10Δ 7DTE F0, 2% slip** | 33 | +3.50% | +3.82% | -0.26% | **-0.03** | 7.80 | -0.07% (2026-06) | **-128** |
| B0 baseline as saved (no slip) | 28 | +4.97% | +5.43% | -4.13% | 0.28 | 0.91 | -2.42% (2026-11) | 1,571 |
| B0 + 2% slip (cost-matched) | 28 | +3.03% | +3.31% | -4.24% | -0.06 | 0.59 | -2.55% (2026-11) | -1,262 |
| N0 naive baseline | 10 | +5.48% | +5.99% | -11.25% | 0.22 | 0.48 | -8.08% (2026-11) | 5,634 |
| SPY buy & hold (close_tr) | n/a | +9.04% | +9.90% | -11.46% | 0.45 | 0.69 | n/a | n/a |

rf over test = 3.82%/yr. The chosen rule's CAGR (+3.82%) equals the T-bill: its options sleeve lost $128 after costs.

**Train → test degradation:**
| rule | Sharpe (rf) train → test | options P&L train (23 mo) → test (11 mo) | max DD train → test | CAGR train → test |
|---|---|---|---|---|
| Chosen 10Δ/7DTE | 1.94 → -0.03 | $1,513 → -$128 | -0.09% → -0.26% | 5.35% → 3.82% |
| B0 baseline | 1.13 → 0.28 | $11,796 → $1,571 | -3.85% → -4.13% | 8.84% → 5.43% |
| B0 + 2% slip | 0.89 → -0.06 | $8,868 → -$1,262 | -3.99% → -4.24% | 7.87% → 3.31% |
| N0 naive | 0.24 → 0.22 | $18,896 → $5,634 | -28.15% → -11.25% | 7.56% → 5.99% |

**Sanity check: chosen rule on other underlyings (test window):**
| run | trades | total ret | max DD | Sharpe (rf) | options P&L $ | buy & hold same window |
|---|---|---|---|---|---|---|
| QQQ, $150k, 2026-01-02..12-03 | 49 | +3.19% | -0.58% | -0.43 | -577 | QQQ +10.00%, DD -19.90% |
| SPX, $150k, 2026-02-02..12-03 | 0 | +3.28% | 0 | n/a | 0 | (sizes to 0 contracts) |
| SPX, $1.5M (10x, matches SPX ≈ 10x SPY), same window | 21 | +3.02% | -0.29% | -0.50 | -3,742 | SPX+yield +7.07%, DD -11.50% |

**Variant count:**
- 89 SPY configs on train: 21 single-change variants including B0, 1 extra slippage level (e0), 3 combinations
  and 64 grid cells.
- The naive baseline on train.
- 1 chosen-rule test run, plus 3 baseline runs on test (B0, B0 + slip, N0) and 3 cross-ticker test runs (QQQ,
  SPX $150k, SPX $1.5M).
- The test window was looked at for the chosen rule exactly once. The baseline test runs were not used for any choice.

## 6. Caveats

- **Short history:** under 3 years of option data. Train spans one sharp drawdown (2025-03/04, every variant's worst
  month is there) and a strong bull market, so 48 trades carry little statistical weight. The 2024 saved runs
  overlap this train window, and B0's own settings (`iv_min` 0.16, TP 50%, intraday trigger, `max_contracts` 2) were
  already tuned on this data before this study.
- **Fills:** daily trade prints, not quotes. Fills are at closes, or at the daily high/low for `trigger: intraday`
  TP/SL, which is optimistic (variant e3). The slippage level is a guess: calibrate is low-confidence and there are
  no SPY quotes in `options_eod`.
- **Greeks:** delta comes from Black-Scholes on bar closes.
- **Model limits:** no early assignment (`early_assignment` off), and `margin_call: flag` (calls are not liquidated).
- **Cash dominates:** most of B0's return and all of the chosen rule's return is T-bill interest on idle cash. The
  rf=0 Sharpes in the saved-runs index (1.4-1.7, and 7.8 for the chosen rule on test) are not a measure of option edge.
- **Benchmark:** buy & hold SPY carries ~100% equity risk while these books use ~6% of buying power, so returns are
  not like-for-like. The Sharpe (rf) column is the fair comparison. There, B&H (0.45) beat every short-put rule on test.
- **Bottom line:** none of the filters tried makes the short put robustly better than buying SPY on this data. The
  cost-matched B0 has a test Sharpe (rf) of -0.06, and the honest out-of-sample pick has -0.03.


## 7. Configs

- `configs/base_train.json` = B0 on TRAIN; `configs/chosen.json` = the chosen rule (SPY 10Δ 7 DTE F0, 2% slippage);
  `configs/naive.json` = N0. Specs override `options.start`/`options.end` per run and set dotted paths.
- Chosen rule, fields that differ from Optlab defaults:
  ```json
  {"ticker":"SPY","put_delta":0.1,"entry_freq":"weekly","target_dte":7,"dte_min":5,"dte_max":11,"monthly_only":false,
   "take_profit_pct":50.0,"stop_loss_pct":200.0,"trigger":"intraday","mark_missing":"model","bp_pct":0.13,"risk_pct":0.17,
   "margin_model":"pm","pm_move":0.26,"max_contracts":2,"max_bp_util":0.35,"max_open":4,"iv_min":0.16,
   "margin_call":"flag","slippage_pct":0.02,"interest_on_cash":true,"cc_reenter_after_rebuy":false}
  ```
