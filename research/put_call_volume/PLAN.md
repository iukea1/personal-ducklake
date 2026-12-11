# Plan: does big put or call volume lead to bullish or bearish outcomes?

Written 2026-12-08 before any forward return was computed. Results go in README.md; this file is not edited after the
first run except to log variants (bottom). Every coverage figure below was measured on prod read-only on 2026-12-08
(lakeduck.py); none is from memory.

## Slots

| Slot | Plan |
|---|---|
| Question + decision | Does unusually heavy put or call volume predict the direction of what follows, (A) for the whole market (Cboe put/call ratios → SPX) and (B) for one stock (its own option-volume spike → its abnormal return), and (C) is either tradable net of costs? Decisions: **A** → a `validated` / `context` / `noise` line for the put/call ratio on Optlab's Signals box (`backtest/optlab/signals.py`, today none). **B** → the existing "Unusual option volume" line (`signals.py`, status `context`, note "No study: activity, not direction") gets this study as its backing: `validated` with a direction text, or stays `context` with the measured "no direction" note. **C** → paper-trade or drop a P/C market-timing rule and a weekly spike basket (no "trade at size" is possible on 16 months of single-stock HOLDOUT; see bars). |
| Prior work | `docs/RESEARCH.md` Studies (all 20 rows read). None conditions on option volume or a put/call ratio. Closest: `spx_regime_signals` (VIX pct, VIX/VIX3M, SPX skew at entry → 45-DTE short-put P&L, 2010-23: noise; a different outcome, the put's P&L, not SPX direction); `bond_stress_ai` (credit stress → AI vs SPY, no prediction); `premium_iv_filters` and `earnings_in_life` (stock options 2024-26, but option *pricing* vs capture, not volume vs stock return); `insider_*` / `earnings_drift_sec` (event-study harness and placebo design reused here: `research/earnings_drift_sec/build.sql`, `report.py`). Optlab already shows Cboe P/C percentiles (`market_cboe.py`) and the unusual-volume list (`market_options.UNUSUAL_SQL`: total volume ≥ 3× the 20-session average and ≥ 10,000 contracts, index class excluded) with no study behind either. This study adds both tests. |
| Data coverage | **Market:** `cboe_put_call_daily` TOTAL / EQUITY / INDEX 2003-10-17..2026-12-04 (5,819-5,820 sessions; 1 session missing vs `sessions`), SPX 2010-07-06.. (4,131), ETP 2006-11-01.., VIX 2006-02-24... Three seams: (1) before 2012-06-11 EQUITY and INDEX include ETP options (definition break); (2) the *archive CSVs (Cboe-only volume, to 2012-06-07) vs the newer OCC-cleared CSVs; (3) CSV → daily JSON on 2019-10-07. Level drift is large (EQUITY yearly mean 0.776 in 2008, 0.542 in 2020; SPX 1.80 in 2014, 1.16 in 2026), so raw levels and full-history percentiles are descriptive only; every signal is relative to its own trailing year. EQUITY 2022-12-21 (2.03) and 2022-12-28 (2.40) match Cboe's published ratio: kept as real. **Measured volume scale:** Cboe EQUITY total volume is 1/7.8-1/9.6 of the lake's OPRA single-stock volume by quarter 2024-26 (e.g. 2025 median 3.49M vs 30.1M contracts a session), so Cboe's figures read as Cboe-venue volume, while `docs/DEBUGGING.md` §30 / `ETL.md` say "every U.S. exchange": to be noted in DATA_GAPS/DEBUGGING with the study (the ratio is still the classic published indicator). SPX price and VIX: `market_regime_daily` 2000-01-03..2026-12-04 (6,772 sessions; SPX is a price index, no dividends). Total-return market + T-bill: Ken French `factor_returns_daily` (`mkt_rf + rf`, `rf`) 1926..2026-09-30; SPY `prices_adjusted` 2016-01-04..2026-12-04. Regimes: TRAIN has 2008 (SPX max DD −56.8%, VIX max 80.9) and 2011; HOLDOUT 2015-26 has 2015-16, Q4 2018, 2020 (VIX max 82.7), 2022, 2025-04. **Single stock:** `option_volume_daily` 2024-02-01..2026-12-04 (index class to 12-07), equity class 3,967 tickers (calls) / 3,958 (puts), median 2,718 equity tickers a session in 2024-Q1 rising to 3,302 in 2026-Q3; its share of Cboe's EQUITY volume is stable (above), so no coverage step. Optlab-rule spikes (equity class, dense 20-session base): TRAIN 11,042 (1,422 tickers, 332 sessions; 3,570 call-led, 2,509 put-led by the definition below), HOLDOUT 13,496 (1,806 tickers, 340 sessions; 5,405 / 3,008). `option_bars_clean` (volume, vwap, strike, `dte_sessions`) for premium $ and short-dated OTM share; `prices_adjusted` 2024-01-02..2026-12-04 (15,698 symbols); `earnings_releases_sec` 2024-26 with symbol 16,226 / 15,901 / 15,482 a year; `sp500_membership` point in time. Gaps: no open-interest history before 2026-11 (can't separate opening from closing trades; listed in DATA_GAPS); no trade side (buyer vs seller initiated), so "call volume" is not "call buying": a stated limit, not a new gap row unless a free source turns up. |
| Windows | **A / C1 (market):** TRAIN signal dates 2003-10-17..2014-12-31 (2,821 SPX sessions; 2008, 2011, 2012-06 seam); HOLDOUT 2015-01-02..2026-12-04 (forward windows truncated at the last price; C1 uses FF data to 2026-09-30, SPY to 2026-12-04 as the check). No earlier study used a put/call ratio or tested SPX direction on 2015-26 with any options-flow signal; `spx_regime_signals` HOLDOUT 2018-23 tested regime features against short-put P&L, a different outcome. **B / C2 (single stock):** TRAIN spike dates 2024-03-01..2025-06-30 (first 20 sessions of 2024-02 form the base; includes the 2025-04 selloff, SPX max DD −18.9%); HOLDOUT 2025-07-01..2026-11-04 (so 21-session forwards end by 2026-12-04; SPX max DD −11.6%, VIX max 35.9). These dates overlap other studies' windows (premium IV HOLDOUT 2025-01..11, short-put TEST 2026, SPX put-defense HOLDOUT 2025-07..2026-12) but those spent them on option-pricing and short-put rules; none looked at option volume or a stock-direction signal, so the windows are unspent for this question. HOLDOUT is read once, after the TRAIN picks are written into the variant log. |
| Signal definitions (fixed now) | **A:** per product P ∈ {TOTAL, EQUITY, INDEX, SPX}: `r1` = that session's `volume_pc_ratio`; `r10` = mean of the last 10 sessions' ratios. Transform = trailing-252-session percentile rank (point in time, current day vs the prior 252; first 252 sessions of each product dropped). States: **high** (percentile ≥ 0.90, "fear") and **low** (≤ 0.10, "complacency"). Contrarian reading = high → SPX up / low → down; momentum = the reverse; the sign is measured, not assumed. Timing: Cboe's file lands after the close (sometimes days later; the JSON for 2026-12-04 was there 12-06), so the signal on day t is used from the **close of t+1**: forward SPX log return close(t+1) → close(t+1+h), h ∈ {1, 5, 21, 63} sessions. **B:** per (ticker, session) on a dense session panel (missing = 0 contracts), equity class only, close ≥ $5 the day before: `tv`, `cv`, `pv`; base = mean of the previous 20 sessions. **Spike** (Optlab's rule) = tv ≥ 3× base and tv ≥ 10,000. **Call-led** = spike with cv ≥ 3× call base and call multiple ≥ 2× put multiple; **put-led** symmetric; the rest "mixed". Outcome: abnormal return = compounded `return_tr_clean` − SPY's, from close t (the volume is known after the close; the lake loads it the next morning, so C2 trades from close t+1) to close t+h, h ∈ {1, 5, 21}; delisting returns compounded. Day-t abnormal return reported for every cell (does volume just follow the move?). Splits: earnings (an 8-K `reaction_session` in [t−1, t+1]), pre-earnings ([t+2, t+10]; the calendar is public ahead), non-earnings; S&P 500 member at t vs not; short-dated OTM share (contracts with `dte_sessions` ≤ 10 and OTM vs the prior close, share of the spike side's volume; above vs below the TRAIN median, fixed after TRAIN); premium-dollar spike (Σ volume × vwap × 100 ≥ 3× its 20-session base and ≥ $1M) as an alternative definition. |
| Controls | **A:** (1) unconditional drift: every cell is state mean − all-days mean over the same window and horizon; (2) circular-shift placebo: shift the state series by a random offset ≥ 252 sessions, 2,000 draws, keeping its autocorrelation; p95 of \|state − all\| is the noise bar; (3) VIX control: the same cell within VIX terciles (is P/C saying anything VIX doesn't?); (4) seam check on any pick: rerun dropping the 252 sessions after 2012-06-11 and after 2019-10-07. **B:** (1) same-stock random-date placebo: per event 5 sessions of the same ticker in the same window, ≥ 5 sessions from any spike, same price filter; (2) same-stock matched-move placebo: as (1) but the placebo day's abnormal return in the same quintile as the event day's (breakpoints from the window's events), which separates "volume" from "the stock just moved a lot"; (3) shuffled-label placebo: permute call-led / put-led labels within each date, 1,000 draws, p95 of \|call − put\| difference; (4) SPY-relative and raw `close_tr` variants agree in sign. **C:** buy & hold (FF total market; SPY 2016-), T-bill cash, the unfiltered rule (equal-weight all spikes for C2). |
| Statistics | A: Newey-West HAC t with lag = h (overlapping windows) and a stationary block bootstrap (mean block 63 sessions); report both, judge on the smaller \|t\|. B: t clustered by date (events on one day share the market) and by calendar month; judge on the smaller \|t\|. Multiple testing: TRAIN is a screen only; at most 4 picks per angle go to HOLDOUT, each judged at \|t\| ≥ 3 (≈ Bonferroni over the screened grid at 5% for ~80 cells is t ≈ 3.4, Holm over 4 HOLDOUT picks is t ≈ 2.5; 3 sits between and is fixed now). The full grid is also shown on HOLDOUT afterwards, labelled descriptive, with Benjamini-Hochberg q-values. |
| Picks (rule, fixed now) | **A pre-declared primary** (literature prior, labelled as such): EQUITY `r10` high → SPX 21-session, contrarian sign. **A TRAIN picks:** up to 3 more cells with the largest TRAIN \|t\| ≥ 2.5 that also beat the TRAIN placebo p95, one per product at most; ties → longer horizon. **B pre-declared primary:** call-led − put-led spread at 5 sessions vs matched-move placebo; plus up to 2 TRAIN picks (\|t\| ≥ 2.5, beyond the TRAIN shuffled-label p95). C rules take their sign from the A/B primary's TRAIN sign. |
| Strategies + costs (C) | **C1 market timing** (daily, signal used from close t+1): (a) out to T-bills for 21 sessions after any EQUITY `r10` low-state day ("complacency exit"); (b) out for 21 sessions after any high-state day ("fear exit"); (c) the A TRAIN pick turned into the same exit/entry form, if one exists. In = FF market (`mkt_rf + rf`), out = `rf`; cost 5 bp per switch (one way, ETF spread + slippage); check on SPY total return 2016-. Metric `sharpe_excess` (annualized, net of the daily T-bill), max DD, time invested, switches/year. **C2 weekly basket** (stock level): each Friday close, equal-weight the week's call-led spikes (long), put-led (short), hold 5 sessions from the next close (close t+1 rule above); forms: long-only call-led − SPY, short put-led vs SPY, L/S. Costs one way 10 bp for S&P 500 names, 30 bp for others, both legs, every rebalance; no borrow fee modelled (stated). Metric: annualized information ratio of weekly net active returns and its t; worst week; turnover. No Optlab run is planned (no option positions); if one is used it is `run --json` only, never `--save`. |
| Criterion | A/B: HOLDOUT state − unconditional mean (A) and event − placebo (B) at the declared horizon, sign and HAC/clustered t. C1: HOLDOUT `sharpe_excess` minus buy & hold's, paired stationary block bootstrap 90% interval (mean block 63, 10,000 resamples, as `famous_portfolios`). C2: HOLDOUT net weekly IR. Tie-break: smaller turnover. |
| Verdict bars | **A validated** (Signals line `validated` with direction): a HOLDOUT pick has the TRAIN sign, \|t\| ≥ 3, \|effect\| beyond the HOLDOUT circular-shift p95, survives the VIX-tercile control in sign, and \|effect\| ≥ 1.0 pp at 21 sessions or ≥ 2.0 pp at 63. **A context**: same sign and \|t\| ≥ 2 (shown as context with the numbers). **A noise**: anything else (shown as "noise: tested, no direction"). **B validated**: a HOLDOUT pick has the TRAIN sign, \|t\| ≥ 3 (smaller of date- and month-clustered), beyond the shuffled-label p95, beyond the matched-move placebo, \|effect\| ≥ 50 bp at 5 sessions or ≥ 100 bp at 21. **B context with direction note**: same sign, \|t\| ≥ 2. **B noise**: else → note becomes "Tested: activity, not direction (research/put_call_volume)". **C1 paper trade**: HOLDOUT `sharpe_excess` ≥ B&H + 0.10 and the 90% interval of the difference above 0, max DD no worse than B&H; **drop** otherwise. **C2 paper trade**: HOLDOUT net IR t ≥ 2 with the TRAIN sign; **drop** otherwise. "Trade at size" is not reachable: 16 months of single-stock HOLDOUT and a market rule judged on one decade cannot carry it; the best outcome is a forward test. |
| Variant budget | A: 4 products × 2 transforms (r1, r10) × 2 states × 4 horizons = 64 state cells + 4 products × 4 horizons continuous (slope of forward return on percentile) = 80 TRAIN cells; HOLDOUT reads ≤ 4 picks (+ descriptive grid). B: 3 sides (all / call-led / put-led) × 3 horizons = 9 primary + 2 sides × 3 horizons × 8 splits (earnings 3, S&P 2, short-OTM 2, premium-$ 1) = 48 → 57 TRAIN cells; HOLDOUT ≤ 3 picks (+ descriptive grid). C: ≤ 3 market rules + 3 basket forms = 6. Total ≈ 143 TRAIN cells. Up to 2 bug-fix TRAIN reruns allowed and logged; a third means the count and the bars are restated in README. |
| Story set (descriptive, no verdict) | For the artifact: the P/C percentile through 2008, 2020-03, 2022 and 2025-04 next to SPX; the share of high/low states that came before a 10% SPX drawdown; the day-t move on spike days (volume follows price); call-led vs put-led average paths −5..+21 sessions with placebo bands; examples kept to aggregates (Cboe rows are personal-use only: derived statistics and charts, never raw rows; the artifact says so). |
| Deliverable | `research/put_call_volume/` (`build_market.sql`, `build_stock.sql`, `report.py`, `strategies.py`, small result CSVs of aggregates only, README with "Rerun" and the variant log), a `docs/RESEARCH.md` row and section, a DATA_GAPS/DEBUGGING note on the Cboe volume scale, then the claude.ai artifact (derived charts only, Cboe personal-use notice). Heavy steps under `systemd-run --user --scope --slice=stocklake-cap.slice ... DUCKDB_MEMORY_LIMIT=2GB`, one at a time; `research/_lake.py` `connect()` read-only; no lake writes, no commits. |

## Amendments (dated; none changes a bar, a window or a signal definition)

- 2026-12-08, before any stock-level return was computed: the "premium-dollar spike" split is the subset of
  contract-defined spikes whose spike-side premium (Σ volume × vwap × 100) is also ≥ 3× its 20-session base and
  ≥ $1M, not a separate event set with its own placebos (one placebo design for all cells).
- 2026-12-08: "beyond the shuffled-label p95" for a single-side cell (call-led or put-led) = labels permuted within
  date across all spikes, 1,000 draws; the side's mean placebo-adjusted return minus the all-spike mean must exceed
  the p95 of that statistic's absolute value under the shuffle. For the call − put spread: the p95 of |call − put|.
  Split cells have no TRAIN label-shuffle bar; on HOLDOUT they are judged against the matched-move placebo.
- 2026-12-08: the descriptive drawdown story uses P(SPX closes ≥ 10% below the t+1 close within the next 63
  sessions) after a state day vs all days.
- Implementation only: the option_bars_clean aggregate runs in monthly chunks (the read-only connection's temp
  space cap is ~7 GB and one pass overflowed it).

## Variant log

1. A TRAIN run 0 crashed before any output (scipy not installed; replaced by math.erfc). No numbers produced.
2. A TRAIN screen (run 1): 80 cells (64 state + 16 slope). Largest |t| (smaller of HAC and bootstrap) 2.30
   (SPX r1 low, 5 sessions, t −2.30; corrected post-review: the first log named EQUITY r10 high 5 sessions, t 2.29,
   the second largest); no cell reached |t| ≥ 2.5, so **no TRAIN pick**: only the pre-declared primary
   (EQUITY r10 high, 21 sessions; TRAIN +0.74 pp, t 0.94, inside the placebo p95) goes to HOLDOUT, and rule C1c
   does not exist. C1a/C1b fixed as written.
3. A HOLDOUT read once (full run): primary, controls, C1a/C1b, SPY check, descriptive HOLDOUT grid with BH q.
4. B TRAIN screen (run 1, after two build crashes with no numbers: a ';' inside a SQL comment broke the statement
   splitter, then the temp-space overflow fixed by monthly chunks): 9 primary + 48 split + 6 spread cells. Largest
   |t| 2.23 (put-led, pre-earnings, 21 sessions; 241 events); no cell reached |t| ≥ 2.5, so **no TRAIN pick**: only
   the pre-declared primary (call-led − put-led vs matched-move placebo, 5 sessions; TRAIN +0.09 pp, t 0.33, inside
   the label-shuffle p95 0.46 pp) goes to HOLDOUT. Short-dated OTM share medians fixed from TRAIN: calls 0.0275,
   puts 0.0224. C2 forms fixed as written (no sign flip: the TRAIN primary spread is positive, so long call-led /
   short put-led).
5. B HOLDOUT read once (full report run): primary, controls, descriptive grid, C2 baskets.
6. Report rerun once after the HOLDOUT read to add the pre-registered BH q-values to the stock grid (code change
   only: same seeds, identical effects and t-stats; no definition changed).

## Post-review amendments (2026-12-08)

An independent review of the finished study. Pre-registration stands: no new picks, bars unchanged; every new read
below is descriptive robustness (scripts `robust_market.py`, `robust_stock.py`, `stock.py build2` /
`stock_build2.sql`). Old → new where a reported number changes.

1. **Matched-move placebo was unbalanced.** Day-t abnormal move, events vs original matched placebo: call-led
   +2.28% / +2.25% vs +1.18% / +1.34% (TRAIN / HOLDOUT), put-led −1.40% / −1.00% vs −0.63% / −0.43%; the original
   matching (open-ended quintiles, 5 per event) left 282 / 401 call-led and 127 / 106 put-led events without a match,
   the largest movers. Added: (a) nearest-move matching (5 non-spike days of the same stock and window with the
   closest day-t move), with and without a 1-point caliper; (b) a regression of forward abnormal return on a linear
   spline of the day-t move (9 quantile knots) + call / put / mixed spike dummies + ticker fixed effects, date-clustered
   SEs, on every candidate day of spike stocks; (c) a balance table (`out/robust_stock_balance.csv`). The primary stays
   the original, labelled "partly move-matched": HOLDOUT −0.31 pp (t −1.11). New reads at 5 sessions, HOLDOUT:
   nearest-move −0.26 pp (t −0.99), caliper −0.38 pp (t −1.40), regression call − put −0.26 pp (t −1.03). Same
   verdict: noise.
2. **The raw `close_tr` control was a no-op**: `stock_build.sql` dropped every row with a NULL `return_tr_clean`
   (the suspect-jump days), so clean and raw forward returns were identical. `stock_build2.sql` keeps those rows
   (clean return counts them as 0, raw uses `return_tr`). Spikes on suspect-jump days stay excluded (no clean return
   on t): 388 suspect-jump days with ≥ 10,000 contracts in the event windows, 176 with a prior close ≥ $5, 163 of
   them full spikes. The rebuilt candidate panel has 91 more spikes than the study's (days right after a suspect day
   now have a prior close); the study's event set is unchanged.
3. **Page path chart** redrawn as cumulative paths with the pre-spike days (item 5).
4. **"Contrarian lean is real in direction" reworded.** The HOLDOUT primary is negative in all three VIX terciles,
   day-weighted −0.54 pp. Added a descriptive regression of SPX forward returns on the put/call percentile and the
   VIX percentile for every product × horizon × window (`out/robust_market_regression.csv`).
5. **"Follows the price" reworded to "arrives with the move".** Added the pre-registered −5..+21 path: cumulative
   abnormal return (sum of daily stock − SPY) with 95% intervals clustered by date, events vs random placebo
   (`out/robust_stock_car.csv`). The intraday minute-bar order check was not run (not cheap: minute option bars
   would need a per-contract scan per event); the daily path answers it at daily resolution.
6. **Seam control reworded**: dropping the 252 sessions after each Cboe seam moved the HOLDOUT primary from
   +0.006 pp to −0.32 pp (t −0.52), still noise; the dropped stretch after 2019-10-07 contains the 2020 crash.
7. **Turbulence read** extended to all four products with episode counts and stationary block bootstrap 90%
   intervals (`out/robust_market_drawdown.csv`); the 2025 sell-off read added (`out/robust_market_2025.csv`).
8. **Embargo**: TRAIN forward windows reach into HOLDOUT (up to 63 sessions market, 21 stock). Not material to any
   verdict (no TRAIN pick). Embargoed primaries: market TRAIN +0.74 → +0.77 pp (t 0.94 → 0.89); stock TRAIN spread
   +0.09 → +0.05 pp (t 0.33 → 0.17).
9. **Slope cells** (16 per window): Newey-West t only (no bootstrap, no placebo), excluded from the pick by
   construction (the pick rule needs a placebo bar).
10. Variant log entry 2 corrected (above).
11. The largest HOLDOUT stock cell is t 2.996 (reported as 3.00 before). Close t → close t+1 is not tradable on
    this data: option volume reaches the lake the next morning.
12. C2: names counted on both legs for the long/short form (HOLDOUT 84.1 a week, TRAIN 60.4; the table printed the
    call leg only), weekly turnover 82-94%, entry lag 1-5 sessions after the spike (mean 2.6-2.7).
13. The page counted 127 TRAIN cells (64 market state + 63 stock) against the README's 143; its file now includes
    the 16 market slope cells, so both say 0 of 143.
14. Raw VIX closes removed from the page's weekly file.
15. The open-interest caveat was wrong: `cboe_put_call_daily` carries call_oi / put_oi / oi_pc_ratio from
    2019-10-07. Added a descriptive OI put/call read (`out/robust_market_oi.csv`, 2020-10..2026-11, 8 cells, not
    pre-registered).
16. C1b is described as a drawdown-avoidance rule.
17. Timeline ticks now mark weeks whose highest daily percentile reached 0.90 (week max, not week end); drawdown is
    the week's lowest daily value.
18. Lake snapshot recorded: DuckLake snapshot 69335 (2026-12-07 21:05 UTC). Median spike multiple 4.5-6.1×.

## Data-audit amendments (iteration 2, 2026-12-08)

A read-only data audit found data errors; these are corrections, not new variants. Pre-registration stands (no bar
changed); the two primaries were rerun ONCE on the corrected data (`market_corrected.py`, `stock.py build3` +
`stock_corrected.py`), original and corrected shown side by side. The original data-coverage slot above says the
ETF seam is 2012-06-11; for the data as stored that is wrong (item I2).

- **B1 universe (stocks).** `option_volume_daily.class` comes from the current security master, so firms later
  delisted, acquired or renamed were class `other` for their whole history and dropped. Corrected universe: every
  option ticker of class equity or other that is not an ETF or fund in `security_master` (5,021 tickers vs 3,968).
  Delisting-return compounding now runs on 4-12 events per side and window.
- **B2 censored jumps.** `return_tr_clean` is NULL on every suspect >45% day, so spikes on those days were dropped
  and suspect days inside forward windows counted as 0. Corrected returns use `return_tr` in two versions:
  A keeps every jump; B drops a jump (the event, or every window containing it) only when it is uncorroborated (no
  earnings reaction session within ±1 session and no non-dividend corporate event within ±2 days) AND it has an open
  `unexplained_jump` issue or is a penny day. In the corrected panel 1,847 suspect-jump rows: 349 corroborated,
  1,421 dropped in version B. (8-K items other than earnings were not used: `sec_filing_items` carries no date.)
- **I1 Cboe scope.** Angle A tests Cboe's published venue ratio (Cboe-venue volume). Cross-check on the all-exchange
  OPRA single-stock P/C from `option_volume_daily`, 2024-02..2026-12, descriptive.
- **I2 INDEX seam.** In the stored data the INDEX ETF seam is 2006-11-01 (EQUITY and TOTAL have none). INDEX is used
  from 2006-11-01 with percentiles within that era (descriptive grid); the seam control drops 252 sessions after
  2006-11-01 and 2019-10-07 (it used 2012-06-11). The primary (EQUITY) is unaffected. On the corrected INDEX series
  one TRAIN cell now passes the pick screen (INDEX r1 high, 1 session, t 2.54, beyond its placebo). Read once on
  HOLDOUT as the pick rule would have: +0.04 pp (t 0.45), noise.
- **I3 ex-dividend.** Spikes the session before an ex-dividend date (buy-writes, dividend plays; 15-16% of call-led)
  are excluded from the corrected primary and reported separately; the corrected primary is also shown with them.
- **I4 splits.** Events and placebo days with a split (change in `split_factor`) in [t−20, t] are excluded.
- **I5 source gaps.** Sessions with < 60% of the surrounding median volume (2024-02-02, 2024-03-15) are NULL for every
  ticker; tickers missing on sessions with < 95% of the usual ticker count (2025-09-10) or on 2024-03-18 are NULL;
  early-close sessions are exempt. Bases average the non-NULL sessions and need ≥ 18 of 20.
- **Base floor** a20 ≥ 100 contracts.
- **Market sensitivities** of the primary: r10 as the mean of ln(P/C), the 10-session median, and the mean of the
  daily ratio winsorized at its trailing-252 p99.
- Placebos in the corrected run are rebuilt in Python with the same design (5 random same-stock days; 5 same-stock
  days in the same day-t move quintile, quintiles from the window's events) plus nearest-move; the random draw
  differs from the SQL hash draw of the original run.
- C2 corrected baskets use flat costs (10 and 30 bp one way, both shown): the corrected build does not carry S&P 500
  membership.

Variant log:
7. Iteration 2: `stock.py build3` run twice (the first gap rule flagged early-close half days; exempted before any
   return was read), `market_corrected.py` once, `stock_corrected.py` twice (second run switched the descriptive
   path to version B returns; primaries identical).

## Iteration 3 amendments (second review, 2026-12-08)

Same discipline: no bar changed, no new pick beyond the rule. Old (iteration 2) → new.

1. **Canonical stock version = B** (unconfirmed jumps dropped). Version A's HOLDOUT put-led mean is driven by 30
   put-led spikes on uncorroborated-jump days averaging +73% (likely bad prints / missed reverse splits); A is a
   sensitivity. Headline corrected primary: A ex-div out +0.35 pp (t 1.10) / −0.25 (t −0.58) → B ex-div out
   +0.32 (t 1.06) / −0.31 (t −1.12) (TRAIN / HOLDOUT).
2. **Renamed tickers mapped** to the symbol their prices live under (`security_master.renamed_to`, two hops; 410
   tickers, e.g. SQ → XYZ). Iteration 2 had dropped their pre-rename spikes. Rerun once (`stock.py build3`,
   `stock_corrected.py`). Version B primary TRAIN +0.52 (t 1.84) → +0.32 (t 1.06), HOLDOUT −0.25 (t −0.90) → −0.31
   (t −1.12). Suspect-jump rows 1,847 / 349 corroborated / 1,421 dropped → 1,740 / 327 / 1,333. "Survivor-free"
   wording dropped: 1,046 tickers have no quote type and some are delisted ETFs/ETNs.
3. **Balance, caliper and ticker-FE regression on the corrected data** (`out/corrected_stock_balance.csv`,
   `_caliper.csv`, `_regression.csv`). Version B, 5 sessions, call − put: caliper +0.32 (t 1.08) / −0.21 (t −0.76);
   regression +0.39 (t 1.57) / −0.04 (t −0.15). The reviewer's script (/tmp/pcv_review/corr_bal.py) run on the same
   data reproduces these rows exactly; its numbers in the review message were on the iteration-2 data (before the
   rename mapping).
4. **Screen count made consistent:** 0 of 143 as first run, 1 after the INDEX seam fix. The INDEX pick's HOLDOUT read
   (+0.0362 pp, t 0.452) was not blind: the same value was in the iteration-1 descriptive HOLDOUT grid. **C1c run**
   (pre-registered form: the pick as an entry rule since its TRAIN effect is positive; in the market 1 session after
   an INDEX r1 high day, else T-bills, 5 bp a switch): TRAIN 2007-11..2014 `sharpe_excess` 0.70 vs 0.39; HOLDOUT
   0.07 vs 0.68 (diff −0.62, 90% −1.15..−0.17). Drop.
5. **April 2025 corrected:** the Cboe equity r10 percentile entered its top tenth on 2025-04-08 (day of the low),
   peak 0.92 on 04-16; iteration 1 wrote "first reached the top tenth on 04-16" (that is the peak date). OPRA ratio:
   top tenth on 2025-04-04; its fear days are 29 in 3 episodes, 12 in April 2025, +1.98 pp without April 2025.
6. **Drawdown-odds VIX check:** EQUITY fear excess within VIX terciles TRAIN +0.7 pp, HOLDOUT +7.5 pp (27 low-VIX fear
   days carry it: 51.9% vs 11.2%).
7. **C2 corrected baskets on version B returns:** HOLDOUT long/short −0.51% → −0.14% a week gross (A's put-led jump
   artefacts had inflated the short leg's loss); still negative after costs.
8. Seam wording: 2006-11-01 is also the archive → current CSV switch for EQUITY/TOTAL (volume continuous).
9. Not done (optional): two-way date × ticker clustering.

Variant log:
8. Iteration 3: `stock.py build3` once (rename mapping), `stock_corrected.py` twice (second run: baskets on version B
   returns; primaries identical), `market_corrected.py` once (C1c, OPRA episodes, drawdown-VIX), reviewer script once.
