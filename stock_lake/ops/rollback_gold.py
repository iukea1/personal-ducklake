"""Roll a gold table back to an earlier DuckLake snapshot (time travel; maintain_lake.py keeps 72 h of snapshots).

    .venv/bin/python scripts/rollback_gold.py --table corporate_events --list                # snapshots that changed it
    .venv/bin/python scripts/rollback_gold.py --table corporate_events --to-snapshot 81234   # dry run: counts + diff
    .venv/bin/python scripts/rollback_gold.py --table corporate_events --to-time 2026-11-27T13:00Z --apply

Only derived tables (lake.derived_tables(): contracts.DERIVED_TABLES plus silver.events_*); bronze is never rolled
back. --list and the dry run attach the lake READ_ONLY and print the row counts now and at the target, plus the rows
only in each (EXCEPT ALL, ignoring the build stamps derived_at / built_at / loaded_at). --apply replaces the table's
rows in one transaction (DELETE, then INSERT ... SELECT ... AT (VERSION => n)), commits as author rollback_gold.py and
prints the new snapshot id. Its writable Lake() syncs views only when this checkout matches the deployed release; still run --apply from
the main checkout (it refuses inside .claude/worktrees). Refused (exit 2): a table that isn't derived, a snapshot
that is expired or doesn't exist, a table that didn't exist then or lacked a current column, and a target with no
rows (sync_views' requires guard only checks empty vs not, so a gold table must never be left empty).

After a rollback:
- derive.py rebuilds its tables in full on every run (morning.sh daily): fix the cause (an override, the code) first,
  or the next run brings the bad build back.
- Incremental gold (activity.py, market_gold.py, minute_gold.py) reads its watermark from the table itself, so the next
  incremental run recomputes from the older watermark; minute gold rebuilds missing months. iv_daily is refilled only
  for the days build_iv_daily.py is asked for (--days N).
"""
from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from stock_lake.ingest import collectors  # noqa: E402  (loads .env -> shared lake)
import duckdb  # noqa: E402
from stock_lake.core.lake import Lake, derived_tables, fields, split_name, transaction  # noqa: E402

AUTHOR = 'rollback_gold.py'
STAMPS = ('derived_at', 'built_at', 'loaded_at')  # rewritten by every build, so left out of the row diff


class Refused(Exception):
    """The rollback would be unsafe or can't be done; the message says why."""


def check_table(table: str):
    allowed = derived_tables()
    if table not in allowed:
        raise Refused(f'{table} is not a derived table (bronze is never rolled back); allowed: {", ".join(sorted(allowed))}')


def _utc(ts: datetime):
    return ts.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')


def _parse_time(text: str | datetime):
    ts = datetime.fromisoformat(text) if isinstance(text, str) else text
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)  # no offset = UTC


def _kept(db: duckdb.DuckDBPyConnection):
    oldest, oldest_time, newest = db.execute(
        'SELECT min(snapshot_id), min(snapshot_time), max(snapshot_id) FROM lake.snapshots()').fetchone()
    return f'kept: {oldest}..{newest}, since {_utc(oldest_time)}'


def resolve_snapshot(lk: Lake, snapshot: int | None = None, at_time: str | datetime | None = None):
    """(snapshot_id, snapshot_time) for a snapshot id, or for the last snapshot at or before at_time."""
    db = lk.db
    if at_time is not None:
        ts = _parse_time(at_time)
        snapshot = db.execute('SELECT max(snapshot_id) FROM lake.snapshots() WHERE snapshot_time <= ?::TIMESTAMPTZ',
                              [ts.isoformat()]).fetchone()[0]
        if snapshot is None:
            raise Refused(f'no snapshot at or before {_utc(ts)}: expired or before the lake ({_kept(db)})')
    row = db.execute('SELECT snapshot_id, snapshot_time FROM lake.snapshots() WHERE snapshot_id = ?',
                     [int(snapshot)]).fetchone()
    if row is None:
        raise Refused(f'snapshot {snapshot} is expired or does not exist ({_kept(db)})')
    return row


def _count(db: duckdb.DuckDBPyConnection, table: str, snapshot: int | None = None):
    at = f' AT (VERSION => {int(snapshot)})' if snapshot is not None else ''
    return db.execute(f'SELECT count(*) FROM lake.{table}{at}').fetchone()[0]


def _refs(db: duckdb.DuckDBPyConnection, table: str):
    """How lake.snapshots().changes names the table: its catalog id (inserts, deletes, alters) and 'schema.name'."""
    schema, name = split_name(table)
    ids = [str(r[0]) for r in db.execute(
        "SELECT table_id FROM ducklake_table_info('lake') WHERE table_name = ?", [name]).fetchall()]
    return ids + [f'{schema}.{name}']


def list_snapshots(lk: Lake, table: str, limit: int = 20):
    """Newest snapshots that changed the table: id, time, the change kinds that name it, row count then, commit."""
    check_table(table)
    db = lk.db
    refs = _refs(db, table)
    rows = db.execute('''SELECT snapshot_id, snapshot_time, changes, author, commit_message FROM lake.snapshots()
        WHERE list_has_any(flatten(map_values(changes)), ?::VARCHAR[]) ORDER BY snapshot_id DESC LIMIT ?''',
                      [refs, int(limit)]).fetchall()
    out = []
    for sid, ts, changes, author, message in rows:
        try:
            n = _count(db, table, sid)
        except duckdb.CatalogException:
            n = None
        out.append({'snapshot_id': sid, 'snapshot_time': ts, 'rows': n,
                    'changes': sorted(k for k, v in changes.items() if set(v or ()) & set(refs)),
                    'commit': ': '.join(x for x in (author, message) if x)})
    return out


def plan(lk: Lake, table: str, snapshot: int):
    """Row counts now and at the snapshot, and rows only in each (EXCEPT ALL without the build stamps). Read-only."""
    check_table(table)
    db = lk.db
    sid, ts = resolve_snapshot(lk, snapshot)
    at = f'lake.{table} AT (VERSION => {int(sid)})'
    try:
        then_cols = {r[0] for r in db.execute(f'DESCRIBE SELECT * FROM {at}').fetchall()}
    except duckdb.CatalogException:
        raise Refused(f'{table} did not exist at snapshot {sid}') from None
    missing = [c for c in fields(table) if c not in then_cols]
    if missing:
        raise Refused(f'{table} at snapshot {sid} lacks columns {", ".join(missing)} (its schema changed since)')
    cols = ', '.join(c for c in fields(table) if c not in STAMPS)
    diff = 'SELECT count(*) FROM (SELECT {c} FROM {a} EXCEPT ALL SELECT {c} FROM {b})'
    return {'table': table, 'snapshot_id': sid, 'snapshot_time': ts,
            'current': _count(db, table), 'target': _count(db, table, sid),
            'only_current': db.execute(diff.format(c=cols, a=f'lake.{table}', b=at)).fetchone()[0],
            'only_target': db.execute(diff.format(c=cols, a=at, b=f'lake.{table}')).fetchone()[0]}


def _apply(lk: Lake, table: str, sid: int, expect: int, log: Callable[[str], None], tries: int = 5):
    """DELETE + INSERT from the snapshot in one transaction; retried on commit conflicts with other writers."""
    db = lk.db
    cols = ', '.join(fields(table))

    def body():
        db.execute('CALL lake.set_commit_message(?, ?)', [AUTHOR, f'restore {table} to snapshot {sid}'])
        db.execute(f'DELETE FROM lake.{table}')
        db.execute(f'INSERT INTO lake.{table} ({cols}) SELECT {cols} FROM lake.{table} AT (VERSION => {int(sid)})')
        n = _count(db, table)
        if n != expect:
            raise Refused(f'restore produced {n} rows, expected {expect}; rolled back')

    transaction(db, body, attempts=tries, wait=2.0, jitter=1.0, log=log)
    return {'new_snapshot': db.execute('FROM lake.last_committed_snapshot()').fetchone()[0],
            'new_count': _count(db, table)}


def rollback(lk: Lake, table: str, snapshot: int | None = None, at_time: str | datetime | None = None,
             apply: bool = False, log: Callable[[str], None] = print):
    """Restore `table` to a snapshot (id, or the last one at or before at_time). Dry run unless apply. Returns the
    plan, plus new_snapshot / new_count when applied. Raises Refused instead of doing anything unsafe."""
    check_table(table)
    sid, _ = resolve_snapshot(lk, snapshot, at_time)
    p = plan(lk, table, sid)
    log(f"{table}: snapshot {sid} ({_utc(p['snapshot_time'])})\n"
        f"  rows now    {p['current']:>12,}\n  rows then   {p['target']:>12,}\n"
        f"  only now    {p['only_current']:>12,}\n  only then   {p['only_target']:>12,}   (diff ignores {', '.join(STAMPS)})")
    if not p['target']:
        raise Refused(f'{table} has no rows at snapshot {sid}: a restore would leave it empty')
    if not p['only_current'] and not p['only_target']:
        log('nothing to restore: the rows already match')
        return p
    if not apply:
        log('dry run: nothing written (add --apply, from the main checkout)')
        return p
    p |= _apply(lk, table, sid, p['target'], log)
    log(f"restored {table} to snapshot {sid}: {p['new_count']:,} rows, new snapshot {p['new_snapshot']}")
    return p


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--table', required=True, help='a derived table, e.g. corporate_events or silver.events_alpaca')
    target = ap.add_mutually_exclusive_group(required=True)
    target.add_argument('--to-snapshot', type=int, metavar='N', help='snapshot id to restore')
    target.add_argument('--to-time', metavar='ISO8601', help='restore the last snapshot at or before this (no offset = UTC)')
    target.add_argument('--list', action='store_true', help='recent snapshots that changed the table')
    ap.add_argument('--limit', type=int, default=20, help='--list: how many snapshots (default 20)')
    ap.add_argument('--apply', action='store_true', help='write the restore (default: dry run, read-only)')
    a = ap.parse_args(argv)
    if a.apply and a.list:
        ap.error('--apply needs --to-snapshot or --to-time')
    if a.to_time:
        try:
            _parse_time(a.to_time)
        except ValueError:
            ap.error(f'--to-time: not ISO 8601: {a.to_time}')
    if a.apply and '/.claude/worktrees/' in Path(__file__).resolve().as_posix():
        ap.error('--apply from a worktree would deploy its views to prod; run it from the main checkout')
    try:
        check_table(a.table)
    except Refused as exc:
        print(f'refused: {exc}')
        sys.exit(2)
    lk = Lake(collectors.ROOT / 'lake', read_only=not a.apply)  # read-only unless --apply
    code = 0
    try:
        if a.list:
            print(f'{a.table}: snapshots that changed it, newest first ({_kept(lk.db)})')
            print(f"{'snapshot':>10}  {'time (UTC)':<19}  {'rows':>12}  changes")
            for s in list_snapshots(lk, a.table, a.limit):
                rows = f"{s['rows']:,}" if s['rows'] is not None else '-'
                print(f"{s['snapshot_id']:>10}  {_utc(s['snapshot_time'])[:19]}  {rows:>12}  "
                      f"{', '.join(s['changes'])}{'  ' + s['commit'] if s['commit'] else ''}")
        else:
            rollback(lk, a.table, a.to_snapshot, a.to_time, apply=a.apply)
    except Refused as exc:
        print(f'refused: {exc}')
        code = 2
    finally:
        lk.close()
    sys.exit(code)


if __name__ == '__main__':
    main()
