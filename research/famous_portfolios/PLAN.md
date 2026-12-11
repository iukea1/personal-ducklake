# Famous portfolios, rebalanced yearly: how they did 2017-2026 against the S&P 500 (plan)

Status: PLAN, written 2026-12-07 before any run. Amendments go at the bottom, dated, never edited in place.

## Question and decision

The user asked for "famous equity research portfolios with yearly rebalancing for research". The Optlab presets now
exist (19 asset-mix and factor presets, `webapp/api.py` `FAMOUS_P_PRESETS`, `backtest/docs/DEBUGGING.md` §4 "Presets:
famous asset mixes and factor sleeves"; 5 stock-picking screens, `P_PRESETS_FAMOUS_SCREENS`, §4k). This study runs
every one of them on the same window and account and asks:

> On the lake's data, which famous portfolios beat buying the S&P 500 on a risk-adjusted basis, which trailed it, and
> for which is the difference noise?

It is **descriptive**: no rule is selected, so there is no TRAIN / HOLDOUT split and nothing is promoted. Decision it
feeds: which presets the web app and LedgerLite present as "beat / trailed / indistinguishable from the S&P 500 in
2017-2026", with the regime caveat beside every claim. A preset that "beat" here is a candidate for a forward test,
not a recommendation.

## Prior work (docs/RESEARCH.md, read 2026-12-07)

No earlier study compared static asset mixes, factor ETFs or stock screens. `short_put_robustness` and the SPX put
rounds established the reporting rules this study follows (`sharpe_excess` net of the T-bill, not rf = 0 Sharpe;
a bootstrap where a point estimate could be noise). `spx_put_paycheck` supplies the stationary block bootstrap
(`research/spx_put_paycheck/paycheck.py`, mean block 63 sessions, fixed seed), reused here on paired daily returns.

## Data coverage (to be measured at run time and recorded in the README)

- ETFs (`lake.prices_adjusted`, total return): 2016-01-04 .. latest session (2026-12-03 when written) for every ETF the
  19 presets use. DBMF, KMLM and SGOV start later and are not in any preset.
- Stocks: prices from 2016-01-04; SEC XBRL annual facts (`lake.silver.financial_facts`), market caps
  (`valuation_daily`), S&P 500 spells, dividends (`dividends_clean`), the committed DJIA spells file.
- Missing regimes: no 2000-02 or 2008-09 (prices start 2016). Inside the window: 2018-Q4, the 2020 crash, the 2022
  stock-and-bond bear market, April 2025.

## Windows

- **Common window: 2017-01-03 .. latest session**, every preset. 2017-01-03 is the first yearly rebalance date every
  preset can use (the screens' first signal is 2016-12-30, which needs 2016 data for its lookbacks).
- **Momentum** needs 12 months of returns before its first signal, so its first holdings date is 2018-01-02. It is
  shown twice: on the common window (cash, at the T-bill only if `interest_on_cash` applies, for 2017, flagged) and on
  its own window 2018-01-02 .. latest with SPY and the 60/40 rerun on that same window.

## Runs (every preset exactly as built, with these overrides only)

`capital` $1,000,000; `start` 2017-01-03 (momentum's own window 2018-01-02); `end` = the latest session in
`prices_adjusted` (read at run time, not typed); `rebalance` yearly (first session of each year, as built); dividends
reinvested and 5 bps per trade (preset defaults); no options overlay.

| Group | Runs |
|---|---|
| Asset mixes (11) | Classic 60/40 (Bogle), Dalio All Weather, Browne Permanent, Golden Butterfly, Buffett 90/10, Bogleheads three-fund, Swensen, Swedroe Larry, Coffeehouse, Faber Ivy 5, Talmud 1/3s |
| Factor sleeves (8) | VTI market, IJS small value, VTV value, VUG growth, MTUM momentum, USMV min-vol, QUAL quality, equal-weight factor blend |
| Stock screens (5) | momentum (12-1), low volatility, magic formula, Piotroski F-score, Dogs of the Dow, each at its preset's `n` and weighting |
| Controls | SPY buy and hold (100% SPY, same account); the Classic 60/40 preset doubles as the balanced control; T-bill (zero-trade cash) |
| Extra window | momentum, SPY and Classic 60/40 on 2018-01-02 .. latest |

Variant budget: 24 presets + 1 SPY control + 1 T-bill control on the common window + 3 runs on momentum's window =
**29 Optlab runs**, plus one paired bootstrap per preset (24, and 1 for momentum's own window). No parameter of any
preset is changed; any fix-and-rerun is counted and listed under Amendments.

## Metrics (every run)

- `sharpe_excess` (net of the 1M T-bill), CAGR, final equity, volatility, max drawdown, worst calendar year.
- Stress windows (total return, start-of-window close to end-of-window close): **2018-Q4** (2018-10-01 .. 2018-12-31),
  **2020-02-19 .. 2020-03-23**, **calendar 2022**, and the 2025-04 tariff drawdown (2025-02-19 .. 2025-04-08) as context.
- Upside / downside capture vs SPY: mean daily return on SPY-up days ÷ SPY's, and the same on SPY-down days.
- Turnover: sum of |stock trade value| over the run ÷ average equity, per year (from the run's stock trades).
- For the screens: names held per year and the share of the base each screen could score (coverage, §4k).
- **Bootstrap:** paired stationary block bootstrap of the daily returns of the preset and SPY over the same sessions
  (same resampled indices for both), mean block 63 sessions, 10,000 resamples, fixed seed; statistic = the
  difference in annualized Sharpe net of the T-bill (preset − SPY). Reported as the 5th-95th percentile interval.

## Criterion and verdict labels (fixed now)

For each preset on the common window (momentum on its own window):
- **Beat the S&P 500 (risk-adjusted):** the 90% bootstrap interval of the Sharpe difference vs SPY lies entirely
  above 0.
- **Trailed the S&P 500 (risk-adjusted):** the 90% interval lies entirely below 0.
- **Indistinguishable:** the interval contains 0.
- With 24 presets, about one "beat" or "trailed" label is expected by chance alone (5% per tail per preset). The
  README therefore also reports the family-wise view: a label only "survives" if the (1 − 0.10/24) interval also
  excludes 0. Labels are not ranked; the point estimates are shown with their intervals.
- Separately and only descriptively: higher CAGR than SPY, smaller max drawdown than SPY, smaller loss than SPY in
  each stress window. None of these alone is called "beat".

## Controls

SPY buy and hold; Classic 60/40; T-bill cash (zero trades). The VTI factor run is the total-market reference for the
factor sleeves.

## Caveats to carry into the README (known now)

- **One decade, one regime:** 2017-2026 was led by US large-cap growth (the largest technology stocks); there is no
  2000-02 or 2008 in the data. This biases toward SPY, VUG, QQQ-like and momentum exposure, and against
  international, small value, value, gold and commodity sleeves, which had their long good runs outside this window.
  Results are a description of this decade, not an estimate of long-run premia.
- **Rate cycle:** 2022 broke the usual stock/bond hedge, so bond-heavy mixes (All Weather, Permanent, Swedroe) look
  worse than their 1970-2021 histories.
- **ETF substitutions** (DEBUGGING.md §4 table): IEI → IEF, VEU / DLS → VEA, EM value → VWO, VOO → SPY, VV → SPY, IJR →
  IWM, GSCI → GSG, cash → BIL; Faber Ivy 5 is buy-and-hold (the book's timing rule is not applied); Swensen keeps TIPS
  separate. Where Portfolio Charts and Lazy Portfolio ETF disagree, the author's book was followed.
- **Piotroski adaptation:** one 10-K gives both years (year-end assets for ROA in both), a signal counts only when its
  XBRL tags exist, names with fewer than 7 computable signals drop and the rest are rescaled to 9; the preset draws
  from the top 1,000 by market cap to find enough F ≥ 8 names (4-21 a year from the top 500), so it is a small,
  concentrated book.
- **Magic formula adaptation:** EBIT and capital from XBRL tags; the book's excess-cash and short-term-debt adjustments
  are not separable; 13-20% of non-financial candidates lack the tags each year.
- **Screens use point-in-time 10-K filings** (filed before the signal date) and market caps from SEC share counts;
  Dogs of the Dow uses a committed DJIA membership file (Wikipedia, citing S&P DJI); low volatility is a single-stock
  sort, not MSCI's min-variance optimization.
- Survivorship: the stock screens use point-in-time bases and sell delisted names at their delisting value (§4k); the
  ETF presets use ETFs that exist today (all launched before 2016).
- Fills at the daily close, 5 bps; no taxes; yearly rebalancing only.

## Deliverable

`research/famous_portfolios/` (PLAN.md, a harness reusing `research/spx_put_paycheck/harness.py`, the exported preset
configs, `report.py`, README with Rerun, results CSVs), a row and section in `docs/RESEARCH.md` (drafted in the
README), and, if the user wants one, a LedgerLite page.

## Amendments

1. **2026-12-07, written after the runs (none changes a run, a parameter or a label rule).**
   - One extra Optlab execution: a probe of the SPY control (same config as R25, final equity $3,820,184, identical)
     run once to read the `run --json` layout before writing `report.py`; discarded. Optlab executions: 30 (29 study
     runs + this probe); fix-and-reruns of a study run: 0.
   - Choices made in `report.py` before reading any result, recorded here because the plan left them open: the T-bill
     control is the 100% SPY preset with `holdings: []` (cash earns the 1M T-bill through `interest_on_cash`); the
     SPY control takes the plan's `rebalance: yearly` override (the preset says quarterly; a no-op for one holding);
     turnover leaves out the initial purchase (a screen's first buy on a scheduled date still counts, e.g. momentum's
     2018 entry on the common window); calendar 2022 runs from the 2021-12-31 close; the bootstrap Sharpe uses the
     daily 1M T-bill (`paycheck.lake_rates`, `rates_daily.r_1m` lagged one session) where Optlab's `sharpe_excess`
     subtracts the run's mean T-bill (point estimates differ by at most 0.0044); the family-wise interval is two-sided
     at 0.10/24 (the 0.21st-99.79th percentiles).
   - `report.py` first counted the holdings series' `cash` key as a name in `screens.csv` (momentum 2017 showed 1
     name); fixed and the report rerun. No Optlab rerun; the bootstrap intervals were identical on the rerun.
