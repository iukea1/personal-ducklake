# Famous portfolios, rebalanced yearly, vs the S&P 500 (2017-01-03 .. 2026-12-03)

Pre-registered in [PLAN.md](PLAN.md) (written before any run; amendments at its end). Descriptive study: no rule is
selected, nothing is promoted.

## Answer

**None of the 24 famous portfolios beat buying the S&P 500 on a risk-adjusted basis in 2017-2026.** No 90%
bootstrap interval of the Sharpe difference vs SPY lies above zero. Eight trailed SPY at the 90% level: Classic
60/40, Bogleheads three-fund, Swensen, Swedroe Larry, Coffeehouse, Talmud 1/3s, IJS small value and the Piotroski
screen. **None of the eight survives the family-wise check**: if all 24 matched SPY, about 1.2 labels per tail would
appear by chance (5% per tail each, before correlation), and every (1 − 0.10/24) interval contains zero. The other 16 are indistinguishable from SPY, momentum
included on its own 2018 window. Only VUG growth has a point estimate above SPY (+0.01). Buffett 90/10 matches SPY
almost exactly (−0.001).

Descriptively, and not called "beat":
- Higher CAGR than SPY (14.5%): VUG growth 17.0%, the momentum screen 16.0% (17.8% vs SPY 13.7% on its own window),
  MTUM 15.0%.
- Smaller max drawdown than SPY (−33.8%): all 11 asset mixes and USMV min-vol (−33.1%).
- Every asset mix trades its smaller drawdown for a lower `sharpe_excess`: 2022 hit stocks and bonds together, and
  the decade rewarded US large-cap growth.

Use in the web app and LedgerLite: "trailed the S&P 500 (risk-adjusted) in 2017-2026" for the eight, and
"indistinguishable" for the rest. Add that none of the "trailed" labels survives the 24-way multiple-comparison
check, and put the one-decade caveat beside every claim. Nothing here is a recommendation. A portfolio with a higher
CAGR is at most a candidate for a forward test.

## Results

All runs use $1M, yearly rebalancing on the first session of each year, dividends reinvested, 5 bps per trade, no
options and the same account. The common window is 2017-01-03 .. 2026-12-03, 2,494 sessions. Momentum's own window
is 2018-01-02 .. 2026-12-03 (2,243 sessions) and is compared with SPY on that window. Figures:

- **Sharpe xs:** Optlab `sharpe_excess`, net of the run's mean 1M T-bill.
- **Stress windows:** total return, measured from the window's first close to its last.
- **Capture:** mean daily return on SPY-up and SPY-down days, divided by SPY's.
- **Turnover/yr:** |stock trades| after the initial buy, divided by mean equity, per year.
- **Sharpe diff:** the paired stationary block bootstrap (mean block 63 sessions, 10,000 resamples, seed 20261207 (+18 on momentum's window),
  the same resampled sessions for the preset, SPY and the daily T-bill). It shows the point estimate and the
  5th-95th percentiles.
- **Family-wise interval:** the 0.21st-99.79th percentiles (1 − 0.10/24).
- **Label:** the pre-registered rule.

Sources: `results.csv` and `bootstrap.csv`.

|             Portfolio             | Sharpe xs | CAGR  | Max DD | Worst year  | Q4 2018 | Feb-Mar 2020 |  2022  | Feb-Apr 2025 | Capture up/down | Turnover/yr | Sharpe diff vs SPY [90%] | Family-wise interval |           Label            |
|-----------------------------------|-----------|-------|--------|-------------|---------|--------------|--------|--------------|-----------------|-------------|--------------------------|----------------------|----------------------------|
| Classic 60/40 (Bogle)             | 0.61      | 9.2%  | -21.8% | 2022 -16.9% | -8.3%   | -21.8%       | -16.9% | -11.4%       | 0.63 / 0.63     | 0.07        | -0.10 [-0.21, -0.00]     | [-0.29, +0.06]       | trailed (does not survive) |
| Dalio All Weather                 | 0.41      | 5.8%  | -23.7% | 2022 -19.2% | -3.1%   | -5.8%        | -19.2% | -6.0%        | 0.31 / 0.29     | 0.08        | -0.30 [-0.71, +0.10]     | [-0.99, +0.41]       | indistinguishable          |
| Browne Permanent                  | 0.63      | 7.3%  | -17.5% | 2022 -12.5% | -0.8%   | -6.0%        | -12.5% | -4.1%        | 0.29 / 0.25     | 0.09        | -0.08 [-0.56, +0.35]     | [-0.88, +0.69]       | indistinguishable          |
| Golden Butterfly                  | 0.56      | 7.4%  | -19.4% | 2022 -13.2% | -4.7%   | -12.6%       | -13.2% | -7.7%        | 0.42 / 0.41     | 0.09        | -0.15 [-0.46, +0.13]     | [-0.69, +0.35]       | indistinguishable          |
| Buffett 90/10                     | 0.71      | 13.3% | -30.3% | 2022 -16.7% | -12.4%  | -30.3%       | -16.7% | -16.8%       | 0.90 / 0.90     | 0.03        | -0.00 [-0.01, +0.01]     | [-0.02, +0.01]       | indistinguishable          |
| Bogleheads three-fund             | 0.62      | 10.8% | -28.1% | 2022 -17.6% | -11.0%  | -28.1%       | -17.6% | -14.1%       | 0.79 / 0.80     | 0.05        | -0.09 [-0.18, -0.01]     | [-0.24, +0.05]       | trailed (does not survive) |
| Swensen                           | 0.49      | 7.8%  | -24.9% | 2022 -18.4% | -7.4%   | -24.8%       | -18.4% | -10.1%       | 0.61 / 0.62     | 0.07        | -0.22 [-0.39, -0.06]     | [-0.53, +0.08]       | trailed (does not survive) |
| Swedroe Larry                     | 0.14      | 3.3%  | -20.2% | 2022 -14.7% | -1.8%   | -6.4%        | -14.7% | -3.4%        | 0.26 / 0.26     | 0.05        | -0.56 [-0.98, -0.19]     | [-1.29, +0.08]       | trailed (does not survive) |
| Coffeehouse                       | 0.42      | 6.7%  | -23.6% | 2022 -14.6% | -7.9%   | -23.5%       | -14.6% | -9.9%        | 0.56 / 0.57     | 0.06        | -0.29 [-0.47, -0.10]     | [-0.64, +0.04]       | trailed (does not survive) |
| Faber Ivy 5 (buy and hold)        | 0.52      | 8.2%  | -27.9% | 2022 -10.5% | -11.2%  | -27.8%       | -10.5% | -10.6%       | 0.55 / 0.55     | 0.09        | -0.19 [-0.42, +0.09]     | [-0.57, +0.33]       | indistinguishable          |
| Talmud 1/3s                       | 0.43      | 7.3%  | -26.6% | 2022 -19.6% | -6.3%   | -26.3%       | -19.6% | -10.5%       | 0.58 / 0.59     | 0.07        | -0.27 [-0.46, -0.07]     | [-0.63, +0.09]       | trailed (does not survive) |
| VTI market                        | 0.66      | 14.0% | -35.0% | 2022 -19.5% | -14.3%  | -35.0%       | -19.5% | -19.3%       | 1.02 / 1.03     | 0.00        | -0.04 [-0.08, +0.00]     | [-0.11, +0.04]       | indistinguishable          |
| IJS small value                   | 0.34      | 8.0%  | -47.7% | 2018 -12.9% | -19.5%  | -43.2%       | -11.3% | -23.2%       | 1.02 / 1.08     | 0.00        | -0.37 [-0.64, -0.05]     | [-0.84, +0.17]       | trailed (does not survive) |
| VTV value                         | 0.62      | 12.0% | -36.9% | 2018 -5.5%  | -11.2%  | -36.5%       | -2.1%  | -13.8%       | 0.78 / 0.77     | 0.00        | -0.09 [-0.30, +0.18]     | [-0.46, +0.38]       | indistinguishable          |
| VUG growth                        | 0.72      | 17.0% | -35.6% | 2022 -33.2% | -16.4%  | -31.8%       | -33.2% | -22.8%       | 1.21 / 1.21     | 0.00        | +0.01 [-0.19, +0.17]     | [-0.31, +0.30]       | indistinguishable          |
| MTUM momentum                     | 0.63      | 15.0% | -34.1% | 2022 -18.3% | -16.0%  | -34.1%       | -18.3% | -20.9%       | 1.13 / 1.14     | 0.00        | -0.08 [-0.38, +0.13]     | [-0.61, +0.29]       | indistinguishable          |
| USMV min-vol                      | 0.60      | 10.5% | -33.1% | 2022 -9.4%  | -7.6%   | -33.0%       | -9.4%  | -8.6%        | 0.65 / 0.64     | 0.00        | -0.11 [-0.35, +0.14]     | [-0.52, +0.36]       | indistinguishable          |
| QUAL quality                      | 0.67      | 13.8% | -34.1% | 2022 -20.5% | -14.9%  | -34.1%       | -20.5% | -18.0%       | 0.98 / 0.99     | 0.00        | -0.03 [-0.12, +0.05]     | [-0.20, +0.12]       | indistinguishable          |
| Factor blend (EW)                 | 0.61      | 12.1% | -36.1% | 2022 -12.3% | -13.9%  | -36.0%       | -12.3% | -16.8%       | 0.91 / 0.92     | 0.05        | -0.10 [-0.22, +0.03]     | [-0.31, +0.13]       | indistinguishable          |
| Momentum 12-1, top 30 (cash 2017) | 0.55      | 16.0% | -42.3% | 2018 -12.5% | -23.5%  | -32.2%       | -12.1% | -28.4%       | 1.37 / 1.38     | 1.40        | -0.15 [-0.52, +0.19]     | [-0.86, +0.41]       | indistinguishable          |
| Low volatility, 50                | 0.47      | 8.9%  | -37.0% | 2022 -5.5%  | -3.4%   | -36.7%       | -5.5%  | -5.0%        | 0.48 / 0.45     | 0.94        | -0.24 [-0.59, +0.18]     | [-0.87, +0.51]       | indistinguishable          |
| Magic formula, 30                 | 0.49      | 10.1% | -39.1% | 2018 -12.7% | -14.9%  | -38.5%       | -4.8%  | -10.7%       | 0.80 / 0.81     | 0.95        | -0.22 [-0.49, +0.03]     | [-0.70, +0.23]       | indistinguishable          |
| Piotroski F>=8, up to 30          | 0.31      | 7.2%  | -55.1% | 2018 -20.2% | -15.5%  | -52.6%       | -4.6%  | -13.8%       | 0.90 / 0.94     | 1.43        | -0.40 [-0.68, -0.06]     | [-0.86, +0.17]       | trailed (does not survive) |
| Dogs of the Dow, 10               | 0.48      | 9.6%  | -36.5% | 2020 -7.9%  | -6.5%   | -31.8%       | 2.0%   | -8.7%        | 0.62 / 0.61     | 0.50        | -0.22 [-0.57, +0.17]     | [-0.84, +0.50]       | indistinguishable          |
| **SPY (control)**                 | 0.71      | 14.5% | -33.8% | 2022 -18.2% | -13.8%  | -33.8%       | -18.2% | -18.8%       | 1.00 / 1.00     | 0.00        |                          |                      |                            |
| T-bill cash (control)             | 0.26      | 2.6%  | 0.0%   | 2021 0.0%   | 0.6%    | 0.1%         | 1.7%   | 0.6%         | 0.01 / -0.01    | 0.00        |                          |                      |                            |
| Momentum 12-1, own window 2018-   | 0.58      | 17.8% | -42.3% | 2018 -12.5% | -23.5%  | -32.2%       | -12.1% | -28.4%       | 1.44 / 1.43     | 1.42        | -0.05 [-0.46, +0.27]     | [-0.78, +0.49]       | indistinguishable          |
| SPY, 2018- window                 | 0.64      | 13.7% | -33.8% | 2022 -18.2% | -13.8%  | -33.8%       | -18.2% | -18.8%       | 1.00 / 1.00     | 0.00        |                          |                      |                            |
| Classic 60/40, 2018- window       | 0.53      | 8.7%  | -21.8% | 2022 -16.9% | -8.3%   | -21.8%       | -16.9% | -11.4%       | 0.63 / 0.64     | 0.07        |                          |                      |                            |

Reading the table:
- The 2017 row of the momentum screen on the common window is cash at the T-bill: its first signal needs 12 months of
  returns, so its first holdings date is 2018-01-02 (Optlab warns "only 0 of 30 names pass the momentum screen on
  2016-12-30"). Its label comes from its own window.
- The T-bill control's Sharpe xs (0.26) is an artifact. Optlab subtracts the mean T-bill over the run, and the cash
  book has almost no variance, so a small gap between the daily rate and its mean shows up as a Sharpe.
- 2026 is a partial year, through 2026-12-03. It is not the worst year for any run.
- SPY's figures match an independent lake check: `prices_adjusted` close_tr total return 2017-01-03 .. 2026-12-03 is
  2.822 (the run's 2.820 is after the initial buy's 5 bps). 2022 is −18.2% and 2020-02-19 .. 03-23 is −33.8%.

Stress windows in one line. The asset mixes lost less than SPY in Q4 2018, March 2020 and the 2025 tariff drawdown.
In 2022, All Weather (−19.2%), Swensen (−18.4%) and Talmud (−19.6%) lost more than SPY (−18.2%). Value, low
volatility, magic formula, Piotroski and Dogs of the Dow lost far less in 2022 (+2.0% to −5.5% for the screens, VTV
−2.1%). In March 2020 all of them except Dogs (−31.8%) lost more than SPY: VTV −36.5%, low volatility −36.7%, magic
formula −38.5%, Piotroski −52.6%. Momentum and growth (VUG, MTUM, the momentum screen) lost more than SPY in
Q4 2018 and April 2025.

### Stock screens: names held and coverage

Names held after each yearly reconstitution, 2017 .. 2026 (`screens.csv`):

| Screen | Names held |
|---|---|
| Momentum 12-1 (n 30) | 0 in 2017 (cash), then 30 each year |
| Low volatility (n 50) | 50 each year (49 in the first weekly sample of 2021) |
| Magic formula (n 30) | 30 each year |
| Piotroski F ≥ 8 (n 30, top 1,000 base) | 16, 18, 21, 25, 25, 16, 30, 25, 26, 30 (Optlab warns when fewer than 30 pass) |
| Dogs of the Dow (n 10) | 10 each year |

The share of the base each screen could score is the same snapshot (68905) that `backtest/docs/DEBUGGING.md` §4k
measured: base 500 every year; momentum 491-498 ranked (none on 2016-12-30); low volatility 492-498; magic formula
321-351 of 392-420 non-financial names (80-87%); Piotroski 48-70 of the cheapest quintile scored (≥ 7 signals),
16-37 with F ≥ 8 from the top 1,000; Dogs 30 Dow members every year.

## Variant count and data

- Optlab: **29 study runs as planned** (24 presets, SPY and T-bill controls on the common window, momentum, SPY and
  60/40 on momentum's window). One extra probe execution (identical to the SPY control) read the JSON layout.
  0 fix-and-reruns. Bootstraps: 25 (24 on the common window plus momentum's own window). See PLAN.md Amendment 1.
- Lake snapshot **68905** (every run), read 2026-12-07; the latest session in `prices_adjusted` was 2026-12-03.
  NVDA split canary OK (1208.88 / 120.888 / 0.1).
- ETFs: all 22 used (BIL BND DBC GLD GSG IEF IJS IWM MTUM QUAL SHY SPY TIP TLT USMV VEA VNQ VTI VTV VUG VWO VXUS)
  are in `prices_adjusted` from 2016-01-04 to 2026-12-03.
- Code: Optlab at commit 1382f15 (PR #130, the presets and screens), from this worktree's `backtest/`.

## Caveats

- **One decade, one regime.** US large-cap growth led 2017-2026, and the data has no 2000-02 or 2008. That favours
  SPY, VUG and momentum, and works against international, small value, value, gold and commodity sleeves. This
  describes the decade; it does not estimate long-run premia.
- **Rate cycle.** 2022 broke the stock/bond hedge, so bond-heavy mixes (All Weather, Permanent, Swedroe) look worse
  than in their 1970-2021 histories.
- **The bootstrap is wide.** On a single decade, the 90% intervals of the low-correlation mixes and the screens span
  0.3-0.9 Sharpe (Permanent 0.91).
  "Indistinguishable" means this data can't tell; it does not mean "equal". Only portfolios that are close to SPY
  (Buffett 90/10, VTI, QUAL, 60/40, three-fund) have narrow intervals.
- **ETF substitutions** (DEBUGGING.md §4): IEI → IEF, VEU / DLS → VEA, EM value → VWO, VOO → SPY, VV → SPY, IJR → IWM,
  GSCI → GSG, cash → BIL. Faber Ivy 5 is buy-and-hold (no timing rule). Swensen keeps TIPS separate. Where sources
  disagree, the author's book is followed.
- **Piotroski adaptation.** Year-end assets are used for ROA in both years. A signal counts only when its XBRL tags
  exist; names with fewer than 7 computable signals drop, and the rest are rescaled to 9. The screen draws from the
  top 1,000 by market cap, so the book is small (16-30 names).
- **Magic formula adaptation.** EBIT and capital come from XBRL tags. The book's excess-cash and short-term-debt
  adjustments can't be separated, and 13-20% of non-financial candidates lack the tags.
- **Screen inputs.** The screens use point-in-time 10-K filings (filed before the signal date) and market caps from
  SEC share counts. Dogs of the Dow uses the committed DJIA spells file. Low volatility is a single-stock sort, not
  MSCI's optimiser.
- **Survivorship.** The screens use point-in-time bases and sell delisted names at their delisting value. The ETF
  presets use ETFs that exist today (all launched before 2016).
- **Fills and costs.** Fills at the daily close, 5 bps per trade, no taxes. Fund expense ratios are already in the
  ETF prices.
- **Sharpe definitions.** The bootstrap point estimate uses the daily T-bill; Optlab's uses the run's mean. They
  differ by at most 0.0044.

## Rerun

```bash
# from the repo root; Optlab from backtest/ (its .venv); each run starts itself in stocklake-cap.slice after a
# free-memory check (> 6 GB); ~15 min (the screens ~2.5 min each)
.venv/bin/python research/famous_portfolios/harness.py research/famous_portfolios/configs/spec.json /tmp/famous_runs
systemd-run --user --scope --slice=stocklake-cap.slice -q env DUCKDB_MEMORY_LIMIT=2GB OMP_NUM_THREADS=4 nice -n 10 \
    .venv/bin/python research/famous_portfolios/report.py /tmp/famous_runs     # ~10 s; writes the CSVs here
```

`configs/` has the exported presets (`backtest/.venv/bin/python -m optlab.cli presets --export DIR`, PR #130), the
T-bill control and `spec.json`. The harness applies the plan's overrides (capital, yearly rebalance, no overlay) and
sets `end` to the latest `prices_adjusted` session, so a later lake moves the numbers. A different snapshot is
printed in `results.csv`. Raw run JSONs stay outside the repo.

## Draft for docs/RESEARCH.md

Table row:

| Famous portfolios vs the S&P 500 | 2026-12-07 | Did any famous asset mix, factor ETF or stock screen (24 Optlab presets, yearly rebalance) beat SPY on a risk-adjusted basis in 2017-2026? | No: none beat SPY (no 90% bootstrap interval of the `sharpe_excess` difference above 0); 8 trailed (60/40, three-fund, Swensen, Larry, Coffeehouse, Talmud, IJS, Piotroski) but none survives the 24-way family-wise check; 16 indistinguishable. SPY 0.71, CAGR 14.5%, max DD −33.8%; best point estimates VUG 0.72, Buffett 90/10 0.71 | Present the presets as "trailed / indistinguishable from the S&P 500 in 2017-2026" with the one-decade caveat; none is recommended; higher-CAGR ones (VUG, momentum) are forward-test candidates at most | [research/famous_portfolios/](../research/famous_portfolios/README.md) |

Section:

### Famous portfolios vs the S&P 500 (yearly rebalance, 2017-2026)

- **Data:** `prices_adjusted` total return for the 22 ETFs (2016-01-04 ..). The stock screens use point-in-time SEC
  XBRL 10-K facts, market caps from SEC share counts, `dividends_clean` and the committed DJIA spells file. Snapshot
  68905; latest session 2026-12-03.
- **Method:** the 24 Optlab presets of PR #130 (11 asset mixes, 8 factor sleeves, 5 stock screens), run unchanged
  at $1M with yearly rebalancing from 2017-01-03 (momentum also from 2018-01-02, its first signal). Controls: SPY, a
  T-bill cash book, the Classic 60/40. The label rule was fixed in advance: a paired stationary block bootstrap
  (mean block 63, 10,000 resamples) of the `sharpe_excess` difference vs SPY. The preset beat SPY if the 90% interval
  is above 0, trailed if below, otherwise indistinguishable, with a family-wise check at 0.10/24. 29 Optlab runs plus
  one probe; descriptive, nothing selected.
- **Result:** none beat SPY (`sharpe_excess` 0.71, CAGR 14.5%, max DD −33.8%). Eight trailed at 90%: Classic 60/40
  −0.10 [−0.21, −0.004], Bogleheads three-fund −0.09, Swensen −0.22, Swedroe Larry −0.56, Coffeehouse −0.29, Talmud
  −0.27, IJS small value −0.37, Piotroski −0.40. None of them survives the family-wise interval. The rest are
  indistinguishable, momentum on its own window included (−0.05 [−0.46, +0.27]). Higher CAGR than SPY: VUG 17.0%,
  the momentum screen 16.0%, MTUM 15.0%. Smaller max DD than SPY: every asset mix and USMV. In 2022, All Weather,
  Swensen and Talmud lost more than SPY. VTV and the value and low-volatility screens lost far less in 2022, but
  all except Dogs lost more than SPY in March 2020.
- **Caveats:** one decade led by US large-cap growth, with no 2000-02 or 2008, and a 2022 rate shock that hurt
  bond-heavy mixes. The intervals are wide (up to 0.9 Sharpe). ETF substitutions, plus the Piotroski and magic
  formula XBRL adaptations; fills at the close, 5 bps, no taxes.
- **Rerun:** `research/famous_portfolios/README.md` "Rerun" (Optlab, read-only).
