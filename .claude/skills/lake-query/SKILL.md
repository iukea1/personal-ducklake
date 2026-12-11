---
name: lake-query
description: Answer data questions and audit data correctness from the prod stock-lake, read-only, with the computation done in DuckDB. Use whenever the user asks for a figure from the lake ("what's the P/E of tech", "dividend growth of MSFT", "how many stocks ..."), option strikes by delta ("30 delta strike on MSFT", "AAPL 30-delta puts for 30/60/90 dte", "20 delta strangle", "SPX 45 DTE put"), coverage ("do we have intraday bars back to 2024"), an audit ("audit if the data I'm saving is correct", "the data errors in the dashboard look wrong", "is this data usable"), or any ad-hoc lake SQL, even if they don't say "query".
---

# lake-query

Keep this current: update the view map and traps when a gold table or view is added, renamed or found to mislead,
and rerun a recipe (and its "returned" line in `references/recipes.md`) when its SQL or table changes. Column
docs live in `docs/ETL.md` §7-§8 and `lakecli.py --describe`; don't copy them here.

Read the prod lake, never write it. Push filtering, joins and aggregation into one SQL statement and bring back a
small result: the user wants "all computation at the database level" and few tokens. Run everything from the repo
root (`/path/to/stock-lake`).

```bash
L=".venv/bin/python .claude/skills/lake-query/scripts/lakecli.py"   # read-only SQL runner (any cwd)
Q=.claude/skills/lake-query/references/sql                         # tested recipes, run as files
D=".venv/bin/python .claude/skills/lake-query/scripts/delta_strikes.py"
K=".venv/bin/python .claude/skills/lake-query/scripts/lakeduck.py"  # the DuckDB 2.0.1 CLI (agent mode) on prod, read-only
```

## Workflow: a data question

1. **Pick the view** from the map below (silver or gold, never bronze). Unsure of columns: `$L --describe <name>`
   (works for `silver.*` too); unsure of the name: `$L --tables <pattern>`.
2. **Check `references/recipes.md`** first: 17 tested queries (P/E, dividends, universe, chains, minute coverage,
   issues, quarantine, freshness, storage, canary, regime, IV rank, news). Run one as a file:
   `$L -f $Q/div_cagr.sql --params '["MSFT"]'`.
3. **Otherwise write one statement** that aggregates in SQL, filtered by symbol (or contract range) and date.
   Values go in as bound parameters (`?` + `--params '[...]'`, `$name` + `--params '{...}'`), never pasted into the
   text: symbols can come from web input (memory: sql-params-not-text).
4. **Run it**: prefer `lakecli.py`. Its default `--format agent` is tab-separated, unpadded and capped at 20 rows:
   the fewest tokens. `--overview` gives every table's rows and dates from the catalog. Use `--format csv|json` and
   `--limit 0` only to write a file, and use it always from subagents ("use duckdb CLI for agents"). The MCP
   `stock-lake` `query` tool is fine for a one-off quick look. Never keep a local copy of lake data.
   **When the user asks for the DuckDB CLI** ("use the duckdb AI cli tool"), or for several statements, dot
   commands or `SUMMARIZE` in one go, use `$K -c "SQL"` (or `$K -f file.sql`): the real `duckdb` binary in agent
   mode (Markdown tables with column types, JSON errors, a row estimate for big scans), with `lake` and `web`
   attached READ_ONLY. It takes any CLI flag (`-csv`, `-json`, `-no-agent`); with no arguments it is an interactive
   shell for the user.
5. **Sanity-check before answering**: units (rates_daily fractions vs treasury_yields percent), the as-of date vs
   the last final session, coverage (rows per day, NULLs), and one known value. Lead the answer with the figure,
   its as-of date and the caveats; terse tables. Every number you report comes from a query you ran in this
   session (memory: verify-figures-before-publishing).

## Workflow: option strikes by delta

```bash
$D --symbol MSFT --delta 0.30 --side put --dte 30,60,90
$D --symbol SPX --delta -0.30 --dte 45                    # negative delta = put
$D --symbol AAPL --delta 0.20 --side strangle --dte 30,45 --dollar-premium
$D --symbol SPX --delta 0.30 --side put --dte 45 --monthly --date 2026-11-05
```

It filters the chain in SQL (contract range, session, strike band, nearest listed expiry per DTE with 3+ strikes
per side), inverts IV with `market_gold.implied_vol` (the spy_skew_daily solver), and picks on `delta_fit` (delta
from the median IV of the 5 nearest strikes, so one stale print can't win). Spot is the raw close
(`silver.index_prices` for SPX/NDX/RUT, XSP = SPX / 10), r the `rates_daily` curve at the DTE, q the trailing
dividend yield (SPX uses SPY's). Carry its `notes:` lines into the answer: stale curve, overnight index closes,
`!` on a delta whose close disagrees with its neighbors, thin trades. Sanity: put deltas near the target with strikes
below spot, calls above; IV near `iv_daily.iv30` for that ticker and day (puts higher: skew).

## Which table or view

| Question | Read | Notes |
|---|---|---|
| Prices, returns | `prices_adjusted` | `close` raw, `close_adj` split-adjusted, `close_tr`/`return_tr` total return, `return_tr_clean` (NULL on suspect jumps), `traded` |
| Raw daily bars fast | `silver.prices` + `adjustment='raw' AND feed='sip'` | sorted by symbol: a symbol filter reads little |
| Universe, CIK, sector, delisting | `security_master` | every symbol ever seen; `alpaca_status`, `quote_type='EQUITY'`, `exchange` (half are OTC), `option_root`; ~15 s |
| P/E, market cap, EPS | `valuation_daily`, `eps_ttm`, `eps_quarterly`, `shares_outstanding` | `pe` NULL for losses or stale EPS; ~16 s even for one day |
| Dividends | `dividends_clean` `WHERE status='applied'` | as paid, duplicates collapsed; never bronze `dividends` (split-adjusted) |
| Splits | `split_events` (`split_history`) | `ratio` new per old |
| Option bars | `option_bars_clean` | `ticker`, `session_date`, `is_adjusted`, `is_index`, `dte_days`; filter `contract >= 'MSFT0' AND contract < 'MSFT:'` |
| Open interest | `open_interest_history` | from the morning snapshots, 2026-11-05 on (Alpaca keeps no OI history) |
| Per-contract IV and greeks (history) | `option_greeks_daily` | Black-Scholes on bar closes, 2024-02-01 on, every ticker; key `(contract, trade_date)`, filter by `root` or the contract range; `iv` NULL = every greek NULL (`docs/DEBUGGING.md` §23) |
| Quotes, live greeks | `options_eod` | 16 strikes per symbol, indicative, live days only; a delta pick with notes: `delta_strikes.py` |
| Covered-call / short-put ideas on the holdings | `holdings_option_candidates` | from `overrides/holdings.csv` (placeholder 100 shares each); built by the morning job; not in prod until the first run after PR #70's release (`docs/DEBUGGING.md` §23a) |
| Intraday | `option_intraday_daily`, `stock_bars_1h`; minutes in `silver.option_bars_1m` / `silver.stock_bars_1m` | summaries before minutes |
| SPX, VIX, NDX, RUT | `silver.index_prices`, `market_regime_daily` | SPX is not in `prices` (SPY is the ETF) |
| Rates | `rates_daily` | fractions per session, `short_rate`, `r_1m`..`r_30y` |
| Implied vol | `iv_daily`, `iv_rank_daily` | 30-day ATM; check `obs_252` before trusting a rank |
| Market history | `market_breadth_daily`, `spy_skew_daily`, `implied_correlation_daily`, `option_volume_daily` | gold, one row per session |
| News | `news_symbols`, `news_mentions_daily` | `current_symbol` joins renames; `session_date` = first tradable session |
| Earnings, analysts | `earnings_latest`, `analyst_actions`, `consensus_latest`, `holders_latest` | snapshot tables are not history |
| Insiders | `insider_activity` | classified Form 3/4/5 lines |
| Trading days | `sessions` | `prev_session`, `session_index`, `is_monthly_expiry`, `close_at` |
| Data quality | `data_issues`, `quarantine_summary`, `silver.quarantine` (filter `table_name`) | the view scans every bronze table |

Full column docs: `docs/ETL.md` §7 (tables) and §8 (views), or `$L --describe <name>`.

## Traps

| Trap | Do this |
|---|---|
| MCP `list_tables` drops the schema: its views list `prices`, `quarantine` and tables `events_alpaca`, which are `lake.silver.prices`, `lake.silver.quarantine`, `lake.silver.events_alpaca` | `$L --tables silver` shows full names; `lake.prices` is bronze |
| DuckDB `least()`/`greatest()` skip NULLs: `avg(least(pe, 100))` counts every loss as P/E 100 | add `FILTER (WHERE pe IS NOT NULL)` (found 2026-11-29: 74 instead of 33) |
| Filtering options by `ticker` or `underlying` alone scans all 187M bars | add the contract range `[ROOT0, ROOT:)`; SPX needs SPX and SPXW ranges |
| Roots ending in a digit (`MSFT1`) are adjusted contracts, deliverable not 100 shares | `NOT is_adjusted` |
| Index roots trade overnight: bars dated Sundays/holidays, and a daily SPX/SPXW close can be an evening GTH trade (20% of SPXW closes on 2026-11-05 differed from the regular-session close) | use `session_date`; prefer `option_intraday_daily.close` (regular session) for index options |
| SPXO is Cboe's AM-settled SPX weekly, kept as its own ticker | don't merge it into SPX chains |
| Option closes are last trades at an unknown time, not quotes | say so; check `trade_count`; expect non-monotonic chains |
| Minute bars include pre-market and overnight prints (SPY options too) | regular session only: 09:30-16:00 equities, to 16:15 ETF/index options, early closes from `sessions` (memory: minute-bars-premarket-trap) |
| Minute data loads newest month first | report coverage (`minute_symbol.sql`) with any minute answer |
| `pe` is NULL for losses and for EPS older than 220 days | report count with a P/E vs total; median, capped mean, cap-weighted; or average `earnings_yield` |
| `financial_facts.fiscal_year`/`fiscal_period` describe the filing, one period repeats per filing | pick by `period_start/period_end` (FY = 350-380 days) and the earliest `filed_date` |
| Pre-2016 Yahoo dividends have no type (MSFT 2004's $3 special shows as ordinary) | eyeball outliers in growth series |
| Snapshot tables (`analyst_consensus`, `top_holders`, OI) are not history | latest per symbol via the `*_latest` views |
| "Done" jobs don't mean fresh data | compare max dates with the last final session (`freshness.sql`; 20:15 ET rule) |
| `sec_filings` lists a Form 4 under the company and the insider | `count(DISTINCT accession_number)` |
| Pre-2023 closes can be extended-hours prints | no closing-auction fills on old closes of heavy after-hours names |
| A broken view sync strips splits from every adjusted price | run `canary.sql` (NVDA 2024-06-07 close_adj = close / 10) before trusting adjusted data |

## Audit: "is the data correct / usable"

1. **Canary and freshness:** `$L -f $Q/canary.sql` (must say OK), `$L -f $Q/freshness.sql`. For the full
   pass/fail, `lake check --quick` (read-only; `lake` = `.venv/bin/python -m stock_lake.cli` until `uv sync` installs `.venv/bin/lake`; ~2 min; exit 1 = a human must act:
   duplicate key, partial bar, unbound silver view, open error issue, stale scheduled table).
2. **Issues:** `$L -f $Q/issues_open.sql` (by type and severity, new in 7 days), `$L -f $Q/issues_new.sql` (newest
   with the ready override line). Open `error` = act now; `warn` = review queue. `docs/DEBUGGING.md` §1-§26 has
   each detector's baseline and failure signatures.
3. **Quarantine:** `$L -f $Q/quarantine.sql`; drill into one rule with
   `SELECT row_json FROM lake.silver.quarantine WHERE table_name = ? AND rule = ? LIMIT 20`.
4. **The table in question:** max date vs last session, rows per day over the last month (a dip = a partial load),
   NULL share per column, duplicate natural keys (`lake.TABLES[t][0]`), value ranges vs the rules in `stock_lake/core/contracts.py`.
5. **Spot-check against the source:** 3-5 values (a close on a split day, a dividend, a Treasury yield, an index
   close) vs the official page (WebFetch). For dashboard numbers ("the errors in duckpond look wrong"), recompute
   the figure the page shows with SQL (`/issues` reads `data_issues` and `quarantine_summary`); screenshots via the
   `run-stock-lake` skill.
6. **Classify and propose the simplest fix**, at the silver layer: a source quirk gets a `contracts.RULES` reject
   or flag (or a `NORMALIZE` entry); a wrong corporate event gets a line in `overrides/corporate_events.csv` (the
   issue's `suggested_override`) and a `derive.py` run; a view bug gets a view fix. Bronze stays as received; never
   delete rows. Building and deploying the fix is the `lake-change` skill, and `derive.py` writes prod: only on the
   user's OK.
7. **Report** a table: check, result (counts from your queries), verdict (usable / caveat / broken), fix.

## Rules

- Read-only only: MCP `stock-lake`, `lakecli.py`, `lakeduck.py`, or `Lake(<scratch dir>, read_only=True)` after
  `import collectors`. Never run a bare `duckdb` with the lake's credentials: `lakeduck.py` is the only way the CLI
  gets them, attached READ_ONLY with file access off and the configuration locked, and with no credentials in the
  CLI's environment. Its `.shell` still runs commands as you; don't use it to read `.env`.
  Never a writable `Lake()`, `derive.py`, `build_gold.py` (without `--dry-run`) or a worker from this skill.
- `lakecli.py` refuses anything but SELECT/WITH/DESCRIBE/SUMMARIZE/EXPLAIN/FROM/SHOW/VALUES, interrupts after
  `--timeout` (300 s), never prints `.env` values (they are masked in errors).
- Big result? Aggregate first; if rows are really needed, `--format csv --limit 0 > <scratchpad>/x.csv`, then read
  only what you need.
- Slow query? Add the contract range or symbol filter, a date bound, and select fewer columns. `EXPLAIN` it.
