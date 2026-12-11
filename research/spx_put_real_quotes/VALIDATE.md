# Validating the real-quote SPX put study

For an independent reviewer: how to reproduce every table, what Optlab assumes, and what each decision may see. The
menu, windows and criterion were fixed in [PLAN.md](PLAN.md) before any run (amendments dated there). Results:
[README.md](README.md). Optlab's quote mode is documented in `backtest/docs/DEBUGGING.md` §4v and the source table in
`docs/DEBUGGING.md` §27.

## Reproduce

From the repo root of a checkout with `backtest/.env` (a worktree: link it). Optlab reads the lake READ_ONLY. Runs
take 10-70 s each; keep `-j` ≤ 2 and `DUCKDB_MEMORY_LIMIT` ≤ 6GB. `RQ` is any scratch folder (the payloads are not
kept in git: they carry our fills and marks, which are derived from licensed quotes).

```bash
export DUCKDB_MEMORY_LIMIT=6GB; P=.venv/bin/python; D=research/spx_put_real_quotes; RQ=/tmp/rq
$P $D/make_specs.py                                             # configs/spec_*.json from the PLAN menu
$P $D/harness.py $D/configs/spec_train.json $RQ/train -j 2      # 41 TRAIN runs (~8 min)
$P $D/report.py $RQ pick                                        # pick.json (criterion in PLAN)
$P $D/make_specs.py                                             # adds spec_holdout_pick.json / spec_sens.json
$P $D/harness.py $D/configs/spec_holdout_pick.json $RQ/holdout -j 1
$P $D/harness.py $D/configs/spec_holdout_controls.json $RQ/holdout -j 2
$P $D/harness.py $D/configs/spec_sens.json $RQ/sens -j 2
$P $D/harness.py $D/configs/spec_r1.json $RQ/r1 -j 1
$P $D/report.py $RQ all                                         # variants.csv, monthly.csv, trades.csv, r1_compare.csv
$P $D/report.py $RQ journal                                     # spread_by_year.csv, zero_volume_fills.csv
```

There is no lake snapshot pin; each payload records `lake_snapshot` (in `variants.csv`).

## Files

| file | grain | content |
|---|---|---|
| `configs/base.json` | | the fixed rule (PLAN "Engine and fixed rule") |
| `configs/spec_*.json` | one entry per run | name `WINDOW_DD_rule`, window, dotted overrides of `base.json` |
| `variants.csv` | one row per run | means/medians over included months, P(≥ $10k / $15k), T12, losing share, worst month, max DD ($, daily), margin calls, peak BP use, spread paid, deferred exits, no-bid skips, AM/PM settlements, rolls, `ok`, `candidate` |
| `monthly.csv` | run × month | `net` (realized), `cash`, `econ` (Optlab `options_monthly`), `gross_premium` (credit of entries opened that month at the bid, net credit for spreads), roll fields, `margin_peak` (max daily requirement / equity), `excluded` (source-gap month) |
| `trades.csv` | one row per position | HOLDOUT pick and base 16Δ: our fills (`entry_premium` = bid sold, `exit_cost` = ask paid or settlement), contracts (OCC-style ids built by Optlab), P&L, fees, exit reason, roll chain fields. No vendor quote rows |
| `spread_by_year.csv` | run × year | Σ \|fill − mid\| × contracts × 100 from the journal's fill rows, as $ and as % of premium at the mid |
| `zero_volume_fills.csv` | run | entry fills on a strike with vendor volume 0 that session |
| `r1_compare.csv` | month | base 16Δ real quotes (2013-2023 run) vs round 1's model (engine B, S1, PM 15%, 16Δ, HOLDOUT) |
| `pick.json` | | the TRAIN pick, runner-up, how many candidates qualified |

## Assumptions

- **Fills (Optlab quote mode):** entry sells the short put at the 16:00 bid (a spread buys the wing at the ask);
  exits buy back at the ask; marks at the mid floored at intrinsic. A bid of 0 never fills. A leg with no quote keeps
  its last mark; its exit waits for the next quoted session. AM monthlies settle at the SPX open of the settlement
  morning (proxy for the SOQ; stale opens fall back to the prior close), SPXW at the close. No extra slippage.
  Commission $1.25 per contract per leg per fill (no % fee).
- **Selection:** weekly (first session of the week), expiry nearest 45 DTE in 35-55, any expiry; strike by
  Black-Scholes |delta| from the mid nearest the target, miss ≤ max(0.02, 0.25 × δ); vendor volume not required.
- **Exits:** take profit when the executable buy-back (ask) ≤ (1 − TP) × credit; stop when the ask-side loss ≥
  `stop_loss_pct` × credit (the put at 2× / 3× the credit); else close at 21 calendar DTE; all at the close.
- **Margin:** PM requirement per position = worst loss over the FINRA 4210(g) grid (−8%..+6%, 10 points) plus a −15%
  house point, IV held (vendor IV of the day where present), at least $37.50 per contract. Buying power = equity.
  Margin call = requirement > equity → buy back largest requirement first. Sensitivity `RULEGRID`: no house point.
- **Sizing:** S1 VIX steps (entry close's VIX) → target requirement share; tranche = max(target/3, one contract),
  capped by target − used; `mart` × 2^losses with a 35% ceiling; `anti` ÷ 2^losses (≤ 3 steps, ≥ 1 contract);
  `cap35` = the 35% ceiling without doubling (amendment 1). `premium: money_market`: realized P&L sits in a money
  market outside sizing (rounds 1-2 withdrew it).
- **Rolls (`uroll`):** at the first close with DTE ≤ 21, if the buy-back at the ask ≥ the credit: buy back and sell
  the same strike at the expiry nearest 45 DTE in 30-60 (nearest strike below if absent), same contracts up to the
  35% cap, at most 3 rolls; profitable positions close at 21 DTE.
- **Months:** monthly statistics leave out months with fewer than 15 quoted sessions (2014-01..12 and 2021-01..06
  have none); their P&L stays in totals and max DD. T12 rolls over consecutive included months inside a window.
  Max DD = worst fall of daily equity (= $1M + cumulative options P&L; no interest) from its running peak.

## Hand checks

```sql
-- an entry at the bid and its exit at the ask (pick any trades.csv row; contract SPXW200424P02275000 style)
SELECT quote_date, expiration, strike, kind, bid, ask, mid, settlement_inferred FROM lake.optionsdx_spx_quotes
WHERE kind = 'P' AND expiration = DATE '<expiration>' AND strike = <strike> AND quote_date IN ('<entry>', '<exit>');
-- quoted sessions per month (the excluded months)
SELECT strftime(quote_date, '%Y-%m') m, count(DISTINCT quote_date) FROM lake.optionsdx_spx_quotes GROUP BY 1 ORDER BY 1;
```
`entry_premium` must equal that row's bid on the entry date; a non-settlement `exit_cost` the ask on the exit date.
Done 2026-12-07 on the pick's March 2020 trades: SPX200320P03020000 sold 2020-02-03 at bid 21.10, bought 2020-02-28
at ask 150.40; SPXW200409P02940000 (4 contracts) sold 2020-02-24 at bid 27.10, bought 2020-03-19 at ask 540.40 →
(27.10 − 540.40) × 4 × 100 − 8 fills × $1.25 = −$205,330 = `trades.csv` `pnl`.

## No look-ahead

| decision | data | when |
|---|---|---|
| entry, strike, expiry, size | that session's 16:00 quotes (mid for delta, bid for the fill), VIX close, equity and requirement at that close | fill at that close |
| TP / stop / 21 DTE / roll | that session's ask (buy-back) and the position's entry credit | fill at that close |
| martingale / anti multiplier | P&L of positions (or whole roll chains) already closed | next entry |
| settlement | the settlement morning's SPX open (AM) or close (PM), known at settlement | that session |
| pick | TRAIN 2010-2017 only | HOLDOUT run once afterwards |

Same-close decisions and fills assume acting at 16:00 on 16:00 information (Optlab's convention). Round 1's skew fit
used only in the comparison table, not in any decision.
