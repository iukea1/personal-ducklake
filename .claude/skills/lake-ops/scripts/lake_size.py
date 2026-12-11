"""Lake storage by table from the DuckLake catalog alone (read-only, reads no Parquet; a few seconds).

    .venv/bin/python .claude/skills/lake-ops/scripts/lake_size.py              # per table + totals + snapshots
    .venv/bin/python .claude/skills/lake-ops/scripts/lake_size.py --disk       # + SeaweedFS dir size on ci-runners (ssh du, ~10-60 s)
    .venv/bin/python .claude/skills/lake-ops/scripts/lake_size.py --small-mb 8 --top 15 --json

Columns: live files / GB / avg MB / files under --small-mb (what maintain_lake.py --small-only merges);
delete files + rows they delete (rewrite_data_files folds them back on a full pass); live rows still inlined
in the Postgres catalog (flush_inlined_data writes them out); retired = files no longer live but kept for time
travel until their snapshots expire (72 h), then cleanup_old_files deletes them; also printed: the files already
queued for deletion (catalog-wide). Disk minus (live + retired + scheduled) is roughly orphans + SeaweedFS garbage that the
next full maintenance pass (delete_orphaned_files + volume.vacuum) frees.
Never writes: Lake(read_only=True) on a scratch root; --disk runs only `sudo du -sb` over ssh.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
os.chdir(REPO)
sys.path.insert(0, str(REPO))
os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '1GB')
M = '__ducklake_metadata_lake'


def md(headers, rows):
    out = ['| ' + ' | '.join(headers) + ' |', '|' + '---|' * len(headers)]
    return '\n'.join(out + ['| ' + ' | '.join(str(v) for v in r) + ' |' for r in rows])


def collect(db, small_mb):
    names = dict(db.execute(f'''
        SELECT t.table_id, CASE WHEN s.schema_name = 'main' THEN t.table_name
                                ELSE s.schema_name || '.' || t.table_name END
        FROM {M}.ducklake_table t JOIN {M}.ducklake_schema s USING (schema_id)
        QUALIFY row_number() OVER (PARTITION BY t.table_id ORDER BY t.begin_snapshot DESC) = 1''').fetchall())
    live_ids = {r[0] for r in db.execute(f'SELECT table_id FROM {M}.ducklake_table WHERE end_snapshot IS NULL').fetchall()}
    stats = {}

    def row(tid):
        name = names.get(tid, f'table_id {tid}') + ('' if tid in live_ids else ' (dropped)')
        return stats.setdefault(name, dict(files=0, bytes=0, small=0, del_files=0, del_rows=0, inlined=0,
                                           retired_files=0, retired_bytes=0))
    db.execute('BEGIN')  # one consistent read of the catalog
    try:
        for tid, live, n, b, small in db.execute(f'''
                SELECT table_id, end_snapshot IS NULL, count(*), sum(file_size_bytes),
                       count(*) FILTER (WHERE file_size_bytes < ?)
                FROM {M}.ducklake_data_file GROUP BY 1, 2''', [int(small_mb * 1e6)]).fetchall():
            r = row(tid)
            if live:
                r.update(files=n, bytes=int(b), small=small)
            else:
                r.update(retired_files=n, retired_bytes=int(b))
        for tid, live, n, rows, b in db.execute(f'''
                SELECT table_id, end_snapshot IS NULL, count(*), sum(delete_count), sum(file_size_bytes)
                FROM {M}.ducklake_delete_file GROUP BY 1, 2''').fetchall():
            r = row(tid)
            if live:
                r.update(del_files=n, del_rows=int(rows))
            else:
                r['retired_files'] += n
                r['retired_bytes'] += int(b)
        sched_total = db.execute(f'SELECT count(*) FROM {M}.ducklake_files_scheduled_for_deletion').fetchone()[0]
        inlined = [(tid, t) for tid, t in db.execute(
            f'SELECT table_id, table_name FROM {M}.ducklake_inlined_data_tables').fetchall()
            if t.replace('_', '').isalnum()]
        if inlined:
            for tid, n in db.execute(' UNION ALL '.join(
                    f'SELECT {tid}, count(*) FROM {M}.{t} WHERE _ducklake_end_snapshot IS NULL'
                    for tid, t in inlined)).fetchall():
                if n:
                    row(tid)['inlined'] += n
        snaps = db.execute(f'SELECT count(*), min(snapshot_time), max(snapshot_time), min(snapshot_id), '
                           f'max(snapshot_id) FROM {M}.ducklake_snapshot').fetchone()
    finally:
        db.execute('ROLLBACK')
    return stats, sched_total, snaps


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--small-mb', type=float, default=8, help='"small file" threshold (maintain_lake --small-only)')
    ap.add_argument('--top', type=int, default=0, help='only the N largest tables (default all with files)')
    ap.add_argument('--disk', action='store_true', help='also SeaweedFS on-disk size (ssh ci-runners, read-only du)')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    import collectors  # noqa: F401  (loads .env -> shared prod lake)
    from lake import Lake
    tmp = Path(tempfile.mkdtemp(prefix='lake-ops-size-'))
    lk = Lake(tmp / 'lake', read_only=True)
    try:
        stats, sched_total, snaps = collect(lk.db, a.small_mb)
    finally:
        lk.close()
        shutil.rmtree(tmp, ignore_errors=True)
    disk = None
    if a.disk:
        sys.path.insert(0, str(REPO / 'scripts'))
        import maintain_lake  # only for lake_disk_gb(): ssh ci-runners 'sudo du -sb /srv/seaweedfs'
        disk = maintain_lake.lake_disk_gb()
    tables = sorted(((k, v) for k, v in stats.items() if v['files'] or v['retired_files'] or v['inlined']),
                    key=lambda kv: -(kv[1]['bytes'] + kv[1]['retired_bytes']))
    tot = {k: sum(v[k] for _, v in tables) for k in ('files', 'bytes', 'small', 'del_files', 'del_rows', 'inlined',
                                                     'retired_files', 'retired_bytes')}
    out = {'catalog': 'postgres (prod)' if os.getenv('DUCKLAKE_PG') else 'LOCAL sqlite: .env not loaded?',
           'tables': dict(tables), 'totals': tot, 'scheduled_for_deletion': sched_total,
           'snapshots': {'count': snaps[0], 'oldest': str(snaps[1])[:19], 'newest': str(snaps[2])[:19],
                         'ids': f'{snaps[3]}..{snaps[4]}'},
           'disk_gb': disk}
    if a.json:
        print(json.dumps(out, default=str, indent=1))
        return
    gb = lambda b: f'{b / 1e9:.2f}'
    shown = tables[:a.top] if a.top else tables
    print(f"# Lake storage ({out['catalog']})\n")
    print(md(['table', 'files', 'GB', 'avg MB', f'< {a.small_mb:g} MB', 'delete files', 'deleted rows', 'inlined rows',
              'retired files', 'retired GB'],
             [(k, f"{v['files']:,}", gb(v['bytes']), f"{v['bytes'] / v['files'] / 1e6:.1f}" if v['files'] else '',
               f"{v['small']:,}", v['del_files'], f"{v['del_rows']:,}", f"{v['inlined']:,}", v['retired_files'],
               gb(v['retired_bytes'])) for k, v in shown]
             + [('**total**', f"{tot['files']:,}", gb(tot['bytes']),
                 f"{tot['bytes'] / max(1, tot['files']) / 1e6:.1f}", f"{tot['small']:,}", tot['del_files'],
                 f"{tot['del_rows']:,}", f"{tot['inlined']:,}", tot['retired_files'], gb(tot['retired_bytes']))]))
    s = out['snapshots']
    print(f'\nfiles scheduled for deletion (next cleanup_old_files): {sched_total:,}')
    print(f"snapshots retained: {s['count']:,} (ids {s['ids']}), oldest {s['oldest']} UTC, newest {s['newest']} UTC "
          f"(maintain_lake keeps 72 h)")
    known = (tot['bytes'] + tot['retired_bytes']) / 1e9
    if disk is not None:
        print(f'on disk (SeaweedFS /srv/seaweedfs): {disk:.2f} GB vs catalog live+retired {known:.2f} GB '
              f'-> {disk - known:+.2f} GB orphans/unvacuumed/volume overhead (backfill cap 150 GB)')


if __name__ == '__main__':
    main()
