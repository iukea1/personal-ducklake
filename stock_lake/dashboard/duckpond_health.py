"""Duck Pond home-page health panels, all read-only:

    /api/health/fresh     "Fresh?" board: one row per contracts.FRESHNESS table (the SQL check_data.py runs)
    /api/health/cron      morning / option_snapshots / nightly / weekly runs, parsed from data/logs/<name>.log; a run is
                          running while its scripts/<name>.sh runs or its Dagster job has an active run
    /api/health/coverage  rows per session for the daily and minute tables over the last 60 final sessions
    /api/health/box       RAM, swap, disk and the biggest processes on this host

The lake panels run in a background thread over duckpond's read-only lake and are cached (FRESH_TTL, COVERAGE_TTL),
so a page load never waits on the lake. Nothing here writes or signals anything.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import os
import pwd
import re
import shutil
import threading
import time
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb

from stock_lake.core import contracts
from stock_lake.ingest import heartbeat
from stock_lake.ops import dagster_state

if TYPE_CHECKING:
    from collections.abc import Callable

    from stock_lake.dashboard.duckpond_lake import Inspector

ET = ZoneInfo('America/New_York')
FRESH_TTL = 300  # seconds; the board's queries take ~10 s in all
COVERAGE_TTL = 900
WINDOW = 60  # sessions in the coverage heatmap
# check_data.py skips a check whose table, column or view doesn't exist yet (its MISSING)
MISSING = (duckdb.CatalogException, duckdb.BinderException, duckdb.InvalidInputException)


def _jsonable(v: Any):
    if isinstance(v, datetime):
        return v.astimezone(ET).strftime('%Y-%m-%d %H:%M ET') if v.tzinfo else v.isoformat(sep=' ')
    if isinstance(v, date):
        return v.isoformat()
    return v


class Cached:
    """A value computed by fn() in a background thread: get() never blocks on it. It refreshes once the value is
    older than ttl; errors are kept next to the last good value."""

    def __init__(self, fn: Callable[[], Any], ttl: float):
        self.fn, self.ttl, self.lock = fn, ttl, threading.Lock()
        self.value, self.at, self.error, self.running = None, 0.0, None, False

    def _run(self):
        t = time.time()
        try:
            value, error = self.fn(), None
        except Exception as e:  # keep the last good value
            value, error = self.value, f'{type(e).__name__}: {e}'[:400]
        with self.lock:
            self.value, self.error, self.running = value, error, False
            self.at, self.seconds = time.time(), round(time.time() - t, 2)

    def get(self):
        with self.lock:
            if not self.running and time.time() - self.at > self.ttl:
                self.running = True
                threading.Thread(target=self._run, daemon=True).start()
            return {'data': self.value, 'error': self.error, 'computed_at': self.at or None,
                    'seconds': getattr(self, 'seconds', None), 'refreshing': self.running, 'ttl': self.ttl}


# -- Fresh? board -------------------------------------------------------------------------------------------------

def freshness_rows(cur: duckdb.DuckDBPyConnection):
    """Every FRESHNESS table with its newest value and status. The SQL is contracts.freshness_check()'s, built with
    a lag that never filters (sessions: -1, days: 0), so each check returns its row; the status then applies the
    check's own predicate (behind > max_lag, age > max_lag days), so 'stale' here == a failing check in check_data."""
    out = []
    for table, (column, basis, max_lag) in contracts.FRESHNESS.items():
        row = {'table': table, 'column': column, 'basis': basis, 'max_lag': max_lag}
        _, _, sql = contracts.freshness_check(table, column, basis, -1 if basis == 'sessions' else 0)
        t = time.time()
        try:
            got = cur.execute(sql).fetchone()
        except MISSING as e:
            row.update(status='skip', note=f'not created yet: {str(e).splitlines()[0][:100]}')
            out.append(row)
            continue
        except duckdb.Error as e:
            row.update(status='stale', note=f'check failed: {type(e).__name__}: {str(e).splitlines()[0][:140]}')
            out.append(row)
            continue
        row['seconds'] = round(time.time() - t, 2)
        if basis == 'sessions':
            if got is None:  # cannot happen with lag -1; treat as fresh like the check would
                row.update(status='fresh')
            else:
                newest, last_final, behind = got
                row.update(newest=_jsonable(newest), expected=_jsonable(last_final), behind=behind)
                row['status'] = ('stale' if newest is None or behind > max_lag else
                                 'limit' if max_lag and behind == max_lag else 'fresh')
        else:
            newest, age = got if got else (None, None)
            days = age.total_seconds() / 86400 if age is not None else None
            row.update(newest=_jsonable(newest), age_days=round(days, 1) if days is not None else None)
            row['status'] = ('stale' if newest is None or days > max_lag else
                             'limit' if days > 0.8 * max_lag else 'fresh')
        if row.get('newest') is None and row['status'] == 'stale':
            row['note'] = 'empty'
        out.append(row)
    order = {'stale': 0, 'limit': 1, 'skip': 2, 'fresh': 3}
    return sorted(out, key=lambda r: (order[r['status']], r['table']))


# -- coverage heatmap ---------------------------------------------------------------------------------------------

# table -> day column; *_at columns (TIMESTAMPTZ load/publish times) count on their ET date
COVERAGE = {
    'prices': 'trade_date', 'option_bars': 'trade_date', 'index_prices': 'trade_date', 'iv_daily': 'trade_date',
    'options_eod': 'session_date', 'option_contract_observations': 'observed_at', 'news': 'created_at',
    'option_bars_1m': 'session_date', 'stock_bars_1m': 'session_date',
    'option_intraday_daily': 'session_date', 'stock_bars_1h': 'session_date',
}


def coverage(cur: duckdb.DuckDBPyConnection):
    """Rows per session for COVERAGE over the last WINDOW final sessions: one date-filtered count(*) per table
    (measured 2026-11-29: ~0.3-3 s each on prod, option_bars ~3 s, the minute tables < 1 s: they are partitioned
    by month and their files carry session_date stats). Exact counts, never estimates. A cell is 'gap' (0 rows),
    'thin' (< 50% of the table's median non-zero count in the window) or 'ok'; a 0 in the newest max_lag sessions
    of a FRESHNESS table is 'due' (not expected yet)."""
    sessions = [d for (d,) in cur.execute(f'''SELECT trade_date FROM lake.sessions WHERE trade_date <= {contracts._LAST_FINAL}
                                             ORDER BY 1 DESC LIMIT {WINDOW}''').fetchall()][::-1]
    if not sessions:
        return {'sessions': [], 'tables': []}
    index = {d: i for i, d in enumerate(sessions)}
    tables = []
    for table, column in COVERAGE.items():
        day = f"({column} AT TIME ZONE 'America/New_York')::DATE" if column.endswith('_at') else column
        t = time.time()
        entry = {'table': table, 'column': column}
        try:
            got = cur.execute(f'SELECT {day} AS d, count(*) FROM lake.{table} WHERE {column} >= ?::DATE - 1 '
                              'GROUP BY 1', [sessions[0]]).fetchall()
        except duckdb.Error as e:
            entry['error'] = f'{type(e).__name__}: {str(e).splitlines()[0][:140]}'
            tables.append(entry)
            continue
        counts = [0] * len(sessions)
        for d, n in got:
            if d in index:
                counts[index[d]] = n
        nonzero = sorted(n for n in counts if n)
        median = nonzero[len(nonzero) // 2] if nonzero else 0
        spec = contracts.FRESHNESS.get(table)
        due = spec[2] if spec and spec[1] == 'sessions' else 0
        states = ['ok' if n >= 0.5 * median else 'thin' if n else ('due' if i >= len(counts) - due else 'gap')
                  for i, n in enumerate(counts)]
        entry.update(counts=counts, states=states, median=median, seconds=round(time.time() - t, 2),
                     gaps=states.count('gap'), thin=states.count('thin'))
        tables.append(entry)
    return {'sessions': [d.isoformat() for d in sessions], 'tables': tables}


# -- cron runs ----------------------------------------------------------------------------------------------------

TS = r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d'
STEP = re.compile(rf'^== (?:({TS}) )?(.+?) exit (\d+)\s*$')
MARK = re.compile(rf'^== ({TS}) (.*)$')
CRON = {  # log name -> start marker, end markers (regex on the text after '== <ts> '), schedule, max hours between
    'morning': ('morning refresh', r'check_data --quick exit \d+', 'weekdays 09:05 ET', None),
    'option_snapshots': ('snapshots for', None, 'weekdays 15:30 ET', None),
    'nightly': ('nightly minute bars', r'nightly done', 'weekdays 21:05 ET', None),
    # 'weekly run stopped by its 48 h cap' (weekly.sh) or 'weekly run stopped' (the Dagster job, terminated)
    'weekly': ('weekly refresh', r'check_data --quick exit \d+|weekly run stopped.*', 'Saturday 06:05 ET', 7 * 24 + 8),
}
TAIL_BYTES = 768 * 1024
DAGSTER_TTL = 15  # seconds; the cron card polls
DAGSTER_SLACK = 120  # a Dagster run owns a log run that starts at most this long before the run's startTime


def _tail_lines(path: str | Path, size: int = TAIL_BYTES):
    with open(path, 'rb') as f:
        f.seek(0, 2)
        end = f.tell()
        f.seek(max(0, end - size))
        lines = f.read().decode(errors='replace').splitlines()
    return lines[1:] if end > size else lines  # the first line may be cut


def _script_pid(script: str):
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            argv = open(f'/proc/{pid}/cmdline', 'rb').read().decode(errors='replace').split('\0')
        except OSError:
            continue
        if any(a.endswith(f'scripts/{script}.sh') for a in argv):
            return int(pid)
    return None


def _dagster_run(name: str, runs: list[dict[str, Any]] | None = None):
    """The active Dagster run of cron job `name` (log name: morning, nightly, weekly, option_snapshots), else None."""
    runs = dagster_state.active_runs(ttl=DAGSTER_TTL) if runs is None else runs
    return dagster_state.cron_jobs_running(runs).get(name)


def _running(script: str, runs: list[dict[str, Any]] | None = None):
    """(pid of scripts/<script>.sh or None, its active Dagster run or None)."""
    return _script_pid(script), _dagster_run(script, runs)


def _owns(run: dict[str, Any] | None, log_start: float):
    """True if a STARTED Dagster run wrote the log run starting at log_start (a queued run has written nothing yet)."""
    return bool(run and run.get('start') and log_start >= run['start'] - DAGSTER_SLACK)


def _epoch(ts: str):
    return datetime.fromisoformat(ts).timestamp()


def parse_runs(lines: list[str], start_marker: str, end_re: str | None):
    """Split a cron log into runs: [{start, end, steps:[(line, exit)], failed_jobs, errors, lines}]."""
    runs = []
    for line in lines:
        m = MARK.match(line)
        if m and m[2].startswith(start_marker):
            runs.append({'start': _epoch(m[1]), 'title': m[2], 'end': None, 'failing': [], 'lines': []})
        if not runs:
            continue
        run = runs[-1]
        run['lines'].append(line)
        if m and end_re and re.fullmatch(end_re, m[2]):
            run['end'] = _epoch(m[1])
        s = STEP.match(line)
        if s and s[3] != '0':
            run['failing'].append(line.strip())
        elif line.startswith(('FAILED ', 'Traceback')) or line.startswith(' ERROR  '):
            run['failing'].append(line.strip()[:240])
    return runs


def cron_runs(root: str | Path, now: float | None = None, dagster_runs: list[dict[str, Any]] | None = None):
    now = now or time.time()
    if dagster_runs is None:
        dagster_runs = dagster_state.active_runs(ttl=DAGSTER_TTL)
    out = []
    for name, (start, end_re, schedule, max_hours) in CRON.items():
        path = Path(root) / 'logs' / f'{name}.log'
        item = {'name': name, 'schedule': schedule, 'log': f'data/logs/{name}.log'}
        try:
            runs, mtime = parse_runs(_tail_lines(path), start, end_re), path.stat().st_mtime
        except OSError:
            item.update(status='missing', note='no log yet')
            out.append(item)
            continue
        if not runs:
            item.update(status='missing', note='no run in the log tail')
            out.append(item)
            continue
        pid, dag = _running(name, dagster_runs)
        live = bool(pid) or _owns(dag, runs[-1]['start'])
        hist = []
        for i, r in enumerate(runs):
            last = i == len(runs) - 1
            if last and live:
                status, end = 'running', None
            elif r['failing']:
                status, end = 'failed', r['end']
            elif end_re and r['end'] is None:
                status, end = 'failed', None
                r['failing'].append('no end marker and the script is not running: it died or was killed')
            else:
                status, end = 'ok', r['end']
            if end is None and not end_re and not (last and live):  # option_snapshots logs no end marker
                end = mtime if last else None
            hist.append({'start': r['start'], 'end': end, 'status': status, 'failing': r['failing'][-12:],
                         'title': r['title']})
        last = hist[-1]
        limit = max_hours or heartbeat.max_age_hours(datetime.fromtimestamp(now).astimezone(ET))
        item.update(last, pid=pid, dagster_run=dag['run_id'] if dag else None,
                    dagster_status=dag['status'] if dag else None, history=[h['status'] for h in hist[-10:]],
                    duration=round(((last['end'] or now) - last['start'])),
                    overdue=(now - last['start']) / 3600 > limit, max_hours=limit,
                    tail=runs[-1]['lines'][-60:])
        out.append(item)
    return out


# -- box health ---------------------------------------------------------------------------------------------------

PROC_NAMES = re.compile(r'python|^uv$|uvx|node|duckdb|claude|bun|deno|pyright')
SECRET_ARG = re.compile(r'(key|token|secret|passw|auth|credential|bearer)', re.I)
SECRET_VALUE = re.compile(r'^[A-Za-z0-9+_\-]{24,}={0,2}$')  # a bare long opaque token
HOME = str(Path.home())


def meminfo():
    m = {}
    for line in open('/proc/meminfo'):
        k, v = line.split(':', 1)
        m[k] = int(v.split()[0]) * 1024
    return m


def safe_cmd(argv: list[str], root: str | Path | None = None):
    """A short command line with anything that looks like a credential replaced by ***."""
    out, hide = [], False
    for a in argv:
        if hide:
            out.append('***')
            hide = False
            continue
        if a.startswith('-') and SECRET_ARG.search(a.split('=', 1)[0]):
            if '=' in a:
                a = a.split('=', 1)[0] + '=***'
            else:
                hide = True
        elif '=' in a and SECRET_ARG.search(a.split('=', 1)[0]):
            a = a.split('=', 1)[0] + '=***'
        elif SECRET_VALUE.match(a) and re.search(r'\d', a) and re.search(r'[A-Za-z]', a):
            a = '***'
        out.append(a)
    text = ' '.join(out)
    for prefix in filter(None, (str(root) + '/' if root else None, HOME + '/')):
        text = text.replace(prefix, '' if prefix != HOME + '/' else '~/')
    return text[:160]


def processes(root: str | Path, limit: int = 10):
    try:
        btime = next(int(l.split()[1]) for l in open('/proc/stat') if l.startswith('btime'))
    except (OSError, StopIteration):
        btime = None
    hz, now, users, out = os.sysconf('SC_CLK_TCK'), time.time(), {}, []
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            argv = [a for a in open(f'/proc/{pid}/cmdline', 'rb').read().decode(errors='replace').split('\0') if a]
            status = open(f'/proc/{pid}/status').read()
            stat = open(f'/proc/{pid}/stat').read()
        except OSError:
            continue
        if not argv or not PROC_NAMES.search(Path(argv[0]).name):
            continue
        rss = re.search(r'VmRSS:\s+(\d+)', status)
        if not rss:
            continue
        uid = int(re.search(r'Uid:\s+(\d+)', status)[1])
        if uid not in users:
            try:
                users[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                users[uid] = str(uid)
        started = btime + int(stat.rsplit(')', 1)[1].split()[19]) / hz if btime else None
        out.append({'pid': int(pid), 'user': users[uid], 'rss_mb': round(int(rss[1]) / 1024),
                    'age_s': round(now - started) if started else None, 'cmd': safe_cmd(argv, Path(root).parent)})
    out.sort(key=lambda p: -p['rss_mb'])
    for p in out:
        p['stale'] = bool(p['age_s'] and p['age_s'] > 7 * 86400 and p['rss_mb'] > 1024)
    return out[:limit], len(out), sum(p['rss_mb'] for p in out)


def box(root: str | Path):
    m = meminfo()
    avail = m.get('MemAvailable', 0)
    gb = 1024 ** 3
    disks = []
    for label, p in (('data dir', Path(root)), ('/', Path('/'))):
        try:
            u = shutil.disk_usage(p if p.exists() else p.parent)
        except OSError:
            continue
        dev = os.stat(p if p.exists() else p.parent).st_dev
        if any(d['dev'] == dev for d in disks):
            continue
        disks.append({'label': label, 'path': str(p), 'dev': dev, 'total_gb': round(u.total / gb, 1),
                      'free_gb': round(u.free / gb, 1), 'used_pct': round(100 * u.used / u.total, 1)})
    procs, n, total_mb = processes(root)
    flagged = [p for p in procs if p['stale']]
    status = 'red' if avail < 4 * gb else 'amber' if avail < 8 * gb else 'green'
    return {'mem': {'total_gb': round(m['MemTotal'] / gb, 1), 'available_gb': round(avail / gb, 1),
                    'swap_total_gb': round(m.get('SwapTotal', 0) / gb, 1),
                    'swap_used_gb': round((m.get('SwapTotal', 0) - m.get('SwapFree', 0)) / gb, 1)},
            'status': status, 'disks': [{k: v for k, v in d.items() if k != 'dev'} for d in disks],
            'procs': procs, 'proc_count': n, 'proc_rss_mb': total_mb, 'stale': len(flagged),
            'load': os.getloadavg(), 'cpus': os.cpu_count(), 'now': time.time()}


class Health:
    """The /api/health/* routes. inspect: duckpond_lake.Inspector (read-only lake); root: duckpond's data dir."""

    def __init__(self, inspect: Inspector, root: str | Path):
        self.root = root
        self.fresh = Cached(lambda: {'rows': inspect.run(freshness_rows)}, FRESH_TTL)
        self.cover = Cached(lambda: inspect.run(coverage), COVERAGE_TTL)

    def api(self, path: str, q: dict[str, list[str]]):
        if path == '/api/health/fresh':
            return {**self.fresh.get(), 'check_data': heartbeat.status(self.root)}
        if path == '/api/health/coverage':
            return self.cover.get()
        if path == '/api/health/cron':
            return {'runs': cron_runs(self.root), 'now': time.time()}
        if path == '/api/health/box':
            return box(self.root)
        raise KeyError(path)


# -- home-page fragments (spliced into duckpond.PAGE) ------------------------------------------------------------

CSS = r'''
.health{display:grid;grid-template-columns:5fr 3fr;gap:14px;margin-top:14px}
@media (max-width:860px){.health{grid-template-columns:1fr}}
.health .card,.hcard{min-width:0}
.st{display:inline-block;font-size:12px;font-weight:700;border:2px solid currentColor;border-radius:99px;padding:0 7px;white-space:nowrap}
.st.green{color:#11692a;background:#dcf5e1}.st.amber{color:#8a5300;background:#fff1cc}.st.red{color:#a5261b;background:#ffe3e3}.st.grey{color:#5d587a;background:#eeecf5}
.fresh-box{max-height:390px;overflow:auto;margin-top:6px}
table.fresh{width:100%;border-collapse:collapse;font-size:13px}
table.fresh th{position:sticky;top:0;background:var(--card);text-align:left;font-size:12px;color:var(--muted);padding:3px 6px;border-bottom:2px solid var(--line)}
table.fresh td{padding:3px 6px;border-bottom:2px dashed #2b235022;white-space:nowrap}
table.fresh td.n{text-align:right}
@media (max-width:600px){table.fresh .x,table.fresh .st .t{display:none}table.fresh td.tb,table.fresh td.nw{white-space:normal}table.fresh td{padding:3px 3px}}
.cronrow{border-bottom:2px dashed #2b235022;padding:6px 0}
.cronrow:last-child{border-bottom:none}
.cronrow b{font-size:15px}
.cronrow code,.fail code{display:block;font-size:12px;white-space:pre-wrap;word-break:break-word;color:var(--bad)}
.cronrow details summary{cursor:pointer;font-size:12px;color:var(--muted)}
.cronrow pre{max-height:260px;overflow:auto;font-size:11px;background:#fff;border:2px solid var(--line);border-radius:8px;padding:6px;margin:4px 0 0;white-space:pre-wrap;word-break:break-all;color:#2b2350}
.hist{display:inline-flex;gap:2px;vertical-align:middle;margin-left:4px}
.hist i{display:inline-block;width:13px;height:13px;border-radius:3px;font-size:9px;line-height:13px;text-align:center;font-style:normal;color:#fff;font-weight:700}
.hist i.ok{background:#1a9e3a}.hist i.failed{background:#c0392b}.hist i.running{background:#1f7fd1}
.hm{display:grid;gap:2px;align-items:center;min-width:max-content}
.hm .lab{position:sticky;left:0;background:var(--card);font-size:12px;padding-right:6px;white-space:nowrap;z-index:1}
.hm .day{font-size:10px;color:var(--muted);white-space:nowrap;overflow:visible;height:14px}
.c{display:inline-block;width:11px;height:18px;border-radius:3px;font-size:10px;line-height:18px;text-align:center;color:#fff;font-weight:700;font-style:normal}
.hm .c{cursor:pointer}
.c.ok{background:#1a9e3a}
.c.thin{background:repeating-linear-gradient(45deg,#ffbf00 0 3px,#fff1cc 3px 6px);color:#8a5300}
.c.gap{background:#c0392b}
.c.due{border:2px dashed var(--muted);background:transparent}
.hm .c:hover{outline:2px solid var(--line)}
.legend span{display:inline-flex;align-items:center;gap:4px;margin-right:12px}
.meter{height:16px;border:2px solid var(--line);border-radius:99px;background:#fff;overflow:hidden;margin:3px 0 6px}
.meter i{display:block;height:100%;background:#1a9e3a}.meter i.amber{background:#ffbf00}.meter i.red{background:#c0392b}
.boxgrid{display:grid;grid-template-columns:1fr 2fr;gap:14px}
@media (max-width:860px){.boxgrid{grid-template-columns:1fr}}
table.procs{width:100%;border-collapse:collapse;font-size:12px}
table.procs th{text-align:left;color:var(--muted);padding:2px 5px;border-bottom:2px solid var(--line)}
table.procs td{padding:2px 5px;border-bottom:2px dashed #2b235022;white-space:nowrap}
table.procs td.cmd{white-space:normal;word-break:break-all;min-width:220px;font-family:ui-monospace,monospace;font-size:11px}
table.procs tr.stale td{background:#fff1cc}
@media (max-width:600px){table.procs .u{display:none}table.procs td.cmd{min-width:150px}}
@media (prefers-color-scheme:dark){.st.green{background:#163d22;color:#7fe39a}.st.amber{background:#4a3a10;color:#ffd77a}.st.red{background:#4a1f2a;color:#ff9c90}.st.grey{background:#38335c;color:#cfc9ee}.meter{background:#1b1638}.cronrow pre{background:#1b1638;color:#f3eeff}table.procs tr.stale td{background:#4a3a10}.cronrow code,.fail code{color:#ff9c90}}
'''

TOP = r'''<div class="health">
    <div class="card"><h3>🧊 Fresh? <span class="muted" id="freshat">checking the lake…</span></h3>
      <div class="muted" id="freshsum"></div>
      <div class="fresh-box"><table class="fresh" id="fresh"></table></div></div>
    <div class="card"><h3>⏰ Cron runs <span class="muted" id="cronat"></span></h3><div id="cron" class="muted">reading the logs…</div></div>
  </div>'''

MID = r'''<div class="card hcard" style="margin-top:14px"><h3>🖥️ Box health <span id="boxst"></span></h3><div id="box" class="muted">reading /proc…</div></div>
  <h2>🗓️ Coverage: rows per session <span class="muted" id="covat"></span></h2>
  <div class="card hcard"><div class="legend muted" id="covlegend"></div><div class="scroll" style="margin-top:6px"><div id="cover" class="muted">counting rows…</div></div>
    <div class="muted" id="covsel" style="min-height:1.3em;margin-top:6px">hover or tap a cell for its row count</div></div>'''

JS = r'''
const ST={fresh:['green','✅ on time'],limit:['amber','⚠️ at the limit'],stale:['red','⛔ stale'],skip:['grey','➖ skipped']};
const badge=(cls,txt)=>`<span class="st ${cls}">${txt}</span>`;
const sbadge=(cls,txt)=>{const [i,...w]=txt.split(' ');return `<span class="st ${cls}">${i}<span class="t"> ${w.join(' ')}</span></span>`};
const etTime=s=>s?new Date(s*1000).toLocaleString('en-US',{timeZone:'America/New_York',weekday:'short',month:'short',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false})+' ET':'—';
const agoS=s=>{const d=Date.now()/1000-s;return d<90?Math.round(d)+'s ago':d<5400?Math.round(d/60)+'m ago':d<172800?(d/3600).toFixed(1)+'h ago':(d/86400).toFixed(1)+'d ago'};
const durS=s=>s==null?'—':s<90?s+'s':s<5400?Math.round(s/60)+'m':(s/3600).toFixed(1)+'h';
async function getJSON(u){const r=await fetch(u);if(!r.ok)throw new Error(u+' HTTP '+r.status);return r.json()}
async function pollFresh(){let wait=60000;try{const d=await getJSON('api/health/fresh');const rows=d.data?.rows;
  if(!rows){$('freshat').textContent=d.error?'⚠️ '+d.error:'checking the lake…';wait=4000;return}
  const n=k=>rows.filter(r=>r.status===k).length;
  $('freshat').textContent=`checked ${agoS(d.computed_at)} (${d.seconds}s)${d.refreshing?' · rechecking…':''}`;
  const hb=d.check_data||{};
  $('freshsum').innerHTML=[badge('green','✅ '+n('fresh')+' on time'),badge('amber','⚠️ '+n('limit')+' at the limit'),badge('red','⛔ '+n('stale')+' stale'),n('skip')?badge('grey','➖ '+n('skip')+' skipped'):''].join(' ')
    +`<div style="margin-top:4px">Same SQL as <code>check_data.py --quick</code> (contracts.FRESHNESS); ⛔ here = a failing check there. Its last run: ${hb.finished_at?`${esc(hb.mode||'')} ${agoS(Date.parse(hb.finished_at)/1000)}, exit ${esc(hb.exit_code)}${(hb.failing||[]).length?`, ${hb.failing.length} failing`:''}`:esc(hb.reason||'unknown')}</div>`
    +(d.error?`<div class="fail"><code>last refresh failed: ${esc(d.error)}</code></div>`:'');
  $('fresh').innerHTML='<tr><th>status</th><th>table</th><th>newest</th><th class="x">expected</th><th title="final sessions after the newest value (or its age in days), and the most the check allows">behind (max)</th></tr>'+rows.map(r=>{
    const [cls,txt]=ST[r.status];const ses=r.basis==='sessions';
    return `<tr title="${esc(r.table)}.${esc(r.column)}${r.note?' · '+esc(r.note):''}"><td>${sbadge(cls,txt)}</td><td class="tb"><b>${esc(r.table).replace(/_/g,'_<wbr>')}</b></td><td class="nw">${esc(r.newest??(r.note||'—'))}</td>
    <td class="x">${ses?esc(r.expected??'—'):`≤ ${r.max_lag} d old`}</td><td class="n">${ses?`${r.behind??'—'} ses (${r.max_lag})`:`${r.age_days??'—'} d (${r.max_lag})`}</td></tr>`}).join('');
}catch(e){$('freshat').textContent='⚠️ '+e;wait=15000}finally{setTimeout(pollFresh,wait)}}
const CRONST={ok:['green','✅ OK'],failed:['red','❌ failed'],running:['amber','🔄 running'],missing:['grey','➖ no runs']};
const cronOpen=new Set();let cronKey='';
async function pollCron(){try{const d=await getJSON('api/health/cron');const key=JSON.stringify(d.runs);
  $('cronat').textContent='logs read '+new Date().toLocaleTimeString();
  if(key===cronKey)return;cronKey=key;
  $('cron').classList.remove('muted');
  $('cron').innerHTML=d.runs.map(r=>{const [cls,txt]=CRONST[r.status]||['grey',r.status];
    return `<div class="cronrow"><b>${esc(r.name)}</b> ${badge(cls,txt)}${r.overdue?' '+badge('amber','⏰ overdue'):''}
    <span class="hist" title="last ${(r.history||[]).length} runs, oldest first">${(r.history||[]).map(h=>`<i class="${h}" title="${h}">${h==='ok'?'✓':h==='failed'?'✗':'…'}</i>`).join('')}</span>
    <div class="muted">${esc(r.schedule)}${r.start?` · started ${etTime(r.start)} (${agoS(r.start)}) · ${r.status==='running'?'running for':'took'} ${durS(r.duration)}${r.pid?' · pid '+r.pid:''}${r.dagster_run?' · dagster run '+esc(r.dagster_run.slice(0,8))+(r.dagster_status!=='STARTED'?' ('+esc(r.dagster_status)+')':''):''}`:' · '+esc(r.note||'')}</div>
    ${(r.failing||[]).map(l=>`<code>${esc(l)}</code>`).join('')}
    ${r.tail?`<details data-name="${esc(r.name)}" ${cronOpen.has(r.name)?'open':''}><summary>log tail (${esc(r.log)})</summary><pre>${esc(r.tail.join('\n'))}</pre></details>`:''}</div>`}).join('');
  $('cron').querySelectorAll('details').forEach(el=>el.addEventListener('toggle',()=>el.open?cronOpen.add(el.dataset.name):cronOpen.delete(el.dataset.name)));
}catch(e){$('cronat').textContent='⚠️ '+e}finally{setTimeout(pollCron,60000)}}
const gb=x=>x>=10?x.toFixed(0):x.toFixed(1);
const ageS=s=>s==null?'—':s<3600?Math.round(s/60)+'m':s<172800?(s/3600).toFixed(1)+'h':(s/86400).toFixed(1)+'d';
async function pollBox(){try{const d=await getJSON('api/health/box'),m=d.mem;
  const [cls,txt]={green:['green','✅ RAM ok'],amber:['amber','⚠️ RAM under 8 GB'],red:['red','⛔ RAM under 4 GB']}[d.status];
  $('boxst').innerHTML=badge(cls,txt)+(d.stale?' '+badge('amber',`⚠️ ${d.stale} old process${d.stale>1?'es':''} > 1 GB`):'');
  const usedPct=100-m.available_gb/m.total_gb*100;
  $('box').classList.remove('muted');
  $('box').innerHTML=`<div class="boxgrid"><div>
    <div><b>RAM</b> ${gb(m.available_gb)} GB available of ${gb(m.total_gb)} GB</div><div class="meter"><i class="${d.status==='green'?'':d.status}" style="width:${usedPct.toFixed(0)}%"></i></div>
    <div><b>Swap</b> ${gb(m.swap_used_gb)} GB used of ${gb(m.swap_total_gb)} GB</div><div class="meter"><i class="${m.swap_used_gb>m.swap_total_gb*.8?'amber':''}" style="width:${m.swap_total_gb?(m.swap_used_gb/m.swap_total_gb*100).toFixed(0):0}%"></i></div>
    ${d.disks.map(k=>`<div><b>Disk</b> ${esc(k.label)}: ${gb(k.free_gb)} GB free of ${gb(k.total_gb)} GB${k.free_gb<10?' ⛔':k.free_gb<25?' ⚠️':''}</div><div class="meter"><i class="${k.free_gb<10?'red':k.free_gb<25?'amber':''}" style="width:${k.used_pct}%"></i></div>`).join('')}
    <div class="muted">load ${d.load.map(x=>x.toFixed(1)).join(' / ')} on ${d.cpus} CPUs · ${d.proc_count} python/node/claude processes hold ${gb(d.proc_rss_mb/1024)} GB</div></div>
    <div class="scroll"><table class="procs"><tr><th>pid</th><th class="u">user</th><th>RSS</th><th>age</th><th>command</th></tr>${d.procs.map(p=>`<tr class="${p.stale?'stale':''}"><td>${p.pid}</td><td class="u">${esc(p.user)}</td><td>${p.rss_mb>=1024?(p.rss_mb/1024).toFixed(1)+' GB':p.rss_mb+' MB'}</td><td>${ageS(p.age_s)}${p.stale?' ⚠️ old':''}</td><td class="cmd">${esc(p.cmd)}</td></tr>`).join('')}</table>
    <div class="muted">top ${d.procs.length} by RSS · ⚠️ old = up more than 7 days holding over 1 GB · read-only, nothing is killed here</div></div></div>`;
}catch(e){$('boxst').textContent='⚠️ '+e}finally{setTimeout(pollBox,15000)}}
const COVST={ok:'',thin:'!',gap:'×',due:''};
async function pollCover(){let wait=120000;try{const d=await getJSON('api/health/coverage'),c=d.data;
  if(!c){$('covat').textContent=d.error?'⚠️ '+d.error:'(counting rows…)';wait=4000;return}
  $('covat').textContent=`(last ${c.sessions.length} final sessions · counted ${agoS(d.computed_at)} in ${d.seconds}s · exact counts${d.refreshing?' · recounting…':''})`;
  $('covlegend').innerHTML=`<span><i class="c ok"></i>rows ≥ 50% of the table's median</span><span><i class="c thin">!</i>thin: under 50%</span><span><i class="c gap">×</i>gap: 0 rows</span><span><i class="c due"></i>not due yet (within the allowed lag)</span>`;
  const S=c.sessions,cols=`grid-template-columns:auto repeat(${S.length},11px)`;
  let h=`<div class="hm" style="${cols}"><div class="lab"></div>`+S.map((s,i)=>`<div class="day"${i===S.length-1?' style="direction:rtl"':''}>${i%10===0||i===S.length-1?s.slice(5):''}</div>`).join('');
  for(const t of c.tables){
    h+=`<div class="lab"><b>${esc(t.table)}</b>${t.gaps||t.thin?` <span class="muted">${t.gaps?t.gaps+'×':''}${t.thin?' '+t.thin+'!':''}</span>`:''}</div>`;
    if(t.error){h+=`<div style="grid-column:span ${S.length}" class="fail"><code>${esc(t.error)}</code></div>`;continue}
    h+=t.counts.map((n,i)=>{const st=t.states[i],pct=t.median?Math.round(n/t.median*100):0;
      return `<div class="c ${st}" data-tip="${esc(t.table)} · ${S[i]} · ${fmt(n)} rows${t.median?` (${pct}% of median ${fmt(t.median)})`:''}${st==='due'?' · not due yet':''}" title="${esc(t.table)} ${S[i]}: ${fmt(n)} rows">${COVST[st]}</div>`}).join('')}
  $('cover').classList.remove('muted');$('cover').innerHTML=h+'</div>';
  const sc=$('cover').parentElement;if(!sc.dataset.moved){sc.scrollLeft=sc.scrollWidth;sc.dataset.moved=1}  // newest sessions first in view
}catch(e){$('covat').textContent='⚠️ '+e;wait=20000}finally{setTimeout(pollCover,wait)}}
document.addEventListener('mouseover',e=>{const c=e.target.closest?.('.hm .c');if(c)$('covsel').textContent=c.dataset.tip});
document.addEventListener('click',e=>{const c=e.target.closest?.('.hm .c');if(c)$('covsel').textContent=c.dataset.tip});
pollFresh();pollCron();pollBox();pollCover();
'''
