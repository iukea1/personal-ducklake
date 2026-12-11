# $1M in SPY with an SPX put overlay on the spare buying power

Plan, written before any run, with its amendments: [PLAN.md](PLAN.md). Run 2026-12-07, lake snapshot 68905.
Prior work: the SPX put-income rounds 1-6 (`research/spx_put_*`, `research/undefined_vs_defined_risk`), which studied
the put book alone on cash.

**Question:** hold $1M of SPY on a portfolio-margin account and sell 16-delta SPX puts about 45 days out with the spare
buying power, up to 35% of equity in put requirement on top of SPY's own, rolling at 21 DTE. Does the overlay improve
risk-adjusted return enough to justify the extra drawdown, 2016-2026 on real prices? Two roll arms, side by side.

## Answer: Drop, both arms

Stitched 2016-2026 (each era its own $1M start), base PM grid:

| | CAGR | Max drawdown | `sharpe_excess` | Options P&L 2016-23 / 2024-26 | Margin calls |
|---|---|---|---|---|---|
| SPY only | 14.3% | −33.8% | 0.72 | — | 0 |
| Arm A: always roll at 21 DTE | 22.9% | **−83.5%** | 0.65 | $1.48M / $570k | 2 |
| Arm B: roll losers at the same strike | 20.7% | **−85.4%** | 0.60 | $849k / $519k | 3 |
| Reference: round 3's base put rule on SPY | 19.6% | −62.6% | 0.62 | $962k / $266k | 0 |

- The bars for Adopt needed `sharpe_excess` ≥ SPY-only + 0.10, a drawdown no more than 5 points deeper, positive
  options P&L in both eras and no margin call. Both arms make money from the puts in both eras but have a **lower**
  Sharpe than SPY alone, a drawdown about 50 points deeper, and margin calls in March 2020: **Drop**.
- March 2020 decides it: from 2020-02-19 to 2020-03-23 Arm A lost 82.9%, Arm B 85.4%, SPY 33.8%. The puts lose in
  exactly the weeks the stock does, and 35% of equity in put requirement is a large short-put book on top of a fully
  invested account (the worst single trades lost $1.47M and $1.39M).
- 2024-2026 alone looks good (Arm A 31.1% a year vs SPY 17.0%, Sharpe 0.82 vs 0.79) because that window's worst shock,
  April 2025, was mild; even so its drawdown was −45.8% against SPY's −18.8%.
- Bootstrap (10,000 paths of 10 years from the stitched daily returns): P(drawdown ≥ 40%) is 87% for Arm A, 95% for Arm
  B and 10% for SPY only.

## Rerun

```bash
# Needs Optlab with SPX quote mode as an overlay and bp_base: equity (until merged: OPTLAB_BACKTEST=<worktree>/backtest)
for s in spec_quotes spec_bars; do
  systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB OMP_NUM_THREADS=4 nice -n 10 \
    .venv/bin/python research/spy_spx_put_overlay/harness.py research/spy_spx_put_overlay/configs/$s.json OUTDIR
done
.venv/bin/python research/spy_spx_put_overlay/report.py OUTDIR    # runs.csv, stitched.csv, bootstrap.csv, returns_daily.csv
```
One Optlab run at a time, ~20-60 s each; nothing is saved to the web app. Run on worktree `optlab-overlay-quotes`
(commit 64ab828); every quote-mode payload shows `config.options.bp_base` "equity" and `data_quality.am_settle_fallbacks`.

## 1. Setup

- **Account:** $1M, portfolio margin (grid −8%..+6% plus a −15% house point), margin call → liquidate; SPY 100% bought
  at the first close, dividends reinvested, never rebalanced; idle cash earns the 1M T-bill.
- **Overlay:** one SPX short put at a time, expiry nearest 45 DTE in [35, 55], strike nearest 16Δ; contracts =
  floor(0.35 × equity / PM requirement per contract) on top of SPY's requirement (`bp_base: equity`, `bp_pct` 0.35,
  `max_bp_util` 0.35). Arm A: `roll_on: dte` at 21 DTE to a fresh 16Δ put, win or lose, resized. Arm B: at 21 DTE a
  losing put rolls to the same strike ~45 DTE (≤ 3 rolls), a winner closes and the next session opens a fresh put.
- **2016-01-04 .. 2023-12-29:** real SPX 16:00 bid/ask (OptionsDX), sell at the bid, buy at the ask, $1.25/contract/fill,
  AM monthlies settle on Cboe SET; 2021-01..06 has no quotes (positions keep their last mark).
- **2024-02-01 .. 2026-12-03:** SPY option bars ×10 as the SPX stand-in, daily closes, 1% fee + 2% slippage per fill.
  January 2024 has no option data and sits between the eras.
- **Sensitivities (bars era):** slippage 0 (Arm A Sharpe 0.85, Arm B 0.81); SPX bars from 2026-03-06 (both arms ~−22%
  drawdown, 11 trades, too short to judge); IV shock `vol_shifts` [0, +0.10] in both eras (Arm A −80.5%, Arm B −81.0%
  stitched drawdown, 2 margin calls each).

## 2. Results
|           run            | cagr_pct | maxdd_pct | sharpe_x | options_pnl_k | trades | margin_calls | worst_month | worst_month_pct | worst_trade | peak_bp_util | up_capture | down_capture |
|--------------------------|---------:|----------:|---------:|--------------:|-------:|-------------:|-------------|----------------:|------------:|-------------:|-----------:|-------------:|
| R01_armA_grid_quotes     | 20.1     | -83.5     | 0.61     | 1484.0        | 122    | 2            | 2020-03     | -57.6           | -1474325.0  | 1.0          | 1.855      | 1.791        |
| R02_armA_grid_bars       | 31.1     | -45.8     | 0.82     | 570.0         | 45     | 0            | 2025-03     | -13.7           | -203993.0   | 0.79         | 1.751      | 1.702        |
| R03_armB_grid_quotes     | 17.5     | -85.4     | 0.57     | 849.0         | 123    | 3            | 2020-03     | -63.3           | -1387600.0  | 0.99         | 2.064      | 2.039        |
| R04_armB_grid_bars       | 29.9     | -49.1     | 0.76     | 519.0         | 45     | 0            | 2025-03     | -19.5           | -274481.0   | 0.79         | 1.877      | 1.852        |
| R05_armA_shock_quotes    | 18.4     | -80.5     | 0.59     | 1040.0        | 122    | 2            | 2020-03     | -57.4           | -1344238.0  | 0.93         | 1.771      | 1.731        |
| R06_armA_shock_bars      | 30.1     | -42.9     | 0.83     | 524.0         | 45     | 0            | 2025-03     | -13.6           | -185702.0   | 0.73         | 1.677      | 1.633        |
| R07_armB_shock_quotes    | 17.6     | -81.0     | 0.57     | 872.0         | 122    | 2            | 2020-03     | -57.4           | -1257513.0  | 0.94         | 1.929      | 1.908        |
| R08_armB_shock_bars      | 28.5     | -48.5     | 0.74     | 458.0         | 45     | 0            | 2025-03     | -19.0           | -269580.0   | 0.73         | 1.829      | 1.811        |
| R09_spy_only_quotes      | 13.4     | -33.8     | 0.7      | 0.0           | 0      | 0            | 2020-03     | -12.6           | NULL        | 0.15         | 1.0        | 1.0          |
| R10_spy_only_bars        | 17.0     | -18.8     | 0.79     | 0.0           | 0      | 0            | 2025-03     | -5.6            | NULL        | 0.15         | 1.0        | 1.0          |
| R11_ref_round3_quotes    | 18.0     | -62.6     | 0.6      | 962.0         | 366    | 0            | 2020-03     | -36.5           | -461993.0   | 0.7          | 1.47       | 1.44         |
| R12_ref_round3_bars      | 24.0     | -33.7     | 0.71     | 266.0         | 141    | 0            | 2025-03     | -8.6            | -38912.0    | 0.62         | 1.499      | 1.491        |
| R13_armA_grid_bars_slip0 | 32.7     | -45.0     | 0.85     | 640.0         | 45     | 0            | 2025-03     | -13.3           | -200966.0   | 0.78         | 1.741      | 1.676        |
| R14_armB_grid_bars_slip0 | 32.1     | -47.5     | 0.81     | 613.0         | 45     | 0            | 2025-03     | -19.0           | -263936.0   | 0.78         | 1.855      | 1.808        |
| R15_armA_grid_spxbars    | 46.8     | -21.7     | 1.15     | 219.0         | 11     | 0            | 2026-11     | -1.9            | -18287.0    | 0.71         | 1.817      | 1.607        |
| R16_armB_grid_spxbars    | 46.5     | -22.5     | 1.11     | 217.0         | 11     | 0            | 2026-11     | -1.5            | -18287.0    | 0.72         | 1.877      | 1.673        |

Stitched 2016-2026 and the bootstrap (`stitched.csv`, `bootstrap.csv`):
|   series   | verdict | cagr_pct | maxdd_pct | sharpe_x | margin_calls | p_dd30_pct | p_dd40_pct |
|------------|---------|---------:|----------:|---------:|-------------:|-----------:|-----------:|
| armA_grid  | Drop    | 22.9     | -83.5     | 0.645    | 2            | 98.0       | 87.1       |
| armB_grid  | Drop    | 20.7     | -85.4     | 0.601    | 3            | 99.5       | 94.9       |
| armA_shock | NULL    | 21.4     | -80.5     | 0.629    | 2            | 97.7       | 86.0       |
| armB_shock | NULL    | 20.5     | -81.0     | 0.601    | 2            | 99.3       | 91.7       |
| spy_only   | NULL    | 14.3     | -33.8     | 0.719    | 0            | 62.0       | 10.3       |
| ref_round3 | NULL    | 19.6     | -62.6     | 0.622    | 0            | 93.7       | 69.3       |

Paths through the two stress periods (stitched daily returns): 2020-02-19 → 2020-03-23 Arm A −82.9%, Arm B −85.4%, SPY
−33.8%, reference −62.6%; calendar 2022 Arm A −15.4%, Arm B −25.4%, SPY −18.2%, reference −13.1%.

## 3. Variant count

27 Optlab runs for the 16 planned: 11 bars-era runs made with Amendment 1's sizing mapping (superseded by Amendment 3,
not reported; one of them a fix-and-rerun of the reference, Amendment 2), then 10 bars-era and 6 quote-era runs with
`bp_base: equity`. One bootstrap (6 series). No rule was selected.

## 4. Caveats

- One true crash (March 2020) and one bear market (2022) on real prices, no 2008: the bootstrap reuses March 2020.
- The PM margin is a proxy checked at the close (no intraday margin calls); a broker could have liquidated earlier and
  at worse prices in March 2020.
- 16:00 quotes, no size limit; 2021-01..06 has no SPX quotes (positions carried at the last mark).
- 2024-2026 uses SPY option last trades ×10, not SPX quotes.
- Taxes left out.

## 5. Draft docs/RESEARCH.md row

| spy_spx_put_overlay | 2026-12-07 | $1M SPY on PM plus 16Δ ~45 DTE SPX short puts at 35% of equity in requirement, rolled at 21 DTE (always / losers at the same strike); real SPX bid/ask 2016-23 + SPY×10 bars 2024-26 | **Drop** (both arms): stitched `sharpe_excess` 0.65 / 0.60 vs SPY 0.72, max DD −83.5% / −85.4% vs −33.8%, margin calls in March 2020; P(10-y DD ≥ 40%) 87% / 95% vs 10% | [README](../research/spy_spx_put_overlay/README.md) |
