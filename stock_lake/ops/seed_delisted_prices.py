"""Queue price history for symbols the lake knows about but never priced: inactive and delisted
names (Alpaca still serves their bars), option underlyings with no stock bars, merger targets.

Survivorship fix: backtests over a universe built only from today's active list overstate returns.
Picks symbols from lake.security_master with price_days = 0, skipping:
  - formats Alpaca's bars endpoint rejects (CUSIP-like placeholders),
  - tickers later renamed (Alpaca files their history under the new ticker, which is priced already),
    unless the new ticker has no prices either or another company took the ticker after the rename
    (contracts.NEEDS_OWN_PRICES: VTNR -> VTNRQ, CTRA).
Coverage makes it safe to re-run; symbols Alpaca has no bars for just get their window covered.

    .venv/bin/python scripts/seed_delisted_prices.py --dry-run
    .venv/bin/python scripts/seed_delisted_prices.py           # then: pipeline.py worker --stages prices
"""
import argparse
from datetime import date

from stock_lake.ingest import collectors  # noqa: E402  (loads .env -> shared lake)
from stock_lake.core.contracts import NEEDS_OWN_PRICES  # noqa: E402
from stock_lake.ingest.coverage import schedule  # noqa: E402
from stock_lake.core.lake import Lake  # noqa: E402
from stock_lake.ingest.queue_store import Queue  # noqa: E402

UNPRICED = f"""SELECT symbol, alpaca_status, option_bar_count > 0 AS has_option_bars, delisting_reason
              FROM lake.security_master m
              WHERE price_days = 0 AND bars_symbol_ok AND {NEEDS_OWN_PRICES}
              ORDER BY symbol"""


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--start', default='2016-01-01')
    p.add_argument('--batch', type=int, default=100)
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args()
    lake = Lake(collectors.ROOT / 'lake', read_only=True)
    rows = lake.db.execute(UNPRICED).fetchall()
    lake.close()
    by_status = {}
    for _, status, *_ in rows:
        by_status[status] = by_status.get(status, 0) + 1
    print(f'{len(rows):,} unpriced symbols: ' + ', '.join(f'{k} {v:,}' for k, v in sorted(by_status.items())))
    print(f'  with option bars: {sum(1 for r in rows if r[2]):,}; with a recorded delisting: {sum(1 for r in rows if r[3]):,}')
    if a.dry_run:
        return
    q = Queue(collectors.ROOT / 'jobs.sqlite')
    n = schedule(q, 'prices', a.start, date.today().isoformat(), [r[0] for r in rows], days=4000,
                 batch=a.batch, adjustment='raw', feed='sip')
    print(f'Enqueued {n} prices jobs (up to {a.batch} symbols each)')


if __name__ == '__main__':
    main()
