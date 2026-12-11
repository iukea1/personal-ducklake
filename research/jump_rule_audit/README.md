# Audit of the `suspect_jump` rule

**Question.** `prices_adjusted.return_tr_clean` zeroes every day with abs(return_tr) > 45% (`suspect_jump`). How often
is a zeroed day a real move rather than an unrecorded split or a bad print, and does a same-day volume test tell them
apart?

**Decision it feeds.** Keep the rule, change it to a volume-confirmed version, or tighten (keep the rule and list
real-looking days for review). The rule lives in `stock_lake/core/lake_views.py`; changing it is a lake-change, not
part of this study.

**Verdict: tighten.** Real moves are about half of the flagged days that can be labeled (HOLDOUT 1,549 real vs 1,706
not real), but no volume rule separates them: every candidate that keeps most real moves also keeps 39-47% of the
splits and bad prints (bar: <= 2%). The pre-committed pick is therefore R0, today's rule, and it misses the recall bar
by construction. Keep zeroing; list the real-looking days so a backtest that needs them can opt in.

The plan (labels, candidate rules, criterion, bars), fixed before any label-vs-rule query, is in [PLAN.md](PLAN.md).

## Headline

Labels (both halves; 30,912 flagged days 2016-01-05..2026-12-03, 5,156 symbols, 83% on closes under $5):

| label | TRAIN half | HOLDOUT half | of which close >= $5 (HOLDOUT) |
|---|---|---|---|
| REAL (cover-page shares within 15%, no next-day revert) | 1,573 | 1,549 | 547 |
| BAD (next close back within 15% of the previous close) | 1,669 | 1,642 | 111 |
| SPLIT (shares moved inversely to price) | 61 | 64 | 14 |
| ADJ (raw price smooth, jump only in adjustment) | 0 | 0 | 0 |
| GAP (no traded bar in the 40 days before) | 245 | 262 | 196 |
| UNKNOWN (no bracketing share counts within 200 days) | 11,847 | 12,000 | 1,781 |

Candidate rules (keep = not zeroed; vr = jump-day volume / median of the 20 prior sessions):

| rule | TRAIN recall | TRAIN leak | **HOLDOUT recall** | **HOLDOUT leak (95% hi)** | HOLDOUT unknown kept |
|---|---|---|---|---|---|
| R0: zero all (today) | 0% | 0% | **0%** | **0% (0.22%)** | 0% |
| R1: keep if vr >= 3 | 96.3% | 46.6% | 95.9% | 46.5% (48.9%) | 66.3% |
| R2: keep if vr >= 5 | 94.0% | 38.8% | 93.4% | 39.0% (41.4%) | 59.6% |
| R3: vr >= 3 and previous close >= $5 | 29.8% | 4.7% | 29.7% | 4.6% (5.7%) | 10.0% |
| R4: vr >= 3 and raw move >= 0.2 log | 96.3% | 46.6% | 95.9% | 46.5% (48.9%) | 66.3% |

Recall = share of REAL days kept; leak = share of not-real days (BAD + SPLIT + ADJ) kept. Pick rule: highest TRAIN
recall with leak <= 2%; none qualified, so R0. R4 equals R1 because no flagged day is an ADJ day. On closes >= $5
(HOLDOUT, descriptive) R1 keeps 96% of real days and 82% of not-real days: volume does not separate them there either.

Why volume fails: real moves have a median vr of 59, but so do the unrecorded splits (median 54; R1 keeps 85-95% of
them), and the bad prints are spread from 0.1 to 100 (R1 keeps 43-45%). Many BAD days are real one-day spikes on huge
volume that reverse the next session (pump-and-dump in pennies).

Impact of R0 on REAL days (both halves): 1,127 days on closes >= $5 (sum of abs log returns 720) and 1,995 penny days
(1,366) are zeroed. MRNA 2026-08-19 (+177%, vr 39, shares +1.3%) is labeled REAL and would be kept by every candidate.

## Readings

- The rule's description ("usually a reverse split nobody recorded") overstates the splits: among labeled days, the
  cover-page check finds 125 unrecorded splits against 3,122 real moves and 3,311 spike-and-reverts. Most flagged days
  (77%) can't be labeled from share counts.
- What a change would need: a second, independent confirmation (cover-page shares, an 8-K or news, minute bars from
  2024) rather than volume. That is a lake-change: for example a `data_issues` info row or an opt-in column for
  flagged days with stable share counts and no next-day revert.

## Method

- Population: every `prices_adjusted` row with `suspect_jump` up to 2026-12-03. Neighbours: traded bars 40 calendar
  days before to 10 after. Raw closes for the labels, raw volume for the rules.
- Truth labels (PLAN.md, applied in order): GAP, ADJ, BAD, SPLIT, REAL, UNKNOWN. Share counts:
  `shares_outstanding` cover-page rows (`shares_source = 'dei'`, `shares_reported` as filed, dated by `as_of`), the
  latest before and the earliest on or after the day, each within 200 days.
- Halves: abs(hash(symbol)) % 2 (TRAIN even, HOLDOUT odd); all dates in both. No earlier study tested price-cleaning
  rules, so no window is spent for this question.

## Variant count

5 rules on TRAIN, scored once on HOLDOUT. One label fix after the first full run: days with no previous traded bar
within 40 days had no raw move and fell through to REAL; they are now GAP (507 days). It moved REAL by 20 days and
every recall by under 1 pp; leak and the pick were unchanged. One earlier run stopped on a SQL error before any
table.

## Caveats

- Labels come from SEC cover-page counts, which lag (quarterly) and can already reflect a split in the "before"
  filing; a real move with a large offering in the same window is labeled SPLIT or UNKNOWN; an unrecorded spin-off
  or special dividend (shares unchanged) is labeled REAL. Eyeball checks of the largest REAL days: GLSI 2020-12-09,
  KOSS 2021-01-27, INKT 2025-07-11 look real; VERO 2019-11-08 (vr 0.5, merger with a reverse split) does not.
- BAD mixes bad prints with real one-day round trips; zeroing both legs of a round trip is harmless, so the leak
  figures overstate harm for BAD days. SPLIT leaks alone (85-95% under R1) already sink every volume rule.
- Lake snapshot 66,265 at the final clean-shell rerun (a weekly ingest was running; every rerun matched).

## Rerun

```bash
.venv/bin/python research/jump_rule_audit/report.py              # full report, ~10 s, read-only
.venv/bin/python research/jump_rule_audit/report.py --headline   # labels, rules, pick, HOLDOUT
```

`report.py` reuses the SQL runner in `research/premium_iv_filters/report.py`. `--as-of` (default 2026-12-03) caps the
flagged days.
