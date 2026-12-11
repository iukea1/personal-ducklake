# Ex-dividend early-assignment risk on screener covered calls

**Question.** For the covered calls the screener proposes, how often does an ex-dividend date fall inside the
option's life with the call, on the last cum-dividend session, in the money and worth less in extrinsic value than
the dividend (the textbook early-exercise condition), and what does an early assignment cost the seller (dividend -
extrinsic)?

**Decision it feeds.** What `holdings_option_candidates` shows: act (add `ex_div_in_life` and an at-risk check),
note only (add `ex_div_in_life`), or nothing.

**Verdict: act, at the margin.** In the primary cell (0.30 delta, ~30 DTE) 7.2% of HOLDOUT calls with an ex-date in
life met the condition, at a mean cost of 95% of the premium received (TRAIN: 8.9%, 52%). Both clear the act bars
(>= 5% and >= 10%). But about 40% of those flags rest on a call last trade below intrinsic (a stale print); without
them HOLDOUT is 4.2% (note-only territory) and TRAIN 5.3%. Across all covered calls the expected drag is under 1% of
premium. A flag is cheap to compute, and for the user's holdings it matters for MSFT and SPY, not for AAPL, GOOGL,
META or NVDA.

The plan, fixed before any outcome query, is in [PLAN.md](PLAN.md).

## Headline (primary cell: |delta| nearest 0.30, expiration nearest 30 DTE)

| | HOLDOUT: non-S&P 500 payers | TRAIN: S&P 500 members |
|---|---|---|
| calls (tickers) | 36,542 (1,114) | 32,903 (417) |
| ex-date in life | 31.4% (11,462) | 35.2% (11,574) |
| ITM on the last cum-dividend session | 16.2% | 20.0% |
| call has a bar that session | 76.5% | 83.2% |
| **at risk (extrinsic < dividend)** | **7.17%** (822) | **8.87%** (1,027) |
| upper bound (ITM without a bar counted) | 9.28% | 10.47% |
| at risk, stale prints excluded (extrinsic >= 0) | 4.18% | 5.28% |
| **mean cost per at-risk call, % of premium** | **95.3%** | **52.2%** |
| dividend per at-risk call, % of premium | 104.3% | 56.6% |
| drag: total cost / total premium, all calls | 0.87% | 0.86% |
| condition one session earlier | 5.74% | 6.69% |
| condition on the ex-date (reference, no dividend at stake) | 3.61% | 5.10% |

Bars (PLAN.md): act = at-risk >= 5% of ex-date-in-life calls and cost >= 10% of premium, on HOLDOUT, with TRAIN in the
same bucket. Both halves land in "act".

All four screener cells:

| universe | delta | DTE | ex-date in life | at risk | cost % premium | drag % premium |
|---|---|---|---|---|---|---|
| non-S&P | 0.30 | 30 | 31.4% | 7.17% | 95.3 | 0.87 |
| non-S&P | 0.30 | 45 | 40.7% | 7.08% | 83.8 | 0.98 |
| non-S&P | 0.15 | 30 | 31.4% | 2.55% | 239.2 | 0.74 |
| non-S&P | 0.15 | 45 | 40.9% | 2.61% | 203.3 | 0.86 |
| S&P 500 | 0.30 | 30 | 35.2% | 8.87% | 52.2 | 0.86 |
| S&P 500 | 0.30 | 45 | 48.6% | 8.13% | 45.8 | 0.95 |
| S&P 500 | 0.15 | 30 | 35.3% | 3.31% | 120.5 | 0.78 |
| S&P 500 | 0.15 | 45 | 48.7% | 3.02% | 107.6 | 0.82 |

The user's holdings (all four cells pooled, ~570 calls each, descriptive):

| ticker | ex-date in life | at risk | stale excluded | cost % premium |
|---|---|---|---|---|
| MSFT | 45.3% | 8.9% (23) | 3.9% | 18.6 |
| SPY | 46.0% | 8.0% (21) | 6.5% | 43.1 |
| META | 37.9% | 1.4% (3) | 1.4% | 1.8 |
| GOOGL | 32.3% | 0.5% (1) | 0.5% | 5.5 |
| AAPL | 37.2% | 0.5% (1) | 0.5% | 6.5 |
| NVDA | 40.2% | 0% | 0% | - |

Risk rises with the dividend's size: primary cell, at-risk share by dividend / spot: < 0.25%: 1.3% (non-S&P) /
3.7% (S&P); 0.25-0.5%: 5.4% / 6.2%; 0.5-1%: 8.2% / 11.9%; >= 1%: 15.2% / 15.9%.

## Readings

- What to build if acted on: `ex_div_in_life` (next `dividends_clean` ex-date <= expiration) and an estimate of the
  extrinsic left on the day before it (e.g. the Black-Scholes time value at the ex-date with the contract's IV)
  compared with the dividend. A static flag on the dividend / spot ratio (>= 0.5% per payment) would cover 77%
  (HOLDOUT) and 71% (TRAIN) of the at-risk calls in the primary cell (from the bucket table above).
- HOLDOUT's high cost per event comes from option-income and leveraged ETFs with large distributions (NVDY, TSLY,
  CONY, AAPU, PLTY): ETFs are half of the HOLDOUT calls (5.9% at risk, cost 125% of premium) and operating companies
  8.5% at risk, cost 76%.

## Method

- Weekly entries (first session of each ISO week) 2024-02-05..2026-10-26 with expiries <= 2026-12-03. Calls of
  dividend payers (any `dividends_clean` ordinary or special applied cash event, ex-dates 2024-02..2027-01) with spot
  >= $10 and close >= $0.10. Contract: expiration nearest the target DTE with >= 5 priced calls (ties shorter; within
  0.7x-1.5x target), call with delta nearest the target (within 0.10). Splits in life dropped.
- Ex-date in life: the first ex-date in (entry, expiration]; the decision session is the one before it. Spot =
  raw close (`prices_adjusted`), call = bar close (`option_greeks_daily`), dividend = amount as paid.
- Windows: this is a covered-call question on S&P 500 single-stock options, the family whose 2025-01-06..2025-11-21
  HOLDOUT is spent. TRAIN is therefore S&P 500 members on the entry date over all dates (the spent window serves as
  training data only), and HOLDOUT is a disjoint universe that no study has used: optionable dividend payers that
  were not S&P 500 members on the entry date. Nothing was tuned on TRAIN.

## Variant count

4 cells, verdict on the pre-named primary cell. One descriptive column added after the first run (at risk with stale
prints excluded), which did not change the pre-set verdict but shows how close HOLDOUT sits to the 5% bar.

## Caveats

- A proxy, not assignments: the lake has no exercise data and open interest starts 2026-11. Real holders don't always
  exercise when they should, and market makers exercise when they can; this counts when exercise is rational.
- Call prices are last trades: 18-20% of in-the-money calls with a bar traded below intrinsic on the decision day
  (stale), which is why the strict column exists. Calls with no bar that day are only in the upper bound.
- The plan expected the ex-date control to be about 0; it isn't (3.6-5.1%), because deep in-the-money calls often show
  extrinsic below the dividend's size anyway. It is a reference for how much of the condition is depth, not timing.
- Lake snapshot 66,265 at the final clean-shell rerun (a weekly ingest was running; every rerun matched).

## Rerun

```bash
.venv/bin/python research/exdiv_assignment/report.py              # full report, ~40 s, read-only
.venv/bin/python research/exdiv_assignment/report.py --headline   # primary cell, buckets, all cells, holdings
```

`blog_extras.py` (descriptive, for the Ledgerlight blog post): at-risk share of in-the-money calls by depth and days
left, per-contract dollars, cost with the time value measured on the ex-date (median $20 vs $51 the day before, 1,442
calls), funds vs stocks, ordinary dividends only.

```bash
.venv/bin/python research/exdiv_assignment/blog_extras.py   # ~1 min, read-only
```

`report.py` reuses the SQL runner in `research/premium_iv_filters/report.py`. `--as-of` (default 2026-12-03) caps
expiries.
