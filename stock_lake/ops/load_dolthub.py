"""Load end-of-day option chains (bid/ask, IV, greeks) from the public DoltHub database post-no-preference/options
(table option_chain) into lake.dolthub_option_chain, one symbol at a time. Facts are public domain per the
repository README. Hand-run history loader: no stage, no schedule.

Requests go to DoltHub's SQL API (GET .../api/v1alpha1/post-no-preference/options/master?q=<SQL>) through
collectors.http_get (retried on 5xx/429, logged to data/apilog) with a generic User-Agent and a 1 s pause after each
answer. The table's primary key starts with `date`, so a one-date query is an index seek (~1-2 s) while anything
scanning dates for one symbol (DISTINCT date over a month or a year) often times out ("context deadline exceeded",
sent as HTTP 200 after ~54 s). So the loader asks for every calendar day in the range, one query each; a day with
no rows is a weekend, holiday or source gap. An answer whose query_execution_status is not 'Success' is retried with
backoff, then fails the run.

Idempotent and resumable per month: a month that already has rows for the symbol, loaded after the month ended, is
skipped (--reload redoes it); otherwise every day is fetched, then the month's rows for the symbol are deleted and
the fetched rows appended (lake.load, append=True). The delete and the append are separate commits: if the load
fails after the delete, rerun. Bronze keeps the source's values (call_put 'Call'/'Put', decimals as DOUBLE);
lake.dolthub_option_quotes adds kind, mid and spread.

    lake dolthub --symbol SPY [--from 2020-01-01] [--to 2024-06-30] [--reload] [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date, datetime, timezone

API = 'https://www.dolthub.com/api/v1alpha1/post-no-preference/options/master'
SOURCE = 'dolthub:post-no-preference/options'
TABLE = 'dolthub_option_chain'
FIRST = date(2019, 1, 1)  # the database starts in 2019 (SPY: weekly Saturday dates in 2019, sessions from 2020)
HEADERS = {'User-Agent': 'stock-lake-loader/1.0 (research)'}  # generic: no personal details
PAUSE = 1.0
NUM = ('bid', 'ask', 'vol', 'delta', 'gamma', 'theta', 'vega', 'rho')


def query(sql: str, attempts: int = 4):
    """rows of one SQL API answer; retries a failed/timed-out query with backoff, then raises RuntimeError."""
    from stock_lake.ingest import collectors
    last = None
    for i in range(attempts):
        body = collectors.http_get(API, {'q': sql}, headers=HEADERS, pause=PAUSE).json()
        if body.get('query_execution_status') == 'Success':
            return body.get('rows') or []
        last = f"{body.get('query_execution_status')}: {(body.get('query_execution_message') or '')[:200]}"
        time.sleep(collectors.jitter(i, 5, 60))
    raise RuntimeError(f'DoltHub query failed after {attempts} attempts ({last}): {sql}')


def sql_str(s: str):
    if not s.replace('.', '').replace('-', '').isalnum():
        raise ValueError(f'bad symbol {s!r}')
    return "'" + s + "'"


def months(start: date, end: date):
    y, m = start.year, start.month
    while (y, m) <= (end.year, end.month):
        yield date(y, m, 1), date(y + (m == 12), m % 12 + 1, 1)
        y, m = y + (m == 12), m % 12 + 1


def date_rows(symbol: str, day: str, now: datetime):
    """One date's chain as lake.dolthub_option_chain tuples (column order of lake.TABLES)."""
    rows = query(f"SELECT * FROM option_chain WHERE act_symbol = {sql_str(symbol)} AND `date` = '{day}' "
                 "ORDER BY expiration, strike, call_put")
    f = lambda v: float(v) if v not in (None, '') else None  # noqa: E731  decimals arrive as strings
    out = [(r['date'], r['act_symbol'], r['expiration'], float(r['strike']), r['call_put'],
            *(f(r.get(k)) for k in NUM), SOURCE, now) for r in rows]
    if any(r[0] != day or r[1] != symbol for r in out):
        raise ValueError(f'{symbol} {day}: answer holds another date or symbol')
    return out


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--symbol', required=True, help='act_symbol, e.g. SPY (one per run)')
    p.add_argument('--from', dest='start', default=str(FIRST), help='YYYY-MM-DD (default 2019-01-01)')
    p.add_argument('--to', dest='end', default=str(date.today()), help='YYYY-MM-DD inclusive (default today)')
    p.add_argument('--reload', action='store_true', help='refetch months already complete in the lake')
    p.add_argument('--dry-run', action='store_true', help='list dates and fetch rows; do not open the lake')
    args = p.parse_args(argv)
    symbol = args.symbol.strip().upper()
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)

    from stock_lake.ingest import collectors  # loads .env first, so Lake() attaches the shared lake
    from stock_lake.core.lake import Lake, retry_conflicts
    lake = None
    if not args.dry_run:
        lake = Lake(collectors.ROOT / 'lake')
        lake.db.execute(f"SET memory_limit = '{os.getenv('DUCKDB_MEMORY_LIMIT', '4GB')}'")
        print(f"target: {'LOCAL SQLite lake ' + str(lake.root) if lake.local else 'SHARED catalog (prod)'}", flush=True)
    total = requests = 0
    t_all = time.monotonic()
    try:
        for m0, m1 in months(start, end):
            lo, hi = max(m0, start), min(m1, date.fromordinal(end.toordinal() + 1))
            t0 = time.monotonic()
            if lake is not None and not args.reload:
                done = lake.db.execute(
                    f'SELECT count(*), max(retrieved_at)::DATE FROM lake.{TABLE} WHERE act_symbol = ? '
                    'AND quote_date >= ? AND quote_date < ?', [symbol, m0, m1]).fetchall()[0]
                if done[0] and done[1] >= m1 and lo == m0 and hi == m1:
                    print(f'{m0:%Y-%m}  {done[0]:>6,} rows  already loaded', flush=True)
                    continue
            now = datetime.now(timezone.utc)
            rows, days = [], 0
            for i in range((hi - lo).days):
                got = date_rows(symbol, str(date.fromordinal(lo.toordinal() + i)), now)
                requests += 1
                days += bool(got)
                rows += got
            if not rows:
                print(f'{m0:%Y-%m}    0 dates', flush=True)
                continue
            if lake is not None:
                retry_conflicts(lambda: lake.db.execute(
                    f'DELETE FROM lake.{TABLE} WHERE act_symbol = ? AND quote_date >= ? AND quote_date < ?',
                    [symbol, lo, hi]), attempts=8, wait=0.5, jitter=1.0)  # only the days just fetched
                lake.load(TABLE, rows, append=True)
            total += len(rows)
            print(f'{m0:%Y-%m}  {days:>3} dates  {len(rows):>6,} rows  {time.monotonic() - t0:6.1f}s'
                  f'{"  (dry run)" if lake is None else ""}', flush=True)
        if lake is not None and total:  # dolthub_option_quotes is held while the table is empty
            print(f'views changed: {", ".join(lake.sync_views()) or "none"}')
    finally:
        if lake is not None:
            lake.close()
    print(f'{symbol}: {total:,} rows, {requests} requests in {time.monotonic() - t_all:.0f}s'
          f'{"; dry run: nothing written" if lake is None else ""}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
