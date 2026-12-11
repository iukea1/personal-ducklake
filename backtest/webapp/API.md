# Optlab web app: API contract

A backtesting-focused web UI over `optlab` (the options engine in `backtest/optlab/`). One process serves both:

- the JSON API under `/api/*` (Python: `backtest/webapp/api.py`), and
- the built React SPA (`backtest/webapp/frontend/dist/`) at `/`, with any non-`/api` path falling back to `index.html`.

Run: `cd backtest && uv run python -m webapp.server --port 8600` → http://localhost:8600 (binds 0.0.0.0).
The server preloads SPY in the background at start (`--preload SPY,QQQ` or `--preload ''` to change).
Frontend dev: `cd backtest/webapp/frontend && npm run dev` (Vite on :5173, proxies `/api` → `http://localhost:8600`).

All data comes from the live stock-lake DuckLake, queried in place, READ_ONLY (`optlab.data.Store`). The first
load of a ticker on a fresh connection takes ~15 s (metadata warm-up). After that a preview takes ~0.1–1.5 s and
a backtest ~0.5–4 s. The entry chain with its implied vols is memoized per ticker for 15 min, keyed on the chain
filters plus `target_dte`, `monthly_only` and `rate_match`, so `/api/sweep` values (and Improve variants) that only
change deltas, sizing, exits or guard rails solve IV once; a daily-entry sweep value then costs ~0.2 s of
selection plus its simulation.

JSON rules: dates are `"YYYY-MM-DD"` strings; NaN becomes `null`; ±inf becomes `null` where noted ("null =
unlimited"). Errors are `{"detail": "message"}` with status 400 (invalid settings), 404 (unknown ticker or run),
or 500.

## Config (request body field `config`)

These are exactly the fields of `optlab.engine.Config`. Every field is optional in requests, and missing fields
take the defaults from `/api/meta`. A field marked "nullable" means off when it is `null`.

| field | type | default | notes |
|---|---|---|---|
| ticker | str | "SPY" | |
| start, end | date | "2024-11-08", "2026-11-06" | backtest range |
| structure | str | "Short put" | one of `/api/meta` `structures[].name` |
| put_delta, call_delta | float | 0.30, 0.30 | target \|Δ\| of the main legs |
| wing_mode | "width" \| "delta" | "width" | how the wing strike is chosen (ignored by box spreads) |
| wing_width | float $ | 5.0 | wing distance from the main strike; `Long box spread` / `Short box spread`: the box width K2 − K1 in points (> 0, else 400) |
| wing_delta | float | 0.10 | |
| entry_freq | "monthly" \| "weekly" \| "every_n" \| "daily" | "monthly" | monthly = the session after each monthly expiry |
| every_n | int | 5 | |
| target_dte, dte_min, dte_max | int | 30, 20, 60 | expiry nearest target_dte within [min, max] |
| monthly_only | bool | true | |
| min_volume | int | 10 | contracts traded per leg on the entry day |
| max_delta_miss | float | 0.05 | skip the entry if the closest \|Δ\| is further from the target than this |
| take_profit_pct, stop_loss_pct | float, nullable | null | % of entry premium |
| trigger | "close" \| "intraday" | "close" | |
| exit_sessions_before_expiry | int | 1 | 0 = hold to expiry |
| exit_at_dte, max_hold_days | int, nullable | null | |
| exit_on_breach | bool | false | |
| mark_missing | "last" \| "model" | "last" | |
| sizing | "bp_pct" \| "fixed" \| "risk_pct" | "bp_pct" | |
| bp_pct, fixed_qty, risk_pct | float, int, float | 0.30, 1, 0.02 | |
| margin_model | "reg_t" \| "cash" \| "pm" | "reg_t" | |
| pm_move | float | 0.15 | |
| max_contracts | int, nullable | null | |
| max_bp_util | float 0–1 | 1.0 | |
| max_open | int, nullable | null | |
| min_credit | float | 0.0 | |
| iv_min, iv_max | float, nullable | null | |
| trend_sma | int, nullable | null | |
| avoid_earnings | bool | false | |
| dd_pause_pct | float, nullable | null | |
| vix_min, vix_max | float, nullable | null | VIX close on the entry session (points) |
| require_contango | bool | false | enter only when VIX < VIX3M |
| vix_pct_max | float 0–100, nullable | null | skip when VIX's 252-session percentile is above it |
| iv_rank_min, iv_rank_max | float 0–100, nullable | null | the underlying's `iv_rank_252` × 100; missing → skip "no IV rank" |
| avoid_events | list of "FOMC" \| "CPI" \| "NFP" | [] | a comma-separated string is accepted too; FOMC = scheduled meetings only |
| event_window | "before_expiry" \| int 1–252 | "before_expiry" | before_expiry: no listed release in (entry, expiration]; N: none in the next N sessions |
| margin_call | "liquidate" \| "flag" | "liquidate" | |
| capital | float | 150000 | |
| fee_pct, commission, slippage_pct | float | 0.01, 0.0, 0.0 | |
| max_volume_pct | float 0–1, nullable | null | volume-aware fills: each entry and each exit fill (TP/SL/time/breach exits) is at most this share of the leg's bar volume that session (several legs: the thinnest). See "Realism" below |
| impact_coef | float ≥ 0 | 0.0 | square-root market impact per leg and fill, against you: `impact_coef × price × √min(qty / bar volume, 1)` per share, on top of `slippage_pct` |
| early_assignment | "off" \| "rule" | "off" | `rule`: short single-leg options can be assigned before expiry; see "Realism" below |
| early_assign_dte, early_assign_itm | int, float | 4, 0.05 | the rule's window (sessions to expiry) and minimum in-the-money share of the strike (LEAN's DefaultOptionAssignmentModel values) |
| interest_on_cash | bool | false | |
| premium | "reinvest" \| "money_market" \| "pool" | "reinvest" | what happens to option P&L; see below |
| rate_match | "expiry" \| "short" | "expiry" | Black-Scholes rate: the Treasury curve (`lake.rates_daily`) interpolated in DuckDB to each option's days to expiry, flat beyond 30 days / 5 years; or the short rate (1M, 3M before 2001-07-31) for every option |
| min_strike_vs_basis | float, nullable | null | `Covered call` only: never sell a call struck below cost basis × (1 + this). 0 = at the basis, 0.05 = 5% above; −0.5 to 1.0. null = off |
| basis_mode | "cost" \| "net_premium" | "cost" | cost = average price paid per share held (incl. stock trading costs and DRIP buys); net_premium = that minus the covered calls' realized net P&L per share |
| below_basis | "next_strike" \| "skip" | "next_strike" | when the target-delta strike is below the floor: the lowest listed strike ≥ floor in the same expiry (same volume filter), or no call that entry |
| called_away | "rebuy" \| "rebuy_margin" \| "cash" | "rebuy" | `Covered call` assigned at expiry: `rebuy` = buy the shares back at the next close, only as many as free cash pays for (never a loan; the rest is retried on entry dates); `rebuy_margin` = buy all back at the next close, borrowing if needed (the behaviour before 2026-11-09); `cash` = keep the proceeds (only a scheduled/drift rebalance reinvests) |
| cc_underlyings | "all" \| [symbols] | "all" | `Covered call` scope: `"all"` = every holding with weight > 0; a list = those holdings (each must be held). Also accepts a comma string (`"AAPL, MSFT"`) and `"all holdings"`. `ticker` is ignored for a covered call: the server sets it to the first underlying |
| cc_reenter_after_rebuy | bool | true | `Covered call` with `called_away` `rebuy`/`rebuy_margin`: on the session a buy-back fills, sell a new call on that holding's free round lots at that close (normal selection rules) when that session is not a scheduled entry date; false = wait for the next entry date |
| cc_round_lots | bool | false | `Covered call` only: on each entry date, buy every covered holding up to its next round lot from free cash, and keep those lots through scheduled/drift rebalances; see "Round lots" below |
| put_underlyings | "none" \| "all" \| [symbols] | "none" | `Short put`, portfolio mode: `"none"` = one put book on `ticker` (as before); `"all"` = one per holding with weight > 0; a list = those holdings (each must be held). Accepts a comma string. `ticker` is then ignored (the server sets it to the first underlying). See "Put assignment overlay" |
| put_assigned | "cash" \| "hold" | "cash" | `Short put`, portfolio mode: a put still open on its expiration session with the raw close below the strike is settled at intrinsic (`cash`, as before) or assigned (`hold`): 100 shares per contract delivered into that holding at the strike and held. Needs `exit_sessions_before_expiry` 0 (warning) |
| put_buy_holdings | bool | true | with `put_underlyings`: false = start in cash; the holdings only name the put universe (and the `bp_split` weights); stock comes only from assignment; the sleeve never trades (no initial buy, no scheduled/drift rebalance; a `rebalance` other than `none` is ignored with a warning) |
| bp_split | "none" \| "equal" \| "weight" | "none" | `bp_pct` sizing over several underlyings: `none` = every entry sizes on the full `bp_pct` (as before); `equal` = `bp_pct` / N each; `weight` = `bp_pct` × holding weight / Σ weights of the underlyings (equal when the underlying is not a holding). `equal`/`weight` also let a session's later entries see its earlier ones' margin in the `max_bp_util` room |
| bp_base | "excess" \| "equity" | "excess" | JSON only, portfolio overlay: `excess` = `bp_pct` of equity − the stock initial requirement, the stock counting toward `max_bp_util`; `equity` = `bp_pct` (and `vix_steps`, `max_bp_util`) of equity for the options' own requirement, on top of the stock's, with stock + options requirement ≤ equity. No effect without stock |
| maint_rate | float (0, 1], nullable | null | stock maintenance requirement as a share of long stock value; null = the margin model's (Reg-T 0.25, PM `pm_move`); ignored in a cash account. Margin calls only (sizing still uses the 50% initial). See "Margin policy and risk controls" |
| margin_buffer | float [0, 1) | 0.0 | margin call only when requirement > equity × (1 + buffer) (LEAN's margin buffer) |
| liquidation_order | "largest_req" \| "least_profitable" \| "stock_first" \| "options_first" | "largest_req" | what a call closes first; `largest_req` is the rule before this field |
| liquidate_to | float (0, 1], nullable | null | after a call, liquidate until requirement ≤ this × equity; null = until requirement ≤ equity |
| margin_warn_pct | float (0, 1), nullable | null | "margin warning" event when (equity − requirement) / equity ≤ this on a day without a call (LEAN 0.05) |
| portfolio_dd_stop | float (0, 1), nullable | null | drawdown from the peak above this → close every option position (`dd_stop_scope: "all"`: sell the stock too), pause entries until `dd_resume` |
| dd_stop_scope | "options" \| "all" | "options" | `all` also sells the stock and freezes rebalances while paused |
| dd_resume | float | 21 | ≥ 1 (whole) = resume after that many sessions; < 1 = resume when the drawdown from the pre-stop peak is back under it; the peak then restarts at that day's equity |
| max_name_exposure | float > 0, nullable | null | stock value + short-put notional (strike × 100 × qty) per underlying ≤ this × equity: new short-put entries are sized down ("exposure capped" event) or skipped (size 0) |
| max_sector_exposure | float > 0, nullable | null | the same summed over every underlying in the entry's sector (holdings, universe members and open positions), after `max_name_exposure`: "sector capped" event, sized down or skipped. Sector: `security_master.sector` (Yahoo), else the CIK's SEC SIC mapped to a coarse sector, else `Unknown:<SYM>` (its own sector), each name as of the entry date: dated evidence (a stored observation fetched on or before it) when the lake has it, else today's value with source `<src>: current (no history)` (today: always, the lake keeps no sector history). `data_quality.sectors` / `sector_sources` list the map and every source used |
| trailing_stop_pct | float > 0, nullable | null | close a position once its P&L per share (credit − cost to close) is this × entry premium below its best since entry (start 0); checked on sessions where every leg has a bar; exit reason "trailing stop" |
| roll_on | null \| "tested" \| "dte" \| "both" | null | rolling, off by default: `tested` = the underlying closes through a short strike, or a short leg's \|Δ\| > `roll_delta`; `dte` = calendar DTE ≤ `roll_dte`. Credit structures only (400 for long options and debit spreads). See "Rolling" below |
| roll_delta | float 0–1, nullable | null | `tested`: also roll when a short leg's \|Δ\| (Black-Scholes at that leg's IV from today's close) exceeds this; must be above the target delta. null = strike breach only |
| roll_dte | int ≥ 0 | 21 | `dte`: roll once calendar days to expiry ≤ this; must be below `target_dte + roll_out_dte` |
| roll_out_dte | int ≥ 0 | 0 | the new position's `target_dte`, `dte_min`, `dte_max` are pushed out by this many days |
| roll_for_credit | bool | false | roll only when the new position's net premium ≥ the buy-back cost (both at the session's closes) |
| roll_fallback | "hold" \| "close" | "hold" | a roll that can't happen: `hold` = keep the position (its normal exits apply; retried at the next close); `close` = close it (`exit_reason` "roll skipped") |
| max_rolls | int ≥ 1, nullable | null | rolls per original position; at the cap the trigger is ignored. null = no cap |
| roll_qty | "same" \| "resize" | "same" | the new position's contracts: the closed one's qty, or the normal sizing rule on current equity (incl. `bp_split`) |
| vix_steps | [[upper \| null, fraction], …], nullable | null | JSON only (not in the builder): the entry close's VIX picks the target total requirement as a fraction of equity; entries fill up to it (never past `max_bp_util`), nothing is cut when VIX falls. Stats `vix_sized_entries`, `vix_target_skips` (`docs/DEBUGGING.md` §4r) |
| vix_tranche | float 0–1, nullable | null | with `vix_steps`: each entry adds at most this fraction of the target (at least one contract) |
| after_loss | object, nullable | null | JSON only: `{mode: martingale \| anti, factor, reset: win \| step, cap_bp, max_steps}`: entry budget × / ÷ factor^n after n consecutive losing positions or roll chains. Stats `loss_streak_max`, `loss_streak_end`, `after_loss_scaled_entries`, `results_lost`, `results_won` (§4t) |
| roll | object, nullable | null | JSON only: `{at_dte, when: unprofitable \| always, target_dte, dte_range, same_strike, max_rolls}`: at DTE ≤ at_dte buy back and sell the same strike (else the nearest listed one further OTM: `strike_changed`) at the expiry nearest target_dte; roll what fits under `max_bp_util`. Extra stats `rolls_partial`, `rolls_no_room`, `rolls_failed`, `rolls_strike_changed`, `roll_credits` besides the `roll_on` ones (§4s) |
| pm_grid | object, nullable | null | JSON only, with `margin_model` "pm": `{moves, vol_shifts, min_per_contract, house_move}`: requirement = worst loss over moves × IV shifts (FINRA 4210(g) defaults by underlying class), at least min_per_contract per contract; options runs report `margin_calls` (§4u) |
| quotes | "optionsdx", nullable | null | JSON only, ticker SPX, options runs or a portfolio overlay (put_underlyings "none"): option data from `lake.optionsdx_spx_quotes` (2010-2023): select on the mid, sell at the bid, buy at the ask, mark at the mid; AM monthlies settle on Cboe's SET (the SPX open when SET is missing, counted in `am_settle_proxy`). Stats `quote_spread_cost`, `quote_exits_deferred`, `quote_missing_leg_days`, `quote_stale_fills`, `quote_no_bid_skips`, `am_settlements`, `am_settle_proxy`, `pm_settlements`, `quote_gap_sessions`, `quote_sessions_after_data` (`docs/DEBUGGING.md` §4v) |
| quote_series | "both" \| "pm" \| "am" | "both" | with `quotes`: both series, SPXW only, or the AM monthlies only |
| fill_resolution | "daily" \| "minute" | "daily" | intraday fill mode (`optlab/intraday.py`, `docs/DEBUGGING.md` §4n): `minute` = scheduled entries fill at `entry_time` and date-scheduled exits (sessions before expiry, `exit_at_dte`, `max_hold_days`) at `exit_time` on `lake.option_bars_1m`; contracts are still picked on the daily close; no minute bar → the daily close (counted). Stats `minute_fills`, `minute_fallbacks`, `minute_fill_coverage`, `minute_trigger_exits`; `data_quality.minute_*` (per kind, `minute_fallback_reasons`) |
| entry_time / exit_time | "HH:MM" ET, 09:30–16:14 | "10:00" / "15:45" | minute mode: the first 1-minute bar (a trade) at or after this time, within `minute_window` |
| minute_window | int 1–390 | 30 | minutes to wait for a trade after `entry_time` / `exit_time`, else the daily close |
| minute_price | "close" \| "vwap" \| "mid_hl" | "close" | which price of the minute bar fills (mid_hl = (high + low) / 2) |
| intraday_triggers | bool | false | minute mode: TP / SL / trailing stop checked on every 1-minute bar, first crossing fills (stops: worse of bar open and level; TP: the limit); a day without minute bars uses the daily check (`trigger`). 400 without `fill_resolution: "minute"` |

| collar_put_mode | "delta" \| "zero_cost" | "delta" | `Collar`: the long put at \|Δ\| nearest `put_delta`, or (`zero_cost`) the OTM put of the same expiry (strike below the close and the call strike) whose close is nearest the call's |
| collar_put_exercise | "cash" \| "sell_shares" | "cash" | `Collar` put still open at expiry with the raw close below its strike: `cash` = settled at intrinsic, shares kept; `sell_shares` = 100 shares per covered collar sold at the put strike (no trading cost; `called_away` decides the buy-back); event "put exercised" |
| calendar_kind | "put" \| "call" | "put" | `Calendar spread` legs |
| calendar_strike | "atm" \| "delta" | "atm" | `Calendar spread` strike, among the strikes both expiries list (volume filter on each): nearest the close, or \|Δ\| nearest `put_delta`/`call_delta` (skip if miss > `max_delta_miss`) |
| box_pricing | "rate" \| "closes" | "rate" | `Long box spread` / `Short box spread` prices. `rate`: every fill and mark modeled at width × e^(−r_box·T), r_box = the Treasury rate the engine uses at the box's days to expiry + `box_rate_spread_bps` (each leg Black-Scholes at r_box, a strike's call and put at one IV, so parity holds); `closes`: the legs' bar closes (asynchronous, noisy). Inert for other structures |
| box_rate_spread_bps | float, −500 to 2000 | 0 | `box_pricing` `rate`: basis points over the Treasury rate, for both sides (a lender earns it, a borrower pays it) |
| ratio_shorts | int | 2 | `Put ratio spread` / `Call ratio spread`: short options per long one (2-5). The long put (call) at \|Δ\| nearest `put_delta` (`call_delta`), the shorts at the wing strike below (above) it (`wing_mode`/`wing_delta`/`wing_width`), same expiry. `qty` counts units: each unit is 1 long + `ratio_shorts` short contracts (fees, commissions, slippage, impact and volume caps count every contract) |
| split_handling | "roll" \| "stale" | "roll" | an option open over a stock split: `roll` (default since 2026-11-09) = on the ex-date it becomes qty × qty_multiplier of its successor (`lake.option_split_successors`), none traded = closed at its last pre-split mark (stats `split_rolls`, `split_closes`, event "split roll"); `stale` = keeps its old symbol, stale marks, settled against the post-split close at the old strike (old runs only) |
| far_dte | int | 60 | `Calendar spread` long leg: the expiry nearest this DTE in [far_dte − 20, far_dte + 30] (monthly when `monthly_only`), ≥ 7 days after the near (short) expiry picked for `target_dte`, same strike. Must be ≥ target_dte + 7 |

Collars, calendars and the jade lizard live in `optlab/structures_ext.py` (`docs/DEBUGGING.md` §4j):
- `Collar` (portfolio only, `portfolio_only: true`, in `engine.COVERED`): every covered-call rule above applies to its
  call (one unit per free round lot, `called_away`, `cc_*`, cost-basis guard moves only the call); the put is paid in
  full (requirement 0 beyond the debit). Take profit / stop loss compare the collar's net P&L with the call's entry
  premium. Not assigned early (multi-leg). A collar open over a split settles at intrinsic against close × split
  factor (`exit_reason` "settled (split)", event "collar split"). Stats (portfolio payload, Collar only):
  `collar_puts_itm`, `collar_put_payoff` ($ intrinsic at expiry), `collar_puts_exercised`, `collar_shares_sold`.
- `Calendar spread` (options or overlay): picks rows carry their own `expiration` (the far leg's is later; `legs[]`
  role `far`). Requirement = net debit (Reg-T; PM stresses each leg at its own T). Marks: each leg's close (or the
  `mark_missing` model at its own T), floored at intrinsic, cost-to-close clamped to ≤ 0. At the near expiry close
  both legs close (near at intrinsic, far at its mark, fees and slippage as an exit): `exit_reason` "near expiry".
- `Jade lizard`: short put + call credit spread through the normal delta / wing rules and Reg-T margin.
- `Put ratio spread` (options or overlay): long 1 put + short `ratio_shorts` lower puts. Picks / `legs[]` carry
  `side` = −`ratio_shorts` on the short leg (the meta legs show −2). Reg-T requirement per unit = the put spread's
  debit (long − one short, paid in full) + (`ratio_shorts` − 1) naked short puts (premium + max(20% × S − OTM,
  10% × K)); `cash`: those secured at 100 × strike; `pm`: the stress over all legs with their ratio. Trades' `legs`
  label shows the count (`-2P547`). Not rollable; no early assignment (multi-leg).
- `Call ratio spread` (options or overlay): long 1 call + short `ratio_shorts` higher calls, the same machinery.
  Reg-T requirement per unit = the call spread's debit + (`ratio_shorts` − 1) naked short calls (premium + max(20% ×
  S − OTM, 10% × S)); `margin_model` `cash` → 400 ("A cash account cannot hold a Call ratio spread…": the extra calls
  are naked, unlimited loss); `pm`: the stress over all legs. Preview `max_loss` is infinite; `risk_pct` sizing uses
  the PM stress as the risk. Label `-2C553`.
- `Long box spread` (buy category: lending) / `Short box spread` (sell category: borrowing), options or overlay; use
  SPX. Legs (long): +C K1 (`main`), −C K2 (`wing`), +P K2 (`main`), −P K1 (`wing`); short: every side flipped. K1 =
  the strike listed for both calls and puts (one option root: SPX or SPXW, never mixed) nearest close −
  `wing_width` / 2, K2 = the one above K1 nearest K1 + `wing_width` (so K2 − K1 can differ from `wing_width` when
  strikes are sparse); `wing_mode`, `wing_delta`, `put_delta`, `call_delta`, `max_delta_miss` don't apply (skip reason
  "no strike listed for both calls and puts on …" when nothing qualifies). Requirement per unit under every
  `margin_model`: long = 100 × the box value at the marks (≥ 0; the debit, paid in full), short = 100 × width (no
  Cboe 50% long-box relief, no portfolio-margin relief). Cost to close clamped to [−width, 0] (long) / [0, width]
  (short). At expiry the legs settle at intrinsic and net to the width (`exit_reason` "expired (intrinsic)", no
  shares). Preview: flat payoff, `max_loss` = max(debit − width, 0) × 100 (long) or max(width − credit, 0) × 100
  (short), no breakevens. 400 for `roll_on`, for `wing_width` ≤ 0 and for `risk_pct` sizing of a long box (max loss 0).
  On a non-index (American) underlying the run's `rules` get an "Assignment risk" row (and portfolio `warnings` a
  line): early assignment of the short legs is not modeled. `data_quality.max_abs_delta_miss` is null.
  Pricing (`box_pricing`): the run's `rules` get a "Box pricing" row ("Priced at Treasury + N bps (modeled), not
  market closes…", or the market-closes caveat), `data_quality` `box_pricing`, `box_rate_spread_bps`,
  `box_pricing_note`; `trades[]` add `box_pricing`, `r_box`, `r_treasury` (at entry), `box_rate_spread_bps`; journal
  fill rows of a modeled box cite source table `model:box_rate` with S, T, r_box, r_treasury, spread_bps, q, iv and the
  bar close, and account marks carry `how` "box_rate" with r = r_box. `GET /api/runs/{id}/anatomy` adds
  `pricing_note`. `/api/preview` adds `pricing_note` and `r_box` (null for other structures; r_box null in closes
  mode) and, when modeled, each leg's market `close` next to its modeled `price`. In `rate` mode
  `fill_resolution` `minute` has no effect (fills at the close). `/api/meta` `box_costs` = `{"commission": 0.65,
  "fee_pct": 0, "slippage_pct": 0}`: the builder applies it when a box is picked from another structure. Preset "SPX
  long box 100 pts at the Treasury rate".

The structure `Covered call` (`meta.structures[].portfolio_only: true`) exists only as a portfolio overlay;
`/api/preview`, `/api/backtest` and `/api/sweep` return 400 for it, and so does a portfolio request with no holdings
or with a `cc_underlyings` symbol that is not held. See "Covered call overlay" under Portfolio mode. Options-only
requests with `put_underlyings` other than `"none"` or `put_assigned: "hold"` are a 400 as well (portfolio mode only).

Realism (`max_volume_pct`, `impact_coef`, `early_assignment`; all off by default, `docs/DEBUGGING.md` §4f):
- Entry cap: qty = min(sized qty, floor(`max_volume_pct` × min leg volume on the entry bar)); an event "volume capped"
  ("GOOGL: capped 20 -> 7 contracts (10% of 76 traded)"); a cap under one contract skips the entry ("volume cap: 10%
  of 5 traded is under one contract").
- Exit cap: a take profit / stop loss / time / breach exit fills at most that share of the session's volume (a leg
  with no bar = 0). The filled part is its own trade row (same `id`, its share of entry fees and margin); the rest
  stays open with the exit pending and is retried at each later close until filled ("partial exit" / "exit deferred"
  events). Expiry settlement and margin-call liquidation are never capped, so a position always settles.
- Impact: every non-settlement fill (entries, exits, liquidations) pays `impact_coef × price × √min(qty / volume, 1)`
  per leg and share (no bar = 100% participation), in the trade's `entry_premium` / `exit_cost`.
- Early assignment (`rule`): at each close, a short Short put / Short call / Covered call (single-leg only) with a bar
  that session, ≤ `early_assign_dte` sessions to expiry and in the money by ≥ `early_assign_itm` × strike at the raw
  close, is assigned when extrinsic (close − intrinsic) < the dividend per share going ex the next session (calls;
  portfolio mode, the holding's dividends) or the carry strike × r × calendar days to expiry / 365 (puts; r = the
  Treasury curve at its DTE). Paths as at expiry: covered → called away; `put_assigned: "hold"` → shares delivered;
  otherwise settled at intrinsic. `exit_reason` "early assignment", event "early assignment"; the assignment counts
  in `cc_called_away` / `put_assignments` too.
- Extra `stats` (only when active): `contracts_capped` (contracts the entry cap removed), `entries_capped`,
  `avg_fill_volume_share` (mean over fills of the largest leg qty / volume), `impact_cost` ($), `partial_exits`,
  `exits_deferred` (volume settings); `early_assignments`, `early_assignment_days_saved` (Σ calendar days from
  assignment to expiration) (early assignment).

Margin policy and risk controls (all off / today's rule by default, `docs/DEBUGGING.md` §4h). They live in the options
block; in portfolio mode they apply to the whole account (stock included), so a portfolio without an overlay cannot
set them:
- Margin call: requirement (options + `maint_rate` × stock) > (equity + covered-call credit) × (1 + `margin_buffer`).
  Liquidation until requirement ≤ `liquidate_to` × equity, in `liquidation_order`: `largest_req` (options by
  requirement, then stock pro rata), `least_profitable` (option positions and stock holdings by unrealized P&L, worst
  first; a stock holding sells only as much as needed), `stock_first`, `options_first` (options by P&L, then stock).
  Option closes have exit reason "margin call liquidation".
- Drawdown stop: event "drawdown stop" (exit reason "drawdown stop" on every option closed); entries are skipped
  ("drawdown stop: entries paused since …") until event "drawdown resume".
- Extra `stats` (only when active): `margin_calls` (options-only runs; portfolio runs always have it),
  `margin_call_closes` (option positions a call closed; with a non-default policy), `margin_warnings` (streaks),
  `margin_warning_days`, `dd_stops`, `dd_stop_closes`, `dd_paused_sessions`, `exposure_capped_entries`,
  `exposure_contracts_cut`, `sector_capped_entries`, `sector_contracts_cut`, `trailing_stops`. Rules rows "Margin policy" / "Risk controls" (portfolio: "Overlay: …").
Rolling (`roll_*`; off by default, `docs/DEBUGGING.md` §4g):
- At each close, after take profit / stop loss (they win the same day) and before the time and breach exits, an open
  position whose trigger fires is bought back (`exit_reason` "roll") and the same structure is opened at that close by
  the normal selection (delta, DTE window + `roll_out_dte`, volume, delta miss, min credit, regime/IV/earnings
  filters; covered calls: lots and basis guard). Never on or after the expiration session (expiry settles/assigns).
- The new trade has `entry_reason` "roll"; with `roll_on` set every trade row carries `roll_chain` (the original
  position's `id`) and `roll_n` (0 = the original). A roll bypasses `max_open` and `dd_pause_pct` (it keeps the
  count); `max_bp_util` and `max_volume_pct` still cap the new size.
- Skipped (event "roll skipped", then `roll_fallback`): no qualifying contract, the same contract, a new expiry within
  `roll_dte`, `roll_for_credit` with less premium, or a volume cap that can't fill the whole buy-back. Events "roll"
  name both sides and the net.
- A run with `vix_steps`, `after_loss`, `roll` or `pm_grid` also carries `options_monthly`: one row per month with
  `realized`, `cash` (premium incl. roll credits − buy-backs − fees), `economic` (realized + change in open marks),
  `roll_credit`, `rolls`, `rolled_liability_end`. With `roll` the trades carry `roll_chain`, `roll_n`,
  `entry_reason` and `strike_changed`.
- Extra `stats` (only when on): `rolls`, `rolls_for_credit` (new premium ≥ buy-back), `rolls_skipped` (attempts,
  counted per session), `avg_roll_credit` (mean new premium − buy-back per share), `roll_chains`, `chain_pnl` (net P&L
  of the closed trades of chains that rolled). Supported: Short put, Short call, Short strangle, Put/Call credit
  spread, Iron condor, Covered call (incl. `put_underlyings` books).

Premium handling (`premium`; `optlab/engine.py` docstring):
- `reinvest`: P&L stays in the account, so % sizing compounds it (the behavior before this field existed).
- `money_market`: each closed position's net P&L (premium kept after the cost to close and fees) moves to a
  money-market balance that earns the 1M T-bill daily (whatever `interest_on_cash` says) and is left out of
  `bp_pct`/`risk_pct` sizing. A loss draws on the balance first (never below 0), then on capital; later
  premium refills that capital shortfall before anything is swept again. The balance is part of cash and equity.
- `pool`: the same balance, but each entry adds `floor((balance − requirement of open pool-funded contracts) /
  requirement per contract)` contracts on top of the normal size (`max_contracts` and `max_bp_util` still cap
  the total). A trade's `pool_qty` says how many of its contracts the pool funded.
- Extra stats when not `reinvest` (or when dividends feed the money market): `money_market` (final balance),
  `money_market_interest`, `money_market_premium_in`, `money_market_losses`, `money_market_dividends_in`,
  `capital_shortfall`, `trading_equity` (= final equity − balance); with `pool`: `pool_contracts`,
  `pool_entries`. `series.money_market` is present when the balance was ever non-zero.

Market-regime guard rails (all off by default, so existing results are unchanged: the default Config still gives
162277.38 and 23 trades) are checked in `engine.select()` with the entry session's own data only (entry fills at that
close, so there is no look-ahead), after the trend filter; the before-expiry event check runs once the expiration is
chosen. Each skip is an `entry skipped` event with its reason ("VIX 13.2 below min 15", "VIX backwardation (VIX 25.6
≥ VIX3M 24.6)", "no IV rank", "event before expiry: CPI 2026-11-10", ...). Sources: `lake.market_regime_daily`,
`lake.iv_rank_daily`, `lake.macro_calendar_daily` (release dates from its `next_fomc_scheduled` / `next_cpi` /
`next_nfp` columns, so a release on a market holiday counts), read through `optlab.data` (process-wide memo).

**Index underlyings (SPX).** `ticker: "SPX"` trades SPX and SPXW options (cash-settled, European; a position held to
expiry settles at intrinsic against the close; AM-settled monthlies really settle on the opening print, which the
default exit one session before expiry avoids). The underlying is `lake.silver.index_prices`; `q` is SPY's trailing
12-month dividend yield; the benchmark (`close_tr`) is the SPX price compounded with that yield accrued daily
(`close_t/close_{t-1} + q_{t-1}/252`), not SPY. Full chains start 2026-01-30 (earlier bars are sparse), so
`options_start` is 2026-01-30 for SPX; SPX IV rank needs 252 sessions and is null until 2027. One SPX contract needs
~$120–140k of Reg-T requirement, so the default $150k / 30% BP sizes to 0 contracts.

## Endpoints

### GET /api/meta
```json
{
  "options_start": "2024-02-01",
  "defaults": { ...Config... },
  "structures": [
    {"name": "Short put", "category": "sell", "description": "Sell an out-of-the-money put. ...",
     "legs": [{"kind": "P", "side": -1, "role": "main"}]}
  ],
  "presets": [{"name": "SPY 30Δ put, 30% of buying power", "description": "...", "config": { ...full Config... }}],
  "entry_freqs": ["monthly", "weekly", "every_n", "daily"],
  "sweepable": {"put_delta": [0.05, 0.50, 0.05], "take_profit_pct": [10, 100, 10], "...": []}
}
```
`category` is "sell" for credit structures and "buy" for debit ones. Each `sweepable` value is `[from, to, step]`
(now also `vix_min` and `iv_rank_min`). Additions: `"regime": {"event_kinds", "event_windows", "vix_buckets",
"units", "data"}` and `"index_tickers": {"SPX": {"name", "options_start": "2026-01-30", "note", "roots"}}`.

`"fields": {"options", "portfolio", "groups", "pf_groups", "hidden", "pf_hidden"}` is the field metadata the
builder renders from (source: `optlab/fieldmeta.py`): per Config / PortfolioConfig field its `label`, `short`,
`hint`, `help`, `widget` (slider, number, select, segmented, toggle, nullable, text, list, custom, part), numeric
`min`/`max`/`step`/`scale`/`suffix`/`prefix`/`unit`/`int`/`onDefault`/`hardMin`/`hardMax`, `choices`
(`[{value, label, help?}]`), a `when` visibility rule, optional `variants` (`[{when, ...keys}]`: the first whose rule
holds overrides those keys in the builder, e.g. `wing_width` as "Box width" for a box spread) and its `group` /
`section`; `groups` / `pf_groups` are the
builder steps with their ordered sections (`items`, `when`, `advanced`, `note`).

**Adding an engine setting to the UI.** Add the field to `Config` (or `PortfolioConfig`), then give it an entry in
`optlab/fieldmeta.py` `OPTION_FIELDS` (label, short, hint, help, widget, range or choices, `when`) and put its key in
one section's `items` in `GROUPS`; the builder, the step summaries' labels, the sweep chips and the assistant's
field guide (`help`) all pick it up, with no frontend change for a plain widget. A field that should not be in the
builder goes in `HIDDEN` with the reason. `fieldmeta.check()` runs when `webapp.api` is imported (the server will
not start) and at the start of `optlab.cli check`, and fails on a field with neither, a field in no section or two,
and choices that differ from the engine's enum. Only a `custom` widget needs frontend code: a named override in
`webapp/frontend/src/components/builder/overrides.tsx` (options) or `PF_OVERRIDES` in `PfSteps.tsx` (portfolio).

### GET /api/ticker/{symbol}
This loads, or reuses, the Store for the symbol. The first call can take ~15 s.
```json
{"ticker": "SPY", "snapshot": 35752, "spot": 735.29, "last_date": "2026-11-06", "first_price_date": "2016-01-04",
 "options_start": "2024-02-01", "loaded_at": "2026-11-08T06:27:00+00:00"}
```
Returns 404 when there are no prices. It also carries `kind` ("index" | "equity") and `note` (SPX's data-range
note; null otherwise); `options_start` is per ticker (2026-01-30 for SPX). **POST /api/ticker/{symbol}/refresh**
re-reads the newest snapshot (and reloads the regime tables into the analysis store) and returns the same shape.

### POST /api/preview
Body: `{"config": {...}, "as_of": "YYYY-MM-DD" | null}`. With `as_of` null, the preview uses the latest session.
```json
{"ok": true, "date": "2026-11-06", "expiration": "2026-12-18", "dte": 42, "spot": 735.29,
 "legs": [{"contract": "SPY261218P00710000", "kind": "P", "side": -1, "role": "main", "strike": 710.0,
           "price": 11.81, "delta": -0.301, "iv": 0.237, "volume": 1234}],
 "credit": 11.81,
 "max_profit": 1181.0, "max_loss": 69819.0,
 "breakevens": [698.19], "pop": 0.74,
 "margin_per_contract": 13358.0, "contracts_at_start": 3,
 "payoff": {"spot": [...241 floats...], "expiry": [...], "today": [...]}}
```
- `credit` is per share: positive for a credit, negative for a debit.
- `max_profit` and `max_loss` are per contract in dollars; `null` means unlimited.
- `payoff` arrays are P&L per contract in dollars.
- When no trade qualifies: `{"ok": false, "date": "...", "reason": "closest P |delta| 0.12 misses target 0.30"}`.
- `as_of` snaps back to the latest priced session on or before it (the returned `date`).
- Both shapes carry `regime` (null if the regime tables cannot be read): `{date, vix, vix3m, vix_term, contango,
  vix_pct (0–100), vvix, spx_drawdown, spx_rv20, iv_rank (0–100, null when missing), iv_pct, iv30, events: {FOMC|CPI|NFP:
  {date, sessions, days} | null}, expiration_used, expiration_approx, blocks: [{field, reason}]}`. `blocks` lists every
  regime guard rail that would block an entry on that session (`field` is vix, contango, vix_pct, iv_rank or events);
  with no trade to take the expiry from, the before-expiry check uses date + target_dte (`expiration_approx`). The
  portfolio preview's `overlay` carries the same `regime`.
- Settings that fail validation or `Config.problems()` return 400 here too, as for `/api/backtest`.

### POST /api/backtest
Body: `{"config": {...}, "label": "optional"}`. It runs synchronously, auto-saves to
`backtest/results/webapp/<id>.json`, and returns the **Run**:
```json
{"id": "20261108-063012-a1b2", "label": "SPY Short put", "created_at": "2026-11-08T06:30:12+00:00",
 "seconds": 1.4, "lake_snapshot": 35752, "config": { ...Config... },
 "stats": {"total_return": 0.0818, "cagr": 0.0408, "max_drawdown": -0.197, "sharpe": 0.34, "sortino": 0.33,
           "volatility": 0.15, "calmar": 0.21, "final_equity": 162277.38,
           "bench_total_return": 0.279, "bench_cagr": 0.133, "bench_max_drawdown": -0.188, "bench_sharpe": 0.83,
           "bench_sortino": 1.07, "bench_volatility": 0.17, "avg_bp_util": 0.22, "max_bp_util": 0.53,
           "days_in_market": 0.91, "trades": 23, "win_rate": 0.87, "avg_win": 1742, "avg_loss": -6245,
           "expectancy": 700, "profit_factor": 1.86, "worst_trade": -12879, "best_trade": 3663,
           "avg_days_held": 26.2, "fees": 732, "premium": 45026},
 "series": {"date": ["2024-11-08", ...], "equity": [...], "benchmark": [...], "drawdown": [...],
            "bench_drawdown": [...], "bp_util": [...], "margin": [...], "open": [...], "spot": [...]},
 "monthly": [{"year": 2025, "month": 1, "ret": 0.0123}],
 "yearly": [{"year": 2025, "ret": 0.05, "bench": 0.12}],
 "trades": [{"id": 1, "entry_date": "...", "exit_date": "...", "expiration": "...", "legs": "-P577",
             "contracts": "SPY241220P00577000", "qty": 4, "dte": 32, "entry_S": 588.1, "exit_S": 591.2,
             "delta": -0.30, "iv": 0.15, "entry_premium": 5.07, "exit_cost": 0.85, "pnl": 1664.3,
             "pnl_pct_premium": 0.82, "return_on_margin": 0.037, "fees": 23.6, "margin_at_entry": 44620,
             "days_held": 31, "exit_reason": "1 session(s) before expiry", "stale_exit_price": false}],
 "exit_reasons": [{"reason": "take profit", "count": 67, "pnl": 81234.0}],
 "event_summary": [{"type": "entry skipped", "detail": "...", "count": 3}],
 "events": [{"date": "...", "type": "entry", "detail": "..."}],
 "data_quality": {"lake_snapshot": 35752, "entries_scheduled": 24, "entries_skipped_at_selection": 0,
                  "exits_at_a_stale_price": 1, "position_days_clamped_to_spread_width": 0,
                  "settled_at_expiration": 0, "max_abs_delta_miss": 0.006, "open_leg_stale_days_at_end": 0},
 "rules": [{"rule": "Universe", "setting": "SPY options ..."}]}
```
- `benchmark` is the ticker's total-return close, scaled to `capital` on the first date.
- `drawdown` and `bench_drawdown` are fractions ≤ 0, and `bp_util` is requirement / equity.
- `events` holds at most 2000 rows.
- `data_warnings` (added 2026-12-06; older run files don't have it): data-coverage warnings from `optlab/coverage.py`
  (`docs/DEBUGGING.md` §4w), a list of `{kind, source, message, ...}` with kind `coverage` (sessions without option
  data: `first`, `last`, `window_start`, `window_end`, `window_sessions`, `missing`, `pct_missing`), `gap` (> 5
  sessions: `start`, `end`, `sessions`), `match` (`matched`, `attempted`, `rate`, `top_reason`), `source` (DoltHub
  thin chains, Alpaca indicative quotes) or `error`. Warnings only; the run is unchanged. Portfolio runs carry it for a
  single-ticker overlay (empty for covered calls and multi-name puts).
- Settings that `Config.problems()` rejects return 400 with `detail` set to the joined messages.
- `report` (added 2026-11-09; older run files don't have it, and clients that don't know it ignore it): extended
  stats from QuantStats (`optlab/report.py`), computed on the daily `equity` series from the first session's close,
  252 periods a year:
  ```json
  "report": {"library": "quantstats 0.0.86", "periods_per_year": 252, "rf": 0.0408,
             "rf_source": "mean 1M T-bill (lake.rates_daily.short_rate) over 501 sessions ... = 4.0838%",
             "benchmark": "SPY (total return)",
             "metrics": {"start", "end", "sessions", "total_return", "cagr", "volatility", "sharpe", "sharpe_rf0",
                         "sortino", "sortino_rf0", "smart_sharpe", "prob_sharpe", "calmar", "max_drawdown",
                         "longest_dd_days", "ulcer_index", "recovery_factor", "var_95", "cvar_95", "skew", "kurtosis",
                         "best_day", "worst_day", "best_month", "worst_month", "win_rate_day", "win_rate_month",
                         "omega", "tail_ratio", "alpha", "beta", "r_squared", "information_ratio",
                         "bench_total_return", "bench_cagr", "bench_sharpe", "bench_max_drawdown"},
             "drawdowns": [{"start", "valley", "end", "days", "max_drawdown", "recovered"}]}
  ```
  `rf` is an annual fraction: the mean T-bill over the run, or 0 when the lake can't be read (`rf_source` says
  which). `sharpe`/`sortino`/`prob_sharpe`/`omega` use it; `sharpe_rf0`/`sortino_rf0` don't. `stats.sharpe` =
  `report.metrics.sharpe_rf0`, `stats.volatility` = `volatility` and `stats.max_drawdown` = `max_drawdown` (same
  computation). `stats.total_return`/`cagr`/`sortino`/`calmar` differ by definition: see `docs/DEBUGGING.md` §11.
  `drawdowns` is the top 10 by depth; `days` are calendar days (end − start + 1); `recovered: false` = still open
  at the last session (its `end` is that session). `alpha` is annualised (daily × 252, no rf), `information_ratio`
  is daily (not annualised). On an error the block is `{"error": "..."}`; the run itself never fails on it.

### POST /api/sweep
Body: `{"config": {...}, "param": "put_delta", "values": [0.1, 0.2, 0.3]}`. It runs one backtest per value
without saving any of them.
```json
{"param": "put_delta", "rows": [{"value": 0.1, "total_return": 0.10, "cagr": 0.05, "max_drawdown": -0.13,
                                 "sharpe": 0.48, "win_rate": 0.96, "trades": 23, "max_bp_util": 0.53}]}
```
- `param` may be any numeric Config field (`sweepable` lists the suggested ones); int fields round each value.
- When `param` is `target_dte`, `dte_min` and `dte_max` widen to include each value.
- When `param` is `exit_at_dte`, `exit_sessions_before_expiry` is set to 0.
- At most 25 values are allowed.
- Each row also carries the capacity columns (Exposure tab, `optlab/capacity_curve.sweep_extra`): `capital`,
  `final_equity`, `pnl` (final equity − capital), `units_traded` (Σ trades[].qty), `contracts_capped`,
  `entries_capped`, `capped_share` (capped / (traded + capped)), `impact_cost`, `impact_share` (impact / (pnl +
  impact)), `impact_share_options` (portfolio: over the options P&L), `avg_fill_volume_share`, `partial_exits`,
  `exits_deferred`, `options_pnl`. The volume fields are null unless `max_volume_pct` / `impact_coef` are set.
  `param: "capital"` is how the capacity curve re-runs a config at another starting capital.

### Runs (history)
- **GET /api/runs** lists the saved runs, newest first: `[{"id", "label", "created_at", "ticker", "structure",
  "start", "end", "total_return", "cagr", "max_drawdown", "sharpe", "trades"}]`.
- **GET /api/runs/{id}** returns the full Run.
- **DELETE /api/runs/{id}** returns `{"ok": true}`.
- **GET /api/runs/{id}/trades.csv** returns the trades as CSV, served as a download.
- **GET /api/runs/{id}/tearsheet[?refresh=1]** returns QuantStats' HTML tear sheet (`text/html`, ~0.7 MB, inline
  SVG charts): the run vs its benchmark, titled with the run label, with the rf used. It is built on the first
  request (~2 s) and cached as `results/webapp/<id>.tearsheet.html`; it's rebuilt when the run file is newer or with
  `refresh=1`. DELETE removes it too. 404 for an unknown run, 400 for a run with fewer than 3 sessions. The UI's
  "Tear sheet" button on the results header opens it in a new tab. Works for both kinds and for runs saved before
  `report` existed.
- **GET /api/runs/{id}/report** returns the run's `report` block (above), computed on the spot for runs saved
  before it existed (not written back).
- **GET /api/runs/{id}/regimes** returns the analysis store's `regime_breakdown` for the run: `{run_id, total: {trades,
  pnl, win_rate}, regime_through, dimensions: {vix: [...], term: [...], event: [...]}}`, each row `{bucket, trades,
  win_rate, pnl, avg_pnl, pnl_share}`. Buckets: VIX close at entry `<15`, `15-20`, `20-30`, `≥30` (`n/a` without
  data); `contango` (VIX < VIX3M) / `backwardation`; `event inside` (a scheduled FOMC, CPI or NFP release after the
  entry date, up to the exit date) / `no event`. Each dimension's `pnl` sums exactly (unrounded) to `total.pnl`, the
  run's closed-trade P&L (open positions at the end are not trades). Works for any saved run, both kinds.

### Audit journal (both kinds; `optlab/journal.py`, `docs/DEBUGGING.md` §4l)
Every run saved from now on carries `journal_summary` in its JSON and a sidecar
`results/webapp/journals/<id>.parquet` (rows) + `<id>.account.parquet` (daily snapshots), written by `save_run()`
(Parquet: tracked through Git LFS like the other Parquet in `backtest/`). Runs saved before have no sidecar: the
three endpoints below return 404 with a "run its config again" detail.

- `journal_summary` (in the run JSON): `{rows, days, days_with_rows, by_kind: {kind: n}, decisions: {reason: n},
  cash_residual_max, cash_residual_date, cash_residual_cum, equity_residual_max, trade_pnl_residual_max,
  trades_checked, stray_rows, option_adj_rows, options_value_clamp_max, tolerance (0.01), ok, lake_snapshot, file}`.
- **GET /api/runs/{id}/journal** `?start=&end=&date=&kind=&symbol=&pid=&offset=0&limit=500&dates=false` → `{total,
  offset, limit, rows, kinds, symbols, dates?}`. Rows are in execution order (`date`, `seq`). `kind` is a
  comma-separated list of row kinds, or `option` / `stock` (the families), or `decision:<reason>` (e.g.
  `decision:exposure capped`); `symbol` matches the underlying or the contract; `pid` is a position id
  (`trades[].id`); `limit` ≤ 5000. `dates=true` adds every session with a matching row (for prev/next navigation).
  Row: `{date, seq, kind, symbol, contract, pid, leg, action, qty, price, ref_price, rule, cash_delta, reason, detail,
  evidence: {...}, source: {table, key, field, value, lake_snapshot, ...}}` (see DEBUGGING §4l for the kinds).
- **GET /api/runs/{id}/journal.csv** (same filters, no paging): every matching row, `evidence` / `source` as JSON
  text; a download.
- **GET /api/runs/{id}/account** `?start=&end=&marks=false` → `{rows, summary}`: one row per session `{date, cash,
  equity, options_value, options_value_legs, stock_value, money_market, loan, margin, bp_util, options_margin,
  stock_initial_requirement, stock_maintenance_requirement, cover_credit, bp_used, bp_available (equity + cover
  credit − requirement), entry_room (max_bp_util × equity − requirement), max_bp_util, open, gross_leverage,
  interest_cum, S, cash_flow (Σ cash_delta), cash_residual, equity_residual, n_rows}`; `marks=true` adds `marks:
  [{pid, symbol, contract, side, qty, mark, how: bar|stale|model, bar_date, value, kind, strike, mult, S, T, r, q,
  iv}]` (each open leg at the close; `kind` … `iv` are the inputs it was marked with, recorded since the Exposure tab)
  and `holdings: [{symbol, shares, value, price}]` (shares held, portfolio runs).
- DELETE /api/runs/{id} removes the sidecars too. The CLI reads the same files: `optlab.cli journal <run id> --date
  YYYY-MM-DD [-v]`, and `run cfg.json --json --journal` inlines `journal` and `account` in the printed run.

### Anatomy (both kinds; `webapp/anatomy.py`, `docs/DEBUGGING.md` §4o)
Aggregates for the results' Anatomy tab, computed from the journal sidecar and the run JSON on each request (no cache;
~0.2-0.3 s and ~360 KB, 50 KB gzipped, for the 2.75-year tech5 daily put run). 404 with the journal's "run its config
again" detail when the run has no sidecar. Runs saved from 2026-11-09 also carry, in `/account` rows, `req_by:
{symbol: [options requirement, stock initial requirement]}`, and option fill rows' `evidence.slippage_cash` /
`impact_cash` (the fill's exact slippage / impact cost, ≤ 0); a universe run's `universe.segment_cuts: [{symbol,
segment_end, sold_on, later_periods}]` (reused-ticker cuts).

- **GET /api/runs/{id}/anatomy** →
  ```
  {run_id, kind, start, end, journal_ok,
   waterfall: {start_equity, final_equity (last snapshot), final_equity_stats, sum_bars,
               residual (= final_equity - start_equity - sum_bars), residual_stats, friction_approx_rows, identity,
               bars: [{id, label, value, rows, kinds: {kind: n}, definition, end?: {...}}]},
   bp: {dates, equity, bp_used, bp_available, cover_credit, options, stock, per_underlying,
        by?: {symbol: {options: [...], stock: [...]}} (largest peak first), unattributed? (null unless > 0.01),
        unattributed_max, markers: [{date, type: margin warning|margin call|liquidation|drawdown stop|
        drawdown resume|trailing stop, detail, seq?}]},
   trades: {lanes: [symbol], start, end, links: [{from, to, chain, n}],
            items: [{key, id, symbol, entry, exit, pnl, qty, legs, exit_reason, entry_reason, chain, roll_n,
                     mark: assigned|called away|put exercised|split roll|split|null, open}]},
   guardrails: {lanes: [{id, label, count, contracts_cut, by_reason}],
                items: [{lane, date, n, reasons, symbols, seqs, cut, detail}]},
   universe: null | {label, symbols, periods: [{start, end, signal_date, members, weights, adds, drops}],
                     cuts: [{symbol, date, segment_end, later_periods, source}], delistings: [{symbol, date, reason,
                     value}], reconstitutions, turnover_names}}
  ```
  Bar ids, in order: `premium, long_legs, closes, settlements, assignment, stock, dividends, interest_in,
  interest_loan, fees, friction, open_marks, other` (definitions in DEBUGGING §4o; a bar with no rows and no value is
  left out, `open_marks` always shows). `trades.items`: `key` = index in the run's `trades[]` for closed trades;
  positions still open at the end follow (`open: true`, P&L = their option cash flows + the last marks). `links`: a
  roll chain's consecutive positions (`key` → `key`). Guard-rail lanes: `name_cap, sector_cap, size_cap, volume_cap,
  drawdown, trailing, margin_warning, margin_call`, then `skip:<class>` per entry-skip class (max open, no contract,
  size 0 (buying power), not a member, drawdown stop, regime filter, ...); `items` are one per lane and session
  (`seqs` = the decision rows, for `/journal?date=&kind=decision:<reason>`), `contracts_cut` = Σ (contracts_before −
  contracts_after) of the caps.
- **GET /api/runs/{id}/anatomy/rows** `?bar=<id>&offset=0&limit=200&sort=amount|date` → `{bar, total, amount, offset,
  limit, rows: [journal row + amount (its share in this bar)], end?: {label, amount} (stock / open_marks: the end
  value), marks? (open_marks: the last snapshot's legs)}`; `amount + end.amount` = the bar's value. 400 for an
  unknown bar.

### Exposure (both kinds; `webapp/exposure.py`, `docs/DEBUGGING.md` §4q)
Read-only over a saved run; nothing is saved or written to the lake.
- **GET /api/runs/{id}/greeks** → per session (`dates`, every session of the run):
  ```json
  {"run_id", "kind", "dates": ["2024-11-08", ...], "drawdown": [...], "equity": [...],
   "total": {"delta_shares", "delta_usd", "gamma_shares", "gamma_usd_1pct", "vega_usd", "theta_usd",
             "option_delta_usd", "stock_delta_usd", "option_delta_shares", "stock_delta_shares"},
   "by_symbol": {"SPY": {"delta_shares", "delta_usd", "gamma_shares", "gamma_usd_1pct", "vega_usd", "theta_usd",
                         "stock_delta_shares"}},
   "counts": {"legs", "bar", "stale", "model", "no_iv", "carried", "intrinsic"},
   "summary": {"leg_days", "bar", "stale", "model", "no_iv", "carried", "intrinsic", "iv_vs_engine_max_abs",
               "no_iv_examples": [{date, contract, how, mark, S, strike, T_days, intrinsic, iv_source}],
               "symbols", "pricing_model", "seconds"},
   "conventions": {"delta_usd": "...", ...}}
  ```
  Each array has one value per date (0 when nothing is open). Units: `delta_shares` share-equivalent (contracts × 100
  × deliverable × Δ, plus shares held), `delta_usd` that × the raw close (plus stock value), `gamma_shares` per $1,
  `gamma_usd_1pct` the change of $ delta for a +1% move, `vega_usd` $ per vol point, `theta_usd` $ per calendar day.
  `?date=YYYY-MM-DD` returns that session instead: `{run_id, date, legs: [{pid, symbol, contract, kind, side, qty,
  mult, mark, how, bar_date, S, strike, T, r, q, iv (the engine's), iv_solved, iv_used, iv_source:
  mark|carried|engine|intrinsic, delta, gamma, vega, theta (per share; theta per year, vega per 1.00), delta_shares,
  delta_usd, gamma_shares, gamma_usd_1pct, vega_usd, theta_usd}], total, by_symbol, conventions}` (404 for a date
  that is not a session of the run). Computed on the first request (~0.02 s for the default SPY run, 0.07 s for
  tech5, ~0.4 s binomial) and cached per run in the process (12 runs, keyed by the account sidecar's mtime). 404
  without a journal sidecar; 409 for a sidecar written before the leg inputs were recorded ("run its config again").
- **GET /api/runs/{id}/capacity** `?points=8&lo=&hi=&max_volume_pct=0.10` → the capacity-curve plan: `{run_id, kind,
  capital, points: [capitals], range (how they were chosen), median_entry_units, symbols, frictions: {max_volume_pct,
  impact_coef, by_symbol: {SYM: {class, impact_coef, source}}, source, mixed_classes, note}, run_frictions,
  request: {url: "/api/sweep" | "/api/portfolio/sweep", param: "capital" | "portfolio.capital", body}, estimate:
  {runs, seconds_per_run, seconds, basis}, linear_estimate: {median, p5, pct} (report.capacity), assumptions: [..]}`.
  The client sends `request.body + {param, values: [one capital]}` to `request.url` once per point (progress and a
  stop between points). 400 for a run without an options overlay or without option trades.

### Saved strategies (webapp/strategies.py)
Named starting points for the builder, both kinds, one JSON file each in `results/webapp/strategies/<id>.json`.
The id is made by the server (`s-YYYYMMDD-HHMMSS-<6 hex>`); the name is only a display string, so a name such as
`../../x` never becomes a path, and an id that doesn't match the pattern is a 404. A Strategy:
```json
{"id": "s-20261109-135323-5a038f", "name": "SPY put, 70% TP", "description": "", "kind": "options",
 "config": {...}, "source_run": "20261109-135159-6d93", "created_at": "2026-11-09T13:53:23+00:00",
 "updated_at": "2026-11-09T13:53:23+00:00"}
```
- `config` is what the run endpoints take: for `options` the Config (POST /api/backtest `config`), for `portfolio`
  `{"portfolio": {...}, "options": {...} | null}` (POST /api/portfolio/backtest without `label`). It is parsed and
  checked by the same code (make_config / make_portfolio / make_overlay), stored in full (defaults filled in), and
  a config those endpoints would refuse is a 400 with their message.
- **GET /api/strategies[?kind=options|portfolio]** lists them, most recently updated first.
- **GET /api/strategies/{id}** returns one (404 when unknown).
- **POST /api/strategies** body `{"name", "description"?, "kind", "config", "source_run"?}` creates one and returns
  it. `name`: 1-80 printable characters (whitespace collapsed); `description`: at most 1,000; `source_run`: a run
  id or null. 409 when a strategy of that kind already has the name (case-insensitive); at most 500 strategies.
- **PUT /api/strategies/{id}** body `{"name"?, "description"?, "config"?}` renames, re-describes or replaces the
  config (same checks; the kind can't change) and returns the strategy.
- **DELETE /api/strategies/{id}** returns `{"ok": true}`.

Presets (`/api/meta` `presets`) stay read-only: the UI's "Start from" lists presets, saved strategies and recent
runs; saving after starting from a preset always makes a new strategy, and after starting from a saved strategy
it offers "Update it" (PUT) or a new one. Baseline pinning, diff chips and result deltas are client-only (browser
localStorage `optlab.tweak.*`); they use /api/runs, /api/sweep and /api/portfolio/sweep as they are.

### Intraday (both kinds; `webapp/intraday_api.py`, `optlab/intraday_paths.py`, `docs/DEBUGGING.md` §4p)
Minute-bar views of a SAVED run (options run or a portfolio run with an overlay), read from the lake READ_ONLY; nothing
is written to disk. Fill times come from the run's audit journal (`source.key.et` of the `option_open` / `option_close`
rows); a run without a journal is drawn with its fills at the close. ET minutes are minutes after midnight in
America/New_York of the bar start (570 = 09:30, 960 = 16:00). 404 for an unknown run or trade.
- **GET /api/runs/{id}/trades/{tid}/intraday** → one trade's minute path (`tid` = `trades[].id`; partial exits share
  it), ~0.2 s warm / ~1 s cold:
  ```json
  {"run_id", "trade_id": 3, "symbol": "SPY", "qty": 3, "credit": 7.15, "exit_cost": 21.45, "pnl": -4375.8,
   "exit_reason": "stop loss", "entry_date", "exit_date", "basis": 7.15,
   "legs": [{"contract", "side": -1, "label": "-P751", "kind": "P", "strike": 751.0, "expiration"}],
   "fill_resolution": "minute", "minute_price": "close", "trigger": "close", "resolution_min": 5,
   "points": {"t": ["10-19 10:00", ...], "session": ["2026-10-19", ...], "m": [600, ...],
              "pnl": [...], "lo": [...], "hi": [...], "legs": [[leg prices]], "trail": [null, ...],
              "flag": ["minute" | "partial" | "quiet" | "daily"], "under": [768.34, ...]},
   "markers": [{"kind": "entry" | "exit", "idx", "pnl", "date", "et": "10:00" | "close", "per_share", "reason"?,
                "qty"?, "rows": [{"price", "ref_price", "minute", "et", "date", "seq", "kind", "rule", "action",
                                  "qty", "contract", "source_table", "field", "value"}]}],
   "levels": {"tp": 1072.5, "sl": -4290.0, "tp_pct": 0.5, "sl_pct": 2.0, "trailing_pct": null},
   "sessions": [{"date", "flag", "bars"}], "underlying": {"symbol", "source", "bar_minutes", "note"},
   "coverage": {"sessions", "minute_sessions", "daily_sessions", "bars", "pct", "gold": {...}},
   "journal": true, "seconds", "lake_seconds"}
  ```
  `points` is a session-aligned grid (overnight gaps removed) of `resolution_min` minutes (1, 2, 5, 10, 15, 30 or 65,
  chosen so the covered sessions fit in ~1,600 points); `pnl` = (credit − cost to close) × qty × 100 at the bucket's
  last minute, `lo` / `hi` the bucket's extremes (one leg: the bars' high / low), dollars gross of fees; `legs[k]` each
  leg's carried price; `trail` the trailing-stop level (minute ratchet) when the run has one. A session without
  minute bars (`flag` `daily`) is one point at the close from `lake.option_bars_clean`. `markers.rows` are the
  journal rows of the fill (`date` + `seq` locate them in GET /api/runs/{id}/journal). `under`: the underlying from
  `lake.stock_bars_1h` when it has rows, else `lake.stock_bars_1m` aggregated to 5-minute (≤ 5 sessions) or
  15-minute bars; null for index options.
- **GET /api/runs/{id}/excursions[?refresh=true]** → MAE / MFE of every trade, memoized per run for 15 min
  (`cached`):
  ```json
  {"run_id", "trades": [{"id", "symbol", "legs", "entry_date", "exit_date", "exit_reason", "qty", "credit", "basis",
     "premium_usd", "pnl", "pnl_gross", "pnl_pct", "mae": -4299.0, "mfe": 1071.0, "mae_pct": -2.004, "mfe_pct": 0.499,
     "mae_at": "2026-11-05 13:05", "mfe_at": "2026-11-04 12:53", "method": "minute", "legs_n", "entry_et",
     "exit_et", "sessions", "minute_sessions"}],
   "coverage": {"sessions", "minute_sessions", "pct", "trades_full_minute", "trades_no_minute", "multi_leg_mode",
                "journal"},
   "sources": {"daily_bars", "daily_extremes"?, "multi_leg_minutes"?}, "tp_pct", "sl_pct", "trailing_pct",
   "fill_resolution", "trigger", "seconds", "lake_seconds", "cached"}
  ```
  `mae` ≤ 0 and `mfe` ≥ 0 are dollars (per share × qty × 100, gross of fees) between the entry and exit fills;
  `*_pct` are per share / `basis` (|credit|; a collar: the short call's premium). `method`: `minute`, `daily`
  (sessions without minute bars: the daily high / low), `minute+daily`, `bound` / `minute+bound` (several legs on
  sessions without minute bars: each leg's own extreme, an over-statement). Definitions: DEBUGGING §4p.
- **GET /api/runs/{id}/intraday/coverage** → `{roots, months: [{month, sessions, minute_sessions, pct}], sessions,
  minute_sessions, pct, first_minute_session, last_minute_session, suggested: {start, end, months} | null, gold:
  {option_intraday_daily, stock_bars_1h}, run_start, run_end, entry_time, exit_time, fill_resolution, time_grid,
  time_sweepable}`: minute-bar sessions for every root the run traded, over its range; `suggested` is the latest
  contiguous block of months ≥ 95% loaded, clipped to the run (the time-of-day grid's default range).
- **Time sweeps** (the Intraday tab's entry × exit grid): POST /api/sweep with `param` `entry_time` or `exit_time`, and
  POST /api/portfolio/sweep with `options.entry_time` / `options.exit_time`, take `values` in ET minutes (600 =
  10:00; whole minutes, 09:30-16:14, at most 25). `/api/meta` lists them as `sweepable_times: {"entry_time": [570,
  960, 15], "exit_time": [...]}` (kept out of `sweepable`, whose values the generic Sweep tab writes back as
  numbers). Rows are the usual sweep rows plus `final_equity`, `minute_fill_coverage`, `minute_fills`,
  `minute_fallbacks`, `minute_trigger_exits` (minute mode only) and, from the run's journal, `minute_entry_edge` /
  `minute_exit_edge` (mean fill − daily close per position, $ per share, + = better for the account; minute entries
  and minute SCHEDULED exits only) and `minute_fill_edge` (the total in dollars). The UI grid sends the run's config
  with `fill_resolution: "minute"`, one request per entry time (sweeping `exit_time`), plus one daily-mode
  reference run over the same range.

### GET /api/symbols?indexes=true
With `indexes=true`, index underlyings (SPX) that match come first, with `note` and `options_start` (they have no
prices_adjusted rows, so they are option underlyings only, never holdings).

---

# Portfolio mode (equity portfolios + options overlay on margin)

A second top-level mode. It backtests a long stock/ETF portfolio and can add the options engine as an **overlay
in the same margin account**. The shares count as collateral, so the margin excess they leave can carry naked
options. The engine is `optlab/portfolio.py`; it reuses `optlab/engine.py`'s option mechanics.

## PortfolioConfig (request body field `portfolio`)

| field | type | default | notes |
|---|---|---|---|
| holdings | [{"symbol": str, "weight": float}] | [{"symbol": "SPY", "weight": 1.0}] | target weights as fractions of equity; sum ≤ 1 (the rest stays cash) |
| start, end | date | "2016-01-04", "2026-11-06" | equities go back to 2016; an overlay only trades where option data exists (2024-02 onward) |
| capital | float | 150000 | |
| rebalance | "none" \| "monthly" \| "quarterly" \| "yearly" \| "drift" | "quarterly" | trades on the first session of each period; "drift" trades when any weight is more than `drift_pct` points off target |
| drift_pct | float | 5.0 | percentage points |
| leverage | float | 1.0 | stock exposure = leverage × weight × equity at each rebalance; above 1.0 the excess is financed by a margin loan |
| cost_bps | float | 5.0 | per stock trade, on traded value |
| margin_model | "reg_t" \| "pm" \| "cash" | "reg_t" | reg_t: stock needs 50% for new positions and 25% to stay above a margin call. pm: stock needs pm_move × value. cash: no loan and no naked options. |
| pm_move | float | 0.15 | |
| interest_on_cash | bool | true | positive cash earns the 1M T-bill rate |
| margin_spread | float | 0.015 | a negative cash balance (margin loan) pays T-bill + spread, accrued daily /252 |
| margin_call | "liquidate" \| "flag" | "liquidate" | liquidate: close options (largest requirement first), then sell stock pro rata until the maintenance requirement is met |
| benchmark | str | "SPY" | total-return benchmark |
| dividends | "reinvest" \| "cash" \| "money_market" | "reinvest" | reinvest = DRIP; cash = paid to cash on the ex-date, invested at the next rebalance; money_market = swept to the money market (T-bill, never reinvested; with an overlay `premium: "pool"` it can fund contracts) |

Valuation: with `dividends: "reinvest"` holdings trade and are valued at `prices_adjusted.close_tr` (split- and
dividend-adjusted), so dividends are reinvested. Otherwise they trade at `close_adj` (split-adjusted only) and
each ex-date pays `div` per share (`data.equity_prices`, backed out of `close_tr` in DuckDB SQL, so `cash` plus
immediate reinvestment equals DRIP exactly). The benchmark is always `close_tr`. Fund fees: each holding's latest expense ratio from `lake.silver.fund_profiles` (Yahoo) is reported, never
deducted: it is already inside the fund's NAV and so inside `close_tr`/`close_adj`. Stats `fund_expenses`
(Σ value held × ratio / 252 per session, dollars) and `avg_expense_ratio` (value-weighted, stocks count as 0) appear
only when a holding has a ratio; the rules get a "Fund fees" row. A symbol with no price on a day keeps its last price. When a holding stops trading
for good (delisted), it is sold at its last price into cash and an event is logged. Shares are fractional.

The overlay is an options `Config` (the request body field `options`; null means no overlay). Its `ticker` is the
option underlying; its start, end and capital are ignored in favor of the portfolio's, and so are its
`margin_model`, `pm_move`, `margin_call` and `interest_on_cash` (one account, one set of rules; the run's
`config.options` shows the values actually used). Entries are scheduled only from `options_start` (2024-02-01).
Its sizing and guard rails run on the **shared account**:

- `equity` = cash + stock value + options value.
- `requirement` = stock requirement + options requirement. New positions use the stock initial rate; the margin-call check uses the stock maintenance rate.
- Room for a new option trade = `max_bp_util × equity − (stock initial requirement + options requirement)`.
- `sizing: "bp_pct"` sizes on the **margin excess**: `floor(bp_pct × (equity − stock initial requirement) / requirement per contract)`. With no stock this is exactly the options-only rule. `risk_pct` stays a share of equity; `fixed` is unchanged.
- `bp_base: "equity"` (JSON only; default `"excess"`): `floor(bp_pct × equity / requirement per contract)`, room = `min(max_bp_util × equity − options requirement, equity − stock initial − options requirement)`; `vix_steps` targets count the options requirement only.
- `quotes: "optionsdx"` works as an overlay with ticker SPX and `put_underlyings: "none"` (entries 2010-01-04..2023-12-29; refused with a covered structure, `put_underlyings` 'all'/list, `put_assigned: hold`, `early_assignment: rule` or a universe).

Order within each session (`optlab/portfolio.py` docstring): 0) stock prices; delisted holdings sold at their last
price → 1) option marks → 2) option exits → 3) interest (positive cash × T-bill/252 when `interest_on_cash`; negative
cash × (T-bill + `margin_spread`)/252, always) → 4) margin check, liquidation (options largest requirement first,
then stock pro rata, down to the maintenance requirement) → 5) stock trades: the initial buy, then scheduled or drift
rebalances → 6) option entries → 7) the daily record at the close.

Stock trade details: rebalance targets are `leverage × weight × equity`, sized on equity net of that rebalance's own
cost (so a 100% portfolio leaves no loan). A holding with no price on the first session is bought (reason
"initial") on its first priced session. Delisting sales have no cost. Under `cash`, buys are limited to the cash on
hand. Validation: `leverage` ≤ 2 under reg_t, ≤ 1/pm_move under pm, ≤ 1 under cash; a symbol with no prices from
`start` on is a 400.

**Covered call overlay** (`options.structure: "Covered call"`, `optlab/engine.py` `simulate()` docstring):
- Underlyings: `options.cc_underlyings` (default every holding). All of them trade in the one account. On each entry
  date every underlying runs the normal selection on its own chain (its own expiry pick, BS delta at its own spot,
  dividend yield and rate, DTE window, `min_volume`, `max_delta_miss`, `min_credit` per share, its own cost basis for
  the guard), selected in parallel threads. Every position keeps its underlying (`trades[].symbol`); take profit,
  exits, expiry, call-away, rebuy and dividends apply per position and holding.
- Size, per holding: one call per 100 real shares held (real shares = value / raw close, so DRIP shares count) that
  no open call on that holding already covers. `fixed` sizing caps each entry at `fixed_qty`; `max_contracts` caps
  each entry; `bp_pct` and `risk_pct` are ignored. Skips are `entry skipped` events per holding (prefixed
  `"SYM: "` with several underlyings): "SYM: 52 shares, below one contract (100 shares)", "no uncovered shares
  (...)", and the selection skips (no bars, delta miss, min credit).
- Margin: covered contracts add no requirement, and their liability is added back to equity in the margin-call test
  (the shares secure it), so a cash account works. Contracts left uncovered after a rebalance or margin-call sale
  carry naked-call margin (cash account: a margin call closes them), and the day it happens a "calls uncovered"
  event names the holding and the sale ("AAPL: the scheduled rebalance left 1 of 2 open call contract(s) uncovered
  (141 shares = 1 round lot(s)): naked-call margin until they close").
- Expiry with raw close > strike: the covered contracts are assigned. 100 shares each leave at the strike (a
  `rebalances` row with reason "called away", `value` = −strike × shares; cash += the same), the trade's
  `exit_reason` is "called away", `exit_cost` 0 (P&L = credit − fees), `shares_called_away` set. Then:
  - `called_away: "rebuy"` (default) buys them back at the next session's close ("rebuy after call-away" row,
    normal `cost_bps`), but only as many as free cash pays for: operating cash + the money-market balance (spent
    last; `stats.money_market_to_rebuys`), cash ≥ 0 after costs, never a loan. The rest stays pending and is retried
    on covered-call entry dates (before round-lot top-ups); a scheduled/drift rebalance clears it ("rebuy cleared"
    event). A partial fill logs "AAPL: bought back 63.2 of 100.0 shares at $231.40 ($14,624, all free cash); 36.8
    pending"; a full first-day fill keeps the old text.
  - `"rebuy_margin"`: all of them at the next close, borrowing if cash is short (a cash account buys only what cash
    allows). Reproduces the pre-2026-11-09 results exactly.
  - `"cash"` waits for a scheduled or drift rebalance.
  - Re-entry (`cc_reenter_after_rebuy`, default true; not with `"cash"`): the session a buy-back fills, if it is not a
    scheduled entry date and the holding has ≥ 100 uncovered shares, a new call is selected and sold at that close
    with every normal rule (delta, DTE, volume, max miss, min credit, basis guard on the updated basis, max_open).
    Its trade has `entry_reason: "re-entry"` (others "scheduled"), its entry event ends "(re-entry after rebuy)";
    no qualifying contract → a "re-entry skipped" event. `stats.cc_reentries`, `cc_holdings[].reentries` /
    `reentries_skipped`, `data_quality.reentry_prefetch_rounds` / `reentry_on_demand_queries`. With weekly entries
    (or monthly entries on monthly expiries) every buy-back already falls on an entry date, so nothing changes.
  Strikes settle against the raw close, never `close_tr`.
- Dividends: credited on the ex-date to the shares held at the previous close, so shares called away before it get
  none. Early exercise before an ex-date is off by default (`early_assignment: "rule"` models it, see "Realism");
  an ITM call whose extrinsic value was below the dividend the session before is logged as an "early assignment
  risk" event.
- Round lots (`cc_round_lots: true`; off by default):
  - On each scheduled entry date (from option data on), after the rebalance and before the calls are sized, every
    covered holding whose real share count isn't a whole multiple of 100 is bought up to the next one
    (ceil(real / 100) × 100 real shares; DRIP units converted at close_tr / raw close) at that session's close,
    `cost_bps` applied. Order: cheapest to complete first (shortfall × raw close). Paid only from free cash = the
    account's cash balance, which includes the money-market balance (spent after the plain cash;
    `stats.money_market_to_lots`): never a loan, never a sale, cash stays ≥ 0 after costs. A top-up that doesn't fit
    the remaining cash is skipped for that date and retried on the next.
  - Each purchase is a `rebalances` row with reason "round lot" and a "round lot" event
    ("GOOGL: bought 13.78 shares ($2,714) from cash to complete a round lot (200); cash $6,852 → $4,138"). The first
    unfunded attempt per holding logs a "round lot skipped" event.
  - Scheduled and drift rebalances never sell a holding below 100 × its open calls ("rebalance held" event); the
    proceeds kept back shrink that rebalance's buys, and when they exceed the buys the other holdings sell the
    difference pro rata, so holding a lot never creates a loan. Drift ignores a holding's excess up to its kept lot.
    Weights therefore drift above target while calls are open, by design. Margin-call sales and delisting sales
    still override.
  - Stats add `cc_lot_topups`, `cc_shares_bought_for_lots`, `cc_cash_used_for_lots` (incl. costs) and
    `cc_rebalances_held`; `cc_holdings` rows add `lot_topups`, `shares_bought_for_lots`, `cash_used_for_lots`,
    `lot_topups_unfunded` and `rebalances_held`. A holding that never sold a call because free cash never covered
    its top-up has `never_traded` "64 shares; free cash never covered the round-lot top-up (cheapest $14,492, most
    free cash $13,179)", and the run warning names it.
  - With `called_away: "rebuy_margin"` a loan can still appear later from the buy-back after a call-away (at the
    next close, above the strike); the default `"rebuy"` buys back from free cash only, so it cannot.
- A worthless expiry (any structure) has `exit_reason` "expired worthless"; one settled in the money (not called
  away) stays "expired (intrinsic)".
- Preview (`/api/portfolio/preview`): every underlying is previewed in parallel. `overlay_by_holding` has one row
  each: `{"symbol", "shares", "lots", "contracts", "ok", "reason", "date", "spot", "contract", "strike", "delta", "iv",
  "credit", "premium" (credit × contracts × 100), "expiration", "dte"}` (`reason` is the skip reason, or
  "73 shares at the starting capital, below one contract (100 shares)"). `overlay` is the trade card of the first
  holding that can trade (`overlay_symbol`); its `contracts_at_start` = that holding's round lots at `capital`;
  `margin_per_contract` 0; the payoff, max profit, max loss and breakeven include the 100 shares bought at the
  spot. Each holding under 100 shares also adds a `warnings` string.
- Extra `stats`: `cc_contracts_sold`, `cc_take_profits`, `cc_called_away`, `cc_shares_called_away`,
  `cc_strikes_raised`, `cc_skipped_below_basis`, `cc_skipped_no_shares`, `cc_early_assignment_risk`,
  `cc_uncovered_days` (account days with any uncovered contract), `cc_underlyings` (count), `cc_rebuys_full`,
  `cc_rebuys_partial`, `cc_rebuy_pending_shares` (end), `cc_rebuy_cleared_shares`, and with one underlying
  `shares_end`, `cost_basis_end`, `net_basis_end` (null with several: see `cc_holdings`). Events add "called away",
  "rebuy", "strike raised", "early assignment risk" and "calls uncovered".
- `cc_holdings` (Run, top level): one row per underlying, then a `"TOTAL"` row: `{"symbol", "contracts_sold",
  "positions", "premium" (credit × qty × 100 of every call sold, incl. open ones), "options_pnl" (closed trades net
  of fees + open calls marked at the last close), "take_profits", "expired_worthless", "called_away",
  "shares_called_away", "dividends" (cash or DRIP-reinvested, per the dividend mode), "shares_start" (real shares at
  the first entry date), "shares_end", "cost_basis_end", "net_basis_end", "open_contracts", "strikes_raised",
  "skipped_below_basis", "skipped_no_shares", "skipped_below_one_contract", "early_assignment_risk", "rebuys_full",
  "rebuys_partial", "rebuy_pending_shares", "reentries", "reentries_skipped",
  "uncovered_days", "never_traded" (null, or why: "52 shares, below one contract", "no option data in range", or the
  most common skip reason)}`. TOTAL sums the additive fields (`contracts_sold`, `positions`, `premium`,
  `options_pnl`, the counts, `shares_called_away`, `dividends`, `open_contracts`); shares, bases and
  `uncovered_days` are null there. TOTAL `options_pnl` = `stats.options_pnl`, TOTAL `contracts_sold` =
  `stats.cc_contracts_sold`. With several underlyings, a `warnings` string lists the holdings that never sold a
  call: "covered calls never traded on MSFT: 88 shares, below one contract; META: 64 shares, below one contract".

**Put assignment overlay** (`options.structure: "Short put"` with `put_underlyings` and/or `put_assigned: "hold"`;
`optlab/engine.py` `simulate()` docstring, `docs/DEBUGGING.md` §4e). Off by default; with every new field at its
default the run is the single-ticker cash-settled put overlay, unchanged.
- Universe: `put_underlyings` `"all"` or a list runs the normal selection on each holding's own chain (in parallel,
  as for covered calls); entries run per underlying in holdings order; `max_open` counts across all of them.
- Start in cash (the "wheel the basket" setup): give the holdings their weights, set `put_underlyings: "all"`,
  `put_buy_holdings: false`, `put_assigned: "hold"`, `exit_sessions_before_expiry: 0`, `rebalance: "none"`. Weights
  of 0 are not used for this: a holding with weight 0 is not a holding (`PortfolioConfig.symbols()`); the weights
  only feed `bp_split: "weight"`.
- Assignment (`put_assigned: "hold"`): on the expiration session (or the first session after), raw close (never
  `close_tr`) < strike → the trade closes at exit cost 0 with `exit_reason` "put assigned" and `shares_assigned`
  (100 × qty; the field is on every trade when hold is on), and 100 × qty real shares enter that holding at the
  strike: cash −= strike × shares, cost basis += the same, no `cost_bps`; a `rebalances` row with reason
  "put assigned" (value = strike × shares, `price` in sleeve units) and an event "put assigned". The shares are then
  ordinary holdings: dividends per the dividend mode, stock margin (reg_t 50% initial / 25% maintenance), and a
  margin call liquidates options first, then sells stock pro rata. With `put_buy_holdings: true` and a scheduled or
  drift `rebalance`, the rebalance trades assigned shares back to target (warning). Early assignment: off by default;
  `early_assignment: "rule"` (see "Realism").
- Sizing: `bp_pct` of the margin excess (equity − stock initial requirement, so assigned stock shrinks later puts),
  per underlying × its `bp_split` share.
- Extra `stats` (only when active): `put_underlyings` (count; with `put_underlyings` or hold), `put_assignments`,
  `put_shares_assigned`, `put_cash_assigned` (hold). `data_quality.put_underlyings` lists the underlyings.

## Endpoints

### GET /api/symbols?q=AA&limit=20
Symbol search over `lake.security_master`. Symbol-prefix matches come first (exact, then shorter symbols, then
priced before unpriced), then name matches (case-insensitive substring). `limit` is capped at 100; an empty `q`
returns `[]`. Dates may be null (no prices in the lake).
`[{"symbol", "name", "has_options", "first_price_date", "last_price_date", "delisted_on"}]`

### GET /api/meta additions
`"portfolio": {"defaults": {...PortfolioConfig...}, "presets": [{"name", "description", "portfolio": {...},
"options": {...} | null}]}`. Presets:
- 100% SPY
- 60/40 SPY/IEF
- Megacap tech equal weight (AAPL, MSFT, NVDA, GOOGL, AMZN, META)
- All-weather-ish (VTI 40, TLT 30, IEF 15, GLD 15)
- 100% SPY + SPY 30Δ put overlay at 30% of margin excess
- 60/40 + SPY 16Δ strangle overlay
- KO + 15Δ covered call, 60% take profit ($62k ≈ 1,000 KO shares, dividends to cash, no rebalancing, weekly checks,
  28–49 DTE, hold to expiry, rebuy after a call-away)
- 19 famous asset mixes and factor sleeves, rebalanced yearly (`FAMOUS_P_PRESETS`): Classic 60/40 (Bogle), Dalio
  All Weather, Browne Permanent Portfolio, Golden Butterfly, Buffett 90/10, Bogleheads three-fund, Swensen
  (Unconventional Success), Larry Swedroe, Coffeehouse (Schultheis), Faber Ivy 5, Talmud 1/3s, seven single-factor
  ETFs (VTI, IJS, VTV, VUG, MTUM, USMV, QUAL) and an equal-weight factor blend. Weights, sources and ETF
  substitutions: `docs/DEBUGGING.md` §4 "Presets".

The overlay presets start on 2024-02-01 (option data). `meta.portfolio` also carries `"rebalances"` (the
rebalance choices), `"margin_models"`, and `"sweepable"`: `{"portfolio.leverage": [from, to, step], ...,
"options.put_delta": [...], ...}`.

### POST /api/portfolio/preview
Body: `{"portfolio": {...}, "options": {...} | null, "as_of": "YYYY-MM-DD" | null}` (default: the latest session).
This shows the portfolio as if it were bought at `capital` on that date.
```json
{"date": "2026-11-06", "capital": 150000,
 "holdings": [{"symbol": "SPY", "name": "SPDR S&P 500", "weight": 1.0, "price": 735.29, "shares": 204.0,
               "value": 150000.0}],
 "stock_value": 150000.0, "cash": 0.0, "loan": 0.0,
 "requirement": {"stock_initial": 75000.0, "stock_maintenance": 37500.0},
 "buying_power_excess": 75000.0,
 "overlay": { ...same object as /api/preview..., with "contracts_at_start" sized from the shared account } | null,
 "warnings": ["NVDA has no price before 2016-01-04", "..."]}
```
- `date` snaps back to the latest priced session on or before `as_of`.
- `price` is the raw close on that date (the backtest values holdings at `close_tr`, which equals the raw close on
  the latest session). No trading cost is applied. `shares` are fractional.
- `cash` = capital − stock value (negative when leverage > 1); `loan` = max(−cash, 0).
- A holding without a price on that date has `price: null`, `shares: 0`, `value: 0` and a warning.
- `overlay` is `{"ok": false, "date", "reason"}` when no trade qualifies (as in /api/preview). Its
  `contracts_at_start` uses the bp_pct-of-margin-excess rule above, capped by the room.

### POST /api/portfolio/backtest
Body: `{"portfolio": {...}, "options": {...} | null, "label": "optional"}`. It saves the run like
/api/backtest and returns a Run with `"kind": "portfolio"`. The shape is the options Run plus:
- `config` = `{"portfolio": {...}, "options": {...} | null}`.
- `series` adds `stock_value`, `options_value`, `cash`, `loan` (≥ 0), `gross_leverage` (stock value / equity),
  `interest_cum` (net interest, + = earned), and `options_pnl_cum` (realized + unrealized options P&L, net of
  fees). `cash` is the raw balance (negative while there is a loan; `loan` = max(−cash, 0)). `margin`/`bp_util`
  use stock *initial* + options requirement. `benchmark` is the portfolio's `benchmark` symbol. `spot` is the
  overlay underlying's raw close (all null without an overlay; a covered call on several holdings: the first one's).
- `holdings_series`: `{"date": [...], "weights": {"SPY": [...], "IEF": [...], "cash": [...]}}`, sampled weekly
  (the last session of each week), as fractions of equity. With an overlay it also has `"options"` (the options'
  market value / equity, usually slightly negative). `cash` is negative under a loan. The weights sum to 1.
- `attribution`: `{"equity_sleeve": $, "dividends": $, "options": $, "interest": $, "money_market_interest": $,
  "stock_costs": $, "option_fees": $}`. These sum to final equity − capital. `dividends` is cash dividends paid
  out (0 with DRIP, where they are inside `equity_sleeve`); `money_market_interest` is the T-bill earned on the
  money-market balance (`interest` is the rest of cash and the loan). `equity_sleeve` is the stock P&L before costs, `options` the option P&L
  before fees (slippage included); `stock_costs` and `option_fees` are ≤ 0.
- `rebalances`: at most 3000 rows of `{"date", "symbol", "shares_delta", "price", "value", "cost", "reason"}`.
  `reason` is "initial", "scheduled", "drift", "margin call", "delisted", "called away", "rebuy after
  call-away" or "round lot". `value` is signed (+ buy, − sell);
  `price` is the close_tr the trade filled at.
- `stats` adds `options_pnl` (net of fees), `interest_paid`, `interest_earned` (both ≥ 0), `max_gross_leverage`,
  `avg_gross_leverage`, `max_loan`, `rebalance_count` (sessions with a scheduled or drift rebalance; the initial
  buy is not counted), `turnover` (traded value excluding initial buys / average equity per year),
  `margin_calls` (sessions with a margin call) and `stock_costs`.
- `trades` holds the overlay's option trades (an empty list without an overlay). Each has `symbol`, the underlying
  (also the second column of `trades.csv`).
- `events` adds the types "initial buy", "rebalance" and "delisted"; a margin call that sells stock logs a second
  "margin call" row.
- `warnings`: the same strings as the preview's (late or delisted holdings, an overlay before option data, a loan), plus, when an overlay is configured and every scheduled entry was skipped, one string starting `the overlay opened no trades:` that names the most common skip reason. For a `min_credit` skip it also gives the per-contract equivalent and the credits actually offered (min credit is per share).
- `data_quality` adds `stock_trades` and `holdings_delisted`.
- `rules` covers the portfolio rules plus the overlay rules (prefixed "Overlay: ").

### POST /api/portfolio/sweep
Body: `{"portfolio", "options", "param", "values"}`. `param` is `"portfolio.<field>"` (numeric: leverage,
drift_pct, cost_bps, margin_spread) or `"options.<field>"` (any sweepable options field). The response has the
same shape as /api/sweep (capacity columns included), and its rows add `options_pnl` and `max_gross_leverage`. Any
numeric portfolio field may be swept (also `pm_move`, and `capital` since the Exposure tab's capacity curve: the
overlay follows the portfolio's capital); `options.capital` stays a 400. An `options.*` sweep without an overlay is
a 400. Nothing is saved.

### Runs
`/api/runs` items add `"kind": "options" | "portfolio"`, and portfolio items add `"holdings"`, a short string such
as "SPY 60 / IEF 40" ("cash" when empty). For portfolio items `ticker` and `structure` are the overlay's (null
without one) and `start`/`end` are the portfolio's. Runs saved before portfolio mode have no `kind` in their file
and list as "options". GET, DELETE, the CSV endpoint, `/tearsheet` and `/report` work for both kinds (a portfolio
run's `report.benchmark` is the portfolio's `benchmark` symbol). A portfolio run's trades.csv holds the
option trades; **GET /api/runs/{id}/rebalances.csv** returns its rebalances (404 for an options run).

## Required engine checks (run once, report the numbers)
1. **Equity only:** holdings SPY 1.0, rebalance none, cost 0, interest off, no overlay, capital 150000, 2016-01-04 → 2026-11-06. Final equity must equal 150000 × close_tr(end) / close_tr(start).
2. **All cash plus overlay:** holdings empty, interest off, overlay = the default options Config, start 2024-11-08. The result must match the options-only run exactly: final equity 162277.38, 23 trades.
3. **SPY 100% plus the SPY 30Δ put overlay at bp_pct 0.30, Reg-T, 2024-11-08 onward:**
   - Hand-check the first entry: equity 150k, stock initial requirement 75k, the put's requirement per contract, and the contracts sized.
   - Report the final equity, the attribution and its sum, the max loan and any margin calls.

---

# Market section (GET /api/market/{tab})

A third top-level mode (`#/market`), next to Options and Portfolio: a read-only dashboard of the US market in 9
sub-tabs. No backtest runs here. Code: `optlab/market.py` (core: shared SQL, memo, helpers, legacy payload),
`optlab/market_tabs.py` (registry), `optlab/market_<tab>.py` (one per tab), `optlab/market_cache.py` (local
incremental cache for the two panels without a gold table: breadth, the implied-correlation basket), `webapp/api.py` (`market_tab`, `market_dashboard`), `webapp/frontend/src/components/market/`
(`Market.tsx`: tab strip and routing; `tabs/<Tab>.tsx`: one per tab; `tabs/registry.ts`; `tabStore.ts`: per-tab
fetch; `kit.tsx`: shared building blocks).

## Tabs: GET /api/market/{tab} (what the page uses)

The page is 9 sub-tabs, deep-linkable as `#/market/<tab>` (`#/market` = today, the default): `today`, `overview`,
`ideas`, `equities`, `breadth`, `volatility`, `options`, `events`, `sentiment`. Each tab's payload comes from
`optlab/market_<tab>.py` `build(q)`, dispatched by the registry `optlab/market_tabs.py` (all 9 registered; unknown
tab → 404). Each payload is
memoized per tab for 15 min; `?refresh=true` marks every Market memo stale (all tabs, shared queries, the legacy
payload) and rebuilds the requested tab. The server prebuilds the tabs in `TABS` order (today first) at start. The frontend
fetches a tab when it is first opened. The legacy `GET /api/market` below still works (same memoized shared queries,
same shape) for scripts; the page no longer calls it.

Every tab payload starts with `{"tab", "as_of", "snapshot", "built_at", "seconds", "query_seconds"}` and ends with
`panels` (added 2026-12-06; `optlab/market_panels.py` `meta()` over the tab module's `PANELS`): `{panel_id: {sources:
[{source, label, data_date, behind, last_final, status: "fresh" | "lagging" | "stale" | "static", cadence, check:
{table, newest, basis, max_lag} | null}] (worst first), verdict: {status: "validated" | "context" | "noise" | "none",
study, study_url, note} | null}}` (`{}` when the freshness query failed). In between:
- **today** (`optlab/market_today.py`, added 2026-12-06): `as_of_sources` ({source label: newest date}: market
  regime, SPY skew, option volume, Alpaca option snapshot, screener, insider filings complete to); `regime: {date,
  since, n, vix: {value, prev, pct, median, bucket}, term: {value (VIX/VIX3M), prev, pct, median, vix3m}, skew: {date,
  value, prev, pct, pct_spy_only, pct_spx_2010_2023, median, n, today_source, history, spx_first, spx_last, spy_first}}`
  (`pct` = share of 2010+ sessions at or below today; `skew` = `{error}` when its cache build failed); `study: {vix,
  bucket, study_url, runs: [{run, label, n, n_all, win, median, p5}], text, analog}` (research/spx_put_real_quotes
  trades in today's VIX bucket; `analog` as in `ideas`); `changes: {unusual: {date, rows, rule}, insiders: {data_end,
  sessions, rule, rows: [{issuer_cik, symbol, formed, insiders, usd, first_buy, last_buy, roles, officers, directors,
  plan_days, plan_blank, names}]}, earnings: [{symbol, date, source, yahoo_next, cadence_next, ...}], exdiv: [{symbol,
  ex_date, amount, source}], window_days, window_from, holdings}`; `signals: [{name, status: "validated" | "context",
  note, study, study_url, rows: [{symbol, text, ...}], error}]` (the `optlab/signals.py` registry, in order).
- **ideas** (`optlab/market_ideas.py`, added 2026-12-06): `cards` (one per `lake.holdings_option_candidates` row of
  the newest `as_of_date`):
  ```json
  {"symbol": "SPY", "kind": "C", "structure": "Covered call", "target_dte": 30, "target_delta": 0.3,
   "contract": "SPY261231C00755000", "expiration": "2026-12-31", "dte": 28, "strike": 755.0, "spot": 739.18,
   "premium": 4.58, "premium_source": "bar close (last trade) 2026-12-03", "delta": 0.2957, "iv": 0.1219,
   "otm_pct": 0.0214, "yield_ann": 0.0808, "yield_on_strike_ann": 0.0791, "open_interest": 2734, "volume": 844,
   "iv_rank": 0.1905,
   "quote": null | {"date", "bid", "ask", "mid", "spread", "spread_pct", "iv", "delta", "feed"},
   "extrinsic": 4.58,
   "exdiv": null | {"ex_date": "2026-12-18", "amount": 1.888834, "source": "declared" | "projected", "last_ex",
                    "gap_days", "in_life": true, "pct_spot": 0.00256, "extrinsic": 4.58, "at_risk": false,
                    "bucket": "0.25-0.5%", "at_risk_holdout": 0.054, "at_risk_train": 0.062},
   "earnings": null | {"date", "source": "yahoo" | "8-K cadence", "yahoo_next", "yahoo_timing", "cadence_next",
                       "last_8k", "gap_days", "in_life"},
   "flags": [{"kind": "exdiv" | "earnings" | "spread" | "coverage", "level": "warn" | "info", "study", "status", "text"}],
   "analogs": null | [{"source": "optionsdx" | "dolthub", "label", "vix_bucket": "15-20", "n", "first", "last",
                       "expiry": {"n", "keep50", "median", "p5", "loss"}, "managed": {"n", "keep50", "median", "p5"}}],
   "backtest": {"mode": "options" | "portfolio", "options": {partial Config}, "portfolio": null | {partial PortfolioConfig}}}
  ```
  plus `holdings`, `coverage` ({symbol: {source, first, last, sessions, warnings, ok}}), `vix`, `vix_date`,
  `vix_bucket`, `quote_date`, `studies`, `exdiv_buckets`, `analog_rules: {delta_tol, dte_tol, manage_dte,
  vix_buckets}`. The page passes `backtest` to `applyDraft(mode, options, portfolio)`. `analogs` is null for single
  stocks (no quote history); OptionsDX aggregates only, never vendor rows.
- **overview:** `state`; `indexes` (as below); `vol` (= `vol.stats` below); `breadth: {min_obs, today, median_tail}`;
  `tail` (last 63 sessions: `date, spx, vix, vix_term, vrp20, r_10y, slope_10y_2y, vix_pct`); `spx` (`date, spx`, every
  session since 2000); `events` (next 3); `next` = What happened next:
  ```json
  {"today": {"date": "2026-11-06", "spx": 7376.86, "vix": 25.64, "vix_pct": 0.9522, "vix_term": 1.0423, "vs200": 0.00707,
             "dd52": -0.05654, "d_vix": "ge90", "d_term": "backwardation", "d_trend": "above", "d_dd": "5-10"},
   "dims": {"vix": {"label": "...", "buckets": {"lt25": "below 25th", ...}}, "term": {...}, "trend": {...}, "dd": {...}},
   "sets": [{"id": "all" | "three" | "two" | "base", "min_k": 4, "label": "...", "days": 65, "episodes": 18,
             "episodes_1m": 17, "first": "2007-03-05", "last": "2026-11-06"}],
   "horizons": [{"key": "f1w" | "f1m" | "f3m" | "f6m", "label": "1W", "sessions": 5}],
   "stats": [{"set", "basis": "days" | "episodes", "h", "n", "median", "mean", "pct_pos", "worst", "best", "p25", "p75"}],
   "risk": [{"set", "basis", "n_1m", "mae1m_median", "mae1m_worst", "n_3m", "mae3m_median", "mae3m_worst", "mae3m_share_10",
             "n_vix", "vix1m_median", "vix1m_mean", "vix_chg_median", "vix_lower_share"}],
   "episodes": [{"set", "ep_id", "start", "end", "days", "spx", "vix", "k", "m_vix", "m_term", "m_trend", "m_dd",
                 "f1w", "f1m", "f3m", "f6m", "mae3m", "current"}],
   "hist": [{"set", "h", "lo", "n"}], "bins": {"f1w": 0.01, "f1m": 0.02, "f3m": 0.04, "f6m": 0.05},
   "gap": 5, "small_n": 10,
   "backtest": {"supported": false, "config": null, "partial": {}, "missing": ["..."], "reason": "..."}}
  ```
  Sets: sessions matching the newest session on all 4 / ≥ 3 / ≥ 2 dimensions, and `base` = every classified session
  (2000-12-29 on). Dimensions: `vix_pct_252` bucket (< 0.25, < 0.75, < 0.90, ≥ 0.90), VIX/VIX3M (≥ 1 = backwardation,
  null before 2006-07-17), SPX vs its 200-session mean, SPX vs its 252-session closing high (> −5%, > −10%, > −20%, else).
  Episodes: consecutive matching sessions with gaps of ≤ `gap` sessions bridged; `basis: "episodes"` uses each episode's
  first day only (for `base`, both bases are all days). Returns are SPX price returns over 5/21/63/126 sessions;
  `mae*` = lowest close in the next 21/63 sessions vs the entry close (≤ 0); `vix1m` = VIX 21 sessions later.
  `backtest.supported` is true only when every condition maps to an existing `engine.Config` guard rail (today only
  `vix_pct_max` for the < 25 bucket and `require_contango` exist, so it is false); then `config` is a partial Config the
  page passes to `applyDraft('options', config)`.
- **equities:** `history` (`date, spx, ndx, rut, spx_sma50, spx_sma200, spx_dd52`), `backwardation`, `indexes`, `etfs`,
  `rs` (relative-strength ratios), `rrg` (sector rotation map), `season` (months, holidays, weekdays).
- **breadth:** `series` (`date, pct50, pct200, ad_line, nh, nl, nhnl_pct, osc, summation, spx`), `universe`, `tiles`,
  `today`, `takeaway`, `tone`, `params` (gold `lake.market_breadth_daily`; `params.source`, `params.source_rows`).
- **volatility:** `history` (`date, vix, vix9d, vix3m, vvix, skew, vix_term, vix_pct, vvix_vix, rv20, vrp20`),
  `backwardation`, `vol: {stats, term}`, `corr: {history, today, basket, basket_gaps, basket_n}` (local cache
  `volatility_corr_basket`), `skew: {history, today}` (gold `lake.spy_skew_daily`).
- **options:** `breadth: {min_obs, history, today, histogram, movers, key}`, `putcall: {history, stats}` and
  `unusual: {rows, date, n_unusual, n_active, min_volume, multiple}` (gold `lake.option_volume_daily`),
  `gex: {dates, strikes, flip, min_contracts}`, `cboe_pc` (below).
- **events:** `history` (`date, r_3m, r_2y, r_10y, slope_10y_2y, slope_10y_3m`), `rates: {curve}`, `events` (next 8),
  `moves`, `priced`.
- **sentiment:** `insider: {data_end, weeks, clusters, params}` (gold `lake.insider_activity`), `analysts: {asof, n30,
  names30, firms30, up30, down30, pt_med30, days, sectors, weekly, names}` (gold `lake.analyst_actions`),
  `news: {daily, level_break, avg_base, tickers, week_from, week_to, names, max_symbols, min_mentions}` (gold
  `lake.news_mentions_daily`, daily counts from `lake.silver.news`). Since 2026-12-06: `insider.weeks` also has
  `buyers_officer|director|ten_percent_owner` (+ `…4` 4-week sums), `sellers_plan`, `sellers_noplan`,
  `sellers_noplan4` (NULL before `insider.plan_start` = 2023-04-01); each cluster has `officers, directors, ten_pct,
  other_role, ceo_cfo, plan_buyers, titles` (`lake.insider_activity_roles`); `cboe_pc` (EQUITY, TOTAL; no `oi_ratio`).
- **Cboe put/call block `CboePc`** (`optlab/market_cboe.py` `subset()`, added 2026-12-06; `lake.cboe_put_call_daily`):
  `{products: [{key, label, note, stats, history?}], coverage: [SourceCoverage], source, etp_split: "2012-06-11",
  oi_start: "2019-10-07"}`. `stats`: `date, last, prev, last_10d` (mean of the last 10 daily ratios), `oi_last, pct,
  pct_10d, pct_5y, pct_10d_5y, oi_pct` (share of sessions at or below today: since the product starts / last 1,260
  sessions / OI sessions), `oi_n, oi_since, med, p10, p90, med_5y, n, since`. `history`: `{date, ratio, ratio_10d,
  oi_ratio}` (3 decimals, NULL gap rows). Example 2026-12-04, EQUITY: `last 0.6404, last_10d 0.5903, pct_10d 0.2993`.
  Used by: options `cboe_pc` (TOTAL, EQUITY, ETP, INDEX with OI), volatility `cboe_vix` (VIX), sentiment `cboe_pc`,
  overview `putcall` and today `regime.putcall` (EQUITY, SPX; stats only, no `history`).
- **events** `earnings` (added 2026-12-06): `{weekly: {date, sec, yahoo, yahoo_scheduled}, coverage: [{members:
  "current"|"former", n, sec_share, yahoo_share, sec_med, yahoo_med}], upcoming: [{symbol, name, y_next, y_timing,
  sec_last, sec_timing, sec_cadence, diff_days}], sec_span: {start, end, releases}, ahead_days: 14, start}`
  (`lake.earnings_releases_sec` next to `lake.earnings_latest`; method in `optlab/market_events.py`).

Field definitions are those of the legacy payload below; the panel methods and baselines are in `docs/DEBUGGING.md`
§5b.

## Credit look-up: GET /api/credit/{symbol}

The Overview tab's "Credit risk vs option volatility" section (`components/market/tabs/CreditLookup.tsx`) calls it
when a stock is picked; it is not part of the tab payload. `optlab/market_credit.py` `lookup()`, memoized 15 min per
symbol (cold ~5-30 s, the first one on a fresh connection longest; warm instant). The symbol goes into SQL as a
registered one-row frame, never as text.

- 400: not a ticker (`^[A-Z][A-Z0-9.-]{0,9}$` after upper-casing); 404: no prices in the lake.
- `credit`: latest quarter (`period_end`, `known` = first filing date, `stale` > 200 days) with `debt`, `debt_style`,
  `cash` (incl. short-term investments), `net_debt`, `due_12m`, `due_cash`, `op_lease`, annualized `ebitda`,
  `interest`, `fcf`, `rev_growth`, ratios `nd_ebitda` / `coverage` (999 = infinite, -1 nd_ebitda = net cash with
  EBITDA <= 0), `z2`, Merton `dd_iv`, `pd_iv`, `pd_rv`, `leverage`, `flag` (`high` / `elevated` / `low`), `hits`,
  `n_203`; `null` with no us-gaap balance sheet (ETFs, IFRS filers): `notes` says why.
- `options`: `iv30`, `iv_rank`, `skew30` (25-delta put IV - 50-delta put IV, fraction), `tail_haz` (annualized
  risk-neutral P(S < spot/2)), `tail_dte`, `tail_k`, `pc20`, `pc_med`, `rv252`.
- `series` (daily from 2024-01-02): `date`, `leverage`, `iv30`, `skew30`, `pd_iv`, `debt`, `market_cap`.
- `comovement`: `pairs` (leverage vs iv30 and vs skew30: Spearman `level_rho` / `change_rho` with n) and `rolling`
  (60-session Pearson of daily changes, aligned to `series.date`); `null` without credit or options data.
- `quarters` (from 2023-09), `debt_events` (8-K item 2.03 since 2024, newest first, max 25), `notes`, `seconds`.

## How to add a Market panel

Touch only the tab's two files: `optlab/market_<tab>.py` (SQL as a job in `build()`'s `market.parallel`, output under
a new key) and `webapp/frontend/src/components/market/tabs/<Tab>.tsx` (fields in its `<Tab>Data` type, the panel
component, rendered in place of its `PlannedPanel`, data from the tab's one `useMarketTab()` call, built from the
`kit.tsx` blocks). No edits to `api.py`, `market_tabs.py`, `Market.tsx`, `tabs/registry.ts` or `types.ts`. Heavy
per-session history (all stocks, all option bars) belongs in a lake gold table built by the ETL
(`scripts/derive.py`), read by one source function in the tab module. Until that table exists,
`optlab/market_cache.incremental(name, sql_fn, version)` is the stopgap: full history once into
`backtest/cache/market/<name>.parquet`, then only sessions from the 3rd-newest cached one on; a change to the SQL text
changes the version key and forces a rebuild. The 15-min memo and
`?refresh=true` need no code. Verification: restart the server and rebuild the frontend, record cold
(`?refresh=true`) and warm timings, spot-check 2–3 numbers with an independent MCP query, Playwright the tab at
desktop and phone width in both themes, and re-run the default backtest (162277.38 / 23). Details:
`docs/DEBUGGING.md` §5b.

## Legacy: GET /api/market (one payload)


Every number is computed in DuckDB on the lake (READ_ONLY): returns with `lag()` over sessions, moving averages and
the 52-week high with framed windows, realized vol with `stddev_samp` over log returns, percentiles and IV-rank
breadth with aggregates, the Treasury curve with `UNPIVOT`, rates joined with `ASOF`, and backwardation episodes
with gaps-and-islands. The 12 queries run in parallel threads (one cursor each). Python only reshapes frames into
column lists and writes the one-line market state from SQL-derived numbers.

Timing: cold ~4 s on a fresh process (catalog and Parquet metadata, mostly `prices_adjusted`); once the server's
tab prebuild has run, its shared queries are memoized and the legacy payload assembles in ~1.5 s; a rebuild on a warm connection ~1.4 s; memoized for 15 min after that (~0.07 s,
~0.35 s gzipped). The response is ~1.1 MB of JSON, ~0.3 MB with gzip (`GZipMiddleware`, responses ≥ 2 KB, all routes).

**GET /api/market** (`?refresh=true` drops the memo and rebuilds):
```json
{"as_of": "2026-11-06", "snapshot": 35996, "built_at": "...", "seconds": 1.44, "query_seconds": {"history": 1.3, "...": 0.1},
 "state": {"headline": "Elevated-volatility pullback in an uptrend", "detail": "S&P 500 0.7% above its 200-day ...",
           "tone": "pos" | "warn" | "neg", "trend": "...", "vol": "...", "curve": "contango" | "backwardation" | null},
 "history": {"date": [...], "spx": [...], "ndx": [...], "rut": [...], "spx_sma50": [...], "spx_sma200": [...],
             "spx_dd52": [...], "vix": [...], "vix9d": [...], "vix3m": [...], "vvix": [...], "skew": [...],
             "vix_term": [...], "vix_pct": [...], "vvix_vix": [...], "rv20": [...], "vrp20": [...],
             "r_3m": [...], "r_2y": [...], "r_10y": [...], "slope_10y_2y": [...], "slope_10y_3m": [...]},
 "backwardation": [{"start": "2026-11-05", "end": "2026-11-06", "sessions": 2, "peak": 1.103}],
 "indexes": [{"grp": "index", "symbol": "SPX", "name": "S&P 500", "date": "2026-11-06", "last": 7376.86,
              "r1d": 0.00315, "r1w": -0.02681, "r1m": -0.05003, "r3m": -0.04853, "ytd": 0.07762, "r1y": 0.08542,
              "vs_sma50": -0.0394, "vs_sma200": 0.00707, "dd_52w": -0.05654, "rv20": 0.2008, "spark": [...63 closes]}],
 "etfs": [{"grp": "style" | "sector" | "cross", "symbol": "XLK", "name": "Technology", ...same fields...}],
 "vol": {"stats": {"vix": {"metric", "date", "last", "pct_1y", "min_1y", "med_1y", "max_1y", "n"}, "vix9d", "vix3m",
                   "vix_term", "vvix", "vvix_vix", "skew", "rv20", "vrp20"},
         "term": [{"label": "today" | "1W ago" | "1M ago", "date", "vix9d", "vix", "vix3m", "vix_term"}]},
 "rates": {"curve": [{"label": "today" | "1M ago" | "1Y ago", "date", "tenors": ["1M", ..., "30Y"], "rates": [...]}]},
 "breadth": {"min_obs": 200, "today": {"date", "n", "median", "share_hi", "share_lo", "median_iv30"},
             "history": {"date": [...], "n": [...], "median": [...], "share_hi": [...], "share_lo": [...], "median_iv30": [...]},
             "histogram": [{"bin": 0, "n": 35}, ...], "movers": [{"side": "up" | "down", "ticker", "iv30", "rank",
             "d_rank", "d_iv30", "d_spot"}], "key": [{"ticker", "date", "iv30", "rank", "pct", "d_iv30_1w"}]},
 "events": [{"date": "2026-11-10", "kind": "CPI", "time_et": "08:30", "detail": "...", "sessions": 1, "days": 1}]}
```
Definitions (all fractions unless noted):
- **history** is one row per session in `lake.market_regime_daily` (2000+; VIX3M from 2006-07, VVIX 2007, VIX9D
  2011), rates ASOF-joined from `lake.rates_daily`. `spx_sma50` is null until 50 sessions exist; `spx_dd52` is the
  close vs the 252-session closing high; `vix_pct` is `vix_pct_252`; `rv20` is SPX 20-session realized vol and
  `vrp20` = VIX/100 − rv20 (both from the regime table).
- **indexes** use `lake.silver.index_prices` closes (price return). **etfs** use `prices_adjusted.close_tr` (total
  return). Horizons are sessions: 1D/1W/1M/3M/1Y = 1/5/21/63/252; YTD is vs the last close of the prior year.
  `vs_sma50`/`vs_sma200` are close / average − 1 (null until the window is full); `dd_52w` is close vs the
  252-session closing high; `rv20` is the annualized sample stdev of 20 daily log returns; `spark` is the last 63 closes.
- **vol.stats**: the last 252 sessions with a VIX close; `pct_1y` = share of them at or below the last value.
  `rv20` and `vrp20` are in vol points here (×100).
- **backwardation**: runs of consecutive sessions with VIX/VIX3M ≥ 1 (the charts shade them).
- **breadth**: `lake.iv_rank_daily` names with `obs_252` ≥ 200 and a non-null `iv_rank_252`; `share_hi` = rank ≥ 0.8,
  `share_lo` = rank ≤ 0.2; the history starts at the first session with ≥ 300 such names (2024-11-15). `histogram`
  is 10 buckets of the newest IV session. `movers`: the 8 largest rises and falls of `iv_rank_252` between the newest
  IV session and the 5th IV session before it, both days in the universe and spot ≥ $5. `key`: SPX, SPY, QQQ, IWM,
  DIA, SMH, XLF, XLE, TLT, GLD; `d_iv30_1w` is the change in iv30 over 5 IV rows.
- **events**: the next 8 `lake.macro_events` rows on or after the server's current date; `sessions` counts
  `lake.sessions` from today up to (not including) the release; `days` is calendar days.
- **state**: vol word from VIX (< 15 calm, < 20 normal, < 30 elevated, else stressed); trend from SPX: ≤ −20% from
  the 52-week high = bear market, below the 200-day = downtrend, ≤ −5% from the high = pullback in an uptrend, else
  uptrend; tone `neg` on VIX ≥ 30, a downtrend/bear market or backwardation, `warn` on VIX ≥ 20 or a pullback.

Not provided yet: VIX futures term structure, VIX6M/VIX1Y (not in the lake), credit spreads (HYG is the only proxy).
Advance/decline and %-above-200-day breadth and put/call ratios are on the `breadth` and `options` tabs
(`GET /api/market/{tab}` above), not in this legacy payload.

---

# AI assistant: low-token hybrid design (supersedes the earlier agent-loop design)

Goal: describe a backtest in plain English, fill gaps with quick questions, run it, then get improvements that
aim to **beat SPY total return**. All computation happens in code and DuckDB. Claude (**`claude-haiku-5-5`**)
makes only small, single-shot, schema-bound calls. There is **no agent loop, no tool use and no growing
conversation**: each call is stateless.

Backend: `backtest/webapp/assistant.py` (a FastAPI `APIRouter` at `/api/assistant`), plus
`backtest/webapp/analysis.py` (the DuckDB analysis store and the CLI renderer).

## The three LLM calls (the only ones)
All three share these settings:
- official `anthropic` SDK; `anthropic.Anthropic()` resolves credentials; never log the key;
- `model="claude-haiku-5-5"`, `thinking={"type": "disabled"}`, `output_config={"effort": "low", ...}`;
- the system prompt is frozen and cached with `cache_control` (Haiku 5.5 caches from 512 tokens). It holds the
  compact field list and the allowed values;
- `stop_reason` is checked first: `"refusal"` becomes a friendly error (Haiku has no server-side fallback), and
  `"max_tokens"` becomes a retry-once-then-error.

| call | when | input | output (structured: `client.messages.parse()` + pydantic) | caps |
|---|---|---|---|---|
| **parse** | the user submits a description | the description (≤ 2,000 chars) plus the current mode | `{mode, options: {partial Config fields}, portfolio: {partial PortfolioConfig fields}, unclear: [str]}`. Only fields the text actually states. | `max_tokens` 800 |
| **ideas** (hybrid) | during Improve, after the deterministic playbook has run | the CLI-rendered Markdown of `diagnostics` plus the top 5 playbook variants (≤ 3,000 chars) | ≤ 2 ideas: `[{title, rationale (≤ 200 chars), changes: {"options.<field>"/"portfolio.<field>": value}}]`. Only existing fields; the server validates them and runs each as a backtest. | `max_tokens` 600 |
| **explain** | the user clicks "Explain" | the CLI Markdown of the final `variant_compare` table (≤ 3,000 chars) | 3–5 plain sentences on why the winner wins and its robustness verdict. **The prompt forbids numbers that aren't in the table.** | `max_tokens` 500 |

**Expected tokens per full cycle:** ~1.5k in / 200 out for parse, ~2.5k / 400 for ideas, ~2k / 300 for explain.
That's ≤ 7k total, about **$0.001** on Haiku 5.5.

## Deterministic parts (0 tokens)
1. **Gap filling:** `REQUIRED` is a fixed dict per mode of the fields that change a strategy's meaning:
   - options: ticker, structure, deltas, target DTE, sizing and capital, date range;
   - portfolio: holdings, rebalance, leverage, overlay on/off, and the overlay's structure and deltas.

   After parse, every required field still unset becomes a **question with 2–4 preset answer chips plus the
   default**. The questions are written in code (`QUESTIONS[field]`), not by the model. The answers set the
   fields directly. The draft = defaults ← parsed ← answers, validated with `Config` / `PortfolioConfig` and
   `problems()`.
2. **Improve, the playbook:** generated in code from the baseline config and capped at
   `ASSISTANT_MAX_VARIANTS` (default 16) backtests. Each lever applies only where it fits the structure or mode:
   - `put_delta` / `call_delta` ±0.05 and ±0.10;
   - `target_dte` 30 / 45;
   - take profit at 50%;
   - stop loss at 200%;
   - close at 21 DTE;
   - `bp_pct` ×0.5 and ×1.5;
   - **portfolio + overlay**: 100% SPY (or the baseline holdings) with the baseline options strategy as an overlay
     on margin excess;
   - leverage 1.2 for portfolios.
   Every variant runs through the engine and is written to the analysis store.
3. **Ranking and robustness, all in DuckDB SQL:**
   - `variant_compare` ranks by excess CAGR vs SPY, tie-broken by Sharpe and max drawdown.
   - `split_halves` recomputes each variant's metrics on the first and second halves of the range.
   - A winner counts as **robust** only if it beats SPY in both halves.
4. **Ideas** (hybrid): after the playbook, one `ideas` call. Up to 2 extra variants are validated, run and ranked
   by the same SQL.

## Analysis store and DuckDB CLI rendering
- **Store:** `results/webapp/analysis.duckdb`.
  - The API server is its only writer: it opens the file, writes and closes it after every run, and backfills
    saved runs on start.
  - Tables: `runs`, `daily` (run_id, date, equity, benchmark, drawdown, bench_drawdown, bp_util, stock_value,
    options_value, cash, loan, gross_leverage), `trades`, `rebalances`, `improve_sets` (set_id, baseline_run_id,
    variant_run_id, title, source = 'playbook' or 'ideas', changes JSON).
  - Views: `run_summary`, `yearly_vs_bench`, `exit_mix`, `worst_trades`, `drawdown_episodes`, `diagnostics`
    (one compact row of the weak spots per run), `variant_compare`, `split_halves`, `trade_regimes` and
    `regime_breakdown` (by run_id: trades, win rate and P&L by VIX bucket at entry, contango vs backwardation, and
    whether a release fell inside the trade).
  - Regime tables: `regime_daily` (lake `market_regime_daily`, ~6.7k rows) and `macro_events(date, kind)` (scheduled
    FOMC, CPI, NFP), loaded at server start (when empty) and on `POST /api/ticker/{symbol}/refresh`.
- **Rendering for LLM input:** `analysis.render(sql)` runs `backtest/.tools/duckdb -agent -readonly -safe -init
  <init> analysis.duckdb -c <sql>` (DuckDB 2.0 agent mode).
  - The init file sets `.startup_text none`, `.maxrows 30`, `.maxbytes 3000`, `.maxcellwidth 80`.
  - `HOME` points to a temp folder, and the process is killed after 30 s.
  - The compact Markdown it returns is the **only** data the `ideas` / `explain` calls see.
  - The SQL comes from fixed server-side templates; the model never writes SQL.
  - The same views feed the UI as JSON through the in-process duckdb connection.

## Guardrails
| guard | value (env override) |
|---|---|
| Model | `claude-haiku-5-5` (`ASSISTANT_MODEL`) |
| Per-call output | 800 / 600 / 500 `max_tokens` |
| Per-call input | prompt payload ≤ 3,000 chars; description ≤ 2,000 chars |
| Calls per improve | 1 (ideas), plus 1 explain on request |
| Backtests per improve | ≤ 16 playbook + ≤ 2 ideas |
| Daily token cap | 500k total across all calls (`ASSISTANT_DAILY_TOKENS`), recorded in `results/webapp/assistant/usage.json`; past it, calls return 429 and deterministic features keep working |
| Concurrency | one improve job at a time (409 otherwise) |

## Endpoints
- `GET /api/assistant/status` → `{available, model, reason, usage_today: {input_tokens, output_tokens, calls,
  est_cost_usd}, limits}`.
- `POST /api/assistant/parse` with `{text, mode?}` →
  `{mode, draft: {options, portfolio}, filled: [field], assumed: [field], questions: [{field, question,
  options: [{label, value}], default}], usage}`. `filled` lists what the description set, `assumed` lists the
  defaults used, and `questions` covers required fields still unset.
- `POST /api/assistant/answer` with `{mode, draft, answers: {field: value}}` → the same shape, re-validated, with
  any remaining questions. No LLM call.
- `POST /api/assistant/improve` with `{run_id, ideas: bool = true}` → **SSE** progress:
  - `status` {text, done, total};
  - one `variant` event per finished run: {title, source, changes, run_id, stats};
  - `result` {set_id, baseline_run_id, ranking: [...variant_compare rows], winner_run_id, robust: bool, beats_spy:
    bool, diagnostics: {...}};
  - `done` {usage}.
- `POST /api/assistant/explain` with `{set_id}` → `{text, usage}`.
- `GET /api/assistant/improve/{set_id}` → the stored result. The UI can re-open it.

## As built (implementation notes and deviations)
Code: `webapp/assistant.py` (router, `REQUIRED`, `QUESTIONS`, playbook, improve job, LLM calls) and
`webapp/analysis.py` (store, views, `render`). `api.save_run()` indexes every saved run (UI or assistant) into the
store, `DELETE /api/runs/{id}` removes it, and the server backfills saved runs at start (and SPY prices from the lake).

- **LLM calls** use `client.messages.create()` with `output_config={"effort": "low", "format": {"type":
  "json_schema", "schema": anthropic.transform_schema(Model.model_json_schema())}}` (titles stripped) and validate
  the text with the same pydantic model. That is what `messages.parse()` sends, but `parse()` validates before
  `stop_reason` can be read, so a refusal or a truncated answer would surface as a validation error with no usage.
  Errors: 503 no credential / rejected credential / API unreachable; 429 daily cap or Anthropic rate limit; 422
  refusal (friendly text); 502 `max_tokens` twice or a schema mismatch. The credential is read from the
  environment or `backtest/.env` on each call, so adding `ANTHROPIC_API_KEY` needs no restart.
- **Store additions:** table `spy_prices(date, close_tr)` (SPY total-return closes, the yardstick for every run
  whatever its own benchmark) and helper views `daily_spy`, `run_metrics` (unrounded). Public views round
  fractions to 4 decimals and dollars/Sharpe to 2. `runs` also has `origin` ('ui' | 'assistant'), `config` and
  `stats` (JSON text). `improve_sets` has `seq` and `created_at`, and each set has a `source = 'baseline'` row
  (seq 0) so the baseline is ranked with its variants. CAGR = (final / capital)^(365.25 / days) − 1 and Sharpe =
  mean / sd of daily returns × √252, the engine's formulas (the default SPY put run gives 162277.38, CAGR 0.0403).
  `split_halves` cuts at the calendar midpoint; half 1 runs from capital, half 2 from the equity at the midpoint.
- **Parse / answer:** field names are qualified: `options.<field>`, `portfolio.<field>`. Pseudo-fields:
  `options.range` / `portfolio.range` (value `{start, end}`), `portfolio.overlay` (bool), `portfolio.holdings`
  (list of `{symbol, weight}`); a chip's `value` is sent back as is. Responses add `problems` (bad values, which
  keep their defaults, plus `problems()` messages), `ready` (no questions and no problems) and `unclear` (what the
  description said that maps to no field). `POST /answer` also takes `filled` (send back the previous response's
  list; without it, the fields that differ from the defaults count as set). In portfolio mode `draft.options` is
  the overlay (null = none) with the portfolio's dates, capital and account rules. Answering `target_dte` widens
  [dte_min, dte_max]; `exit_at_dte` sets `exit_sessions_before_expiry` to 0 unless both are given. When `ready`, the
  UI runs the draft with the existing endpoints: `/api/backtest` with `draft.options`, or `/api/portfolio/backtest`
  with `{portfolio: draft.portfolio, options: draft.options}`.
- **Playbook details:** stop loss only for credit structures; close at 21 DTE only when target_dte > 21; the
  size lever scales `bp_pct`, or `risk_pct` under risk sizing (not for fixed); deltas stay in [0.05, 0.60];
  levers that would not change the config are dropped. Options baseline: the first variant is a portfolio run
  (100% SPY, the baseline's dates and capital, portfolio defaults) with the baseline strategy as overlay.
  Portfolio baseline: "add the SPY 30Δ put overlay" when it has none, leverage 1.2, then the option levers on the
  overlay. Order: overlay, leverage, deltas ±0.05, DTE, TP, SL, 21 DTE, regime (VIX ≥ 15, contango only, avoid
  FOMC/CPI before expiry, IV rank ≥ 30; each only when the baseline doesn't already have it), size, deltas ±0.10;
  capped at `ASSISTANT_MAX_VARIANTS` (≤ 16), so the cap trims the ±0.10 deltas and size first. The regime fields are
  also in `IDEA_FIELDS` (avoid_events as a comma-separated string).
- **Ideas:** the schema is `{ideas: [{title, rationale, changes: [{field, value}]}]}`, `field` an enum of
  `IDEA_FIELDS` (structure, deltas, wings, entry, DTE, exits, sizing, guard rails; `portfolio.overlay`,
  `rebalance`, `drift_pct`, `leverage`); never ticker, dates, capital or holdings. The server keeps the first 2,
  turns `changes` into the `{"options.<field>": value}` dict, validates and runs each. The payload is the
  `diagnostics` row plus the top 5 of `variant_compare` (and the baseline), with their `changes`.
- **Improve variant runs are saved like any run** (label `AI: <title>`, plus `"origin": "assistant"` and
  `"improve_set": "<set_id>"`, which `/api/runs` items also carry), so `winner_run_id` and every `run_id` open with
  `GET /api/runs/{id}`. `set_id` looks like `s20261108-081438-a233`. The stream starts with a `status` carrying
  `set_id`; a variant that fails validation or the engine still emits `variant` with `run_id: null` and `error`;
  idea variants add `rationale`; a failed job ends with `error {detail}` instead of `result`/`done`; `: keep-alive`
  comments every 15 s. `result` adds `ideas: {status: "ran" | "skipped" | "off", reason, count}`, `seconds`,
  `created_at` and `usage`; `ranking` rows are `rank, title, source, run_id, cagr, spy_cagr, excess_cagr, sharpe,
  max_dd, trades, h1_excess, h2_excess, robust, beats_spy, final_equity, changes, seq`. `winner_run_id` is the
  baseline when nothing beat it. The job keeps running if the client disconnects; re-open it with
  `GET /improve/{set_id}` (404 until it has finished).
- **Explain** takes `{set_id, refresh?: false}`; the text is cached in the set's file and returned with
  `"cached": true` (no tokens) unless `refresh`. The payload is the whole ranking when it fits 3,000 chars.
- **Status** adds `improve_running`, `improve_set` and `limits` (`daily_tokens`, `max_tokens`, `payload_chars`,
  `description_chars`, `max_variants`, `max_ideas`, `improve_concurrency`). `usage_today.input_tokens` includes
  cache reads and writes; `est_cost_usd` prices them at 0.1× / 1.25×. Files: `results/webapp/assistant/usage.json`
  (31 days) and `results/webapp/assistant/sets/<set_id>.json`.

---

# Optlab Next (`/next/`, `webapp/next_api.py`)

A second, separate SPA (`backtest/webapp/next/`: Vite + React + TS + Tailwind 4 + ECharts, built to
`webapp/next/dist/`) served by the same FastAPI app under `/next/` (`GET /next` and `/next/{path}`: a file in
`dist/` or, for any other path, `dist/index.html`; checked per request, so a rebuild needs no restart). Client routes:
`/next/` (landing), `/next/demo?step=0..7` (guided tour over the showcase run), `/next/app` (goal gallery + recent
runs), `/next/app/build?goal=<id>` (three-question builder), `/next/app/advanced[?from=<run id>]` (advanced builder: every
Config / PortfolioConfig field rendered from `/api/meta` `fields`, options on one ticker or a portfolio with an
optional overlay, live `/api/preview` / `/api/portfolio/preview`, server 400 messages shown on the card that owns the
field; `from` prefills a saved run's full `config`, "Edit this run" on the result page links here),
`/next/app/runs`, `/next/app/run/<id>?lens=answer|breakdown|audit|compare&trade=<trades[].id>`. Build: `cd backtest/webapp/next && npm install && npm run build`.
It uses the existing endpoints (`/api/runs`, `/api/runs/{id}`, `/regimes`, `/journal?pid=`, `/capacity`,
`/api/ticker`, `/api/preview`, `/api/portfolio/preview`, `/api/backtest`, `/api/portfolio/backtest`) plus the
read-only endpoints below. Nothing here writes files or the lake; no existing route changed.

- **GET /api/next/goals** → `{goals: [{id, title, blurb, answers: {start: shares|cash, ticker, strategy, risk},
  latest: Brief | null}]}`. `latest` is the newest saved run (assistant variants excluded) matching the goal's plan
  (`GOALS[].match` in `next_api.py`: kind, structure, option ticker / holdings label). **Brief** = `{id, label,
  created_at, kind, start, end (first/last session), capital, final_equity, bench_symbol, bench_final (capital × (1 +
  bench_total_return)), total_return, bench_total_return, max_drawdown, bench_max_drawdown, sharpe, trades, vs_bench
  (final − bench_final), beat_bench}`. The benchmark is the run's own (`portfolio.benchmark`, or the option ticker's
  total return for options runs).
- **GET /api/next/landing** → `{showcase: Brief + {worst_stretch, worst_trade: {id, pnl, entry_date, exit_date},
  journal_ok, journal_rows} | null, ideas: {tested, trailed, rows: [{goal, title, run_id, total_return,
  bench_total_return, bench_symbol, beat_bench}]}, scale: {saved_runs, simulated_trades (Σ index trades),
  regime_sessions, regime_start, regime_end (lake.market_regime_daily), options_start (SPY)}}`. Showcase =
  `SHOWCASE_ID` (20261110-012144-b6af). `ideas` counts the gallery goals that have a run and those whose final equity
  trails their benchmark. Memoized on index.json's mtime.
- **GET /api/next/runs/{id}/context** → `{run_id, brief, worst_stretch, bench_worst_stretch, worst_trade,
  attribution, regime}`.
  - `worst_stretch` (equity; `bench_worst_stretch` the same on `series.benchmark`): the largest dollar drop from a
    running peak `{dollars (≤ 0), pct (of the peak), peak_date, peak, trough_date, trough, recovered_date (first session
    back at the peak, null = not by the end), days (peak → recovery or end)}`. Showcase: −$157,568.62, 2025-02-19 →
    2025-04-08, recovered 2025-07-23. (QuantStats' `report.drawdowns` starts that episode on 2025-02-20, the first
    day under water; equity(2025-02-20) − trough = −$154,443.61.)
  - `attribution`: rows that sum exactly to `total` = final − benchmark final. Portfolio runs: the run's
    `attribution` with `equity_sleeve` shown net of the benchmark's own gain (capital × bench_total_return), plus an
    `other` row only if the attribution does not add up. Options runs: closed trades' P&L, the rest (interest, open
    marks), minus the benchmark's gain. Also `sum`, `bench_symbol`, `bench_gain`, `gain`.
  - `regime` (the window = the run's first..last session): `spy_return`, `spy_max_drawdown` (+ `_date`; SPY close_tr
    from lake.prices_adjusted), `vix_max` (+ `_date`), `vix_median`, `vix_days_over_30`, `sessions`,
    `spx_worst_drawdown` (min `spx_drawdown`, the S&P 500 vs its 252-session high), `bear_market` (that ≤ −20%),
    `last_bear_before` (last such session before the window), `label` ("Tested through: no bear market yet" / "Tested
    through a bear market"). A failed lake read adds `spy_error` / `regime_error` instead of failing.
- **GET /api/next/runs/{id}/compare** → `{run_id, family: {kind, structure, ticker, holdings, start, end}, runs:
  [Brief + {origin, improve_set, this}], bench: {symbol, total_return, max_drawdown, sharpe}, tested, beat_bench}`.
  Siblings = index rows with the same kind, structure, option ticker, holdings and window, or the same improve set
  (newest 60). The showcase has 39.
- **POST /api/next/premortem** body `{ticker, start, end?, horizon_days (1-400), checks: [{id, side: down|up, move
  (fraction)}] (1-6)}` → `{ticker, horizon_days, start, end, history_start, price, checks: [{id, side, move, all: {n,
  hits, share}, window: {n, hits, share}, monthly: {n, hits, dates}}], worst_month: {month: YYYY-MM, ret}, worst_move:
  {start, end, ret}}`. On the ticker's raw closes (the Store's underlying): for each session t, the close at the first
  session ≥ t + horizon_days calendar days vs close(t); a hit = ret ≤ move (down) or ≥ move (up). `all` = the whole
  price history, `window` = windows inside [start, end], `monthly` = windows starting on the first session of each
  month in the window (the builder's "monthly entries that finished past the strike"). `worst_month` = worst
  calendar-month close-to-close return in the window. The builder sends the preview's breakeven(s) and short strike
  as moves from the spot.
- **GET /api/next/bounds?symbols=A,B** (≤ 50 symbols, comma-separated; may be empty) → `{options_start (first option
  session, 2024-02-01), stock_start (SPY's first price, 2016-01-04), last_session (SPY's last priced session in
  lake.security_master: the end bound the advanced builder defaults to), index_tickers: {SPX: {name, options_start,
  note}}, symbols: {SYM: {symbol, known, name, kind: equity|index, has_options, first_price_date, last_price_date,
  delisted_on, options_start, note}}}`. Read from the memoized `lake.security_master` (no Store load, so it is fast
  for holdings); an unknown symbol is `{symbol, known: false}`; an index underlying has no prices (`first_price_date`
  null, `last_price_date` = `last_session`). The advanced builder uses it to bound the date pickers and to describe
  each holding's price range.
