# Debugging guide: Optlab backtester, web app and AI assistant

This guide is for agents verifying or debugging the code in `backtest/`. Each feature section uses the same headings:

- **Purpose:** what the feature is for.
- **Code:** where it lives (`file:line` as of 2026-11-08; search for the symbol if lines have moved).
- **Invariant:** what must always be true.
- **Check:** a read-only command, query or request that tests the invariant.
- **Expected:** what a healthy result looks like.
- **Failure signatures → cause:** what a wrong result means and where to look.

Other references:
- `backtest/webapp/API.md`: the HTTP contract (request and response shapes, field lists).
- `docs/DEBUGGING.md` §9–11: the lake tables this code reads (`index_prices`, `macro_events`, `iv_daily` and the regime views).
- `docs/ETL.md`: every lake table.

All paths below are relative to `backtest/` unless they start with `docs/` or `scripts/`.

## 0. Ground rules

| Rule | Why |
|---|---|
| `backtest/` has its own uv env. Run Python as `cd backtest && uv run python ...`, never `.venv/bin/python` from the repo root. | The root env lacks fastapi, scipy and anthropic; the backtest env lacks the ETL code. |
| `backtest/` never imports stock-lake code and never writes to the lake. Reads go through `lakeread.connect()`, which attaches READ_ONLY. | The prod lake is shared. Only the ETL in the repo root writes to it. |
| `backtest/` source and `results/` (the run history) are tracked in git on `main`; Parquet/DuckDB files go through Git LFS (`backtest/.gitattributes`). Anything rebuildable from the lake (`cache/`, `catalog*/`, `signals/`) stays ignored, as do `.env`, `.venv`, `node_modules`, `dist/` and `logs/`. Commits, pushes and merges still need the user's explicit OK. | The user's decision on 2026-11-09, reversing PR #3: test and pull data by reading prod READ_ONLY; commit only what exists nowhere else. |
| Derived history the app needs belongs in the lake as gold tables built by the ETL (`scripts/derive.py`), not in local caches. A local cache (`cache/market/`) is a stopgap until its gold table exists; see §5b "Data sources". | One computation, readable by every tool (MCP, backtester, ad-hoc SQL); the backtester stays read-only. |
| Several agents may restart the server. Restart with `flock -o /tmp/optlab-restart2.lock bash -c 'fuser -k 8600/tcp; sleep 1; cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &'` and build the UI with `flock /tmp/optlab-build.lock npm run build`. | Without `-o` the server inherits the lock fd and holds it forever, so every later restart hangs (2026-11-09: `/tmp/optlab-restart.lock` is stuck that way; don't use it). |
| Verify by running: one end-to-end check per change against the baselines below. No new unit tests. | The user's testing rule. |
| Never print `backtest/.env`. It holds the lake credentials and, once added, `ANTHROPIC_API_KEY`. | Secrets. |
| Kill only your own processes, by port: `kill $(lsof -ti tcp:8600 -sTCP:LISTEN)`. Never `pkill -f python` or `pkill -f webapp`. | The user's dashboard (:8765) and other sessions run on the same box. |

### Map

| Layer | Path | Role |
|---|---|---|
| Lake access | `lakeread.py`, `optlab/data.py` | READ_ONLY attach; per-ticker `Store` with in-place queries and memoization |
| Engine | `optlab/engine.py`, `optlab/bs.py`, `optlab/portfolio.py` | Contract selection, the daily simulation, margin, stats; the equity sleeve in one shared account |
| API | `webapp/api.py`, `webapp/server.py` | FastAPI app on :8600; serves `webapp/frontend/dist/` |
| Extended stats | `optlab/report.py` | QuantStats metrics, drawdown table, HTML tear sheets (§11) |
| Analysis store | `webapp/analysis.py` | `results/webapp/analysis.duckdb`: every run as tables, with SQL views for metrics |
| Assistant | `webapp/assistant.py` | Low-token hybrid: three Haiku calls; everything else is code and SQL |
| Market section | `optlab/market*.py`, `webapp/frontend/src/components/market/` | `GET /api/market/<tab>`: the 7-tab market dashboard, every number computed in DuckDB SQL; heavy history from lake gold tables (breadth and the correlation basket still cached in `cache/market/`) |
| UI | `webapp/frontend/src/` | React, TypeScript, Vite, Tailwind, echarts, zustand |
| Nautilus path (older) | `export*.py`, `run.py`, `strategies/` | The original NautilusTrader backtests; they are the reference for the parity check in §2 |

### Tools

| Tool | Command | Use for |
|---|---|---|
| Server | `cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &` | Starting or restarting the app (`--preload SPY` is the default) |
| Health | `curl -s localhost:8600/api/meta \| head -c 200` | Is the API up |
| Frontend build | `cd backtest/webapp/frontend && npm run build` | Rebuilds `dist/`. The server picks up a new `dist/` on the next request, with no restart. |
| Frontend dev | `npm run dev` (Vite :5173, proxies `/api` to :8600) | UI work |
| Browser check | `uv run --no-project --with playwright python <script>` with `chromium.launch(channel='chrome', headless=True)` | Screenshots at 1440x900 and 390x844; console errors |
| Lake SQL | the `stock-lake` MCP `query` tool | Read-only checks of the source data |
| Analysis SQL | `cd backtest && uv run python -c "from webapp import analysis as a; print(a.render('SELECT * FROM run_summary LIMIT 5'))"` | Reading run metrics the way the assistant sees them |
| Logs | `logs/webapp.log`; results under `results/webapp/` | Server errors; saved runs (`<id>.json`, `index.json`), `analysis.duckdb`, `assistant/usage.json`, `assistant/sets/` |

### Glossary

| Term | Meaning |
|---|---|
| Run | One saved backtest. Its id looks like `20261108-064304-ae03`, with `kind` `options` or `portfolio`. |
| Leg | One option contract in a position, with a `side` (−1 short, +1 long) and a `role` (`main` or `wing`). |
| Credit | Net premium per share at entry: positive is a credit, negative a debit. |
| Cost to close | `Σ −side × mark` per share, clamped to the spread's no-arbitrage bounds. |
| Requirement / BP | The margin requirement under the selected model; `bp_util` = requirement / equity. |
| Sleeve | The equity-portfolio part of a portfolio run. |
| Overlay | The options strategy run inside a portfolio account, sized on the margin the shares leave free. |
| Improve set | One "Improve vs SPY" job: the baseline plus up to 16 playbook variants and 2 AI ideas, ranked in SQL. |
| Regime | That session's VIX level and percentile, VIX/VIX3M term structure, IV rank and upcoming macro events. |

## 1. Lake access (`optlab/data.py`)

**Purpose:** read the live lake in place, READ_ONLY, fast enough for interactive use.

**Code:**
- `optlab/data.py:41` `connection()`: one shared DuckDB connection per process; each query runs on its own cursor through `q()` at `:56`. `q(sql, u=df)` registers pandas frames on that cursor for the one query.
- `:281` `contract_filter()`: `(contract >= 'SPY0' AND contract < 'SPY:') AND ticker = 'SPY'`. Index tickers use roots from `INDEX_ROOTS` (`:22`), e.g. SPX → SPX and SPXW.
- `:298` `_bar_dates_sql()`: a raw `bar_date` range (session range − 14 days) added to every option-bar query. `session_date` comes from an ASOF join, so only the `bar_date` filter reaches the scan.
- `:303` `Store`: per-ticker sessions (the process memo `sessions()`, re-read on an explicit `refresh()`), underlying (raw OHLC, close_tr, r, q), earnings, and the option queries below. Results are memoized for `MEMO_TTL` = 900 s (`Store.memo()`).
- `:403` `chains()`: every contract in the DTE window on the given sessions, with `r_curve`. Used for the IV-drop fallback and checks.
- `:427` `entry_chains()`: the same chain reduced in SQL to the expiry `select()` trades on each session (every leg kind present, monthly when `monthly_only`, closest to `target_dte`, earlier on a tie), with S, r, q joined from the registered `Store.underlying` and `r_curve` computed on the reduced rows only. A session with bars but no qualifying expiry keeps all its rows (`pre` = false) so the skip reason stays the same.
- `:480` `paths()`: the picked contracts' bars, ordered by `bar_date` within a session.
- `:190` `regime()`, `:199` `macro()`, `:221` `iv_rank()`: read the gold views.

**Invariant:**
- Option-bar queries always carry the contract-range filter. `option_bars` is sorted by contract, so DuckLake's per-file min/max stats skip every other ticker; a ticker-only filter scans all ~183M rows.
- The attach is READ_ONLY.

**Check:**
```bash
cd backtest && uv run python -c "
import time; from optlab import data
t=time.time(); s=data.Store('SPY'); print('load', round(time.time()-t,1), 's  snapshot', s.snapshot)
t=time.time(); c=s.chains([s.underlying.index[-1]], 20, 60, ['P'], 10); print('chain', len(c), 'rows', round(time.time()-t,1), 's')"
```

**Expected:**
- The first `Store` on a fresh process takes about 15 s (catalog and Parquet metadata warm-up); later ones take under 1 s.
- A one-day chain takes 1–2 s cold and returns instantly when memoized.
- `entry_chains` for daily SPY 30-DTE puts (500 sessions) returns about 49k rows (one expiry per session) where `chains()` returns about 247k.

**Failure signatures → cause:**
- A chain query takes 30–90 s → the contract-range filter was dropped. Check that `chains()` / `entry_chains()` / `paths()` use `self.cf`.
- An SPX run gives a different result each time on the same snapshot → a query lost its `bar_date` tie-break. Index roots have two bars on some sessions (Cboe's overnight bar, dated Sunday or a holiday, plus the regular one; about 35k SPX/SPXW pairs). `chains()`/`entry_chains()` order by `bar_date` last, and `paths()` orders by `(contract, session_date, bar_date)`, so `simulate()` keeps the regular bar. Before 2026-11-09 this was unordered: the SPX weekly condor gave 186,969 or 111,928 on the same snapshot.
- `ValueError: no prices` → the ticker isn't in `prices_adjusted`. For indices, check that `INDEX_UNDERLYINGS` (`:27`) maps it to `silver.index_prices`.
- Results look stale after a lake reload → the 15-minute memo. Call `Store.refresh()` or use the UI's ↻ button (`POST /api/ticker/{symbol}/refresh`).
- A `Relations no longer have fetchone()` error → DuckDB 2.0 API change; use `con.execute(...).fetchone()`.

## 2. Options engine (`optlab/engine.py`)

**Purpose:** a daily-bar options backtest whose accounting matches the Nautilus runs.

**Code:**
- `:62` `Config`: every setting, with nullable fields meaning "off".
- `:41` `STRUCTURES`: legs per structure.
- `:224` `add_greeks()`: IV by bisection (`bs.implied_vol`) and delta per row, at `r_curve` when `rate_match='expiry'`, else the short rate.
- `:246` `entry_chain()`: `Store.entry_chains()` plus `add_greeks()` on the reduced rows, memoized in the Store with the greeks (key: chain filters, `target_dte`, `monthly_only`, `rate_match`). If dropping unsolvable IVs strips a leg kind from a session's SQL-chosen expiry, it re-reads those sessions in full with `chains()`, so the picks always equal those of the unreduced chain.
- `:388` `select()`: picks contracts per entry session. It picks the expiry per session vectorized (the same rule as the SQL), then per leg the delta closest to the target (wings: the strike nearest main ± width, or the delta nearest `wing_delta`). IV comes from each bar close (S = raw close, r = the curve at the option's DTE or the 1M T-bill, q = trailing dividends / close).
- `:591` `simulate()`: the daily loop, in this order: mark → exits → interest → equity and margin (margin call) → entries → record.
- `:489` `cost_bounds()` / `:510` `pos_cost()`: a vertical's cost to close is clamped to [0, width].
- `:552` `margin_unit()`: Reg-T, cash or portfolio-margin stress.
- `:908` `preview()`, `:944` `run()`, `:962` `stats()`.

**Invariant:**
- Equity = cash + market value of open options. Short premium is in cash at the fill, and the short leg is a liability marked at its last close.
- Entries and exits fill at the session close (`fill_resolution` 'daily', the default; minute fills: §4m).
- Intraday TP/SL:
  - a single leg uses the option's own daily high/low;
  - a multi-leg position is repriced at the underlying's high/low/open with Black-Scholes at current IVs, anchored to the market close.
- A position still open on its expiration session settles at intrinsic value.
- No look-ahead: selection and every regime rule use only that session's close.

**Check (the parity baseline):**
```bash
cd backtest && uv run python -c "
from optlab import data, engine
r = engine.run(engine.Config(), data.Store('SPY'))
print(round(r.stats['final_equity'], 2), len(r.trades), round(r.stats['max_drawdown'], 4), r.data_quality)"
```

**Expected:**
- `162277.38 23 -0.1971` for the default Config: SPY, a 30Δ monthly put, 30% of Reg-T buying power, $150k, 2024-11-08 → 2026-11-06.
- The Nautilus run (`results/spy_put-*`) gives 162281.42. The $4.04 gap is one put, SPY250516P00494000: no bar on its exit day, so it exited at a stale $0.01 here, where Nautilus let it expire.
- Timings (SPY, warm connection, 2026-11-09). "Cold" means an empty Store memo; "memo" means the same chain key again, as in a sweep:

  | Run | select cold | total cold | select memo | total memo |
  |---|---|---|---|---|
  | Default (monthly) | 0.4–0.5 s | 1.3–1.9 s | 0.02 s | 0.5 s |
  | Daily entries, any expiry | 0.85–1.0 s | 1.9–2.7 s | 0.23 s | 1.2 s |

  Before the SQL expiry pre-selection, the daily row was 2.3–2.5 s, 3.4–4.1 s, 1.45 s and 2.4–3.1 s, because every sweep value re-solved IV on about 247k rows.

**Failure signatures → cause:**
- The baseline moved and no engine code changed → the source data changed. Compare `data_quality.lake_snapshot`; re-check the bars of the trade that differs in `option_bars_clean`.
- The baseline moved after an engine edit → check the order inside the daily loop. Exits must run before entries, and margin must be computed after interest.
- Picks change after a selection edit and no data changed → `entry_chains()` SQL and the vectorized `best` expiry in `select()` must apply the same rule: kinds all present, `monthly_only` against `lake.sessions.is_monthly_expiry`, `abs(dte − target_dte)`, then the earlier expiration. Compare `select()` picks against `chains()` + `add_greeks()` run through the same rule for the changed sessions.
- An entry skipped with "no expiry in the DTE window…" where another expiry still had every kind → the IV-drop fallback in `entry_chain()` didn't fire. It must compare the chosen expiry's kinds after `add_greeks()` drops rows with no IV.
- A spread loses more than its width → the clamp was bypassed. `data_quality.position_days_clamped_to_spread_width` counts the clamp events, which come from illiquid prints such as a 1-lot call at 44.01 inside a $10 spread.
- An iron condor shows far better results with `trigger='intraday'` than `'close'` → the multi-leg intraday path is using each leg's own extremes again, which never happen at the same moment.
- Every entry is skipped with "size 0" → one contract's requirement exceeds `bp_pct × equity`. SPX needs about $118–141k Reg-T per contract.

## 3. Market-regime guard rails and SPX underlying

**Purpose:** entry filters on VIX, term structure, IV rank and macro events; SPX options priced on the real index.

**Code:**
- `optlab/engine.py:252` `regime_blocks()` and `:307` `regime_snapshot()`: return a (rule, reason) pair per blocked rule.
- `Config` fields `vix_min`, `vix_max`, `require_contango`, `vix_pct_max`, `iv_rank_min`, `iv_rank_max`, `iv_rv_min`, `avoid_events`, `event_window`.
- `iv_rv_min` (fraction, e.g. 0.02 = 2 vol points): enter only when the underlying's `iv_rank_daily.iv30` minus `realized_vol()` (20-session sample std of close_tr log returns through the entry close, x sqrt(252)) is >= it; either missing → skip ("no IV30 or 20-session realized vol"). Case `opt-iv-rv-min-0`.
- `:45` `EVENT_KINDS` and `:46` `EVENT_WINDOWS` (`'before_expiry'` or an int N = the next N sessions).
- `optlab/data.py:27` `INDEX_UNDERLYINGS`: SPX reads `silver.index_prices`, uses SPY's trailing yield for q, and its benchmark is SPX plus that yield accrued daily.

**Invariant:**
- Every new field is off by default, so the default results are unchanged.
- A skipped entry is logged in `events` with its reason.
- Percentiles and IV rank use a 0–100 scale.
- FOMC means scheduled meetings only.

**Check:**
```bash
cd backtest && uv run python -c "
from optlab import data, engine; s=data.Store('SPY')
for kw in ({'vix_min':15}, {'avoid_events':['FOMC','CPI'], 'event_window':'before_expiry'}):
    r=engine.run(engine.Config(**kw), s); print(kw, round(r.stats['final_equity'],2), len(r.trades), (r.events.type=='entry skipped').sum())"
```

**Expected:**
- `vix_min` 15 → 158029.59, 20 trades, 3 skips.
- `iv_rv_min` 0 (case `opt-iv-rv-min-0`, 2024-11-08 → 2026-11-06) → 159903.04, 14 trades, 9 skips (snapshot 65049).
- Avoid FOMC/CPI before expiry → 150867.42, 1 trade, 23 skips. A monthly 30-DTE trade almost always has a CPI release inside it, so use `event_window` = N sessions for that case.
- SPX 30Δ put, 2026-02-02 → 2026-11-06, $1M → 7 trades, +7.64% vs a benchmark of +6.57%.

**Failure signatures → cause:**
- Every entry is skipped with "no IV rank" → the ticker has too few IV observations at that date:
  - `iv_rank_252` needs 60+ observations in the last 365 days, and `iv_rank_all` needs 20+.
  - SPX has IV from 2026-01-30 and `iv_rank_252` from 2026-04-27; SPY has it from 2024-04-29.
  - Thinly traded names have sparse days. Check `obs_252` in `lake.iv_rank_daily`.
- No SPX trades before 2026-01-30 → the lake has no SPX/SPXW bars 7–90 DTE before then.
- The preview shows "N guard rails block this entry" → that's the regime rules working; the reason chips say which.
- A regime value is null for one day → that session is missing from `market_regime_daily`, or a VIX3M/VVIX gap. See `docs/DEBUGGING.md` §11.

## 4. Portfolio engine (`optlab/portfolio.py`)

**Purpose:** a long equity portfolio and an optional options overlay in **one margin account**, with the shares as collateral.

**Code:**
- `:37` `PortfolioConfig`; `:101` `Sleeve`, which is hooked into `engine.simulate(..., sleeve=...)`.
- `:83` `stock_rates()`: Reg-T needs 50% initially and 25% to stay above a margin call; PM uses `pm_move`; a cash account allows no loan.
- `:88` `overlay_config()`: the overlay inherits the portfolio's margin model, `pm_move`, `margin_call` and interest settings.
- `:308` `run()`, `:366` `preview()`, `:408` `contracts_from_account()`.
- Overlay option source: bars, or SPX quotes (`quotes: "optionsdx"`, `put_underlyings: "none"`, ticker SPX; §4v
  "Portfolio overlay", case `pf-spy-spx-quotes-overlay`). `bp_base: "equity"` sizes the overlay on equity on top of
  the stock requirement instead of on the margin excess.

**Invariant:**
- Holdings are valued at `close_tr`, so dividends are reinvested.
- The daily order is: stock prices and delisting sales → option marks and exits → interest (cash earns T-bill; a loan pays T-bill + spread, /252) → margin check (options first, then stock pro rata) → rebalance → option entries → record.
- Attribution (equity_sleeve + options + interest + stock_costs + option_fees) equals final equity − capital.

**Check:**
```bash
cd backtest && uv run python -c "
from optlab import portfolio as P, engine as E
pc=P.PortfolioConfig(holdings=[{'symbol':'SPY','weight':1.0}], rebalance='none', cost_bps=0, interest_on_cash=False, start='2016-01-04', end='2026-11-06')
print(round(P.run(pc).stats['final_equity'],3))
from optlab import data; s=data.Store('SPY')
pc=P.PortfolioConfig(holdings=[], interest_on_cash=False, start='2024-11-08', end='2026-11-06')
r=P.run(pc, E.Config(), s); print(round(r.stats['final_equity'],2), r.stats.get('trades'))"
```

**Expected:**
- 100% SPY, buy and hold, no costs → `652433.286`, exactly 150000 × close_tr(end) / close_tr(start).
- All cash plus the default overlay → `162277.38` and 23 trades, identical every day to the options-only run.
- 100% SPY plus the 30Δ put overlay (2024-11-08 →) → about 196,594. Attribution: sleeve 38,183.86, options 8,703.00, interest 120.80, stock costs −83.00, option fees −331.11. The parts sum exactly. Max loan 2,709, 0 margin calls.

**Failure signatures → cause:**
- Buy-and-hold ≠ the close_tr ratio → the sleeve is trading on raw closes, or a rebalance/cost was applied.
- All-cash + overlay ≠ 162277.38 → an extra term is non-zero without a sleeve, e.g. interest on, or a stock requirement on empty holdings.
- The attribution doesn't sum → a cash movement wasn't attributed. Fees and interest are the usual misses.
- Unexpected margin calls → check `stock_rates()`. Initial requirements size new positions; maintenance triggers calls.
- An overlay is configured but the run shows 0 option trades and $0 options P&L → every scheduled entry was skipped at selection. `no_trade_warning()` in `portfolio.py` adds a run warning naming the most common skip reason (from `events`, type `entry skipped`). The usual cause is `min_credit`, which is **per share**: 100 means $10,000 per contract. Example: run `20261109-051425-5c45` (6 megacaps + SPY short call, min credit 100) skipped all 33 entries with credits of 0.96–2.35/share; with min credit 1.00 it opens 31 trades. Other causes: `max_delta_miss` too tight, `min_volume`, no option data before 2024-02-01.

### Presets: famous asset mixes and factor sleeves (`webapp/api.py` `FAMOUS_P_PRESETS`)

Nineteen portfolio presets (web app "Quick start" chips and "Start from", `optlab.cli presets`), all rebalanced
**yearly** (first session of each year), defaults otherwise ($150k, 2016-01-04 → 2026-11-06, dividends reinvested,
5 bps). Every ETF is in `lake.prices_adjusted` from 2016-01-04. Weights checked 2026-12-07 against Portfolio Charts
(PC, portfoliocharts.com/portfolios/…) and Lazy Portfolio ETF (LPE, lazyportfolioetf.com/allocation/…); where they
differ the author's book wins.

| Preset | Weights | Source | Substitutions / choices |
|---|---|---|---|
| Classic 60/40 (Bogle) | VTI 60, BND 40 | John Bogle, *The Little Book of Common Sense Investing* (Vanguard Balanced Index) | PC uses intermediate Treasuries for the 40; total bond (BND) follows Bogle's fund |
| Dalio All Weather | VTI 30, TLT 40, IEF 15, GLD 7.5, DBC 7.5 | Ray Dalio in Tony Robbins, *MONEY: Master the Game* (2014) | intermediate Treasuries IEI (LPE) → IEF; PC rounds gold/commodities to 8/7 |
| Browne Permanent Portfolio | VTI, TLT, BIL, GLD 25 each | Harry Browne, *Fail-Safe Investing* (1999) | cash = T-bills (BIL), as Browne specifies |
| Golden Butterfly | VTI, IJS, TLT, SHY, GLD 20 each | Tyler, Portfolio Charts | small-cap value = IJS (LPE) |
| Buffett 90/10 | SPY 90, SHY 10 | Warren Buffett, 2013 Berkshire Hathaway shareholder letter | S&P 500 fund (VOO) → SPY; short-term government bonds → SHY |
| Bogleheads three-fund | VTI 64, VXUS 16, BND 20 | Taylor Larimore, *The Bogleheads' Guide to the Three-Fund Portfolio* | international = 20% of stocks, 80/20 (PC); LPE's 50/30/20 uses a larger international share |
| Swensen (Unconventional Success) | VTI 30, VEA 15, VWO 5, VNQ 20, TIP 15, IEF 15 | David Swensen, *Unconventional Success* (2005) | developed ex-US → VEA (LPE VEU is not in the lake); PC folds TIPS into Treasuries, kept separate here |
| Larry Swedroe (Larry Portfolio) | IJS 15, VEA 7.5, VWO 7.5, IEF 70 | Larry Swedroe and Kevin Grogan, *Reducing the Risk of Black Swans* (2014) | intl small value (LPE DLS) → VEA, EM value → VWO (no value ETFs for them in the lake); IEI → IEF |
| Coffeehouse (Schultheis) | BND 40; SPY, VTV, IWM, IJS, VEA, VNQ 10 each | Bill Schultheis, *The Coffeehouse Investor* | large blend VV → SPY, small blend IJR → IWM, intl VEU → VEA |
| Faber Ivy 5 | VTI, VEA, IEF, VNQ, GSG 20 each | Mebane Faber and Eric Richardson, *The Ivy Portfolio* (2009) | 10-year Treasuries → IEF (PC; LPE uses BND), commodities GSCI → GSG; buy and hold, the book's timing rule is not applied |
| Talmud 1/3s | VTI, VNQ, BND 1/3 each | Babylonian Talmud, Bava Metzia 42a (Roger Gibson's Talmud portfolio, LPE) | land → REITs |
| Factor: market / small value / value / growth / momentum / min-vol / quality | VTI, IJS, VTV, VUG, MTUM, USMV, QUAL, 100% each | issuer indexes: CRSP US Total Market, S&P SmallCap 600 Value, CRSP US Large Cap Value / Growth, MSCI USA Momentum / Minimum Volatility / Sector Neutral Quality | small value: IJS (VBR also in the lake) |
| Factor blend, equal weight | IJS, VTV, MTUM, USMV, QUAL 20 each | the five factor tilts above | no market or growth sleeve |

**Check:** `uv run python -m optlab.cli presets` lists them; `presets --export /tmp/p && optlab.cli run
/tmp/p/portfolio-dalio-all-weather-yearly.json --json` shows 10 `scheduled` rebalances (2017-01-03 …
2026-01-02). Expected (2026-12-07, snapshot 68905, $150k): All Weather 286,890.52; Permanent 327,015.76; Golden
Butterfly 347,747.14; Buffett 90/10 581,496.95; three-fund 462,020.70; factor blend 534,189.36 (the web app's run
of the chip gives the same).

## 4b. Dividends, premium sweep and the money market

**Purpose:** choose whether dividends are reinvested (DRIP), paid to cash or swept to a money market, and whether
option premium stays in the account (`reinvest`), is swept to a money market (`money_market`) or is pooled there
until it funds whole extra contracts (`pool`).

**Code:**
- `optlab/engine.py`: `Config.premium`, `PREMIUM_MODES`; in `simulate()` the `mm` balance (an earmarked part of
  cash), the sweep in `close()`, the T-bill accrual in step 3, `sized = equity - mm` and the pool count at entry.
- `optlab/portfolio.py`: `PortfolioConfig.dividends`, `DIVIDENDS`; `Sleeve.open()` credits `div × shares` and
  sets `mm_in`; `run()` prices holdings at `close_adj` unless DRIP.
- `optlab/data.py` `equity_prices()`: `close_adj` and `div`, the per-share cash dividend backed out of `close_tr`
  in DuckDB SQL (`lag(close_adj) × close_tr / lag(close_tr) − close_adj`, noise and negatives → 0).
- `optlab/data.py` `rates()`: 1M par T-bill, falling back to the 3M before 2001-07-31 (the 1M's first date).

**Invariant:**
- Defaults (`premium='reinvest'`, `dividends='reinvest'`) change nothing: the §2 and §4 baselines hold exactly.
- `money_market_premium_in + money_market_interest − money_market_losses = money_market` (final balance), and
  `money_market_premium_in − money_market_losses` = the sum of closed-trade P&L minus any capital refill.
- Holding `close_adj` shares and reinvesting each `div` at that close reproduces `close_tr` exactly.
- The portfolio attribution (now with `dividends` and `money_market_interest`) sums to final equity − capital.

**Check:**
```bash
cd backtest && uv run python -c "
from optlab import data, engine as E, portfolio as P; s=data.Store('SPY')
for kw in ({'premium':'money_market'}, {'premium':'pool','sizing':'fixed','fixed_qty':3}):
    st=E.run(E.Config(**kw), s).stats; print(kw, round(st['final_equity'],2), round(st['money_market'],2), st.get('pool_contracts'))
b=dict(holdings=[{'symbol':'SPY','weight':1.0}], rebalance='none', cost_bps=0, interest_on_cash=False, start='2016-01-04', end='2026-11-06')
for dv in ('cash','money_market'):
    r=P.run(P.PortfolioConfig(**b, dividends=dv)); print(dv, round(r.stats['final_equity'],2), round(r.stats['dividends_received'],2))"
```

**Expected (lake snapshot 35914):**
- `money_market` → 162144.87, balance 15973.35 (premium in 19902.92, interest 269.56, losses 4199.13), 23 trades.
- `pool` + fixed 3 → 165341.12, balance 20445.76, 3 pool contracts (first on 2026-08-24, when the balance passed
  one Reg-T requirement, about $19k).
- 100% SPY, no rebalance, dividends `cash` → 596552.55 with 47881.08 of dividends; `money_market` → 604852.15
  (the same dividends plus 8300 of T-bill interest). DRIP stays 652433.286.
- `cash` dividends with monthly rebalancing and cash interest → 651666.10, within 0.1% of DRIP.

**Failure signatures → cause:**
- A default baseline moved → `mm` became non-zero without a sweep (check `sweep` and `Sleeve.mm_in`), or the
  interest step now pays on `cash` including `mm` twice.
- `pool` never adds a contract → expected while the balance is below one contract's requirement (a cash-secured
  SPY put needs the full strike × 100, about $70k).
- Cash dividends look far too large for a symbol → `div` is backed out of `close_tr`, so it follows the lake's
  dividend factors; check `lake.dividends_clean` and `prices_adjusted.dividend_factor` for that ex-date.
- Interest before 2001 looks flat → `rates()` must read `lake.rates_daily.short_rate` (1M, else 3M).

## 4c. Rates and fund fees

**Purpose:** every rate comes from `lake.rates_daily` (gold view, fractions, one row per session from 1990). Option
pricing can use the rate matched to each option's expiry. Fund expense ratios are reported, not deducted.

**Code:**
- `optlab/data.py`: `CURVE_SQL` (UNPIVOT of `rates_daily` to `(trade_date, days, r)`, tenors 1M–5Y, NULLs dropped);
  `curve_rate_sql()` (two ASOF joins, tenor below and above the DTE, linear interpolation in SQL); `Store.chains()`
  returns `r_curve`; `rates()` = `short_rate`; `curve()` / `Store.curve()` = `{session: (days, rates)}` for marks;
  `fund_fees()` = latest `expense_ratio` per symbol from `silver.fund_profiles`.
- `optlab/engine.py`: `Config.rate_match` (`RATE_MATCH`), `add_greeks(..., rate_match)`, `r_at(d, T)` in
  `simulate()` for the daily IV refresh, model marks and intraday repricing.
- `optlab/portfolio.py` `run()`: `fund_expenses`, `avg_expense_ratio`.

**Invariant:**
- Options shorter than 30 DTE get the 1M rate either way, so the default run (27 DTE average) is identical under
  `expiry` and `short`.
- Fund expenses never change equity.

**Check:**
```bash
cd backtest && uv run python -c "
from optlab import data, engine as E, portfolio as P
s=data.Store('SPY')
for rm in ('expiry','short'):
    c=E.Config(rate_match=rm); p,k=E.select(c,s); r=E.simulate(c,s,p,k); print(rm, round(r.daily.equity.iloc[-1],2), r.stats['trades'])
c=s.chains([s.underlying.index[-30]],0,400,['P'],1); print(c.groupby((c.expiration-c.trade_date).dt.days).r_curve.first().iloc[::6].round(5).to_dict())
pc=P.PortfolioConfig(holdings=[{'symbol':'ACWI','weight':0.6},{'symbol':'AAPL','weight':0.4}], start='2016-01-04', rebalance='quarterly')
st=P.run(pc).stats; print(round(st['final_equity'],2), round(st['fund_expenses'],2), round(st['avg_expense_ratio'],5))"
```

**Expected (lake snapshot 35920, 2026-11-09):**
- `expiry` and `short` both 162277.38, 23 trades.
- Curve on 2026-10-26 (session −30): 0.0404 up to 30 DTE, 0.04285 at 94, 0.04489 at 262.
- With 150–250 DTE puts the mean pick rate goes 0.04079 (short) → 0.04048 (expiry; the curve was inverted at 6M).
- ACWI 60 / AAPL 40: 973154.22, fund expenses 9173.83, avg 0.00191 (ACWI 0.32%/yr).

**Failure signatures → cause:**
- `Catalog Error: rates_daily does not exist` → the view wasn't synced to prod (no writer started since it was
  added) or `treasury_yields` is empty (`requires` guard).
- `r_curve` NULL for every row → `rates_daily` stops before the chain dates (Treasury fetch behind); `add_greeks`
  then falls back to the short rate.
- `fund_expenses` missing for an ETF → no `silver.fund_profiles` row yet (stage `fund_profiles` not run for it).

## 4d. Covered calls (portfolio overlay)

**Purpose:** sell calls against shares held in the portfolio, on every holding by default
(`Config.cc_underlyings`: `'all'` or a list of holdings): tied to each holding's share count, no extra margin, shares
called away at the strike, optional cost-basis floor on the strike.

**Code:**
- `optlab/engine.py`: `STRUCTURES['Covered call']`, `COVERED`, `Config` fields `min_strike_vs_basis`, `basis_mode`,
  `below_basis`, `called_away`; `strike_ladder()` (the strikes above each pick, from the memoized entry chain);
  in `simulate()` the helpers `lots_free()`, `uncovered()`, `cover_credit()`, `req()`, `cover_entry()`, the
  assignment branch in step 2 and the ex-date check in step 0; `preview()` adds the shares to the payoff.
- `optlab/portfolio.py` `Sleeve`: `real_shares()`, `basis()`, `div_per_share()`, `call_away()`, the `cost`/`prem`
  basis arrays (`_trade`, `_reduce`, the DRIP add in `open()`), `div_by`/`drip_by` (dividends per holding), the
  rebuy at the top of `rebalance()` (`called_away='rebuy_margin'`) or `_rebuy_free_cash()` (`'rebuy'`, the default:
  `rebuy_n` pending shares, `retry_today`, `mm_spent`, `rebuy_full`/`rebuy_partial`/`rebuy_cleared`);
  `check_covered()`; the preview's round-lot count.
- Several underlyings in one account: `portfolio.cc_symbols()` (the scope in holdings order), `get_stores()` (one
  `Store` per underlying, loaded in threads through the API's cache), `select_covered()` (`engine.select()` +
  `strike_ladder()` per underlying in threads: each Store's `entry_chains` SQL does the QUALIFY expiry pick; picks get
  a `symbol` column, skip reasons a `"SYM: "` prefix), `overlay_config()` (sets `ticker` to the first underlying),
  `cc_total()` and `never_traded_warning()`. `engine.simulate(..., stores={sym: Store})`: each `Position.sym` keeps
  its own spot/q/short rate per day (`Sd`/`qd`/`rd`), bars are read per Store in threads (`_parallel`), entries run
  per underlying in `stores` order, `lots_free(sym)`/`uncovered()` are per holding, the "calls uncovered" event fires
  when a holding's uncovered count rises, and `Result.cc_holdings` has the per-holding rows. With one underlying
  (`stores` None) it is the single-ticker run.
- `webapp/api.py`: `CHOICES`, `CC_STAT_KEYS`, `covered_rules()`, `options_only_problems()`, the `_COVERED` preset.

**Invariant:**
- Per holding: open contracts ≤ floor(that holding's real shares / 100) at every entry, and on every day except the
  days a share sale (rebalance, margin call, delisting) left calls uncovered: those days are exactly that holding's
  `uncovered_days`, start with a "calls uncovered" event, and carry naked-call margin. Real shares = sleeve value /
  raw close (DRIP grows it). A holding under 100 shares never sells a call.
- `cc_holdings` TOTAL = Σ holdings: `contracts_sold` = `stats.cc_contracts_sold`, `options_pnl` = `stats.options_pnl`
  (closed trades net of fees + open calls at the last mark), `called_away`/`take_profits` = the stats counts.
- One underlying (a list of one, or `'all'` with one holding) gives the single-ticker results exactly.
- A covered contract adds 0 requirement, and the margin test adds its liability back to equity. Before the fix in
  this section's build, a cash account took 16 margin calls on the example: the short call's mark counted against
  cash. Only contracts left uncovered by a share sale carry naked-call margin (`cc_uncovered_days`).
- Expiry with raw close > K: covered contracts deliver 100 shares each at K; cash += K × shares; the trade's exit
  cost is 0. Equity is continuous across that day: Δequity = shares × ΔS − 100 × qty × (intrinsic − last mark) +
  the day's interest (which includes the proceeds, as for any exit before step 3).
- Buy-back after a call-away, `called_away='rebuy'` (default since 2026-11-09): at the next close it buys back only
  as many shares as free cash pays for (operating cash + the money-market balance, spent last; cash stays ≥ 0
  after `cost_bps`), so a rebuy never creates a loan. The rest stays pending (`rebuy_n`, real shares) and is retried
  on covered-call entry dates (before round-lot top-ups) until filled or until a scheduled/drift rebalance clears it
  ("rebuy cleared"). `'rebuy_margin'` is the old behaviour (all at the next close, may borrow) and reproduces every
  pre-change number exactly. Without cash, an option close (take profit) right after a rebuy that spent everything can
  still dip cash slightly below 0: that loan is the option's, not the rebuy's.
- Dividends go to shares held at the previous close only; called-away shares receive none.
- With `min_strike_vs_basis` set, no sold strike is below the basis floor on its entry day.
- Strikes settle against the raw close (`Store.underlying.close`), never `close_tr`.
- Non-covered structures are untouched: §2, §4 and §4b baselines hold exactly.

**Check (the example run; the "KO + 15Δ covered call" preset):**
```bash
cd backtest && PYTHONPATH=. uv run python -c "
from optlab import data, engine as E, portfolio as P; s=data.Store('KO')
pc=P.PortfolioConfig(holdings=[{'symbol':'KO','weight':1.0}], start='2024-02-01', capital=62000, rebalance='none', dividends='cash')
oc=E.Config(ticker='KO', structure='Covered call', call_delta=0.15, target_dte=35, dte_min=28, dte_max=49, monthly_only=False, entry_freq='weekly', take_profit_pct=60, exit_sessions_before_expiry=0)
r=P.run(pc, oc, s); st=r.stats
print(round(st['final_equity'],2), st['trades'], st['cc_contracts_sold'], st['cc_take_profits'], st['cc_called_away'], round(st['dividends_received'],2), round(st['shares_end'],2), st['margin_calls'])
print(abs(sum(r.attribution.values()) - (st['final_equity'] - pc.capital)) < 1e-6)
for kw in ({'called_away':'cash'},):
    print(kw, round(P.run(pc, E.Config(**{**oc.__dict__, **kw}), s).stats['dividends_received'],2))
pc2=P.PortfolioConfig(holdings=[{'symbol':'MSFT','weight':1.0}], start='2024-02-01', capital=200000, rebalance='none', dividends='cash', interest_on_cash=False)
st=P.run(pc2, E.Config(**{**oc.__dict__, 'ticker':'MSFT', 'min_strike_vs_basis':0.0}), data.Store('MSFT')).stats
print('MSFT guard', st['cc_strikes_raised'], st['cc_skipped_below_basis'])"
```

**Expected (lake snapshot 36008, 2026-11-09):**
- Default (`called_away='rebuy'`, from free cash): `93188.24 46 458 39 5 5632.26 12.27 0` and `True`; max loan 121
  (take-profit closes right after an all-cash rebuy, never on a rebuy day), interest paid 0.19, rebuys 3 full / 8
  partial, 1,004.2 shares pending at the end (4.2 from the 2026-02-06 call-away + the last session's 1,000).
- `called_away='rebuy_margin'` (the behaviour before 2026-11-09): `93165.83 46 460 39 5 5648.18 16.44 0` exactly.
  Total return +50.3%, max DD −13.0%, premium 12,130, options P&L +9,019, max loan 2,072 (rebuys above the strike),
  interest paid 15.20. KO buy and hold on the same settings: 103,223.24 (max DD −15.1%): the calls capped the
  2024–26 rally.
- `shares_end` 16.44 / 12.27: the 5th call-away is on the last session (2026-11-06); its rebuy would be the next
  session.
- Partial rebuy hand check (default): 2026-02-09, free cash $76,886.28 before; KO raw close 77.97 → 76,886.28 /
  (77.97 × 1.0005) = 985.608 shares, $76,847.85 + $38.42 cost = all of it, cash 0.00 after; 14.4 shares pending.
  2026-03-09 (entry date) retry: 3.4 shares at 77.80 ($266, all free cash), 11.0 pending.
- The KO numbers above are with `cc_reenter_after_rebuy` on (the default since 2026-11-09) and off alike: every KO
  buy-back lands on a weekly entry date (the Monday after a Friday expiry), so the scheduled entry already sells the
  next call and no re-entry fires (see "Re-entry after rebuy" below).
- Hand checks that held to the cent: trade 1 (KO240308C00063000, credit 0.24) closes on 2024-02-13, the first close
  ≤ 0.096 (60% TP), qty 10 (1,016 shares), P&L (0.24 − 0.04) × 1,000 − 2.80 fees = 197.20; IV/delta of 3 entries recomputed with scipy match
  to 5 decimals (0.1658, 0.1522, 0.1569; all OTM); 2024-08-09 close 68.68 > 66 → 1,000 shares at 66.
- `called_away: cash` → dividends 1060.62 = 1,016.44 × Σ`div` (2 ex-dates before the 2024-08-09 call-away) +
  16.44 × Σ`div` (the other 9): none on the 1,000 called-away shares. Dividends are Σ shares × `div` backed out of
  `close_tr` (§4b), about 0.2% below the `dividends_clean` amounts.
- MSFT, $200k, `min_strike_vs_basis` 0 → 22 strikes raised, 4 skipped (no listed strike at or above the basis);
  0 sold strikes below the basis rebuilt from the `rebalances` rows. `skip` → 49 skipped.
- DRIP basis: with no call-aways, `cost_basis_end` = (capital + Σ reinvested dividends) / real shares exactly.

**Failure signatures → cause:**
- Contracts > shares / 100 → `lots_free()` not used at entry, or `real_shares()` read sleeve units (close_tr shares)
  instead of value / raw close.
- Margin calls in a cash account with only covered calls → `cover_credit()` missing from the step-3 test.
- Called-away run keeps all its shares (`shares_end` unchanged, `cc_called_away` 0 but ITM expiries) → the expiry
  branch isn't reached: `exit_sessions_before_expiry` > 0 closes the calls first (the run warns about it).
- Dividends received after a call-away for the delivered shares → `call_away()` didn't reduce `shares`.
- `ValueError: A covered call needs ...` → options-only mode, or the ticker isn't a holding (400 in the API).
- A strike below basis with the guard on → `strike_ladder()` empty for that date (pick not in the memoized chain),
  or `basis()` NaN (no shares) lets it through by design.
- `early assignment risk` events → expected: ITM calls over an ex-date (KO: 2025-03-14, ex-date = expiry day).
- The UI preset gives $225,596 / 1,104 contracts (`rebuy_margin` figures) instead → the request went out with `capital: 150000`: the preset's
  own $62k was dropped (`store.ts` `applyPfPreset` keeps the user's capital unless the preset's differs from the
  default capital).
- Every covered-call trade has qty 1 (or N) → `sizing: "fixed"` left over from another structure: covered calls cap
  at `fixed_qty`. The Size step hides sizing for a covered call; it shows a "Fixed sizing caps…" note with a
  "Remove cap" button, and switching to Covered call resets fixed sizing to `bp_pct` and the exit to hold to expiry
  (`exit_sessions_before_expiry` 0). The 6-stock run below with the user's leftover `fixed`/1 gives 274,655.48.

**Multi-holding check (the user's 6-stock portfolio, covered calls on all holdings):**
```bash
cd backtest && uv run python -c "
import json, time; from optlab import engine as E, portfolio as P; import pandas as pd
pc=P.PortfolioConfig(holdings=[{'symbol':s,'weight':1/6} for s in ('AAPL','MSFT','NVDA','GOOGL','AMZN','META')], start='2024-02-01',
  capital=150000, rebalance='yearly')
oc=E.Config(structure='Covered call', call_delta=0.15, take_profit_pct=60, target_dte=35, dte_min=30, dte_max=45, monthly_only=False,
  entry_freq='weekly', exit_sessions_before_expiry=0, commission=1.0, premium='pool', cc_underlyings='all')
t=time.time(); r=P.run(pc, oc); st=r.stats; print(round(time.time()-t,1), 's', round(st['final_equity'],2), st['trades'], st['cc_contracts_sold'], st['cc_called_away'])
print(pd.DataFrame(r.cc_holdings)[['symbol','contracts_sold','options_pnl','called_away','shares_end','never_traded']].round(2).to_string())
print(abs(sum(r.attribution.values())-(st['final_equity']-pc.capital))<1e-6, r.warnings)"
```
Per-holding coverage, independently of `simulate()`: patch `P.Sleeve.record` to keep `real_shares(j)` per day,
rebuild open contracts per holding from the `entry` events and `trades` (`exit_date`), and count holding-days with
contracts > floor(shares / 100); per holding it must equal `cc_holdings[].uncovered_days`.

**Expected (lake snapshot ~36020, 2026-11-09):**
- $150k, yearly: `276890.85 198 259 22` (default rebuy from free cash: 17 full / 64 partial rebuys, 19.1 shares
  pending at the end, max loan 245.60, interest paid 15.17), attribution sums, 0 margin calls, 0 uncovered days.
  `rebuy_margin`: `274095.8 198 259 22`, max loan 2,409.77, interest paid 868.03. Buy and hold on the same settings:
  288,698.24 (max DD −25.5% vs −23.5% with calls); SPY total return +55.2% vs +82.7%.

  | Holding | Shares at start | Calls sold | Premium | Options P&L | TP | Called away | Shares end (default / rebuy_margin) |
  |---|---|---|---|---|---|---|---|
  | AAPL | 133.75 | 50 | 6,183 | +4,528.31 | 42 | 7 (700 sh) | 163.68 / 153.04 |
  | MSFT | 61.90 | 0 | 0 | 0 | 0 | 0 | 94.13 / 88.01 |
  | NVDA | 39.65 | 105 | 14,680 | +10,369.27 | 41 | 4 (900 sh) | 234.80 / 219.54 |
  | GOOGL | 177.05 | 52 | 8,194 | +5,754.22 | 42 | 7 (700 sh) | 140.65 / 131.50 |
  | AMZN | 156.91 | 52 | 7,602 | +4,814.80 | 46 | 4 (400 sh) | 176.25 / 182.62 |
  | META | 63.31 | 0 | 0 | 0 | 0 | 0 | 68.19 / 63.76 |
  | TOTAL | | 259 | 36,659 | +25,466.60 | 171 | 22 (2,700 sh) | |

  Warning: "covered calls never traded on MSFT: 94 shares, below one contract; META: 68 shares, below one
  contract" (88 / 64 with `rebuy_margin`). NVDA starts at 39.65 shares and trades from its 10:1 split (2024-06-10,
  real shares ×10).
- $1M, yearly: 1,679,860.88, 319 trades, 2,714 contracts, 34 call-aways (AAPL 447, MSFT 243, NVDA 809, GOOGL 527,
  AMZN 521, META 167 contracts); rebuys 27 full / 79 partial, 105.6 pending, 234.4 cleared by rebalances; max loan
  2,746.90 (was 77,170.64), interest paid 168.19 (was 12,728.55); 2 "calls uncovered" events, 18 account days,
  22 holding-days (NVDA 4, GOOGL 18) = the independent count. `rebuy_margin`: 1,663,007.11, 309 trades, 2,596
  contracts, 25 account days / 29 holding-days. Buy and hold 1,924,654.96.
- Monthly rebalancing: $150k 273,242.37 (37 holding-days uncovered, all flagged); $1M 1,642,085.50 (268).
  `rebuy_margin`: 276,192.55 (54) and 1,676,491.95 (375).
- Hand checks that held: AAPL240308C00200000 and GOOGL240308C00152500 on 2024-02-01 (S 186.86 / 141.16, r 0.054939
  = 1M→2M interpolated at 36 DTE, q 0.00508 / 0) → scipy IV/Δ 0.21894/0.18867 and 0.22918/0.16795, each the strike
  closest to 0.15 among volume ≥ 10 calls; GOOGL TP on 2024-02-20 (first close 0.34 ≤ 0.4 × 0.88), P&L
  (0.88 − 0.34) × 100 − 3.22 fees = 50.78. GOOGL 2024-04-05 call-away at 145 (close 152.50): −100.951 close_tr units
  (= 100 real shares), cash +14,500, the holding worth 77.787 × 151.063 = 11,750.74 that day, rebought 2024-04-08.
- Timing (fresh process, 2026-11-09): 5.3 s for the run including 6 Store loads (1.4 s in parallel), selection on
  6 underlyings 1.7 s (parallel), simulate ~1 s; 2.7–3.0 s with the Stores loaded. API backtest with cached Stores
  ~3.7 s. A first portfolio preview on a fresh server process takes ~17 s (catalog warm-up + 6 chains), then < 2 s.

**Multi-holding failure signatures → cause:**
- A holding with contracts > shares / 100 and no "calls uncovered" event → `lots_free(sym)` or `uncovered()` mixed
  holdings (they must filter `open_pos` by `Position.sym`).
- Every holding gets the same strike or spot → a position was marked with the primary underlying's `S` instead of
  `Sd[pos.sym]` (step 1 IV refresh, step 2 exits, `req()`).
- A holding never trades with "below one contract" while the snapshot shows ≥ 100 shares → the run's shares are
  real shares at the entry date (`shares_start`); prices moved since, or DRIP/split changed the count.
- `cc_holdings` TOTAL `options_pnl` ≠ `stats.options_pnl` → an open position's mark or entry fee left out of
  the per-holding sum, or a trade without `symbol`.
- The single-ticker KO baseline moved → `simulate()` without `stores` must use `cfg.ticker` as the only underlying;
  `select_covered()` must not prefix skip reasons when there is one underlying.

### Re-entry after rebuy (`Config.cc_reenter_after_rebuy`, on by default)

**Purpose:** "let the shares be called away at expiration, buy back as many as cash allows the next trading day; if
you hold 100 shares again, sell a covered call again" — on the buy-back session itself, not the next scheduled date.

**Code:** `optlab/engine.py` `simulate()`: `reenter` (covered call, `called_away` `rebuy` or `rebuy_margin`),
`reentry_groups()` (holdings in `Sleeve.rebought_today` with a free round lot, on a session that is not a scheduled
entry date), `prefetch_reentries()` (before the loop: for every pick whose underlying closes above its strike on the
first session ≥ its expiration, the session after that is a candidate; `select()` + `strike_ladder()` + `paths()`
run once per holding over all candidates, in threads; the re-entry picks' own expirations seed up to 3 more rounds;
anything not prefetched falls back to a one-date `select()`), `Position.reentry`, trades `entry_reason`
('scheduled' | 're-entry'), the entry loop's `groups` (scheduled first, then re-entries), "re-entry skipped" events,
`data_quality.reentry_prefetch_rounds` / `reentry_on_demand_queries`. `optlab/portfolio.py`
`Sleeve.rebought_today` (set by both buy-back paths).

**Invariant:**
- Off (`cc_reenter_after_rebuy=False`): every number is the pre-re-entry one (KO 93,188.24 under `rebuy`, 93,165.83
  under `rebuy_margin`; §2/§4/§4b baselines exact).
- A re-entry happens only on the session a buy-back filled (full, partial, or a pending remainder), only when that
  session is not a scheduled entry date (there the normal entry runs), and only for the holding's free round lots,
  through the same rules as a scheduled entry (delta, DTE, volume, max miss, min credit, basis guard on the updated
  basis, max_open, contracts = floor(uncovered / 100)). No qualifying contract → a "re-entry skipped" event; the
  holding waits for the next scheduled date.
- Prefetched picks equal one-date picks (checked: identical results with prefetch and on demand).

**Expected (snapshot ~36020, 2026-11-09), re-entry off → on (default `called_away='rebuy'`):**
- The configs above (KO weekly, 6-stock weekly $150k/$1M, the owner's 8-holding monthly with `max_open` 20, round
  lots off/on): identical, 0 re-entries, because every buy-back session is already a scheduled entry date (weekly:
  the Monday after a Friday expiry; monthly entries: the session after the monthly expiry). Days from a call-away
  to the holding's next call: KO 15.2, 6-stock 3.2 / 3.3, 8-holding 4.5. No prefetch query runs.
- Where buy-backs fall between entry dates, re-entry matters:

  | Run | Final equity | Contracts | Premium | Options P&L | Call-aways | Re-entries (skipped) | Days to next call after a call-away | Runtime |
  |---|---|---|---|---|---|---|---|---|
  | KO, monthly entries (35 DTE, weeklies) | 94,716.38 → 95,297.98 | 219 → 239 | 5,994 → 6,615 | 4,720 → 5,214 | 4 → 4 | 2 (1) | 29.2 → 15.5 | 2.4 → 1.9 s |
  | 6-stock $1M, monthly entries | 1,805,127.02 → 1,813,530.98 | 1,552 → 1,647 | 273,139 → 294,523 | 198,441 → 217,106 | 18 → 23 | 21 (0) | 23.3 → 3.5 | 3.6 → 5.0 s |
  | owner 8-holding, every 10 sessions, `monthly_only` off, `max_open` 20 | 7,926,585.98 → 8,023,502.65 | 7,227 → 7,358 | 1,471,514 → 1,482,949 | 1,070,251 → 1,074,818 | 21 → 23 | 18 (1) | 11.0 → 5.5 | 5.6–7.6 → 13.7 s |

  Runtime is a fresh process with new Stores. The 8-holding cost is the prefetch: about 121 candidate sessions over
  8 holdings in 2 rounds (≈ +6 s; on demand it was +7.6 s for 18 re-entries; before the in-the-money filter, 1,203
  sessions and +12.9 s).
- Hand check (6-stock $1M monthly): NVDA240328C00880000 × 2 called away on 2024-03-28 (Thursday expiry before Good
  Friday; close 903.56 > 880: 200 shares, +$176,000). 2024-04-01 (not a monthly entry date): buy-back of all 200 at
  903.63 = $180,726 + $90.36 cost from $183,250 of cash; same close, re-entry NVDA240503C01060000 × 2 @ 9.70
  (expiry 05-03 = 32 DTE, nearest 35 of 32/39; scipy IV 0.47984, Δ 0.15420 = engine 0.479841 / 0.154204, the
  strike nearest 0.15 among volume ≥ 10; r 0.054887 = 1M→2M at 32 DTE, q 0.000177); the event reads
  "2 x Covered call NVDA240503C01060000 @ 9.70 net ... (re-entry after rebuy)"; it took profit on 2024-04-05.

**Failure signatures → cause:**
- A re-entry on a scheduled entry date, or two calls opened the same day on one holding → the `d not in cc_days`
  guard was dropped.
- Results differ between prefetch and on demand → `prefetch_reentries()` passed dates `select()` treats differently
  (it must be the same `replace(cfg, ticker=s)` config); compare `pre_re[s][d]` with `select(..., dates=[d])`.
- Runtime jumps with re-entry on a weekly/monthly-expiry config → candidates aren't filtered to in-the-money
  expiries on unscheduled sessions (`itm()` / `cc_days` in `prefetch_reentries()`).

### Round lots (`Config.cc_round_lots`, off by default)

**Purpose:** let cash (incl. swept premium) buy each covered holding up to its next 100 shares, so a holding under a
round lot can start writing calls, and keep those lots through rebalances while calls are open.

**Code:** `optlab/portfolio.py` `Sleeve.round_lots()` (the top-up), `Sleeve.keep` (real shares a rebalance keeps,
set by `simulate()` before step 3b), the clamp, pro-rata gap sale and drift tweak in `Sleeve.rebalance()`,
`lot_n`/`lot_shares`/`lot_cash`/`lot_unfunded`/`held_back`; `optlab/engine.py` `simulate()` step 3c (`lots_on`,
`lot_days`, the money-market draw `mmf['to_lots']`), the per-holding `never_traded` text.

**Invariant:**
- Off: nothing changes (`keep` stays 0, no top-up): every baseline above and in §2/§4/§4b holds exactly.
- On: a top-up happens only on a scheduled entry date (≥ the first option date), after the rebalance, cheapest
  shortfall first, and only when shortfall × raw close × (1 + cost_bps) ≤ cash (cash includes the money market,
  spent last). Cash after every top-up ≥ 0; no top-up day has a loan; a top-up lands exactly on a multiple of 100
  real shares.
- `money_market_premium_in + money_market_interest − money_market_losses − money_market_to_lots −
  money_market_to_rebuys` = the balance (with DRIP; plus `money_market_dividends_in` with dividends to the money
  market).
- Scheduled/drift rebalances never sell a holding below 100 × its open calls, and never create a loan by doing so.
  Margin calls and delisting still sell.
- Attribution still sums to final equity − capital (top-ups are stock buys: `equity_sleeve` and `stock_costs`).

**Check:** `scratchpad`-style runs of the user's 6-stock config (§4d check above) with `cc_round_lots=True`; and the
owner's 2026-11-09 config: portfolio of run `20261109-063344-571f` (8 holdings incl. QQQ/SPY, $550k, 2016-01-04,
quarterly) + overlay of run `20261109-063252-0ab7` (monthly 14Δ, 45 DTE, TP 65, min credit 1.10, basis guard +4%
net premium) with **`max_open` raised from 4 to 20** (4 open positions would block most of the 8 holdings). Read
the "round lot" events: `cash $A → $B` must have B ≥ 0 and A − B = shares × raw close × 1.0005.

**Expected (snapshot ~36020, 2026-11-09), default `called_away='rebuy'` (from free cash):**

| Run | cc_round_lots | Final equity | Contracts | Uncovered days | Max loan | Interest paid | Top-ups | Rebuys full / partial |
|---|---|---|---|---|---|---|---|---|
| 6-stock $150k | off | 276,890.85 | 259 | 0 | 245.60 | 15.17 | – | 17 / 64 |
| 6-stock $150k | on | 265,961.52 | 287 | 0 | 245.60 | 18.61 | 3 | 17 / 66 |
| owner 8-holding $550k | off | 7,737,532.75 | 4,840 | 196 | 0.02 | 148.02 | – | 15 / 4 |
| owner 8-holding $550k | on | 7,816,594.98 | 5,281 | 0 | 0.02 | 593.18 | 46 | 14 / 6 |

The 8-holding max loan of $0.02 is a rounding residue of a 2019 scheduled rebalance (in every mode): no loan day is a
rebuy day, and free cash after every rebuy is ≥ 0 (instrumented `_rebuy_free_cash`). SPY's buy-back on 2024-06-24
was partial (1,030.1 of 1,100 lots off; 944.3 lots on), as were others; pending shares were cleared by the next
quarterly rebalance.

With `called_away='rebuy_margin'` (the pre-2026-11-09 behaviour; reproduced exactly):

| Run | cc_round_lots | Final equity | Contracts | Options P&L | Uncovered days | Max loan | Top-ups (shares, cash) |
|---|---|---|---|---|---|---|---|
| 6-stock $150k | off | 274,095.80 | 259 | 25,467 | 0 | 2,410 | – |
| 6-stock $150k | on | 265,415.51 | 344 | 36,247 | 0 | 17,523 | 3 (88.14 sh, $21,338; $19,538 from the money market) |
| owner 8-holding $550k | off | 7,655,053.87 | 4,645 | 737,019 | 201 (31 events) | 100,328 | – |
| owner 8-holding $550k | on | 7,839,480.68 | 5,153 | 831,196 | 0 | 407,017 | 48 (3,143.69 sh, $884,785; $701,220 from the money market), 28 rebalances held |

- (rebuy_margin rows) 6-stock on: MSFT is funded on 2026-01-20 (29.42 shares, $13,377) and then sells 16 contracts; NVDA (44.95 sh,
  2025-02-03) and GOOGL (13.78 sh, 2025-01-06) are completed to the next lot; META never: its cheapest top-up was
  $14,492 and free cash peaked at $13,179 on an entry date (warning). Hand check, GOOGL 2025-01-06: 187.31473
  close_tr units × 195.7212 / raw 196.87 = 186.222 real shares → 13.778 short of 200 → $2,712.50 + 5 bps $1.36;
  cash $6,852 → $4,138 (about $2,530 of it from the money market).
- Loans (rebuy_margin rows): on top-up days none, and cash after a top-up ≥ $349 (6-stock) / $2,873 (owner). The
  higher max loan with round lots came from later "rebuy after call-away" deficits (rebuy at the next close above the
  strike) that the money-market balance used to mask: operating cash (cash − money market) bottomed at −$16k off /
  −$45k on (6-stock) and −$417k off / −$465k on (owner), the drops all on rebuy days. That is why the default rebuy
  now uses free cash only (the default rows above).

**Failure signatures → cause:**
- A baseline moved with the setting off → `Sleeve.keep` non-zero (must only be set when `lots_on`), or the cash
  account's buy `scale` no longer starts at 1.0.
- A loan on a top-up day / cash < 0 after one → `round_lots()` compared against the wrong cash (it gets the full
  cash incl. the money market and must keep it ≥ 0 after `cost_bps`).
- A holding stuck one share short of 100 → the target must be ceil(real / 100 − 1e-9) × 100 in real shares,
  converted to units with raw / price (as `call_away()` does).
- `calls uncovered` events with round lots on → a margin call or delisting sold the shares (expected), or the
  rebalance clamp didn't see the open calls (`keep` is set from `open_pos` before step 3b).
- Drift rebalances every day → the drift test must use max(target, kept-lot weight) for kept holdings.

## 4e. Put assignment overlay (short puts on the holdings, assigned and held)

**Purpose:** sell short puts on each holding of a basket and, when one finishes in the money, take the shares (the
first half of a wheel): delivered into that holding at the strike and held. All behind new options, off by default.

**Config (`engine.Config`, all inert by default):**
- `put_underlyings`: `'none'` (default: one put book on `ticker`, as before) | `'all'` (every holding with weight > 0)
  | list of holdings. Short put only, portfolio mode only.
- `put_assigned`: `'cash'` (default: settle at intrinsic) | `'hold'` (assign: shares delivered and held).
- `put_buy_holdings`: true (default) | false = start in cash: the holdings only name the put universe (and the
  `bp_split` weights), stock comes only from assignment, the sleeve never trades (`Sleeve.frozen`: no initial buy,
  no scheduled/drift rebalance; a `rebalance` other than `none` is ignored with a warning). Needs `put_underlyings`.
- `bp_split`: `'none'` (default: every entry sizes on the full `bp_pct`, as before) | `'equal'` (`bp_pct` / N) |
  `'weight'` (`bp_pct` × weight / Σ weights). `equal`/`weight` also add each new entry's requirement to the session's
  `margin` dict, so later entries that session see it in the `max_bp_util` room. Without it, five names each size on
  30% of the excess and only the room cap stops them (see the `bp_split: none` row below).
- Why weights rather than weight 0: a weight-0 holding is not a holding (`PortfolioConfig.symbols()` drops it, the
  sleeve has no column for it), so "universe without buying" is a flag on the overlay, not a weight.

**Code:** `optlab/engine.py` `Config.put_multi()`, `PUT_ASSIGNED`, `BP_SPLITS`; in `simulate()`: `put_hold`, `cj`
for puts, `split`, the "put assigned" branch in step 2 (before the intrinsic settlement), the `bp` share in step 4
sizing and `margin[pid]` after an entry, the `put_*` stats. `optlab/portfolio.py`: `put_symbols()`, `put_label()`,
`stock_from_puts_only()`, `overlay_config()` (ticker → first underlying), `Sleeve.can_deliver()`,
`Sleeve.assign_put()`, `Sleeve.frozen` (checked at the top of `rebalance()`), `check_covered()` (put scope checks),
`warnings_for()`, `run()` (one Store per put underlying via `get_stores()`, picks via `select_covered()`, which is
generic), `preview()` (no stock at the start when frozen). `webapp/api.py`: `CHOICES`, `_coerce('put_underlyings')`,
`options_only_problems()`, `PUT_STAT_KEYS`, `BP_SPLIT_TEXT`, rules rows, run label and runs-list scope.

**Invariant:**
- Off (every new field at its default): no ordering, rounding or stat key changes; the 43 pre-existing suite cases
  pass unchanged. `put_underlyings: ["SPY"]` on `pf-spy-put-overlay` reproduces its 196,593.56 / 23 trades exactly,
  and `put_underlyings: ["KO"]` equals `'all'` on a one-holding KO portfolio.
- Assignment settles on the RAW close (`S_tab` = `Store.underlying.close`, `lake.prices.close`), never close_tr:
  raw close < strike → assigned; otherwise expired worthless. The trade's exit cost is 0 (P&L = credit − fees),
  `shares_assigned` = 100 × qty; the sleeve gets 100 × qty real shares (units = real × raw / sleeve price); cash
  falls by strike × shares; the cost basis rises by the same; no stock cost.
- Equity is continuous across the assignment day: Δequity = (last mark − 0) × 100 × qty (the liability goes) −
  (strike − raw close) × shares (the stock is worth the close, not the strike) + the day's interest: the same as a
  cash settlement at intrinsic.
- `stock_value` / raw close = real shares held; attribution still sums to final equity − capital (assignments are
  stock buys at the strike in `equity_sleeve`).
- With `put_buy_holdings: false` no `rebalances` row has a reason other than "put assigned", "margin call" or
  "delisted".

**Check:**
```bash
uv run python -m optlab.cli check -k pf-put-hold -v
uv run python -m optlab.cli run checks/baselines/pf-put-hold-tech5.json --json | jq '.events[] | select(.type=="put assigned" or .type=="margin call")'
```
Hand check (KO case): the first "put assigned" trade, then `lake.prices` close on its exit date, the sleeve row
that day and the daily row before/after (`api.run_portfolio()` in a `uv run python -c`).

**Expected (snapshot 36065, 2026-11-09):**

| Case | Final equity | CAGR | Max DD | Sharpe | Trades | Assignments (shares, cash) | Margin calls | Max loan |
|---|---|---|---|---|---|---|---|---|
| `pf-put-hold-ko`: KO, $100k cash, 30Δ 35 DTE, 1 contract, max_open 1 | 130,417.68 | +10.09% | −2.89% | 1.909 | 28 | 7 (700, $51,300) | 0 | 0 |
| `pf-put-hold-tech5`: AAPL/MSFT/NVDA/GOOGL/META 0.2, $500k cash, 15Δ 45 DTE, TP 70, bp 0.30 `weight` | 646,103.14 | +9.72% | −37.56% | 0.450 | 160 | 3 (1,200, $698,000) | 3 (2025-04-03/04/08) | 54,058 |
| same, `bp_split: none` (not in the suite) | 538,543.98 | +2.72% | −60.18% | 0.390 | 105 | 1 (2,500) | 33 | 992,005 |

- KO hand check (trade 5, KO241115P00067500, sold 2024-10-21 at 0.66): `lake.prices` KO close 2024-11-15 = 61.74
  < 67.5 → assigned; exit cost 0, P&L 65.34 (= 66 − 1% fee); rebalances row +105.746 close_tr units (= 100 × 61.74 /
  close_tr 58.385) at value 6,750; stock_value 6,174 = 100 × 61.74; cash 104,561.76 → 97,830.00 (−6,750 + 18.24
  T-bill interest on the day's cash); equity 104,051.76 → 104,004.00 = +510 (option liability gone) − 576
  ((67.5 − 61.74) × 100) + 18.24.
- Tech: META puts 665 and 645 assigned 2025-11-21 (800 META, $524k), MSFT 435 assigned 2026-02-20 (400 MSFT); the
  April 2025 sell-off closed 5 puts by margin-call liquidation before they could be assigned (requirement
  713,166 > equity 533,484 on 2025-04-03). After the META assignment the account runs a small loan.

**Failure signatures → cause:**
- A pre-existing baseline moved → a new branch ran with the defaults: `put_hold` must need `put_assigned == 'hold'`,
  `split` must be None for `bp_split: 'none'`, `Sleeve.frozen` must stay False unless `stock_from_puts_only()`.
- `AttributeError: 'NoneType' ... ticker` in a no-overlay run → `warnings_for()` read `options.ticker` with
  `options` None.
- Assignment on a day the raw close was above the strike (or none below) → compared against `close_tr`/`close_adj`
  instead of `S_tab` (raw).
- Real shares after assignment ≠ 100 × qty → units not converted with raw / sleeve price (`assign_put()` must use
  `raw[i, j] / price[j]`, as `call_away()` does).
- Assigned shares sold at the next quarter → `rebalance` scheduled with `put_buy_holdings: true` (warned), or
  `Sleeve.frozen` not set with `put_buy_holdings: false`.
- No assignments at all → `exit_sessions_before_expiry` left at its default 1 (warning) or `take_profit_pct` closed
  everything first.

## 4f. Realism: volume-aware fills and early assignment

**Purpose:** close two gaps vs QuantConnect LEAN: fills ignore how thin a strike is (LEAN: `VolumeShareSlippageModel`,
`MarketImpactSlippageModel`), and short options are assigned only at expiry (LEAN: `DefaultOptionAssignmentModel`).
All off by default.

**Config (`engine.Config`):**
- `max_volume_pct` (null = off; e.g. 0.10): entry qty = min(sized qty, floor(pct × the thinnest leg's entry-bar
  volume)) → "volume capped" event ("GOOGL: capped 20 -> 7 contracts (10% of 76 traded)"); under one contract → the
  entry is skipped ("volume cap: …"). A TP/SL/time/breach exit fills at most floor(pct × that session's thinnest leg
  volume; no bar = 0); the filled part is its own trade row (same id, pro-rata entry fees/margin/pool contracts,
  `split_off()`), the rest keeps `Position.exit_pending` and retries at every later close ("partial exit" / "exit
  deferred"). Expiry settlement and margin-call liquidation are never capped.
- `impact_coef` (0 = off; e.g. 0.1): a **square-root impact model**, chosen over LEAN's `VolumeShareSlippageModel`
  (slippage = price_impact × (qty / volume)², volume_limit 0.025, price_impact 0.1), which at a 10% participation
  costs 0.1% of price, i.e. nothing at these sizes. Here, per leg and per non-settlement fill:
  `impact per share = impact_coef × price × sqrt(min(qty / bar volume, 1))` (no bar = participation 1), added
  against you on top of `slippage_pct` (in `entry_premium` / `exit_cost`). 10% participation at coef 0.1 → 3.2% of
  price; 1% → 1%. The 0.1 is illustrative. Calibrated values (§4m, `optlab.cli calibrate`) are 0.001–0.004, and
  0.04–0.08 on the square-root-law reference.
- `early_assignment` `'off'` | `'rule'`, `early_assign_dte` (4 sessions), `early_assign_itm` (0.05): at each close
  (step 2b, after exits), a **single-leg** short option (Short put, Short call, Covered call) with a bar that session,
  ≤ `early_assign_dte` sessions to expiry (expiry session index − today's) and ITM ≥ `early_assign_itm` × K at the raw
  close is assigned when extrinsic (mark − intrinsic) is below:
  - calls: the dividend per real share going ex on the next session (`Sleeve.next_div_per_share()`, the same
    `close_tr`-backed amount as `div_per_share()`, ~0.2% under `dividends_clean`); no sleeve or no dividend → never;
  - puts: the carry `K × r × calendar days to expiry / 365`, r = the Treasury curve at the option's DTE (`r_at`).
  Then the expiry paths at that raw close: covered → `Sleeve.call_away()` (rebuy per `called_away`);
  `put_assigned='hold'` → `Sleeve.assign_put()`; otherwise settled at intrinsic. `exit_reason` 'early assignment';
  counted in `cc_called_away` / `put_assignments` too, not in `data_quality.settled_at_expiration`.
- Stats (only when on): `contracts_capped`, `entries_capped`, `avg_fill_volume_share`, `impact_cost`,
  `partial_exits`, `exits_deferred`; `early_assignments`, `early_assignment_days_saved` (Σ calendar days to expiry).

**Code:** `optlab/engine.py`: `Config` fields, `EARLY_ASSIGNMENT`, `_vol_paths()` (bar volumes, same rows as
`Store.paths()`), in `simulate()`: `vol_on`, `vol_of()`, `impact()`, `split_off()`, `next_div()`, `close(keep=,
count=)`, the exit-cap block after the exit rules, step 2b, the entry cap after the `max_bp_util` cap.
`optlab/portfolio.py` `Sleeve.next_div_per_share()`. `webapp/api.py` `FILL_STAT_KEYS`, `fill_rules()`, `CHOICES`.

**Invariant:**
- Off: no code path changes (all 45 pre-existing suite cases unchanged).
- Entry: qty ≤ floor(pct × min leg entry volume) whenever `max_volume_pct` is set; every exit fill ≤ floor(pct ×
  that day's min leg volume) except settlements and margin-call liquidations; Σ qty of a position's trade rows =
  its entry qty; a position never outlives its expiration session.
- Impact: `entry_premium` = close − slippage − Σ coef × px × √(qty/vol); the stat `impact_cost` = Σ impact × qty × 100.
- Early assignment happens only with ≤ N sessions left, ITM ≥ x × K, extrinsic < threshold; cash/shares move as at
  expiry (a put-hold assignment: cash −K × 100 × qty, shares +100 × qty; equity Δ = last mark × 100 × qty − (K − S) ×
  100 × qty + interest). Attribution still sums.

**Check:**
```bash
uv run python -m optlab.cli check -k volcap -k early-assign -v
uv run python -m optlab.cli run checks/baselines/pf-put-hold-tech5-volcap.json --json | jq '.events[] | select(.type=="volume capped" or .type=="partial exit" or .type=="exit deferred")'
```
Hand check against `lake.option_bars_clean` (bar volume, close) and `lake.prices` (raw close) via the MCP `query`.

**Expected (snapshot 36084, 2026-11-09):**

| Case | Final equity | Trades | Notes |
|---|---|---|---|
| `pf-put-hold-tech5` (off) | 646,103.14 | 160 | 3 assignments, 3 margin calls |
| `pf-put-hold-tech5-volcap` (0.10, impact 0.1) | 800,286.37 | 172 | 19 entries capped (88 contracts), 12 partial exits, 1 deferred, impact $9,865.34, avg participation 2.5%, 4 assignments, 3 margin calls, max DD −35.5% |
| `pf-put-hold-ko-early-assign` (rule) | 130,413.59 | 28 | 1 early assignment (3 days saved), 7 assignments in all |
| `ko-cc-early-assign` (rule, itm 0) | 93,708.66 | 47 | 1 early call-away (1 day); with itm 0.05 KO has none (2.4% ITM) |

Tech basket (`tech5_aligned`: daily entries, 15Δ 45 DTE 36–54, TP 70, max_open 5, min_volume 5; off = 1,541,105.07,
174 trades, 13 assignments): max_volume_pct 0.10 → 1,466,173.21 (0 entries capped: avg participation 0.6%, max qty 18;
1 partial NVDA exit shifts the daily entry sequence); + impact 0.1 → 1,455,125.08 (impact $1,486); early rule only →
1,540,805.07 (3 early put assignments, 3 sessions before expiry each: AAPL 225P × 7 on 2025-03-18, AAPL 225P × 8 on
2025-04-14, META 645P × 1 on 2025-11-18; 9 days saved); all on → 1,454,892.14. Same 13 (14 with the cap)
assignments, 0 margin calls, max DD −48.9% to −49.3% in every variant.

- Hand check, entry cap (volcap case): GOOGL240621P00137500 on 2024-04-22: bar close 1.75, volume 76 → floor(7.6) = 7
  (sized 20); premium 1.75 − 0.1 × 1.75 × √(7/76) = 1.696890 (engine 1.6968895); exit 2024-04-26 close 0.36, volume
  1,045 → cost 0.36 + 0.1 × 0.36 × √(7/1045) = 0.362947; fees 1% × (1.75 + 0.36) × 700 = 14.77.
- Hand check, early put assignment (KO case): KO241115P00067500 × 1 on 2024-11-12: 3 sessions to expiry (13, 14, 15
  Nov); KO raw close 63.20 → 4.30 ITM = 6.4% of 67.5; option close 4.10 (3,896 traded) → extrinsic −0.20; carry
  67.5 × 0.047 (1M) × 3 / 365 = 0.026 → assigned. Cash 104,503.31 → 97,771.55 (−6,750 + 18.24 interest); stock
  0 → 6,320 (100 × 63.20; +105.746 close_tr units); equity 104,083.31 → 104,091.55 = +420 (yesterday's 4.20 mark
  gone) − 430 ((67.5 − 63.20) × 100) + 18.24. Without the rule it is assigned 2024-11-15 at 61.74.
- Hand check, early call-away (KO cc case): KO250314C00068000 × 10 on 2025-03-13: 1 session left, close 69.62, call
  close 1.45 → extrinsic 1.45 − 1.62 = −0.17 < 0.51 (`dividends_clean` KO ex 2025-03-14 = 0.51) → 1,000 shares at
  68 (+$68,000); bought back 2025-03-14 at 69.16 (ex-date close): the dividend goes to the exerciser.

**Failure signatures → cause:**
- A pre-existing case moved → a new branch runs off-path: `vol_on` must be False with `max_volume_pct` None and
  `impact_coef` 0; step 2b must need `early_on`; `close()`'s `count` must default True.
- Σ qty of a position's rows ≠ entry qty, or a position past expiry → `split_off()` / `exit_pending` lost; the
  expiry branch runs before the exit rules, so it must stay uncapped.
- Entry volume in the event ≠ the lake bar → `rows.volume` came from another bar (raised strike: `cover_entry()`
  copies `a.volume`).
- Every exit "deferred" → `vol_of()` keys: `(contract, Timestamp)` exactly as `bars`; a contract picked later must be
  loaded on first use (`vol_loaded`).
- Early call assignments in an options-only run → impossible by design (no dividends without a sleeve); puts there
  settle at intrinsic.
- An early assignment with extrinsic above the threshold → `r_at()` vs a per-year rate mix-up (carry uses calendar
  days / 365), or a stale mark (the rule requires a bar that session).

## 4g. Rolling

**Purpose:** close gap 3 of the LEAN gap analysis ("custom position logic: roll, adjust, hedge"): buy back a short
position when it is tested or near expiry and re-open the same structure at the same close. Off by default.

**Config (`engine.Config`, the `roll_*` block; `roll_problems()` validates it):**
- `roll_on`: null (off) | `'tested'` (the underlying's raw close is through a short strike, or a short leg's |Δ| >
  `roll_delta`; Δ = Black-Scholes at that leg's IV solved from today's close) | `'dte'` (calendar DTE ≤ `roll_dte`)
  | `'both'`.
- `roll_delta` (null = strike breach only; must be above the short legs' target delta), `roll_dte` (21; must be below
  `target_dte + roll_out_dte`), `roll_out_dte` (0: the new position's `target_dte`/`dte_min`/`dte_max` + this),
  `roll_for_credit` (false), `roll_fallback` (`'hold'` | `'close'`), `max_rolls` (null = no cap), `roll_qty`
  (`'same'` | `'resize'`).
- Structures: every credit structure (a short main leg): Short put, Short call, Short strangle, Put/Call credit
  spread, Iron condor, Covered call, and the portfolio put books (`put_underlyings`, `put_assigned: 'hold'`). Long
  options and debit spreads are a validation error ("roll_on applies to short-premium structures ...").

**Code:** `optlab/engine.py`: `ROLL_ON`/`ROLL_FALLBACK`/`ROLL_QTY`, `roll_problems()`, `roll_trigger()`,
`roll_config()`, `roll_stats()`, `Position.roll_chain`/`rolls`; in `simulate()`: `roll_on`, `rolls`, `roll_q`,
`roll_sel`, `roll_pick()` (reuses the scheduled pick of that session when `roll_out_dte` is 0, else one
`select()` on that date, memoized per (symbol, session); loads bars and the covered-call strike ladder),
`try_roll()` (step 2), the roll groups at the head of step 4 (`rl`), the `roll_chain`/`roll_n`/`entry_reason`
trade columns. `webapp/api.py`: `CHOICES`, `ROLL_STAT_KEYS`, `roll_rules()`. Frontend: Exits step "Roll" group.

**Interaction rules:**
- Order at a close (step 2): expiry settlement/assignment → TP/SL (they win the same day) → a pending volume-capped
  exit → **roll** → time exits (`exit_sessions_before_expiry`, `exit_at_dte`, `max_hold_days`) and
  `exit_on_breach`. So a roll pre-empts a breach exit and a time exit on the same day.
- Never on or after the expiration session: an expiring position settles (cash / assigned / called away). With
  `exit_sessions_before_expiry` ≥ 1 a `dte` roll must fire before that session or the time exit closes it first.
- The buy-back is a normal exit at the close (fees, slippage, impact; `exit_reason` `'roll'`), before interest and
  the margin check; the new position opens in step 4 of the same session, before scheduled entries and
  covered-call re-entries.
- `max_open` and `dd_pause_pct` don't apply to the roll's new position (it keeps the count); `max_bp_util` room,
  `max_contracts` and `max_volume_pct` still cap it. `roll_qty: 'same'` = the closed qty (covered call: at most the
  free round lots; pool contracts carried as `min(old pool_qty, qty)`); `'resize'` = the normal sizing rule on that
  session's equity, with `bp_split` and the pool.
- A roll is skipped (event "roll skipped", counted in `rolls_skipped` per attempt) when selection finds nothing, picks
  the same contract, picks an expiry within `roll_dte` (`dte`/`both`), `roll_for_credit` and new premium < buy-back
  (both per share at the closes, before costs), or `max_volume_pct` can't fill the whole buy-back that session. Then
  `roll_fallback`: `hold` keeps the position (its other exits apply; the trigger is retried each close) or `close`
  closes it (`exit_reason` `'roll skipped'`). If the new position can't be opened in step 4 (size 0, volume cap, basis
  guard), the buy-back stands and a "roll skipped" event says so.
- `max_rolls`: at the cap the trigger is ignored and the position runs to its normal exits.
- Early assignment (§4f) runs after step 2, so a position that rolled can't also be assigned; a held (skipped) one can.

**Invariant:**
- Off (`roll_on` null): no code path changes; the 48 pre-existing suite cases pass unchanged.
- Every `roll` trade row is followed by an entry the same session with `entry_reason` `'roll'`, the same `roll_chain`
  and `roll_n` + 1 (unless a "roll skipped ... buy-back stands" event names it).
- Cash on a roll day moves by −buy-back × 100 × qty − exit fees + new credit × 100 × qty' − entry fees (plus the day's
  other trades/interest).
- Stats (only when on): `rolls`, `rolls_for_credit`, `rolls_skipped`, `avg_roll_credit` (mean new premium −
  buy-back per share), `roll_chains`, `chain_pnl` (net P&L of the closed trades of chains with ≥ 1 roll);
  `data_quality.roll_selection_queries` (one-date `select()` calls).

**Check:**
```bash
uv run python -m optlab.cli check -k roll- -v
uv run python -m optlab.cli run checks/baselines/roll-spy-put-tested.json --json | jq '.events[] | select(.type|startswith("roll"))'
```

**Expected (snapshot ~36520, 2026-11-09):**

| Case | Final equity | Trades | Rolls (credit / skipped) | Chain P&L | Notes |
|---|---|---|---|---|---|
| §2 SPY 30Δ put (off) | 162,277.38 | 23 | – | – | |
| `roll-spy-put-tested` | 161,601.18 | 39 | 16 (3 / 0) | −11,003.54 | 9 chains; avg roll credit −5.09/share |
| SPY, `roll_on: dte` (21) | 195,168.91 | 119 | 100 (88 / 109) | | monthly-only: at 21 DTE the nearest monthly is often the same one → skipped, held |
| SPY, tested + `roll_for_credit` | 168,325.17 | 27 | 4 (4 / 36) | | |
| KO 15Δ covered call (§4d check config), off → `roll_on: tested` | 93,188.24 → 95,464.58 | 46 → 56 | 12 (– / 8) | −13,447.20 | call-aways 5 → 0; attribution sums |
| `pf-put-hold-tech5`-style `tech5_aligned` (off) | 1,541,105.07 | 174 | – | – | Sharpe 1.087, max DD −48.9%, 13 assignments |
| `roll-tech5-put-hold-tested` | 812,854.16 | 223 | 30 (0 / 23) | −158,979.89 | Sharpe 1.257, max DD −17.6%, 1 assignment |

- Hand check (SPY, 2025-03-03): SPY raw close 583.77 < 584 → SPY250321P00584000 × 4 tested; bought back at its bar
  close 10.19 (`option_bars_clean`, 2,133 traded); new SPY250417P00566000 at 8.69 (364 traded): the only monthly in
  20–60 DTE is 2025-04-17 (45 DTE); scipy IV 0.20958 / Δ −0.3046 at S 583.77, r 0.04375, q 0.01210 = the closest to
  0.30 (565: −0.2928, 567: −0.3115). Cash 156,912.05 → 156,236.53 = −4,076 − 40.76 + 3,476 − 34.76 = −675.52.
- Sweep: `optlab.cli sweep tech5_aligned.json --grid options.roll_on=null,tested,dte --grid
  options.roll_delta=0.30,0.40 -j 2` (6 runs, 72 s; `roll_delta` is inert for null and `dte`, `roll_dte` 21):

  | roll_on | roll_delta | Final equity | Sharpe | Max DD | Trades | Rolls (skipped) | Assignments |
  |---|---|---|---|---|---|---|---|
  | null | – | 1,541,105.07 | 1.087 | −48.9% | 174 | – | 13 |
  | tested | 0.30 | 740,083.11 | 1.264 | −17.0% | 256 | 59 (46) | 0 |
  | tested | 0.40 | 903,471.74 | 1.329 | −17.4% | 232 | 38 (41) | 2 |
  | dte (21) | – | 831,964.50 | 0.962 | −25.6% | 223 | 79 (28) | 0 |

  Rolling a tested 15Δ put down to a new 15Δ is a large debit (avg −8.1/share at strike breach): it cuts the
  drawdown by two thirds and lifts Sharpe, but gives up the assignments that rode the 2025–26 tech rally.

**Failure signatures → cause:**
- A pre-existing case moved → a roll branch runs with `roll_on` null: `try_roll()` must only be called under
  `roll_on`; `same` must be False and `pool_qty` 0 without a roll; groups keep their order without `roll_q`.
- Rolls every session on the same chain → the new pick re-triggers: `roll_delta` ≤ target delta (validation), or a
  `dte` roll into an expiry within `roll_dte` (skipped by design, check `roll_out_dte`).
- `dte` rolls with no `max_open`/`max_rolls` pile up positions: each scheduled entry starts a chain that rolls
  forever, so N chains stay open at `same` qty (SPY iron condor 20Δ, `roll_dte` 10: 72 rolls, margin-call
  liquidations, 45,818 vs 100,406 off; `max_rolls` 1 → 87,526). Expected, not a bug: cap it.
- A spread rolled at `exit_cost` 0.00 while deep ITM → non-synchronous leg closes (SPY250417P00554000 46.85 <
  P00549000 46.87 on 2025-04-07), clamped to [0, width] by `pos_cost()`; the same as any exit at that close.
- Many "no expiry in the DTE window ... (monthly only)" roll skips around a split (NVDA 2024-05/06) → the chain has no
  bars for the new OCC root in the window; held by `roll_fallback: hold`.
## 4h. Margin policy and risk controls

**Purpose:** close LEAN gaps 5 (`DefaultMarginCallModel`: maintenance rate, buffer, liquidation order, warnings) and 8
(`RiskManagement` models: portfolio drawdown stop, per-name exposure cap, trailing stop). All off by default.

**Config (`engine.Config`, one block after `early_assign_itm`; in portfolio mode set in the overlay's options block,
they act on the whole account, so a portfolio without an overlay cannot use them):**
- `maint_rate` (null = the model's: Reg-T 0.25, PM `pm_move`; cash ignores it): sets `Sleeve.rate_m`, i.e. the
  maintenance requirement of the stock in the margin check. Sizing still uses the 50% initial rate.
- `margin_buffer` (0): call when requirement > (equity + covered-call credit) × (1 + buffer).
- `liquidation_order`: `largest_req` (today: options by requirement, then stock pro rata) | `least_profitable` (LEAN:
  option positions by (credit − cost to close) × qty × 100 − entry fees, stock holdings by value − cost basis, one
  list, worst first; a holding sells only what is needed) | `stock_first` (stock pro rata, then options by
  requirement) | `options_first` (options by P&L worst first, then stock pro rata).
- `liquidate_to` (null = 1.0): liquidation stops once requirement ≤ this × equity. Stock sales solve
  x = (R − u·E) / (maint − u·cost_bps), as `Sleeve.liquidate()` does at u = 1.
- `margin_warn_pct`: on a day that is not a call, headroom (E − R) / E ≤ x → one "margin warning" event per streak;
  stats `margin_warnings` (streaks) and `margin_warning_days`. Computed before the call check, read-only.
- `portfolio_dd_stop`, `dd_stop_scope` (`options` | `all`), `dd_resume` (≥ 1 = sessions, default 21; < 1 = drawdown
  level): its own peak (`rk['peak']`, not `dd_pause_pct`'s). Above the stop: every option closes at the close
  (exit reason "drawdown stop"); `all` also sells all stock (`Sleeve.liquidate_to(target=0)`, reason "drawdown
  stop", cost_bps charged) and sets `Sleeve.frozen` while paused. Entries are skipped until resume; at resume the
  peak restarts at that day's equity (LEAN resets its high-water mark too), so it does not re-fire at once.
- `max_name_exposure`: before the volume cap, qty = min(qty, floor((x × equity − stock value of the name − Σ open
  short-put strike × 100 × qty on it) / (Σ short-put strikes × 100))). Calls, covered calls and long legs don't count.
- `max_sector_exposure`: right after the name cap, the same formula with the stock value and open short-put notional
  summed over every underlying of the entry's sector (sleeve holdings, universe members, open positions): event
  "sector capped", detail `SYM (Sector): q -> n contracts (… held [member value, …] + unit/contract vs x of equity E)`.
  Sector map (`data.sectors()`, loaded once per run, in `data_quality.sectors` with `sector_sources`): `yahoo` =
  `lake.security_master.sector`; else `sic NNNN` = the issuer CIK's latest `silver.sec_entities.sic` through
  `data.SIC_SECTORS` (coarse ranges; 7370–7379 → Technology, so GOOGL/META would land there, not in Communication
  Services); else `none` → its own sector `Unknown:<SYM>` (ETFs like SPY, names with no CIK).
  **As of the entry session** (`data.sector_history()` + `data.sector_as_of()`, every member looked up on the entry's
  date): dated evidence = each stored observation of the current value's scheme (Yahoo: `silver.profiles` rows; SIC:
  `silver.sec_entities` rows of the issuer CIK), valid from the day it was fetched (`retrieved_at`), never before.
  Before the first observation the current value is used and marked: source `yahoo: current (no history)` /
  `sic NNNN: current (no history)`; a dated hit reads `yahoo as of YYYY-MM-DD`. `data_quality.sectors` /
  `sector_sources` list every sector / source a symbol was looked up under in the run (joined by ` / ` and `; `); the
  journal's "sector capped" evidence carries `sector_source`, `sector_as_of`, `sector_evidence_date` and
  `member_sectors`.
  **What history the lake has (checked 2026-11-09): none usable.** `profiles` keeps one row per symbol (13,916, all
  retrieved 2026-11-07) and `sec_entities` one per CIK (992,106, all 2026-11-08): each load overwrites. SEC
  companyfacts has no SIC (`dei` holds only EntityCommonStockSharesOutstanding / EntityPublicFloat), `sec_filings`
  carries no SIC, and DuckLake snapshots expire within hours. So every backtest session (≤ 2026-11-06) falls back to
  the current value; the plumbing takes dated rows as soon as the ETL keeps them (an append-only profile / SIC
  history table would do it), and one scheme per symbol keeps a name from flipping between Yahoo and the SIC map.
- `trailing_stop_pct`: step 2c (after early assignment): P&L/share = credit − cost to close; best starts at 0, so it
  is also a stop loss at x × premium. Only on sessions where every leg has a bar. Not volume-capped.
- Stats only when on (`api.RISK_STAT_KEYS`): `margin_calls` (options-only; portfolio runs always carry it),
  `margin_call_closes` (non-default policy), `margin_warnings`, `margin_warning_days`, `dd_stops`, `dd_stop_closes`,
  `dd_paused_sessions`, `exposure_capped_entries`, `exposure_contracts_cut`, `sector_capped_entries`,
  `sector_contracts_cut`, `trailing_stops`.

**Code:** `optlab/engine.py`: `LIQUIDATION_ORDERS`, `DD_STOP_SCOPES`, `risk_problems()`, `margin_policy_on()`; in
`simulate()` the block before the daily loop (`rk` state, `risk_warn()`, `risk_margin_call()`, `risk_dd_stop()`,
`risk_name_cap()`, `risk_sector_cap()`, `risk_trailing()`) and their call sites: step 2c, step 3 (`if pol_on: … elif` today's check),
after `peak = max(peak, equity)`, the entry `why` chain and the sizing caps. `optlab/portfolio.py`
`Sleeve.liquidate_to()`. `webapp/api.py` `CHOICES`, `RISK_STAT_KEYS`, `risk_rules()`, `LIQUIDATION_TEXT`, the Margin
row of `portfolio_rules()`. `webapp/assistant.py` `OPTION_HELP`. `optlab/data.py` `sectors()`, `SIC_SECTORS`.

**Invariant:**
- Off: the margin block is today's code (`pol_on` False → the old branch), no stat keys added; all 48 pre-existing
  suite cases unchanged. `maint_rate` alone keeps today's liquidation code and only changes `rate_m`.
- After a liquidating call: requirement ≤ `liquidate_to` × equity, unless nothing is left to close.
- After a drawdown stop: 0 open options (and 0 stock with `all`); no "entry" event until "drawdown resume".
- Exposure: for every short-put entry, name stock + short-put notional (incl. it) ≤ x × equity at that close.
- Sector: for every short-put entry, Σ over the sector's names of stock value + short-put notional (incl. it) ≤
  `max_sector_exposure` × equity at that close; each "sector capped" event's n = floor((x × E − held) / unit).
- Attribution still sums (stop and policy sales are ordinary trades).

**Check:**
```bash
uv run python -m optlab.cli check -k risk -v
uv run python -m optlab.cli run checks/baselines/risk-tech5-maint35-lp.json --json | jq '.events[] | select(.type=="margin call" or .type=="margin warning")'
uv run python -m optlab.cli run checks/baselines/risk-tech5-xcap30-sec40.json --json | jq '.data_quality.sectors, .data_quality.sector_sources, [.events[] | select(.type=="sector capped")][:5]'
```

**Expected (snapshot 36439, 2026-11-09), `tech5_aligned`** (daily 15Δ 36–54 DTE puts on AAPL/MSFT/NVDA/GOOGL/META,
$500k cash, assigned and held, TP 70, bp 0.30 `weight`, max_open 5; off = 1,541,105.07):

| Variant | Final | Max DD | Sharpe | Margin calls | Notes |
|---|---|---|---|---|---|
| off | 1,541,105.07 | −48.9% | 1.087 | 0 | |
| (a) `maint_rate` 0.30 | 1,541,105.07 | −48.9% | 1.087 | 0 | identical: least headroom 22k (2025-04-08) |
| (b) + `least_profitable` | 1,541,105.07 | −48.9% | 1.087 | 0 | no call to order |
| `maint_rate` 0.35 | 1,448,744.32 | −49.0% | 1.076 | 1 (2025-04-08) | `largest_req` closes AAPL250417P225 × 8 (P&L −40,846), no stock sold |
| `risk-tech5-maint35-lp` (+ least_profitable, warn 0.05) | 1,492,200.69 | −48.9% | 1.082 | 1 | 9.1% of AAPL sold, no option closed; warning 2025-04-07 |
| (c) `risk-tech5-ddstop25` | 1,473,094.97 | −44.9% | 1.132 | 0 | stops 2025-04-03, 2026-03-27; 42 paused sessions |
| same, `dd_stop_scope: all` | 715,865.53 | −27.9% | 0.608 | 0 | sells $1.13M of stock at the April low |
| (d) `risk-tech5-xcap30` | 849,102.92 | −28.7% | 0.824 | 0 | 1,738 entries capped, 10,308 contracts cut, 7 assignments (`split_handling` stale; with the `roll` default since 2026-11-09: 1,008,622.08, −26.0%, 171 trades, 1,184 / 9,264 cut, 8 assignments, see §4i) |
| (e) `risk-tech5-xcap30-sec40` (+ sector 0.40) | 832,537.38 | −20.3% | 1.169 | 0 | name cap 1,966 / 10,298 cut; sector cap 1,308 entries / 7,581 contracts cut; 92 trades, 6 assignments |
| sector 0.40 alone | 905,146.05 | −24.5% | | 0 | 2,223 sector-capped entries, 18,202 contracts cut, 42 trades |

- Hand check, sector cap (e, 2024-06-10, NVDA): Technology holds AAPL stock 154,706 (800 shares assigned from
  AAPL240419P170 × 8, plus DRIP, at the 06-10 close) and MSFT240719P400 × 1 = 40,000 → held 194,706. Cap 0.40 ×
  538,296 = 215,318; room 20,612 / 10,600 (NVDA P106 × 100) = 1.94 → 15 (after the name cap) → 1 contract, 14 cut.
  The same session MSFT (2 after its name cap, 40,500/contract) → 0.
- Hand check, margin call (maint 0.35, 2025-04-08): stock 972,208, options requirement 133,040 (daily `margin`
  619,144 − 0.5 × stock) → R = 0.35 × 972,208 + 133,040 = 473,313 > E = 446,769. `least_profitable`: AAPL has the
  worst stock P&L; x = (473,313 − 446,769) / (0.35 − 0.0005) = $75,949 = the 9.1% of AAPL sold. At 0.30 the same day
  R = 424,702 < 446,769 (no call; the call threshold is maint ≈ 0.323).
- Hand check, drawdown stop (c, 2025-04-03): peak 874,379, equity before the stop 638,151.20 → DD 27.0% > 25%; the 5
  puts close for 29,434 (Σ exit cost × qty × 100) + 294.34 fees (1%): cash −460,232.84 → −489,961.18, equity
  638,151.20 → 637,856.86. Entries resume 2025-05-05 (21 sessions) with the peak reset to 639,976.
- Options-only (SPY default): `portfolio_dd_stop` 0.10 → 149,924.42, 22 trades (stop 2025-04-04 at 17.6% DD);
  `dd_resume` 0.05 → never resumes (all cash: the drawdown can't recover), 127,191.17, 5 trades; `trailing_stop_pct`
  1.0 → 160,841.39, 24 trades, 8 trailing stops.

**Why Optlab at 30% shows no calls where slbt had 5 (2025-03-10, 03-13, 04-03, 04-04, 04-08):** not the maintenance
rate. slbt (`slbt/wheel.py`) runs much more leverage on the same rules. Its put requirement is 400–450k in early
March 2025 against Optlab's 147–200k, with stock 900k and a 102k loan against Optlab's 813k and +7k cash:
- slbt sizes each name on 0.30 × equity / 5. Optlab sizes on the margin excess: 0.30 × weight × (equity − 50% of the
  stock) (§4e). Once stock is assigned, that is about half the contracts.
- slbt checks maintenance after the day's entries; Optlab checks before them and caps entries at `max_bp_util`
  room (initial 50%).
- slbt never closes options in a call, sells stock 10% past compliance (`maint_overshoot` 1.10 ≈ `liquidate_to`
  0.91), uses 3% slippage + $0.65, and holds one put per name.

The paths diverge from the first assignments. Optlab's tightest day at 30% is 2025-04-08, with 4.9% headroom.
`maint_rate` 0.35 gives one call there; slbt's March calls have no Optlab counterpart, because Optlab never carried
that requirement.

**Failure signatures → cause:**
- A pre-existing case moved → a risk branch ran off-path: `pol_on`, `warn_on`, `dd_on`, `xcap_on`, `scap_on` and `trail_on`
  must all be False at the defaults, and `rate_m` may change only with `maint_rate` set.
- A call still leaves requirement > target → `short()` must recompute stock maintenance from the sleeve after each
  sale. `cover_credit()` changes as covered calls close.
- The drawdown stop fires every day after resume → the peak was not reset at resume.
- Stock bought back while paused with `all` → `Sleeve.frozen` was not set, or was restored early.
- `exposure capped` on a covered call or a call spread → the unit must count short puts only.
- Two unrelated names capped together as one sector → an unknown sector was shared: every unmapped name must be
  `Unknown:<SYM>`. A sector looks wrong → read `data_quality.sector_sources` (`sic NNNN` is the coarse fallback).
## 4i. Splits and American pricing

**Purpose:** close two more LEAN gaps: an option held over a stock split goes stale (gap 7; §9 "Covered calls across
a split"), and IV/delta come from a European model on American contracts (gap 10; LEAN's default is BinomialCRR).
`split_handling` defaults to `roll` since 2026-11-09 (see "Default changed to roll" below); `pricing_model` stays
`bs`.

**Config (`engine.Config`):**
- `split_handling` `'roll'` (default since 2026-11-09) | `'stale'` (the old behaviour, still selectable for
  reproducing old runs). With `roll`, on the first session on or after a
  split's ex-date (step 0b, before marking) every leg of an open position becomes its successor from the gold table
  `lake.option_split_successors` (ETL `option_successors.py`, docs/ETL.md §7.7):
  - qty → qty × `qty_multiplier` (10 for NVDA's 10:1), strike → `new_strike`, `credit` and `entry_px` / qty_multiplier
    (P&L and premium totals unchanged), the old mark / qty_multiplier carried until the successor's first bar
    (counted stale like any missing bar), `pool_qty` × qty_multiplier.
  - Successor bars are read from the ex-date (`Store.paths`) and scaled by `contract_multiplier / 100` (100 for
    `relisted`, so unscaled). An adjusted root that delivers other than 100 shares gets `Leg.mult` = deliverable / 100
    and the per-share strike `contract_multiplier × new_strike / deliverable`: settlement, call-away and put
    assignment use `mult × intrinsic` and deliver `100 × mult` shares per contract; the early-assignment rule skips
    such a leg (assigned at expiry only) and Reg-T margin uses the per-share strike (approximate).
  - Method `'none'` (no successor traded within 45 days), a leg missing from the table, or legs that disagree on
    qty_multiplier → the whole position closes on that session at its last pre-split marks, `exit_reason`
    `'split: no successor'`, `exit_S` = the last pre-split close.
  - `'unadjusted'` rolls 1 → 1 into the same symbol (logged once: `rolled_at` keeps the ex-date per leg).
  - Event `'split roll'` for both; stats (only when on) `split_rolls`, `split_closes`.
  - The sleeve already scales the holding: `Sleeve.real_shares()` = value / raw close on split-adjusted prices, so
    158 NVDA shares become 1,582 on 2024-06-10 and `lots_free()` sees the rolled qty. Nothing to add.
- `pricing_model` `'bs'` (default) | `'binomial'`: IV and delta used by contract selection (`add_greeks` via
  `entry_chain`, memo key gains the model) and by `mark_missing='model'`. Binomial = `optlab/binomial.py`, a CRR
  American tree vectorized over contracts with numpy, `STEPS` = 150, early exercise at every node; dividends:
  - stocks/ETFs: **discrete**, projected on each session from `data.dividend_history()` (`lake.dividends_clean`):
    the last paid amount repeated every median gap of the last 4 ex-dates (`engine.projected_dividends`, no
    look-ahead), escrowed-dividend tree (S* = S − PV(dividends in the option's life)); q is set to 0;
  - index underlyings (SPX): continuous q as in BS (European contracts anyway).
  - IV: Newton from the BS IV (BS vega as slope, 8 steps), bisection on what doesn't converge; NaN when the close is
    at or below the American exercise value (such rows drop from the chain, like unsolvable BS rows). Marks for a
    missing bar: the leg's American IV, solved lazily from its last bar. Intraday multi-leg repricing, PM stress and
    the daily `Leg.iv` refresh stay Black-Scholes.

**Code:** `optlab/binomial.py`; `optlab/data.py` `split_successors()`, `dividend_history()` (end of file);
`optlab/engine.py` `SPLIT_HANDLING`, `PRICING_MODELS`, `Leg.mult`, `projected_dividends()`, `_div_rows()`,
`model_greeks()`, `model_price()`, `_divs_of()`, `add_greeks(pricing_model, divs)`; in `simulate()`: `roll_on`,
`roll_split()`, `am_mark()`, step 0b, the `* l.mult` terms in the expiry branch; `webapp/api.py` `CHOICES`.

**Invariant:**
- `stale` / `bs`: identical code path (every `mult` factor is 1.0, exact in floating point). `roll` changes only runs
  that hold an option over a split's ex-date (`split_rolls` / `split_closes` > 0; the stats now appear on every run).
- Roll conserves value: old qty × old mark = new qty × carried mark; (credit × qty) unchanged; the trade row shows the
  successor contract, the new qty and per-new-contract premium.
- Never read `old_contract`'s bars on or after the ex-date as the same position (the old symbol can be reused).
- Binomial with continuous q equals QuantLib `BinomialCRRVanillaEngine` (same steps) to 1e-4.

**Check:**
```bash
uv run python -m optlab.cli check -k split -k amer -v
uv run --with QuantLib python <script>   # cross-check: binomial.price_delta vs ql.BinomialCRRVanillaEngine(proc, 150)
```

**Expected (snapshot 36471, 2026-11-09):**

| Case | Final equity | Trades | Notes |
|---|---|---|---|
| `split-nvda-roll` | 153,868.39 | 1 | 1 roll: NVDA240719P00880000 × 1 → NVDA240719P00088000 × 10; `stale`: 153,583.57 |
| `split-nvda-cc-roll` | 181,244.52 | 1 | K1080 call × 1 → K108 × 10, called away 1,000 sh at 108; `stale`: 193,487.67 (expired "worthless" at S 117.93, 14 more calls sold on lots it thought free) |
| `amer-spy-put` (default run, binomial) | 162,310.81 | 23 | max DD −0.1948; 8 of 24 picks one strike away (bs 162,277.38, −0.1971) |

- Default run under binomial: the 8 changed picks all span a SPY ex-date (Dec/Mar/Jun/Sep monthlies) and move one
  strike lower (e.g. 2024-11-18 577P → 576P); unchanged picks' |Δ| differ by ≤ 0.0008. Binomial on continuous q
  (no discrete dividends) changes 5 picks → 162,206.63. Weekly entries, any expiry, `mark_missing` model:
  179,926.69 / 99 (bs) vs 168,875.58 / 98 (binomial).
- Timing (warm connection, cold Store memo): default run 1.08 s → 2.45 s (3,380 chain rows, ~1.4 s of tree IV);
  with the chain memoized both 0.5 s. Weekly entries: 1.1 s → 6.9 s. The tree: 5,000 contracts, 150 steps → one
  price pass 0.28 s, IV 1.1 s (100 steps: 0.12 / 0.55 s).
- QuantLib 1.x cross-check: continuous q matches `BinomialCRRVanillaEngine` to 4 decimals in price and delta (ATM put
  2.1110/−0.4693, ITM call q 3% 20.0819/+0.9975, OTM put 0.0377/−0.0054). Discrete dividends vs QuantLib's FD engine
  with a `DividendVector`: 20.1073 vs 20.1095 (deep ITM call, $2 in 10 days), 21.8330 vs 21.8329 (ITM put), 2.7315
  vs 2.7572 (ATM call, $1 in 20 days; escrowed model vs spot-jump model).
- Delta, binomial − BS, on chains the session before an ex-date (SPY 2025-12-18, $1.83 projected next session;
  XOM 2025-11-13, $0.99): deep-ITM puts −0.945 → −0.990 (early exercise pins them to −1); ATM puts −0.44 → −0.52 and
  ATM calls +0.42 → +0.38 (the dividend lowers the forward that BS spreads over a year as q); deep-ITM calls
  +0.934 → +0.915 (SPY) and +0.87 → +0.84 (XOM 15 DTE): their closes sit above S − K, so the American IV solves
  high; 69 SPY rows (deep ITM at/below exercise value) get no American IV. 18 days before the ex-date (SPY
  2025-12-01) the gaps shrink to ≤ 0.03. KO 21 DTE across an ex-date: deep-ITM put −0.866 → −0.919.
- Hand check (NVDA put, lake bars): entry 2024-05-20 close 38.45 (S 947.80) → credit 3,845; 2024-06-07 close 2.92
  (options value −292); 2024-06-10 successor NVDA240719P00088000 close 0.22 × 10 → −220; exit 2024-07-18 at 0.01:
  P&L 3,845 − 10 − 38.45 − 0.10 fees = 3,796.45 (stale: exits at 2.92 → 3,511.63; the $284.82 gap is the whole
  difference in final equity).

**Failure signatures → cause:**
- A pre-existing case moved → a `mult` term is not 1.0, or step 0b ran with `split_handling` stale (`roll_on`).
- A rolled position marks 10× too high/low → bars of the successor not loaded (`(new_contract, d)` missing from
  `bars`) or scaled twice; or `credit`/`entry_px` not divided by qty_multiplier.
- The same roll logged every day → `rolled_at` lost (an `'unadjusted'` successor is the same symbol).
- Calls "expired worthless" with S far above the pre-split strike, or a short put assigned at the old strike against
  the post-split close (NVDA240719P00980000: 100 sh at 980 vs 117.93) → `split_handling` is `stale`.

### Default changed to roll (2026-11-09, deliberate behaviour change)

`stale` was the default and settled an option held over a split against the post-split close at the OLD strike: in
`risk-tech5-xcap30` the short NVDA240719P00980000 (opened before the 2024-06-10 10:1 split) was assigned 100 shares at
980 on 2024-07-19 against a raw close of 117.93, a fictitious ~$86k loss per contract that also shrank every later
position (the name cap sized on the crippled equity). `roll` turns it into 10 × NVDA240719P00098000, which expired
out of the money. A case moved only if it held an NVDA option over 2024-06-10 (each shows exactly one "split roll"
event; every other case, including `risk-tech5-xcap30-sec40`, holds none and is unchanged). The suite was 62/62 on
`stale` immediately before; the 12 moved expects were updated with the old value in each case description:

| Case | Option rolled on 2024-06-10 | Final: stale → roll | Other expects that moved |
|---|---|---|---|
| `risk-tech5-xcap30` | P980 × 1 → P98 × 10 | 849,102.92 → 1,008,622.08 | trades 150 → 171, max DD −0.2869 → −0.2597, capped 1,738 → 1,184, cut 10,308 → 9,264, assignments 7 → 8 |
| `univ-top3-put-split` | P980 × 2 → P98 × 20 | 1,060,598.40 → 1,398,358.50 | trades 65 → 156, max DD −0.6426 → −0.4862 |
| `defaults-six-1m` | C1360 × 2 → C136 × 20 | 1,679,860.88 → 1,675,992.07 | |
| `six-1m-rebuy` | C1360 × 2 → C136 × 20 | 1,679,860.88 → 1,675,992.07 | contracts 2,714 → 2,688 (NVDA 809 → 791, AAPL 447 → 446, GOOGL 527 → 528, AMZN 521 → 513), rebuys full 27 → 26, max loan 2,746.90 → 2,738.82 |
| `six-1m-rebuy-margin` | C1360 × 2 → C136 × 20 | 1,663,007.11 → 1,660,719.16 | trades 309 → 308, contracts 2,596 → 2,578 |
| `six-1m-monthly-reb-rebuy` | C1360 × 1 → C136 × 10 | 1,642,085.50 → 1,640,914.89 | |
| `six-1m-monthly-reb-rebuy-margin` | C1360 × 2 → C136 × 20 | 1,676,491.95 → 1,674,503.72 | |
| `six-1m-monthly-entries-reenter` | C1360 × 2 → C136 × 20 | 1,813,530.98 → 1,810,679.29 | contracts 1,647 → 1,628 |
| `owner8-lots-off-rebuy` | C1040 × 6 → C104 × 60 | 7,737,532.75 → 7,612,744.69 | contracts 4,840 → 4,766, uncovered days 196 → 201 |
| `owner8-lots-off-rebuy-margin` | C1040 × 6 → C104 × 60 | 7,655,053.87 → 7,552,399.93 | contracts 4,645 → 4,584, options P&L 737,019 → 729,242.36 |
| `owner8-lots-on-rebuy` | C1040 × 10 → C104 × 100 | 7,816,594.98 → 7,603,077.38 | contracts 5,281 → 5,172 |
| `owner8-lots-on-rebuy-margin` | C1040 × 10 → C104 × 100 | 7,839,480.68 → 7,625,473.65 | contracts 5,153 → 5,034, lot top-ups $884,785 → $932,199.48 |

The covered-call cases lose money with `roll`: under `stale` the pre-split call (K1040 / K1360) "expired worthless"
against S ≈ 120 and the engine sold more calls on lots it believed free; rolled, the K104 / K136 calls are real and
cost their buy-back or call-away (as `split-nvda-cc-roll` shows). The short-put cases gain: the P98 expired worthless
instead of a 980-strike assignment. Earlier tables in §4d, §4h and §4k that quote these cases are `stale` snapshots.
Explicit `"split_handling": "stale"` in a config (`amer-spy-put`, `struct-ratio-spy`) keeps the old path.
- `amer-spy-put` moved alone → the dividend projection (`projected_dividends`) or `binomial.STEPS` changed; with
  `bs` unchanged, check `dividends_clean` for SPY.
- Binomial runs slow → the chain grew (daily/weekly entries); IV time is ~4 tree passes over the rows.
## 4j. Collars and calendars

**Purpose:** structures beyond the 11 fixed ones (gap 6 of the LEAN comparison): `Collar` (covered call + protective
put, portfolio overlay), `Calendar spread` (short near / long far, same strike; options-only or overlay) and
`Jade lizard` (short put + call credit spread), `Put ratio spread` (1 long put, N short lower puts), `Call ratio
spread` and the `Long box spread` / `Short box spread` (lend / borrow at the box rate; below). All in a new module,
registered into the engine's tables.

**Config (`engine.Config`, inert for every other structure):** `collar_put_mode` (`delta` | `zero_cost`),
`collar_put_exercise` (`cash` | `sell_shares`), `calendar_kind` (`put` | `call`), `calendar_strike` (`atm` |
`delta`), `far_dte` (60). Field notes: `webapp/API.md` Config table.

**Code:** `optlab/structures_ext.py` (legs, `register()` into `STRUCTURES`/`COVERED`, `problems()`, the calendar's
far chain `prepare()`/`far_rows()`, `pick_leg()`, `near_expiry_cost()`, `floor_intrinsic()`, `calendar_bounds()`,
`split_factor()`, `tp_basis()`). Hooks in `optlab/engine.py` (search `stx.`): `structure_legs()` (calendar kind) in
`problems()`/`entry_chain()`/`select()`; `select()` hands owned legs to `stx.pick_leg()`; `Leg.xdays` (far leg's extra
days) in `T_of()`, `_model_cost()` and the preview payoff; `cost_bounds()`; step 1 floors calendar marks; step 2 the
calendar near-expiry close, the collar split settlement and put exercise (before the put-hold branch), the collar TP
basis; `cover_entry()` moves only the call; `strike_ladder()`/`prefetch_reentries()` read calls only.
`portfolio.Sleeve.call_away(reason=)` books a put exercise as a sale at the put strike. `webapp/api.py`: `SELL`/`BUY`,
`DESC`, `CHOICES`, `COLLAR_STAT_KEYS`, `struct_selection()`. Frontend: Strikes step "Collar put" / "Calendar" groups.

**Invariant:**
- Every pre-existing suite case passes unchanged (`Leg.xdays` 0 and the hooks are no-ops for the old structures; the
  covered-call path sees one-leg rows exactly as before).
- Collar = covered call for the call leg: same lots, `cc_*` stats, call-away above the call strike. The put adds its
  debit to cash at entry and no requirement; at expiry, raw close < put strike → `cash`: intrinsic paid, shares kept;
  `sell_shares`: covered units sell 100 shares each at the put strike, option exit cost 0, equity continuous (as a
  call-away).
- Calendar: entry debit = near close − far close; requirement = debit × 100 × qty; at the near expiry, exit cost =
  near intrinsic − far mark; P&L = (credit − cost) × 100 × qty − fees on both fills. Cost-to-close never > 0.

**Check:**
```bash
uv run python -m optlab.cli check -k struct -v
```
Hand check: `lake.option_bars_clean` closes of the picked contracts on the entry and exit sessions, `lake.prices`
close on the exit (see the case descriptions).

**Expected (snapshot 36548, 2026-11-09):**

| Case | Final equity | Max DD | Sharpe | Trades | Notes |
|---|---|---|---|---|---|
| `struct-calendar-spy`: SPY ATM put calendar 30/60 monthly, bp 0.10, $150k | 274,425.51 | −31.28% | 0.809 | 32 | Trade 1 P497 Mar15/Apr19 2024: 6.41/9.25 → 2.84 debit × 52, out at 0 / 3.19: +839.80 (= 0.35 × 5,200 − 814.32 − 165.88 fees) |
| `struct-collar-aapl`: AAPL $200k, 15Δ call / 10Δ put ~45 DTE, sell_shares, rebuy | 348,665.45 | −17.02% | 1.153 | 18 | 2025-02-24 C270/P215 Apr17 at 1.50/1.14 → 0.36 × 9 (+300.24); 2025-04-17 close 196.98: 900 sh sold at 215 (+$193,500, $16,218 over the close), rebuy 2025-04-21 |
| Tech 5 × 20%, $500k, 15Δ call 45 DTE TP 70 (run e26a): covered call | 910,294.06 | −23.94% | 1.094 | 124 | |
| same, Collar 10Δ put (cash or sell_shares: no put ended ITM) | 865,501.95 | −23.21% | 1.029 | 121 | includes −23,252 NVDA collar over the 2024-06-10 split (the covered call books that call as expired worthless) |
| same, Collar zero_cost | 884,187.82 | −23.13% | 1.062 | 125 | |

**Known limits:**
- Calendar marks: daily closes of two legs are asynchronous; thin deep-ITM bars in a crash can put a leg below
  intrinsic or the near above the far. Marks are floored at intrinsic and the cost-to-close clamped to ≤ 0 (a later
  American option is worth at least an earlier one), so the equity curve is still noisier than the realized P&L.
- No rolling of the near leg (closes at its expiry).
- Collar TP/SL on the call's premium: with a gaining put the collar closes early and the shares stay unhedged until
  the next entry date; with `take_profit_pct` null the collar holds to expiry.
- A collar across a split settles at intrinsic vs close × split factor (`split_factor()`); covered calls do not (§9).

**Failure signatures → cause:**
- An old baseline moved after a ratio change → a per-contract count stopped being `|side|` × the old value: fees,
  slippage, impact and the volume caps must reduce to the one-contract formula when every |side| is 1
  (`stx.leg_n()`, `stx.n_contracts()`, `vol_cap()`).
- An old baseline moved → a hook ran for an old structure: `stx.hooks_select()`, `stx.calendar_bounds()`,
  `stx.is_calendar()` and `stx.collar_put()` must be None/False for them; `cover_entry()` must keep `rows.assign` for
  one-leg rows.
- `UnboundLocalError: ext` → the module alias collided with `simulate()`'s local `ext` (extrinsic value): it is `stx`.
- Calendar equity swings of ±50% in a day → `floor_intrinsic()` or `calendar_bounds()` not applied.
- Calendar skipped "no far P expiry…" → no expiry in [far_dte − 20, far_dte + 30] ≥ 7 days after the near one
  (with `monthly_only`, only monthlies).
- A collar put exercised on a split → `split_factor()` returned 1 (no `close_tr` on that session).
### Put ratio spread (`Put ratio spread`, `Config.ratio_shorts`)

Long 1 put at `put_delta`, short `ratio_shorts` (2-5, default 2) puts at the wing strike, same expiry. The ratio is
the short leg's `Leg.side` (−N; `stx.structure_legs()` sets it from `ratio_shorts`), so every `−side × price` sum
(credit, marks, expiry settlement, `_model_cost`, PM `_stress`, preview payoff, `max_loss_at_expiry`) carries it.
Per-contract counts use |side|: `close()`/entry gross for `fee_pct` and slippage, `commission` × `stx.n_contracts()`,
`impact()` (qty × n per leg), `vol_cap()` for entry / exit / roll volume caps, `max_name_exposure` notional,
`report.capacity()` (count parsed from the ledger's `-2P547` label). `cost_bounds` = [−width, +∞).

**Invariant:**
- Reg-T per unit = 100 × max(long − short, 0) (the put spread, a debit spread) + (N − 1) × 100 × (short + max(0.20 S
  − OTM, 0.10 K)); `cash`: (N − 1) × 100 × K instead; `pm`: `_stress` over all legs with side −N.
- Expiry cost per share = −max(K_long − S, 0) + N × max(K_short − S, 0); P&L = (credit − cost) × 100 × qty − fees.
- Fees per fill = `fee_pct` × (long + N × short) × 100 × qty + `commission` × (1 + N) × qty.
- Not rollable (`roll_problems`: no short main leg); early assignment skips it (multi-leg); no new stats.

**Check:** `uv run python -m optlab.cli check -k struct-ratio -v`; hand check against `lake.option_bars_clean`
closes (`session_date`) and the raw `lake.prices` close as in the case description.

| Case | Final equity | Max DD | Sharpe | Trades | Notes |
|---|---|---|---|---|---|
| `struct-ratio-spy`: SPY 1x2, long 30Δ / short 2 × 15Δ (wing_mode delta), monthly ~30 DTE, held to expiry, bp 0.30, $150k | 162,276.47 | −10.81% | 0.350 | 32 | Trade 14 2025-03-24 +P563 / −2P547 Apr17 at 4.99 / 2.20 → 0.59 debit × 5; Reg-T 9,272.60/unit = 279 + (220 + 8,773.60); 2025-04-17 close 526.41: cost −36.59 + 2 × 20.59 = 4.59, P&L −2,636.95 (46.95 entry fees) |

**Known limits:** a 2% `risk_pct` or a `cash` account usually sizes 0 units (max loss at S = 0 is ~(2 K_short −
K_long) × 100, and the extra short is cash-secured).

### Call ratio spread (`Call ratio spread`, `Config.ratio_shorts`)

The mirror image: long 1 call at `call_delta`, short `ratio_shorts` calls further OTM (higher strike) at the wing
strike (`wing_mode` delta → |Δ| nearest `wing_delta`; width → `wing_width` above), same expiry. Same `Leg.side` / |side|
machinery as the put ratio (`stx.RATIOS`), so fees, slippage, impact, volume caps and the ledger label (`-2C553`)
need no new code.

**Invariant:**
- Reg-T per unit = 100 × max(long − short, 0) (the call spread, a debit spread) + (N − 1) × 100 × (short + max(0.20 S
  − OTM, 0.10 S)), OTM = K_short − S; `pm`: `_stress` over all legs with side −N.
- `cash`: refused by `stx.problems()` ("A cash account cannot hold a Call ratio spread: its extra short calls are
  naked…"); no cash amount secures an unlimited loss (`ratio_naked()` would return ∞).
- `cost_bounds` = [−width, +∞); `max_loss_at_expiry` = None (risk_pct sizing falls back to the PM stress) and the
  preview's max loss = ∞ whenever short calls outnumber long calls.
- Expiry cost per share = −max(S − K_long, 0) + N × max(S − K_short, 0); P&L = (credit − cost) × 100 × qty − fees.
- Not rollable; early assignment skips it (multi-leg); `max_name_exposure` / sector caps ignore it (short puts only).

**Check:** `uv run python -m optlab.cli check -k struct-call-ratio -v`.

| Case | Final equity | Max DD | Sharpe | Trades | Notes |
|---|---|---|---|---|---|
| `struct-call-ratio-spy`: SPY 1x2, long 30Δ call / short 2 × 15Δ calls (wing_mode delta), monthly ~30 DTE, held to expiry, bp 0.30, $150k, reg_t | 133,098.34 | −15.16% | −0.594 | 32 | Trade 15 below |

Hand check (trade 15, `lake.option_bars_clean` closes, `lake.prices` raw close): 2025-04-21 S 513.88, +C537 at 6.83 /
−2 × C553 at 2.48 (May 16 2025) → net −6.83 + 2 × 2.48 = −1.87 (debit) × 6 units. Reg-T per unit: debit 100 × (6.83 −
2.48) = 435 + naked 100 × (2.48 + max(0.20 × 513.88 − 39.12, 51.39)) = 6,613.60 → 7,048.60; × 6 = 42,291.60 (the
trade's `margin_at_entry`). Fees 0.01 × (6.83 + 2 × 2.48) × 100 × 6 = 70.74 (settlement charges none). 2025-05-16 close
594.20 (bars 57.01 / 41.12, intrinsic 57.20 / 41.20 used): cost = −57.20 + 2 × 41.20 = 25.20; P&L = (−1.87 − 25.20) ×
600 − 70.74 = −16,312.74: the rally through the short strike is the naked extra call. Of 32 trades 21 expire below
the long strike (lose the debit + fees), 8 finish in the profit zone, 3 above the upper breakeven (2025-05, 2026-04,
2024-05: the 2025-05 one is most of the drawdown).

**Failure signatures:** a cash run that sizes 0 or ∞ silently → `stx.problems()` lost the cash check; a put-ratio
baseline moved → `stx.RATIOS` / `max_loss_at_expiry` changed the put path (puts must stay bounded at S = 0).

### Box spreads (`Long box spread`, `Short box spread`; `Config.wing_width` = the box width)

A bull call spread K1/K2 plus a bear put spread K2/K1 on one expiry: worth exactly K2 − K1 at expiry whatever the
close, so the long box lends (pay about width × discount, receive the width) and the short box borrows. Long legs:
+C K1 (`main`), −C K2 (`wing`), +P K2 (`main`), −P K1 (`wing`) (select()'s convention: a call's wing above its main,
a put's below); short: every side flipped. Meant for SPX (European, cash-settled).

**Code:** `optlab/structures_ext.py`: `LONG_BOX` / `SHORT_BOX` / `BOXES` in `LEGS`; `problems()`; `hooks_select()` /
`owns()` (the module picks all four legs); `prepare()` (the memoized entry chain per session); `box_pick()` (the
strikes); `box_of()` (recognizes a box from its legs: four legs, two strikes, one contract each, C K1 and P K2 on
one side); `box_margin()` (called first in `engine.margin_unit`, every margin model); `box_bounds()` (called in
`engine.cost_bounds`); `american_note()` (the early-assignment caveat). `engine.simulate`'s `max_abs_delta_miss` is
null for boxes. Caveat surfaces: `webapp/api.py` `rules_table()` row "Assignment risk", `configio.resolve()` warning,
`portfolio.warnings_for()`. UI: `fieldmeta.py` (`STRUCTURE_HELP`, `NOT_BOX` on the delta / wing-mode / roll fields,
`wing_width` `variants` → "Box width" 5-250 pts, section "Box pricing"), `PayoffIcon` `box` (a flat line),
`stepSummary` ("100-pt box · T+0bp (modeled)").
Pricing: `stx.box_rate()`, `stx.box_model()`, `stx.pricing_note()`; in `engine.simulate`: `box_price()` (step 4 entry
fills, step 1 marks), `box_ref()` (journal refs of modeled fills), `Position.box_r` / `box_rt`, `Leg.model`, the
trades' `box_pricing` / `r_box` / `r_treasury` / `box_rate_spread_bps`, `data_quality.box_pricing*`;
`engine.preview()` (modeled legs, `pricing_note`, `r_box`); `intraday.make()` returns None for a rate-priced box.
Labels: `rules_table()` row "Box pricing", `webapp/anatomy.py` `pricing_note` (Anatomy banner), the preview callout
(`Preview.tsx`). Cost preset: `stx.BOX_COSTS` → `/api/meta` `box_costs` → `StructurePicker` (overrides.tsx); CLI
preset "SPX long box 100 pts at the Treasury rate" (`webapp/api.py` `PRESETS`).

**Pricing (`Config.box_pricing`, default `rate`; `box_rate_spread_bps`, default 0):** a box is a rate instrument and
the lake's daily closes can't price one (see "closes mode" below), so by default every fill and mark is modeled:
r_box = the Treasury rate the engine already uses at the box's days to expiry (`r_at`: the curve, linear in days over
the 30/61/91/… tenors, or the 1M bill with `rate_match` `short`) + the spread, one rate for both sides. Each leg is
Black-Scholes at r_box with the engine's S and q and its strike's IV (`box_model()`: a strike's call and put share one
IV, the mean of their own IVs solved from the closes; 0.20 when neither solves), so put-call parity per strike makes
the four legs sum to width × e^(−r_box·T) whatever S, q or the IVs (each leg at its own IV would break parity when a
strike's call and put IVs differ). The closes only feed the IVs (per-leg display, greeks). Settlement
stays intrinsic (exactly the width). `fill_resolution` `minute` has no effect on a rate-priced box (fills at the
close; the rules row says so). `closes` = the legs' bar closes, as for any structure.

**Costs:** picking a box in the builder (from any other structure) sets `commission` 0.65, `fee_pct` 0,
`slippage_pct` 0 (`meta.box_costs`); edits afterwards stay. The default 1% `fee_pct` of the four legs' premium (~700
points) would cost ~7 points per box against ~0.6 points of interest.

**Strikes (`box_pick()`):** among the strikes one option root lists for both calls and puts on the expiry select()
picked (rows that passed `min_volume`, close > 0 and a solvable IV; a contract with two bars that session keeps the
regular one, the last by `bar_date`, as `Store.paths()` does), K1 = nearest S − `wing_width` / 2 (lower on a tie),
K2 = the one above K1 nearest K1 + `wing_width`. On a monthly date SPX (AM-settled) and SPXW (PM-settled) both list
the expiry; all four legs come from one root (the one whose K1, K2 land nearest those targets, then the larger summed
volume): an AM- and a PM-settled leg would not net to the width. K2 − K1 can differ from `wing_width` when strikes
are sparse (2026-10-19: K1 7640, nearest common strike to 7740 is 7750, width 110).

**Invariant:**
- Expiry: the generic multi-leg settlement (intrinsic per leg against the raw close, `exit_reason` "expired
  (intrinsic)") gives cost −width (long) / +width (short) for any close; no fees, no shares (`put_assigned` and
  `called_away` only act on Short put / covered structures). P&L = (width − debit) × 100 × qty − entry fees (long),
  (credit − width) × 100 × qty − entry fees (short).
- Requirement per unit, every `margin_model`: long = 100 × max(C K1 − C K2 + P K2 − P K1 at the marks, 0) (a debit,
  paid in full; the unclamped marks, like the debit-spread branch); short = 100 × width. Not modeled: Cboe's 50% relief
  for European long boxes, and portfolio-margin risk relief (a stress test sees almost no risk in a box, so short-box
  sizing would explode). The iron-condor branch ("only one side can finish in the money") must never see a box: both
  sides always finish in the money.
- `cost_bounds`: long [−width, 0], short [0, width]. `max_loss_at_expiry` (no hook): max(debit − width, 0) × 100
  (long), max(width − credit, 0) × 100 (short). Preview: flat payoff, no breakevens.
- `problems()`: `wing_width` > 0, `roll_on` null, no `risk_pct` sizing for a long box (its max loss is 0, so it would
  size 0). TP / SL / trailing stop measure against the entry debit / credit (~width), so they rarely trigger.
- Early assignment: the engine's rule skips multi-leg positions. On a non-index ticker (American options) the short
  legs could be assigned early (deep ITM put, call before an ex-date); not modeled, the caveat is shown instead.
- Every pre-existing case passes unchanged (`box_of()` is None for every other structure's legs; the new Config
  fields are inert elsewhere).
- `rate`: at entry, on every mark day and at every fill before expiry, the box's value per share (Σ side × leg price) =
  width × e^(−r_box·T) with that session's r_box and T (to ~1e-12); entry debit (long) / credit (short) = that value;
  continuous annualized return ln(width / debit) × 365 / DTE = r_box exactly; held to expiry P&L = (width − debit) ×
  100 × qty − commissions (long), (credit − width) × 100 × qty − commissions (short). No mark is ever clamped.
- Every modeled fill row in the journal reads "modeled, not the market close: Black-Scholes at r_box …" with source
  table `model:box_rate` and its inputs (S, T, r_box, r_treasury, spread_bps, q, iv, bar_close); the account marks
  carry `how` `box_rate`, r = r_box and the strike IV, so the Exposure tab re-solves the same IV.

**Check:** `uv run python -m optlab.cli check -k struct-box -v`. Hand check, rate (trade 2 of `struct-box-spx-long`,
journal `pid` 2): 2026-04-20 S 7109.14, +C7050 / −C7150 / +P7150 / −P7050 Jun 18 2026 (59 DTE), r_box 3.7181% (the
curve between 2M 61d and 1M 30d; spread 0) → 100 × e^(−0.037181 × 59/365) = 99.4008 debit; legs 232.8758 / 171.4163 /
181.3937 / 143.4524 (IV 16.33% at 7050, 15.48% at 7150; closes 235.85 / 173.41 / 179.40 / 140.48); 30 units; cash
−298,202.40, commission 0.65 × 4 × 30 = 78.00; 2026-06-18 settled at 100 → +300,000.00; P&L +1,719.60 = (100 −
99.4008) × 3,000 − 78 (`trades[].pnl`, the journal rows of the position, residual < 1e-9).

| Case | Final equity | Max DD | Sharpe | Trades | Notes |
|---|---|---|---|---|---|
| `struct-box-spx-long`: SPX, 100-pt width, monthly, expiry nearest 45 DTE in [30, 60], held to expiry, bp 0.30, $1M, $0.65/contract/leg, fee_pct 0, `box_pricing` rate, spread 0 (snapshot 51020) | 1,011,299.14 | −0.0078% | 16.582 | 8 | lends at the bill rate: +1.13% over 2026-02-02 → 11-20; the drawdown is the entry commissions; 2026-02-23 skipped (no Apr 17 SPX bars in February sessions) |
| `struct-box-spx-short`: the same, short | 987,833.89 | −1.22% | −18.354 | 8 | borrows at the same rates; requirement 100 × width, 26-30 units |
| `struct-box-spx-long-closes`: the long case with `box_pricing` closes | 1,165,222.20 | −55.39% | 0.772 | 8 | mechanical regression of the closes path (the numbers below) |

Rate-mode verification (`struct-box-spx-long`; Treasury read independently from `lake.rates_daily`, linear in days
over 1M 30 / 2M 61 / 3M 91; simple = (width / debit − 1) × 365 / DTE before fees, continuous = ln(width / debit) ×
365 / DTE; the short case mirrors it with credit = debit and P&L = (credit − width) × 100 × qty − fees):

| Entry | DTE | K1 / K2 | Debit | Treasury | Simple | Continuous | Qty | Fees | P&L |
|---|---|---|---|---|---|---|---|---|---|
| 2026-03-23 | 53 | 6525 / 6625 | 99.4609 | 3.7226% | 3.7327% | 3.7226% | 30 | 78.00 | 1,539.24 |
| 2026-04-20 | 59 | 7050 / 7150 | 99.4008 | 3.7181% | 3.7293% | 3.7181% | 30 | 78.00 | 1,719.60 |
| 2026-05-18 | 31 | 7350 / 7450 | 99.6871 | 3.6897% | 3.6955% | 3.6897% | 30 | 78.00 | 860.64 |
| 2026-06-22 | 60 | 7400 / 7500 | 99.3828 | 3.7665% | 3.7781% | 3.7665% | 30 | 78.00 | 1,773.69 |
| 2026-07-20 | 32 | 7400 / 7500 | 99.6739 | 3.7258% | 3.7319% | 3.7258% | 30 | 78.00 | 900.34 |
| 2026-08-24 | 53 | 7600 / 7700 | 99.4501 | 3.7974% | 3.8079% | 3.7974% | 30 | 78.00 | 1,571.67 |
| 2026-09-21 | 60 | 7725 / 7825 | 99.3290 | 4.0955% | 4.1093% | 4.0955% | 30 | 78.00 | 1,934.91 |
| 2026-10-19 | 32 | 7640 / 7750 | 109.6040 (width 110) | 4.1139% | 4.1213% | 4.1139% | 27 | 70.20 | 999.05 |

Max |debit − width × e^(−r_box T)| 1.45e-12; r_box = the lake's Treasury at the DTE exactly (spread 0); P&L =
formula to 0.00 and = the journal rows to 3e-10; the daily marks of 275 box-days equal width × e^(−r T) to 2.5e-12
(long and short); 0 clamped position-days.

**Known limit (closes mode): daily closes don't price a box.** A box is a rate: at 53 DTE, 1.5 points of annual rate is 0.22
points of a 100-point box. The four legs' daily closes are last trades hours apart (2026-03-23: C6525 at 12:29,
C6625 at 14:04, P6625 at 15:53, P6525 at 15:55 ET, SPX range 6565-6652), so the entry debits are noise around the
width's present value. Implied rate = (width / debit − 1) × 365 / DTE against the 1M/2M/3M par yield at the DTE
(`lake.rates_daily`), `struct-box-spx-long-closes`:

| Entry | DTE | K1 / K2 | Debit | Implied | Treasury | Leg closes (C K1, C K2, P K1, P K2; trades that day) |
|---|---|---|---|---|---|---|
| 2026-03-23 | 53 | 6525 / 6625 | 83.63 | 134.8% | 3.72% | 264.02 (9), 212.20 (19), 171.59 (12), 203.40 (158) |
| 2026-04-20 | 59 | 7050 / 7150 | 101.36 | −8.3% | 3.72% | 235.85 (16), 173.41 (276), 140.48 (52), 179.40 (273) |
| 2026-05-18 | 31 | 7350 / 7450 | 109.62 | −103.3% | 3.69% | 174.98 (20), 111.78 (12), 103.11 (37), 149.53 (69) |
| 2026-06-22 | 60 | 7400 / 7500 | 85.79 | 100.8% | 3.77% | 258.99 (30), 192.50 (48), 148.00 (52), 167.30 (101) |
| 2026-07-20 | 32 | 7400 / 7500 | 100.18 | −2.1% | 3.73% | 175.60 (19), 115.50 (148), 97.55 (144), 137.63 (133) |
| 2026-08-24 | 53 | 7600 / 7700 | 100.88 | −6.0% | 3.80% | 212.95 (8), 147.13 (44), 119.90 (36), 154.96 (124) |
| 2026-09-21 | 60 | 7725 / 7825 | 79.77 | 154.3% | 4.10% | 202.30 (3), 162.86 (25), 130.57 (11), 170.90 (20) |
| 2026-10-19 | 32 | 7640 / 7750 | 106.87 (width 110) | 33.4% | 4.11% | 182.77 (37), 107.52 (19), 97.55 (7), 129.17 (41) |

None is within 1.5 points of the bill rate (median gap 63 points); the short case borrows at the same prices. The
marks have the same problem: 132 position-days are clamped to [0, width], and the −55% drawdown is a mark artifact
(2026-04-17: C6525 last traded 2026-04-14 at 475.71 while C6625 printed 528.29 after a rally, so the open box marked
at 0; it settled at 100 on 2026-05-15). Settlement is exact, so realized P&L = width − entry price: the run's
+16.5% is the entry noise, not interest. Tried, same picture: `mark_missing: "model"` (long 1,164,662.20, DD
−39.82%, 127 clamped days; short 880,576.00, −27.13%), and `fill_resolution: "minute"` (entries at the first trade
10:00-10:30 ET: 3 of 8 entries filled on minute bars, 5 fell back to the close with "no trade 10:00-10:30 ET"; minute
debits 98.62 / 100.62 / 93.50; still 0 of 8 within 1.5 points, median gap 21 points). A meaningful box rate needs
synchronous prices (NBBO quotes, or a box traded as one package); `lake.options_eod` has live snapshots only. Hence
`box_pricing` `rate` is the default; `closes` stays for comparison, labeled as noisy everywhere (rules, Anatomy,
preview).

**Failure signatures:**
- A box's P&L ≠ (width − debit) × 100 × qty − fees → its expiry left the generic multi-leg settlement (a covered /
  put-hold / calendar branch caught it), or a leg's `mult` ≠ 1.
- A short box's requirement ≈ width − credit, or a long box's ≈ one spread → `box_margin()` not reached:
  `box_of()` returned None (strikes not exactly two, a side not ±1, a missing kind).
- Every entry skipped "no strike listed for both calls and puts on …" → the entry chain lacks one kind at that
  expiry (`min_volume` too high for the in-the-money legs, or an IV that can't be solved drops them).
- A box with legs from SPX and SPXW → `box_pick()` stopped grouping by root (`contract.str[:-15]`).
- An old baseline moved → `box_of()` recognized another structure's legs (only a crossed iron condor, put strikes
  above the call strikes, is economically a box).
- Rate mode: a box value ≠ width × e^(−r_box T) on some day → a step re-marked the legs after `box_price()` (it must
  run last in step 1), or a strike's call and put got different IVs (`box_model()` shares one per strike).
- Rate mode: the debit ≠ width × e^(−r_box T) at entry → the minute entry fill ran (`intraday.make()` must return None
  for a rate-priced box) or `entry_px` wasn't set from the model mark in step 4.
- Rate mode: a journal fill row says "bar close" → `box_ref()` not used (j_close / entry refs check `Leg.model`).
- Rate mode: r_box ≠ the curve at the DTE → `r_at()` got a different T (it must be `T_of(pos, d)`, days / 365).

## 4k. Universe, capacity, random search

**Purpose:** close three gaps vs QuantConnect LEAN: a point-in-time universe instead of fixed holdings (LEAN's
universe selection), an estimated strategy capacity (LEAN's Estimated Strategy Capacity / Lowest Capacity Asset), and
random / successive-halving search for grids too big to run in full (LEAN's optimizer strategies).

### Universe (`PortfolioConfig.universe`, `optlab/universe.py`)

**Config:** `"portfolio": {"universe": {"screen": "top_market_cap" | "top_dollar_volume" | "optionable_liquid" |
"insider_clusters" | "momentum" | "low_volatility" | "magic_formula" | "piotroski" | "dogs_of_dow", "n": 10, "rebalance": "weekly" | "monthly" | "quarterly" | "yearly", "weighting": "equal" | "cap",
"exclude": [], "min_price": 5, "lookback": 63, "min_option_volume": 1000, "delisting_returns": true,
"hold_days": 90, "latency": "filing" | "quarterly_dataset", "base_n": 500, "min_fscore": 8}, ...}` (`hold_days` /
`latency`: insider_clusters only; `base_n`: the four fundamentals/price screens below; `min_fscore`: piotroski). Omitted keys take these defaults;
`null` (default) = fixed holdings. With a universe, `holdings` is ignored (write `[]`).

**How it works:**
- `schedule()`: the run's first session and the first session of each period reconstitute. Each screens on the
  PREVIOUS session's close (`signal_date`); the first one uses 2016-01-04's own close when the start is the lake's first
  priced session (one session of look-ahead, warned).
- Screens (`screen()`; all need raw close ≥ `min_price` and drop `exclude`; one symbol per issuer):
  - `top_market_cap`: `lake.valuation_daily.market_cap` (SEC shares on today's basis × close_adj = shares × raw close
    that day) through `valuations()`, the exclusions `export.py` uses (now imported from here: ETFs/funds, 20-F filers
    in the last 550 days, BRK.A/BRK.B/V, market cap > 5000 × 30-day dollar volume), plus ADRs by name (`ADR_NAME_RE`:
    10-K-filing ADRs such as ONC/BeOne price 13 ordinary shares per ADS: a $440B "cap" in 2021).
  - `fallback_caps()`: liquid names (≥ $20M/day) with no valuation_daily cap get the latest SEC count filed before the
    date (dei cover page, else us-gaap CommonStockSharesOutstanding, else the diluted weighted average) of the
    symbol's CIK or its earlier CIKs from the gold `lake.cik_lineage` (`lineage_ciks()`: primary, active chain of
    the symbol's current CIK; a predecessor's counts only for periods up to its `valid_to`). While that table is
    empty or missing, the hard-coded `PREDECESSOR_CIKS` (XOM → 0000034088, DIS → 0001001039, AVGO → Broadcom
    Pte/Avago, GOOGL/GOOG → Google Inc. 0001288776; no date limit); both give the same caps (2026-11-09 dry run),
    × the split factor at the FILING date (close / close_adj then, as
    `shares_outstanding.split_factor`; a 10-Q filed after a split restates its count) × close_adj. `cap_source` in
    the log names the fact used.
  - `top_dollar_volume`: mean raw close × volume over `lookback` sessions (`lake.prices`), funds dropped.
  - `optionable_liquid`: mean daily contracts over `lookback` sessions in `lake.option_volume_daily` (class equity,
    the gold sum of silver option_bars, from 2024-02-01), ≥ `min_option_volume`, ≥ 20 sessions with volume.
    Point in time: class equity includes delisted and acquired names (gold LOGIC_VERSION 4) and the screen ignores
    the gold `listed` flag (today's status), so a name is eligible on the dates it traded; it cannot be picked after
    its last trade, because each candidate needs a `lake.prices` bar with volume > 0 on the signal date (bronze keeps
    zero-volume placeholder bars after a delisting: 67 dead optionable tickers had them on 2026-12-08, and before the
    filter such a name could stay eligible for up to `lookback` sessions after its last trade) and 20+ sessions of
    option volume in the lookback. A ticker whose prices are filed under a newer symbol (SQ → XYZ) has no close and is never
    picked under the old one.
  - `insider_clusters` (`insider_events()`, `_screen_insider()`): an issuer qualifies on a filing date when 3+
    distinct officers/directors (`lake.insider_activity_roles.role`) filed open-market purchases (code P, acquired,
    not duplicate / future-dated, filed ≤ 30 days after the trade, < $500M) with filing dates in that day's trailing
    30-day window (`research/insider_clusters/build.sql` rules; the study used a name-based person proxy). Members on
    a signal date: clusters known on or before it and at most `hold_days` calendar days old, ranked by $ bought in the
    window, raw close ≥ `min_price`, ≥ $1M 20-session average dollar volume, funds dropped, one symbol per issuer.
    `latency`: `filing` = known on the SEC filing date; `quarterly_dataset` = known at the release of the SEC Form 345
    data set for the filing date's quarter, modelled as quarter end + `DATASET_LAG_DAYS` (10). Calibration: sec.gov
    Last-Modified of zips SEC never re-uploaded, read 2026-12-06: 2022q3 Oct 6, 2022q4 Jan 5, 2025q4 Jan 7, 2026q1
    Apr 7, 2026q2 Jul 9, 2026q3 Oct 7 (5-9 days); 2025q3 Nov 18 is the 2025 shutdown. The lake's own arrival times
    can't calibrate it (every quarter reloaded at once). One summary warning counts the periods with fewer than
    `n` names (an empty period holds cash); `rebalance: weekly` keeps the `filing` entry close to the filing. The lake's insider data
    ends at the latest data set (filings to 2026-09-30 on 2026-12-06), so under `filing` the book thins after it.
- Famous stock-picking rules (`FAMOUS`; one web-app preset each in `webapp/api.py` `P_PRESETS_FAMOUS_SCREENS`, all
  `rebalance: yearly`, start 2017-01-03). Candidates for the first four are the top `base_n` (500) by market cap with
  every `top_market_cap` rule (`_base()`); fundamentals come from `annual_facts()`: each issuer's latest original 10-K
  (10-K / 10-K405 / 10-KT, `fiscal_period` FY) filed strictly BEFORE the signal date and within 450 days, read from
  `lake.silver.financial_facts` (us-gaap), current fiscal year and, from the same filing's comparative columns, the
  prior one (as filed: no later restatement leaks in). Instants at the fiscal year ends; flows with 350-380-day
  durations.
  - `momentum` (Jegadeesh & Titman 1993, 12-1 as in Asness, Moskowitz & Pedersen 2013): `close_tr` at signal − 21
    sessions / signal − 252 sessions − 1; highest first. Its start price must be a lake session (2016-01-04 on): the
    2016-12-30 signal would need 2015-12-30, so the first usable signal is 2017-12-29 (the preset starts 2018-01-02;
    a run starting 2017 holds cash for its first year, with a warning).
  - `low_volatility` (Baker, Bradley & Wurgler 2011): annualised stdev of daily log total returns over the last 252
    sessions (≥ 200 observations); lowest first (`metric` = −vol). It is a single-stock sort, not MSCI's min-variance
    optimisation.
  - `magic_formula` (Greenblatt, The Little Book That Beats the Market, 2005; magicformulainvesting.com: hold 20-30,
    about a year): sector (security_master, Yahoo) Financial Services and Utilities out; EBIT = OperatingIncomeLoss,
    else pre-tax income + InterestExpense; EV = market cap + debt (LongTermDebt, else noncurrent + current portions) −
    cash; capital = max(current assets − current liabilities, 0) + net PP&E (PropertyPlantAndEquipmentNet, else the
    ASC 842 tag with finance-lease ROU assets); EV and capital must be > 0. Best sum of the two ranks (EBIT/EV,
    EBIT/capital) first. The book's excess-cash and short-term-debt adjustments to working capital are not separable in
    these tags.
  - `piotroski` (Piotroski 2000, JAR): book-to-market = StockholdersEquity / market cap; cheapest fifth of the base;
    nine signals (ROA > 0, CFO > 0, ΔROA > 0, CFO > NI, Δ long-term-debt / assets < 0 or zero both years, Δ current
    ratio > 0, diluted weighted shares not up, Δ gross margin > 0, Δ asset turnover > 0). ROA uses year-end assets both
    years (one 10-K has two balance sheets). A signal counts only when its tags are in the filing; names with < 7
    computable signals drop, the rest score round(9 × points / computable). Missing debt tags = no debt. Members:
    F ≥ `min_fscore`, then cheaper first.
  - `dogs_of_dow` (O'Higgins & Downes, Beating the Dow, 1991): Dow 30 members on the signal date from the committed
    spells file `optlab/reference/djia_components.csv` (source: Wikipedia "Historical components of the DJIA", citing
    S&P DJI announcements; read 2026-12-07; UTX/RTX, DD/DWDP/DOW mapping in its header); trailing 365-day ordinary cash
    dividends (`dividends_clean`, status applied, specials excluded), each on the signal date's share basis
    (× close_adj / close on its ex-date), over the signal close_adj; highest first.
  - Coverage (yearly signals 2016-12-30 … 2025-12-31, snapshot 68905, 2026-12-07): base 500 every year; momentum
    491-498 ranked (from 2017-12-29; none on 2016-12-30), low_volatility 492-498; magic_formula 321-351 of 392-420 non-financial names (80-87%; the rest
    lack EBIT, current assets/liabilities or PP&E tags); piotroski: cheapest quintile 78-83 names, 48-70 scored
    (≥ 7 signals; current ratio computable for 52% and gross margin for 27% before the COGS fallbacks), F ≥ 8:
    4-21 names a year with `base_n` 500, 16-37 with 1000 (the preset uses 1000); dogs_of_dow 30 members every year.
  - Hand checks (2026-12-07): `univ-momentum-yearly` 2025 picks' 12-1 returns equal an independent lakeduck
    computation to 3 decimals (APP 7.450, MSTR 5.135, CVNA 3.919); names the naive check ranked higher (MESO, BMA, SE,
    SPOT, GDS) are 20-F filers the base excludes. `univ-magic-yearly` 2025: MO's 10-K 0000764180-24-000018 (filed
    2024-02-27) gives EBIT $11.547B, EV $111.2B (cap $88.6B + debt $26.2B − cash $3.7B), capital $1.65B (working
    capital negative → 0, PP&E $1.65B): EY 10.4%, ROC 699%, rank 1. Dogs 2026: VZ 4 dividends $2.7225 / $40.73 =
    6.684%.
  - Cases: `univ-momentum-yearly` ($230,106.51, max DD −32.88%) and `univ-magic-yearly` ($108,204.07, −14.04%), top
    20, $100k, 2024-01-02 → 2025-12-31. ~2.5 min each (the market-cap base screen dominates; memoized per process).
- `build()`: top `n` per date. The share class already held stays (GOOG/GOOGL swap the top spot on cents). Weights
  equal, or by market cap on the signal date (members with no cap, e.g. V, get the median member's; one warning).
- `resolve()` sets holdings = every member over the run (so the Sleeve has a column for each); `Universe.attach()`
  hooks the Sleeve: `targets[i]` (leverage × weight per reconstitution session, applied at the top of `rebalance()`),
  those sessions added to `scheduled`, and `term_ret`: a member that stops trading is sold at
  `lake.delisting_returns.terminal_value` / its last raw close (cash or stock merger value) when the lake has the
  event within 10 days of its last bar, else at its last close (as fixed holdings). A former member that delists
  after being sold logs nothing.
- Overlays: `put_underlyings` / `cc_underlyings` `'all'` load a Store for every member of a period that runs on or
  after the first option session; `Universe.filter_picks()` keeps only picks whose symbol is a member that day (others
  become "SYM: not in the universe on this date" skips). `bp_split` shares follow the entry's period
  (`Universe.bp_split_on`): 'equal' = 1 / the current members among the overlay's symbols, 'weight' = the period's
  target weights renormalized over them; names held earlier or later get nothing. `check_covered` skips a universe
  config until `resolve()` gives it holdings (`run()` checks again after).
- `univ-top3-put-split` (top 3 by cap, quarterly, short puts on the members as `risk-tech5-xcap30` without the name
  cap, bp_split equal, 2024-02-01 → 2026-11-06, 4 names over the run): $1,060,598.40, 65 trades, max DD −64.26%
  under `split_handling` stale; with the roll default (2026-11-09) $1,398,358.50, 156 trades, −48.62% (§4i).
  With the old union rule (1/4 instead of 1/3) it was $929,974.24 and 142 trades; first entries 9 / 23 / 25 contracts
  (MSFT, AAPL, GOOG) vs 6 / 17 / 18.
- Payload: `universe` = {spec, label, symbols, periods: [{date, signal_date, members, weights, adds, drops, metric,
  cap_source}], reconstitutions, turnover_names, warnings}; `config.portfolio` keeps the spec (export → run
  reproduces it); the rules table gets a "Universe" row. `preview` uses the members as of its date.

**Invariant:**
- Off (`universe: null`): no code path changes; every pre-existing case passes unchanged (`Sleeve.targets` empty,
  `term_ret` 0, `universe` None).
- Members of a period use only data on or before `signal_date` (prices, SEC filings filed by then).
- Attribution still sums; between reconstitutions the targets don't move (drift and scheduled rebalances use them).

**Check:**
```bash
uv run python -m optlab.cli check -k univ-top10-cap -v
uv run python -m optlab.cli run checks/baselines/univ-top10-cap.json --json | jq -c '.universe.periods[] | [.date, (.members|join(" ")), .adds, .drops]'
uv run python -c "from optlab import universe as U; import json; print(json.dumps(U.audit('2016-01-04'), default=str, indent=1))"
```

**Expected (snapshot 36605–36679, 2026-11-09):**
- `univ-top10-cap` (top 10 by market cap, equal weight, quarterly, 2016-01-04 → 2026-11-06, $150k, 5 bps):
  $1,085,395.09, CAGR +20.03%, max DD −36.79%, Sharpe 0.947, turnover 0.80/yr, 43 rebalances, 44 reconstitutions,
  22 names over the run (29 adds after the first). SPY total return: CAGR +14.53%, Sharpe 0.866, max DD −33.79%
  ($652,433). ~35–40 s (the 44 market-cap screens: valuation_daily ~17 s, fallback and exclusions the rest; memoized
  per process).
- Members: 2016-01-04 AAPL GOOGL MSFT XOM GE AMZN META JNJ WFC JPM (GOOGL and XOM from the fallback); 2021-01-04 AAPL
  MSFT AMZN GOOGL META TSLA JNJ WMT JPM MA; 2026-01-02 NVDA AAPL GOOGL MSFT AMZN META AVGO TSLA LLY WMT; MU joins
  2026-07-01 (the lake's MU closes ~$1,154, cap $1.3T).
- `audit()` 2016-01-04: valuation_daily has no cap for GOOGL, GOOG, XOM, DIS (CIK changes) and V, BIDU (excluded
  anyway); after the fallback GOOGL $524B, XOM $322B, DIS $170B. Caps > $4T before exclusions: UVXY $4.2 quadrillion,
  HEPA $24T, BOIL $19T (ETF / share-count errors, all dropped by the fund and cap/ADV rules); 2025-09-30 the only one
  left after exclusions is NVDA $4.53T (real).
- Delisting check (`top_dollar_volume`, n 150, 2023-07-03 → 2023-12-29): ATVI sold 2023-10-13 at $95.00 (the
  Microsoft cash price; its last traded bar 94.42), event "(cash_merger): sold at its last price x (1 +0.61%)".
- Put overlay on `top_market_cap` n 3 (tech5_aligned settings, weekly): 100 entries skipped "not in the universe";
  MSFT trades stop after 2025-12 when GOOG replaces it; NVDA starts in the 2024-04 period.

**Failure signatures → cause:**
- A megacap missing from a period (e.g. GOOGL in 2022-10) → its fallback cap is off. Read `cap_source` in the
  period; a balance-sheet count filed after a split needs the filing-date factor (`then_.trade_date <= filed_date`).
- A foreign name with an absurd cap in the top n → an ADR the name regex misses, or a share-count unit error the
  cap/ADV rule lets through: add it to `exclude` and report it to the lake owner (shares_outstanding).
- Empty first period → the signal date precedes the lake's first prices (`DATA_START`).
- A delisted member sold at its last close although `delisting_returns` has the event → `last_trade_date` more than
  10 days after the Sleeve's last traded bar, or `status` not `applied`.
- Ticker reuse (handled since 2026-11-09): a symbol reused by another company (APC: Anadarko to 2019-08-08, ARKO
  from 2026-02-12) is split at price gaps over 60 days (`lake.ticker_segments`). Screens dedupe by the segment's
  `issuer_key`; a segment whose issuer isn't the symbol's current CIK gets no
  market cap (`_segment_caps()`); a member picked in an older segment is sold at that segment's end
  (`Universe._cut_segments()`, at the delisting value when `delisting_returns` has it: APC's override, OXY 0.2934 +
  $59), and is not bought again for the later issuer (warned). A one-company halt over 60 days also cuts, unless its CIK
  filed periodic reports in both segments (then one `issuer_key`, but the position is still sold at the gap).

### Capacity (`optlab/report.py` `capacity()`)

**Definition:** the starting capital at which a fill would trade `CAPACITY_PCT` (10%) of its leg's bar volume that
session, assuming every order scales linearly with capital: per fill and leg `capital × 0.10 × volume / qty`. Fills =
each trade's entry and every exit that is not a settlement (`SETTLE_EXITS`: expiry, assignment, call-away); a trade's
capacity is its tightest fill. Reported: the median trade, the binding 5th percentile (`p5`), the minimum and the
lowest-capacity contract (LEAN's "Lowest Capacity Asset"), plus participation at the run's own capital. Volumes come
from one `lake.option_bars_clean` query per run (contract ranges per root + bar_date range).

**Where:** `report.capacity` in every run payload (and `report.metrics.capacity_median` / `capacity_p5`, so a sweep can
`--target capacity_p5`), `stats.capacity_median` / `stats.capacity_p5` (added by `api.report_block()`), the CLI `run`
summary and `report` output, and a line under the tear sheet's title. A run without option trades has none.

**Expected (2026-11-09):**

| Run | Median trade | Binding (p5) | Lowest-capacity contract |
|---|---|---|---|
| Default options run (SPY 30Δ put, $150k) | $2,965,000 | $654,125 | SPY260515P00694000, exit 2026-05-14: 3 of 20 traded → $100,000 |
| `tech5_aligned` put-hold ($500k, 174 trades, 332 leg fills) | $12,600,000 | $1,686,000 | NVDA240816P00098000, exit 2024-07-03: 15 of 69 traded → $230,000 (21.7% participation at $500k) |

Hand check: `lake.option_bars_clean` volume 69 for NVDA240816P00098000 on 2024-07-03 → 500,000 × 0.10 × 69 / 15 =
230,000. **Failure signatures:** `report.capacity.error` → the lake query failed (no `.env`) or a trade row has no
`contracts`; `fills_no_volume` high → stale exits (no bar that session), left out of the percentiles.

### Random search (`optlab.cli sweep --search random|halving`)

`--search random --samples N --seed S` draws N distinct cells of the same `--grid` product uniformly
(`sample_cells()`: flat indices decoded, the product is never built) and runs them exactly as grid cells; `--link`,
constraints, buy & hold, jitter and walk-forward work unchanged. `--search halving` runs the N samples on the first
`--halving-frac` (0.5) of the window, keeps the best 1/`--eta` (3) and re-runs those on the full window (the table and
robustness are the full-window survivors; `halving_rung0` in `--json`, plus the rung-0 vs full rank correlation).
Neighbours in the robustness block are sampled cells only ("[not sampled]").

**Expected (tech5_aligned, delta 0.05:0.30:0.05 × target_dte 20:75:5 × take_profit 30:95:5 = 1,008 cells, `--link
dte_min/dte_max = target_dte ∓ 9`, constraint `max_drawdown > -0.55`, seed 1, -j 3):**
- random, 30 samples: 31 runs in 81 s; 27/30 pass. Best 0.25/55/80, Sharpe 1.2536 ($1,486,580, max DD −37.9%); next
  0.15/55/75 1.2449. The full 48-cell grid's best (§10b) is 0.10/45/70 at 1.1999 (not sampled here; its grid never
  tried 55 DTE or TP 75–80). Sample median 1.009.
- halving, same 30 samples: rung 0 on 2024-02-01..2025-06-23, 10 survivors re-run in full: the same best cell
  (1.2536) from 40 runs of which 30 are half length; rung-0 vs full-window rank correlation 0.22 (a short window is a
  weak screen here).

## 4l. Audit journal (`optlab/journal.py`)

**Purpose:** defend every result day by day: each economic action (fill, expiry, assignment, dividend, interest,
fee, guard-rail decision) with the price it used, the rule that produced it and the lake row it came from, plus a
daily account snapshot, and a reconciliation that proves the rows explain the cash.

**Code:**
- `optlab/journal.py`: `Journal` (the recorder), `EvList` (the engine's / sleeve's `events` list: each append also
  writes a `decision` row with the evidence the call site left in `Journal.ev`), `reconcile()`, `finish()`, the
  sidecar I/O (`write` / `read` / `remove`), `filter_rows()` and `records()` for the API.
- `optlab/engine.py` `simulate()`: `J` is created next to `events`; hooks in `close()` (`j_close`: per-leg exit rows),
  step 4 entries (a sizing `decision` row, then per-leg `option_open` rows and the fee), step 1 marks
  (`J.last_bar`), the interest steps, every guard-rail event (`J.ev = {...}` right before `events.append`), and the
  daily snapshot after the record row. `Result.journal` / `.account` / `.journal_summary`.
- `optlab/portfolio.py` `Sleeve`: `jr` set by `simulate()`; `_trade` → `_journal_trade` (stock buy/sell + cost),
  `call_away`, `assign_put`, `open` (cash dividends, DRIP rows), `interest`.
- `webapp/api.py`: `run_payload` / `portfolio_payload` add `journal_summary`; `save_run(run, res)` writes the
  sidecar; `GET /api/runs/{id}/journal|journal.csv|account` (`webapp/API.md`); DELETE removes the sidecar.
- `optlab/configio.py` `_derived()`: `journal_cash_residual`, `journal_cash_residual_cum`, `journal_equity_residual`,
  `journal_trade_pnl_residual`, `journal_rows`; `optlab/cli.py` `journal_rows()` asserts them for every check case;
  `optlab.cli journal`; `run --json --journal`.
- UI: `webapp/frontend/src/components/journal/` (`JournalTab`, `TradeJournalLink`, `focus.ts`); mounted with
  marked one-liners in `results/Results.tsx`, `portfolio/PfResults.tsx` (the portfolio tab list lives there, not in
  `PfTabs.tsx`), `results/TradesTab.tsx` (the trade detail link) and the tab unions in `store.ts`.
- Off switch (overhead measurement only): `OPTLAB_JOURNAL=0`.

**Storage:** `results/webapp/journals/<id>.parquet` (rows) and `<id>.account.parquet` (snapshots), zstd. Parquet goes
through Git LFS (`backtest/.gitattributes`), like every other Parquet here; the run JSON only gets the small
`journal_summary`. Size: the 2.75-year tech5 daily put run is 6,559 rows → 250 KB + 150 KB; the default SPY run
20 KB + 50 KB. Runs saved before 2026-11-09 have no sidecar (the endpoints 404; re-run the config).

**Row kinds** (columns `date, seq, kind, symbol, contract, pid, leg, action, qty, price, ref_price, rule, cash_delta,
reason, detail, evidence, source`; `seq` = execution order within the day; `pid` = `trades[].id`):

| kind | one row per | price / ref_price | cash_delta |
|---|---|---|---|
| `option_open` | leg at entry | fill / bar close on the entry session | + sell, − buy: fill × contracts × 100 |
| `option_close` | leg at a TP / SL / time / breach / roll / stop / margin-call / split exit | fill / mark (bar close, last close, model) | − buy back, + sell |
| `option_settle` | leg at expiry (intrinsic) | intrinsic × mult at the raw close | as above |
| `option_assigned` | leg assigned (put → shares, covered call → called away) | fill (0 for the covered units) / intrinsic | as above |
| `option_adj` | multi-leg position whose fill ≠ the legs' references (spread clamp, intraday TP/SL limit, partial call-away) | the difference per share | the difference × qty × 100 |
| `option_fee` | entry or exit of a position | — | −(fee_pct × premium × qty × 100 + commission × contracts) |
| `stock_buy` / `stock_sell` | sleeve trade (initial, scheduled / drift rebalance, universe reconstitution, rebuy after call-away, round lot, margin-call / drawdown-stop liquidation, delisting at last price or terminal value, put assignment delivery, call-away) | raw-close equivalent per real share (strike for deliveries) / raw close | −value |
| `stock_cost` | stock trade with cost_bps | the cost | −cost |
| `dividend` | cash dividend per holding (DRIP: reinvested, cash 0) | per close_adj share | + shares × div |
| `interest` | cash interest, margin-loan interest (T-bill + spread), money-market interest | the rate | balance × rate / 252 |
| `decision` | every engine / sleeve event (`reason` = event type: exposure capped, sector capped, size capped, volume capped, entry, entry skipped (selection or sizing), margin warning, margin call, drawdown stop / resume, trailing stop, split roll, roll, roll skipped, put assigned, called away, early assignment, rebalance, delisted...) | — | 0 |

The fill rule is in `rule`, e.g. `bar close 4.9900 - slippage 1.00% (0.0499) = 4.9401`, `last close 0.0100 from
2025-05-09 (no bar this session)`, `intrinsic max(395 - 391.26, 0) = 3.7400 at the raw close; assigned: …: fill
0.0000`. `source` = `{table, key, field, value, lake_snapshot}`: `lake.option_bars_clean` (contract, session_date),
`lake.prices_adjusted` / `lake.silver.index_prices` (symbol, trade_date), `lake.rates_daily` (short_rate),
`lake.option_split_successors`, `lake.delisting_returns`. Guard-rail `evidence` holds the numbers the rule used
(exposure cap: held exposure, unit notional, limit %, equity, contracts before/after; entry: equity, stock initial
requirement, requirement per unit, bp share, qty sized / before caps / final, room; volume cap: leg volumes).

**Account snapshot** (one per session, after the record row): cash, stock_value, options_value (= −Σ pos_cost,
clamped) and options_value_legs (Σ side × mark × qty × 100), equity, money_market, loan, options_margin,
stock_initial / maintenance requirement, cover_credit, bp_used (= `series.margin`), bp_available (equity + cover
credit − requirement), entry_room (max_bp_util × equity − requirement), open, gross_leverage, interest_cum, `marks`
(each open leg: mark and `how` = bar / stale / model, with the last bar date), and from `reconcile()` cash_flow,
cash_residual, equity_residual, n_rows.

**Invariant (the defensibility proof):**
- cash_t = cash_{t−1} + Σ cash_delta(t) for every session (cash_{−1} = capital), and the cumulative version.
- equity = cash + stock_value + options_value every session.
- Σ cash_delta of each closed position's option rows (`option_*`, by `pid`) = Σ `trades[].pnl` of that id
  (partial exits share an id).
- No row outside the run's sessions (`stray_rows` = 0).
- Each within a cent (`journal.TOL`); `journal_summary.ok`. Building the journal never changes a result: the 64
  baselines pass unchanged, and the suite asserts the four residuals for every case (`optlab.cli check` adds 4
  `journal_*` rows per case, 256 in all over 64 cases).

**Check:**
```bash
cd backtest && uv run python -m optlab.cli check -j 2          # 64/64, journal rows ok in every case
uv run python -m optlab.cli run checks/baselines/risk-tech5-xcap30.json --save --label audit
uv run python -m optlab.cli journal <id> --date 2024-05-10 -v   # account strip, marks, rows with evidence + source
```

**Expected (lake snapshot 37934):**
- Largest residuals over the 62 cases: daily cash 4.7e-10 (six-1m-rebuy-margin), cumulative cash 1.7e-9
  (pf-put-hold-tech5), equity 0, trade P&L 4.4e-11 (struct-calendar-spy).
- Overhead (engine/portfolio run alone, warm, best of 3, on vs off): default SPY put 0.50 → 0.53 s (+7%), tech5
  xcap30 4.35 → 4.64 s (+7%), pf-put-hold-tech5 +13%, six-1m-rebuy +14%, univ-top10-cap 0.45 → 0.58 s (the
  sleeve-only path reads `current_snapshot()` once for the sources).
- Hand audit, risk-tech5-xcap30 on 2024-05-10: cash 395,358.62 → 396,096.58 = −387.00 (buy to close 3
  META240621P00410000 at the bar close 1.29) − 3.87 (fee 1% × 1.29 × 300) + 86.36 (394,967.75 × 5.51% / 252)
  + 1,053.00 (sell to open 3 META240621P00435000 at 3.51) − 10.53 (fee); `exposure capped` META 4 → 3 =
  floor((30% × 538,334.73 − 0) / 43,500); AAPL 11 → 0 = floor((161,500.42 − 146,638.62 stock) / 17,000). Options
  value −4,411 = −(7.80 + 0.63 × 10 + 0.96 × 4 + 15.64 + 3.51 × 3) × 100; equity 538,324.20 = 396,096.58 +
  146,638.62 − 4,411.00. The lake rows (`option_bars_clean` closes 1.29 / 3.51 / 7.80 / 0.63 / 0.96 / 15.64,
  `rates_daily.short_rate` 0.0551) match. On 2025-03-21 MSFT 395 ×4 and META 635 ×2 puts are assigned (raw closes
  391.26 / 596.25): −158,000 − 127,000 − 22.56 loan interest (−97,027.80 × (4.36% + 1.5%) / 252).

**How to audit one day by hand:** `optlab.cli journal <run> --date D -v` (or the UI's Journal tab, evidence panel).
1. Cash: the strip's previous cash + each row's `cash_delta` = today's cash (residual shown).
2. Fills: query `source.table` at `source.key` (READ_ONLY, `optlab/data.q`) and redo `rule` (slippage, impact,
   intrinsic against the raw close).
3. Decisions: redo the formula in `evidence` (e.g. the exposure cap) from the numbers it lists.
4. Equity: cash + stock + Σ marks (the marks table) = equity; a gap equal to `options_value_legs − options_value` is the
   spread clamp.

**Failure signatures → cause:**
- `journal_cash_residual` > 0.01 → a cash mutation has no row: a new `cash +=` / `cash -=` in `simulate()` or a
  Sleeve method that bypasses `_trade` without a `J.add` / `jr.stock`.
- `journal_trade_pnl_residual` > 0.01 with the cash residual at 0 → an option cash flow was journaled without its
  `pid` or as a non-option kind.
- `stray_rows` > 0 → a row dated outside the run's sessions (a selection skip on a non-session).
- A decision row carries another rule's evidence → a `J.ev = ...` was set without its `events.append` following
  (the evidence goes to the next event).
- An option struck far from spot settling across a split (e.g. the NVDA 980 put assigned 2024-07-19 at a 117.93
  close, $98,000 for 100 shares) means the run uses `split_handling` 'stale': the old contract settles against the
  post-split close. The journal surfaced this; the default has since become 'roll' (§4i, "Default changed to roll").

## 4m. Trading-cost calibration (`optlab/calibrate.py`, `optlab.cli calibrate`)

**Purpose:** put numbers on `slippage_pct` (default 0) and `impact_coef` (§4f; 0.1 was an illustrative guess) per
underlying class from lake data. Prints a report and SUGGESTED overrides and writes
`cache/calibration/calibrate-<from>-<to>.json`; it never changes `Config` defaults or any baseline.

**Method** (details in the module docstring):
- Quotes first: `lake.options_eod` (indicative bid/ask, 16 strikes near spot): half-spread = (ask − bid) / 2 / mid,
  median per class. Used once a class has 200 quote rows in the typical bucket; until then the report says "no quote
  data yet". On 2026-11-28 the table held 3,840 rows over 15 sessions (2026-11-09 to 11-27), 8 equities only (AAPL,
  AMZN, GOOGL, KO, META, MSFT, NVDA, TSLA; 32 contracts a session each), so ETFs and SPX still use minute bars.
- Minute bars otherwise (`option_bars_1m`, trades only, for the `option_bars_clean` contract-days; 1/4 of contracts
  by `hash(contract)`):
  - Slippage = Abdi-Ranaldo (2017) close-high-low half-spread over consecutive minutes with ≥ 2 trades each.
  - Roll (raw and delta-hedged with `stock_bars_1m`; SPX hedged with SPY) is printed but not used. Option elasticity
    (delta × S / O, ~10–50) amplifies the underlying's own minute autocorrelation, and the hedge's timing gap, past
    the bounce: Roll reads 0 for SPX and 1–2% for SPY $2–10 puts whose real spread is ~$0.01.
  - Each contract-day's moment is averaged over its minutes; contract-days get equal weight; the square root is
    taken last.
- Impact: within-contract-day (fixed-effects) OLS of y on x1 and x2:
  - y = |ln vwap_t − ln close_t−1 − beta × Δln S|;
  - x1 = √(minute volume / day volume); its slope is `impact_coef`;
  - x2 = √(minutes since the previous bar), a diffusion control.
  The square-root-law reference (0.5 × the option's intraday realized vol) is printed next to it.
- Buckets: class (equity / etf / index from `security_master.quote_type`), |delta| (Black-Scholes from the daily
  close), DTE, daily bar volume, option price.
- Suggestions use the typical bucket: |delta| 0.05–0.50, DTE 8–90, volume ≥ 10, price ≥ $0.50.
- Intervals are 90% bootstraps over contract-days.

**Limits:**
- No trade direction: impact is the size-dependence of unsigned moves. A minute's flow is many orders, not one parent
  order, so it measures the immediate price response, not a metaorder's.
- The Abdi-Ranaldo range also carries the underlying's move within the minute (it leans high), and it is computed
  only where minutes have ≥ 2 trades. Thin strikes (volume < 10) are mostly un-estimable.
- The window is Aug–Nov 2026 only (earlier minute months are still backfilling).

**Expected (2026-11-09, window 2026-08-03..2026-11-06, snapshot 38390, 827,829 contract-days, ~110 s):**

| Class | slippage_pct [90% CI] | ≈ $ half-spread at median price | impact_coef [90% CI] | sqrt-law ref | n (AR contract-days / impact contract-days) | confidence |
|---|---|---|---|---|---|---|
| equity (11 names) | 0.0089 [0.0078, 0.0101] | $0.040 at $4.48 | 0.004 [0.003, 0.004] | 0.076 | 16,514 / 38,945 | medium |
| etf (SPY QQQ IWM GLD TLT XLF) | 0.0024 [0.0019, 0.0028] | $0.009 at $3.67 | 0.001 [0.001, 0.001] | 0.044 | 14,694 / 43,732 | medium |
| index (SPX/SPXW) | 0.0028 [0.0015, 0.0037] | $0.10 at $36.24 | 0.0 (fit −0.000 [−0.001, 0.000]) | 0.036 | 4,907 / 28,633 | low |

Relative half-spread falls steeply with price: equity $0–0.10 options 20%, $0.5–2 1.8%, $2–10 0.6%, $10+ 0.3% (AR).
- **Slippage:** the measured half-spread is below the default `fee_pct` 1% fee proxy for ETFs and the index, and
  about equal to it for single stocks. So `fee_pct` 0.01 already covers the spread at these prices. Adding the
  suggested `slippage_pct` on top of it double-counts.
- **Impact:** the minute data reject `impact_coef` 0.1 for the immediate impact. At 0.1, a print of 25% of the day's
  volume should move the price ~5%; the fitted slopes put that at 0.05–0.2%. Market makers absorb size at the quote.
  0.1 sits above the metaorder-style square-root reference too (0.04–0.08), so read it as a stress setting.

Engine sanity runs (suggested values as overrides, `fee_pct` unchanged unless stated):

| Run | Final equity | Max DD | Fees | Impact cost |
|---|---|---|---|---|
| `opt-spy-put-default` (base) | 162,277.38 | −19.71% | 732.14 | – |
| + etf slippage 0.0024 | 161,695.62 | −19.78% | 727.21 | – |
| + etf slippage 0.0024 + impact 0.001 | 161,690.75 | −19.79% | 727.21 | 4.87 |
| same, `fee_pct` 0 (spread replaces the proxy) | 162,845.24 | −19.65% | 0 | 4.90 |
| impact 0.1 only (the old illustrative value) | 161,388.06 | −19.86% | 727.21 | 487.25 |
| `pf-put-hold-tech5` (base) | 646,103.14 | −37.56% | 7,277.55 | – |
| + equity slippage 0.0089 | 655,724.97 | −36.06% | 7,198.25 | – |
| + equity slippage 0.0089 + impact 0.004 | 656,426.57 | −36.09% | 7,196.30 | 546.67 |
| same, `fee_pct` 0 | 647,394.05 | −37.54% | 0 | 546.17 |
| impact 0.1 only | 632,480.09 | −37.97% | 7,182.24 | 13,460.80 |

- The SPY put moves as expected: −$582 from the spread, −$5 from the calibrated impact (avg participation 2.8%),
  against −$889 at impact 0.1.
- tech5 ends higher with costs added. This is path dependence: the lower credits shift the reg-T sizing, assignments
  and margin-call liquidations (the trades count stays 160, the max DD changes). Impact alone costs $547, against
  $13,461 at 0.1.

**Check:**
```bash
uv run python -m optlab.cli calibrate                         # defaults above; -q quiet, --json for the JSON
uv run python -m optlab.cli calibrate --class etf --from 2026-10-01 --to 2026-10-31 --sample 1
```
- Hand check one AR value: with the MCP `query` tool, compute 4·mean((c−η_t)(c−η_t+1)) over
  one liquid contract-day's minutes that have ≥ 2 trades.
- Compare a suggested $ half-spread with a broker quote for a similar strike.

**Failure signatures → cause:**
- "no quote data yet" while `options_eod` has rows → the window misses them, or the typical bucket has fewer than
  200 quote rows (`QUOTE_MIN`), or the regexp root extraction changed.
- A class at 0% AR → its minutes rarely have ≥ 2 trades (thin names), or `trade_count` is missing.
- Bootstrap CI that includes 0 for impact → no measurable size effect; the suggestion is floored at 0.
- Big jump vs this table → a different window or sample, or a minute backfill changed the contract mix (compare
  `contract_days`).

## 4n. Intraday fill mode (`optlab/intraday.py`, `Config.fill_resolution='minute'`)

**Purpose:** close the main fidelity gap to LEAN (minute fills) without changing the daily clock: fill prices move to a
1-minute bar of the same session (`lake.option_bars_1m`, OPRA trades only, bar start `ts` in UTC, ET via
`session_date`), everything else (selection, marks, margin, sizing, interest, the daily record) stays at the close.

**Code:**
- `optlab/intraday.py`: `Intraday` (one per run, `make()` returns None in daily mode), `problems()`, `hhmm()`.
- `optlab/engine.py`: Config fields `fill_resolution`, `entry_time`, `exit_time`, `minute_window`, `minute_price`,
  `intraday_triggers`, and hooks marked `[intraday]` in `simulate()`: `ix = intraday.make(...)` before the loop;
  step 2 `ix.triggers()` (after the daily TP/SL check) and `ix.scheduled()` (before the volume cap); step 2c
  `risk_trailing` skips positions `ix.scanned()`; step 4 `ix.entry_fill()` before the credit and `ix.open_refs()` for
  the journal; after step 4 `ix.same_day()`; `j_close` asks `ix.close_refs()`; `ix.report()` before the Result.
- `optlab/fieldmeta.py` (Costs → Fill timing), `webapp/api.py` `CHOICES` / `FILL_STAT_KEYS`.

**Rules:**
- Only regular-session minutes count (starts 09:30-16:14 ET, `SESSION_OPEN` / `SESSION_LAST`): pre-open prints and
  index roots' overnight trades in `option_bars_1m` never fill or trigger anything (see §4p, "Regular session only").

| Fill | Minute mode | Stays at the close |
|---|---|---|
| Entry (scheduled) | each leg at its first 1-minute bar at or after `entry_time` within `minute_window` minutes, at `minute_price` (`close`, `vwap`, `mid_hl` = (high + low) / 2); credit, fees, slippage and impact use those prices | roll re-opens, covered-call re-entries after a rebuy (their buy-back is at the close) |
| Selection | unchanged: the contract, delta, IV, `min_credit`, `min_volume` come from that session's daily close, i.e. from after the fill time (a known look-ahead). Delta / IV are **not** recomputed from the minute price; the leg's IV and marks are the daily ones | |
| Scheduled exit (`N session(s) before expiry`, `DTE <= x`, `held x days`) | at the first bar at or after `exit_time` (each leg), cost clamped like `pos_cost` | breach, roll buy-back, margin call, drawdown stop, split close, volume-cap retries, expiry settlement |
| TP / SL / trailing (`intraday_triggers`) | every bar from the open (entry session: from the bar after the entry fill) to `exit_time` on a day a scheduled exit is due, else to the close; first crossing closes | with `intraday_triggers` off: the daily rule (`trigger` close or high/low) |

- One leg: the bar's high/low against the level (a short: high for the stop, low for the profit). Stop loss and
  trailing stop fill at the **worse of the bar open and the level** (a gap through the level fills at the open); take
  profit fills at the **limit level, never better** (even when the bar opens through it). Stop and profit in one bar:
  the stop wins.
- Several legs: each leg's last 1-minute `minute_price`, carried from the previous close mark (entry session: the entry
  fill) until it trades; the cost to close (clamped to `cost_bounds`) is tested at each minute any leg trades. Stop →
  that cost (≥ the level), profit → the limit. A stale leg price combined with a fresh one can cross a level that never
  traded as a package (the same last-trade convention LEAN uses); the journal names each leg's bar or carried mark.
- Trailing stop: the best P&L ratchets on each bar's `minute_price` (not its extreme); `rk['best']` carries it to the
  next day. A minute trailing hit counts in `trailing_stops`.
- Same-session exits are skipped with `max_volume_pct` (no partial same-day exits) and for positions that entered at
  the close (fallback, roll, re-entry).
- Expiration day: unchanged (settled at intrinsic, no intraday scan). Accounting is still end-of-day: a fill at 10:00
  changes cash at that price, but margin, sizing and equity are computed at the close as in daily mode.

**Fallback:** a leg with a daily bar but no minute bars that session (the backfill hasn't reached that month), no trade
in the window, or an adjusted root (`mult` ≠ 1) → that fill at the daily close; a trigger day without minute bars uses
the daily check (`trigger`). Each is counted (`data_quality.minute_entry_fallbacks`, `minute_exit_fallbacks`,
`minute_trigger_fallbacks`, `minute_scan_fallback_days`, `minute_fallback_reasons`) and the journal row's `rule` ends
`(minute fallback: …)` with `source.minute_fallback`. Coverage: `minute_fill_coverage` = minute fills / (minute fills +
fallbacks) over entries, scheduled exits and trigger exits (also in `stats`).

**Lake reads:** one query for every scheduled entry's (contract, entry session) at the start; with triggers each leg's
bars from entry to expiration once per contract; scheduled exits read (contract, session) on demand. Always filtered on
`underlying` (OCC root) + `contract` + `session_date` (the table's sort and partitions). Nothing is cached on disk.

**Invariant:**
- `fill_resolution='daily'` (default) never constructs `Intraday`: every existing baseline is unchanged (64/64).
- The journal reconciles exactly as in daily mode (cash / equity / trade P&L residuals < 1 cent; the check suite
  asserts them for the minute cases too).
- A minute fill's journal row cites `lake.option_bars_1m` `{contract, ts (UTC bar start), session_date, et}` with the
  field (`close` / `vwap` / `(high + low) / 2`, or `high` / `low` for a one-leg trigger, with `open` and `level`) and
  value; multi-leg limit fills add an `option_adj` row for the difference from the legs.

**Check:**
```bash
cd backtest && uv run python -m optlab.cli check -k minute -j 2     # minute-spy-put-tpsl, minute-spy-ic-tpsl
uv run python -m optlab.cli run checks/baselines/minute-spy-put-tpsl.json --save --label minute
uv run python -m optlab.cli journal <id> --date 2026-10-02 -v
```
Hand-check a fill against the bars (READ_ONLY):
```sql
SELECT strftime(ts AT TIME ZONE 'America/New_York', '%H:%M') et, open, high, low, close, vwap, volume
FROM lake.option_bars_1m WHERE underlying = 'SPY' AND contract = 'SPY261016P00762000'
  AND session_date = '2026-10-02' ORDER BY ts;
```

**Expected (lake snapshot 38373; minute months Aug–Nov 2026 fully loaded):**
| Case (SPY, 2026-08-03 → 2026-11-06, TP 50% / SL 200%) | Final equity | Trades | Minute fills / fallbacks |
|---|---|---|---|
| 30Δ put, daily close trigger | 148,230.57 | 2 | – |
| 30Δ put, daily high/low trigger | 152,617.38 | 3 | – |
| 30Δ put, minute fills only (no triggers) | 148,750.32 | 2 | 3 / 0 |
| `minute-spy-put-tpsl` (minute + triggers) | 147,456.04 | 3 | 6 / 0 (3 trigger exits) |
| Iron condor, daily high/low trigger | 171,061.00 | 2 | – |
| `minute-spy-ic-tpsl` | 183,044.91 (183,617.68 before the regular-session rule, 2026-11-10) | 3 | 6 / 0 |
| 30Δ put weekly, TP/SL minute, `vwap`, 2026-03-02 → | 164,414.75 | 35 | 34 / 34 (coverage 50%: months before Aug not loaded) |

- Hand check, entry: `SPY260918P00750000` on 2026-08-24, first bar ≥ 10:00 is 10:00 (close 5.89; daily close 5.71)
  → sell 3 at 5.89 = +1,767.00, fee 17.67.
- Hand check, TP: `SPY261016P00762000` sold 2026-09-21 at the 10:00 close 6.70 (daily close 5.12) → limit 3.35. Lows on
  2026-09-22 → 10-01 stay ≥ 4.21; on 2026-10-02 the lows before 10:42 are ≥ 3.37 and the 10:42 bar trades 3.30 → bought
  at 3.35 (−1,005.00, fee 10.05); P&L (6.70 − 3.35) × 300 − 20.10 − 10.05 = 974.85.
- Stop: `SPY261120P00751000` (credit 7.15) stopped 2026-11-05 at 21.45 on the 13:05 bar (high 21.48, open 21.38). The
  daily high/low run instead took profit on 2026-11-04 at 3.58: its credit was the close 7.16 (limit 3.58 = the day's
  low), the minute credit 7.15 puts the limit at 3.575, under every 11-04 trade.
- Runtime (SPY, warm connection and chain memo, best of 2; first run in brackets, cold minute reads):

  | Run | Daily | Minute |
  |---|---|---|
  | Default 2-year monthly put (scheduled fills only) | 0.57 s | 1.43 s (3.9 s), 24 queries, 1,763 bars |
  | 2-year, TP 50 / SL 200 (daily high/low vs minute triggers) | 0.29 s | 2.23 s (8.1 s), 25 queries, 17,096 bars |
  | 3-month `minute-spy-put-tpsl` | 0.07 s | 0.57 s, 4 queries, 10,168 bars |

  Over the 2-year default range coverage is only 17% (8 of 47 fills) while the backfill loads (default minute run
  162,497.04 vs 162,277.38 daily); the number rises as earlier months land.

**Failure signatures → cause:**
- Every fill falls back with `no 1-minute bars for <contract> on <date>` → the backfill hasn't reached those months
  (check `SELECT date_trunc('month', session_date), count(*) FROM lake.option_bars_1m WHERE underlying = 'SPY' AND
  session_date >= ... GROUP BY 1`), or the contract filter dropped the root (`contract[:-15]`).
- `no trade 10:00-10:30 ET` fallbacks → a thin contract; widen `minute_window` or accept the close.
- A daily baseline moved → an `[intraday]` hook ran with `ix` None-checks missing; every hook must be a no-op when
  `fill_resolution` is daily.
- `journal_trade_pnl_residual` > 0 in minute mode → a minute exit's `gross` (fees) or cost wasn't passed to `close()`
  (`hit[2]`), or `pend` keyed on the wrong (pid, session).
- Trailing stops far more frequent than daily → expected: the best P&L ratchets on minute closes (13 vs 8 trailing
  exits on SPY weekly 30Δ puts, 2026-08 → 11).

## 4o. Anatomy tab (`webapp/anatomy.py`, `components/anatomy/`)

**Purpose:** take a saved run apart from its audit journal (§4l): a P&L waterfall that reconciles to the cent, buying
power by underlying, and timelines of positions, guard rails and universe membership. Both run kinds; read-only.

**Code:** `webapp/anatomy.py` (`contributions()` → `waterfall()`, `bar_rows()`, `buying_power()`, `trade_timeline()`,
`guardrails()`, `universe_timeline()`; its `router` is mounted by one line in `api.py`); UI `components/anatomy/`
(`AnatomyTab`, `Waterfall`, `BpChart`, `TradeTimeline`, `GuardrailTimeline`, `UniverseTimeline`, `kit.ts` registers
the ECharts custom series), mounted with marked lines in `Results.tsx`, `PfResults.tsx` and `store.ts`. Journal
plumbing it relies on: the daily snapshot's `req_by` (`engine.py`, journal-only block), `slippage_cash` /
`impact_cash` in option rows' evidence (`Journal.fills`), `universe.segment_cuts` (`Universe._cut_segments`), and a
`kind` / `label` focus for the Journal tab (`journal/focus.ts`, `JournalTab.tsx`, marked `// anatomy tab`).

**Waterfall bars** (each journal row's `cash_delta` lands in exactly one bar, or is split between two by an exact
amount; bars with no rows and no value are hidden):

| bar | rows |
|---|---|
| Premium received | `option_open` with cash ≥ 0 (sell-to-open legs) + `option_adj` with reason `entry`, before slippage / impact |
| Long legs bought | `option_open` with cash < 0 (wings, collar puts, calendar far legs), before slippage / impact |
| Buybacks & closes | `option_close` + the `option_adj` of those exits (same session and pid), before slippage / impact |
| Expiry settlements | `option_settle` (expiration, `settled (split)`) + their `option_adj` |
| Assignment & call-away | `option_assigned`, `option_settle` with reason `early assignment` + their `option_adj`, plus for each stock row delivered at a strike (`put assigned`, `called away`, `put exercised`): cash − market value of the shares delivered (= (close − strike) × shares for a put, (strike − close) × shares for a call-away) |
| Stock P&L (marked) | `stock_buy` / `stock_sell` (deliveries re-priced at the close: −/+ units × unit price) + the last snapshot's `stock_value` − DRIP amounts |
| Dividends | `dividend` cash + DRIP rows' `evidence.amount` (cash 0; moved out of stock P&L) |
| Interest earned | `interest` other than `margin-loan interest` (cash, money market) |
| Loan interest | `interest` with reason `margin-loan interest` |
| Fees & trading costs | `option_fee` + `stock_cost` |
| Slippage & impact | Σ `evidence.slippage_cash + impact_cash` of option fill rows (runs saved before: parsed from the rule's 4-decimal per-share numbers × qty × 100; flagged) |
| Open positions at the end | the last snapshot's `options_value` (−cost to close what is still open) |

**Invariant:** start equity (capital) + Σ bars = cash_T + stock_T + options_T = the last snapshot's equity = the run's
`stats.final_equity`. The residual is the journal's own (`cash_residual_cum` + `equity_residual`), ~1e−10; anything
above a cent means a row kind the classifier doesn't know (bar "Other") or a broken journal (`journal_summary.ok`).

**Check:** `GET /api/runs/<id>/anatomy` → `waterfall.residual` and `residual_stats` within 0.01; `/anatomy/rows?bar=X`
sums (`amount` + `end.amount`) to bar X; `bp.unattributed_max` ≈ 0 (bp_used − Σ req_by); < 1 s.

**Expected (lake snapshot 41495-41504, 2026-11-09):** default SPY put run $162,277.38 = 150,000 + 47,174 premium −
28,188 buybacks − 753.62 fees − 5,955 open marks, residual 5.8e−11, 0.08 s. risk-tech5-xcap30 $1,008,622.08:
premium +224,776, buybacks −50,392, settlements 0 (3 rows), assignment −33,598 (8 puts; e.g. GOOGL 1,000 sh at 175 vs
162.96 = −12,040), stock +384,970.24, dividends +8,005.14, interest +20,867.76 / −9,532.38, fees −2,751.68, open
−33,723; residual 2.3e−10; 0.2-0.3 s, 358 KB (51 KB gzipped). univ-top3-put-split residual −4.7e−10;
struct-collar-aapl (long legs −24,682) 5.8e−11; roll-tech5-put-hold-tested 28 roll links.

**Failure signatures → cause:**
- Residual > 0.01 with `journal_summary.ok` true → a new row kind (bar "Other" shows it) or a split rule that doesn't
  sum to the row's cash (`contributions()`).
- "Unattributed" band in the BP chart → `req_by` doesn't sum to `bp_used`: a stock trade after step 3c changed the
  sleeve after `stock_init` was taken, or a new requirement term in `used` without its `req_by` share.
- BP chart "by type" only, with "run it again" → the run predates `req_by` (2026-11-09).
- A guard-rail lane missing → a new event type: add it to `GUARD_LANES`; skips land in `Skipped: <class>`
  (`SKIP_CLASSES`, `other` when no pattern matches).

## 4p. Intraday tab (`optlab/intraday_paths.py`, `optlab/intraday_bars.py`, `webapp/intraday_api.py`)

**Purpose:** show what happened inside each trade's holding period from the lake's 1-minute bars, for any saved run
(daily or minute mode, options or portfolio overlay): a trade's minute path (trade drawer and Intraday tab), every
trade's MAE / MFE, and an entry_time × exit_time grid run in minute mode. Read-only views: nothing feeds back into a
result, nothing is written to the lake or to disk.

**Code:**
- `optlab/intraday_bars.py`: every lake read. The two gold tables (`lake.option_intraday_daily`,
  `lake.stock_bars_1h`) are read by `option_daily()` and `stock_bars()`; when a table is missing, lacks the columns
  read, or has no rows for the range, the same thing is aggregated on the fly from `lake.option_bars_1m` /
  `lake.stock_bars_1m` for just the run's contracts / symbol in one grouped query. All of that SQL is the `FALLBACK`
  dict: drop an entry (and its caller's fallback branch) once the gold table is live. `gold_status()` says which is
  used (shown in the UI and in every response). Columns read, by the ETL's names: `option_intraday_daily` (key
  contract, session_date) `underlying`, `high`, `low`, `close`, `high_et` / `low_et` (TIME, first occurrence),
  `minutes_traded`; `stock_bars_1h` (key symbol, bar_start) `session_date`, `bar_start` (TIMESTAMPTZ → ET; a naive
  timestamp or TIME is read as ET wall time), `open`, `high`, `low`, `close`. The fallback aggregates the same regular
  session as the gold table (minute starts 09:30-16:14, pre / post prints out; first-occurrence times), so switching
  source doesn't move a number: checked against in-memory stand-ins with those names and types, 51 of 51
  contract-days identical.
- `optlab/intraday_paths.py`: `trade_path()`, `excursions()`, `coverage()`, `fill_edge()` and the time-sweep helpers.
- `webapp/intraday_api.py`: the routes (webapp/API.md "Intraday"), a 15-minute per-run memo for excursions /
  coverage, and `time_sweep()` / `time_pf_sweep()`.
- Mount points (marked `# intraday tab`): `webapp/api.py` (one line each in `/api/sweep`, `/api/portfolio/sweep` and
  `/api/meta` `sweepable_times`, plus the router import at the bottom); `frontend/src/store.ts` (the tab unions),
  `components/results/Results.tsx` and `components/portfolio/PfResults.tsx` (import, tab entry, render),
  `components/results/TradesTab.tsx` (the drawer's `TradeIntraday`). UI: `frontend/src/components/intraday/`
  (`IntradayTab`, `TradeIntraday` (+ `TradePathView`), `ExcursionsPanel`, `TimeOfDayPanel`, `todStore.ts`, `api.ts`).

**Definitions** (per share unless said; × qty × 100 for dollars; gross of fees):
- cost_t = Σ −side × leg price, clamped to `engine.cost_bounds`; P&L_t = credit − cost_t (credit = `trades[].entry_premium`);
  position value = −cost_t × qty × 100.
- Leg price = its last 1-minute `minute_price` (the run's; `close` for a daily run), carried from the previous
  session's close mark (`option_bars_clean` close; a leg without a bar keeps its carried price) and, on the entry
  session, from the entry fill — the convention of the minute TP / SL scan (§4n).
- Window: from the bar after the entry fill (a fill at the close: the next session) to the exit fill's bar inclusive
  (a fill at the close: the whole exit session, 16:00-16:14 prints included). Fill minutes come from the journal
  (`source.key.et`); a multi-leg position's fill minute is the latest leg minute (a multi-leg minute TP / SL cites
  the legs that hadn't traded as carried close marks).
- MAE = min(0, min P&L_t), MFE = max(0, max P&L_t), also / basis (|credit|; a collar: the short call's premium).
  - One leg: exact. Each bar's high / low bound it (the short leg's adverse side is the high). Interior sessions read
    the daily high / low (gold or aggregated), the entry / exit sessions a windowed minute query, sessions without
    minute bars `option_bars_clean`'s high / low. Both minute sources use the regular session only (09:30-16:14),
    like the gold table; the path and the multi-leg case follow the engine's scan, which uses the same window. A daily-mode intraday-trigger exit (fill time unknown) uses the exit
    session's whole range with the stop side capped at the fill.
  - Several legs: the carried minute path above (exact under the last-trade convention; it can cross a level that
    never traded as a package, like the scan). A session without minute bars uses each leg's own daily extreme on
    the same side: a BOUND that overstates both excursions (`method` `bound`). Past 40,000 multi-leg
    contract-sessions every multi-leg trade uses the bound (`coverage.multi_leg_mode`).
- Trailing level on the path = best P&L so far (ratcheting on each minute's cost, the minute-mode rule) −
  trail × |credit|; for a daily run that is an approximation (daily mode ratchets on closes).
- Fill edge (time sweeps): from the journal rows whose source carries `daily_close` (minute entries and minute
  scheduled exits; TP / SL fills are at their level and are left out): sell → fill − close, buy → close − fill.
  `minute_entry_edge` / `minute_exit_edge` = mean per position per share, `minute_fill_edge` = Σ in dollars.
- Coverage: a session counts as minute-covered when `option_bars_1m` has any bar for every root the trade's legs
  use (a quiet contract on a covered day is "nothing traded", not missing data). Run coverage is per month over
  the run's range; the time grid's default range is the latest contiguous block of ≥ 95%-loaded months, clipped to
  the run.

**Time-of-day grid:** the run's config with `fill_resolution: 'minute'` (and the chosen `intraday_triggers`) over the
clipped range, one POST /api/sweep (`param: exit_time`, values in ET minutes) per entry time, plus one daily-mode run
over the same range as the reference; the cells are full engine runs, nothing saved. Rows of the heatmap = entry
time, columns = exit time; metrics final equity / Sharpe / max DD (coloured against the daily reference), entry /
exit fill vs close and the total fill edge (coloured around 0), minute fill coverage, trades. exit_time only moves
scheduled exits and the end of the TP / SL scan on a day one is due; a strategy whose exits are all TP / SL / expiry
shows identical columns.

**Check:**
```bash
cd backtest && uv run python -m webapp.server --port 8632 --host 127.0.0.1     # your own port, never 8600
uv run python -m optlab.cli run checks/baselines/minute-spy-put-tpsl.json --save --label ix
curl -s localhost:8632/api/runs/<id>/excursions | python3 -m json.tool | head -40
curl -s localhost:8632/api/runs/<id>/trades/3/intraday | python3 -c "import json,sys; p=json.load(sys.stdin); \
  P=p['points']; i=P['t'].index('11-05 13:00'); print(P['legs'][0][i], P['pnl'][i], min(P['lo']), p['coverage'])"
curl -s -X POST localhost:8632/api/sweep -H 'content-type: application/json' \
  -d '{"config": <the baseline options>, "param": "entry_time", "values": [585, 600]}'
```
Hand-check a path point (READ_ONLY):
```sql
SELECT strftime(ts AT TIME ZONE 'America/New_York', '%H:%M') et, open, high, low, close, volume
FROM lake.option_bars_1m WHERE underlying = 'SPY' AND contract = 'SPY261120P00751000'
  AND session_date = '2026-11-05' ORDER BY ts;
```

**Expected (lake snapshot ~41650, 2026-11-09; gold tables not built yet → the fallback; SPY option minute bars
2026-01-02 → 2026-11-06):**
- `minute-spy-put-tpsl` (147,456.04, 3 trades), excursions:

  | Trade | Exit | MAE | MFE |
  |---|---|---|---|
  | #1 −P750, entry 08-24 10:00 | TP 08-28 09:30 | −$75 (−4%) | +$927 (52%, the exit bar's low 2.80) |
  | #2 −P762, entry 09-21 10:00 | TP 10-02 10:42 | −$810 (−40%, 10-01 11:04) | +$1,020 (51%) |
  | #3 −P751, entry 10-19 10:00 | SL 11-05 13:05 | −$4,299 (−200%, 11-05 13:05) | +$1,071 (49.9%, 11-04 12:53) |

  "0 of 1 losers were ever up ≥ 50% (TP)": #3 peaked at 49.9% (low 3.58 vs the 3.575 limit, §4n). Coverage 29/29
  held sessions.
- Hand check (trade #3, 5-minute grid): point 11-05 13:00 = the 13:00 bar close 21.05 → P&L (7.15 − 21.05) × 300 =
  −$4,170; the 13:05 bar's high 21.48 → MAE (7.15 − 21.48) × 300 = −$4,299 (the stop filled at the level 21.45,
  −$4,290). Underlying: SPY 15-minute bars aggregated from `stock_bars_1m`.
- Default SPY run (162,277.38, 23 trades): 180 of 433 held sessions (42%) minute-covered, 9 trades fully, 13 none;
  run range 214 of 500 sessions; suggested grid range 2026-01-02 → 2026-11-06 (11 months). These move as the
  backfill lands earlier months: an hour later December 2025 had loaded (200 of 433, 10 fully, 12 none).
- 3 × 3 grid on the default run (2026-01-02 → 2026-11-06, no TP / SL; daily-close reference $162,253, Sharpe 1.46,
  9 trades), 10 backtests in 16-20 s:

  | entry \ exit | 10:30 | 13:00 | 15:45 | entry fill vs close |
  |---|---|---|---|---|
  | 09:45 | 159,407 | 159,846 | 160,767 | −$0.436 / sh |
  | 11:30 | 159,570 | 160,009 | 160,931 | −$0.381 / sh |
  | 15:30 | 160,889 | 161,328 | 162,249 | +$0.063 / sh |
- Time sweep on `minute-spy-put-tpsl`: exit_time 10:00 / 13:00 / 15:45 all 147,456.04 (every exit is TP / SL);
  entry_time 09:45 → 147,517.22, entry edge +$0.72 / sh ($648) vs 10:00 +$0.583 ($525 = (0.18 + 1.58 − 0.01) × 300).
- Timings (warm server): trade path 0.2-0.4 s (~1 s cold); excursions 1.3 s (3-month run) / 2.8 s (2-year run) cold,
  then memoized; coverage 0.1-0.3 s.

**Failure signatures → cause:**
- `coverage.gold` true but numbers jump → the gold table's columns differ from what `option_daily()` /
  `stock_bars()` read (they fall back silently on a schema error: compare with the `FALLBACK` SQL by hand).
- Every trade `method: daily` on a recent run → the minute backfill hasn't reached those months
  (`/api/runs/{id}/intraday/coverage`), or the root extraction (`contract[:-15]`) misses an adjusted root.
- Exit marker at the close for a minute-mode TP / SL → that position's exit rows have no `source.key.et` (journal
  without minute refs, or a run saved before minute mode).
- MFE ≈ 100% on a multi-leg trade at the open → the carried-leg convention (a stale leg against a fresh one, clamped
  to `cost_bounds`); the minute scan sees the same number (see the pre-open note below).
- A time sweep returns 400 "is not a minute of the day" → values are ET minutes (600), not "10:00" or 1000.

**Regular session only (fixed 2026-11-10):** `lake.option_bars_1m` has prints before 09:30 ET (27,638 SPY bars on 10
October 2026 sessions) and index roots' overnight trades. `intraday.py` once let them in: `minute-spy-ic-tpsl` trade 3
took profit at 08:54 ET on 2026-10-22 from a 1-lot print of SPY261120C00784000 at 5.08. `Intraday._load` now keeps
minute starts 09:30-16:14 ET only (`SESSION_OPEN` / `SESSION_LAST`), the same window as this tab and
`lake.option_intraday_daily`; that trade now takes profit at 09:30 and the case moved 183,617.68 → 183,044.91.

## 4q. Exposure tab: greeks over time and the capacity curve (`optlab/greeks.py`, `optlab/capacity_curve.py`)

**Purpose:** show what a run was exposed to each day (net delta, gamma, vega, theta, by underlying, against its
drawdown) and how its return degrades as the account grows once fills are capped by volume and pay a calibrated
square-root impact. Both read a finished run; neither changes a result.

**Code:**
- `optlab/engine.py` (marked `# exposure tab`, in the journal snapshot block after the record row): each `marks`
  entry also gets the inputs the leg was marked with (`kind, strike, mult, S, T, r, q, iv`: `T_of`, `r_at`, `qd`,
  `l.iv`), and the snapshot gets `holdings` (real shares, value, raw close per symbol held). Read-only lines.
- `optlab/journal.py`: `frames()` serializes `holdings` like `marks`; `records()` parses it.
- `optlab/greeks.py`: `legs_frame()` (snapshots → one row per open leg and session), `solve()` (IV and per-share
  greeks), `bs_greeks()` (closed form), `tree_greeks()` (the `binomial.py` CRR tree read at levels 1–2), `compute()`.
- `optlab/capacity_curve.py`: `frictions()`, `points()`, `sweep_extra()` (the capacity columns of every sweep row),
  `half_return()`.
- `webapp/exposure.py`: `GET /api/runs/{id}/greeks`, `GET /api/runs/{id}/capacity` (webapp/API.md "Exposure");
  `webapp/api.py`: the sweep rows' capacity columns and `portfolio.capital` sweepable (marked lines), the router import.
- UI: `webapp/frontend/src/components/exposure/` (`ExposureTab`, `GreeksCard`, `CapacityCard`, `capacityStore`,
  `exposureApi`), mounted with marked one-liners in `results/Results.tsx`, `portfolio/PfResults.tsx` and the tab
  unions in `store.ts`.

**Greek conventions** (per leg: per-share greek × side × qty × 100 × mult; long positive, a short put has + delta):
| Series | Definition |
|---|---|
| `delta_shares` | contracts × 100 × deliverable × Δ, plus shares held |
| `delta_usd` | `delta_shares` × the underlying's raw close (stock: its value = real shares × raw close) |
| `gamma_shares` / `gamma_usd_1pct` | Γ per $1 / the change of $ delta for a +1% move: Γ_shares × S × 0.01 × S |
| `vega_usd` | P&L for +1 vol point (∂V/∂σ × 0.01) |
| `theta_usd` | P&L for one calendar day passing (∂V/∂t / 365; T is calendar days / 365 like the engine) |
- Inputs are the run's own: S = the raw close the engine marked with, T = `max(calendar days to the leg's expiry,
  0.5) / 365`, r = the Treasury curve interpolated at the DTE (`rate_match` 'expiry'; else the short rate), q = the
  trailing-12-month dividend yield (SPX: SPY's).
- IV: re-solved from each session's `mark / mult` (bar or model mark) with `bs.implied_vol` (exactly the engine's daily
  refresh: `summary.iv_vs_engine_max_abs` = 0 on bar legs), or `binomial.implied_vol` on projected discrete dividends
  with q = 0 when `pricing_model` is binomial (index: continuous q). Stale marks (no bar that session) carry the leg's
  last solved IV (re-solving a stale price against a moved spot invents a vol move). A mark the model can't price
  (a deep ITM close below intrinsic, near expiry) uses the leg's last IV, else the engine's (selection) IV, else
  intrinsic-limit greeks (Δ ±1 in the money, the rest 0). Counted per session: `stale`, `model`, `no_iv`, `carried`,
  `intrinsic`; the UI shows them as bars under the chart and lists the no-IV legs.
- Binomial greeks: delta and gamma from tree levels 1–2, theta = (V(level 2 middle) − V0) / 2dt, vega from a ±1 vol
  point bump of the tree price (CRR prices wiggle with σ: vega is within ~3% of BS on calls, median).

**Capacity assumptions** (also on screen: "Capacity under a square-root impact model calibrated from minute bars; no
quote data yet"):
- Every point re-runs the saved config at another starting capital with `max_volume_pct` 0.10 and `impact_coef` fixed:
  the latest `cache/calibration/calibrate-*.json` `suggested[class].impact_coef` when one exists, else the §4m values
  (equity 0.004, etf 0.001, index 0). Class from `calibrate.classify()` (security_master.quote_type). One coefficient
  per run: an overlay over several classes takes the largest. `fee_pct` / `slippage_pct` stay as the run set them.
- Points: 8 log-spaced from capital ÷ 4 to capital × 100 (at most $100M), with the low end raised until the median
  entry is ≥ 5 units (`MIN_UNITS`): below that, floor() lot rounding, not capacity, sets the return (default SPY run:
  3 contracts at $150k, so it starts at $250k; a frictionless $250k run gives the same +5.51% CAGR as the capped one).
- "Small-account return" = CAGR at the lowest point; the marker = the capital where CAGR first falls to half of it,
  interpolated in log capital. `capped_share` = contracts the cap cut / contracts the sizing rule wanted;
  `impact_share` = impact / (P&L + impact) (portfolio: also over the options P&L).
- Streaming: the UI sends one `POST /api/sweep` (`param` capital) or `/api/portfolio/sweep` (`portfolio.capital`) per
  point; Stop aborts the request in flight client-side (the server finishes that one backtest) and sends no more.

**Invariant:**
- Recording the inputs never changes a result: 65/65 baselines unchanged, journal residuals included.
- Σ over symbols of `by_symbol[s][g]` = `total[g]` every session; `total.delta_usd` = `option_delta_usd` +
  `stock_delta_usd`; on a bar leg `iv_solved` = the engine's `iv` (BS runs).
- A capacity point at the run's own capital with the frictions on reproduces the run up to the frictions (SPY default
  at $150k: CAGR 4.03%, impact $4.89 as in §4m's table).

**Check:**
```bash
curl -s localhost:8600/api/runs/<id>/greeks | jq '.summary'
curl -s 'localhost:8600/api/runs/<id>/greeks?date=2024-11-18' | jq '.legs[0]'
curl -s localhost:8600/api/runs/<id>/capacity | jq '{points, frictions, estimate}'
```

**Expected (lake snapshot 41477, 2026-11-09):**
- Default SPY run: 500 sessions, 448 leg-days all bar marks, 3 with no IV from the mark (deep ITM puts 2–8 days
  before expiry priced below intrinsic: SPY250321P00584000 on 2025-03-13 at 31.19 vs intrinsic 32.58; IV carried);
  $ delta 0 to $211k (avg $51k); 0.02 s. tech5 xcap30 (`risk-tech5-xcap30`): 695 sessions, 2,811 leg-days (5 stale on
  2024-02-02: the lake has no option bars that session; 2 no IV), $ delta up to $1.44M of which $1.30M stock; 0.07 s.
  `amer-spy-put` (binomial): 0.41 s, 6 no-IV leg-days.
- Hand check (default SPY run, 2024-11-18, SPY241220P00577000 × −4): lake close 5.07 (`option_bars_clean`), SPY raw
  close 588.15, 32 days → T 0.087671; r = 0.047 + 2/31 × (0.0465 − 0.047) = 0.046968 (`rates_daily` r_1m / r_2m); q =
  7.005565 / 588.15 = 0.011911 (trailing dividends); IV 0.149460 reprices to 5.0700; d1 = 0.52407, N(−d1) = 0.30011,
  e^(−qT) = 0.998956 → Δ = −0.29980 (server −0.299800); position delta +119.92 shares, $70,530.95.
- Capacity, default SPY run (ETF, impact 0.001; 8 points, 4.7–5.6 s warm, ~0.6 s each; estimate shown 15 s):

  | Capital | CAGR | Sharpe | Max DD | Capped | Avg participation | Impact |
  |---|---|---|---|---|---|---|
  | $250k | +5.51% | 0.46 | −17.8% | 0% | 0.9% | $11 |
  | $450k | +5.23% | 0.41 | −19.7% | 0% | 1.4% | $28 |
  | $810k | +5.33% | 0.41 | −20.0% | 0.2% | 2.4% | $64 |
  | $1.4M | +5.05% | 0.39 | −20.0% | 5.2% | 3.4% | $122 |
  | $2.6M | +2.90% | 0.26 | −20.2% | 17.9% | 4.4% | $220 |
  | $4.7M | +2.24% | 0.24 | −16.9% | 34.8% | 5.1% | $341 |
  | $8.4M | +3.28% | 0.46 | −9.6% | 50.0% | 5.6% | $464 |
  | $15M | +3.72% | 0.70 | −5.4% | 59.2% | 6.2% | $738 |

  Return halves at ~$3.0M (between $2.6M and $4.7M). Past ~$5M CAGR climbs back: the cap cuts most contracts, so the
  account runs far below its 30% buying-power target and the 2025 drawdown hurts less (max DD −5.4%). Impact stays
  ≤ 0.2% of P&L at 0.001: the volume cap, not impact, limits SPY. The linear estimate (§4k) says p5 $654k.
- tech5 xcap30 (equity, 0.004; $830k → $50M, 36 s): CAGR +28.7% → +14.9%, never below half (14.35%) up to $50M;
  capped 2% → 77%; impact $266 → $5,435 (0.2% of the options P&L at $16M).

**Failure signatures → cause:**
- 409 "no greek inputs per leg" → a sidecar written before 2026-11-09 (re-run the config).
- A greek series flat at 0 with legs open → S missing for the symbol (`S` None in marks: the underlying has no close),
  or every IV unsolvable (look at `counts.intrinsic`).
- `iv_vs_engine_max_abs` > 0 on a BS run → the greeks' inputs drifted from `T_of` / `r_at` / `qd` in the engine.
- A capacity curve whose lowest point trades nothing → `median_entry_units` from trades without `qty`; pass `lo`.
- Every point identical → the sweep body lost the overrides (check `request.body.config.max_volume_pct`).

## 4r. VIX-stepped sizing (`Config.vix_steps`, `Config.vix_tranche`; JSON only)

**Purpose:** size short-premium books by a target total margin that steps with the VIX, the rule of
`research/spx_put_income` / `spx_put_defense` (S1: 20/25/30/35% at VIX < 15 / 15-20 / 20-30 / ≥ 30), without a
custom simulator. Off by default (`null`).

**Config:** `"vix_steps": [[15, 0.20], [20, 0.25], [30, 0.30], [null, 0.35]]` (rows `[upper, fraction]`, the first
row with VIX close < upper wins, the last row's upper is null), `"vix_tranche": 0.3333` (optional), `sizing:
"bp_pct"` (required; not a covered call). `bp_pct` is ignored for new entries while `vix_steps` is set.

**Rule (step 4, `size_ext()` in `simulate()`):** target T = min(row fraction, `max_bp_util`) × (equity − money
market), from the entry session's VIX close (`lake.market_regime_daily` via `Store.regime`; no close → entry skipped
"vix_steps: no VIX close"). Used U = Σ open options requirement (including entries and rolls already opened that
session) + stock initial requirement. Budget B = max(`vix_tranche` × T, one contract's requirement) (no tranche: T).
Contracts = floor(min(B, T − U) / requirement per contract), then the usual caps (`max_contracts`, `max_bp_util`
room, exposure, volume). **VIX falls:** nothing is cut; while U ≥ T entries skip ("VIX x target y% … reached"),
counted in `vix_target_skips`. `bp_split` is not applied (the target is account-wide).

**Invariant:**
- Off: no code path changes (`acct_on` is False so `margin` is not updated per entry). Suite on 2026-12-06 (`-j 1`,
  snapshots 66398-66406): 66 of the 69 pre-existing cases pass. The two box Sharpe drifts (§10) and a new miss,
  `pf-acwi-aapl-fund-fees` `fund_expenses` 9,173.83 → 8,600.47 (`avg_expense_ratio` 0.00191 → 0.00179, final equity
  unchanged; a portfolio with no options), fail the same way on the unchanged HEAD code (snapshot 66407): lake
  data, not this feature. Expect not edited.
- After every new entry: options requirement + stock initial ≤ T (+ one contract when U was below T by less than one,
  never past `max_bp_util`).
- The journal's `entry` decision carries `ext_sizing` {vix, target_pct, target, tranche, requirement_used,
  budget_base, budget, ceiling, qty_sized}.

**Check:** `uv run python -m optlab.cli check -k ext-vix -v`;
`uv run python -m optlab.cli journal checks/baselines/ext-vix-steps-spy16.json --date 2024-12-30 --kind decision -v`.

**Expected (snapshot 66396, 2026-12-06), `ext-vix-steps-spy16`** (SPY 16Δ weekly ~45 DTE (35-55, any expiry),
TP 50%, close at 21 DTE, $100k = the study's $1M in SPY × 10 units, PM 15%, cap 35%, 2% slippage + 1% fee):
109,057.44, 73 trades, 74 VIX-sized entries, 2025-03 realized −2,034.35 / cash −1,894.67 / economic −1,847.67.
Hand check 2024-12-30: VIX 17.40 → 25%; equity 105,283.72 → T 26,320.93; U 19,896.00; B = 26,320.93 / 3 =
8,773.64 → min(8,773.64, 6,424.93) / 5,092.63 per contract = 1 contract.

**Parity with `research/spx_put_defense`** (`defense.py`, base 16Δ; study $ = Optlab × 10): 71 of 71 study trades
have the same contract, entry and exit date. The study withdraws realized cash above $1M at each month end, Optlab
compounds, so Optlab sizes larger later (4 trades with more contracts, 2 extra entries, e.g. 2024-12-30: study room
< one unit). With `"premium": "money_market"` (realized P&L kept out of sizing) every trade and quantity matches and
the monthly realized P&L agrees within $6 (fees on the mark vs the fill, the study's $0.05 minimum slippage):

| window | study realized / cash / economic per month | Optlab reinvest | Optlab money_market |
|---|---|---|---|
| TRAIN 2024-02..2025-06 | 4,536 / 4,741 / 4,530 | 5,334 / 5,540 / 5,328 | 4,535 / 4,740 / 4,528 |
| HOLDOUT 2025-07..2026-12-03 | 4,978 / 5,269 / 5,092 | 5,515 / 6,096 / 5,742 | 5,167 / 5,748 / 5,394 |

HOLDOUT money_market: one trade differs (2026-03-30, 3 vs 2 units): the money market pays a realized loss out of the
swept balance first, the study's withdrawn cash is gone, so after the March 2026 loss the study sizes on less.

**Failure signatures → cause:** every entry skipped "no VIX close" → `Store.regime` not loaded (a test store);
entries far above the target in one session → `margin` not updated per entry (`acct_on`); a pre-existing case
moved → `size_ext()` ran with `vix_steps` null.

## 4s. Rolls at a fixed DTE, same strike (`Config.roll`; JSON only)

**Purpose:** the study's "roll unprofitable puts at 21 DTE to ~45 DTE, same strike" rule, with roll chains tracked
and three monthly P&L views. Off by default. A second roll rule next to `roll_on` (§4g; setting both is an error).

**Config:** `"roll": {"at_dte": 21, "when": "unprofitable" | "always", "target_dte": 45, "dte_range": [30, 60],
"same_strike": true, "max_rolls": 3}` (omitted keys take these defaults; `max_rolls` null = no cap). Short put /
Short call only; needs 0 ≤ `at_dte` < `dte_range[0]` ≤ `target_dte` ≤ `dte_range[1]`; not with `max_volume_pct`.

**Rule:** step 2, after TP/SL and before the time exits (`try_sroll()`), on any close before expiry with calendar
DTE ≤ `at_dte` and rolls < `max_rolls`:
- `unprofitable` = the buy-back incl. slippage (cost to close + `slippage_pct` × mark) ≥ the position's entry credit
  (net of entry slippage). Not unprofitable → no roll; the normal exits apply (`exit_at_dte` 21 closes it).
- New leg (`sroll_pick()`): expiries with a bar that session (close > 0, any volume; monthly only when
  `monthly_only`) and DTE in `dte_range`, nearest `target_dte`, the earlier on a tie; then the same strike with a
  close that session, else the nearest listed strike below it (put; above it for a call): `strike_changed`
  (event text, trade column, journal evidence). `same_strike: false`: the normal delta selection at `target_dte`
  in `dte_range`. No contract → closed, exit reason `roll failed: no contract`, stat `rolls_failed`.
- The old position closes at the close (exit reason `roll`); the new one opens in step 4 of the same session before
  scheduled entries, at the same contracts, outside `vix_steps` / `after_loss` / `max_open` / `dd_pause_pct`,
  but capped at the `max_bp_util` room: **roll what fits** (event `roll partial`, stat `rolls_partial`), the rest
  stays closed; no room → `roll skipped … buy-back stands` (`rolls_no_room`).
- Chains: trades carry `roll_chain` (the chain's first pid), `roll_n` (leg number, 0 = original), `entry_reason`
  and `strike_changed`; the journal's fill rows carry `chain` / `leg_no` in `evidence`; roll decisions carry the
  trigger, buy-back, new contract, strikes and the lake source of the new close.
- Monthly views (`Result.options_monthly`, run JSON `options_monthly`, printed by `run`; also on for §4r/§4t/§4u
  runs): `realized` = net P&L of positions closed that month (a roll realizes the old leg), `cash` = premium received
  incl. roll credits − buy-backs − fees, `economic` = realized + change in open marks (= the month's change in
  `options_pnl`), plus `roll_credit`, `rolls`, `rolled_liability_end` (buy-back value of open rolled legs).
  `expect` can test them as `om.<YYYY-MM>.<column>`.

**Invariant:** off → unchanged (no case moves); every `roll` exit is followed the same session by an entry with
`entry_reason` `roll`, the same `roll_chain`, `roll_n` + 1, unless a `roll skipped` event says the buy-back stands;
Σ monthly `economic` = final `options_pnl`; Σ monthly `cash` = option cash flows.

**Check:** `uv run python -m optlab.cli check -k ext-roll -v`.

**Expected (snapshot 66396):**

| Case | Final | Trades | Rolls | Other |
|---|---|---|---|---|
| `ext-roll-spy16-mm` (TRAIN, money_market) | 112,780.73 | 80 | 12 | chain P&L −1,219.73, 1 strike changed, roll credits 14,060.06; 2024-08 realized 921.78 / cash 477.52 / economic 1,176.52 |
| `ext-roll-spy16-holdout-mm` | 113,241.35 | 72 | 9 | 2 strike changed (648 → 645 on 2026-03-06, 733 → 730 on 2026-10-30, as the study), 1 no room |
| `ext-roll-spy16-1m-partial` ($1M, `max_bp_util` 0.26) | 1,122,919.80 | 74 | 12 | 3 partial (2025-03-14: 8 of 12) |
| `ext-roll-always-delta-mm` (`always`, `same_strike` false, max 1) | 110,199.39 | 84 | 15 | 3 for credit |

- Parity (`defense.py` `uroll` 16Δ, money_market): TRAIN all 79 study trades reproduced (contract, dates, units),
  realized 7,326 vs 7,205 a month (one extra Optlab entry 2024-08-12: the money market absorbed the August roll
  losses; sized on 99,932.77 → room 4,036 ≥ 3,849.85 per contract), cash 7,532 vs 7,411, economic 7,320 vs 7,199;
  HOLDOUT 72 of 72 trades, 6,949 / 7,530 / 7,176 vs 6,951 / 7,532 / 7,177. Reinvest (no money market): TRAIN 8,381,
  HOLDOUT 7,550.
- Hand check, chain #24 (`ext-roll-spy16-mm`, raw `option_bars_clean` closes): SPY240823P00533000 sold 2024-07-08
  at 2.27 → credit 2.2246; 2024-08-02 (21 DTE) close 9.61 → buy-back 9.8022 ≥ 2.2246; P&L (2.2246 − 9.8022) × 100 −
  2.27 − 9.61 fees = −769.64. Listed expiries that session at 35/42/49/59 DTE → 2024-09-13 (42); strike 533 closed
  12.56 → credit 12.3088; TP 2024-08-13 at 5.74 → 5.8548 ≤ 6.1544; P&L 645.40 − 12.56 − 5.74 = 627.10. Chain −142.54.

**Failure signatures → cause:** a roll into the same expiry → `dte_range[0]` ≤ `at_dte` (validation); many
`strike_changed` → the strike grid of the target expiry is coarse (weeklies vs monthlies); a roll exit without its
entry and no `roll skipped` event → step 4 dropped the `roll_q` group.

## 4t. Martingale and anti-martingale sizing (`Config.after_loss`; JSON only)

**Purpose:** scale each new entry's budget by the current losing streak. Off by default.

**Config:** `"after_loss": {"mode": "martingale" | "anti", "factor": 2.0, "reset": "win" | "step", "cap_bp":
0.35, "max_steps": null}`; `sizing: "bp_pct"`.

**Rule:** a **loss** = a closed position with net P&L (after fees) < 0; with rolls (§4s / §4g) the whole chain is one
result, counted when it ends (its legs' P&L summed). n = consecutive losses (capped at `max_steps`). A win (> 0)
resets n (`win`) or lowers it by one (`step`); exactly 0 leaves it. Budget = B × `factor`^n (martingale) or
B / `factor`^n and at least one contract (anti), B as in §4r (with `vix_steps`) or `bp_pct` × (equity − stock
initial requirement). **With `vix_steps`:** anti keeps the VIX target as the ceiling; martingale replaces it with
`cap_bp` × equity (null: only `max_bp_util`), so a martingale book can exceed the VIX target even at n = 0, as in the
study. Rolls and re-entries are never scaled. Stats: `loss_streak_max`, `loss_streak_end`,
`after_loss_scaled_entries`, `results_lost`, `results_won`.

**Invariant:** off → unchanged; martingale entries keep options requirement ≤ `cap_bp` × equity; anti entries ≥ 1
contract while room is left.

**Check:** `uv run python -m optlab.cli check -k ext-martingale -k ext-anti -v`.

**Expected:** `ext-martingale-spy16-mm` 112,271.96, 72 trades, streak max 3, 8 scaled entries, 12 losses / 60 wins;
`ext-anti-spy16-mm` 105,722.46, 72 trades, 9 scaled. Parity (`defense.py` `mart` 16Δ): TRAIN all 72 trades match on
contract and dates, 71 on units, realized 7,021 vs 6,821 a month (2024-08-05: 5 vs 4 units, the money market again
absorbed the 2024-08-02 loss); HOLDOUT 70 of 70 and 6,464 vs 6,465 (cash 7,045 vs 6,756: one Nov 2026 entry of 2
vs 1 still open at the end). Reinvest: TRAIN 8,449, HOLDOUT 5,327 (larger martingale size into the March 2026 loss).
Hand check 2025-01-13: losses on 2025-01-10 (−423.88, −104.40) after wins → n = 2 → × 4; VIX 19.19 → 25% of
99,776 = 24,944; B = 8,314.67 × 4 = 33,258.67, ceiling 0.35 × 99,776 − 11,857.43 used = 23,064.17 → 4 contracts at
4,661.08 (the study: 40 SPY = 4 units); the 2025-01-15 take profit resets n, 2025-01-21 is × 1.

## 4u. Scenario-grid portfolio margin (`Config.pm_grid`; JSON only)

**Purpose:** the portfolio-margin requirement as the worst loss over a grid of underlying moves × implied-vol shifts,
instead of `pm`'s ±`pm_move` sweep at held IV. Off by default; `margin_model: "pm"` with `pm_grid` null is
unchanged.

**Config:** `"margin_model": "pm", "pm_grid": {"moves": null, "vol_shifts": [0.0], "min_per_contract": 37.5,
"house_move": null}`; in a portfolio run `margin_model` comes from the portfolio and the stock keeps `pm_move`.

**Rule (`grid_requirement()`, `pm_grid_points()`):** each position is repriced with Black-Scholes at S × (1 + move)
and each leg's current IV + shift (floored at 1 vol point; the IV the engine solved from that day's close),
against its value at today's close; requirement = max(worst loss × 100, `min_per_contract` × contracts). A
long-only position is paid in full (premium + worst loss, as `pm`). The account requirement is the sum over
positions (legs of one position net; there is no cross-position offset, which overstates offsetting books).
Default moves: FINRA Rule 4210(g)(2)(F) (the same table as Cboe Rule 10.4): ten equidistant valuation points over
+6% / −8% for high-capitalization broad-based index products (SPX, SPXW, XSP, NDX, NDXP, DJX, OEX, XEO, and here
SPY, QQQ, DIA: grouping ETF options with their index is our interpretation, the rule names index options), ±10% for
other broad-based indexes (RUT, RUTW, MRUT, MID, IWM, MDY), ±15% for everything else; 4210(g)(7)(B): at least
$0.375 × the multiplier (= $37.50) per contract. The rule text names no IV shift, so the default is [0]; brokers
add IV shocks and a house scenario (e.g. `"house_move": -0.15`, `"vol_shifts": [-0.05, 0, 0.05]`).
`data_quality.pm_grid` names the rule used per underlying. Margin calls are the existing check: requirement >
equity → event `margin call` and `margin_call` `liquidate` (largest requirement first) or `flag`; options runs
report `margin_calls`.

**Invariant:** `pm_grid` null → `margin_unit()` unchanged; every position's requirement ≥ $37.50 × contracts.

**Check:** `uv run python -m optlab.cli check -k ext-pm-grid -v`.

**Expected:** `ext-pm-grid-rule-spy` (default SPY 30Δ put, rule grid) 208,396.30, 23 trades, 0 calls (vs `reg_t`
162,277.38: the −8% grid needs about half the Reg-T margin, so 30% sizing doubles the contracts);
`ext-pm-grid-spy-liq` (weekly 30Δ at 90% BP, house −15%, ±5 vol, 2025-H1) 130,119.72, 25 trades, 11 margin calls;
`ext-pm-grid-spy-flag` 130,596.25, 14 trades, 48 call days. Hand check 2025-01-02 (`-liq`): SPY250131P00573000
close 5.22, S 584.64, r 0.0445, q 0.012084, 29 DTE → scipy IV 0.161630; worst scenario −15% with +5 vol: put
74.6126 − 5.22 = 69.3926/share → $6,939.26 per contract = the engine's `requirement_per_unit`; the rule grid alone
(−8%, IV held) is $2,947.72.

## 4v. Quote-based fills on SPX (`Config.quotes = "optionsdx"`, `optlab/quotes.py`; JSON only)

**Purpose:** backtest SPX option strategies 2010-2023 on real 16:00 ET bid/ask (`lake.optionsdx_spx_quotes`, the
ETL's §27) instead of bar closes: crash years included, the spread paid on every fill. Off by default (`quotes`
null): every existing case is unchanged. `option_bars` has no SPX before 2024-03 and the quotes end 2023-12-29, so
the two modes never cover the same session.

**Config:** `"ticker": "SPX", "quotes": "optionsdx", "quote_series": "both" | "pm" | "am"` (default `both`: before
2016 there are few 30-60 DTE SPXW expiries). Not with `trigger: intraday`, `fill_resolution: minute`,
`pricing_model: binomial` or a covered structure. Options runs and, since 2026-12-07, a portfolio overlay (below).

*Portfolio overlay* (`portfolio.quote_overlay_problems()`): the holdings (e.g. SPY) stay on `prices_adjusted`; only
the SPX legs read the quotes, with the same fills, marks, settlement (AM on SET) and stats as an options run. The
overlay's option data starts at `quotes.FIRST` (`portfolio.overlay_start()`, not the bars' `options_start`), so
entries run 2010-01-04..2023-12-29 and the account holds stock only outside that span (coverage warning). Refused:
a covered structure (`Covered call`, `Collar`: SPX is cash-settled and not held), `put_underlyings` other than
'none' (no chain per holding), `put_assigned: hold`, `early_assignment: rule` (European) and a `universe` portfolio.
Margin is the shared account's (stock requirement + options requirement for margin calls; PM `pm_grid` with
`vol_shifts` reprices the puts on the vendor IV); `roll_on`, `roll`, `vix_steps`, `after_loss` and `premium` work
as in an options run. `bp_base: "equity"` (JSON only, default `"excess"`) sizes `bp_pct` / `vix_steps` /
`max_bp_util` on the options' own requirement as a share of equity, on top of the stock's, and still caps the entry
at stock + options requirement ≤ equity (journal sizing evidence `bp_base`, `room`).

**Code:** `quotes.QuoteStore` wraps the SPX `data.Store` (underlying from `silver.index_prices`, VIX, rates, SPY
dividend yield all unchanged, back to 2000) and answers `chains` / `entry_chains` / `paths` / `vol_paths` from the
quote view. `quotes.wrap()` is applied in `engine.run`, `select`, `simulate` and `preview` (one QuoteStore per base
Store and series, so sweeps reuse its memo). Engine hooks are guarded by `qmode` / `cfg.quotes`.

**Rules:**
- *Contracts:* ids are built OCC-style: root `SPX` (AM monthly) or `SPXW` (PM), the **settlement date**, kind,
  strike × 1000. `expiration` = settlement date: AM monthlies dated on their Thursday by the vendor until 2016-08
  settle on the next session (Friday) morning; from 2016-09 the vendor date is the settlement day. Expirations that
  are not sessions are dropped.
- *Selection:* unchanged rules on the quote chain. The mark (`close`) = mid, floored at intrinsic against the
  snapshot's `underlying_last`; IV and delta are Optlab's own Black-Scholes from that mark (same S, curve r and q as
  in bar mode), not the vendor's delta. `min_volume` applies to the vendor's session volume (NULL = 0). A row needs
  a bid (0 allowed) and ask > 0. `quote_series` filters on `settlement_inferred`.
- *Fills:* a short leg sells at the bid, a long leg buys at the ask (entry); on exit shorts buy back at the ask, longs
  sell at the bid (clamped to the no-arbitrage bounds). `slippage_pct` and `impact_coef` apply **on top** (keep 0:
  the spread is real); `fee_pct` is on the fill premium. A short leg with bid 0 never fills: the entry is skipped
  (`no bid: ...`), a same-strike roll fails (closed). A credit structure whose net at the quotes is ≤ 0 while its mid
  credit is > 0 is skipped (`no credit at the quotes`). TP / SL / DTE exits trigger on the executable cost (ask for
  shorts), not on the mid.
- *Marks:* mid (floored). The vendor IV of the day replaces the leg's IV where present (pm_grid reprices with it ±
  `vol_shifts`; `mark_missing: model`, roll delta triggers use it); selection keeps the BS IV from the mid.
- *Missing quote:* a leg without a quote that session (a source gap, or the contract absent) keeps its last mark
  (`quote_missing_leg_days`); an exit (TP/SL/time, also rolls) waits for the next quoted session (`exit_pending`,
  event `exit deferred (no quote)`, `quote_exits_deferred` counts each deferred session); a forced close (margin
  call, stops) on such a day fills at the last mark (`quote_stale_fills`). Settlement needs no quote.
- *Settlement:* SPXW at the settlement session's close (`index_prices`); AM monthlies at Cboe's **SET** (the special
  opening quotation, the official AM settlement value) of that morning: `QuoteStore.am_settle()` reads
  `lake.silver.index_prices` symbol `SET` (2000-01-04 on; the same value as `optionsdx_spx_quotes.settlement_value`
  for AM rows). Fallback, only when Cboe has no SET that session (2020-10-16 among 2010-2023 AM settlements): the
  SPX open, or the prior close when the open is missing or equals it to the cent (2011-2013 stale opens). Each
  fallback counts in `am_settle_proxy` and is listed in `data_quality.am_settle_fallback_dates`
  (`am_settle_fallbacks` = the count). Event `AM settlement` (journal `decision` row, evidence `settlement_value`,
  `how`, `source`, `fallback`) says `settled against SET x` or `SPX open x (fallback: Cboe has no SET for <date>)`;
  the `option_settle` rows cite `index_prices` SET (or the fallback field); `exit_S` of the trade is that value.
  Before 2026-12-07 AM monthlies settled on the SPX open (|SET − open| averages 5.5 points over the 212 settlements).
- *Stats (quote runs only):* `quote_spread_cost` (Σ |fill − mid| × contracts × 100, entries and exits),
  `quote_exits_deferred`, `quote_missing_leg_days`, `quote_stale_fills`, `quote_no_bid_skips`, `am_settlements`,
  `am_settle_proxy`, `pm_settlements`, `quote_gap_sessions` (run sessions inside 2010-01-04..2023-12-29 with no quote
  at all: 2014, 2021-01..06 and 31 more), `quote_sessions_after_data`; `data_quality.quotes/quote_span/...`.
- *Journal:* fills cite `lake.optionsdx_spx_quotes` (contract, quote_date, bid/ask), never the row's other fields.
  License: personal use; never export rows (`--json` run payloads carry fills and marks, not vendor rows; do not
  commit fixtures of real rows).

**Invariant:** `quotes` null → nothing in this section runs (`qmode` false). In quote mode every entry `entry_premium`
of a short put = that day's bid; every non-settlement `exit_cost` of a short put = that day's ask (+ slippage);
with fixed sizing and no take-profit, bid/ask fills minus mid fills ≈ −`quote_spread_cost`.

**Check:** `uv run python -m optlab.cli check -k quotes- -v`; hand check against the view:
```sql
SELECT quote_date, expiration, strike, kind, bid, ask, mid, settlement_inferred FROM lake.optionsdx_spx_quotes
WHERE kind = 'P' AND expiration = DATE '2019-08-30' AND strike = 2860 AND quote_date IN ('2019-07-15', '2019-08-09');
```

**Expected (2026-12-06, lake snapshot ~66706):**

| Case | What | Final equity | Trades | Quote stats |
|---|---|---|---|---|
| `quotes-spx-put-2020` | 16Δ put weekly 45 DTE, TP 50% / 21 DTE, reg-T, 2019-06..2020-06 | 877,011.76 | 44 | spread 17,688.50; missing leg-days 4; gap sessions 3 |
| `quotes-spx-roll-2018` | same-strike roll + vix_steps + after_loss anti + pm_grid, 2017-09..2018-06 | 1,040,041.84 | 9 | 3 rolls (Feb-Mar 2018), roll credits 78,447; 6 PM settlements |
| `quotes-spx-am-expiry` | AM series, monthly 50-wide put spreads held to settlement, 2015-06..2017-06 | 196,612.90 | 21 | 21 AM settlements, 0 SET fallbacks (`am_settle_proxy`) |
| `quotes-spx-no-bid` | 0.003Δ put target, min_volume 0, 2012 | 100,078.50 | 28 | 23 no-bid skips |

`quotes-spx-am-expiry` moved 207,670.90 → 196,612.90 on 2026-12-07 when AM settlement switched from the SPX open to
SET: two of 21 settlements changed, both mornings when SET printed below the open: 2015-08-21 SET 2015.47 vs open
2034.08 (−$3,722) and 2016-01-15 SET 1866.72 vs open 1916.68 (−$7,336, now the full 55-point width). The other 19
settled out of the money either way. The round-3 base 16Δ weekly 2010-2023 is unchanged (2,007,936.25; one AM
settlement, 2014-02-21, out of the money: SET 1841.85 vs open 1841.07); a 2020-08..11 AM run settles 2020-10-16 on
the open (`am_settle_fallback_dates` ['2020-10-16']).

`pf-spy-spx-quotes-overlay` (2026-12-07, snapshot 68905): $1M SPY (PM, `pm_move` 0.15) + 16Δ ~45 DTE SPX put,
`max_open` 1, `roll_on: dte` 21 (`roll_qty: resize`), `bp_base: equity` 35%, `max_bp_util` 0.35, `pm_grid`
`vol_shifts` [0, 0.10] / house −15%, $1.25 per contract, 2018-01-02..2018-06-29: final 1,002,497.73, 8 trades, 8
rolls, options P&L −15,083.25, spread paid 7,245.50, 0 margin calls, peak `bp_util` 0.78 (stock + puts). Hand checks
against the view: SPX180216P02590000 sold 2018-01-02 at bid 9.40 (mid 9.70), 11 contracts =
floor(0.35 × 999,551 / 29,457); bought back 2018-01-26 at ask 1.00 → (9.40 − 1.00) × 1,100 − 27.50 = 9,212.50; the
roll SPXW180309P02750000 sold 2018-01-26 at bid 10.50 × 12, bought 2018-02-16 at ask 46.30 → −42,990.00.

Hand checks (2026-12-06, all equal to the view): SPX190816P02800000 sold 2019-07-01 at bid 15.10, bought 2019-07-12
at ask 6.01; SPXW190830P02860000 sold 2019-07-15 at bid 14.41, bought 2019-08-09 at ask 28.49; SPXW200403P03165000
sold 2020-02-18 at bid 17.50, bought (margin call) 2020-02-27 at ask 218.90; SPXW200424P02275000 sold 2020-03-09 at
bid 50.19, bought 2020-03-16 at ask 194.99; AM spread SPX150821 P2055/P2005 (vendor expiration Thursday 2015-08-20)
opened 2015-07-20 at 9.70 − 5.80 = 3.90, settled 2015-08-21 at SET 2015.47 → 39.53 (the SPX open, 2034.08, gave 20.92).

Full 2010-01-04..2023-12-29 weekly 16Δ put (TP 50%, 21 DTE, 30% BP, reg-T, $1M): 453 trades, final 2,098,471.02,
spread paid 423,643, 81 deferred exit-sessions (mostly the 2014 gap), 407 gap sessions; **11.8 s, 1.4 GB RSS**.
Fixed 2 contracts, no TP: bid/ask 1,399,035.42 vs mid fills 1,499,604.43 (Δ 100,569 ≈ spread paid 100,657).
Mid vs the vendor's `last` on 12-20Δ 35-55 DTE puts with volume: median |last − mid| / mid 5.6% (last is often
stale), median half-spread 1.3% of mid.

**Failure signatures:**

| Symptom | Cause |
|---|---|
| No trades, warning `quotes span 2010-01-04..2023-12-29` | run window outside the quotes (2024+ is `option_bars` mode: drop `quotes`) |
| Entries skipped `no quotes ... (source gap)` | 2014, 2021-01..06 or one of the 31 missing sessions |
| Many `exit deferred (no quote)` in one stretch | a position open into a source gap; it exits at the next quote or settles at expiry |
| AM trade settled far from the 16:00 close | expected: AM settles on the morning SET (event `AM settlement`) |
| `am_settle_proxy` > 0 | no SET row that session (2020-10-16; `data_quality.am_settle_fallback_dates`): SPX open (or prior close) used |
| `data_warnings` `coverage` / `gap` on a quote run | window outside 2010-01-04..2023-12-29 or over 2014 / 2021-H1: expected, see §4w |

## 4w. Data-coverage warnings (`optlab/coverage.py`; run JSON `data_warnings`)

**Purpose:** say, on every options run and single-ticker portfolio overlay, where the option data the run reads is
missing, gapped or thin. Warnings only: the run always goes ahead (no position opens on a session without data).

**Code:** `coverage.safe_check(cfg, days, res)`, called in `webapp/api.py` `run_payload` / `portfolio_payload` (not
for covered calls or multi-name put overlays), so the API, `optlab.cli run` and `run --json` share it.
- *Source:* `quotes` 'optionsdx' → `lake.optionsdx_spx_quotes` (per `quote_series`: 'am' / 'pm' need a row of that
  settlement), no quotes → `lake.option_bars_clean` for the ticker's roots. `SOURCES` also describes 'dolthub'
  (`dolthub_option_quotes`) and 'alpaca' (`options_eod`) with their caveats, for a future quote mode.
- *Coverage:* one aggregate query per source and ticker (the sessions with a usable row), memoized per process for
  `data.MEMO_TTL` (15 min); window = the run's own sessions (`res.daily`).
- *Warnings* (`{kind, source, message, ...}`): `coverage` (any window session without data: first/last, missing,
  pct_missing), `gap` (each run of > 5 sessions without data, at most 8 listed), `match` (target delta/DTE matched on
  < 90% of attempted entries: opened vs skips `no expiry in the DTE window`, `closest X |delta|`, `no X wing strike`,
  `no bid`), `source` (DoltHub thin chains; Alpaca indicative, not OPRA), `error` (the check itself failed).
- *Output:* run JSON `data_warnings`; CLI `WARNING: data coverage` block under the summary; web app banner "Data
  coverage" on the options and portfolio result (`components/results/DataWarnings.tsx`). `optlab.cli` stats
  `data_warnings` (count) and `data_warnings.<kind>` (count per kind) for `expect`.

**Invariant:** never changes a fill, a stat or `warnings`; a lake error yields one `error` warning, never a failed run.

**Check:** `uv run python -m optlab.cli check -k quotes-spx -j 1` (5 cases).

**Expected (2026-12-06, snapshot 67877):** `quotes-spx-coverage-warn` (16Δ put weekly, fixed 1, SPX quotes
2022-06-01..2024-06-28): 1,062,890.50, 75 trades; `coverage` "SPX quotes (OptionsDX) cover 2010-01-04..2023-12-29;
your window ends 2024-06-28: 128 sessions (25%) have no quotes" + one `gap` 2024-01-02..2024-06-28 (124 sessions,
after the source ends). The 4 older `quote-*` cases are unchanged. Cost: ~2 s for the first OptionsDX query, < 1 s
for an option_bars ticker, then memo hits.

**Failure signatures:**

| Symptom | Cause |
|---|---|
| `error`: data coverage check failed | lake unreadable / bad ticker; the run itself is fine |
| `coverage` on a bars-mode run before 2024-02 (SPX before 2026) | expected: option_bars start there |
| `match` warning, coverage 100% | the chain is thin on those sessions (SPX bars before 2026-01-30) or `max_delta_miss` is tight |
| No banner on a run with gaps | an old saved run (before 2026-12-06) has no `data_warnings`; re-run it |

## 5. Web API (`webapp/api.py`, `webapp/server.py`)

**Purpose:** a JSON API plus the built SPA on one port.

**Code:**
- Routes:
  - `:716` meta, `:747` symbols, `:753` ticker, `:758` refresh;
  - `:773` preview, `:821` backtest, `:826` sweep;
  - `:861`/`:882`/`:888` portfolio preview, backtest and sweep;
  - `:930`–`:976` runs (list, get, delete, regimes, trades.csv, rebalances.csv);
  - `:994` SPA fallback.
- `:114` `clean()`: JSON sanitizing (NaN → null, ±inf → null meaning "unlimited").
- `:614` `save_run()`: writes `results/webapp/<id>.json` and the index, and indexes the run in the analysis store.
- `:166` `get_store()`: one `Store` per ticker, behind a lock.
- `webapp/server.py`: `--host 0.0.0.0` (the user chose LAN-open; there's no auth), `--port 8600`, `--preload SPY`.

**Invariant:**
- Engine endpoints are sync handlers, so they run in the threadpool and never block the event loop.
- Invalid settings → 400 with `detail`; an unknown ticker or run → 404.
- `/api/backtest` with an empty config reproduces §2.

**Check:**
```bash
curl -s -X POST localhost:8600/api/backtest -H 'content-type: application/json' -d '{"config":{},"label":"check"}' \
 | python3 -c "import json,sys; r=json.load(sys.stdin); print(r['id'], round(r['stats']['final_equity'],2), r['stats']['trades'])"
curl -s -o /dev/null -w "%{http_code}\n" localhost:8600/api/ticker/ZZZZQ          # expect 404
curl -s -o /dev/null -w "%{http_code}\n" localhost:8600/                          # expect 200 (SPA)
```

**Expected:** `162277.38 23`, then `404`, then `200`. The check run is saved; delete it with `curl -X DELETE localhost:8600/api/runs/<id>`.

**Failure signatures → cause:**
- 200 on `/` but the UI is old → `dist/` wasn't rebuilt (`npm run build`).
- 500 on the first request for a new ticker after about 15 s → look in `logs/webapp.log`; usually no prices, or a lake attach error from `backtest/.env`.
- The port is busy → an old server is still running. Kill it by port (see §0).
- The runs list has an entry but GET returns 404 → `index.json` and the run files diverged. The index is rebuilt from the files on read.

## 5b. Market section (`optlab/market*.py`, `GET /api/market/<tab>`)

**Purpose:** the third mode: a read-only dashboard of the US market in 9 sub-tabs, deep-linkable as
`#/market/<tab>` (`#/market` opens Today, the default since 2026-12-06):

| Tab | Shows now | Planned (placeholders on the page) |
|---|---|---|
| `today` | as-of per source; regime (VIX, VIX/VIX3M, 30-day skew, 2010+ percentiles; Cboe equity and SPX put/call with their own-history percentiles, context); SPX 16Δ put study line for today's VIX bucket; Signals box (`optlab/signals.py`); changes: unusual volume, new insider clusters, holdings' earnings / ex-div in 14 days | |
| `ideas` | one trade card per holdings-screener row: price/quote, ex-div / earnings / spread / coverage flags, similar-setups analogs, Backtest this | |
| `overview` | state band, 6 tiles, headline row linking to the other tabs (incl. Cboe equity and SPX put/call cards), **What happened next** | |
| `equities` | index chart, index scorecard, sector/style/cross-asset ETF table, relative-strength ratios, sector rotation map (RRG), seasonality (months, holidays, weekdays) | |
| `breadth` | breadth-vs-index takeaway, 6 percentile tiles, % above 50/200-day + SPX, A/D line vs SPX, new highs − lows, McClellan oscillator + summation, universe size | |
| `volatility` | VIX term structure, 1Y gauges, VIX + percentile, VIX/VIX3M, implied vs realized, VVIX/SKEW, implied correlation / dispersion + basket, SPY 30-day put skew vs SKEW; VIX-option put/call (Cboe, 2006-); skew by source (OptionsDX SPX 2010–2023, DoltHub SPY, Alpaca snapshots, SPY trades): 30-day skew / ATM IV, ATM IV vs realized | |
| `options` | IV-rank distribution, history, key ETFs, movers, put/call ratios (lake 2024-, and Cboe TOTAL/EQUITY/ETP/INDEX 2003- with the open-interest ratio 2019-), unusual volume, dealer gamma (GEX); SPX put/call volume ratio by source (Cboe statistics to the latest session, Cboe archives back to 2003, OptionsDX quotes 2010–2023); bid/ask spread by source; latest SPY/SPX chain snapshot | |
| `events` ("Rates & events") | Treasury curve, yields and slope, macro calendar, event-day moves vs normal days, priced for the next release; earnings season (SEC 8-K releases vs Yahoo per week, S&P 500 next 14 days, delisted coverage) | |
| `sentiment` | Cboe equity / total put/call (2003-); insider buying (weekly, buyers by role, sellers without a 10b5-1 plan; cluster buys with roles, CEO/CFO, plan buyers), analyst activity (sectors, weekly, top names), news pulse | |

**Code:**
- `optlab/market.py`: the core. SQL used by several tabs (`HISTORY_SQL`, `EPISODES_SQL`, `_returns_sql()`,
  `VOLSTATS_SQL`, `TERM_SQL`, `CURVE_SQL`, `BREADTH_SQL`, `HIST_SQL`, `MOVERS_SQL`, `KEY_IV_SQL`, `EVENTS_SQL`) in
  `SHARED`; `shared(name)` runs one and memoizes it under `('market_q', name)`; `parallel(jobs)` runs SQL strings or
  callables in threads (one cursor each); `memo(key, fn)` and `invalidate()`; `cols()`, `records()`, `meta()`;
  `_state()` writes the headline; `build()`/`market()` = the legacy one-payload `/api/market`.
- `optlab/market_tabs.py`: the registry. `TABS` lists all 9; `get(tab, refresh)` imports `optlab.market_<tab>` and
  memoizes `build(data.q)` under `('market_tab', tab)`; `prebuild()` builds them in `TABS` order, today first.
- `optlab/market_<tab>.py`: one module per tab, each `build(q) -> dict` (`q` = `data.q`, READ_ONLY).
- `optlab/market_overview.py`: also "What happened next" (`MATCH_SQL` and the aggregates on its frame).
- `optlab/market_cache.py`: the incremental local cache (`backtest/cache/market/`) for the two panels that have no
  matching gold table yet (breadth, the implied-correlation basket); every other heavy history is a lake gold table.
- `webapp/api.py` `market_tab()` (`GET /api/market/{tab}`, 404 on an unknown tab) and `market_dashboard()` (legacy);
  `webapp/server.py` `warm_market()` runs `market_tabs.prebuild()` at start.
- Frontend `components/market/`: `Market.tsx` (tab strip + hash routing, never edited for a panel), `tabStore.ts`
  (zustand: per-tab fetch, `refresh()` for the TopBar ↻ button), `kit.tsx` (building blocks, usage in its header),
  `tabs/registry.ts` (the 9 tabs, order = strip), `tabs/<Tab>.tsx` (one per tab, its payload type inside).
  `store.ts` only routes `#/market/...` to the Market mode (its old `market`/`loadMarket` fields are unused).

**Memo and refresh:** each tab payload and each shared query is kept 15 min (`MEMO_TTL`). `?refresh=true` calls
`market.invalidate()`, which makes every Market memo stale (tabs, shared queries, legacy payload), then rebuilds the
requested tab; other tabs rebuild on their next request. The ↻ button refreshes the open tab and drops the other
tabs' client copies. A tab's data is fetched the first time the tab is opened; the server has usually prebuilt it.

**What happened next** (`market_overview.py`): every SPX session from 2000-12-29 (once a 252-session high exists) is
labelled on 4 dimensions in SQL over `lake.market_regime_daily`: `vix_pct_252` bucket (< 25, 25–75, 75–90, ≥ 90),
VIX/VIX3M (≥ 1 backwardation; null before 2006-07-17), SPX vs its 200-session average, SPX vs its 252-session closing
high (within 5%, 5–10%, 10–20%, ≥ 20%). Sets: `all` (4/4 match the newest session), `three` (≥ 3), `two` (≥ 2),
`base` (all sessions). Episodes: gaps-and-islands on the session number, gaps of up to `GAP` = 5 sessions bridged,
measured from the first day. Forward SPX price returns over 5/21/63/126 sessions (`lead()`), worst close vs entry in
the next 21/63 sessions, VIX 21 sessions later. `MATCH_SQL` returns one row per (set, matching session); the stats,
risk, histogram and episode list are DuckDB aggregates over that registered frame. "Backtest this" is enabled only when
every condition maps to an `engine.Config` guard rail; today the builder has `vix_pct_max` and `require_contango`
only (§3), so the button is disabled and lists what's missing.

**Invariant:**
- Read-only: only `data.q()` on the READ_ONLY attach; the local cache is the only thing written, under `backtest/cache/`.
- SQL computes every number; Python reshapes. `as_of` equals the newest `market_regime_daily` session.
- The newest SPX index row's `r1d` equals `market_regime_daily.spx_ret` on that session.
- Market mode never touches the backtest state: the default options run still gives the §2 baseline.

**Check:**
```bash
for t in overview equities breadth volatility options events sentiment; do
  curl -s -o /dev/null -w "$t %{http_code} %{time_total}s\n" localhost:8600/api/market/$t; done   # 200 each, < 0.2 s warm
curl -s -o /dev/null -w "%{http_code}\n" localhost:8600/api/market/bogus                          # 404
curl -s localhost:8600/api/market/overview | python3 -c "
import json,sys; w=json.load(sys.stdin)['next']; print(w['today']); print([(s['id'],s['days'],s['episodes']) for s in w['sets']])
print([(x['h'],x['n'],x['median']) for x in w['stats'] if x['set']=='all' and x['basis']=='episodes'])"
curl -s localhost:8600/api/market/equities | python3 -c "
import json,sys; d=json.load(sys.stdin); s={r['symbol']:r for r in d['etfs']+d['indexes']}; print(d['as_of'], s['SPX']['ytd'], s['SPX']['dd_52w'], s['XLK']['r1m'])"
```
Spot-check What happened next with the `stock-lake` MCP `query` tool (independent of `MATCH_SQL`):
```sql
-- one episode's forward returns (from index_prices, not the regime view)
WITH p AS (SELECT trade_date, close, lead(close,21) OVER (ORDER BY trade_date) c21, lead(close,63) OVER (ORDER BY trade_date) c63
           FROM lake.silver.index_prices WHERE symbol='SPX' AND close > 0)
SELECT trade_date, c21/close-1 f1m, c63/close-1 f3m FROM p WHERE trade_date IN (DATE '2007-03-05', DATE '2007-07-27');
-- the all-4 day count and the base 1M median
WITH r AS (SELECT trade_date, spx, vix_pct_252, vix_term, spx_vs_sma200, row_number() OVER (ORDER BY trade_date) rn,
                  spx / max(spx) OVER (ORDER BY trade_date ROWS 251 PRECEDING) - 1 dd,
                  lead(spx,21) OVER (ORDER BY trade_date) / spx - 1 f1m FROM lake.market_regime_daily WHERE spx > 0)
SELECT count(*) FILTER (WHERE vix_pct_252>=0.9 AND vix_term>=1 AND spx_vs_sma200>=0 AND dd<=-0.05 AND dd>-0.10 AND rn>=252) all4,
       median(f1m) FILTER (WHERE rn>=252) base_med_1m FROM r;
```

**Expected (baseline, as of 2026-11-06, snapshot ~36020):**
- Legacy numbers unchanged: VIX 25.64; SPX YTD +7.762%, 52-week drawdown −5.654%, r1d +0.315%; XLK 1M −16.705%;
  IV-rank breadth 1,218 names, share ≥ 80 = 6.24%, ≤ 20 = 10.76%; 10Y 4.86%; headline "Elevated-volatility pullback in an uptrend".
- What happened next, today = VIX 95th pct (≥ 90), backwardation (1.04), SPX +0.7% vs 200-day, −5.65% from the high (5–10%):
  `all` 65 days / 18 episodes (17 with a 1M outcome; current episode from 2026-11-05), `three` 235 / 56, `two` 969 / 99,
  base 6,502 sessions. `all` episodes: 1W/1M/3M/6M median +0.02% / +2.94% / +3.80% / +9.69%, % up 53/65/71/88;
  base median +0.32% / +1.26% / +3.23% / +5.75%. Spot checks: 2007-03-05 1M +4.632%, 3M +12.012%; 2007-07-27 1M
  +0.537%, 3M +3.801%; all-4 days 65; base 1M median +1.261% (n 6,481).
- Timing (fresh process): prebuild overview 1.3 s, equities 3.7 s (cold `prices_adjusted` metadata), the rest ≤ 0.3 s
  (~5.7 s for all 7). `?refresh=true`: overview ~0.5 s, equities ~1.2 s, others ≤ 0.35 s. Memo hit: ≤ 0.02 s for small tabs,
  ~0.07–0.18 s for the tabs that ship daily history (JSON cleaning). What happened next itself: ~0.4 s.
- Playwright at 1440x900 and 390x844, both themes, every `#/market/<tab>`: no console errors, `scrollWidth` = `innerWidth`
  (wide tables scroll inside their card), the selected tab matches the hash, `#/market` selects Overview.

**Failure signatures → cause:**
- `as_of` lags `lake.sessions` by more than one session → `market_regime_daily` wasn't rebuilt (`derive.py`/`morning.sh`); see `docs/DEBUGGING.md` §11.
- One ETF row's `date` older than `as_of` → `prices_adjusted` is missing that symbol's newest bar; its returns are as of its own date.
- Numbers are stale after the lake updated → the 15-min memo; ↻ or `?refresh=true`.
- A tab shows "Could not load this tab" → its `build()` raised; the traceback is in `logs/webapp.log` (prebuild logs `market tab <t> prebuild failed`).
- A new tab module isn't picked up → the server imports `optlab.market_<tab>` once; restart the server after adding or editing a module (the frontend only needs `npm run build`).
- What happened next shows the same numbers for `all` and `three` → `MATCH_SQL`'s `k` threshold join was broken; `sets[].days` must grow from all → three → two → base.
- `all`'s n jumps when `term` changes → expected: pre-2006 sessions have no VIX3M, so a 4/4 match can only come from 2006-07 on.
- A cache panel is slow on every request → `market_cache.info(name)['mode']` should say `incremental` after the first build; `full` every time means the version key changes per call (the SQL text must not embed today's date or a random value).
- `TypeError … reading 'coord'` in the browser console → an ECharts `visualMap` on a line series; use `signedAreas()` from `kit.tsx`.
- Market tab missing or the assistant drafts with mode "market" → `AppMode` handling in `store.ts` / `assistant/store.ts` `backtestMode()`.

#### Equities: relative strength, rotation map, seasonality (`market_equities.py`)

- **Relative strength** (`rs`): 8 total-return ratios RSP/SPY, IWM/SPY, QQQ/SPY, IWF/IWD, XLY/XLP, HYG/IEF, SMH/SPY,
  CPER/GLD (`prices_adjusted.close_tr`, 2016+). Per pair: 21/63-session change and ratio vs its 50-session average; one
  wide series (PIVOT), daily for the last 730 days and weekly before. Invariant: `chg_1m` = ratio / ratio 21 rows back − 1.
  Baseline (2026-11-06): IWM/SPY 1M +3.776%, 3M −4.076%, vs 50-day +0.996%; takeaway "1 of 5 risk-appetite ratios … risk-off".
- **Rotation map** (`rrg`): weekly (last session per `date_trunc('week')`), RS = 100·sector/SPY, T = RS / 10-week mean,
  RS-Ratio = 100 + 52-week z-score of T, RS-Momentum = 100 + 52-week z-score of the 4-week change in RS-Ratio; last 9 weeks.
  Open approximation, not the proprietary JdK formula. Baseline: XLK 97.732 / 98.293 (Lagging), XLE Lagging, the other 9
  Leading (tech's fall lifts every other sector vs SPY). Check: a pandas rebuild (`groupby(to_period('W')).last()`,
  `rolling(10/52)`, `shift(4)`) gives the same XLK values to 3 decimals.
- **Seasonality** (`season`): SPX (`silver.index_prices`) month-end returns since 2000, complete months only; MTD vs each
  past year's return over the same number of sessions into the month; closures = weekdays missing from `lake.sessions`
  (multi-day closures grouped by their before/after sessions, named from the date); day of week. Baseline: Nov n 26, mean
  +2.121%, median +2.629%, up 76.92% (pandas `resample('ME')` agrees); Nov 2026 MTD −2.68% after 5 sessions vs +0.82%
  median at this point; holidays: New Year n 23 (2007 Ford funeral merges into it), Other closure n 5, next Thanksgiving
  2026-11-26; Monday n 1,266.
- Timing: cold build ~4–5.4 s (the existing `etf` shared query dominates; rs/rrg ~1 s, season ≤ 0.4 s); `?refresh=true`
  2.0 s; memo hit 0.03 s; payload ~520 KB (rs ~92 KB).
- Failure signatures: a pair missing from `rs.pairs` → one of its ETFs has no `prices_adjusted` rows; all sectors
  in one quadrant is plausible after a big XLK move, not a bug; `holidays` with n doubled for "Other closure" → the
  before/after grouping in `HOLIDAY_SQL` was lost.

#### Breadth (`market_breadth.py`, gold `lake.market_breadth_daily`)

- **Universe** (ETL `market_gold.py`, `UNIVERSE_SQL`): `security_master` with quote type EQUITY/NONE/NULL; out:
  ETF/MUTUALFUND, any `silver.fund_profiles` symbol (the old local cache read bronze `fund_profiles`: the same 5,714
  symbols on 2026-11-29), NULL quote type on ARCA/BATS, warrants/units/rights/preferred/notes/fund/ETF/SPAC name patterns,
  industry 'Shell Companies', NASDAQ 5-letter W/U/R, symbols not `[A-Z]{1,5}(\.[A-TV-Z])?`. Per session: traded, raw close
  ≥ $5, 20-row average close·volume ≥ $1M. Prices start 2016-01-04, so nothing before 2016.
- **Source:** `daily_rows()` reads gold `lake.market_breadth_daily` (one row per session, built by `derive.py`) and
  renames universe → n, advancers → adv, decliners → dec, new_highs → nh, new_lows → nl (n50/above50, n200/above200,
  n252 as is); ~0.3 s. `params.source` / `params.source_rows` show it. Until 2026-11-29 this was the local cache
  `breadth_daily` (`market_cache.incremental`); its file in `cache/market/` is unused now.
- **Series** (`SERIES_SQL`, over that frame): % above (needs ≥ 500 stocks with the window), A/D line = cumsum(adv −
  dec), net highs − lows / n252, RANA = 1000·(adv − dec)/(adv + dec), EMA19/EMA39 in closed form from a zero start,
  oscillator = difference, summation = running sum (= 19·EMA39 − 9·EMA19); osc/summation blank for the first 100
  sessions. Takeaway rules in `_takeaway()` (A/D high ≥ 21 sessions before the SPX high near a high → negative
  divergence; SPX above its 200-day with < 50% of stocks above theirs → narrow).
- **Baseline (2026-11-06, gold, series cut at that session):** n 3,216; adv 1,636 / dec 1,558; above 200-day 48.89%
  (1,516 / 3,101, 28th pct since 2016-10), above 50-day 47.14%; new highs 66 / lows 100 (net −1.10%, 17th pct);
  oscillator +2.78, summation −215.1 (17th pct); A/D line 164,997; SPX high 2026-10-06, A/D high 2026-08-14; universe
  2,538 (first week 2016) → 3,216, range 2,446–4,026. Takeaway "49% of stocks are above their 200-day while the S&P 500
  is 0.7% above its own: … a narrow market" (warn).
- **Why the baseline moved (2026-11-29):** the old numbers came from the stale incremental cache, not from the method.

  | 2026-11-06 | old (cache) | new (gold = fresh full build) |
  |---|---|---|
  | above 200-day | 48.83% (1,509 / 3,090), 27th pct | 48.89% (1,516 / 3,101), 28th pct |
  | above 50-day | 47.12% | 47.14% |
  | new highs / lows, net | 64 / 100, −1.17% | 66 / 100, −1.10% |
  | summation pct | 16th | 17th |
  | A/D line | 165,653 | 164,997 |
  | universe first week / range | 2,479 / 2,391–3,836 | 2,538 / 2,446–4,026 |

  The cache's incremental runs read 420 days back, which drops symbols whose last 200/252 bars span more than that,
  and its older sessions kept the values of the run that wrote them (before later price history loaded). Gold was
  fully rebuilt on 2026-11-28 and equals a fresh `daily_sql(None)` full build; n, adv/dec, oscillator and summation on
  the day are unchanged.
- **Check:** an independent MCP query for 2026-11-06 (same universe, prev close from 2026-11-05, 200 rows by
  `row_number`) gives n 3,213 / adv 1,634 / dec 1,557 / 48.85% above the 200-day (small gaps = the 20-day dollar-volume
  window). pandas `ewm(alpha=0.1/0.05, adjust=False)` on a zero-prepended RANA gives the same oscillator (41.59, 0.55,
  2.78 for the last 3 sessions) and summation −215.1; `cumsum(adv − dec)` = 165,653.
- Timing: gold read ~0.3 s; memo hit 0.014 s, payload ~200 KB (daily since 2016).
- Failure signatures: series ends sessions before prices → `derive.py` stopped refreshing `market_breadth_daily`
  (ETL `docs/DEBUGGING.md` §15); universe in single digits on a session → gold built while that session's prices were
  partial (ETL fix: `build_gold.py --full --tables market_breadth_daily`); a jump in `n` with no market reason → coverage change, see the universe chart; summation drifting far from
  19·EMA39 − 9·EMA19 → the EMA seed changed.

#### Volatility: implied correlation / dispersion, SPY put skew (`market_volatility.py`)

- **Implied correlation** (`corr_rows()` → cache `volatility_corr_basket`, the basket per session plus the 60 most
  traded names that have no usable share count, `member = false`): basket = the 50 largest common stocks by
  `shares_outstanding.shares` (filed ≤ session, within 200 days, 3+ filings in 400 days → quarterly filers only, so 20-F
  ADRs drop) × `close_adj`, one listing per issuer, with turnover ≥ 0.05%/day (drops corrupt counts) and an IV30 in
  [0.03, 3]. Cap weights, index IV = SPY `iv_daily.iv30`. ρ = (σI² − Σw²σ²)/((Σwσ)² − Σw²σ²); dispersion = Σwσ − σI.
  Realized = mean of the 55 pairwise 20-session log-return correlations of the 11 sector ETFs (`close_tr`, 2019+).
  Known gaps (no usable share count in the lake): SPCX, TSM, NBIS, SKHY, V, JPM, ASML, BRK.B, XOM.
- **SPY put skew** (`skew_rows()` → gold `lake.spy_skew_daily`, built by the ETL in `market_gold.py` with this method;
  `contracts` → `n`): per session, SPY bars with volume ≥ 1, close ≥ $0.05, 7–75 DTE, OTM with 2% slack; IV/delta by
  Black-Scholes (the ETL's numpy port of `optlab/bs.py`, IVs within ~1e-6; S = raw close, r = curve at DTE, q =
  trailing dividends/close); per expiry IV linear in |delta| at 0.25 and 0.50 (ATM = mean of put and call), then
  total-variance interpolation to 30 days between the nearest expiries in 14–30 and 30–60 DTE.
- **Baseline (2026-11-06):** implied ρ 0.2058 (84th pct since 2024-02, median 0.126; 1M ago 0.071), dispersion +20.2
  vol pts (70th pct), SPY IV 0.2043 vs basket 0.4066, 50 names, top 10 = 66% weight; realized sector ρ 0.297 (20th pct
  since 2019, median 0.47). Skew: put25 0.2485, call25 0.1652, ATM 0.1977, skew +8.34 pts (95th pct, median 4.4),
  put/ATM 1.257 (88th pct), expiries 28/35 DTE, 2,197 contracts; Cboe SKEW 153.55 (79th pct), corr(skew, SKEW) −0.11.
- **Check:** by hand (scipy `brentq` IV per contract, 28 and 35 DTE expiries, same interpolation) → 0.2485 / 0.1652 /
  0.1977 / 0.0834 / 1.2572 exactly; `lake.spy_skew_daily` on 2026-11-06 gives the same (28/35 DTE, 2,197 contracts).
  Gold vs the old `volatility_spy_skew` cache (2026-11-28): all 704 cached sessions within 7e-7, contracts and DTEs
  equal; 29 of ~3,500 rounded history values (and today's `ratio_med`) differ in the 4th decimal. ρ recomputed from
  `shares_outstanding` × `close_adj` and `iv_daily` for the 50
  basket names → 0.2058, dispersion 0.2023, AAPL cap $4,975.4B. numpy 20-row corr of the sector ETFs' log returns →
  0.2970.
- **Timing:** basket cache full build ~20 s, incremental (3-session redo) ~2–6 s; skew = one gold read, ≤ 0.3 s; tab
  `?refresh=true` ~2.5 s; memo hit ~0.04 s; payload ~600 KB (the pre-existing daily history since 2000 is ~575 KB).
- **Failure signatures:** ρ < 0 or > 1 → an outlier single-name IV or a corrupt share count gave a giant weight; check
  `corr.basket` for an absurd `mcap_b`. Implied ρ near 0 in July/October is earnings season, not a bug. A big name
  vanishes from the basket → its `shares_outstanding` filing is older than 200 days. Skew `n` collapses → SPY
  option_bars missing that session. Skew history stops before `as_of` → `derive.py` hasn't rebuilt `spy_skew_daily`
  (`max(trade_date)` there).
- **SPX (quotes), 2010–2023** (`spx_skew_rows()` → `market_cache.static('spx_quotes_skew')`, payload `spx_quotes`):
  the SPY skew method on `lake.optionsdx_spx_quotes` mids, as a separate series labelled "SPX (quotes)" (the SPY
  "trades" series is unchanged and still starts 2024-02). Inputs: two-sided quotes (bid > 0, mid ≥ 0.05), 14–60 DTE,
  OTM with 2% slack, vendor |delta| 0.05–0.75 as a pre-filter only; IV/delta from the mid by `optlab.bs` with S =
  `underlying_last`, r = curve, q = SPY trailing dividends ÷ (S/10). Then `SKEW_AGG_SQL` (a copy of the gold one).
  Implied vs realized = that ATM IV − `market_regime_daily.spx_rv20`. A NULL row the day after each > 20-day hole
  breaks the lines over 2014 and 2021-H1. The source is closed, so the cache is built once (~50 s, 3.2M quotes) and
  kept until `SPX_Q_VERSION` changes; an empty source returns `history: null` and the page says so.
- **Baseline (2026-12-06):** 3,101 sessions 2010-01-04..2023-12-29. 2023-12-29: put25 0.1148, call25 0.0975, ATM
  0.1022, skew +1.73 pts, put/ATM 1.123 (28/31 DTE, 2,217 quotes). 2020-03-16: ATM 0.8708 (the max), skew +29.7 pts
  (18 DTE only). Medians: skew +4.96 pts, put/ATM 1.21, ATM 14.4%; ATM − realized median +1.38 pts, negative on 34.8%
  of sessions. Vendor IVs near 25Δ/50Δ at 28/31 DTE on 2023-12-29 are 0.098–0.108 (same range).
- **Failure signatures:** the section says "No SPX quote history" → `optionsdx_spx_quotes` empty or unreadable; values
  shifted after a reload of the source → bump `SPX_Q_VERSION` (or delete `cache/market/spx_quotes_*`).
- **One series per source** (payload `skew_sources`: `series` + `coverage`; both SPX-section panels): OptionsDX SPX
  (red), DoltHub SPY quotes, Alpaca `options_eod` snapshots for SPX and SPY (indicative feed, hidden until rows
  exist), SPY trades (`spy_skew_daily`): each its own line and colour (`kit.sourceColor`), never stitched; NULL rows
  after a > 10-day hole (> 20 for OptionsDX) break the lines. DoltHub / Alpaca use `eod_chain_sql` (S = SPY close or
  SPX index close, r = curve, q = SPY trailing yield; OTM 14–60 DTE, bid > 0, mid ≥ 0.05) → `_skew_from_chain` (the same
  BSM solve + `SKEW_AGG_SQL`); a day needs ≥ `SKEW_MIN_POINTS` (8) IVs and a quoted delta on both sides of 25Δ and 50Δ
  (no extrapolation), so a thin DoltHub day is skipped. Implied vs realized: each source's ATM IV (top) and its
  IV − `spx_rv20` (bottom). Each panel ends with a coverage line built from the data (`coverage_note`: range and every
  run of > 5 sessions without a value). Caches `eod_<source>_skew` via `market_cache.keyed`, keyed on the source's
  max date and row count, so a growing source (DoltHub mid-load, a new Alpaca snapshot) shows on the next tab build
  (15-min memo) without a restart; OptionsDX stays in `static()`.
- **Baseline (2026-12-06, DoltHub mid-load to 2022-12):** DoltHub SPY 183 skew sessions 2020-01-24..2022-11-25 of 421
  quote days (the rest miss a 25Δ/50Δ bracket on the narrow chain), median skew +7.9 pts, ATM 21.7%; 27 gaps > 5
  sessions (2020-02-03..02-27 the first). OptionsDX gaps: 2010-01-27..02-05 (8), 2014 (252), 2021-01..06 (124). Alpaca:
  none yet (`options_eod` holds 8 stocks only).

#### Options: put/call, unusual volume, dealer gamma (`market_options.py`)

- **Volume** (`option_volume_rows()` → gold `lake.option_volume_daily`, one row per session × ticker × kind, pivoted to
  ~2.97M rows of call/put contracts per session × ticker; from `silver.option_bars` since 2024-02; bar → first session
  on/after it; SPXW→SPX etc.; adjusted roots dropped). Classes: the gold `class`, set when the ETL builds the row: index
  roots (SPX, XSP, VIX, NDX, RUT, DJX, OEX, XEO, MRUT) are excluded from every ratio and from unusual volume (SPXW only
  complete from 2026-05); `etf`/`equity` by security type, delisted and renamed names included (gold LOGIC_VERSION 4:
  before it they were `other`). The ratios keep every ticker on the sessions it traded; unusual volume (and its
  `n_active` / `n_unusual` counts, and the Today tab's list) keeps gold `listed` tickers only (listed today: a price
  in the newest 10 price sessions and no merger or rename since). On 2026-12-04 the filter changed nothing (20 of 20
  unusual, 364 active): a delisted ticker has no volume on the newest session; it guards renamed roots that still
  trade and late merger records. Ratios: total = all non-index; equity =
  EQUITY only; index ETFs = SPY+QQQ. 10-day = mean of 10 daily ratios. Only sessions with equity rows count: index
  roots trade overnight and on holidays, so the newest gold session can hold just those bars until its daily bars load
  (2026-11-27: 8 index/other tickers, which made a 1.10 "today" ratio from `other` volume alone).
- **Unusual:** newest session, total volume ≥ 10,000 and ≥ 3× the mean of the previous 20 sessions (missing = 0); top 20
  by multiple; day move from `prices_adjusted.close_adj`, IV rank from `iv_rank_daily`.
- **GEX:** OI dates with ≥ 1,000 contracts per underlying (SPY, QQQ, SPX); only 2026-11-05 so far (observed 2026-11-08,
  so Nov 6 expiries are missing). Gamma by BSM at the OI date's close; IV from the contract's own close when it traded
  (volume ≥ 1, close ≥ $0.05), else `iv_daily` ATM IV; GEX = γ·OI·100·S²·1%, calls +, puts − (the assumption is shown on
  the page). Flip = the − to + crossing nearest spot on an 85–115% grid with IVs fixed.
- **Baseline (2026-11-06):** P/C total 0.8207 (10d 0.827, 90th pct), equity 0.6273 (10d 0.643, 90th pct), SPY+QQQ 1.2045
  (10d 1.160, 47th pct); 70.5M contracts. Unusual: 50 of 412 names; top ECH 238.9× (11,003 vs 46), PPL 31.7× (19,123 vs
  603, 99.8% calls). GEX 2026-11-05: SPY net −$12.0bn per 1% (calls +9.2, puts −21.2), flip 762 (+4.0% vs 733), fallback
  IV on 32.6% of contracts / 1.9% of gamma; QQQ −$4.9bn, flip 693; SPX −$92.1bn, flip 7,644.
- **Check:** MCP `sum(volume)` over `silver.option_bars` on 2026-11-06 for EQUITY+ETF underlyings → 31,776,750 puts /
  38,720,671 calls = 0.8207, SPY+QQQ 1.2045; PPL 19,123 today / 603 avg / 19,093 calls. Gold vs the old
  `options_volume` cache (2026-11-28): every (session, ticker) row through 2026-11-20 identical (2.96M), the gold class
  equal to the read-time class on every row; the frame cut at 2026-11-06 gives every baseline above. An independent
  scipy loop over all 9,585 SPY OI contracts (brentq IV or the iv_daily fallback) → net −1.2007e10, fallback 3,128 (0.326).
- **Timing:** volume = one gold read, ~1 s alone (~110 MB in memory), ~3.7 s next to GEX; GEX ~4.5 s on 2026-11-06,
  ~13–14 s on 2026-11-28 (the observations scan, uncached, grows with every OI date); tab `?refresh=true` ~13 s (volume
  and GEX in parallel); memo hit ~0.01 s; payload ~120 KB.
- **Failure signatures:** "No open-interest date has a full chain" → the morning `option_contracts` stage didn't run;
  the OI date list should grow one per weekday. A put/call level shift → an index root got an ETF/equity class, or a new
  root lacks a `security_master` quote type (class `other`, counted in total only); gold rows keep the class of the run
  that wrote them, so a reclassified ticker changes older sessions only after the ETL rebuilds `option_volume_daily` in
  full (the index root list lives in `market_gold.py`). `mult` shown as "new" → no volume in
  the previous 20 sessions.
- **SPX quotes, 2010–2023** (`_spx_quotes_panels()`, caches `spx_quotes_putcall` / `spx_quotes_spread` via
  `market_cache.static`, ~3 s once; derived aggregates only, the OptionsDX licence forbids showing vendor rows):
  put/call = SPX+SPXW put ÷ call volume per session (10-day = summed puts ÷ summed calls), a separate series that is
  never mixed into the lake ratios above; spread = per month, puts 35–55 DTE, vendor |delta| 0.10–0.30, bid > 0,
  median / p25 / p75 of `spread_pct`. **Baseline (2026-12-06):** P/C 3,107 sessions, median 1.656 (p10 1.31, p90
  2.09), median daily volume 61.5k contracts (2010) → 930k (2023); 2023-12-29 617,540 puts / 408,299 calls. Spread
  150 months, 12.4% (2010-01) → 2.1% (2023-12), widest 22.9% (2011-01).
- **SPX put/call by source** (`_putcall_sources()`, payload `spx_quotes.putcall_sources`: `series`, `coverage` in
  sessions, `cboe` stats, `optionsdx_volume_share`): one line per source. OptionsDX = the put/call above (10-day line).
  From the lake gold view `cboe_put_call_daily` (Cboe's published statistics, all exchanges; `cboe_rows()`, cache
  `cboe_putcall` via `market_cache.keyed` on the view's max date + row count): `cboe_spx` "SPX + SPXW (Cboe)", the daily
  JSON from 2019-10-07 (daily + 10-day + dotted open-interest P/C), `cboe_spx_archive` "SPX (Cboe archive)" spxpc.csv
  2010-07-06..2019-10-04 (dashed, same colour: same product, same volume level at the seam), `cboe_index` "All index
  options (Cboe)" 2003-10-17 on (archives, then the daily JSON; before 2012-06-11 Cboe's index volume includes ETP
  options). **Invariant:** the Cboe SPX values equal Cboe's JSON for that day, e.g. 2026-12-04: 3,339,665 puts /
  2,785,890 calls = 1.1988 (published 1.20), OI 14,819,310 / 10,891,423 = 1.3606. **Check:**
  `SELECT * FROM lake.cboe_put_call_daily WHERE product = 'SPX' ORDER BY trade_date DESC LIMIT 5` against
  `https://cdn.cboe.com/data/us/options/market_statistics/daily/<date>_daily_options`. **Baseline (2026-12-06, local
  lake, prod view not deployed yet):** OptionsDX volume is a median 16.0% of Cboe's SPX volume on 2,061 common sessions
  (so OptionsDX's level differs; compare each line with itself); spxpc 2,330 sessions with no missing session.
  **Failure signatures:** no Cboe lines → the view is not deployed or empty (`cboe_rows` logs "unavailable"; the panel
  keeps OptionsDX); the Cboe line stops → the morning `cboe_options` step (lake `docs/DEBUGGING.md` Cboe section);
  a jump at 2019-10 → one SPX file changed product scope.
- **Spread per source** (`spx_quotes.spread_sources`): the same put rule (35–55 DTE, |delta| 0.10–0.30 solved from the
  mid, bid > 0) on DoltHub SPY and Alpaca SPX / SPY snapshots (`eod_spread_rows`, cache `eod_<source>_spread` via
  `market_cache.keyed`), each its own line; coverage line in months (`_month_coverage`). Baseline (2026-12-06,
  mid-load): DoltHub 37 months 2019-05..2022-12, gap 2019-06..2019-12; SPY spreads run ~1–2% of mid vs SPX 2–12%.
- **Latest quotes** (`_latest_quotes()`, payload `latest_quotes`): the newest `options_eod` session per ticker (SPY;
  SPX = SPX + SPXW roots), expiries nearest 30 and 45 DTE (one when both pick the same), strikes within ±6% of spot,
  bid/ask and IV (feed IV, else BSM from the mid: the indicative feed has none for SPX). `{}` → the panel says "No
  SPY/SPX snapshot yet" (true until the first chain snapshot after the PR #92 release).

#### Rates & events: event-day moves, priced for the next release (`market_events.py`)

- **Event-day moves** (`MOVES_SQL` → `STATS_SQL`/`ROLL_SQL`/`DIST_SQL`/`RECENT_SQL` on the registered frame): SPX
  close-to-close from 2016 (`lake.macro_events` coverage). Each release → first session on or after its date (ASOF):
  CPI/NFP 08:30 ET and scheduled FOMC 14:00 ET are both before that session's close. Holiday releases (Good Friday NFP)
  land on the next session. Unscheduled FOMC (8 rows, detail `unscheduled…`) are out of FOMC and out of Normal. Normal =
  no release of any type. Ratio = group median / Normal median within the same period.
- **Priced** (`PRICED_SQL` + `PRICED_FINAL_SQL`, `TERM_SQL`): newest SPY option session; per expiry ≤ 30 days the ATM
  straddle (nearest strike, both legs closed > 0) / SPY raw close = expected |move|; σ = move/√(2/π). The release → first
  expiry E ≥ its session (n sessions). σ_event² = σ_E² − (n−1)·σ_normal², σ_normal² from the forward variance per session
  E→F (F = last expiry ≤ 5 sessions after E and before the following release) or from SPX RMS over the last 20 Normal
  sessions. `term[].fwd_move` = forward expected move per session between consecutive expiries. VIX9D/VIX: last value,
  1Y percentile, median from `market_regime_daily`.
- **Baseline (2026-11-06):** 2Y median |move| CPI 0.489% (n 23, mean 0.725%, 0.98×), FOMC 0.447% (n 17, 0.89×), NFP
  0.734% (n 23, 1.47×), Normal 0.501% (n 437); since 2016 CPI n 129, FOMC 86, NFP 130, Normal 2,382 (median 0.478%).
  Next release CPI 2026-11-10: E = 11/10 (n 2), straddle 735 C 7.18 + P 5.92 = $13.10 at 735.29 → ±1.78%; event-only
  ±1.41% (term, F = 11/17) / ±1.49% (realized); normal day ±1.10% / ±0.98%; implied event/normal 1.28× vs realized CPI
  mean ratio 1.10× (2Y). VIX9D/VIX 1.06 (96th pct, median 0.90). Latest CPI (2026-10-14) −1.108%.
- **Check** (MCP, independent of the frame): CPI sessions via `min(trade_date) >= event_date` on `silver.index_prices` →
  n 23 / median 0.48869% / mean 0.72535% after 2024-11-06; Normal n 2,382 / 0.47787%; the 11/10 735 straddle legs from
  `silver.option_bars` (C 7.18, P 5.92).
- Timing: `?refresh=true` ~1.2 s (fresh process 0.7–3 s; option bars ~0.5 s with the contract-range filter); memo hit
  0.02 s; the new keys add ~16 KB (the shared `history` is ~354 KB).
- Failure signatures: `priced.e_move` null → no SPY bars for an expiry ≥ the release session on the newest option date
  (the card says so); `event_ts` null → σ_E² ≤ (n−1)σ_normal² (no event premium priced); `ParserException … "asof"` →
  `asof` is a DuckDB keyword, quote it.

#### Sentiment: insider buying, analyst activity, news pulse (`market_sentiment.py`)

- **Sources: gold tables** (`activity.py` in the ETL, updated by `derive.py` on arrival time): one function per source
  returns a SQL table expression. `insider_rows()` → `lake.insider_activity` (non-derivative lines; P+A = buy, S+D =
  sell, shares/price > 0, line < $500M, 2006 on); `analyst_rows()` → `lake.analyst_actions` (`symbol` as Yahoo filed it,
  cls = `lower(source_action)`); `news_counts()` → `lake.news_mentions_daily` (narrow mentions = `articles −
  broadcast_articles`, broadcast = > 10 tickers, the gold `BROADCAST_SYMBOLS` = `NEWS_MAX_SYMBOLS`). The gold tables' own
  flags (`is_duplicate`, `is_future_dated`, `ticker`, `action`) are not used: the panel keeps its rules, so the numbers
  equal the earlier local stores. Cluster tickers come from `_TICKER_CTE` (issuer_links) per issuer at read time; the
  news headlines read `lake.news_symbols` + `silver.news` over the ranked week only.
- **Insider**: non-derivative P(A) = buy, S(D) = sell, shares/price > 0, line < $500M; aggregation folds amendments
  (identical issuer/owner/date/class/shares/price lines once per accession, max count). `data_end` = newest weekday with
  ≥ 60% of the median weekday line count (last 150 days); SEC quarterly Form 345 files → **2026-09-28**. Weekly distinct
  buying/selling (issuer, owner) pairs; ratio4 = 4-week sums; percentile over all weeks since 2006. Clusters: ≥ 3 distinct
  insiders within 14 days, in the 60 days to `data_end`, insider-days ≥ $10k; ticker = issuer_links candidate, non-ETF,
  EQUITY profile first, no '.', SEC method, shortest; `new_listing` = first price bar > 7 days into the 120-day window
  (IPO buys, hidden by default).
- **Analysts**: last 30 days to the newest `graded_at` day; sector from `silver.profiles`; weekly = weeks whose Mon–Fri
  are ≤ that day.
- **News**: daily = all `silver.news` per ET day (newest day only after 20:00 ET); `level_break` = first weekday of the
  newest run with the day and next-10 median ≥ 2× (or ≤ ½) the prior-40 median. Tickers rank on **share** of narrow
  (≤ 10 symbols) mentions per 5-session block vs the 12 blocks before (z floor = 1 mention of an average block).
- **Baseline (data_end 2026-09-28, news week 2026-11-02 – 11-06, analysts to 2026-11-07):** week of 2026-09-21 164
  buyers / 347 sellers; 4 weeks 880 / 2,667, ratio4 0.33 (21st pct since 2006); 101 clusters (95 + 6 IPO), largest
  non-IPO KOD $154M (3 insiders), GME 4 insiders $48.5M 09-08..09-21, +33.0% since. Analysts 238 up / 328 down (net −90),
  2,343 names, 94 firms; Technology −39, Healthcare −38, Energy +6; most upgrades VFC (4), most downgrades BRZE/VRNS (11).
  News 3,390/day over 7 days vs 2,795 since the 2026-10-19 level break (the backfill held ~1k/weekday before it); 6,379
  tickers; most unusual CHKP 29 mentions, 11.7× usual share, z 8.5. Sources (2026-11-28): 3,480,194 buy/sell lines of
  7,353,521 in `insider_activity`, 438,098 `analyst_actions` rows.
- **Check** (MCP, raw tables): GME P/A lines 2026-07-31..09-28 → 4 owners, 09-08..09-21, $48.5086M; distinct pairs week
  09-21..27 → 164 / 347; analyst `graded_at::DATE > 2026-10-08` → 238 / 328 / 2,343; CHKP narrow articles with
  session_date 11-02..11-06 → 29. Gold vs the old local stores (2026-11-28): insider and analyst rows identical (keys,
  class, value, dates); news narrow counts per (session, ticker) equal on 89,325 of 89,326 groups since 2026-08 (gold
  still counts one re-tagged 2026-11-09 article until a full rebuild, so one ticker's ratio moved 65.21 → 65.22). The
  week ranking cut at 2026-11-06 gives the same 40 rows and headlines from both, and every baseline above (GME's move
  since its cluster changes with new prices).
- Timing: insider aggregation over the gold table ~1.2 s (~3 s on a cold connection), analysts ~0.2 s, news ranking
  ~0.4 s; `?refresh=true` ~1.2 s; memo hit ~0.01 s; payload ~170 KB. (Before any store: 47 s cold, a `security_master` join plus a full insider scan.)
- Failure signatures: numbers frozen while the lake updates → `derive.py` hasn't rebuilt the activity gold (compare
  `max(source_retrieved_at)` in `insider_activity` / `analyst_actions` and `max(session_date)` in `news_mentions_daily`
  with their silver sources); `data_end` jumps a quarter → a new Form 345 file landed (expected); news z-scores all
  > 10 → ranking on raw counts across a collection level change (must be shares).

### Data sources: local caches → lake gold tables (decided 2026-11-09, switched 2026-11-28)

The dashboard only reads prod READ_ONLY. Heavy derived history comes from gold tables that the ETL builds
incrementally in `scripts/derive.py` (`market_gold.py`, `activity.py`; see `docs/ETL.md` §2 "Derived history for
consumers"). A panel moved to its gold table only when the frozen 2026-11-06 baselines above still came out exactly.

| Panel(s) | Source | Gold table | Status |
|---|---|---|---|
| Breadth | `daily_rows()` | `market_breadth_daily` | gold (2026-11-29, new baselines, below) |
| Volatility: implied correlation / dispersion | local cache `volatility_corr_basket` | `implied_correlation_daily` | kept: the basket table needs the members, gold stores only per-session aggregates (ρ 0.2058 there too) |
| Volatility: SPY put skew | `skew_rows()` | `spy_skew_daily` | gold |
| Options: put/call, unusual volume | `option_volume_rows()` | `option_volume_daily` | gold |
| Volatility / Options: SPX (quotes) 2010–2023 | local caches `spx_quotes_skew`, `spx_quotes_putcall`, `spx_quotes_spread` (`market_cache.static`) | none | kept: closed source (OptionsDX ends 2023), built once |
| Volatility / Options: DoltHub SPY, Alpaca snapshots | local caches `eod_<source>_skew` / `_spread` (`market_cache.keyed`, max date + rows) | none | kept: rebuilt when the source grows |
| Options / Volatility / Sentiment / Overview / Today: Cboe put/call by product | local cache `cboe_pc_products` (`market_cboe.rows()`, `market_cache.keyed`, max date + rows) | `cboe_put_call_daily` (view) | gold view; the cache only skips the re-read |
| Events: earnings season | local cache `earnings_sec_first` (`market_events.sec_rows()`, keyed on max accepted_at + rows) | `earnings_releases_sec` (view) | gold view; the view costs 2-8 s a read |
| Sentiment: insider roles / 10b5-1 | `_roles_src()` | `insider_activity_roles` (view) | gold view |
| Options: SPX put/call (Cboe) | local cache `cboe_putcall` (`market_cache.keyed`, max date + rows) of the gold view | `cboe_put_call_daily` (view) | gold view; the cache only skips the re-read |
| Sentiment: insiders | `insider_rows()` | `insider_activity` | gold |
| Sentiment: analysts | `analyst_rows()` | `analyst_actions` | gold |
| Sentiment: news pulse | `news_counts()` | `news_mentions_daily` | gold |

Breadth switched later than the others (2026-11-29): gold did not reproduce the frozen 2026-11-06 numbers (48.83% above
the 200-day, 1,509 / 3,090, 64 new highs, 47.12% above the 50-day) because those came from the stale incremental
cache. After the ETL's full rebuild of `market_breadth_daily` on 2026-11-28, gold equals a fresh full build (48.89%,
1,516 / 3,101, 66, 47.14%), so the breadth baselines were moved to the gold values (table in the Breadth section above).

Rules:
- **Formulas are frozen.** The gold tables copy the methods in `market_breadth.py`, `market_volatility.py`,
  `market_options.py` and `market_sentiment.py`. Change one only together with its gold table, and keep the
  2026-11-06 baselines above matching (e.g. breadth 3,216 names / 48.89% above the 200-day; skew put 0.2485,
  call 0.1652, ATM 0.1977; implied correlation 0.206).
- **One function per source** in each module (`skew_rows()`, `option_volume_rows()`, `insider_rows()`, ...), so
  switching a panel is a change to that function. After switching, delete its `market_cache` call and cache file
  (the old `options_volume`, `volatility_spy_skew` and `sentiment_*_rows` files in `cache/market/` are unused now).
- **Classified data uses an arrival-time watermark** (`retrieved_at`, news `created_at`/`updated_at`), never the
  event date: late Form 4s and SEC quarterly bulk files arrive with old transaction dates. Price- and option-based
  series may use the trade date with a few sessions' redo.

#### Cboe put/call, earnings season, insider roles (added 2026-12-06)

- **Cboe put/call** (`market_cboe.py`, shared; payloads in API.md "Cboe put/call block"): per product, ratio =
  `volume_pc_ratio`; 10-day = mean of the last 10 daily ratios (NULL until 10 exist); `pct` = share of the product's
  sessions since it starts at or below today, `pct_5y` over the last 1,260; stats on unrounded values, history rounded
  to 3 decimals. Products: TOTAL/EQUITY/INDEX 2003-10-17, ETP 2006-11-01, VIX 2006-02-24, SPX 2010-07-06; OI 2019-10-07.
  Before 2012-06-11 Cboe's EQUITY and INDEX include ETP options (said in the panels; the 5-year percentile avoids it).
  Never an input to a composite or a signal: labelled context everywhere.
  Baseline 2026-12-04: EQUITY last 0.6404, 10-day 0.5903, pct_10d 0.2993 (5y 0.3706); TOTAL 0.9075 / 0.9117 / 0.4771;
  SPX 1.1988 / 1.1441 / 0.0228; VIX 0.4338 / 0.8549 / 0.8787; OI TOTAL 0.7457 (oi_pct 0.0233).
  Check: `uv run python -c "from optlab import market_cboe as c, data; print(c.pc(data.q)['EQUITY']['stats'])"`.
- **Earnings season** (`market_events._earnings`): see the module docstring. Baseline 2026-12-06: 153,119 first-of-
  quarter SEC releases by listed issuers 2016-01-04..2026-12-04; former S&P 500 members (left 2017+, n 201) 96% with an
  SEC release vs 51% with a Yahoo date (current 100% / 100%); 21 current members with a Yahoo date in the next 14 days.
  Failure signatures: `sec_share` for current members < 0.99 → the SEC 8-K load lags or the CIK join broke; `diff_days`
  large for many rows → Yahoo dates moved or the nightly SEC load is behind (VEEV showed a Yahoo date with no SEC row yet
  on 2026-12-04).
- **Insider roles** (`market_sentiment._roles_weekly_sql`, `_cluster_roles_sql`): see the module docstring. Week of
  2026-09-21: 164 buyers (69 officers, 60 directors, 28 10% owners), 347 sellers (194 with a 10b5-1 plan, 156 without).
  The ratio and every pre-existing series are unchanged.

#### Today: the daily brief, default tab (`market_today.py`, `signals.py`)

- **Invariant:** everything on the page is context except Signals rows whose entry is `validated`; today only the
  ex-dividend assignment flag (research/exdiv_assignment, verdict "act") is. Every other entry is `context`: earnings
  in life (flag only), insider clusters (no edge), insider roles / post-earnings drift (paper), SPX regime (noise),
  unusual volume (no study), the SPX put study line. Never mark an entry `validated` without a study verdict of act.
- **Regime:** VIX and VIX/VIX3M from `lake.market_regime_daily` since 2010-01-04, `pct` = share of sessions at or below
  today. Skew = 25Δ put − 25Δ call IV at 30 days: OptionsDX SPX 2010-2023 (cache `spx_quotes_skew`, ~50 s on a cold
  cache) then `lake.spy_skew_daily` 2024-; today's value is SPY's, so `pct` mixes two sources (labelled;
  `pct_spy_only` and `pct_spx_2010_2023` are the single-source ranks).
- **Study line:** `research/spx_put_real_quotes/trades.csv` (read from the repo root, `HOLDOUT_16_*` runs) joined to VIX
  at entry; P&L / (entry_premium × 100 × qty). Plus `analogs.analog('SPX', 'P', 0.16, 45, vix)`.
- **Insider clusters:** `lake.insider_activity_roles`, P + A lines, ≥ 3 insiders within 14 days at $10k+ per
  insider-day, formed (3rd insider) in the 5 sessions to `market_sentiment`'s `data_end` (SEC quarterly files: the
  window can be months behind today; the panel says so).
- **Holdings windows:** earnings / ex-div dates in (screener as_of, as_of + 14 days], from `market_ideas.cards()`.
- **Add a signal:** write `fn(q) -> [{'symbol', 'text', ...}]` in `optlab/signals.py`, append a `Signal(name, study,
  status, fn, note)`; `run()` catches a failing fn into its `error` line.
- **Baseline 2026-12-06 (lake as of 2026-12-03, snapshot 68766):** VIX 18.46 (pct 0.626, bucket 15-20), VIX/VIX3M
  0.909 (0.638), skew 6.55 pts (0.767; SPY-only 0.840); study line "80 of 270 HOLDOUT trades, 84% profitable, median
  54% of premium, worst 5% −318%"; 8 new insider clusters to 2026-09-28 (KOD $154M, 3 directors); unusual volume top
  VRNS 75.6× (37,566 contracts); ex-div in 14 days: GOOGL 2026-12-04 (projected) $0.22; no holdings earnings in 14 days.
  Cold build ~25 s (the earnings and option-volume queries dominate), warm < 0.1 s.
- **Failure signatures:** skew tile "unavailable" = the `spx_quotes_skew` cache build failed (see `optlab/market_cache.py`);
  study line "Study trades not found" = the server runs outside a full repo checkout (no `research/`).

#### Ideas: trade cards for the holdings screener (`market_ideas.py`, `analogs.py`)

Its own tab (not a section of Options): the cards are actions on the user's holdings, not market context, and the
Options tab belongs to the market-wide panels.

- **Rows:** `lake.holdings_option_candidates`, newest `as_of_date` (84 rows = 7 holdings × P/C × 30/45 DTE × 0.15/0.20/0.30).
- **Quote:** the contract's newest `lake.options_eod` row (Alpaca indicative). The 8 stocks are snapshotted only for
  next Friday's expiry, so stock cards show "No snapshot quote … bar close"; SPY cards get quotes once the SPY chain is in
  the snapshot (0-60 DTE). Spread flag at ≥ 10% of mid.
- **Ex-dividend (calls):** next ex-date = a declared `dividends_clean` row (applied, ordinary/special) after as_of, else
  last ex-date + median gap of the last 8 (20-200 days, else none), labelled `projected`. Flag `warn` when in life and
  (amount ≥ current extrinsic or ≥ 0.5% of spot); the text adds "exercise needs the call in the money" when the call is
  OTM now. Study at-risk rates by dividend / spot bucket are constants `EXDIV_BUCKETS` (README of the study).
- **Earnings:** Yahoo (`earnings_latest`, unreported, future reaction session) when present, else 8-K cadence
  (`earnings_releases_sec`, second releases < 30 days dropped, last + median of 8 gaps; needs ≥ 3 gaps).
- **Coverage:** `coverage.safe_check()` on the card's backtest window (option bars, 2024-02-01..as_of); a flag only from
  2% missing sessions or a gap of > 5 sessions.
- **Analogs (`optlab/analogs.py`):** per-contract outcome rows on weekly entries (first quote date of each ISO week),
  bid > 0, mid ≥ 0.05, vendor |delta| 0.04-0.56, 5-80 DTE; sell at the bid; expiry = intrinsic at settlement (SPXW: SPX
  close; AM monthlies: SPX open of the settlement morning, next session before 2016-09; SPY: raw close); managed = buy
  back at the ask on the first quote date ≤ 21 DTE (entry DTE > 21). Caches `analog_outcomes_optionsdx` (static,
  839,987 rows, ~9 s) and `analog_outcomes_dolthub` (keyed on max date/rows, 12,988 rows) hold only P&L fractions, DTE,
  |delta| and VIX. Match: same kind, |delta| ± 0.03, DTE ± 7, same VIX bucket (< 15, 15-20, 20-25, 25-30, ≥ 30), one
  contract per entry week (nearest). SPY and SPX cards only; stock cards say "no quote history". Bump `analogs.VERSION`
  when the SQL changes. DoltHub rarely quotes the 21-DTE exit (thin chains): "no 21-DTE quote".
- **Backtest this:** short put → `applyDraft('options', {ticker, structure 'Short put', put_delta, target_dte, dte window
  −10/+15, weekly, start 2024-02-01, end as_of})`; covered call → `applyDraft('portfolio', overlay {structure 'Covered
  call', call_delta, …}, {holdings [{symbol, 1.0}], rebalance none, dividends cash, capital 5 lots})`.
- **Baseline 2026-12-06 (as_of 2026-12-03, VIX 18.46 → bucket 15-20):** SPY 0.30Δ 28-DTE put SPY261231P00723000
  $6.88: OptionsDX n 193, kept ≥ 50% to expiry 81%, median 100%, worst 5% −464%; at 21 DTE n 192, 34%, 30%, −138%;
  DoltHub n 123, 85%, 100%, −331%. SPY 0.15Δ call SPY261231C00766000 is the one `warn` ex-div flag (projected
  2026-12-18 $1.89 ≥ extrinsic $1.81; 0.26% of spot, bucket 0.25-0.5%: 5.4% / 6.2%). 17 other calls carry an `info`
  ex-div line; no earnings in any card's life (next: META/MSFT 2027-01-28). Cold build ~12-23 s, then memoized.

### Panel badges: freshness and study verdict (added 2026-12-06)

**Invariant:** every Market panel says how old its data is and whether a study tested it as a signal. Each tab module
has `PANELS = {pid: {'sources': [...], 'study': key | None}}` (or `'no_verdict': True` when each row names its own
study, as Today's Signals box does). `market_tabs.get()` adds `panels = market_panels.meta(PANELS)` to the payload, and
`<Panel pid>` / `<ChartCard pid>` / `<CboePcPanel pid>` / `<SectionTitle pid>` (kit.tsx) draw two chips plus the
sources and the study finding in "About this data".

- **Freshness** (`market_panels.SOURCES` + `freshness()`, one query, ~15 s cold, memoized 15 min): per source the
  newest data date (what the numbers run to: transaction date for insiders, not the load time) and the final
  sessions since. `stale` (amber) = the lake's own freshness rule on the source's check table fails;
  `market_panels.FRESHNESS` / `FRESHNESS_NEWEST` mirror `stock_lake/core/contracts.py` (backtest/ never imports
  stock-lake code), and `tests/test_optlab_freshness_mirror.py` at the repo root fails when they drift. `lagging`
  (accent) = more than 1 session old but inside the limit (by design: SEC's quarterly insider files, Ken French's
  ~2-month lag). `static` = closed vendor history (OptionsDX). Adding a source: one `SOURCES` line; its check table
  must be in `FRESHNESS` with the same tuple as contracts.
- **Verdict** (`market_panels.STUDIES`): `validated` (act), `context` (shown, no tradable edge), `noise` (tested,
  predicts nothing), `none` = "No study · descriptive". When a study lands or changes its verdict, update STUDIES
  and `optlab/signals.py` together.
- **Baseline 2026-12-06:** insider data complete to 2026-09-28 (lagging, 48 sessions; the `insider` source uses
  market_sentiment's `data_end` completeness rule, not the newest stray Form 4; check limit 137 days); factors to
  2026-09-30 (lagging, no panel reads them yet); analyst rating changes to
  2026-11-12 (lagging: the lake's `analyst_rating_changes` reloaded 2026-12-05 but its newest `graded_at` is
  2026-11-12, which the load-time freshness check does not see); OptionsDX static to 2023-12-29.
- **Failure signatures:** no chips at all = `panels` is `{}` (the freshness query failed: `uvicorn.error` log line
  "market freshness query failed"); a tab 500s with `KeyError: panel X: unknown source` = a PANELS typo
  (`check_registry`).

### In-chart source seams

Charts that stitch sources into one history shade each source's span in its source colour and draw a labelled line
at each handover (`kit.tsx` `sourceSeams()`); Cboe's EQUITY / INDEX put/call charts mark 2012-06-11, when Cboe split
ETF/ETN options out of both (`CBOE_ETP_SPLIT`). The coverage note under the chart stays the authority for gaps.

### Credit look-up on Overview (`optlab/market_credit.py`, `GET /api/credit/{symbol}`, `tabs/CreditLookup.tsx`)

- **Purpose:** type a stock, see its balance-sheet default risk, what its options price and how market leverage and
  option volatility moved together. Definitions follow the 2026-12-06 study `research/ai_infra_credit` (36 AI
  names; restated here because Optlab never imports stock-lake code).
- **Code:** `lookup()` → `_build()`: `IDENT_SQL` (issuer_links, profiles), `FACTS_SQL` (silver.financial_facts of
  the CIK), `quarters()` in Python (debt = the largest tagging style within 200 days, flows over the longest window
  ending at the quarter, annualized), `DAILY_SQL` (split-adjusted close × shares filed before the session,
  252-session realized vol, iv_daily, 30-day skew from option_greeks_daily), `LATEST_SQL` (IV rank, 1-year tail,
  put/call, 1-year rate, 8-K 2.03 count), `comovement()`.
- **Invariant:** the leverage series uses only debt filed by that session (as-of join on `known`) and no option
  price; the Merton PD uses iv30 and stays out of the correlation.
- **Check:** `curl -s localhost:8600/api/credit/CRWV | jq '.credit | {flag, debt, pd_iv, z2, leverage}'`.
- **Expected (2026-12-03 session):** CRWV flag `high` (hits pd, z2, leverage), debt $48.2B, equity value $30.5B,
  Merton PD 19.2%, Z'' -1.09, leverage 49.2%, iv30 97%, change correlation with iv30 +0.09 and with skew +0.19
  (389 sessions). MSFT `low`, iv30 change correlation +0.41. TLN `high` (z2, coverage, leverage) with PD ~0%.
  BTDR: IFRS note, no credit block; SPY: "No us-gaap balance sheet" note.
- **Failure signatures → cause:** a 20-40 s look-up every time → the per-symbol memo is not hit (symbol case) or the
  connection is recycled; debt far below the filing → the company tags debt in a style `_debt_defs` doesn't know
  (add the tag there and in the study); skew panel at ±150 pts → thin early chains (the axis is cut at the 2nd-98th
  percentile on purpose); leverage flat at 0 → `shares_outstanding` has no rows for the CIK (market cap NULL).

### How to add a Market panel

Each follow-up touches only its tab's two files (plus a cache file if it needs one), so agents can work on different
tabs at the same time. Never edit `market_tabs.py`, `api.py`, `Market.tsx`, `tabs/registry.ts` or `types.ts` for a panel.

1. **Backend, `optlab/market_<tab>.py`:** write the panel's SQL (DuckDB; window functions, QUALIFY, ASOF; Python only
   reshapes). Add it as a job to `build()`'s `market.parallel({...})` and put its output under a new key of the returned
   dict (keep the `**market.meta(...)` fields). Reuse `market.shared('<name>')` for data another tab already reads.
   Lists of rows: `market.records(df)`; daily series: `market.cols(df, [...])` (column lists, dates as `YYYY-MM-DD`).
2. **Heavy history** (a scan over `prices_adjusted` for ~13k stocks, or all `option_bars`): it belongs in a gold
   table built by the ETL (`scripts/derive.py`); read it with one source function in the tab module. Until that table
   exists, compute the per-session series with the stopgap
   `market_cache.incremental(name, sql_fn, version='1', date_col='trade_date', redo_sessions=3)`.
   `sql_fn(None)` returns the full history; `sql_fn("DATE 'YYYY-MM-DD'")` only rows on or after that date (read the
   lookback your windows need, filter the output). The first call builds everything and writes
   `cache/market/<name>.parquet` + `.json`; later calls recompute the newest 3 cached sessions and anything newer, and
   append. The version key is your `version` plus a hash of `sql_fn(None)`, so editing the SQL forces a full rebuild.
   Aggregate the returned frame in DuckDB: `q('SELECT ... FROM c', c=df)`. `market_cache.info(name)` shows the state;
   `market_cache.clear(name)` forces a rebuild. Option-bar scans must keep the contract-range filter (§1).
3. **Memo:** nothing to do. The tab payload is memoized 15 min; `?refresh=true` (and ↻) rebuilds it, and the cache
   makes that rebuild incremental.
4. **Frontend, `components/market/tabs/<Tab>.tsx`:** add the payload fields to the tab's `<Tab>Data` interface in
   that file (not `types.ts`), write the panel component in the same file, and render it inside the tab's `TabBody`,
   replacing its `PlannedPanel` placeholder. Use the `kit.tsx` blocks: `Panel` (section card with an "about this
   data" note), `ChartCard` (card + `RangeSel` + `EChart`), `StatTile`/`MiniStat`, `Spark`, `SortTable`, `AboutNote`,
   and the chart helpers (`timeAxes`, `chartBase`, `line`, `pairs`, `rangeStart`/`firstIndex`, `tipFmt`, `signedAreas`,
   `sourceSeams` for a chart that joins sources). Give the panel a `pid` and add it to the module's `PANELS` (sources
   and study verdict, "Panel badges" above).
   The data comes from the tab's one `useMarketTab<<Tab>Data>('<tab>')` call; don't add other fetches.
5. **Verify by running** (no new test files): restart the server (`fuser -k 8600/tcp`, then the start command in §0)
   and `npm run build`; `curl` the tab cold (`?refresh=true`) and warm and note both timings; spot-check 2–3 panel
   numbers against an independent query (`.claude/skills/lake-query/scripts/lakeduck.py`, the DuckDB CLI); for a cached panel, call it twice and
   check `market_cache.info(name)` goes `full` → `incremental`; Playwright the tab at 1440x900 and 390x844 in both
   themes (no console errors, no horizontal page scroll); the default options backtest still gives 162277.38 / 23.
   Then add the panel's baseline numbers to this section.

## 6. Analysis store and DuckDB CLI rendering (`webapp/analysis.py`)

**Purpose:** every run as DuckDB tables, so metrics, comparisons and diagnostics are SQL, never Python or the model. The DuckDB 2.0 CLI in agent mode renders compact Markdown for the LLM.

**Code:**
- `:52`–`:75` tables: `runs`, `daily`, `trades`, `rebalances`, `improve_sets`, `spy_prices`, `regime_daily`, `macro_events`.
- `:80`–`:234` views:
  - `daily_spy`, `run_metrics`, `run_summary`, `yearly_vs_bench`, `exit_mix`;
  - `worst_trades`, `drawdown_episodes`, `split_halves`, `diagnostics`;
  - `trade_regimes`, `regime_breakdown`, `variant_compare`.
- `:253` `ensure_ready()`: creates the tables and views and backfills saved runs at startup. `:378` `index_run()` is called by `save_run`.
- `:493` `render(sql)`: runs `.tools/duckdb -agent -readonly -safe -init <init> results/webapp/analysis.duckdb -c <sql>`. The init caps output at `.maxrows 30`, `.maxbytes 3000` and `.maxcellwidth 80`; `HOME` is a temp folder and there's a 30 s timeout.

**Invariant:**
- The API server is the only writer. It opens the file, writes and closes it after each run.
- Excess return is always measured against SPY (`spy_prices`), whatever the run's own benchmark.
- `regime_breakdown` totals equal the sum of closed-trade P&L.
- The model never writes SQL; `render()` only runs server-side templates.

**Check:**
```bash
cd backtest && uv run python -c "
from webapp import analysis as a
print(a.render('SELECT id, kind, round(cagr,4) cagr, round(excess_cagr,4) excess, trades FROM run_summary ORDER BY id DESC LIMIT 3'))"
.tools/duckdb -version   # v2.0.0 (Cyanoptera)
```

**Expected:**
- A Markdown table with a `N rows, hash …` footer.
- The default SPY put run shows CAGR about 0.0403 and 23 trades.
- In `regime_breakdown`, the default run's groups each sum to +16,106 (closed trades only; final equity also includes the open position's mark).

**Failure signatures → cause:**
- `FileNotFoundError .tools/duckdb` → the CLI binary is missing; it is local and not in git. Re-download the v2.0.0 asset `duckdb-cli-linux-amd64.tar.gz` from the duckdb GitHub release into `backtest/.tools/`.
- A JSON error mentioning a lock → a CLI read overlapped the server's write. It retries; if it persists, a second server process is holding the file.
- Missing runs in the views → backfill didn't run; restart the server, or call `ensure_ready()`.
- The CLI prints decorated boxes instead of Markdown → `-agent` wasn't passed. It only auto-enables when an AI-agent env var is set.

## 7. AI assistant (`webapp/assistant.py`)

**Purpose:**
- describe a backtest in plain English → a draft config;
- code-driven follow-up questions;
- "Improve vs SPY": a playbook of variants ranked in SQL, with a robustness check;
- an optional explanation.

It's designed for minimal tokens: no agent loop, no tool use and no conversation history.

**Code:**
- `:399` `llm()`: the single call site. It uses `claude-haiku-5-5` (`ASSISTANT_MODEL`), `thinking={"type": "disabled"}` and effort `low`, with a cached frozen system prompt. It returns structured JSON validated with pydantic, checking `stop_reason` first.
- `MAX_TOKENS` (`:44`): parse 800, ideas 600, explain 500. `MAX_PAYLOAD` = 3000 characters, `MAX_TEXT` = 2000.
- `:533` `required()` and `:471` `QUESTIONS`: deterministic gap-filling. `:588` `draft_response()`.
- `:745` `playbook()`: up to `ASSISTANT_MAX_VARIANTS` (16). Regime levers come before the size and ±0.10 delta levers.
- `:864` `_improve()`: the SSE job. `:828` `ideas_payload()` and `:834` `explain_payload()` are rendered through `analysis.render`.
- Usage: `:335` `usage_today()`, `:353` `_over_cap()` (`ASSISTANT_DAILY_TOKENS`, default 500k), `results/webapp/assistant/usage.json`.
- Routes (`/api/assistant`): `:964` status, `:974` parse, `:990` answer, `:1006` improve (SSE), `:1039` improve/{set_id}, `:1047` explain.

**Invariant:**
- At most 3 LLM calls per describe → improve → explain cycle, each under its `max_tokens`. Payloads stay under 3,000 characters.
- Every number shown comes from SQL. The explain prompt forbids numbers that aren't in its table.
- Without a credential: `status.available` = false, `/parse` and `/explain` → 503, and `/answer` plus `/improve` with `ideas=false` still work.
- Status codes: 409 = an improve job is already running; 429 = the daily cap; 422 = the model refused; 503 = no key.

**Check:**
```bash
curl -s localhost:8600/api/assistant/status | python3 -m json.tool | head -12
# Improve without the LLM (deterministic); replace RUN_ID with the default-config run's id
curl -sN -X POST localhost:8600/api/assistant/improve -H 'content-type: application/json' -d '{"run_id":"RUN_ID","ideas":false}' | grep -E '"type": ?"(result|done|error)"' | head -3
```

**Expected:**
- Improve on the default SPY put run:
  - 15 variants in about 17–25 s;
  - winner "100% SPY + this strategy as an overlay on margin excess" at CAGR 14.54% vs SPY 12.18%;
  - `robust: false` (first half −1.23% excess, second half +5.94%);
  - the baseline ranks 8th.
- The explain payload is about 1,600 characters.

**Failure signatures → cause:**
- 503 on parse or explain → no `ANTHROPIC_API_KEY` resolved. Add it to `backtest/.env` (never print it).
- 422 → the model refused (`stop_reason: refusal`); Haiku has no server-side fallback.
- A truncated or invalid draft → `stop_reason == max_tokens`. The code retries once; raise that call's `MAX_TOKENS` entry slightly if it recurs.
- 429 → `usage.json` passed the daily cap; deterministic features keep working.
- A variant row has `run_id: null` with an `error` → that variant's config was invalid for the data (e.g. no chain). The set still completes.
- The token count per cycle grows → someone added history or tools. The design is stateless; check `llm()` callers.

## 8. Frontend (`webapp/frontend/src/`)

**Purpose:** Options, Portfolio and Market modes, a live trade preview, results, runs history and the assistant, on both desktop and phone.

**Code:**
- **State:** `store.ts` (zustand; config persisted in localStorage; mode in the `#/options` / `#/portfolio` / `#/market` hash), `api.ts`, `types.ts`.
- **Builder:** `components/builder/` (`Steps.tsx`, `cfg.tsx`, a React context so the same steps edit either the options config or the portfolio overlay config).
- **Portfolio:** `components/portfolio/` (`PfSteps.tsx`, `SymbolSearch.tsx`, `Snapshot.tsx`, `PfResults.tsx`).
- **Results:** `components/results/` (`EquityTab`, `TradesTab`, `RiskTab`, `RegimesTab`, `SweepTab`, `OtherTabs`).
- **Market:** `components/market/` (§5b): `Market.tsx` shell, `tabs/<Tab>.tsx` per tab, `kit.tsx` building blocks.
- **Shared:** `components/Preview.tsx` (trade card, payoff, regime chips), `RunsDrawer.tsx`, `TopBar.tsx`, `ui.tsx` (custom controls).
- **Assistant:** `assistant/` (`Panel`, `Describe`, `Improve`, `ImproveButton`). `mock-assistant.ts` exists for dev only, enabled when Vite runs with `MOCK_ASSISTANT` set.

**Invariant:**
- `npm run build` runs `tsc -b` cleanly.
- No console errors, and no horizontal page scroll at 390 px width.
- Touch targets are at least 40 px.
- Dark is the default theme.

**Check:**
```bash
cd backtest/webapp/frontend && npm run build 2>&1 | tail -3
```
Then a Playwright pass over :8600 at 1440x900 and 390x844. The pass must:
- run the default preset with Ctrl+Enter and assert `$162,277` appears;
- assert `document.documentElement.scrollWidth <= innerWidth`;
- collect `console` errors.

Open the screenshots and look at them.

**Expected:** a clean build, `$162,277` shown, no overflow, no errors.

**Failure signatures → cause:**
- The builder panel looks dimmed in a screenshot → a run was in flight. It fades while running; wait for the result.
- A Playwright selector on a Streamlit-style `data-testid` → stale: this app uses roles and labels (`get_by_role('combobox', name=...)`, `get_by_role('tab', name=...)`).
- The UI changes don't show → the build went to `dist/`, but the browser cached the old bundle; hard-reload. Or `npm run build` failed on a tsc error.
- The preview stays blank → `/api/preview` returned `ok: false`. The card shows the reason, e.g. a delta miss or no chain that day.
- A number field ends at its hard max (capital $10,000,000,000) after tab-in/select-all and typing → `NumberInput`
  rewrote its text on focus (ungrouping "150,000"), which dropped the selection, so the typing appended. The text now
  changes only on an outside value change (`ui.tsx`). Playwright's `fill()` reproduces it.
- `npm run build` fails in another area's in-progress files (e.g. `components/market/`) → check your own files with
  `npx tsc -b 2>&1 | grep -v components/market/`, then bundle with `npx vite build`.

## 9. Known limits (not bugs)

| Limit | Effect |
|---|---|
| Option history starts in **Feb 2024** (an Alpaca limit) | About 2.75 years of option data; robustness splits are short; no 2020 or 2022 option data |
| Fills at the daily close plus a fee proxy (1% of premium by default) | No bid/ask history; `options_eod` has collected daily snapshots only since 2026-11-09 (8 equities, 3,840 rows over 15 sessions on 2026-11-28), too short to price fills. By default every order fills in full however thin the strike; `max_volume_pct` / `impact_coef` (§4f) cap fills at a share of the bar's volume and charge square-root impact, but the daily volume is all there is (no intraday liquidity or queue) |
| Delta and IV come from Black-Scholes on closes | No historical greeks |
| SPX: options and IV from 2026-01-30; one contract needs about $118–141k Reg-T | SPX tests need large capital and a recent range |
| AM-settled SPX monthlies settle on the open | The default exit one session before expiry avoids it |
| The server is LAN-open with no auth | The user's choice; anyone on the LAN can run, delete or spend AI tokens (capped daily) |
| Early assignment is a rule, off by default | Off: short options (covered calls, short puts/calls) are assigned only at expiry; for covered calls each ITM call over an ex-date is an "early assignment risk" event and `cc_early_assignment_risk`. `early_assignment: 'rule'` (§4f) assigns a single-leg short within N sessions and ≥ x% ITM when extrinsic < the next-day dividend (calls) or the carry (puts): deterministic, not the random share of open interest a real OCC assignment draws; spreads and strangles are never assigned early; options-only runs have no dividends, so calls there never are |
| Covered calls: assignment at the close | Assigned when the expiry close > strike (no pin risk or after-hours moves); the rebuy fills at the next session's close |
| Covered calls across a split | An option open over a split goes stale (the OCC symbol changes) and would settle against the post-split close; 30–45 DTE positions rarely span one |
| Covered calls: cost basis is average cost | Sales take a pro-rata share of cost and of realized premium (`net_premium`); there are no tax lots |
| Covered calls on several holdings: whole contracts per holding | A holding under 100 shares sells nothing (an equal-weight $150k portfolio of $400+ stocks leaves several out); the run warns and names them. Rebalances don't target round lots |

## 10. CLI and config JSON (`optlab/configio.py`, `optlab/cli.py`, `checks/baselines/`)

**Purpose:** run any backtest from a shell or an agent from one JSON file, read it back from any saved run, and
check the documented baselines in one command.

**Commands** (`cd backtest && uv run python -m optlab.cli <cmd>`; `uv` runs the project without installing it, so
there is no `optlab` script entry):

| Command | What it does |
|---|---|
| `run <config.json> [--json] [--save] [--label L]` | Runs it and prints final equity, total return, CAGR, max DD, Sharpe, trades, premium, options P&L, call-aways, contracts, dividends, max loan, margin calls, warnings. `--json` prints the API's run JSON (same shape as `POST /api/backtest` / `/api/portfolio/backtest`). `--save` stores it with the API's `save_run()`: `results/webapp/<id>.json`, `index.json`, analysis store, so it shows in the Runs drawer. With `expect`, it compares and exits 1 on a miss. |
| `validate <config.json> [--no-data] [--json]` | Every error at once (unknown fields, bad enums, `problems()`), plus warnings: ignored overlay fields, unpinned moving defaults, and the API's run warnings that need lake prices (`portfolio.warnings_for`, overlay data start, unknown ticker); `--no-data` skips the lake. Exit 1 if invalid. |
| `export <run_id \| run.json \| config.json> [-o F] [--no-expect]` | The fully resolved config: every field explicit. From a run it adds `expect` = the run's final equity (to the cent) and trades, and `source` (id, created_at, snapshot). |
| `schema` | JSON Schema (draft 2020-12), generated from `engine.Config`, `PortfolioConfig`, the API's `CHOICES`/`PCHOICES` and the dataclass field comments. |
| `presets [--export DIR]` | Lists the web app's options and portfolio presets (26 portfolio since 2026-12-07, §4 "Presets"), or writes each one resolved as `<name>.json`. |
| `check [--suite F\|DIR] [-k NAME]… [-j N] [-v] [--json]` | Runs the suite (default `checks/baselines/`) in N threads (default 4): one table row per case (all stats with `-v` or on a failure), expected vs got vs diff, and the wall time and lake snapshot. Exit 1 on any FAIL. |
| `report <run_id \| run.json \| config.json> [-o F] [--json] [--rf X]` | QuantStats tear sheet + extended metrics; see §11. `run ... --report [F]` does the same after a run. |

**Format (version 1):**
```json
{"version": 1, "kind": "portfolio", "name": "ko-cc-rebuy", "label": "check: ko-cc-rebuy",
 "description": "...", "tags": [],
 "portfolio": {"holdings": [{"symbol": "KO", "weight": 1.0}], "start": "2024-02-01", "capital": 62000,
               "rebalance": "none", "dividends": "cash"},
 "options": {"structure": "Covered call", "call_delta": 0.15, "target_dte": 35, "dte_min": 28, "dte_max": 49,
             "monthly_only": false, "entry_freq": "weekly", "take_profit_pct": 60, "exit_sessions_before_expiry": 0,
             "called_away": "rebuy", "cc_reenter_after_rebuy": false},
 "expect": {"final_equity": 93188.24, "trades": 46, "max_loan": {"value": 121, "abs": 0.5}}}
```
- `kind` `options`: `options` is the strategy (omitted = all defaults); no `portfolio`. `kind` `portfolio`:
  `portfolio` plus `options` = the overlay or `null`. In an overlay, `start`, `end`, `capital`, `margin_model`,
  `pm_move`, `margin_call` and `interest_on_cash` come from the portfolio (`overlay_config()`); setting them warns.
- Partial configs fill from the defaults exactly as the API does: `configio` imports `webapp.api`'s
  `config_kwargs`, `portfolio_kwargs`, `_coerce`, `options_only_problems`, `CHOICES`, presets, payload builders and
  `save_run` (importing `webapp.api` starts no server; it takes ~0.7 s). No rule is re-implemented. On top of the
  API, unknown fields are errors that name the field and suggest the closest one (the API ignores them).
- Also read: a saved/exported run JSON (its `config`), the API bodies `{"config": {...}}` and
  `{"portfolio": {...}, "options": {...}}`, and bare settings (with a warning).
- Saved runs that predate a field: `configio.LEGACY_MISSING` fills it with the value that reproduces the run
  (`cc_reenter_after_rebuy: false`). A covered-call run saved with `called_away: "rebuy"` before about 07:21 UTC
  on 2026-11-09 used today's `rebuy_margin`; the reader warns but does not rewrite it. A field the engine no longer
  has is dropped with a warning (only for run JSONs; in a config it is an error).
- `expect`: stat → number, or `{"value", "abs", "rel"}`. A bare number is exact to its last written decimal
  (162277.38 → ±0.005, −0.1971 → ±0.00005, an integer exactly). Stats: anything in the engine's stats (a superset
  of the payload's `stats`), plus `skipped_entries`, `calls_uncovered_events`, `warnings` (count),
  `lake_snapshot`, `attribution_residual` (Σ attribution − (final − capital)), `attribution.<part>` and
  `cc.<SYMBOL|TOTAL>.<column>` (the `cc_holdings` rows).
- Tags: `defaults` marks the cases that read today's defaults on purpose; `xfail` marks a documented number that
  does not reproduce (reported as `xfail`, not a failure; `XPASS` once it does).

**Round-trip guarantee:** `export <run>` then `run` gives the identical run: same final equity, trade list and
daily equity series, bit for bit, on the same lake snapshot. Checked 2026-11-09 (snapshot 36065) on
`20261109-064928-bd47` (options, SPY put, 160,899.37 / 101 trades), `20261109-073549-ed1b` (6-stock covered calls
with re-entry, 1,813,530.98 / 184), `20261109-072108-ef12` (round lots, saved before `cc_reenter_after_rebuy`:
filled `false`, 265,961.52 / 201) and `20261109-063344-571f` (8 holdings, no overlay, 8,162,921.50). The web app's
Config JSON dialog exports the same shape, and its import loads it back into the builder field for field.

**Current (snapshot 65169-65184, 2026-12-05):** `check -j 2` → `67/69 cases passed, 2 failed; 672 stats`, 241 s wall.
The two failures are `struct-box-spx-long` (Sharpe 16.582 → 16.579) and `struct-box-spx-short` (−18.354 → −18.351):
final equity, trades and drawdown match; the box's tiny return variance makes its Sharpe move with each Treasury
`rates_daily` revision (data drift, not code). Re-pin them only with the user's OK; any other failure is a finding.

**2026-12-06 (83 cases, 4 new `quotes-*`, §4v):** `80/83` at `-j 1` (368 s): the same three known misses as below (two box Sharpe drifts, `pf-acwi-aapl-fund-fees`); the 79 older cases are unchanged by `quotes` (off by default).

**2026-12-06 (79 cases, 10 new `ext-*`, §4r-§4u):** `76/79` at `-j 1`. The third miss is `pf-acwi-aapl-fund-fees`
(`fund_expenses` 9,173.83 → 8,600.47, `avg_expense_ratio` 0.00191 → 0.00179; final equity unchanged): an expense-ratio
refresh in the lake, reproduced on unchanged origin/main at snapshot 66415. Known drift, accepted by the user 2026-12-06.

**The suite as first written** (`checks/baselines/`, one file per case; 79 cases now): 48 cases covering §2 (default run), §3 (VIX, events,
SPX), §4 (buy and hold, all cash + overlay, SPY + put overlay with attribution), §4b (money market, pool,
dividends cash/money market/monthly), §4c (rate match, fund fees), §4d (KO preset with `rebuy`, re-entry,
`rebuy_margin`, `cash`, buy and hold, the $150k UI-preset signature, MSFT basis guard and `skip`; the 6-stock
$150k/$1M runs in every rebuy mode, per-holding contracts/P&L/call-aways/shares/uncovered days, monthly
rebalancing, the leftover fixed/1 signature, buy and hold, re-entry with monthly entries; round lots on 6-stock
and the owner's 8-holding config in both rebuy modes), §4e (`pf-put-hold-ko`, `pf-put-hold-tech5`: short puts
from cash, assigned and held), §4f (`pf-put-hold-tech5-volcap`, `pf-put-hold-ko-early-assign`,
`ko-cc-early-assign`: volume cap + impact, early put and call assignment). Every case spells out every field (written resolved),
except the three `defaults-*` cases (an empty options config, the KO preset and the 6-stock $1M run without
`called_away`/`cc_reenter_after_rebuy`), which follow the defaults on purpose.

**Expected (snapshot 36084, 2026-11-09):** `check -j 4` → `48/48 cases passed, 0 failed; 280 stats`, about 85 s
wall (45/45 and 251 stats before the three §4f cases; 43/43 and 233 before the two §4e cases). The two monthly-rebalancing `rebuy_margin` cases (276,192.55 and 1,676,491.95) were `xfail` until the
pending-rebuy clearing was limited to `called_away: "rebuy"`; they now pass.

**How to add a case:** write the config (partial is fine), run `optlab export case.json -o
checks/baselines/<name>.json --no-expect` to make it explicit, add `name`, `description` and `expect`, then
`optlab check -k <name>`. Use `tags: ["defaults"]` only for a case meant to follow today's defaults. Never edit an
expectation to make a case pass: a moved baseline is a finding (see each section's failure signatures).

**Failure signatures → cause:**
- Many cases off by small amounts at once → the lake snapshot moved (data reload); compare the snapshot in the
  summary line with the one above, then the trades of a moved case.
- One section's cases fail → that section's engine path changed; read its failure signatures above.
- Only `defaults-*` fail → a default changed (intended or not); the explicit twins tell which.
- `unknown stat` → the stat name isn't in the engine's stats or the derived list (typo, or the stat was renamed).
- `error: options.x: unknown field` on a run JSON → never (they're dropped with a warning); on a config → a typo
  or a field that was removed from `Config`.
- `run --save` doesn't show in the Runs drawer → it went to another `results/webapp/` (run from `backtest/`), or the
  drawer was open before the save (it refetches on open).

### 10b. Sweep, jitter, walk-forward (`optlab/sweep.py`, `optlab.cli sweep`)

**Purpose:** is a parameter choice robust or lucky? Grid over dotted config paths, rank by a target under
constraints, then: neighbours of the best cell (plateau vs spike), entry-timing jitter, walk-forward. Syntax:
`docs/CLI.md`.

**Invariant:** every run is `configio.parse → resolve → execute`, exactly what `run` does, on the config resolved
once (`Resolved.doc()`) and then edited by path. A cell equals `run` of the same config bit for bit. Runs fan out to
`-j` spawned processes (`spawn`, never `fork`: the parent may hold a DuckDB connection). Each worker keeps
`webapp.api._stores` and `data._gmemo`, so only its first run pays the lake reads. `DUCKDB_MEMORY_LIMIT` is 3 GB per
worker unless set. RSS is about 2 GB per worker on the 5-name basket. Nothing writes to the lake or `results/`.
- `--link` fields are evaluated after the grid values, in order (`ast` whitelist: arithmetic, dotted paths,
  min/max/round/int/float/abs).
- Jitter and walk-forward change `portfolio.start`/`end` (and the overlay's copy) or `options.start`/`end`.
- A walk-forward test run starts from `capital` in cash at the test start. It is not the continuation of the train
  run.
- `--wf-splits K` cuts the base window into K+1 equal session blocks.
- Verdict:
  - plateau: the median ±1-step neighbour drop is ≤ 0.5 × grid IQR and the worst drop is ≤ 1 IQR;
  - spike: the median drop is ≥ 1 IQR;
  - otherwise, ridge.
- "Most robust" is the passing cell with the best mean of itself and its neighbours. Edge cells have fewer
  neighbours.
- Benchmarks:
  - `bench_<target>` from each run's own stats (SPY for a portfolio, the underlying for options);
  - one extra buy & hold run of the holdings (`options: null`), skipped with `--no-buyhold`.

**Check:**
```bash
cd backtest && jq 'del(.name,.description,.expect)' checks/baselines/pf-put-hold-tech5.json > /tmp/t5.json
uv run python -m optlab.cli sweep /tmp/t5.json --grid options.put_delta=0.15 --json   # rows[0] == `run /tmp/t5.json --json` stats
```

**Expected (snapshot 36084, 2026-11-09):**
- 1×1 check: 43/43 numeric stats are identical to `run` (646,103.142249931, 160 trades, Sharpe 0.4499580006100054),
  ~7 s.
- `tech5_aligned`: daily entries, DTE 36–54, 30% BP, base $1,541,105.07 and Sharpe 1.0869.
  - Grid: put_delta {.10,.15,.20,.25} × target_dte {30,45,60} × take_profit_pct {50,70,90,null}, with
    `--link options.dte_min=options.target_dte-9 --link options.dte_max=options.target_dte+9`, target sharpe,
    constraint `max_drawdown > -0.55`. Result: 49 runs in 58 s at `-j 6`, 47/48 pass.
  - Best 0.10/45/70 (Sharpe 1.1999); the base 0.15/45/70 ranks 12/48. Verdict RIDGE: the median neighbour drop is
    0.88 × IQR. Every `null` take-profit cell is in the bottom 16.
  - `--jitter 10`: Sharpe 1.060–1.087 (std 0.007); final equity $1.38M–$1.54M (std 4.0%). Shift 0 is the best of
    the ten.
  - `--wf-splits 2 --wf-test-grid` (anchored): 245 runs in 172 s. Mean IS Sharpe 2.00 → mean OOS 1.50; the fixed
    config's OOS is 1.31. The IS/OOS rank correlation is −0.40 and −0.03.

**Failure signatures → cause:**
- The 1×1 row ≠ `run` → config drift: a field set outside `resolve()`, or `with_window` touched the doc without a
  window.
- `error: first cell ...` → a bad `--grid`/`--link` path or a value `resolve()` rejects; the message names the
  field.
- Every cell has the same stats → the path doesn't reach the engine. Example: `options.start` in a portfolio run,
  where the overlay takes `portfolio.start`.
- Workers OOM or the box swaps → lower `-j` (~2 GB RSS each).

## 11. Extended stats and tear sheets (`optlab/report.py`, QuantStats)

**Purpose:** the library's view of a run: extended metrics (Sharpe with rf, probabilistic Sharpe, Ulcer, VaR/CVaR,
alpha/beta, drawdown table, monthly table) and QuantStats' HTML tear sheet, next to Optlab's own pinned `stats`.

**Code:**
- `optlab/report.py`: `qs()` (lazy import, ~1.5 s: matplotlib + seaborn; Agg backend, font warnings silenced),
  `returns()`, `risk_free()`, `metrics()`, `drawdown_table()`, `monthly_returns()`, `run_report()` (the payload's
  `report` block), `tearsheet_html()` (one at a time under a lock: QuantStats plots through pyplot's global state).
- `optlab/engine.py` `_curve_stats()`: `sharpe`, `sharpe_excess`, `volatility`, `max_drawdown` come from
  `quantstats.stats`; `stats()` sets `rf` and passes it in.
- **Which Sharpe to read:** `sharpe_excess` (net of the mean 1M T-bill over the run). `sharpe` is rf = 0 and is kept
  for old runs and readers. With `interest_on_cash` and low buying-power use, the T-bill interest alone gives a large
  rf = 0 Sharpe: on 2026-12-05 an SPY short put printed 2.458 at rf = 0 and 1.130 net, and a run with 0 trades printed
  132 at rf = 0. `run` prints both; `index.json`, `sweep` (`--target sharpe_excess`, columns `Sharpe xs` / `Sharpe rf0`),
  the Runs drawer and compare, and the result tiles show the net one first. Runs saved earlier have only `sharpe`.
- **`options_pnl`** (every options and portfolio run): the option positions' own P&L = credits − buybacks/settlements
  − fees + open marks (`flow` in `simulate()`), excluding cash interest and stock; = Σ `trades.pnl` when nothing is
  open at the end. In `stats`, the `run` summary, `report`, `index.json` and sweep (`opt P&L`).
- `webapp/api.py` `report_block()` (added to every new run payload), `GET /api/runs/{id}/tearsheet` (cached as
  `results/webapp/<id>.tearsheet.html`) and `/report`. `optlab/cli.py` `report`, `run --report`.
- Library: `quantstats` 0.0.86 (pyproject `quantstats>=0.0.86`). It runs on pandas 3.1.1 / Python 3.13 without
  patches. The forks (`quantstats-lumi`, `empyrical-reloaded`) weren't needed.

**Invariant:** returns = `equity.pct_change()` from the first session's close, 252 periods a year, for both the
engine and the report. Then:

| Metric | Engine `stats` | QuantStats (`report.metrics`) | Must match? |
|---|---|---|---|
| Sharpe | QS `sharpe`, rf = 0 | `sharpe_rf0` (same); `sharpe` uses rf = mean T-bill | `stats.sharpe` == `sharpe_rf0` exactly |
| Sharpe net of T-bill | `sharpe_excess` (QS `sharpe` with `stats.rf` = `report.risk_free()`; also `bench_sharpe_excess`) | `sharpe` | exactly (same rf, same returns) |
| Volatility | QS `volatility` | `volatility` | exactly |
| Max drawdown | QS `max_drawdown` (daily closes, from the first close) | `max_drawdown` | exactly (≤ 1e-15: QS rebuilds prices by cumprod); pinned in 6 suite cases |
| Total return | ours: final / **capital** − 1 | from the first session's **close** | differs by the first session's fills and fees; pinned in 2 cases; stays ours |
| CAGR | ours: from capital, calendar days / 365.25 | from the first close, years = returns / 252 | differs (e.g. 0.040260 vs 0.040530); stays ours |
| Sortino | ours: mean / std of the losing days only | mean / √(Σ losing² / all days) (downside deviation) | differs (0.326 vs 0.510); stays ours |
| Calmar | ours: our CAGR / max DD | QS CAGR / max DD | follows CAGR |

`rf` is the mean of `lake.rates_daily.short_rate` over the run's sessions (a constant, annual fraction), or 0 when
the lake can't be read; `rf_source` says which. QS's `information_ratio` is daily, not annualised; `alpha` is
daily × 252 without rf; `recovery_factor` is Σ returns / |max DD| (not compounded).

**Check:**
```bash
cd backtest && uv run python -m optlab.cli report 20261109-083300-e26a     # saved run: no re-run, ~4 s
echo '{"version":1,"kind":"options","options":{}}' > /tmp/d.json && uv run python -m optlab.cli report /tmp/d.json
uv run python -m optlab.cli check -k opt-spy-put-default -k buyhold -k pf-put-hold -k ko-cc-rebuy-margin -v  # the 6 cases pinning max_drawdown
```

**Expected (snapshot 36084, 2026-11-09):**

| Run | rf | Optlab Sharpe / Sortino / max DD / CAGR | QuantStats Sharpe rf=0 (rf) / Sortino rf=0 / max DD / CAGR |
|---|---|---|---|
| Default options run (SPY 30Δ put, $162,277.38, 23 trades) | 4.08% | 0.3353 / 0.3264 / −0.1971 / 4.026% | 0.3353 (0.0723) / 0.5104 / −0.1971 / 4.053% |
| `20261109-083300-e26a` (Tech CC, 5 megacaps, $910,294) | 4.44% | 1.0939 / 1.5319 / −0.2394 / 24.221% | 1.0939 (0.8974) / 1.6516 / −0.2394 / 24.317% |
| 100% SPY + default put overlay (2024-11-08 →, $150k) | 4.08% | 0.7493 / 0.9246 / −0.2428 / 14.536% | 0.7493 (0.5607) / 1.1017 / −0.2428 / 14.656% |

- The tear sheet is ~0.75 MB of HTML: the title is the run label, then an Optlab note line (run id, library, rf
  and its source), 14 inline SVG charts, and 3 tables (Key Performance Metrics, EOY Returns vs Benchmark, Worst 10
  Drawdowns). There are no external scripts. Cold: ~2.4 s through the API (QuantStats already imported), ~4 s
  from the CLI; cached: ~0.04 s.
- `report` adds ~0.1–0.3 s per run payload (the rates lookup is memoized per process).

**Failure signatures → cause:**
- A pinned `max_drawdown` or a Sharpe moved after a quantstats upgrade → QS changed a definition (e.g. the
  phantom baseline in `max_drawdown`, ddof in `sharpe`). Pin the version, or restore the formulas in
  `_curve_stats` (git history) and keep QS only in `report`.
- `stats.sharpe` ≠ `report.metrics.sharpe_rf0` → the engine and the report were fed different returns (e.g. a capital-based
  first return was prepended to one of them).
- `rf_source` starts with `none (rates unavailable` → the lake attach failed (no `.env`); Sharpe (rf) = Sharpe rf=0.
- `report: {"error": ...}` on a run → an exception in `run_report` (the run is still saved). Reproduce with
  `uv run python -m optlab.cli report <id>`.
- A tear sheet shows stale numbers → the cached `<id>.tearsheet.html` is newer than the run file. Use `?refresh=1`
  or delete the file.
- Stderr floods with `findfont: Font family 'Arial' not found` → something imported quantstats before
  `report.qs()` set the font logger to ERROR. Import it only through `report.qs()`.
- The first run in a fresh process takes ~1.5 s longer → the lazy QuantStats import (the server warms it at start).
