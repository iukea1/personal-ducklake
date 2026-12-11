# Plan: SPX put income on real OptionsDX bid/ask quotes, 2010-2023 (Optlab only)

Written 2026-12-06 before any run of this study (round 3 of `research/spx_put_income/` and
`research/spx_put_defense/`). Changes after the first run go in "Amendments", dated, with the reason.

## Question and decision

**Question:** a $1M portfolio-margin account sells ~45 DTE SPX puts at 4-32Δ, always on, sized up with VIX to a 35%
buying-power cap. On real 16:00 bid/ask quotes, how likely is $10k-$15k a month net, and which defensive rule gives the
best dollar outcome?
**Decision:** adopt a rule for paper trading (it clears the constraints on HOLDOUT), or keep "unlikely" and drop the
income target.

## Prior work

- Round 1 (model, 2000-2026): mean net $3-6k a month, P(≥ $10k) 20-44%, 2020-03 losses $340-427k; real SPY×10
  2024-26 $4.6-9.2k. Round 2 (real SPY×10 2024-26): pick martingale 16Δ, $6.5k HOLDOUT; stops cut drawdown but earn
  less; the roll rule $6.9-8.6k; crash tails only from the model. This round adds real SPX quotes through 2011,
  2015, Feb 2018, Q4 2018, March 2020 and 2022, with the bid/ask spread paid on every fill.

## Data (measured 2026-12-06)

- `lake.optionsdx_spx_quotes` (OptionsDX EOD bid/ask, 16:00 ET): 2010-01-04..2023-12-29; no 2014, no 2021-01..06;
  245-252 quoted sessions a year otherwise; the shortest other month is 2011-01 (15 sessions).
- SPX open/close, VIX, rates, SPY dividends: as in Optlab (`index_prices`, `market_regime_daily`, `rates_daily`).

## Engine and fixed rule (base)

Optlab only (`backtest/`, `optlab.cli run --json`), quote mode: `"ticker": "SPX", "quotes": "optionsdx",
"quote_series": "both"` (sell at the bid, buy at the ask, mark at the mid floored at intrinsic; AM monthlies settle at
the SPX open, SPXW at the close).
- Short put; weekly entries (first session of the week); target 45 DTE within 35-55, any expiry (`monthly_only`
  false); strike = BS |delta| (from the mid) nearest the target; `max_delta_miss` = max(0.02, 0.25 × δ);
  `min_volume` 0 (vendor volume is 0 on many out-of-the-money SPXW rows before 2016; fills are at the real bid
  anyway; the share of fills on zero-volume rows is reported).
- Exits at the close: take profit 50% (`trigger` close, on the executable ask), else close at 21 DTE
  (`exit_at_dte` 21, `exit_sessions_before_expiry` 0).
- Sizing: `vix_steps` S1 [[15, .20], [20, .25], [30, .30], [null, .35]], `vix_tranche` 1/3, `max_bp_util` 0.35.
- Margin: `margin_model` pm, `pm_grid {"house_move": -0.15}` = FINRA 4210(g) grid −8%..+6% plus a −15% house point,
  IV held (comparable to rounds 1-2's −15% stress). Margin call = requirement > equity → liquidate largest
  requirement first (`margin_call` liquidate); counted.
- Account: $1M, `premium` money_market (realized P&L kept out of sizing, = rounds 1-2's monthly withdrawal),
  `interest_on_cash` false, `slippage_pct` 0, `fee_pct` 0, `commission` $1.25 per contract per leg per fill
  (broker ≈ $0.65 + Cboe SPX customer fee ≈ $0.60).

## Windows and gaps

- **TRAIN 2010-01-04..2017-12-29** (2011, 2015-16; 2014 missing). **HOLDOUT 2018-01-02..2023-12-29** (Feb 2018,
  Q4 2018, March 2020, 2022; 2021-01..06 missing). Each from a fresh $1M. No study has used these quotes: HOLDOUT is
  clean. Select on TRAIN; run the pick on HOLDOUT once.
- Gaps: positions carry across (marks stay at the last quote, exits wait for the next quoted session, settlement
  needs no quote, entries skip). Monthly statistics exclude months with fewer than 15 quoted sessions (2014-01..12,
  2021-01..06: none quoted). Their P&L stays in totals and max drawdown. T12 = rolling 12 over consecutive included
  months inside a window.

## Metrics

net = Optlab `options_monthly.realized` (closed positions; a roll realizes the old leg); also cash and economic.
Gross premium, spread paid (`quote_spread_cost`), max drawdown = worst fall of daily cumulative options P&L from its
peak in $ (from the run's daily series; month-end economic if the series lacks it, stated), peak margin use, margin
calls, deferred exits, no-bid skips, AM/PM settlements.

## Rule menu (TRAIN, 41 runs)

- `base` at 4, 8, 16, 25, 32Δ (5).
- At 8, 16, 32Δ each (12 × 3 = 36): `notp`; `tp25`, `tp75`; `sl200`, `sl300` (`stop_loss_pct` 100 / 200: the put
  reaches 2× / 3× the credit); `uroll` (`roll` unprofitable at 21 DTE → same strike ~45 DTE in 30-60, max 3);
  `uroll+sl200`; `mart` (`after_loss` martingale, factor 2, reset on a win, cap 35%); `anti` (anti, factor 2,
  max 3 steps, ≥ 1 contract); `cap35` (control, never a candidate: factor 1 with the 35% cap = martingale's ceiling
  without doubling); `w05` (Put credit spread, 5Δ wing); `s2` (VIX steps 10/15/20/25%).

## Criterion and verdict bars (fixed now)

- Pick = the highest TRAIN mean net a month among candidates with max drawdown better than −$200k and 0 margin
  calls; ties → fewer changes, lower delta. If none qualifies: report all, no pick.
- HOLDOUT (declared now; only the pick is the test): the pick, base at all 5 deltas, `uroll`, `uroll+sl200`, `mart`,
  `anti`, `cap35`, `s2` at 16Δ.
- Verdict at X = $10k and $15k on HOLDOUT: likely = P(month ≥ X) ≥ 70% and T12 ≥ X in ≥ 70% of windows; possible =
  mean ≥ X but a bar fails; unlikely = mean < X.

## Also run (counted)

- Sensitivity: base 16Δ and the pick with `pm_grid {}` (exchange-minimum grid, no house move), TRAIN and HOLDOUT (4).
- Model comparison: base 16Δ 2013-01-02..2023-12-29 from a fresh $1M, month by month against round 1's model
  (`spx_put_income/monthly.csv`, engine B, S1, PM 15%, HOLDOUT 2013-2023, 16Δ); Feb 2018 and March 2020 in detail (1).
- Smoke: validate + one short run to confirm the payload (1).

## Deliverable

`configs/`, `harness.py`, `report.py`, `variants.csv`, `monthly.csv`, `trades.csv` (HOLDOUT pick + base: own fills,
P&L, contract ids; no vendor rows), README, VALIDATE.md; a row and section in `docs/RESEARCH.md`.

## Amendments

1. 2026-12-07, after the TRAIN pass: Optlab refuses `after_loss.factor` 1 (and `max_steps` 0), so the 3 `cap35`
   runs failed. `cap35` = martingale with factor 1.000001 and `max_steps` 1 (budget × 1.000001 at most: the same
   contracts except at a floor() edge, with martingale's 35% ceiling). The 3 runs are rerun; nothing else changes.
