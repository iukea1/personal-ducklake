"""Lake housekeeping: compact small files, expire old snapshots, delete unreferenced files.

    .venv/bin/python scripts/maintain_lake.py                    # full pass, keep 72h of time travel
    .venv/bin/python scripts/maintain_lake.py --small-only 8     # quick pass: merge only files < 8 MB
    .venv/bin/python scripts/maintain_lake.py --keep-hours 0     # free compacted-away files in this run
    .venv/bin/python scripts/maintain_lake.py --dry-run          # report what would be expired/deleted
    .venv/bin/python scripts/maintain_lake.py --domain web       # another catalog (stock_lake.domain.DOMAINS)

The pass itself is lakekit.maintain.run (generic, any domain); this CLI adds the deployment parts: the lock paths,
the markets Lake (stock_lake.core.lake.Lake) and the SeaweedFS store hook (ssh du + volume vacuum).

Steps (safe while workers run; a step that loses a commit race is retried, then skipped):
  0. layout                 apply the domain's sorted_by / partitioned_by / options (markets: lake.SORTED_BY,
                            LAKE_OPTIONS: sort keys, zstd) if they changed
  1. flush_inlined_data     write rows inlined in the catalog (inserts < 10 rows) out to Parquet
  2. merge_adjacent_files   many small Parquet files per table -> fewer large, sorted ones; at most
                            --max-compacted-files (default 200) file groups per table per call bounds memory.
                            the domain's tiered_tables (markets: option_bars_1m, stock_bars_1m) get tiered merges in the small pass:
                            <1 MiB -> 5 MB, 1-10 MiB -> 32 MB, 10-64 MiB -> 128 MB, with a table-scoped
                            target_file_size set per tier and reset after (writers' global default is untouched)
  3. rewrite_data_files     fold delete files back into data files (full pass only)
  4. expire_snapshots       drop snapshots older than --keep-hours (default 72; ends time travel before that)
  5. cleanup_old_files      delete files no remaining snapshot needs
  6. delete_orphaned_files  delete files left by commits that never landed (e.g. conflicts)
  7. SeaweedFS vacuum       deleted objects only free disk once their volume is vacuumed (full pass only)

--domain (default markets) picks the catalog: every DuckLake call names its alias, and the pass walks its tables.
Each domain has its own lock (markets keeps data/maintain.lock, which ship.sh and pg_major_upgrade.sh take;
others data/maintain_<name>.lock). The ssh disk usage and the SeaweedFS vacuum cover the whole store, so only a
markets full pass runs them (hourly); another domain's freed objects are vacuumed by the next markets pass.

Files merge_adjacent_files replaces leave the catalog and are scheduled for deletion at once (the merged
file keeps row-level snapshots for time travel); step 5 deletes them once they were retired over
--retire-grace-hours ago (default 2), so a query that started before the merge can still read them. Files retired by
deletes or rewrite_data_files keep an end_snapshot and stay until snapshots older than --keep-hours
expire. The 72 h window lets `AT (VERSION => n)` roll back a bad gold build and replay a backtest's
snapshot; it costs disk: every full rebuild or bulk reload in that window stays stored. Runs take a lock,
so a scheduled pass and a manual one never overlap.
"""
from __future__ import annotations

import argparse
import os
import subprocess
from typing import TYPE_CHECKING

os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '8GB')  # compaction rewrites big files
from stock_lake.ingest import collectors  # noqa: E402,F401  (loads .env -> shared lake)
from lakekit import maintain as _maintain  # noqa: E402
from lakekit.maintain import (MIB, TIERS, compact_tiers, files, log, merge_call, retry,  # noqa: E402,F401 - re-exports
                              tier_target_sql)
from stock_lake.core.lake import Lake  # noqa: E402
from stock_lake.domain import DOMAINS, MARKETS  # noqa: E402

if TYPE_CHECKING:
    from lakekit import Domain

LAKE_HOST, LAKE_DIR = 'ci-runners', '/srv/seaweedfs'
LOCK = collectors.ROOT / 'maintain.lock'  # markets; other domains: lock_path()
# High-churn tables compacted in tiers by the small pass: Domain.tiered_tables (set in stock_lake/domain.py).
TIERED_TABLES = set(MARKETS.tiered_tables)
TIERED = {name: set(d.tiered_tables) for name, d in DOMAINS.items() if d.tiered_tables}


def lake_disk_gb():
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes', LAKE_HOST, f'sudo du -sb {LAKE_DIR}'],
                         capture_output=True, text=True, timeout=300)
    return int(out.stdout.split()[0]) / 1e9 if out.returncode == 0 and out.stdout else None


class SeaweedFSHook:
    """lakekit.maintain.StoreHook for the SeaweedFS store on ci-runners: ssh du, and a volume vacuum (deleted
    objects only free disk once their volume is vacuumed). It covers the whole store, so only markets uses it."""
    name = 'seaweedfs'

    def disk_gb(self):
        return lake_disk_gb()

    def vacuum(self):
        vac = subprocess.run(['ssh', '-o', 'BatchMode=yes', LAKE_HOST,
                              'echo "lock; volume.vacuum -garbageThreshold 0.05; unlock" | '
                              'sudo docker exec -i seaweedfs-seaweedfs-1 weed shell -master=localhost:9333'],
                             capture_output=True, text=True, timeout=1800)
        return None if vac.returncode == 0 else vac.stderr[-200:]


def lock_path(domain: Domain):
    """The run lock of a domain: data/maintain.lock for markets (ship.sh and pg_major_upgrade.sh take it too)."""
    return LOCK if domain.name == 'markets' else collectors.ROOT / f'maintain_{domain.name}.lock'


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--keep-hours', type=float, default=72,
                   help='time travel window to keep: AT (VERSION => n) rolls back a bad gold build and replays '
                        'a backtest snapshot within it')
    p.add_argument('--orphan-hours', type=float, default=2,
                   help='only delete unreferenced files older than this (in-flight writes are younger)')
    p.add_argument('--retire-grace-hours', type=float, default=2,
                   help='only delete files retired at least this long ago (queries already running still read '
                        'them); --keep-hours 0 ignores it')
    p.add_argument('--small-only', type=float, metavar='MB',
                   help='quick pass: merge only files under MB, skip delete-file rewrites and the vacuum')
    p.add_argument('--max-compacted-files', type=int, default=int(os.environ.get('MAINTAIN_MAX_COMPACTED_FILES', 200)),
                   help='cap on file groups merged per table per call, bounding compaction memory (0 = unlimited; '
                        'env MAINTAIN_MAX_COMPACTED_FILES); the next pass continues where this one stopped')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--skip-compact', action='store_true')
    p.add_argument('--domain', default='markets', choices=sorted(DOMAINS),
                   help='catalog to maintain (default markets, alias lake)')
    a = p.parse_args()
    d = DOMAINS[a.domain]
    _maintain.run(d, collectors.ROOT, small_only=a.small_only, keep_hours=a.keep_hours, orphan_hours=a.orphan_hours,
                  retire_grace_hours=a.retire_grace_hours, dry_run=a.dry_run, skip_compact=a.skip_compact,
                  max_compacted_files=a.max_compacted_files, lock=lock_path(d),
                  hooks=[SeaweedFSHook()] if d.name == 'markets' else [],  # whole store: markets only
                  open_lake=lambda: Lake(d.local_root(collectors.ROOT), domain=d))


if __name__ == '__main__':
    main()
