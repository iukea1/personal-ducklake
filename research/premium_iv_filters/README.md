# IV filters for the premium screener

**Question.** Do the screener's short options (S&P 500 single names, ~30 DTE, 0.30 delta, sold at the bar close,
held to expiry) pay more per dollar of premium when IV is "rich" at entry: `iv30` level, `iv_rank_252`,
`iv_pct_252` or `iv30 / rv20`?

**Decision it feeds.** Whether `holdings_option_candidates` should sort or gate candidates on an IV feature
(adopt), show it as a ranked column and recheck on forward data (paper trade), or keep the yield ordering (drop).

**Verdict: drop.** Neither the pre-committed pick (`iv30`) nor the kind-specific rule added after TRAIN
(`iv_pct_252`: puts when high, calls when low) cleared the HOLDOUT bars: every HOLDOUT difference has |t| < 1.3, and
the same-stock random-date placebo produced differences as large as the real ones (up to 46 pp). Keep the yield
ordering; `iv_rank_252` / `iv_pct_252` / `rv20` stay informational columns.

The plan (every slot, written before the first outcome query) and its one amendment (S2, written after TRAIN and
before HOLDOUT) are in [PLAN.md](PLAN.md).

## Headline (0.30 delta; capture = net P&L / premium, mean; t clustered by entry month)

| | window | puts | calls |
|---|---|---|---|
| Unfiltered rule (every trade) | HOLDOUT | +6.2% (t 0.26), n 12,705 | -8.6% (t -0.42), n 13,403 |
| | TRAIN | +10.1% (t 0.96), n 21,897 | -15.9% (t -1.73), n 23,413 |
| **Pick `iv30`: top - bottom tercile** | **HOLDOUT** | **+10.9 pp (t 0.55)** | **-56.7 pp (t -1.29)** |
| | TRAIN | -2.6 pp (t -0.13) | -5.8 pp (t -0.24) |
| placebo (same stock, random other week) | HOLDOUT | +3.2 pp (t 0.27) | -45.8 pp (t -2.15) |
| within-week demeaned (cross-section only) | HOLDOUT | -7.1 pp (t -0.61) | -26.9 pp (t -1.27) |
| **S2 `iv_pct_252`: top - bottom tercile** | **HOLDOUT** | **+7.8 pp (t 0.31)** | **-16.0 pp (t -0.36)** |
| | TRAIN | +29.3 pp (t 1.95) | -27.6 pp (t -2.04) |
| placebo | HOLDOUT | +13.6 pp (t 1.88) | -19.0 pp (t -2.00) |
| | TRAIN | +2.6 pp (t 0.42) | +1.3 pp (t 0.16) |
| within-week demeaned | HOLDOUT | +13.0 pp (t 0.99) | +11.1 pp (t 1.51) |

Bars (PLAN.md): adopt needs D >= +10 pp with t >= 2 for both kinds (S2: puts >= +10 pp t >= 2, calls <= -10 pp
t <= -2) and placebo |D| < 5 pp; paper trade needs the right signs and |t| >= 1 for at least one kind. The pick
fails the sign test (calls negative); S2 has the right signs but |t| 0.31 / 0.36.

Per notional (HOLDOUT, unfiltered): puts +27.8 bp of strike per trade, calls -26.7 bp of spot (worst single trade:
-48% of strike, -66% of spot). Medians are ~96.5% capture in every cell: most options expire worthless, and the mean
is set by the few that finish deep in the money. Worst entry months (unfiltered capture): calls 2025-04 -173%,
2026-04 -88%; puts 2025-03 -161%, 2025-02 -101%.

TRAIN selection (8 cells, 0.30 delta):

| feature | puts D (t) | calls D (t) |
|---|---|---|
| iv30 | -2.6 pp (-0.13) | -5.8 pp (-0.24) |
| iv_rank_252 | +30.2 pp (1.48) | -25.8 pp (-1.83) |
| iv_pct_252 | +29.3 pp (1.95) | -27.6 pp (-2.04) |
| iv_rv | +7.3 pp (0.60) | -23.4 pp (-2.15) |

TRAIN robustness: `iv_pct_252` at 0.20 delta +30.5 pp (1.90) / -36.1 pp (-2.17); earnings-free trades +35.1 pp
(2.13) / -10.0 pp (-0.63). `iv30` at 0.20 delta -9.9 (-0.45) / -11.9 (-0.39); earnings-free +5.6 (0.32) / -9.6
(-0.44). HOLDOUT earnings-free (descriptive, not the verdict): `iv30` +20.3 pp (2.20) / -64.8 pp (-2.05), `iv_pct_252`
-10.0 (-0.28) / +7.5 (0.15): the two features swap behaviour between windows, which is what noise looks like here.

## Readings

- The TRAIN pattern (rich IV percentile helps short puts, hurts covered calls) is the mean-reversion story after a
  selloff. It did not carry to 2025, and in 2025 a feature drawn from a random other week of the same stock gave the
  same-sized split (placebo), so a split of +-20-50 pp with |t| ~ 2 is within this data's noise.
- Short calls at 0.30 delta lost money per premium in both windows (stocks rallied through strikes more often than
  the premium paid for). That is a statement about 2024-2026, not a rule: t -0.42 HOLDOUT, -1.73 TRAIN.

## Method

- Universe: point-in-time S&P 500 members on the entry date (`sp500_membership`), 470-528 names per window. Entries:
  first session of each ISO week. Windows: TRAIN 2024-02-05..2024-11-22 and 2026-02-02..2026-10-26 (127 entries in
  all), HOLDOUT 2025-01-06..2025-11-21. The spent short-put TEST window (2026) is in TRAIN, never in HOLDOUT; HOLDOUT
  overlaps no earlier study's test window. SPY/QQQ/SPX are not in the universe.
- Contract, as the screener picks it (`option_greeks_daily`): expiration nearest 30 DTE among those with >= 5 priced
  contracts of the kind (ties shorter), kept if 21-45 DTE (mean 31.3); contract with |delta| nearest 0.30 (kept if
  within 0.10; mean 0.298); close >= $0.10.
- Outcome: sold at 0.97 x bar close - $0.0065/share ($0.65/contract), settled at intrinsic from the underlying's raw
  close on the last session <= expiration. Dropped: split in life (11 HOLDOUT, 72-75 TRAIN per kind) or no bar within
  5 days of expiry (3-10).
- Features at the entry close: `iv_rank_daily` (iv30, rank and percentile over 365 days, >= 60 obs), rv20 = 20 log
  returns of `close_adj` x sqrt(252). Tercile cutpoints from TRAIN (e.g. `iv_pct_252` 0.50 / 0.81, `iv30` 0.28 / 0.39,
  `iv_rv` 1.00 / 1.30), applied unchanged to HOLDOUT.
- t: influence-function SE of the difference of two means, clustered by entry month (11 HOLDOUT months, 17-19 TRAIN).
  Placebo: each trade gets the same stock's feature value from a hash-chosen other entry week of the same window.

## Variant count

12 TRAIN cells (8 selection + 4 robustness), 2 features looked at on HOLDOUT once (the pick and S2, S2 fixed before
HOLDOUT). The full report ran three times on unchanged trade logic: run 1 stopped on a SQL typo before any HOLDOUT
table, run 2 printed HOLDOUT then stopped on a typo in the worst-month table, run 3 reproduced run 2 table for table.

## Caveats

- 2.8 years of option data and 11 HOLDOUT months: month-clustered t with ~11 clusters is fragile, and the placebo
  shows it. One crash (April 2025) is in HOLDOUT; no 2022-style bear market anywhere.
- Fills are daily last trades (not quotes, not synchronous with the 16:00 spot), with a flat 3% haircut. Hold to
  expiry only: no early close, no roll, no early assignment (covered calls through ex-dividend dates).
- Capture is heavy-tailed (worst trade -3,863% of premium: WBD calls before the Sept 2025 bid). Means are what a book
  earns, but they move a lot on a few names.
- Features use iv30 from `iv_daily` (ATM straddle approximation over bar closes), not quotes.
- Lake snapshot: 65,861 at the final clean-shell rerun (a weekly ingest ran during the study; every rerun matched).

## Rerun

```bash
.venv/bin/python research/premium_iv_filters/report.py              # full report, ~40 s, read-only
.venv/bin/python research/premium_iv_filters/report.py --headline   # the tables quoted above
.venv/bin/python research/premium_iv_filters/report.py --train-only # the 8-cell TRAIN selection only
```

`build.sql` is also the trade harness of [research/earnings_in_life/](../earnings_in_life/README.md): a change here
moves that study too. `--as-of` (default 2026-12-03) caps exits.
