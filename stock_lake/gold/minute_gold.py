"""Gold intraday summaries of the minute bars, kept up to date incrementally from lake.silver.option_bars_1m and
lake.silver.stock_bars_1m. scripts/derive.py calls build_all() on every run; `scripts/derive.py --only
option_intraday_daily,stock_bars_1h` and `scripts/build_gold.py --tables ...` run it alone.

    option_intraday_daily  one row per (contract, session_date) with a regular-session trade: OHLC, vwap, volume,
                           trades, minutes traded, times of the first/last trade and of the high/low, the last trade
                           before 10:00 / 12:00 / 14:00 / 15:45 ET, volume per 30-minute bucket, and the volume outside
                           regular hours (index roots' Cboe overnight session)
    stock_bars_1h          one row per (symbol, bar_start): hourly OHLCV aligned to the open (09:30, 10:30, ...,
                           14:30, then the 15:30-16:00 half bar; 12:30-13:00 on early closes), raw prices

Regular session (from lake.sessions, i.e. trading_calendar): options [open_at, close_at + 15 min), so 09:30-16:15 ET
(13:15 on early closes): equity options stop at 16:00, ETF and index options trade to 16:15. Stocks [open_at,
close_at): the minute table holds regular hours only. Minute rows on dates that are not sessions (Sunday-dated Cboe
overnight bars) are not summarized; option minutes before the open or from close + 15 min on are counted in pre_* /
post_* only (index roots: the overnight session dated by its ET calendar day; post bars belong to the NEXT session).
Both tables keep RAW prices like the minute source (consumers adjust with split_history / prices_adjusted factors).

Incremental rule (docs/ETL.md 7.7): the watermark is ARRIVAL time, never the session date: the minute backfill loads
old months after new ones. W = max(source_max_retrieved_at) of the gold table (each row stores the newest retrieved_at
of the minute rows it summarizes, so there is no side file). A run:
  1. plans months: a month in the source but not in gold, a month whose rows carry another logic_version, or every
     month on --full is REBUILT: computed in slices of SLICE_DAYS into a temp table, then one transaction deletes the
     month and inserts it; refused (left as it was) when it would hold under gold_build.MIN_SHARE_OF_PREVIOUS of the
     month's rows.
  2. for the other months, scans the minute rows that arrived after W - OVERLAP, per (id, session_date) key: max
     retrieved_at and row count; a key whose stored row(s) already show that max and count is skipped (re-scanning
     the overlap costs a read, not a rewrite: ~1 s for 65M minutes). The remaining keys are recomputed from ALL
     their minute rows, in chunks of about CHUNK_ROWS minute rows taken in arrival order, each chunk one transaction
     (delete the chunk's keys, insert). Arrival order makes a failure safe: every key not yet written arrived after
     every key written, so it stays above the next run's W - OVERLAP. A chunk that would drop (not re-insert) more
     than MAX_ORPHAN_SHARE of the table refuses and stops the run.
retrieved_at is a job's START time, so a job committing after a shorter, later-started one is stamped below the
watermark; OVERLAP covers a job plus a run up to 2 hours (a minute job holds a 30-minute queue lease and runs ~5-15
min; a full build of every month ~15-30 min). A key whose minutes came from two loads (two jobs, or a re-seeded
window) shows only its newer minutes inside the overlap, so the count check can't confirm it: it is recomputed
(identically) on every run until those minutes leave the overlap.
Bump LOGIC_VERSION[table] whenever a table's SQL changes: the next run rebuilds every month of it.
Not seen incrementally: minute rows deleted without a re-load (a manual cleanup) leave their summary rows behind;
check_data.py samples for them, and `--full` (derive.py --gold-full) removes them.
The version check, the guarded write and build_all() are gold_build.py's.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import time
from datetime import timedelta
from functools import partial

from stock_lake.core import gold_build
from stock_lake.core.gold_build import fmt
from stock_lake.core.lake import fields

if TYPE_CHECKING:
    from datetime import date
    import duckdb

LOGIC_VERSION = {'option_intraday_daily': 1, 'stock_bars_1h': 1}
OVERLAP = '2 hours'
CHUNK_ROWS = 70_000_000      # minute rows per incremental chunk (one aggregation, one transaction): ~a month of options
# Calendar days per aggregation when a month is rebuilt. 31 = the whole month at once: the minute files are sorted by
# underlying/symbol first, so a week's slice reads nearly the month's row groups anyway (2026-10 options: a week 8 s,
# the month 24 s for 68M minutes -> 7.2M rows; stocks 6 s either way), and DuckDB spills a large aggregation to disk.
SLICE_DAYS = 31
MAX_ORPHAN_SHARE = 0.1       # an incremental run may drop (delete, not re-insert) at most this share of the table,
MIN_ORPHANS = 1000           # and always this many (a re-loaded key that lost its regular-session trades drops a row)
ET ="'America/New_York'"
CHECKPOINTS = ('10:00', '12:00', '14:00', '15:45')
BUCKETS = 13                 # 30-minute volume buckets from 09:30; the last also holds 16:00-16:15

# Relations the SQL reads. Tests and the read-only dry run point these elsewhere. The summaries read silver; the
# month list and the arrival scan read only key and stamp columns, from bronze: through the silver view every reject
# rule's columns are read too (the month list took 53 s instead of 2 s over 660M rows). A key with a rejected minute
# then counts one row more than its summary and is simply recomputed while it is inside the overlap.
SOURCES = {
    'option_bars_1m': 'lake.silver.option_bars_1m',
    'stock_bars_1m': 'lake.silver.stock_bars_1m',
    'option_bars_1m_keys': 'lake.main.option_bars_1m',
    'stock_bars_1m_keys': 'lake.main.stock_bars_1m',
    'sessions': 'lake.sessions',
}

# ------------------------------------------------------------------------------------------- option_intraday_daily
# {where}: a filter on alias s (session dates, plus the chunk's keys). A minute starting at ts covers [ts, ts + 1 min),
# so the price "at" a checkpoint is the close of the last minute STARTING BEFORE it: known at the checkpoint.
# Per row only instant comparisons and integer arithmetic run (the ET wall-clock conversion is per output row: it
# was a third of the cost when done per minute).
def _cp(c: str):
    return c.replace(':', '')


_CP_AT = ',\n    '.join(f"(trade_date + TIME '{c}') AT TIME ZONE {ET} AS cp_{_cp(c)}" for c in CHECKPOINTS)
_PX = ',\n  '.join(f'arg_max(close, ts) FILTER (WHERE reg AND ts < cp_{_cp(c)}) AS px_{_cp(c)},\n'
                   f'  max(ts) FILTER (WHERE reg AND ts < cp_{_cp(c)}) AS px_{_cp(c)}_ts' for c in CHECKPOINTS)
_PX_OUT = ',\n  '.join(f'px_{_cp(c)}, (px_{_cp(c)}_ts AT TIME ZONE {ET})::TIME AS px_{_cp(c)}_et' for c in CHECKPOINTS)
_VOL30 = ', '.join(f'coalesce(sum(volume) FILTER (WHERE reg AND b = {i}), 0)::BIGINT' for i in range(BUCKETS))
OPTION_SQL = f'''
WITH c AS (
  SELECT trade_date, open_at, close_at + INTERVAL 15 MINUTE AS reg_end,
    {_CP_AT}
  FROM {{sessions}}),
r AS (
  SELECT s.contract, s.session_date, s.underlying, s.expiration, s.kind, s.strike, s.ts, s.open, s.high, s.low,
    s.close, s.volume, s.vwap, s.trade_count, s.retrieved_at, c.cp_1000, c.cp_1200, c.cp_1400, c.cp_1545,
    s.ts < c.open_at AS pre, s.ts >= c.reg_end AS post, s.ts >= c.open_at AND s.ts < c.reg_end AS reg,
    least({BUCKETS - 1}, (epoch_us(s.ts) - epoch_us(c.open_at)) // 1800000000) AS b
  FROM {{option_bars_1m}} s JOIN c ON c.trade_date = s.session_date
  WHERE {{where}}),
a AS (
  SELECT contract, session_date, any_value(underlying) AS underlying, any_value(expiration) AS expiration,
    any_value(kind) AS kind, any_value(strike) AS strike,
    arg_min(open, ts) FILTER (WHERE reg) AS open, max(high) FILTER (WHERE reg) AS high,
    min(low) FILTER (WHERE reg) AS low, arg_max(close, ts) FILTER (WHERE reg) AS close,
    sum(vwap * volume) FILTER (WHERE reg) / sum(volume) FILTER (WHERE reg) AS vwap,
    sum(volume) FILTER (WHERE reg)::BIGINT AS volume, sum(trade_count) FILTER (WHERE reg)::BIGINT AS trade_count,
    count(*) FILTER (WHERE reg)::INTEGER AS minutes_traded,
    min(ts) FILTER (WHERE reg) AS first_ts, max(ts) FILTER (WHERE reg) AS last_ts,
    arg_max(ts, row(high, -epoch_us(ts))) FILTER (WHERE reg) AS high_ts,
    arg_min(ts, row(low, epoch_us(ts))) FILTER (WHERE reg) AS low_ts,
    {_PX},
    [{_VOL30}] AS volume_30m,
    coalesce(sum(volume) FILTER (WHERE pre), 0)::BIGINT AS pre_volume, count(*) FILTER (WHERE pre)::INTEGER AS pre_minutes,
    coalesce(sum(volume) FILTER (WHERE post), 0)::BIGINT AS post_volume, count(*) FILTER (WHERE post)::INTEGER AS post_minutes,
    max(retrieved_at) AS source_max_retrieved_at
  FROM r GROUP BY contract, session_date
  HAVING count(*) FILTER (WHERE reg) > 0)
SELECT contract, session_date, underlying, expiration, kind, strike, open, high, low, close, vwap, volume, trade_count,
  minutes_traded, (first_ts AT TIME ZONE {ET})::TIME AS first_trade_et, (last_ts AT TIME ZONE {ET})::TIME AS last_trade_et,
  (high_ts AT TIME ZONE {ET})::TIME AS high_et, (low_ts AT TIME ZONE {ET})::TIME AS low_et,
  {_PX_OUT},
  volume_30m, pre_volume, pre_minutes, post_volume, post_minutes, source_max_retrieved_at,
  {{version}} AS logic_version, now() AS derived_at
FROM a'''

# ---------------------------------------------------------------------------------------------------- stock_bars_1h
# h = whole hours since the open, so bars start at 09:30, 10:30, ..., 15:30 and the last one ends at the close.
STOCK_SQL = '''
WITH m AS (
  SELECT s.symbol, s.session_date, s.ts, s.open, s.high, s.low, s.close, s.volume, s.vwap, s.trade_count,
    s.retrieved_at, c.open_at, c.close_at, (epoch_us(s.ts) - epoch_us(c.open_at)) // 3600000000 AS h
  FROM {stock_bars_1m} s JOIN {sessions} c ON c.trade_date = s.session_date
  WHERE {where} AND s.ts >= c.open_at AND s.ts < c.close_at),
a AS (
  SELECT symbol, session_date, h, any_value(open_at) AS open_at, any_value(close_at) AS close_at,
    arg_min(open, ts) AS open, max(high) AS high, min(low) AS low, arg_max(close, ts) AS close,
    sum(volume)::BIGINT AS volume, sum(vwap * volume) / sum(volume) AS vwap, sum(trade_count)::BIGINT AS trade_count,
    count(*)::INTEGER AS minutes_traded, max(retrieved_at) AS source_max_retrieved_at
  FROM m GROUP BY symbol, session_date, h)
SELECT symbol, session_date, open_at + to_hours(h) AS bar_start, least(open_at + to_hours(h + 1), close_at) AS bar_end,
  open, high, low, close, volume, vwap, trade_count, minutes_traded, source_max_retrieved_at,
  {version} AS logic_version, now() AS derived_at
FROM a'''

# Per table: source relation key, id column, aggregation SQL, the stored key, sort order of a write, and per
# (id, session_date) the newest arrival and the minute rows the stored row(s) summarize (the skip check).
SPECS = {
    'option_intraday_daily': {
        'src': 'option_bars_1m', 'id': 'contract', 'sql': OPTION_SQL, 'key': ('contract', 'session_date'),
        'order': 'contract, session_date',
        'stats': 'SELECT contract AS id, session_date, source_max_retrieved_at AS mx, '
                 'minutes_traded + pre_minutes + post_minutes AS n FROM {gold} WHERE {where}',
    },
    'stock_bars_1h': {
        'src': 'stock_bars_1m', 'id': 'symbol', 'sql': STOCK_SQL, 'key': ('symbol', 'bar_start'),
        'order': 'symbol, bar_start',
        'stats': 'SELECT symbol AS id, session_date, max(source_max_retrieved_at) AS mx, sum(minutes_traded) AS n '
                 'FROM {gold} WHERE {where} GROUP BY 1, 2',
    },
}


def _dates(days: Iterable[date]):
    return ', '.join(f"DATE '{d}'" for d in sorted(days))


def _month_end(m: date):
    return (m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _months_where(months: Iterable[date], col: str = 'session_date'):
    """SQL condition: col falls in one of `months` (first-of-month dates)."""
    return '(' + ' OR '.join(f"{col} BETWEEN DATE '{m}' AND DATE '{_month_end(m)}'" for m in sorted(months)) + ')'


def aggregate_sql(table: str, where: str, src: dict[str, str] | None = None):
    """The SELECT of `table`'s rows over the minute rows matching `where` (alias s): read-only, any lake."""
    spec = SPECS[table]
    return fmt(spec['sql'], {**SOURCES, **(src or {})}, where=where, version=LOGIC_VERSION[table])


def _write(db: duckdb.DuckDBPyConnection, gold: str, table: str, delete_where: str, log: Callable[..., Any], dry_run: bool, **guard: Any):
    """DELETE FROM gold AS t WHERE <delete_where> and INSERT temp.mgold_new in one transaction (gold_build.replace:
    retried on commit conflicts, the minute worker commits to other tables all the time)."""
    cols = ', '.join(fields(table))
    return gold_build.replace(db, gold, f"({cols}) SELECT {cols} FROM temp.mgold_new ORDER BY {SPECS[table]['order']}",
                              f' AS t WHERE {delete_where}', log=log, dry_run=dry_run, **guard)


def _plan(db: duckdb.DuckDBPyConnection, table: str, gold: str, src: dict[str, str] | None, full: bool):
    """(W, gold rows, months to rebuild, {month: reason}): W = max(source_max_retrieved_at) of gold."""
    s = {**SOURCES, **(src or {})}
    gm = {m: (n, v, wm) for m, n, v, wm in db.execute(
        f"SELECT date_trunc('month', session_date)::DATE, count(*), list(DISTINCT logic_version), "
        f'max(source_max_retrieved_at) FROM {gold} GROUP BY 1').fetchall()}
    sm = {r[0] for r in db.execute(
        f"SELECT DISTINCT date_trunc('month', session_date)::DATE FROM {s[SPECS[table]['src'] + '_keys']}").fetchall()}
    wm = max((v[2] for v in gm.values() if v[2] is not None), default=None)
    total = sum(v[0] for v in gm.values())
    reasons = {}
    for m in sorted(sm | set(gm)):
        why = '--full' if full else 'new month' if m not in gm else gold_build.stale(*gm[m][:2], LOGIC_VERSION[table])
        if why:
            reasons[m] = why
    return wm, total, reasons, gm


def _rebuild_month(db: Any, table: str, gold: str, m: date, old: int, src: dict[str, str] | None, log: Callable[..., Any], dry_run: bool):
    """Compute month m in SLICE_DAYS slices into temp.mgold_new; replace the month in one transaction."""
    t = time.time()
    end = _month_end(m)
    db.execute(f'CREATE OR REPLACE TEMP TABLE mgold_new AS {aggregate_sql(table, "false", src)}')
    d = m
    while d <= end:
        hi = min(d + timedelta(days=SLICE_DAYS - 1), end)
        db.execute(f"INSERT INTO temp.mgold_new {aggregate_sql(table, f'''s.session_date BETWEEN DATE '{d}' AND DATE '{hi}' ''', src)}")
        d = hi + timedelta(days=1)
    new = db.execute('SELECT count(*) FROM temp.mgold_new').fetchone()[0]
    log(f'  {m:%Y-%m}: {new:,} rows ({time.time() - t:.1f}s), replaces {old:,}')
    if not _write(db, gold, table, f"t.session_date BETWEEN DATE '{m}' AND DATE '{end}'", log, dry_run,
                  rows=new, replaces=old, empty_ok=True, what=f'{table} {m:%Y-%m}'):
        return {'rows': new, 'refused': True}
    return {'rows': new}


def _incremental(db: Any, table: str, gold: str, wm: Any, total: int, skip_months: set[date], src: dict[str, str] | None, log: Callable[..., Any], dry_run: bool):
    """Recompute the keys whose minute rows arrived after wm - OVERLAP (outside skip_months), in arrival order."""
    spec, s = SPECS[table], {**SOURCES, **(src or {})}
    t = time.time()
    excl = f'AND NOT {_months_where(skip_months)}' if skip_months else ''
    db.execute(f'''CREATE OR REPLACE TEMP TABLE mgold_arrived AS
        SELECT {spec['id']} AS id, session_date, max(retrieved_at) AS mx, count(*) AS n FROM {s[spec['src'] + '_keys']}
        WHERE retrieved_at > TIMESTAMPTZ '{wm}' - INTERVAL '{OVERLAP}' {excl} GROUP BY 1, 2''')
    arrived, lo, hi = db.execute('SELECT count(*), min(session_date), max(session_date) FROM temp.mgold_arrived').fetchone()
    if not arrived:
        log(f'  incremental: nothing arrived after {wm} - {OVERLAP} ({time.time() - t:.1f}s)')
        return {'keys': 0, 'rows': 0}
    stats = spec['stats'].format(gold=gold, where=f"session_date BETWEEN DATE '{lo}' AND DATE '{hi}'")
    db.execute(f'''CREATE OR REPLACE TEMP TABLE mgold_scope AS
        SELECT a.id, a.session_date, a.mx, a.n,
          (sum(a.n) OVER (ORDER BY a.mx, a.id, a.session_date ROWS UNBOUNDED PRECEDING) - 1) // {CHUNK_ROWS} AS chunk
        FROM temp.mgold_arrived a LEFT JOIN ({stats}) g ON g.id = a.id AND g.session_date = a.session_date
        WHERE g.id IS NULL OR g.mx IS DISTINCT FROM a.mx OR g.n IS DISTINCT FROM a.n''')
    keys, chunks = db.execute('SELECT count(*), list(DISTINCT chunk ORDER BY chunk) FROM temp.mgold_scope').fetchone()
    log(f'  incremental: {arrived:,} keys arrived after {wm} - {OVERLAP}, {keys:,} changed, '
        f'{len(chunks or [])} chunk(s) ({time.time() - t:.1f}s)')
    out = {'keys': keys, 'rows': 0, 'dropped': 0}
    match = f"k.id = t.{spec['id']} AND k.session_date = t.session_date"
    same = ' AND '.join(f'g.{c} = t.{c}' for c in spec['key'])
    for c in chunks or []:
        tc = time.time()
        db.execute(f'CREATE OR REPLACE TEMP TABLE mgold_chunk AS SELECT id, session_date FROM temp.mgold_scope WHERE chunk = {c}')
        days = [r[0] for r in db.execute('SELECT DISTINCT session_date FROM temp.mgold_chunk').fetchall()]
        inside = (f's.session_date IN ({_dates(days)}) AND EXISTS (SELECT 1 FROM temp.mgold_chunk k '
                  f"WHERE k.id = s.{spec['id']} AND k.session_date = s.session_date)")
        db.execute(f'CREATE OR REPLACE TEMP TABLE mgold_new AS {aggregate_sql(table, inside, src)}')
        delete_where = (f't.session_date IN ({_dates(days)}) AND EXISTS (SELECT 1 FROM temp.mgold_chunk k WHERE {match})')
        new = db.execute('SELECT count(*) FROM temp.mgold_new').fetchone()[0]
        gone = db.execute(f'SELECT count(*) FROM {gold} t WHERE {delete_where} '
                          f'AND NOT EXISTS (SELECT 1 FROM temp.mgold_new g WHERE {same})').fetchone()[0]
        out['dropped'] += gone
        if out['dropped'] > max(MAX_ORPHAN_SHARE * total, MIN_ORPHANS):
            log(f'  chunk {c}: REFUSED: would drop {out["dropped"]:,} of {total:,} stored rows (silver looks partial); '
                'stopped, the rest stays for the next run')
            return {**out, 'refused': True}
        _write(db, gold, table, delete_where, log, dry_run)
        out['rows'] += new
        log(f'  chunk {c}: {new:,} rows over {len(days)} session(s), {gone:,} dropped ({time.time() - tc:.1f}s)')
    return out


def build_table(db: duckdb.DuckDBPyConnection, table: str, gold: str | None = None, full: bool = False, log: Callable[..., Any] = print, dry_run: bool = False, src: dict[str, str] | None = None):
    """Bring one table up to date (see the module docstring). Returns a summary dict."""
    gold = gold or f'lake.{table}'
    t0 = time.time()
    wm, total, reasons, gm = _plan(db, table, gold, src, full)
    mode = 'full' if full or not gm else 'incremental'
    log(f'{table}: {mode}' + (f' from watermark {wm}' if mode == 'incremental' else '')
        + (f', {len(reasons)} month(s) to rebuild' if reasons else ''))
    out = {'mode': mode, 'rows': 0, 'months': len(reasons)}
    if wm is not None and not full:
        inc = _incremental(db, table, gold, wm, total, set(reasons), src, log, dry_run)
        out['rows'] += inc['rows']
        out['keys'] = inc['keys']
        if inc.get('refused'):
            out['refused'] = True
    for m, why in sorted(reasons.items()):
        log(f'  {m:%Y-%m}: rebuild ({why})')
        res = _rebuild_month(db, table, gold, m, gm.get(m, (0,))[0], src, log, dry_run)
        out['rows'] += res['rows']
        if res.get('refused'):
            out['refused'] = True
    out['seconds'] = time.time() - t0
    return out


BUILDERS = {table: partial(build_table, table=table) for table in SPECS}


def build_all(db: duckdb.DuckDBPyConnection, **kw: Any):
    """gold_build.build_all over BUILDERS (full, tables, log, dry_run, gold_schema, src). Returns {table: result}."""
    return gold_build.build_all(BUILDERS, db, **kw)
