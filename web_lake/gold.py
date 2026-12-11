"""Incremental gold tables of the web domain, from web.silver.events.

    gold.sessions       one row per (app, session_key): span, events, entry and exit event, last user_key
    gold.daily_active   one row per (UTC date, app): distinct users, sessions, events

Watermark: loaded_at (when web_lake.loader wrote the event to bronze: arrival in the lake, never the client's event
time, and not received_at either: an event that sat in the buffer for hours has an old received_at but a new
loaded_at). Each table stores the newest loaded_at of the events behind a row (max_loaded_at), so its watermark is
max(max_loaded_at): no side file. A run recomputes every key (session, or date + app) with an event loaded after
(watermark - OVERLAP),
from ALL of that key's events, and swaps those keys in one DELETE + INSERT transaction (lakekit.gold_build.replace),
so re-delivered events replace rather than double count and readers never see a half-written table. The overlap
covers loads that commit out of loaded_at order (a slow batch). Late events of an old key are picked up because the key is
recomputed whole.

Full rebuild (--full, an empty table, or a stored logic_version other than LOGIC_VERSION): the whole table from
silver, refused when it holds under gold_build.MIN_SHARE_OF_PREVIOUS of the current rows. Bump LOGIC_VERSION[table]
when its SQL changes.

Requires: each builder reads only REQUIRES (silver.events) and writes nothing while it has no rows (a broken or
empty silver view must not wipe gold).

Known limit: an event re-sent with a different session_key or occurred_at date moves to its new key; its old key
keeps counting it until --full.
"""
import time

from lakekit import gold_build
from lakekit.gold_build import fmt

LOGIC_VERSION = {'gold.sessions': 2, 'gold.daily_active': 2}  # 2: loaded_at watermark
OVERLAP = '1 hour'
REQUIRES = ('silver.events',)
SOURCES = {'events': 'web.silver.events'}  # tests point this at another relation

# Events with their event time and UTC date; every builder reads this.
_BASE = """SELECT app, session_key, user_key, name, received_at, loaded_at, coalesce(occurred_at, received_at) AS ts,
       (coalesce(occurred_at, received_at) AT TIME ZONE 'UTC')::DATE AS activity_date
FROM {events}"""

SPECS = {
    'gold.sessions': {
        'keys': ('app', 'session_key'),
        'where': 'session_key IS NOT NULL',
        'select': """SELECT app, session_key,
       max_by(user_key, ts) FILTER (WHERE user_key IS NOT NULL) AS user_key,
       min(ts) AS started_at, max(ts) AS ended_at, epoch(max(ts) - min(ts))::DOUBLE AS duration_seconds,
       count(*) AS events, min_by(name, ts) AS entry_name, max_by(name, ts) AS exit_name,
       max(received_at) AS max_received_at, max(loaded_at) AS max_loaded_at, {version} AS logic_version,
       now() AS derived_at
FROM e GROUP BY app, session_key""",
    },
    'gold.daily_active': {
        'keys': ('activity_date', 'app'),
        'where': 'true',
        'select': """SELECT activity_date, app, count(DISTINCT user_key) AS users,
       count(DISTINCT session_key) AS sessions, count(*) AS events,
       max(received_at) AS max_received_at, max(loaded_at) AS max_loaded_at, {version} AS logic_version,
       now() AS derived_at
FROM e GROUP BY activity_date, app""",
    },
}


def _select(table, keys_rel=None):
    """The table's rows; keys_rel: only the keys in that relation (a temp table of key columns)."""
    spec = SPECS[table]
    semi = f" SEMI JOIN {keys_rel} USING ({', '.join(spec['keys'])})" if keys_rel else ''
    return fmt(f"WITH e AS (SELECT * FROM ({_BASE}) b{semi} WHERE {spec['where']})\n{spec['select']}",
               SOURCES, version=LOGIC_VERSION[table])


def source_rows(db):
    """Rows in REQUIRES' relation (0 when it has none or doesn't exist)."""
    try:
        return db.execute(f"SELECT count(*) FROM (SELECT 1 FROM {SOURCES['events']} LIMIT 1)").fetchall()[0][0]
    except Exception:  # noqa: BLE001 - a missing view counts as empty
        return 0


def build(db, table, gold, full=False, log=print, dry_run=False):
    """Bring one gold table up to date. Returns {'mode', 'rows', ...} ('refused': True when a guard held)."""
    reason, have, wm = gold_build.needs_full(db, gold, LOGIC_VERSION[table], 'max_loaded_at')
    if not source_rows(db):
        log(f"{table}: {SOURCES['events']} has no rows; left as it was")
        return {'mode': 'skipped', 'rows': 0, 'refused': True}
    if full or reason:
        select = _select(table)
        n = db.execute(f'SELECT count(*) FROM ({select})').fetchall()[0][0]
        log(f"{table}: full rebuild ({'--full' if full else reason}): {n:,} rows replacing {have:,}")
        ok = gold_build.replace(db, gold, select, rows=n, replaces=have, empty_ok=have == 0, what=table, log=log,
                                dry_run=dry_run)
        return {'mode': 'full', 'rows': n, 'refused': not ok}
    keys = ', '.join(SPECS[table]['keys'])
    db.execute('DROP TABLE IF EXISTS temp.web_gold_keys')
    db.execute(f"""CREATE TEMP TABLE web_gold_keys AS SELECT DISTINCT {keys} FROM ({fmt(_BASE, SOURCES)}) b
        WHERE (loaded_at IS NULL OR loaded_at > ?::TIMESTAMPTZ - INTERVAL '{OVERLAP}') AND {SPECS[table]['where']}""", [wm])
    try:
        k = db.execute('SELECT count(*) FROM temp.web_gold_keys').fetchall()[0][0]
        if not k:
            log(f'{table}: up to date (watermark {wm})')
            return {'mode': 'incremental', 'rows': 0, 'keys': 0}
        select = _select(table, 'temp.web_gold_keys')
        on = ' AND '.join(f'k.{c} = t.{c}' for c in SPECS[table]['keys'])
        where = f' AS t WHERE EXISTS (SELECT 1 FROM temp.web_gold_keys k WHERE {on})'
        n = db.execute(f'SELECT count(*) FROM ({select})').fetchall()[0][0]
        log(f'{table}: incremental from {wm} - {OVERLAP}: {k:,} keys, {n:,} rows')
        gold_build.replace(db, gold, select, where, log=log, dry_run=dry_run)
        return {'mode': 'incremental', 'rows': n, 'keys': k}
    finally:
        db.execute('DROP TABLE IF EXISTS temp.web_gold_keys')


def _builder(table):
    def fn(db, gold, full=False, log=print, dry_run=False):
        return build(db, table, gold, full=full, log=log, dry_run=dry_run)
    fn.__name__ = f"build_{table.split('.')[-1]}"
    return fn


BUILDERS = {t: _builder(t) for t in LOGIC_VERSION}


def build_all(db, full=False, tables=None, log=print, dry_run=False):
    """Every gold table (or those in `tables`); one that fails is logged and left as it was."""
    t = time.time()
    out = gold_build.build_all(BUILDERS, db, full=full, tables=tables, log=log, dry_run=dry_run, gold_schema='web')
    log(f'web gold: done in {time.time() - t:.1f}s')
    return out
