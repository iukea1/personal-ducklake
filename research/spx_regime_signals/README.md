# SPX regime signals at entry vs the 45-DTE 16Δ short put (real bid/ask, 2010-2023)

Plan, written before any outcome was computed: [PLAN.md](PLAN.md) (no amendments). Index:
[docs/RESEARCH.md](../../docs/RESEARCH.md). Prior work: [spx_put_real_quotes](../spx_put_real_quotes/README.md) (same
quotes, same engine), [premium_iv_filters](../premium_iv_filters/README.md) (the single-stock version: noise).

**Question:** do extremes in SPX 30-day put skew, the VIX term structure or the VIX level, measured at entry, predict
the outcome of a 45-DTE 16Δ SPX short put sold at the bid and bought back at the ask? **Decision:** whether a
"regime" line on the daily brief earns `validated` status (sell more / less / not at all in that regime).
**Run:** 2026-12-06, lake snapshot 68766 (Optlab quote mode, `quotes: optionsdx`).

**Answer: no. Every feature is noise on the pre-registered exit (buy back at 21 DTE).** No feature's top-minus-bottom
difference kept its TRAIN sign with |t| ≥ 2 on HOLDOUT; every HOLDOUT |D| sits well inside the shuffled-feature
placebo's 95th percentile (71-86 pp). The regime lines on the daily brief stay informational. High-VIX / high-skew /
flat-term entries had the higher median and win rate but the fatter left tail (they are the weeks before and during
the 2018 and 2020 selloffs), so their mean is set by a handful of crash trades and flips sign between windows.

## Headline (exit at 21 DTE, P&L % of the premium received, per 1-lot entry)

| feature (top − bottom) | TRAIN D (t) | HOLDOUT D (t month / quarter) | HOLDOUT placebo p95 \|D\| | n top / bottom (HOLDOUT) | verdict |
|---|---|---|---|---|---|
| skew_pct T3 − T1 | +2.9 (0.23) | −17.4 (−0.29 / −0.27) | 73.9 | 111 / 69 | noise |
| ratio_pct T3 − T1 (put25/ATM) | −20.6 (−1.25) | −33.3 (−0.55 / −0.48) | 74.3 | 68 / 118 | noise |
| vix_term T3 − T1 (VIX/VIX3M) | +2.6 (0.15) | −14.3 (−0.29 / −0.27) | 71.6 | 144 / 62 | noise |
| backwardation − contango | +14.3 (0.65) | −4.2 (−0.09 / −0.07) | 85.6 | 33 / 248 | noise |
| vix_pct T3 − T1 | +26.2 (1.40) | −53.1 (−1.13 / −1.02) | 73.2 | 144 / 58 | noise |
| *unconditional rule* | mean 37.6, median 72.4, worst 5% −142, n 313 | mean 3.7, median 78.5, worst 5% −300, n 281 | | | control |

Buckets by HOLDOUT (21 DTE; mean / median / worst 5% of P&L % of premium; mean max adverse move as % of premium):

| feature | T1 (low) | T2 | T3 (high) |
|---|---|---|---|
| skew_pct (cuts 0.25 / 0.62) | 14.1 / 69.4 / −246; MAE 103 | 6.2 / 73.0 / −288; 113 | −3.2 / 86.4 / −428; 130 |
| ratio_pct (0.40 / 0.75) | 18.5 / 82.3 / −306; 111 | 0.6 / 78.6 / −292; 102 | −14.8 / 73.8 / −321; 150 |
| vix_term (0.850 / 0.906) | 8.4 / 73.8 / −300; 111 | 18.1 / 71.8 / −199; 89 | −5.8 / 84.0 / −408; 135 |
| vix_pct (0.19 / 0.56) | 35.9 / 73.6 / −115; 71 | 18.2 / 74.9 / −302; 85 | −17.2 / 83.7 / −476; 155 |
| backwardation (flag) | contango 4.2 / 75.1 / −299; 114 | | backwardation 0.0 / 87.7 / −254; 143 |

**Sensitivity, hold to expiry (not a verdict input):** all noise except `ratio_pct`, which is "weak" (TRAIN −10.4,
HOLDOUT −108.3 pp, t −1.00, placebo p95 112). Backwardation's TRAIN t 2.52 (+33.9 pp) fell to +14.7 (t 0.32) on
HOLDOUT. Unconditional: TRAIN mean 68.6 / median 99.9 / worst 5% −106; HOLDOUT 23.0 / 99.95 / −350.

Every bucket, both windows, both exits: `summary.csv` (feature, bucket, cut points, n, mean, median, worst5,
win_rate, MAE mean/p95, SPX drawdown); every test: `tests.csv`.

## Rerun

From the repo root of a checkout with `backtest/.env` (a worktree: link it). Read-only; ≈ 1 minute.

```bash
export DUCKDB_MEMORY_LIMIT=6GB; OUT=/tmp/regime        # any scratch folder: payloads carry our fills, not for git
(cd backtest && uv run python ../research/spx_regime_signals/harness.py ../research/spx_regime_signals/configs/spec.json $OUT -j 2)
(cd backtest && uv run python ../research/spx_regime_signals/analyze.py $OUT)   # writes summary.csv, tests.csv here
```

A clean-shell (`env -i`, PATH with `uv` only) rerun on 2026-12-06 reproduced `summary.csv` and `tests.csv` byte for
byte (same snapshot 68766). The placebo uses a fixed seed (20261206).

## Method

- **Outcomes: Optlab quote mode, not SQL.** Round 3 had already validated this rule's fills (sell at the bid, buy at
  the ask), selection (BS delta from the mid), AM/PM settlement and gap handling; a SQL replication would have had to
  re-derive all of that and then be checked against Optlab anyway. Fixed 1-contract sizing makes entries independent,
  so one 2010-2023 run per exit gives every trade (597 at 21 DTE, 594 to expiry). Rule: weekly entries, expiry
  nearest 45 DTE (35-55), put nearest 16Δ, no take profit or stop, $1.25 per contract per fill.
  `pnl_pct` = Optlab net P&L / premium received; MAE = worst mid mark (floored at intrinsic) over the hold minus the
  entry bid, as % of the bid, from the contract's own quotes; SPX drawdown = lowest `underlying_last` over the hold.
- **Features at the entry close:** `skew_pct` / `ratio_pct` = percentile of put25 − call25 / put25 ÷ ATM (30-day,
  `optlab.market_volatility._spx_quotes_skew`, the Market-tab SPX-quotes method) among the trailing 252 quoted
  sessions; `vix_term` = VIX / VIX3M; `backwardation` = vix_term ≥ 1; `vix_pct` = VIX percentile over 252 sessions
  (`lake.market_regime_daily`). Tercile cut points from TRAIN entries only.
- **Windows:** TRAIN entries 2010-01-04..2017-12-29 (313; entries resolving after 2017 dropped), HOLDOUT
  2018-01-02..2023-12-29 (281). Round 3's split, reused: round 3 had seen this rule's HOLDOUT aggregates but never
  split them by regime; odd/even years would not be unseen either and would put overlapping trades on both sides.
- **Controls:** the unconditional rule; a shuffled-feature placebo (2,000 permutations within the window, same cut
  points); t from OLS on a top-bucket dummy with CR1 errors clustered by entry month (quarter as a check).

## Variant count

1 smoke run + 2 Optlab runs (21 DTE, expiry); 5 features × 2 exits = 10 cells, each computed once on TRAIN and once
on HOLDOUT; 1 code fix before the first output (DuckDB lambda syntax), 1 clean-shell rerun. No amendments.

## Caveats

- **Few independent crashes.** HOLDOUT's mean is set by Feb 2018, Q4 2018, March 2020 and 2022; weekly entries with
  ~24-day holds overlap, so the effective sample is closer to dozens of episodes than 281 trades. Month clustering
  does not remove cross-month overlap.
- **Point in time:** features and fills share the 16:00 snapshot (VIX closes at 16:15). The skew percentile reaches
  back across the 2014 and 2021 H1 gaps (252 quoted sessions); 20 TRAIN entries (early 2010) have no skew percentile.
- **Fills:** one vendor's 16:00 bid/ask, no size limit; AM monthlies settle on the SPX open proxy (DATA_GAPS row).
- **Licence:** only aggregates are kept here; the Optlab payloads (our fills) stay in a scratch folder.
- Not tested: sizing by regime (a 1-lot rule), other deltas/DTEs, intraday entry, VX futures term structure.
