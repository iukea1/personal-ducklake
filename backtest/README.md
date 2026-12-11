# 📈 backtest

> *Time travel for trading ideas: ask "what if I'd sold that put in 2019?" and get an answer, fees included.*

NautilusTrader backtests over the stock-lake DuckLake. This is a separate uv project with its own `.venv`. It never
imports stock-lake code and only reads the lake, through a `READ_ONLY` DuckDB attach.

**Read this when** you set up, export data for, run or interpret a backtest, or use the Optlab engine, web app or CLI.

**Checking or debugging anything here?** Start with [`docs/DEBUGGING.md`](docs/DEBUGGING.md). For every feature (lake
access, options engine, regime guard rails, portfolio engine, web API, analysis store, AI assistant, frontend) it gives
the code locations, invariants, runnable checks, expected baselines and failure signatures. The HTTP contract is
[`webapp/API.md`](webapp/API.md). CLI usage reference: [`docs/CLI.md`](docs/CLI.md).

**Contents:** [Setup](#setup) · [Export](#export) · [Run](#run) · [Caveats](#caveats) ·
[Optlab engine](#optlab-engine-optlab) · [Optlab web app](#optlab-web-app) · [CLI and config JSON](#cli-and-config-json)

**What's in git:**

- The source and `results/` (the run history, with Parquet and DuckDB files in Git LFS: install `git-lfs` before
  cloning, or run `git lfs pull` after).
- Everything rebuildable from the lake (`cache/`, `catalog*/`, `signals/`) is ignored: test and pull data by reading
  the prod lake READ_ONLY.
- The Market page reads its heavy derived history from lake gold tables; breadth and the implied-correlation basket
  still use a local cache in `cache/market/` (see `docs/DEBUGGING.md` §5b "Data sources").

**How it works:** Signals and trade lists are computed in DuckDB SQL from the lake views (`sessions`, `valuation_daily`,
`listing_risk_daily`, `prices_adjusted`, `option_bars_clean`, plus `security_master` and `sec_filings` for
eligibility) and written as small Parquet files. Nautilus replays daily bars and executes the trades with fees and
position accounting.

## Setup

```bash
cd backtest
uv sync
grep -E '^(DUCKLAKE_PG|PGPASSWORD|DUCKLAKE_DATA_PATH|S3_[A-Z0-9_]+)=' ../.env > .env   # lake read credentials only
uv run python lakeread.py      # attach check: prints the number of lake views
```

`.env.example` lists the variable names. `DUCKDB_MEMORY_LIMIT` (default `6GB`) caps DuckDB memory.

## Export

```bash
uv run python export.py        # defaults: equity 2017-01-01..2026-10-31, options 2024-03-01..2026-10-31
uv run python export.py --equity-start 2025-01-01 --equity-end 2025-03-31 \
                        --options-start 2025-01-01 --options-end 2025-03-31   # quick smoke export
```

Each run deletes and rewrites `signals/` and `catalog/`. It prints signal rows, instruments and bars by
kind, and lists the short puts that have no bar on their `exit_date`.

### Signal files

| File | Columns |
|---|---|
| `signals/value_equity.parquet` | `trade_date DATE, symbol VARCHAR, weight DOUBLE` |
| `signals/short_put.parquet` | `trade_date DATE, contract VARCHAR, underlying VARCHAR, expiration DATE, strike DOUBLE, quantity INT, exit_date DATE` |

- `symbol` and `underlying` use the Nautilus form: `.` becomes `-` (`BRK.B` becomes `BRK-B`).
- Append `.SIM` to get the instrument id.
- **Value equity** (monthly): on each month-end session:
  - The screen drops funds and foreign filers (see caveats), keeps one symbol per `issuer_cik` (GOOG/GOOGL), and drops
    `deficiency` and `is_penny` names.
  - It takes the top 500 by `market_cap`, and from those the 50 with the lowest `pe` (`pe` not NULL), at equal weight.
  - `trade_date` is the next session, so there's no look-ahead.
- **Short put** (monthly): `trade_date` is the session after each monthly expiry.
  - On that day the screen takes the top 20 underlyings by `market_cap` (same eligibility, one per issuer) that have a
    put expiring on the next monthly expiry that traded that day: `volume >= 10`, not adjusted, not an index.
  - For each one it picks the put whose strike is nearest 95% of the raw close; a tie goes to the lower strike.
  - `quantity = floor((1,000,000 / 20) / (strike * 100))`; set the capital with `--options-capital`. Rows can have `quantity = 0` (strike above $500).
  - `exit_date` is the session before `expiration`.

### Catalog (`catalog/`, a Nautilus `ParquetDataCatalog`)

| Instrument | Id | Bars |
|---|---|---|
| `Equity`, value symbols | `<SYMBOL>.SIM` (`BRK-B.SIM`), precision 4, lot 1, maker/taker fee 0.0005 | total-return adjusted: raw OHLC × `split_factor × dividend_factor` (= `close_tr / close`), `volume_adj`; equity range + 5 sessions |
| `Equity`, option underlyings | `<SYMBOL>-RAW.SIM` (`NVDA-RAW.SIM`), same spec | raw OHLC and volume, as traded; options range through the last signal expiration |
| `OptionContract` | `<OCC>.SIM` (`AAPL250417P00210000.SIM`), `underlying = '<SYMBOL>-RAW'`, multiplier 100, precision 2, lot 1, maker/taker fee 0.03 | raw `option_bars_clean` OHLCV by `session_date`, from `trade_date` through `expiration` |

- Every bar type is `<id>-1-DAY-LAST-EXTERNAL`. `ts_event = ts_init =` the session close (`sessions.close_at`: 16:00 ET, 13:00 on early closes) in UTC ns.
- Option `activation_ns` is the open of the signal's `trade_date`. `expiration_ns` is the close of the expiration session.
- Nautilus settles an expiring option against the last close of `<underlying>.SIM`. The `-RAW` series exist because strikes are raw prices; settling against adjusted closes gives false assignments.
- Equity bars drop `traded = false` placeholder rows (volume 0). In every bar series, high and low are widened to cover open and close, because raw closes before 2023 can be extended-hours trades outside the regular high/low.
- `BarDataWrangler.process()` fails under pandas 3 (read-only `.values`), so `export.py` calls the wrangler's per-row `_build_bar` on a writable copy instead.

## Run

```bash
uv run python run.py equity  [--start YYYY-MM-DD --end YYYY-MM-DD]
uv run python run.py options [--start YYYY-MM-DD --end YYYY-MM-DD]
```

Results go to `results/<strategy>-<timestamp>/`:

| File | Contents |
|---|---|
| `stats.json` | Portfolio analyzer returns and PnL stats |
| `fills.csv`, `positions.csv`, `account.csv` | Nautilus reports |
| `summary.md` | CAGR, max drawdown, Sharpe, turnover and number of trades, next to SPY total return over the same dates |

## Caveats

- **No historical option quotes.** Options fill at the daily close, and the 3% fee stands in for half the bid/ask
  spread. Greeks aren't used.
- **Delisted equities keep their last price** in the engine. The deficiency and penny filters make this rare.
- **Market cap errors in the lake.** `valuation_daily.market_cap` is close × SEC shares outstanding:
  - For ADRs the shares are the ordinary shares behind them (Banco de Chile: 200 per ADS shows a $2.7T cap). Both screens therefore drop issuers that filed a 20-F in the 550 days before the screen date. This excludes most ADRs, including 1:1 ones like SAP. 40-F (Canadian) filers stay.
  - Funds also carry SEC share counts (GLD has a "P/E"; ETNs like GLDI carry their issuing bank's shares). Symbols whose `security_master.quote_type` is `ETF` or `MUTUALFUND` are dropped.
  - Remaining known errors as of 2026-11-08: ONC (a 10-K filer whose ADS = 13 shares) and CPK (shares about 1000× too high). Multi-class issuers have NULL `shares`, so META, GOOG/GOOGL, BRK.A/B, V and MA have no `market_cap` and never enter either screen. XOM maps to an unexpected CIK and has no valuation.
- **Value screen order.** Funds, foreign filers, deficiency and penny names are dropped before the top-500 cut. Missing `pe` (losses or stale EPS) is applied after it, so loss-makers still count toward the 500.
- **Short-put quantity uses fixed capital** ($1M / 20). The strategy may resize with live equity.
- **Short puts with no bar on `exit_date`** can't be bought back that day. The engine's expiry handling applies against the `-RAW` underlying, and `export.py` lists these contracts.
- **Splits during a short put's life.** `-RAW` bars are as traded. After a split, OCC moves the contract to an adjusted root (`NVDA1...`), so the held OCC symbol stops getting bars, and the raw underlying close is on the new share basis. Such a position shows up in the no-exit-bar list. Its expiry settlement compares the post-split price with the pre-split strike, so it is wrong.

## Optlab engine (`optlab/`)

- **Data:** every query runs in place on the DuckLake through one shared read-only connection (`optlab/data.py`);
  nothing is copied. Option bars are filtered on a `contract` range (`'SPY0' <= contract < 'SPY:'`) because
  `option_bars` is sorted by contract, so DuckLake's min/max stats skip every other ticker's files. Loading a
  ticker takes ~15 s on a new connection (metadata warm-up); a run then takes 1-4 s. Query results are reused for
  15 min (so sweeps re-query nothing); "Refresh from lake" drops them. Results record the DuckLake snapshot id.
- **Engine** (`optlab/engine.py`): daily loop with fills at the close, the same equity convention as `run.py`.
  The default preset reproduces the Nautilus `spy-put` run: final equity $162,277 vs $162,281. The $4 difference
  is one put with no bar on its exit day, bought back at its last trade of $0.01 instead of expiring at 0.
- **Settings:** 18 structures (puts, calls, strangles, credit and debit spreads, iron condors, long options, covered
  calls and collars on a portfolio, calendars, jade lizard, put/call ratio spreads, long/short box spreads);
  delta targets; wing width or delta; entry schedule; DTE window; take profit and stop loss as % of premium,
  on closes or intraday; DTE, hold-time and strike-breach exits; Reg-T, cash-secured or portfolio-margin-style
  stress margin; sizing by % of buying power, fixed contracts or % risk.
- **Guard rails:** max buying-power use, max open positions, a drawdown pause, margin-call liquidation, min credit,
  IV range, trend filter and earnings avoidance. A spread's cost is clamped to its width when illiquid prints
  imply more, and stale and clamped prices are counted.

## Optlab web app

```bash
cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &
# http://localhost:8600 ; rebuild the UI after edits: cd webapp/frontend && npm run build
```

FastAPI backend (`webapp/api.py`, contract in `webapp/API.md`) over `optlab`, querying the lake in place (read-only),
plus a React/TypeScript/Tailwind/ECharts frontend (`webapp/frontend/`). Runs are saved to `results/webapp/`.

## CLI and config JSON

Every backtest is one JSON file (`{"version": 1, "kind": "options" | "portfolio", "options": {...},
"portfolio": {...}, "expect": {...}}`; partial configs fill from the defaults, as in the API). The web app's
`{ }` button in the top bar copies, downloads or imports the same format.

```bash
cd backtest
uv run python -m optlab.cli run checks/baselines/ko-cc-rebuy.json [--json] [--save]   # --save: shows in the Runs drawer
uv run python -m optlab.cli validate my.json          # every error and warning, as the API reports them
uv run python -m optlab.cli export 20261109-073549-ed1b -o run.json   # a saved run's config, every field explicit
uv run python -m optlab.cli schema                    # JSON Schema of the format
uv run python -m optlab.cli presets --export presets/ # the web app's presets as config files
uv run python -m optlab.cli check -j 2                # the baseline suite in checks/baselines/ (68 cases, ~215 s); exit 1 on a failure
```

Usage reference (format, gotchas, recipes): [`docs/CLI.md`](docs/CLI.md). Round-trip guarantee, suite contents and failure signatures: `docs/DEBUGGING.md` §10.
