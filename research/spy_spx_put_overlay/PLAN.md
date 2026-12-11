# $1M in SPY with an SPX put overlay on the spare buying power (plan)

Status: PLAN, written 2026-12-07 before any run. Amendments go at the bottom, dated, never edited in place.

## Question and decision

The user's strategy: hold $1M of SPY, and on the same portfolio-margin account sell 16-delta SPX puts at about 45 days
to expiry with the spare buying power, using up to 35% of equity, rolling at 21 DTE back out to about 45 DTE.

> Does adding the SPX put overlay to a fully invested $1M SPY account improve risk-adjusted return enough to justify
> the extra drawdown, 2016-2026 on real prices?

Decision (per roll arm): **Adopt** / **Paper trade** / **Drop** the overlay, by the bars below. The two arms are
reported side by side; no pick between them is planned.

## Prior work (docs/RESEARCH.md, read 2026-12-07)

Rounds 1-6 (`spx_put_income`, `spx_put_defense`, `spx_put_real_quotes`, `spx_put_likelihood`,
`undefined_vs_defined_risk`, `spx_put_paycheck`) studied the put book **alone** on cash: base 16Δ ~$5.5k/month on $1M,
2010-23 max DD −26% (premium swept) to −41.5% (reinvested), March 2020 the worst month; the same-strike roll + 2× stop
was the only rule with a small drawdown. None studied puts **on top of** a fully invested equity position, where the
put losses land in the same weeks the stock falls. That correlation is what this study adds. `short_put_robustness`
(SPY puts, 2024-26) and round 3's base config give the rule settings.

## Data coverage (measured 2026-12-07)

- SPY prices (`prices_adjusted`, total return): 2016-01-04 .. 2026-12-03. Nothing earlier, so the study starts 2016.
- Real SPX bid/ask (`optionsdx_spx_quotes`): to 2023-12-29; no 2021-01..06 inside the window (gap carried with stale
  marks, disclosed); AM monthlies settle on Cboe SET (PR #125).
- 2024-02-01 .. 2026-12-03: SPY option bars (last trades) ×10 as the SPX stand-in; SPX 35-55 DTE puts in bars only
  from 2026-03-06 (sensitivity). January 2024: no option data (the overlay sits out; SPY stays invested).
- VIX 2000 .., Treasury curve 1990 ...
- Regimes inside: Feb 2018, Q4 2018, March 2020, 2022 bear, April 2025. Missing: 2008, 2000-02.

## Windows

No rule is selected, so there is no TRAIN/HOLDOUT split; both eras are reported in full and stitched only for the
full-period figures (each era its own $1M start; the stitched path chains era returns, with the January 2024 seam
labeled).

## Strategy (fixed)

- Account: $1,000,000, portfolio margin (grid −8%..+6% plus the −15% house point), margin call → liquidate. SPY bought
  at the first session's close, 100% weight, dividends reinvested, never rebalanced or sold except by a margin call.
- Overlay: SPX short put, the expiry nearest 45 DTE in [35, 55], strike nearest 16Δ (Black-Scholes, skip if miss > 0.04).
  One tranche at a time. Size at each entry and roll: contracts = floor(0.35 × equity / PM requirement per contract)
  for the puts' own requirement (on top of the SPY requirement), at least 0 (no forced contract).
- **Arm A, always roll:** at 21 DTE buy back and sell a fresh 16Δ ~45 DTE put (Optlab `roll_on: "dte"`,
  `roll_dte: 21`), win or lose; no profit-take.
- **Arm B, roll losers at the same strike:** at 21 DTE a losing put rolls to the same strike ~45 DTE (up to 3 rolls,
  rounds 2-3's rule); a winning put is closed and a new 16Δ ~45 DTE put is sold.
- Costs: quote mode sells at the bid, buys at the ask, $1.25/contract/fill; bars mode 1% fee + 2% slippage per fill.
  Idle cash earns the 1M T-bill.

## Changes this study needs

1. **Optlab: allow quote mode (`quotes: "optionsdx"`) as the option source of a portfolio overlay** (today
   `portfolio.py` refuses it). Built on PR #125's branch (SET settlement), through the optlab-verify gate.

## Runs

| # | Run | Eras |
|---|---|---|
| 1-4 | Arm A, Arm B × base PM grid | 2016-23 quotes; 2024-26 bars |
| 5-8 | Arm A, Arm B × grid + IV shock (`vol_shifts` [0, +0.10]) | both |
| 9-10 | Control: SPY only, same account | both |
| 11-12 | Reference: SPY + round 3's base put rule (weekly, TP 50% / 21 DTE, VIX steps 20-35%) | both |
| 13-14 | Sensitivity: Arm A and B, bars era, slippage 0 | 2024-26 |
| 15-16 | Sensitivity: Arm A and B on SPX bars | 2026-03-06 .. |

Budget: 16 runs. Plus a 10,000-path stationary block bootstrap of daily returns (mean block 63, fixed seed) over 10
years for P(max DD ≥ 30% / ≥ 40%) of each arm vs SPY only, reusing `research/spx_put_paycheck/paycheck.py`'s method.

## Criterion and verdict bars (fixed now), per arm, base PM grid, stitched 2016-2026

- **Adopt:** `sharpe_excess` ≥ SPY-only's + 0.10, **and** max drawdown no more than 5 points deeper than SPY-only's,
  **and** `options_pnl` > 0 in both eras, **and** no margin call (base grid and IV shock).
- **Paper trade:** `options_pnl` > 0 in both eras and `sharpe_excess` ≥ SPY-only's, but the drawdown is 5-15 points
  deeper, or a margin call happens only under the IV shock.
- **Drop:** anything else.
- Also reported: CAGR, extra return per year vs SPY, worst month and worst trade, March 2020 and 2022 paths, upside /
  downside capture vs SPY, peak margin use, bootstrap P(DD ≥ 30% / 40%).

## Controls

SPY only (same account, no overlay); round 3's base put rule on top of SPY (reference, not a candidate); T-bill.

## Deliverable

`research/spy_spx_put_overlay/` (PLAN, harness, configs, report, README with Rerun, CSVs), a row and section in
`docs/RESEARCH.md`, the Optlab change as its own PR, and a LedgerLite page in the house style if the user wants one.

## Amendments



1. 2026-12-07, before any run: how the fixed strategy maps onto Optlab fields (no rule changed, no runs added).
   Optlab sizes an overlay on the margin excess (equity − the stock's initial requirement; SPY under PM = `pm_move`
   0.15 of its value) and caps it at `max_bp_util` × equity − (stock + options requirement). So "0.35 × equity of
   puts on top of SPY's own requirement" is `bp_pct` 0.4118 (= 0.35 / 0.85) and `max_bp_util` 0.50 (= 0.15 + 0.35).
   "One tranche at a time" is `max_open` 1 with `entry_freq` daily, so after a close (Arm B's winners at 21 DTE, or
   a stop-out) the next put opens at the next session's close, not the same one. Arm A = `roll_on: dte`,
   `roll_dte` 21, `roll_qty: resize`, no take-profit, hold to expiry otherwise; Arm B = the `roll` object (same strike,
   [30, 60] DTE, ≤ 3 rolls, unprofitable only) + `exit_at_dte` 21. The reference rule's VIX steps (20-35%) are a
   target for the **total** requirement in Optlab (stock included), so they are entered as 35/40/45/50% to keep 20-35%
   for the puts on top of SPY's 15%.
2. 2026-12-07, bars era. The reference run R12 first ran with the VIX steps entered as 20/25/30/35% of **total**
   requirement (stock included), i.e. only 5-20% for the puts; Amendment 1's mapping (35/40/45/50%) was written while
   that run was in flight. R12 was rerun once with the mapped steps (the result of record); the first run is kept
   outside the repo and not reported. Count: 11 bars-era runs for the 10 planned (one fix-and-rerun of the reference,
   which is not a candidate).
3. 2026-12-07, before the quote era: Optlab gained `bp_base: "equity"` (worktree optlab-overlay-quotes, with the SPX
   quote-mode overlay): contracts = floor(`bp_pct` × equity / PM requirement per contract), entries capped so the
   options' requirement stays ≤ `max_bp_util` × equity on top of the stock's, and stock + options ≤ equity. That is the
   plan's sizing exactly, so both eras now use `bp_base` equity, `bp_pct` 0.35, `max_bp_util` 0.35, and the reference's
   VIX steps go back to 20/25/30/35% (they now apply to the options' own requirement). Amendment 1's mapping and the 11
   bars-era runs made with it are superseded (kept in the count, not reported); the 10 bars-era runs are rerun from
   that worktree. Quote mode: `fee_pct` 0 (the spread is real), $1.25 per contract per fill. Count so far: 11
   superseded + 10 bars + 6 quote = 27 Optlab runs for the 16 planned.
