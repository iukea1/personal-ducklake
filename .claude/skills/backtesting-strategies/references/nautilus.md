# Nautilus path (`export_*.py`, `run.py`, `strategies/`)

Update this when the Nautilus scripts in `backtest/` (`export*.py`, `run.py`, `strategies/`) or the pinned
NautilusTrader version change.

Use this only when Optlab can't express the strategy: event-level fills, custom order logic, or a parity check
against Optlab (`backtest/docs/DEBUGGING.md` §2: the default Optlab preset reproduces the Nautilus `spy-put` run,
$162,277 vs $162,281).

Research in SQL, simulate in Nautilus. DuckDB, attached read-only to the prod lake, decides *what* to trade and
writes a small signal file plus a Nautilus catalog. NautilusTrader 1.231 replays daily bars and handles fills, fees
and accounting. A result isn't done until it reconciles against the lake by hand. Everything runs in `backtest/`
(`cd backtest && uv run python ...`); it never imports stock-lake code and never writes to the lake. File formats,
signal columns and catalog ids are in `backtest/README.md`.

## Build
- `backtest/export_<name>.py` writes SQL → `signals/<name>.parquet` and **its own** `catalog_<name>/`. Never
  rmtree `catalog/`, which belongs to `export.py`. Reuse the `export.py` helpers: `equity_bars(raw=True)`,
  `option_bars`, `make_equity(sym, RAW_SUFFIX)`, `wrangle`, `write_signal`, `sql_dates`. Print the pick table.
- `backtest/strategies/<name>.py` defines `build(engine, catalog, signals, start, end)` and, optionally,
  `summary_notes(engine)`. For option sells, subclass `ShortPutStrategy`; `strategies/spy_put.py` is the template
  (dynamic sizing at entry).
- Register the strategy in `run.py`: `STRATEGIES["<cli-name>"]` and `CATALOGS["<name>"]`.

Contracts:
- Equity ids are `<SYM>.SIM`, with '.' replaced by '-'.
- Options are `<OCC>.SIM` with underlying `<SYM>-RAW`. The raw bars are needed because expiry settles against raw
  strikes.
- Bars are `<id>-1-DAY-LAST-EXTERNAL`, stamped at `sessions.close_at`.
- Equity bars are raw × split_factor × dividend_factor.

## Run
```bash
cd backtest && uv run python export_<name>.py && uv run python run.py <cli-name>
```
For runs over ~5 min, start them in the background with a Haiku agent watching the log. Output goes to
`results/<name>-<ts>/` (`summary.md`, `stats.json`, `fills/positions/account.csv`, `equity.csv`).

## Verify (one pass, no unit tests)
1. **Signals:** read the pick table. The selection criterion must hold (e.g. deltas within ±0.01), IV and prices
   must be plausible, and strikes must make sense against spot.
2. **Reconcile equity to the cent** (options):
   ```python
   f = pd.read_csv(d/'fills.csv'); sgn = f.order_side.map({'SELL': 1, 'BUY': -1})
   cash = (sgn * f.last_px * f.last_qty * 100).sum()
   comm = f.commission.astype(str).str.split().str[0].astype(float).sum()
   # final equity == start + cash - comm - sum(open qty x last close x 100)
   ```
   Equities: the month-1 return should be close to the equal-weight `return_tr` of that month's names from the lake
   (within fees).
3. **Spot-check the worst trade** against `option_bars_clean` / `prices_adjusted` bars.
4. Treat any mismatch as a bug and find it before reporting.

If the data checks failed, write `PROVISIONAL.md` (or `INVALID.md`) into the result folder saying why.

## Screens on market cap / P/E
- Check a sample date for cap outliers (> $4T) and for megacaps with NULL caps (GOOGL, META, MA, XOM). Check the
  `issuer_links` row count: 0 means delisted names have no CIK, which gives survivor bias. If either check fails,
  the results are PROVISIONAL.
- Exclude ETFs/funds, 20-F filers (their ADR share counts are wrong) and BRK.A/BRK.B/V from cap screens (see
  `export.py`).

## Known traps
| Symptom | Cause / fix |
|---|---|
| Equity too high by the open premium | Nautilus books option premium into the margin balance at the fill. Mark options at market value (fixed in `run.py`'s EquityRecorder; copy that into any custom equity calc) |
| Split days look like -90% crashes | Prod `prices_adjusted` is unadjusted (view drift); see the NVDA preflight |
| Small caps in a "top 20 by cap" | `shares_outstanding` 1000x errors, or missing multi-class caps |
| False option assignments | The option's underlying points at adjusted bars instead of `-RAW` |
| Cash-account buys rejected | Rebalance in two phases: sells first, buys after |
| Order fills at an odd price | Orders submitted in `on_bar` fill at that bar's close; use `BestPriceFillModel` |
| Put left open past exit_date | No bar that day, so the engine's expiry applies (OTM → 0; ITM → assigned shares, sold on the next bar) |
