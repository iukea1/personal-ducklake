"""Gold activity tables: classified insider trades, analyst rating changes and daily news mentions, kept up to date
incrementally. scripts/derive.py calls build_all() on every run; scripts/build_gold.py runs it on its own.

    insider_activity      one row per Form 3/4/5 non-derivative line (silver.insider_transactions), with a class,
                          a dollar value, the ticker as of the trade, and duplicate / future-date / tiny flags
    analyst_actions       one row per Yahoo rating change (silver.analyst_rating_changes): normalized action,
                          grades on a 5-level scale, price-target change, rename-mapped current_symbol
    news_mentions_daily   one row per (session_date, ticker) from lake.news_symbols: articles and broadcast articles

Incremental rule: the watermark is ARRIVAL time, never the event date. Late Form 4s and SEC's quarterly bulk files
land with old transaction dates, so a transaction_date watermark would miss them. Each table stores its source's
arrival stamp (source_retrieved_at, or source_max_retrieved_at per news group), so the watermark is max() of that
column: no side file. A run re-classifies the source rows that arrived after (watermark - OVERLAP), plus, for the
keyed tables, every key in silver but not in gold (rows that entered silver with an old retrieved_at, e.g. a reject
rule was loosened) and every key in gold but no longer in silver (re-filed or newly rejected rows). The affected
keys (insider: whole (issuer, owner, date) groups, because the duplicate flag compares lines within a group; news:
(session_date, ticker) groups) are deleted and re-inserted in ONE transaction, so re-delivered rows replace rather
than duplicate, and readers never see a half-written table.

Full rebuild (--full, an empty table, or a stored logic_version that differs from LOGIC_VERSION): the whole table
is classified into a temp table first, then swapped in with one DELETE + INSERT transaction, and only when it holds
at least gold_build.MIN_SHARE_OF_PREVIOUS of the current rows (a broken or empty silver view must not wipe gold). An
incremental run that would remove more than MAX_ORPHAN_SHARE of the table refuses for the same reason.
Bump LOGIC_VERSION[table] whenever its classification SQL changes: the next run rebuilds that table in full.
The version check, the guarded write and build_all() are gold_build.py's.

Known limits (docs/ETL.md section 7.7): rows keep the ticker / current_symbol mapping of the run that classified
them (issuer_links or ticker_history changes reach older rows only on --full); a news article whose symbols change
on re-delivery is added to its new groups but stays counted in the old ones until --full.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from stock_lake.core import gold_build
from stock_lake.core.contracts import ACCESSION_YEAR
from stock_lake.core.gold_build import fmt
from stock_lake.core.sqlparts import RAW_SIP, sec_ticker

if TYPE_CHECKING:
    import duckdb

# Bump a table's number when its classification changes; the next run rebuilds it in full.
LOGIC_VERSION = {'insider_activity': 1, 'analyst_actions': 1, 'news_mentions_daily': 1}
# Re-read source rows that arrived up to this long before the watermark. retrieved_at is a job's START time, so a
# long job can commit rows stamped before a shorter job that committed first; the overlap covers jobs up to 6 h.
OVERLAP = '6 hours'
TINY_USD = 10_000          # insider_activity.is_tiny: value_usd below this
BROADCAST_SYMBOLS = 10     # news_mentions_daily.broadcast_articles: articles tagging more tickers than this
MAX_ORPHAN_SHARE = 0.1

# Relations the SQL reads. Tests and the read-only prod simulation point these at temp views.
SOURCES = {
    'insider': 'lake.silver.insider_transactions',
    'analyst': 'lake.silver.analyst_rating_changes',
    'news': 'lake.silver.news',
    'news_symbols': 'lake.news_symbols',
    'issuer_links': 'lake.issuer_links',
    'prices': 'lake.silver.prices',
    'profiles': 'lake.silver.profiles',
    'ticker_history': 'lake.ticker_history',
    'issuer_ticker_map': 'lake.silver.issuer_ticker_map',
}

# ------------------------------------------------------------------------------------------------ insider_activity

INSIDER_CLASS = '''CASE transaction_code WHEN 'P' THEN 'open_market_buy' WHEN 'S' THEN 'open_market_sell'
    WHEN 'A' THEN 'grant_award' WHEN 'M' THEN 'option_exercise' WHEN 'X' THEN 'option_exercise'
    WHEN 'F' THEN 'tax_withholding' WHEN 'G' THEN 'gift' ELSE 'other' END'''
# Identical lines: same issuer, owner, date, code, shares, price, direction and ownership.
LINE = ('issuer_cik, reporting_owner_cik, transaction_date, transaction_code, shares, price_per_share, '
        'acquired_disposed, ownership_type')
GROUP = ('issuer_cik', 'reporting_owner_cik', 'transaction_date')

# CIK -> ticker candidates: every issuer_links symbol of the CIK, with its raw SIP price span, total dollar volume
# and Yahoo quote type.
INSIDER_CANDIDATES = f'''
CREATE OR REPLACE TEMP TABLE act_cik_symbols AS
WITH px AS (SELECT symbol, min(trade_date) AS first_d, max(trade_date) AS last_d, sum(close * volume) AS dv
            FROM {{prices}} WHERE {RAW_SIP} GROUP BY 1)
SELECT l.issuer_cik, l.symbol, l.method, px.first_d, px.last_d, coalesce(px.dv, 0) AS dv,
  coalesce(p.quote_type = 'EQUITY', false) AS is_equity,
  CASE l.method WHEN 'sec_current' THEN 1 WHEN 'sec_tickers' THEN 2 ELSE 3 END AS prio
FROM {{issuer_links}} l LEFT JOIN px USING (symbol) LEFT JOIN {{profiles}} p USING (symbol)'''

# {scope}: '' (every row) or a filter on alias t restricting to the groups in temp.act_scope.
INSIDER_SQL = f'''
WITH src AS (
  SELECT * FROM {{insider}} t WHERE t.security_kind = 'non_derivative' {{scope}}),
occ AS (  -- the n-th identical line within its accession, and how many identical lines that accession has
  SELECT *, row_number() OVER (PARTITION BY {LINE}, accession_number ORDER BY transaction_index) AS occ_n,
    count(*) OVER (PARTITION BY {LINE}, accession_number) AS acc_lines
  FROM src),
dup AS (  -- an amendment or re-filing repeats lines of an earlier accession: the accession with the most identical
          -- lines (then the earliest accession year, then accession number) keeps them, later copies are duplicates
  SELECT *, row_number() OVER (PARTITION BY {LINE}, occ_n
    ORDER BY acc_lines DESC, {ACCESSION_YEAR.replace('t.', '')}, accession_number) > 1 AS is_duplicate
  FROM occ),
pick AS (  -- ticker as of the trade: a symbol whose price span covers the date (+-30 days), then common stock,
           -- then the nearest span, the most traded, SEC's current map before other links, alphabetical
  SELECT k.issuer_cik, k.transaction_date, c.symbol, c.method
  FROM (SELECT DISTINCT issuer_cik, transaction_date FROM src) k
  JOIN temp.act_cik_symbols c ON c.issuer_cik = k.issuer_cik
  QUALIFY row_number() OVER (PARTITION BY k.issuer_cik, k.transaction_date ORDER BY
    coalesce(k.transaction_date BETWEEN c.first_d - 30 AND c.last_d + 30, false) DESC, c.is_equity DESC,
    c.first_d IS NULL, greatest(c.first_d - k.transaction_date, k.transaction_date - c.last_d, 0),
    c.dv DESC, c.prio, c.symbol) = 1)
SELECT d.accession_number, d.transaction_index, d.issuer_cik, p.symbol AS ticker, p.method AS ticker_method,
  d.reporting_owner_cik, d.transaction_date, d.transaction_code, {INSIDER_CLASS} AS class, d.shares,
  d.price_per_share, CASE WHEN d.price_per_share > 0 THEN d.shares * d.price_per_share END AS value_usd,
  d.security_kind, d.acquired_disposed, d.ownership_type, d.is_duplicate,
  d.transaction_date > (d.retrieved_at AT TIME ZONE 'America/New_York')::DATE AS is_future_dated,
  CASE WHEN d.price_per_share > 0 THEN d.shares * d.price_per_share < {TINY_USD} END AS is_tiny,
  d.retrieved_at AS source_retrieved_at, {{version}} AS logic_version, now() AS derived_at
FROM dup d LEFT JOIN pick p ON p.issuer_cik = d.issuer_cik AND p.transaction_date = d.transaction_date'''

_GROUP_MATCH = ' AND '.join(f'g.{c} IS NOT DISTINCT FROM t.{c}' for c in GROUP)
_IA_KEY = 'g.accession_number = t.accession_number AND g.transaction_index = t.transaction_index'

# ------------------------------------------------------------------------------------------------- analyst_actions

# Broker wording -> 5-level scale (1 strong_sell .. 5 strong_buy). Keys are lower case with runs of spaces, '-' and
# '_' collapsed to one space (GRADE_KEY), so 'Equal-Weight', 'Equal-weight' and 'HOld' all match.
GRADE_SCALE = {
    5: ('strong buy', 'top pick', 'conviction buy', 'action list buy'),
    4: ('buy', 'overweight', 'outperform', 'market outperform', 'sector outperform', 'positive', 'outperformer',
        'accumulate', 'speculative buy', 'long term buy', 'add', 'gradually accumulate', 'above average',
        'trading buy'),
    3: ('neutral', 'equal weight', 'hold', 'market perform', 'sector perform', 'in line', 'sector weight',
        'peer perform', 'perform', 'mixed', 'fair value', 'market weight', 'sector performer', 'average',
        'hold neutral', 'speculative hold', 'performer'),
    2: ('underweight', 'underperform', 'sell', 'reduce', 'negative', 'sector underperform', 'market underperform',
        'underperformer', 'trim', 'below average', 'trading sell', 'sector underweight', 'cautious'),
    1: ('strong sell',),
}
RATING = {1: 'strong_sell', 2: 'sell', 3: 'hold', 4: 'buy', 5: 'strong_buy'}
GRADE_KEY = "lower(trim(regexp_replace({g}, '[\\s_-]+', ' ', 'g')))"
_GRADES = ', '.join(f"('{g}', {s}, '{RATING[s]}')" for s, gs in GRADE_SCALE.items() for g in gs)

# The ticker the security uses today, mapped through ticker_history like news_symbols, but on the day the row was
# RETRIEVED: Yahoo files a company's whole rating history under its ticker at request time (META's rows start in
# 2021, before the FB -> META rename), so graded_at would pick the wrong span (META in 2021 was the Roundhill ETF).
ANALYST_SQL = f'''
WITH a AS (
  SELECT t.*, (t.retrieved_at AT TIME ZONE 'America/New_York')::DATE AS seen_on FROM {{analyst}} t WHERE true {{scope}}),
gm(k, score, rating) AS (VALUES {_GRADES}),
sec AS (SELECT DISTINCT {sec_ticker('ticker')} AS symbol FROM {{issuer_ticker_map}}),
th AS (  -- one span per (symbol, end), as in news_symbols
  SELECT symbol, coalesce(valid_to, DATE '9999-12-31') AS valid_to,
    min(coalesce(valid_from, DATE '0001-01-01')) AS valid_from, min(current_symbol) AS current_symbol
  FROM {{ticker_history}} GROUP BY 1, 2),
m AS (
  SELECT a.*, CASE
      WHEN c.valid_from <= a.seen_on THEN c.current_symbol
      WHEN c.symbol IS NULL AND p.symbol IS NOT NULL AND a.symbol NOT IN (SELECT symbol FROM sec) THEN p.current_symbol
      ELSE a.symbol END AS current_symbol
  FROM a
  ASOF LEFT JOIN th c ON c.symbol = a.symbol AND a.seen_on <= c.valid_to
  ASOF LEFT JOIN th p ON p.symbol = a.symbol AND a.seen_on > p.valid_to),
g AS (
  SELECT m.*, f.score AS from_score, f.rating AS from_rating, o.score AS to_score, o.rating AS to_rating,
    (m.price_target IS NOT NULL AND m.prior_price_target IS NOT NULL AND m.price_target <> m.prior_price_target)
      OR (m.prior_price_target IS NULL AND m.price_target IS NOT NULL
          AND lower(m.price_target_action) IN ('raises', 'lowers', 'adjusts')) AS target_moved
  FROM m
  LEFT JOIN gm f ON f.k = {GRADE_KEY.format(g='m.from_grade')}
  LEFT JOIN gm o ON o.k = {GRADE_KEY.format(g='m.to_grade')})
SELECT symbol, graded_at, firm, current_symbol,
  CASE action WHEN 'up' THEN 'upgrade' WHEN 'down' THEN 'downgrade' WHEN 'init' THEN 'initiate'
    WHEN 'main' THEN CASE WHEN target_moved THEN 'target_only' ELSE 'maintain' END
    WHEN 'reit' THEN CASE WHEN target_moved THEN 'target_only' ELSE 'maintain' END
    ELSE 'other' END AS action,
  action AS source_action, price_target_action, from_grade, to_grade, from_rating, to_rating, from_score, to_score,
  to_score - from_score AS grade_change, price_target, prior_price_target,
  CASE WHEN price_target > 0 AND prior_price_target > 0 THEN price_target / prior_price_target - 1 END AS pt_change_pct,
  retrieved_at AS source_retrieved_at, {{version}} AS logic_version, now() AS derived_at
FROM g'''

_AA_KEY = 'g.symbol = t.symbol AND g.graded_at = t.graded_at AND g.firm = t.firm'

# --------------------------------------------------------------------------------------------- news_mentions_daily

# {window}: a created_at filter on the view (prunes news files) or ''; {scope}: a filter on alias a to the groups in
# temp.act_scope, or ''. Articles are counted once per (session, current ticker): FB + META tags on one article are
# one META mention. An article tags as many tickers as it has distinct current_symbols.
NEWS_SQL = f'''
WITH a AS (
  SELECT DISTINCT id, current_symbol AS ticker, session_date, created_at FROM {{news_symbols}}
  WHERE current_symbol IS NOT NULL AND session_date IS NOT NULL {{window}}),
k AS (SELECT id, count(*) AS nsym FROM a GROUP BY 1),
s AS (SELECT a.* FROM a WHERE true {{scope}})
SELECT s.session_date, s.ticker, count(*)::INTEGER AS articles,
  count(*) FILTER (WHERE k.nsym > {BROADCAST_SYMBOLS})::INTEGER AS broadcast_articles,
  min(s.created_at) AS first_created_at, max(s.created_at) AS last_created_at,
  max(n.updated_at) AS source_max_updated_at, max(n.retrieved_at) AS source_max_retrieved_at,
  {{version}} AS logic_version, now() AS derived_at
FROM s JOIN k USING (id) JOIN {{news}} n ON n.id = s.id
GROUP BY 1, 2'''

_NM_GROUP = 'g.session_date = t.session_date AND g.ticker = t.ticker'


# --------------------------------------------------------------------------------------------------------- runner

def _one(db: duckdb.DuckDBPyConnection, sql: str):
    return db.execute(sql).fetchone()[0]


def _state(db: duckdb.DuckDBPyConnection, gold: str, table: str, full: bool, watermark_col: str):
    """(reason to rebuild in full or None, the stored watermark)."""
    if full:
        return '--full', None
    reason, _, wm = gold_build.needs_full(db, gold, LOGIC_VERSION[table], watermark_col)
    return reason, wm


def _write(db: duckdb.DuckDBPyConnection, gold: str, delete_where: str, log: Callable[..., None], dry_run: bool, **guard: Any):
    """DELETE FROM gold AS t <delete_where> and INSERT temp.act_new in one transaction (gold_build.replace)."""
    return gold_build.replace(db, gold, 'SELECT * FROM temp.act_new', f' AS t {delete_where}', log=log,
                              dry_run=dry_run, **guard)


def _full(db: duckdb.DuckDBPyConnection, gold: str, table: str, sql: str, log: Callable[..., None], dry_run: bool):
    """Classify everything into temp.act_new, then swap it in (unless it looks partial)."""
    t = time.time()
    db.execute(f'CREATE OR REPLACE TEMP TABLE act_new AS {sql}')
    new, old = _one(db, 'SELECT count(*) FROM temp.act_new'), _one(db, f'SELECT count(*) FROM {gold}')
    log(f'  classified {new:,} rows ({time.time() - t:.1f}s); table has {old:,}')
    if not _write(db, gold, '', log, dry_run, rows=new, replaces=old, what=table):
        return {'mode': 'full', 'refused': True, 'rows': new}
    return {'mode': 'full', 'rows': new, 'seconds': time.time() - t}


def _incremental(db: duckdb.DuckDBPyConnection, gold: str, table: str, scope_sql: str, sql: str, delete_where: str, removed_sql: str,
                 log: Callable[..., None], dry_run: bool):
    """scope_sql fills temp.act_scope; sql classifies the scoped rows into temp.act_new; delete_where (alias t) removes
    every stored row they replace. removed_sql counts stored rows that would go and not come back (orphans)."""
    t = time.time()
    db.execute(f'CREATE OR REPLACE TEMP TABLE act_scope AS {scope_sql}')
    scope = _one(db, 'SELECT count(*) FROM temp.act_scope')
    if not scope:
        log(f'  up to date ({time.time() - t:.1f}s)')
        return {'mode': 'incremental', 'scope': 0, 'rows': 0, 'seconds': time.time() - t}
    db.execute(f'CREATE OR REPLACE TEMP TABLE act_new AS {sql}')
    new = _one(db, 'SELECT count(*) FROM temp.act_new')
    old = _one(db, f'SELECT count(*) FROM {gold}')
    gone = _one(db, removed_sql)
    log(f'  {scope:,} keys/groups in scope -> {new:,} rows classified, {gone:,} stored rows dropped '
        f'({time.time() - t:.1f}s)')
    if gone > MAX_ORPHAN_SHARE * old:
        log(f'  REFUSED: would drop {gone:,} of {old:,} rows (silver looks partial); run --full once it is fixed')
        return {'mode': 'incremental', 'refused': True, 'scope': scope, 'rows': new}
    _write(db, gold, delete_where, log, dry_run)
    return {'mode': 'incremental', 'scope': scope, 'rows': new, 'dropped': gone, 'seconds': time.time() - t}


def build_insider(db: duckdb.DuckDBPyConnection, gold: str = 'lake.insider_activity', full: bool = False, src: dict[str, str] | None = None,
                  log: Callable[..., None] = print, dry_run: bool = False):
    src = {**SOURCES, **(src or {})}
    table = 'insider_activity'
    reason, wm = _state(db, gold, table, full, 'source_retrieved_at')
    db.execute(fmt(INSIDER_CANDIDATES, src))
    v = LOGIC_VERSION[table]
    if reason:
        log(f'{table}: full rebuild ({reason})')
        return _full(db, gold, table, fmt(INSIDER_SQL, src, scope='', version=v), log, dry_run)
    ins = src['insider']
    log(f'{table}: incremental from source_retrieved_at > {wm} - {OVERLAP}')
    # Groups to redo: rows that arrived since the watermark (and the groups their keys sat in before), keys in
    # silver but not in gold, keys in gold but no longer in silver.
    scope_sql = f'''
      WITH arrived AS (SELECT * FROM {ins} WHERE security_kind = 'non_derivative'
                         AND retrieved_at > TIMESTAMPTZ '{wm}' - INTERVAL '{OVERLAP}')
      SELECT DISTINCT {', '.join(GROUP)} FROM (
        SELECT {', '.join(GROUP)} FROM arrived
        UNION ALL SELECT {', '.join('g.' + c for c in GROUP)} FROM {gold} g JOIN arrived t ON {_IA_KEY}
        UNION ALL SELECT {', '.join('t.' + c for c in GROUP)} FROM {ins} t
          WHERE t.security_kind = 'non_derivative' AND NOT EXISTS (SELECT 1 FROM {gold} g WHERE {_IA_KEY})
        UNION ALL SELECT {', '.join('g.' + c for c in GROUP)} FROM {gold} g
          WHERE NOT EXISTS (SELECT 1 FROM {ins} t WHERE t.security_kind = 'non_derivative' AND {_IA_KEY}))'''
    in_scope = f'AND EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_GROUP_MATCH})'
    sql = fmt(INSIDER_SQL, src, scope=in_scope, version=v)
    delete_where = (f'WHERE EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_GROUP_MATCH}) '
                    f'OR EXISTS (SELECT 1 FROM temp.act_new g WHERE {_IA_KEY})')
    removed = (f'SELECT count(*) FROM {gold} t WHERE EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_GROUP_MATCH}) '
               f'AND NOT EXISTS (SELECT 1 FROM temp.act_new g WHERE {_IA_KEY})')
    return _incremental(db, gold, table, scope_sql, sql, delete_where, removed, log, dry_run)


def build_analyst(db: duckdb.DuckDBPyConnection, gold: str = 'lake.analyst_actions', full: bool = False, src: dict[str, str] | None = None,
                  log: Callable[..., None] = print, dry_run: bool = False):
    src = {**SOURCES, **(src or {})}
    table = 'analyst_actions'
    reason, wm = _state(db, gold, table, full, 'source_retrieved_at')
    v = LOGIC_VERSION[table]
    if reason:
        log(f'{table}: full rebuild ({reason})')
        return _full(db, gold, table, fmt(ANALYST_SQL, src, scope='', version=v), log, dry_run)
    an = src['analyst']
    log(f'{table}: incremental from source_retrieved_at > {wm} - {OVERLAP}')
    scope_sql = f'''
      SELECT DISTINCT symbol, graded_at, firm FROM (
        SELECT symbol, graded_at, firm FROM {an} WHERE retrieved_at > TIMESTAMPTZ '{wm}' - INTERVAL '{OVERLAP}'
        UNION ALL SELECT t.symbol, t.graded_at, t.firm FROM {an} t
          WHERE NOT EXISTS (SELECT 1 FROM {gold} g WHERE {_AA_KEY})
        UNION ALL SELECT t.symbol, t.graded_at, t.firm FROM {gold} t
          WHERE NOT EXISTS (SELECT 1 FROM {an} g WHERE {_AA_KEY}))'''
    sql = fmt(ANALYST_SQL, src, scope=f'AND EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_AA_KEY})', version=v)
    delete_where = f'WHERE EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_AA_KEY})'
    removed = (f'SELECT count(*) FROM {gold} t WHERE EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_AA_KEY}) '
               f'AND NOT EXISTS (SELECT 1 FROM temp.act_new g WHERE {_AA_KEY})')
    return _incremental(db, gold, table, scope_sql, sql, delete_where, removed, log, dry_run)


def build_news(db: duckdb.DuckDBPyConnection, gold: str = 'lake.news_mentions_daily', full: bool = False, src: dict[str, str] | None = None,
               log: Callable[..., None] = print, dry_run: bool = False):
    src = {**SOURCES, **(src or {})}
    table = 'news_mentions_daily'
    reason, wm = _state(db, gold, table, full, 'source_max_retrieved_at')
    v = LOGIC_VERSION[table]
    if reason:
        log(f'{table}: full rebuild ({reason})')
        return _full(db, gold, table, fmt(NEWS_SQL, src, window='', scope='', version=v), log, dry_run)
    log(f'{table}: incremental from source_max_retrieved_at > {wm} - {OVERLAP}')
    # Articles that arrived (new, or re-delivered: edits, re-tags) -> their (session, ticker) groups. Those groups
    # are recounted from every article in them: the view is read by created_at over the affected sessions only.
    db.execute(f'''CREATE OR REPLACE TEMP TABLE act_arrived AS
        SELECT id, created_at FROM {src['news']}
        WHERE retrieved_at > TIMESTAMPTZ '{wm}' - INTERVAL '{OVERLAP}' AND symbols <> \'\'''')
    lo, hi = db.execute('SELECT min(created_at), max(created_at) FROM temp.act_arrived').fetchone()
    if lo is None:
        log('  up to date')
        return {'mode': 'incremental', 'scope': 0, 'rows': 0}
    # session_date is the first session closing at/after created_at (<= ~5 days later), so these windows hold every
    # article of an affected group: [first affected session - 10 days, last affected session + 1 day].
    scope_sql = f'''
      SELECT DISTINCT current_symbol AS ticker, session_date FROM {src['news_symbols']}
      WHERE created_at BETWEEN TIMESTAMPTZ '{lo}' AND TIMESTAMPTZ '{hi}'
        AND id IN (SELECT id FROM temp.act_arrived) AND current_symbol IS NOT NULL AND session_date IS NOT NULL'''
    window = ("AND created_at >= (SELECT min(session_date) FROM temp.act_scope) - INTERVAL 10 DAY "
              "AND created_at < (SELECT max(session_date) FROM temp.act_scope) + INTERVAL 2 DAY")
    sql = fmt(NEWS_SQL, src, window=window, version=v,
              scope='AND EXISTS (SELECT 1 FROM temp.act_scope g WHERE g.session_date = a.session_date '
                    'AND g.ticker = a.ticker)')
    delete_where = f'WHERE EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_NM_GROUP})'
    removed = (f'SELECT count(*) FROM {gold} t WHERE EXISTS (SELECT 1 FROM temp.act_scope g WHERE {_NM_GROUP}) '
               f'AND NOT EXISTS (SELECT 1 FROM temp.act_new g WHERE {_NM_GROUP})')
    return _incremental(db, gold, table, scope_sql, sql, delete_where, removed, log, dry_run)


BUILDERS = {'insider_activity': build_insider, 'analyst_actions': build_analyst,
            'news_mentions_daily': build_news}


def build_all(db: duckdb.DuckDBPyConnection, **kw: Any):
    """gold_build.build_all over BUILDERS (full, tables, log, dry_run, gold_schema). Returns {table: result}."""
    return gold_build.build_all(BUILDERS, db, **kw)
