# Plan: how likely is $10-15k a month? (synthesis of rounds 1-3)

Written 2026-12-06 before any number below was computed. No new backtests: this study only re-reads the monthly
outputs of [round 1](../spx_put_income/README.md) (model + real SPY×10), [round 2](../spx_put_defense/README.md)
(rules on real 2024-26 prices) and [round 3](../spx_put_real_quotes/README.md) (real SPX bid/ask 2010-2023). Changes
after the first run go in "Amendments", dated, with the reason.

## Question and decision

**Question (the user's spec, unchanged):** a $1,000,000 portfolio-margin account sells SPX puts about 45 days out,
4-32 delta, always holding some and adding size as VIX rises (20% of buying power below VIX 15, 25% at 15-20, 30% at
20-30, 35% above 30). How likely is $10,000-$15,000 a month in net income?

The rounds each answered on one window with point estimates. This round turns them into one likelihood statement:
probabilities with confidence intervals, over the horizons an account owner lives through (a month, 1, 3 and 5
years), with the crash cost on the same page.

**Decision bar (fixed now):** "likely" = P(average net over a 5-year horizon ≥ $10k a month) ≥ 70% with the lower end
of its 90% interval ≥ 50%. Otherwise the answer stays "unlikely", and the report gives the account size (or margin
assumption) at which the median month would reach $10k.

## Evidence (fixed now; no selection happens in this round)

| id | source | engine | months | rule |
|---|---|---|---|---|
| R3 | `spx_put_real_quotes/monthly.csv`, runs `TRAIN_dd_base` + `HOLDOUT_dd_base` (dd = 04, 08, 16, 25, 32), `excluded = 0` | Optlab, real SPX 16:00 bid/ask | 2010-01..2023-12 minus 2014 and 2021 H1 (150) | the user's spec: S1 steps, 35% cap, TP 50% else 21 DTE, PM proxy −15% house |
| R1A | `spx_put_income/monthly.csv`, engine A, underlying SPY (×10), schedule S1, pm 0.15, window A_SPY | real SPY bar closes, model fills | 2024-02..2026-11 (34 complete months) | same spec |
| R1B | `spx_put_income/monthly.csv`, engine B (model), S1, pm 0.15, windows TRAIN + HOLDOUT + OVERLAP | Black-Scholes + skew fit | 2000-01..2026-11 | same spec; tail evidence (2000-02, 2008) only |

- **Primary series** per delta: R3 2010-2023 spliced with R1A 2024-2026 (184 months, all real prices). Deltas 4, 8,
  16, 25, 32 (R1A has the same deltas). Each segment is a fresh $1M with realized P&L withdrawn, so months are
  comparable dollars.
- **Rule alternatives** on R3 only (both windows exist): the pre-registered round-3 pick (16Δ no take profit,
  `notp`), the user's roll rule (`uroll`), roll + 2× stop (`uroll+sl200`), martingale (`mart`).
- **Long-history check:** the same statistics on R1B 2000-2026 per delta (the only source with 2000-02 and 2008).

## Metrics

Per series, from monthly `net` (realized options P&L, the income); `econ` (R3) / `mtm` (R1) for drawdown:
1. Mean and median month; P(month ≥ $10k), P(month ≥ $15k), P(month < 0), P(month ≤ −$100k).
2. **Horizon likelihood:** P(average monthly net over H ≥ $10k) and ≥ $15k for H = 12, 36, 60 months, and
   P(cumulative economic drawdown ≥ $250k / ≥ $500k within 60 months).
3. Uncertainty: stationary block bootstrap (mean block 6 months, 10,000 resamples, seed 20261206), blocks drawn
   inside contiguous segments (gaps 2014, 2021 H1 and the 2023/2024 splice are segment breaks). 90% intervals for the
   one-month probabilities from the same bootstrap.
4. Account size for a $10k / $15k mean and median month, by linear scaling (sizing is a fixed share of buying power and
   P&L is withdrawn, so dollars scale with the account; contract rounding ignored).

## What this round can't fix

Margin model (one PM proxy), 16:00 fills, the 2014 / 2021 H1 gaps, R1A model fills on real closes, and the
fact that 184 months hold one March 2020 and no 2008 on real prices. The bootstrap treats the past mix of calm and
crash months as the future mix.

## Amendments

(none yet)
