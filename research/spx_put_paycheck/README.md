# SPX put paycheck: can selling SPX puts pay you $10k a month? (round 6)

Round 6 of the SPX put-income question ([round 1](../spx_put_income/README.md), [2](../spx_put_defense/README.md),
[3](../spx_put_real_quotes/README.md), [4](../spx_put_likelihood/README.md), [5](../undefined_vs_defined_risk/README.md)).
Plan, written before any run, with its amendments: [PLAN.md](PLAN.md). Run 2026-12-07, lake snapshot 68905.

**Question:** a reader who wants "$10k a month" wants a paycheck: $10,000 taken out on the first session of every
month, whatever the market did, from an account that must survive. How much capital does that need from a 45-DTE SPX
put book, and does it beat holding the S&P 500 (or T-bills) with the same withdrawals?

## Answer: No (the plan's third outcome). No tested account passes for the headline rule.

The headline rule **base16** (16Δ, weekly ~45 DTE, TP 50% or close at 21 DTE, VIX-stepped 20-35% of PM buying power)
fails the bars at every account from $1.0M to $3.0M, over 5 and over 10 years:
- It pays the paycheck: over 10 bootstrapped years P(every $10k paid and ending ≥ 75% of the start) is 72% at $1.5M,
  87% at $2.0M and 95% at $3.0M.
- But the drawdown bar is out of reach: P(a ≥ 40% fall at some point) is 46-50% over 10 years from $1.5M up (77% at $1.0M;
  25-27% over 5 years from $1.5M up; the bar is ≤ 10%). The book's own 2010-2023 max drawdown was −41.5% (March 2020), and the
  withdrawals don't change the size of a percentage fall much once the account is large.
- On the one real path (2010-01 .. 2026-12, gaps skipped) $1.0M ran out of money; $1.5M paid every month but fell
  51.7% and ended at $1.19M.
- **Controls:** the S&P 500 (total return) with the same withdrawals also fails the 10-year bar (P(DD ≥ 40%) 14-26% from $1.5M up, 52% at $1.0M)
  but passes over 5 years from $2.0M; T-bills fail over 10 years at every size (a $120k-a-year check is 4-12% of $3.0-1.0M); the
  60/40 sensitivity passes at $2.0M (10 years) and $1.5M (5 years).
- **Beside it, never promoted:** rollstop16 (roll at 21 DTE + 2× credit stop) passes at $2.0M over 10 years
  (P ok 89%, P DD ≥ 40% 6%) and $1.5M over 5 years. base8 with the IV-shock margin passes at $2.5M over 5 years only.
  No selection was planned among configs, so these are reported, not recommended.

So the honest published answer: a fixed $10k a month from short SPX puts needs about $2M **and** a tolerance for a
roughly even chance of a 40% fall within ten years; at those sizes a 60/40 portfolio paid the same check with far
smaller falls.

## Rerun

```bash
# 1. Optlab runs (one at a time, ~25 s each; quote mode reads lake.optionsdx_spx_quotes READ_ONLY)
systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB OMP_NUM_THREADS=4 nice -n 10 \
    .venv/bin/python research/spx_put_paycheck/harness.py research/spx_put_paycheck/configs/spec_quotes.json OUTDIR
systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB OMP_NUM_THREADS=4 nice -n 10 \
    .venv/bin/python research/spx_put_paycheck/harness.py research/spx_put_paycheck/configs/spec_bars.json OUTDIR
# 2. Paycheck simulation, controls, model stress (~2 min; reads OUTDIR, the T-bill / par curve from the lake)
systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB nice -n 10 \
    .venv/bin/python research/spx_put_paycheck/paycheck.py OUTDIR
.venv/bin/python research/spx_put_paycheck/report.py      # the tables below
```
The quote-mode runs need Optlab's AM-settlement-on-SET change. Until it is merged, point the harness at the worktree
that has it: `OPTLAB_BACKTEST=<worktree>/backtest` (each run JSON's `data_quality.am_settle_fallbacks` proves the new
code ran; it is present in all 10, with 0 fallbacks). Bootstrap seed fixed (20261207 + horizon); reruns on the same
snapshot reproduce the CSVs.

## 1. Data, windows, configurations

- **2010-01-04 .. 2023-12-29:** Optlab quote mode on real SPX 16:00 bid/ask (OptionsDX): sell at the bid, buy at the
  ask, mark at the mid, $1.25/contract/fill. AM monthlies settle on Cboe's SET (`settlement_value`). No 2014, no
  2021-01..06: those sessions and the first session after each gap are dropped from the return stream.
- **2024-02-01 .. 2026-12-03:** SPY option bars ×10 notional (sized like SPX at a tenth of the contract), fills at the
  daily close with a 1% fee + 2% slippage per fill. January 2024 has no option data: the two eras are separate
  segments.
- Every config is fixed from rounds 1-3 (no selection, no train/holdout): base16, notp16, rollstop16, base8,
  base25; each with the base PM grid (−8%..+6% + −15% house) and with an IV shock added (`vol_shifts` [0, +0.10]).
  Premium reinvested, T-bill interest on idle cash, $1M start; the account's daily % return is what the paycheck
  simulation uses.
- **Paycheck:** $10k on the first session of each month (bootstrap: every 21st session). Account sizes $1.0, 1.5, 2.0,
  2.5, 3.0M. Bootstrap: stationary blocks of daily returns, mean 63 sessions, blocks stay inside a segment, 10,000
  paths of 5 and 10 years, the same paths for every series. Pass = P(all paid AND end ≥ 75% of start) ≥ 80% **and**
  P(drawdown ≥ 40%) ≤ 10% (drawdown measured on the account after withdrawals).
- **Controls:** S&P 500 total return (SPX + SPY trailing yield before 2016, SPY total return after: each Optlab run's
  benchmark), 1M T-bill (`rates_daily.r_1m`), and 60/40 with a ~8.5-year par Treasury built from the 7y/10y yields
  (daily rebalanced; a sensitivity).
- **Variants:** `fixed` (primary), `esc3` (+3% a year), `aftertax` (assumed federal rates, no state: Section 1256
  60/40 blend 26.8% on each year's account gain for the put book; S&P withdrawals grossed up as half basis, half gain
  at 20%; T-bill and 60/40 gains at 37%).

## 2. Results

### Optlab runs (no withdrawals, premium reinvested, T-bill on cash)

| run | final_m | cagr_pct | maxdd_pct | sharpe_x | options_pnl_k | trades | margin_calls | worst_month | worst_month_pct | lake_snapshot |
|---|---|---|---|---|---|---|---|---|---|---|
| Q_base16_grid | 2.57 | 7 | -41.5 | 0.41 | 1,314 | 573 | 0 | 2020-03 | -21.4 | 68905 |
| Q_base16_shock | 2.16 | 5.6 | -41.5 | 0.35 | 929 | 579 | 0 | 2020-03 | -24.3 | 68905 |
| Q_base25_grid | 2.4 | 6.5 | -44.3 | 0.37 | 1,157 | 573 | 0 | 2020-03 | -24.3 | 68905 |
| Q_base25_shock | 2.24 | 6 | -43.2 | 0.36 | 1,013 | 573 | 0 | 2020-03 | -22.5 | 68905 |
| Q_base8_grid | 2.17 | 5.7 | -49.2 | 0.32 | 942 | 565 | 0 | 2020-03 | -30.1 | 68905 |
| Q_base8_shock | 2.04 | 5.2 | -37.3 | 0.35 | 827 | 580 | 0 | 2020-03 | -19.3 | 68905 |
| Q_notp16_grid | 3.33 | 9 | -47.9 | 0.49 | 2,012 | 566 | 0 | 2020-03 | -24.9 | 68905 |
| Q_notp16_shock | 2.84 | 7.8 | -43.5 | 0.46 | 1,561 | 579 | 0 | 2020-03 | -23.8 | 68905 |
| Q_rollstop16_grid | 2.27 | 6 | -18.1 | 0.63 | 1,044 | 600 | 0 | 2010-05 | -7.2 | 68905 |
| Q_rollstop16_shock | 2.14 | 5.6 | -15.3 | 0.67 | 925 | 602 | 0 | 2010-05 | -6.2 | 68905 |
| B_base16_grid | 1.39 | 12.2 | -17.1 | 0.53 | 238 | 142 | 0 | 2025-03 | -2.9 | 68905 |
| B_base16_grid_slip0 | 1.42 | 13.1 | -17 | 0.58 | 267 | 142 | 0 | 2025-03 | -2.7 | 68905 |
| B_base16_grid_vol10 | 1.33 | 10.6 | -15.2 | 0.51 | 186 | 189 | 0 | 2026-03 | -1.9 | 68905 |
| B_base16_shock | 1.36 | 11.6 | -15.9 | 0.53 | 218 | 142 | 0 | 2025-03 | -2.8 | 68905 |
| B_base25_grid | 1.41 | 12.9 | -17.3 | 0.61 | 260 | 141 | 0 | 2025-03 | -4.9 | 68905 |
| B_base25_grid_slip0 | 1.47 | 14.6 | -16.9 | 0.71 | 317 | 142 | 0 | 2025-03 | -4.5 | 68905 |
| B_base25_grid_vol10 | 1.39 | 12.3 | -8 | 0.76 | 241 | 142 | 0 | 2026-03 | -1.7 | 68905 |
| B_base25_shock | 1.4 | 12.5 | -16.8 | 0.6 | 246 | 141 | 0 | 2025-03 | -4.9 | 68905 |
| B_base8_grid | 1.4 | 12.6 | -18.6 | 0.56 | 253 | 139 | 0 | 2025-03 | -1.6 | 68905 |
| B_base8_grid_slip0 | 1.42 | 13.3 | -18.4 | 0.6 | 276 | 139 | 0 | 2025-03 | -1.5 | 68905 |
| B_base8_grid_vol10 | 1.29 | 9.4 | -9.2 | 0.55 | 149 | 180 | 0 | 2026-03 | -0.7 | 68905 |
| B_base8_shock | 1.36 | 11.4 | -15.8 | 0.56 | 214 | 143 | 0 | 2025-03 | -1.4 | 68905 |
| B_notp16_grid | 1.45 | 13.9 | -23.4 | 0.56 | 296 | 135 | 0 | 2025-04 | -3 | 68905 |
| B_notp16_grid_slip0 | 1.49 | 15 | -22.9 | 0.62 | 334 | 135 | 0 | 2025-04 | -2.5 | 68905 |
| B_notp16_grid_vol10 | 1.41 | 12.9 | -18.6 | 0.62 | 262 | 182 | 0 | 2026-03 | -1.9 | 68905 |
| B_notp16_shock | 1.45 | 13.9 | -20.5 | 0.61 | 295 | 135 | 0 | 2026-03 | -2 | 68905 |
| B_rollstop16_grid | 1.2 | 6.7 | -7.6 | 0.32 | 61 | 148 | 0 | 2026-11 | -5.5 | 68905 |
| B_rollstop16_grid_slip0 | 1.25 | 8.3 | -7.4 | 0.5 | 110 | 148 | 0 | 2026-11 | -5.2 | 68905 |
| B_rollstop16_shock | 1.19 | 6.4 | -6.9 | 0.29 | 52 | 148 | 0 | 2026-11 | -5 | 68905 |

### Smallest passing account (bars: P(paid all & end >= 75%) >= 80%, P(DD >= 40%) <= 10%)

| series | yrs | any_pass | smallest_fixed | smallest_esc3 | smallest_aftertax |
|---|---|---|---|---|---|
| base16_grid | 10 | False |  |  |  |
| base16_shock | 10 | False |  |  |  |
| base25_grid | 10 | False |  |  |  |
| base25_shock | 10 | False |  |  |  |
| base8_grid | 10 | False |  |  |  |
| base8_shock | 10 | False |  |  |  |
| notp16_grid | 10 | False |  |  |  |
| notp16_shock | 10 | False |  |  |  |
| rollstop16_grid | 10 | True | 2000000 | 2500000 | 2500000 |
| rollstop16_shock | 10 | True | 2000000 | 2500000 | 2500000 |
| s6040 | 10 | True | 2000000 | 2000000 | 2500000 |
| spx | 10 | False |  |  |  |
| tbill | 10 | False |  |  |  |
| base16_grid | 5 | False |  |  |  |
| base16_shock | 5 | False |  |  |  |
| base25_grid | 5 | False |  |  |  |
| base25_shock | 5 | False |  |  |  |
| base8_grid | 5 | False |  |  |  |
| base8_shock | 5 | True | 2500000 | 2500000 | 3000000 |
| notp16_grid | 5 | False |  |  |  |
| notp16_shock | 5 | False |  |  |  |
| rollstop16_grid | 5 | True | 1500000 | 1500000 | 2000000 |
| rollstop16_shock | 5 | True | 1500000 | 1500000 | 2000000 |
| s6040 | 5 | True | 1500000 | 1500000 | 2000000 |
| spx | 5 | True | 2000000 | 2500000 | 2500000 |
| tbill | 5 | True | 2000000 | 2500000 | 2500000 |

### 10-year bootstrap, fixed $10k: base16 (headline) and the controls

| series | account | p_ok | p_paid_all | p_end75 | p_dd40 | p_below50 | median_end_m | p05_end_m | passes |
|---|---|---|---|---|---|---|---|---|---|
| base16_grid | 1000000 | 24 | 85 | 24 | 77 | 60 | 0.43 | 0 | False |
| base16_grid | 1500000 | 72 | 99 | 72 | 50 | 18 | 1.58 | 0.42 | False |
| base16_grid | 2000000 | 87 | 100 | 87 | 47 | 8 | 2.73 | 1.05 | False |
| base16_grid | 2500000 | 93 | 100 | 93 | 47 | 5 | 3.89 | 1.67 | False |
| base16_grid | 3000000 | 95 | 100 | 95 | 46 | 4 | 5.04 | 2.27 | False |
| spx | 1000000 | 65 | 96 | 65 | 52 | 26 | 1.04 | 0.02 | False |
| spx | 1500000 | 92 | 100 | 92 | 26 | 6 | 2.76 | 0.92 | False |
| spx | 2000000 | 97 | 100 | 97 | 19 | 2 | 4.48 | 1.79 | False |
| spx | 2500000 | 99 | 100 | 99 | 16 | 1 | 6.22 | 2.66 | False |
| spx | 3000000 | 99 | 100 | 99 | 14 | 1 | 7.96 | 3.55 | False |
| tbill | 1000000 | 0 | 0 | 0 | 100 | 100 | 0 | 0 | False |
| tbill | 1500000 | 0 | 100 | 0 | 100 | 100 | 0.46 | 0.4 | False |
| tbill | 2000000 | 0 | 100 | 0 | 98 | 21 | 1.05 | 0.95 | False |
| tbill | 2500000 | 1 | 100 | 1 | 4 | 0 | 1.64 | 1.51 | False |
| tbill | 3000000 | 43 | 100 | 43 | 0 | 0 | 2.23 | 2.06 | False |

### The one real path (all real-price sessions, gaps skipped)

| series | account | paid_all | end_m | low_m | maxdd_pct | ok_bar | worst_month | worst_month_pct | worst_year | worst_year_pct |
|---|---|---|---|---|---|---|---|---|---|---|
| base16_grid | 1000000 | False | 0 | 0 | 100 | False | 2020-03 | -21.4 | 2018 | -1.3 |
| base16_grid | 1500000 | True | 1.19 | 0.73 | 51.7 | True | 2020-03 | -21.4 | 2018 | -1.3 |
| base16_grid | 2000000 | True | 2.94 | 1.28 | 41.8 | True | 2020-03 | -21.4 | 2018 | -1.3 |
| base16_grid | 2500000 | True | 4.7 | 1.84 | 41.7 | True | 2020-03 | -21.4 | 2018 | -1.3 |
| base16_grid | 3000000 | True | 6.46 | 2.39 | 41.7 | True | 2020-03 | -21.4 | 2018 | -1.3 |
| s6040 | 1000000 | False | 0 | 0 | 100 | False | 2022-09 | -7.4 | 2022 | -16.4 |
| s6040 | 1500000 | True | 1.78 | 1.4 | 25.5 | True | 2022-09 | -7.4 | 2022 | -16.4 |
| s6040 | 2000000 | True | 3.6 | 1.89 | 23.5 | True | 2022-09 | -7.4 | 2022 | -16.4 |
| s6040 | 2500000 | True | 5.43 | 2.38 | 22.8 | True | 2022-09 | -7.4 | 2022 | -16.4 |
| s6040 | 3000000 | True | 7.26 | 2.87 | 22.3 | True | 2022-09 | -7.4 | 2022 | -16.4 |
| spx | 1000000 | True | 0.89 | 0.67 | 38.2 | True | 2020-03 | -12.3 | 2022 | -18.3 |
| spx | 1500000 | True | 4.13 | 1.3 | 34.1 | True | 2020-03 | -12.3 | 2022 | -18.3 |
| spx | 2000000 | True | 7.37 | 1.76 | 34 | True | 2020-03 | -12.3 | 2022 | -18.3 |
| spx | 2500000 | True | 10.61 | 2.22 | 33.9 | True | 2020-03 | -12.3 | 2022 | -18.3 |
| spx | 3000000 | True | 13.85 | 2.67 | 33.9 | True | 2020-03 | -12.3 | 2022 | -18.3 |
| tbill | 1000000 | False | 0 | 0 | 100 | False | 2011-12 | 0 | 2021 | 0 |
| tbill | 1500000 | False | 0 | 0 | 100 | False | 2011-12 | 0 | 2021 | 0 |
| tbill | 2000000 | True | 0.32 | 0.32 | 84 | False | 2011-12 | 0 | 2021 | 0 |
| tbill | 2500000 | True | 0.96 | 0.96 | 61.5 | False | 2011-12 | 0 | 2021 | 0 |
| tbill | 3000000 | True | 1.6 | 1.6 | 46.5 | False | 2011-12 | 0 | 2021 | 0 |

### Model stress 2007-2009 (round 1 engine B, model prices, monthly; not real quotes)

| config | account | paid_all | end_m | low_m | maxdd_pct | worst_month | worst_month_pct |
|---|---|---|---|---|---|---|---|
| base16 | 1000000 | True | 0.71 | 0.61 | 39.1 | 2008-10 | -20.3 |
| base16 | 1500000 | True | 1.28 | 1.01 | 32.6 | 2008-10 | -20.3 |
| base16 | 2000000 | True | 1.84 | 1.4 | 29.9 | 2008-10 | -20.3 |
| base16 | 2500000 | True | 2.4 | 1.8 | 28.2 | 2008-10 | -20.3 |
| base16 | 3000000 | True | 2.97 | 2.19 | 27.2 | 2008-10 | -20.3 |
| base25 | 1000000 | True | 0.47 | 0.44 | 55.6 | 2008-10 | -34.4 |
| base25 | 1500000 | True | 0.88 | 0.76 | 49.5 | 2008-10 | -34.4 |
| base25 | 2000000 | True | 1.29 | 1.07 | 46.5 | 2008-10 | -34.4 |
| base25 | 2500000 | True | 1.69 | 1.39 | 44.8 | 2008-10 | -34.4 |
| base25 | 3000000 | True | 2.1 | 1.7 | 43.7 | 2008-10 | -34.4 |
| base8 | 1000000 | True | 1.05 | 0.74 | 26.4 | 2008-10 | -11 |
| base8 | 1500000 | True | 1.83 | 1.2 | 19.7 | 2008-10 | -11 |
| base8 | 2000000 | True | 2.61 | 1.67 | 16.4 | 2008-10 | -11 |
| base8 | 2500000 | True | 3.39 | 2.14 | 15.5 | 2008-10 | -11 |
| base8 | 3000000 | True | 4.17 | 2.61 | 15.4 | 2008-10 | -11 |

Notes on the tables:
- **AM settlement:** every quote-mode run held exactly 1 position to an AM settlement in 2010-2023 (and 4-7 PM
  settlements), notp16 included: the 21-DTE close means SET vs the SPX open barely moves these results.
- **Margin shock:** adding the +10-vol IV shock lowered 2010-2023 options P&L by 11-29% and changed no 10-year verdict; base8 passes the 5-year bars at $2.5M only with the shock.
- **Fill realism (2024-26 bars):** slippage 0 instead of 2% adds $23-57k of options P&L over 34 months; capping fills
  at 10% of the leg's bar volume (`max_volume_pct` 0.10) cuts base16's options P&L from $238k to $186k. Optlab refuses
  the volume cap with rolls, so rollstop16 has no capped run (Amendment 2).
- **Model stress 2007-2009** uses round 1's engine B (model prices, monthly marks, profit above $1M withdrawn in
  that engine): real quotes don't cover 2008. It is a label, not a result: in that model base16 on $1.0M fell 39% and
  survived; base25 fell 56%.

## 3. Variant count

29 Optlab runs with results out of 30 budgeted (10 quote-mode, 10 bars, 5 bars slippage-0, 4 bars volume-capped;
the rollstop16 volume-capped run is refused by Optlab). Paycheck simulations: 13 series (5 configs × 2 margin
settings + 3 controls) × 5 account sizes × 2 horizons × 3 variants = 390, all reported. One bars-only smoke run of
paycheck.py tested the code before the quote-mode runs existed; its outputs were deleted. No rule was chosen.

## 4. Caveats

- One true crash on real prices (March 2020) and no 2008 or 2000-02: the bootstrap reuses March 2020's blocks; a
  history with more crashes would push the drawdown odds higher, a calmer one lower.
- The PM margin is a proxy checked at the close; a broker could have forced sales in March 2020 (no margin call
  happened in any run, including with the IV shock).
- 16:00 quotes and daily closes only; no size limit in quote mode, so zero-volume strikes can fill there.
- The 2024-26 era is SPY ×10 on last-trade bars, not SPX quotes.
- Taxes are a simple federal approximation; CPI is not in the lake, so inflation is a flat 3% escalator.
- Bootstrap probabilities assume the future mixes calm and crash periods like 2010-2026 did.

## 5. Draft docs/RESEARCH.md row

| spx_put_paycheck | 2026-12-07 | Fixed $10k/month withdrawals from the SPX put book (real SPX bid/ask 2010-23 with SET settlement + SPY×10 bars 2024-26), daily block bootstrap 5/10 years, $1-3M; controls S&P 500, T-bill, 60/40 | **No**: base16 fails at every size (P(DD ≥ 40%) 46-50% over 10 years even at $3M, though at $2M 87% of paths pay every check and end ≥ 75%); S&P 500 also fails the 10-year DD bar, 60/40 passes at $2.0M; rollstop16 passes at $2.0M (not promoted) | [README](../research/spx_put_paycheck/README.md) |
