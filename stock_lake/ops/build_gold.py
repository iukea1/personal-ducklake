"""Update the incrementally maintained gold tables on their own (scripts/derive.py runs the same step every run).

    .venv/bin/python scripts/build_gold.py                      # incremental, every table
    .venv/bin/python scripts/build_gold.py --full               # rebuild in full (after a mapping or history change)
    .venv/bin/python scripts/build_gold.py --dry-run [--full]   # read-only: compute into temp copies, write nothing
    .venv/bin/python scripts/build_gold.py --tables implied_correlation_daily   # some tables only
    .venv/bin/python scripts/build_gold.py --workers 1 ...       # chunk workers (default env GOLD_WORKERS, else 2)

activity.py: insider_activity, analyst_actions, news_mentions_daily (watermark = arrival time of the source rows).
market_gold.py: market_breadth_daily, spy_skew_daily, implied_correlation_daily, option_volume_daily (the newest
sessions are recomputed). minute_gold.py: option_intraday_daily, stock_bars_1h (watermark = arrival time of the
minute rows; missing months rebuilt whole). greeks_gold.py: option_greeks_daily (watermark = arrival time of the
option bars; full build chunked by contract range, GOLD_WORKERS chunks at a time, ~4-6 min compute). holdings_gold.py:
holdings_option_candidates (covered-call / short-put candidates on overrides/holdings.csv, full replace, ~6 s).
earnings_move.py: earnings_move (implied vs realized move per earnings release; watermark = arrival time of the
releases, option bars, stock bars and iv_daily rows; full build ~25 s).
--dry-run attaches the lake READ_ONLY, copies each current activity / market / holdings table into a temp table and runs the same code against it, so the printed counts are what a
real run would write; the minute and greeks tables (100M+ rows) are not copied: the run reads the lake table and
skips every write (a table not created yet starts from an empty temp table, i.e. a full build: ~15-30 min). Exit 2
when a table refused to write (a build that looks partial) or failed.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from stock_lake.ingest import collectors  # noqa: E402  (loads .env -> shared lake)
from stock_lake.gold import activity  # noqa: E402
from stock_lake.gold import market_gold  # noqa: E402
from stock_lake.gold import minute_gold  # noqa: E402
from stock_lake.gold import greeks_gold  # noqa: E402
from stock_lake.gold import holdings_gold  # noqa: E402
from stock_lake.gold import earnings_move  # noqa: E402
from stock_lake.core.lake import TABLES, Lake  # noqa: E402

MODULES = ({t: activity for t in activity.BUILDERS} | {t: market_gold for t in market_gold.BUILDERS}
           | {t: minute_gold for t in minute_gold.BUILDERS} | {t: greeks_gold for t in greeks_gold.BUILDERS}
           | {t: holdings_gold for t in holdings_gold.BUILDERS} | {t: earnings_move for t in earnings_move.BUILDERS})
IN_PLACE = (minute_gold, greeks_gold)  # --dry-run reads these lake tables in place (too big to copy)


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--full', action='store_true', help='rebuild in full')
    p.add_argument('--dry-run', action='store_true', help='read-only: compute into temp copies, write nothing')
    p.add_argument('--tables', help=f"comma list (default all: {', '.join(MODULES)})")
    p.add_argument('--workers', type=int, help='threads computing chunks of the chunked builds (option_greeks_daily); '
                                                'default env GOLD_WORKERS, else min(2, cpu / 2); 1 = sequential')
    a = p.parse_args(argv)
    if a.workers is not None:
        os.environ['GOLD_WORKERS'] = str(a.workers)  # gold_build.run_chunks reads it
    tables = [t.strip() for t in a.tables.split(',')] if a.tables else list(MODULES)
    unknown = set(tables) - set(MODULES)
    if unknown:
        p.error(f'unknown tables: {", ".join(sorted(unknown))}')
    t0 = time.time()
    lk = Lake(collectors.ROOT / 'lake', read_only=a.dry_run)
    schema = {t: 'lake' for t in tables}
    if a.dry_run:
        for t in tables:
            exists = lk.db.execute("SELECT count(*) FROM duckdb_tables() WHERE database_name = 'lake' "
                                   "AND schema_name = 'main' AND table_name = ?", [t]).fetchone()[0]
            if MODULES[t] in IN_PLACE and exists:
                continue  # read in place; these modules skip every write on a dry run
            schema[t] = 'temp'
            lk.db.execute(f'CREATE OR REPLACE TEMP TABLE {t} ({TABLES[t][1]})')
            if exists and MODULES[t] not in IN_PLACE:
                lk.db.execute(f'INSERT INTO temp.{t} BY NAME SELECT * FROM lake.{t}')  # BY NAME: columns not added yet stay NULL
            elif not exists:
                print(f'{t}: no lake table yet; dry run starts empty')
    res = {}
    for mod in (activity, market_gold, minute_gold, greeks_gold, holdings_gold, earnings_move):
        for sch in ('lake', 'temp'):
            mine = [t for t in tables if MODULES[t] is mod and schema[t] == sch]
            if mine:
                res |= mod.build_all(lk.db, full=a.full, tables=mine, dry_run=a.dry_run, gold_schema=sch)
    lk.close()
    print(f"{'dry run, nothing written' if a.dry_run else 'done'} in {time.time() - t0:.0f}s")
    sys.exit(2 if any(r.get('refused') or r.get('error') for r in res.values()) else 0)


if __name__ == '__main__':
    main()
