"""Duck Pond: a cartoon, animated status page for the DuckLake filling up.

    python duckpond.py                 # http://0.0.0.0:8765
    python duckpond.py --port 9000 --host 127.0.0.1

Read-only: jobs from jobs.sqlite, worker processes from /proc (this host only),
row counts + date ranges from the lake's catalog metadata.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import argparse
import json
import os
import re
import shlex
import sqlite3
import subprocess
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import duckdb

from stock_lake.dashboard import duckpond_api
from stock_lake.dashboard import duckpond_catalog
from stock_lake.dashboard import duckpond_health
from stock_lake.dashboard import duckpond_issues
from stock_lake.dashboard import duckpond_lake
from stock_lake.dashboard import duckpond_stack
from stock_lake.ingest import heartbeat
from stock_lake.ops import dagster_state
from stock_lake.ingest.collectors import ROOT
from stock_lake.core.lake import DEPTH, TABLES, Lake, qualified
from stock_lake.ingest.pipeline import SOURCES

if TYPE_CHECKING:
    from pathlib import Path

SOURCE_OF = {
    'securities': 'alpaca', 'security_identity': 'alpaca', 'security_identifier_history': 'alpaca',
    'actions': 'alpaca', 'dividend_events': 'alpaca', 'events_alpaca': 'alpaca', 'prices': 'alpaca', 'option_bars': 'alpaca',
    'options_eod': 'alpaca', 'option_contract_observations': 'alpaca',
    'issuer_ticker_map': 'sec', 'sec_entities': 'sec', 'sec_filings': 'sec', 'financial_facts': 'sec', 'insider_transactions': 'sec',
    'treasury_yields': 'treasury',
    'profiles': 'yfinance', 'dividends': 'yfinance', 'events_yfinance': 'yfinance', 'earnings_events': 'yfinance',
    'trading_calendar': 'alpaca', 'news': 'alpaca',
    'analyst_rating_changes': 'yfinance', 'analyst_consensus': 'yfinance', 'top_holders': 'yfinance',
    'holder_breakdown': 'yfinance', 'index_prices': 'yfinance',
    'optionsdx_spx_eod': 'optionsdx',  # static files loaded by `lake optionsdx`, no stage
    'dolthub_option_chain': 'dolthub',  # loaded by hand with `lake dolthub`, no stage
    'cboe_options_daily': 'cboe',
    'factor_returns': 'french',
}
STAGE_TABLES = {
    'identities': ['securities', 'security_identity', 'security_identifier_history'], 'asset_lookup': ['securities'],
    'sec_tickers': ['issuer_ticker_map'], 'sec_filings': ['sec_filings'], 'sec_financials': ['financial_facts'],
    'insider_filings': ['insider_transactions'], 'actions': ['actions', 'events_alpaca'],
    'treasury': ['treasury_yields'], 'index_prices': ['index_prices'], 'prices': ['prices'], 'option_bars': ['option_bars'],
    'option_snapshots': ['options_eod', 'option_contract_observations'],
    'earnings': ['earnings_events'], 'profiles': ['profiles'], 'dividends': ['events_yfinance'],
    'sec_bulk_financials': ['financial_facts'], 'sec_bulk_filings': ['sec_filings'],
    'insider_bulk': ['insider_transactions'], 'sec_entities': ['sec_entities'],
    'calendar': ['trading_calendar'], 'news': ['news'], 'option_contracts': ['option_contract_observations'],
    'cboe_options': ['cboe_options_daily'], 'cboe_pc_archive': ['cboe_options_daily'],
    'ff_factors': ['factor_returns'],
    'analysts': ['analyst_rating_changes', 'analyst_consensus', 'top_holders', 'holder_breakdown'],
}
STAGE_SOURCE = {stage: src for src, stages in SOURCES.items() for stage in stages}  # from pipeline.py
RATE_WINDOW_MIN = 10  # throughput / ETA window
LAKE_TTL = 10  # seconds between lake refreshes (catalog metadata only, no Parquet reads)
M = duckpond_lake.M  # DuckLake's own catalog, attached next to `lake`


def _inlined_deletes(db: duckdb.DuckDBPyConnection, names: dict[int, str]):
    """Table ids with a ducklake_inlined_delete_<table_id> table: rows deleted from Parquet files, kept in the
    catalog until maintenance flushes them. No catalog table lists them: ask Postgres, or probe a SQLite catalog."""
    try:
        found = [n for (n,) in db.execute(f"SELECT table_name FROM {M}.information_schema.tables "
                                          "WHERE table_name LIKE 'ducklake_inlined_delete_%'").fetchall()]
    except duckdb.Error:
        found = []
        for tid in names:
            try:
                db.execute(f'SELECT 1 FROM {M}.ducklake_inlined_delete_{int(tid)} LIMIT 0')
                found.append(f'ducklake_inlined_delete_{tid}')
            except duckdb.CatalogException:
                pass
    tids = {n.rsplit('_', 1)[1] for n in found}
    return sorted(int(t) for t in tids if t.isdigit() and int(t) in names)


def _widen(bounds: list[Any], lo: Any, hi: Any):
    if lo is not None:
        bounds[0] = lo if bounds[0] is None else min(bounds[0], lo)
    if hi is not None:
        bounds[1] = hi if bounds[1] is None else max(bounds[1], hi)


def catalog_counts(db: Any):
    """{table: (rows, first, last)} from DuckLake's catalog alone: reads no Parquet, so polling it is cheap.

    rows = live data files' record_count - live delete files' delete_count - inlined deletes on live files
    + live inlined rows, i.e. count(*). (ducklake_table_stats.record_count never goes down on a delete.)
    first/last = min/max of the DEPTH column over live files' column stats and live inlined rows: wider than the
    data when a deleted row held the extreme and its file hasn't been rewritten (compacted) since."""
    names = {tid: qualified(s, t) for tid, s, t in db.execute(f'''
        SELECT t.table_id, s.schema_name, t.table_name FROM {M}.ducklake_table t
        JOIN {M}.ducklake_schema s ON s.schema_id = t.schema_id AND s.end_snapshot IS NULL
        WHERE t.end_snapshot IS NULL''').fetchall()}
    types = {(qualified(s, t), c): d for s, t, c, d in db.execute(
        "SELECT schema_name, table_name, column_name, data_type FROM duckdb_columns() WHERE database_name = 'lake'"
    ).fetchall()}
    depth = {tid: (DEPTH[t], types[t, DEPTH[t]]) for tid, t in names.items() if (t, DEPTH.get(t)) in types}
    deletes = _inlined_deletes(db, names)  # outside the transaction: a failed probe would abort it
    rows, bounds = dict.fromkeys(names, 0), {tid: [None, None] for tid in depth}
    db.execute('BEGIN')  # one consistent read of the catalog
    try:
        for tid, n in db.execute(f'''
                SELECT table_id, sum(n) FROM (
                  SELECT table_id, record_count AS n FROM {M}.ducklake_data_file WHERE end_snapshot IS NULL
                  UNION ALL SELECT table_id, -delete_count FROM {M}.ducklake_delete_file WHERE end_snapshot IS NULL
                  {''.join(f""" UNION ALL SELECT {tid}, -1 FROM {M}.ducklake_inlined_delete_{tid} d
                  JOIN {M}.ducklake_data_file f ON f.data_file_id = d.file_id AND f.end_snapshot IS NULL"""
                           for tid in deletes)}) GROUP BY 1''').fetchall():
            if tid in rows:
                rows[tid] += int(n)
        inlined = [(tid, t) for tid, t in db.execute(
            f'SELECT table_id, table_name FROM {M}.ducklake_inlined_data_tables').fetchall()
            if tid in names and t.replace('_', '').isalnum()]
        live = db.execute(' UNION ALL '.join(
            f'SELECT {i}, count(*) FROM {M}.{t} WHERE _ducklake_end_snapshot IS NULL'
            for i, (_, t) in enumerate(inlined))).fetchall() if inlined else []
        for i, n in live:
            tid, t = inlined[i]
            rows[tid] += n
            if n and tid in depth:
                col, sql_type = depth[tid]
                _widen(bounds[tid], *db.execute(
                    f'SELECT min(TRY_CAST("{col}" AS {sql_type})), max(TRY_CAST("{col}" AS {sql_type})) '
                    f'FROM {M}.{t} WHERE _ducklake_end_snapshot IS NULL').fetchone())
        for sql_type in {d for _, d in depth.values()}:
            want = [(tid, col) for tid, (col, d) in depth.items() if d == sql_type]
            for tid, lo, hi in db.execute(f'''
                    SELECT s.table_id, min(TRY_CAST(s.min_value AS {sql_type})),
                           max(TRY_CAST(s.max_value AS {sql_type}))
                    FROM {M}.ducklake_file_column_stats s
                    JOIN {M}.ducklake_data_file f ON f.data_file_id = s.data_file_id AND f.end_snapshot IS NULL
                    JOIN {M}.ducklake_column c
                      ON c.table_id = s.table_id AND c.column_id = s.column_id AND c.end_snapshot IS NULL
                    JOIN (VALUES {', '.join(['(?, ?)'] * len(want))}) w(table_id, column_name)
                      ON w.table_id = c.table_id AND w.column_name = c.column_name
                    GROUP BY 1''', [x for pair in want for x in pair]).fetchall():
                _widen(bounds[tid], lo, hi)
    finally:
        db.execute('ROLLBACK')
    return {names[tid]: (n, *bounds.get(tid, (None, None))) for tid, n in rows.items()}


class Snapshot:
    def __init__(self):
        self.lock = threading.Lock()
        self.lake = None
        self.tables, self.lake_at, self.lake_error = [], 0, None

    def _lake_tables(self):
        if self.lake is None:
            # Read-only: a writer runs _setup, which would sync this process's (possibly stale) lake_views.py
            # into prod every time it reconnects.
            self.lake = Lake(ROOT / 'lake', read_only=True)
        counts = catalog_counts(self.lake.db)
        out = []
        for table in TABLES:
            n, lo, hi = counts.get(table, (0, None, None))  # a table the lake doesn't have yet is empty
            out.append({'table': table, 'source': SOURCE_OF.get(table, 'other'), 'rows': n,
                        'from': lo and str(lo), 'to': hi and str(hi)})
        return out

    def lake_tables(self):
        with self.lock:
            if time.time() - self.lake_at > LAKE_TTL:
                try:
                    self.tables, self.lake_error = self._lake_tables(), None
                except Exception as e:  # keep last good numbers, reconnect next time
                    self.lake_error = f'{type(e).__name__}: {e}'[:300]
                    try:
                        self.lake and self.lake.close()
                    except Exception:
                        pass
                    self.lake = None
                self.lake_at = time.time()
            return self.tables, self.lake_error


def queue_state():
    path = ROOT / 'jobs.sqlite'
    empty = {'jobs': [], 'errors': [], 'running': [], 'recent': [], 'rates': [], 'deferred': []}
    if not path.exists():
        return empty
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=5)
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    since = datetime.fromtimestamp(time.time() - RATE_WINDOW_MIN * 60, timezone.utc).isoformat(timespec='seconds')
    try:
        q = lambda sql, cols, *a: [dict(zip(cols, r)) for r in db.execute(sql, a)]
        return {
            'jobs': q('SELECT stage, status, count(*), coalesce(sum(row_count),0) FROM jobs GROUP BY 1,2 ORDER BY 1,2',
                      ('stage', 'status', 'n', 'rows')),
            'errors': q('''SELECT stage, job_key, last_error, updated_at, status FROM jobs
                           WHERE status IN ('retry', 'failed') ORDER BY updated_at DESC LIMIT 6''',
                        ('stage', 'job', 'error', 'at', 'status')),
            'running': q("SELECT stage, job_key, updated_at FROM jobs WHERE status='running' AND leased_until > ?",
                         ('stage', 'job', 'at'), now),
            'rates': q('''SELECT stage, count(*), coalesce(sum(row_count),0) FROM jobs
                          WHERE status='done' AND updated_at >= ? GROUP BY 1''', ('stage', 'jobs', 'rows'), since),
            'deferred': q('''SELECT CASE WHEN last_error LIKE '%rate limited%' THEN 'rate limit' ELSE 'commit conflict' END,
                                    count(*) FROM jobs WHERE status='pending' AND attempts=0 AND last_error IS NOT NULL
                                    AND updated_at >= ? GROUP BY 1''', ('kind', 'n'), since),
            'recent': q('''SELECT stage, job_key, status, row_count, updated_at, attempts FROM jobs
                           WHERE status IN ('done','failed') OR (status='pending' AND attempts > 0)
                           ORDER BY updated_at DESC LIMIT 25''',
                        ('stage', 'job', 'status', 'rows', 'at', 'attempts')),
        }
    finally:
        db.close()


def rss_mb(pid: int | str):
    try:
        kb = next(int(l.split()[1]) for l in open(f'/proc/{pid}/status') if l.startswith('VmRSS'))
        return round(kb / 1024)
    except Exception:
        return None


def find_process(script: str):
    """argv of the first running process whose command line names `script`."""
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            argv = open(f'/proc/{pid}/cmdline', 'rb').read().decode(errors='replace').split('\0')
        except OSError:
            continue
        if any(a.endswith(script) for a in argv):
            return int(pid), argv
    return None, []


def last_line(path: str | Path, needle: str = ''):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            lines = [l for l in f.read().decode(errors='replace').splitlines() if needle in l]
        return lines[-1] if lines else ''
    except OSError:
        return ''


def system():
    """Backfill guard numbers, rate-limit cooldowns and helper processes."""
    pid, argv = find_process('scripts/backfill.py')
    cap = 150.0
    for i, a in enumerate(argv):
        if a == '--cap-gb' and i + 1 < len(argv):
            cap = float(argv[i + 1])
    guard = last_line(ROOT / 'logs' / 'backfill.log', 'lake=')
    m = re.search(r'^(\S+ \S+) lake=([\d.]+)GB raw=([\d.]+)GB free_here=([\d.]+)GB jobs_left=(\d+)', guard)
    cooldowns = {}
    for f in (ROOT / 'ratelimit').glob('*'):
        try:
            left = float(f.read_text() or 0) - time.time()
        except (OSError, ValueError):
            continue
        if not f.name.startswith('.') and left > 0:
            cooldowns[f.name] = round(left)
    seeder_pid, _ = find_process('scripts/seed_option_bars.py')
    seeder = last_line(ROOT / 'logs' / 'seed_option_bars.log', 'contracts')
    return {'backfill_pid': pid, 'cap_gb': cap,
            'guard': {'at': m[1], 'lake_gb': float(m[2]), 'raw_gb': float(m[3]), 'free_gb': float(m[4]),
                      'jobs_left': int(m[5])} if m else None,
            'cooldowns': cooldowns, 'seeder_pid': seeder_pid, 'seeder': seeder.strip()}


def workers():
    """`pipeline.py worker` processes on this host, with the stages they serve. A worker inside a Dagster run container
    (a host process too: /proc shows it with argv relative to /app) carries dagster='dagster:<job>'."""
    out = []
    try:
        btime = next(int(l.split()[1]) for l in open('/proc/stat') if l.startswith('btime'))
        hz = os.sysconf('SC_CLK_TCK')
    except Exception:
        btime, hz = None, 100
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            argv = open(f'/proc/{pid}/cmdline', 'rb').read().decode(errors='replace').split('\0')
        except OSError:
            continue
        if not any(a.endswith('pipeline.py') for a in argv) or 'worker' not in argv:
            continue
        stages_arg = ''
        for i, a in enumerate(argv):
            if a == '--stages' and i + 1 < len(argv):
                stages_arg = argv[i + 1]
            elif a.startswith('--stages='):
                stages_arg = a.split('=', 1)[1]
        stages = sorted({s for x in stages_arg.split(',') if x.strip() for s in SOURCES.get(x.strip(), [x.strip()])})
        started = None
        try:
            start_ticks = int(open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[19])
            started = btime + start_ticks / hz if btime else None
        except Exception:
            pass
        dag = dagster_state.dagster_job(pid)
        out.append({'pid': int(pid), 'label': (stages_arg or 'everything') + (f' · {dag}' if dag else ''),
                    'stages': stages or sorted(STAGE_TABLES), 'dagster': dag, 'loop': '--loop' in argv, 'started': started, 'rss_mb': rss_mb(pid),
                    'cmd': shlex.join(a for a in argv if a)[-160:]})
    return sorted(out, key=lambda w: w['pid'])


SNAP = Snapshot()
INSPECT = duckpond_lake.Inspector(ROOT / 'lake')


def lake_events(after: int):
    """Catalog events plus who could be writing: workers per source and a running maintenance pass."""
    body = INSPECT.run(INSPECT.events, after)
    by_source = {}
    for w in workers():
        for src in {STAGE_SOURCE.get(s, 'other') for s in w['stages']}:
            by_source[src] = by_source.get(src, 0) + 1
    body.update(source_of=SOURCE_OF, workers_by_source=by_source,
                maintenance_pid=find_process('scripts/maintain_lake.py')[0])
    return body


def lake_api(path: str, q: dict[str, list[str]]):
    arg = lambda k: (q.get(k) or [''])[0]
    if path == '/api/lake/events':
        after = arg('after')
        return lake_events(int(after) if after.lstrip('-').isdigit() else -1)
    if path == '/api/lake/overview':
        return INSPECT.run(INSPECT.overview)
    if path == '/api/lake/table':
        return INSPECT.run(INSPECT.table, arg('name'), arg('value') or None)
    if path == '/api/lake/file':
        if not arg('id').isdigit():
            raise KeyError('id')
        return INSPECT.run(INSPECT.parquet, arg('table'), int(arg('id')))
    if path == '/api/lake/catalog':
        return INSPECT.run(INSPECT.catalog, arg('name'))
    raise KeyError(path)


def issues_api(path: str, q: dict[str, list[str]]):
    """/issues reads data_issues and quarantine through the same read-only lake as /lake."""
    if path == '/api/issues/summary':
        return {**INSPECT.run(duckpond_issues.summary), 'check_data': heartbeat.status(ROOT)}
    if path == '/api/issues/list':
        return INSPECT.run(duckpond_issues.issues, q)
    raise KeyError(path)


STACK_TAIL = duckpond_stack.S3Tail(duckpond_stack.filer_root())
STACK_STORAGE = duckpond_stack.Storage(duckpond_stack.filer_root())
STACK_METER = duckpond_stack.SocketMeter()
TRAFFIC = duckpond_api.Traffic()  # tails data/apilog/*.jsonl for /api
HEALTH = duckpond_health.Health(INSPECT, ROOT)
# /catalog: its own sandboxed read-only connection over every configured domain (markets, web), opened on first use.
CATALOG = duckpond_catalog.Catalog(roots={'markets': ROOT / 'lake'})  # home page: Fresh? board, cron runs, coverage heatmap, box health


def stack_live(s3_after: int, snap_after: int):
    """One poll of /stack: processes + their connections, catalog sessions, commits, S3 events, jobs."""
    STACK_TAIL.want()
    ends = duckpond_stack.endpoints()
    socks = duckpond_stack.sockets(ends)
    totals = STACK_METER.update(socks)
    worker_by_pid = {w['pid']: w for w in workers()}
    procs = []
    for p in duckpond_stack.lake_processes(socks, ROOT):
        mine = [s for s in socks if s['pid'] == p['pid']]
        w = worker_by_pid.get(p['pid'])
        label = w['label'] if w else p['script'].removesuffix('.py') + (f" · {p['dagster']}" if p.get('dagster') else '')
        procs.append({**p, 'label': label,
                      'worker_stages': w['stages'] if w else [],
                      'conns': {to: {'open': sum(s['to'] == to and s['state'] == 'ESTAB' for s in mine),
                                     'stuck': sum(s['to'] == to and s['state'] != 'ESTAB' for s in mine),
                                     'ports': [s['lport'] for s in mine if s['to'] == to and s['state'] == 'ESTAB']}
                                for to in ('pg', 's3')},
                      'bytes': {to: totals.get((p['pid'], to), [0, 0]) for to in ('pg', 's3')}})
    pg_port_pid = {s['lport']: s['pid'] for s in socks if s['to'] == 'pg'}
    pg = INSPECT.run(duckpond_stack.postgres)
    if pg:
        for s in pg['sessions']:
            s['local_pid'] = pg_port_pid.get(s['port'])
    q = queue_state()
    return {'now': time.time(), 'hz': os.sysconf('SC_CLK_TCK'), 'procs': procs, 'pg': pg,
            'endpoints': {k: f'{v[0]}:{v[1]}' if v else None for k, v in ends.items()},
            's3': STACK_TAIL.since(s3_after), 'commits': INSPECT.run(INSPECT.events, snap_after),
            'jobs': {'running': q['running'], 'recent': q['recent'][:15]},
            'stage_tables': STAGE_TABLES, 'source_of': SOURCE_OF}


def stack_storage():
    out = STACK_STORAGE.summary(INSPECT.run(duckpond_stack.table_folders))
    ov = INSPECT.run(INSPECT.overview)
    out['catalog'] = {t['table']: {'files': t['files'], 'bytes': t['bytes'], 'deletes': t['deletes']} for t in ov['tables']}
    return out


def stack_api(path: str, q: dict[str, list[str]]):
    arg = lambda k: (q.get(k) or [''])[0]
    num = lambda k: int(arg(k)) if arg(k).lstrip('-').isdigit() else -1
    if path == '/api/stack/live':
        return stack_live(num('s3'), num('snap'))
    if path == '/api/stack/storage':
        return stack_storage()
    if path == '/api/stack/audit':
        return INSPECT.run(duckpond_stack.audit, STACK_STORAGE, arg('table'))
    if path == '/api/stack/proc':
        pid = num('pid')
        info = duckpond_stack.proc_info(pid, ROOT) if pid > 0 else None
        if not info or not any(p in info['cmd'] for p in duckpond_stack.LAKE_PROCS):
            raise KeyError('pid')
        return {**info, 'log_tail': duckpond_stack.log_tail(info['log'], ROOT)}
    if path == '/api/stack/session':
        s = INSPECT.run(duckpond_stack.session_query, num('pid'))
        if not s:
            raise KeyError('session')
        return s
    raise KeyError(path)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: str, ctype: str):
        data = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith('/api/status'):
            tables, lake_error = SNAP.lake_tables()
            body = {**queue_state(), 'workers': workers(), 'tables': tables, 'lake_error': lake_error,
                    'stage_tables': STAGE_TABLES, 'stage_source': STAGE_SOURCE, 'system': system(),
                    'rate_window_min': RATE_WINDOW_MIN, 'now': time.time(), 'check_data': heartbeat.status(ROOT)}
            self._send(200, json.dumps(body, default=str), 'application/json')
        elif self.path.split('?')[0] == '/api/traffic':
            try:
                self._send(200, json.dumps(TRAFFIC.snapshot(), default=str), 'application/json')
            except (OSError, ValueError) as e:
                self._send(500, json.dumps({'error': f'{type(e).__name__}: {e}'[:400]}), 'application/json')
        elif self.path.startswith('/api/catalog/'):
            url = urlsplit(self.path)
            try:
                self._send(200, json.dumps(CATALOG.api(url.path, parse_qs(url.query)), default=str), 'application/json')
            except KeyError as e:
                self._send(404, json.dumps({'error': f'unknown: {e}'}), 'application/json')
            except (RuntimeError, TimeoutError, ValueError) as e:
                self._send(500, json.dumps({'error': CATALOG.scrub(e)[:400]}), 'application/json')
        elif duckpond_catalog.route(urlsplit(self.path).path):
            r = duckpond_catalog.route(urlsplit(self.path).path)
            if r[0] == 'list' and urlsplit(self.path).path != '/catalog':  # relative links need /catalog exactly
                self.send_response(301)
                self.send_header('Location', '/catalog')
                self.end_headers()
                return
            try:
                page = CATALOG.list_page() if r[0] == 'list' else CATALOG.detail_page(r[1], r[2])
                self._send(200, page, 'text/html; charset=utf-8')
            except KeyError as e:
                self._send(404, f'no such table or view: {e}', 'text/plain')
            except (RuntimeError, TimeoutError) as e:
                self._send(500, CATALOG.scrub(e)[:400], 'text/plain')
        elif self.path.startswith(('/api/lake/', '/api/stack/', '/api/issues/', '/api/health/')):
            url = urlsplit(self.path)
            api = {'lake': lake_api, 'stack': stack_api, 'issues': issues_api,
                   'health': HEALTH.api}[url.path.split('/')[2]]
            try:
                self._send(200, json.dumps(api(url.path, parse_qs(url.query)), default=str), 'application/json')
            except KeyError as e:
                self._send(404, json.dumps({'error': f'unknown: {e}'}), 'application/json')
            except (duckdb.Error, RuntimeError, OSError, subprocess.SubprocessError, ValueError) as e:
                self._send(500, json.dumps({'error': f'{type(e).__name__}: {e}'[:400]}), 'application/json')
        elif self.path == '/stack':
            self._send(200, duckpond_stack.PAGE, 'text/html; charset=utf-8')
        elif self.path == '/api':
            self._send(200, duckpond_api.PAGE, 'text/html; charset=utf-8')
        elif self.path == '/issues':
            self._send(200, duckpond_issues.PAGE, 'text/html; charset=utf-8')
        elif self.path == '/lake':
            self._send(200, duckpond_lake.PAGE, 'text/html; charset=utf-8')
        elif self.path == '/lake/':  # the page uses relative URLs, so keep it at /lake
            self.send_response(301)
            self.send_header('Location', '/lake')
            self.end_headers()
        elif self.path in ('/', '/index.html'):
            self._send(200, PAGE, 'text/html; charset=utf-8')
        else:
            self._send(404, 'no ducks here', 'text/plain')

    def log_message(self, *a: Any):
        pass


PAGE = r'''<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Duck Pond</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🦆</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--water:#3fa9f5;--water2:#1f7fd1;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--sand:#e9d9b0;--shore:#f3e2b3;--good:#1a9e3a;--bad:#c0392b}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 60%);min-height:100vh;overflow-x:hidden}
header{text-align:center;padding:18px 16px 4px}
h1{margin:0;font-size:clamp(28px,6vw,52px);letter-spacing:1px;text-shadow:3px 3px 0 #ffd23f}
h1 .bob{display:inline-block;animation:bob 2s ease-in-out infinite}
.tag{color:var(--muted);margin-top:4px;min-height:1.3em}
.sun{position:fixed;top:-40px;right:-40px;width:160px;height:160px;border-radius:50%;background:#ffd23f;box-shadow:0 0 60px #ffe680;z-index:-1;animation:pulse 4s ease-in-out infinite}
body.busy .sun{animation-duration:1.2s}
@keyframes pulse{50%{transform:scale(1.08)}}
.cloud{position:fixed;z-index:-1;font-size:56px;opacity:.85;animation:drift 70s linear infinite}
body.busy .cloud{animation-duration:25s}
@keyframes drift{from{transform:translateX(-20vw)}to{transform:translateX(120vw)}}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px 40px}
.pond{position:relative;height:360px;margin:14px 0 0;border:4px solid var(--line);border-radius:60px 60px 160px 160px/50px 50px 120px 120px;background:var(--sand);overflow:hidden;box-shadow:6px 8px 0 var(--line)}
.water{position:absolute;left:0;right:0;bottom:0;background:linear-gradient(var(--water),var(--water2));transition:height 1.5s cubic-bezier(.3,1.4,.5,1)}
.water::before{content:"";position:absolute;top:-14px;left:-50%;width:200%;height:28px;background:radial-gradient(circle at 25px -6px,transparent 18px,var(--water) 19px) repeat-x;background-size:50px 28px;animation:wave 4s linear infinite}
body.busy .water::before{animation-duration:1.3s}
@keyframes wave{to{transform:translateX(50px)}}
.gauge{position:absolute;top:12px;left:50%;transform:translateX(-50%);text-align:center;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:6px 12px;font-weight:600;z-index:5;white-space:nowrap}
.gauge b{font-size:22px;display:inline-block}
.gauge b.tick{animation:tick .5s}
@keyframes tick{40%{transform:scale(1.35);color:var(--good)}}
.layer{position:absolute;inset:0}
.duck{position:absolute;width:76px;z-index:3;transition:left 1s ease,bottom 1.5s cubic-bezier(.3,1.4,.5,1)}
.duck svg{width:76px;height:64px;display:block;animation:bob 2.2s ease-in-out infinite;transform-origin:50% 80%}
.duck .head{transform-origin:54px 30px}
.duck.sleep svg{filter:saturate(.45);animation-duration:5s}
.duck.sick svg{animation:sick 1.6s ease-in-out infinite}
.duck.quack svg{animation:bob .45s ease-in-out 6}
.duck.eating .head{animation:chomp .35s ease-in-out infinite}
.duck .lbl{font-size:11px;text-align:center;font-weight:600;background:#fffdf5cc;border-radius:8px;margin-top:-6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pond .duck::after{content:"";position:absolute;left:8px;right:8px;top:50px;height:12px;border:2px solid #ffffff99;border-radius:50%;animation:ripple 2.4s ease-out infinite;z-index:-1}
@keyframes ripple{from{transform:scale(.6);opacity:1}to{transform:scale(1.6);opacity:0}}
@keyframes bob{0%,100%{transform:translateY(0) rotate(-3deg)}50%{transform:translateY(-6px) rotate(3deg)}}
@keyframes sick{0%,100%{transform:rotate(180deg) translateY(0)}50%{transform:rotate(170deg) translateY(4px)}}
@keyframes chomp{50%{transform:rotate(14deg)}}
.snack{position:absolute;left:52px;top:-10px;font-size:20px;animation:fall 1.1s ease-in infinite;z-index:4;pointer-events:none}
@keyframes fall{0%{transform:translateY(-140px) rotate(0);opacity:0}15%{opacity:1}80%{transform:translateY(18px) rotate(300deg);opacity:1}100%{transform:translateY(22px) scale(.2);opacity:0}}
.crumb{position:absolute;left:60px;top:26px;width:5px;height:5px;border-radius:50%;background:#d89a3a;animation:crumb .7s ease-out forwards;z-index:4}
@keyframes crumb{to{transform:translate(var(--dx),var(--dy));opacity:0}}
.bubble{position:absolute;bottom:70px;left:36px;background:#fff;border:2px solid var(--line);border-radius:12px;padding:3px 8px;font-size:12px;white-space:nowrap;animation:pop .3s;z-index:6;color:var(--ink)}
@keyframes pop{from{transform:scale(0)}}
.plus{position:absolute;left:20px;top:-6px;font-weight:700;font-size:18px;color:var(--good);text-shadow:2px 2px 0 #fff;animation:rise 2.2s ease-out forwards;z-index:7;white-space:nowrap}
.plus.bad{color:var(--bad)}
.pill.hb{background:#ffe3e3;border-color:var(--bad);color:var(--bad);font-weight:700;text-decoration:none}
@keyframes rise{to{transform:translateY(-70px);opacity:0}}
.splash{position:absolute;left:-10px;top:30px;width:96px;height:30px;border:4px solid #fff;border-radius:50%;animation:splash .9s ease-out forwards;z-index:2}
@keyframes splash{from{transform:scale(.3);opacity:1}to{transform:scale(1.8);opacity:0}}
.shake{animation:shake .5s 3}
@keyframes shake{25%{transform:translateX(-6px)}75%{transform:translateX(6px)}}
/* workers: ducklings doing laps */
.worker{position:absolute;left:0;z-index:4;width:150px;transition:bottom 1.5s ease;animation:lap var(--dur,14s) linear infinite;animation-delay:var(--delay,0s)}
.worker .flip{animation:face var(--dur,14s) steps(1) infinite;animation-delay:var(--delay,0s)}
.worker svg{width:46px;height:40px;display:block;animation:paddle .6s ease-in-out infinite}
.worker.busy svg{animation-duration:.25s}
.worker .wl{font-size:10px;font-weight:700;background:#2b2350;color:#fff;border-radius:6px;padding:1px 6px;display:inline-block;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.worker .job{font-size:10px;background:#fffdf5;border:2px solid var(--line);border-radius:6px;padding:0 5px;display:inline-block;max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink)}
.worker .beak{position:absolute;left:34px;top:4px;font-size:16px;display:none}
.worker.busy .beak{display:block}
.worker .wake{position:absolute;left:-30px;top:20px;font-size:14px;opacity:.8;letter-spacing:-2px;display:none}
.worker.busy .wake{display:block;animation:wake .4s linear infinite}
@keyframes wake{50%{transform:translateX(-4px)}}
@keyframes lap{0%{transform:translateX(2vw)}50%{transform:translateX(calc(min(1068px,100vw - 32px) - 190px))}100%{transform:translateX(2vw)}}
@keyframes face{0%{transform:scaleX(1)}50%{transform:scaleX(-1)}}
@keyframes paddle{50%{transform:translateY(-3px) rotate(4deg)}}
.ticker{overflow:hidden;white-space:nowrap;border:3px solid var(--line);border-top:none;background:var(--card);border-radius:0 0 18px 18px;margin:0 22px;padding:5px 0;font-size:13px}
.ticker span{display:inline-block;padding-left:100%;animation:marquee var(--tdur,40s) linear infinite}
@keyframes marquee{to{transform:translateX(-100%)}}
.shore{display:flex;flex-wrap:wrap;gap:6px 14px;padding:26px 8px 4px;background:var(--shore);border:3px solid var(--line);border-radius:30px;margin-top:12px}
.shore .duck{position:relative}
h2{margin:26px 0 10px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);transition:transform .3s}
.card.hot{animation:hot 1s ease-in-out infinite}
@keyframes hot{50%{transform:translateY(-4px) rotate(-.6deg);box-shadow:6px 9px 0 var(--line)}}
.card h3{margin:0 0 6px;font-size:16px;display:flex;justify-content:space-between;align-items:center;gap:8px;overflow-wrap:anywhere}
.chip{font-size:11px;padding:1px 8px;border-radius:99px;border:2px solid var(--line);flex-shrink:0}
.alpaca{background:#ffe066}.sec{background:#9ad0ff}.treasury{background:#a6f0a0}.yfinance{background:#d9b8ff}.other{background:#eee}
.chip.alpaca,.chip.sec,.chip.treasury,.chip.yfinance{color:#2b2350}
.big{font-size:26px;font-weight:700}
.muted{color:var(--muted);font-size:13px}
.bar{height:12px;border:2px solid var(--line);border-radius:99px;overflow:hidden;background:#fff;margin-top:6px}
.bar i{display:block;height:100%;background:repeating-linear-gradient(45deg,#ffd23f 0 8px,#ffbf00 8px 16px);background-size:22.6px 22.6px;transition:width 1s}
.card.hot .bar i{animation:barber .6s linear infinite}
@keyframes barber{to{background-position:22.6px 0}}
.crumbs{font-size:22px;letter-spacing:2px;min-height:30px}
.crumbs .b{display:inline-block;animation:wiggle 1.4s ease-in-out infinite}
@keyframes wiggle{50%{transform:rotate(12deg) translateY(-2px)}}
.row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-top:12px}
.pill{background:var(--card);border:3px solid var(--line);border-radius:14px;padding:4px 10px;font-size:13px}
.err{background:#ffe3e3;border-color:var(--bad)}
.err code{font-size:12px;white-space:pre-wrap;word-break:break-word;display:block;margin-top:4px}
.wcard{display:flex;gap:10px;align-items:center}
.wcard svg{width:46px;height:40px;flex-shrink:0;animation:paddle .6s ease-in-out infinite}
.wcard.busy svg{animation-duration:.25s}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:30px}
.sys{display:grid;grid-template-columns:2fr 1fr;gap:14px;margin-top:14px}
@media (max-width:760px){.sys{grid-template-columns:1fr}}
.cap{height:26px;border:3px solid var(--line);border-radius:99px;background:#fff;overflow:hidden;position:relative;margin:8px 0 4px}
.cap i{display:block;height:100%;background:linear-gradient(90deg,var(--water),var(--water2));transition:width 1.5s ease;position:relative;overflow:hidden}
.cap i::after{content:"";position:absolute;inset:0;background:repeating-linear-gradient(-45deg,#ffffff33 0 10px,transparent 10px 20px);animation:flow 1.2s linear infinite}
@keyframes flow{to{background-position:28px 0}}
.cap b{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:13px;color:var(--ink);text-shadow:0 0 4px #fff}
.cool{display:inline-block;background:#ffe3e3;border:3px solid var(--bad);border-radius:14px;padding:3px 10px;font-size:13px;margin:4px 6px 0 0;animation:cool 1s ease-in-out infinite;color:#2b2350}
@keyframes cool{50%{transform:scale(1.05)}}
.dot{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px;vertical-align:middle}
.dot.on{background:var(--good);box-shadow:0 0 0 0 #1a9e3a88;animation:ping 1.6s infinite}.dot.off{background:#aaa}
@keyframes ping{70%{box-shadow:0 0 0 8px #1a9e3a00}}
.speed{width:100%;border-collapse:collapse;font-size:14px}
.speed th,.speed td{padding:6px 8px;text-align:right;border-bottom:2px dashed #2b235022}
.speed th:first-child,.speed td:first-child{text-align:left}
.speed td .mini{display:inline-block;height:8px;border-radius:4px;background:#ffbf00;vertical-align:middle;margin-left:6px;transition:width 1s}
.scroll{overflow-x:auto}
@media (max-width:600px){.duck,.duck svg{width:52px}.duck svg{height:44px}.duck .lbl{font-size:9px}.worker{width:110px}}
@media (prefers-color-scheme:dark){:root{--sky1:#0f1636;--sky2:#2a2350;--ink:#f3eeff;--card:#2b2650;--line:#0b0820;--muted:#b8b0e0;--sand:#5b4d33;--shore:#4a3f2a}.duck .lbl{background:#2b2650cc}.bar{background:#1b1638}.err{background:#4a1f2a}.sun{background:#f4f1d0;box-shadow:0 0 60px #fff8}.worker .job{background:#2b2650}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:0s!important;animation-iteration-count:1!important}}
/*HEALTH_CSS*/
</style></head>
<body>
<div class="sun"></div>
<div class="cloud" style="top:40px;animation-delay:-20s">☁️</div>
<div class="cloud" style="top:150px;animation-delay:-50s;font-size:40px">☁️</div>
<header><h1><span class="bob">🦆</span> Duck Pond <span class="bob" style="animation-delay:-1s">🦆</span></h1><div class="tag" id="tag">Filling the DuckLake one quack at a time</div>
<a href="catalog" style="display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;color:var(--ink);box-shadow:3px 3px 0 var(--line)">📚 Catalog: every table and view, columns, docs, sample rows</a>
<a href="lake" style="display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;color:var(--ink);box-shadow:3px 3px 0 var(--line)">🔬 Look under the pond: catalog, Parquet files, live commits</a>
<a href="stack" style="display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;color:var(--ink);box-shadow:3px 3px 0 var(--line)">🏗️ The whole stack, live: workers, Postgres, S3 events</a>
<a href="issues" style="display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;color:var(--ink);box-shadow:3px 3px 0 var(--line)">🩺 Data issues: the quality queue and quarantine</a>
<a href="api" style="display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;color:var(--ink);box-shadow:3px 3px 0 var(--line)">📡 API traffic: requests per source, batch sizes, rate limits</a></header>
<div class="wrap">
  <!--HEALTH_TOP-->
  <div class="pond" id="pond">
    <div class="water" id="water" style="height:6%"></div>
    <div class="gauge"><b id="total">0</b> rows in the pond<br><span class="muted" id="depth">puddle-grade</span></div>
    <div class="layer" id="ducks"></div>
    <div class="layer" id="lanes"></div>
  </div>
  <div class="ticker"><span id="news">📰 Duck News: waiting for something to happen…</span></div>
  <div class="row" id="mood"></div>
  <div class="sys">
    <div class="card"><h3>📏 Lake size vs cap <span class="muted" id="capat"></span></h3>
      <div class="cap"><i id="capfill" style="width:0"></i><b id="captext">…</b></div>
      <div class="muted" id="capsub"></div></div>
    <div class="card"><h3>🧰 Machinery</h3><div id="machinery" class="muted"></div><div id="cools"></div></div>
  </div>
  <!--HEALTH_MID-->

  <h2>⏱️ Speed &amp; ETA <span class="muted" id="speedwin"></span></h2>
  <div class="card scroll"><table class="speed" id="speed"></table></div>

  <h2>🐥 Workers (ducklings doing laps)</h2>
  <div class="grid" id="workers"></div>

  <h2>🍞 Bread queue</h2>
  <div class="grid" id="jobs"></div>

  <div id="shoreh"><h2>🏖️ Napping on the shore <span class="muted">(empty tables)</span></h2>
  <div class="shore" id="shore"></div></div>

  <h2>🦆 The ducks (tables)</h2>
  <div class="grid" id="tables"></div>

  <h2 id="errh" style="display:none">🤒 Duck complaints</h2>
  <div class="grid" id="errors"></div>
  <footer>Polls every 2s · lake scanned every 10s · no ducks were harmed · <span id="ts"></span></footer>
</div>
<script>
const $=id=>document.getElementById(id);
const fmt=n=>Number(n).toLocaleString();
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const TARGET=50e6;
const LEVELS=[[0,'bone dry 🏜️'],[1,'damp patch'],[1e3,'puddle-grade'],[1e4,'kiddie pool'],[1e5,'respectable pond'],[1e6,'proper lake'],[1e7,'GREAT lake'],[5e7,'ocean?? 🌊']];
const QUIPS={
  empty:['zzz…','*snore*','wake me at 1 row','nothing to eat','is it Monday?'],
  grow:['QUACK!','nom nom','more bread!','pond go brrr','I am become lake','delicious data'],
  eat:['*munch*','om nom','crunchy JSON','mmm, rows','chewing…','🍞!!'],
  idle:['vibing','*paddles*','quack.','stable genius','just floating'],
  sick:['I ate a 500','feel weird','send help (and bread)','upside down rn'],
  workerIdle:['waiting for bread','lap #∞','zoomies','anyone got jobs?'],
  workerBusy:['ON IT','paddle paddle','bread run!','fetching!!']};
const pick=a=>a[Math.floor(Math.random()*a.length)];
const COLORS={alpaca:'#ffd23f',sec:'#7cc4ff',treasury:'#8be38a',yfinance:'#c9a2ff',other:'#ddd'};
let STAGE_SRC={};  // from the server (pipeline.SOURCES)
function duckSvg(color){return `<svg viewBox="0 0 76 64"><ellipse cx="38" cy="44" rx="28" ry="15" fill="${color}" stroke="#2b2350" stroke-width="3"/>
<g class="head"><circle cx="54" cy="24" r="13" fill="${color}" stroke="#2b2350" stroke-width="3"/><circle cx="58" cy="21" r="3" fill="#2b2350"/><circle cx="59" cy="20" r="1" fill="#fff"/>
<path d="M66 25 q10 2 0 7 z" fill="#ff8c1a" stroke="#2b2350" stroke-width="2.5" stroke-linejoin="round"/></g>
<path d="M22 40 q12 -10 22 2" fill="none" stroke="#2b2350" stroke-width="3" stroke-linecap="round"/></svg>`}
function ducklingSvg(color){return `<svg viewBox="0 0 46 40"><ellipse cx="22" cy="28" rx="16" ry="10" fill="${color}" stroke="#2b2350" stroke-width="2.5"/>
<circle cx="32" cy="15" r="9" fill="${color}" stroke="#2b2350" stroke-width="2.5"/><circle cx="35" cy="13" r="2" fill="#2b2350"/>
<path d="M40 16 q7 1 0 5 z" fill="#ff8c1a" stroke="#2b2350" stroke-width="2"/><path d="M28 6 q2 -5 5 0" fill="none" stroke="#2b2350" stroke-width="2"/></svg>`}
function say(el,text,ms=3200){if(!text)return;el.querySelector('.bubble')?.remove();const b=document.createElement('div');b.className='bubble';b.textContent=text;el.appendChild(b);setTimeout(()=>b.remove(),ms)}
function fx(el,cls,html,ms){const f=document.createElement('div');f.className=cls;if(html)f.innerHTML=html;el.appendChild(f);setTimeout(()=>f.remove(),ms);return f}
function crumbs(el){for(let i=0;i<5;i++){const c=fx(el,'crumb','',700);c.style.setProperty('--dx',(Math.random()*40-10)+'px');c.style.setProperty('--dy',(Math.random()*30-5)+'px')}}
const ago=s=>{const d=(Date.now()-Date.parse(s))/1000;return d<60?Math.max(0,Math.round(d))+'s ago':d<3600?Math.round(d/60)+'m ago':Math.round(d/3600)+'h ago'};
const shortKey=(k,stage)=>{const p=k.split(':');return p[1]&&!/^\d{4}-/.test(p[1])?p[1]:(p.slice(1).join(':')||k)};

const duckEls={}, workerEls={}, jobCards={};
let prevRows={}, prevTotal=null, seen=null, first=true;

function ensureDuck(t){
  let el=duckEls[t.table];
  if(!el){el=document.createElement('div');el.className='duck';el.innerHTML=duckSvg(COLORS[t.source])+`<div class="lbl" title="${esc(t.table)}">${esc(t.table)}</div>`;duckEls[t.table]=el}
  return el;
}
function renderPond(d,pct){
  const tables=d.tables||[];
  const eatingTables=new Set((d.running||[]).flatMap(r=>d.stage_tables[r.stage]||[]));
  const sickSrc=new Set((d.errors||[]).filter(e=>e.status==='failed').map(e=>STAGE_SRC[e.stage]));
  const floaters=tables.filter(t=>+t.rows), sleepers=tables.filter(t=>!+t.rows);
  floaters.forEach((t,k)=>{const el=ensureDuck(t);
    if(el.parentNode!==$('ducks'))$('ducks').appendChild(el);
    const m=Math.max(1,floaters.length-1);
    el.style.left=`calc(${4+k*(86/m)}% - ${k/m*76}px)`;
    el.style.bottom=`calc(${pct}% - 40px + ${(k%3)*13}px)`;});
  sleepers.forEach(t=>{const el=ensureDuck(t);if(el.parentNode!==$('shore')){el.style.left='';el.style.bottom='';$('shore').appendChild(el)}});
  $('shoreh').style.display=sleepers.length?'':'none';
  tables.forEach(t=>{const el=duckEls[t.table],n=+t.rows||0,was=prevRows[t.table];
    const eating=eatingTables.has(t.table), sick=sickSrc.has(t.source)&&!eating;
    el.classList.toggle('eating',eating);el.classList.toggle('sick',sick);el.classList.toggle('sleep',!n&&!eating);
    let snack=el.querySelector('.snack');
    if(eating&&!snack){snack=document.createElement('div');snack.className='snack';snack.textContent='🍞';el.appendChild(snack);snack.addEventListener('animationiteration',()=>crumbs(el));say(el,pick(QUIPS.eat))}
    if(!eating&&snack)snack.remove();
    if(was!==undefined&&n>was){el.classList.remove('quack');void el.offsetWidth;el.classList.add('quack');fx(el,'plus','+'+fmt(n-was),2200);fx(el,'splash','',900);say(el,pick(QUIPS.grow))}
    else if(!eating&&Math.random()<.04)say(el,pick(sick?QUIPS.sick:n?QUIPS.idle:QUIPS.empty));
  });
}
function renderWorkers(d,pct){
  const ws=d.workers||[], running=d.running||[], lanes=$('lanes');
  const busyOf=w=>running.filter(r=>w.stages.includes(r.stage));
  const live=new Set(ws.map(w=>w.pid));
  for(const pid in workerEls)if(!live.has(+pid)){const el=workerEls[pid];el.style.transition='opacity 1s';el.style.opacity=0;setTimeout(()=>el.remove(),1000);delete workerEls[pid]}
  ws.forEach((w,i)=>{
    let el=workerEls[w.pid];
    const src=STAGE_SRC[w.stages[0]]||'other', allSame=w.stages.every(s=>STAGE_SRC[s]===src);
    if(!el){el=document.createElement('div');el.className='worker';
      const dur=11+(w.pid%7);el.style.setProperty('--dur',dur+'s');el.style.setProperty('--delay',-(w.pid%dur)+'s');
      el.innerHTML=`<div class="flip" style="position:relative;width:46px"><span class="wake">〰️</span>${ducklingSvg(COLORS[allSame?src:'other'])}<span class="beak">🍞</span></div><div class="wl"></div><br><div class="job"></div>`;
      lanes.appendChild(el);workerEls[w.pid]=el;say(el,'reporting for duty!')}
    const jobs=busyOf(w), busy=jobs.length>0;
    el.classList.toggle('busy',busy);
    el.querySelector('.wl').textContent=`🛠 ${w.label} · pid ${w.pid}`;
    const j=el.querySelector('.job');j.style.display=busy?'':'none';j.textContent=busy?`${jobs[0].stage} ${shortKey(jobs[0].job,jobs[0].stage)}`:'';
    el.style.bottom=`max(6px, calc(${pct}% - ${70+i*52}px))`;
    if(Math.random()<.05)say(el,pick(busy?QUIPS.workerBusy:QUIPS.workerIdle),2500);
  });
  $('workers').innerHTML=ws.length?ws.map(w=>{const jobs=busyOf(w),busy=jobs.length>0;
    const up=w.started?Math.max(0,Math.round(d.now-w.started)):null;
    return `<div class="card wcard ${busy?'busy hot':''}">${ducklingSvg(COLORS[STAGE_SRC[w.stages[0]]]||'#ddd')}<div style="min-width:0">
    <b>${esc(w.label)}</b> <span class="muted">pid ${w.pid}${w.loop?' · loop':''}${up!==null?` · up ${up<120?up+'s':Math.round(up/60)+'m'}`:''}${w.rss_mb!=null?` · ${w.rss_mb>=1024?(w.rss_mb/1024).toFixed(1)+' GB':w.rss_mb+' MB'}`:''}</span>
    <div class="muted">${busy?`🍞 eating <b>${esc(jobs[0].stage)}</b> ${esc(shortKey(jobs[0].job,jobs[0].stage))}`:'😴 idle, waiting for bread'}</div></div></div>`}).join('')
    :`<div class="card">No ducklings in the pond. Start one: <code>python pipeline.py worker --stages alpaca</code></div>`;
}
const dur=m=>!isFinite(m)?'—':m<1?'<1m':m<60?Math.round(m)+'m':m<2880?(m/60).toFixed(1)+'h':(m/1440).toFixed(1)+'d';
const ICON={alpaca:'🦙',sec:'🏛️',treasury:'🏦',yfinance:'🟣'};
function renderSystem(d){
  const s=d.system||{}, g=s.guard;
  if(g){const pctCap=Math.min(100,g.lake_gb/s.cap_gb*100);
    $('capfill').style.width=Math.max(1.5,pctCap)+'%';
    $('captext').textContent=`${g.lake_gb.toFixed(1)} GB of ${s.cap_gb} GB (${pctCap.toFixed(1)}%)`;
    $('capsub').textContent=`raw archives ${g.raw_gb.toFixed(2)} GB · ${g.free_gb.toFixed(1)} GB free on this box · ${fmt(g.jobs_left)} jobs left`;
    $('capat').textContent='checked '+g.at.slice(11,16);}
  else{$('captext').textContent='no size check yet';}
  const nw=(d.workers||[]).length, mem=(d.workers||[]).reduce((a,w)=>a+(w.rss_mb||0),0);
  $('machinery').innerHTML=[
    `<div><span class="dot ${s.backfill_pid?'on':'off'}"></span>backfill orchestrator ${s.backfill_pid?'pid '+s.backfill_pid:'not running'}</div>`,
    `<div><span class="dot ${nw?'on':'off'}"></span>${nw} worker${nw==1?'':'s'} · ${(mem/1024).toFixed(1)} GB RAM</div>`,
    `<div><span class="dot ${s.seeder_pid?'on':'off'}"></span>contract seeder ${s.seeder_pid?'listing':'idle'}${s.seeder?': '+esc(s.seeder.replace(/^\S+: /,'')):''}</div>`,
    ...(d.deferred||[]).map(x=>`<div>↩️ ${x.n} deferred for ${esc(x.kind)} (last ${d.rate_window_min}m)</div>`)].join('');
  const c=s.cooldowns||{};
  $('cools').innerHTML=Object.keys(c).length?Object.entries(c).map(([k,v])=>`<span class="cool">🚦 ${ICON[k]||''} ${esc(k)} cooling down ${v}s</span>`).join(''):'<span class="muted">🟢 no rate-limit cooldowns</span>';
}
function renderSpeed(d){
  const pend={};(d.jobs||[]).forEach(j=>{if(j.status!=='done')pend[j.stage]=(pend[j.stage]||0)+j.n});
  const rate={};(d.rates||[]).forEach(r=>rate[r.stage]=r);
  const stages=[...new Set([...Object.keys(pend),...Object.keys(rate)])].sort((a,b)=>(pend[b]||0)-(pend[a]||0));
  const w=d.rate_window_min||10, maxr=Math.max(1,...stages.map(s=>(rate[s]?.rows||0)));
  $('speedwin').textContent=`(last ${w} min)`;
  $('speed').innerHTML=`<tr><th>stage</th><th>jobs/min</th><th>rows/min</th><th>left</th><th>ETA</th></tr>`+(stages.length?stages.map(s=>{
    const r=rate[s]||{jobs:0,rows:0}, jpm=r.jobs/w, left=pend[s]||0, eta=left?(jpm>0?left/jpm:Infinity):0;
    return `<tr><td>${ICON[STAGE_SRC[s]]||''} ${esc(s)}</td><td>${jpm.toFixed(1)}</td><td>${fmt(Math.round(r.rows/w))}<span class="mini" style="width:${Math.round(60*(r.rows||0)/maxr)}px"></span></td><td>${fmt(left)}</td><td>${left?(jpm>0?dur(eta):'⏸ waiting'):'✅ done'}</td></tr>`}).join(''):'<tr><td colspan="5" class="muted">nothing yet</td></tr>');
}
function renderJobs(d){
  const by={};(d.jobs||[]).forEach(j=>{(by[j.stage]??={stage:j.stage,pending:0,running:0,done:0,failed:0,rows:0});by[j.stage][j.status]=j.n;by[j.stage].rows+=j.rows});
  const grid=$('jobs'), st=Object.values(by);
  if(!st.length){grid.innerHTML='<div class="card">No bread thrown yet. Run <code>pipeline.py seed …</code></div>';return}
  grid.querySelector(':scope > .card:not([data-stage])')?.remove();
  st.forEach(s=>{let c=jobCards[s.stage];
    if(!c){c=document.createElement('div');c.className='card';c.dataset.stage=s.stage;c.innerHTML=`<h3><span class="nm"></span><span class="muted rw"></span></h3><div class="crumbs"></div><div class="muted st"></div><div class="bar"><i></i></div>`;grid.appendChild(c);jobCards[s.stage]=c}
    const all=s.pending+s.running+s.done+s.failed;
    c.classList.toggle('hot',s.running>0);
    c.querySelector('.nm').textContent=s.stage;c.querySelector('.rw').textContent=fmt(s.rows)+' rows';
    const cr=c.querySelector('.crumbs'),want=Math.min(s.pending,12);
    if(cr.dataset.n!==s.pending+'/'+s.running){cr.dataset.n=s.pending+'/'+s.running;cr.innerHTML=Array.from({length:want},(_,i)=>`<span class="b" style="animation-delay:${-i*.17}s">🍞</span>`).join('')+(s.pending>12?`<span class="muted"> +${s.pending-12}</span>`:'')+(s.running?' <span class="b">🏊</span>'.repeat(Math.min(s.running,4)):'')}
    c.querySelector('.st').innerHTML=`🍞 ${s.pending} waiting · 🏊 ${s.running} paddling · ✅ ${s.done} eaten · 💀 ${s.failed} spat out`;
    c.querySelector('.bar i').style.width=(all?s.done/all*100:0)+'%';});
}
function renderNews(d){
  const ev=d.recent||[], ids=ev.map(e=>e.job+'|'+e.at+'|'+e.status);
  if(seen===null){seen=new Set(ids)}
  else ev.forEach((e,i)=>{if(seen.has(ids[i]))return;seen.add(ids[i]);
    const t=(d.stage_tables[e.stage]||[])[0], el=t&&duckEls[t];
    if(!el)return;
    if(e.status==='done'){fx(el,'plus',`+${fmt(e.rows)} ${shortKey(e.job,e.stage)}`,2200);fx(el,'splash','',900)}
    else{fx(el,'plus bad',e.status==='failed'?'💀 spat out':'🤢 retrying',2200);el.classList.remove('shake');void el.offsetWidth;el.classList.add('shake');say(el,pick(QUIPS.sick))}});
  const items=ev.slice(0,12).map(e=>e.status==='done'?`🦆 ${e.stage} ${shortKey(e.job,e.stage)} ate ${fmt(e.rows)} rows (${ago(e.at)})`:e.status==='failed'?`💀 ${e.stage} ${shortKey(e.job,e.stage)} spat it out (${ago(e.at)})`:`🤢 ${e.stage} ${shortKey(e.job,e.stage)} retry #${e.attempts} (${ago(e.at)})`);
  const text='📰 Duck News: '+(items.length?items.join('   ·   '):'nothing has happened. ever.');
  const n=$('news');if(n.dataset.t!==text){n.dataset.t=text;n.textContent=text;n.style.setProperty('--tdur',Math.max(20,text.length/7)+'s')}
}
function render(d){
  const tables=d.tables||[];
  const total=tables.reduce((s,t)=>s+(+t.rows||0),0);
  const pct=6+(total?Math.min(1,Math.log10(total+1)/Math.log10(TARGET)):0)*84;
  $('water').style.height=pct+'%';
  const tb=$('total');tb.textContent=fmt(total);
  if(prevTotal!==null&&total>prevTotal){tb.classList.remove('tick');void tb.offsetWidth;tb.classList.add('tick')}
  $('depth').textContent=[...LEVELS].reverse().find(([n])=>total>=n)[1];
  STAGE_SRC=d.stage_source||STAGE_SRC;
  renderPond(d,pct);renderWorkers(d,pct);renderJobs(d);renderNews(d);renderSystem(d);renderSpeed(d);
  const run=(d.running||[]).length, nw=(d.workers||[]).length;
  const pend=(d.jobs||[]).filter(j=>j.status==='pending').reduce((s,j)=>s+j.n,0), fail=(d.jobs||[]).filter(j=>j.status==='failed').reduce((s,j)=>s+j.n,0);
  document.body.classList.toggle('busy',run>0);
  $('mood').innerHTML=[nw?`🐥 ${nw} duckling${nw>1?'s':''} on duty`:'😴 no workers in the pond',run?`🍞 ${run} job${run>1?'s':''} being eaten`:'',
    pend?`🍞 ${pend} jobs of bread floating`:'🧘 bread queue empty',fail?`💀 ${fail} jobs spat out`:'',d.lake_error?`⚠️ can't see the lake: ${esc(d.lake_error)}`:'']
    .filter(Boolean).map(s=>`<span class="pill">${s}</span>`).join('')
    +(d.check_data&&!d.check_data.ok?`<a class="pill hb" href="issues" title="data/check_data_last.json (heartbeat.py)">🚨 ${esc(d.check_data.reason)}</a>`:'');
  $('tag').textContent=!total&&!run?'The pond is empty. The ducks are judging you.':run?'FEEDING FRENZY. Ducks are stuffing the lake.':pend&&!nw?'Bread is waiting and nobody is swimming. Start a worker, you monster.':pend?'Ducklings are circling the bread…':'The pond is calm. Suspiciously calm.';
  const max=Math.max(1,...tables.map(t=>+t.rows||0));
  $('tables').innerHTML=tables.slice().sort((a,b)=>b.rows-a.rows).map(t=>{
    const n=+t.rows||0,was=prevRows[t.table],delta=was!==undefined&&n>was?` <span style="color:var(--good)">+${fmt(n-was)}</span>`:'';
    const hot=duckEls[t.table]?.classList.contains('eating');
    return `<div class="card ${hot?'hot':''}"><h3>${esc(t.table)}<span class="chip ${t.source}">${t.source}</span></h3>
    <div class="big">${fmt(n)}${delta}</div>
    <div class="muted">${t.from?`${esc(t.from)} → ${esc(t.to)}`:(n?'no dates, just vibes':'empty nest 🥚')}</div>
    <div class="bar"><i style="width:${n?Math.max(3,Math.log10(n+1)/Math.log10(max+1)*100):0}%"></i></div></div>`}).join('');
  const errs=d.errors||[];$('errh').style.display=errs.length?'':'none';
  $('errors').innerHTML=errs.map(e=>`<div class="card err"><h3>${esc(e.stage)}<span class="chip other">${esc(e.status)}</span></h3><div class="muted">${esc(e.job)}</div><code>${esc((e.error||'').slice(0,300))}</code></div>`).join('');
  if(tables.length){prevRows=Object.fromEntries(tables.map(t=>[t.table,+t.rows||0]));prevTotal=total}
  $('ts').textContent='updated '+new Date().toLocaleTimeString();
}
let busy=false;
async function tick(){if(busy)return;busy=true;try{render(await (await fetch('api/status')).json())}catch(e){$('tag').textContent='🦆💥 lost contact with the pond: '+e}finally{busy=false}}
tick();setInterval(tick,2000);
/*HEALTH_JS*/
</script></body></html>'''
PAGE = (PAGE.replace('/*HEALTH_CSS*/', duckpond_health.CSS).replace('<!--HEALTH_TOP-->', duckpond_health.TOP)
        .replace('<!--HEALTH_MID-->', duckpond_health.MID).replace('/*HEALTH_JS*/', duckpond_health.JS))


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument('--host', default='0.0.0.0')
    p.add_argument('--port', type=int, default=8765)
    a = p.parse_args()
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f'🦆 Duck Pond on http://{a.host}:{a.port}  (Ctrl+C to stop)', flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
