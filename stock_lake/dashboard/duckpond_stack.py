"""The Stack: every layer of the DuckLake live, served by duckpond.py at /stack.

    workers (this box) -> DuckDB (in each worker) -> Postgres catalog (:5432) + SeaweedFS S3 (:8333)
                                                                         -> filer -> volumes on disk

All read-only. Sources:
  /proc                   lake client processes: job, CPU ticks, RSS, DuckDB memory limit, spill dir, log file
  ss -tinp                every TCP connection from this box to the catalog / S3, with cumulative bytes
  pg_stat_activity        catalog sessions (state, wait, current query) matched to local processes by port
  pg_stat_database/tables commit, rollback and row-write counters (the page diffs them into rates)
  weed filer.meta.tail    a live stream of object create / delete events in the bucket (over ssh)
  master /vol/status      SeaweedFS volumes: size, file count, garbage awaiting vacuum
  weed shell fs.du        bytes per table folder; filer listing on demand to audit bucket vs catalog

The S3 event stream is an `ssh` subprocess started when /stack is first polled and stopped after
TAIL_IDLE_S without viewers.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import json
import os
import re
import shlex
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from urllib.parse import quote

from stock_lake.dashboard.duckpond_lake import M
from stock_lake.core.lake import TABLES
from stock_lake.ops import dagster_state

if TYPE_CHECKING:
    from collections.abc import Sequence

    import duckdb

SSH_HOST = os.getenv('POND_SSH_HOST', 'ci-runners')
WEED = os.getenv('POND_WEED_CONTAINER', 'seaweedfs-seaweedfs-1')
TAIL_IDLE_S = 120
TAIL_HISTORY = '15m'  # replayed on first start so the page isn't empty
STORAGE_TTL = 15
LAKE_PROCS = ('pipeline.py', 'duckpond.py', 'mcp_lake.py', 'maintain_lake.py', 'backfill.py', 'migrate_types.py',
              'seed_option_bars.py')


def endpoints():
    """(host, port) of the S3 endpoint and the Postgres catalog, from the same env Lake() uses."""
    s3 = (os.getenv('S3_ENDPOINT') or '').split('//')[-1]
    s3_host, _, s3_port = s3.partition(':')
    pg = dict(re.findall(r'(\w+)=(\S+)', os.getenv('DUCKLAKE_PG', '')))
    return {'s3': (s3_host, int(s3_port or 443)) if s3_host else None,
            'pg': (pg.get('host'), int(pg.get('port', 5432))) if pg.get('host') else None}


def filer_root():
    """/buckets/<bucket>/<prefix>main, the folder holding one sub-folder per table."""
    m = re.match(r's3://([^/]+)/?(.*)', os.getenv('DUCKLAKE_DATA_PATH', ''))
    if not m:
        return None
    prefix = m[2].strip('/')
    return f"/buckets/{m[1]}/{prefix + '/' if prefix else ''}main"


def ssh(remote: str, timeout: float = 60):
    """Run a fixed command on the lake host. Callers quote anything variable with shlex.quote."""
    out = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', SSH_HOST, remote],
                         capture_output=True, text=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or out.stdout).strip()[-300:] or f'ssh exit {out.returncode}')
    return out.stdout


# -- S3 event stream ---------------------------------------------------------------------------
def parse_meta_event(obj: dict[str, Any]):
    """One filer.meta.tail JSON object -> compact events (the object may batch more under 'events')."""
    out = []
    for item in [obj, *(obj.get('events') or [])]:
        note = item.get('eventNotification') or {}
        old, new = note.get('oldEntry'), note.get('newEntry')
        entry = new or old
        if not entry:
            continue
        directory = item.get('directory') or ''
        new_dir = note.get('newParentPath') or directory
        if old and new:
            kind = 'rename' if (old.get('name') != new.get('name') or new_dir != directory) else 'update'
        else:
            kind = 'create' if new else 'delete'
        if entry.get('isDirectory'):
            kind = {'create': 'mkdir', 'delete': 'rmdir'}.get(kind, kind)
        attrs = entry.get('attributes') or {}
        vols = sorted({c['fid']['volumeId'] for c in entry.get('chunks') or [] if (c.get('fid') or {}).get('volumeId')})
        path = f"{new_dir if new else directory}/{entry.get('name')}"
        table = path.split('/main/', 1)[1].split('/', 1)[0] if '/main/' in path else None
        out.append({'ts': int(item.get('tsNs') or obj.get('tsNs') or 0) // 1_000_000, 'kind': kind,
                    'path': path, 'name': entry.get('name'), 'table': table,
                    'bytes': int(attrs.get('fileSize') or 0), 'volumes': vols,
                    'delete_file': str(entry.get('name', '')).endswith('-delete.parquet')})
    return out


def tail_command(root: str, ago: str):
    """ssh argv that streams bucket events and cleans up after itself.

    `docker exec` leaves its process running when the client goes away, so the remote side watches
    stdin instead: when this process dies for any reason (even SIGKILL) the kernel closes the pipe,
    ssh and `docker exec -i` pass the EOF along, `cat` returns, and the tail is killed."""
    inner = (f'weed filer.meta.tail -filer=127.0.0.1:8888 -pathPrefix={shlex.quote(root)} -timeAgo={shlex.quote(ago)} '
             f'& P=$!; cat >/dev/null; kill $P 2>/dev/null')
    remote = f'sudo docker exec -i {shlex.quote(WEED)} sh -c {shlex.quote(inner)}'
    return ['ssh', '-o', 'BatchMode=yes', '-o', 'ServerAliveInterval=15', SSH_HOST, remote]


class S3Tail:
    """`weed filer.meta.tail` over ssh in a thread; events go into a ring buffer with sequence numbers."""

    def __init__(self, root: Any):
        self.root, self.lock = root, threading.Lock()
        self.events, self.seq = deque(maxlen=6000), 0
        self.wanted, self.thread, self.proc = 0.0, None, None
        self.status, self.last_ts, self.seen = 'stopped', 0, deque(maxlen=20000)
        self.seen_set = set()

    def want(self):
        self.wanted = time.time()
        with self.lock:
            if self.root and (self.thread is None or not self.thread.is_alive()):
                self.thread = threading.Thread(target=self._run, daemon=True, name='s3-tail')
                self.thread.start()

    def since(self, after: int):
        with self.lock:
            evs = [e for e in self.events if e['seq'] > after]
        return {'status': self.status, 'seq': self.seq, 'events': evs[-600:], 'dropped': max(0, len(evs) - 600)}

    def _add(self, events: list[dict[str, Any]]):
        with self.lock:
            for e in events:
                key = (e['ts'], e['kind'], e['path'])
                if key in self.seen_set:  # restarts replay a little history; skip what we have
                    continue
                if len(self.seen) == self.seen.maxlen:
                    self.seen_set.discard(self.seen[0])
                self.seen.append(key)
                self.seen_set.add(key)
                self.seq += 1
                self.events.append({**e, 'seq': self.seq})
                self.last_ts = max(self.last_ts, e['ts'])

    def _run(self):
        backoff = 2
        while time.time() - self.wanted < TAIL_IDLE_S:
            ago = TAIL_HISTORY if not self.last_ts else f'{max(5, int(time.time() - self.last_ts / 1000) + 5)}s'
            self.status = 'connecting'
            try:
                self.proc = subprocess.Popen(tail_command(self.root, ago), stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
            except OSError as e:
                self.status = f'error: {e}'
                time.sleep(backoff)
                continue
            watchdog = threading.Thread(target=self._stop_when_idle, args=(self.proc,), daemon=True)
            watchdog.start()
            buf = []
            for line in self.proc.stdout:
                self.status = 'live'
                buf.append(line)
                if line.rstrip('\n') == '}':  # top-level objects close at column 0; nested ones are indented
                    try:
                        self._add(parse_meta_event(json.loads(''.join(buf))))
                    except (ValueError, KeyError, TypeError):
                        pass
                    buf = []
            self.proc.wait()
            if time.time() - self.wanted >= TAIL_IDLE_S:
                break
            self.status = f'reconnecting (exit {self.proc.returncode})'
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
        self.status = 'stopped (no viewers)'

    def _stop_when_idle(self, proc: subprocess.Popen[Any]):
        started = time.time()
        while proc.poll() is None:
            if time.time() - self.wanted >= TAIL_IDLE_S:
                proc.terminate()
                return
            if self.status == 'connecting' and time.time() - started > 3:  # subscribed, the bucket is just quiet
                self.status = 'live'
            time.sleep(1)


# -- local processes and their connections --------------------------------------------------------
def sockets(targets: dict[str, tuple[str, int] | None]):
    """TCP connections from this box to the given (host, port)s: owner pid, ports, state, cumulative bytes."""
    out = []
    for name, target in targets.items():
        if not target:
            continue
        host, port = target
        try:
            text = subprocess.run(['ss', '-tinpH', 'dst', f'{host}:{port}'], capture_output=True, text=True,
                                  timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            continue
        lines = text.splitlines()
        for head, detail in zip(lines[::2], lines[1::2]):
            parts = head.split()
            pid = re.search(r'pid=(\d+)', head)
            local = parts[3] if len(parts) > 4 else ''
            sent = re.search(r'bytes_sent:(\d+)', detail)
            recv = re.search(r'bytes_received:(\d+)', detail)
            out.append({'to': name, 'state': parts[0], 'pid': int(pid[1]) if pid else None,
                        'lport': int(local.rsplit(':', 1)[1]) if ':' in local else None,
                        'sent': int(sent[1]) if sent else 0, 'recv': int(recv[1]) if recv else 0})
    return out


class SocketMeter:
    """Monotonic bytes per (pid, service), so rates survive connections closing and reopening.

    Each sample adds every socket's growth since the previous sample (a new socket counts in full)."""

    def __init__(self):
        self.lock, self.prev, self.total = threading.Lock(), {}, {}

    def update(self, socks: list[dict[str, Any]]):
        with self.lock:
            cur = {}
            for s in socks:
                key = (s['pid'], s['lport'], s['to'])
                cur[key] = (s['sent'], s['recv'])
                was_sent, was_recv = self.prev.get(key, (0, 0))
                t = self.total.setdefault((s['pid'], s['to']), [0, 0])
                t[0] += max(0, s['sent'] - was_sent)
                t[1] += max(0, s['recv'] - was_recv)
            self.prev = cur
            return {(pid, to): list(v) for (pid, to), v in self.total.items()}


def _read(path: str, mode: str = 'r'):
    try:
        with open(path, mode) as f:
            return f.read()
    except OSError:
        return None


def proc_info(pid: int, root: Path):
    argv = (_read(f'/proc/{pid}/cmdline', 'rb') or b'').decode(errors='replace').split('\0')
    stat = _read(f'/proc/{pid}/stat')
    if not argv or stat is None:
        return None
    script = next((Path(a).name for a in argv if a.endswith('.py') or a.endswith('.sh')), Path(argv[0]).name)
    fields = stat.rsplit(')', 1)[1].split()
    status = _read(f'/proc/{pid}/status') or ''
    rss = re.search(r'VmRSS:\s+(\d+)', status)
    env = dict(kv.split('=', 1) for kv in (_read(f'/proc/{pid}/environ', 'rb') or b'').decode(errors='replace').split('\0')
               if '=' in kv)
    dagster = dagster_state.dagster_job(pid)  # 'dagster:<job>' inside a run container (argv relative to /app)
    spill = root / 'duckdb_tmp' / str(pid)
    tmp = env.get('DUCKDB_TEMP_DIR', '')
    if dagster and tmp:  # run_step's data/scratch/<run_id>/<step>, relative to /app; /app/data is this data dir
        rel = tmp.removeprefix('/app/').removeprefix('data/')
        spill = root / rel if not Path(rel).is_absolute() else spill
    spill_bytes = sum(f.stat().st_size for f in spill.rglob('*') if f.is_file()) if spill.is_dir() else 0
    log = None
    try:
        target = os.readlink(f'/proc/{pid}/fd/1')
        log = target if target.startswith(str(root / 'logs')) else None
    except OSError:
        pass
    stages = ''
    for i, a in enumerate(argv):
        if a == '--stages' and i + 1 < len(argv):
            stages = argv[i + 1]
    return {'pid': pid, 'script': script, 'stages': stages, 'dagster': dagster, 'cpu_ticks': int(fields[11]) + int(fields[12]),
            'rss_mb': round(int(rss[1]) / 1024) if rss else None,
            'duckdb_memory': env.get('DUCKDB_MEMORY_LIMIT') or ('8GB' if script in ('maintain_lake.py', 'derive.py') else '4GB'),
            'spill_bytes': spill_bytes, 'log': log,
            'cmd': ' '.join(a for a in argv if a)[-200:]}


def lake_processes(socks: list[dict[str, Any]], root: Path):
    """Every local process that talks to the lake, plus pipeline workers even before they connect."""
    pids = {s['pid'] for s in socks if s['pid']}
    for pid in filter(str.isdigit, os.listdir('/proc')):
        argv = (_read(f'/proc/{pid}/cmdline', 'rb') or b'').decode(errors='replace').split('\0')
        # a python interpreter running one of our scripts (not a shell whose command line mentions one)
        if argv and Path(argv[0]).name.startswith('python') and any(Path(a).name in LAKE_PROCS for a in argv[1:3]):
            pids.add(int(pid))
    return [p for p in (proc_info(pid, root) for pid in sorted(pids)) if p]


def log_tail(path: str | None, root: Path, lines: int = 40):
    """Last lines of a process's log, only for logs under data/logs."""
    if not path or not str(Path(path).resolve()).startswith(str((root / 'logs').resolve())):
        return []
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 32768))
            return f.read().decode(errors='replace').splitlines()[-lines:]
    except OSError:
        return []


# -- Postgres catalog activity ---------------------------------------------------------------------
PG_SESSIONS = f"""SELECT * FROM postgres_query('{M}', 'SELECT pid, host(client_addr) AS addr, client_port AS port, state,
    wait_event_type AS wait_type, wait_event AS wait, application_name AS app,
    extract(epoch FROM now() - backend_start)::int AS age_s,
    extract(epoch FROM now() - xact_start)::int AS xact_s,
    extract(epoch FROM now() - state_change)::int AS state_s,
    left(query, 300) AS query, pg_backend_pid() = pid AS me
  FROM pg_stat_activity WHERE datname = current_database() AND backend_type = ''client backend''')"""
PG_DB = f"""SELECT * FROM postgres_query('{M}', 'SELECT xact_commit, xact_rollback, tup_inserted, tup_updated, tup_deleted,
    tup_fetched, blks_read, blks_hit, deadlocks, pg_database_size(datname) AS bytes
  FROM pg_stat_database WHERE datname = current_database()')"""
PG_TABLES = f"""SELECT * FROM postgres_query('{M}', 'SELECT relname::text AS name, n_tup_ins AS ins, n_tup_upd AS upd,
    n_tup_del AS del, n_live_tup AS live, n_dead_tup AS dead, pg_total_relation_size(relid) AS bytes
  FROM pg_stat_user_tables')"""


def rows(cur: duckdb.DuckDBPyConnection, sql: str, args: Sequence[Any] = ()):
    cur.execute(sql, list(args))
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def postgres(cur: duckdb.DuckDBPyConnection):
    if not os.getenv('DUCKLAKE_PG', '').strip():
        return None
    sessions = rows(cur, PG_SESSIONS)
    for s in sessions:  # the session running this query is the dashboard's own probe
        s['query'] = '(this dashboard, reading pg_stat_activity)' if s.pop('me') else s['query']
    db = rows(cur, PG_DB)
    return {'sessions': sessions, 'db': db[0] if db else {}, 'tables': rows(cur, PG_TABLES)}


def session_query(cur: duckdb.DuckDBPyConnection, pid: int):
    got = rows(cur, f"""SELECT * FROM postgres_query('{M}', 'SELECT pid, state, query, query_start::text AS query_start,
        xact_start::text AS xact_start, backend_start::text AS backend_start, wait_event_type, wait_event
        FROM pg_stat_activity WHERE datname = current_database()')""")
    return next((s for s in got if s['pid'] == pid), None)


# -- SeaweedFS storage -----------------------------------------------------------------------------
class Storage:
    def __init__(self, root: Any):
        self.root, self.lock, self.cache, self.at = root, threading.Lock(), None, 0

    def summary(self, table_folders: dict[str, list[str]]):
        """table_folders: {table: [bucket folders]} from the catalog. A table's folder is named when the
        table is created and a rename doesn't move it, so a rebuilt table can live in 'name__v2/' while its
        dropped predecessor's files wait in 'name/' for cleanup."""
        with self.lock:
            if self.cache and time.time() - self.at < STORAGE_TTL:
                return self.cache
        q = shlex.quote
        folder_table = {f: t for t, fs in table_folders.items() for f in fs}
        du = '\\n'.join(f'fs.du {self.root}/{f}' for f in sorted(folder_table))
        remote = (f'C="sudo docker exec -i {q(WEED)}"; $C wget -qO- http://127.0.0.1:9333/vol/status; echo; echo @@@; '
                  f'printf {q(du)} | $C weed shell -master=127.0.0.1:9333 2>/dev/null')
        text = ssh(remote)
        vol_text, _, du_text = text.partition('@@@')
        vols = []
        try:
            racks = json.loads(vol_text)['Volumes']
            limit = racks.get('Max') if isinstance(racks.get('Max'), int) else None
            for dc in (racks.get('DataCenters') or {}).values():
                for rack in dc.values():
                    for node, vs in rack.items():
                        for v in vs or []:
                            vols.append({'id': v['Id'], 'collection': v.get('Collection') or '(default)', 'node': node,
                                         'bytes': v.get('Size', 0), 'files': v.get('FileCount', 0),
                                         'deleted_files': v.get('DeleteCount', 0), 'garbage': v.get('DeletedByteCount', 0),
                                         'read_only': v.get('ReadOnly', False), 'compactions': v.get('CompactRevision', 0)})
        except (ValueError, KeyError, AttributeError):
            limit = None
        m = re.search(r'"Version":"(\d+)GB', vol_text)
        folders = {}
        for blocks, size, path in re.findall(r'block:\s*(\d+)\s+logical size:\s*(\d+)\s+(\S+)', du_text):
            table = folder_table.get(path.rsplit('/', 1)[-1])
            if table:
                agg = folders.setdefault(table, {'bytes': 0, 'chunks': 0, 'folders': []})
                agg['bytes'] += int(size)
                agg['chunks'] += int(blocks)
                agg['folders'].append(path.rsplit('/', 1)[-1])
        out = {'volumes': sorted(vols, key=lambda v: v['id']), 'volume_limit_gb': int(m[1]) if m else limit,
               'folders': folders, 'root': self.root, 'at': time.time()}
        with self.lock:
            self.cache, self.at = out, time.time()
        return out

    def listing(self, folder: str, cap: int = 50000):
        """Object names and sizes in one bucket folder (paged filer listing). Callers pass folder names
        taken from the catalog, never from a request."""
        names, last = {}, ''
        while len(names) < cap:
            url = f'http://127.0.0.1:8888{quote(self.root)}/{quote(folder)}/?limit=10000&lastFileName={quote(last)}'
            page = json.loads(ssh(f'sudo docker exec {shlex.quote(WEED)} wget -qO- '
                                  f'--header=Accept:application/json {shlex.quote(url)}') or '{}')
            for e in page.get('Entries') or []:
                names[e['FullPath'].rsplit('/', 1)[-1]] = e.get('FileSize', 0)
            if not page.get('ShouldDisplayLoadMore') or not page.get('LastFileName'):
                break
            last = page['LastFileName']
        return names


def table_folders(cur: duckdb.DuckDBPyConnection):
    """{table: [bucket folders]} for every version of each lake table, current or dropped."""
    out = {}
    for name, path in cur.execute(f'SELECT DISTINCT table_name, path FROM {M}.ducklake_table').fetchall():
        if name in TABLES and path:
            out.setdefault(name, set()).add(path.strip('/'))
    return {t: sorted(fs) for t, fs in out.items()}


def audit(cur: duckdb.DuckDBPyConnection, storage: Storage, table: str):
    """Every bucket folder that holds this table (current and dropped versions) vs the catalog: which objects
    are live, retired, from a dropped table version, waiting for cleanup, or unknown (orphans)."""
    if table not in TABLES:
        raise KeyError(table)
    versions = cur.execute(f'SELECT table_id, path, end_snapshot FROM {M}.ducklake_table WHERE table_name = ?',
                           [table]).fetchall()
    objects = {}
    for folder in sorted({p.strip('/') for _, p, _ in versions if p}):
        objects.update(storage.listing(folder))
    known = {}
    for tid, _, dropped in versions:
        for kind, path, ended, size in cur.execute(f'''
                SELECT 'data', path, end_snapshot, file_size_bytes FROM {M}.ducklake_data_file WHERE table_id = ?
                UNION ALL SELECT 'delete', path, end_snapshot, file_size_bytes FROM {M}.ducklake_delete_file WHERE table_id = ?''',
                                                   [tid, tid]).fetchall():
            known[path.rsplit('/', 1)[-1]] = (f'dropped table version ({kind})' if dropped is not None
                                              else ('live ' + kind) if ended is None else ('retired ' + kind))
    scheduled = {p.rsplit('/', 1)[-1] for (p,) in cur.execute(
        f'SELECT path FROM {M}.ducklake_files_scheduled_for_deletion').fetchall()}
    groups = {}
    for name, size in objects.items():
        g = known.get(name) or ('awaiting cleanup' if name in scheduled else 'orphan (not in catalog)')
        agg = groups.setdefault(g, {'files': 0, 'bytes': 0, 'examples': []})
        agg['files'] += 1
        agg['bytes'] += size
        if len(agg['examples']) < 8:
            agg['examples'].append([name, size])
    missing = [n for n, g in known.items() if g.startswith('live') and n not in objects]
    return {'table': table, 'objects': len(objects), 'groups': groups, 'missing': missing[:20],
            'missing_count': len(missing), 'folders': sorted({p.strip('/') for _, p, _ in versions if p})}


PAGE = r'''<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>The Stack</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🏗️</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--good:#1a9e3a;--bad:#c0392b;--warn:#d98a00;--hl:#fff1b8;--pg:#d6e8ff;--s3:#ffe8c7;--wk:#fff7d1;--chip:#ffffffb0}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 45%);min-height:100vh;overflow-x:hidden}
header{text-align:center;padding:16px 16px 0}
h1{margin:0;font-size:clamp(26px,5.5vw,44px);text-shadow:3px 3px 0 #ffd23f}
.tag{color:var(--muted);margin:4px auto 0;max-width:820px}
nav{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:8px}
nav a{background:var(--card);border:3px solid var(--line);border-radius:14px;padding:2px 12px;text-decoration:none;font-weight:600;box-shadow:3px 3px 0 var(--line);color:var(--ink)}
.wrap{max-width:1240px;margin:0 auto;padding:0 16px 40px}
h2{margin:22px 0 8px}h2 small{font-weight:400;color:var(--muted);font-size:14px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);min-width:0}
.muted{color:var(--muted);font-size:12px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0 0}
.pill{background:var(--card);border:3px solid var(--line);border-radius:14px;padding:2px 10px;font-size:13px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:middle;background:#aaa}
.dot.on{background:var(--good);animation:ping 1.6s infinite}.dot.warn{background:var(--warn)}.dot.bad{background:var(--bad)}
@keyframes ping{0%{box-shadow:0 0 0 0 #1a9e3a88}70%{box-shadow:0 0 0 7px #1a9e3a00}}
button,.btn{font:inherit;font-weight:600;background:#ffd23f;border:3px solid var(--line);border-radius:12px;padding:2px 12px;cursor:pointer;box-shadow:2px 3px 0 var(--line);color:#2b2350}
button.off{background:#eee}
button:active{transform:translateY(2px);box-shadow:0 1px 0 var(--line)}
/* the stage */
.stage{position:relative;margin-top:12px;padding:14px;background:#ffffff55;border:3px dashed #2b235055;border-radius:24px}
.cols{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr) minmax(0,1.15fr);gap:56px;position:relative;z-index:2}
@media (max-width:900px){.cols{grid-template-columns:minmax(0,1fr);gap:26px}}
.col h3{margin:0 0 6px;display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:16px}
.col h3 .why{font-size:12px;font-weight:600;cursor:pointer;text-decoration:underline dotted;color:var(--muted)}
#wires{position:absolute;inset:0;width:100%;height:100%;z-index:1;pointer-events:none;overflow:visible}
#wires path{fill:none;stroke-linecap:round}
#wires path.flow{stroke-dasharray:3 9;animation:dash var(--spd,1.5s) linear infinite}
@keyframes dash{to{stroke-dashoffset:-24}}
.node{background:var(--card);border:3px solid var(--line);border-radius:16px;padding:8px 10px;box-shadow:3px 4px 0 var(--line);cursor:pointer;transition:transform .15s;position:relative}
.node:hover{transform:translateY(-2px)}
.node.hit{animation:hit .45s}
@keyframes hit{40%{transform:scale(1.04) rotate(-.6deg)}}
.node.shake{animation:shake .45s 2}
@keyframes shake{25%{transform:translateX(-5px)}75%{transform:translateX(5px)}}
.node.sel{outline:4px solid #ffd23f}
.procs{display:flex;flex-direction:column;gap:10px}
.proc{background:var(--wk)}
.proc .top{display:flex;align-items:center;gap:8px;font-weight:700;min-width:0}
.proc .top .ico{font-size:22px}
.proc .top .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.proc .top .pid{margin-left:auto;font-weight:400}
.proc .job{font-size:12px;margin:3px 0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.duck{margin-top:5px;border:2px dashed var(--line);border-radius:10px;padding:3px 7px;font-size:12px;background:#fffbe8}
.duck.spill{background:#ffe0d6;border-style:solid}
.chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:5px}
.c{font-size:11px;background:var(--chip);border:2px solid var(--line);border-radius:8px;padding:0 6px;white-space:nowrap;color:#2b2350}
.c.warn{background:#ffe0a8}.c.bad{background:#ffc9c9}.c.hot{background:#c8f5c8}
.pgnode{background:var(--pg)}
.s3node{background:var(--s3)}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:5px;margin-top:6px}
.stat{background:#ffffffaa;border:2px solid var(--line);border-radius:10px;padding:2px 7px;font-size:11px;min-width:0;color:#2b2350}
.stat b{display:block;font-size:16px}
.sessions{display:flex;flex-direction:column;gap:6px;margin-top:8px}
.sess{font-size:12px;border:2px solid var(--line);border-radius:10px;padding:3px 7px;background:#fff;cursor:pointer;min-width:0;color:#2b2350}
.sess .q{font-family:ui-monospace,monospace;font-size:11px;color:#6b6490;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sess.active{background:#d9f7d9}.sess.idle-in-transaction{background:#fff0c7}.sess.flash{animation:hit .45s}
.hot{margin-top:8px;font-size:12px}
.hot div{display:flex;gap:6px;align-items:center;cursor:pointer;padding:1px 0}
.hot i{display:block;height:7px;border-radius:4px;background:#5a8de0;min-width:2px;transition:width .6s}
.hot span.n{width:46%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.s3stack{display:flex;flex-direction:column;gap:12px}
.ticker{font-size:11px;margin-top:5px;max-height:84px;overflow:hidden;font-family:ui-monospace,monospace;color:#2b2350}
.ticker div{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.vols{display:flex;flex-wrap:wrap;gap:5px;margin-top:6px;align-items:flex-end}
.vol{width:30px;height:56px;border:2px solid var(--line);border-radius:5px 5px 7px 7px;background:#fff;position:relative;overflow:hidden;cursor:pointer}
.vol .fill{position:absolute;left:0;right:0;bottom:0;background:linear-gradient(#ffb347,#e07b00);transition:height .8s}
.vol .junk{position:absolute;left:0;right:0;background:repeating-linear-gradient(-45deg,#c0392b88 0 4px,transparent 4px 8px)}
.vol .id{position:absolute;top:1px;left:0;right:0;text-align:center;font-size:9px;font-weight:700;color:#2b2350}
.vol.hit{animation:hit .45s}
.folders{margin-top:6px;font-size:12px}
.folder{display:grid;grid-template-columns:minmax(0,9em) minmax(0,1fr) auto;gap:6px;align-items:center;cursor:pointer;padding:1px 0}
.folder .nm{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.folder .track{height:9px;border:1.5px solid var(--line);border-radius:5px;background:#fff;overflow:hidden;display:flex}
.folder .track i{display:block;height:100%}
.packet{position:absolute;left:0;top:0;z-index:30;pointer-events:none;background:#fff;border:2px solid var(--line);border-radius:10px;padding:0 6px;font-size:11px;font-weight:600;white-space:nowrap;box-shadow:2px 2px 0 var(--line);color:#2b2350}
.packet.s3{background:#ffe8c7}.packet.pg{background:#d6e8ff}.packet.del{background:#ffd5cc}.packet.job{background:#d9f7d9}
/* timeline */
.tl{display:grid;grid-template-columns:minmax(0,1fr);gap:8px}
.filters{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.filters button{font-size:12px;padding:0 9px}
.filters input{font:inherit;border:3px solid var(--line);border-radius:12px;padding:1px 10px;width:min(220px,100%);background:#fff;color:#2b2350}
.events{max-height:340px;overflow:auto;font-size:13px;border-top:2px dashed #2b235033}
.ev{display:grid;grid-template-columns:5.6em 1.6em minmax(0,1fr);gap:4px;padding:2px 2px;border-bottom:1px dashed #2b235018;cursor:pointer}
.ev:hover{background:#ffe3a0}
.ev.fresh{animation:fresh 2s}
@keyframes fresh{from{background:var(--hl)}}
.ev .t{font-family:ui-monospace,monospace;color:var(--muted);font-size:12px}
.ev .x{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
/* drawer */
aside{position:fixed;top:0;right:0;height:100vh;width:min(440px,100vw);background:var(--card);border-left:3px solid var(--line);box-shadow:-6px 0 0 #2b235033;z-index:50;transform:translateX(105%);transition:transform .25s;display:flex;flex-direction:column}
aside.open{transform:none}
aside .hd{display:flex;align-items:center;gap:8px;padding:12px 14px;border-bottom:3px solid var(--line)}
aside .hd h3{margin:0;flex:1;font-size:17px;overflow-wrap:anywhere}
aside .bd{padding:12px 14px;overflow:auto;font-size:13px}
aside pre{white-space:pre-wrap;word-break:break-word;background:#f4f1e6;border:2px solid var(--line);border-radius:10px;padding:8px;font-size:11px;max-height:340px;overflow:auto;color:#2b2350}
aside table{border-collapse:collapse;width:100%;font-size:12px}
aside td{padding:2px 4px;border-bottom:1px solid #2b235018;vertical-align:top;overflow-wrap:anywhere}
aside td:first-child{color:var(--muted);white-space:nowrap;width:38%}
.explain{background:var(--hl);border:2px solid var(--line);border-radius:12px;padding:6px 9px;margin-bottom:10px;color:#2b2350}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:26px}
@media (prefers-color-scheme:dark){:root{--sky1:#0f1636;--sky2:#2a2350;--ink:#f3eeff;--card:#2b2650;--line:#0b0820;--muted:#b8b0e0;--hl:#5a4b14;--pg:#24345a;--s3:#4a3a22;--wk:#3a3420;--chip:#ffffffd0}
 .stage{background:#ffffff0c}.duck{background:#3a3420;color:#f3eeff}.duck.spill{background:#5a2a20}.ev:hover{background:#4a3f2a}aside pre{background:#1b1638;color:#f3eeff}.filters input{background:#1b1638;color:#f3eeff}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:0s!important;animation-iteration-count:1!important}}
</style></head>
<body>
<header><h1>🏗️ The Stack, live</h1>
<div class="tag">Every layer of the DuckLake as it runs: your <b>workers</b> on this box, the <b>DuckDB</b> inside each one, the <b>Postgres catalog</b> they commit to, and <b>SeaweedFS</b> where the Parquet bytes land. Lines are real TCP connections; packets are real events. Click anything.</div>
<nav><a href="./">🦆 the pond</a><a href="lake">🔬 under the pond</a><a href="issues">🩺 data issues</a><a href="api">📡 API traffic</a></nav></header>
<div class="wrap">
  <div class="bar" id="status"></div>
  <div class="stage" id="stage">
    <svg id="wires"></svg>
    <div class="cols">
      <div class="col"><h3>🐥 Workers &amp; clients <span class="muted">this box</span><span class="why" data-why="workers">what is this?</span></h3><div class="procs" id="procs"></div></div>
      <div class="col"><h3>🐘 Catalog <span class="muted" id="pgaddr"></span><span class="why" data-why="pg">what is this?</span></h3>
        <div class="node pgnode" id="pg" data-open="pg"><b>Postgres metastore</b> <span class="muted">metadata only: lists of files, snapshots, stats</span>
          <div class="stats"><div class="stat">commits / s<b id="pgc">…</b></div><div class="stat" title="Readers end their read-only transactions with ROLLBACK, so this is never zero. With writers running, a jump here is DuckLake retrying commit conflicts.">rollbacks / s <span class="muted">(reads + retries)</span><b id="pgr">…</b></div>
            <div class="stat">catalog rows written / s<b id="pgw">…</b></div><div class="stat">latest snapshot<b id="pgsnap">…</b></div></div>
          <div class="sessions" id="sessions"></div>
          <div class="hot" id="hot"></div></div></div>
      <div class="col"><h3>🪣 SeaweedFS <span class="muted" id="s3addr"></span><span class="why" data-why="s3">what is this?</span></h3>
        <div class="s3stack">
          <div class="node s3node" id="gw" data-open="gw"><b>S3 gateway</b> <span class="muted">HTTP :8333, what DuckDB talks to</span>
            <div class="stats"><div class="stat">open connections<b id="gwc">…</b></div><div class="stat" title="Pooled keep-alive connections the server already closed; DuckDB's HTTP client holds up to 100 per process and only notices on reuse.">stale pooled (CLOSE-WAIT)<b id="gwstuck">…</b></div>
              <div class="stat">↑ uploads / s<b id="gwup">…</b></div><div class="stat">↓ downloads / s<b id="gwdown">…</b></div></div></div>
          <div class="node s3node" id="filer" data-open="filer"><b>Filer</b> <span class="muted">object names → chunks · live event stream</span>
            <div class="stats"><div class="stat">objects created / min<b id="fc">…</b></div><div class="stat">objects deleted / min<b id="fd">…</b></div></div>
            <div class="ticker" id="ticker"></div></div>
          <div class="node s3node" id="volnode" data-open="vols"><b>Volumes</b> <span class="muted" id="volsub">the actual bytes on disk</span>
            <div class="vols" id="vols"></div>
            <div class="folders" id="folders"></div></div>
        </div></div>
    </div>
  </div>

  <h2>📜 Event timeline <small>everything the stack did, newest first · click a row for details</small></h2>
  <div class="card tl">
    <div class="filters" id="filters"></div>
    <div class="events" id="events"></div>
  </div>
  <footer>read-only · live poll every 1.5 s · storage every 20 s · <span id="ts"></span></footer>
</div>
<aside id="drawer"><div class="hd"><h3 id="dt"></h3><button id="dclose">✕</button></div><div class="bd" id="db"></div></aside>
<script>
const $=id=>document.getElementById(id);
const fmt=n=>n==null?'—':Number(n).toLocaleString();
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const bytes=b=>b==null?'—':b<1024?Math.round(b)+' B':b<1048576?(b/1024).toFixed(1)+' KB':b<1073741824?(b/1048576).toFixed(1)+' MB':(b/1073741824).toFixed(2)+' GB';
const rate=b=>b<1?'0':bytes(b)+'/s';
const num=(x,d=1)=>x<0.05?'0':x<10?x.toFixed(d):fmt(Math.round(x));
async function get(u){const r=await fetch(u);const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j}
const ICON={pipeline:'🐥',duckpond:'📊',mcp_lake:'🤖',maintain_lake:'🧹',backfill:'🎛️',seed_option_bars:'🌱',bench:'⏱️',migrate_types:'🔧'};
const SRCICON={alpaca:'🦙',sec:'🏛️',treasury:'🏦',yfinance:'🟣'};
const WHY={
 workers:['🐥 Workers & clients','Python processes on this box that talk to the lake. Pipeline workers claim jobs from the SQLite queue, call an API, and load rows. Each one embeds its own <b>DuckDB</b> (the dashed box): DuckDB builds Parquet files in memory, uploads them over the S3 API, then commits the file list to Postgres. The dashboard and the MCP servers are readers. Spill shows DuckDB writing to disk because it ran out of memory_limit.'],
 pg:['🐘 Postgres catalog (the metastore)','DuckLake keeps no data here, only metadata: which Parquet files make up each table, their row counts and min/max stats, and one row per commit (a snapshot). Every write is a Postgres transaction; when two writers commit at once, one rolls back and DuckLake retries it. Readers also end their read-only transactions with ROLLBACK, so rollbacks are never zero. Sessions below are live connections, matched to the process on this box that owns them.'],
 s3:['🪣 SeaweedFS','The object store. The <b>S3 gateway</b> speaks the S3 HTTP API that DuckDB uses. The <b>filer</b> maps object names to chunks and emits an event for every create and delete (what you see flying). <b>Volumes</b> are big append-only files on disk that hold the chunks; deleting an object only marks its bytes as garbage until a vacuum rewrites the volume.'],
};
let S3SEQ=0, SNAP=-1, prev=null, paused=false, first=true, CUR=null, STORAGE=null, SOURCE_OF={}, STAGE_TABLES={};
const items=[]; let queued=[];
const KINDS={s3c:['🪣','S3 create',true],s3d:['🗑️','S3 delete',true],commit:['📝','catalog commit',true],job:['🐥','job',true],sess:['🐘','session',false],info:['ℹ️','notes',true]};
const filt=Object.fromEntries(Object.entries(KINDS).map(([k,v])=>[k,v[2]]));let text='';

/* ---------- geometry ---------- */
function rel(el){const s=$('stage').getBoundingClientRect(),r=el.getBoundingClientRect();return{x:r.left-s.left,y:r.top-s.top,w:r.width,h:r.height}}
function fly(from,to,html,cls,delay=0,dur=1100){
  if(!from||!to||paused)return;
  const p=document.createElement('div');p.className='packet '+cls;p.innerHTML=html;p.style.visibility='hidden';$('stage').appendChild(p);
  const a=rel(from),b=rel(to),dx=p.offsetWidth/2,dy=p.offsetHeight/2;p.style.visibility='';
  const x0=a.x+a.w/2-dx,y0=a.y+a.h/2-dy,x1=b.x+b.w/2-dx,y1=b.y+b.h/2-dy;
  p.animate([{transform:`translate(${x0}px,${y0}px) scale(.5)`,opacity:0},{opacity:1,offset:.15},{transform:`translate(${x1}px,${y1}px) scale(1)`,opacity:1,offset:.85},{transform:`translate(${x1}px,${y1}px) scale(.5)`,opacity:0}],
    {duration:dur,delay,easing:'ease-in-out',fill:'both'}).onfinish=()=>{p.remove();bump(to)};
}
function bump(el,cls='hit'){if(!el)return;el.classList.remove(cls);void el.offsetWidth;el.classList.add(cls)}
function wire(a,b,color,w,spd,dashed){
  const A=rel(a),B=rel(b),leftToRight=B.x>A.x+A.w/2;
  const x1=leftToRight?A.x+A.w:A.x+A.w/2,y1=leftToRight?A.y+A.h/2:A.y+A.h,x2=leftToRight?B.x:B.x+B.w/2,y2=leftToRight?B.y+B.h/2:B.y;
  const c=leftToRight?Math.max(30,(x2-x1)/2):0,cy=leftToRight?0:Math.max(20,(y2-y1)/2);
  return `<path d="M${x1},${y1} C${x1+c},${y1+cy} ${x2-c},${y2-cy} ${x2},${y2}" stroke="${color}" stroke-width="${w}" ${dashed?`class="flow" style="--spd:${spd}s"`:'stroke-opacity=".35"'}/>`}

/* ---------- live poll ---------- */
function procKey(p){return 'p'+p.pid}
function procLabel(p){return p.script==='pipeline.py'?`worker · ${p.label}`:p.label}
function procIcon(p){return ICON[p.script.replace(/\.(py|sh)$/,'')]||'⚙️'}
let RATES={};
function render(d){
  const dt=prev?Math.max(.2,d.now-prev.now):null;
  SOURCE_OF=d.source_of||SOURCE_OF;STAGE_TABLES=d.stage_tables||STAGE_TABLES;
  /* rates per process */
  const pr=prev?Object.fromEntries(prev.procs.map(p=>[p.pid,p])):{};
  RATES={};d.procs.forEach(p=>{const o=pr[p.pid];RATES[p.pid]=o&&dt?{cpu:(p.cpu_ticks-o.cpu_ticks)/d.hz/dt*100,pgUp:(p.bytes.pg[0]-o.bytes.pg[0])/dt,pgDown:(p.bytes.pg[1]-o.bytes.pg[1])/dt,s3Up:(p.bytes.s3[0]-o.bytes.s3[0])/dt,s3Down:(p.bytes.s3[1]-o.bytes.s3[1])/dt}:{cpu:0,pgUp:0,pgDown:0,s3Up:0,s3Down:0}});
  /* status bar */
  const s3st=d.s3.status, live=s3st==='live';
  $('status').innerHTML=[`<span class="pill"><span class="dot ${live?'on':s3st.startsWith('connect')||s3st.startsWith('reconn')?'warn':'bad'}"></span>S3 event stream: ${esc(s3st)}</span>`,
    `<span class="pill"><span class="dot ${d.pg?'on':'bad'}"></span>catalog ${d.pg?d.pg.sessions.length+' sessions':'not Postgres'}</span>`,
    `<span class="pill">🐥 ${d.procs.filter(p=>p.script==='pipeline.py').length} workers · ${d.procs.length} lake clients</span>`,
    `<button id="pause" class="${paused?'off':''}">${paused?'▶ resume':'⏸ pause'}</button>`,
    `<button id="replay">🔁 replay recent S3 events</button>`].join('');
  $('pgaddr').textContent=d.endpoints.pg||'';$('s3addr').textContent=d.endpoints.s3||'';
  renderProcs(d);renderPg(d,dt);renderGw(d);
  /* events */
  const fresh=[];
  d.s3.events.forEach(e=>fresh.push({k:e.kind==='delete'||e.kind==='rmdir'?'s3d':'s3c',t:e.ts/1000,e}));
  if(d.s3.dropped)fresh.push({k:'info',t:d.now,text:`… ${fmt(d.s3.dropped)} more S3 events in this burst (showing the newest 600)`});
  (d.commits.events||[]).forEach(e=>fresh.push({k:'commit',t:Date.parse(e.at)/1000,e}));
  const seenJobs=new Set(items.filter(i=>i.k==='job').map(i=>i.id));
  (d.jobs.recent||[]).forEach(j=>{const id=j.job+'|'+j.at+'|'+j.status;if(!seenJobs.has(id))fresh.push({k:'job',t:Date.parse(j.at)/1000,id,e:j})});
  if(prev&&d.pg){const ps=Object.fromEntries((prev.pg?.sessions||[]).map(s=>[s.pid,s]));
    d.pg.sessions.forEach(s=>{const o=ps[s.pid];if(!o)fresh.push({k:'sess',t:d.now,text:`session ${s.pid} connected from ${who(s)}`,e:s});else if(o.state!==s.state)fresh.push({k:'sess',t:d.now,text:`session ${s.pid} (${who(s)}): ${o.state} → ${s.state}`,e:s})});
    (prev.pg?.sessions||[]).forEach(o=>{if(!d.pg.sessions.some(s=>s.pid===o.pid))fresh.push({k:'sess',t:d.now,text:`session ${o.pid} closed (${who(o)})`,e:o})})}
  fresh.sort((a,b)=>a.t-b.t);
  const history=first;
  if(!history&&!paused)animateBatch(d,fresh);
  fresh.forEach(f=>{f.fresh=!history;items.push(f)});
  while(items.length>1500)items.shift();
  if(!paused)renderEvents();
  /* filer ticker + rates from event timestamps */
  const recentS3=items.filter(i=>(i.k==='s3c'||i.k==='s3d')&&i.t>d.now-60);
  $('fc').textContent=fmt(recentS3.filter(i=>i.k==='s3c').length);$('fd').textContent=fmt(recentS3.filter(i=>i.k==='s3d').length);
  $('ticker').innerHTML=items.filter(i=>i.k==='s3c'||i.k==='s3d').slice(-5).reverse().map(i=>`<div>${i.k==='s3c'?'＋':'－'} ${esc(i.e.table||'')}/${esc((i.e.name||'').slice(0,26))} ${i.e.bytes?bytes(i.e.bytes):''}</div>`).join('')||'<div class="muted">no object events yet</div>';
  if(d.commits.head!=null)$('pgsnap').textContent='#'+fmt(d.commits.head);
  S3SEQ=d.s3.seq;SNAP=d.commits.head??SNAP;prev=d;first=false;
  drawWires();
  $('ts').textContent='updated '+new Date().toLocaleTimeString();
  if(CUR&&CUR.live)CUR.live();
}
function who(s){const p=(CURD?.procs||[]).find(p=>p.pid===s.local_pid)||(prev?.procs||[]).find(p=>p.pid===s.local_pid);
  return p?`${procIcon(p)} ${esc(procLabel(p))}`:esc(`${s.addr||'local socket'}:${s.port??''}`)}
let CURD=null;
function renderProcs(d){
  CURD=d;const box=$('procs'),keep=new Set();
  const running=d.jobs.running||[];
  d.procs.forEach(p=>{const k=procKey(p);keep.add(k);let el=$(k);
    if(!el){el=document.createElement('div');el.id=k;el.className='node proc';el.dataset.open='proc:'+p.pid;box.appendChild(el)}
    const r=RATES[p.pid]||{}, job=running.find(j=>p.worker_stages.includes(j.stage));
    const stuck=p.conns.pg.stuck+p.conns.s3.stuck;
    el.innerHTML=`<div class="top"><span class="ico">${procIcon(p)}</span><span class="nm">${esc(procLabel(p))}</span><span class="pid muted">pid ${p.pid}</span></div>
      <div class="job">${job?`🍞 <b>${esc(job.stage)}</b> ${esc(job.job.split(':').slice(1,3).join(':'))}`:p.script==='pipeline.py'?'<span class="muted">😴 waiting for a job</span>':`<span class="muted">${esc(p.cmd.split(' ').slice(-3).join(' '))}</span>`}</div>
      <div class="duck ${p.spill_bytes?'spill':''}">🦆 DuckDB · memory_limit ${esc(p.duckdb_memory)} · ${p.spill_bytes?`<b>spilling ${bytes(p.spill_bytes)} to disk</b>`:'no spill'}</div>
      <div class="chips"><span class="c ${r.cpu>50?'hot':''}">CPU ${num(r.cpu||0,0)}%</span><span class="c">RAM ${p.rss_mb>=1024?(p.rss_mb/1024).toFixed(1)+' GB':p.rss_mb+' MB'}</span>
        <span class="c" title="connections to the catalog">🐘 ${p.conns.pg.open}</span><span class="c" title="connections to S3">🪣 ${p.conns.s3.open}</span>
        ${stuck?`<span class="c warn" title="pooled keep-alive connections the server already closed (CLOSE-WAIT); DuckDB's HTTP pool keeps up to 100 per process and only notices on reuse">💤 ${stuck} stale</span>`:''}
        ${r.s3Up>1?`<span class="c hot">↑S3 ${rate(r.s3Up)}</span>`:''}${r.s3Down>1?`<span class="c hot">↓S3 ${rate(r.s3Down)}</span>`:''}${r.pgUp+r.pgDown>1?`<span class="c">🐘 ${rate(r.pgUp+r.pgDown)}</span>`:''}</div>`;
    el.classList.toggle('sel',CUR?.key==='proc:'+p.pid)});
  [...box.children].forEach(el=>{if(!keep.has(el.id))el.remove()});
  if(!d.procs.length)box.innerHTML='<div class="muted">No lake clients on this box. Start a worker: <code>pipeline.py worker --stages alpaca --loop</code></div>';
}
let PGRATE={};
function renderPg(d,dt){
  const pg=d.pg;if(!pg){$('sessions').innerHTML='<div class="muted">catalog is SQLite (local); no sessions</div>';return}
  const o=prev?.pg;
  if(o&&dt){const r=k=>Math.max(0,(pg.db[k]-o.db[k])/dt);
    PGRATE={c:r('xact_commit'),r:r('xact_rollback'),w:r('tup_inserted')+r('tup_updated')+r('tup_deleted')};
    $('pgc').textContent=num(PGRATE.c);$('pgr').textContent=num(PGRATE.r);$('pgw').textContent=num(PGRATE.w);}
  const box=$('sessions');
  box.innerHTML=pg.sessions.map(s=>`<div class="sess ${esc((s.state||'').replace(/ /g,'-'))}" id="sess-${s.port}" data-open="sess:${s.pid}" title="${esc(s.query)}">
    <div><span class="dot ${s.state==='active'?'on':s.state==='idle in transaction'?'warn':''}"></span><b>${esc(s.state||'?')}</b> ${s.state_s!=null?s.state_s+'s':''} · ${who(s)} <span class="muted">· backend ${s.pid}</span></div>
    <div class="q">${esc(s.query||'')}</div></div>`).join('')||'<div class="muted">no sessions</div>';
  if(o&&dt){const ot=Object.fromEntries(o.tables.map(t=>[t.name,t]));
    const hot=pg.tables.map(t=>{const p=ot[t.name];return{...t,w:p?Math.max(0,(t.ins+t.upd+t.del-p.ins-p.upd-p.del)/dt):0}}).filter(t=>t.w>0).sort((a,b)=>b.w-a.w).slice(0,6);
    const mx=Math.max(1,...hot.map(t=>t.w));
    $('hot').innerHTML=hot.length?'<div class="muted" style="cursor:default">catalog tables being written right now</div>'+hot.map(t=>`<div data-open="ctab:${esc(t.name)}"><span class="n">${esc(t.name.replace('ducklake_',''))}</span><i style="width:${Math.round(40*t.w/mx)}%"></i><span class="muted">${num(t.w)} rows/s</span></div>`).join(''):'<div class="muted" style="cursor:default">no catalog writes this second</div>'}
}
function renderGw(d){
  const open=d.procs.reduce((a,p)=>a+p.conns.s3.open,0),stuck=d.procs.reduce((a,p)=>a+p.conns.s3.stuck,0);
  const up=d.procs.reduce((a,p)=>a+(RATES[p.pid]?.s3Up||0),0),down=d.procs.reduce((a,p)=>a+(RATES[p.pid]?.s3Down||0),0);
  $('gwc').textContent=fmt(open);$('gwstuck').textContent=fmt(stuck);
  $('gwup').textContent=rate(up);$('gwdown').textContent=rate(down);
}
function drawWires(){
  const svg=$('wires'),d=CURD;if(!d)return;let h='';
  const filer=$('filer'),gw=$('gw'),vn=$('volnode');
  d.procs.forEach(p=>{const el=$(procKey(p));if(!el)return;const r=RATES[p.pid]||{};
    p.conns.pg.ports.forEach(port=>{const s=$('sess-'+port);if(!s)return;const st=(d.pg?.sessions||[]).find(x=>x.port===port)?.state;
      const col=st==='active'?'#1a9e3a':st==='idle in transaction'?'#d98a00':'#7a72a8',busy=st==='active'||r.pgUp+r.pgDown>200;
      h+=wire(el,s,col,busy?3:2,1.2,busy)});
    if(p.conns.s3.open){const t=(r.s3Up||0)+(r.s3Down||0),busy=t>1;
      h+=wire(el,gw,'#e07b00',Math.min(9,2+Math.log10(1+t)/1.2+(p.conns.s3.open>1?1:0)),Math.max(.25,2-Math.log10(1+t)/4),busy)}});
  h+=wire(gw,filer,'#e07b00',2.5,1,false)+wire(filer,vn,'#e07b00',2.5,1,false);
  svg.innerHTML=h;
}
window.addEventListener('resize',()=>drawWires());

/* ---------- animation of a poll's events ---------- */
function attribute(kind,table){
  const ps=CURD?.procs||[];const by=k=>ps.map(p=>[p,RATES[p.pid]?.[k]||0]).filter(x=>x[1]>0).sort((a,b)=>b[1]-a[1])[0]?.[0];
  let p=kind==='s3'?by('s3Up'):by('pgUp');
  if(!p&&table){const src=SOURCE_OF[table];p=ps.find(x=>x.script==='pipeline.py'&&x.worker_stages.some(s=>(STAGE_TABLES[s]||[]).includes(table)))||ps.find(x=>x.script==='maintain_lake.py')}
  return p?$(procKey(p)):null}
function animateBatch(d,fresh){
  const cre=fresh.filter(f=>f.k==='s3c'&&f.e.kind==='create'),del=fresh.filter(f=>f.k==='s3d'),com=fresh.filter(f=>f.k==='commit'),jobs=fresh.filter(f=>f.k==='job');
  cre.slice(-12).forEach((f,i)=>{const src=attribute('s3',f.e.table)||$('gw'),vol=$('vol-'+(f.e.volumes[0]??''))||$('volnode'),dl=i*160;
    const lab=`📄 ${esc(f.e.table||'')} ${bytes(f.e.bytes)}`;fly(src,$('gw'),lab,'s3',dl);fly($('gw'),$('filer'),lab,'s3',dl+700,800);fly($('filer'),vol,`💾 v${f.e.volumes.join(',')}`,'s3',dl+1300,800)});
  if(cre.length>12)addItem({k:'info',t:d.now,text:`… animated 12 of ${fmt(cre.length)} uploads in that poll`});
  if(del.length){const byVol={};del.forEach(f=>(f.e.volumes.length?f.e.volumes:['?']).forEach(v=>byVol[v]=(byVol[v]||0)+1));
    Object.entries(byVol).slice(0,8).forEach(([v,n],i)=>fly($('filer'),$('vol-'+v)||$('volnode'),`🗑️ ${n>1?'×'+fmt(n):esc(del[0].e.table||'')}`,'del',i*150))}
  com.slice(-10).forEach((f,i)=>{const t=f.e.changes?.find(c=>c.table)?.table;fly(attribute('pg',t)||$('pg'),$('pg'),`📝 #${f.e.id} ${esc((f.e.changes||[]).map(c=>c.kind).join(','))}`,'pg',i*180)});
  jobs.forEach(f=>{if(f.e.status!=='done')return;const p=CURD.procs.find(p=>p.worker_stages.includes(f.e.stage));if(p)bump($(procKey(p)))});
}

/* ---------- timeline ---------- */
function addItem(i){items.push({...i,fresh:true});if(!paused)renderEvents()}
function describe(i){
  if(i.k==='s3c'||i.k==='s3d'){const e=i.e;return `${e.kind==='create'?'uploaded':e.kind==='delete'?'deleted':e.kind} <b>${esc(e.table||'')}</b>/${esc(e.name)} ${e.bytes?'· '+bytes(e.bytes):''} ${e.volumes.length?'· volume '+e.volumes.join(','):''}${e.delete_file?' · (delete file)':''}`}
  if(i.k==='commit'){const e=i.e,ch=(e.changes||[]).map(c=>`<b>${esc(c.kind)}</b> ${esc(c.table||'')}`).join(', ');const a=Object.values(e.added||{}),r=Object.values(e.removed||{});
    const f=a.reduce((s,x)=>s+x.files,0),rows=a.reduce((s,x)=>s+x.rows,0),gone=r.reduce((s,x)=>s+x.files,0);
    return `snapshot <b>#${e.id}</b>: ${ch||'commit'}${f?` · +${f} file${f>1?'s':''}, ${fmt(rows)} rows`:''}${gone?` · ${gone} file${gone>1?'s':''} retired`:''}`}
  if(i.k==='job'){const j=i.e;return `${j.status==='done'?'✅':j.status==='failed'?'💀':'🔁'} <b>${esc(j.stage)}</b> ${esc(j.job.split(':').slice(1,3).join(':'))} ${j.status==='done'?'· '+fmt(j.rows)+' rows':j.status}`}
  return i.text}
function visible(i){if(!filt[i.k])return false;if(!text)return true;return describe(i).toLowerCase().includes(text)}
function renderEvents(){
  const list=items.filter(visible).slice(-300).reverse();
  $('events').innerHTML=list.map((i,n)=>`<div class="ev ${i.fresh?'fresh':''}" data-ev="${items.indexOf(i)}"><span class="t">${new Date(i.t*1000).toLocaleTimeString()}</span><span>${(KINDS[i.k]||['•'])[0]}</span><span class="x">${describe(i)}</span></div>`).join('')||'<div class="muted" style="padding:6px">nothing yet: start a worker or run maintain_lake.py and watch</div>';
  items.forEach(i=>i.fresh=false);
}
function renderFilters(){
  $('filters').innerHTML=Object.entries(KINDS).map(([k,v])=>`<button data-f="${k}" class="${filt[k]?'':'off'}">${v[0]} ${v[1]}</button>`).join('')+`<input id="q" placeholder="filter: table, kind, file…" value="${esc(text)}">`;
  $('q').addEventListener('input',e=>{text=e.target.value.toLowerCase().trim();renderEvents()})}

/* ---------- storage ---------- */
async function pollStorage(){
  try{const s=STORAGE=await get('api/stack/storage');
    const vs=s.volumes.filter(v=>v.bytes>0||v.files>0),mx=Math.max(1,...vs.map(v=>v.bytes));
    const garbage=vs.reduce((a,v)=>a+v.garbage,0),total=vs.reduce((a,v)=>a+v.bytes,0);
    $('volsub').textContent=`${vs.length} volumes · ${bytes(total)} on disk${garbage?` · ${bytes(garbage)} garbage awaiting vacuum`:''}`;
    $('vols').innerHTML=vs.map(v=>`<div class="vol" id="vol-${v.id}" data-open="vol:${v.id}" title="volume ${v.id} · ${esc(v.collection)}\n${bytes(v.bytes)} · ${fmt(v.files)} files\n${bytes(v.garbage)} garbage (${fmt(v.deleted_files)} deleted)"><div class="fill" style="height:${Math.max(3,v.bytes/mx*100)}%"></div><div class="junk" style="bottom:0;height:${v.bytes?Math.min(100,v.garbage/mx*100):0}%"></div><span class="id">${v.id}</span></div>`).join('');
    const rows=Object.entries(s.folders).filter(([t,f])=>f.bytes>0).sort((a,b)=>b[1].bytes-a[1].bytes),fm=Math.max(1,...rows.map(r=>r[1].bytes));
    $('folders').innerHTML='<div class="muted" style="margin:4px 0 2px">bucket folders: <span style="color:#e07b00">■</span> live in catalog <span style="color:#c0392b">■</span> in bucket but not live (delete files, retired, awaiting cleanup) · click to audit</div>'+rows.map(([t,f])=>{const c=s.catalog[t]?.bytes||0,live=Math.min(c,f.bytes),extra=Math.max(0,f.bytes-c);
      return `<div class="folder" data-open="folder:${esc(t)}"><span class="nm">${esc(t)}</span><span class="track" style="width:${Math.max(4,f.bytes/fm*100)}%"><i style="width:${live/f.bytes*100}%;background:#e07b00"></i><i style="width:${extra/f.bytes*100}%;background:#c0392b"></i></span><span class="muted">${bytes(f.bytes)}</span></div>`}).join('');
    drawWires();
  }catch(e){$('volsub').textContent='⚠️ '+e.message}}

/* ---------- drawer ---------- */
function kv(o){return '<table>'+Object.entries(o).map(([k,v])=>`<tr><td>${esc(k)}</td><td>${v}</td></tr>`).join('')+'</table>'}
function openDrawer(title,html,key,live){CUR={key,live};$('dt').innerHTML=title;$('db').innerHTML=html;$('drawer').classList.add('open');document.querySelectorAll('.node').forEach(n=>n.classList.toggle('sel',n.dataset.open===key))}
function closeDrawer(){CUR=null;$('drawer').classList.remove('open');document.querySelectorAll('.node.sel').forEach(n=>n.classList.remove('sel'))}
async function openKey(key){
  const [kind,arg]=key.split(/:(.*)/s);
  if(kind==='pg'||kind==='gw'||kind==='filer'||kind==='vols'){const w=WHY[kind==='pg'?'pg':'s3'];openDrawer(w[0],`<div class="explain">${w[1]}</div>`+(kind==='pg'&&CURD?.pg?kv({'database size':bytes(CURD.pg.db.bytes),'commits (all time)':fmt(CURD.pg.db.xact_commit),'rollbacks (all time)':fmt(CURD.pg.db.xact_rollback),'rows inserted / updated / deleted':`${fmt(CURD.pg.db.tup_inserted)} / ${fmt(CURD.pg.db.tup_updated)} / ${fmt(CURD.pg.db.tup_deleted)}`,'cache hit rate':(CURD.pg.db.blks_hit/Math.max(1,CURD.pg.db.blks_hit+CURD.pg.db.blks_read)*100).toFixed(2)+'%'}):'')+(kind==='vols'&&STORAGE?`<p>Volume size limit: ${STORAGE.volume_limit_gb??'?'} GB. Run <code>scripts/maintain_lake.py</code> (it vacuums) to reclaim garbage.</p>`:''),key);return}
  if(kind==='proc'){const pid=+arg;const load=async()=>{try{const p=await get('api/stack/proc?pid='+pid),c=CURD?.procs.find(x=>x.pid===pid),r=RATES[pid]||{};
      if(CUR?.key!==key)return;
      $('db').innerHTML=`<div class="explain">${p.script==='pipeline.py'?'A pipeline worker: claims jobs from <code>data/jobs.sqlite</code>, fetches from the source API, and loads rows through its embedded DuckDB, which uploads Parquet to S3 and commits to the catalog.':p.script==='duckpond.py'?'This dashboard. It reads the queue, the catalog and Parquet footers; it never writes to the lake.':p.script==='mcp_lake.py'?'The read-only MCP server Claude uses for ad-hoc SQL over the lake.':p.script==='maintain_lake.py'?'Lake maintenance: merges small files, expires snapshots, deletes unreferenced files, vacuums SeaweedFS.':'A process with connections to the lake.'}</div>`+
        kv({'command':`<code>${esc(p.cmd)}</code>`,'CPU':num(r.cpu||0,0)+'%','RAM':p.rss_mb+' MB','DuckDB memory_limit':esc(p.duckdb_memory),'DuckDB spill on disk':bytes(p.spill_bytes),
          'catalog connections':c?`${c.conns.pg.open} open${c.conns.pg.stuck?`, ${c.conns.pg.stuck} stale`:''}`:'—','S3 connections':c?`${c.conns.s3.open} open${c.conns.s3.stuck?`, ${c.conns.s3.stuck} stale in CLOSE-WAIT (pooled keep-alive connections SeaweedFS already closed; DuckDB's HTTP pool holds up to 100 and drops them when it next reuses one)`:''}`:'—',
          'catalog traffic':`↑ ${rate(r.pgUp||0)} ↓ ${rate(r.pgDown||0)}`,'S3 traffic':`↑ ${rate(r.s3Up||0)} ↓ ${rate(r.s3Down||0)}`,'log':esc(p.log||'(stdout not a log file)')})+
        (p.log_tail.length?`<h4 style="margin:10px 0 4px">log tail <span class="muted">(refreshes live)</span></h4><pre>${esc(p.log_tail.join('\n'))}</pre>`:'');
    }catch(e){$('db').innerHTML=`<div class="muted">${esc(e.message)} (the process may have exited)</div>`}};
    const c=CURD?.procs.find(x=>x.pid===pid);openDrawer(c?`${procIcon(c)} ${esc(procLabel(c))}`:'process '+pid,'<div class="muted">loading…</div>',key,load);load();return}
  if(kind==='sess'){const pid=+arg;openDrawer('🐘 catalog session '+pid,'<div class="muted">loading…</div>',key);
    try{const s=await get('api/stack/session?pid='+pid),c=CURD?.pg?.sessions.find(x=>x.pid===pid);
      $('db').innerHTML=`<div class="explain">One Postgres connection to the catalog. <b>active</b> = running a statement; <b>idle in transaction</b> = holding a transaction open between statements (DuckDB's postgres scanner reads catalog tables with COPY inside a transaction).</div>`+
        kv({'owner':c?who(c):'—','state':esc(s.state),'wait':esc([s.wait_event_type,s.wait_event].filter(Boolean).join(' / ')||'—'),'connected since':esc(s.backend_start),'transaction since':esc(s.xact_start||'—'),'statement since':esc(s.query_start||'—')})+`<h4 style="margin:10px 0 4px">current / last statement</h4><pre>${esc(s.query)}</pre>`}catch(e){$('db').innerHTML=`<div class="muted">${esc(e.message)} (session gone)</div>`}return}
  if(kind==='vol'){const v=STORAGE?.volumes.find(x=>x.id===+arg);if(!v)return;
    openDrawer(`💾 volume ${v.id}`,`<div class="explain">A SeaweedFS volume is one large append-only file on the lake host's disk. Uploaded objects are appended as chunks; deleting an object only marks its chunk as garbage. A vacuum copies the live chunks into a fresh volume and frees the rest.</div>`+
      kv({'collection':esc(v.collection),'server':esc(v.node),'size on disk':bytes(v.bytes),'objects (chunks)':fmt(v.files),'deleted chunks':fmt(v.deleted_files),'garbage bytes':`${bytes(v.garbage)} (${(v.garbage/Math.max(1,v.bytes)*100).toFixed(1)}%)`,'vacuums so far':fmt(v.compactions),'read-only':v.read_only?'yes':'no','fill vs limit':STORAGE.volume_limit_gb?((v.bytes/(STORAGE.volume_limit_gb*1073741824))*100).toFixed(2)+'%':'—'}),key);return}
  if(kind==='folder'){const t=arg;openDrawer(`📁 ${esc(t)}/ in the bucket`,'<div class="muted">listing the bucket folder and matching every object to the catalog…</div>',key);
    try{const a=await get('api/stack/audit?table='+encodeURIComponent(t));
      const order=['live data','live delete','retired data','retired delete','dropped table version (data)','dropped table version (delete)','awaiting cleanup','orphan (not in catalog)'];
      const g=Object.entries(a.groups).sort((x,y)=>order.indexOf(x[0])-order.indexOf(y[0]));
      $('db').innerHTML=`<div class="explain">Every object in the table's bucket folder, matched to the catalog. <b>live</b> files make up the table now. <b>retired</b> ones were replaced by deletes or rewrites, but a snapshot in the time-travel window still points at them. <b>awaiting cleanup</b>: no snapshot needs them (compaction inputs land here at once); <code>cleanup_old_files</code> deletes them. <b>dropped table version</b>: files of a table that was dropped or rebuilt (a rebuilt table gets a new folder such as <code>name__v2/</code>, since a rename doesn't move files); they go once the drop is older than the time-travel window. <b>orphans</b> are unknown to the catalog (usually a commit that lost a race). <b>missing</b> would mean data loss.</div>
        ${kv({'bucket folders':a.folders.map(f=>`<code>${esc(f)}/</code>`).join(' '),'objects in those folders':fmt(a.objects),'missing (catalog says live, bucket has none)':a.missing_count?`<b style="color:var(--bad)">${a.missing_count}</b>`:'0 ✅'})}
        ${g.map(([k,v])=>`<h4 style="margin:10px 0 2px">${esc(k)} · ${fmt(v.files)} files · ${bytes(v.bytes)}</h4><div class="muted">${v.examples.map(([n,s])=>esc(n)+' · '+bytes(s)).join('<br>')}${v.files>v.examples.length?'<br>…':''}</div>`).join('')}`}catch(e){$('db').innerHTML=`<div class="muted">${esc(e.message)}</div>`}return}
  if(kind==='ctab'){const t=CURD?.pg?.tables.find(x=>x.name===arg);if(!t)return;
    openDrawer(`🐘 ${esc(t.name)}`,`<div class="explain">A catalog table inside Postgres. DuckLake writes to it on every commit; dead rows are old versions Postgres autovacuum will reclaim.</div>`+kv({'live rows':fmt(t.live),'dead rows':fmt(t.dead),'size':bytes(t.bytes),'inserted (all time)':fmt(t.ins),'updated':fmt(t.upd),'deleted':fmt(t.del)})+`<p><a href="lake">Open it in Under the Pond →</a></p>`,key);return}
  if(kind==='ev'){const i=items[+arg];if(!i)return;
    if(i.k==='s3c'||i.k==='s3d'){const e=i.e;openDrawer(`${KINDS[i.k][0]} object ${esc(e.kind)}`,`<div class="explain">${e.kind==='create'?'A worker (through DuckDB) uploaded a Parquet object over the S3 API. It exists in the bucket now, but no reader can see it until the catalog commit that lists it lands.':'The object was deleted from the bucket, normally by <code>cleanup_old_files</code> after no snapshot needed it. Its bytes stay in the volume as garbage until a vacuum.'}</div>`+
      kv({'path':`<code>${esc(e.path)}</code>`,'table':esc(e.table||'—'),'size':bytes(e.bytes),'volume(s)':esc(e.volumes.join(', ')||'—'),'kind':e.delete_file?'delete file (row positions to hide)':'data file','time':new Date(e.ts).toLocaleString()}),'ev:'+arg)}
    else if(i.k==='commit'){const e=i.e;openDrawer(`📝 snapshot #${e.id}`,`<div class="explain">One catalog transaction. After it commits, every new reader sees the lake as of this snapshot.</div>`+kv({'time':esc(e.at),'changes':(e.changes||[]).map(c=>esc(c.kind+(c.table?' '+c.table:''))).join('<br>')||'—',
      'files added':Object.entries(e.added||{}).map(([t,x])=>`${esc(t)}: ${x.files} data + ${x.deletes} delete files, ${fmt(x.rows)} rows, ${bytes(x.bytes)}`).join('<br>')||'none (inlined in the catalog, or metadata only)',
      'files retired':Object.entries(e.removed||{}).map(([t,x])=>`${esc(t)}: ${x.files} data + ${x.deletes} delete files`).join('<br>')||'none'}),'ev:'+arg)}
    else if(i.k==='job'){const j=i.e;openDrawer(`🐥 job ${esc(j.status)}`,kv({'stage':esc(j.stage),'job':`<code>${esc(j.job)}</code>`,'rows':fmt(j.rows),'attempts':fmt(j.attempts),'at':esc(j.at)}),'ev:'+arg)}
    else openDrawer('ℹ️ note',`<p>${i.text}</p>`,'ev:'+arg);return}
}
document.addEventListener('click',e=>{
  const w=e.target.closest('[data-why]');if(w){const x=WHY[w.dataset.why];openDrawer(x[0],`<div class="explain">${x[1]}</div>`,'why');return}
  const f=e.target.closest('[data-f]');if(f){filt[f.dataset.f]=!filt[f.dataset.f];f.classList.toggle('off');renderEvents();return}
  const ev=e.target.closest('[data-ev]');if(ev){openKey('ev:'+ev.dataset.ev);return}
  const o=e.target.closest('[data-open]');if(o){openKey(o.dataset.open);return}
  if(e.target.id==='pause'){paused=!paused;e.target.textContent=paused?'▶ resume':'⏸ pause';e.target.classList.toggle('off',paused);if(!paused)renderEvents();return}
  if(e.target.id==='replay'){const evs=items.filter(i=>i.k==='s3c'||i.k==='s3d').slice(-24);if(!evs.length){addItem({k:'info',t:Date.now()/1000,text:'no S3 events to replay yet'});return}
    addItem({k:'info',t:Date.now()/1000,text:`🔁 replaying ${evs.length} S3 events`});
    evs.forEach((f,i)=>setTimeout(()=>{if(f.k==='s3c'){const src=attribute('s3',f.e.table)||$('gw'),lab=`📄 ${esc(f.e.table||'')} ${bytes(f.e.bytes)}`;fly(src,$('gw'),lab,'s3');fly($('gw'),$('filer'),lab,'s3',700,800);fly($('filer'),$('vol-'+f.e.volumes[0])||$('volnode'),`💾 v${f.e.volumes.join(',')}`,'s3',1300,800)}
      else fly($('filer'),$('vol-'+f.e.volumes[0])||$('volnode'),`🗑️ ${esc(f.e.table||'')}`,'del')},i*450));return}
  if(e.target.id==='dclose')closeDrawer()});
document.addEventListener('keydown',e=>{if(e.key==='Escape')closeDrawer()});
renderFilters();
let busy=false;
async function tick(){if(busy)return;busy=true;try{render(await get(`api/stack/live?s3=${S3SEQ}&snap=${SNAP}`))}catch(e){$('status').innerHTML=`<span class="pill"><span class="dot bad"></span>${esc(e.message)}</span>`}finally{busy=false}}
tick();pollStorage();setInterval(tick,1500);setInterval(pollStorage,20000);
</script></body></html>'''
