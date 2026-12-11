"""Optlab driver: test web app on a spare port, Playwright click-through, run cleanup, stop; status and deploy of :8600.

Run with Playwright from uv (system Chrome, no browser download):

    D=.claude/skills/optlab-verify/scripts/optlab_driver.py
    uv run --no-project --with playwright python $D <command>

    launch --port 8641 [--backtest-dir DIR]   start the web app from DIR (default: this checkout's backtest/) on
                                              127.0.0.1:PORT and wait for /api/meta. Test ports: 8640-8649.
    shots --url URL --out DIR [--tabs T,..]   desktop 1440x900 + phone 390x844, dark + light: per target title,
          [--config F] [--expect TEXT]        console errors, failed requests, HTTP 4xx/5xx, horizontal scroll,
          [--themes] [--sizes] [--no-run]     theme; one PNG each. The `run` target runs the builder's config once
                                              (Ctrl+Enter: the default options run, or --config F) and asserts
                                              --expect; its run id goes to DIR/created_runs.json. Exit 1 on any
                                              problem.
    cleanup --url URL (--from DIR | --ids A,B | --since ISO) [--dry-run]
                                              delete the click-through's runs through the API (DELETE /api/runs/<id>)
    stop --port 8641                          SIGTERM the listener on that port (never 8600)
    status [--port 8600]                      read-only: /api/meta, server start vs code / dist / UI source mtimes
    deploy [--port 8600] [--dry-run]          the documented flock -o restart (backtest/CLAUDE.md), wait for
                                              /api/meta, then status. Port 8600 only when the user asked to ship;
                                              a test port rehearses the same command.

Targets for --tabs (comma-separated, in order):
    options               #/options builder + trade preview
    run                   Ctrl+Enter on the builder (default options config, or --config F loaded into the
                          options or portfolio builder); asserts --expect (default $162,277; with --config, its
                          expect.final_equity as the UI prints it). Later contexts reuse that run
                          (localStorage optlab.lastRun / optlab.pfLastRun) instead of running again.
    result:<Label>        a results tab by label prefix (result:Trades, result:Journal); result:* = every tab
                          (in the options view, or the portfolio view with a portfolio --config)
    portfolio             #/portfolio builder + snapshot
    market/<id>           a Market tab (overview, equities, breadth, volatility, options, events, sentiment);
                          market/* = all of them
Default: options,run,result:Equity,result:Trades,result:Journal,portfolio,market/overview

Against :8600 (the user's live app) `shots` never runs a backtest: it shows the newest saved options run instead.
"""
from __future__ import annotations

import argparse
import datetime as dt
from decimal import ROUND_HALF_UP, Decimal
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve()
CHECKOUT = HERE.parents[4]                 # .claude/skills/optlab-verify/scripts/ -> the checkout holding this copy
LIVE_PORT = 8600
TEST_PORTS = range(8640, 8650)
MIN_FREE_GB = 8  # a prod refresh (weekly/nightly workers) needs the rest; 2026-11-29 a weekly worker was OOM-killed
SIZES = {'desktop': dict(viewport={'width': 1440, 'height': 900}),
         'phone': dict(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)}
MARKET_TABS = ['overview', 'equities', 'breadth', 'volatility', 'options', 'events', 'sentiment']
DEFAULT_TABS = 'options,run,result:Equity,result:Trades,result:Journal,portfolio,market/overview'
RESTART_LOCK = '/tmp/optlab-restart2.lock'   # never /tmp/optlab-restart.lock: a server inherited it and holds it


def die(msg: str, code: int = 2):
    print(msg, file=sys.stderr)
    sys.exit(code)


def main_checkout() -> Path:
    """The main checkout (the one :8600 runs from), also when this copy of the script lives in a worktree."""
    try:
        common = subprocess.run(['git', '-C', str(CHECKOUT), 'rev-parse', '--path-format=absolute',
                                 '--git-common-dir'], text=True, capture_output=True, check=True).stdout.strip()
        return Path(common).parent
    except Exception:  # noqa: BLE001
        return CHECKOUT


def mem_available_gb() -> float:
    for line in Path('/proc/meminfo').read_text().splitlines():
        if line.startswith('MemAvailable:'):
            return int(line.split()[1]) / 1048576
    return 0.0


def http(url: str, method: str = 'GET', timeout: float = 10):
    req = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # noqa: BLE001
        return None, str(e).encode()


def wait_meta(base: str, timeout: float, proc: subprocess.Popen | None = None) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            return False
        code, _ = http(base + '/api/meta', timeout=5)
        if code == 200:
            return True
        time.sleep(1)
    return False


def listeners(port: int) -> list[int]:
    out = subprocess.run(['lsof', '-ti', f'tcp:{port}', '-sTCP:LISTEN'], text=True, capture_output=True).stdout
    return [int(p) for p in out.split()]


def port_of(url: str) -> int | None:
    return urllib.parse.urlparse(url).port


def check_test_port(port: int, any_port: bool = False):
    if port == LIVE_PORT:
        die(f':{LIVE_PORT} is the user\'s live Optlab; use a test port (8640-8649), or `deploy` when shipping')
    if port not in TEST_PORTS and not any_port:
        die(f'test servers use ports 8640-8649 (got {port}); --any-port to override')


def newest(paths) -> tuple[float, str]:
    best = (0.0, '')
    for p in paths:
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m > best[0]:
            best = (m, str(p))
    return best


def freshness(bt: Path) -> dict:
    """mtimes of the API code, the UI source and the built UI under one backtest/ dir."""
    fe = bt / 'webapp' / 'frontend'
    api = newest([*(bt / 'optlab').rglob('*.py'), *(bt / 'webapp').glob('*.py')])
    src = newest([*(fe / 'src').rglob('*'), fe / 'index.html', fe / 'vite.config.ts'])
    dist = newest([fe / 'dist' / 'index.html'])
    return {'api': api, 'src': src, 'dist': dist}


def ts(t: float) -> str:
    return dt.datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M:%S') if t else 'missing'


# ---------------------------------------------------------------------------------------------------- launch / stop

def launch(a):
    check_test_port(a.port, a.any_port)
    bt = Path(a.backtest_dir).resolve() if a.backtest_dir else CHECKOUT / 'backtest'
    if not (bt / 'webapp' / 'server.py').exists():
        die(f'{bt} has no webapp/server.py')
    if listeners(a.port):
        die(f':{a.port} is already in use (pids {listeners(a.port)}); pick another test port or `stop` it first')
    free = mem_available_gb()
    if free < MIN_FREE_GB and not a.force:
        die(f'only {free:.1f} GB available (< {MIN_FREE_GB}); a server takes ~2.6 GB. Free memory or --force')
    f = freshness(bt)
    if f['src'][0] > f['dist'][0]:
        print(f'WARNING: UI source ({ts(f["src"][0])}, {f["src"][1]}) is newer than dist/ ({ts(f["dist"][0])}): '
              f'this server will serve a stale UI. Run gate.sh first.')
    log = Path(a.log or Path(tempfile.gettempdir()) / f'optlab-{a.port}.log')
    p = subprocess.Popen(['uv', 'run', 'python', '-m', 'webapp.server', '--port', str(a.port), '--host', '127.0.0.1',
                          '--preload', a.preload], cwd=bt, stdout=open(log, 'w'), stderr=subprocess.STDOUT,
                         start_new_session=True)
    base = f'http://127.0.0.1:{a.port}'
    ok = wait_meta(base, a.timeout, p)
    print(f'optlab pid {p.pid} on {base}  dir={bt}  log={log}  {"READY" if ok else "NOT RESPONDING"}')
    if bt.resolve() == (main_checkout() / 'backtest').resolve():
        print(f'note: runs created here land in {bt}/results/webapp/, shared with :{LIVE_PORT}. '
              f'Run `cleanup` before `stop`.')
    if not ok:
        print(Path(log).read_text()[-2000:])
    sys.exit(0 if ok else 1)


def stop(a):
    check_test_port(a.port, True)
    pids = listeners(a.port)
    for pid in pids:
        os.kill(pid, signal.SIGTERM)
    end = time.time() + 15
    while pids and listeners(a.port) and time.time() < end:
        time.sleep(0.5)
    left = listeners(a.port)
    for pid in left:
        os.kill(pid, signal.SIGKILL)
    print(f'stopped {pids or "nothing"} on :{a.port}' + (f' (SIGKILL {left})' if left else ''))


# ---------------------------------------------------------------------------------------------------- status / deploy

def status(a) -> int:
    base = f'http://127.0.0.1:{a.port}'
    t0 = time.time()
    code, body = http(base + '/api/meta', timeout=30)
    took = time.time() - t0
    pids = listeners(a.port)
    rows, bad = [], 0
    rows.append(('api/meta', f'HTTP {code} in {took:.1f}s' + ('' if code == 200 else f': {body[:120]!r}')))
    bad += code != 200
    if not pids:
        rows.append(('process', 'nothing listening'))
        bad += 1
    for pid in pids[:1]:
        etimes = subprocess.run(['ps', '-o', 'etimes=', '-p', str(pid)], text=True, capture_output=True).stdout
        start = time.time() - int(etimes.strip() or 0)
        try:
            cwd = Path(os.readlink(f'/proc/{pid}/cwd'))
        except OSError:
            cwd = main_checkout() / 'backtest'
        rows.append(('process', f'pid {pid}, started {ts(start)}, cwd {cwd}'))
        f = freshness(cwd)
        if f['api'][0] > start:
            rows.append(('STALE API', f'{f["api"][1]} changed {ts(f["api"][0])}, after the server started: restart'))
            bad += 1
        if f['src'][0] > f['dist'][0]:
            rows.append(('STALE UI', f'{f["src"][1]} changed {ts(f["src"][0])}, after the last build '
                                     f'({ts(f["dist"][0])}): rebuild'))
            bad += 1
        if f['dist'][0] > start:
            rows.append(('note', f'dist/ built {ts(f["dist"][0])}, after the server started: it already serves the '
                                 f'new UI; restart unless the API is unchanged'))
        if bad == 0:
            rows.append(('fresh', f'API code {ts(f["api"][0])} / UI build {ts(f["dist"][0])} both predate the start'))
    for k, v in rows:
        print(f'{k:10} {v}')
    return 1 if bad else 0


def deploy(a):
    if a.port != LIVE_PORT:
        check_test_port(a.port, a.any_port)
    main = main_checkout()
    if a.port == LIVE_PORT:
        bt, host, log = main / 'backtest', '0.0.0.0', 'logs/webapp.log'     # verbatim from backtest/CLAUDE.md
    else:
        bt = Path(a.backtest_dir).resolve() if a.backtest_dir else main / 'backtest'
        host, log = '127.0.0.1', str(Path(tempfile.gettempdir()) / f'optlab-{a.port}.log')
    inner = (f'fuser -k {a.port}/tcp; sleep 1; cd {bt} && nohup uv run python -m webapp.server --port {a.port} '
             f'--host {host} > {log} 2>&1 &')
    cmd = ['flock', '-o', RESTART_LOCK, 'bash', '-c', inner]
    print('$ flock -o', RESTART_LOCK, 'bash -c', repr(inner))
    if a.dry_run:
        return
    if mem_available_gb() < 3:
        die('under 3 GB available: a restart may OOM; free memory first')
    subprocess.run(cmd, check=True, timeout=60)
    base = f'http://127.0.0.1:{a.port}'
    time.sleep(2)
    ok = wait_meta(base, a.timeout)
    print(f':{a.port} {"UP" if ok else "NOT RESPONDING after %ds (read %s)" % (a.timeout, log)}')
    sys.exit(status(a) if ok else 1)


# ---------------------------------------------------------------------------------------------------- cleanup

def list_runs(base: str) -> list[dict]:
    code, body = http(base + '/api/runs', timeout=30)
    if code != 200:
        die(f'GET /api/runs -> {code}: {body[:200]!r}')
    return json.loads(body)


def cleanup(a):
    base = a.url.rstrip('/')
    check_test_port(port_of(base) or 80, True)
    runs = {r['id']: r for r in list_runs(base)}
    if a.from_dir:
        ids = json.loads((Path(a.from_dir) / 'created_runs.json').read_text())['ids']
    elif a.ids:
        ids = [x.strip() for x in a.ids.split(',') if x.strip()]
    else:
        since = dt.datetime.fromisoformat(a.since.replace('Z', '+00:00'))
        if since.tzinfo is None:
            since = since.astimezone()           # a naive time is local
        ids = [i for i, r in runs.items()
               if r.get('created_at') and dt.datetime.fromisoformat(r['created_at']) >= since]
    if not ids:
        print('nothing to delete')
        return
    for i in ids:
        r = runs.get(i)
        desc = f"{r.get('created_at')}  {r.get('kind')}  {r.get('label')!r}" if r else 'not in the runs list'
        if a.dry_run or not r:
            print(f'{"would delete" if r else "skip"} {i}  {desc}')
            continue
        code, body = http(f'{base}/api/runs/{i}', method='DELETE', timeout=30)
        print(f'deleted {i}  {desc}' if code == 200 else f'FAILED {i}: HTTP {code} {body[:120]!r}')
    left = set(ids) & {r['id'] for r in list_runs(base)}
    if left and not a.dry_run:
        die(f'still listed: {sorted(left)}', 1)


# ---------------------------------------------------------------------------------------------------- shots

def expand(tabs: str) -> list[str]:
    out = []
    for t in (x.strip() for x in tabs.split(',') if x.strip()):
        if t in ('market/*', 'market:*'):
            out += [f'market/{m}' for m in MARKET_TABS]
        elif t.startswith('market:'):
            out.append('market/' + t.split(':', 1)[1])
        else:
            out.append(t)
    return out


class Watch:
    """Per-page console errors, failed requests, HTTP >= 400 and in-flight requests."""

    def __init__(self, page):
        self.errors, self.failed, self.aborted, self.inflight = [], [], 0, set()
        page.on('console', lambda m: m.type == 'error' and self.errors.append(m.text[:300]))
        page.on('pageerror', lambda e: self.errors.append(f'pageerror: {str(e)[:300]}'))
        page.on('request', lambda r: self.inflight.add(r))
        page.on('requestfinished', lambda r: self.inflight.discard(r))
        page.on('requestfailed', self._failed)
        page.on('response', lambda r: r.status >= 400 and self.failed.append(f'{r.status} {r.url[:160]}'))

    def _failed(self, r):
        self.inflight.discard(r)
        if 'ERR_ABORTED' in (r.failure or ''):        # the app cancels superseded fetches; not an error
            self.aborted += 1
        else:
            self.failed.append(f'{r.failure} {r.url[:160]}')

    def mark(self):
        return len(self.errors), len(self.failed)

    def since(self, m):
        return self.errors[m[0]:], self.failed[m[1]:]


def settle(page, w: Watch, timeout: float = 60):
    """Wait until no request has been in flight for 0.8 s and nothing is aria-busy (pages never reach networkidle
    reliably: the Market tabs and the preview fetch on their own)."""
    end, quiet = time.time() + timeout, None
    while time.time() < end:
        busy = page.evaluate("!!document.querySelector('[aria-busy=true]') || "
                             "document.body.innerText.includes('Connecting…')")
        if not w.inflight and not busy:
            quiet = quiet or time.time()
            if time.time() - quiet >= 0.8:
                return True
        else:
            quiet = None
        page.wait_for_timeout(200)
    return False


def ui_setup(cfg_path: str | None, expect: str | None):
    """localStorage seed + mode for a --config file (the optlab.cli JSON format), and the text the run must show."""
    if not cfg_path:
        return {}, 'options', expect
    cfg = json.loads(Path(cfg_path).read_text())
    kind, opts = cfg.get('kind', 'options'), cfg.get('options')
    if kind == 'portfolio':
        seed = {'optlab.mode': 'portfolio', 'optlab.pf': cfg['portfolio'], 'optlab.overlay': opts or {},
                'optlab.overlayOn': opts is not None}
    else:
        seed = {'optlab.mode': 'options', 'optlab.config': opts or {}}
    if expect is None:
        fe = (cfg.get('expect') or {}).get('final_equity')
        fe = fe.get('value') if isinstance(fe, dict) else fe
        # money() in the UI: toLocaleString with 0 decimals, half away from zero
        expect = f'${int(Decimal(str(fe)).quantize(Decimal(1), ROUND_HALF_UP)):,}' if fe is not None else ''
    return seed, kind, expect


def shots(a):
    os.environ.setdefault('NODE_NO_WARNINGS', '1')   # Playwright's node driver prints a harmless timeout warning
    from playwright.sync_api import sync_playwright
    base = a.url.rstrip('/')
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    live = port_of(base) == LIVE_PORT
    targets = expand(a.tabs)
    seed, kind, expect = ui_setup(a.config, a.expect)
    if expect is None:
        expect = '$162,277'                       # the default options run: $162,277.38, 23 trades
    home = '#/portfolio' if kind == 'portfolio' else '#/options'
    last_key = 'optlab.pfLastRun' if kind == 'portfolio' else 'optlab.lastRun'
    run_id = None
    if live or a.no_run:
        if 'run' in targets:
            print(f'skip `run`: {"no backtests on the live app" if live else "--no-run"}')
            targets = [t for t in targets if t != 'run']
        if any(t.startswith('result:') for t in targets):
            same = [r for r in list_runs(base) if r.get('kind', 'options') == kind]
            run_id = same[0]['id'] if same else None
            print(f'results from the newest saved {kind} run: {run_id}')
    started = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    created, problems, n = [], [], 0
    themes = [t.strip() for t in a.themes.split(',') if t.strip()]
    sizes = [s.strip() for s in a.sizes.split(',') if s.strip()]

    def ls_js(items: dict) -> str:
        return ''.join(f'localStorage.setItem({json.dumps(k)}, {json.dumps(json.dumps(v))});' for k, v in items.items())

    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        for theme in themes:
            for size in sizes:
                ctx = browser.new_context(**SIZES[size])
                items = {'optlab.theme': theme, **seed, **({last_key: run_id} if run_id else {})}
                ctx.add_init_script(ls_js(items))
                page = ctx.new_page()
                w = Watch(page)
                at = None                         # the hash the page is on

                def go(h):
                    nonlocal at
                    page.goto(f'{base}/{h}', wait_until='load')
                    at = h
                    settle(page, w)
                    page.evaluate("window.scrollTo(0, 0); document.querySelector('main')?.scrollTo(0, 0)")

                for i, t in enumerate(targets):
                    m = w.mark()
                    tag = f'{size}-{theme}-{i:02d}-{re.sub(r"[^A-Za-z0-9]+", "_", t).strip("_")}'
                    note = ''
                    try:
                        if t in ('options', 'portfolio') or t.startswith('market/'):
                            go(f'#/{t}')
                            want = {'options': 'Trade preview', 'portfolio': 'Portfolio snapshot'}.get(t)
                            if t.startswith('market/'):
                                note = 'tab ' + repr(page.eval_on_selector('[role=tab][aria-selected=true]',
                                                                           'e => e.textContent'))
                            elif want and want not in page.inner_text('body'):
                                problems.append(f'{tag}: {want!r} not shown')
                        elif t == 'run':
                            if at != home:
                                go(home)
                            if run_id is None:
                                page.keyboard.press('Control+Enter')
                                page.wait_for_function(f'localStorage.getItem({json.dumps(last_key)})',
                                                       timeout=a.timeout * 1000)
                                run_id = json.loads(page.evaluate(f'localStorage.getItem({json.dumps(last_key)})'))
                                created.append(run_id)
                                note = f'ran {run_id}'
                            else:
                                note = f'restored {run_id}'
                            page.wait_for_selector('text=Final equity', timeout=a.timeout * 1000)
                            settle(page, w)
                            if expect and expect not in page.locator('main').inner_text():
                                problems.append(f'{tag}: {expect!r} not in the results')
                            elif expect:
                                note += f', {expect} shown'
                            page.locator('text=Final equity').first.scroll_into_view_if_needed()
                        elif t.startswith('result:'):
                            if at != home:
                                go(home)
                            bar = '[role=tablist][aria-label=Results]'
                            page.wait_for_selector(bar, timeout=a.timeout * 1000)
                            label = t.split(':', 1)[1]
                            tabs = page.locator(f'{bar} [role=tab]')
                            names = [tabs.nth(k).inner_text().strip() for k in range(tabs.count())]
                            picks = names if label == '*' else [x for x in names if x.lower().startswith(label.lower())]
                            if not picks:
                                problems.append(f'{tag}: no results tab {label!r} (have {names})')
                                continue
                            for name in picks if label == '*' else picks[:1]:
                                tabs.nth(names.index(name)).click()
                                settle(page, w)
                                page.locator(bar).scroll_into_view_if_needed()
                                if label == '*':
                                    n += snap(page, w, out, f'{tag}_{re.sub(r"[^A-Za-z]+", "", name)}', theme,
                                              a.full, problems, m, f'tab {name!r}')
                                    m = w.mark()
                            if label == '*':
                                continue
                            note = f'tab {picks[0]!r}'
                        else:
                            problems.append(f'{tag}: unknown target {t!r}')
                            continue
                    except Exception as e:  # noqa: BLE001 - report and go on with the next target
                        problems.append(f'{tag}: {type(e).__name__}: {str(e).splitlines()[0][:200]}')
                    n += snap(page, w, out, tag, theme, a.full, problems, m, note)
                ctx.close()
        browser.close()
    (out / 'created_runs.json').write_text(json.dumps({'url': base, 'started': started, 'ids': created}))
    print(f'\n{n} screenshots in {out}; {len(problems)} problem(s)')
    for x in problems:
        print('  !', x)
    if created:
        print(f'created runs {created}: delete them with\n  ... {Path(sys.argv[0]).name} cleanup --url {base} '
              f'--from {out}')
    sys.exit(1 if problems else 0)


def snap(page, w: Watch, out: Path, tag: str, theme: str, full: bool, problems: list, mark, note: str) -> int:
    file = out / f'{tag}.png'
    try:
        page.screenshot(path=str(file), full_page=full)
    except Exception as e:  # noqa: BLE001
        problems.append(f'{tag}: screenshot failed: {e}')
        return 0
    sw = page.evaluate('[document.documentElement.scrollWidth, document.documentElement.clientWidth]')
    got_theme = page.evaluate('document.documentElement.dataset.theme')
    errs, failed = w.since(mark)
    flags = []
    if sw[0] > sw[1] + 1:
        flags.append(f'horizontal scroll {sw[0]}>{sw[1]}')
    if got_theme != theme:
        flags.append(f'theme {got_theme!r} != {theme!r}')
    flags += [f'console: {e}' for e in errs] + [f'request: {f}' for f in failed]
    print(f'{tag:44} {page.title()[:24]!r:26} {note}')
    for f in flags:
        print(f'    ! {f}')
        problems.append(f'{tag}: {f}')
    return 1


# ---------------------------------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('launch', help='start a test server')
    s.add_argument('--port', type=int, required=True)
    s.add_argument('--backtest-dir', help='backtest/ to serve (default: this checkout\'s; a worktree for branch work)')
    s.add_argument('--preload', default='SPY')
    s.add_argument('--log')
    s.add_argument('--timeout', type=int, default=180)
    s.add_argument('--force', action='store_true', help=f'start even with < {MIN_FREE_GB} GB available')
    s.add_argument('--any-port', action='store_true', help='allow a port outside 8640-8649 (never 8600)')
    s = sub.add_parser('shots', help='Playwright click-through')
    s.add_argument('--url', required=True)
    s.add_argument('--out', required=True)
    s.add_argument('--tabs', default=DEFAULT_TABS)
    s.add_argument('--themes', default='dark,light')
    s.add_argument('--sizes', default='desktop,phone')
    s.add_argument('--config', help='an optlab.cli config JSON (options or portfolio) to load into the builder '
                                    'before `run`; --expect defaults to its expect.final_equity as the UI prints it')
    s.add_argument('--expect', help="text the `run` target must show (default $162,277, the default options run; "
                                    "'' = no check)")
    s.add_argument('--no-run', action='store_true', help='never run a backtest; results from the newest saved run')
    s.add_argument('--full', action='store_true', help='full-page screenshots (default: the viewport)')
    s.add_argument('--timeout', type=int, default=180, help='seconds to wait for a run or the results')
    s = sub.add_parser('cleanup', help='delete the click-through\'s runs')
    s.add_argument('--url', required=True)
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument('--from', dest='from_dir', help='a shots --out dir (reads created_runs.json)')
    g.add_argument('--ids')
    g.add_argument('--since', help='ISO time; every run created at or after it (check with --dry-run first)')
    s.add_argument('--dry-run', action='store_true')
    s = sub.add_parser('stop', help='stop the test server on a port')
    s.add_argument('--port', type=int, required=True)
    s = sub.add_parser('status', help='read-only health and staleness of a server')
    s.add_argument('--port', type=int, default=LIVE_PORT)
    s = sub.add_parser('deploy', help='restart :8600 (or rehearse on a test port) with the documented flock -o')
    s.add_argument('--port', type=int, default=LIVE_PORT)
    s.add_argument('--backtest-dir', help='test ports only; 8600 always runs from the main checkout')
    s.add_argument('--timeout', type=int, default=180)
    s.add_argument('--dry-run', action='store_true')
    s.add_argument('--any-port', action='store_true')
    a = ap.parse_args()
    if a.cmd == 'status':
        sys.exit(status(a))
    {'launch': launch, 'shots': shots, 'cleanup': cleanup, 'stop': stop, 'deploy': deploy}[a.cmd](a)


if __name__ == '__main__':
    main()
