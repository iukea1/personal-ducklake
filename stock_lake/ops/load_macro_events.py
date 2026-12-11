"""Load overrides/macro_events.csv (FOMC, CPI and NFP release dates, hand-maintained) into lake.macro_events.

Full replace in one transaction: the table always matches the CSV, so fixing or deleting a line in the CSV fixes the
table on the next run. Lines starting with # are comments; the last line wins per (event_type, event_date). A missing
or empty CSV changes nothing. Run daily from scripts/morning.sh, or by hand after editing the CSV.

    .venv/bin/python scripts/load_macro_events.py [--dry-run] [--csv PATH]
"""
from __future__ import annotations

import argparse
import csv
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # repo root
from stock_lake.ingest import collectors  # noqa: E402  (loads .env -> shared lake)
from stock_lake.core.lake import Lake, typed_batch  # noqa: E402
from stock_lake.gold.resolve_events import rebuild  # noqa: E402

CSV = ROOT / 'overrides' / 'macro_events.csv'


def read_csv(path: str | Path):
    """CSV -> macro_events rows (last line wins per key). Raises on a line without a valid date or type."""
    with open(path, newline='') as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith('#')]
    now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
    rows = {}
    for i, rec in enumerate(csv.DictReader(lines), start=2):
        rec = {k.strip(): (v or '').strip() for k, v in rec.items() if k}
        kind = rec.get('event_type', '').upper()
        try:
            day = date.fromisoformat(rec.get('event_date', '')).isoformat()
        except ValueError:
            raise ValueError(f'{path}: bad event_date on data line {i}: {rec}') from None
        if not kind:
            raise ValueError(f'{path}: missing event_type on data line {i}: {rec}')
        rows[(kind, day)] = (day, kind, rec.get('event_time_et') or None, rec.get('detail') or None,
                             rec.get('source_url') or None, now)
    return sorted(rows.values(), key=lambda r: (r[1], r[0]))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--csv', default=str(CSV))
    p.add_argument('--dry-run', action='store_true', help='parse and summarize; do not open the lake')
    args = p.parse_args()
    path = Path(args.csv)
    if not path.exists():
        print(f'{path} not found; lake.macro_events left as it is')
        return 0
    rows = read_csv(path)
    by_type = {}
    for r in rows:
        by_type.setdefault(r[1], []).append(r[0])
    for kind, days in sorted(by_type.items()):
        print(f'{kind:5} {len(days):4} rows  {min(days)} .. {max(days)}')
    if not rows:
        print('CSV has no rows; lake.macro_events left as it is (refusing to empty it)')
        return 0
    if args.dry_run:
        return 0
    lake = Lake(collectors.ROOT / 'lake')
    try:
        lake.db.execute('SELECT 1').fetchall()  # DuckDB 2.0: register() refuses while a result is unfetched
        lake.db.register('macro_rows', typed_batch('macro_events', rows))
        try:
            rebuild(lake, 'macro_events', 'SELECT * FROM macro_rows')
        finally:
            lake.db.unregister('macro_rows')
    finally:
        lake.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
