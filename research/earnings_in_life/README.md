# Earnings inside a short option's life

**Question.** For the screener's short options (S&P 500 single names, ~30 DTE, 0.30 delta, sold at the bar close,
held to expiry), does a life that spans an earnings reaction session change the outcome per dollar of premium,
against the same names' other trades?

**Decision it feeds.** What `holdings_option_candidates` does with `earnings_in_life`: exclude those expirations,
prefer them, or keep it as a flag (status quo).

**Verdict: flag only (status quo), both kinds.** HOLDOUT within-ticker differences are -20.3 pp for covered calls
(t -0.88) and +11.7 pp for short puts (t 0.43), short of the +-10 pp with |t| >= 2 bars, and the fake-earnings
placebo moved by up to 22 pp, so the noise floor is about the size of the effect. The call side has the same sign in
both windows (TRAIN -26.7 pp, t -2.62): worth a forward check, not a rule.

The plan (every slot, written before the first outcome query) and one clarification (also before it) are in
[PLAN.md](PLAN.md).

## Headline (0.30 delta; capture = net P&L / premium, mean; t clustered by entry month)

| | window | calls (covered-call leg) | puts |
|---|---|---|---|
| **in life - other, within ticker** | **HOLDOUT** | **-20.3 pp (t -0.88)**, n 5,447 / 7,767 | **+11.7 pp (t 0.43)**, n 5,072 / 7,467 |
| | TRAIN | -26.7 pp (t -2.62), n 8,861 / 14,245 | +2.7 pp (t 0.20), n 8,182 / 13,483 |
| raw (no demeaning) | HOLDOUT | -19.9 pp (t -0.86) | +12.2 pp (t 0.43) |
| | TRAIN | -26.3 pp (t -2.42) | +1.5 pp (t 0.11) |
| placebo: fake report 32 sessions later, vs neither | HOLDOUT | +6.1 pp (t 0.41) | -22.4 pp (t -1.14) |
| | TRAIN | +8.9 pp (t 0.85) | -16.5 pp (t -2.05) |
| TRAIN robustness, 0.20 delta | TRAIN | -34.7 pp (t -2.72) | -2.1 pp (t -0.14) |

Mean capture by group:

| window | kind | in life | other | worst trade (in life) |
|---|---|---|---|---|
| HOLDOUT | calls | -19.0% (win 75.0%) | +0.9% (78.5%) | -2,444% |
| HOLDOUT | puts | +13.4% (77.7%) | +1.2% (77.6%) | -2,402% |
| TRAIN | calls | -32.4% (74.9%) | -6.1% (77.6%) | -3,621% |
| TRAIN | puts | +11.1% (77.8%) | +9.6% (76.5%) | -1,903% |

In-life options are richer (HOLDOUT calls 2.01% of spot vs 1.58%, IV 38.5 vs 29.9; puts 2.54% vs 1.90%, IV 42.2 vs
32.5) and that extra premium roughly paid for the report on puts, but not on calls. About 40% of 30-DTE trades span
a report.

**Mechanism (descriptive): the report-night straddle.** ATM straddle on the first expiry after the report, sold at
the last close before it, bought back at the reaction-session close:

| window | events | implied move (median) | realized move (median) | mean realized / mean implied | move beat implied | short straddle gross | net of 3% per fill | t |
|---|---|---|---|---|---|---|---|---|
| HOLDOUT | 1,170 (397 names) | 5.69% | 3.78% | 0.84 | 32.6% | +26.6 bp | -12.4 bp | -0.64 |
| TRAIN | 1,950 (461 names) | 5.66% | 4.03% | 0.85 | 35.2% | +16.6 bp | -23.2 bp | -2.97 |

Report-night implied moves run ~15-19% above realized moves, but the gross edge (17-27 bp of spot) is smaller than a
3% slippage on four fills. Selling earnings vol at daily last-trade prices is not a free edge after costs.

## Readings

- Covered calls through a report lost more per premium than other covered calls in both windows (a beat or a squeeze
  can run a stock well past a 0.30-delta strike in one session), but the placebo moved puts by 17-22 pp with no
  report at all, so 20-27 pp on calls is not yet distinguishable from noise.
- Short puts through a report did not do worse: the richer premium about covered the gaps.
- Forward rule if you want to act on the call side: keep logging covered calls with and without `earnings_in_life`
  from 2026-12-04 and recheck the -10 pp / t <= -2 bar on that unspent data.

## Method

- Trades: the shared harness in `research/premium_iv_filters/build.sql` (same universe, windows, contract rule, costs,
  exits). Kept: tickers with a Yahoo earnings event within 120 days of entry (dropped 166-307 trades per window and
  kind). `in_life` = an `earnings_latest.reaction_session` in (entry, expiration].
- Within ticker: capture minus its ticker x kind x target x window mean. t: influence-function SE of the difference,
  clustered by entry month (11 HOLDOUT, 19 TRAIN).
- Placebo: fake reaction sessions 32 sessions after each real one; compared among trades with no real report in life.
- Straddle: strike within 5% of spot with both legs traded, expiry within 14 days after the reaction session
  (mean 2.8-3.0 days), realized move from raw `prices_adjusted` closes; events with a split before expiry dropped.

## Variant count

6 TRAIN cells (2 primary, 2 raw, 2 at 0.20 delta); HOLDOUT looked at once (primary, raw and placebo in the same
run). The report ran twice: run 2 only fixed the units of a descriptive per-notional table and added the gross
straddle column; every primary, control and mechanism number matched run 1.

## Caveats

- Earnings dates are Yahoo's realized dates, not the schedule known at entry (mild look-ahead; most dates are set
  2-4 weeks ahead and the quarterly cadence is predictable). Yahoo covers symbols still fetched today, so names that
  left the index may lack history (the coverage filter drops them rather than calling them report-free).
- Same data limits as the IV-filter study: 2.8 years, 11 HOLDOUT months, bar-close fills, hold to expiry, no early
  assignment, heavy tails.
- Straddle closes are last trades, not synchronous with the stock close; 3% per fill is a guess for single names.
- Lake snapshot: 65,861 at the final clean-shell rerun (a weekly ingest ran during the study; every rerun matched).

## Rerun

```bash
.venv/bin/python research/earnings_in_life/report.py              # full report, ~40 s, read-only
.venv/bin/python research/earnings_in_life/report.py --headline   # the tables quoted above
```

Runs `research/premium_iv_filters/build.sql` (the trade harness) first, then `build.sql` here. `--as-of` (default
2026-12-03) caps exits.
