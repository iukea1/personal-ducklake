# Research studies

The index of studies run on the lake: what was asked, what was found, what was decided and how to rerun it. Each
study's code and full write-up live in `research/<study>/` (the README there is authoritative for its numbers); this
page holds the one-paragraph summary and the shared rules. The procedure (plan slots, report shape) is the
`lake-research` skill.

**Read this when** a question ends in a decision ("should I trade it", "does X predict returns"), before planning a
study: check whether one already answered it and which windows are spent.

**Update this when** you finish a study (add a row and a section, add its folder under `research/`), when a rerun
changes a headline number or decision, or when the tooling below changes (Optlab stats or sweep flags,
`lakekit.reader`).

**Contents:** [How to run a study](#how-to-run-a-study) · [Studies](#studies)

**Visual walkthrough:** every study's question, verdict and charts on one page,
Stock-lake research walkthrough (private until shared).
Its datasets come from `research/walkthrough/export.py` (run each study's `report.py` first; usage in its docstring).
When you add or rerun a study, re-export and update the page.

## How to run a study

1. **Write the question and the decision it feeds first**, plus the selection criterion (metric, constraints,
   tie-break) before any run. Record it in the study README.
2. **Pin the dates.** Fix the train window and a held-out test window that no earlier study has used; run the chosen
   rule on the holdout once. Note the lake snapshot (Optlab prints it; `run --json` has `lake_snapshot`). There is no
   snapshot pin: a prod refresh mid-study can move results, so rerun the baseline at the end and compare.
3. **Count every variant you tried** against a window (configs, grid cells, reruns after a fix) and report the count.
   Nothing records it for you.
4. **Optlab (strategy backtests):** `cd backtest && uv run python -m optlab.cli ...` (`backtest/CLAUDE.md`,
   `backtest/docs/CLI.md`).
   - Rank on `sharpe_excess` (QuantStats Sharpe net of the mean 1M T-bill) and look at `options_pnl` (Σ trade P&L
     after fees and slippage, no cash interest). `sharpe` is rf = 0: a book that sits mostly in T-bills shows a high
     rf = 0 Sharpe with no option edge (see the short-put study).
   - Product grids: `sweep cfg.json --grid PATH=V1,V2 --target sharpe_excess --constraint "max_drawdown > -0.15"`;
     out of sample: `sweep ... --walk-forward "TS:TE,ES:EE" [--wf-test-grid]`. Sweep picks the best train cell
     itself, with no tie-break rule.
   - Named, non-grid variants (one change each, linked fields, per-run windows):
     `research/short_put_robustness/harness.py SPEC.json OUT.jsonl` runs `run --json` per variant and writes one JSON
     line each. Copy it into a new study folder.
   - Price in costs: set `slippage_pct` (the short-put study used 2% per fill on top of the 1% fee; `optlab.cli
     calibrate` is low-confidence for SPY). Compare `trigger: close` against `intraday` (intraday flatters TP/SL).
   - A run that opens no position prints `WARNING: no position was opened` with the blocking rule; check it.
   - Equalize risk before comparing cells: with a fixed `max_contracts`, low-delta / short-DTE cells run near-zero
     vol and win any Sharpe ranking. Sweep has no risk-normalized sizing yet.
   - Keep study runs out of the web app: `run --save` writes to the shared `results/webapp/` store.
5. **Lake SQL (event studies, screens):** read-only through `lakekit.reader.open` (`research/_lake.py`:
   `connect()` / `show()`). Build in TEMP tables, aggregate in SQL, return few rows. Prefer the silver/gold views
   (`prices_adjusted`, `sessions`, `security_master`); read a bronze table only for fields no view carries, and say so.
   - Point in time: date events by when the market could know (filing date, not trade date), enter after that
     session, use only data filed before the event (e.g. `shares_outstanding.filed_date < event_date`).
   - Survivorship: take symbols point in time (`issuer_links`, `insider_activity.ticker`) and compound
     `delisting_returns` for names that stop trading.
   - Controls: a same-stock random-date placebo through the same filters, not zero. Cluster t-stats by event month and
     year (overlapping windows inflate month-clustered t).
   - Use `prices_adjusted.return_tr_clean` (suspect >45% jumps set to 0) and check the raw `close_tr` variant agrees.
6. **Make it rerunnable before you report:** code under `research/<study>/` with relative paths, read-only lake
   access, dates as literals or flags, a README with "Rerun", and a row below. Never commit lake data or `.env` values;
   small configs are fine.

## Studies

| Study | Date | Question | Result | Decision | Folder |
|---|---|---|---|---|---|
| Insider cluster buys | 2026-12-05 | Do insider cluster / large purchases predict tradable abnormal returns at the lake's latency? | No: cluster − placebo +1.6 pp at 3 m (t 1.5), +0.2 pp at 6 m (t 0.2); the move is a +1.0% overnight gap after the filing date | Keep the quarterly `insider_bulk` cadence; no weekly refresh for signal use | [research/insider_clusters/](../research/insider_clusters/README.md) |
| SPY/SPX short put robustness | 2026-12-05 | Does any filter make the best saved short put robustly better, net of the T-bill? | No: half of B0's return is T-bill interest; the pre-committed pick fell from Sharpe (rf) 1.94 train to −0.03 test; B&H 0.45 | Don't promote a short-put rule; Optlab now reports `sharpe_excess` / `options_pnl` (PR #71) | [research/short_put_robustness/](../research/short_put_robustness/README.md) |
| IV filters for the premium screener | 2026-12-05 | Do 30Δ/30 DTE short options on S&P 500 names pay more per premium when IV is rich (iv30, IV rank/percentile, IV/RV20)? | No: HOLDOUT top − bottom tercile capture, pick `iv30` puts +10.9 pp (t 0.55), calls −56.7 pp (t −1.29); TRAIN-only put/call split on `iv_pct_252` did not hold (t 0.31 / −0.36); placebo splits as large | Drop: keep the screener's yield ordering; IV rank columns stay informational | [research/premium_iv_filters/](../research/premium_iv_filters/README.md) |
| Earnings inside a short option's life | 2026-12-05 | Should the screener drop or prefer expirations that span earnings? | Not decided by this data: within-ticker in-life − other capture, calls −20.3 pp (t −0.88) HOLDOUT, −26.7 pp (t −2.62) TRAIN; puts +11.7 pp (t 0.43); placebo up to 22 pp. Report-night straddles: implied 5.7% vs realized 3.8–4.0%, but −12/−23 bp after 3% per fill | Flag only (status quo); recheck the call side on data from 2026-12-04 | [research/earnings_in_life/](../research/earnings_in_life/README.md) |
| `suspect_jump` rule audit | 2026-12-05 | How often does zeroing >45% days drop real moves, and does a volume test separate them? | Real moves ≈ half of labelable flagged days (HOLDOUT 1,549 real vs 1,706 splits/bad prints), but every volume rule keeping most real moves also keeps 39–47% of the errors (bar ≤ 2%) | Tighten: keep zeroing; list real-looking days (stable SEC share counts, no revert) for opt-in | [research/jump_rule_audit/](../research/jump_rule_audit/README.md) |
| Ex-dividend assignment risk | 2026-12-05 | How often are screener covered calls exercisable for the dividend (ITM, extrinsic < dividend, day before ex)? | 0.30Δ/30 DTE: 7.2% of ex-date-in-life calls (non-S&P HOLDOUT), 8.9% (S&P TRAIN); cost 95% / 52% of premium; 4.2% / 5.3% without stale prints; drag < 1% of all premium | Act at the margin: add `ex_div_in_life` + an at-risk check to the screener (matters for MSFT, SPY) | [research/exdiv_assignment/](../research/exdiv_assignment/README.md) |
| SPX short-put income ($1M PM) | 2026-12-05 | Can ~45 DTE SPX puts (4-32Δ, VIX-step margin target ≤ 35%) net $10-15k a month on $1M, and how likely? | No: HOLDOUT 2013-23 (model) mean net $3.1-5.9k/month, P(month ≥ $10k) 20-44%, worst month −$340k to −$427k (2020-03), max DD −$394k to −$534k; real prices 2024-26 $4.6-9.2k. Gross premium $16-31k/month | Unlikely at every delta and both schedules: don't plan on $10k/month net from this rule at $1M | [research/spx_put_income/](../research/spx_put_income/README.md) |
| SPX put defense rules (real prices) | 2026-12-06 | Which profit-take, stop, entry filter, spread, martingale or roll rule gives the most $ a month for the $1M SPX put rule? | Pick (pre-registered): martingale 16Δ, TRAIN $6.7k → HOLDOUT $6.5k/month (base $5.0k; base at martingale's 35% cap $5.4k), P(≥ $10k) 29%; SPX direct $4.3k vs base $6.8k. Stops/filters cut DD but lose income; user roll rule $6.9-8.6k HOLDOUT. Model stress: martingale −$677k DD + margin call in 2008; roll family −$530k to −$750k, P(lose half) 6.7-7.7%. A comparison of rules: absolute $ rest on a −15% PM proxy and close fills | No rule makes $10k/month likely; martingale and rolling add size and tail, not edge; paper-trade only | [research/spx_put_defense/](../research/spx_put_defense/README.md) |
| SPX put income on real quotes | 2026-12-07 | On real SPX bid/ask 2010-2023 (Optlab), how likely is $10-15k/month net from the $1M PM put rule, and which defensive rule pays most? | Unlikely: pick 16Δ no-TP TRAIN $7.7k → HOLDOUT 2018-23 $7.1k/month (median $11.3k), P(≥ $10k) 58%, T12 ≥ $10k 31%, March 2020 −$382k, max DD −$459k; base 16Δ $5.5k; only roll + 2× stop kept DD < $200k ($6.8k). Exchange-minimum margin lifts means to $10-23k with −$840-925k DD. Real income beat round 1's model by ~$3k/month | Don't plan on $10k/month at $1M; the target needs margin leverage that a March-2020 month nearly wipes out | [research/spx_put_real_quotes/](../research/spx_put_real_quotes/README.md) |
| SPX put income: likelihood (synthesis) | 2026-12-06 | Over a month, 1, 3 and 5 years, how likely is $10-15k/month net from the $1M PM SPX put rule (4-32Δ, VIX steps, 35% cap)? | Unlikely: 184 real-price months (SPX bid/ask 2010-23 + SPY×10 2024-26), mean $4.7-5.5k (90% CI ~$1-8k); P(month ≥ $10k) 26-46%, P(12-month avg ≥ $10k) 14-21%, P(5-year avg ≥ $10k) 3-6% (best rules no-TP / roll: 20%); P(≥ $250k drawdown in 5 years) 26-31%. $10k mean needs ~$1.8-2.1M | Fails the bar (5-year P ≥ 70%) everywhere: plan on ~$5-6k/month per $1M, or ~$1.8M+ for $10k | [research/spx_put_likelihood/](../research/spx_put_likelihood/README.md) |
| SPX regime signals at entry | 2026-12-06 | Do SPX 30-day put skew, VIX/VIX3M or the VIX percentile at entry predict the 45-DTE 16Δ short put's P&L (% of premium) on real bid/ask? | No: every feature noise at the 21-DTE exit. HOLDOUT top − bottom tercile: skew pct −17 pp (t −0.29), put/ATM −33 (t −0.55), VIX/VIX3M −14 (t −0.29), backwardation −4 (t −0.09), VIX pct −53 (t −1.13, TRAIN +26); placebo p95 72-86 pp. Unconditional mean 3.7%, median 78%, worst 5% −300% | No `validated` regime line on the daily brief: keep them informational | [research/spx_regime_signals/](../research/spx_regime_signals/README.md) |
| Insider buys by role and plan | 2026-12-06 | Do non-10b5-1 officer/director buys beat a same-stock placebo at 1/3/6 months? | Weak: HOLDOUT +1.4 pp vs placebo at 3 m (t 1.9), TRAIN +0.98 pp (t 1.4); buys trail SPY; +0.95% overnight gap | Paper only, not `validated`: the lake gets Form 4s from SEC's quarterly data set, a median 53 days after filing | [research/insider_roles/](../research/insider_roles/README.md) |
| Post-earnings drift (SEC 8-K) | 2026-12-06 | Does a stock keep drifting with its 8-K reaction-day return over 20/60 sessions? | Weak: HOLDOUT Q5 − Q1 +0.9 pp at 60 sessions (t 2.0), − placebo +1.0 pp (t 1.9); TRAIN +0.5 pp (t 0.8) | Paper only: no `validated` flag; short leg carries it, gone in 2025-26 | [research/earnings_drift_sec/](../research/earnings_drift_sec/README.md) |
| AI-infrastructure credit | 2026-12-06 | Which fast-growing AI-infrastructure names carry material default risk, and do their options price it? | Yes, options track it: Spearman ρ 0.457 (p 0.003, 33 names) between a balance-sheet score (Z'', net debt / EBITDA, coverage) and option fear (put skew, 1-y tail, iv30). `high` flag: CRWV, APLD, CIFR, CORZ, GLXY, HUT, IREN, WULF, TLN (NBIS on a stale filing); CRWV Merton PD 19.7%, debt $8.0B → $47.5B in 21 months. Under-priced by options: TLN | Guardrail: no short puts (or capped) on `high` names, smaller size on `elevated`; build an issuer credit gold table (TLN shows options alone miss credit). Snapshot only: no defaults in the data, no predictive test | `research/ai_infra_credit/` |
| Bond stress and AI stocks | 2026-12-06 | How do HY credit stress (HYG vs duration-matched IEF) and 10-year rate shocks move 36 AI-infrastructure names, are levered names hit harder, and does credit stress predict the next month? | AI falls hard on credit-stress weeks (2023-26 top-5% weeks: all AI −11.4% vs SPY −6.1%, levered −14.1%) but about as its market beta (2.3) predicts: credit beta beyond the market +0.74 (t +1.4); levered minus cash-rich −1.02 (p 0.076); no prediction: 4-week AI − SPY after stress −0.17 pts TRAIN, +1.20 HOLDOUT (t +0.39) | Drop the bond-stress guard rail; size levered AI names for their market beta (2.5-3.5); REITs are the rate-sensitive group (−0.6% per +10 bp) | `research/bond_stress_ai/` |
| Naked put vs put credit spread | 2026-12-06 | Is undefined risk (naked 16Δ SPX put) less risky than defined risk (put credit spread, 10/5/2Δ wing), on real bid/ask 2010-2023, under equal contracts, equal PM / Reg-T buying power or an equal max-loss budget? | Depends on sizing. Equal contracts: spreads have smaller drawdowns (2018-23 max DD −$79k to −$259k vs −$349k) but naked earns more per $ of drawdown in both eras. Equal PM buying power buys 1.3-2.7× more spreads: naked has the smallest 5% tail month in both eras and the smallest 2010-17 drawdown (−$166k vs −$171k to −$537k), and spreads lost more in every ordinary selloff, less only in March 2020 (−$188k to −$223k vs −$234k). 10Δ wings lost money in 2010-17 (bid/ask 60-72% of premium) | Don't switch to spreads as a risk step while sizing by PM buying power; cut size instead. For a defined loss use a ~2Δ wing at no more contracts than the naked book; never narrow wings. Under Reg-T wide spreads halved the 2018-23 drawdown | [research/undefined_vs_defined_risk/](../research/undefined_vs_defined_risk/README.md) |
| Holdings option screener | 2026-12-05 | Covered-call / short-put candidates on the holdings, daily | Shipped as gold table `holdings_option_candidates` (PR #70) | Product feature, not a study: docs in ETL.md §7.7, DEBUGGING.md §23a | `notebooks/holdings_screener.py` |
| SPX put paycheck (round 6) | 2026-12-07 | Can a fixed $10k monthly withdrawal from the 45-DTE SPX put book survive 5 and 10 years, at what account size, and does it beat the S&P 500, T-bills or 60/40 with the same withdrawals? | No: base16 fails the pre-set bars at every account $1.0-3.0M (10 years at $2.0M: 87% pay every check and end ≥ 75%, but 47% fall ≥ 40% along the way; bar ≤ 10%). S&P 500 at $2.0M: 97% / 19%; 60/40 passes at $2.0M. rollstop16 passes at $2.0M (not promoted: no selection planned) | Don't publish or plan a $10k put paycheck; a 60/40 or index portfolio paid the same check with smaller falls. rollstop16 is a lead for a forward test only | [research/spx_put_paycheck/](../research/spx_put_paycheck/README.md) |
| SPY + SPX put overlay | 2026-12-07 | Does selling 16Δ ~45 DTE SPX puts with up to 35% of equity in margin, rolled at 21 DTE, on top of a fully invested $1M SPY portfolio-margin account beat SPY alone on risk-adjusted return? | **Drop** (both roll arms): stitched 2016-2026 `sharpe_excess` 0.65 (always roll) / 0.60 (roll losers) vs SPY 0.72; max DD −83.5% / −85.4% vs −33.8%; 2-3 margin calls in March 2020; P(10-year DD ≥ 40%) 87% / 95% vs 10% | Don't overlay puts at this size on a fully invested account: the puts lose in the same weeks as the stock. Any smaller-size version is a new pre-registered study | [research/spy_spx_put_overlay/](../research/spy_spx_put_overlay/README.md) |
| Famous portfolios vs the S&P 500 | 2026-12-07 | Did any famous asset mix, factor ETF or stock screen (24 Optlab presets, yearly rebalance) beat SPY on a risk-adjusted basis in 2017-2026? | No: none beat SPY (no 90% bootstrap interval of the `sharpe_excess` difference above 0); 8 trailed (60/40, three-fund, Swensen, Larry, Coffeehouse, Talmud, IJS, Piotroski) but none survives the 24-way family-wise check; 16 indistinguishable. SPY 0.71, CAGR 14.5%, max DD −33.8%; best point estimates VUG 0.72, Buffett 90/10 0.71 | Present the presets as "trailed / indistinguishable from the S&P 500 in 2017-2026" with the one-decade caveat; none is recommended; higher-CAGR ones (VUG, momentum) are forward-test candidates at most | [research/famous_portfolios/](../research/famous_portfolios/README.md) |
| Put/call volume → direction | 2026-12-08 | Does heavy put or call volume (Cboe market put/call ratios; single-stock option-volume spikes) predict SPX or stock direction, and can a timing rule or weekly basket trade it? | No: Cboe equity put/call "fear" (10-day mean ≥ trailing-year p90) → SPX +21 sessions: TRAIN 2003-14 +0.74 pp (t 0.94), HOLDOUT 2015-26 +0.006 pp (t 0.01); 0 of 143 TRAIN cells passed |t| ≥ 2.5 (1 after the INDEX seam fix, noise on HOLDOUT). Contrarian lean gone after VIX. Timing exits trailed B&H (`sharpe_excess` 0.58 / 0.67 / 0.07 vs 0.68). Stock spikes on corrected data: call-led − put-led at 5 sessions TRAIN +0.32 pp (t 1.06), HOLDOUT −0.31 pp (t −1.12); caliper and ticker-FE regression agree; spikes arrive with the move (call-led +1.8% in the 5 sessions before, +2.5% on the day). Weekly spike baskets lost 0.1-1.3% a week net | Unusual option volume stays context ("activity, not direction"); no put/call signal; drop all strategies | [research/put_call_volume/](../research/put_call_volume/README.md) |
| Covered calls vs holding | 2026-12-08 | Did a rolling 0.30Δ / ~30 DTE covered call on dividend stocks beat holding the same stock with dividends (total return, sharpe_excess), 2024-02..2026-11? | No: CC beat hold for 47% of non-S&P stocks (HOLDOUT, median −0.6 pp/yr: "matched") and 39% of S&P 500 stocks (TRAIN, −1.7 pp/yr: "trailed"); per call CC ahead 75% but mean −0.40 pp (t −2.13), losses from > 10% up-moves (−8.4 pp); vol 28.5% → 21.5%, sharpe_excess better for 50% | Blog: "never beat, smoother ride"; build a "vs just holding" line on covered-call trade chains. 0.15Δ / 45 DTE cells closer to hold (lead only) | [research/covered_call_vs_hold/](../research/covered_call_vs_hold/README.md) |

### Insider cluster buys

- **Data:** `insider_activity` (code P, acquired, not duplicate; 339,922 lines 2015-09..2026-09), `sec_filings`
  (filing date per accession), `sec_entities` (owner names), `prices_adjusted`, `sessions`, `shares_outstanding`,
  `delisting_returns`.
- **Method:** events dated by filing date; cluster = 3+ person owners filing purchases within 30 days, large = one
  person's $250k+ filing, each once per 90 days per issuer; entry at the close of the session after the filing date;
  21/63/126-session total returns minus SPY; tradable = $5+ close, $1M+ 20-day dollar volume; placebo = 5 random
  sessions per event in the same stocks.
- **Result:** tradable clusters (n ≈ 3,300) trail SPY like their placebo (6 m: −2.9% vs −3.1%). The information is
  priced in one session: overnight gap +1.03% clusters, +1.43% large buys, 0.01% placebo. The lake gets them from SEC's
  quarterly Form 345 data set (quarter end + 10 days): a median 49 days after filing for tradable clusters.
- **Caveats:** no officer/director role or 10b5-1 flag in the lake (name-based person proxy); day-level timing only;
  SPY/IWM benchmarks, no factor model; overlapping windows.
- **Rerun:** `.venv/bin/python research/insider_clusters/report.py [--headline]` (~15-20 s, read-only). Reproduced
  2026-12-05 table for table.

### Insider buys by role and plan

- **Data:** `insider_activity_roles` (code P buys 2015-09..2026-09, 98% with a role; 10b5-1 box from 2023-04),
  `sec_filings`, `prices_adjusted`, `sessions`, `delisting_returns`.
- **Method:** `insider_clusters` machinery; one event per (issuer, kind) per 30 days; 8 kinds (primary: officer or
  director, not 10b5-1; CEO/CFO, other officer, director, 10% owner, plan, non-plan 2023+, $250k+); issuer-hash split
  (md5 0-7 TRAIN, 8-f HOLDOUT, both 2016-2026); 3 same-stock same-era placebo dates per event.
- **Result:** primary 3 m diff HOLDOUT +1.40 pp (t 1.90), TRAIN +0.98 pp (t 1.37): below the `validated` bar
  (+1.5 pp, t 2). Bought stocks still trail SPY (−0.3%); placebo trails more. Gap +0.95% overnight. No cut reached t 3.
- **Caveats:** Form 4 reaches the lake with SEC's quarterly data set, a median 53 days after filing; plan cut thin (174 events); SPY benchmark only.
- **Rerun:** `.venv/bin/python research/insider_roles/report.py [--headline|--train-only]` (~20 s, read-only).
  Reproduced 2026-12-06 from a clean shell; rerun 2026-12-08 after the silver prices fix (cells moved ≤ 0.12 pp).

### Post-earnings drift (SEC 8-K)

- **Data:** `earnings_releases_sec` (8-K Item 2.02, `reaction_session`, point-in-time `symbol`, delisted names),
  `prices_adjusted`, `sessions`, `delisting_returns`; 148,671 releases 2016-02..2026-09.
- **Method:** surprise proxy = reaction-session return − SPY (no consensus data); quintiles on prior-3-month
  breakpoints; $5+, $1M/day; enter at the close after the reaction session; TRAIN 2016-2020, HOLDOUT 2021-2026
  (no prices before 2016); placebo of non-earnings days; month/year-clustered t; calendar-time portfolio.
- **Result:** HOLDOUT L/S +0.91 pp at 60 sessions (t 2.03), − placebo +1.04 pp (t 1.90), calendar t 1.83; TRAIN
  +0.48 pp (t 0.77). The short leg (Q1 −3.1% vs SPY) carries it; L/S ≤ 0 in 2025-2026.
- **Caveats:** 11 years, no 2008; SPY benchmark (both legs trail SPY); borrow and ~40 bp L/S costs not netted.
- **Rerun:** `.venv/bin/python research/earnings_drift_sec/report.py [--headline|--train-only]` (~15 s, read-only).
  Reproduced 2026-12-06 from a clean shell.

### SPY/SPX short put robustness

- **Data:** Optlab over SPY/QQQ option bars (2024-02..2026-12), SPX (from 2026-01-30), 1M T-bill, VIX term structure.
- **Method:** B0 = best saved SPY 30Δ/45 DTE short put; TRAIN 2024-02-01..2025-12-31, TEST 2026-01-02..2026-12-03.
  21 one-change variants, 4 combinations, a 64-cell delta × DTE × filter grid with 2% slippage, all on TRAIN (89
  configs); the criterion (best Sharpe (rf), ≥ 30 trades, max DD better than −15%, fewer filters on ties) was fixed
  before the grid; the pick ran on TEST once.
- **Result:** no filter beat B0 robustly (best single change: close at 21 DTE, 1.48 vs 1.13 train). The pick
  (10Δ/7 DTE) was a near-cash spike: test Sharpe (rf) −0.03, options P&L −$128. Cost-matched B0 on test −0.06; SPY
  buy & hold 0.45.
- **Caveats:** under 3 years of option data, one sharp drawdown in TRAIN; fills on daily prints, not quotes; B0
  itself was tuned on the same data; the TEST window is now spent.
- **Rerun:** `research/short_put_robustness/harness.py configs/spec_*.json OUT.jsonl` (needs `backtest/.env`; from a
  worktree pass `--backtest <main checkout>/backtest`). B0 train reproduced to the cent on 2026-12-05.

### IV filters for the premium screener

- **Data:** `option_greeks_daily` (contract pick, premium), `iv_rank_daily`, `prices_adjusted` (rv20, expiry close),
  `sp500_membership` (point-in-time universe), `split_events`, `earnings_latest`; 2024-02..2026-12.
- **Method:** weekly entries; per S&P 500 member the screener's pick (expiration nearest 30 DTE, |delta| nearest
  0.30), sold at 0.97 x bar close - $0.65/contract, held to expiry. Capture = net P&L / premium. TRAIN 2024-02-05..
  2024-11-22 + 2026-02-02..2026-10-26 (the spent short-put window serves as TRAIN only); HOLDOUT 2025-01-06..2025-11-21.
  Tercile cutpoints from TRAIN; the pick (largest min t over puts and calls) and one kind-specific rule added after
  TRAIN ran on HOLDOUT once. 12 TRAIN cells. Controls: unfiltered rule, same-stock random-week placebo, within-week
  demeaning, earnings-free trades.
- **Result:** no feature helped both kinds on TRAIN (pick `iv30`: −2.6 / −5.8 pp); HOLDOUT `iv30` +10.9 pp puts (t
  0.55), −56.7 pp calls (t −1.29); `iv_pct_252` puts-high / calls-low split +29.3 / −27.6 pp on TRAIN (t 1.95 / −2.04)
  fell to +7.8 / −16.0 pp (t 0.31 / −0.36). Placebo splits reached −46 pp. Unfiltered capture: puts +6.2% HOLDOUT /
  +10.1% TRAIN, calls −8.6% / −15.9% (no t above 1.8); medians ~96.5%.
- **Caveats:** 11 HOLDOUT months, heavy tails, bar-close fills, hold to expiry only, no early assignment.
- **Rerun:** `.venv/bin/python research/premium_iv_filters/report.py [--headline|--train-only]` (~40 s, read-only).
  Reproduced 2026-12-05 table for table.

### Earnings inside a short option's life

- **Data:** the IV-filter study's trade harness, plus `earnings_latest` (Yahoo reaction sessions) and the report-night
  ATM straddles in `option_greeks_daily`.
- **Method:** same trades and windows; `in_life` = a reaction session in (entry, expiration]; within-ticker
  in-life − other capture, month-clustered t; placebo = fake reports 32 sessions later among report-free trades;
  mechanism = short ATM straddle from the last close before the report to the reaction close. 6 TRAIN cells.
- **Result:** calls −20.3 pp (t −0.88) HOLDOUT, −26.7 pp (t −2.62) TRAIN; puts +11.7 pp (t 0.43) / +2.7 pp (t 0.20);
  placebo −22.4 pp (puts, HOLDOUT). Report-night implied moves exceed realized by ~15-19% (gross +17 / +27 bp of
  spot), net of 3% per fill −23 bp (t −2.97) TRAIN, −12 bp (t −0.64) HOLDOUT.
- **Caveats:** Yahoo's realized earnings dates (mild look-ahead), survivorship of Yahoo coverage, same data limits.
- **Rerun:** `.venv/bin/python research/earnings_in_life/report.py [--headline]` (~40 s, read-only). Reproduced
  2026-12-05 table for table.

### `suspect_jump` rule audit

- **Data:** every `prices_adjusted` day with `suspect_jump` (30,912 days, 5,156 symbols, 2016-01..2026-12),
  neighbouring raw bars, `shares_outstanding` cover-page counts (`dei`, as reported).
- **Method:** truth labels from data the rules don't use (share counts bracketing the day, next-day revert): REAL,
  SPLIT, BAD, ADJ, GAP, UNKNOWN. Five same-day rules (zero all; keep if volume >= 3x or 5x the 20-day median; with a
  $5 floor; with a raw-move floor). Pick on a symbol-hash TRAIN half: best recall with leak <= 2%; HOLDOUT half once.
- **Result:** no volume rule meets the leak bar (HOLDOUT: vr >= 3 keeps 95.9% of real days and 46.5% of errors; with
  a $5 floor 29.7% / 4.6%), so the pick is today's rule. Unrecorded splits have volume spikes like real moves. 77% of
  flagged days can't be labeled; R0 zeroes 1,127 real days on closes >= $5.
- **Caveats:** cover-page counts lag and miss spin-offs and offerings; BAD mixes bad prints with real round trips.
- **Rerun:** `.venv/bin/python research/jump_rule_audit/report.py [--headline]` (~10 s, read-only). Reproduced
  2026-12-05 table for table.

### Ex-dividend early-assignment risk on screener covered calls

- **Data:** `option_greeks_daily` calls, `dividends_clean` (as paid), `prices_adjusted`, `sp500_membership`.
- **Method:** the screener's call picks (0.30/0.15 delta x 30/45 DTE) on weekly entries 2024-02..2026-10; at risk =
  ITM with extrinsic < dividend on the session before the first ex-date in life; cost = dividend - extrinsic. TRAIN =
  S&P 500 members; HOLDOUT = non-members, a universe no study used (the 2025-01-06..2025-11-21 S&P 500 window of the
  IV-filter study is spent for screener-trade questions).
- **Result:** primary cell 7.17% at risk HOLDOUT (cost 95% of premium), 8.87% TRAIN (52%); both clear the act bars
  (>= 5%, >= 10%), but 4.2% / 5.3% once calls priced below intrinsic (stale) are excluded. Risk climbs with the
  payment: 1-4% under 0.25% of spot, 15-16% at >= 1%. Holdings: MSFT 8.9%, SPY 8.0%, the rest <= 1.4%.
- **Caveats:** a rational-exercise proxy (no assignment data); last-trade call prices; option-income ETFs in HOLDOUT.
- **Rerun:** `.venv/bin/python research/exdiv_assignment/report.py [--headline]` (~40 s, read-only). Reproduced
  2026-12-05 table for table.

### SPX short-put income on a $1M portfolio-margin account

- **Data:** SPX and VIX closes 2000-2026 (`market_regime_daily`), `rates_daily`, SPY `dividends_clean`; real option
  closes, IV and delta from `option_greeks_daily` (SPY 2024-02..2026-12, SPX 45-DTE puts from 2026-03-02).
- **Method:** the user's fixed rule (weekly ~45 DTE entries; 4-32Δ cells; 50% take profit or close at 21 DTE; PM
  requirement = loss on a 15% fall at today's IV; VIX-step target S1 20/25/30/35% or S2 10/15/20/25% of equity,
  35% cap; slippage max(2%, $0.05) + 1% fee per fill; realized profit above $1M withdrawn monthly). Engine B: BS with
  IV = VIX × a skew model fitted on SPY 2024-25; TRAIN 2000-2012, HOLDOUT 2013-2023, each from a fresh $1M.
  Engine A: real prices on the 2024-26 overlap (SPY × 10, SPX), checked trade by trade against Optlab. 49
  configurations plus 28 validation runs.
- **Result:** no cell passes the bars (likely = P(month ≥ X) ≥ 70%, T12 ≥ X in ≥ 80%, no margin call, DD better
  than −$200k). HOLDOUT S1 mean net $3.1-5.9k a month (pooled 2000-2026: $3.2-6.1k), P(≥ $10k) 20-44%, P(≥ $15k)
  12-22%; peak margin 40-97% of equity in 2020-03. Model vs real on the overlap: mean net gap $1.0-1.2k a month,
  monthly correlation 0.87-0.92. The Cboe −8% PM minimum lifts the median month to $8-21k, with max DD −86% to
  −99% of the account (worst month 2020-03).
- **Caveats:** the likelihood rests on the model (engine A has no crash); one PM scenario at the close, so margin
  calls are a lower bound; fills at daily closes; integer SPX contracts.
- **Rerun:** `.venv/bin/python research/spx_put_income/sim.py all` then `sim.py report` (~40 s, read-only; skew fit
  `calibrate.py`). Reproduced byte for byte from a clean shell on 2026-12-05.

### SPX put defense and money-management rules (real option prices)

- **Data:** SPY puts from 2024-02-01 (the lake's first option bar) as SPX-equivalent units (10 SPY contracts), SPX
  direct from 2026-03-02; `option_greeks_daily` closes/IV/delta, `option_bars_clean` volume and high/low,
  `market_regime_daily` VIX/VIX3M. The model (round 1's engine B) only in a labeled stress appendix.
- **Method:** round 1's S1 rule plus a pre-registered menu at 8/16/32Δ: take profit 25/50/75%/none, roll at 21
  DTE, stops at 1.5/2/3× credit, delta stops 0.40/0.50, drawdown breaker 5/10%, contango and VIX-jump entry filters,
  5Δ/10Δ put spreads, martingale and anti-martingale, best combinations; objective = mean realized $/month with max
  DD better than −$200k and no margin call. TRAIN 2024-02..2025-06, HOLDOUT 2025-07..2026-12 (not clean for the base
  rule: round 1 and the short-put study's TEST saw it). User addition: roll unprofitable puts at 21 DTE to ~45 DTE at
  the same strike (≤ 3 rolls), with realized, cash and economic monthly views. 84 configurations + 12 roll variants
  (incl. `cap35` controls: base sizing at martingale's 35% cap). An independent validation passed reproduction,
  repricing, rolls and no-look-ahead; its fixes are PLAN amendment 4.
- **Result:** pick = martingale 16Δ ($6.7k TRAIN, $6.5k HOLDOUT over 17 full months vs base $5.0k; SPX direct
  $4.3k vs $6.8k). Of its 16Δ gain the looser cap is $0.4-0.5k, the doubling $1.1-1.8k. Stops and filters cut
  drawdowns (2× stop −$50k to −$76k) but earn less. Rolling earned $6.9-8.6k on HOLDOUT. Model stress: martingale
  −$453k in 2008-11, −$677k DD, a margin call (the doubling's: `cap35` had none), P(call) 3.8% over 104 rolling
  years (base 0%); the roll family goes deeper (DD −$530k to −$750k, rolled liability $148-283k at crash month-ends).
- **Caveats:** a relative comparison, not a dollar forecast (−15% PM proxy vs the ~−8% exchange range, slippage on
  last-trade closes, SPY × 10, short windows); 17 months to select on, one real shock; two definitional fixes after
  the first TRAIN pass and four post-validation fixes (cap control, cash view, intrinsic floor, partial month); an
  accidental pass ran the roll rule as a candidate and on HOLDOUT before the restore (disclosed in the README).
- **Rerun:** `for ph in regress train holdout stress roll rollstress; do .venv/bin/python
  research/spx_put_defense/defense.py $ph; done` (~4 min, read-only); `VALIDATE.md` has the assumptions and checks.
  Two clean-shell passes after the fixes were byte-identical (2026-12-06).

### SPX put income on real bid/ask quotes, 2010-2023 (Optlab)

- **Data:** `lake.optionsdx_spx_quotes` (16:00 bid/ask; no 2014, no 2021-01..06), SPX open/close, VIX, rates, via
  Optlab quote mode: sell at the bid, buy at the ask, mark at the mid, AM monthlies settle at the SPX open.
- **Method:** round 1's rule (weekly ~45 DTE puts, TP 50% / 21 DTE, S1 VIX steps under a 35% cap, PM grid −8..+6%
  plus a −15% house point, $1M, $1.25 per contract per fill); 41 TRAIN configurations over 5 deltas and 12 rules (no
  TP, TP 25/75, stops 2×/3×, the user's same-strike roll alone and with a stop, martingale, anti, a 35%-cap control,
  5Δ put spreads, S2); pick = best TRAIN mean with DD better than −$200k and no margin call. TRAIN 2010-17, HOLDOUT
  2018-23 (never used before), run once for the pick plus 11 declared controls; months without quotes excluded.
- **Result:** pick 16Δ no TP: $7.7k → $7.1k a month (P(≥ $10k) 58%, T12 31%, max DD −$459k, 2020-03 −$382k). Base
  16Δ $5.5k; the roll rule $8.9k with −$608k DD; roll + 2× stop the only HOLDOUT DD < $200k ($6.8k). Spread paid per
  fill: 7-10% of mid in 2010-13, 1-1.5% in 2019-23. Real income ran ~$3k/month above round 1's model (corr 0.97).
  With the exchange-minimum grid the means reach $10-23k but DD −$840-925k.
- **Caveats:** one PM proxy at the close (no IV shock); 16:00 snapshot fills without size limits (25% of 2010-17
  entries on zero-volume strikes); SPX open as the AM settlement proxy; gap months carried with stale marks.
- **Rerun:** `research/spx_put_real_quotes/VALIDATE.md` "Reproduce" (≈ 15 min, Optlab, read-only); reproduced from a
  clean shell on 2026-12-07.

### SPX put income: likelihood of $10-15k a month (synthesis of rounds 1-3)

- **Data:** the monthly results of rounds 1-3 only (no lake reads): round 3's real SPX bid/ask base runs 2010-2023
  (150 months), round 1's real SPY×10 runs 2024-02..2026-11 (34), round 1's model 2000-2026 as a long-history check,
  and round 3's 16Δ rule variants.
- **Method:** per delta (4, 8, 16, 25, 32): monthly probabilities, then a stationary block bootstrap (6-month mean
  blocks inside contiguous segments, 10,000 resamples) for 90% intervals, 1/3/5-year average income and 5-year
  month-end drawdowns; account size for a $10k month by linear scaling. Bar fixed before the run: P(5-year average
  ≥ $10k) ≥ 70%.
- **Result:** P(month ≥ $10k) 26% (4-8Δ), 32% (16Δ), 41-46% (25-32Δ); P(year averages ≥ $10k) 14-21%; P(5 years
  average ≥ $10k) 3-6%, 20% for no-TP and the roll rule; middle 5-year outcome $5.4-5.7k a month at every delta;
  P(≥ $250k drawdown within 5 years) 26-31% (42% with the roll). $10k mean needs ~$1.8M (16-32Δ), $15k ~$2.7M.
- **Caveats:** the bootstrap replays 2010-2026's mix of calm and crash months (one March 2020 on real prices, no
  2008); month-end drawdowns understate daily troughs; rounds 1-3's margin and fill caveats carry over.
- **Rerun:** `.venv/bin/python research/spx_put_likelihood/likelihood.py` (~25 s; byte-identical on rerun).

### SPX regime signals at entry vs the 45-DTE 16Δ short put (real bid/ask, 2010-2023)

- **Data:** `lake.optionsdx_spx_quotes` (trades through Optlab quote mode; the 30-day skew by the Market-tab method,
  `optlab.market_volatility`), `lake.market_regime_daily` (VIX, VIX3M).
- **Method:** fixed 1-lot weekly entries, expiry nearest 45 DTE, put nearest 16Δ, sold at the bid; bought back at the
  ask at 21 DTE (pre-registered) or held to expiry (sensitivity); P&L % of premium and max adverse move per trade.
  Features at the entry close: skew and put/ATM percentiles (252 quoted sessions), VIX/VIX3M, backwardation flag, VIX
  percentile; terciles cut on TRAIN. TRAIN entries 2010-17 (313), HOLDOUT 2018-23 (281), round 3's split reused
  (disclosed). Controls: unconditional rule, 2,000-permutation shuffled-feature placebo, month-clustered t. Bars:
  same sign, HOLDOUT |t| ≥ 2, |D| > placebo p95. 10 feature × exit cells, 2 Optlab runs.
- **Result:** no feature passed any bar beyond chance at 21 DTE; the largest HOLDOUT difference (VIX pct T3 − T1,
  −53 pp, t −1.13) reversed its TRAIN sign (+26 pp). High-VIX / steep-skew / flat-term weeks had higher medians and
  win rates but fatter left tails. To expiry: put/ATM "weak" (−108 pp, t −1.00); the rest noise.
- **Caveats:** HOLDOUT means rest on a few crash episodes (Feb 2018, Q4 2018, March 2020, 2022) with overlapping
  trades; 16:00 snapshot fills; SPX open as the AM settlement proxy; 1-lot outcome, not regime sizing.
- **Rerun:** `research/spx_regime_signals/README.md` "Rerun" (≈ 1 min, read-only); reproduced byte for byte from a
  clean shell on 2026-12-06.

### AI-infrastructure credit: default risk vs what the options price

- **Question:** among 36 AI-infrastructure names (neoclouds, miners turned AI hosts, hyperscalers, hardware, power,
  data-center REITs), who carries material default risk, and do their options price it? Feeds a put-selling guardrail
  and whether to build an issuer credit gold table. Snapshot as of 2026-12-03; no TRAIN/HOLDOUT (no rule is chosen).
- **Result:** the option market tracks balance-sheet risk across names (ρ 0.457, permutation p 0.003, bar ρ ≥ 0.4).
  `high` (≥ 2 of Merton PD > 2%, Z'' < 1.1, EBITDA / interest < 2, net debt / EBITDA > 5): CRWV and the miners turned
  hosts APLD, CIFR, CORZ, GLXY, HUT, IREN, WULF, plus TLN. CRWV: debt $47.5B vs $30.5B equity value, $11.0B due in
  12 months vs $4.2B cash, Merton PD 19.7% (iv30 98%), 1-year tail P(stock < ½) 39.5% vs 7.5-12% for MSFT,
  AMZN, GOOGL and META (ORCL 25.3%). TLN is levered (Z'' 0.09, 9.4x net debt / EBITDA) but priced like a low-risk name.
- **Decision:** exclude or cap short puts on `high` names; build the issuer credit gold table.
- **Caveats:** no defaults in the 2024-26 option history, so nothing here is predictive; hand-picked universe; XBRL
  debt tags vary (rule and per-name choice in the README); last-trade option closes; no bond prices, CDS or ratings.
- **Rerun:** `research/ai_infra_credit/README.md` "Rerun" (≈ 30 s, read-only).

### Bond stress and AI stocks

- **Question:** how do bond-market stress weeks (HY bonds lagging duration-matched Treasuries: −(HYG − 0.5 × IEF);
  10-year yield jumps) move the 36 `ai_infra_credit` names beyond the stock market, are the levered (`high`) names hit
  harder, and does 4-week credit stress predict AI minus SPY over the next 4 weeks (TRAIN 2016-22, HOLDOUT 2023-26)?
- **Result:** in the four worst credit-stress weeks of 2023-26 the equal-weight AI basket fell 11.4% vs SPY 6.1%
  (levered 14.1%, miners turned AI hosts 16.0%, hyperscalers 6.6%), about what a weekly market beta of 2.3 implies:
  credit beta beyond the market +0.74 (t +1.4), H1 not shown; levered names' credit beta 1.0 below the cash-rich
  names' (one-sided p 0.076), H2 not shown. Data-center REITs are the rate-sensitive group (−0.6% per +10 bp, t −3.7).
  No prediction: 4-week AI − SPY after stress −0.17 pts TRAIN (t −0.27), +1.20 HOLDOUT (t +0.39).
- **Decision:** drop the bond-stress guard rail for short puts on AI names; size levered AI names for their 2.5-3.5
  weekly market beta.
- **Caveats:** hypothesis signs corrected after Part A was seen (PLAN variant 1; no verdict changes either way); four
  2023-26 stress weeks; HY-minus-Treasury is a proxy (no spread index, CDS or MOVE in the lake); flags are today's,
  applied to all history.
- **Rerun:** `research/bond_stress_ai/README.md` "Rerun" (≈ 10 s, read-only).

### Naked put vs put credit spread (real bid/ask, 2010-2023)

- **Question:** is a naked 45-DTE 16Δ SPX put less risky than a put credit spread with a 10Δ, 5Δ or 2Δ long wing,
  under four sizing rules (2 contracts per entry; 8% of PM buying power; the same under Reg-T; 2% of equity at max
  loss), in 2010-17 and 2018-23? No pick, so the verdict had to hold in both eras.
- **Result:** at equal contracts every spread had a smaller max drawdown and tail month, but lower options P&L per
  dollar of drawdown. At equal PM buying power the spreads took 1.3-2.7× the contracts; the naked put had the smallest
  CVaR 5% month in both eras and the smallest 2010-17 drawdown, and lost less in each ordinary selloff (2010-05:
  −$65k vs −$81k to −$131k). Spreads lost less only in March 2020. Friction (bid/ask + fees ÷ premium) 12% naked vs
  21-72% spreads in 2010-17. Under Reg-T wide spreads halved the 2018-23 drawdown. The 2% max-loss regime was not
  informative (under one naked SPX contract after 2018).
- **Decision:** don't use spreads as a risk-reduction step while sizing by PM buying power; reduce size. A defined loss
  needs a wide wing and a contract count no higher than the naked book's.
- **Caveats:** no 2008 and one true crash; 16:00 quotes only; the PM proxy sets the contract counts; ERA2 was an earlier
  study's HOLDOUT.
- **Rerun:** `research/undefined_vs_defined_risk/README.md` "Rerun" (≈ 15 min, 64 Optlab runs, read-only).

### SPX put paycheck: $10k a month as a fixed withdrawal (round 6)

- **Data:** real SPX bid/ask 2010-2023 (`optionsdx_spx_quotes`, Optlab quote mode, AM monthlies settled on Cboe SET),
  SPY×10 option bars 2024-02..2026-12 (1% fee + 2% slippage), VIX, rates; S&P 500 total return, T-bills and a 60/40
  proxy as controls. Round 1's model engine for a labeled 2007-2009 stress only.
- **Method:** five configurations fixed in advance (base16, notp16, rollstop16, base8, base25) × base PM grid and grid
  + IV shock; daily % returns with premium reinvested; $10k withdrawn on the first session of each month from $1.0-3.0M;
  the real 2010-2026 path plus 10,000 stationary-block-bootstrap paths of daily returns (mean block 63) over 5 and 10
  years; sensitivities: 3%/yr escalator, after-tax (Section 1256, assumed federal rates), slippage 0, a 10% volume cap.
  Bars fixed before the run: P(all checks paid and ending ≥ 75%) ≥ 80% and P(≥ 40% fall) ≤ 10%. No selection, so no
  holdout. 29 Optlab runs (30 budgeted; Optlab refuses a volume cap with the roll rule) and 390 simulations.
- **Result:** base16 never passes: it pays the check from about $2M (10 years: 87% at $2.0M, 95% at $3.0M) but
  P(≥ 40% fall) stays 46-50% at every size from $1.5M up. The real path: $1.0M ran out; $1.5M paid every month, fell
  51.7% and ended at $1.19M. Controls at $2.0M over 10 years: S&P 500 97% / 19%, 60/40 96% / 5% (passes), T-bill 0%.
  rollstop16 passes at $2.0M (89% / 6%), reported not promoted. The IV shock cuts 2010-23 options P&L 11-29% without
  changing a 10-year verdict. SET vs the SPX open moved nothing here (one AM settlement per run).
- **Caveats:** one true crash on real prices (March 2020), no 2008 or 2000-02; the bootstrap reuses it; PM proxy at
  the close; quote-mode fills without size limits; 2024-26 on SPY last trades; tax and inflation are assumptions.
- **Rerun:** `research/spx_put_paycheck/README.md` "Rerun" (Optlab runs ≈ 15 min, then `paycheck.py` and `report.py`, read-only).

### SPY + SPX put overlay on spare buying power ($1M, portfolio margin)

- **Data:** SPY total return (`prices_adjusted`, 2016 ..), real SPX bid/ask 2016-2023 through Optlab's new quote-mode
  portfolio overlay (PR #127; AM monthlies on SET), SPY×10 option bars 2024-02..2026-12 (1% fee + 2% slippage).
- **Method:** $1M in SPY held throughout; 16Δ SPX puts at the expiry nearest 45 DTE, one tranche, sized so the puts'
  PM requirement is 35% of equity on top of SPY's (`bp_base: equity`, `bp_pct` 0.35, `max_bp_util` 0.35); arm A
  rolls every put at 21 DTE to a fresh 16Δ ~45 DTE put, arm B rolls losers to the same strike (≤ 3) and replaces
  winners. Controls: SPY alone, round 3's base rule on SPY (reference). Bars fixed before the run (Adopt: Sharpe ≥ SPY
  + 0.10, DD ≤ 5 points deeper, options P&L > 0 in both eras, no margin call); no pick between arms, no holdout. 27
  Optlab runs (11 superseded by the bp_base switch, amendment 3) and a 10-year daily block bootstrap.
- **Result:** Drop for both arms. Stitched 2016-2026: CAGR 22.9% / 20.7% vs SPY 14.3%, but `sharpe_excess` 0.65 /
  0.60 vs 0.72 and max DD −83.5% / −85.4% vs −33.8%, with margin calls. March 2020 (02-19 .. 03-23): −82.9% / −85.4%
  vs SPY −33.8%; worst single trades −$1.47M / −$1.39M. 2024-26 alone looks better (A 31.1% a year, Sharpe 0.82 vs
  0.79) but still −45.8% vs −18.8%. Bootstrap P(DD ≥ 40%) 87% / 95% vs 10%. The IV shock leaves the verdict unchanged.
- **Caveats:** each era starts its own $1M (stitched, January 2024 seam); 2021-H1 quote gap carried with stale marks;
  PM proxy at the close; 2024-26 on SPY last trades; no 2008.
- **Rerun:** `research/spy_spx_put_overlay/README.md` "Rerun" (Optlab, read-only).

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
- **Rerun:** `research/put_call_volume/README.md` "Rerun" (read-only).

### Covered calls vs holding (dividend stocks, 2024-02..2026-11)

- **Question:** did a rolling 0.30Δ / ~30 DTE covered call (new call at the next weekly entry after each expiry; sold at
  0.97 × bar close − $0.65) beat holding the same stock with dividends reinvested, on total return and sharpe_excess?
  TRAIN = S&P 500 members, HOLDOUT = other optionable dividend payers (the exdiv study's universes).
- **Result:** never beat. HOLDOUT stocks 230: CC ahead for 47.4%, median gap −0.61 pp/yr ("matched"); TRAIN 322: 38.8%,
  −1.74 pp/yr ("trailed"). Per cycle CC ahead 75% but mean −0.40 pp (t −2.13, TRAIN); > 10% up-moves cost −8.4 pp.
  Median vol 28.5% → 21.5%, max DD −29.2% → −24.9%; sharpe_excess better for 50%. Best third of stocks (after the
  fact) −8.3 pp/yr, worst third +2.6. 0.15Δ and 45-DTE side cells closer to hold (lead only).
- **Decision:** blog "Covered calls vs just holding" (Ledgerlight); build a "vs just holding" line on covered-call trade
  chains.
- **Caveats:** one bull window (SPY ~18%/yr); bar-close fills likely flatter CC; no taxes; period-sampled vol/DD.
- **Rerun:** `research/covered_call_vs_hold/README.md` "Rerun" (~2 min, read-only).
