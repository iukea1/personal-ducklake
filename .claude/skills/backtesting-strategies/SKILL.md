---
name: backtesting-strategies
description: Backtest, re-run, explain or audit a trading strategy on the stock-lake data with Optlab (backtest/optlab CLI and the :8600 web app), or with NautilusTrader for event-level custom fills. Use whenever the user asks to backtest a stock, portfolio or option strategy or overlay ("back test a tech portfolio overlayed with options at 15 delta 45 dte", short puts, covered calls, strangles, spreads, SPY/SPX or any ticker), questions a run's numbers ("why do I not see any options trades or P&L", "math error on the premium collected"), or wants a run in backtest/results/ or an uploaded run JSON re-run, compared or explained, even if they don't say "Optlab".
---

# Backtesting strategies on stock-lake

Keep this current: update it when an Optlab CLI command, config field, default (dates, fees) or reported metric
changes, or when a new "why no trades" cause turns up. Field-level reference: `backtest/docs/CLI.md`.

All of this runs in `backtest/`, its own uv project: `cd backtest && uv run python -m optlab.cli <cmd>`. It reads
the prod lake READ_ONLY and never writes to it. CLI and config reference: `backtest/docs/CLI.md`. Per-feature
invariants and baselines: `backtest/docs/DEBUGGING.md`. Code changes to `optlab/` or `webapp/` go through the
`optlab-verify` skill. A question that ends in a decision ("find the best version", "should I trade it",
robustness, out of sample) is a study: the `lake-research` skill wraps these runs.

## 1. Choose the path

| Need | Path |
|---|---|
| Options on one ticker; a stock portfolio with or without an options overlay (covered calls, collars, short puts on the holdings); regime filters, sizing, margin, sweeps, walk-forward | **Optlab** (default): `optlab.cli` + the web app on :8600 |
| Event-level or custom fills, order logic Optlab lacks, or a parity check against Optlab | **Nautilus**: read `references/nautilus.md` |

Optlab has 18 structures (`optlab.cli schema` lists every field and enum; `presets` lists the web app's
presets). Check that the strategy fits the schema before you reach for Nautilus.

## 2. Establish the rules (before running)

Fill every row and show the block with the result. Pick a sensible default and say so; ask only when the choice
changes what the strategy means. For example, "overlayed with options" on a long portfolio means covered calls,
not short puts, unless the user says otherwise.

| Rule | Decide | Example (SPY 30Δ put) |
|---|---|---|
| Universe | tickers / screen, exclusions | SPY only |
| Entry | when, what | session after each monthly expiry, put on next monthly expiry |
| Selection | exact criterion | BS delta closest to -0.30 (IV backed out of the close) |
| Sizing | formula, account type; VIX-stepped target (`vix_steps`), loss-streak scaling (`after_loss`) | floor(0.30 x equity / Reg-T margin per contract) |
| Exit | when, how | buy back at close of session before expiry |
| Rolls | none, `roll_on` (tested / DTE, re-selected by delta) or `roll` (fixed DTE, same strike, when unprofitable) | none |
| Margin | Reg-T, cash, PM ±`pm_move`, or the PM scenario grid (`pm_grid`: moves × IV shifts, house move); margin call → liquidate / flag | Reg-T, liquidate |
| Costs | fees, slippage proxy | 1% of premium (SPY); 3% single names; 5 bps stocks |
| Account | capital, cash vs margin | $150k margin |
| Range / benchmark | dates; SPY close_tr | last 2 years |

Check the sizing for feasibility with real numbers first. For example, "30% of buying power" cash-secured on SPY
gives 0 contracts, because one put secures more than $55k. Say which interpretation you used.

## 3. Data preflight (read-only: the `stock-lake` MCP `query` tool)

- **NVDA split canary:** `SELECT close, close_adj, split_factor FROM lake.prices_adjusted WHERE symbol='NVDA' AND
  trade_date=DATE '2024-06-07'` must return 1208.88 / ≈120.888 / 0.1. If `close_adj = close`, the views are broken:
  stop, and report nothing as a result.
- **Coverage:**
  - Option history starts on **2024-02-01**, about 2.75 years with no 2020 or 2022. An overlay that starts
    earlier holds only stock and cash before that date.
  - SPX/SPXW starts on **2026-01-30**, and one SPX contract needs about $118-141k of Reg-T margin.
  - SPX 2010-2023 on real bid/ask: add `"quotes": "optionsdx"` (JSON only; `quote_series` both | pm | am). It reads
    `lake.optionsdx_spx_quotes` (no 2014, no 2021-01..06): sells at the bid, buys at the ask, marks at the mid, AM
    monthlies settle on the SPX open; report `quote_spread_cost` and the deferred / missing-quote counts with the
    result (`docs/DEBUGGING.md` §4v). Quotes end 2023-12-29 and SPX bars start 2024-03: the modes never overlap.
    Personal-use data: never export or paste vendor rows.
  - Check your ticker:
    `SELECT min(session_date), max(session_date) FROM lake.option_bars_clean WHERE contract >= 'XYZ0' AND contract < 'XYZ:'`.
    This contract-range filter is what makes the query fast.
- **Dates:** the portfolio defaults run from `start` 2016-01-04 to `end` **2026-11-06**, a fixed date. Set `end`
  yourself to use newer sessions.
- **Minute fills** (`fill_resolution: "minute"`): `option_bars_1m` loads newest month first and has pre-market and
  overnight prints. The engine keeps 09:30-16:14 ET only. Report `minute_fill_coverage` /
  `data_quality.minute_fallback_reasons`.

## 4. Optlab workflow

```bash
cd backtest
uv run python -m optlab.cli schema > /tmp/schema.json    # fields, enums, defaults, units
uv run python -m optlab.cli presets [--export DIR]       # start from a preset
uv run python -m optlab.cli validate cfg.json            # every error and warning at once (exit 1 if invalid)
uv run python -m optlab.cli run cfg.json [--json] [--save] [--report]
uv run python -m optlab.cli journal REF [--kind decision|option|stock] [--date D] [--csv] [-v]
uv run python -m optlab.cli sweep cfg.json --grid options.call_delta=0.10:0.25:0.05 -j 2 [--walk-forward …]
uv run python -m optlab.cli export REF -o cfg.json       # the fully resolved config of a saved run / run JSON
```

A config is one JSON file. This one is the "tech portfolio + 15Δ 45 DTE options overlay" request; it validated
and ran (120 trades) on 2026-11-29:
```json
{"version": 1, "kind": "portfolio", "label": "Tech 6 + 15-delta 45-DTE covered calls",
 "portfolio": {"holdings": [{"symbol": "AAPL", "weight": 0.1667}, {"symbol": "MSFT", "weight": 0.1667},
               {"symbol": "NVDA", "weight": 0.1667}, {"symbol": "GOOGL", "weight": 0.1667},
               {"symbol": "META", "weight": 0.1666}, {"symbol": "AMZN", "weight": 0.1666}],
               "start": "2024-02-01", "capital": 1000000, "rebalance": "quarterly"},
 "options": {"structure": "Covered call", "call_delta": 0.15, "target_dte": 45,
             "exit_sessions_before_expiry": 0, "called_away": "rebuy", "cc_reenter_after_rebuy": true}}
```
- Units: deltas run 0-1; `take_profit_pct` runs 0-100; money is in $. `min_credit` is **per share** (100 means
  $10,000 per contract).
- DTE: `target_dte` picks within `dte_min`/`dte_max` (defaults 20/60). `monthly_only` (default true) keeps
  monthly expiries.
- Covered calls: set `"exit_sessions_before_expiry": 0`, or shares are never called away. Pin `called_away` and
  `cc_reenter_after_rebuy`.
- `max_open` counts across all holdings. More gotchas: `docs/CLI.md` "Gotchas".
- Study-style books (`research/spx_put_defense`): `vix_steps` + `vix_tranche`, `after_loss`, `roll` and `pm_grid`
  are JSON-only `options` fields (`docs/CLI.md` Gotchas, `DEBUGGING.md` §4r-§4u). They add `options_monthly`
  (realized / cash / economic per month). Use `"premium": "money_market"` to keep realized profit out of sizing
  like a study that withdraws it.
  All four work in quote mode (`quotes`): the roll sells the same strike at its bid (bid 0 → roll failed), pm_grid
  reprices with the vendor IV ± `vol_shifts`.
- **Storage:** `run` alone prints a summary and stores nothing. `run --save` writes
  `results/webapp/<id>.json`, `index.json`, `journals/<id>.parquet` (the audit journal) and the analysis store.
  The run then appears in the web app's **Runs** drawer: http://localhost:8600, or tailnet
  https://lake-box.example.ts.net:18600. `results/` is tracked in git, so save only what the user
  wants to keep or see.
- **Cost:** a run takes 1-10 s; the first run of a ticker pays ~15 s of lake warm-up. Sweep workers take ~2 GB
  each, so check `free -g` and keep `-j` at 2-3 on this box. Sweep output: `docs/CLI.md` "Sweep".

## 5. Audit a run ("no option trades", "the premium math is wrong", "explain this run")

Resolve REF first. A saved id has its file at `results/webapp/<id>.json`. An uploaded run JSON has no local
journal: `export upload.json -o cfg.json`, then run `journal cfg.json`, which re-runs it now.

1. **Config sent vs intended:** run `export REF -o cfg.json` and read it.
   - `kind: portfolio` with `"options": null` means the overlay was dropped (the overlay toggle was off).
   - Check `structure`, `ticker` (options mode defaults to SPY), deltas, `target_dte` with its DTE window,
     `entry_freq`, `start`/`end`, `put_underlyings` (`none` = one put book on `ticker`), `bp_pct`/`sizing`,
     `max_open`, and `min_credit` (per share; 100 skips almost everything).
2. **Why no trades:** run `journal REF --kind decision`. Each `[entry skipped] <why>` row gives the stage and the
   reason. Then read the run JSON's `warnings`, `event_summary` and `data_quality`. Seen so far:
   - an event filter that blocks every expiry (run `20261110-012105-dc9c`: "event before expiry: FOMC …, CPI …",
     0 trades);
   - a delta miss, "closest C |delta| 0.08 misses target 0.15";
   - a regime gate: VIX, IV rank, or `iv_rv_min` ("IV30 … minus RV20 … below min …");
   - "no uncovered shares": every round lot is already covered;
   - a holding under 100 shares;
   - sizing to 0 contracts;
   - entries before 2024-02-01.
3. **Premium math:**
   - `premium` is the gross opening credit: Σ max(entry credit, 0) × qty × 100, open position included, before
     fees and buybacks. `options_pnl` is net of buybacks, fees and open marks. Compare like with like.
   - Fees: `fee_pct` (default 1% of premium) is charged on **every fill, entry and exit**, plus `commission` per
     contract per leg per fill. The journal's `option_fee` rows show the formula.
   - Take profit is checked at daily closes (unless `fill_resolution: minute` + `intraday_triggers`), so it
     overshoots: a 50% target can book 70%.
   - A spread's cost is clamped to its width.
4. **Rebuild the key numbers yourself** (all reads go through MCP):
   - The journal header must say `OK`; its residuals are ≤ 0.01.
   - Reprice one entry and one exit: `SELECT session_date, close, volume, is_adjusted FROM lake.option_bars_clean
     WHERE contract = '<OCC>' AND session_date IN (…)`. It must equal the journal's `@ price`.
   - Benchmark: compute SPY total return over the run's dates as `arg_max(close_tr, trade_date) /
     arg_min(close_tr, trade_date) - 1` on `lake.prices_adjusted`.
   - Check delta and IV with `backtest/optlab/bs.py` (`implied_vol`, `delta`).
   - Treat any mismatch as a finding: report it, don't paper over it.
5. **Reproduce:** `export REF -o cfg.json && run cfg.json` gives the same result on the same lake snapshot. A
   different snapshot (printed in every run) can move numbers.

## 6. Report

- **Sharpe:** report `sharpe_excess` (net of the mean 1M T-bill; `run` prints it first). `sharpe` is rf = 0: a
  short-put book that leaves most cash in T-bills shows 2-3x the net figure (2.46 vs 1.13 for the best saved SPY put
  over 2024-02..2025-12). `options_pnl` separates the options' own P&L from the cash interest. A `WARNING: no position
  was opened` line names the guard rail that blocked every entry.
- **Table vs SPY:** final equity, total return, CAGR, max DD, Sharpe (net of T-bill, and rf 0), trades, premium, options P&L and (for
  portfolios) call-aways and max loan, next to SPY total return over the same dates. Add the lake snapshot and
  the run id if saved.
- **The rules block** from step 2, and what drove the P&L: the worst trades, `journal --pid N` for one position.
- **Caveats:**
  - fills at the daily close with a 1% fee proxy (no historical quotes);
  - delta from Black-Scholes on closes;
  - option data from 2024-02;
  - early assignment off unless `early_assignment: "rule"`;
  - minute coverage if used.
- Take every figure from the run JSON, journal or a lake query in this session, never from memory. Label
  estimates as estimates. If the preflight failed, mark the result PROVISIONAL.
