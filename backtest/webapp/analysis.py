"""The assistant's analysis store: results/webapp/analysis.duckdb (contract: webapp/API.md, "AI assistant").

The API server is the only writer. Every access opens the file, does its work and closes it again, under one
process-wide lock, so the DuckDB CLI (render) can open the same file read-only between writes.

  - Tables: runs, daily, trades, rebalances, improve_sets, plus spy_prices (SPY total-return closes from the
    lake, the common yardstick for every run, whatever its own benchmark is), regime_daily (lake
    market_regime_daily) and macro_events (scheduled FOMC, CPI and NFP release dates), loaded at start and on refresh.
  - Views: run_summary, yearly_vs_bench, exit_mix, worst_trades, drawdown_episodes, split_halves, diagnostics,
    variant_compare, trade_regimes, regime_breakdown. Every metric (CAGR, excess vs SPY, drawdowns, Sharpe, the split-halves robustness) is
    computed here in SQL, never in Python or by the model.
  - render(sql): the DuckDB 2.0 CLI in agent mode turns a fixed query into compact Markdown, the only data the
    LLM calls ever see.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import duckdb
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                      # backtest/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RUNS_DIR = ROOT / 'results' / 'webapp'
DB_PATH = RUNS_DIR / 'analysis.duckdb'
CLI = ROOT / '.tools' / 'duckdb'
RUN_ID_RE = re.compile(r'^\d{8}-\d{6}-[0-9a-f]{4}$')
SET_ID_RE = re.compile(r'^s\d{8}-\d{6}-[0-9a-f]{4}$')
RENDER_INIT = '.startup_text none\n.maxrows 30\n.maxbytes 3000\n.maxcellwidth 80\n'
RENDER_TIMEOUT = 30
SPY_FROM = '2015-12-01'

log = logging.getLogger('uvicorn.error')
_lock = threading.RLock()
_ready = False
_spy_last: pd.Timestamp | None = None

# ------------------------------------------------------------------------------------------- schema

TABLES = """
CREATE TABLE IF NOT EXISTS runs (
    run_id VARCHAR PRIMARY KEY, kind VARCHAR, label VARCHAR, created_at VARCHAR, origin VARCHAR,
    ticker VARCHAR, structure VARCHAR, holdings VARCHAR, start_date DATE, end_date DATE, capital DOUBLE,
    benchmark VARCHAR, config VARCHAR, stats VARCHAR);
CREATE TABLE IF NOT EXISTS daily (
    run_id VARCHAR, date DATE, equity DOUBLE, benchmark DOUBLE, drawdown DOUBLE, bench_drawdown DOUBLE,
    bp_util DOUBLE, stock_value DOUBLE, options_value DOUBLE, cash DOUBLE, loan DOUBLE, gross_leverage DOUBLE);
CREATE TABLE IF NOT EXISTS trades (
    run_id VARCHAR, trade_id INTEGER, entry_date DATE, exit_date DATE, expiration DATE, legs VARCHAR,
    contracts VARCHAR, qty INTEGER, dte INTEGER, entry_S DOUBLE, exit_S DOUBLE, delta DOUBLE, iv DOUBLE,
    entry_premium DOUBLE, exit_cost DOUBLE, pnl DOUBLE, pnl_pct_premium DOUBLE, return_on_margin DOUBLE,
    fees DOUBLE, margin_at_entry DOUBLE, days_held INTEGER, exit_reason VARCHAR, stale_exit_price BOOLEAN);
CREATE TABLE IF NOT EXISTS rebalances (
    run_id VARCHAR, date DATE, symbol VARCHAR, shares_delta DOUBLE, price DOUBLE, value DOUBLE, cost DOUBLE,
    reason VARCHAR);
CREATE TABLE IF NOT EXISTS improve_sets (
    set_id VARCHAR, seq INTEGER, baseline_run_id VARCHAR, variant_run_id VARCHAR, title VARCHAR,
    source VARCHAR, changes VARCHAR, created_at VARCHAR);
CREATE TABLE IF NOT EXISTS spy_prices (date DATE PRIMARY KEY, close_tr DOUBLE);
CREATE TABLE IF NOT EXISTS regime_daily (
    date DATE PRIMARY KEY, vix DOUBLE, vix3m DOUBLE, vix9d DOUBLE, vvix DOUBLE, skew DOUBLE, spx DOUBLE, ndx DOUBLE,
    rut DOUBLE, vix_term DOUBLE, vix_contango BOOLEAN, vix_pct_252 DOUBLE, spx_ret DOUBLE, spx_rv20 DOUBLE,
    spx_rv60 DOUBLE, spx_sma200 DOUBLE, spx_vs_sma200 DOUBLE, spx_drawdown DOUBLE, vrp20 DOUBLE);
CREATE TABLE IF NOT EXISTS macro_events (date DATE, kind VARCHAR);
"""

# Rounded to 4 decimals for fractions, 2 for dollars and ratios: the same numbers feed the UI and the CLI render.
VIEWS = """
CREATE OR REPLACE VIEW daily_spy AS
SELECT d.*, s.close_tr AS spy
FROM daily d ASOF LEFT JOIN spy_prices s ON d.date >= s.date;

CREATE OR REPLACE VIEW run_metrics AS
WITH d AS (
    SELECT run_id, date, equity, drawdown, bp_util, gross_leverage, spy,
           equity / lag(equity) OVER w - 1 AS ret,
           spy / max(spy) OVER (PARTITION BY run_id ORDER BY date ROWS UNBOUNDED PRECEDING) - 1 AS spy_dd
    FROM daily_spy WINDOW w AS (PARTITION BY run_id ORDER BY date)),
a AS (
    SELECT run_id, min(date) AS first_date, max(date) AS last_date, count(*) AS sessions,
           arg_max(equity, date) AS final_equity, arg_min(spy, date) AS spy_first, arg_max(spy, date) AS spy_last,
           min(drawdown) AS max_dd, min(spy_dd) AS spy_max_dd, avg(ret) AS mean_ret, stddev_samp(ret) AS sd_ret,
           avg(bp_util) AS avg_bp_util, max(bp_util) AS max_bp_util, max(gross_leverage) AS max_gross_leverage
    FROM d GROUP BY run_id),
t AS (
    SELECT run_id, count(*) AS trades, avg((pnl > 0)::INT) AS win_rate, sum(pnl) AS trade_pnl
    FROM trades GROUP BY run_id),
b AS (
    SELECT a.*, r.kind, r.label, r.ticker, r.structure, r.holdings, r.capital, r.origin,
           greatest(date_diff('day', first_date, last_date), 1) AS days
    FROM a JOIN runs r USING (run_id))
SELECT b.*, coalesce(t.trades, 0) AS trades, t.win_rate, t.trade_pnl,
       final_equity / capital - 1 AS total_return,
       pow(final_equity / capital, 365.25 / days) - 1 AS cagr,
       spy_last / spy_first - 1 AS spy_total_return,
       pow(spy_last / spy_first, 365.25 / days) - 1 AS spy_cagr,
       CASE WHEN sd_ret > 0 THEN mean_ret / sd_ret * sqrt(252) END AS sharpe,
       sd_ret * sqrt(252) AS volatility
FROM b LEFT JOIN t USING (run_id);

CREATE OR REPLACE VIEW run_summary AS
SELECT run_id, kind, label, ticker, structure, holdings, first_date AS start, last_date AS "end",
       round(final_equity, 2) AS final_equity, round(total_return, 4) AS total_return, round(cagr, 4) AS cagr,
       round(spy_total_return, 4) AS spy_total_return, round(spy_cagr, 4) AS spy_cagr,
       round(cagr - spy_cagr, 4) AS excess_cagr, round(max_dd, 4) AS max_dd, round(spy_max_dd, 4) AS spy_max_dd,
       round(sharpe, 2) AS sharpe, round(volatility, 4) AS volatility, trades, round(win_rate, 4) AS win_rate,
       round(avg_bp_util, 4) AS avg_bp_util, round(max_gross_leverage, 2) AS max_gross_leverage,
       total_return > spy_total_return AS beats_spy, origin
FROM run_metrics;

CREATE OR REPLACE VIEW yearly_vs_bench AS
WITH y AS (
    SELECT run_id, year(date) AS year, arg_max(equity, date) AS eq_end, arg_max(spy, date) AS spy_end
    FROM daily_spy GROUP BY ALL),
z AS (
    SELECT y.*, coalesce(lag(eq_end) OVER w, m.capital) AS eq_start, coalesce(lag(spy_end) OVER w, m.spy_first) AS spy_start
    FROM y JOIN run_metrics m USING (run_id) WINDOW w AS (PARTITION BY run_id ORDER BY year))
SELECT run_id, year, round(eq_end / eq_start - 1, 4) AS ret, round(spy_end / spy_start - 1, 4) AS spy_ret,
       round(eq_end / eq_start - spy_end / spy_start, 4) AS excess
FROM z;

CREATE OR REPLACE VIEW exit_mix AS
SELECT run_id, exit_reason, count(*) AS trades,
       round(count(*) / sum(count(*)) OVER (PARTITION BY run_id), 4) AS share,
       round(sum(pnl), 2) AS pnl, round(avg(pnl), 2) AS avg_pnl, round(avg((pnl > 0)::INT), 4) AS win_rate
FROM trades GROUP BY run_id, exit_reason;

CREATE OR REPLACE VIEW worst_trades AS
SELECT run_id, row_number() OVER (PARTITION BY run_id ORDER BY pnl, trade_id) AS rank, trade_id, entry_date,
       exit_date, legs, qty, round(pnl, 2) AS pnl, exit_reason, round(exit_S / entry_S - 1, 4) AS spot_move,
       round(iv, 4) AS iv
FROM trades WHERE pnl < 0
QUALIFY rank <= 5;

CREATE OR REPLACE VIEW drawdown_episodes AS
WITH d AS (
    SELECT run_id, date, equity,
           max(equity) OVER (PARTITION BY run_id ORDER BY date ROWS UNBOUNDED PRECEDING) AS peak
    FROM daily),
e AS (
    SELECT *, sum((equity >= peak)::INT) OVER (PARTITION BY run_id ORDER BY date ROWS UNBOUNDED PRECEDING) AS ep
    FROM d),
g AS (
    SELECT run_id, ep, min(date) AS peak_date, arg_min(date, equity / peak) AS trough_date,
           min(equity / peak - 1) AS depth, max(date) AS last_date
    FROM e GROUP BY run_id, ep),
h AS (
    SELECT g.*, lead(peak_date) OVER (PARTITION BY run_id ORDER BY ep) AS recovery_date FROM g)
SELECT run_id, row_number() OVER (PARTITION BY run_id ORDER BY depth, peak_date) AS rank, peak_date, trough_date,
       recovery_date, round(depth, 4) AS depth, date_diff('day', peak_date, trough_date) AS days_to_trough,
       date_diff('day', peak_date, coalesce(recovery_date, last_date)) AS days_underwater
FROM h WHERE depth < 0
QUALIFY rank <= 5;

CREATE OR REPLACE VIEW split_halves AS
WITH m AS (
    SELECT run_id, capital, first_date, last_date, final_equity, spy_first, spy_last,
           first_date + (date_diff('day', first_date, last_date) // 2)::INT AS mid
    FROM run_metrics),
k AS (
    SELECT m.*, max(d.date) AS mid_date, arg_max(d.equity, d.date) AS eq_mid, arg_max(d.spy, d.date) AS spy_mid
    FROM m JOIN daily_spy d ON d.run_id = m.run_id AND d.date <= m.mid
    GROUP BY ALL),
p AS (
    SELECT run_id, 1 AS half, first_date AS "from", mid_date AS "to", capital AS v0, eq_mid AS v1,
           spy_first AS s0, spy_mid AS s1 FROM k
    UNION ALL
    SELECT run_id, 2, mid_date, last_date, eq_mid, final_equity, spy_mid, spy_last FROM k),
w AS (
    SELECT p.run_id, p.half, d.equity / max(d.equity) OVER (PARTITION BY p.run_id, p.half ORDER BY d.date
                                                            ROWS UNBOUNDED PRECEDING) - 1 AS dd
    FROM p JOIN daily d ON d.run_id = p.run_id AND d.date BETWEEN p."from" AND p."to"),
dd AS (SELECT run_id, half, min(dd) AS max_dd FROM w GROUP BY run_id, half)
SELECT p.run_id, p.half, p."from", p."to", round(v1 / v0 - 1, 4) AS ret, round(s1 / s0 - 1, 4) AS spy_ret,
       round(v1 / v0 - s1 / s0, 4) AS excess, round(dd.max_dd, 4) AS max_dd, v1 / v0 > s1 / s0 AS beats_spy
FROM p LEFT JOIN dd USING (run_id, half);

CREATE OR REPLACE VIEW diagnostics AS
WITH yw AS (SELECT run_id, arg_min(year, excess) AS worst_year, min(excess) AS worst_year_excess
            FROM yearly_vs_bench GROUP BY run_id),
xw AS (SELECT run_id, arg_min(exit_reason, pnl) AS worst_exit, min(pnl) AS worst_exit_pnl
       FROM exit_mix WHERE pnl < 0 GROUP BY run_id),
tw AS (SELECT run_id, any_value(pnl) FILTER (rank = 1) AS worst_trade, any_value(exit_date) FILTER (rank = 1)
                      AS worst_trade_date, any_value(spot_move) FILTER (rank = 1) AS worst_trade_spot_move,
              round(sum(pnl) FILTER (rank <= 3), 2) AS worst3_pnl
       FROM worst_trades GROUP BY run_id),
dw AS (SELECT run_id, max(days_underwater) AS longest_underwater_days FROM drawdown_episodes GROUP BY run_id),
hw AS (SELECT run_id, any_value(excess) FILTER (half = 1) AS h1_excess, any_value(excess) FILTER (half = 2) AS h2_excess
       FROM split_halves GROUP BY run_id)
SELECT s.run_id, s.cagr, s.spy_cagr, s.excess_cagr, s.max_dd, s.spy_max_dd, s.sharpe, s.trades, s.win_rate,
       s.avg_bp_util, s.max_gross_leverage, yw.worst_year, yw.worst_year_excess, xw.worst_exit, xw.worst_exit_pnl,
       tw.worst_trade, tw.worst_trade_date, tw.worst_trade_spot_move, tw.worst3_pnl, dw.longest_underwater_days,
       hw.h1_excess, hw.h2_excess
FROM run_summary s LEFT JOIN yw USING (run_id) LEFT JOIN xw USING (run_id) LEFT JOIN tw USING (run_id)
LEFT JOIN dw USING (run_id) LEFT JOIN hw USING (run_id);

CREATE OR REPLACE VIEW trade_regimes AS
SELECT t.run_id, t.trade_id, t.entry_date, t.exit_date, t.pnl, g.vix, g.vix3m, g.vix_pct_252,
       CASE WHEN g.vix IS NULL THEN 'n/a' WHEN g.vix < 15 THEN '<15' WHEN g.vix < 20 THEN '15-20'
            WHEN g.vix < 30 THEN '20-30' ELSE '≥30' END AS vix_bucket,
       CASE WHEN g.vix IS NULL OR g.vix3m IS NULL THEN 'n/a' WHEN g.vix < g.vix3m THEN 'contango'
            ELSE 'backwardation' END AS term,
       (SELECT string_agg(DISTINCT e.kind, '/' ORDER BY e.kind) FROM macro_events e
        WHERE e.date > t.entry_date AND e.date <= coalesce(t.exit_date, t.expiration)) AS events_inside
FROM trades t LEFT JOIN regime_daily g ON g.date = t.entry_date;

CREATE OR REPLACE VIEW regime_breakdown AS
WITH x AS (
    SELECT run_id, 'vix' AS dimension, vix_bucket AS bucket,
           CASE vix_bucket WHEN '<15' THEN 1 WHEN '15-20' THEN 2 WHEN '20-30' THEN 3 WHEN '≥30' THEN 4 ELSE 5 END AS ord,
           pnl FROM trade_regimes
    UNION ALL
    SELECT run_id, 'term', term, CASE term WHEN 'contango' THEN 1 WHEN 'backwardation' THEN 2 ELSE 3 END, pnl
    FROM trade_regimes
    UNION ALL
    SELECT run_id, 'event', CASE WHEN events_inside IS NULL THEN 'no event' ELSE 'event inside' END,
           CASE WHEN events_inside IS NULL THEN 2 ELSE 1 END, pnl FROM trade_regimes)
SELECT run_id, dimension, bucket, ord, count(*) AS trades, round(avg((pnl > 0)::INT), 4) AS win_rate,
       sum(pnl) AS pnl, round(avg(pnl), 2) AS avg_pnl,
       round(sum(pnl) / nullif(sum(sum(pnl)) OVER (PARTITION BY run_id, dimension), 0), 4) AS pnl_share
FROM x GROUP BY run_id, dimension, bucket, ord;

CREATE OR REPLACE VIEW variant_compare AS
SELECT i.set_id,
       row_number() OVER (PARTITION BY i.set_id ORDER BY s.excess_cagr DESC NULLS LAST, s.sharpe DESC NULLS LAST,
                          s.max_dd DESC NULLS LAST, i.seq) AS rank,
       i.title, i.source, i.variant_run_id AS run_id, s.cagr, s.spy_cagr, s.excess_cagr, s.sharpe, s.max_dd,
       s.trades, h1.excess AS h1_excess, h2.excess AS h2_excess,
       coalesce(h1.beats_spy AND h2.beats_spy, false) AS robust, coalesce(s.beats_spy, false) AS beats_spy,
       s.final_equity, i.changes, i.seq
FROM improve_sets i
JOIN run_summary s ON s.run_id = i.variant_run_id
LEFT JOIN split_halves h1 ON h1.run_id = i.variant_run_id AND h1.half = 1
LEFT JOIN split_halves h2 ON h2.run_id = i.variant_run_id AND h2.half = 2;
"""


def _connect(read_only: bool = False) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(DB_PATH), read_only=read_only)


def ensure_ready(backfill: bool = True) -> None:
    """Create the file, tables and views, load SPY prices and index saved runs that are not in the store yet."""
    global _ready
    with _lock:
        if _ready:
            return
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        con = _connect()
        try:
            con.execute(TABLES)
            con.execute(VIEWS)
        finally:
            con.close()
        _ready = True
    try:
        refresh_regime(only_if_empty=True)
    except Exception as e:  # noqa: BLE001 - the regime tables are an extra; runs still index without them
        log.warning('analysis store: could not load the market regime: %s', e)
    if backfill:
        n = backfill_runs()
        if n:
            log.info('analysis store: indexed %d saved run(s)', n)


def _refresh_spy(upto: pd.Timestamp | None = None) -> None:
    """(Re)load SPY close_tr from the lake when the store has none or a run ends after the newest one."""
    global _spy_last
    if _spy_last is not None and (upto is None or upto <= _spy_last):
        return
    with _lock:
        con = _connect()
        try:
            last = con.execute('SELECT max(date) FROM spy_prices').fetchone()[0]
            if last is not None and (upto is None or pd.Timestamp(upto) <= pd.Timestamp(last)):
                _spy_last = pd.Timestamp(last)
                return
        finally:
            con.close()
    from optlab import data                     # read-only lake query (memoized in data)
    P = data.equity_prices(['SPY'], SPY_FROM)
    s = P['close_tr']['SPY'].dropna()
    df = pd.DataFrame({'date': s.index.date, 'close_tr': s.to_numpy()})
    with _lock:
        con = _connect()
        try:
            con.register('spy_df', df)
            con.execute('BEGIN')
            con.execute('DELETE FROM spy_prices')
            con.execute('INSERT INTO spy_prices SELECT date, close_tr FROM spy_df')
            con.execute('COMMIT')
        finally:
            con.close()
        _spy_last = pd.Timestamp(s.index.max())


def refresh_regime(only_if_empty: bool = False) -> int:
    """(Re)load lake.market_regime_daily (~6.7k rows) into regime_daily and the FOMC (scheduled) / CPI / NFP
    release dates into macro_events. Returns the regime rows loaded (0 when skipped)."""
    if only_if_empty:
        with _lock:
            con = _connect()
            try:
                if con.execute('SELECT count(*) FROM regime_daily').fetchone()[0] > 0:
                    return 0
            finally:
                con.close()
    from optlab import data                     # read-only lake queries (memoized in data)
    rg = data.regime().reset_index().rename(columns={'trade_date': 'date'})
    rg['date'] = rg.date.dt.date
    ev = pd.DataFrame([(pd.Timestamp(d).date(), k) for k, ds in data.event_dates().items() for d in ds],
                      columns=['date', 'kind'])
    cols = ', '.join(['date', *data.REGIME_COLS])
    with _lock:
        con = _connect()
        try:
            con.register('rg_df', rg)
            con.register('ev_df', ev)
            con.execute('BEGIN')
            con.execute('DELETE FROM regime_daily')
            con.execute(f'INSERT INTO regime_daily ({cols}) SELECT {cols} FROM rg_df')
            con.execute('DELETE FROM macro_events')
            con.execute('INSERT INTO macro_events SELECT date, kind FROM ev_df')
            con.execute('COMMIT')
        finally:
            con.close()
    log.info('analysis store: loaded %d regime rows and %d macro events', len(rg), len(ev))
    return len(rg)


def regimes(run_id: str) -> dict:
    """regime_breakdown rows for one run, grouped by dimension, with the run's trade total to reconcile against."""
    rows = query('SELECT dimension, bucket, trades, win_rate, pnl, avg_pnl, pnl_share FROM regime_breakdown '
                 'WHERE run_id = ? ORDER BY CASE dimension WHEN \'vix\' THEN 1 WHEN \'term\' THEN 2 ELSE 3 END, ord',
                 [run_id])
    tot = query('SELECT count(*) AS trades, coalesce(sum(pnl), 0) AS pnl, avg((pnl > 0)::INT) AS win_rate '
                'FROM trades WHERE run_id = ?', [run_id])[0]
    through = query('SELECT max(date) AS d FROM regime_daily')[0]['d']
    out = {'run_id': run_id, 'total': tot, 'regime_through': through, 'dimensions': {}}
    for r in rows:
        out['dimensions'].setdefault(r.pop('dimension'), []).append(r)
    return out


# ------------------------------------------------------------------------------------------- writes

DAILY_COLS = ['equity', 'benchmark', 'drawdown', 'bench_drawdown', 'bp_util', 'stock_value', 'options_value', 'cash',
              'loan', 'gross_leverage']
TRADE_COLS = ['trade_id', 'entry_date', 'exit_date', 'expiration', 'legs', 'contracts', 'qty', 'dte', 'entry_S',
              'exit_S', 'delta', 'iv', 'entry_premium', 'exit_cost', 'pnl', 'pnl_pct_premium', 'return_on_margin',
              'fees', 'margin_at_entry', 'days_held', 'exit_reason', 'stale_exit_price']
REB_COLS = ['date', 'symbol', 'shares_delta', 'price', 'value', 'cost', 'reason']


def _run_row(run: dict) -> dict:
    c = run.get('config') or {}
    if run.get('kind') == 'portfolio':
        pc, oc = c.get('portfolio') or {}, c.get('options') or {}
        from optlab.portfolio import holdings_label
        return dict(kind='portfolio', ticker=oc.get('ticker'), structure=oc.get('structure'),
                    holdings=holdings_label(pc.get('holdings')), start_date=pc.get('start'), end_date=pc.get('end'),
                    capital=pc.get('capital'), benchmark=pc.get('benchmark') or 'SPY')
    return dict(kind='options', ticker=c.get('ticker'), structure=c.get('structure'), holdings=None,
                start_date=c.get('start'), end_date=c.get('end'), capital=c.get('capital'), benchmark=c.get('ticker'))


def index_run(run: dict) -> None:
    """Write one saved run (the API's Run JSON) into runs/daily/trades/rebalances, replacing any older copy."""
    ensure_ready(backfill=False)
    rid = run['id']
    ser = run.get('series') or {}
    dates = pd.to_datetime(pd.Series(ser.get('date') or [], dtype=object))
    if len(dates):
        _refresh_spy(dates.max())
    n = len(dates)
    daily = pd.DataFrame({'run_id': rid, 'date': dates.dt.date})
    for col in DAILY_COLS:
        v = ser.get(col)
        daily[col] = pd.to_numeric(pd.Series(v if v is not None and len(v) == n else [None] * n, dtype=object),
                                   errors='coerce').astype(float)
    tr = pd.DataFrame(run.get('trades') or []).rename(columns={'id': 'trade_id'})
    tr = tr.reindex(columns=TRADE_COLS)
    for col in ('entry_date', 'exit_date', 'expiration'):
        tr[col] = pd.to_datetime(tr[col], errors='coerce').dt.date
    tr.insert(0, 'run_id', rid)
    rb = pd.DataFrame(run.get('rebalances') or []).reindex(columns=REB_COLS)
    rb['date'] = pd.to_datetime(rb['date'], errors='coerce').dt.date
    rb.insert(0, 'run_id', rid)
    meta = {'run_id': rid, 'label': run.get('label'), 'created_at': run.get('created_at'),
            'origin': run.get('origin') or 'ui', **_run_row(run),
            'config': json.dumps(run.get('config'), separators=(',', ':')),
            'stats': json.dumps(run.get('stats'), separators=(',', ':'))}
    runs_df = pd.DataFrame([meta])
    runs_df['start_date'] = pd.to_datetime(runs_df['start_date']).dt.date
    runs_df['end_date'] = pd.to_datetime(runs_df['end_date']).dt.date
    with _lock:
        con = _connect()
        try:
            con.execute('BEGIN')
            for t in ('runs', 'daily', 'trades', 'rebalances'):
                con.execute(f'DELETE FROM {t} WHERE run_id = ?', [rid])
            for t, df in (('runs', runs_df), ('daily', daily), ('trades', tr), ('rebalances', rb)):
                if len(df):
                    con.register('src', df)
                    cols = ', '.join(f'"{c}"' for c in df.columns)
                    con.execute(f'INSERT INTO {t} ({cols}) SELECT {cols} FROM src')
                    con.unregister('src')
            con.execute('COMMIT')
        finally:
            con.close()


def remove_run(run_id: str) -> None:
    """Drop a deleted run from the store (improve_sets rows that point at it stay, as history)."""
    if not _ready:
        return
    with _lock:
        con = _connect()
        try:
            for t in ('runs', 'daily', 'trades', 'rebalances'):
                con.execute(f'DELETE FROM {t} WHERE run_id = ?', [run_id])
        finally:
            con.close()


def backfill_runs() -> int:
    """Index every saved run file that the store does not have yet."""
    with _lock:
        con = _connect()
        try:
            have = {r[0] for r in con.execute('SELECT run_id FROM runs').fetchall()}
        finally:
            con.close()
    n = 0
    for p in sorted(RUNS_DIR.glob('*.json')):
        if not RUN_ID_RE.match(p.stem) or p.stem in have:
            continue
        try:
            index_run(json.loads(p.read_text()))
            n += 1
        except Exception as e:  # noqa: BLE001 - one bad file must not stop the backfill
            log.warning('analysis store: could not index %s: %s', p.name, e)
    return n


def add_set_row(set_id: str, seq: int, baseline_run_id: str, variant_run_id: str, title: str, source: str,
                changes: dict, created_at: str) -> None:
    with _lock:
        con = _connect()
        try:
            con.execute('INSERT INTO improve_sets VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                        [set_id, seq, baseline_run_id, variant_run_id, title, source,
                         json.dumps(changes, separators=(',', ':'), sort_keys=True), created_at])
        finally:
            con.close()


def has_run(run_id: str) -> bool:
    ensure_ready(backfill=False)
    with _lock:
        con = _connect(read_only=True)
        try:
            return con.execute('SELECT count(*) FROM runs WHERE run_id = ?', [run_id]).fetchone()[0] > 0
        finally:
            con.close()


# ------------------------------------------------------------------------------------------- reads

def query(sql: str, params: list | None = None) -> list[dict]:
    """Rows of a (server-side, fixed) query as dicts, through an in-process read-only connection."""
    ensure_ready(backfill=False)
    with _lock:
        con = _connect(read_only=True)
        try:
            df = con.execute(sql, params or []).df()
        finally:
            con.close()
    return df.astype(object).where(df.notna(), None).to_dict('records')


def render(sql: str, timeout: int = RENDER_TIMEOUT) -> str:
    """Compact Markdown of a fixed query from the DuckDB 2.0 CLI in agent mode (read-only, safe mode).

    Raises RuntimeError with the CLI's JSON error on failure. The store's lock is held while the CLI runs, so no
    in-process writer has the file open."""
    ensure_ready(backfill=False)
    with tempfile.TemporaryDirectory(prefix='optlab-duckdb-') as tmp:
        init = Path(tmp) / 'init.sql'
        init.write_text(RENDER_INIT)
        env = {'HOME': tmp, 'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'LANG': 'C.UTF-8'}
        cmd = [str(CLI), '-agent', '-readonly', '-safe', '-init', str(init), str(DB_PATH), '-c', sql]
        with _lock:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=tmp)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:500])
    return p.stdout.strip()
