"""Gold earnings_move: per earnings release, the move the options priced (ATM straddle / spot on the session before the
reaction) against the move the stock made on the reaction session. scripts/derive.py calls build_all() every run
(morning weekdays, weekly Saturdays); scripts/build_gold.py --tables earnings_move runs it alone.

    earnings_move   one row per (symbol, reaction_session): one 8-K Item 2.02 earnings release per issuer and
                    quarter (lake.earnings_releases_sec, symbol not NULL): of the releases less than 30 days apart, the
                    one Yahoo's earnings calendar dates the earnings to (same_session), else the first (picked_by);
                    only events whose session before the reaction is on or after 2024-02-01 (option_bars history)

Per event: pre_session = the session before reaction_session (lake.sessions.prev_session). spot = raw close on
pre_session (prices_adjusted.close, traded bars only). The straddle is the call + put bar closes on pre_session at one
(expiration, strike) where both legs traded with close > 0 (silver.option_bars, the rows option_bars_clean shows for
the symbol: its own root plus a class-share root, BRKB -> BRK.B; adjusted roots ending in a digit and index roots
excluded): the earliest expiration on or after reaction_session that has such a pair within MAX_STRIKE_GAP of spot,
then the strike nearest spot (ties: the lower). implied_move = straddle / spot. move = close_adj(reaction_session) /
close_adj(pre_session) - 1 (split-adjusted, so a split between the two sessions is no jump); realized_move = |move|.
iv30 = iv_daily on pre_session, for reference. Events without a pair, a spot or a reaction close keep a row with those
columns NULL (an event whose reaction session is not final yet has implied_move but no realized_move).
Prices are LAST TRADES, not quotes: a thin chain's legs can be stale and not synchronous with the 16:00 spot.

Incremental rule: the release list is small (~44k events since 2024-02) but its inputs arrive late and out of event
order: SEC's bulk filing-item files land days after the filing, and option bars, stock bars and iv_daily can be
(re)loaded for old sessions. So the watermark is ARRIVAL time, never the event date: W = max(derived_at) of the table
(every row of a run is stamped with the run's start), and a run recomputes the events
  - new in the release list, or whose accession / timing / sessions changed, and the stored events no longer in it
    (re-filed, symbol mapping changed);
  - whose pre_session option bars (silver.option_bars), pre or reaction stock bars (silver.prices, raw SIP) or
    pre_session iv_daily row arrived (retrieved_at / built_at) after W - OVERLAP;
  - with reaction_session in the last REDO_DAYS days (cheap insurance for the newest events, whose inputs land on
    consecutive mornings),
and replaces exactly those keys in one transaction. Not seen incrementally: a split or dividend applied later that
changes close_adj across the two sessions (rare on a one-session span); --full picks it up. A full build (--full, an
empty table, or another LOGIC_VERSION) is one query (~2.6M option bars joined, under a minute) swapped in through
gold_build.replace() with its size guard; an incremental run that would drop more than MAX_ORPHAN_SHARE of the table
refuses. Bump LOGIC_VERSION when the SQL changes.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from stock_lake.core import gold_build
from stock_lake.core.sqlparts import CLASS_ROOT_MAP, INDEX_ROOTS, RAW_SIP, sql_in

if TYPE_CHECKING:
    import duckdb

TABLE = 'earnings_move'
LOGIC_VERSION = {TABLE: 1}
OPTIONS_START = '2024-02-01'  # first option_bars session: pre_session on or after it
FIRST_OF_QUARTER_DAYS = 30    # releases_sec.days_since_prev below this = another release of the same quarter
MAX_STRIKE_GAP = 0.10         # straddle strike within 10% of spot (as iv_daily)
REDO_DAYS = 10                # events whose reaction_session is this recent are recomputed every run
OVERLAP = '6 hours'           # retrieved_at is a job's START time: re-read arrivals this far before the watermark
MAX_ORPHAN_SHARE = 0.1

# Relations the SQL reads. Tests point these at small tables.
SOURCES = {
    'releases': 'lake.earnings_releases_sec',
    'sessions': 'lake.sessions',
    'bars': 'lake.silver.option_bars',
    'securities': 'lake.silver.securities',
    'prices': 'lake.prices_adjusted',
    'raw_prices': 'lake.silver.prices',
    'iv': 'lake.iv_daily',
}

# One release per issuer and quarter: releases closer than FIRST_OF_QUARTER_DAYS to the issuer's previous one (the
# view's days_since_prev) join its cluster; per cluster the release whose reaction session Yahoo's earnings calendar
# shares (same_session) wins, else the cluster's first. (TSLA files its delivery numbers as an Item 2.02 8-K about three
# weeks before results: the first-of-quarter rule alone picks the deliveries; 1,143 clusters since 2024-02 switch.)
# Then one per (symbol, reaction_session) (co-registrant 8-Ks repeat one).
EVENTS_SQL = f'''
CREATE OR REPLACE TEMP TABLE em_events AS
WITH r AS (
  SELECT *, sum((days_since_prev IS NULL OR days_since_prev >= {FIRST_OF_QUARTER_DAYS})::INTEGER) OVER (
    PARTITION BY issuer_cik ORDER BY accepted_at, accession_number ROWS UNBOUNDED PRECEDING) AS cluster
  FROM {{releases}}),
c AS (
  SELECT *, CASE WHEN coalesce(same_session, false) AND NOT coalesce(days_since_prev IS NULL OR days_since_prev >= {FIRST_OF_QUARTER_DAYS}, false)
                 THEN 'yahoo_date' ELSE 'first_of_quarter' END AS picked_by
  FROM r WHERE symbol IS NOT NULL
  QUALIFY row_number() OVER (PARTITION BY issuer_cik, cluster
                             ORDER BY coalesce(same_session, false) DESC, accepted_at, accession_number) = 1)
SELECT c.symbol, c.reaction_session, c.issuer_cik, c.accession_number, c.accepted_at, c.timing, c.picked_by,
  s.prev_session AS pre_session
FROM c JOIN {{sessions}} s ON s.trade_date = c.reaction_session
WHERE s.prev_session >= DATE '{OPTIONS_START}'
QUALIFY row_number() OVER (PARTITION BY c.symbol, c.reaction_session
                           ORDER BY c.accepted_at, c.accession_number, c.issuer_cik) = 1'''

# Option roots per event symbol, as option_bars_clean maps them: the symbol's own root, plus a class-share root
# (BRKB -> BRK.B); adjusted (digit-ending) and index roots never.
ROOTS_SQL = f'''
CREATE OR REPLACE TEMP TABLE em_roots AS
SELECT DISTINCT symbol, root FROM (
  SELECT DISTINCT symbol, symbol AS root FROM temp.em_events
  UNION ALL
  SELECT m.ticker AS symbol, m.root FROM {CLASS_ROOT_MAP.replace('lake.silver.securities', '{securities}')} m
  WHERE m.ticker IN (SELECT symbol FROM temp.em_events))
WHERE NOT regexp_matches(root, '[0-9]$') AND root NOT IN {sql_in(INDEX_ROOTS)}'''

# {scope}: '' or a filter on alias e to the keys in temp.em_scope. {lo}/{hi}: the pre_session range (prunes bars).
MOVE_SQL = f'''
WITH ev AS (SELECT * FROM temp.em_events e WHERE true {{scope}}),
px AS (
  SELECT p.symbol, p.trade_date, p.close, p.close_adj FROM {{prices}} p
  WHERE p.traded AND p.close > 0 AND p.trade_date >= DATE '{{lo}}' AND p.symbol IN (SELECT symbol FROM ev)),
b AS (
  SELECT ev.symbol, ev.reaction_session, o.expiration, o.strike, o.kind, o.close, o.volume
  FROM ev JOIN temp.em_roots r USING (symbol)
  JOIN {{bars}} o ON o.underlying = r.root AND o.trade_date = ev.pre_session AND o.expiration >= ev.reaction_session
  WHERE o.close > 0 AND o.trade_date BETWEEN DATE '{{lo}}' AND DATE '{{hi}}'),
pairs AS (
  SELECT symbol, reaction_session, expiration, strike,
    max(close) FILTER (WHERE kind = 'C') AS c, max(close) FILTER (WHERE kind = 'P') AS p,
    sum(volume) FILTER (WHERE kind = 'C') AS cv, sum(volume) FILTER (WHERE kind = 'P') AS pv
  FROM b GROUP BY ALL HAVING c IS NOT NULL AND p IS NOT NULL),
pick AS (
  SELECT q.* FROM pairs q JOIN ev USING (symbol, reaction_session)
  JOIN px x ON x.symbol = q.symbol AND x.trade_date = ev.pre_session
  WHERE abs(q.strike / x.close - 1) <= {MAX_STRIKE_GAP}
  QUALIFY row_number() OVER (PARTITION BY q.symbol, q.reaction_session
                             ORDER BY q.expiration, abs(q.strike - x.close), q.strike) = 1),
m AS (
  SELECT ev.*, x0.close AS spot, x1.close AS reaction_close, x1.close_adj / x0.close_adj - 1 AS move,
    k.expiration, k.strike, k.c AS call_close, k.p AS put_close, k.cv AS call_volume, k.pv AS put_volume,
    k.c + k.p AS straddle, (k.c + k.p) / x0.close AS implied_move
  FROM ev
  LEFT JOIN px x0 ON x0.symbol = ev.symbol AND x0.trade_date = ev.pre_session
  LEFT JOIN px x1 ON x1.symbol = ev.symbol AND x1.trade_date = ev.reaction_session
  LEFT JOIN pick k ON k.symbol = ev.symbol AND k.reaction_session = ev.reaction_session)
SELECT m.symbol, m.reaction_session, m.issuer_cik, m.accession_number, m.accepted_at, m.timing, m.picked_by,
  m.pre_session,
  m.spot, m.reaction_close, m.move, abs(m.move) AS realized_move, m.expiration,
  (m.expiration - m.pre_session)::INTEGER AS dte, (m.expiration - m.reaction_session)::INTEGER AS days_past_reaction,
  m.strike, m.call_close, m.put_close, m.call_volume::BIGINT AS call_volume, m.put_volume::BIGINT AS put_volume,
  m.straddle, m.implied_move, abs(m.move) / nullif(m.implied_move, 0) AS move_ratio,
  abs(m.move) > m.implied_move AS exceeded, iv.iv30,
  {{version}} AS logic_version, TIMESTAMPTZ '{{run_at}}' AS derived_at
FROM m LEFT JOIN {{iv}} iv ON iv.ticker = m.symbol AND iv.trade_date = m.pre_session'''

_KEY = 'g.symbol = t.symbol AND g.reaction_session = t.reaction_session'
_CHANGED = ' OR '.join(f'g.{c} IS DISTINCT FROM e.{c}'
                       for c in ('issuer_cik', 'accession_number', 'accepted_at', 'timing', 'pre_session'))


def _rows(db: duckdb.DuckDBPyConnection, sql: str):
    return db.execute(sql).fetchall()  # fetchall, not fetchone: DuckDB 2.0's register() fails while one is open


def _one(db: duckdb.DuckDBPyConnection, sql: str):
    return _rows(db, sql)[0][0]


def _scope_sql(gold: str, src: dict[str, str], wm: Any):
    """Keys (symbol, reaction_session) to recompute: see the module doc."""
    since = f"TIMESTAMPTZ '{wm}' - INTERVAL '{OVERLAP}'"
    return f'''
      SELECT symbol, reaction_session FROM temp.em_events e
        WHERE NOT EXISTS (SELECT 1 FROM {gold} g WHERE g.symbol = e.symbol AND g.reaction_session = e.reaction_session)
      UNION SELECT e.symbol, e.reaction_session FROM temp.em_events e
        JOIN {gold} g ON g.symbol = e.symbol AND g.reaction_session = e.reaction_session WHERE {_CHANGED}
      UNION SELECT g.symbol, g.reaction_session FROM {gold} g
        WHERE NOT EXISTS (SELECT 1 FROM temp.em_events e WHERE e.symbol = g.symbol
                          AND e.reaction_session = g.reaction_session)
      UNION SELECT symbol, reaction_session FROM temp.em_events WHERE reaction_session >= current_date - {REDO_DAYS}
      UNION SELECT e.symbol, e.reaction_session FROM temp.em_events e JOIN temp.em_roots r USING (symbol)
        JOIN (SELECT DISTINCT underlying, trade_date FROM {src['bars']} WHERE retrieved_at > {since}) a
          ON a.underlying = r.root AND a.trade_date = e.pre_session
      UNION SELECT e.symbol, e.reaction_session FROM temp.em_events e
        JOIN (SELECT DISTINCT symbol, trade_date FROM {src['raw_prices']} WHERE retrieved_at > {since} AND {RAW_SIP}) a
          ON a.symbol = e.symbol AND a.trade_date IN (e.pre_session, e.reaction_session)
      UNION SELECT e.symbol, e.reaction_session FROM temp.em_events e
        JOIN {src['iv']} i ON i.ticker = e.symbol AND i.trade_date = e.pre_session WHERE i.built_at > {since}'''


def build(db: duckdb.DuckDBPyConnection, gold: str = f'lake.{TABLE}', full: bool = False,
          log: Callable[..., Any] = print, dry_run: bool = False, src: dict[str, str] | None = None):
    """Update earnings_move (see the module doc). Returns a result dict ('mode', 'rows', 'scope', 'refused')."""
    src = {**SOURCES, **(src or {})}
    t = time.time()
    run_at = str(datetime.now(timezone.utc))  # the watermark: every row of the run gets it
    reason, _, wm = gold_build.needs_full(db, gold, LOGIC_VERSION[TABLE], 'derived_at')
    if full:
        reason = '--full'
    db.execute(gold_build.fmt(EVENTS_SQL, src))
    db.execute(gold_build.fmt(ROOTS_SQL, src))
    events = _one(db, 'SELECT count(*) FROM temp.em_events')
    if reason:
        log(f'{TABLE}: full rebuild ({reason}), {events:,} events')
        scope = ''
    else:
        log(f'{TABLE}: incremental from derived_at > {wm} - {OVERLAP}, {events:,} events')
        db.execute(f'CREATE OR REPLACE TEMP TABLE em_scope AS {_scope_sql(gold, src, wm)}')
        n = _one(db, 'SELECT count(*) FROM temp.em_scope')
        if not n:
            log(f'  up to date ({time.time() - t:.1f}s)')
            return {'mode': 'incremental', 'scope': 0, 'rows': 0, 'seconds': time.time() - t}
        scope = ('AND EXISTS (SELECT 1 FROM temp.em_scope s WHERE s.symbol = e.symbol '
                 'AND s.reaction_session = e.reaction_session)')
    lo, hi = _rows(db, f'SELECT min(pre_session), max(pre_session) FROM temp.em_events e WHERE true {scope}')[0]
    if lo is None:
        lo = hi = OPTIONS_START
    sql = gold_build.fmt(MOVE_SQL, src, scope=scope, lo=lo, hi=hi, version=LOGIC_VERSION[TABLE], run_at=run_at)
    db.execute(f'CREATE OR REPLACE TEMP TABLE em_new AS {sql}')
    new, old = _rows(db, f'SELECT (SELECT count(*) FROM temp.em_new), (SELECT count(*) FROM {gold})')[0]
    straddles, realized = _rows(db, 'SELECT count(implied_move), count(realized_move) FROM temp.em_new')[0]
    if reason:
        log(f'  computed {new:,} events ({straddles:,} with a straddle, {realized:,} with a realized move; '
            f'{time.time() - t:.1f}s); table has {old:,}')
        if not gold_build.replace(db, gold, 'SELECT * FROM temp.em_new ORDER BY symbol, reaction_session', rows=new,
                                  replaces=old, what=TABLE, log=log, dry_run=dry_run):
            return {'mode': 'full', 'refused': True, 'rows': new}
        return {'mode': 'full', 'rows': new, 'straddles': straddles, 'seconds': time.time() - t}
    in_scope = f'EXISTS (SELECT 1 FROM temp.em_scope g WHERE {_KEY})'
    gone = _one(db, f'SELECT count(*) FROM {gold} t WHERE {in_scope} '
                    f'AND NOT EXISTS (SELECT 1 FROM temp.em_new g WHERE {_KEY})')
    log(f'  {n:,} events in scope -> {new:,} rows ({straddles:,} with a straddle, {realized:,} realized), '
        f'{gone:,} stored rows dropped ({time.time() - t:.1f}s)')
    if gone > MAX_ORPHAN_SHARE * old:
        log(f'  REFUSED: would drop {gone:,} of {old:,} rows (the release list looks partial); run --full once fixed')
        return {'mode': 'incremental', 'refused': True, 'scope': n, 'rows': new}
    gold_build.replace(db, gold, 'SELECT * FROM temp.em_new ORDER BY symbol, reaction_session',
                       f' AS t WHERE {in_scope}', log=log, dry_run=dry_run)
    return {'mode': 'incremental', 'scope': n, 'rows': new, 'dropped': gone, 'seconds': time.time() - t}


BUILDERS = {TABLE: build}


def build_all(db: duckdb.DuckDBPyConnection, **kw: Any):
    """gold_build.build_all over BUILDERS (full, tables, log, dry_run, gold_schema). Returns {table: result}."""
    return gold_build.build_all(BUILDERS, db, **kw)
