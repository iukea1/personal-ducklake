"""stock-lake operations status: one read-only snapshot as compact markdown tables (3-25 s).

    .venv/bin/python .claude/skills/lake-ops/scripts/status.py             # everything
    .venv/bin/python .claude/skills/lake-ops/scripts/status.py --no-lake   # skip the lake (freshness) queries
    .venv/bin/python .claude/skills/lake-ops/scripts/status.py --json      # same data as JSON
    ... --since 2026-11-28T23:30   # count "done" (and %) from this UTC time instead of the last 24 h

Sections: processes (pipeline workers with their stages, cron scripts, backfill, maintenance, dashboards, derive...),
ports (8765 duckpond, 8600 Optlab, 3070 Dagster, 8780 web-collector /readyz, tailnet HTTPS), memory, queue per stage (data/jobs.sqlite opened mode=ro),
freshness (contracts.FRESHNESS, the same newest-value SQL check_data.py uses, on a READ_ONLY lake attach),
Dagster (active runs with their containers, schedule states, from the GraphQL API on :3070 and `docker ps`), last cron
runs (data/logs/*.log markers; a job runs as its cron script or as a Dagster run), the check_data heartbeat
(heartbeat.py), maintenance passes (maintain_loop.sh or the Dagster maintain_* schedules) and OOM kills, crontab.
Processes inside a Dagster run container are listed with cwd `dagster:<job>`.
Never writes: no writable Lake(), no queue writes, no signals. Safe while workers run.
"""
import argparse
import concurrent.futures
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
os.chdir(REPO)  # collectors.ROOT is DATA_DIR ('data') resolved against the cwd
sys.path.insert(0, str(REPO))
LOGS = REPO / 'data' / 'logs'
from stock_lake.ops import dagster_state  # noqa: E402  (stdlib only)
SCRIPTS = ('backfill.py', 'derive.py', 'build_gold.py', 'build_iv_daily.py', 'maintain_lake.py', 'check_data.py',
           'seed_minute_bars.py', 'load_macro_events.py', 'rollback_gold.py', 'migrate_types.py',
           'seed_option_bars.py', 'seed_delisted_prices.py')
SHELLS = ('morning.sh', 'nightly.sh', 'weekly.sh', 'option_snapshots.sh', 'maintain_loop.sh')
CRON_LOGS = {  # log -> regex of its run-start line
    'morning': r'morning refresh', 'option_snapshots': r'snapshots for', 'nightly': r'nightly minute bars',
    'weekly': r'weekly refresh'}
NIGHTLY = {'option_bars_1m', 'stock_bars_1m', 'option_intraday_daily', 'stock_bars_1h'}


def md(headers, rows):
    if not rows:
        return '(none)'
    out = ['| ' + ' | '.join(headers) + ' |', '|' + '---|' * len(headers)]
    out += ['| ' + ' | '.join('' if v is None else str(v) for v in r) + ' |' for r in rows]
    return '\n'.join(out)


def dur(seconds):
    if seconds is None:
        return ''
    s = int(seconds)
    return f'{s // 86400}d{s % 86400 // 3600}h' if s >= 86400 else f'{s // 3600}h{s % 3600 // 60:02d}m' \
        if s >= 3600 else f'{s // 60}m{s % 60:02d}s'


def run(cmd, timeout=10):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


# ---------------------------------------------------------------- processes
def processes():
    uptime = float(open('/proc/uptime').read().split()[0])
    tick = os.sysconf('SC_CLK_TCK')
    rows = {}
    containers = dagster_state.run_containers()
    for pid in filter(str.isdigit, os.listdir('/proc')):
        try:
            argv = open(f'/proc/{pid}/cmdline', 'rb').read().decode(errors='replace').split('\0')[:-1]
            stat = open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()
            rss = next((int(l.split()[1]) for l in open(f'/proc/{pid}/status') if l.startswith('VmRSS')), 0)
            cwd = os.readlink(f'/proc/{pid}/cwd')
        except (OSError, StopIteration):
            continue
        if not argv:
            continue
        exe = os.path.basename(argv[0])
        py = exe.startswith('python')
        base = [os.path.basename(a) for a in argv]
        role = detail = None
        if py and 'duckpond.py' in base[1:2]:
            role, detail = 'duckpond', ' '.join(argv[2:])
        elif py and 'webapp.server' in argv:
            role, detail = 'optlab', ' '.join(argv[argv.index('webapp.server') + 1:])
        elif py and 'pipeline.py' in base and len(argv) > base.index('pipeline.py') + 1:
            i = base.index('pipeline.py')
            role = f'pipeline {argv[i + 1]}'
            detail = ' '.join(argv[i + 2:])
        elif py and 'mcp_lake.py' in base:
            role = 'mcp_lake'
        elif py and any(s in base[1:3] for s in SCRIPTS):
            name = next(s for s in SCRIPTS if s in base[1:3])
            role, detail = name, ' '.join(argv[base.index(name) + 1:])
        elif exe in ('bash', 'sh', 'timeout') and any(s in base for s in SHELLS):
            role = next(s for s in SHELLS if s in base)
        if not role:
            continue
        age = uptime - int(stat[19]) / tick
        where = dagster_state.dagster_job(pid, containers) or ('' if cwd == str(REPO) else os.path.relpath(cwd, REPO))
        key = (role, detail) if role in SHELLS or role == 'mcp_lake' else (role, detail, pid)
        r = rows.setdefault(key, {'role': role, 'pids': [], 'up_s': 0, 'rss_mb': 0, 'detail': detail or '',
                                  'cwd': where})
        r['pids'].append(int(pid))
        r['up_s'] = max(r['up_s'], int(age))
        r['rss_mb'] += rss // 1024
    return sorted(rows.values(), key=lambda r: (r['role'], -r['up_s']))


# ---------------------------------------------------------------- ports, memory
def http(url):
    t = time.time()
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            return f'{r.status} {int((time.time() - t) * 1000)} ms'
    except Exception as e:  # noqa: BLE001  (report whatever went wrong)
        return f'DOWN ({type(e).__name__})'


def ports():
    listening = set(re.findall(r':(\d+)\s', run(['ss', '-ltnH'])))
    serve = run(['tailscale', 'serve', 'status'], timeout=5)
    tailnet = dict((m[1], m[0]) for m in re.findall(r'(https://\S+?)\s.*?\n\|-- / proxy http://127\.0\.0\.1:(\d+)', serve))
    out = []
    for port, name, probe in (('8765', 'duckpond', '/'), ('8600', 'optlab', '/api/meta'),
                              ('3070', 'dagster', '/server_info'), ('8780', 'web-collector', '/readyz')):
        out.append({'port': port, 'app': name, 'listening': port in listening,
                    'http': http(f'http://127.0.0.1:{port}{probe}') if port in listening else 'not listening',
                    'tailnet': tailnet.get(port, '')})
    return out


def memory():
    m = {l.split(':')[0]: int(l.split()[1]) // 1024 ** 2 for l in open('/proc/meminfo')}
    return {'total_gb': m['MemTotal'], 'available_gb': m['MemAvailable'], 'free_gb': m['MemFree'],
            'swap_used_gb': m['SwapTotal'] - m['SwapFree'], 'swap_total_gb': m['SwapTotal']}


# ---------------------------------------------------------------- queue
def queue(since):
    path = REPO / 'data' / 'jobs.sqlite'
    if not path.exists():
        return {'error': f'no {path}'}
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10)
    now = datetime.now(timezone.utc)
    iso = lambda d: d.isoformat(timespec='seconds')
    ten = iso(now - timedelta(minutes=10))
    try:
        rows = db.execute('''SELECT stage,
              sum(status='pending' AND next_run <= :now), sum(status='pending' AND next_run > :now),
              sum(status='running' AND leased_until >= :now), sum(status='running' AND leased_until < :now),
              sum(status='retry'), sum(status='failed'),
              sum(status='done' AND updated_at >= :since), sum(status='done' AND updated_at >= :ten),
              sum(CASE WHEN status='done' AND updated_at >= :ten THEN row_count ELSE 0 END),
              max(CASE WHEN status='done' THEN updated_at END)
            FROM jobs GROUP BY stage''', {'now': iso(now), 'since': since, 'ten': ten}).fetchall()
        errors = {}
        for stage, status, err, at in db.execute(
                "SELECT stage, status, last_error, updated_at FROM jobs WHERE status IN ('retry','failed') "
                "ORDER BY updated_at DESC LIMIT 200"):
            errors.setdefault(stage, f'{status} {at[5:16]}: ' + ' '.join((err or '').split())[:110])
    finally:
        db.close()
    out = []
    for stage, ready, deferred, running, stale, retry, failed, done_since, done10, rows10, last in rows:
        left = ready + deferred + running + stale + retry
        if not (left or failed or done10):
            continue
        jpm = done10 / 10
        out.append({'stage': stage, 'ready': ready, 'deferred': deferred, 'running': running, 'stale_lease': stale,
                    'retry': retry, 'failed': failed, 'done_since': done_since,
                    'pct': round(100 * done_since / (done_since + left)) if done_since + left else None,
                    'jobs_per_min': round(jpm, 1), 'rows_per_min': round(rows10 / 10),
                    'eta': dur(left / jpm * 60) if jpm and left else ('' if not left else 'no progress 10m'),
                    'last_done': last and last[5:16], 'last_error': errors.get(stage, '')})
    return out


# ---------------------------------------------------------------- freshness (read-only lake)
def freshness():
    os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '1GB')
    import collectors  # noqa: F401  (loads .env -> shared prod lake; without it Lake() is an empty local one)
    import contracts
    from lake import Lake
    tmp = Path(tempfile.mkdtemp(prefix='lake-ops-status-'))
    lk = Lake(tmp / 'lake', read_only=True)  # READ_ONLY: never syncs views; scratch root keeps data/ clean
    out = []
    try:
        db = lk.db
        catalog = 'postgres (prod)' if os.getenv('DUCKLAKE_PG') else 'LOCAL sqlite: .env not loaded?'
        last_final = db.execute(f'SELECT {contracts._LAST_FINAL}').fetchone()[0]
        for table, (col, basis, max_lag) in contracts.FRESHNESS.items():
            # newest value: the same expression as contracts.freshness_check (catalog stats for big tables)
            is_time = col.endswith('_at')
            newest = contracts.FRESHNESS_NEWEST.get(table) or (
                contracts._FILE_MAX.format(type='TIMESTAMPTZ' if is_time else 'DATE', table=table, column=col)
                if table in contracts.FRESHNESS_FROM_CATALOG else f'(SELECT max({col}) FROM lake.{table})')
            day = "(newest AT TIME ZONE 'America/New_York')::DATE" if is_time else 'newest'
            try:
                if basis == 'days':
                    n, lag = db.execute(f"SELECT newest, date_diff('hour', newest, now()) / 24.0 "
                                        f'FROM (SELECT {newest} AS newest)').fetchone()
                    stale = n is None or lag > max_lag
                    lag_s = f'{lag:.1f} d' if lag is not None else ''
                else:
                    n, lag = db.execute(f'''SELECT newest, (SELECT count(*) FROM lake.sessions s
                            WHERE s.trade_date > coalesce({day}, DATE '1900-01-01') AND s.trade_date <= ?)
                            FROM (SELECT {newest} AS newest)''', [last_final]).fetchone()
                    stale = lag > max_lag
                    lag_s = f'{lag} sess'
            except Exception as e:  # noqa: BLE001
                n, lag_s, stale = None, f'ERROR {type(e).__name__}', True
            sched = ('nightly' if table in NIGHTLY else 'snapshots' if table == 'options_eod'
                     else 'weekly' if basis == 'days' else 'morning')
            out.append({'schedule': sched, 'table': table,
                        'newest': str(n)[:16] if n is not None else 'EMPTY', 'behind': lag_s,
                        'max': f'{max_lag} {"d" if basis == "days" else "sess"}', 'ok': 'STALE' if stale else 'ok'})
    finally:
        lk.close()
        shutil.rmtree(tmp, ignore_errors=True)
    order = {'morning': 0, 'snapshots': 1, 'nightly': 2, 'weekly': 3}
    return {'catalog': catalog, 'last_final_session': str(last_final),
            'tables': sorted(out, key=lambda r: (order[r['schedule']], r['table']))}


# ---------------------------------------------------------------- cron logs
def tail_lines(path, size=1 << 20):
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - size))
            return f.read().decode(errors='replace').splitlines()
    except OSError:
        return None


def dagster():
    """Active Dagster runs (with their run container) and schedule states; up=False if the API didn't answer."""
    runs, scheds = dagster_state.active_runs(ttl=60), dagster_state.schedules()
    by_run = {c['run_id']: c for c in dagster_state.run_containers()}
    now = time.time()
    return {'up': bool(scheds) or bool(runs), 'url': dagster_state.GRAPHQL_URL,
            'runs': [{'job': r['job'], 'status': r['status'], 'run_id': r['run_id'][:8],
                      'started': datetime.fromtimestamp(r['start']).astimezone().strftime('%m-%d %H:%M')
                      if r['start'] else '', 'up_s': int(now - r['start']) if r['start'] else None,
                      'container': (by_run.get(r['run_id']) or {}).get('name', '')} for r in runs],
            'schedules': scheds}


def cron_runs(procs, dagster_runs=()):
    running = {p['role'] for p in procs}
    running |= {f'{name}.sh' for name in dagster_state.cron_jobs_running(dagster_runs)}
    out = []
    for name, start in CRON_LOGS.items():
        lines = tail_lines(LOGS / f'{name}.log')
        if lines is None:
            out.append({'script': name, 'last_start': 'no log'})
            continue
        idx = [i for i, l in enumerate(lines) if l.startswith('== ') and re.search(start, l)]
        if not idx:
            out.append({'script': name, 'last_start': 'no start line in the last 1 MB'})
            continue
        run_lines = lines[idx[-1]:]
        exits = [l for l in run_lines if re.search(r'^== .*\bexit [1-9]', l)]
        end = next((l for l in reversed(run_lines) if re.search(r'check_data --quick exit|nightly done|weekly run stopped', l)), '')
        out.append({
            'script': name, 'last_start': run_lines[0].split()[1][:16],
            'state': 'RUNNING' if f'{name}.sh' in running else ('finished' if end or name == 'option_snapshots'
                                                                else 'ended without its final line'),
            'done': sum(l.startswith('DONE ') for l in run_lines),
            'retry_failed': sum(l.startswith(('RETRY ', 'FAILED ')) for l in run_lines),
            'tracebacks': sum(l.startswith('Traceback') for l in run_lines),
            'nonzero_exits': '; '.join(l[3:].split(' ', 1)[1][:60] for l in exits[-4:]),
            'end': end[3:].split(' ', 1)[1] if end else ''})
    return out


def maintain_loop(procs=(), schedules=()):
    loop = any(p['role'] == 'maintain_loop.sh' for p in procs)
    on = sorted(s['name'] for s in schedules if s['job'] in ('maintain_small', 'maintain_full') and s['status'] == 'RUNNING')
    by = ('maintain_loop.sh' if loop else f"Dagster schedules (RUNNING: {', '.join(on)})" if on
          else 'NOTHING: maintain_* schedules STOPPED and no maintain_loop.sh' if schedules
          else 'unknown: no maintain_loop.sh and Dagster not answering')
    lines = tail_lines(LOGS / 'maintain_loop.log', 4 << 20) or []
    passes = [l for l in lines if re.match(r'^== \S+ (pass \d+|maintain_(small|full))$', l)]
    sizes = [l for l in lines if 'lake host:' in l]
    killed = [i for i, l in enumerate(lines) if 'Killed' in l]
    last_kill = None
    if killed:
        before = [l for l in lines[:killed[-1]] if l.startswith('== ')]
        last_kill = before[-1].split()[1][:16] if before else '?'
    m = re.search(r'lake host: (\d+) bytes', sizes[-1]) if sizes else None
    return {'by': by, 'last_pass': passes[-1][3:] if passes else '', 'lake_host_gb': round(int(m[1]) / 1e9, 1) if m else None,
            'killed_in_last_4MB': len(killed), 'last_killed_after_pass_at': last_kill}


def crontab():
    return [l for l in run(['crontab', '-l']).splitlines() if str(REPO) in l and not l.lstrip().startswith('#')]


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--no-lake', action='store_true', help='skip the freshness queries (no lake attach)')
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--since', help='UTC ISO time for the done/%% columns (default: 24 h ago)')
    a = ap.parse_args()
    now = datetime.now(timezone.utc)
    since = a.since or (now - timedelta(hours=24)).isoformat(timespec='seconds')
    from coverage import EASTERN
    import heartbeat
    from pipeline import blacked_out
    et = now.astimezone(EASTERN)
    pool = concurrent.futures.ThreadPoolExecutor(3)  # the two slow parts (queue scan, lake) run side by side
    fq = pool.submit(queue, since)
    fl = None if a.no_lake else pool.submit(freshness)
    fd = pool.submit(dagster)
    procs = processes()
    dag = fd.result()
    data = {'now_utc': now.isoformat(timespec='seconds'), 'now_et': et.strftime('%a %F %H:%M'),
            'minute_blackout_now': blacked_out('option_bars_1m', et),
            'processes': procs, 'ports': ports(), 'memory': memory(), 'queue': fq.result(),
            'dagster': dag, 'cron_runs': cron_runs(procs, dagster_state.active_runs(ttl=60)),
            'maintain_loop': maintain_loop(procs, dag['schedules']), 'crontab': crontab(),
            'check_data': heartbeat.status(REPO / 'data', now)}
    if fl:
        try:
            data['freshness'] = fl.result()
        except Exception as e:  # noqa: BLE001
            data['freshness'] = {'error': f'{type(e).__name__}: {e}'[:300]}
    if a.json:
        print(json.dumps(data, default=str, indent=1))
        return
    mem = data['memory']
    print(f"# stock-lake status {data['now_et']} ET ({data['now_utc'][11:16]} UTC)  "
          f"minute-bar blackout now: {'YES' if data['minute_blackout_now'] else 'no'}\n")
    print('## Processes')
    print(md(['role', 'pid', 'up', 'rss MB', 'detail', 'cwd'],
             [(p['role'], ','.join(map(str, p['pids'][:4])) + ('…' if len(p['pids']) > 4 else ''), dur(p['up_s']),
               p['rss_mb'], p['detail'][:70], p['cwd']) for p in procs]))
    print('\n## Ports')
    print(md(['port', 'app', 'http', 'tailnet'], [(p['port'], p['app'], p['http'], p['tailnet']) for p in data['ports']]))
    print(f"\n## Memory\n{mem['available_gb']} GB available of {mem['total_gb']} (free {mem['free_gb']}), "
          f"swap {mem['swap_used_gb']}/{mem['swap_total_gb']} GB used" + ('  LOW: keep > 6 GB before starting '
                                                                         'servers or builds' if mem['available_gb'] < 6 else ''))
    print(f"\n## Queue (stages with work or done in the last 10 min; done/% since {since[:16]})")
    q = data['queue']
    print(q['error'] if isinstance(q, dict) else md(
        ['stage', 'ready', 'deferred', 'running', 'stale lease', 'retry', 'failed', 'done', '%', 'jobs/min',
         'rows/min', 'ETA', 'last done', 'last error'],
        [(r['stage'], r['ready'], r['deferred'], r['running'], r['stale_lease'], r['retry'], r['failed'],
          r['done_since'], r['pct'], r['jobs_per_min'], f"{r['rows_per_min']:,}", r['eta'], r['last_done'],
          r['last_error']) for r in q]))
    if 'freshness' in data:
        f = data['freshness']
        if 'error' in f:
            print(f"\n## Freshness\nERROR {f['error']}")
        else:
            stale = [r for r in f['tables'] if r['ok'] != 'ok']
            print(f"\n## Freshness ({f['catalog']}; last final session {f['last_final_session']}; "
                  f"{len(stale)} of {len(f['tables'])} STALE)")
            print(md(['schedule', 'table', 'newest', 'behind', 'max', 'ok'],
                     [tuple(r.values()) for r in f['tables']]))
    d = data['dagster']
    print(f"\n## Dagster ({'up' if d['up'] else 'DOWN or not answering'}: {d['url']})")
    print(md(['job', 'status', 'started', 'up', 'run', 'container'],
             [(r['job'], r['status'], r['started'], dur(r['up_s']), r['run_id'], r['container']) for r in d['runs']])
          .replace('(none)', 'no active runs'))
    if d['schedules']:
        print('schedules: ' + '; '.join(
            f"{st}: " + ', '.join(f"{s['location']}/{s['name']}" for s in d['schedules'] if s['status'] == st)
            for st in ('RUNNING', 'STOPPED') if any(s['status'] == st for s in d['schedules'])))
    print('\n## Last cron runs (data/logs; a job runs as its cron script or a Dagster run)')
    print(md(['script', 'last start', 'state', 'DONE', 'retry/failed', 'tracebacks', 'nonzero exits', 'end'],
             [(r['script'], r['last_start'], r.get('state', ''), r.get('done', ''), r.get('retry_failed', ''),
               r.get('tracebacks', ''), r.get('nonzero_exits', ''), r.get('end', '')) for r in data['cron_runs']]))
    h = data['check_data']
    print('\ncheck_data heartbeat (data/check_data_last.json): ' + (
        f"ok, {h['mode']} run {h['age_hours']} h ago, exit {h['exit_code']}, {h['errors']} errors, "
        f"{h['warnings']} warnings" if h['ok'] else f"STALE/FAILING: {h['reason']}"))
    m = data['maintain_loop']
    print(f"\nmaintenance: {m['by']}; last {m['last_pass'] or 'pass: none logged'}; lake host {m['lake_host_gb']} GB "
          f"(cap 150); OOM 'Killed' lines in last 4 MB: {m['killed_in_last_4MB']}"
          + (f" (latest after the pass at {m['last_killed_after_pass_at']})" if m['killed_in_last_4MB'] else ''))
    print('\n## Crontab\n' + ('\n'.join(f'    {l}' for l in data['crontab']) or '(no lines for this repo)'))


if __name__ == '__main__':
    main()
