# Plan: is a naked short put less risky than a put credit spread?

Written 2026-12-06 before any full run. Two smoke runs on 2018 (naked vs 5Δ-wing spread, 2 contracts each) were made
first to check that spreads fill on quotes; they are counted in the variant budget and not used for any choice.

## Question and the decision it feeds

The claim: "undefined risk (a naked short put) is actually less risky than defined risk (a put credit spread)".
The claim can only be true or false **for a stated way of sizing**: with the same number of short contracts a spread
cannot lose more at expiry than the naked put (its long wing caps the loss), so the claim is really about how traders
size spreads (by buying power or by a max-loss budget, which buys many more spreads).

Decision: for the user's 45-DTE SPX short-put program, **should switching from naked puts to put credit spreads be
used as a risk-reduction step, and under which sizing rule?**

- If naked is less risky at equal buying power: don't switch to spreads to "reduce risk" when sizing by buying
  power; reduce size instead.
- If spreads are less risky only at equal contracts: spreads reduce risk only when the contract count is kept, at
  the cost of income.
- If spreads are less risky under every sizing: switching is a valid risk step.

## Prior work

- `spx_put_real_quotes` (2026-12-07): same quotes, same rule family. Its `w05` cell (5Δ-wing spread under the VIX-step
  35% buying-power cap) lost money on TRAIN at 8Δ (−$5.2k a month, max DD −$514k) while the naked base 8Δ made
  $5.3k (DD −$208k). That is one cell, inside a defensive-rule grid; this study makes the comparison the question.
- `spx_put_defense` (2024-26, SPY×10): "spreads under the same 35% cap buy far more contracts, so they don't shrink
  the dollar tail". Same direction, closes not quotes, 17 months.
- This study adds: four sizing regimes side by side (same contracts, same buying power under PM and under Reg-T, same
  max-loss budget), three wing widths, and tail metrics (CVaR, max-loss frequency, leverage) on both eras.

## Data coverage (measured 2026-12-06)

`lake.optionsdx_spx_quotes`: 2010-01-04..2023-12-29, 3,115 sessions, 16:00 ET bid/ask; no 2014, no 2021-01..06
(the `spx_put_real_quotes` README). Regimes inside: 2010 flash crash, 2011 downgrade, 2015-16, Feb 2018, Q4 2018,
March 2020, 2022 bear. Missing: 2008 (no quotes before 2010).

## Windows

No rule is selected here, so there is no pick to protect. The quotes are split into the same two eras the earlier
study used: **ERA1 2010-01-04..2017-12-29** and **ERA2 2018-01-02..2023-12-29**. ERA2 is not fresh (it was
`spx_put_real_quotes`' HOLDOUT). Instead of a holdout, the verdict must hold in **both** eras to count.

## Grid (fixed now; 64 runs)

Common rule (the earlier study's base, without VIX steps so sizing is the only thing that differs): SPX, weekly
entries at the expiry nearest 45 DTE (35-55), short put at 16Δ (Black-Scholes delta from the mid), sold at the bid,
take profit 50% (bought at the ask), else close at 21 DTE; $1.25 per contract per fill, no extra slippage;
$1M, `premium: money_market`, no interest on cash; PM = FINRA grid + −15% house point; margin call = liquidate.

Structures (4): **naked** short put; put credit spread with the long wing at **10Δ** (narrow), **5Δ**, **2Δ** (wide).

Sizing regimes (4):

| Regime | Setting | What is equal |
|---|---|---|
| `fixed` | 2 contracts per weekly entry, PM | short contracts (same notional at the short strike) |
| `bp_pm` | 8% of buying power per entry, cap 35%, PM | capital used under portfolio margin |
| `bp_regt` | same, Reg-T | capital used under Reg-T (naked ≈ 15-20% of notional, spread = width − credit) |
| `risk` | 2% of equity per entry at max loss (naked: loss at a −15% move, IV held), PM | stated max-loss budget |

Core: 4 structures × 4 regimes × 2 eras = 32 runs.
Declared sensitivities (16 + 16): the same 4 structures at **30Δ** under `fixed` and `bp_pm`; and **hold to expiry, no
take profit** at 16Δ under `fixed` and `bp_pm`.

## Metrics and criterion (fixed now)

Risk, per run: **max drawdown in dollars** (daily equity), **CVaR 5%** of monthly economic (mark-to-market) P&L,
worst month, worst trade, P(month < −5% of capital), margin calls, full-loss trades (spread loss ≥ 90% of its max).
Return: `options_pnl`, mean monthly realized P&L, `sharpe_excess`, options P&L ÷ |max DD|. Leverage: average short
notional ÷ capital.

Verdict, per sizing regime (core grid, both eras):
- **"Naked less risky"** if the naked put has a smaller |max DD| **and** a smaller |CVaR 5%| than all three spreads in
  both eras.
- **"Spreads less risky"** if all three spreads beat the naked put on both in both eras.
- Otherwise **"mixed"**, reported cell by cell.
- Risk-adjusted: "naked better risk-adjusted" if its options P&L ÷ |max DD| is at least every spread's in both eras.

## Controls

SPX buy and hold over each era (Optlab's benchmark columns); zero-trade cash (0 P&L, 0 drawdown).

## Variant budget

2 smoke + 64 planned runs. Any rerun or fix gets counted and reported.

## Caveats known up front

- 16:00 quotes only, no intraday path: a spread's short leg can be breached intraday without showing here.
- Wide 2Δ wings are often thinly quoted; a missing quote keeps the last mark.
- Assignment and pin risk at expiry are not modelled beyond settlement (SPX is cash-settled, European).
- No 2008.
