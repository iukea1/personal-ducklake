# 🛠️ Build log: 30 days, 118 merged PRs

How stock-lake went from an empty repo (2026-11-07) to a scheduled, monitored, multi-domain data lake with a
backtester and a shelf of research. The *why* behind the big turns is in the [decision records](decisions/README.md).

**Read this when** you want the story in order. **Update this when** a phase finishes (one line and the PRs).

## 🌱 Day 1–2 · The lake (Nov 7–8)

- The medallion lake lands in one go: silver contracts, gold corporate-event resolution, index and IV data, and the
  debugging runbook (#2). → [0001](decisions/0001-ducklake-shared-store.md),
  [0002](decisions/0002-sqlite-job-queue.md), [0003](decisions/0003-medallion-layers.md),
  [0004](decisions/0004-no-price-only-splits.md)
- Same day, the `prices_adjusted` incident: an empty `corporate_events` stripped every split, and views got the
  `requires` guard. → [0005](decisions/0005-requires-guard-on-views.md)
- IV rank for every option underlying (#4); news per ticker, aligned to sessions and renames (#6).

## ⚡ Day 3–4 · Gold, speed and a backtester (Nov 9–10)

- ETL work moves into DuckDB SQL: the event rebuild goes from 25 s to 2.2 s with 0 diffs on 819k prod rows, and the
  quick checks from 105 s to 38 s (#8).
- Incremental gold for insider, analyst and news activity and market history (#10); option contracts
  followed across splits (#17); minute bars and issuer lineage (#27, #29).
- **Optlab**, the options and portfolio backtester, arrives with its web app (#9), then grows fast: short puts
  per holding, early assignment, volume-capped fills, sweeps and walk-forward, ratio spreads, a schema-driven
  builder, intraday minute fills (#18–#26, #28).
- The agent rulebook appears: CLAUDE.md best practices and the Bash guard hook (#15, #16,
  #22). → [0012](decisions/0012-built-by-agents.md)

## 🧹 Week 3 · Review waves (Nov 23–30)

- Daily refreshes of prices and option bars (#31); box spreads priced at the Treasury rate (#32).
- A full review, built in waves: schedules, 36 per-table freshness checks, DuckDB 2.0.1, a job-lease heartbeat,
  shared SQL fragments, time-travel rollback for gold (#33, 23 items).
- Project skills for every workflow (#34); the catalog moves to Postgres 19 (#35).
- Duck Pond gets its "Fresh?" board, cron runs, coverage heatmap and box health (#37); Optlab gets a new
  landing page and builder (#38, #42).
- Per-contract option greeks, S&P 500 membership and VIX term structure (#44); a historical ticker → CIK
  resolver (#47); parallel gold builds cut greeks from 5:46 to 4:08 (#49).
- The code becomes a package with one `lake` command, and collectors split by source (#52).

## 🏗️ Dec 1–4 · The platform rebuild

- A content-hash deploy gate for views and docs (#53). → [0006](decisions/0006-content-hash-deploy-gate.md)
- `lakekit` and per-domain catalogs (#55); the `web` domain and push collector (#60).
  → [0007](decisions/0007-per-domain-catalogs-lakekit.md)
- The Dagster stack with one container per run (#56), then every cron job ported (#59) and cut over
  one at a time; `morning` moves last on 2026-12-04 and the crontab goes empty.
  → [0008](decisions/0008-cron-to-dagster.md)
- Modularity waves 1–2 (#65, #66), then the call to stop there (#67).
  → [0010](decisions/0010-stop-building-frameworks.md)
- New readers: SQL editor, Dagster lineage and asset checks (#68); the Catalog Explorer, front-door portal
  and read-only notebooks (#69).

## 🔬 Dec 5 · Research

- A holdings options screener as a gold table (#70); Optlab's Sharpe now nets out the T-bill (#71).
- Docs rebuilt for agents, with a doc map (#72, #75); a research skill whose studies must end in a
  decision (#74). → [0011](decisions/0011-research-ends-in-a-decision.md)
- First studies: IV filters, earnings inside an option's life, the `suspect_jump` rule audit, ex-dividend assignment
  risk, SPX put income at $1M (#76–#81).

## 📡 Dec 6 · More data, typed code, the Market page

- New sources: OptionsDX SPX bid/ask 2010–2023 with quote-based fills (#86, #88), SPY/SPX chain
  snapshots (#92), SEC 8-K earnings dates and insider roles (#100), Cboe put/call
  (#109), SPX settlement values and Fama-French factors (#114).
- Type annotations across the codebase, built in 8 parallel units (#89, #90, #93–#95, #97–#99).
- More studies: SPX put defense rules, real-quote income, regime signals, insider roles, post-earnings drift,
  AI-infrastructure credit, bond stress (#83, #96, #105, #107,
  #111, #115, #117).
- Optlab's Market page: a Today brief, idea cards, coverage warnings, study-verdict badges (#101, #102, #108, #110, #118).
- Docker isolation per project (#119).

## 🔜 Next

- **Removal pass (target 2026-12-11):** delete the cron script copies, the maintenance loop and the alias shims once
  Dagster has run a clean week (ROADMAP 6d/4b).
- Decide whether the `web` domain gets real traffic.
