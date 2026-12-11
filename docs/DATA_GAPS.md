# Data gaps

What data the research and trading questions need, what the lake holds for each (measured, not taken from the docs),
what is missing, and whether a free source covers the gap. Only free sources are recommended; paid ones are listed for
the record. The study rules are in [RESEARCH.md](RESEARCH.md), the tables in [ETL.md](ETL.md) §7, the known data
errors in [ETL.md](ETL.md) §11.

**Read this when** you plan a study (its "Data coverage" slot), propose or load a new source, or a result's caveat
says "the lake has no X".

**Update this when** a study hits a gap that isn't listed (add a row), a source is loaded or found not to work (change
the row's recommendation and the inventory), or a "have" range moves a lot. Every number here comes from a query or a
page read on the date given; rerun the query instead of trusting an old figure.

**Contents:** [1. Gap table](#1-gap-table) · [2. Shortlist](#2-shortlist-top-5-loads) ·
[3. What we have](#3-what-we-have-snapshot-2026-12-06) · [4. Process](#4-process)

## 1. Gap table

Measured 2026-12-06: "have" from read-only lake queries, "free source" from fetching the page, file or API that day
(curl or WebFetch, generic User-Agent). "Not verified" means the page was blocked or JS-only. Effort: S = a hand
loader or a column added to an existing parser (≤ 1 day), M = a new stage or a multi-file loader, L = a new source
family or a long backfill. Needs come from the study caveats in [RESEARCH.md](RESEARCH.md) and `research/*/README.md`,
the holdings screener ([ETL.md](ETL.md) §7.7), [ROADMAP.md](../ROADMAP.md) (no data items) and [ETL.md](ETL.md) §11.

In progress elsewhere (2026-12-06), not built here: a DoltHub SPY option loader; a daily SPY/SPX/SPXW chain snapshot
at 0-60 DTE on Alpaca's indicative feed; Optlab quote fills (PR #88, merged); a round-3 SPX study on
`optionsdx_spx_quotes`.

| Need | Data required | What we have (table, measured range, traps) | Gap | Free source (verified how) | Effort | Recommendation |
|---|---|---|---|---|---|---|
| SPX put studies on real bid/ask through crashes (`spx_put_income`, `spx_put_defense`: "real window has no crash") | SPX EOD option quotes, every expiration, 2008 onward | `optionsdx_spx_quotes` 2010-01-04..2023-12-29, 3,115 sessions, SPX only, no OI, 6.6% bid = 0, 31 source sessions missing; `option_bars` SPX trades from 2024-03-07 (30-60 DTE puts only from 2026-03-02); `options_eod` has no SPX | 2008-2009; 2014; 2021-01..06; 2024 onward as quotes | OptionsDX shop lists SPX EOD 2010-2023 only (shop page read; per-month prices load by AJAX, not seen), so 2008-09 and 2024+ are not offered; 2014 and 2021-H1 are inside the offered years. DoltHub `options` has no SPX (no rows for SPX, SPXW, ^SPX, XSP on 2024-06-14). 2024+: no free full-chain history found | S (2014, 2021-H1); none (2008-09) | **In progress** for 2024+ forward (chain snapshot). 2014 / 2021-H1: check whether the OptionsDX months download at $0 and load with `lake optionsdx`. 2008-09: **model around** (engine B, labeled) |
| Settle AM-settled SPX monthlies correctly (round-3 study; `optionsdx_spx_quotes` trap 1) | SPX special opening quotation (SET) per expiration | Nothing. `index_prices` SPX open is Yahoo's open, 2.5-10 points from SET on the days checked (2020-01-17: 3,323.66 vs 3,326.19; 2020-03-20: 2,431.94 vs 2,437.98; 2026-11-20: 7,150.39 vs 7,160.81) | Whole history | **Cboe** `cdn.cboe.com/api/global/us_indices/daily_prices/SET_History.csv` (fetched): DATE, SET, daily 1998-07-09..2026-12-04, 6,987 rows, plain CSV, no login, no licence line in the file. Cboe's settlement-values pages are JS-only (not used) | S | **Loaded** (2026-12-06, built; prod backfill pending): symbol `SET` in `index_prices` (stage `index_prices`, Cboe CSV, 2000-01-04 on, refreshed each morning) and `optionsdx_spx_quotes.settlement_date` / `settlement_value` (SET for AM rows, SPX close for PM rows). Measured on the file: 214 of the 215 AM settlement mornings 2010-2025 have a SET (Cboe skips 2020-10-16) |
| Open interest for the screener, liquidity filters and OI-weighted studies | Per-contract daily OI history | `open_interest_history` OI dates 2026-11-02..2026-12-02 (44 dates in all; a handful of stale contracts back to 2025-05-08), 5,848 underlyings; Alpaca keeps no OI history | Everything before 2026-11-02 | None free found: OptionsDX files and DoltHub `option_chain` have no OI column (column lists checked); OCC per-series data is paid per a search snippet (theocc.com pages returned Cloudflare 403, not verified); Cboe DataShop EOD has OI but is paid (page read) | — | **Accept** for contract-level OI: keep the morning snapshot (missed mornings are lost). **Loaded** (2026-12-06, built; prod backfill pending) for aggregate daily OI per product: Cboe's market statistics, `cboe_options_daily` → `cboe_put_call_daily` (call/put OI for SPX + SPXW, index, equity, ETP, VIX and ~20 small products, 2019-10-07 on, refreshed each morning) |
| SPX and market put/call ratios past 2023 (Optlab Options tab; sentiment studies) | Daily put and call volume for SPX and for whole product families | OptionsDX SPX quote volume 2010-01-04..2023-12-29 only (a median 16% of Cboe's SPX volume); `option_volume_daily` / `put_call_opra_daily` all-exchange (OPRA) from 2024-02, index options effectively from 2026 only (SPX OPRA / Cboe 0.000 in 2024, 0.008 in 2025, 0.974 in 2026); `cboe_put_call_daily` 2003-10-17 on is Cboe's own venue, not the market (equity OPRA / Cboe 8.2-9.3x; SPX ≈ 1:1 since SPX trades only on Cboe; measured 2026-12-08) | All-exchange (OPRA) equity / ETP / index put/call before 2024-02 (Cboe venue only); OPRA source gaps 2024-03-15, 2024-03-18, 2025-09-10 (next row) | **Cboe** (files fetched 2026-12-06): daily market-statistics JSON `cdn.cboe.com/data/us/options/market_statistics/daily/YYYY-MM-DD_daily_options` 2019-10-07 onward (volume, OI, put/call per product); put/call CSV archives `.../volume_and_call_put_ratios/*.csv` (total/index/equity 2003-10-17.., ETP 2006-11.., VIX 2006-02.., SPX 2010-07-06..2019-10-04). Cboe's terms: informational use; storing in a database needs written consent, so personal research only, never redistributed | M | **Loaded** (2026-12-06, built; prod backfill pending): stages `cboe_options` (morning) and `cboe_pc_archive` (once), table `cboe_options_daily`, view `cboe_put_call_daily`; Optlab's SPX put/call panel reads it |
| Covered-call early assignment (`exdiv_assignment`: "a proxy, not assignments") | Exercise/assignment by series, or at least by class | Nothing | All | OCC: theocc.com returned Cloudflare 403; `marketdata.theocc.com` guesses 404; not verified (published statistics are expected to be aggregate only) | — | **Model around** (rational-exercise proxy, strict column) |
| Insider signal by role and plan (`insider_clusters`: "no role and no 10b5-1 data") | Officer / director / 10% owner, officer title, Rule 10b5-1 flag per filing | `insider_transactions` 10.1M lines, dense 2006..2026-09; columns have owner CIK only. `bulk.py` already reads `REPORTINGOWNER.tsv` but keeps only `RPTOWNERCIK`. `sec_filings.accepted_at` exists (the study used filing date) | Role, title, 10b5-1 | **SEC Insider Transactions Data Sets** (page read): quarterly ZIPs 2006-01..2026-09; readme PDF (fetched) lists `REPORTINGOWNER.RPTOWNER_RELATIONSHIP` (OFFICER, DIRECTOR, TENPERCENTOWNER, OTHER) and `RPTOWNER_TITLE`; the page says the 2023-2025 sets were updated in July 2025 with `AFF10B5ONE` in SUBMISSION. Form 4 XML (2026-12-03 AAPL filing fetched) has `isDirector`, `isOfficer`, `officerTitle`, `aff10b5One` | S | **Loaded** (2026-12-06, PR #100): `insider_owners` (4,874,337 rows, 2006 on) + view `insider_activity_roles`; backfill was a re-parse of the cached sets (OPERATIONS "SEC 8-K items and insider owners backfill"). Measured on the cached sets: 96.5% of open-market buy lines get a role; since 2023-04 every buy/sell line has the 10b5-1 box (6.0% of buys, 54.0% of sells TRUE) |
| Insider signals at filing-time latency (`insider_roles`: the lake gets Form 4s a median 53 days after filing) | Form 4 purchases within a day of filing | `insider_activity_roles` via the quarterly SEC Form 345 data sets, out about 10 days after the filing's quarter ends (Optlab `DATASET_LAG_DAYS`): 24 / 53 / 77 days after filing (p10 / p50 / p90) for `insider_roles` primary events, 21 / 49 / 80 for `insider_clusters` clusters (an earlier 75 / 107 / 142 measured filing → `source_retrieved_at`, i.e. the 2026-12-06 bulk reload) | The last ~1-4 months of Form 4s | EDGAR Form 4 XML per filing (fetched for the role load, see the row above) plus the daily index; not built | M | **Accept**: no insider signal cleared its bar (`insider_clusters`, `insider_roles`); build only if one does |
| Earnings dates as known at entry (`earnings_in_life`: "realized dates, mild look-ahead") | Scheduled date and time as published before the event | `earnings_events` observed only since 2026-11-07; of 32,221 events dated 2025-01-01..2026-12-03, 1,390 were first seen before their date | Schedule history before 2026-11 | Nasdaq `api.nasdaq.com/api/calendar/earnings?date=` (queried, no key): past dates back to ~2008 return the realized record, future dates the schedule, so it is point-in-time only if snapshotted daily. DoltHub `earnings/earnings_calendar` 2020-01-22..2026-12-04, 7,459 symbols, CC BY-SA 4.0, daily commits; whether `dolt_history_earnings_calendar` holds the pre-event schedule timed out (not verified) | M | **Model around** now (most dates are set weeks ahead); keep the Yahoo snapshots running. Verify the DoltHub history before any load |
| Earnings for names that left the universe (`earnings_in_life`: "survivorship of Yahoo coverage") | Release date for every issuer, incl. delisted | `earnings_latest`: current S&P 500 members 98.8-99.8% covered per year 2016-2026; former members 38.9% (2016) to 65.4% (2024). `sec_filings` has 8-Ks for all 203 members removed 2016-06..2026-12 (with CIK); Yahoo has earnings for 104 of them | Former members, delisted names | **SEC submissions JSON** (`data.sec.gov/submissions/CIK0000320193.json` fetched): per-filing `items` (e.g. "2.02,9.01") and `acceptanceDateTime`, AAPL 8-K 2.02 rows 2004-10-13..2026-11-02. The lake already parses this JSON (`bulk.py`, nightly submissions.zip) but drops `items`. Also DoltHub `earnings_calendar` keeps delisted names (TWTR, ATVI, SIVB, FRC rows seen), CC BY-SA 4.0 | S | **Loaded** (2026-12-06, PR #100): `sec_filing_items` (3,369,185 rows) + view `earnings_releases_sec` (454,163 releases). In prod, former-member years with an earnings date: 94.1% (Yahoo 51.0%); current 98.8% (Yahoo 99.3%). Measured on the cached zip: former-member years with an earnings date 90.8-100% (Yahoo 38.9-65.4%); 203 of 213 removed members have Item 2.02 8-Ks |
| Single-stock option premiums at the bid (screener; `premium_iv_filters`, `earnings_in_life`: "last-trade fills, 3% haircut is a guess") | EOD bid/ask for single-stock chains at 15-30Δ, 30-45 DTE | `options_eod` 2026-11-09..2026-12-04: 8 roots (AAPL, AMZN, GOOGL, KO, META, MSFT, NVDA, TSLA), one expiration (~7 DTE), 16 strikes, indicative feed; no SPY. Everything else is last trades | Real bid/ask at the screener's DTEs; any history | **DoltHub `options/option_chain`** (SQL API queried): bid, ask, IV, greeks, no OI/volume, 2019-02-09..2026-12-04, daily, CC BY-SA 4.0; thin: SPY on 2024-06-14 had 3 expirations (14, 28, 49 DTE) × 21 strikes × C/P. **OptionsDX** (shop read): AAPL, TSLA, NVDA EOD 2016-2023, QQQ 2012-2023, SPY 2010-2023, free registration; $0 per file not confirmed (prices by AJAX) | M | **Load** after the SPY loader lands (shortlist 4, 5) |
| Fill realism for SPY/SPX short puts (`short_put_robustness`: "no SPY quotes") | SPY EOD quotes | Last trades from 2024-02-01; no SPY in `options_eod` | Quotes | DoltHub (above, 2019+, thin) and OptionsDX SPY 2010-2023 (above) | M | **In progress** (DoltHub SPY loader, chain snapshot); OptionsDX SPY: shortlist 4 |
| Complete all-exchange option volume per session (`put_call_opra_daily`, unusual volume, liquidity screens) | Every OPRA option bar of every session | `option_bars` 2024-02-01 on. Source gaps (audit 2026-12-08): **2024-03-15** partial session, ~44% of the expected volume, bars for 09:30-~11:00 missing (equity OPRA / Cboe 3.09 vs ~10 on the sessions around it); **2025-09-10** 476 equity tickers missing (2,633 tickers with volume vs ~3,050-3,100; equity OPRA / Cboe 7.48 vs 8.9-9.9); **2024-03-18** 47 tickers missing (equity OPRA / Cboe 9.04, inside the normal range); 2024-02-02 has no bars at all (ETL.md §11) | Those sessions | Alpaca refetch first (`option_bars` jobs for the window); else none free verified | S | **Refetch** the three sessions; until then drop or flag them in volume and put/call series (ETL.md §11) |
| Intraday stops and entries on quotes | Intraday option NBBO | `option_bars_1m` trades 2024-01-18..2026-12-04 (1.74B rows), not quotes | All quotes | None free verified. Alpaca docs (read): history only since 2024-02, and the free "indicative" feed is "not actual OPRA quotes". OptionsDX intraday (5-30 min) is listed but appears paid | — | **Accept**; use minute trades with slippage |
| Portfolio-margin sizing (`spx_put_income`: "one PM scenario; brokers add house rules") | TIMS scenarios + a broker's house add-ons | Nothing (the studies use a −15% scenario) | House rules | FINRA Rule 4210(g) (page read): broad-index range +6% / −8%, non-high-cap ±10%. Broker house rules: not published in readable form (IBKR page empty to curl) | — | **Model around**: −8% exchange range and a stricter house proxy, both labeled |
| VIX term structure and roll yield (contango filters in `spx_put_defense`) | VX futures daily settles per contract; VIX family history | Index levels only: VIX 2000-01-03, VIX3M 2006-07-17, VIX6M 2008-01-02, VIX1Y and VVIX 2007-01-03, VIX9D 2011-01-03, SKEW 2000-01-03 (Yahoo). No futures | VX futures; VIX/SKEW 1990-1999 | **Cboe CFE** (files fetched): per-expiry `VX_YYYY-MM-DD.csv` from 2013 and archive `CFE_{month}{yy}_VX.csv` from 2004-03-26 (Trade Date, Futures, OHLC, Settle, Volume, EFP, OI; Settle 0 on early rows, use Close; pre-2007 prices on the old ×10 scale); `cfevoloi.csv` 2004-03-26..2026-12-03. Cboe index CSVs: VIX and SKEW from 1990-01-02 | M | **Load** (next after the shortlist) |
| Labels for real vs bad price jumps (`jump_rule_audit`: "77% can't be labeled") | Share counts bracketing every jump day | `shares_outstanding` filed 2014-01-02..2026-11-27, 7,465 symbols. Of 30,912 `suspect_jump` days (5,156 symbols, 2016-2026), 6,367 (20.6%) have a count filed within 120 days on both sides; 19,883 (64.3%) are on symbols with no count at all. 5,249 of 12,865 symbols that traded in 2025 had a count filed that year (ETFs and funds file none) | Counts for non-SEC filers and between filings | None found: DoltHub `stocks` has no share-count column (table list checked); the SEC count is the free source and is already loaded | — | **Accept**; label with corroborating events, not counts |
| Abnormal returns beyond SPY/IWM (`insider_clusters`: "no factor model") | Daily factor returns | Stage `ff_factors` built 2026-12-06 (bronze `factor_returns`, gold view `factor_returns_daily`, weekly); not loaded yet | Lags ~2 months (French's CRSP vintage) | **Kenneth French data library** (5-factor 2x3 and momentum daily zips fetched): Mkt-RF, SMB, HML, RMW, CMA, RF 1963-07-01..2026-09-30, Mom 1926-11-03..2026-09-30, free download, no licence text in the file | S | **Built**: loads on the first weekly run after the merge (or one hand-run job) |
| Bond-market stress measures (`bond_stress_ai`: "HY-minus-Treasury is a proxy") | MOVE index (Treasury implied vol), daily HY and IG option-adjusted spreads | ETF proxies only: HYG, IEF, LQD, TLT, SHY total returns 2016-; their iv30 from 2024-02; `rates_daily` par curve 1990- | MOVE, spread indices | Yahoo serves `^MOVE` (chart API answered 2026-12-06, history from 2002): one more symbol in the `index_prices` stage; spreads: FRED ICE BofA series (timed out from this box 2026-12-06) | S | **Built** (2026-12-06) for MOVE: symbol `MOVE` (Yahoo `^MOVE`, 2002-11-12 on, most bars close-only) in `index_prices`, refreshed each morning by the existing stage. Spread indices: still open (FRED unreachable, ICE licence) |
| Credit market view of issuers (`ai_infra_credit`: "no bond prices, CDS or ratings") | Bond prices or yields per issue (CUSIP), CDS spreads, credit ratings; corporate spread indices | Balance sheets only: `financial_facts` debt, interest and maturity tags (totals, no per-instrument detail), 8-K item 2.03 in `sec_filing_items`; credit ETFs (HYG, LQD, JNK from 2019-05) in `prices` | All issuer-level credit prices | FINRA TRACE API returned 401 without credentials (free key needs registration; free tier contents not checked); FRED (Moody's Baa, ICE BofA spreads) timed out from this box on 2026-12-06; NY Fed SOFR API works (rates, not credit); CDS and ratings: paid only | M | **Check** a FINRA key's free tier first; meanwhile an issuer credit gold table from XBRL |
| Short interest, short volume (no study yet) | Short interest by settlement date; daily short volume | Nothing | All | **FINRA** (queried): Reg SHO daily files `cdn.finra.org/equity/regsho/daily/CNMSshvolYYYYMMDD.txt` from 2018-08-01; consolidated short interest API (no credentials) returned rows for 2017-12-29..2025-12-15 but is labeled OTC | M | **Accept** until a study needs it |
| Stock history before 2016 (model regimes use indices only; `earnings_drift_sec` could not use 8-K dates 2003-2015) | Daily OHLCV incl. delisted names, 2000-2015 | `prices` starts 2016-01-04 (18,980 symbols); indices from 2000 | 1990-2015 single stocks | DoltHub `stocks/ohlcv` 1990-01-02..2026-12-04, `symbol` keeps delisted names (TWTR, last seen 2022-10-23), CC BY-SA 4.0; split/dividend adjustment and survivorship not checked | M | **Accept** until a study needs it |
| Pre-2023 closes that are extended-hours prints (ETL §11) | Official consolidated closes | `prices` before 2023 | Official close | Not checked | — | **Model around** (slippage, as ETL §11 says) |
| Option bars for 2024-02-02 (ETL §11) | That session's bars | Missing in `option_bars`, `iv_daily` | One session | Alpaca has the trades (/trades), not bars | — | **Accept** |

**Paid only, for the record:** Cboe DataShop (option EOD with OI from 2005, intraday, trade-by-type; page read, a
free sample only), OCC series-level OI and volume (per a search snippet, not verified), OPRA quotes on Alpaca's paid
plan (docs read). None is recommended.

## 2. Shortlist: top 5 loads

Ranked by how much a decision depends on the data, per unit of effort. Each one follows [ETL.md](ETL.md) §12 and the
lake-change skill (contract rules and docs before the first load).

1. **Cboe SET history → settle the AM monthlies (S).** *Built 2026-12-06 (prod backfill pending): symbol `SET` in
   `index_prices` through the existing stage, not a hand loader, and `optionsdx_spx_quotes.settlement_value`.* One
   CSV, `SET_History.csv` (1998-07-09..2026-12-04, daily), from the Cboe index CDN that also serves VIX, VIX3M and SKEW history. Load it with a hand loader into a new bronze
   table `cboe_index_prices` (symbol, trade_date, value; key symbol + trade_date), keep it disjoint from the Yahoo
   `index_prices`, and expose SET to `optionsdx_spx_quotes` consumers so AM rows settle on SET instead of the 16:00
   quote. The running round-3 SPX study and every OptionsDX backtest through a monthly expiration need it. A weekly
   stage can come later; the same loader can take VIX and SKEW from 1990 (Cboe has them, the lake starts at 2000).
2. **8-K item codes → earnings dates for every issuer (S).** *Loaded 2026-12-06 (PR #100): side table `sec_filing_items` +
   view `earnings_releases_sec`.* Add `items` to `sec_filings` (it already has `accepted_at`)
   from the submissions JSON that `bulk.py` already parses every night; a column change on an existing stage. Then
   8-K Item 2.02 gives the release date and time for delisted and former S&P names (all 203 former members have
   8-Ks; Yahoo covers 104), as filed, with no look-ahead. A gold view can merge it with `earnings_latest` and flag
   where they disagree. Fixes the survivorship caveat of the earnings studies and the screener's `earnings_in_life`
   for names Yahoo dropped.
3. **Insider roles and 10b5-1 (S).** *Loaded 2026-12-06 (PR #100): `insider_owners` + view
   `insider_activity_roles`.* In `bulk.py`'s `insider_bulk` read `RPTOWNER_RELATIONSHIP` and
   `RPTOWNER_TITLE` from `REPORTINGOWNER.tsv` and `AFF10B5ONE` from `SUBMISSION.tsv` (2023 sets onward), and the
   matching `isDirector`/`isOfficer`/`officerTitle`/`aff10b5One` elements in `parse_ownership_xml`. Store them in a
   new bronze table `insider_owners` (accession, owner CIK, relationship, title, 10b5-1), since one filing can have
   several owners, then reload the quarterly sets 2006..2026-Q3. Lets the insider study split by officer vs
   director and drop planned trades, its two open caveats.
4. **OptionsDX SPY, QQQ and single stocks, EOD (M, if $0).** The shop lists SPY 2010-2023, QQQ 2012-2023 and AAPL,
   TSLA, NVDA 2016-2023 next to the SPX files already loaded. First confirm at checkout that the EOD months cost $0
   (the page loads prices by script; not verified). If free, generalize `stock_lake/ops/load_optionsdx.py` to a
   `ticker` column (new table `optionsdx_eod`, same layout, personal-use licence: no redistribution) and load by hand.
   It gives the short-put and screener studies real bid/ask over 2010-2023, including 2011, 2015-16, 2018, 2020 and
   2022, instead of 2.8 years of last trades.
5. **DoltHub single-stock chains, 2019 onward (M).** Once the in-progress SPY loader lands, run it for the holdings
   and the screener universe: `option_chain` bid/ask/IV/greeks, 2019-02-09..today, daily, CC BY-SA 4.0. The chains
   are thin (SPY: 3 expirations × 21 strikes on 2024-06-14), so it suits 30-45 DTE, 15-30Δ picks by interpolation,
   not wings. Same table as the SPY loader, a `symbol` filter, hand-run then weekly. It covers the 2020 crash and 2022
   for names OptionsDX doesn't offer, and keeps updating after 2023.

Next after these: VIX futures from Cboe CFE (M). Fama-French factors: built (stage `ff_factors`).

## 3. What we have (snapshot 2026-12-06)

A snapshot from `lakecli.py --overview` and targeted queries on 2026-12-06 (lake through the 2026-12-03 session for
daily bars). It goes stale: rerun `--overview` before relying on a range. Rows are table rows; ranges are first..last
data dates.

| Domain | Table / view | Rows | Range | Notes |
|---|---|---|---|---|
| Stock prices | `prices` (→ `prices_adjusted`) | 25.7M | 2016-01-04..2026-12-03 | 18,980 symbols; nothing before 2016; pre-2023 closes can be extended-hours prints |
| | `stock_bars_1m` / `stock_bars_1h` | 1,118M / 46.5M | 2024-01-02..2026-12-04 | |
| Indices | `index_prices` (→ `market_regime_daily`) | 71,230 | 2000-01-03..2026-12-03 | SPX, NDX, RUT, DJI, OEX, VIX from 2000; SKEW 2000; VIX3M 2006-07-17; VIX1Y, VVIX 2007; VIX6M 2008; VIX9D 2011; MOVE (Treasury implied vol) 2002-11-12 |
| Rates | `treasury_yields` (→ `rates_daily`) | 100,244 | 1990-01-02..2026-12-03 | par curve |
| Options, trades | `option_bars` (→ `option_bars_clean`) | 188.6M | 2024-02-01..2026-12-03 | 7,217 underlyings in `option_volume_daily`; SPX bars from 2024-03-07 (30-60 DTE puts from 2026-03-02), XSP 2024-06-24, VIX 2025-08-29; no NDX or RUT options |
| | `option_bars_1m` / `option_intraday_daily` | 1,738M / 190M | 2024-01-18..2026-12-04 | trades, not quotes |
| | `option_greeks_daily`, `iv_daily` | 184M / 1.35M | 2024-02-01..2026-12-03 | BS greeks from bar closes; `iv_daily` 5,672 tickers, SPX from 2026-01-30 |
| Options, quotes | `optionsdx_spx_eod` (→ `optionsdx_spx_quotes`) | 27.9M | 2010-01-04..2023-12-29 | SPX only, 3,115 sessions; no 2014, no 2021-01..06; no OI; 6.6% bid = 0 |
| | `options_eod` | 5,120 | 2026-11-09..2026-12-04 | 8 roots (AAPL, AMZN, GOOGL, KO, META, MSFT, NVDA, TSLA), one ~7-DTE expiration, 16 strikes; no SPY or SPX |
| Open interest | `option_contract_observations` (→ `open_interest_history`) | 42.4M | OI dates 2026-11-02..2026-12-02 | 5,848 underlyings; a few stale contracts carry OI dates back to 2025-05-08 |
| Market statistics | `cboe_options_daily` (→ `cboe_put_call_daily`) | ~25k CSV + ~95k JSON rows after the backfill | 2003-10-17..2019-10-04 (CSV), 2019-10-07 onward (JSON) | Cboe aggregates per product (volume, OI from 2019-10, put/call); prod load pending on 2026-12-06 |
| Corporate events | `actions`, `corporate_events`, `dividends_clean`, `split_events`, `delisting_returns` | 394k / 590k / 5,809 delistings | Alpaca 2016-01-04..; Yahoo dividends 1962..; delistings 2016-02-11..2026-12-03 | |
| Earnings | `earnings_events` (→ `earnings_latest`) | 494,574 | 1998..2027 (dense from 2014) | 5,341 symbols; observed only since 2026-11-07 |
| Fundamentals | `financial_facts`, `eps_quarterly`, `shares_outstanding` | 18.3M / 226k / 320k | facts 2009-04-15..; EPS filed 2013-07-26..; shares filed 2014-01-02..2026-11-27 | shares: 14,118 CIKs, 7,465 symbols |
| SEC | `sec_filings`, `sec_entities` | 544k / 21.9k | filings 1992-08-07..2026-12-04 | has `accepted_at`; no 8-K item codes |
| Insiders | `insider_transactions` (→ `insider_activity`) | 10.1M / 7.35M | dense 2006..2026-09 | no role, title or 10b5-1 columns |
| Analysts, holders | `analyst_rating_changes`, `analyst_consensus`, `top_holders`, `holder_breakdown` | 440k / 40.5k / 469k / 23k | rating changes 2011-12-08..2026-11-12; consensus snapshots since 2026-11-08 | Yahoo, current symbols only |
| News | `news` (→ `news_symbols`, `news_mentions_daily`) | 2.33M | silver 2015..2026-12-05 | |
| Universe | `sp500_membership`, `security_master`, `ticker_history` | 898 spells | changes 1976-07-01..2026-10-30 | 503 current members |
| Calendar, macro | `trading_calendar` (→ `sessions`), `macro_events` | 15,127 / 389 | 1970..2029; macro 2016-01-08..2027-12-10 | |
| Market gold | `market_breadth_daily`, `implied_correlation_daily`, `spy_skew_daily` | 2,746 / 1,992 / 712 | 2016-01-04.. / 2019-01-02.. / 2024-02-01..2026-12-03 | |

Not in the lake at all: VIX futures, option exercise/assignment, intraday option quotes, short interest, any option
data before 2024-02-01 other than SPX 2010-2023.

## 4. Process

- **Before planning a study or proposing a source,** read section 1 for the inputs you need. A study's "Data coverage"
  slot ([lake-research skill](../.claude/skills/lake-research/SKILL.md)) cites the row and the measured range.
- **When a study hits a gap that isn't listed,** add a row in its README's caveats and here: the need, the measured
  have, the gap, and either a verified free source or "none found (what was tried)".
- **A new source needs a row here first,** with its free-source check (URL, range, fields, terms, access) done before
  any loader is written. Then follow [ETL.md](ETL.md) §12 (contract rules, adapter and tests before the first load) and
  the lake-change skill.
- **After a load,** change the row's recommendation to "loaded (table)", update section 3, and drop the item from the
  shortlist.
- Paid sources are listed for the record only; don't recommend a purchase here.
