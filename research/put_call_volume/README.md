# Does big put or call volume lead to bullish or bearish outcomes?

Study run 2026-12-08, revised the same day after an independent review (PLAN.md "Post-review amendments": no new
picks, bars unchanged, every added read descriptive) and a data audit (PLAN.md "Data-audit amendments": data errors
corrected, both primaries rerun once on corrected data; section "Corrected data (iteration 2)" below). Plan, amendments and variant log: [PLAN.md](PLAN.md) (written
before any forward return was computed). Every figure below is from `out/*.csv`, written by the scripts in this
folder.

## Answer

**No.** Heavy put or call volume did not tell us where prices went next, on any reading we pre-registered, before
or after two rounds of data corrections. Every verdict below is against bars fixed before the first run.

- **Market (Cboe put/call ratios → SPX), verdict: noise.** The test uses Cboe's published ratios, which count
  Cboe-venue volume (a 2024+ cross-check against the all-exchange ratio is in section A). Pre-registered primary,
  equity put/call 10-day mean in the top tenth of its trailing year ("fear") → SPX over the next 21 sessions: TRAIN
  2003-2014 +0.74 pp (t 0.94), HOLDOUT 2015-2026 +0.006 pp (t 0.01), inside a placebo band of ±1.40 pp. Screen: 0 of
  143 TRAIN cells passed |t| ≥ 2.5 as first run; 1 after the INDEX seam fix (INDEX daily ratio high, 1 session,
  t 2.54), and on HOLDOUT it is noise (+0.04 pp, t 0.45). That HOLDOUT read was not blind: the same value (+0.0362 pp,
  t 0.452) already sat in the descriptive HOLDOUT grid shown in iteration 1. The grid leans contrarian (fear followed
  by slightly higher returns in 28 of 32 HOLDOUT cells), but the lean goes away with VIX: the primary is negative in
  every VIX tercile (−0.54 pp day-weighted) and with the VIX percentile in the regression no put/call coefficient
  reaches |t| 2.
- **Market timing (C1), verdict: drop.** Leaving the market for 21 sessions after complacency (C1a) or fear (C1b):
  HOLDOUT `sharpe_excess` 0.58 and 0.67 vs buy & hold 0.68 (90% intervals of the difference −0.41..+0.24,
  −0.31..+0.24). C1b is a drawdown-avoidance rule: smaller falls, no better risk-adjusted return. C1c, the INDEX pick
  as an entry rule (in the market for one session after an INDEX fear day, else T-bills): 0.07 vs 0.68 (−0.62,
  −1.15..−0.17).
- **Single stocks (option-volume spikes → return vs SPY), verdict: noise.** Canonical numbers are on corrected data,
  version B: delisted firms put back and renamed firms mapped to their price history, `return_tr` with unconfirmed
  price jumps dropped, ex-dividend and split spikes out, source gaps NULL. Pre-registered primary (call-led minus
  put-led spikes, each against same-stock days in the same day-move quintile, 5 sessions): TRAIN +0.32 pp (t 1.06),
  HOLDOUT −0.31 pp (t −1.12), label-shuffle p95 0.57 pp. The sign flips. Balanced comparisons agree: 1-point caliper
  +0.32 pp (t 1.08) / −0.21 pp (t −0.76); ticker fixed-effects regression on the day's move +0.39 pp (t 1.57) /
  −0.04 pp (t −0.15). The volume arrives with the move: call-led spike stocks rose +1.93% / +1.79% against SPY over
  the 5 sessions before the spike and +2.68% / +2.52% on the day (TRAIN / HOLDOUT), then went flat.
- **Weekly spike baskets (C2), verdict: drop.** HOLDOUT long call-led − SPY −0.20% a week before costs, −0.40% /
  −0.80% after 10 / 30 bp one way; long call-led / short put-led −0.14% gross, −0.54% / −1.34% net.
- **A lead, not a finding.** After spikes of either side the stock drifted slightly up against similar-move days of
  the same stock in HOLDOUT (regression, version B: call-led +0.24 pp next session, t 2.81; +0.66 pp over 21
  sessions, t 2.07), less so in TRAIN (+0.04 pp, t 0.44; +0.35 pp, t 1.21). This resembles the high-volume return
  premium described in the literature (a prior, not tested here). It is below the bar, and the next-session part is
  not tradable on next-morning data.

So the Optlab "Unusual option volume" line stays **context** with the note "Tested: activity, not direction
(research/put_call_volume)", and no put/call ratio line goes on the Signals box as a signal.

## What was tested

| Angle | Signal (fixed in PLAN.md) | Outcome | Windows |
|---|---|---|---|
| A | Cboe put/call ratio, products TOTAL / EQUITY / INDEX / SPX; daily ratio (r1) and 10-session mean (r10); percentile vs the previous 252 sessions; **high** ≥ 0.90 ("fear"), **low** ≤ 0.10 ("complacency") | SPX log return from the close of t+1 (Cboe publishes after the close) over 1 / 5 / 21 / 63 sessions, minus the all-days mean of the same window | TRAIN signal dates 2003-10-17..2014-12-31, HOLDOUT 2015-01-02..2026-12-04 |
| B | Optlab's unusual-volume rule per stock (single-stock options only, close ≥ $5): total contracts ≥ 3× the previous 20 sessions' mean and ≥ 10,000; **call-led** if calls ≥ 3× their base and call multiple ≥ 2× put multiple, **put-led** the mirror | Stock total return (`return_tr_clean`, delisting returns added) minus SPY's, close t → close t+1/5/21, minus the same-stock placebo | TRAIN 2024-03-01..2025-06-30, HOLDOUT 2025-07-01..2026-11-04 |
| C1 | Out of the market (into T-bills) for 21 sessions after an EQUITY r10 low day (a) or high day (b) | Ken French total market vs `rf`, 5 bp per switch; SPY check 2016- | TRAIN 2004-11..2014, HOLDOUT 2015..2026-09-30 |
| C2 | Each week's spikes enter at the close of the next week's first session, held 5 sessions, equal weight | Net weekly active return; costs 10 bp one way (S&P 500 names) / 30 bp (others), both legs | as B |

Controls: unconditional drift, circular-shift placebo (2,000 shifts ≥ 252 sessions), VIX terciles and dropping
252 sessions after each Cboe seam (A); same-stock random-date placebo, same-stock matched-move placebo, within-date
label shuffle (1,000), raw `return_tr` variant (B); buy & hold, T-bills, the unfiltered all-spike basket (C).
Post-review (descriptive): VIX-percentile regression, drawdown-odds intervals for all products, open-interest
put/call (A); nearest-move placebo, fixed-effects regression, balance table, pre-spike path, a working raw control (B);
embargoed TRAIN primaries (both).
t-stats: A on the smaller of Newey-West (lag = horizon) and a stationary block bootstrap (mean block 63); B on the
smaller of date- and month-clustered.

## A. Market put/call ratio → SPX

The pre-registered primary (only cell read on HOLDOUT; `out/market_picks.csv`):

| EQUITY r10 high, 21 sessions | Fear days | SPX after fear days | SPX all days | Difference | t | Placebo p95 |
|---|---|---|---|---|---|---|
| TRAIN 2003-14 | 276 | +1.19% | +0.45% | +0.74 pp | 0.94 | 1.38 pp |
| HOLDOUT 2015-26 | 408 | +0.92% | +0.91% | +0.006 pp | 0.01 | 1.40 pp |

Verdict bars: validated needs |t| ≥ 3; context needs the TRAIN sign and |t| ≥ 2. HOLDOUT t 0.01: **noise**.

Controls (`out/market_controls.csv`): with the 252 sessions after each seam dropped, the HOLDOUT primary moves from
+0.006 pp to −0.32 pp (t −0.52): still noise, but not unchanged; the dropped year after 2019-10-07 holds the 2020
crash. Within VIX terciles the HOLDOUT effect is negative in all three (−2.08 / −0.76 / −0.36 pp, low to high VIX;
day-weighted −0.54 pp, `out/robust_market_vix_weighted.csv`), so the put/call ratio adds nothing beyond VIX.
Embargo (`out/robust_market_embargo.csv`): dropping TRAIN signals whose window reaches 2015 gives +0.77 pp (t 0.89).

Regression across the grid (post-review, `out/robust_market_regression.csv`): SPX forward return on the r10
put/call percentile and the VIX percentile together, Newey-West t, 4 products × 4 horizons × 2 windows. Put/call
coefficients are mostly positive (the contrarian lean) but none reaches |t| 2 (largest: TRAIN SPX 63 sessions −1.73,
HOLDOUT INDEX 21 sessions +1.92); the two percentiles correlate 0.13-0.55 except SPX 2015-26 (≈ 0). Neither
variable predicts SPX direction on this data.

Whole grid (descriptive; `out/market_grid.csv`, 80 cells per window: 64 state cells + 16 slopes):

| Window | Largest \|t\| | Cells with \|t\| ≥ 2 | Cells beyond their placebo p95 | Lowest BH q | High-state cells > 0 | Low-state cells < 0 |
|---|---|---|---|---|---|---|
| TRAIN | 2.30 | 4 | 5 | 0.73 | 29 / 32 | 24 / 32 |
| HOLDOUT | 2.12 | 5 | 3 | 0.67 | 28 / 32 | 30 / 32 |

Cells overlap heavily (same days, nested horizons), so the lean is one weak pattern seen many times, not 64 pieces
of evidence. Mean effect across state cells: high +0.34 pp TRAIN / +0.39 pp HOLDOUT; low −0.14 / −0.47 pp.

Turbulence (descriptive; `out/robust_market_drawdown.csv`: share of days followed by an SPX close ≥ 10% below the
t+1 close within 63 sessions, stationary block bootstrap 90% interval of state − all days, distinct episodes =
runs of state days more than 21 sessions apart):

| Window | Product | After high days | All days | Diff [90%] | Episodes | After low days |
|---|---|---|---|---|---|---|
| TRAIN | EQUITY | 20.3% | 14.2% | +6.1 [−4.4, +19.2] | 19 | 8.6% |
| HOLDOUT | EQUITY | 24.3% | 14.1% | +10.1 [+0.6, +19.2] | 23 | 11.2% |
| TRAIN | TOTAL | 12.1% | 14.2% | −2.1 [−10.8, +6.9] | 15 | 18.9% |
| HOLDOUT | TOTAL | 19.0% | 14.1% | +4.9 [−3.4, +12.7] | 27 | 14.8% |
| TRAIN | INDEX | 5.5% | 14.2% | −8.6 [−17.1, +0.6] | 15 | 25.8% |
| HOLDOUT | INDEX | 9.3% | 14.1% | −4.8 [−12.3, +3.7] | 25 | 18.2% |

Only the equity ratio's fear readings came before more 10% drops in both eras, and only the HOLDOUT interval
excludes zero (barely); the index ratio runs the other way (high index put/call, i.e. hedging, came before fewer
drops). It is a weak turbulence gauge at best, built on 19-23 episodes. Within VIX terciles
(`out/corrected_market_dd_vix.csv`) the equity fear excess is +0.7 pp in TRAIN and +7.5 pp in HOLDOUT, and the
HOLDOUT figure rests on 27 low-VIX fear days (51.9% vs 11.2%). In the 2025 sell-off the equity r10 percentile entered
its top tenth on 2025-04-08, the day of the SPX low (−18.9% from its peak), and peaked at 0.92 on 2025-04-16
(`out/robust_market_2025.csv`, `out/corrected_market_opra_episodes.csv`); under the next-close rule its first usable
reading was the 2025-04-09 close. (Corrected in iteration 3: iteration 1 said it "first reached" the top tenth on
04-16, which is the peak date.)

Open-interest put/call (post-review, descriptive, not pre-registered; `out/robust_market_oi.csv`; OI exists only from
2019-10-07, so percentiles start 2020-10): after the top tenth of equity OI put/call, SPX's next 21 sessions were
−2.80 pp vs all days (t −2.83, 187 days), total −2.80 pp (t −2.15); after the top tenth of index OI put/call,
+1.65 pp (t 2.92); SPX OI +0.60 pp (t 1.04). Eight cells, one six-year window, all |t| < 3: a lead for a future
pre-registered study, not a finding.

### C1. Market timing (`out/market_strategies.csv`)

| Rule | Window | `sharpe_excess` | Buy & hold | Diff [90% CI] | CAGR | B&H CAGR | Max DD | B&H max DD | Time in market |
|---|---|---|---|---|---|---|---|---|---|
| C1a complacency exit | TRAIN 2004-11..2014 | 0.34 | 0.45 | −0.12 [−0.30, +0.11] | 6.0% | 8.9% | −51.8% | −54.6% | 63% |
| C1a complacency exit | HOLDOUT 2015..2026-09 | 0.58 | 0.68 | −0.10 [−0.41, +0.24] | 9.7% | 13.6% | −25.6% | −34.2% | 65% |
| C1b fear exit | TRAIN | 0.48 | 0.45 | +0.03 [−0.40, +0.38] | 7.4% | 8.9% | −43.5% | −54.6% | 70% |
| C1b fear exit | HOLDOUT | 0.67 | 0.68 | −0.01 [−0.31, +0.24] | 9.8% | 13.6% | −19.6% | −34.2% | 66% |
| C1a on SPY | 2016-01..2026-09 | 0.69 | 0.76 | −0.07 | 11.3% | 15.1% | −24.5% | −33.8% | 61% |
| C1b on SPY | 2016-01..2026-09 | 0.77 | 0.76 | +0.00 | 11.2% | 15.1% | −18.8% | −33.8% | 70% |

Bar for paper trade: HOLDOUT `sharpe_excess` ≥ B&H + 0.10 with the 90% interval above 0. Neither rule: **drop**.
C1b works as a drawdown-avoidance rule (−19.6% vs −34.2% HOLDOUT) only because it sits out a third of the time; per
unit of risk it matched buy & hold.
Switches: 3.6-4.1 a year. C1c (the corrected INDEX pick, below) exists only after the data audit.

### Data-audit corrections and cross-checks (iterations 2-3)

- **What A tests.** Cboe's published ratios count Cboe-venue volume. All-exchange (OPRA) single-stock P/C from
  `option_volume_daily` (non-ETF tickers), 2024-02-01..2026-12-04, 710 sessions without source gaps
  (`out/corrected_market_opra.csv`): correlation with Cboe EQUITY 0.63 daily and 0.82 for 10-session means; 45 of
  the 71 top-decile 10-session days are shared. The two move together but are not interchangeable. The OPRA ratio's
  own fear days (top tenth of its trailing year, possible from 2025-02-21): 29 days in 3 episodes, 12 of them in
  April 2025; SPX +4.85 pp over 21 sessions vs all days (t 2.01), +1.98 pp without April 2025
  (`out/corrected_market_opra_episodes.csv`). The OPRA ratio reached its top tenth on 2025-04-04, before the
  2025-04-08 low; the Cboe equity ratio on 2025-04-08. One short window: descriptive only.
- **Seams.** In the stored data INDEX includes ETF options before 2006-11-01; 2006-11-01 is also where EQUITY and
  TOTAL switch from the archive to the current CSV (volume continuous, no ETF seam); CSV → daily JSON on 2019-10-07.
  INDEX is used from 2006-11-01 with percentiles within that era. The primary (EQUITY) is unchanged.
- **Primary sensitivities** (`out/corrected_market_primary.csv`): r10 as the mean of ln(P/C) TRAIN +0.99 pp (t 1.42)
  / HOLDOUT +0.05 pp (t 0.07); 10-session median +0.85 (t 1.23) / −0.28 (t −0.49); mean of the daily ratio winsorized
  at its trailing p99 +0.85 (t 1.14) / +0.006 (t 0.01). Seam control with 2006-11-01 and 2019-10-07: TRAIN +0.39 pp
  (t 0.43; +0.84 with the old 2012-06-11 seam), HOLDOUT −0.32 pp (t −0.52).
- **INDEX pick and C1c** (`out/corrected_market_index_cells.csv`, `out/corrected_market_c1c.csv`): on the corrected
  INDEX series one TRAIN cell passes the pick screen (INDEX r1 high, 1 session, +0.23 pp, t 2.54, beyond its
  placebo). HOLDOUT +0.04 pp (t 0.45): noise; this read was not blind (the value was in the iteration-1 descriptive
  grid). As the pre-registered rule C1c (entry form, since its TRAIN effect is positive: in the market for one
  session after an INDEX fear day, else T-bills, 5 bp a switch): TRAIN 2007-11..2014 `sharpe_excess` 0.70 vs buy &
  hold 0.39 (diff +0.31, 90% −0.39..+0.82); HOLDOUT 0.07 vs 0.68 (diff −0.62, −1.15..−0.17), invested 9-10% of days.
  **Drop.**

## B. Single stocks (canonical: corrected data, version B)

Corrections (PLAN.md "Data-audit amendments" and "Iteration 3"):
- **Universe:** every option ticker of class equity or other that is not an ETF or fund in `security_master`
  (5,021 tickers vs 3,968 in the current equity class), with renamed tickers mapped to the symbol their prices live
  under (410 tickers, e.g. SQ → XYZ, GPS → GAP, NYCB → FLG, MPW → MPT; two hops). Delisted firms are back and
  delisting returns compound (4-8 events per side and window). 1,046 tickers have no quote type; some of them are
  delisted ETFs/ETNs that could not be told apart and stay in.
- **Returns:** `return_tr`. A suspect >45% day is kept when an earnings reaction session (±1) or a non-dividend
  corporate event (±2 days) corroborates it; version B drops an uncorroborated one that has an open
  `unexplained_jump` issue or is a penny day (the event on it, and every forward window containing it). Corrected
  panel: 1,740 suspect-jump rows, 327 corroborated, 1,333 dropped in B. Version A keeps every jump; it is shown as a
  sensitivity only, because its put-led mean is driven by 30 HOLDOUT put-led spikes on uncorroborated-jump days
  averaging +73% (median +63%; likely bad prints or missed reverse splits, `out/corrected_stock_dropped_jumps.csv`),
  which turn HOLDOUT put-led day-t from −0.74% (B) to +0.09% (A).
- **Excluded spikes:** the session before an ex-dividend date (512 call-led TRAIN, 16%; 701 HOLDOUT, 15%; reported in
  `out/corrected_stock_exdiv.csv`: day-t +0.19% / +0.21%, 5-session abnormal −0.21% / +0.01%); a split in the
  previous 20 sessions (3-23 per side and window).
- **Volume panel:** source-gap sessions NULL (2024-02-02, 2024-03-15 all tickers; 2024-03-18, 2025-09-10 missing
  tickers), bases need ≥ 18 of 20 sessions and an average ≥ 100 contracts.

Spikes (`out/corrected_stock_counts.csv`): TRAIN 3,223 call-led / 2,378 put-led / 4,697 mixed; HOLDOUT 4,599 / 2,731
/ 4,590.

**Primary** (pre-registered design: call-led − put-led, each minus 5 same-stock days in the same day-move quintile,
5 sessions; `out/corrected_stock_primary.csv`):

| Run | TRAIN | HOLDOUT | HOLDOUT label-shuffle p95 |
|---|---|---|---|
| **Corrected B, ex-dividend out (canonical)** | **+0.32 pp (t 1.06)** | **−0.31 pp (t −1.12)** | 0.57 pp |
| Corrected B, ex-dividend in | +0.26 (t 1.03) | −0.19 (t −0.74) | 0.47 |
| Corrected A (all jumps kept), ex-dividend out | +0.35 (t 1.21) | −0.27 (t −0.67) | 0.59 |
| Original study data (appendix) | +0.09 (t 0.33) | −0.31 (t −1.11) | 0.50 |

**Balance and balanced comparisons** (`out/corrected_stock_balance.csv`, `out/corrected_stock_caliper.csv`,
`out/corrected_stock_regression.csv`). The quintile and nearest-move placebos still leave call-led spike days with a
bigger day-t move than their comparison days:

| Version | Window | Side | Events | Day-t move, events | Nearest-move days | Gap > 1 pt | Within 1 pt: events / nearest |
|---|---|---|---|---|---|---|---|
| B | TRAIN | call-led | 2,700 | +2.68% | +1.90% | 19.6% | +1.23% / +1.20% |
| B | TRAIN | put-led | 2,336 | −1.19% | −0.78% | 17.0% | −0.47% / −0.45% |
| B | HOLDOUT | call-led | 3,877 | +2.52% | +2.00% | 16.3% | +1.41% / +1.38% |
| B | HOLDOUT | put-led | 2,673 | −0.74% | −0.57% | 16.8% | −0.44% / −0.42% |
| A | HOLDOUT | put-led | 2,703 | +0.09% | −0.45% | 17.7% | −0.44% / −0.42% |

Call-led − put-led at 5 sessions on balanced comparisons:

| Version | Window | 1-point caliper | Regression (ticker FE, spline of day-t move) |
|---|---|---|---|
| B | TRAIN | +0.32 pp (t 1.08) | +0.39 pp (t 1.57) |
| B | HOLDOUT | −0.21 (t −0.76) | −0.04 (t −0.15) |
| A | TRAIN | +0.35 (t 1.07) | +0.32 (t 1.18) |
| A | HOLDOUT | −0.22 (t −0.72) | −0.14 (t −0.46) |

The regression uses every candidate day of spike stocks (about 437k TRAIN / 458k HOLDOUT, version B) with dates as
clusters. A reviewer's independent script reproduces the caliper and regression rows exactly on this data. Every
version, placebo and model gives |t| < 2 with the sign flipping between windows: **noise**.

**Sides** (version B, vs 5 random same-stock days, `out/corrected_stock_sides.csv`): no cell reaches |t| 3. Largest:
HOLDOUT call-led next session +0.23 pp (t 2.55; TRAIN −0.00, t −0.01). The regression's spike dummies (above, the
"lead" in the Answer) are the move-controlled version of the same small positive drift.

**Path** (version B, `out/corrected_stock_car.csv`; cumulative stock − SPY daily returns from 5 sessions before):

| Window | Side | 5 sessions before | Spike day | Through +21 |
|---|---|---|---|---|
| TRAIN | call-led | +1.93% | +2.68% | +4.39% cumulative |
| HOLDOUT | call-led | +1.79% | +2.52% | +4.13% |
| TRAIN | put-led | −0.14% | −1.19% | −1.35% |
| HOLDOUT | put-led | +0.47% | −0.74% | −0.56% |

(Spike-day column = the day's increment; the last column is cumulative from 5 sessions before.) Daily data only:
the order within the day was not checked.

### C2. Weekly baskets (corrected, version B returns, flat costs; `out/corrected_stock_baskets.csv`)

| Window | Form | Before costs / week | After 10 bp | After 30 bp | Names / week |
|---|---|---|---|---|---|
| TRAIN | long call-led − SPY | −0.10% | −0.30% | −0.70% | 35.0 |
| TRAIN | short put-led vs SPY | +0.01% | −0.19% | −0.59% | 30.8 |
| TRAIN | long call-led / short put-led | −0.09% | −0.49% | −1.29% | 65.9 (both legs) |
| TRAIN | long all spikes − SPY (control) | −0.09% | −0.29% | −0.69% | 116.4 |
| HOLDOUT | long call-led − SPY | −0.20% | −0.40% | −0.80% | 49.9 |
| HOLDOUT | short put-led vs SPY | +0.07% | −0.13% | −0.53% | 35.2 |
| HOLDOUT | long call-led / short put-led | −0.14% | −0.54% | −1.34% | 85.1 (both legs) |
| HOLDOUT | long all spikes − SPY (control) | −0.12% | −0.32% | −0.72% | 137.6 |

TRAIN 71 weeks, HOLDOUT 69. Entry at the close of the first session after the spike week (lag 1-5 sessions). The
corrected build carries no S&P 500 membership, so costs are flat. **Drop.**

## Variants, windows, snapshot

- Variants: A 80 TRAIN cells (64 state + 16 slope; slopes have Newey-West t only and cannot be picked); B 63 TRAIN
  cells; 143 in all, 0 passed the screen as first run, 1 after the INDEX seam fix (noise on HOLDOUT; not a blind
  read). HOLDOUT reads: the two pre-declared primaries (original data once, corrected data once in iteration 2 and
  once more in iteration 3 after the renamed-ticker mapping), the INDEX pick, C1c. C: C1a/C1b × 2 windows + SPY
  check, C1c × 2 windows, 4 basket forms × 2 windows. Post-review and audit reads are descriptive (listed in PLAN.md).
  No parameter changed after a return was seen.
- Lake snapshot: DuckLake snapshot 69335 (2026-12-07 21:05 UTC); Cboe and SPX to 2026-12-04; Ken French to
  2026-09-30; `option_volume_daily` to 2026-12-07; prices to 2026-12-04. No snapshot pin: a refresh can move the
  numbers slightly.

## Caveats

- **Cboe seams (corrected in iteration 2):** in the data as stored, INDEX includes ETF options before 2006-11-01,
  which is also the archive → current CSV switch for EQUITY and TOTAL (volume continuous, no ETF seam there; the
  earlier "before 2012-06-11" wording came from the file docs and was wrong for the stored view); CSV → daily JSON on
  2019-10-07. Trailing-year percentiles absorb level shifts; the
  seam-dropped control (now 2006-11-01 and 2019-10-07) gives TRAIN +0.39 pp (t 0.43; +0.84 pp with the old
  2012-06-11 seam) and HOLDOUT −0.32 pp (t −0.52; the primary is +0.006): still noise, and the dropped year after
  2019-10-07 holds the 2020 crash.
- **Cboe scope:** the ratios count volume on Cboe's own exchanges (see the next caveat), not the whole market;
  angle A is a test of that published ratio.
- **Cboe volume scale:** Cboe's EQUITY volume is 1/7.8-1/9.6 of the lake's OPRA single-stock volume by quarter
  2024-26 (2025 median 3.49M vs 30.1M contracts a session). The Cboe series reads as Cboe-venue volume although
  `docs/DEBUGGING.md` §30 and `docs/ETL.md` say "every U.S. exchange": the docs need a note (see draft below).
- No trade side or opening/closing flag: "call volume" is not "call buying". Contract-level open interest only from
  2026-11; product-level OI put/call (`cboe_put_call_daily.oi_pc_ratio`) from 2019-10-07, read descriptively above.
- Single-stock windows are 16 months each; HOLDOUT has one ~12% SPX drawdown and no bear market.
- SPX signal tests use the price index (no dividends); strategy tests use Ken French total returns.
- C2 costs are flat bp proxies, no borrow fee for shorts; spikes in illiquid names could cost more.
- Embargo: TRAIN forward windows run up to 63 (market) / 21 (stock) sessions into HOLDOUT; embargoed TRAIN primaries
  are shown above and change nothing.
- Cboe data is personal-use only: outputs here are derived statistics; no raw ratio rows are written.
- Stock universe: delisted firms are back and renamed firms are mapped to their price symbol, but about a thousand
  tickers have no quote type and some are delisted ETFs/ETNs; corroboration of price jumps uses earnings releases
  and corporate events only (`sec_filing_items` has no date).

## Rerun

From the repo root (read-only lake; heavy steps under the CPU cap):

```bash
S="systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB OMP_NUM_THREADS=4 nice -n 10 .venv/bin/python"
$S research/put_call_volume/market.py --train      # A TRAIN screen (picks) -> out/market_*_train.csv
$S research/put_call_volume/market.py              # A + C1, TRAIN and HOLDOUT -> out/market_*.csv (~3 min)
$S research/put_call_volume/stock.py build         # B/C2 lake build -> $TMPDIR/stock-lake-research/put_call_volume/*.parquet (~25 min)
$S research/put_call_volume/stock.py report --train
$S research/put_call_volume/stock.py report        # B + C2 -> out/stock_*.csv
$S research/put_call_volume/coverage.py            # out/coverage.csv
# post-review descriptive reads
$S research/put_call_volume/robust_market.py       # out/robust_market_*.csv
$S research/put_call_volume/stock.py build2        # light lake build -> scratch cand2 / pxd / jumps (~10 min)
$S research/put_call_volume/robust_stock.py        # out/robust_stock_*.csv (needs the build and build2 scratch)
# iteration 2: corrected data
$S research/put_call_volume/market_corrected.py    # out/corrected_market_*.csv
$S research/put_call_volume/stock.py build3        # corrected lake build -> scratch cand3 / pxd3 / gaps (~10 min)
$S research/put_call_volume/stock_corrected.py     # out/corrected_stock_*.csv (canonical B numbers, iteration 3)
```


## Draft docs/RESEARCH.md row and section

Row:

| Put/call volume → direction | 2026-12-08 | Does heavy put or call volume (Cboe market put/call ratios; single-stock option-volume spikes) predict SPX or stock direction, and can a timing rule or weekly basket trade it? | No: Cboe equity put/call "fear" (10-day mean ≥ trailing-year p90) → SPX +21 sessions: TRAIN 2003-14 +0.74 pp (t 0.94), HOLDOUT 2015-26 +0.006 pp (t 0.01); 0 of 143 TRAIN cells passed |t| ≥ 2.5 (1 after the INDEX seam fix, noise on HOLDOUT). Contrarian lean gone after VIX. Timing exits trailed B&H (`sharpe_excess` 0.58 / 0.67 / 0.07 vs 0.68). Stock spikes on corrected data: call-led − put-led at 5 sessions TRAIN +0.32 pp (t 1.06), HOLDOUT −0.31 pp (t −1.12); caliper and ticker-FE regression agree; spikes arrive with the move (call-led +1.8% in the 5 sessions before, +2.5% on the day). Weekly spike baskets lost 0.1-1.3% a week net | Unusual option volume stays context ("activity, not direction"); no put/call signal; drop all strategies | [research/put_call_volume/](../research/put_call_volume/README.md) |

Section:

### Put/call volume → direction

Pre-registered (PLAN.md) test of "everyone buying puts marks a bottom" and "big call buying is smart money". Market:
Cboe's published TOTAL / EQUITY / INDEX / SPX put/call ratios (Cboe-venue volume), daily and 10-day mean, top or
bottom tenth of their trailing year, against SPX 1-63 sessions later from the next close; TRAIN 2003-10..2014,
HOLDOUT 2015..2026. Single stock: Optlab's unusual-volume rule split into call-led and put-led spikes against
same-stock placebo days; TRAIN 2024-03..2025-06, HOLDOUT 2025-07..2026-11-04. Both primaries are noise on HOLDOUT
(market t 0.01; stocks t −1.12 on corrected data, −1.11 originally, sign flipped), confirmed by a 1-point caliper, a
ticker fixed-effects regression, an all-exchange P/C cross-check and data corrections (delisted and renamed firms,
corroborated price jumps, ex-dividend and split spikes, source gaps). The market grid's contrarian lean disappears
within VIX levels; equity fear readings came before more 10% SPX drawdowns in HOLDOUT, but the index ratio runs the
other way and the low-VIX subset carries it. Spikes arrive with the move. A small positive post-spike drift in
HOLDOUT (call-led +0.24 pp next session, t 2.81) is a lead, not a finding. Timing rules and weekly baskets lose to
their benchmarks after costs. Caveats: Cboe seams (INDEX 2006-11-01, JSON 2019-10-07); no trade side; product OI only
from 2019-10; 16-month single-stock windows. Cboe data personal-use only.

Draft DEBUGGING.md §30 / ETL.md note (for the owner of those docs): "Measured 2026-12-08: Cboe EQUITY total volume
is 1/7.8-1/9.6 of `option_volume_daily` equity-class volume by quarter 2024-26 (2025 median 3.49M vs 30.1M
contracts), so the JSON's product volumes read as Cboe-venue volume, not every U.S. exchange; SPX (Cboe-exclusive)
is unaffected. In the stored view INDEX includes ETF options before 2006-11-01 (not 2012-06-11)."

## Appendix: original-data stock run and iteration-1 robustness

The numbers below are on the study data as first built (current equity class, `return_tr_clean`). They are
superseded by section B and kept for the record.

### B. Single-stock spikes on the original study data (iterations 0-1)

Events (`out/stock_counts.csv`): TRAIN 2,956 call-led / 2,128 put-led / 4,332 mixed; HOLDOUT 4,488 / 2,609 / 4,375.
Median spike: 4.5-6.1× the stock's 20-session volume (by side and window). Spikes on suspect-jump days (no clean
return on the day) are excluded: 388 such days had ≥ 10,000 contracts, 176 with a prior close ≥ $5, 163 of them full
spikes (`out/robust_stock_jumps.csv`). Spikes around an earnings release (±1 session): 11-13% of
call-led, 21-22% of put-led, 41-46% of mixed.

The pre-registered primary (`out/stock_picks.csv`): call-led − put-led, each minus its matched-move placebo, 5
sessions.

| Window | Events (call + put) | Spread | t (min of date / month clustered) | Label-shuffle p95 |
|---|---|---|---|---|
| TRAIN | 4,675 | +0.09 pp | 0.33 | 0.46 pp |
| HOLDOUT | 6,590 | −0.31 pp | −1.11 | 0.50 pp |

Sign flipped, |t| < 2: **noise**.

**Post-review: the matched placebo was only partly move-matched** (`out/robust_stock_balance.csv`). Its open-ended
quintiles left the biggest movers without a match and matched the rest to smaller moves:

| Window | Side | Events | Day-t move, events | Random placebo | Original matched | Unmatched (their mean move) | Nearest-move | Gap > 1 pt | Within 1 pt: events / nearest |
|---|---|---|---|---|---|---|---|---|---|
| TRAIN | call-led | 2,956 | +2.28% | −0.07% | +1.18% | 282 (+8.35%) | +1.65% | 16.1% | +1.06% / +1.03% |
| TRAIN | put-led | 2,128 | −1.40% | −0.05% | −0.63% | 127 (−0.91%) | −0.85% | 16.1% | −0.51% / −0.49% |
| HOLDOUT | call-led | 4,488 | +2.25% | −0.05% | +1.34% | 401 (+8.10%) | +1.76% | 13.7% | +1.21% / +1.19% |
| HOLDOUT | put-led | 2,609 | −1.00% | −0.07% | −0.43% | 106 (+3.23%) | −0.62% | 15.9% | −0.45% / −0.43% |

Nearest-move matching (5 days of the same stock and window, median gap 0.02-0.03 pt) is balanced except for the
14-16% of events whose move no ordinary day of that stock matched; the 1-point caliper drops those. The fixed-effects
regression uses every candidate day of spike stocks (430,230 TRAIN / 474,913 HOLDOUT) and controls the day's move
with a 9-knot spline. Call-led − put-led at 5 sessions (`out/robust_stock_matched.csv`, `out/robust_stock_regression.csv`):

| Window | Original matched (primary) | Nearest-move | Nearest, gap ≤ 1 pt | Regression (ticker FE) |
|---|---|---|---|---|
| TRAIN | +0.09 pp (t 0.33) | +0.10 (t 0.37) | +0.22 (t 0.72) | +0.12 (t 0.49) |
| HOLDOUT | −0.31 pp (t −1.11) | −0.26 (t −0.99) | −0.38 (t −1.40) | −0.26 (t −1.03) |

In the regression no spike dummy reaches |t| 3 at any horizon; the largest are HOLDOUT call-led next session
+0.20 pp (t 2.75) and put-led 5 sessions +0.50 pp (t 2.39), with TRAIN values −0.00 (t −0.02) and +0.04 (t 0.18).

**Pre-spike path** (post-review, `out/robust_stock_car.csv`; cumulative abnormal return = sum of daily stock − SPY from
5 sessions before, 95% intervals clustered by date): call-led spike stocks rose +1.62% (TRAIN) / +1.65% (HOLDOUT) over
the 5 sessions before the spike, then +2.28% / +2.25% on the day, then stayed flat to +21 (+3.65% / +3.87% at +21);
mixed spikes rose +2.55% / +2.77% before. Put-led stocks were flat before (−0.17% / +0.27%, intervals span zero) and
fell on the day. Random days of the same stocks drift −0.2% to −0.3% over the same 5 sessions. The volume arrives with
the move, and for call-led spikes after several days of it. (Daily data only: the intraday order was not checked.)

Side by side (`out/stock_grid.csv`, family `primary`, effect = event − random same-stock placebo, pp of return vs SPY):

| Window | Side | Day of spike | +1 session | +5 | +21 | t at 5 | Matched-move effect at 5 |
|---|---|---|---|---|---|---|---|
| TRAIN | call-led | +2.28% | −0.06 | +0.00 | −0.35 | 0.01 | +0.16 |
| TRAIN | put-led | −1.40% | +0.02 | +0.10 | +0.58 | 0.44 | +0.08 |
| HOLDOUT | call-led | +2.25% | +0.22 | +0.17 | +0.33 | 1.06 | +0.29 |
| HOLDOUT | put-led | −1.00% | −0.00 | +0.45 | +0.78 | 1.54 | +0.60 |

Read across: after a put-led spike the stock does no worse, and if anything a little better, than its own placebo
days; after a call-led spike no better. The raw control in the first run was a no-op (the build had dropped the
suspect-jump rows, so raw = clean); the post-review raw control keeps them (`out/robust_stock_raw.csv`): 0-28 events
per cell have a suspect-jump day in their window, and every raw effect keeps its sign and stays below |t| 2 except
HOLDOUT call-led next session (+0.26 pp, t 3.09; clean +0.22, t 2.88).
Embargo (`out/robust_stock_embargo.csv`): TRAIN primary without the last 21 sessions' events +0.05 pp (t 0.17).

Whole grid (descriptive, 63 cells per window incl. 48 splits by earnings, S&P 500 membership, short-dated OTM share
and premium dollars): TRAIN largest |t| 2.23, lowest BH q 0.94; HOLDOUT largest |t| 2.996 (call-led non-earnings
spikes, next session +0.23 pp), lowest BH q 0.08. The HOLDOUT next-session call-led cells (t 2.6-3.0) had the opposite
sign in TRAIN (−0.06 pp, t −0.65), their size (≈ 0.2 pp) is below one round trip of costs, and close t → close t+1
is not tradable here: the option volume reaches the lake the next morning.

#### C2. Weekly baskets (`out/stock_baskets.csv`, 71 weeks per window)

| Window | Form | Net per week | Gross per week | IR (net) | t (net) | Worst week | Names / week |
|---|---|---|---|---|---|---|---|
| TRAIN | long call-led − SPY | −0.68% | −0.12% | −2.51 | −2.94 | −5.6% | 36.0 |
| TRAIN | short put-led vs SPY | −0.68% | −0.13% | −2.42 | −2.82 | −5.5% | 24.4 |
| TRAIN | long call-led / short put-led | −1.36% | −0.26% | −5.02 | −5.86 | −7.2% | 60.4 (both legs) |
| TRAIN | long all spikes − SPY (control) | −0.58% | −0.03% | −2.31 | −2.69 | −5.3% | 103.4 |
| HOLDOUT | long call-led − SPY | −0.69% | −0.13% | −2.99 | −3.49 | −4.4% | 54.1 |
| HOLDOUT | short put-led vs SPY | −0.53% | +0.01% | −1.88 | −2.19 | −5.3% | 30.1 |
| HOLDOUT | long call-led / short put-led | −1.22% | −0.12% | −4.75 | −5.55 | −5.5% | 84.1 (both legs) |
| HOLDOUT | long all spikes − SPY (control) | −0.58% | −0.03% | −2.24 | −2.62 | −4.6% | 130.3 |

Gross returns are near zero; weekly turnover of mostly small, non-S&P names costs ~0.5% a week per leg. **Drop.**
Post-review details (`out/robust_stock_c2.csv`): the first table printed the call leg's count for the long/short
form (now both legs); weekly name turnover 82-94%; entry lag 1-5 sessions after the spike (mean 2.6-2.7), since a
week's spikes enter at the next week's first close.

