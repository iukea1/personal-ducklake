# Validating the SPX put-defense study

For an independent reviewer: how to reproduce every table, what the simulator assumes, and what each decision is
allowed to see. The rule menu and the selection rule were fixed in [PLAN.md](PLAN.md) before any run; four dated
amendments are logged there (the 4th applies an independent validation's fixes). Results: [README.md](README.md).
The study compares rules under fixed assumptions; its absolute dollars are not a forecast (README, top box).

## Reproduce

From the repo root of a checkout (a worktree uses the main checkout's `.venv`; the lake is attached read-only by
`research/_lake.py`). Keep `DUCKDB_MEMORY_LIMIT` ≤ 6GB; run the phases one at a time.

```bash
export DUCKDB_MEMORY_LIMIT=6GB
P=.venv/bin/python; S=research/spx_put_defense/defense.py
$P $S regress   # ~30 s. Base rule 2024-02-01..2026-12-03, intrinsic floor off, partial month included, vs
                #        round 1 engine A SPY S1: must print "regression OK"; also prints the floor's effect
$P $S train     # ~30 s. 84 TRAIN runs -> variants/monthly/trades.csv (phase train), pick.json
$P $S holdout   # ~15 s. The pick + 4 controls (base, cap35, mart, anti) on SPY HOLDOUT; pick, base, cap35 on SPX
$P $S stress    # ~30 s. Model appendix: 3 crash windows x 4 rules + 104 rolling 12-month starts -> stress.csv
$P $S roll      # ~25 s. Amendment 3 (user roll rule): 12 variants on TRAIN and HOLDOUT, uroll 16 on SPX
$P $S rollstress  # ~70 s. Amendment 3 in the model appendix -> stress_roll.csv
$P $S report    # every table in the README, from the CSVs
```

Each phase rewrites only its own rows (`phase` column) in `variants.csv`, `monthly.csv` and `trades.csv`. The
README's numbers come from `report`. There is no lake snapshot pin: a refresh of `option_greeks_daily` /
`option_bars_clean` for 2024-2026 can move engine A results; `regress` is the first thing to check.

Checks worth doing by hand:
- `regress` reproduces round 1 to the cent (round 1's `research/spx_put_income/summary.csv`), with the intrinsic
  floor off and 2026-12 included, which is how round 1 computed.
- Reprice a trade: pick any `trades.csv` row with a real contract and read
  `SELECT trade_date, close FROM lake.option_greeks_daily WHERE contract = '<short_contract>' AND trade_date IN
  (DATE '<entry_date>', DATE '<exit_date>')`. `short_entry_close` and `short_exit_close` must equal those closes
  (a missing exit-day bar means the exit was marked by BS at the contract's last IV, floored at intrinsic:
  `short_exit_source = model`, and the exit close is not in the table). Fills: entry = close − max(2% × close,
  $0.005 SPY / $0.05 SPX); exit = raw + the same.
- P&L of a naked trade = (`net_credit` − `close_cost`) × 100 × 10 (SPY units) × `units` − `fees`.
- Round 1 cross-checked the same real-price engine against Optlab trade by trade (`research/spx_put_income/
  README.md` §1: 24/25 SPX and 105/112 SPY trades identical in contract, fill and exit date).

## Files

| file | grain | key columns |
|---|---|---|
| `variants.csv` | one row per run | `run` (engine-underlying \| window \| delta \| variant), `phase`, `candidate` (true = eligible for the pick; false = intraday sensitivity or the `cap35` control; HOLDOUT: pick/control), summary stats over full months (`partial_months_excluded`), `model_exits`, `info` (skip / block / breaker / roll counters, JSON) |
| `monthly.csv` | run × month | `gross` (short leg credit after slippage, roll credits included), `net_credit` (spread net), `net` = **realized view** (P&L of trades closed that month; a roll realizes the old leg), `cash` = **cash view** (credits received incl. roll credits − buybacks paid − fees), `mtm` = **economic view** (change in realized + open marks), `cash_end_debit` (buyback value of positions open at the last full month's end, debited there), `cash_carry` (the same amount credited back in a trailing partial month), `sessions`, `partial` (fewer than 15 sessions: left out of every monthly statistic), `roll_credit`, `rolls`, `liab_end` / `rolled_liab_end` (month-end buyback value of all / rolled positions), `rolled_open_end`, `margin_end`, `interest`, `peak_margin`, `margin_calls`, `days_over_cap`, `contracts`, `ruin` |
| `trades.csv` | one row per closed leg | contracts, strikes, entry/exit dates, entry close and fill, exit close, exit raw price (the intraday level when a level fill) and fill, `short_exit_source` / `wing_exit_source` (`close` = that session's print, `model` = BS at the last IV floored at intrinsic, `intraday_level`), wing legs, `units` (SPX-equivalent), `native_contracts_per_leg`, `exit_reason`, `fees`, `pnl`, `sizing_mult` (martingale / anti multiplier at entry); roll fields: `chain_id`, `leg_no` (0 = the original sale), `roll_reason`, `buyback` ($), `exit_fee`, `new_credit` ($ of the replacement leg), `net_roll_credit` (new credit − buyback − both fills' fees), `rolled_units`, `new_contract`, `strike_changed`, `chain_credit_cum`, `chain_pnl_cum` |
| `stress.csv` | model appendix | per rule: crash-window rows and the rolling-start probabilities |
| `stress_roll.csv` | roll appendix | per roll variant: crash month realized / cash / economic P&L, month-end liability of rolled chains and of all positions, margin, chain counts; rolling-start probabilities |
| `pick.json` | | the pick (fixed: martingale 16Δ, amendment 4), its constraint status, the combinations chosen per delta, run counts, and `top_now` (what the ranking gives on this run) |

Positions still open at a window's end are not in `trades.csv` and their P&L is in no month's `net` (only in
`mtm` / max DD, and the cash view's end debit). Over a window Σ `cash` = Σ `mtm`, so their means match; they differ
month by month.

## Assumptions

- **Data:** engine A = each contract's daily close, IV and delta from `lake.option_greeks_daily` (BS on the last
  trade), with entry-day volume and the day's open/high/low from `lake.option_bars_clean`. SPY 2024-02-01 onward
  (the earliest option bar in the lake), mapped to SPX: 1 unit = 10 SPY contracts, all $ × 1,000 per point. SPX
  direct from 2026-03-02 (first 30-60 DTE SPX puts). VIX, VIX3M from `lake.market_regime_daily`; 1M bill from
  `lake.rates_daily`.
- **Entries:** first session of each ISO week, at that session's close. Expiry: the listed one nearest 45 calendar
  days within 35-55 (earlier on a tie). Short strike: |delta| nearest the target among puts with volume ≥ 10 and an
  IV; skipped if it misses by more than max(0.02, 0.25 × target). Wing (spreads): same expiry, strike below the
  short, |delta| nearest 0.05 / 0.10 with the same tolerance; no wing → no entry.
- **Fills:** at the daily close (no quotes). Slippage per leg per fill = max(2% of price, $0.05 SPX-equivalent)
  against you; fee 1% of each leg's fill × multiplier per fill. A wing is sold back at max(close − slippage, 0).
- **Exits, tested at each close in this order:** price stop (short-leg close, or the spread's net close, ≥ k ×
  entry net credit), delta stop (short |delta| from the day's greeks row, or BS at the last IV without a bar),
  take profit (value ≤ (1 − x) × credit), 21 calendar DTE (close, or close and roll). A test that fires fills at the
  same close + slippage. **Intraday sensitivity** (`@intraday`, naked only): stop when the short's daily high ≥ k ×
  credit, filled at max(level, open); else take profit when the low ≤ the level, filled at min(level, open); a day
  without a high/low falls back to the close tests. Optlab's `trigger: intraday` rule.
- **Marks:** the day's close; no bar that day → BS at the leg's last IV with that day's spot, r, q, floored at
  max(K − S, 0). A spread with a model-marked leg is at least its intrinsic spread. The model engine's marks and
  roll prices take the same floor (amendment 4c).
- **Margin (PM proxy):** requirement per position = max(Σ legs' value at spot × 0.85 at their current IVs − current
  value, 0) × multiplier × units; each leg's stressed value is floored at its intrinsic at spot × 0.85. Buying
  power = equity. A margin call is requirement > equity at a close: positions
  are bought back at that close, largest requirement first, until requirement ≤ equity.
- **Sizing:** target = S1 share of equity by the entry close's VIX (< 15: 20%, 15-20: 25%, 20-30: 30%, ≥ 30: 35%).
  Base tranche budget = min(target − current requirement, max(target / 3, one unit's requirement)); units =
  floor(budget / one unit's requirement). Martingale: max(target / 3, unit) × 2^n, capped by 35% × equity − current
  requirement (n = consecutive losing closed trades, any position; reset by a win). `cap35` (control): the base
  budget max(target / 3, unit) with martingale's cap, 35% × equity − current requirement, and no doubling. Anti:
  max(budget × max(0.5^n, 1/8), one unit), capped by the target. Roll: the same units, capped by 35% × equity −
  current requirement.
- **Entry defenses:** `contango` blocks when VIX ≥ VIX3M at the entry close (VIX3M missing → no block).
  `vixjump` blocks when any of the last 5 sessions (the entry session included) had a one-session VIX rise > 20%.
  `ddXX`: no entries or rolls while cumulative mark-to-market P&L is more than XX% of $1M below its running peak;
  resume when within half that, or when the underlying closes at or above its close on the trip day.
- **User roll rule (`uroll`, PLAN amendment 3), recomputable from raw closes:**
  1. At each close, stops (if the variant has them) and take profit are tested first, as for every variant.
  2. Then, if calendar DTE ≤ 21: buyback = close + max(2% × close, $0.005 SPY / $0.05 SPX). If buyback ≥ the
     latest leg's entry fill (the credit received for that leg), the position is *not profitable*; else it closes
     at 21 DTE as in base.
  3. Not profitable and fewer than 3 rolls on the chain: buy it back at that close (`exit_reason`
     `dte21_unprofitable_roll`). At the same close, among that session's puts with 30-60 DTE and a close > 0 (no
     volume minimum), take the expiry nearest 45 DTE (earlier on a tie), then strike = the old strike if it has a
     close in that expiry, else the highest strike below it with one (`strike_changed` true). Sell it at close −
     slippage. Units = the old units, capped at floor((35% × equity − the other open positions' requirement) /
     this leg's one-unit requirement); fewer → `partial_n_of_m` in `roll_reason`, zero → `no_room_closed` (the chain
     ends). A missing IV on the new leg (close below the BS range) uses the old leg's IV for marks and margin.
  4. Not profitable after 3 rolls: closed (`dte21_max_rolls_closed`), the chain ends.
  5. Entry filters and the circuit breaker don't block a roll. Martingale's streak counts the realized loss of a
     rolled-out leg like any closed trade.
  Chain counts in `variants.csv` `info`: `chains_rolled_0..3`, `chains_closed_at_loss` (ended chains with Σ leg P&L
  < 0), `chains_open_at_end`, `uroll_strike_changed`, `uroll_partial`, `uroll_no_room`, `max_rolled_liab_month_end`.
- **Chain loader:** puts 5-60 DTE with strike 0.4-1.5 × spot (widened from 1.15 for amendment 3 so a deep
  in-the-money rolled strike keeps its closes; every earlier run reproduced identically after the change).
- **Account:** $1M at each window start; realized balance above $1M withdrawn at each month end (the income);
  T-bill interest on the realized balance reported apart, never in `net`. Ruin = equity ≤ 0 (the run stops).
- **Metrics:** monthly `net` = realized P&L of trades closed in that month. Every monthly statistic (means,
  medians, P(≥ $X), T12, losing share, worst month) uses full months only: a month with fewer than 15 sessions in
  the run (only 2026-12, 3 sessions, ending HOLDOUT and SPX) is left out. Margin calls, ruin and max DD count every
  day. Max DD = worst fall of cumulative mark-to-market P&L from its running peak (start 0), daily. T12 = rolling
  12-month mean of `net` inside a window. Crash-month margin in `stress_roll.csv` is the peak within the month;
  `monthly.csv` `margin_end` has the month-end value.

## No look-ahead

| decision | data used | when |
|---|---|---|
| entry, strike, expiry, size | that session's option closes, IVs, deltas, volume; that session's VIX / VIX3M / one-session VIX change; equity and requirement at that close | filled at the same close |
| exits, stops, take profit | that session's close (or, `@intraday`, that session's open/high/low), the position's entry credit | filled at the same close (or the level) |
| martingale multiplier | P&L of trades already closed (earlier sessions or earlier the same close) | next entry |
| circuit breaker | cumulative P&L and underlying close up to that close | that close's entry / roll |
| skew model (appendix only) | fitted on SPY 2024-02..2025-12 (round 1) | applied to 2000-2025 runs: the appendix uses a later-fitted shape, a stated limitation, not a trading signal |

Same-close decisions and fills assume you can act at the close on the close's information (as Optlab does). Greeks
in `option_greeks_daily` are built from that close, so nothing from a later session enters a decision.
