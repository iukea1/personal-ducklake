# Plan: how bond-market stress moves AI stocks

Written 2026-12-06 before any return was computed. Results go in README.md; this file is not edited after the first
run except to log variants (bottom).

| Slot | Plan |
|---|---|
| Question + decision | When the bond market is stressed (high-yield credit underperforming Treasuries, or long yields jumping), how do AI stocks move, beyond what the stock market as a whole does, and are the levered AI names (the `high` flag of `ai_infra_credit`) hit harder than the cash-rich ones? Does credit stress also predict AI underperformance over the next month? Feeds: (1) a bond-stress guard rail for short puts on AI names (pause or shrink new puts when credit stress is high), yes if the predictive test passes; (2) sizing of levered AI names vs cash-rich ones when credit widens, from the exposure test; (3) a bond-stress panel on the Market page (descriptive, built regardless). |
| Prior work | `ai_infra_credit` (2026-12-06): 36 AI-infrastructure names, balance-sheet flags (`high`: CRWV, APLD, CIFR, CORZ, GLXY, HUT, IREN, WULF, TLN; NBIS stale), options track balance-sheet risk across names. No study tested bond-market factors or any time-series link between credit and equities. `spx_regime_signals` found VIX-family signals at entry are noise for the SPX put: a reason to expect a weak predictive result. |
| Data coverage | `prices_adjusted` total returns 2016-01-04..2026-12-03: HYG, IEF, LQD, TLT, SHY, SPY full; AI names from their listing (CRWV 2025-03-28, GLXY 2025-05-16, TLN 2024-07-10, ALAB 2024-03-20, APLD 2022-04, IREN 2021-11, CIFR 2020-12; NBIS's and WULF's pre-2024 history is a different business: Yandex, a shell). `rates_daily` 10-year par yield, fractions. Bond-ETF iv30 only from 2024-02 (context only). Regimes in 2016-2026: 2018-Q4 credit selloff, March 2020, 2022 rate shock; no 2008. Missing (DATA_GAPS): the MOVE index, credit spread indices (FRED unreachable), CDS. |
| Factors (pre-registered) | Weekly, last session of each week to the next (`sessions.is_week_end`), total returns compounded from `return_tr_clean`. **Credit stress** C = −(HYG − 0.5 × IEF): HY bonds' return beyond a duration-matched Treasury position (HYG duration ~3.5 y vs IEF ~7.5 y), sign flipped so positive = stress. **Rate shock** R = change in the 10-year par yield over the week, in percentage points. **Market** M = SPY. |
| Part A: exposure | Per name and per equal-weight group portfolio: OLS of weekly return on M, C, R (with intercept), White (HC1) standard errors. Window **AI era 2023-01-06..2026-12-03** for every name with ≥ 52 weeks; 2016-2022 shown as context for names that traded then. H1: the all-AI equal-weight portfolio's credit beta bC > 0 with t ≥ 2 (AI stocks fall on credit-stress weeks beyond their market beta). H2: mean bC of `high`-flag names (fresh filings; NBIS excluded as stale) minus mean bC of `low`-flag names > 0, one-sided permutation p < 0.05 (10,000 shuffles). Stress weeks: C in the top 5% of 2016-2026 weeks; mean group return minus SPY in those weeks (descriptive). |
| Part B: prediction | Signal at week end t: S = sum of C over the 4 weeks to t; stressed = S above its TRAIN 80th percentile. Outcome: the next 4 weeks' return of the all-AI equal-weight portfolio minus SPY. Statistic: mean outcome when stressed minus when not, Newey-West t (4 lags). **TRAIN** weeks 2016-01-08..2022-12-30, **HOLDOUT** 2023-01-06..2026-11-06 (outcome through 2026-12-03); no earlier study used a credit signal, so both windows are unspent. HOLDOUT read once. Context (not primary): 1- and 13-week horizons; the same test with R summed over 4 weeks (rate shock). |
| Controls | Part A: the market factor (every beta is beyond SPY); hyperscalers as the cash-rich reference group. Part B: the not-stressed weeks (the base rate) and SPY itself as the outcome benchmark. |
| Costs + risk | No trading rule is costed; a guard rail that pauses puts costs only foregone premium. |
| Verdict bars | H1 pass: bC > 0, t ≥ 2. H2 pass: diff > 0, p < 0.05. Part B **guard rail** (build it, paper first): HOLDOUT stressed − not ≤ −1.0 pp with NW t ≤ −2 and TRAIN the same sign; **weak** (Market panel note only): same sign in both with |t| ≥ 1; **drop**: anything else. |
| Variant budget | One definition per factor and signal. Primary cells: H1, H2, Part B 4-week. Context cells (1 w, 13 w, rate-shock signal) are reported but cannot pass a bar. Every rerun after a fix is logged below. |
| Deliverable | `research/bond_stress_ai/` (build.sql, report.py, README with Rerun, betas.csv), RESEARCH.md row and section, DATA_GAPS note for MOVE. Lake access through the DuckDB Python SDK (`research/_lake.py`), every aggregation in DuckDB SQL; only the 3-regressor OLS and permutation run in numpy. |

## Variant log
0. Before the first run (no result seen): the all-AI portfolio counts NBIS only from 2024-10-21 and WULF only from
   2024-01-02 (`uni.ai_from`), because their earlier price history is Yandex and a shell company. The other
   miners-turned-hosts count from listing (bitcoin miners then, still levered infrastructure); TRAIN's all-AI
   portfolio is therefore mostly hardware, hyperscalers and power names.
1. After the TRAIN-only run (Part A and Part B TRAIN seen; HOLDOUT not read): **sign error in the plan.** C is
   defined positive = stress, so "AI stocks fall on credit-stress weeks beyond their market beta" (H1) and "levered
   names hit harder" (H2) mean a *negative* credit beta, not the "bC > 0" / "diff > 0" written in the table. The
   words are the hypotheses; the code now tests bC < 0 with t <= -2 and diff < 0 with p < 0.05. Disclosed because the
   fix came after seeing Part A: both outcomes are reported under both readings in README.md. Also a data fix: the
   first week has no 10-year change (NULL), which turned the 2016-22 context fits into NaN; those rows are dropped.
