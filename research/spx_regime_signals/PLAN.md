# Plan: SPX regime signals (put skew, VIX term structure, VIX level) for the 45-DTE 16Δ short put

Written 2026-12-06 before any outcome was computed (only data coverage was measured). Changes after the first run go
in "Amendments", dated, with the reason.

## Question and decision

**Question:** measured at entry, do extremes in SPX 30-day put skew, the VIX term structure or the VIX level predict
the outcome of a 45-DTE 16Δ SPX short put sold at the bid and bought back at the ask (real OptionsDX quotes)?
**Decision:** whether any "regime" line on the daily brief earns `validated` status, i.e. a rule "sell more / less /
not at all when feature X is in bucket B". No → the regime lines stay informational.

## Prior work

- `research/spx_put_real_quotes/` (round 3, same quotes, same engine): the always-on 16Δ put with no take profit,
  held to 21 DTE, was its pick (TRAIN 2010-17 $7.7k/month → HOLDOUT 2018-23 $7.1k); March 2020 is where the money is
  lost. It never split outcomes by regime at entry.
- `research/premium_iv_filters/`: IV level/rank filters on single-stock 30Δ options were noise (HOLDOUT t 0.55 /
  −1.29; placebo splits as large). This study is the index-level regime version.
- `research/short_put_robustness/`: no SPY/SPX short-put filter survived out of sample; its TEST window
  2026-01-02..2026-12-03 is spent and outside these quotes anyway.
- `research/spx_put_defense/`: VIX / contango entry filters cut drawdown but lost income (model + SPY×10 2024-26).
- This study adds: per-trade outcomes on real bid/ask conditioned on point-in-time regime features, with a placebo.

## Data (measured 2026-12-06)

- `lake.optionsdx_spx_quotes` 2010-01-04..2023-12-29 (no 2014, no 2021-01..06; DATA_GAPS row exists): the trades
  (through Optlab quote mode) and the skew feature. Aggregates only leave this folder (licence).
- `lake.market_regime_daily` 2009-2023, every session: `vix`, `vix3m`, `vix_term` (= VIX / VIX3M). Backwardation
  (vix_term ≥ 1) share by year: 0-21% (2012, 2017, 2021, 2023 ≈ 0%; 2011, 2018, 2020 ≈ 21%).
- Regimes inside: 2010 flash crash, Aug 2011, Aug 2015, Feb 2018, Q4 2018, March 2020, 2022. Missing: 2008-09, 2014,
  2021 H1. No new gap found.

## Engine (outcomes): Optlab quote mode, not a SQL replication

Optlab `run --json` with `quotes: optionsdx` through a copy of round 3's harness. Reason: round 3 already validated
this exact rule's fills, settlement (AM monthlies on the SPX open proxy) and gap handling; a SQL replication would
have to re-derive Optlab's own BS delta selection (curve r, SPY-yield q, settlement-date DTE, AM dating change) and
then be validated against it anyway. Fixed sizing (1 contract per entry, `max_open` none) makes every weekly entry
independent, so ONE run over 2010-01-04..2023-12-29 per exit rule gives every trade; trades are assigned to a window
by entry date.

Rule (round 3 base minus sizing/TP): weekly entries (first session of the week), expiry nearest 45 DTE in 35-55,
short put nearest 16Δ (BS from the mid, `max_delta_miss` 0.04), sold at the bid; `min_volume` 0; $1.25 commission per
contract per fill; no slippage beyond the spread; `trigger` close.
- **Primary exit (pre-registered): buy back at the ask at 21 DTE** (`exit_at_dte` 21, no take profit, no stop).
- **Sensitivity: hold to expiry** (cash settlement). Reported, not a verdict input.

Per trade: `pnl_pct` = Optlab net P&L / (entry bid × 100) × 100 (% of premium received);
`mae_pct` = worst mark-to-market loss during the hold, (max mid mark − entry bid) / entry bid × 100, from the
contract's own quotes (SQL, mid floored at intrinsic = Optlab's mark); `spx_dd` = min SPX (underlying_last) over the
hold / entry SPX − 1. TRAIN entries whose exit falls after 2017-12-29 are dropped (outcome inside HOLDOUT).

## Features (all known at the entry session's 16:00 close; same snapshot the trade fills on)

1. `skew_pct`: SPX 30-day skew = put25 − call25 IV, the Optlab Market-tab method (`market_volatility._spx_quotes_skew`,
   imported, not retyped), as a percentile rank of today's value among the trailing 252 quoted sessions (today
   included; needs ≥ 126; early 2015 and late 2021 reach back across the gaps, stated).
2. `ratio_pct`: put25 / ATM IV, the same percentile.
3. `vix_term`: VIX / VIX3M (level, not a percentile).
4. `backwardation`: vix_term ≥ 1 (two buckets: backwardation vs contango).
5. `vix_pct`: VIX percentile rank among the trailing 252 sessions (today included).

Buckets: terciles of each feature over TRAIN entries (cut points fixed on TRAIN, applied unchanged to HOLDOUT);
`backwardation` is its own 2-bucket flag.

## Windows

TRAIN = entries 2010-01-04..2017-12-29; HOLDOUT = entries 2018-01-02..2023-12-29 (round 3's split, reused).
**Disclosure:** round 3 used this split to pick a short-put rule and reported this very rule's HOLDOUT aggregates
(e.g. March 2020), so HOLDOUT outcomes are not unseen; no study has split them by regime. Why not odd vs even years:
round 3 saw every year, so no split is unseen for outcomes; odd/even would also put adjacent, overlapping trades and
autocorrelated regimes on both sides (Dec 2019 vs Jan 2020) and let cut points use the future. The chronological
split keeps cut points in the past and the HOLDOUT has the crashes the question is about (Feb 2018, Q4 2018, 2020,
2022). Tercile cut points and the analysis code are fixed before HOLDOUT is computed; HOLDOUT is computed once.

## Statistic, controls

- Per feature: D = mean `pnl_pct`(top bucket) − mean `pnl_pct`(bottom bucket) (backwardation − contango for the flag).
- t-stat: OLS of `pnl_pct` on a top-bucket dummy over top ∪ bottom entries, standard errors clustered by entry month
  (CR1). Overlapping holds across adjacent months remain (caveat); quarter-clustered t also reported.
- Controls: (a) the unconditional rule (all entries in the window); (b) shuffled-feature placebo: 2,000 permutations
  of the feature across the window's entries (each entry gets a random other week's value), same cut points, the
  95th percentile of |D|; (c) month-clustered t above.
- Each bucket: n, mean, median, worst 5% (5th percentile) of `pnl_pct`, mean and 95th percentile of `mae_pct`.

## Verdict bars (per feature, primary exit, fixed now)

- **validated**: (1) D has the same sign on TRAIN and HOLDOUT, (2) |t| ≥ 2 (month-clustered) on HOLDOUT, (3) |D| on
  HOLDOUT > the HOLDOUT placebo 95th percentile of |D|. The rule then reads: size down in the worse bucket
  ("don't sell" only if that bucket's mean `pnl_pct` < 0 on both TRAIN and HOLDOUT), normal size otherwise.
- **weak**: same sign and |t| ≥ 1 on HOLDOUT but a bar fails → informational only.
- **noise**: otherwise.
- Multiplicity: 5 features are tested; with 5 tests a Bonferroni reading needs |t| ≥ 2.58. A feature passing at 2.0
  but not 2.58 is reported as such.

## Variant budget

2 Optlab runs (21 DTE, expiry) + 1 smoke; 5 features × 2 exits = 10 feature-exit cells, each computed once on TRAIN
and once on HOLDOUT; 1 clean-shell rerun. Anything else is an amendment.

## Deliverable

`research/spx_regime_signals/`: PLAN.md, `configs/`, `harness.py` (copy), `analyze.py`, `summary.csv`, `tests.csv`,
README with "Rerun"; a row and section in `docs/RESEARCH.md`. No per-trade file (it would carry vendor-derived prices).

## Amendments

(none yet)
