"""Build lake.iv_daily: 30-day ATM implied vol per ticker per session from daily option bar closes (gold).

    .venv/bin/python scripts/build_iv_daily.py              # full rebuild: every underlying, all sessions since 2024-02-01
    .venv/bin/python scripts/build_iv_daily.py --days 5     # refresh the last 5 sessions for every underlying
    .venv/bin/python scripts/build_iv_daily.py --dry-run    # compute and report, write nothing (read-only lake)
    .venv/bin/python scripts/build_iv_daily.py --tickers SPY,BRK.B   # compute only these (dry run unless --days)

Universe: every OCC root with bars in silver.option_bars, except adjusted roots (ending in a digit) and index roots,
mapped to its ticker the way option_bars_clean does (security_master.option_root -> symbol, e.g. BRKB -> BRK.B;
unmapped roots keep their name), plus SPX (roots SPX and SPXW; not SPXO). Tickers without a raw close on a session get no row
for it (no spot). ~7.2k tickers.

Per ticker and session: S = raw close (prices_adjusted.close; SPX from silver.index_prices). For each expiration
7-90 calendar days out, the ATM strike is the listed strike nearest S where both the call and the put have a bar
with close > 0 (and within 10% of S; spot exactly between two strikes takes the lower one); sigma = (call + put) / (0.8 * S * sqrt(dte / 365)) (Brenner-Subrahmanyam).
The nearest expirations at or below and at or above 30 days are interpolated in total variance (sigma^2 * T) to
30 days; with only one side, its sigma is used.

Set-based: one query per chunk of roots. A full rebuild splits the roots (sorted) into chunks of ~CHUNK_BARS bars and
filters each chunk by its contract range ('A' <= contract < 'AB:'): option_bars is sorted by contract, so DuckLake
skips the other chunks' files and each aggregation stays small. --days N runs one query over all roots restricted to
the last N sessions (it reads every file's trade_date column; ~10 s).

Chunks run GOLD_WORKERS at a time (gold_build.run_chunks: threads on cursors of one DuckDB instance, so the staging
tables live in memory.main, not temp). Writes: everything is built in a local in-memory table first; then one
transaction deletes the rebuilt range (all rows, or the refreshed sessions) and inserts the new rows, so readers never see a partial table. A full rebuild that
comes out small (< MIN_FULL_TICKERS tickers or < MIN_FULL_ROWS rows) writes nothing and exits 2: the iv_rank_daily
view's deploy guard only checks empty vs not empty, so a partial build must never land. Every run logs how many
rows it would change against the current table (rows it rebuilds with a different iv30).
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from typing import TYPE_CHECKING

from stock_lake.ingest import collectors  # noqa: E402  (loads .env -> shared lake)
from stock_lake.core import gold_build  # noqa: E402
from stock_lake.core.lake import TABLES, Lake  # noqa: E402
from stock_lake.core import sqlparts  # noqa: E402

if TYPE_CHECKING:
    import datetime
    from collections.abc import Callable, Iterable

    import duckdb

OPTIONS_START = '2024-02-01'  # first option_bars session
# index ticker -> its roots; SPX is the only index in the universe. SPXO (AM-settled Wednesdays, ticker SPX in
# option_bars_clean) stays out: SPXW lists every expiry it does, so it adds no coverage, only same-strike pairs that
# settle at the open (a different price and a shorter life) for the ATM pick.
UNIVERSE_INDEXES = {'SPX': ['SPX', 'SPXW']}
EXCLUDED_ROOTS = set(sqlparts.INDEX_ROOTS)  # index roots: left out unless in UNIVERSE_INDEXES
METHOD = 'atm_straddle_approx'
CHUNK_BARS = 12_000_000
MIN_FULL_TICKERS, MIN_FULL_ROWS = 3_000, 1_000_000

SET_SQL = """
WITH b AS (
  SELECT o.trade_date, u.ticker, o.underlying AS root, o.expiration, o.strike, o.kind, o.close
  FROM lake.silver.option_bars o JOIN memory.main.iv_universe u ON u.root = o.underlying
  WHERE ({ranges}) AND u.chunk IN ({chunks})
    AND o.trade_date >= DATE '{start}' AND o.close > 0 AND o.expiration - o.trade_date BETWEEN 7 AND 90),
pairs AS (
  SELECT trade_date, ticker, root, expiration, strike,
    max(close) FILTER (WHERE kind = 'C') AS c, max(close) FILTER (WHERE kind = 'P') AS p
  FROM b GROUP BY ALL HAVING c IS NOT NULL AND p IS NOT NULL),
atm AS (
  SELECT q.*, px.spot, (q.expiration - q.trade_date)::INTEGER AS dte
  FROM pairs q JOIN memory.main.iv_spot px USING (ticker, trade_date)
  QUALIFY row_number() OVER (PARTITION BY q.ticker, q.trade_date, q.expiration
                             ORDER BY abs(q.strike - px.spot), q.root, q.strike) = 1),
iv AS (
  SELECT *, (c + p) / (0.8 * spot * sqrt(dte / 365)) AS sigma FROM atm
  WHERE spot > 0 AND abs(strike / spot - 1) <= 0.1),
g AS (
  SELECT ticker, trade_date, any_value(spot) AS spot,
    max(dte) FILTER (WHERE dte <= 30) AS lo_dte, arg_max(sigma, dte) FILTER (WHERE dte <= 30) AS lo_iv,
    min(dte) FILTER (WHERE dte >= 30) AS hi_dte, arg_min(sigma, dte) FILTER (WHERE dte >= 30) AS hi_iv
  FROM iv GROUP BY 1, 2)
SELECT ticker, trade_date, spot,
  CASE WHEN lo_dte IS NOT NULL AND hi_dte IS NOT NULL AND hi_dte > lo_dte
       THEN sqrt((lo_iv ^ 2 * lo_dte + (hi_iv ^ 2 * hi_dte - lo_iv ^ 2 * lo_dte) * (30 - lo_dte) / (hi_dte - lo_dte)) / 30)
       ELSE coalesce(lo_iv, hi_iv) END AS iv30,
  lo_dte AS iv_lo_dte, lo_iv AS iv_lo, hi_dte AS iv_hi_dte, hi_iv AS iv_hi,
  '{method}' AS method, now() AS built_at
FROM g
"""


def q(s: str):
    return "'" + s.replace("'", "''") + "'"


def last_option_session(db: duckdb.DuckDBPyConnection):
    return db.execute("""SELECT max(trade_date) FROM lake.silver.option_bars
                         WHERE contract >= 'SPY0' AND contract < 'SPY:'""").fetchone()[0]


def nth_session_back(db: duckdb.DuckDBPyConnection, last: datetime.date, n: int):
    """The n-th session counting back from `last` (n = 1 is `last` itself)."""
    return db.execute('SELECT trade_date FROM lake.sessions WHERE trade_date <= ? ORDER BY trade_date DESC '
                      'LIMIT 1 OFFSET ?', [last, n - 1]).fetchone()[0]


def build_universe(db: duckdb.DuckDBPyConnection, want: Iterable[str] | None = None, since: str | None = None):
    """memory.main.iv_universe(root, ticker, bars, chunk): every non-adjusted, non-index root with option bars
    (mapped to its ticker as option_bars_clean does) plus SPX's roots; chunk groups consecutive roots into ~CHUNK_BARS bars.

    since: the run needs no chunk sizing (one query over all roots), so skip the per-root bar count over all of
    option_bars and keep only roots with bars on or after `since` (no other root can produce a row); bars is NULL
    and every root is in chunk 0."""
    index_case = ' '.join(f"WHEN r.root IN ({', '.join(map(q, rs))}) THEN {q(t)}"
                          for t, rs in UNIVERSE_INDEXES.items())
    index_roots = ', '.join(q(r) for rs in UNIVERSE_INDEXES.values() for r in rs)
    roots = (f"SELECT DISTINCT underlying AS root, NULL AS bars FROM lake.silver.option_bars WHERE trade_date >= DATE '{since}'"
             if since else 'SELECT underlying AS root, count(*) AS bars FROM lake.silver.option_bars GROUP BY 1')
    wanted = f"WHERE ticker IN ({', '.join(map(q, sorted(want)))})" if want else ''
    # A ticker's roots share one chunk (the chunk of its first root); chunks are contiguous in root order. A chunk
    # holds the tickers whose first roots fall in the same CHUNK_BARS slice of the running bar count.
    db.execute(f"""CREATE OR REPLACE TABLE memory.main.iv_universe AS
        WITH r AS ({roots}),
        sm AS (SELECT option_root, min(symbol) AS symbol FROM lake.security_master
               WHERE option_root IS NOT NULL GROUP BY 1),
        m AS (SELECT r.root, CASE {index_case} ELSE coalesce(sm.symbol, r.root) END AS ticker, r.bars
              FROM r LEFT JOIN sm ON sm.option_root = r.root
              WHERE NOT regexp_matches(r.root, '[0-9]$')
                AND (r.root IN ({index_roots}) OR r.root NOT IN ({', '.join(map(q, sorted(EXCLUDED_ROOTS)))}))),
        f AS (SELECT *, row_number() OVER (PARTITION BY ticker ORDER BY root) = 1 AS is_first FROM m {wanted}),
        c AS (SELECT *, coalesce(sum(CASE WHEN is_first THEN bars END) OVER (
                          ORDER BY root ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING), 0) // {CHUNK_BARS} AS pos
              FROM f),
        t AS (SELECT *, first_value(pos) OVER (PARTITION BY ticker ORDER BY root) AS ticker_pos FROM c)
        SELECT root::VARCHAR AS root, ticker::VARCHAR AS ticker, bars::BIGINT AS bars,
               (dense_rank() OVER (ORDER BY ticker_pos) - 1)::INTEGER AS chunk
        FROM t""")
    return db.execute('SELECT root, ticker, bars, chunk FROM memory.main.iv_universe ORDER BY root').fetchall()


def build_spot(db: duckdb.DuckDBPyConnection, start: str):
    """memory.main.iv_spot(ticker, trade_date, spot): raw closes of every universe ticker since start."""
    db.execute(f"""CREATE OR REPLACE TABLE memory.main.iv_spot AS
        SELECT symbol AS ticker, trade_date, close AS spot FROM lake.prices_adjusted
        WHERE trade_date >= DATE '{start}' AND symbol IN (SELECT DISTINCT ticker FROM memory.main.iv_universe
                                                          WHERE ticker NOT IN ({', '.join(map(q, UNIVERSE_INDEXES))}))
        UNION ALL
        SELECT ix.ticker, i.trade_date, i.close / ix.divisor
        FROM lake.silver.index_prices i
        JOIN ({sqlparts.index_spot_values()}) ix(ticker, symbol, divisor) ON ix.symbol = i.symbol
        WHERE i.trade_date >= DATE '{start}' AND ix.ticker IN ({', '.join(map(q, UNIVERSE_INDEXES))})
          AND ix.ticker IN (SELECT ticker FROM memory.main.iv_universe)""")
    return db.execute('SELECT count(*) FROM memory.main.iv_spot').fetchone()[0]


def chunk_sql(db: duckdb.DuckDBPyConnection, chunks: list[int] | None, start: str):
    """SET_SQL for these chunks; a full chunk list skips the contract filter (one pass over every file)."""
    if chunks is None:
        ranges, chunks = 'true', 'SELECT chunk FROM memory.main.iv_universe'
    else:
        lo, hi = db.execute(f'SELECT min(root), max(root) FROM memory.main.iv_universe WHERE chunk IN '
                            f'({", ".join(map(str, chunks))})').fetchone()
        ranges = f"o.contract >= {q(lo)} AND o.contract < {q(hi + ':')}"
        chunks = ', '.join(map(str, chunks))
    return SET_SQL.format(ranges=ranges, chunks=chunks, start=start, method=METHOD)


def write(lk: Lake, start: str, full: bool, subset: bool, log: Callable[[str], None]):
    """Replace the rebuilt range of lake.iv_daily with memory.main.iv_build in one transaction (gold_build.replace:
    retried on commit conflicts, raises after 8). subset: only the universe's tickers were built (--tickers), so only their
    rows are replaced."""
    cols = ', '.join(c.split()[0] for c in TABLES['iv_daily'][1].split(','))
    conds = ([] if full else [f"trade_date >= DATE '{start}'"]) + (
        ['ticker IN (SELECT ticker FROM memory.main.iv_universe)'] if subset else [])
    where = ' WHERE ' + ' AND '.join(conds) if conds else ''
    gold_build.replace(lk.db, 'lake.iv_daily', f'SELECT {cols} FROM memory.main.iv_build ORDER BY ticker, trade_date',
                       where, log=log)


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--days', type=int, help='refresh only the last N sessions (incremental); default: full rebuild')
    p.add_argument('--tickers', help='comma list: compute only these (implies --dry-run unless --days is given)')
    p.add_argument('--dry-run', action='store_true', help='compute and report; write nothing')
    a = p.parse_args()
    full = a.days is None
    dry = a.dry_run or (a.tickers is not None and full)
    t0 = time.time()
    log = lambda m: print(m, flush=True)
    lk = Lake(collectors.ROOT / 'lake', read_only=dry)
    db = lk.db
    last = last_option_session(db)
    start = OPTIONS_START if full else str(nth_session_back(db, last, a.days))
    want = {t.strip().upper() for t in a.tickers.split(',')} if a.tickers else None
    rows = build_universe(db, want, since=None if full or want else start)  # only chunked runs need bar counts
    nspot = build_spot(db, start)
    nchunks = max((r[3] for r in rows), default=-1) + 1
    log(f"iv_daily {'full rebuild' if full else f'refresh of {a.days} sessions'}: {len({r[1] for r in rows})} tickers "
        f'({len(rows)} roots, {nchunks} chunks), {start} .. {last}; {nspot:,} spot rows ({time.time() - t0:.0f}s)')
    db.execute(f"CREATE OR REPLACE TABLE memory.main.iv_build ({TABLES['iv_daily'][1]})")
    if full or want:
        done, lock = [0], threading.Lock()

        def work(cur: duckdb.DuckDBPyConnection, k: int):  # appends to one local table from several cursors never conflict in DuckDB
            t = time.time()
            cur.execute(f'INSERT INTO memory.main.iv_build BY NAME {chunk_sql(cur, [k], start)}')
            with lock:
                done[0] += 1
                if done[0] % 5 == 0 or done[0] == nchunks:
                    log(f'  {done[0]}/{nchunks} chunks (chunk {k + 1}: {time.time() - t:.1f}s; '
                        f'{time.time() - t0:.0f}s total)')
        gold_build.run_chunks(work, range(nchunks), db=db, log=log)
    else:
        db.execute(f'INSERT INTO memory.main.iv_build BY NAME {chunk_sql(db, None, start)}')
    n, nt, lo, hi = db.execute('SELECT count(*), count(DISTINCT ticker), min(trade_date), max(trade_date) '
                               'FROM memory.main.iv_build').fetchone()
    log(f'built {n:,} rows, {nt} tickers, {lo} .. {hi} ({time.time() - t0:.0f}s)')
    same, diff, new = db.execute(f"""SELECT count(*) FILTER (WHERE abs(o.iv30 - b.iv30) <= 1e-12),
            count(*) FILTER (WHERE o.ticker IS NOT NULL AND NOT abs(o.iv30 - b.iv30) <= 1e-12),
            count(*) FILTER (WHERE o.ticker IS NULL)
        FROM memory.main.iv_build b LEFT JOIN (SELECT ticker, trade_date, iv30 FROM lake.iv_daily
                                        WHERE trade_date >= DATE '{start}') o USING (ticker, trade_date)""").fetchone()
    log(f'  vs current iv_daily: {same:,} rows unchanged, {diff:,} with a different iv30, {new:,} new')
    if dry:
        log(f'dry run: nothing written ({time.time() - t0:.0f}s)')
        return
    if full and (nt < MIN_FULL_TICKERS or n < MIN_FULL_ROWS):
        log(f'refusing to write a small full build (< {MIN_FULL_TICKERS:,} tickers or < {MIN_FULL_ROWS:,} rows)')
        sys.exit(2)
    if not n:
        log('nothing to write')
        return
    write(lk, start, full, bool(want), log)
    changed = lk.sync_views()  # iv_rank_daily is held back until iv_daily has rows
    log(f"wrote lake.iv_daily ({time.time() - t0:.0f}s)" + (f"; views changed: {', '.join(changed)}" if changed else ''))
    lk.close()


if __name__ == '__main__':
    main()
