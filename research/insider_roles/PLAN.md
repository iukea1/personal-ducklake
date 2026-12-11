# Plan: insider buys by role and 10b5-1 plan

Written 2026-12-06 before any return was computed. Results go in README.md; this file is not edited after the first
run except to log variants (bottom).

| Slot | Plan |
|---|---|
| Question + decision | Do open-market purchases by officers or directors that are NOT under a Rule 10b5-1 plan beat a same-stock random-date placebo at 1/3/6 months, entering the session after the filing date? Yes → add a `validated` "insider buy (officer/director, non-plan)" flag to the trade-ideas page; paper → show it as `unvalidated` / informational; no → keep insider data descriptive only. |
| Prior work | `insider_clusters` (2026-12-05): clusters and $250k+ buys − placebo +1.6 pp at 3 m (t 1.5), +0.2 pp at 6 m (t 0.2); the move is a +1.0-1.4% overnight gap after the filing date. It had no role or 10b5-1 data (name-based person proxy). This study adds the SEC relationship flags, officer titles and the 10b5-1 box (`insider_activity_roles`, PR #100) and reuses its event, entry, filter and placebo machinery. |
| Data coverage | `insider_activity_roles` code P buys 2015-09-01..2026-09-30: 339,922 lines, 177,791 filings, 98.0% with a role. Officer lines 118,633 (CEO/CFO titles ~70k), director 114,102, 10% owner 64,130. 10b5-1 box from 2023-04: TRUE on 2,163 director and 1,310 officer buy lines (few: the plan cut is thin). Prices (`prices_adjusted`) and SPY 2016-01-04..2026-12-03; `delisting_returns`; `sessions`. Regimes: 2018-Q4, COVID 2020, 2022 bear; no 2008. Latency gap (DATA_GAPS): Form 4 lands in the lake via the quarterly bulk sets (median ~78 days late in the prior study), so filing-date entry is the best case, not what the lake can trade today. |
| Windows | The prior study spent 2016-2026 for "any insider buy", but never split by role or plan. Split by **issuer**: TRAIN = issuers with `md5(issuer_cik)` starting 0-7, HOLDOUT = 8-f (about half each), events 2016-01-01..2026-09-30 in both. A time split would leave the plan cut (2023-04+) with no TRAIN. Cost: both halves share the same calendar shocks, so HOLDOUT is out-of-sample in names, not in time. HOLDOUT is read once, after TRAIN is final. |
| Events | One event per (issuer, kind) per buying episode: a filing date with a qualifying buy, and no event of the same kind for the issuer in the previous 30 days. Buys: code P, acquired, not duplicate, filed ≤ 30 days after the trade, value < $500M (as before). Owner level: one row per (issuer, owner, filing date) with its value and role. |
| Kinds (pre-registered) | **Primary** `od_nonplan`: role officer or director, 10b5-1 box not TRUE (NULL before 2023-04 counts as non-plan). Cuts: `ceo_cfo` (officer title matches CEO/CFO/principal executive/financial), `other_officer`, `director` (non-officer), `ten_pct` (10% owner only), each non-plan; `od_plan` (box TRUE, 2023-04+), `od_nonplan_2023` (box FALSE, 2023-04+), `od_nonplan_250k` (owner-filing ≥ $250k). 8 kinds. |
| Entry + benchmark | Close of the first session after the filing date; abnormal = total return (`return_tr_clean`, delisting returns compounded) − SPY over 21/63/126 sessions. Overnight gap (signal close → entry open) reported separately. Tradable: signal close ≥ $5, 20-day dollar volume ≥ $1M, signal bar ≤ 7 days old. |
| Controls | Per kind, a same-stock placebo: 3 random sessions per event in the same ticker (deterministic hash), same filters and returns. Diff = event − placebo, SE from month-clustered SEs combined; year-clustered t on the event mean also reported. Raw `close_tr` check. Calendar-cohort (monthly) mean as a non-overlap check. |
| Costs | Not netted: a 1-stock buy-and-hold pays ~10-30 bp round trip; any edge must clear that. |
| Criterion | Primary metric: `od_nonplan` HOLDOUT diff vs placebo at 63 sessions (3 m). |
| Verdict bars | **Validated (show on trade-ideas):** HOLDOUT diff ≥ +1.5 pp at 63 sessions with t ≥ 2.0, same sign at 126, and TRAIN diff ≥ +1.0 pp. **Paper / informational:** HOLDOUT diff > 0 with t ≥ 1.0 and TRAIN > 0. **Drop:** anything else. A cut (not the primary) can only be named for a follow-up study; with 8 kinds × 3 horizons = 24 cells, a cut needs t ≥ 3 on HOLDOUT to be mentioned as more than noise. |
| Variant budget | 8 kinds × 3 horizons on TRAIN; every rerun after a fix is logged below. |
| Deliverable | `research/insider_roles/` (build.sql, report.py, README with Rerun, summary.csv), RESEARCH.md row and section. |

## Variant log

1. TRAIN run 1 (24 cells): headline printed, then a SQL error in the gap table (GROUP BY ALL). Fixed, no logic change.
2. TRAIN run 2: noticed the placebo of the two 2023-04+ kinds (`od_plan`, `od_nonplan_2023`) drew dates from 2016 on;
   fixed to draw from 2023-04-03 on (a design fix that moved those two kinds' TRAIN numbers, logged as a variant).
3. TRAIN run 3 (final, 24 cells). Primary TRAIN 63 sessions: +0.97 pp vs placebo (t 1.35).
4. HOLDOUT read once (full run). The full run's TRAIN rows equal run 3.

Total: 3 TRAIN runs × 24 cells (72 cell evaluations, 48 distinct after the fix), 1 HOLDOUT read.
