# 🦆 stock-lake

> *A data lake for the stock market, run by a flock of ducks who take data quality very seriously.*

Entry point for people and agents: install, first run, data caveats, and which doc answers which question.

**Read this when** you're new here (welcome! 👋), you need the entry commands, or you're hunting for the doc that
owns a topic.

**Update this when** an entry command or a data caveat changes. Everything else has exactly one home, listed in the
doc map in [CLAUDE.md](CLAUDE.md#doc-map-one-home-per-topic-link-to-it-never-copy-it).

![Duck Pond: freshness, cron runs and the pond itself](docs/screenshots/duckpond-home.png)

## 🗺️ Where do I go?

| I want to... | Go to |
|---|---|
| 🤖 Learn the rules for agents changing the code, or see the doc map | [CLAUDE.md](CLAUDE.md) |
| 🏗️ See how the pieces fit: hosts, domains, data flow, Dagster, how code reaches prod | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 🔧 Run or fix something: commands, stages, scheduled jobs, fallback, backups, web domain | [docs/OPERATIONS.md](docs/OPERATIONS.md) |
| 📖 Know what a table or column means, how rows land, units and time, validation, known issues | [docs/ETL.md](docs/ETL.md) |
| 🩺 Figure out why a check failed or data looks wrong | [docs/DEBUGGING.md](docs/DEBUGGING.md) |
| 🚀 Release, roll back, stop or start the Dagster stack; SQL editor, notebooks, portal | [deploy/README.md](deploy/README.md) |
| 🧰 Use the generic DuckLake core package | [lakekit/README.md](lakekit/README.md) |
| 🔬 Read the studies already run on the lake, or run a new one | [docs/RESEARCH.md](docs/RESEARCH.md) |
| 📈 Backtest something in Optlab | [backtest/README.md](backtest/README.md), [backtest/docs/DEBUGGING.md](backtest/docs/DEBUGGING.md) |
| 🛣️ Check phases and current status | [ROADMAP.md](ROADMAP.md) |
| 🧭 Understand why it's built this way | [docs/decisions/](docs/decisions/README.md) |
| 🛠️ Read the story in order: 30 days, 118 PRs | [docs/BUILD_LOG.md](docs/BUILD_LOG.md) |

**Contents:** [What is this?](#-what-is-this) · [Install](#-install) · [Run](#-run) · [Docs](#-docs) ·
[Schedule](#-schedule) · [Dashboards](#-dashboards) · [Gallery](#-gallery) · [Data caveats](#-data-caveats) ·
[Develop](#-develop) · [Backtester](#-backtester-backtest)

## 🌊 What is this?

A market data ETL that hoovers up data from seven sources:

🦙 Alpaca · 🏛️ SEC EDGAR · 🏦 Treasury · 🟣 Yahoo · 📊 Cboe · 📚 Wikipedia · 🎓 Ken French's data library

Every request becomes a job in a SQLite queue. Workers pick up jobs and make idempotent loads into a shared
**DuckLake**: a Postgres catalog plus Parquet files on SeaweedFS S3. Inside the lake the data moves through three
layers:

```
  🥉 bronze  ──►  🥈 silver  ──►  🥇 gold
  as received     normalized,      resolved corporate events,
  (typed only)    rule breakers    adjusted prices, greeks,
                  quarantined      derived history
```

Backtests (`backtest/`), the Duck Pond dashboard, a SQL editor, notebooks and an MCP server all read from it.

## 📦 Install

```bash
uv sync                # creates .venv and the `lake` command
cp .env.example .env   # ALPACA_API_KEY, ALPACA_SECRET_KEY, SEC_USER_AGENT (name + real email); DUCKLAKE_PG for the shared lake
```

## 🏃 Run

```bash
lake                                   # list every command
lake seed prices --from-lake --start 2016-01-01
lake worker --stages alpaca --loop --max-jobs 0   # execs `.venv/bin/python pipeline.py worker ...` (guards match that line)
lake derive                            # silver events + all gold (writes to the lake)
lake check --quick --summary           # read-only data checks
lake ops                               # processes, queue, freshness, Dagster runs, job logs
lake dashboard                         # Duck Pond on :8765
make help                              # shortcuts: test, check, status, dashboard, morning, nightly (fallback runs)
```

`lake <command> --help` shows each command's flags; they are the scripts' own (`lake gold` runs
`stock_lake/ops/build_gold.py`).

## 📚 Docs

- **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**: how the pieces fit: hosts, the `markets` and `web` domains on
  `lakekit/`, data flow, code layout, Dagster, how code and views reach prod, readers, guardrails.
- **[docs/OPERATIONS.md](docs/OPERATIONS.md)**: every command and stage, the scheduled jobs and their fallback,
  catalog and off-box backups, the web domain, the shared-lake setup.
- **[docs/ETL.md](docs/ETL.md)**: every table and column, how rows land, units and time, validation, known issues.
- **[docs/DEBUGGING.md](docs/DEBUGGING.md)**: each check's invariant, read-only queries, failure signatures; the
  Duck Pond pages (§16).
- **[deploy/README.md](deploy/README.md)**: the Dagster stack (`lake-orch`): first setup, releases, rollback; the
  SQL editor, notebooks and front-door portal.
- **[docs/RESEARCH.md](docs/RESEARCH.md)**: studies run on the lake (question, result, decision, how to rerun) and
  how to run a new one; code in `research/<study>/`.
- [ROADMAP.md](ROADMAP.md): phases and current status. [CLAUDE.md](CLAUDE.md): rules for agents and the doc map.

The layers in one breath: stages write **bronze** `lake.<table>` as received; **silver** `lake.silver.<table>`
views normalize and quarantine rule breakers; **gold** tables and views (`derive.py`, `build_gold.py`,
`lake_views.py`) resolve corporate events and derive history. Read silver and gold. Bronze is for archaeologists. 🦴

## ⏰ Schedule

The ducks keep a strict routine. Dagster runs every scheduled job (since 2026-12-04; UI http://127.0.0.1:3070):

| Job | When (ET) | What it does |
|---|---|---|
| 🌅 `morning` | weekdays 09:05 | open interest, daily bars, events, derive, IV/greeks, the holdings screener, checks |
| 📸 `option_snapshots` | weekdays 15:30 | end-of-day option quote and greek snapshots |
| 🌙 `nightly_minute_bars` | weekdays 21:05 | minute bars for stocks and options |
| 🗓️ `weekly` | Saturday 06:05 | identities, SEC bulk, Yahoo, Fama-French factors |

Plus the chores: maintenance, the 150 GB size guard, catalog backups and read-only asset checks.
`FORCE=1 scripts/<job>.sh` runs a job by hand as a fallback until the removal pass (ROADMAP 6d). Steps and fallback:
[docs/OPERATIONS.md](docs/OPERATIONS.md#scheduled-jobs).

![Dagster schedules: every job and when it runs](docs/screenshots/dagster-schedules.png)

## 🖥️ Dashboards

| Where | What | Port |
|---|---|---|
| 🦆 **Duck Pond** | freshness, job runs, box health, coverage, the table catalog, data issues, the live stack | [:8765](http://localhost:8765) |
| 🐙 **Dagster** | schedules, runs, asset lineage, checks | [:3070](http://127.0.0.1:3070) |
| 🧮 **SQL editor** | DuckDB UI over every catalog, read-only | :4213 |
| 📓 **Notebooks** | marimo, e.g. `notebooks/holdings_screener.py` | :2718 |
| 🚪 **Portal** | the front door that links all of the above | :8700 |
| 📈 **Optlab** | backtests and the Market dashboard | :8600 |

`lake dashboard` (or `nohup .venv/bin/python duckpond.py &`) starts Duck Pond, read-only. Its pages are `/catalog`
(every table and view of markets and web: docs, columns, freshness, example query, sample rows), `/lake`,
`/issues`, `/stack` and `/api` ([docs/DEBUGGING.md §16](docs/DEBUGGING.md#16-duckpond-dashboard-pages--lake-api-stack)).
The SQL editor, notebooks and portal start from `deploy/` ([deploy/README.md](deploy/README.md)).

## 📸 Gallery

<table>
<tr>
<td width="50%"><img src="docs/screenshots/duckpond-catalog.png" alt="Duck Pond catalog"><br>📚 <b>The catalog</b>: every table and view, its freshness and docs. Click a name for columns, SQL and sample rows.</td>
<td width="50%"><img src="docs/screenshots/duckpond-under-the-pond.png" alt="Under the pond"><br>🔬 <b>Under the pond</b>: how one write works, live commits, and the Parquet bucket vs the Postgres catalog.</td>
</tr>
<tr>
<td><img src="docs/screenshots/duckpond-stack.png" alt="The stack, live"><br>🏗️ <b>The stack, live</b>: workers, Postgres sessions, S3 traffic and SeaweedFS volumes (host details blurred).</td>
<td><img src="docs/screenshots/duckpond-issues.png" alt="The Pond Inspector"><br>🩺 <b>The Pond Inspector</b>: every data anomaly the daily event resolution found, by type and severity.</td>
</tr>
<tr>
<td><img src="docs/screenshots/dagster-lineage-layers.png" alt="Dagster global lineage"><br>🥉➡️🥈➡️🥇 <b>Lineage, zoomed out</b>: bronze feeds silver feeds gold.</td>
<td><img src="docs/screenshots/dagster-lineage-prices-adjusted.png" alt="Lineage of prices_adjusted"><br>🧬 <b>Lineage, zoomed in</b>: where <code>prices_adjusted</code> comes from, with each asset's checks.</td>
</tr>
<tr>
<td><img src="docs/screenshots/dagster-jobs.png" alt="Dagster jobs"><br>🧑‍🍳 <b>Jobs</b>: the markets, platform and web workflows and how their recent runs went.</td>
<td><img src="docs/screenshots/dagster-morning-run.png" alt="A morning run"><br>🌅 <b>A morning run</b>: each step of the <code>morning</code> workflow on one timeline.</td>
</tr>
<tr>
<td><img src="docs/screenshots/dagster-timeline.png" alt="Dagster timeline"><br>⏱️ <b>The timeline</b>: maintenance, size guard and web loads ticking along all day.</td>
<td><img src="docs/screenshots/portal.png" alt="Lake workspace portal"><br>🚪 <b>The portal</b>: one page that links every tool and says which ones are up.</td>
</tr>
</table>

## ⚠️ Data caveats

Market data is messy. Here's where the bodies are buried. 🪦

- **Universe:** Alpaca active/inactive snapshots are not a survivorship-free history.
  - `first_seen_at` is when this system first saw an asset.
  - CIK identifies an issuer, not a share class.
- **Corporate actions:** `actions` keeps every Alpaca type (splits, mergers, spin-offs, name changes…) as received.
  - Declaration dates are often missing and stay NULL.
  - Some splits are recorded on the wrong date, with the wrong ratio or not at all, and some spin-offs are recorded as
    splits.
  - `scripts/derive.py` merges Alpaca and Yahoo events into `corporate_events`, snaps splits to the observed price
    jump, flags splits with no matching move, and applies splits inferred from prices only with corroboration outside
    price, so a real crash is never smoothed away as a split.
  - Fix a wrong event with a line in `overrides/corporate_events.csv`.
- **Dividends:** Alpaca's (`dividend_events`, 2016 on) are as paid.
  - Yahoo's (`yahoo_actions`, `dividends`, back to 1962) are **split-adjusted** in bronze and converted to as paid in
    `silver.events_yfinance`.
  - Use the `dividends_clean` view: one basis, duplicates collapsed, implausible amounts flagged rather than applied.
- **Adjusted prices:** `prices` is raw.
  - `prices_adjusted` applies split, dividend and spin-off factors from the applied `corporate_events`, on today's
    share basis.
  - Days that still move more than 45% are `suspect_jump` and listed in `data_issues`; backtest on `return_tr_clean`.
  - Delisted names: `delisting_returns`.
- **SEC financials:** point-in-time traceable by accession and filing date. Units and periods stay explicit.
- **Insiders:** multi-owner filings are attributed to the first owner. The job fails (no coverage) if `sec_filings`
  for that CIK is older than the window end.
- **Options:**
  - Spot is the latest raw daily close, not the quote timestamp.
  - The rate is the nearest 1M–2Y par yield (percent/100), not a zero rate.
  - 25-delta values are the nearest existing strikes within ±0.07 delta; otherwise NULL.
- **Holdings screener:** `holdings_option_candidates` screens the holdings in `overrides/holdings.csv` (placeholder
  share counts; edit them) for covered calls and short puts each morning ([docs/DEBUGGING.md §23a](docs/DEBUGGING.md#23a-holdings_option_candidates-covered-call--short-put-screener-on-the-holdings)).
- **Earnings:** yfinance may return few or no rows; not an estimates archive.
- **Factors:** `factor_returns_daily` (Fama-French 5 factors + momentum, fractions) ends ~2 months back: Ken French
  builds it from CRSP and revises older days with each update.
- **SEC limits:** a descriptive `SEC_USER_AGENT` with an email is required. One worker stays under SEC's rate limit.

## 🧪 Develop

```bash
make test              # = .venv/bin/python -m pytest -q; local SQLite lake, never prod
```

About 3 min, 0 failures expected; the opt-in `--prod` tests skip.

- Tests always run on a local SQLite lake (`tests/conftest.py`), never on prod. No ducks are harmed. 🦆
- To check real data, read prod READ_ONLY (the `stock-lake` MCP server or `Lake(read_only=True)`).
- Nothing derived from the lake is kept or committed locally (`docs/ETL.md` §2 "Derived history for consumers").

## 📈 Backtester (`backtest/`)

`backtest/` is a separate uv project: the options and portfolio engine, the Optlab web app on `:8600` and its Market
dashboard. It reads the lake READ_ONLY and never imports this repo's code; see `backtest/README.md` and
`backtest/docs/DEBUGGING.md`.

Its source and `results/` (run history) are in git, with Parquet/DuckDB files in Git LFS, so install `git-lfs` before
cloning (or run `git lfs pull`).


## License and data

The code is licensed under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0). If you run a modified
version as a network service, you must offer its source to the people who use it.

**No market data ships with this repository.** Every loader fetches from the source with your own credentials, and
each source has its own terms: Alpaca (market data agreement), SEC EDGAR (fair-access policy and a descriptive
User-Agent), U.S. Treasury, Yahoo Finance, Cboe, Wikipedia and the Ken French data library. Check them before you
store or share what you download. Research folders keep their write-ups, code and summary tables; per-trade,
per-quote and daily series built from licensed data were left out (`research/DATA_NOT_INCLUDED.md`).

Host names, addresses and paths in the docs and deploy files (`lake-box.example.ts.net`, `ci-runners`,
`10.0.0.10`) describe the author's two-box home setup; substitute your own. The Cboe test fixtures hold synthetic
values in Cboe's file layout.
