"""Incremental local cache for heavy Market history (backtest/cache/market/): a stopgap for panels whose gold table
is missing or does not match (volatility_corr_basket; breadth_daily moved to gold 2026-11-29; docs/DEBUGGING.md section 5b "Data
sources"), plus static() for history of a closed source that never grows (the OptionsDX SPX quotes, 2010-2023:
spx_quotes_skew, spx_quotes_putcall, spx_quotes_spread), and keyed() for a source that still grows, rebuilt when its
max date / row count changes (DoltHub SPY quotes, Alpaca options_eod snapshots: eod_<source>_skew / _spread). The backtester never writes the lake, so such a panel keeps its per-session result here: the full history
is computed once, later builds compute only the sessions after the cached max date (plus a few recent ones again,
for late-arriving bars) and append them.

    from optlab import market_cache

    def pct_above_sql(since: str | None) -> str:
        # `since` is None for a full build, else a SQL date literal such as DATE '2026-11-03': return only rows with
        # trade_date >= since (read whatever lookback the windows need, then filter the output).
        lo = '' if since is None else f'WHERE trade_date >= {since}'
        return f"SELECT trade_date, ... FROM (... window functions over lake.prices_adjusted ...) {lo}"

    df = market_cache.incremental('breadth_above_ma', pct_above_sql, version='1')
    # then aggregate the cached frame in DuckDB, e.g. data.q('SELECT ... FROM c', c=df)

Files: <name>.parquet (the rows, sorted by date) and <name>.json (version, max_date, rows, built_at, seconds).
The cache is rebuilt from scratch when the version key changes: `version` you pass plus a hash of the full-build
SQL text (sql_fn(None)), so editing the panel's SQL forces a rebuild without bumping anything by hand.
Writes are atomic (temp file, then rename) and one build per name runs at a time (a lock per name).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable

import pandas as pd

from optlab import data

ROOT = Path(__file__).resolve().parent.parent          # backtest/
CACHE_DIR = ROOT / 'cache' / 'market'

log = logging.getLogger('uvicorn.error')
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def _lock(name: str) -> threading.Lock:
    with _guard:
        return _locks.setdefault(name, threading.Lock())


def paths(name: str) -> tuple[Path, Path]:
    """(<name>.parquet, <name>.json) under CACHE_DIR."""
    return CACHE_DIR / f'{name}.parquet', CACHE_DIR / f'{name}.json'


def info(name: str) -> dict | None:
    """The cache's metadata (version, max_date, rows, built_at, seconds, mode), or None when absent."""
    _, mp = paths(name)
    try:
        return json.loads(mp.read_text())
    except (OSError, ValueError):
        return None


def _write(name: str, df: pd.DataFrame, meta: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    pq, mp = paths(name)
    tmp = pq.with_suffix(f'.parquet.{os.getpid()}.tmp')
    df.to_parquet(tmp, index=False)
    os.replace(tmp, pq)
    tmpm = mp.with_suffix(f'.json.{os.getpid()}.tmp')
    tmpm.write_text(json.dumps(meta, indent=1))
    os.replace(tmpm, mp)


def incremental(name: str, sql_fn: Callable[[str | None], str], version: str = '1', date_col: str = 'trade_date',
                redo_sessions: int = 3, q: Callable[..., pd.DataFrame] | None = None) -> pd.DataFrame:
    """The full per-session history for `name`, from the local cache plus whatever is new in the lake.

    sql_fn(None) must return the full history; sql_fn("DATE 'YYYY-MM-DD'") only rows with date_col >= that date.
    On a cache hit the newest `redo_sessions` cached dates are recomputed (a late bar can change a recent session)
    together with everything after them. Returns the rows sorted by date_col. Call it from a tab's build(); the
    tab's own memo (15 min) then keeps the frame in memory, so this runs at most once per memo period."""
    q = q or data.q
    key = f"{version}:{hashlib.sha1(sql_fn(None).encode()).hexdigest()[:12]}"
    pq, _ = paths(name)
    with _lock(name):
        t0 = time.time()
        meta = info(name)
        old = None
        if meta and meta.get('version') == key and pq.exists():
            try:
                old = pd.read_parquet(pq)
            except Exception as e:  # noqa: BLE001 - a corrupt cache file means a full rebuild
                log.warning('market cache %s unreadable (%s); rebuilding', name, e)
        if old is None or old.empty:
            df = q(sql_fn(None)).sort_values(date_col).reset_index(drop=True)
            mode = 'full'
        else:
            dates = pd.Series(pd.to_datetime(old[date_col]).unique()).sort_values()
            cut = dates.iloc[-min(redo_sessions, len(dates))] if redo_sessions > 0 else dates.iloc[-1] + pd.Timedelta(days=1)
            new = q(sql_fn(f"DATE '{cut:%Y-%m-%d}'"))
            keep = old[pd.to_datetime(old[date_col]) < cut]
            df = pd.concat([keep, new], ignore_index=True) if len(new) else keep
            df = df.sort_values(date_col).reset_index(drop=True)
            mode = f'incremental from {cut:%Y-%m-%d} (+{len(new)} rows)'
        mx = pd.to_datetime(df[date_col]).max() if len(df) else None
        _write(name, df, {'version': key, 'max_date': None if mx is None else f'{mx:%Y-%m-%d}', 'rows': len(df),
                          'built_at': pd.Timestamp.now(tz='UTC').isoformat(timespec='seconds'),
                          'seconds': round(time.time() - t0, 2), 'mode': mode})
        log.info('market cache %s: %s, %d rows, %.1fs', name, mode, len(df), time.time() - t0)
        return df


def static(name: str, fn: Callable[[], pd.DataFrame], version: str = '1') -> pd.DataFrame:
    """A frame computed once by fn() and kept until `version` changes (or clear(name)): for history of a closed
    source that never grows (lake.optionsdx_spx_quotes ends 2023-12). Bump `version` when fn's logic changes or the
    source is reloaded. An empty result is not cached (a partly loaded source is retried on the next build)."""
    pq, _ = paths(name)
    with _lock(name):
        meta = info(name)
        if meta and meta.get('version') == version and pq.exists():
            try:
                return pd.read_parquet(pq)
            except Exception as e:  # noqa: BLE001 - a corrupt cache file means a rebuild
                log.warning('market cache %s unreadable (%s); rebuilding', name, e)
        t0 = time.time()
        df = fn().reset_index(drop=True)
        if len(df):
            _write(name, df, {'version': version, 'max_date': None, 'rows': len(df), 'mode': 'static',
                              'built_at': pd.Timestamp.now(tz='UTC').isoformat(timespec='seconds'),
                              'seconds': round(time.time() - t0, 2)})
        log.info('market cache %s: static build, %d rows, %.1fs', name, len(df), time.time() - t0)
        return df


def keyed(name: str, key: str, fn: Callable[[], pd.DataFrame], version: str = '1') -> pd.DataFrame:
    """A frame recomputed only when `key` changes: for a source that still grows (lake.dolthub_option_quotes while it
    loads, lake.options_eod after each weekday snapshot). The caller passes a cheap key read from the source, e.g. its
    max date and row count, so new rows show on the next tab build (the tab memo is 15 min) without a restart.
    An empty result is cached too (until the key changes): a source with no rows yet costs one key query."""
    full = f'{version}:{key}'
    pq, _ = paths(name)
    with _lock(name):
        meta = info(name)
        if meta and meta.get('version') == full and pq.exists():
            try:
                return pd.read_parquet(pq)
            except Exception as e:  # noqa: BLE001 - a corrupt cache file means a rebuild
                log.warning('market cache %s unreadable (%s); rebuilding', name, e)
        t0 = time.time()
        df = fn().reset_index(drop=True)
        _write(name, df, {'version': full, 'max_date': key, 'rows': len(df), 'mode': 'keyed',
                          'built_at': pd.Timestamp.now(tz='UTC').isoformat(timespec='seconds'),
                          'seconds': round(time.time() - t0, 2)})
        log.info('market cache %s: keyed build (%s), %d rows, %.1fs', name, key, len(df), time.time() - t0)
        return df


def clear(name: str) -> None:
    """Delete one cache (the next incremental() call does a full build)."""
    for p in paths(name):
        p.unlink(missing_ok=True)
