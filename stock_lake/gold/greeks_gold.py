"""Gold per-contract implied vol and Black-Scholes greeks from daily option bar closes, kept up to date incrementally.
scripts/build_gold.py --tables option_greeks_daily runs it (morning.sh, after option_bars and iv_daily); derive.py
does not.

    option_greeks_daily  one row per (contract, trade_date) of lake.option_bars_clean with close > 0 and 0-730
                         calendar days to expiry: spot, r, q, IV and delta / gamma / vega / theta

Inputs per row: close = the bar's last trade (not a quote mid; not synchronous with the 16:00 spot). trade_date =
option_bars_clean.session_date (Cboe overnight bars merged into their session). S = raw close (prices_adjusted.close;
SPX from silver.index_prices, XSP = SPX / 10, NDX / RUT, MRUT = RUT / 10, DJX = DJI / 100, OEX and XEO = ^OEX:
sqlparts.INDEX_SPOT); no spot ->
iv NULL. T = max(dte, 0.5) / 365 (dte in calendar days, as market_gold.spy_skew). r = rates_daily par curve
interpolated linearly in days to the expiry (the latest curve on or before trade_date: Treasury can lag). q = trailing
365-day non-special 'applied' cash dividends (dividends_clean) / close of the same day; index tickers take their ETF's
yield (Q_PROXY: SPX -> SPY). European Black-Scholes on American equity options: early exercise is ignored, so deep
in-the-money puts often price below the European value and get iv NULL.
Skipped: adjusted roots (ending in a digit: non-standard deliverable) and VIX / VIXW (priced off VIX futures, not the
index). IV: solve_iv (market_gold.implied_vol's range [0.005, 4], Newton inside a bisection bracket); NULL when the
close is outside the model's range (below intrinsic, or above the 400%-vol price) or an input is missing; greeks are
NULL with it. vega per 1 vol point (0.01), theta per calendar day.

Incremental rule (docs/ETL.md 7.7): the watermark is ARRIVAL time. W = max(built_at) of the table (every row of a
run is stamped with the run's start). A run recomputes the (contract, session) keys of option_bars rows with
retrieved_at > W - OVERLAP, plus stored rows of the last REDO_SESSIONS sessions without a spot whose price has
arrived since, plus every row of the sessions of the last LATE_RATE_DAYS days whose r_asof (the date of the curve r
came from) a newer rates_daily curve on or before the session now overtakes (gold_build.stale_asof_keys: Treasury
lagged, the curve was carried forward, the real one arrived later), and replaces exactly those keys. Not seen
incrementally: revised values under an existing curve date, late dividends, or a split restating history; --full
picks them up. A full build (--full, an empty table, or another LOGIC_VERSION) is
chunked by contract range (CHUNK_BARS bars per chunk, option_bars is sorted by contract so DuckLake skips the other
chunks' files). Every chunk (full or incremental) is computed into a local Parquet staging file first, GOLD_WORKERS
chunks at a time (gold_build.run_chunks: threads on cursors of one DuckDB instance); then one transaction deletes the
scope and inserts the files one by one (each insert sorts one chunk, not the whole table), so readers never see a
partial table. A full build under MIN_FULL_ROWS rows or MIN_FULL_TICKERS tickers, or under
gold_build.MIN_SHARE_OF_PREVIOUS of the rows it replaces, writes nothing.

    python greeks_gold.py --check [--tickers SPY,AAPL,SPX] [--sessions 20]   # read-only proof against iv_daily
    python greeks_gold.py --time-chunk N --out /tmp/x.parquet                 # read-only: time full-build chunk N
"""
from __future__ import annotations

import math
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from stock_lake.core import gold_build
from stock_lake.core.lake import fields, transaction
from stock_lake.gold.market_gold import CURVE_SQL, SIG_HI, SIG_LO, _d1, _ndtr, bs_delta
from stock_lake.core.sqlparts import INDEX_ROOT_TICKER, INDEX_SPOT, INDEX_TICKERS, Q_PROXY, index_spot_values, sql_in, sql_values

if TYPE_CHECKING:
    import duckdb

TABLE = 'option_greeks_daily'
LOGIC_VERSION = {TABLE: 2}  # 2: r_asof
OPTIONS_START = '2024-02-01'
DTE_MAX = 730
SKIP_ROOTS = ('VIX', 'VIXW')
IV_ITERS = 60                 # cap on solve_iv steps (Newton, bisection where Newton leaves the bracket)
CHUNK_BARS = 5_000_000        # option bars per full-build chunk (one query, one numpy pass, one staging file)
MIN_FULL_ROWS, MIN_FULL_TICKERS = 100_000_000, 3_000
OVERLAP = '6 hours'           # retrieved_at is a job's START time: a job committing after a build started
REDO_SESSIONS = 5             # stored rows without spot in these sessions are retried
LATE_RATE_DAYS = int(os.getenv('GREEKS_LATE_RATE_DAYS', '90'))  # sessions this recent re-derive when a newer curve
                                                               # than their r_asof arrives (gold_build.stale_asof_keys)
# INDEX_SPOT / Q_PROXY (index ticker -> index_prices symbol, divisor; dividend-yield proxy ETF): sqlparts
# Inputs every chunk reads live in memory.main (the in-memory default database), not temp: gold_build.run_chunks
# computes chunks on cursors, and a cursor sees the caller's memory.main tables but not its temp tables.
SPOT, ROOTS, KEYS = 'memory.main.gk_spot', 'memory.main.gk_roots', 'memory.main.gk_keys'
STAGE_DIR = Path(os.getenv('GREEKS_STAGE_DIR') or Path(__file__).resolve().parents[2] / 'data' / 'greeks_stage')

# Relations the SQL reads (tests point them elsewhere only if they must; the views work on a local lake).
SOURCES = {'bars': 'lake.option_bars_clean', 'bars_keys': 'lake.main.option_bars', 'prices': 'lake.prices_adjusted',
           'index_prices': 'lake.silver.index_prices', 'dividends': 'lake.dividends_clean',
           'rates': 'lake.rates_daily', 'sessions': 'lake.sessions'}


def spot_sql(lo: date, hi: date):
    """(ticker, trade_date, spot, q) for sessions lo..hi: raw closes, index levels, trailing dividend yield."""
    proxy = sql_values(Q_PROXY.items())
    idx = index_spot_values()
    return f"""
WITH p AS (
  SELECT symbol, trade_date, close FROM {SOURCES['prices']}
  WHERE trade_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND close > 0),
d AS (
  SELECT symbol, ex_date, sum(sum(amount)) OVER (PARTITION BY symbol ORDER BY ex_date) AS cum
  FROM {SOURCES['dividends']}
  WHERE status = 'applied' AND dividend_type <> 'special' AND amount > 0
    AND ex_date > DATE '{lo}' - INTERVAL 400 DAY AND ex_date <= DATE '{hi}'
  GROUP BY symbol, ex_date),
y AS (
  SELECT p.symbol, p.trade_date, p.close,
         (coalesce(a.cum, 0) - coalesce(b.cum, 0)) / p.close AS q
  FROM p ASOF LEFT JOIN d a ON a.symbol = p.symbol AND a.ex_date <= p.trade_date
         ASOF LEFT JOIN d b ON b.symbol = p.symbol AND b.ex_date <= p.trade_date - INTERVAL 365 DAY),
ix AS (SELECT * FROM ({idx}) t(ticker, symbol, divisor)),
px AS (SELECT * FROM ({proxy}) t(ticker, proxy))
SELECT symbol AS ticker, trade_date, close AS spot, q FROM y WHERE symbol NOT IN {sql_in(INDEX_TICKERS)}
UNION ALL
SELECT ix.ticker, i.trade_date, i.close / ix.divisor, coalesce(y.q, 0)
FROM {SOURCES['index_prices']} i JOIN ix ON ix.symbol = i.symbol
LEFT JOIN px ON px.ticker = ix.ticker LEFT JOIN y ON y.symbol = px.proxy AND y.trade_date = i.trade_date
WHERE i.trade_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND i.close > 0"""


RATE = ("CASE WHEN hi.days IS NULL THEN lo.r WHEN lo.days IS NULL OR hi.days = lo.days THEN hi.r "
        "ELSE lo.r + (hi.r - lo.r) * (rd.dte - lo.days) / (hi.days - lo.days) END")


def input_sql(where: str, keys: str | None = None):
    """Bars to price (alias o of option_bars_clean, filtered by `where`; keys: only the (contract, trade_date) pairs
    in that temp table) joined to SPOT and the rate for (trade_date, dte)."""
    join = f'JOIN temp.{keys} k ON k.contract = o.contract AND k.trade_date = o.session_date' if keys else ''
    return f"""
WITH o AS (
  SELECT o.contract, o.session_date AS trade_date, o.ticker, o.root, o.expiration, o.strike, o.kind, o.close,
         o.dte_days::INTEGER AS dte
  FROM {SOURCES['bars']} o {join}
  WHERE {where} AND o.close > 0 AND o.dte_days BETWEEN 0 AND {DTE_MAX} AND NOT o.is_adjusted
    AND o.root NOT IN {sql_in(SKIP_ROOTS)} AND o.session_date IS NOT NULL),
rk AS (SELECT DISTINCT trade_date, dte FROM o),
rd AS (SELECT rk.trade_date, rk.dte, c.trade_date AS cd, c.yield_date FROM rk
       ASOF LEFT JOIN (SELECT DISTINCT trade_date, yield_date FROM {SOURCES['rates']}) c
       ON c.trade_date <= rk.trade_date),
cv AS {CURVE_SQL.replace('lake.rates_daily', SOURCES['rates'])},
rt AS (SELECT rd.trade_date, rd.dte, {RATE} AS r, rd.yield_date AS r_asof FROM rd
       ASOF LEFT JOIN cv lo ON lo.trade_date = rd.cd AND lo.days <= rd.dte
       ASOF LEFT JOIN cv hi ON hi.trade_date = rd.cd AND hi.days >= rd.dte)
SELECT o.contract, o.trade_date, o.ticker, o.root, o.expiration, o.strike, o.kind, o.close, s.spot, o.dte, rt.r, s.q,
       rt.r_asof
FROM o LEFT JOIN {SPOT} s USING (ticker, trade_date) LEFT JOIN rt USING (trade_date, dte)"""


# ------------------------------------------------------------------------------------------------------ the model
SQRT_2PI = math.sqrt(2.0 * math.pi)


def greeks(is_call: np.ndarray | bool, S: np.ndarray | float, K: np.ndarray | float, T: np.ndarray | float, r: np.ndarray | float, q: np.ndarray | float, sig: np.ndarray | float):
    """(delta, gamma, vega per vol point, theta per calendar day) of European Black-Scholes, vectorized."""
    T = np.maximum(T, 1e-6)
    d1 = _d1(S, K, T, r, q, sig)
    d2 = d1 - sig * np.sqrt(T)
    pdf = np.exp(-0.5 * d1 * d1) / SQRT_2PI
    dq, dr = np.exp(-q * T), np.exp(-r * T)
    gamma = dq * pdf / (S * sig * np.sqrt(T))
    vega = S * dq * pdf * np.sqrt(T) / 100.0
    decay = -S * dq * pdf * sig / (2.0 * np.sqrt(T))
    theta_c = decay - r * K * dr * _ndtr(d2) + q * S * dq * _ndtr(d1)
    theta_p = decay + r * K * dr * _ndtr(-d2) - q * S * dq * _ndtr(-d1)
    return bs_delta(is_call, S, K, T, r, q, sig), gamma, vega, np.where(is_call, theta_c, theta_p) / 365.0


def solve_iv(px: np.ndarray | float, is_call: np.ndarray | bool, S: np.ndarray | float, K: np.ndarray | float, T: np.ndarray | float, r: np.ndarray | float, q: np.ndarray | float, tol: float = 1e-9,
             max_iter: int = IV_ITERS):
    """Implied vol, vectorized: market_gold.implied_vol's answer (same [SIG_LO, SIG_HI] range, NaN outside it) in a
    few Newton steps instead of 60 bisections. Puts are solved as calls through put-call parity (exact under
    BS), so each step prices one kind. Newton starts at Manaster-Koehler's sigma (sqrt(2|ln(F/K)| / T), from which
    Newton converges monotonically) and keeps a bisection bracket: a step leaving it (tiny vega) bisects instead.
    Only rows not yet converged are iterated."""
    px, S, K, T, r, q = (np.asarray(a, float) for a in (px, S, K, T, r, q))
    is_call = np.asarray(is_call, bool)
    T = np.maximum(T, 1e-6)
    dq, dr = np.exp(-q * T), np.exp(-r * T)
    c = np.where(is_call, px, px + S * dq - K * dr)
    sq = np.sqrt(T)

    def call(i: np.ndarray, sig: np.ndarray):
        d1 = (np.log(S[i] / K[i]) + (r[i] - q[i] + 0.5 * sig * sig) * T[i]) / (sig * sq[i])
        return S[i] * dq[i] * _ndtr(d1) - K[i] * dr[i] * _ndtr(d1 - sig * sq[i]), d1

    every = np.arange(len(c))
    ok = (c > call(every, np.full(len(c), SIG_LO))[0]) & (c < call(every, np.full(len(c), SIG_HI))[0])
    out = np.full(len(c), np.nan)
    i = every[ok]
    lo, hi = np.full(len(i), SIG_LO), np.full(len(i), SIG_HI)
    sig = np.clip(np.sqrt(2.0 * np.abs(np.log(S[i] / K[i]) + (r[i] - q[i]) * T[i]) / T[i]), 0.05, 2.0)
    for _ in range(max_iter):
        if not len(i):
            break
        p, d1 = call(i, sig)
        f = p - c[i]
        above = f > 0
        hi, lo = np.where(above, sig, hi), np.where(above, lo, sig)
        vega = S[i] * dq[i] * np.exp(-0.5 * d1 * d1) / SQRT_2PI * sq[i]
        with np.errstate(divide='ignore', invalid='ignore'):
            nxt = sig - f / vega
        nxt = np.where(np.isfinite(nxt) & (nxt > lo) & (nxt < hi), nxt, 0.5 * (lo + hi))
        done = (np.abs(nxt - sig) < tol) | (hi - lo < tol)
        out[i[done]] = nxt[done]
        keep = ~done
        i, sig, lo, hi = i[keep], nxt[keep], lo[keep], hi[keep]
    out[i] = sig  # max_iter reached: the last iterate (inside the bracket)
    return out


def price_arrays(close: np.ndarray, spot: np.ndarray, strike: np.ndarray, dte: np.ndarray | float, r: np.ndarray,
                 q: np.ndarray, is_call: np.ndarray):
    """(iv, delta, gamma, vega, theta) arrays for input rows (NaN where an input is missing or the model can't fit)."""
    n = len(close)
    out = [np.full(n, np.nan) for _ in range(5)]
    T = np.maximum(np.asarray(dte, float), 0.5) / 365.0
    ok = (np.isfinite(close) & np.isfinite(spot) & np.isfinite(strike) & np.isfinite(r) & np.isfinite(q)
          & (spot > 0) & (strike > 0))
    if ok.any():
        out[0][ok] = solve_iv(*(x[ok] for x in (close, is_call, spot, strike, T, r, q)))
        fit = np.isfinite(out[0])
        for o, v in zip(out[1:], greeks(*(x[fit] for x in (is_call, spot, strike, T, r, q)), out[0][fit])):
            o[fit] = v
    return out


def _num(a: Any):
    """A fetchnumpy column as float64 with NaN for NULL."""
    return np.ma.filled(np.ma.asarray(a).astype(float), np.nan)


GREEKS = ('iv', 'delta', 'gamma', 'vega', 'theta')


def price_input(db: duckdb.DuckDBPyConnection, sql: str, into: str):
    """CREATE TEMP TABLE `into` = input_sql rows plus iv and greeks. Only the numeric columns go through numpy (the
    strings stay in DuckDB), which keeps a 5M-row chunk's memory to a few hundred MB. Returns the row count."""
    db.execute(f'CREATE OR REPLACE TEMP TABLE gk_in AS SELECT (row_number() OVER () - 1)::BIGINT AS i, * FROM ({sql})')
    a = db.execute("SELECT close, spot, strike, dte, r, q, kind = 'C' AS is_call FROM temp.gk_in "
                   'ORDER BY i').fetchnumpy()
    res = price_arrays(*(_num(a[c]) for c in ('close', 'spot', 'strike', 'dte', 'r', 'q')),
                       np.ma.filled(np.ma.asarray(a['is_call']), False).astype(bool))
    del a
    frame = {'i': np.arange(len(res[0]), dtype=np.int64), **dict(zip(GREEKS, res))}
    nulled = ', '.join(f'CASE WHEN isnan(x.{c}) THEN NULL ELSE x.{c} END AS {c}' for c in GREEKS)
    db.register('gk_res', frame)
    try:
        db.execute(f'CREATE OR REPLACE TEMP TABLE {into} AS '
                   f'SELECT g.* EXCLUDE (i), {nulled} FROM temp.gk_in g JOIN gk_res x USING (i)')
    finally:
        db.unregister('gk_res')
    db.execute('DROP TABLE temp.gk_in')
    return len(res[0])


# ------------------------------------------------------------------------------------------------------ the build
def compute(db: duckdb.DuckDBPyConnection, sql: str, path: str | Path, built_at: datetime, level: int | None = None):
    """Price input_sql `sql` and write the table's columns to Parquet `path`. Returns the row count."""
    n = price_input(db, sql, 'gk_out')
    cols = ', '.join(c if c not in ('logic_version', 'built_at') else
                     (f'{LOGIC_VERSION[TABLE]} AS logic_version' if c == 'logic_version'
                      else f"TIMESTAMPTZ '{built_at.isoformat()}' AS built_at") for c in fields(TABLE))
    lvl = f', COMPRESSION_LEVEL {level}' if level else ''
    db.execute(f"COPY (SELECT {cols} FROM temp.gk_out ORDER BY ticker, trade_date, contract) TO '{path}' "
               f"(FORMAT parquet, COMPRESSION zstd{lvl})")
    db.execute('DROP TABLE temp.gk_out')
    return n


def plan_chunks(db: duckdb.DuckDBPyConnection):
    """ROOTS(root, bars, chunk): every option root in contract order, ~CHUNK_BARS bars per chunk."""
    db.execute(f"""CREATE OR REPLACE TABLE {ROOTS} AS
        WITH r AS (SELECT underlying AS root, count(*) AS bars FROM lake.silver.option_bars
                   WHERE underlying IS NOT NULL GROUP BY 1)
        SELECT root, bars, ((sum(bars) OVER (ORDER BY root ROWS UNBOUNDED PRECEDING) - bars) // {CHUNK_BARS})::INTEGER
               AS chunk FROM r""")
    return db.execute(f'SELECT chunk, min(root), max(root), sum(bars) FROM {ROOTS} '
                      'GROUP BY 1 ORDER BY 1').fetchall()


def chunk_where(lo: str, hi: str, k: int):
    return (f"o.contract >= '{lo}' AND o.contract < '{hi}:' "
            f'AND o.root IN (SELECT root FROM {ROOTS} WHERE chunk = {k})')


def build_spot(db: duckdb.DuckDBPyConnection, lo: date, hi: date):
    db.execute(f'CREATE OR REPLACE TABLE {SPOT} AS {spot_sql(lo, hi)}')


def _session_bounds(db: duckdb.DuckDBPyConnection):
    return db.execute(f"SELECT min(trade_date), max(trade_date) FROM {SOURCES['sessions']} "
                      f"WHERE trade_date >= DATE '{OPTIONS_START}' AND trade_date <= current_date").fetchall()[0]


def _write(db: duckdb.DuckDBPyConnection, gold: str, files: list[Path], where: str, *, rows: int, replaces: int, empty_ok: bool,
           log: Callable[..., None], dry_run: bool):
    """gold_build.replace's guard, then DELETE FROM gold<where> and one INSERT per staging file in ONE transaction
    (lake.transaction: rolled back on any error, commit conflicts rerun). One INSERT per chunk keeps each insert's
    SORTED BY sort to a chunk."""
    if not gold_build.replace(db, gold, '', where, rows=rows, replaces=replaces, empty_ok=empty_ok, what=TABLE,
                              log=log, dry_run=True):
        return False
    if dry_run or (rows == 0 and replaces == 0):
        return True
    cols = ', '.join(fields(TABLE))

    def body():
        db.execute(f'DELETE FROM {gold}{where}')
        for f in files:
            db.execute(f"INSERT INTO {gold} ({cols}) SELECT {cols} FROM read_parquet('{f}')")
    transaction(db, body, attempts=8, wait=1.0, log=log)
    return True


def _full(db: duckdb.DuckDBPyConnection, gold: str, n_old: int, stage: Path, built_at: datetime, log: Callable[..., None], dry_run: bool):
    t0 = time.time()
    chunks = plan_chunks(db)
    lo, hi = _session_bounds(db)
    build_spot(db, lo, hi)
    nspot = db.execute(f'SELECT count(*) FROM {SPOT}').fetchall()[0][0]
    log(f'  {len(chunks)} chunks of ~{CHUNK_BARS:,} bars; {nspot:,} spot rows ({time.time() - t0:.0f}s)')
    files = {k: stage / f'chunk_{k:04d}.parquet' for k, *_ in chunks}  # chunk ids can skip (a root over CHUNK_BARS)
    lock, total = threading.Lock(), [0, 0]  # chunks done, rows so far (chunks finish out of order on workers > 1)

    def work(cur: duckdb.DuckDBPyConnection, chunk: tuple[int, str, str, int]):
        k, rlo, rhi, bars = chunk
        t = time.time()
        n = compute(cur, input_sql(chunk_where(rlo, rhi, k)), files[k], built_at)
        with lock:
            total[0] += 1
            total[1] += n
            log(f'  chunk {k + 1}/{len(chunks)} {rlo}..{rhi}: {n:,} rows, {total[1]:,} so far, {total[0]} chunks '
                f'done ({time.time() - t:.0f}s, {time.time() - t0:.0f}s total)')
        return n
    rows = sum(gold_build.run_chunks(work, chunks, db=db, log=log))
    nt = db.execute(f"SELECT count(DISTINCT ticker) FROM read_parquet('{stage}/chunk_*.parquet')").fetchall()[0][0]
    log(f'  built {rows:,} rows, {nt:,} tickers; replaces {n_old:,} ({time.time() - t0:.0f}s)')
    if rows < MIN_FULL_ROWS or nt < MIN_FULL_TICKERS:
        log(f'  REFUSED: a full build under {MIN_FULL_ROWS:,} rows or {MIN_FULL_TICKERS:,} tickers looks partial; '
            f'{TABLE} left as it was')
        return {'mode': 'full', 'rows': rows, 'refused': True}
    ok = _write(db, gold, list(files.values()), '', rows=rows, replaces=n_old, empty_ok=False, log=log,
                dry_run=dry_run)
    return {'mode': 'full', 'rows': rows, **({} if ok else {'refused': True})}


def _incremental(db: duckdb.DuckDBPyConnection, gold: str, wm: datetime, stage: Path, built_at: datetime, log: Callable[..., None], dry_run: bool):
    t0 = time.time()
    db.execute(f"""CREATE OR REPLACE TABLE {KEYS} AS
        SELECT DISTINCT o.contract, s.trade_date
        FROM (SELECT contract, trade_date FROM {SOURCES['bars_keys']}
              WHERE retrieved_at > TIMESTAMPTZ '{wm}' - INTERVAL '{OVERLAP}') o
        ASOF JOIN {SOURCES['sessions']} s ON o.trade_date <= s.trade_date""")
    redo = db.execute(f"SELECT min(trade_date) FROM (SELECT trade_date FROM {SOURCES['sessions']} WHERE "
                      f'trade_date <= current_date ORDER BY trade_date DESC LIMIT {REDO_SESSIONS})').fetchall()[0][0]
    klo, khi = db.execute(f'SELECT min(trade_date), max(trade_date) FROM {KEYS}').fetchall()[0]
    # Sessions priced on a carried-forward curve whose own (or a nearer) curve has arrived since: every row redone.
    # Dates are Treasury yield_dates (rates_daily carries a curve over bond-market holidays under the session's
    # trade_date): a carried row for a session the curve already covered must not look new.
    since = date.today() - timedelta(days=LATE_RATE_DAYS)
    late = gold_build.stale_asof_keys(db, gold, 'trade_date', 'r_asof',
                                      f"SELECT DISTINCT yield_date FROM {SOURCES['rates']}", since=since)
    if late:
        log(f'  {len(late)} sessions {late[0]} .. {late[-1]} re-derived whole: a rates_daily curve newer than their '
            f'r_asof has arrived (sessions since {since})')
    lo = min(d for d in (klo, redo, *late[:1]) if d is not None)
    hi = max(d for d in (khi, redo, *late[-1:]) if d is not None)
    build_spot(db, lo, hi)
    db.execute(f"""INSERT INTO {KEYS}
        SELECT g.contract, g.trade_date FROM {gold} g
        SEMI JOIN {SPOT} s ON s.ticker = g.ticker AND s.trade_date = g.trade_date
        WHERE g.trade_date >= DATE '{redo}' AND g.spot IS NULL
        EXCEPT SELECT contract, trade_date FROM {KEYS}""")
    if late:
        dates = ', '.join(f"DATE '{d}'" for d in late)
        db.execute(f"""INSERT INTO {KEYS}
            SELECT contract, trade_date FROM {gold} WHERE trade_date IN ({dates})
            EXCEPT SELECT contract, trade_date FROM {KEYS}""")
    keys, klo, khi = db.execute(f'SELECT count(*), min(trade_date), max(trade_date) FROM {KEYS}').fetchall()[0]
    log(f'  incremental: {keys:,} keys (bars arrived after {wm} - {OVERLAP}, spot now known, or a later rate curve) '
        f'{klo} .. {khi} ({time.time() - t0:.0f}s)')
    if not keys:
        return {'mode': 'incremental', 'rows': 0, 'keys': 0}
    # A backfill can bring many keys: CHUNK_BARS keys per computation, in contract order (a contract range each).
    db.execute(f'''CREATE OR REPLACE TABLE {KEYS} AS SELECT *, ((row_number() OVER (ORDER BY contract,
        trade_date) - 1) // {CHUNK_BARS})::INTEGER AS chunk FROM {KEYS}''')
    chunks = db.execute(f'SELECT chunk, min(contract), max(contract) FROM {KEYS} GROUP BY 1 ORDER BY 1').fetchall()
    files = {k: stage / f'incremental_{k:04d}.parquet' for k, *_ in chunks}

    def work(cur: duckdb.DuckDBPyConnection, chunk: tuple[int, str, str]):  # gk_kc is the cursor's own temp table: chunks on other cursors don't see it
        k, clo, chi = chunk
        cur.execute(f'CREATE OR REPLACE TEMP TABLE gk_kc AS SELECT contract, trade_date FROM {KEYS} '
                    f'WHERE chunk = {k}')
        lo_hi = cur.execute('SELECT min(trade_date), max(trade_date) FROM temp.gk_kc').fetchall()[0]
        where = (f"o.contract BETWEEN '{clo}' AND '{chi}' "
                 f"AND o.bar_date BETWEEN DATE '{lo_hi[0] - timedelta(days=7)}' AND DATE '{lo_hi[1]}'")  # DATE, not TIMESTAMP: keeps file pruning
        n = compute(cur, input_sql(where, keys='gk_kc'), files[k], built_at)
        cur.execute('DROP TABLE temp.gk_kc')
        return n
    rows = sum(gold_build.run_chunks(work, chunks, db=db, log=log))
    scope = (f" AS t WHERE t.trade_date BETWEEN DATE '{klo}' AND DATE '{khi}' AND EXISTS "
             f'(SELECT 1 FROM {KEYS} k WHERE k.contract = t.contract AND k.trade_date = t.trade_date)')
    old = db.execute(f'SELECT count(*) FROM {gold}{scope}').fetchall()[0][0]
    log(f'  computed {rows:,} rows; replaces {old:,} ({time.time() - t0:.0f}s)')
    ok = _write(db, gold, list(files.values()), scope, rows=rows, replaces=old, empty_ok=True, log=log,
                dry_run=dry_run)
    return {'mode': 'incremental', 'rows': rows, 'keys': keys, **({} if ok else {'refused': True})}


def build_table(db: duckdb.DuckDBPyConnection, table: str = TABLE, gold: str | None = None, full: bool = False, log: Callable[..., None] = print,
                dry_run: bool = False):
    """Bring option_greeks_daily up to date (module docstring). dry_run: compute and guard, write nothing."""
    gold = gold or f'lake.{table}'
    t0 = time.time()
    reason, n_old, wm = gold_build.needs_full(db, gold, LOGIC_VERSION[table], 'built_at')
    reason = '--full' if full else reason
    log(f'{table}: ' + (f'full rebuild ({reason})' if reason else f'incremental from watermark {wm}'))
    if not dry_run:
        gold_build.add_missing_columns(db, gold, table, log=log)  # r_asof (LOGIC_VERSION 2) on the existing table
    built_at = datetime.now(timezone.utc)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=f'{os.getpid()}_', dir=STAGE_DIR))
    try:
        out = (_full(db, gold, n_old, stage, built_at, log, dry_run) if reason
               else _incremental(db, gold, wm, stage, built_at, log, dry_run))
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        for t in (SPOT, ROOTS, KEYS):
            db.execute(f'DROP TABLE IF EXISTS {t}')
    out['seconds'] = time.time() - t0
    return out


BUILDERS = {TABLE: partial(build_table, table=TABLE)}


def build_all(db: duckdb.DuckDBPyConnection, **kw: Any):
    """gold_build.build_all over BUILDERS (full, tables, log, dry_run, gold_schema). Returns {table: result}."""
    return gold_build.build_all(BUILDERS, db, **kw)


# ------------------------------------------------------------------------------------------- read-only proof CLI
# ATM IV per (ticker, session, expiry) the way iv_daily picks its strike (nearest spot, both kinds, within 10%; SPX
# from SPX + SPXW only), then total-variance interpolation to 30 days, against iv_daily.iv30.
CHECK_ATM_SQL = """
WITH b AS (SELECT * FROM temp.gk_rows WHERE root <> 'SPXO' AND dte BETWEEN 7 AND 90),
pairs AS (
  SELECT ticker, trade_date, root, expiration, strike, any_value(spot) AS spot, any_value(dte) AS dte,
         max(iv) FILTER (WHERE kind = 'C') AS c, max(iv) FILTER (WHERE kind = 'P') AS p
  FROM b GROUP BY ALL HAVING c IS NOT NULL AND p IS NOT NULL),
atm AS (
  SELECT *, (c + p) / 2 AS sigma FROM pairs WHERE abs(strike / spot - 1) <= 0.1
  QUALIFY row_number() OVER (PARTITION BY ticker, trade_date, expiration
                             ORDER BY abs(strike - spot), root, strike) = 1),
g AS (
  SELECT ticker, trade_date,
    max(dte) FILTER (WHERE dte <= 30) AS lo_dte, arg_max(sigma, dte) FILTER (WHERE dte <= 30) AS lo_iv,
    min(dte) FILTER (WHERE dte >= 30) AS hi_dte, arg_min(sigma, dte) FILTER (WHERE dte >= 30) AS hi_iv
  FROM atm GROUP BY 1, 2),
m AS (
  SELECT ticker, trade_date,
    CASE WHEN lo_dte IS NOT NULL AND hi_dte IS NOT NULL AND hi_dte > lo_dte
         THEN sqrt((lo_iv ^ 2 * lo_dte
                    + (hi_iv ^ 2 * hi_dte - lo_iv ^ 2 * lo_dte) * (30 - lo_dte) / (hi_dte - lo_dte)) / 30)
         ELSE coalesce(lo_iv, hi_iv) END AS iv30
  FROM g)
SELECT m.ticker, count(*) AS sessions, count(x.iv30) AS matched,
       count(*) FILTER (WHERE abs(m.iv30 - x.iv30) <= 0.02) AS within_2pts,
       round(median(abs(m.iv30 - x.iv30)), 4) AS median_abs_diff, round(max(abs(m.iv30 - x.iv30)), 4) AS max_abs_diff
FROM m LEFT JOIN lake.iv_daily x USING (ticker, trade_date) GROUP BY 1 ORDER BY 1"""

CHECK_PARITY_SQL = """
WITH p AS (
  SELECT ticker, trade_date, root, expiration, strike, any_value(dte) AS dte, any_value(q) AS q,
         any_value(spot) AS spot,
         max(delta) FILTER (WHERE kind = 'C') AS dc, max(delta) FILTER (WHERE kind = 'P') AS dp
  FROM temp.gk_rows GROUP BY ALL HAVING dc IS NOT NULL AND dp IS NOT NULL)
SELECT ticker, count(*) AS pairs,
       round(median(abs(dc - dp - exp(-q * greatest(dte, 0.5) / 365))), 4) AS median_abs_err,
       round(median(abs(dc - dp - exp(-q * greatest(dte, 0.5) / 365))) FILTER (WHERE abs(strike / spot - 1) <= 0.05), 4)
         AS median_abs_err_atm5pct,
       round(quantile_cont(abs(dc - dp - exp(-q * greatest(dte, 0.5) / 365)), 0.9), 4) AS p90_abs_err
FROM p GROUP BY 1 ORDER BY 1"""

CHECK_NULL_SQL = """
SELECT ticker, count(*) AS rows, round(avg((iv IS NULL)::INTEGER), 4) AS iv_null_rate,
       round(avg((iv IS NULL)::INTEGER) FILTER (WHERE kind = 'C'), 4) AS null_calls,
       round(avg((iv IS NULL)::INTEGER) FILTER (WHERE kind = 'P'), 4) AS null_puts,
       round(avg((iv IS NULL)::INTEGER) FILTER (WHERE abs(strike / spot - 1) <= 0.1), 4) AS null_within_10pct,
       round(avg((spot IS NULL)::INTEGER), 4) AS no_spot, round(avg(q), 4) AS avg_q, round(avg(r), 4) AS avg_r
FROM temp.gk_rows GROUP BY 1 ORDER BY 1"""


def _print(db: duckdb.DuckDBPyConnection, sql: str):
    cur = db.execute(sql)
    print('\t'.join(d[0] for d in cur.description))
    for row in cur.fetchall():
        print('\t'.join(str(v) for v in row))


def _main():
    import argparse
    import resource

    from stock_lake.ingest import collectors  # noqa: F401  (loads .env -> shared lake)
    from stock_lake.core.lake import Lake

    p = argparse.ArgumentParser(description='Read-only checks of option_greeks_daily (writes nothing to the lake).')
    p.add_argument('--check', action='store_true', help='compute --tickers over --sessions; compare with iv_daily')
    p.add_argument('--tickers', default='SPY,AAPL,SPX')
    p.add_argument('--sessions', type=int, default=20)
    p.add_argument('--time-chunk', type=int, help='compute full-build chunk N and time it')
    p.add_argument('--out', help='--time-chunk: Parquet file to write the chunk to')
    a = p.parse_args()
    lk = Lake(collectors.ROOT / 'lake', read_only=True)  # never writable: this CLI only reads the lake
    db = lk.db
    t0 = time.time()
    if a.check:
        tickers = [t.strip().upper() for t in a.tickers.split(',')]
        last = db.execute("SELECT max(trade_date) FROM lake.silver.option_bars WHERE contract >= 'SPY0' "
                          "AND contract < 'SPY:'").fetchall()[0][0]
        lo = db.execute('SELECT min(trade_date) FROM (SELECT trade_date FROM lake.sessions WHERE trade_date <= ? '
                        'ORDER BY trade_date DESC LIMIT ?)', [last, a.sessions]).fetchall()[0][0]
        roots = sorted({r for t in tickers for r in ([t] + [k for k, v in
                        INDEX_ROOT_TICKER.items() if v == t])})
        rng = ' OR '.join(f"(o.contract >= '{r}0' AND o.contract < '{r}:')" for r in roots)
        build_spot(db, lo, last)
        where = (f"({rng}) AND o.ticker IN {sql_in(tickers)} AND o.bar_date >= DATE '{lo - timedelta(days=7)}' "
                 f"AND o.session_date BETWEEN DATE '{lo}' AND DATE '{last}'")
        n = price_input(db, input_sql(where), 'gk_rows')
        print(f'{n:,} rows, sessions {lo} .. {last} ({time.time() - t0:.1f}s)\n')
        print('(a) ATM IV interpolated to 30 days vs iv_daily.iv30')
        _print(db, CHECK_ATM_SQL)
        print('\n(b) call delta - put delta vs exp(-qT), same root / strike / expiry')
        _print(db, CHECK_PARITY_SQL)
        print('\n(c) IV NULL rate')
        _print(db, CHECK_NULL_SQL)
    if a.time_chunk is not None:
        t = time.time()
        chunks = plan_chunks(db)
        lo, hi = _session_bounds(db)
        build_spot(db, lo, hi)
        k, rlo, rhi, bars = chunks[a.time_chunk]
        t_setup = time.time() - t
        t = time.time()
        out = a.out or str(Path(tempfile.gettempdir()) / f'greeks_chunk_{k}.parquet')
        n = compute(db, input_sql(chunk_where(rlo, rhi, k)), out, datetime.now(timezone.utc), level=9)
        t_chunk = time.time() - t
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024
        nulls = db.execute(f"SELECT avg((iv IS NULL)::INTEGER) FROM read_parquet('{out}')").fetchall()[0][0]
        print(f'{len(chunks)} chunks; chunk {k} {rlo}..{rhi}: {bars:,} bars -> {n:,} rows; setup {t_setup:.1f}s '
              f'(roots + spot), chunk {t_chunk:.1f}s (sql + numpy + parquet); peak RSS {rss:.2f} GB; '
              f'{out}: {os.path.getsize(out) / 1e6:.1f} MB (zstd 9), iv null {nulls:.3f}')
    lk.close()


if __name__ == '__main__':
    _main()
