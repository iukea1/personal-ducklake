# Plan: IV filters for the premium screener (fixed 2026-12-05, before any outcome query)

| Slot | Content |
|---|---|
| Question + decision | Do the screener's short options (S&P 500 single names, ~30 DTE, 0.30 delta, sold at the bar close, held to expiry) pay more per dollar of premium when IV is "rich" at entry, as measured by one of: `iv30` level, `iv_rank_252`, `iv_pct_252`, `iv30 / rv20`? Decision for `holdings_option_candidates`: **adopt** (sort or gate candidates on the chosen feature), **paper trade** (show it as a ranked column, recheck on 6 months of forward data), or **drop** (keep the yield ordering, no IV filter). |
| Prior work | Insider clusters (equity signal, unrelated). SPY/SPX short put robustness: `iv_min` 0.16 filter was one of B0's settings, no single filter beat B0 on SPY; TEST 2026-01-02..2026-12-03 spent for short-put *selection*. This study adds the cross-section (500 names, not SPY), per-unit-premium outcomes and IV rank / IV-RV features. No Optlab, no SPY/QQQ/SPX in the universe. |
| Data coverage | `option_greeks_daily` 2024-02-01..2026-12-03 (S&P 500 names: 554 tickers, 143 weekly entry dates, 4.7M candidate rows at 14-60 DTE). `iv_rank_252` needs 60 obs: from 2024-04-29. `prices_adjusted` for rv20 and expiry prices. Regimes: Aug 2024 vol spike (TRAIN), Apr 2025 tariff crash (HOLDOUT); no 2022-style bear market, no rate-hike cycle. |
| Windows | Entries = first session of each week. TRAIN: entries 2024-02-05..2024-11-22 and 2026-02-02..2026-10-26 (expiries before 2026-12-03). HOLDOUT: entries 2025-01-06..2025-11-21 (expiries by ~2025-12-31), run once for the pick. The spent short-put TEST window lies inside TRAIN (already-seen data can train, not test); the holdout overlaps no earlier study's test window. |
| Universe + dating | Point-in-time S&P 500 members on the entry date (`sp500_membership.prices_symbol`). Features use only data up to the entry close (`iv_rank_daily` same session, rv20 = 20 log returns of `close_adj` ending at entry). Contract choice mirrors the screener: expiration nearest 30 DTE among those with >= 5 priced contracts of the kind (ties: shorter), within 21-45 DTE; contract with abs(delta) nearest 0.30 (kept only if 0.20-0.40); no adjusted roots (already excluded from greeks). Exit = raw close of the underlying on the last session <= expiration. Trades with a split in life or no bar within 5 days of expiry (delisting/merger) are dropped and counted. |
| Outcome | `capture` = net P&L / premium, net P&L = 0.97 x close - 0.0065 (3% slippage + $0.65/contract) - intrinsic at expiry. Also P&L / strike (puts, cash-secured) and / spot (calls). |
| Criterion | Per feature, tercile cutpoints from the TRAIN distribution (fixed, applied unchanged to HOLDOUT). D = mean capture(top tercile) - mean capture(bottom tercile), per kind (P, C), t clustered by entry month. Pick on TRAIN: the feature with the largest min(t_P, t_C), requiring D > 0 for both kinds; tie-break (t within 0.1): the simpler feature in the order iv30, iv_rank_252, iv_pct_252, iv_rv. If none has D > 0 in both kinds, the one with the largest min(t) still runs on HOLDOUT, for the record. |
| Controls | Unfiltered rule (all trades); same-stock random-date placebo (the feature value of the same stock on a hash-chosen other entry week of the same window, same cutpoints); within-week demeaned D (pure cross-section: which names to sell on a given day); ex-earnings trades (earnings reaction inside the option's life removed). |
| Costs + risk | 3% of premium + $0.65/contract on the opening sale; no closing cost (held to expiry, settled at intrinsic); early assignment ignored. Same delta target in every cell; capture normalizes by premium. |
| Variant budget | 4 features x 2 kinds = 8 TRAIN cells; robustness on TRAIN for the pick: 0.20 delta, ex-earnings (2 more); every fix-and-rerun counted in the README. |
| Verdict bars (HOLDOUT, pick) | **Adopt:** D >= +10 pp for both P and C, each month-clustered t >= 2, top tercile mean capture > 0, placebo abs(D) < 5 pp. **Paper trade:** D > 0 for both kinds and t >= 1 for at least one. **Drop:** otherwise. |
| Deliverable | `research/premium_iv_filters/` (build.sql, report.py, README with Rerun), a row and section in docs/RESEARCH.md. |

## TRAIN selection result and amendment (written after the 8 TRAIN cells, before any HOLDOUT query)

TRAIN, top minus bottom tercile capture, month-clustered t (17-19 months):

| feature | puts D (t) | calls D (t) | min t |
|---|---|---|---|
| iv30 | -2.6 pp (-0.13) | -5.8 pp (-0.24) | -0.24 |
| iv_rank_252 | +30.2 pp (1.48) | -25.8 pp (-1.83) | -1.83 |
| iv_pct_252 | +29.3 pp (1.95) | -27.6 pp (-2.04) | -2.04 |
| iv_rv | +7.3 pp (0.60) | -23.4 pp (-2.15) | -2.15 |

- No feature has D > 0 for both kinds. By the fixed rule the pick is the largest min(t): **iv30**, which runs on
  HOLDOUT for the record under the original bars.
- The pattern TRAIN does show is kind-specific: rich IV percentile helps short puts and hurts covered calls (mean
  reversion after a selloff). Added now, before HOLDOUT, as secondary test **S2**: feature `iv_pct_252` (largest
  min |t| of the two kinds among the four), rule "sell puts in the top tercile, calls in the bottom tercile".
  S2 bars on HOLDOUT: **adopt** (kind-specific gate) if puts D >= +10 pp with t >= 2 AND calls D <= -10 pp with
  t <= -2, placebo abs(D) < 5 pp for both; **paper trade** if both signs hold and at least one abs(t) >= 1; **drop**
  otherwise. S2 adds no TRAIN cells (it reuses the 8); its TRAIN robustness (0.20 delta, earnings-free) adds 2.
