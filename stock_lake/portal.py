"""Front door: one page linking every lake UI, each with a live up/down badge, and a strip of key facts. Stdlib only.

    python -m stock_lake.portal             # serve (deploy/compose.workspace.yaml, service `portal`)
    python -m stock_lake.portal --once      # print the status JSON once and exit

Routes: / (the page), /api/status (the same data as JSON), /healthz (process up). Read-only: no inputs, no writes.

Health checks run server-side (the browser never talks to the services) in parallel, 3 s timeout each, cached
PORTAL_TTL seconds (30). The defaults below are host ports (127.0.0.1); the container runs on the project's own
lake-orch network and overrides each check with PORTAL_<KEY>_CHECK (service names, host.docker.internal for the
host processes; deploy/compose.workspace.yaml). A service is up when its check URL answers with HTTP status < 400.

Settings (env):
  PORTAL_LISTEN / PORTAL_PORT   bind address (127.0.0.1) and port (8700)
  PORTAL_BASE                   origin of the tailnet links (https://<host>.ts.net); each service adds its port
  PORTAL_<KEY>_URL              override one link (KEY: DAGSTER, SQL, NOTEBOOKS, DUCKPOND, OPTLAB, COLLECTOR)
  PORTAL_<KEY>_CHECK            override one health-check URL ('-' = no check)
  PORTAL_DATA_DIR               the repo's data/ folder, mounted read-only (facts: logs, check_data_last.json)
  PORTAL_DOCS                   base URL of the docs on GitHub
  DAGSTER_GRAPHQL_URL           Dagster API for schedules and last runs (stock_lake.ops.dagster_state default)

Facts: lake size (last `lake host: N bytes` line the lake_size_guard job appends to data/logs/maintain_loop.log),
Dagster schedules RUNNING / STOPPED, the last morning and nightly runs, and check_data's last result
(data/check_data_last.json: errors, warnings, when).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from concurrent.futures import Future
import argparse
import html
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from stock_lake.ops import dagster_state

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger('portal')

DEFAULT_BASE = 'https://lake-box.example.ts.net'
DEFAULT_DOCS = 'https://github.com/iukea1/personal-ducklake/blob/main/docs'
TIMEOUT = 3
# (key, title, what it is, tailnet port or None, health-check URL on the host, extra links [(label, path)])
SERVICES = (
    ('DAGSTER', 'Dagster', 'Schedules, runs, asset lineage and checks', 13070,
     'http://127.0.0.1:3070/server_info', ()),
    ('SQL', 'SQL editor', 'DuckDB UI over every catalog, read-only', 14213,
     'http://127.0.0.1:4213/info', ()),
    ('NOTEBOOKS', 'Notebooks', 'marimo notebooks, read-only lake credentials', 12718,
     'http://127.0.0.1:2718/health', ()),
    ('DUCKPOND', 'Duck Pond', 'Pipeline status, data issues, table catalog', 18765,
     'http://127.0.0.1:8765/', (('catalog', '/catalog'), ('lake', '/lake'), ('issues', '/issues'))),
    ('OPTLAB', 'Optlab', 'Backtests: stocks, options, overlays', 18600,
     'http://127.0.0.1:8600/', ()),
    ('COLLECTOR', 'Web collector', 'Event intake for the web domain', None,
     'http://127.0.0.1:8780/readyz', ()),
)
DOCS = (('Architecture', 'ARCHITECTURE.md'), ('Operations', 'OPERATIONS.md'))
# (name, Dagster job, cron log in data/logs/, the line a cron run starts with after '== <ISO time> ')
LAST_RUN_JOBS = (('morning', 'morning', 'morning.log', 'morning refresh'),
                 ('nightly', 'nightly_minute_bars', 'nightly.log', 'nightly minute bars'))
STEP_FAILED = re.compile(r' exit [1-9][0-9]*$')
LAST_RUN_QUERY = '''query LastRun($job: String!) {
  runsOrError(filter: {pipelineName: $job}, limit: 1) {
    __typename
    ... on Runs { results { runId status startTime endTime } }
  }
}'''
SIZE_LINE = re.compile(r'lake host: (\d+) bytes')


def settings(env: Mapping[str, str] = os.environ):
    base = (env.get('PORTAL_BASE') or DEFAULT_BASE).rstrip('/')
    services = []
    for key, title, desc, port, check, extra in SERVICES:
        url = env.get(f'PORTAL_{key}_URL') or (f'{base}:{port}' if port else '')
        chk = env.get(f'PORTAL_{key}_CHECK') or check
        services.append({'key': key, 'title': title, 'desc': desc, 'url': url.rstrip('/'),
                         'check': '' if chk == '-' else chk, 'extra': list(extra)})
    docs = (env.get('PORTAL_DOCS') or DEFAULT_DOCS).rstrip('/')
    return {
        'listen': env.get('PORTAL_LISTEN', '127.0.0.1'),
        'port': int(env.get('PORTAL_PORT', '8700')),
        'ttl': float(env.get('PORTAL_TTL', '30')),
        'data': Path(env.get('PORTAL_DATA_DIR') or ROOT / 'data'),
        'services': services,
        'docs': [{'title': t, 'url': f'{docs}/{f}'} for t, f in DOCS],
    }


# -- checks -----------------------------------------------------------------------------------------------------------
def probe(url: str, timeout: float = TIMEOUT):
    """{'up': bool, 'detail': str, 'ms': int} for one GET; up = an HTTP status below 400."""
    if not url:
        return {'up': None, 'detail': 'no check', 'ms': 0}
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'lake-portal'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception as e:  # noqa: BLE001  (refused, timeout, DNS: all "down")
        reason = getattr(e, 'reason', None) or e
        return {'up': False, 'detail': type(reason).__name__ if not isinstance(reason, str) else reason,
                'ms': int((time.monotonic() - t0) * 1000)}
    return {'up': code < 400, 'detail': f'HTTP {code}', 'ms': int((time.monotonic() - t0) * 1000)}


def lake_size(data: Path):
    """Bytes of the lake host's last measurement and when (from maintain_loop.log), or None."""
    path = data / 'logs' / 'maintain_loop.log'
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 256 * 1024))
            tail = f.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        m = SIZE_LINE.search(line)
        if m:
            when = line[3:].split(' lake host:')[0].strip() if line.startswith('== ') else ''
            return {'bytes': int(m.group(1)), 'at': when}
    return None


def check_data(data: Path):
    """check_data's last result (data/check_data_last.json): errors, warnings, finished_at, mode; None if absent."""
    try:
        d = json.loads((data / 'check_data_last.json').read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict):
        return None
    return {k: d.get(k) for k in ('errors', 'warnings', 'finished_at', 'mode', 'exit_code')}


def schedules():
    """{'running': n, 'stopped': n, 'reachable': bool} of every Dagster schedule."""
    rows = dagster_state.schedules(timeout=TIMEOUT)
    running = sum(1 for s in rows if s.get('status') == 'RUNNING')
    return {'running': running, 'stopped': len(rows) - running, 'reachable': bool(rows)}


def dagster_run(job: str):
    """The newest Dagster run of job: {status, start (epoch s), source}, or None."""
    data = dagster_state.graphql(LAST_RUN_QUERY, {'job': job}, timeout=TIMEOUT)
    res = ((data or {}).get('runsOrError') or {}).get('results') or []
    if not res:
        return None
    r = res[0]
    return {'status': r.get('status'), 'start': r.get('startTime'), 'source': 'dagster'}


def cron_run(data: Path, log_name: str, start_text: str):
    """The newest cron run in data/logs/<log_name>: the block after the last '== <time> <start_text>' line;
    FAILURE when a step in it logged ' exit N' (N > 0). None without a log or a start line."""
    try:
        with open(data / 'logs' / log_name, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 512 * 1024))
            lines = f.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return None
    for i in range(len(lines) - 1, -1, -1):
        head, _, rest = lines[i].removeprefix('== ').partition(' ')
        if lines[i].startswith('== ') and rest == start_text:
            try:
                start = datetime.fromisoformat(head).timestamp()
            except ValueError:
                return None
            failed = sum(1 for line in lines[i + 1:] if line.startswith('== ') and STEP_FAILED.search(line))
            return {'status': 'FAILURE' if failed else 'SUCCESS', 'start': start, 'source': 'cron',
                    'failed_steps': failed}
    return None


def last_run(data: Path, job: str, log_name: str, start_text: str):
    """The newer of the job's last Dagster run and its last cron run (the jobs are moving from cron to Dagster)."""
    runs = [r for r in (dagster_run(job), cron_run(data, log_name, start_text)) if r]
    return max(runs, key=lambda r: float(r.get('start') or 0)) if runs else None


def collect(cfg: dict[str, Any]):
    """Every check and fact, in parallel. Each piece fails on its own (None / down), never the whole page."""
    with ThreadPoolExecutor(max_workers=12) as ex:
        probes = {s['key']: ex.submit(probe, s['check']) for s in cfg['services']}
        sched = ex.submit(schedules)
        runs = {name: ex.submit(last_run, cfg['data'], job, log_name, start)
                for name, job, log_name, start in LAST_RUN_JOBS}

        def get(fut: Future[Any], default: Any = None):
            try:
                return fut.result()
            except Exception as e:  # noqa: BLE001
                log.warning('check failed: %s', e)
                return default
        return {
            'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'services': {k: get(f, {'up': False, 'detail': 'error', 'ms': 0}) for k, f in probes.items()},
            'facts': {
                'lake_size': lake_size(cfg['data']),
                'schedules': get(sched),
                'last_runs': {name: get(f) for name, f in runs.items()},
                'check_data': check_data(cfg['data']),
            },
        }


class Status:
    """collect() cached for ttl seconds; one refresh at a time (concurrent readers get the cached value)."""

    def __init__(self, cfg: dict[str, Any], collector: Callable[[dict[str, Any]], dict[str, Any]] = collect):
        self.cfg, self.collector = cfg, collector
        self.value, self.when = None, 0.0
        self.lock = threading.Lock()

    def get(self):
        if self.value is None or time.monotonic() - self.when >= self.cfg['ttl']:
            with self.lock:
                if self.value is None or time.monotonic() - self.when >= self.cfg['ttl']:
                    self.value, self.when = self.collector(self.cfg), time.monotonic()
        return self.value


# -- page -------------------------------------------------------------------------------------------------------------
CSS = """
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--good:#1a9e3a;--bad:#c0392b}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 60%);min-height:100vh}
header{text-align:center;padding:18px 16px 4px}
h1{margin:0;font-size:clamp(28px,6vw,48px);letter-spacing:1px;text-shadow:3px 3px 0 #ffd23f}
.tag{color:var(--muted);margin-top:4px}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px 40px}
.facts{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;margin:14px 0 18px}
.pill{background:var(--card);border:3px solid var(--line);border-radius:14px;padding:4px 10px;font-size:13px}
.pill.bad{background:#ffe3e3;border-color:var(--bad);color:var(--bad);font-weight:700}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);display:flex;flex-direction:column;gap:6px}
.card h3{margin:0;font-size:17px;display:flex;justify-content:space-between;align-items:center;gap:8px}
.card h3 a{color:var(--ink)}
.card a.go{font-weight:600;color:var(--ink)}
.muted{color:var(--muted);font-size:13px}
.badge{font-size:12px;font-weight:700;border-radius:10px;padding:2px 8px;border:2px solid currentColor;white-space:nowrap}
.badge.up{color:var(--good)}.badge.down{color:var(--bad)}.badge.na{color:var(--muted)}
.links a{margin-right:10px;font-size:14px;color:var(--ink)}
h2{font-size:18px;margin:22px 0 10px}
footer{margin-top:20px;text-align:center}
@media (max-width:520px){.grid{grid-template-columns:1fr}.card a{display:inline-block;padding:4px 0}}
"""


def _ago(iso: str):
    try:
        t = datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    except ValueError:
        return str(iso)
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    s = (datetime.now(timezone.utc) - t).total_seconds()
    for unit, n in (('d', 86400), ('h', 3600), ('m', 60)):
        if s >= n:
            return f'{int(s // n)}{unit} ago'
    return 'just now'


def _epoch_ago(ts: float | None):
    return _ago(datetime.fromtimestamp(float(ts), timezone.utc).isoformat()) if ts else ''


def badge(result: dict[str, Any] | None):
    up = (result or {}).get('up')
    cls, word = ('up', 'up') if up else (('na', 'n/a') if up is None else ('down', 'down'))
    title = html.escape(str((result or {}).get('detail', '')), quote=True)
    return f'<span class="badge {cls}" title="{title}">{word}</span>'


def fact_pills(facts: dict[str, Any]):
    e = html.escape
    out = []
    size = facts.get('lake_size')
    out.append(f'<span class="pill" title="lake_size_guard, {e(size["at"])}">lake {size["bytes"] / 1e9:.1f} GB</span>'
               if size else '<span class="pill">lake size n/a</span>')
    sc = facts.get('schedules')
    if sc and sc.get('reachable'):
        out.append(f'<span class="pill">schedules {sc["running"]} running / {sc["stopped"]} stopped</span>')
    else:
        out.append('<span class="pill bad">schedules: Dagster unreachable</span>')
    for name, r in (facts.get('last_runs') or {}).items():
        if not r:
            out.append(f'<span class="pill">{e(name)}: no run</span>')
            continue
        bad = r['status'] not in ('SUCCESS', 'STARTED', 'STARTING', 'QUEUED')
        word = f'{r["failed_steps"]} step(s) failed' if r.get('failed_steps') else str(r['status']).lower()
        out.append(f'<span class="pill{" bad" if bad else ""}" title="{e(r.get("source", ""))}">{e(name)} '
                   f'{e(word)} {e(_epoch_ago(r.get("start")))} ({e(r.get("source", ""))})</span>')
    cd = facts.get('check_data')
    if cd:
        errors = cd.get('errors') or 0
        out.append(f'<span class="pill{" bad" if errors else ""}" title="data/check_data_last.json">check_data '
                   f'{errors} errors, {cd.get("warnings") or 0} warnings, {e(_ago(cd.get("finished_at")))}</span>')
    else:
        out.append('<span class="pill">check_data: no result file</span>')
    return ''.join(out)


def render(cfg: dict[str, Any], status: dict[str, Any]):
    e = html.escape
    cards = []
    for s in cfg['services']:
        res = status['services'].get(s['key'])
        title = f'<a href="{e(s["url"], quote=True)}">{e(s["title"])}</a>' if s['url'] else e(s['title'])
        links = ''.join(f'<a href="{e(s["url"] + path, quote=True)}">{e(label)}</a>' for label, path in s['extra']
                        if s['url'])
        cards.append(f'<div class="card" id="svc-{s["key"].lower()}"><h3>{title} {badge(res)}</h3>'
                     f'<div class="muted">{e(s["desc"])}</div>'
                     + (f'<div class="links">{links}</div>' if links else '')
                     + (f'<a class="go" href="{e(s["url"], quote=True)}">open &rarr;</a>' if s['url'] else '')
                     + '</div>')
    docs = ''.join(f'<div class="card"><h3><a href="{e(d["url"], quote=True)}">{e(d["title"])}</a></h3>'
                   f'<div class="muted">docs/{e(d["url"].rsplit("/", 1)[-1])} on GitHub</div></div>' for d in cfg['docs'])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lake workspace</title><link rel="icon" href="data:,"><style>{CSS}</style></head>
<body><header><h1>&#129414; Lake workspace</h1><div class="tag">every tool for the lake, one page</div></header>
<div class="wrap">
<div class="facts" id="facts">{fact_pills(status['facts'])}</div>
<div class="grid" id="services">{''.join(cards)}</div>
<h2>Docs</h2><div class="grid">{docs}</div>
<footer class="muted">checked {e(_ago(status['at']))} (server-side, every {cfg['ttl']:g} s) &middot;
<a href="api/status">status JSON</a></footer>
</div>
<script>setTimeout(function(){{location.reload()}},{int(cfg['ttl'] * 1000)});</script>
</body></html>"""


def handler(cfg: dict[str, Any], status: Status):
    class Handler(BaseHTTPRequestHandler):
        server_version = 'lake-portal'
        sys_version = ''

        def _send(self, code: int, body: str, ctype: str):
            data = body.encode()
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy',
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:")
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            path = self.path.split('?', 1)[0]
            if path == '/healthz':
                return self._send(200, '{"ok": true}', 'application/json')
            if path == '/api/status':
                return self._send(200, json.dumps(status.get(), indent=1), 'application/json')
            if path in ('/', '/index.html'):
                return self._send(200, render(cfg, status.get()), 'text/html; charset=utf-8')
            return self._send(404, 'not found', 'text/plain')

        do_HEAD = do_GET  # noqa: N815

        def log_message(self, fmt: str, *args: Any):
            log.debug('%s ' + fmt, self.address_string(), *args)
    return Handler


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--once', action='store_true', help='print the status JSON and exit')
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s portal %(levelname)s %(message)s')
    cfg = settings()
    status = Status(cfg)
    if a.once:
        print(json.dumps(status.get(), indent=1))
        return 0
    srv = ThreadingHTTPServer((cfg['listen'], cfg['port']), handler(cfg, status))
    srv.daemon_threads = True
    log.info('portal on http://%s:%s (links to %s)', cfg['listen'], cfg['port'],
             ', '.join(s['url'] for s in cfg['services'] if s['url']))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    sys.exit(main())
