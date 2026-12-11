# SPX put paycheck: can selling SPX puts pay you $10k a month? (round 6, plan)

Status: PLAN, written 2026-12-07 before any run. Amendments go at the bottom, dated, never edited in place.

## Question and decision

"Can you make $10k a month selling SPX puts?" Rounds 1-5 answered "rarely, on $1M" by measuring average monthly
P&L. A reader who wants $10k a month wants a **paycheck**: $10k taken out every month, whatever the market did,
from an account that must survive. This study asks:

> How much capital does a fixed $10k monthly withdrawal from a 45-DTE SPX put book need to survive 5 and 10 years,
> how often does it fail, and does it beat simply holding the S&P 500 (or T-bills) with the same withdrawals?

Decision it feeds (the user's and LedgerLite's published answer):
- **Viable at $A**: the smallest account that passes the bars below is at most $1.5M and the put book passes at a
  smaller account than the S&P 500 control.
- **Only with a lot of capital**: the smallest passing account is above $1.5M, or the S&P control passes at an
  equal or smaller account (then the honest advice is "hold the index and withdraw").
- **No**: no tested account passes.

## Prior work (docs/RESEARCH.md, read 2026-12-07)

| Round | Study | Found | Limitation this round fixes |
|---|---|---|---|
| 1 | `spx_put_income` | Model 2000-2026: mean net $3.1-5.9k/month on $1M; no cell passes | Model prices (engine B); profit above $1M withdrawn, not a fixed paycheck |
| 2 | `spx_put_defense` | Martingale 16Δ $6.5k; stops cut DD but earn less | SPY×10 last trades, 17 months to select on |
| 3 | `spx_put_real_quotes` | Real SPX bid/ask 2010-23: base 16Δ $5.5k, pick no-TP $7.1k HOLDOUT, 2020-03 −$382k | AM monthlies settle on the SPX **open** (proxy); one PM scenario with no IV shock; zero-volume strikes filled |
| 4 | `spx_put_likelihood` | P(5-year average ≥ $10k) 3-6%; ~$1.8M needed for a $10k **mean** | Bootstraps **monthly** results (understates daily troughs); averages, not withdrawals; no control |
| 5 | `undefined_vs_defined_risk` | Spreads aren't safer at equal buying power | (not a paycheck question) |
| — | `spx_regime_signals` | No entry signal helps | (not repeated) |

What this round adds: (1) the paycheck framing with ruin and capital-needed answers, (2) the S&P 500 and T-bill
controls with the same withdrawals, (3) AM settlement on Cboe's real SET value, (4) a harsher margin test (IV
shock), (5) fill realism sensitivity, (6) daily-path bootstrap instead of monthly, (7) after-tax income
(Section 1256), (8) 2024-2026 on real prices joined to 2010-2023.

## Data coverage (measured 2026-12-07, lake snapshot ~68903)

- `optionsdx_spx_quotes`: 2010-01-04 .. 2023-12-29, 3,115 sessions; no 2014, no 2021-01..06. `settlement_value`
  (SET for AM rows) populated: 303 settlement dates since 2023 checked; SET in `index_prices` 2000-01-04 ..
  2026-12-04 (6,651 rows).
- SPY option bars (Alpaca, last trades): 2024-02-01 .. 2026-12-03. SPX 35-55 DTE puts in bars only from 2026-03-06.
- `dolthub_option_quotes` SPY: 2019-05-10 .. 2026-12-04, 1,224 days, thin (e.g. 2024-06-14: 3 expiries at 14/28/49
  DTE × 21 strikes per side). Optional fill cross-check, not a primary input.
- VIX 2000 .., Treasury curve 1990 .., SPX index 2000 .., SPY prices 2016 .. (SPX + SPY dividend yield before 2016).
- **Missing regimes on real prices:** 2008-09, 2000-02 (no option quotes). Shown only as a labeled model stress
  (round 1 engine B), never in the headline. January 2024: no option data.

## Windows

No rule is selected in this round: every configuration is fixed now (taken from rounds 1-3), so there is no TRAIN /
HOLDOUT split to spend. All real-price history (2010-2023 quotes, 2024-02..2026-12 SPY×10) is used descriptively.
Every earlier window is spent (round 3's HOLDOUT 2018-23, the short-put TEST 2026), which is why nothing is tuned.

## Configurations (fixed, from earlier rounds)

| Id | Rule | Source |
|---|---|---|
| base16 | weekly ~45 DTE (35-55), 16Δ, TP 50% or close at 21 DTE, S1 VIX steps 20/25/30/35% under a 35% cap | round 1/3 base |
| notp16 | base16 without the TP (round 3's pick) | round 3 pick |
| rollstop16 | base16 + same-strike roll at 21 DTE (≤ 3) + 2× credit stop | round 3's only DD < $200k rule |
| base8, base25 | base16 at 8Δ and 25Δ | delta sensitivity |

Engine: Optlab quote mode 2010-2023 (sell at bid, buy at ask, mark at mid, $1.25/contract/fill) + SPY×10 option-bar
mode 2024-02..2026-12 (1% fee + 2% slippage per fill). Premium reinvested (no sweep), so the daily return stream is
a % of equity. Withdrawals are applied in the study code (below), not in Optlab.

## Changes this round needs

1. **Optlab: AM monthlies settle on `settlement_value` (Cboe SET)** instead of the SPX open. Small engine change,
   through the optlab-verify gate (check suite, baselines unchanged except the quote-mode cases, which are
   re-baselined with the diff shown).
2. **Margin stress:** PM grid moves −8%..+6% plus the −15% house point **and** `vol_shifts` [0, +0.10] (TIMS-like
   IV shock), margin call → liquidate. Existing Optlab fields, no code change.
3. **Fill realism sensitivity** (existing fields): `slippage_pct` 0 / 0.02, and `max_volume_pct` (skip zero-volume
   strikes) on the 2024-26 bars. Quote-mode fills already cross the spread.

## Method

1. Run the 5 configs × 2 margin settings (base grid; grid + IV shock) on 2010-2023 quotes and 2024-26 SPY×10:
   20 Optlab runs, plus 5 runs with slippage 0 for sensitivity (25 total).
2. From each run take the **daily % return** of the account (premium reinvested; T-bill interest on idle cash on).
3. **Paycheck simulation** (study code, DuckDB + numpy): for account sizes $A ∈ {1.0, 1.5, 2.0, 2.5, 3.0}M, start
   at $A, apply the daily returns, withdraw $10,000 on the first session of each month (inflation-adjusted by CPI-U
   as a sensitivity: CPI is not in the lake → fixed $10k is the primary, a 3%/yr escalator the sensitivity).
   - Historical path: 2010-01 .. 2026-11 as one sequence (gaps 2014 / 2021-H1 / 2024-01 skipped, disclosed).
   - Bootstrap: stationary block bootstrap of **daily** returns (mean block 63 sessions), 10,000 paths of 5 and
     10 years. Seed fixed.
4. **Controls with the same withdrawals and account sizes:** S&P 500 total return (SPX + SPY dividend yield before
   2016, SPY total return after), 1M T-bill, and (sensitivity) 60/40 S&P / 7-10y Treasury from the par curve.
5. **After-tax view:** SPX options are Section 1256 contracts: 60% long-term / 40% short-term. Assumed rates 20% /
   37% federal (blended 26.8%), no state; label as an assumption; S&P control taxed as a buy-and-hold (no tax until
   sold; withdrawals taxed as 50% basis, 50% LTCG at 20% as an approximation).
6. **Model stress appendix:** round 1 engine B on 2007-2009 with the same withdrawals, labeled model-only.

## Criterion and verdict bars (fixed now)

For each config and account size, over 10,000 bootstrapped **10-year** paths:
- **Pass** if P(every $10k withdrawal is paid AND the account ends ≥ 75% of $A) ≥ 80%, **and**
  P(peak-to-trough drawdown ≥ 40% at any point) ≤ 10%.
- Report the smallest passing $A per config and per control. Verdict per the Decision section, using **base16**
  for the headline (no selection among configs); the other configs are reported beside it, never promoted.
- Secondary metrics: median ending capital, P(account < 50% of $A at any point), worst historical month and year,
  `sharpe_excess` and `options_pnl` of each Optlab run, after-tax income.

## Controls

Unfiltered base rule (base16), zero-option cash (T-bill with withdrawals), buy & hold S&P 500 with withdrawals.

## Costs and risk

Quote mode crosses the real bid/ask + $1.25/contract/fill; bars mode 1% fee + 2% slippage per fill. Risk is equal
across configs by construction (same VIX-step % of buying power and 35% cap); account size is the only lever.

## Variant budget

25 Optlab runs (5 configs × 2 margin settings × 2 data eras, + 5 slippage-0) and 5 account sizes × (5 configs + 3
controls) × 2 horizons in the bootstrap. No reruns for selection. Any fix-and-rerun is counted and listed here.

## Deliverable

`research/spx_put_paycheck/` (PLAN.md, harness, configs, paycheck.py, README with Rerun, results CSVs), a row and
section in `docs/RESEARCH.md`, the Optlab SET-settlement change as its own PR, and the LedgerLite page
(`put_income`) rebuilt around the paycheck answer.

## Amendments



1. 2026-12-07, before any quote-mode run (asked by the user via the coordinator). The 5 `max_volume_pct` runs that
   "Changes" item 3 names were missing from the run count: added `B_<config>_grid_vol10` (2024-26 SPY×10 bars, base
   PM grid, 2% slippage, `max_volume_pct` 0.10). 0.10 means an entry or exit may fill at most 10% of that leg's
   bar volume that day, so a strike with zero volume never fills (the entry is skipped, an exit retries next close).
   It is a common participation cap; nothing was tuned on it. Variant budget: 25 -> 30 Optlab runs. Also clarified
   (no new runs): the bootstrap's primary series use the base PM grid; the IV-shock runs go through the same
   paycheck simulation as a margin sensitivity, never the headline.
2. 2026-12-07. `B_rollstop16_grid_vol10` cannot run: Optlab refuses `max_volume_pct` with `roll` ("roll does not
   volume-cap its buy-back: unset max_volume_pct"). Left out rather than changing the rule; 29 of the 30 budgeted
   runs produce results. (A bars-only smoke run of paycheck.py was made to test the code before the quote-mode
   runs; its outputs were deleted and are not results.)
