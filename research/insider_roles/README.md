# Insider buys by role and 10b5-1 plan

Update this when the study is rerun with changed parameters or new data (refresh the numbers from `report.py`, bump
the run date) or when a lake table it reads is renamed. Plan (written before the first run): [PLAN.md](PLAN.md).
Index of studies: [docs/RESEARCH.md](../../docs/RESEARCH.md).

**Question:** do open-market purchases by officers or directors that are NOT under a Rule 10b5-1 plan beat a
same-stock random-date placebo at 1/3/6 months, entering the session after the filing date?
**Run:** 2026-12-06; rerun 2026-12-08 on the current prod lake (read-only; after the 2026-12-07 silver prices fix,
which moved no cell by more than 0.12 pp), exits capped at 2026-12-03. **Verdict:** paper / informational (bar for
`validated` not met). Not a `validated` trade-ideas signal.

## Rerun

```bash
.venv/bin/python research/insider_roles/report.py --headline     # ~20 s: headline + overnight gap, both splits
.venv/bin/python research/insider_roles/report.py                # every table; rewrites summary.csv
.venv/bin/python research/insider_roles/report.py --train-only   # TRAIN issuers only
```

- Read-only and sandboxed (`research/_lake.py`); `build.sql` makes TEMP tables only. Safe from a worktree.
- `--as-of` (default `2026-12-03`) caps exits. Late-arriving SEC data can move counts slightly.
- Reproduced 2026-12-06 from a clean shell (`env -i`): headline identical.

## Verdict

Primary `od_nonplan` (officer or director, 10b5-1 box not TRUE), 63 sessions: HOLDOUT +1.40 pp vs placebo (t 1.90
month-clustered, 1.05 year-clustered), TRAIN +0.98 pp (t 1.37). Bars: validated needs HOLDOUT ≥ +1.5 pp with t ≥ 2.0
and TRAIN ≥ +1.0 pp: missed on all three. Paper (HOLDOUT > 0, t ≥ 1, TRAIN > 0): met.

The "edge" is relative: the bought stocks still trail SPY (−0.27% HOLDOUT, −0.63% TRAIN at 3 m); their placebo trails
by more (−1.67%, −1.62%). A long-only buy does not beat the index. Most of the information arrives in one night: the
overnight gap after the filing date is +0.95% (placebo +0.03%), and the lake gets Form 4 purchases from SEC's
quarterly Form 345 data set, out about 10 days after the filing's quarter ends: a median 53 days after filing for the
primary events (p10 24, p90 77; `report.py` prints it last), so the lake cannot trade even the drift.

## Headline (abnormal vs SPY, entry = close of the session after the filing date; diff t month-clustered)

| Kind | Split | n (3 m) | Event 3 m | Placebo 3 m | Diff 1 m | Diff 3 m (t) | Diff 6 m (t) |
|---|---|---|---|---|---|---|---|
| **od_nonplan** (primary) | HOLDOUT | 10,020 | −0.27% | −1.67% | +0.34 | **+1.40 (1.90)** | +1.84 (1.67) |
| od_nonplan | TRAIN | 10,610 | −0.63% | −1.62% | +0.38 | +0.98 (1.37) | +1.16 (1.10) |
| ceo_cfo | HOLDOUT | 3,416 | −0.11% | −2.17% | +0.57 | +2.05 (2.19) | +2.75 (2.06) |
| ceo_cfo | TRAIN | 3,535 | −0.66% | −2.46% | +0.53 | +1.81 (2.05) | +1.53 (1.19) |
| other_officer | HOLDOUT | 2,645 | +0.63% | −1.76% | +0.65 | +2.38 (2.77) | +2.62 (2.10) |
| other_officer | TRAIN | 2,699 | −0.15% | −2.53% | +0.44 | +2.38 (2.64) | +2.34 (1.72) |
| director | HOLDOUT | 7,027 | −0.24% | −1.22% | +0.17 | +0.97 (1.24) | +1.27 (1.10) |
| director | TRAIN | 7,638 | −0.68% | −1.76% | +0.35 | +1.08 (1.46) | +1.20 (1.10) |
| ten_pct | HOLDOUT | 1,005 | +0.34% | −3.39% | +1.65 | +3.73 (2.12) | +3.14 (1.39) |
| ten_pct | TRAIN | 1,086 | −2.46% | −3.57% | +1.02 | +1.12 (0.76) | +0.45 (0.22) |
| od_plan (2023-04+) | HOLDOUT | 107 | −1.15% | −4.24% | +0.41 | +3.09 (1.16) | +1.81 (0.47) |
| od_plan (2023-04+) | TRAIN | 67 | −4.70% | +0.11% | −0.27 | −4.81 (−1.64) | −6.33 (−1.37) |
| od_nonplan_2023 | HOLDOUT | 3,218 | −0.80% | −2.11% | +0.72 | +1.31 (1.24) | +2.11 (2.02) |
| od_nonplan_2023 | TRAIN | 3,281 | −1.43% | −2.69% | +0.82 | +1.26 (1.32) | +1.61 (1.52) |
| od_nonplan_250k | HOLDOUT | 3,580 | −0.30% | −1.28% | +0.31 | +0.98 (1.09) | +0.35 (0.29) |
| od_nonplan_250k | TRAIN | 3,688 | −0.28% | −1.39% | +0.16 | +1.10 (1.31) | +0.41 (0.34) |

Overnight gap (signal close → entry open), HOLDOUT: od_nonplan +0.95%, ceo_cfo +1.20%, ten_pct +1.34%,
od_nonplan_250k +1.44%; every placebo ≤ +0.07%. TRAIN within 0.03 pp of these.

Checks: raw `close_tr` moves the primary HOLDOUT 3 m diff to +1.29 pp (t 1.70). Monthly calendar cohorts (3 m):
HOLDOUT +0.82 pp (t 2.60 over 129 months), TRAIN +0.45 pp (t 1.48). No cut reached the pre-set t ≥ 3 needed to call it
more than noise across 24 cells; officers (CEO/CFO and others) beat directors in both halves, worth a follow-up only
if a real-time Form 4 feed is ever added.

## Method

- **Events:** `insider_activity_roles` code P buys 2015-09..2026-09 (339,922 lines, 98% with a role), filed ≤ 30 days
  after the trade, < $500M; dated by `sec_filings.filing_date`. Owner level per (issuer, owner, filing date); one
  event per (issuer, kind) per 30 days. Role group: CEO/CFO title > other officer > director > 10% owner only.
  10b5-1: the filing's box (`aff_10b5_one`), only from 2023-04; NULL earlier counts as non-plan.
- **Windows:** issuer split by `md5(issuer_cik)` (first hex 0-7 TRAIN, 8-f HOLDOUT), events 2016-01..2026-09 in both,
  so the 2023+ plan cut exists in both halves. Shared calendar shocks: HOLDOUT is out of sample in names, not time.
- **Returns:** total return (`return_tr_clean`) with `delisting_returns` compounded, minus SPY, at 21/63/126 sessions
  from the entry close. Tradable: $5+, $1M+ 20-day dollar volume, signal bar ≤ 7 days old.
- **Placebo:** per kind, 3 random sessions per event in the same ticker and era, same filters.
- **Variants:** 8 kinds × 3 horizons = 24 cells; 3 TRAIN runs (one design fix to the 2023+ placebo era), HOLDOUT once
  (PLAN.md log).

## Caveats

- Latency: filing-date entry assumes a real-time Form 4 feed; the lake gets SEC's quarterly data sets (quarter end + 10
  days, the rule Optlab's `insider_clusters` screen uses: `DATASET_LAG_DAYS` in `backtest/optlab/universe.py`), a median
  53 days after filing. An earlier version quoted 107 days: that measured filing → `source_retrieved_at`, which is the
  2026-12-06 bulk reload of every quarter, not a delivery delay.
- Plan cut is thin (67 TRAIN / 107 HOLDOUT events) and only 2023-04+; its sign flips between halves.
- SPY benchmark only, no factor model (small, beaten-down names dominate: the placebo trails SPY by 1-4% per 3 m).
- Overlapping windows; month-clustered t is the headline, year-clustered t is lower (1.05 for the primary).
- No costs netted (~10-30 bp round trip).
