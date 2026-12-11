"""Load OptionsDX SPX end-of-day option quotes (spx_eod_YYYYMM.txt, downloaded by hand from optionsdx.com) into
lake.optionsdx_spx_eod. Static history: no stage, no schedule, no network; the files are the only input.

Each file holds one month: one row per (quote date, expiration, strike) with the call and the put side by side,
comma-separated with space-padded cells and bracketed headers. DuckDB reads it as text (read_csv, all_varchar), the
SQL casts every column explicitly to the declared type and splits it into one row per side (long format), and the
month goes to the lake as one Arrow table checked against lake.typed_batch's schema: no type is ever inferred and
no more than one month is in memory (~0.4M rows at most).

Idempotent per month: the month's quote dates are deleted, then the file's rows are appended (lake.load,
append=True), so a rerun, a corrected file or a month added later (2014, 2021-01..06 are missing today) replaces
exactly that month. A file whose rows fall outside its own month is refused. The two steps are separate commits: if
the load fails after the delete, rerun the month.

License: personal use only. Never commit or copy the vendor files into the repo.

    lake optionsdx --dir /home/you/data/optionsdx/extracted [--months 202003,202206] [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb

TABLE = 'optionsdx_spx_eod'
FILE_RE = re.compile(r'^spx_eod_(\d{4})(\d{2})\.txt$')
# The vendor's header, in file order ([QUOTE_UNIXTIME], [QUOTE_READTIME], ...), lower-cased without brackets.
RAW = ('quote_unixtime', 'quote_readtime', 'quote_date', 'quote_time_hours', 'underlying_last', 'expire_date',
       'expire_unix', 'dte', 'c_delta', 'c_gamma', 'c_vega', 'c_theta', 'c_rho', 'c_iv', 'c_volume', 'c_last', 'c_size',
       'c_bid', 'c_ask', 'strike', 'p_bid', 'p_ask', 'p_size', 'p_last', 'p_delta', 'p_gamma', 'p_vega', 'p_theta',
       'p_rho', 'p_iv', 'p_volume', 'strike_distance', 'strike_distance_pct')
SIZE = r'^([0-9]+) x ([0-9]+)$'  # C_SIZE / P_SIZE: 'bid size x ask size'


def month_files(folder: str | Path, months: list[str] | None = None):
    """[(YYYYMM, path)] of the spx_eod_YYYYMM.txt files in folder, oldest first; months limits them (a missing one
    is an error)."""
    found = {}
    for f in sorted(Path(folder).iterdir()):
        m = FILE_RE.match(f.name)
        if m and 1 <= int(m.group(2)) <= 12:
            found[m.group(1) + m.group(2)] = f
    if months:
        missing = sorted(set(months) - set(found))
        if missing:
            raise SystemExit(f'no file for {", ".join(missing)} in {folder}')
        found = {k: v for k, v in found.items() if k in months}
    return sorted(found.items())


def month_bounds(yyyymm: str):
    y, m = int(yyyymm[:4]), int(yyyymm[4:])
    return date(y, m, 1), date(y + (m == 12), m % 12 + 1, 1)


def _num(col: str, sql_type: str = 'DOUBLE'):
    return f"CAST(nullif(trim({col}), '') AS {sql_type})"


def side_sql(side: str, kind: str):
    """SELECT of one side ('c' or 'p') of the trimmed text rows in temp table m, cast to the table's column order."""
    s = side
    return f"""SELECT {_num('quote_date', 'DATE')} AS quote_date, {_num('expire_date', 'DATE')} AS expiration,
        {_num('strike')} AS strike, '{kind}' AS kind,
        to_timestamp({_num('quote_unixtime', 'BIGINT')}) AS quote_ts, {_num('underlying_last')} AS underlying_last,
        {_num('dte')} AS dte, {_num(f'{s}_bid')} AS bid, {_num(f'{s}_ask')} AS ask, {_num(f'{s}_last')} AS last,
        CAST(nullif(regexp_extract(trim({s}_size), '{SIZE}', 1), '') AS INTEGER) AS bid_size,
        CAST(nullif(regexp_extract(trim({s}_size), '{SIZE}', 2), '') AS INTEGER) AS ask_size,
        CAST({_num(f'{s}_volume')} AS BIGINT) AS volume, {_num(f'{s}_iv')} AS iv, {_num(f'{s}_delta')} AS delta,
        {_num(f'{s}_gamma')} AS gamma, {_num(f'{s}_vega')} AS vega, {_num(f'{s}_theta')} AS theta,
        {_num(f'{s}_rho')} AS rho, $source AS source_file, $now AS retrieved_at
      FROM m"""


def read_month(db: duckdb.DuckDBPyConnection, path: Path, yyyymm: str, now: datetime):
    """The file as an Arrow table with exactly the declared types of lake.optionsdx_spx_eod (2 rows per line), after
    checks that would make the month's delete-then-append wrong or lose information. Raises ValueError."""
    from stock_lake.core.lake import typed_batch
    with open(path) as f:
        header = tuple(c.strip().strip('[]').lower() for c in f.readline().split(','))
    if header != RAW:
        raise ValueError(f'{path.name}: unexpected header {header}')
    cols = '{' + ', '.join(f"'{c}': 'VARCHAR'" for c in RAW) + '}'
    db.execute('DROP TABLE IF EXISTS m')
    # quote='': cells are never quoted; strict column count: a ragged line fails the read instead of shifting cells.
    db.execute(f"""CREATE TEMP TABLE m AS SELECT * FROM read_csv(?, header = false, skip = 1, delim = ',', quote = '',
        escape = '', columns = {cols}, all_varchar = true, null_padding = false)""", [str(path)])
    lines = db.execute('SELECT count(*) FROM m').fetchall()[0][0]
    start, end = month_bounds(yyyymm)
    bad = db.execute(f"""SELECT
        count(*) FILTER (WHERE {_num('quote_date', 'DATE')} IS NULL OR {_num('quote_date', 'DATE')} < ?
                         OR {_num('quote_date', 'DATE')} >= ?),
        count(*) FILTER (WHERE {_num('expire_date', 'DATE')} IS NULL OR {_num('strike')} IS NULL),
        count(*) FILTER (WHERE (nullif(trim(c_size), '') IS NOT NULL AND NOT regexp_full_match(trim(c_size), '{SIZE}'))
                         OR (nullif(trim(p_size), '') IS NOT NULL AND NOT regexp_full_match(trim(p_size), '{SIZE}'))),
        count(*) FILTER (WHERE {_num('c_volume')} <> floor({_num('c_volume')})
                         OR {_num('p_volume')} <> floor({_num('p_volume')}))
      FROM m""", [start, end]).fetchall()[0]
    problems = [f'{n} {what}' for n, what in zip(bad, (f'rows with a quote date outside {yyyymm}',
                                                       'rows with no expiration or strike',
                                                       "sizes not in 'B x A' form", 'fractional volumes')) if n]
    if problems:
        raise ValueError(f'{path.name}: ' + '; '.join(problems))
    params = {'source': path.name, 'now': now}
    arrow = db.sql(f'{side_sql("c", "C")} UNION ALL {side_sql("p", "P")} ORDER BY quote_date, expiration, strike, kind',
                   params=params).to_arrow_table()
    if arrow.num_rows != 2 * lines:
        raise ValueError(f'{path.name}: {lines} lines but {arrow.num_rows} rows')
    dupes = db.execute('SELECT count(*) FROM (SELECT 1 FROM m GROUP BY trim(quote_date), trim(expire_date), '
                       'CAST(trim(strike) AS DOUBLE) HAVING count(*) > 1)').fetchall()[0][0]
    if dupes:
        raise ValueError(f'{path.name}: {dupes} (quote_date, expiration, strike) keys appear more than once')
    # The declared types (lake.TABLES). The SQL already produced them; cast() only aligns the timestamp's time zone
    # name and nullability, and raises if a column were in another type or order.
    return arrow.cast(typed_batch(TABLE, []).schema), lines


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--dir', required=True, help='folder with the extracted spx_eod_YYYYMM.txt files')
    p.add_argument('--months', help='comma-separated YYYYMM to load (default: every file in --dir)')
    p.add_argument('--dry-run', action='store_true', help='read and check the files; do not open the lake')
    args = p.parse_args(argv)
    months = [m.strip() for m in args.months.split(',') if m.strip()] if args.months else None
    files = month_files(args.dir, months)
    if not files:
        print(f'no spx_eod_YYYYMM.txt files in {args.dir}')
        return 1

    from stock_lake.ingest import collectors  # loads .env first, so Lake() attaches the shared lake
    from stock_lake.core.lake import Lake, retry_conflicts
    db = duckdb.connect()
    db.execute(f"SET memory_limit = '{os.getenv('DUCKDB_MEMORY_LIMIT', '4GB')}'")
    db.execute("SET TimeZone = 'UTC'")
    lake = None
    if not args.dry_run:
        lake = Lake(collectors.ROOT / 'lake')
        print(f"target: {'LOCAL SQLite lake ' + str(lake.root) if lake.local else 'SHARED catalog (prod)'}")
    now = datetime.now(timezone.utc)
    total, t_all = 0, time.monotonic()
    try:
        for yyyymm, path in files:
            t0 = time.monotonic()
            arrow, lines = read_month(db, path, yyyymm, now)
            days = len(set(arrow.column('quote_date').to_pylist()))
            if lake is not None:
                start, end = month_bounds(yyyymm)
                retry_conflicts(lambda: lake.db.execute(
                    f'DELETE FROM lake.{TABLE} WHERE quote_date >= ? AND quote_date < ?', [start, end]),
                    attempts=8, wait=0.5, jitter=1.0)
                lake.load(TABLE, arrow, append=True)
            total += arrow.num_rows
            print(f'{yyyymm}  {lines:>9,} lines  {arrow.num_rows:>9,} rows  {days:>3} quote dates  '
                  f'{time.monotonic() - t0:6.1f}s{"  (dry run)" if lake is None else ""}', flush=True)
        if lake is not None:  # optionsdx_spx_quotes is held while the table is empty (release-gated on a shared lake)
            changed = lake.sync_views()
            print(f'views changed: {", ".join(changed) or "none"}')
    finally:
        db.close()
        if lake is not None:
            lake.close()
    print(f'{len(files)} files, {total:,} rows in {time.monotonic() - t_all:.0f}s'
          f'{"; dry run: nothing written" if lake is None else ""}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
