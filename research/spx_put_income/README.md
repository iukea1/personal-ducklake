# SPX short-put income on a $1M portfolio-margin account

Update this when the study is rerun or extended (a new schedule or margin model is a new variant: add it to the
tally), or when the lake's SPX option history grows enough to replace the model in a window. The index of all
studies is [docs/RESEARCH.md](../../docs/RESEARCH.md); the plan, written before any run, is [PLAN.md](PLAN.md).

**Question:** can a $1,000,000 portfolio-margin account selling ~45 DTE SPX puts, sized up as VIX rises under a 35%
of buying power margin cap, produce $10,000-$15,000 a month of net realized options P&L, and how likely is it?
**Run:** 2026-12-05 (Optlab cross-check on lake snapshot 66296).

**Decision: unlikely, at every delta from 4 to 32 and under both schedules.** On the 2013-2023 HOLDOUT (model
engine, 132 months) the mean net month was $3.1k-$5.9k with the primary schedule; a month reached $10k in 20-44%
of months and $15k in 12-22%; the trailing 12-month average reached $10k in 9-16% of windows. The gross premium does
clear $10-15k (HOLDOUT mean $16k-$31k a month), but buybacks and crash months take most of it: the worst month was
−$340k to −$427k (2020-03), max drawdown −$394k to −$534k, and margin use peaked at 40-97% of equity against the 35%
cap. On real option prices (2024-02..2026-12, no crash) the mean was $4.6k-$9.2k. No cell passes the bars, so no
single cell is headlined (PLAN rule).

## Rerun

```bash
# from the repo root of a checkout (worktree: the main checkout's .venv; Lake is read-only)
.venv/bin/python research/spx_put_income/calibrate.py --check     # skew fit -> skew_fit.json (+ error by delta)
.venv/bin/python research/spx_put_income/sim.py all               # ~40 s: monthly.csv, summary.csv,
                                                                  # entry_premium_check.csv
.venv/bin/python research/spx_put_income/sim.py report            # every table below, from the CSVs
# Optlab cross-check of the real-price engine (Optlab's constant bp_pct sizing, 16 delta):
cd backtest && for t in spx16 spy16; do
  uv run python -m optlab.cli run ../research/spx_put_income/optlab_check/$t.json --json > /tmp/$t.out.json; done
cd .. && .venv/bin/python research/spx_put_income/sim.py optlab-mode \
  && .venv/bin/python research/spx_put_income/sim.py optlab-compare /tmp/spx16.out.json /tmp/spy16.out.json
```

- Reproduced 2026-12-05 from a clean shell (`env -i`): `skew_fit.json`, `summary.csv`, `monthly.csv` and
  `entry_premium_check.csv` byte-identical to the first run. There is no snapshot pin: a lake refresh can move the
  engine A numbers (and the skew fit) slightly.
- `monthly.csv` (one row per engine × underlying × schedule × PM move × window × delta × month, ~750 KB): `gross`
  (credit collected after slippage, before fees), `net` (realized options P&L of trades closed that month, after
  buybacks, fees and slippage), `mtm` (mark-to-market P&L change), `interest` (T-bill, not in `net`),
  `peak_margin` (max PM requirement / equity that month), `margin_calls`, `days_over_cap`, `contracts` sold,
  `peak_notional` (Σ strike × multiplier / equity), `vix_avg`, `ruin`. No raw lake data.

## 1. Setup

**Rule** (user's, fixed in PLAN.md): SPX short puts; an entry the first session of every week at the expiry
nearest 45 DTE; strike by delta (cells 4, 8, 12, 16, 20, 25, 32); buy back at 50% of the credit or at 21 DTE; no
stop loss. Target total PM requirement by the entry day's VIX:

| VIX | S1 primary | S2 alternative |
|---|---|---|
| < 15 | 20% | 10% |
| 15-20 | 25% | 15% |
| 20-30 | 30% | 20% |
| ≥ 30 | 35% | 25% |

Each weekly tranche adds up to a third of the target (at least one contract when there is room); new entries never
take requirement past the target or 35%. PM requirement = loss on a 15% SPX fall at today's IV (the sensitivity
uses the Cboe exchange minimum, an 8% fall). Requirement > equity at a close = margin call (buy back largest
requirement first). Costs per fill: slippage max(2% of price, $0.05) plus a 1% of premium fee. The realized balance
above $1M is withdrawn at each month end (that is the income); losses stay in. T-bill interest is reported apart.

**Engines:**
- **A, real prices:** each contract's daily close, IV and delta from `option_greeks_daily` (entry volume ≥ 10 from
  `option_bars_clean`). SPY 2024-02-01..2026-12-03 in SPX-equivalent units (1 unit = 10 SPY contracts, prices and
  margin × 10; same notional as one SPX contract), SPX 2026-03-02..2026-12-03 (the first SPX 45-DTE puts).
- **B, model:** SPX and VIX closes from `market_regime_daily` (2000-01-03..2026-12-03, no gaps), Black-Scholes with
  r = 1M bill, q = trailing SPY dividends × 10 / SPX, IV = VIX × a skew model (below). Same simulator code: only the
  pricer differs.
- **Skew model** (`calibrate.py`, `skew_fit.json`): IV/VIX = 0.837 − 0.203x + 0.022x² + 0.004L − 0.035xL + 0.047τ,
  x = ln(K/F)/(VIX·√T), L = ln(VIX/20), τ = ln(DTE/30); fitted on 360,540 SPY OTM options, 2024-02..2025-12
  (weighted RMSE of the ratio 0.046). Out of sample on SPX puts 2026-03..12, 30-60 DTE: median error −0.7 to −0.9 vol
  points at 4-12Δ, −0.5 at 16Δ, +0.2 at 32Δ.
- **Optlab cross-check:** Optlab can't size by a VIX schedule, so it checks the real-price engine instead. Both run
  16Δ with Optlab's constant `bp_pct` 0.25 sizing, same exits and costs. SPX: 24 of Optlab's 25 trades are the same
  contract on the same day with the same fill and exit date (the others differ by sizing room); options P&L
  $109,220 Optlab vs $106,629 simulator. SPY: 105 of 112 identical; $356,922 vs $312,470 (the simulator trades
  10-contract units, Optlab single contracts).

**Windows** (PLAN): TRAIN 2000-01-03..2012-12-31 (2000-02 bear, 2008, 2010, 2011); HOLDOUT 2013-01-02..2023-12-29
(2015, 2018, 2020, 2022), untouched by earlier studies; OVERLAP 2024-01-02..2026-12-03, descriptive and validation
only (the short-put study's TRAIN and spent TEST). Each window starts from a fresh $1M.

**Criterion** (fixed before the runs): headline the TRAIN S1 cell with the highest P(net month ≥ $10k) among cells
with no margin call and max drawdown better than −$200k. **None qualified** (TRAIN drawdowns −$385k to −$658k), so
every cell is reported. Verdict bars on HOLDOUT: likely = P(month ≥ X) ≥ 70%, P(T12 average ≥ X) ≥ 80%, no margin
call, max DD better than −$200k; possible = mean ≥ X but a bar fails; unlikely = mean < X.

## 2. Results

### HOLDOUT 2013-2023, engine B, S1 primary, PM 15% (the verdict table)

| Δ | gross mean | gross med | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | T12≥15k | losing | worst month | worst 12m | max DD | peak margin | calls | T-bill/mo |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 16.1k | 10.0k | 3.1k | 4.0k | 20% | 12% | 16% | 1% | 9% | −426.5k | −384.7k | −494.1k | 97% | 0 | 0.9k |
| 8 | 16.9k | 11.8k | 3.3k | 5.1k | 20% | 14% | 13% | 2% | 12% | −390.4k | −345.1k | −443.5k | 61% | 0 | 0.9k |
| 12 | 19.4k | 14.1k | 4.1k | 5.8k | 21% | 14% | 13% | 3% | 12% | −339.1k | −288.2k | −393.6k | 45% | 0 | 0.9k |
| 16 | 21.6k | 16.6k | 4.1k | 6.3k | 27% | 14% | 13% | 3% | 14% | −367.0k | −312.9k | −484.8k | 56% | 0 | 0.9k |
| 20 | 23.0k | 17.5k | 3.8k | 6.8k | 27% | 13% | 9% | 3% | 15% | −387.9k | −339.4k | −533.8k | 56% | 0 | 0.9k |
| 25 | 25.9k | 19.9k | 4.8k | 7.7k | 32% | 15% | 9% | 5% | 14% | −366.1k | −302.9k | −520.0k | 49% | 0 | 0.9k |
| 32 | 31.0k | 25.1k | 5.9k | 8.2k | 44% | 22% | 12% | 8% | 15% | −340.3k | −262.1k | −463.7k | 40% | 0 | 0.9k |

Every worst month is 2020-03. No margin call (requirement never exceeded equity), but every cell ran above the 35%
cap in stress: the cap limits new entries, not the expansion of open ones.

### HOLDOUT, engine B, S2 alternative (lower targets)

| Δ | gross mean | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | losing | worst month | max DD | peak margin |
|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 11.2k | 2.4k | 2.5k | 14% | 7% | 4% | 5% | −292.0k | −339.6k | 53% |
| 8 | 11.1k | 2.4k | 2.8k | 14% | 5% | 2% | 10% | −267.2k | −361.8k | 44% |
| 12 | 11.8k | 2.2k | 3.1k | 14% | 5% | 2% | 11% | −267.4k | −435.3k | 48% |
| 16 | 13.1k | 2.2k | 3.4k | 13% | 5% | 3% | 12% | −281.5k | −411.9k | 40% |
| 20 | 14.6k | 2.5k | 3.5k | 14% | 9% | 7% | 14% | −257.1k | −398.2k | 35% |
| 25 | 16.6k | 3.3k | 4.3k | 16% | 8% | 7% | 12% | −252.1k | −377.6k | 31% |
| 32 | 19.3k | 3.7k | 5.2k | 17% | 8% | 8% | 12% | −247.0k | −344.8k | 26% |

### All 324 months (2000-01..2026-11), engine B, PM 15%: the likelihood estimate

T12 windows are taken inside each window (each starts from a fresh $1M).

| schedule | Δ | gross mean | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | T12≥15k | losing | worst month | months over 35% | margin-call months |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 | 4 | 23.6k | 6.1k | 5.0k | 31% | 19% | 24% | 7% | 10% | −426.5k (2020-03) | 80 | 1 (2008-10) |
| S1 | 8 | 23.6k | 5.9k | 5.7k | 30% | 20% | 17% | 7% | 12% | −390.4k (2020-03) | 55 | 0 |
| S1 | 12 | 25.6k | 5.5k | 6.1k | 30% | 20% | 14% | 6% | 14% | −339.1k (2020-03) | 51 | 0 |
| S1 | 16 | 27.4k | 4.8k | 6.8k | 34% | 21% | 14% | 6% | 17% | −367.0k (2020-03) | 44 | 0 |
| S1 | 20 | 29.2k | 4.1k | 7.1k | 35% | 20% | 13% | 5% | 18% | −387.9k (2020-03) | 40 | 0 |
| S1 | 25 | 31.2k | 3.7k | 8.5k | 39% | 23% | 12% | 5% | 20% | −394.4k (2008-10) | 32 | 0 |
| S1 | 32 | 34.4k | 3.2k | 8.5k | 44% | 27% | 11% | 5% | 21% | −424.2k (2008-10) | 26 | 0 |
| S2 | 4 | 16.3k | 4.7k | 3.4k | 21% | 10% | 11% | 5% | 8% | −292.0k (2020-03) | 11 | 0 |
| S2 | 16 | 17.9k | 3.0k | 4.0k | 20% | 10% | 5% | 1% | 16% | −281.5k (2020-03) | 4 | 0 |
| S2 | 32 | 23.7k | 2.5k | 5.5k | 26% | 14% | 7% | 2% | 19% | −315.6k (2008-10) | 0 | 0 |

(S2 8-25Δ: net mean $2.5k-$4.1k, P(≥10k) 20-23%; `sim.py report` prints every row.)

The median month sits near $5-8k and the distribution is long-tailed on the left: higher deltas raise the median and
the share of $10k months, and lower the mean because their crash months are larger.

### TRAIN 2000-2012, engine B, S1 (no cell qualified for the headline)

| Δ | gross mean | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | losing | worst month | worst 12m | max DD | peak margin | calls |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 32.1k | 8.8k | 8.3k | 43% | 29% | 35% | 12% | −348.5k (2008-10) | −257.6k | −532.6k | 90% | 1 |
| 8 | 31.4k | 8.4k | 7.2k | 41% | 28% | 23% | 13% | −135.4k | −82.7k | −384.6k | 79% | 0 |
| 12 | 32.8k | 6.6k | 7.1k | 41% | 28% | 17% | 16% | −194.7k | −166.8k | −446.4k | 72% | 0 |
| 16 | 34.3k | 5.1k | 7.5k | 43% | 29% | 17% | 19% | −232.7k | −229.8k | −489.4k | 66% | 0 |
| 20 | 36.3k | 3.9k | 8.5k | 43% | 28% | 18% | 22% | −265.8k | −293.2k | −530.9k | 65% | 0 |
| 25 | 37.2k | 2.1k | 8.8k | 46% | 31% | 17% | 26% | −394.4k | −424.1k | −620.2k | 56% | 0 |
| 32 | 38.4k | 0.2k | 8.6k | 42% | 32% | 13% | 27% | −424.2k | −466.5k | −657.8k | 53% | 0 |

### Engine A, real option prices, S1 (OVERLAP; descriptive)

| Δ | SPY×10 gross | SPY×10 net mean | net med | P(≥10k) | P(≥15k) | worst month | max DD | peak margin | SPX gross | SPX net mean | SPX P(≥10k) | SPX max DD |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 4 | 16.1k | 6.5k | 7.2k | 23% | 3% | −10.5k | −189.3k | 51% | 19.3k | 9.2k | 20% | −68.4k |
| 8 | 16.1k | 5.6k | 6.7k | 17% | 3% | −17.7k | −168.2k | 36% | 18.1k | 8.0k | 20% | −36.0k |
| 12 | 17.4k | 5.9k | 5.5k | 20% | 9% | −22.9k | −128.2k | 34% | 16.8k | 5.0k | 20% | −78.7k |
| 16 | 18.4k | 4.8k | 5.4k | 23% | 9% | −30.7k | −138.2k | 35% | 17.5k | 6.9k | 30% | −61.6k |
| 20 | 21.7k | 5.6k | 6.6k | 31% | 11% | −34.9k | −142.7k | 36% | 21.1k | 8.2k | 40% | −64.3k |
| 25 | 24.3k | 4.7k | 7.5k | 31% | 14% | −47.7k | −129.9k | 32% | 23.8k | 7.3k | 40% | −91.4k |
| 32 | 29.3k | 4.6k | 9.3k | 49% | 14% | −65.0k | −158.6k | 33% | 28.9k | 8.3k | 40% | −88.2k |

SPY×10: 35 months 2024-02..2026-12, no margin call; the −$130k to −$189k drawdowns are the 2025-03/04 mark-to-market
dip (realized worst month only −$10k to −$65k because the marks recovered before the 21-DTE exits). SPX: 10 months
2026-03..12. T-bill interest on the $1M averaged $3.6k a month over 2024-26 ($2.9k over the SPX months), outside
these numbers: in that rate regime, options plus T-bills came to roughly $8-12k a month on the mean.

### Model vs real on the overlap (engine B run on engine A's exact dates, S1)

| Δ | SPY window: gross A | gross B | gap | net A | net B | gap | SPX window: net A | net B | gap |
|---|---|---|---|---|---|---|---|---|---|
| 4 | 16.1k | 14.6k | −9% | 6.5k | 5.2k | −1.3k | 9.2k | 6.2k | −3.0k |
| 8 | 16.1k | 14.8k | −9% | 5.6k | 5.0k | −0.6k | 8.0k | 5.8k | −2.2k |
| 12 | 17.4k | 17.4k | +0% | 5.9k | 5.9k | +0.0k | 5.0k | 5.0k | +0.1k |
| 16 | 18.4k | 18.8k | +3% | 4.8k | 6.0k | +1.3k | 6.9k | 6.5k | −0.4k |
| 20 | 21.7k | 21.6k | −0% | 5.6k | 6.0k | +0.4k | 8.2k | 6.9k | −1.3k |
| 25 | 24.3k | 24.9k | +2% | 4.7k | 6.2k | +1.5k | 7.3k | 6.8k | −0.5k |
| 32 | 29.3k | 29.7k | +1% | 4.6k | 6.6k | +1.9k | 8.3k | 7.0k | −1.3k |

- Mean absolute net gap $1.0k a month (SPY window) and $1.2k (SPX); month-by-month correlation of net 0.87 (SPY) and
  0.92 (SPX), of gross 0.96. S2: mean absolute gaps $0.6k and $1.4k.
- At entry the model prices 4-8Δ puts 15-18% below the real close (median IV −0.8 to −1.1 points), 16Δ 7% below,
  32Δ 1-3% above (`entry_premium_check.csv`). So B understates low-delta income by up to ~$3k a month and slightly
  overstates 32Δ. Adding $3k to every HOLDOUT mean still leaves all cells under $10k.

### Sensitivity: Cboe exchange-minimum PM (8% fall), S1

The looser requirement lets the same 35% buy far more contracts. HOLDOUT: gross $27k-$66k a month, net mean
−$0.2k to $9.4k, net median $8k-$21k, P(month ≥ $10k) 48-77%, but max drawdown −$860k to −$986k (worst month
2020-03 in every cell, −$437k to −$974k) and 1-4 margin calls per cell. TRAIN: max drawdown −$857k to −$978k,
1-7 margin calls. The median month looks like the target; the account doesn't survive the tail.

## 3. Variant count

- 49 rule configurations, each run once per window: engine B 7 deltas × (S1, S2, S1 at PM 8%) = 21 configurations
  × 3 windows (63 runs); engine A 7 × 2 schedules × (SPY, SPX) = 28 runs.
- 28 validation runs of engine B on engine A's dates (no choice made on them).
- 1 skew fit (SPY 2024-02..2025-12) and its error checks; 2 Optlab runs and 2 simulator runs for the cross-check.
- 5 smoke runs before the first reported run (3 TRAIN cells, one 2017 trade trace, one SPX trace that exposed the
  SPXW volume-join bug, fixed before any reported run: PLAN amendment 1).
- Selection made on TRAIN only (none qualified). HOLDOUT was looked at once; OVERLAP is descriptive.

## 4. Caveats

- **The model is the likelihood.** Engine A has no crash. B prices 26 years with one skew shape fitted on 2024-25;
  pre-2008 skew and term structure differed, and the model can't see liquidity, gaps or wide spreads in a panic.
  B's errors on the overlap ($1-3k a month) are small next to the gap to $10k.
- **PM requirement is one scenario** (SPX −15% at today's IV), from the daily close. Real TIMS uses −8%/+6%;
  brokers add house scenarios and vol shocks, which raise requirements in a crash. Margin calls fill at the close;
  real ones can come intraday at worse prices. So the margin-call count is a lower bound.
- **Fills** at daily closes (engine A: last trades, not quotes). The cost proxy (1% of premium + max(2%, $0.05) per
  fill) overstates commissions on large SPX premiums and may understate panic spreads.
- **Integer SPX contracts:** on HOLDOUT S1 about 2-3 contracts per weekly tranche at 16-32Δ (7 at 4Δ), so sizing
  is lumpy; SPY×10 units match it.
- **Income accounting:** realized profits are withdrawn monthly and losses stay in, so after 2008 and 2020 the
  account trades smaller until it recovers. Taxes (Section 1256 60/40) are ignored.
- **Not tuned:** the exits (50% / 21 DTE) and both schedules were fixed in advance; a stop loss, a different
  schedule or a VIX ceiling might change the tail, but would need a new holdout.

## 5. Data notes

- SPX 30-60 DTE puts begin 2026-03-02, not 2026-01-30. February 2026 has 35,012 SPX put bars, none at 30-60 DTE:
  `SELECT date_trunc('month', session_date) mo, count(*), count(*) FILTER (WHERE dte_days BETWEEN 30 AND 60) FROM
  lake.option_bars_clean WHERE ticker='SPX' AND kind='P' AND bar_date BETWEEN DATE '2026-01-25' AND DATE '2026-03-31'
  AND session_date BETWEEN DATE '2026-01-26' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1`.
- `option_greeks_daily` root `SPX` starts 2024-06-24, but only long-dated contracts until 2026: a min(trade_date)
  per root overstates SPX coverage.
- The contract-range filter `contract >= 'SPX0' AND contract < 'SPX:'` (the backtesting skill's coverage recipe)
  matches only root SPX and misses SPXW (`'SPXW' > 'SPX:'`); use `'SPX' .. 'SPXZ'` plus `ticker = 'SPX'`.
