# Insider cluster-buy event study

Update this when the study is rerun with changed parameters or new data (refresh the numbers from `report.py`
output, bump the run date) or when a lake table it reads is renamed. The index of all studies is
[docs/RESEARCH.md](../../docs/RESEARCH.md).

**Question:** do open-market insider purchases (3+ insiders buying within 30 days, or one buy of $250k+) predict
abnormal returns that the lake could trade, and is a weekly insider refresh worth keeping for that?
**Run:** 2026-12-05, prod lake read-only, last session 2026-12-03. **Decision:** no; keep the quarterly
`insider_bulk` cadence for descriptive use.

## Rerun

```bash
.venv/bin/python research/insider_clusters/report.py --headline   # ~15 s: the two headline tables + data latency
.venv/bin/python research/insider_clusters/report.py              # every table below (~20 s)
.venv/bin/python research/insider_clusters/report.py --sql-log /tmp/a3.sql   # also write each report query
```

- `report.py` attaches the prod lake READ_ONLY and sandboxed (`research/_lake.py` → `lakekit.reader.open`), runs
  `build.sql` into TEMP tables of its in-memory DuckDB, then computes every statistic in SQL over TEMP `results`.
  Nothing is written to the lake or kept locally. Safe from a worktree (it loads the main checkout's `.env`).
- `--as-of` (default `2026-12-03`) caps the price history, so no exit passes the published run's last session.
  Trade and event windows are literals in `build.sql` (trades 2015-09-01..2026-09-30, events from 2016-01-01).
- Reproducibility, checked 2026-12-05: a rerun from this folder matched the original output in every table (the only
  difference was tie order in a top-10 list, now sorted by ticker). SEC bulk files that arrive later for old quarters
  can move the counts slightly; rerun with a later `--as-of` to extend the 6-month sample.

## Verdict

**No usable post-filing signal at the lake's latency.** Entering at the close of the session after the filing date,
cluster buys, single large buys and random dates in the same stocks all trail SPY by similar amounts. At 3 months,
clusters beat the placebo by +1.6 pp (t ≈ 1.5); at 6 months by +0.2 pp (t ≈ 0.2). Against IWM the abnormal return
is about zero at 1-3 months and negative at 6 months.

**The information is priced within about one session.** From the filing-date close to the next open, cluster stocks
gap +1.0% and large-buy stocks +1.4% abnormal (hit rate 73-80%, month-clustered t > 18). The placebo gap is 0.0%. The
gap grew after 2023 (+1.3% clusters, +1.9% large buys). The day after adds only +0.26% / +0.34%. Only a same-day
Form 4 feed (EDGAR `accepted_at`) with pre-open or after-hours execution could capture it; nothing in the lake does.

**Data latency rules out trading use anyway.** `insider_activity` comes from SEC's quarterly Form 345 data sets, out
about 10 days after the filing's quarter ends (the rule Optlab's `insider_clusters` screen uses: `DATASET_LAG_DAYS` in
`backtest/optlab/universe.py`). For the tradable cluster events that is a median 49 days after filing (10th-90th
percentile 21-80; large buys 51, 22-76; `report.py` prints it last). An earlier version quoted 78 days: that measured
filing → `source_retrieved_at`, which is the 2026-12-06 bulk reload of every quarter, not a delivery delay. Purchases
are loaded through filings of 2026-09-30, while `sec_filings` already lists Form 4s through 2026-12-04. A weekly refresh adds no signal value.

**Recommendation:** don't keep a weekly insider refresh for signal purposes. Revisit only if someone builds a
real-time Form 4 parser and execution at the next open. This study does not judge the fundamentals tables
(`shares_outstanding`, EPS): they were used only for size buckets and serve `valuation_daily`/market cap elsewhere.

## Method

**Events** (`build.sql` steps 1-6):
- Source: `insider_activity` lines with `transaction_code='P'`, `acquired_disposed='A'` and `NOT is_duplicate`.
  Amendments and Form 5 repeats are collapsed. Future-dated lines are excluded. Transaction dates run 2015-09 to
  2026-09-30, which gives 339,922 lines.
- Date: each line is dated by its **filing date**: `min(sec_filings.filing_date)` per accession (forms 4, 4/A, 5, 5/A),
  collapsed across the issuer and owner listings. 99.99% of lines matched a filing.
- Dropped: lines filed more than 30 days after the trade (stale information, about 6%), lines dated after their
  filing, and lines of $500M or more (source typos).
- Owner type: the lake has **no officer/director/10%-owner relationship and no 10b5-1 flag**. As a proxy, an owner
  counts as a person unless its EDGAR name looks like an entity (LLC, LP, FUND, CAPITAL, PARTNERS, INC, ...). That
  leaves 34k person owners and 3.5k entities. The `cluster_all_owners` variant keeps the entities too.
- Cluster: a filing date on which at least 3 distinct person owners have filed purchases for the issuer within the
  trailing 30 calendar days. Each buying episode counts once: a qualifying date with no qualifying date in the prior
  90 days. The event date is the filing date of the third buyer.
- Single large buy: one person's filing with at least $250k of purchases, with the same 90-day de-duplication per
  issuer.
- Symbol: `insider_activity.ticker`, the issuer_links symbol whose price history covers the trade date (point in time).
- Placebo: for every event symbol, 5 random sessions per event (deterministic hash, 2016-01-04 to 2026-09-30), run
  through the same filters and return code.

**Tradability filters, known at signal time:**
- The last bar on or before the event date is at most 7 days old.
- Raw close is at least $5.
- 20-day average dollar volume is at least $1M.

**Returns:**
- Entry is the close of the **first session after the filing date**. This prevents any same-day look-ahead, even for
  filings accepted at 17:29 ET.
- Exits are 21, 63 and 126 sessions later.
- Main measure: compounded `prices_adjusted.return_tr_clean`, total return with suspect >45% jumps set to 0, minus
  SPY's return over the same window. A raw `close_tr` ratio variant is also reported.
- Delisted names: if the stock stopped trading before the exit and `delisting_returns` has a terminal event in the
  window, the terminal return is compounded in. Otherwise the last bar is used and the event is flagged censored.
- Sample window: events from 2016-01-01 whose exit is on or before 2026-12-03, the last session. That puts the last
  6-month events around 2026-06.

**Size:** market cap at the signal = the latest `shares_outstanding` filed **before** the event date (within 400 days)
× `close_adj`.

**Statistics:**
- Reported: mean, median, 1/99-winsorized mean, iid t, t clustered by event month, t clustered by event year, and hit
  rate. All are computed in SQL.
- Overlapping 3- and 6-month windows across months mean month clusters still overstate significance somewhat. Year
  clusters (11 clusters) are the conservative bound.

## Results

### Event counts by year

| Year | Clusters detected | Large buys detected | Clusters tradable (3m) | Large tradable (3m) | Placebo tradable (3m) |
|---|---|---|---|---|---|
| 2016 | 798 | 903 | 218 | 437 | 3,316 |
| 2017 | 695 | 893 | 237 | 479 | 3,609 |
| 2018 | 819 | 1,031 | 359 | 630 | 3,965 |
| 2019 | 807 | 928 | 311 | 567 | 4,209 |
| 2020 | 1,044 | 1,128 | 488 | 762 | 4,534 |
| 2021 | 713 | 1,114 | 366 | 731 | 5,834 |
| 2022 | 774 | 1,133 | 311 | 705 | 5,167 |
| 2023 | 708 | 932 | 279 | 568 | 4,635 |
| 2024 | 570 | 850 | 232 | 524 | 4,972 |
| 2025 | 611 | 1,032 | 330 | 695 | 5,405 |
| 2026 (to 09-30) | 481 | 900 | 243 | 576 | 4,220 |

Attrition at 6 months:

| Kind | Detected | Have a symbol | Priced at 6m | Tradable | Delisted in window | Censored |
|---|---|---|---|---|---|---|
| Clusters | 8,020 | 6,710 | 6,002 | 3,303 | 8 | 3 |
| Large buys | 10,844 | 9,231 | 8,387 | 6,495 | 15 | 7 |

About 16% of events have no issuer_links symbol, and the $5 / $1M filter removes about 45% of priced clusters.

### Main result: abnormal return vs SPY, tradable events

| Kind | Horizon | N | Mean % | Median % | Winsorized mean % | t (iid) | t (month cluster) | t (year cluster) | Hit % |
|---|---|---|---|---|---|---|---|---|---|
| Cluster | 1m | 3,394 | -0.61 | -0.67 | -0.74 | -2.43 | -1.05 | -1.06 | 46.7 |
| Cluster | 3m | 3,374 | -0.13 | -1.63 | -0.49 | -0.30 | -0.15 | -0.10 | 46.0 |
| Cluster | 6m | 3,303 | -2.92 | -4.68 | -3.46 | -4.59 | -3.00 | -1.39 | 42.3 |
| Large buy | 1m | 6,726 | -0.38 | -0.65 | -0.50 | -2.27 | -0.91 | -1.07 | 46.7 |
| Large buy | 3m | 6,674 | -0.33 | -1.51 | -0.58 | -1.11 | -0.51 | -0.27 | 46.2 |
| Large buy | 6m | 6,495 | -2.18 | -4.17 | -2.59 | -4.98 | -2.45 | -1.04 | 42.7 |
| Placebo | 1m | 50,432 | -0.58 | -0.90 | -0.67 | -9.55 | -2.31 | -1.98 | 45.6 |
| Placebo | 3m | 49,866 | -1.72 | -2.65 | -1.96 | -16.37 | -3.62 | -1.80 | 43.0 |
| Placebo | 6m | 48,146 | -3.13 | -5.43 | -3.64 | -19.53 | -4.29 | -1.57 | 40.1 |

The same stocks on random dates trail SPY by about 3% over 6 months (small caps against the S&P in 2016-26). That
placebo, not zero, is the right baseline.

### Events minus same-stock placebo

| Kind | Horizon | Event mean % | Placebo mean % | Difference (pp) | t of difference (month-clustered) |
|---|---|---|---|---|---|
| Cluster | 1m | -0.61 | -0.58 | -0.03 | -0.05 |
| Cluster | 3m | -0.13 | -1.72 | +1.58 | 1.54 |
| Cluster | 6m | -2.92 | -3.13 | +0.21 | 0.17 |
| Clusters incl. entities | 3m | 0.01 | -1.72 | +1.73 | 1.64 |
| Large buy | 1m | -0.38 | -0.58 | +0.20 | 0.41 |
| Large buy | 3m | -0.33 | -1.72 | +1.38 | 1.70 |
| Large buy | 6m | -2.18 | -3.13 | +0.94 | 0.82 |

Monthly equal-weight cohorts at 3 months (129 months; the windows overlap):

| Kind | Mean of cohort means % | Share of months positive |
|---|---|---|
| Cluster | -0.82 | 45% |
| Large buy | -0.48 | 46% |
| Placebo | -1.46 | 34% |

### Robustness

| Variant | Cluster 3m / 6m (mean %) | Large buy 3m / 6m | Placebo 3m / 6m |
|---|---|---|---|
| vs IWM instead of SPY | -0.01 / -1.65 | +0.02 / -0.94 | -0.86 / -1.47 |
| Raw close_tr (jumps kept) | +0.03 / -2.45 | -0.02 / -1.30 | -1.33 / -2.40 |
| No $5 / liquidity filter | -0.42 / -2.54 | -1.17 / -2.92 | -2.67 / -4.73 |
| Raw return, not market-adjusted | +5.11 / +6.38 | +4.10 / +6.14 | +2.02 / +4.50 |

Cluster events concentrate after selloffs. March 2020 alone holds many of them, with SPY averaging +9.3% over the
following 6 months against +7.6% for the placebo. That is why raw returns look good and abnormal returns don't.

### The announcement move: one session, not capturable at the lake's latency

Measured on the 1m rows, one per event:

| Kind | Signal close → next close, abnormal % (t month) | Overnight gap, close → open % (t month, hit %) | Next day, open → close % (t month) |
|---|---|---|---|
| Cluster | +1.23 (13.8) | +1.03 (18.7, 73.5%) | +0.26 (2.9) |
| Large buy | +1.74 (24.2) | +1.43 (24.7, 80.3%) | +0.34 (6.7) |
| Placebo | -0.03 | +0.01 (1.3, 49.5%) | -0.04 |

By era, the overnight gap was +0.89% for clusters and +1.18% for large buys in 2016-22. In 2023-26 it was +1.31% and
+1.89%. The move did not shrink.

### By size, 3m and 6m abnormal vs SPY (mean %)

| Size bucket | Cluster 3m | Cluster 6m | Large 3m | Large 6m | Placebo 3m | Placebo 6m |
|---|---|---|---|---|---|---|
| Micro, under $300M | -0.77 (n=381) | -2.78 | -3.58 | -8.08 | -4.19 | -5.40 |
| Small, $300M-2B | +0.84 (n=1,354) | -0.54 | +1.05 | +1.16 | -1.29 | -2.76 |
| Mid, $2-10B | +0.10 (n=710) | -2.95 | +0.08 | -1.57 | -1.76 | -3.50 |
| Large, over $10B | -0.32 (n=286) | -2.74 | -0.49 | -1.73 | -1.28 | -2.40 |
| Unknown (no shares filing within 400 days) | -1.97 (n=643) | -8.09 | -2.27 | -8.31 | -2.15 | -3.14 |

Small caps beat their own placebo by about 2 pp at 3 months. That is the most favorable cell, and its t is still
only about 1 (month cluster 0.8-1.2). Events with no shares_outstanding filing, mostly foreign filers, SPACs and new
listings, are the worst group.

### More buyers isn't better

Cluster 6-month abnormal by number of buyers: 3 buyers -2.0%, 4 buyers -2.7%, 5 or more -6.5% (n=587,
month-clustered t -4.6). Large buys inside a cluster episode did -4.5% at 6 months, against -1.4% for large buys
alone. Heavy insider buying clusters in falling stocks that keep falling.

### Stability by year, cluster 6m abnormal (mean %)

| 2016 | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 (H1) |
|---|---|---|---|---|---|---|---|---|---|---|
| +8.3 | -2.1 | -1.2 | -11.2 | +4.8 | -13.6 | -2.3 | -6.2 | -4.9 | -2.8 | +0.5 |

Placebo by year runs nearly in lockstep: 2016 +2.7, 2019 -7.1, 2020 +11.9, 2021 -11.5. The year effect is
small-cap-versus-SPY regime, not insider information.

## Sanity checks

| Check | Result |
|---|---|
| Point in time | Entry is after the event date in every row (0 violations). The signal bar is never after the event date (0). The shares_outstanding filing is always before the event date (0). Exit is always after entry (0). |
| Filing dates | No accession has more than one distinct filing_date in sec_filings (0). Using the filing date rather than the trade date shifts events by a median 2 days and a 90th percentile of 7 days. |
| Duplicates | Each event key (kind, issuer, date) is unique. `is_duplicate` removes amendment repeats. 293 same-owner/date/value lines still appear in two accessions (0.09%, negligible). |
| Survivorship | Delisted names are included: the symbol is point in time (issuer_links covers delisted CIKs) and terminal returns come from `delisting_returns`. Only 8 cluster events and 15 large buys hit a terminal event within 6 months, and only 3 and 7 are censored. However, about 16% of events have no linked symbol, and about 10% more have no price bars or fall past the 6-month cutoff. Those dropped names skew toward delisted and OTC issuers, so if anything the results are tilted toward survivors. |
| Outliers | The largest 6-month cluster returns (PRPL, APPS, HIBB, CWH after March 2020) are real. ARCT and OVV show a real crash day being zeroed by `return_tr_clean`; the raw-close_tr variant gives the same conclusions. |

## Caveats

- **No role and no 10b5-1 data.** The officer/director/10%-owner role and the 10b5-1 footnote aren't stored. The
  owner filter is a name-based proxy, and including entities changes nothing (see `cluster_all_owners`). Few P
  transactions fall under 10b5-1 plans, but it can't be checked.
- **Day-level timing only.** The filing date is used, not `accepted_at`. Filings accepted before 15:30 ET could have
  been bought at that day's close, and part of the gap measured here could be captured. Exploiting that still needs a
  same-day feed.
- **Benchmarks are SPY and IWM only.** There are no factor or industry adjustments. The same-stock placebo is the main
  control for stock and size characteristics. The overlap of 6-month windows makes month-clustered t-stats optimistic.
- **Short sample for recent years.** 2026 events count only through June at the 6-month horizon and through September
  at 1 month.
- **Pre-2023 prices.** Closes can be extended-hours prints, and opens may include pre-market trades. This affects the
  gap/intraday split, not the multi-month results.
