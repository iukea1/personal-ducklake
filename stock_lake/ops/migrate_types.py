"""Bring stored lake column types in line with lake.TABLES. Stop workers first.

    .venv/bin/python scripts/migrate_types.py            # show drift and rewrite
    .venv/bin/python scripts/migrate_types.py --check    # only show drift
"""
import argparse
import os
import time

os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '12GB')  # one big rewrite, not 16 small workers
from stock_lake.ingest import collectors  # noqa: E402,F401  (loads .env -> shared lake)
from stock_lake.core.lake import Lake  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument('--check', action='store_true')
a = p.parse_args()
lake = Lake(collectors.ROOT / 'lake')
try:
    drift = lake.type_drift()
    for table, cols in drift.items():
        print(table, cols, flush=True)
    if not drift:
        print('no type drift')
    elif not a.check:
        t = time.time()
        lake.migrate_types(log=lambda *m: print(time.strftime('%T'), *m, flush=True))
        print(f'done in {time.time() - t:.0f}s; drift now: {lake.type_drift() or "none"}')
finally:
    lake.close()
