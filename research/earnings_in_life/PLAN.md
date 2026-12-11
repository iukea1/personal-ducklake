# Plan: earnings inside the option's life (fixed 2026-12-05, before any outcome query)

| Slot | Content |
|---|---|
| Question + decision | For the screener's short options (S&P 500 single names, ~30 DTE, 0.30 delta, sold at the bar close, held to expiry), does a life that spans an earnings reaction session change the outcome per dollar of premium, against the same names' other trades? Decision for `holdings_option_candidates.earnings_in_life`: **exclude** earnings-spanning expirations, **prefer/keep** them (the richer premium pays), or **flag only** (status quo). |
| Prior work | Insider clusters (unrelated). SPY/SPX short put robustness: index, no earnings. Screener (PR #70) already reports `earnings_in_life` but does not act on it. This study adds the first measurement on single names. Shares its trade harness with `research/premium_iv_filters/` (same windows, same contract rule). |
| Data coverage | `option_greeks_daily` 2024-02-01..2026-12-03; `earnings_latest` (Yahoo): ~2,100 S&P 500 reaction sessions a year 2024-2026 for ~530 symbols; timing: 26k after_close, 20k before_open, 0.6k during_market, 88 unknown (all names, 2024-02..2026-12). Regimes as in the IV-filter plan (Aug 2024 spike in TRAIN, Apr 2025 crash in HOLDOUT). |
| Windows | Same as premium_iv_filters. TRAIN: weekly entries 2024-02-05..2024-11-22 and 2026-02-02..2026-10-26. HOLDOUT: 2025-01-06..2025-11-21, run once. |
| Dating | `in_life` = an `earnings_latest.reaction_session` in (entry_date, expiration]: the first session that can react (after_close/unknown = next session). Yahoo dates are the realized ones, not the schedule known at entry; most are confirmed 2-4 weeks ahead and the quarterly cadence makes them predictable, but this is a mild look-ahead (caveat). Trades of tickers with no Yahoo earnings event within 120 days either side of entry are dropped (coverage unknown, not "no earnings"). |
| Outcome + criterion | `capture` = net P&L / premium (as in premium_iv_filters). Primary: D_e = mean(capture_dm | in_life) - mean(capture_dm | not), capture_dm = capture minus its ticker x kind mean in the same window (within-name), per kind, t clustered by entry month. |
| Controls | Raw D_e (no ticker demeaning); placebo = the same trades flagged with fake reaction sessions 32 sessions after each real one (mid-quarter), same demeaning, D_e should be ~0; mechanism (descriptive): per event, ATM straddle implied move on the first expiry at or after the reaction session (close of the session before) vs realized abs move on the reaction session, and the 1-session short-straddle P&L. |
| Costs + risk | Same as premium_iv_filters (3% + $0.65/contract, held to expiry, no early assignment). Same delta target in both groups; capture normalizes by premium. |
| Variant budget | 2 kinds primary; robustness on TRAIN: 0.20 delta, raw (no demeaning): 4 more cells. Fix-and-reruns counted in the README. |
| Verdict bars (HOLDOUT, per kind) | **Exclude:** D_e <= -10 pp and t <= -2. **Prefer/keep:** D_e >= +10 pp and t >= 2. **Flag only:** otherwise. Placebo must have abs(D_e) < 5 pp for either of the first two to stand. |
| Deliverable | `research/earnings_in_life/` (build.sql, report.py, README with Rerun), a row and section in docs/RESEARCH.md. |

## Clarification (written before any outcome query of this study)

- The placebo comparison runs among trades with NO real earnings in life: D_placebo = mean capture_dm(fake reaction
  in life) - mean capture_dm(neither). Comparing fake-in-life against all other trades would put the real
  earnings trades in the control group and mirror the real effect.
- The mechanism's straddle: strike within 5% of spot, expiration within 14 days after the reaction session; the
  realized move uses the raw closes in `prices_adjusted` (pre and reaction session); events with a split between
  pre and expiration are dropped. Short-straddle return = (0.97 x pre value - 1.03 x reaction-close value - 4 x
  $0.0065) / spot.
- The TRAIN results of the IV-filter study (same harness) were seen before this study's first outcome query; its
  per-kind unfiltered means (puts +10.1% capture, calls -15.9% on TRAIN) say nothing about the earnings split.
