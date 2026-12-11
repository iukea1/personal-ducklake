# Post-earnings drift on SEC 8-K dates (no survivorship)

Update this when the study is rerun with changed parameters or new data (refresh the numbers from `report.py`, bump
the run date) or when a lake table it reads is renamed. Plan (written before the first run): [PLAN.md](PLAN.md).
Index of studies: [docs/RESEARCH.md](../../docs/RESEARCH.md).

**Question:** after an earnings release, does the stock keep drifting in the direction of its reaction-session
abnormal return over the next 20/60 sessions, entering the session after the reaction session? Decision: a
post-earnings flag on the trade-ideas page.
**Run:** 2026-12-06, prod lake read-only, exits capped at 2026-12-03. **Verdict:** paper / informational (bar for
`validated` not met). No `validated` flag.

## Rerun

```bash
.venv/bin/python research/earnings_drift_sec/report.py --headline     # ~15 s: contrasts + calendar time, both windows
.venv/bin/python research/earnings_drift_sec/report.py                # every table; rewrites summary.csv
.venv/bin/python research/earnings_drift_sec/report.py --train-only   # TRAIN (2016-2020) only
```

- Read-only and sandboxed (`research/_lake.py`); `build.sql` makes TEMP tables only. Safe from a worktree.
- `--as-of` (default `2026-12-03`) caps exits. New 8-Ks and price corrections can move numbers slightly.
- Reproduced 2026-12-06 from a clean shell (`env -i`): headline identical.

## Verdict

HOLDOUT (2021-01..2026-09) Q5 − Q1 at 60 sessions: +0.91 pp (t 2.03 month, 1.64 year); minus the placebo L/S
+1.04 pp (t 1.90); calendar-time L/S +0.33 pp a month (t 1.83). Bars for `validated`: L/S ≥ +1.0 pp with t ≥ 2,
L/S − placebo ≥ +1.0 pp with t ≥ 2, calendar t ≥ 2, TRAIN > 0: missed (0.91 pp, t 1.90, t 1.83). Paper (HOLDOUT > 0,
t ≥ 1, TRAIN > 0): met. After ~40 bp of round-trip costs on both legs about +0.5 pp per 60 sessions would be left.

The spread is the short side: Q1 (worst reactions) trails SPY by −3.06% over 60 sessions (t 3.66), but Q5 (best
reactions) also trails SPY (−2.15%): every quintile lost to SPY in 2021-2026 (small names vs a mega-cap index). By
year the L/S is +0.2 to +3.2 pp in 2016-2024 and −0.03 / −0.86 pp in 2025 / 2026. TRAIN was weaker (+0.48 pp, t 0.77).

## Headline (abnormal vs SPY, entry = close of reaction session + 1; t clustered by event month / year)

| Contrast | HOLDOUT 60 | t (m / y) | TRAIN 60 | t (m / y) | HOLDOUT 20 | TRAIN 20 |
|---|---|---|---|---|---|---|
| **L/S Q5 − Q1** | **+0.91** | 2.03 / 1.64 | +0.48 | 0.77 / 2.04 | +0.27 (t 1.16) | +0.24 (t 0.84) |
| Long Q5 | −2.15 | −2.48 / −1.94 | +1.31 | 1.17 / 0.65 | −0.57 | +0.41 |
| Short Q1 (−mean) | +3.06 | 3.66 / 2.25 | −0.83 | −0.72 / −0.42 | +0.84 | −0.17 |
| Placebo L/S | −0.14 | −0.37 / −0.56 | −0.14 | −0.32 / −0.44 | −0.04 | −0.24 |
| L/S − placebo L/S | +1.04 | 1.90 / 1.94 | +0.62 | 0.93 / 1.32 | +0.31 (t 0.95) | +0.48 (t 1.54) |
| Calendar-time L/S, % per month | +0.33 (72 months) | 1.83 | +0.12 (58 months) | 0.65 | | |

n (60 sessions, Q1 + Q5): HOLDOUT 24,757 events, 23,938 placebo; TRAIN 16,989 / 17,964. Mean reaction: Q5 +11.7%,
Q1 −11.9% (HOLDOUT). Raw `close_tr` check: HOLDOUT L/S +0.80 pp (t 1.71), TRAIN +0.03 pp. Worst calendar month −3.2%.

## Method

- **Events:** `earnings_releases_sec` (8-K Item 2.02, `accepted_at` → `reaction_session`, point-in-time `symbol`,
  delisted names included), releases with `days_since_prev` < 30 dropped, one per (symbol, reaction session),
  2016-02..2026-09 (148,671).
- **Surprise proxy:** reaction-session close-to-close total return minus SPY. No analyst consensus is used or needed
  (the lake has none); this is the announcement-return form of PEAD, not SUE.
- **Universe:** pre-reaction close ≥ $5 and 20-day dollar volume ≥ $1M.
- **Quintiles:** breakpoints from the previous 3 calendar months of universe reactions (point in time).
- **Returns:** `return_tr_clean`, `delisting_returns` compounded, minus SPY, 20 and 60 sessions after the entry close.
- **Placebo:** per symbol as many random sessions as it has releases, ≥ 11 sessions from any reaction session, own
  breakpoints, same filters.
- **Windows:** TRAIN 2016-2020, HOLDOUT 2021-2026. The planned 2005-2016 TRAIN is impossible: stock prices start
  2016-01-04 (8-K dates go back to 2003 but have no symbol or price before 2016).
- **Variants:** 10 contrast cells + calendar time, 1 TRAIN run, HOLDOUT once (PLAN.md log).

## Caveats

- Short history: 5 TRAIN years, no 2008; the HOLDOUT result leans on 2021-2024 and fades in 2025-2026.
- SPY benchmark only (no size factor): both legs trail SPY in HOLDOUT, so leg results are mostly a size effect.
- Calendar-time series ignores delisting returns (event-time table includes them).
- Q1 short side assumes borrow is available at no cost; small, falling names are often hard to borrow.
