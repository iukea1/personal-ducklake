"""Generic DuckLake housekeeping for one domain (catalog): compact small files, expire old snapshots, delete
unreferenced files. stock_lake/ops/maintain_lake.py is the CLI; this module knows nothing about a deployment.

    from lakekit import maintain
    maintain.run(domain, root, small_only=8)                       # quick pass: merge only files < 8 MB
    maintain.run(domain, root, keep_hours=0, hooks=[my_store])    # full pass, free retired files now

Steps (safe while workers run; a step that loses a commit race is retried, then skipped):
  0. layout                 apply the domain's sorted_by / partitioned_by / options if they changed
  1. flush_inlined_data     write rows inlined in the catalog (inserts < 10 rows) out to Parquet
  2. merge_adjacent_files   many small Parquet files per table -> fewer large, sorted ones; at most
                            max_compacted_files (default 200) file groups per table per call bounds memory.
                            domain.tiered_tables get tiered merges in the small pass: <1 MiB -> 5 MB,
                            1-10 MiB -> 32 MB, 10-64 MiB -> 128 MB, with a table-scoped target_file_size set per
                            tier and reset after (writers' global default is untouched)
  3. rewrite_data_files     fold delete files back into data files (full pass only)
  4. expire_snapshots       drop snapshots older than keep_hours (ends time travel before that)
  5. cleanup_old_files      delete files no remaining snapshot needs (retired over retire_grace_hours ago;
                            keep_hours=0: all of them)
  6. delete_orphaned_files  delete files left by commits that never landed (e.g. conflicts)
  7. hooks                  StoreHook.vacuum() of each hook (full pass only, not on a dry run); hooks also report
                            the store's disk usage before and after (full pass only)

Every DuckLake call names the domain's alias. The run takes an exclusive lock file (lock_path():
<root>/maintain_<name>.lock unless the caller passes its own), so two passes of one domain never overlap; a held lock
logs "another maintain_lake run holds the lock; exiting" and returns None.
"""
import fcntl
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional, Protocol, Sequence

import duckdb

from lakekit.schema import qualified, split_name
from lakekit.txn import retry_conflicts

MIB = 1 << 20
# Tiered compaction (DuckLake "tiered compaction"): each tier merges files in [min, max) bytes into files of about
# `target`, so a file is rewritten a few times, not on every pass. A domain opts tables in with Domain.tiered_tables.
TIERS = ((0, 1 * MIB, '5MB'), (1 * MIB, 10 * MIB, '32MB'), (10 * MIB, 64 * MIB, '128MB'))   # (min, max, target)


class StoreHook(Protocol):
    """Deployment-specific object-store care that runs around a full pass (e.g. stock_lake's SeaweedFS hook)."""
    name: str                                           # log label: '<name> vacuum ok'

    def disk_gb(self) -> Optional[float]:
        """Bytes on disk of the whole store in GB, or None when unknown."""

    def vacuum(self) -> Optional[str]:
        """Reclaim the space of deleted objects: None on success, else a short error text."""


def log(*a):
    print(time.strftime('%F %T'), *a, flush=True)


def lock_path(domain, root):
    """The default run lock of a domain: <root>/maintain_<name>.lock."""
    return Path(root) / f'maintain_{domain.name}.lock'


def files(db, alias='lake'):
    """{tables key: (file count, bytes)} of catalog `alias`. ducklake_table_info has only bare names, so join the schema to key
    silver tables as 'silver.x' (keyed bare, they read as 0 files and were never compacted)."""
    return {qualified(schema, t): (n, size) for schema, t, n, size in db.execute('''
        SELECT s.schema_name, t.table_name, t.file_count, t.file_size_bytes FROM ducklake_table_info('{alias}') t
        JOIN __ducklake_metadata_{alias}.ducklake_schema s ON s.schema_id = t.schema_id AND s.end_snapshot IS NULL
        '''.format(alias=alias)).fetchall()}


def merge_call(name, schema, max_file_size=None, min_file_size=None, max_compacted_files=0, alias='lake'):
    """(sql, params) for ducklake_merge_adjacent_files on one table. Size bounds are bytes (files >= max, < min
    are skipped); max_compacted_files caps the file groups merged per call (memory bound), 0 = unlimited."""
    opts = {'max_file_size': max_file_size, 'min_file_size': min_file_size,
            'max_compacted_files': max_compacted_files or None}
    used = {k: v for k, v in opts.items() if v}
    sql = f"CALL ducklake_merge_adjacent_files('{alias}', ?" + ''.join(f', {k} => ?' for k in used) + ', schema => ?)'
    return sql, [name, *used.values(), schema]


def tier_target_sql(schema, name, target, alias='lake'):
    """Per-table target_file_size (ALTER TABLE ... SET/RESET): the global default, which live writers use, is
    never touched. target=None removes the table override."""
    ref = f'{alias}.{schema}.{name}'
    return f"ALTER TABLE {ref} SET (target_file_size = '{target}')" if target else \
        f'ALTER TABLE {ref} RESET (target_file_size)'


def retry(label, fn):
    """fn() with commit conflicts retried (6 tries, 2, 4, ... 10 s apart); still conflicting: skipped, None."""
    try:
        return retry_conflicts(fn, attempts=6, wait=2)
    except duckdb.TransactionException as exc:
        log(f'  skipped {label}: still conflicting with workers ({str(exc).splitlines()[0][:100]})')
        return None


def compact_tiers(db, schema, name, max_compacted_files=0, run=None, alias='lake'):
    """Tiered compaction of one table; its table-scoped target_file_size is always reset afterwards."""
    run = run or retry
    try:
        for lo, hi, target in TIERS:
            run(f'tier target {name}', lambda: db.execute(tier_target_sql(schema, name, target, alias)))
            sql, params = merge_call(name, schema, max_file_size=hi, min_file_size=lo,
                                     max_compacted_files=max_compacted_files, alias=alias)
            run(f'tier merge {name} <{hi // MIB} MiB', lambda: db.execute(sql, params).fetchall())
    finally:
        run(f'tier reset {name}', lambda: db.execute(tier_target_sql(schema, name, None, alias)))


def _disk(hooks):
    sizes = [gb for gb in (h.disk_gb() for h in hooks) if gb is not None]
    return sum(sizes) if sizes else None


def run(domain, root, *, small_only=None, keep_hours=72, orphan_hours=2, retire_grace_hours=2, dry_run=False,
        skip_compact=False, max_compacted_files=200, hooks: Sequence[StoreHook] = (), lock=None,
        open_lake: Optional[Callable[[], object]] = None):
    """One maintenance pass of `domain` (lake folder domain.local_root(root) unless open_lake() opens it). Returns
    {'before', 'after'} file maps, or None when another run holds the lock. small_only (MB) makes it a quick pass:
    merges only smaller files (tiered for domain.tiered_tables), no rewrites, no hooks."""
    al, tiered = domain.alias, set(domain.tiered_tables)
    lock_file = open(lock or lock_path(domain, root), 'w')
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log('another maintain_lake run holds the lock; exiting')
        lock_file.close()
        return None
    try:
        return _pass(domain, root, al, tiered, small_only, keep_hours, orphan_hours, retire_grace_hours, dry_run,
                     skip_compact, max_compacted_files, hooks, open_lake)
    finally:
        lock_file.close()


def _pass(d, root, al, tiered, small_only, keep_hours, orphan_hours, retire_grace_hours, dry_run, skip_compact,
          max_compacted_files, hooks, open_lake):
    started = time.time()
    full = small_only is None
    hooks = list(hooks) if full else []  # store hooks: full pass only
    if open_lake is None:
        from lakekit.lake import Lake
        lake = Lake(d.local_root(root), domain=d)
    else:
        lake = open_lake()
    db = lake.db
    before, disk_before = files(db, al), _disk(hooks) if hooks else None
    log(f'{d.name} ({al}): {"full" if full else f"small-only (<{small_only:g} MB)"} pass. before: '
        f'{sum(n for n, _ in before.values()):,} files, '
        f'{sum(s for _, s in before.values()) / 1e9:.2f} GB live parquet'
        + (f', {disk_before:.2f} GB on disk' if disk_before else ''))

    if not dry_run:
        changed = retry('layout', lake.apply_layout)
        if changed:
            log('  layout:', '; '.join(changed))
        flushed = retry('flush inlined', lambda: db.execute(
            f"SELECT table_name, rows_flushed FROM ducklake_flush_inlined_data('{al}')").fetchall())
        if flushed:
            log('  flushed inlined rows:', ', '.join(f'{t} {n:,}' for t, n in flushed))

    if not dry_run and not skip_compact:
        max_bytes = int(small_only * 1e6) if small_only else None
        for table in d.tables:
            n = before.get(table, (0, 0))[0]
            if n < 2:
                continue
            t = time.time()
            schema, name = split_name(table)
            if max_bytes and table in tiered:
                compact_tiers(db, schema, name, max_compacted_files, alias=al)
            elif max_bytes:
                sql, params = merge_call(name, schema, max_file_size=max_bytes, max_compacted_files=max_compacted_files,
                                         alias=al)
                retry(f'merge {table}', lambda: db.execute(sql, params).fetchall())
            else:
                sql, params = merge_call(name, schema, max_compacted_files=max_compacted_files, alias=al)
                retry(f'merge {table}', lambda: db.execute(sql, params).fetchall())
                retry(f'rewrite {table}', lambda: db.execute(
                    f"CALL ducklake_rewrite_data_files('{al}', ?, schema => ?)", [name, schema]).fetchall())
            after_n = files(db, al).get(table, (0, 0))[0]
            if after_n != n:
                log(f'  compacted {table}: {n:,} -> {after_n:,} files ({time.time() - t:.0f}s)')

    cutoff = datetime.now(timezone.utc) - timedelta(hours=keep_hours)
    expired = retry('expire', lambda: db.execute(
        f"CALL ducklake_expire_snapshots('{al}', older_than => ?, dry_run => ?)", [cutoff, dry_run]).fetchall())
    log(f'{"would expire" if dry_run else "expired"} {len(expired or []):,} snapshots older than {cutoff:%F %T} UTC')
    # A grace period, not cleanup_all: a query that started before the merge still reads the merged-away files
    # (2026-11-30 02:36: a small-only pass deleted 385 just-merged option_bars files 2 min into a greeks build,
    # which failed with HTTP 404).
    if keep_hours == 0:
        cleaned = retry('cleanup', lambda: db.execute(
            f"CALL ducklake_cleanup_old_files('{al}', cleanup_all => true, dry_run => ?)", [dry_run]).fetchall())
        grace = ''
    else:
        retired_before = datetime.now(timezone.utc) - timedelta(hours=retire_grace_hours)
        cleaned = retry('cleanup', lambda: db.execute(
            f"CALL ducklake_cleanup_old_files('{al}', older_than => ?, dry_run => ?)",
            [retired_before, dry_run]).fetchall())
        grace = f' (retired over {retire_grace_hours:g}h ago)'
    log(f'{"would delete" if dry_run else "deleted"} {len(cleaned or []):,} files no snapshot needs{grace}')
    orphan_cutoff = datetime.now(timezone.utc) - timedelta(hours=orphan_hours)
    orphans = retry('orphans', lambda: db.execute(
        f"CALL ducklake_delete_orphaned_files('{al}', older_than => ?, dry_run => ?)",
        [orphan_cutoff, dry_run]).fetchall())
    log(f'{"would delete" if dry_run else "deleted"} {len(orphans or []):,} orphaned files older than {orphan_hours:g}h')

    if not dry_run:
        for hook in hooks:
            err = hook.vacuum()
            log(f'{hook.name} vacuum', 'ok' if err is None else f'failed: {err}')
    after, disk_after = files(db, al), _disk(hooks) if hooks else None
    log(f'after:  {sum(n for n, _ in after.values()):,} files, '
        f'{sum(s for _, s in after.values()) / 1e9:.2f} GB live parquet'
        + (f', {disk_after:.2f} GB on disk' if disk_after else '') + f'  ({time.time() - started:.0f}s)')
    lake.close()
    return {'before': before, 'after': after}
