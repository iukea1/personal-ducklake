# Plan: post-earnings drift without survivorship (SEC 8-K dates)

Written 2026-12-06 before any return was computed. Results go in README.md; this file is not edited after the first
run except to log variants (bottom).

| Slot | Plan |
|---|---|
| Question + decision | After an earnings release, does a stock keep drifting in the direction of its reaction-day abnormal return over the next 20/60 sessions, entering the session after the reaction session? Yes → add a `validated` "post-earnings drift" flag (top/bottom quintile reaction) to the trade-ideas page; paper → `unvalidated` / informational; no → no flag. |
| Prior work | `earnings_in_life` (options around earnings, Yahoo dates with mild look-ahead and survivorship) is the only earnings study; no drift study exists, so this question is unspent. New input: `earnings_releases_sec` (PR #100): every 8-K Item 2.02 with EDGAR `accepted_at`, `timing`, `reaction_session` and a point-in-time `symbol`, delisted names included (94.1% of former-member years covered vs 51.0% for Yahoo). |
| Surprise proxy | No analyst-consensus or EPS-surprise data in the lake (and none free, DATA_GAPS); the proxy is the reaction-session abnormal return: stock close-to-close total return on `reaction_session` minus SPY's. This is the "earnings announcement return" form of PEAD, not SUE. |
| Data coverage | `earnings_releases_sec` 2003-2026, but `symbol` is filled only from 2016 (prices start 2016-01-04): 11.6-16.6k releases a year with a symbol 2016-2026. Releases with `days_since_prev` < 30 (second release in a quarter) are dropped. Prices/SPY 2016-01-04..2026-12-03; `delisting_returns`; `sessions`. Regimes: 2018-Q4, COVID 2020, 2022 bear; no 2008. |
| Windows | The brief's TRAIN 2005-2016 cannot be run: no stock prices before 2016. **TRAIN = reaction sessions 2016-01-01..2020-12-31; HOLDOUT = 2021-01-01..2026-09-30** (exits capped at 2026-12-03). Neither window was used for a drift question. HOLDOUT read once, after TRAIN is final. |
| Universe | Point in time at the session before the reaction session: close ≥ $5, 20-day mean dollar volume ≥ $1M, symbol from the filing (`earnings_releases_sec.symbol`). |
| Portfolios | Quintile breakpoints of the reaction abnormal return from all universe releases in the previous 3 calendar months (point in time; no within-month look-ahead). Q5 = top, Q1 = bottom. Entry at the close of the session after the reaction session; hold 20 and 60 sessions; abnormal = total return (`return_tr_clean`, delisting returns compounded) − SPY. L/S = Q5 − Q1 mean abnormal; each leg also reported. |
| Controls | (1) Placebo: per symbol, as many random sessions as it has releases, at least 10 sessions from any release reaction session, through the same filters; its "reaction" is that session's abnormal return, quintiled the same way on placebo breakpoints (prior 3 months of placebo days). Diff = earnings L/S − placebo L/S. (2) t-stats clustered by event month and by year (L/S formed as Q5 − Q1 within each cluster's events, month-clustered SE). (3) Calendar-time portfolio: daily equal-weight Q5 minus Q1 of positions held (60-session holding), mean daily abnormal and its t over days. (4) Raw `close_tr` variant. |
| Costs | Not netted. L/S per event pays ~4 one-way fills; 60-session L/S must clear ~40 bp to matter. |
| Criterion | Primary: HOLDOUT L/S at 60 sessions. |
| Verdict bars | **Validated (show on trade-ideas):** HOLDOUT L/S ≥ +1.0 pp at 60 sessions with month-clustered t ≥ 2.0, L/S − placebo L/S ≥ +1.0 pp with t ≥ 2.0, calendar-time L/S t ≥ 2.0, and TRAIN L/S > 0 at 60. **Paper / informational:** HOLDOUT L/S > 0 with t ≥ 1.0 and TRAIN > 0. **Drop:** anything else. Legs reported but not judged separately (a leg alone is a market-beta bet). |
| Variant budget | L/S + 2 legs × 2 horizons = 6 cells on TRAIN, plus placebo and calendar-time; every fix-and-rerun logged below. |
| Deliverable | `research/earnings_drift_sec/` (build.sql, report.py, README with Rerun, summary.csv), RESEARCH.md row and section. |

## Variant log

1. Three TRAIN attempts failed at build time (SQL GROUP BY errors from an edit); no numbers produced.
2. TRAIN run 1 (final, 10 contrast cells + calendar time): L/S 60 sessions +0.48 pp (t 0.77).
3. HOLDOUT read once (full run). The full run's TRAIN rows equal TRAIN run 1.

Total: 1 TRAIN run (10 cells + calendar-time), 1 HOLDOUT read. No parameter was changed after seeing returns.
