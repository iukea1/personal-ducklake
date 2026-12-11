"""Rebuild the gold tables (daily from morning.sh, and hourly after maintenance from backfill.py).

    issuer_links        symbol -> SEC CIK, including delisted names (security_master.issuer_cik falls back to it)
    cik_lineage         successor CIK -> the CIKs it replaced (8-K12B + notice + identical XBRL facts; cik_lineage.py),
                        incremental: only successors whose evidence can still change are re-matched (~20 s full)
    silver.events_*     canonical corporate events from bronze actions / yahoo_actions (events.py adapters)
    event_overrides     overrides/corporate_events.csv, reloaded every run
    corporate_events    silver events resolved against prices, with price factors (resolve_events.py)
    split_history       applied split-type corporate_events, one row per (symbol, ex_date)
    option_split_successors
                        every option contract listed before a split since 2024-02 -> its successor contract
                        (option_successors.py; one contract-range query per split over option_bars, ~40 s)
    eps_quarterly       first-filed quarterly diluted EPS, converted to today's share basis (Q4 = FY - Q1..Q3)
    shares_outstanding  shares per filing (cover page, or weighted-average diluted when the cover page is missing
                        or off by more than 3x), converted to today's share basis

    data_issues         every anomaly found above, merged with the previous run (new issues -> data/logs/issues.log)
    quarantine_summary  rows per contracts.py rule (the counts behind data_issues' bronze_excluded / contract_flag),
                        so readers need not scan the silver.quarantine view; left as it was when nothing was counted

    insider_activity, analyst_actions, news_mentions_daily
                        classified insider lines, analyst rating changes and news mentions per (session, ticker),
                        updated INCREMENTALLY by activity.py (only rows that arrived since the last run)
    market_breadth_daily, spy_skew_daily, implied_correlation_daily, option_volume_daily
                        market history per session (market_gold.py): the newest 5 stored sessions and anything
                        newer are recomputed each run
    earnings_move       implied (ATM straddle / spot) vs realized move per earnings release (earnings_move.py):
                        only events that are new, changed, recent or whose inputs arrived since the last run
    sp500_membership    point-in-time S&P 500 membership spells: the newest Wikipedia snapshot (stage sp500) walked
                        back through its change list (sp500_gold.py; full replace, ~2 s)
    option_intraday_daily, stock_bars_1h
                        per (contract, session) intraday summary and session-aligned hourly stock bars from the minute
                        bars (minute_gold.py): only keys whose minutes arrived since the last run are recomputed;
                        months missing from the table (or on another LOGIC_VERSION) are rebuilt whole
                        All three: a full rebuild on --gold-full, an empty table or a new LOGIC_VERSION in the module;
                        scripts/build_gold.py runs them alone

prices_adjusted, eps_ttm and valuation_daily (views) read these, so prices, EPS and shares share one basis.
Each table is replaced in one transaction (delete all + insert; the incremental tables delete and re-insert only
the rows they recompute); readers never see it half-built. Last, views that declare `requires` on these tables are
synced (they stay on their old definition while a required table is empty).

    .venv/bin/python scripts/derive.py [--force] [--gold-full]
    .venv/bin/python scripts/derive.py --only option_split_successors   # that step alone (reads split_history)
    .venv/bin/python scripts/derive.py --only cik_lineage [--gold-full]  # that step alone (silver SEC tables)
    .venv/bin/python scripts/derive.py --only option_intraday_daily,stock_bars_1h [--gold-full]   # minute summaries
    .venv/bin/python scripts/derive.py --only sp500_membership                         # after a new sp500 snapshot

Safety gate: before touching silver or gold, and again before replacing gold, derive checks that its inputs look
complete (see check_inputs) and exits 2 with gold left as it was if they do not. --force skips the gate, for a
deliberate fresh rebuild (an empty or new lake).
"""
from __future__ import annotations

import argparse
import os
import sys
import time

os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '8GB')  # resolution joins every price bar; backfill passes its own
from stock_lake.ingest import collectors  # noqa: E402  (loads .env -> shared lake)
from stock_lake.gold import activity  # noqa: E402
from stock_lake.gold import cik_lineage  # noqa: E402
from stock_lake.gold import earnings_move  # noqa: E402
from stock_lake.gold import market_gold  # noqa: E402
from stock_lake.gold import minute_gold  # noqa: E402
from stock_lake.gold import sp500_gold  # noqa: E402
from stock_lake.gold import option_successors  # noqa: E402
from stock_lake.gold.events import build_silver_events  # noqa: E402
from stock_lake.core.lake import Lake, column_types  # noqa: E402
from stock_lake.gold.resolve_events import (CORPORATE_EVENTS, SPLIT_HISTORY, compare_inferred, detect_issues,  # noqa: E402
                            load_overrides, merge_issues, rebuild, resolve, summary)
from stock_lake.core.sqlparts import PERIODIC_FORMS, RAW_SIP, cum_factor, sec_ticker, sql_in  # noqa: E402

# Company name -> match key: upper case, SEC state tags ('/DE/') and share-class wording dropped, punctuation
# to spaces, legal-form words (INC, CORP, CO, LTD, PLC, HOLDINGS, THE, ...) removed. A temp macro on the connection.
NORM_NAME_MACRO = r'''
CREATE OR REPLACE TEMP MACRO norm_name(s) AS nullif(trim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
  regexp_replace(upper(s), '\s*[/\\][A-Z .-]{1,12}[/\\]?\s*$', ''),
  '\b(EACH REPRESENTING|PAR VALUE|REPRESENTING)\b.*$', ''),
  '&', ' AND ', 'g'),
  '[^A-Z0-9]+', ' ', 'g'),
  '\b(CLASS [A-Z]|SERIES [A-Z]|COMMON STOCK|CAPITAL STOCK|COMMON SHARES|ORDINARY SHARES|SUBORDINATE VOTING SHARES|'
  || 'AMERICAN DEPOSITARY SHARES|AMERICAN DEPOSITARY RECEIPTS|AMERICAN DEPOSITARY|DEPOSITARY SHARES|SPONSORED|ADSS|ADS|ADRS|ADR|'
  || 'SHARES OF BENEFICIAL INTEREST|BENEFICIAL INTEREST|INCORPORATED|INC|CORPORATION|CORP|COMPANY|COS|CO|LIMITED|LTD|PLC|'
  || 'HOLDINGS|HOLDING|THE|LLC|L P|LP|N V|NV|S A|SA|AG|SE|STOCK|SHARES)\b', ' ', 'g'),
  ' +', ' ', 'g')), '')'''

# Symbol -> CIK candidates by method (see lake_docs issuer_links). Reads silver only, never security_master,
# which reads issuer_links. Needs NORM_NAME_MACRO.
ISSUER_LINK_CTES = f'''
px AS (SELECT symbol, min(trade_date) AS first_d, max(trade_date) AS last_d
       FROM lake.silver.prices WHERE {RAW_SIP} GROUP BY 1),
cur AS (  -- 1. SEC's current ticker map (dash -> dot: BRK-B -> BRK.B)
  SELECT {sec_ticker('ticker')} AS symbol, min(issuer_cik) AS issuer_cik, arg_min(company_name, issuer_cik) AS matched_name
  FROM lake.silver.issuer_ticker_map GROUP BY 1),
tick AS (  -- 2. tickers SEC lists per entity in the submissions file
  SELECT {sec_ticker('trim(ticker)')} AS symbol, min(issuer_cik) AS issuer_cik, arg_min(name, issuer_cik) AS matched_name
  FROM (SELECT issuer_cik, name, unnest(string_split(tickers, ',')) AS ticker FROM lake.silver.sec_entities WHERE tickers IS NOT NULL)
  WHERE trim(ticker) <> '' GROUP BY 1),
sn AS (  -- every current and former SEC name, normalized
  SELECT issuer_cik, sec_name, norm_name(sec_name) AS norm FROM (
    SELECT issuer_cik, name AS sec_name FROM lake.silver.sec_entities WHERE name IS NOT NULL
    UNION
    SELECT issuer_cik, f.name FROM (SELECT issuer_cik, unnest(from_json(former_names, '[{{"name": "VARCHAR"}}]')) AS f
                                    FROM lake.silver.sec_entities WHERE former_names IS NOT NULL))
  WHERE length(norm_name(sec_name)) >= 3),
an AS (  -- Alpaca names of priced symbols, normalized
  SELECT s.symbol, norm_name(s.name) AS norm, px.first_d, px.last_d
  FROM lake.silver.securities s JOIN px USING (symbol) WHERE length(norm_name(s.name)) >= 3),
periodic AS (SELECT DISTINCT issuer_cik, filing_date FROM lake.silver.sec_filings WHERE form IN {sql_in(PERIODIC_FORMS)}),
notice AS (SELECT DISTINCT issuer_cik, filing_date FROM lake.silver.sec_filings WHERE form IN ('25', '25-NSE', '15-12B', '15-12G')),
cand AS (  -- 3. same normalized name, and the CIK filed periodic reports while the symbol traded (+-1 year)
  SELECT an.symbol, sn.issuer_cik, min(sn.sec_name) AS matched_name, any_value(an.first_d) AS first_d,
    any_value(an.last_d) AS last_d
  FROM an JOIN sn USING (norm)
  WHERE EXISTS (SELECT 1 FROM periodic f WHERE f.issuer_cik = sn.issuer_cik
                AND f.filing_date BETWEEN an.first_d - 365 AND an.last_d + 365)
  GROUP BY 1, 2),
noticed AS (  -- a delisting/deregistration notice within 120 days of the last bar confirms the match
  SELECT c.*, EXISTS (SELECT 1 FROM notice n WHERE n.issuer_cik = c.issuer_cik
                      AND n.filing_date BETWEEN c.last_d - 120 AND c.last_d + 120) AS confirmed
  FROM cand c),
nm AS (  -- one candidate, or exactly one confirmed among several; anything else is ambiguous and dropped
  SELECT symbol, issuer_cik, matched_name, CASE WHEN confirmed THEN 'high' ELSE 'medium' END AS confidence
  FROM noticed
  QUALIFY count(*) OVER (PARTITION BY symbol) = 1
       OR (confirmed AND count(*) FILTER (WHERE confirmed) OVER (PARTITION BY symbol) = 1))'''

ISSUER_LINKS = f'''
WITH {ISSUER_LINK_CTES},
links AS (
  SELECT symbol, issuer_cik, 'sec_current' AS method, 'high' AS confidence, matched_name, 1 AS prio FROM cur
  UNION ALL SELECT symbol, issuer_cik, 'sec_tickers', 'high', matched_name, 2 FROM tick
  UNION ALL SELECT symbol, issuer_cik, 'name_match', confidence, matched_name, 3 FROM nm)
SELECT symbol, issuer_cik, method, confidence, matched_name, now() AS derived_at
FROM links
WHERE symbol IN (SELECT symbol FROM lake.silver.securities UNION SELECT symbol FROM px)
QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY prio, issuer_cik) = 1'''

# Product of split ratios after a filing date, per CIK (split history of one ticker for the CIK).
SPLIT_FACTOR_CTES = f'''
cikmap AS (  -- a ticker from SEC's current map when the CIK has one, else a linked (delisted) symbol
  SELECT issuer_cik, symbol FROM lake.security_master WHERE issuer_cik IS NOT NULL
  QUALIFY row_number() OVER (PARTITION BY issuer_cik ORDER BY cik_source = 'sec_current' DESC, symbol) = 1),
cum AS (  -- for any date before ex_date: product of this and all later ratios
  SELECT symbol, ex_date, {cum_factor('ratio')} AS factor
  FROM lake.split_history WHERE ratio > 0)'''

EPS_QUARTERLY = f'''
WITH {SPLIT_FACTOR_CTES},
f AS (
  SELECT issuer_cik, concept, period_start, period_end, period_end - period_start AS days,
    -- first filed; same-day facts (two filings, or one filing repeating the period) tie-break on accession, then
    -- value, so value, form and accession come from one fact and every rebuild picks the same one
    min(filed_date) AS filed_date, arg_min(value, (filed_date, accession_number, value)) AS eps_reported,
    arg_min(form, (filed_date, accession_number, value)) AS form,
    arg_min(accession_number, (filed_date, accession_number, value)) AS accession_number
  FROM lake.silver.financial_facts
  WHERE concept IN ('EarningsPerShareDiluted', 'EarningsPerShareBasic') AND taxonomy = 'us-gaap'
    AND unit = 'USD/shares' AND period_start IS NOT NULL AND filed_date IS NOT NULL AND period_end >= DATE '2014-01-01'
  GROUP BY 1, 2, 3, 4),
pick AS (  -- diluted when the period has it, else basic
  SELECT * FROM f
  QUALIFY row_number() OVER (PARTITION BY issuer_cik, period_start, period_end
                             ORDER BY concept = 'EarningsPerShareDiluted' DESC) = 1),
conv AS (
  SELECT p.*, m.symbol, coalesce(c.factor, 1) AS split_factor, p.eps_reported / coalesce(c.factor, 1) AS eps
  FROM pick p LEFT JOIN cikmap m USING (issuer_cik)
  ASOF LEFT JOIN cum c ON c.symbol = m.symbol AND p.filed_date < c.ex_date),
q AS (
  SELECT * FROM conv WHERE days BETWEEN 80 AND 100
  QUALIFY row_number() OVER (PARTITION BY issuer_cik, period_end
                             ORDER BY abs(days - 91), filed_date, period_start, accession_number) = 1),
fy AS (SELECT * FROM conv WHERE days BETWEEN 350 AND 380),
q4 AS (
  SELECT fy.issuer_cik, any_value(fy.symbol) AS symbol, (max(q.period_end) + INTERVAL 1 DAY)::DATE AS q4_start,
    fy.period_end, any_value(fy.concept) AS concept,
    any_value(fy.eps) - sum(q.eps) AS eps, any_value(fy.filed_date) AS filed_date, any_value(fy.form) AS form,
    any_value(fy.accession_number) AS accession_number
  FROM fy JOIN q ON q.issuer_cik = fy.issuer_cik AND q.period_end > fy.period_start AND q.period_end < fy.period_end - 30
  GROUP BY fy.issuer_cik, fy.period_start, fy.period_end HAVING count(*) = 3
  -- two fiscal years can share a period_end with different starts (365 vs 371 days, or a restated start):
  -- keep the first-filed one, so (issuer_cik, period_end) stays unique
  QUALIFY row_number() OVER (PARTITION BY fy.issuer_cik, fy.period_end
                             ORDER BY any_value(fy.filed_date), fy.period_start) = 1)
SELECT issuer_cik, symbol, period_start, period_end, 'reported' AS quarter_source, concept, eps_reported,
  split_factor, eps, filed_date, form, accession_number, now() AS derived_at
FROM q
UNION ALL
SELECT q4.issuer_cik, q4.symbol, q4.q4_start, q4.period_end, 'derived_q4', q4.concept, NULL,
  NULL, q4.eps, q4.filed_date, q4.form, q4.accession_number, now()
FROM q4 WHERE NOT EXISTS (SELECT 1 FROM q WHERE q.issuer_cik = q4.issuer_cik AND q.period_end = q4.period_end)'''

SHARES_OUTSTANDING = f'''
WITH {SPLIT_FACTOR_CTES},
dei AS (  -- cover-page count, classes summed, per filing date
  SELECT issuer_cik, filed_date, accession_number, max(period_end) AS as_of, sum(value) AS shares_reported
  FROM lake.silver.financial_facts
  WHERE concept = 'EntityCommonStockSharesOutstanding' AND taxonomy = 'dei' AND filed_date >= DATE '2014-01-01'
  GROUP BY 1, 2, 3
  QUALIFY row_number() OVER (PARTITION BY issuer_cik, filed_date ORDER BY accession_number DESC) = 1),
wf AS (  -- weighted-average shares per quarter or fiscal year, as first filed
  SELECT issuer_cik, concept, period_start, period_end, period_end - period_start AS days,
    min(filed_date) AS filed_date, arg_min(value, filed_date) AS shares_reported,
    arg_min(accession_number, filed_date) AS accession_number
  FROM lake.silver.financial_facts
  WHERE taxonomy = 'us-gaap' AND unit = 'shares' AND period_start IS NOT NULL AND filed_date >= DATE '2014-01-01'
    AND concept IN ('WeightedAverageNumberOfDilutedSharesOutstanding', 'WeightedAverageNumberOfSharesOutstandingBasic')
    AND (period_end - period_start BETWEEN 80 AND 100 OR period_end - period_start BETWEEN 350 AND 380)
  GROUP BY 1, 2, 3, 4),
w AS (  -- one figure per filing date: the latest period, diluted over basic, quarter over year
  SELECT issuer_cik, filed_date, accession_number, period_end AS as_of, shares_reported,
    CASE WHEN concept = 'WeightedAverageNumberOfDilutedSharesOutstanding' THEN 'weighted_diluted'
         ELSE 'weighted_basic' END AS shares_source
  FROM wf WHERE shares_reported > 0
  QUALIFY row_number() OVER (PARTITION BY issuer_cik, filed_date
    ORDER BY period_end DESC, concept = 'WeightedAverageNumberOfDilutedSharesOutstanding' DESC, days) = 1),
dw AS (  -- each cover-page count next to the nearest weighted figure filed the same day or earlier
  SELECT d.*, w.filed_date AS w_filed, w.as_of AS w_as_of, w.shares_reported AS w_shares,
    w.accession_number AS w_accession, w.shares_source AS w_source,
    w.shares_reported IS NULL OR d.filed_date - w.filed_date > 200
      OR d.shares_reported BETWEEN w.shares_reported / 3 AND w.shares_reported * 3 AS ok
  FROM dei d ASOF LEFT JOIN w ON w.issuer_cik = d.issuer_cik AND d.filed_date >= w.filed_date),
s AS (  -- the cover page when it agrees within 3x (or there is nothing to check it against), else the weighted figure
  SELECT issuer_cik, filed_date,
    CASE WHEN ok THEN accession_number ELSE w_accession END AS accession_number,
    CASE WHEN ok THEN as_of ELSE w_as_of END AS as_of,
    CASE WHEN ok THEN shares_reported ELSE w_shares END AS shares_reported,
    CASE WHEN ok THEN 'dei' ELSE w_source END AS shares_source
  FROM dw
  UNION ALL  -- filing dates with a weighted figure and no cover-page count (multi-class issuers)
  SELECT issuer_cik, filed_date, accession_number, as_of, shares_reported, shares_source FROM w
  WHERE NOT EXISTS (SELECT 1 FROM dei WHERE dei.issuer_cik = w.issuer_cik AND dei.filed_date = w.filed_date))
SELECT s.issuer_cik, m.symbol, s.filed_date, s.as_of, s.shares_reported, coalesce(c.factor, 1) AS split_factor,
  s.shares_reported * coalesce(c.factor, 1) AS shares, s.accession_number, now() AS derived_at, s.shares_source
FROM s LEFT JOIN cikmap m USING (issuer_cik)
ASOF LEFT JOIN cum c ON c.symbol = m.symbol AND s.filed_date < c.ex_date'''


def add_missing_columns(lake: Lake, table: str):
    """CREATE TABLE IF NOT EXISTS never adds columns to an existing table: append any that lake.TABLES declares but
    the lake lacks. New columns therefore go at the END of a TABLES entry (rebuild inserts by position)."""
    have = {r[0] for r in lake.db.execute("""SELECT column_name FROM duckdb_columns()
        WHERE database_name = 'lake' AND table_name = ?""", [table]).fetchall()}
    added = [(c, t) for c, t in column_types(table) if c not in have]
    for col, sql_type in added:
        lake.db.execute(f'ALTER TABLE lake.{table} ADD COLUMN {col} {sql_type}')
        print(f'{table}: added column {col} {sql_type}', flush=True)
    if added:
        lake.sync_comments()


# Gate thresholds: a lake with less than this looks half-loaded (or is a stray empty local lake), and gold built
# from it would replace years of resolved events with a stub (2026-11-08: a test accident left corporate_events
# holding only inferred rows).
MIN_BRONZE_ACTIONS = 300_000
MIN_SILVER_ALPACA = 100_000
MIN_SHARE_OF_PREVIOUS = 0.9  # silver / resolved Alpaca events vs the previous corporate_events' Alpaca rows


def _count(lake: Lake, sql: str):
    try:
        return lake.db.execute(sql).fetchall()[0][0]
    except Exception:  # a missing table counts as empty
        return 0


def check_inputs(lake: Lake, stage: str):
    """Problems that make a gold rebuild unsafe, as messages (empty list = go).

    stage 'bronze' (before anything is written): lake.main.actions has >= MIN_BRONZE_ACTIONS rows.
    stage 'silver' (after build_silver_events): silver.events_alpaca has >= MIN_SILVER_ALPACA rows and >= 90% of
        the Alpaca-sourced rows in the current corporate_events.
    stage 'resolved' (after resolve, before gold is replaced): temp.ce_full holds >= 90% of those Alpaca-sourced rows
        (catches resolution reading the wrong or an empty relation, e.g. only inferred events)."""
    problems = []
    prev = _count(lake, "SELECT count(*) FROM lake.main.corporate_events WHERE sources LIKE '%alpaca%'")
    if stage == 'bronze':
        n = _count(lake, 'SELECT count(*) FROM lake.main.actions')
        if n < MIN_BRONZE_ACTIONS:
            problems.append(f'bronze actions has {n:,} rows (< {MIN_BRONZE_ACTIONS:,})')
    elif stage == 'silver':
        n = _count(lake, 'SELECT count(*) FROM lake.silver.events_alpaca')
        if n < MIN_SILVER_ALPACA:
            problems.append(f'silver.events_alpaca has {n:,} rows (< {MIN_SILVER_ALPACA:,})')
        if n < MIN_SHARE_OF_PREVIOUS * prev:
            problems.append(f'silver.events_alpaca has {n:,} rows, under {MIN_SHARE_OF_PREVIOUS:.0%} of the '
                            f'{prev:,} Alpaca-sourced rows in corporate_events now')
    elif stage == 'resolved':
        n = _count(lake, "SELECT count(*) FROM temp.ce_full WHERE sources LIKE '%alpaca%'")
        if n < MIN_SHARE_OF_PREVIOUS * prev or n == 0:
            problems.append(f'resolution produced {n:,} Alpaca-sourced events, under {MIN_SHARE_OF_PREVIOUS:.0%} of '
                            f'the {prev:,} in corporate_events now')
    return problems


def gate(lake: Lake, stage: str, force: bool):
    """Exit 2 (gold untouched) when check_inputs finds a problem, unless force."""
    problems = check_inputs(lake, stage)
    if not problems:
        return
    if force:
        print(f'gate ({stage}) overridden by --force:', '; '.join(problems), flush=True)
        return
    print(f'derive: refusing to rebuild gold, inputs look incomplete ({stage}):', file=sys.stderr)
    for p in problems:
        print(f'  - {p}', file=sys.stderr)
    print('  corporate_events, split_history and data_issues were left as they were. Check that .env points at '
          'the shared lake and the actions load is complete; use --force for a deliberate fresh rebuild.',
          file=sys.stderr, flush=True)
    raise SystemExit(2)


def successors(lake: Lake):
    """Rebuild option_split_successors (full replace). A failure or a refused build leaves the table as it was and
    does not stop derive."""
    print('option split successors:', flush=True)
    try:
        option_successors.build(lake.db)
        if option_successors.write(lake):
            print('  ', lake.db.execute(f"""SELECT method, count(*) FROM lake.{option_successors.TABLE}
                GROUP BY 1 ORDER BY 1""").fetchall())
    except Exception as exc:  # noqa: BLE001
        print(f'   {option_successors.TABLE} failed, left as it was: {exc!r}', flush=True)


def lineage(lake: Lake, full: bool = False):
    """Update cik_lineage (incremental unless full). A failure leaves the table as it was and does not stop derive;
    a malformed overrides/cik_lineage.csv line raises."""
    print('cik lineage:', flush=True)
    res = cik_lineage.run(lake, full=full)
    if res.get('written'):
        print('  ', lake.db.execute(f"""SELECT hops, is_primary, status, count(*) FROM lake.{cik_lineage.TABLE}
            GROUP BY ALL ORDER BY ALL""").fetchall())


# temp.contract_counts (resolve_events.contract_counts, run by detect_issues) -> lake.quarantine_summary. The silver
# events' rejects arrive twice under one rule (the build's count, and the rescan of the built table: 0), so sum.
QUARANTINE_SUMMARY = '''SELECT table_name, rule, min(action), sum(rows)::BIGINT, now()
FROM temp.contract_counts GROUP BY table_name, rule'''


def quarantine_summary(lake: Lake):
    """Replace lake.quarantine_summary from temp.contract_counts. Nothing counted (an empty contract_counts) or a
    failure leaves the table as it was and does not stop derive. Returns the rows written (0 when skipped)."""
    try:
        if not lake.db.execute('SELECT count(*) FROM temp.contract_counts').fetchone()[0]:
            print('quarantine_summary: no contract counts, left as it was', flush=True)
            return 0
        return rebuild(lake, 'quarantine_summary', QUARANTINE_SUMMARY)
    except Exception as exc:  # noqa: BLE001
        try:
            lake.db.execute('ROLLBACK')
        except Exception:  # noqa: BLE001  (no transaction open)
            pass
        print(f'quarantine_summary failed, left as it was: {exc!r}', flush=True)
        return 0


def sp500(lake: Lake):
    """Rebuild sp500_membership (full replace). No snapshot, a refused build or a failure leaves the table as it was
    and does not stop derive."""
    print('sp500 membership:', flush=True)
    try:
        sp500_gold.build(lake.db, log=lambda m: print('  ', m, flush=True))
    except Exception as exc:  # noqa: BLE001
        print(f'   {sp500_gold.TABLE} failed, left as it was: {exc!r}', flush=True)


ONLY_STEPS = ('option_split_successors', 'cik_lineage', 'sp500_membership', *minute_gold.BUILDERS)


def minute_summaries(lake: Lake, full: bool = False, tables: list[str] | None = None):
    """Update option_intraday_daily / stock_bars_1h (minute_gold.py). A table that fails or refuses is left as it
    was (logged); derive goes on."""
    print('minute summaries:', flush=True)
    return minute_gold.build_all(lake.db, full=full, tables=tables, log=lambda m: print('  ', m, flush=True))


def main(argv: list[str] | None = None, lake: Lake | None = None):
    """lake: an open Lake to use (tests); default the lake .env points at, closed at the end."""
    p = argparse.ArgumentParser(description='Rebuild the silver events and gold tables.')
    p.add_argument('--force', action='store_true',
                   help='rebuild even when the inputs look incomplete (deliberate fresh rebuild)')
    p.add_argument('--gold-full', action='store_true',
                   help='rebuild the incremental gold tables (cik_lineage, activity.py, market_gold.py, '
                        'earnings_move.py, minute_gold.py) in full')
    p.add_argument('--only', type=lambda s: [x.strip() for x in s.split(',') if x.strip()],
                   help=f"run only these steps, comma-separated (no gate, no data_issues): {', '.join(ONLY_STEPS)}; "
                        'cik_lineage and the minute tables honor --gold-full')
    args = p.parse_args(argv)
    if args.only and set(args.only) - set(ONLY_STEPS):
        p.error(f"--only: unknown step(s) {', '.join(sorted(set(args.only) - set(ONLY_STEPS)))}")
    t0 = time.time()
    own = lake is None
    lake = lake or Lake(collectors.ROOT / 'lake')
    try:
        if args.only:
            if 'option_split_successors' in args.only:
                successors(lake)
            if 'cik_lineage' in args.only:
                lineage(lake, full=args.gold_full)
            if 'sp500_membership' in args.only:
                sp500(lake)
            minute = [t for t in args.only if t in minute_gold.BUILDERS]
            if minute:
                minute_summaries(lake, full=args.gold_full, tables=minute)
            print(f"derive --only {','.join(args.only)} done in {time.time() - t0:.0f}s", flush=True)
            return
        gate(lake, 'bronze', args.force)
        lake.db.execute(NORM_NAME_MACRO)
        rebuild(lake, 'issuer_links', ISSUER_LINKS)  # first: security_master (and so cikmap below) reads it
        print('  ', lake.db.execute("""SELECT method, confidence, count(*) FROM lake.issuer_links
            GROUP BY ALL ORDER BY ALL""").fetchall())
        lineage(lake, full=args.gold_full)  # SEC tables only; the backtest's market-cap fallback reads it
        print('silver events:', flush=True)
        built = build_silver_events(lake)
        gate(lake, 'silver', args.force)
        rejects = [(table, rule, 'reject', n) for table, r in built.items() for rule, n in r['rejects'].items()]
        load_overrides(lake)
        print('resolving corporate events:', flush=True)
        resolve(lake.db)
        gate(lake, 'resolved', args.force)
        lake.db.execute("CREATE OR REPLACE TEMP TABLE old_inferred AS SELECT symbol, ex_date FROM lake.split_history "
                        "WHERE source = 'inferred'")
        rebuild(lake, 'corporate_events', CORPORATE_EVENTS)
        applied, flagged = summary(lake.db)
        print(f'   inferred splits: {applied:,} applied, {flagged:,} flagged')
        kept = compare_inferred(lake.db)
        if kept:
            print('   previously inferred splits now:', kept)
        rebuild(lake, 'split_history', SPLIT_HISTORY)
        print('  ', lake.db.execute("""SELECT count(*) FILTER (WHERE source = 'inferred') AS inferred,
            count(*) FILTER (WHERE ex_date <> ex_date_recorded) AS snapped FROM lake.split_history""").fetchall()[0],
              '(inferred, snapped)')
        successors(lake)  # reads split_history; data_issues below reads it (option_successor_missing)
        rebuild(lake, 'eps_quarterly', EPS_QUARTERLY)
        add_missing_columns(lake, 'shares_outstanding')  # shares_source (2026-11-08)
        rebuild(lake, 'shares_outstanding', SHARES_OUTSTANDING)
        print('  ', lake.db.execute("""SELECT shares_source, count(*) FROM lake.shares_outstanding
            GROUP BY ALL ORDER BY ALL""").fetchall())
        # Incremental gold: after issuer_links (insider tickers) and corporate_events / shares_outstanding (the
        # market tables read prices_adjusted and shares). A table that fails or refuses is left as it was.
        print('activity and market tables:', flush=True)
        for mod in (activity, market_gold):
            mod.build_all(lake.db, full=args.gold_full, log=lambda m: print('  ', m, flush=True))
        print('earnings move:', flush=True)  # reads earnings_releases_sec, option bars, prices_adjusted, iv_daily
        earnings_move.build_all(lake.db, full=args.gold_full, log=lambda m: print('  ', m, flush=True))
        minute_summaries(lake, full=args.gold_full)  # reads only the minute tables and the calendar
        sp500(lake)  # reads silver sp500_*, ticker_history / ticker_segments (issuer_links) and security_master
        print('detecting data issues:', flush=True)
        detect_issues(lake.db, extra_counts=rejects)
        quarantine_summary(lake)  # from detect_issues' contract_counts
        merge_issues(lake, issues_log=collectors.ROOT / 'logs' / 'issues.log')
        changed = lake.sync_views()  # views guarded by `requires` go live once their tables have rows
        print('views changed:', ', '.join(changed) or 'none')
        print(f'derive done in {time.time() - t0:.0f}s', flush=True)
    finally:
        if own:
            lake.close()


if __name__ == '__main__':
    main()
