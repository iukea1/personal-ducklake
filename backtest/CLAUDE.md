# backtest/ (Optlab)

Separate uv project (own `.venv` and `.env`): the options and portfolio engine (`optlab/`), the Optlab web app
(`webapp/`: FastAPI + React, Market page, AI assistant) and older NautilusTrader scripts. It reads the prod lake
READ_ONLY (`lakeread.connect()` / `optlab/data.py`) and never imports stock-lake code.
Update this file when a command, the case count or the default-run baseline changes; feature detail belongs in
`docs/DEBUGGING.md`, CLI/config detail in `docs/CLI.md`.

## Commands

```bash
cd backtest
uv run python -m optlab.cli check -j 2      # 84 baseline cases (checks/baselines/), ~240 s; exit 1 on a failure (2 box-spread Sharpe drifts known, docs/DEBUGGING.md §10)
uv run python -m optlab.cli run cfg.json    # also: validate, export <run>, schema, presets
uv run python -m optlab.cli report <run>    # QuantStats HTML tear sheet + extended metrics (optlab/report.py)
nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &
cd webapp/frontend && flock /tmp/optlab-build.lock npm run build   # UI build (tsc -b + vite)
```

- Restart the server only by port, inside the lock, with `-o` (otherwise the server inherits the lock and every
  later restart hangs):
  `flock -o /tmp/optlab-restart2.lock bash -c 'fuser -k 8600/tcp; sleep 1; cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &'`
- Read `sharpe_excess` (Sharpe net of the mean 1M T-bill), not `sharpe` (rf = 0, kept for old runs): idle cash
  earning T-bills inflates the rf = 0 one. `options_pnl` is the option positions' P&L without cash interest
  (`docs/DEBUGGING.md` §11).
- Verify a change by running `optlab.cli check` and the baseline in `docs/DEBUGGING.md` for that area (default
  options run: $162,277.38, 23 trades, max DD −0.1971). Never edit an `expect` to make a case pass.

## Docs

- `docs/DEBUGGING.md`: runbook per feature (invariant, check, baseline, failure signatures).
- `docs/CLI.md`: CLI and config JSON reference (format, gotchas). `webapp/API.md`: HTTP contract.

## Rules

- Never write to the lake; derived history the app needs becomes a gold table in the ETL (`scripts/derive.py`),
  not a local cache. `cache/market/` is a stopgap until its gold table exists (`docs/DEBUGGING.md` §5b).
- Git: source and `results/` (run history) are tracked; Parquet/DuckDB go through Git LFS
  (`backtest/.gitattributes`; the repo needs `git lfs install --local`, or `.duckdb` lands as a raw blob).
  `cache/`, `catalog*/`, `signals/`, `.env`, `.venv`, `node_modules`, `webapp/frontend/dist`, `logs/` stay
  ignored. Never commit `.env`; `.env.example` has key names only.
- Covered calls: `called_away` `rebuy` (default) buys back with free cash only; `rebuy_margin` is the old
  buy-all-on-margin path and must reproduce old numbers exactly. `max_open` counts across all holdings.
