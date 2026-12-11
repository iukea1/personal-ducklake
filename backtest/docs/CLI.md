# Optlab CLI

Run, validate, export and check backtests from JSON. Reads the prod lake READ_ONLY. Depth (format rules, legacy
runs, failure signatures): `DEBUGGING.md` §10.

```bash
cd backtest && uv run python -m optlab.cli <cmd>     # no `optlab` script entry (package = false)
```

## Commands

| Command | Does | Exit |
|---|---|---|
| `run CFG [--json] [--save] [--label L] [--report [F]]` | Run; print summary (equity, CAGR, DD, Sharpe net of the T-bill and at rf = 0, trades, premium, options P&L = option positions only, call-aways, loan, warnings: e.g. `WARNING: no position was opened …` naming the guard rail that skipped every entry; also in the JSON `warnings[]`). `--json`: full run JSON (API shape: `stats`, `trades`, `series`, `events`, `rules`, `config`, `report`…). `--save`: store as a run (`results/webapp/<id>.json`, shows in web app Runs). `--report`: also write the tear sheet (default `<CFG>.tearsheet.html`; with `--save`, the web app's cache `results/webapp/<id>.tearsheet.html`). | 1 if `expect` misses |
| `report REF [-o F] [--json] [--rf X]` | QuantStats tear sheet (HTML, vs the run's benchmark, titled with the label) + extended metrics (Optlab vs QuantStats side by side) + top-5 drawdowns. REF as `export`: a saved run id or run JSON uses its saved `series` (no re-run); a config is run first. Default output: `results/webapp/<id>.tearsheet.html` for a saved run (the same file `GET /api/runs/<id>/tearsheet` serves), else `<REF>.tearsheet.html`. `rf` = mean 1M T-bill over the run from the lake, or `--rf` (annual fraction); 0 if the lake can't be read. `--json`: metrics, drawdowns, rf as JSON. Definitions: `DEBUGGING.md` §11. | |
| `journal REF [--date D \| --start D --end D] [--kind K] [--symbol S] [--pid N] [--csv] [-v]` | The audit journal (`DEBUGGING.md` §4l): REF = a saved run id / run JSON (reads `results/webapp/journals/<id>.parquet`) or a config (runs it now). `--date` also prints that session's account strip and open-leg marks; `-v` adds each row's evidence and source; `--csv` writes the rows. `run --json --journal` inlines `journal` and `account`; `run --save` writes the sidecar. `check` asserts the journal's four reconciliation residuals (≤ 0.01) in every case. | 1 if REF has no journal |
| `validate CFG [--no-data] [--json]` | All errors at once + warnings. `--no-data` skips lake lookups. | 1 if invalid |
| `export REF [-o F] [--no-expect]` | REF = run id, run JSON or config. Writes fully resolved config (every field) + `expect` (final_equity, trades) + `source`. `export` → `run` reproduces the run exactly on the same lake snapshot. | |
| `schema` | JSON Schema of the format (all fields, enums, comments). | |
| `presets [--export DIR]` | List / write the web app's presets as configs. | |
| `check [--suite F\|DIR] [-k NAME]… [-j N] [-v] [--json]` | Run baseline suite (`checks/baselines/`, 83 cases incl. 10 `ext-*` (§4r-§4u) and 4 `quotes-*` (§4v), ~240-370 s; 2026-12-06: 80/83, the two `struct-box-spx-long/short` Sharpe misses are Treasury-rate drift and `pf-acwi-aapl-fund-fees` `fund_expenses` 9,173.83 → 8,600.47 is an expense-ratio data refresh (same miss on unchanged code), `DEBUGGING.md` §10). | 1 on any FAIL |
| `calibrate [--from D] [--to D] [--underlyings A,B] [--class equity\|etf\|index] [--sample N] [--boot N] [--out F] [--json] [-q]` | Trading-cost calibration (`optlab/calibrate.py`, `DEBUGGING.md` §4m). Estimates option half-spreads, from `options_eod` quotes once present and otherwise Abdi-Ranaldo on `option_bars_1m`, with Roll as a diagnostic, and a square-root `impact_coef` (a fixed-effects fit of the minute price response on √participation). Buckets by class, \|delta\|, DTE, volume and price. Prints a report and SUGGESTED per-class `slippage_pct` / `impact_coef` with 90% bootstrap CIs and sample sizes, and writes `cache/calibration/calibrate-<from>-<to>.json`. Never changes defaults. Defaults: 2026-08-03 to today, 11 equities + 6 ETFs + SPX, 1/4 of contracts, ~110 s. | 2 on a bad symbol / empty class |
| `sweep CFG --grid P=V,…… [--link P=EXPR]… [--target S] [--maximize\|--minimize] [--constraint "S OP N"]… [--jitter N] [--walk-forward TS:TE,ES:EE]… [--wf-splits K] [--wf-mode anchored\|rolling] [--wf-test-grid] [-j N] [--top N] [--out DIR] [--json]` | Grid sweep, robustness, jitter and walk-forward; see the sweep section below and `DEBUGGING.md` §10b. | 1 on a bad config, grid or link |

## Sweep (`optlab/sweep.py`)

`sweep` runs every cell exactly as `run` does: a 1×1 grid reproduces `run` bit for bit.

**Options:**
- `--grid PATH=VALUES` (repeatable; the grid is the product of all of them):
  - PATH is a dotted path into the resolved config: `options.put_delta`, `portfolio.bp_pct`, `portfolio.holdings.0.weight`.
  - VALUES are comma-separated numbers, `null`, `true`/`false` or strings.
  - A range `lo:hi:step` includes hi and uses exact decimal steps: `0.10:0.25:0.05` gives 0.10, 0.15, 0.20, 0.25.
- `--link "options.dte_min=options.target_dte-9"`: sets a field per cell from others, after the grid values. It allows `+ - * / // %`, `min`/`max`/`round`/`int`/`abs` and paths.
- `--target` (default `sharpe`, i.e. rf 0; pass `--target sharpe_excess` to rank by the figure you report):
  - any engine stat (`sharpe_excess` = net of the T-bill, aliases `sharpe_rf` / `excess_sharpe`; `sharpe` = rf 0, alias `sharpe_rf0`; `options_pnl`, `cagr`, `max_drawdown`, `final_equity`, `calmar`, `sortino`, `margin_calls`, …);
  - else a `report.metrics` key (`sortino_rf0`, `prob_sharpe`, `ulcer_index`, …; `report.<k>` forces it);
  - `drawdown` = −max_drawdown.
  - Direction: maximize, except volatility, drawdown, ulcer, fees, interest, loan and margin calls.
- `--constraint "max_drawdown > -0.5"` (ops `< <= > >= == !=`): cells that fail stay in the table, flagged FAIL. The best cell comes from the passing ones.
- `--jitter N`: runs the base config with its start shifted 0..N−1 sessions and reports the target and equity dispersion.
- `--walk-forward "2024-02-01:2025-06-30,2025-07-01:2026-11-06"` is one fold, train then test. Repeat the flag or use `;` for more folds.
  - `--wf-splits K` instead cuts the base window into K+1 equal session blocks.
  - `--wf-mode anchored` (the default) trains on all earlier blocks; `rolling` trains on the previous block only.
  - Each fold picks the best train cell and runs it on test, next to the fixed base config and buy & hold.
  - `--wf-test-grid` also runs every cell on test, which adds the chosen cell's OOS rank and the IS/OOS rank correlation.

**Output:**
- A ranked table: params, equity, CAGR, maxDD, Sharpe xs (net of T-bill), Sharpe rf0, opt P&L, trades, assignments/call-aways if any, margin calls, pass/FAIL. A buy & hold row follows for a portfolio; `--no-buyhold` skips it.
- The robustness summary:
  - the best cell;
  - the grid median and IQR;
  - the rank of your config's cell;
  - the ±1-step neighbours of the best and their drop, with a verdict: plateau, ridge or spike;
  - the most robust cell, by the best mean of itself and its neighbours;
  - the share of cells beating the run's benchmark and buy & hold.
- `--out DIR`: `sweep.csv` (every run, every stat, `qs_*` = report metrics), `sweep.json` and `sweep.html`. The HTML is self-contained: a heatmap of the target over the first two grid dims, the median over the rest, and a sortable table.

**Cost:**
- `-j` defaults to min(cpus, 6) spawned workers, at ~2 GB RSS each.
- A run takes ~5–8 s; a worker's first run also pays the lake reads.
- 48 cells take ~1 min at `-j 6`.

## Config format (version 1)

```json
{"version": 1, "kind": "portfolio", "label": "Megacap + covered calls",
 "portfolio": {"holdings": [{"symbol": "AAPL", "weight": 0.5}, {"symbol": "MSFT", "weight": 0.5}],
               "start": "2024-02-01", "capital": 250000, "rebalance": "quarterly"},
 "options": {"structure": "Covered call", "call_delta": 0.15, "target_dte": 35, "take_profit_pct": 60,
             "exit_sessions_before_expiry": 0, "called_away": "rebuy", "cc_reenter_after_rebuy": true},
 "expect": {"final_equity": 391661.46, "trades": {"value": 66}, "max_loan": {"value": 0, "abs": 1}}}
```

- `kind: "options"` → only `options` (the strategy; `{}` = defaults). `kind: "portfolio"` → `portfolio` + `options`
  (overlay, or `null`).
- Omitted fields = defaults, same as the API. Unknown fields and bad enums are errors (with "did you mean").
- Overlay inherits `start`, `end`, `capital`, `margin_model`, `pm_move`, `margin_call`, `interest_on_cash` from
  `portfolio`; setting them in `options` warns.
- Also accepted as input: a saved/exported run JSON (uses its `config`), API bodies `{"config": …}` and
  `{"portfolio": …, "options": …}`.
- `expect`: stat → number (exact to its written decimals) or `{"value", "abs"?, "rel"?}`. Stats: any engine stat,
  plus `skipped_entries`, `calls_uncovered_events`, `warnings`, `lake_snapshot`, `attribution_residual`,
  `attribution.<part>`, `cc.<SYMBOL|TOTAL>.<column>`.
- Field list and allowed values: `optlab.cli schema`. Units: deltas 0–1, `take_profit_pct` 0–100, money in $,
  `min_credit` per share (100 = $10,000/contract).

## Universe screens (point-in-time holdings, `optlab/universe.py`)

`"portfolio": {"holdings": [], "universe": {...}}` replaces fixed holdings with members rebuilt on each period's first
session from the previous close (DEBUGGING.md §4k). Screens: `top_market_cap`, `top_dollar_volume`,
`optionable_liquid`, `insider_clusters`, and the famous stock-picking rules `momentum`, `low_volatility`,
`magic_formula`, `piotroski`, `dogs_of_dow` (one web-app preset each, yearly). Example, Greenblatt's magic formula:

```json
{"version": 1, "kind": "portfolio", "label": "Magic formula top 30, yearly",
 "portfolio": {"holdings": [], "start": "2017-01-03", "rebalance": "yearly",
               "universe": {"screen": "magic_formula", "n": 30, "rebalance": "yearly", "base_n": 500}},
 "options": null}
```

- `base_n` (default 500): candidates are the top `base_n` by market cap (`top_market_cap` rules) for `momentum`,
  `low_volatility`, `magic_formula` and `piotroski`. `min_fscore` (default 8): `piotroski` only.
- Lake prices start 2016-01-04: start `low_volatility` in 2017 or later and `momentum` in 2018 or later (12 months
  plus the skipped month); an earlier start holds cash until the screen has data.
- Fundamentals come from each issuer's latest 10-K filed before the signal date; `piotroski` holds few names in
  some years (§4k coverage table).

## Gotchas

- Covered call in JSON: set `"exit_sessions_before_expiry": 0`, or shares are never called away (default 1; the
  web app sets 0 for you). `run` warns.
- Covered call: pin `called_away` (`rebuy` = buy back with free cash only, default · `rebuy_margin` = buy all, may
  borrow · `cash`) and `cc_reenter_after_rebuy`; `validate` warns when unset.
- `max_open` counts open positions across all holdings; with N holdings set it ≥ N.
- `validate`/`run` refuse exits that fire on entry for every allowed expiry: `exit_sessions_before_expiry` ≥ ~5/7 x
  `dte_max` (e.g. the default 10 with a 7-DTE window 5-11), or `exit_at_dte` ≥ `dte_max`. Scale the exit with the DTE.
- A run that opens no position prints `WARNING: no position was opened: all N scheduled entries were skipped.
  Blocking rule(s): …` (and JSON `warnings[]`), e.g. `avoid_events` with `event_window: before_expiry` on a 45-DTE put.
- Short puts on a basket, assigned and held (start in cash): holdings with their weights + `"put_underlyings": "all"`,
  `"put_assigned": "hold"`, `"put_buy_holdings": false`, `"exit_sessions_before_expiry": 0`, `"rebalance": "none"`,
  and `"bp_split": "weight"` (else every name sizes on the full `bp_pct`). `DEBUGGING.md` §4e.
- Realism (off by default, `DEBUGGING.md` §4f): `max_volume_pct` (0–1 of the leg's bar volume per entry and exit
  fill; an exit's rest retries next close), `impact_coef` (× price × √(qty / volume) per leg), `early_assignment:
  "rule"` (`early_assign_dte` 4, `early_assign_itm` 0.05). Partial exits add trade rows, so `trades` grows.
- Margin policy and risk controls (off by default, `DEBUGGING.md` §4h): `maint_rate`, `margin_buffer`,
  `liquidation_order`, `liquidate_to`, `margin_warn_pct`, `portfolio_dd_stop` / `dd_stop_scope` / `dd_resume`
  (≥ 1 = sessions, < 1 = drawdown level), `max_name_exposure`, `max_sector_exposure` (same cap per sector, each
  name's sector as of the entry date; map in `data_quality.sectors`, sources in `data_quality.sector_sources`:
  `yahoo: current (no history)` = no dated evidence that early, today's value used), `trailing_stop_pct`. They sit in `options`, but in
  portfolio mode they govern the whole account, stock included; a portfolio with no overlay can't set them.
- `Collar` (portfolio only) takes every covered-call field plus `collar_put_mode` / `collar_put_exercise`;
  `Calendar spread` uses `target_dte` for the short leg and `far_dte` for the long one (`calendar_kind`,
  `calendar_strike`); both close at the near expiry. `Put ratio spread` buys 1 put at `put_delta` and sells
  `ratio_shorts` (2-5, default 2) puts at the wing strike (`wing_mode` `delta` + `wing_delta`, or `wing_width` below);
  the ledger's `legs` reads `+P563 / -2P547` and `qty` counts units (contracts per leg = qty × ratio).
  `Call ratio spread` is the mirror (1 call at `call_delta`, `ratio_shorts` calls at the wing strike above, `-2C553`);
  its extra calls are naked, so `margin_model` `cash` is refused (use `reg_t` or `pm`). `DEBUGGING.md` §4j.
- `Long box spread` / `Short box spread` (lend / borrow at the box rate; use `"ticker": "SPX"`): `wing_width` is the
  box width in points (`100.0` = K1 near close − 50, K2 = K1 + 100); the deltas and `wing_mode` are ignored. Hold
  to expiry (`"exit_sessions_before_expiry": 0`) so the box settles at its width. Refused: `roll_on`, `wing_width` ≤
  0, `risk_pct` sizing of a long box. On American underlyings `run` / `validate` warn that early assignment is not
  modeled. `"box_pricing": "rate"` (default) models every fill and mark at width × e^(−r_box·T), r_box = the Treasury
  rate at the box's DTE + `box_rate_spread_bps` (default 0); `"closes"` uses the legs' daily closes, which are
  asynchronous, so debits and marks are noisy (§4j Box spreads). Give boxes commission-only costs
  (`"commission": 0.65, "fee_pct": 0, "slippage_pct": 0`, what the builder sets): the default 1% `fee_pct` of the
  legs' premium costs more than the interest. `optlab.cli presets` lists "SPX long box 100 pts at the Treasury rate".
- `split_handling` defaults to `roll` (since 2026-11-09): an option open over a stock split becomes its successor
  contract on the ex-date (`lake.option_split_successors`). `"stale"` keeps the old symbol and settles it against the
  post-split close at the old strike (old runs only; configs saved with an explicit `"stale"` keep it).
  `DEBUGGING.md` §4i.
- Intraday fills (off by default, `DEBUGGING.md` §4n): `"fill_resolution": "minute"` fills scheduled entries at
  `entry_time` (default `"10:00"` ET) and time/DTE/max-hold exits at `exit_time` (`"15:45"`) on `lake.option_bars_1m`
  (`minute_window` 30, `minute_price` `close` | `vwap` | `mid_hl`); `"intraday_triggers": true` checks TP / SL /
  trailing stop on every minute bar. Minute data is still loading (newest month first): before the loaded months
  every fill falls back to the close; read `minute_fill_coverage` / `data_quality.minute_fallback_reasons`.
- VIX steps, loss-streak sizing, same-strike rolls and the PM grid are JSON-only fields of `options` (off by
  default, not in the builder; `DEBUGGING.md` §4r-§4u):
  - `"vix_steps": [[15, 0.20], [20, 0.25], [30, 0.30], [null, 0.35]]` (+ optional `"vix_tranche": 0.3333`): the
    entry close's VIX picks the target total requirement / equity; entries fill to it, never past `max_bp_util`;
    when VIX falls nothing is cut, entries just skip while above the target. Needs `"sizing": "bp_pct"`.
  - `"after_loss": {"mode": "martingale" | "anti", "factor": 2, "reset": "win" | "step", "cap_bp": 0.35,
    "max_steps": null}`: budget × (anti: ÷) factor^n after n consecutive losses; a loss = a closed position, or a
    whole roll chain once it ends, with net P&L < 0. Martingale's ceiling is `cap_bp` instead of the VIX target.
  - `"roll": {"at_dte": 21, "when": "unprofitable" | "always", "target_dte": 45, "dte_range": [30, 60],
    "same_strike": true, "max_rolls": 3}` (Short put / call; not with `roll_on`): unprofitable = buy-back incl.
    slippage ≥ the credit; same strike at the expiry nearest `target_dte`, else the nearest listed strike further
    out of the money (`strike_changed`); roll what fits under `max_bp_util`, the rest closes.
  - `"margin_model": "pm", "pm_grid": {}` (defaults: FINRA 4210(g) ten points over −8%..+6% for SPX/SPY/NDX-class,
    ±10% other broad indexes, ±15% else; `vol_shifts` [0]; `min_per_contract` 37.5; `house_move` null).
  - These runs print and return `options_monthly` (realized / cash / economic per month); `expect` tests a month as
    `om.2025-03.realized`. To mimic a study that withdraws realized profits monthly, set `"premium":
    "money_market"` (realized P&L stays out of sizing; losses draw on that balance first).
- Quote-based fills on SPX (off by default, JSON only, `DEBUGGING.md` §4v): `"ticker": "SPX", "quotes": "optionsdx",
  "quote_series": "both" | "pm" | "am"` reads `lake.optionsdx_spx_quotes` (16:00 ET bid/ask, 2010-01-04..2023-12-29;
  no 2014, no 2021-01..06). Selection is unchanged (Black-Scholes delta from the mid, `min_volume` on the vendor
  volume); sells fill at the bid, buys at the ask, marks at the mid (floored at intrinsic); `slippage_pct` is extra
  on top (keep 0). Bid 0 never fills a sell; a leg without a quote keeps its last mark and its exit waits for the
  next quoted session; AM monthlies (root `SPX`, ids carry the settlement date) settle on Cboe's SET (special opening
  quotation) of the settlement morning, on the SPX open when Cboe has no SET that day (`am_settle_proxy`,
  `data_quality.am_settle_fallback_dates`), SPXW on the close. `trigger` close, daily fills. Stats: `quote_spread_cost`, `quote_exits_deferred`, `quote_missing_leg_days`, `quote_no_bid_skips`, `am_settlements` ...
  A 2010-2023 weekly run takes ~12 s.
- SPX quotes as a portfolio overlay (`DEBUGGING.md` §4v): holdings as usual (e.g. SPY 1.0, `margin_model: "pm"`),
  options `"ticker": "SPX", "quotes": "optionsdx", "put_underlyings": "none"`; stock stays on `prices_adjusted`,
  only the SPX legs use the quotes (2010-2023). Refused: covered call / collar, `put_underlyings` 'all' or a list,
  `put_assigned: hold`, `early_assignment: rule`, a universe. Set `"fee_pct": 0` (the default 1% is on top of the
  spread) and `"bp_base": "equity"` to size `bp_pct` on equity on top of the stock requirement (default `excess`:
  on equity − the stock's initial requirement, which counts toward `max_bp_util`).
- Option data starts 2024-02-01 (SPX quotes overlay: 2010-01-04..2023-12-29); an overlay before that holds
  stock/cash only (warning).
- Results depend on the lake snapshot (printed in every run); a data reload can move numbers.

## Recipes

```bash
C=uv\ run\ python\ -m\ optlab.cli
$C validate my.json && $C run my.json                      # check, then run
$C run my.json --json > out.json                            # machine-readable result
$C export 20261109-073549-ed1b -o repro.json && $C run repro.json   # reproduce a web-app run
$C report 20261109-083300-e26a                              # tear sheet + extended metrics of a saved run
$C run my.json --save --report                              # run, save, write its tear sheet
$C presets --export presets/                                # start from a preset
$C check -k ko-cc -v                                        # subset of the suite, all stats
```

Add a suite case: write config → `export case.json -o checks/baselines/<name>.json --no-expect` → add `name`,
`description`, `expect` → `check -k <name>`. Never edit an `expect` to make a case pass; a moved baseline is a
finding. Tag `defaults` only for cases meant to follow today's defaults.

Web app equivalent: the `{ }` button (top bar) copies, downloads or imports the same JSON.
