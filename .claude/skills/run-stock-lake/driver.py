"""Agent driver for stock-lake: read-only CLI smoke, isolated dashboard launch, dashboard screenshots.

Run from the repo root with Playwright supplied by uv (system Chrome, no browser download):

    uv run --no-project --with playwright python .claude/skills/run-stock-lake/driver.py <command>

    smoke                       queue status + read-only prod lake checks (never a writer Lake)
    launch [--port 8799]        start duckpond on an ISOLATED empty local lake (prod env stripped), wait for it
    shots [--url URL] [--out D] [--allow-empty]
                                screenshot /, /lake, /issues, /stack, /api once each page's data has loaded;
                                report home-page row count, console errors + failed requests (exit 1 on any,
                                and on 0 rows unless --allow-empty, which an isolated empty lake needs)
    stop [--port 8799]          kill the duckpond listening on that port

Default --url is the already-running dashboard (http://localhost:8765): HTTP only, opens no Lake.
"""
import argparse
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PY = str(REPO / '.venv' / 'bin' / 'python')
# page -> the API call whose first answer means its data is on screen (the home page's /api/status takes ~5 s
# on a fresh duckpond; before it answers the page shows "0 rows")
PAGES = {'/': 'api/status', '/lake': 'api/lake/overview', '/issues': 'api/issues/summary',
         '/stack': 'api/stack/live', '/api': 'api/traffic'}

READ_ONLY_CHECK = r'''
import collectors
from lake import Lake
lk = Lake(collectors.ROOT / 'lake', read_only=True)   # READ_ONLY attach: skips view/comment sync
db = lk.db
db.execute('SET enable_progress_bar = false')
print('catalog:', 'postgres (prod)' if collectors.os.getenv('DUCKLAKE_PG') else 'LOCAL sqlite - .env not loaded?')
print('tables + views:', db.execute("SELECT count(*) FROM duckdb_tables() WHERE database_name='lake'").fetchone()[0],
      '+', db.execute("SELECT count(*) FROM duckdb_views() WHERE database_name='lake'").fetchone()[0])
print('AAPL bars:', db.execute("SELECT count(*), max(trade_date) FROM lake.prices WHERE symbol='AAPL'").fetchone())
r = db.execute("""SELECT close, close_adj, split_factor FROM lake.prices_adjusted
                  WHERE symbol='NVDA' AND trade_date=DATE '2024-06-07'""").fetchone()
print('NVDA 2024-06-07 close/close_adj/split_factor:', r, 'OK' if r and abs(r[1] - r[0] / 10) < 0.01 else 'ADJUSTMENT BROKEN')
lk.close()
'''


def run(cmd, **kw):
    print('$', 'python', *(['<read-only lake check>'] if cmd[1] == '-c' else cmd[1:]), flush=True)
    return subprocess.run(cmd, cwd=REPO, text=True, **kw)


def smoke(_):
    run([PY, 'pipeline.py', 'status'])                     # SQLite queue only (`coverage` lists ~19M scopes: skip)
    sys.exit(run([PY, '-c', READ_ONLY_CHECK]).returncode)


def wait_http(url, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=3).read(1)
            return True
        except Exception:
            time.sleep(0.5)
    return False


def launch(a):
    data = Path(tempfile.mkdtemp(prefix='duckpond-isolated-'))
    # Empty values pin the vars: collectors' load_dotenv() never overrides a set variable, so Lake() falls back to
    # a local SQLite catalog under DATA_DIR instead of attaching (and syncing views into) the shared prod lake.
    env = dict(os.environ, DATA_DIR=str(data), DUCKLAKE_PG='', DUCKLAKE_DATA_PATH='')
    # duckpond attaches READ_ONLY, which can't create a catalog: build the empty local one first (writable, but the
    # pinned-empty env above means it can only touch the temp dir).
    subprocess.run([PY, '-c', 'import collectors; from lake import Lake; Lake(collectors.ROOT / "lake").close()'],
                   cwd=REPO, env=env, check=True)
    log = open(data / 'duckpond.log', 'w')
    p = subprocess.Popen([PY, 'duckpond.py', '--host', '127.0.0.1', '--port', str(a.port)], cwd=REPO, env=env,
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    ok = wait_http(f'http://127.0.0.1:{a.port}/')
    print(f'duckpond pid {p.pid} on http://127.0.0.1:{a.port}  data={data}  log={data / "duckpond.log"}  '
          f'{"READY" if ok else "NOT RESPONDING"}')
    sys.exit(0 if ok else 1)


def stop(a):
    pids = subprocess.run(['lsof', '-ti', f'tcp:{a.port}', '-sTCP:LISTEN'], text=True, capture_output=True).stdout.split()
    for pid in pids:
        os.kill(int(pid), signal.SIGTERM)
    print(f'stopped {pids or "nothing"} on :{a.port}')


def shots(a):
    from playwright.sync_api import sync_playwright
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    bad = 0
    with sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        for path, api in PAGES.items():
            page = browser.new_page(viewport={'width': 1440, 'height': 1000})
            errors, failed, answered = [], [], []
            page.on('console', lambda m, e=errors: m.type == 'error' and e.append(m.text))
            page.on('pageerror', lambda exc, e=errors: e.append(str(exc)))
            page.on('requestfailed', lambda r, f=failed: f.append(r.url))
            page.on('response', lambda r, f=failed: r.status >= 400 and f.append(f'{r.status} {r.url}'))
            page.on('response', lambda r, s=answered, api=api: api in r.url and s.append(r.status))
            resp = page.goto(a.url.rstrip('/') + path, wait_until='load')
            if resp is None or resp.status >= 400:  # e.g. a long-running duckpond started before the page existed
                print(f'{path:8} HTTP {resp and resp.status}: {page.inner_text("body")[:60]!r} (stale server? restart it)')
                bad += 1
                page.close()
                continue
            # Pages poll forever (networkidle never settles): wait for the page's first data answer, then a render.
            end = time.time() + 90
            while not answered and time.time() < end:
                page.wait_for_timeout(250)
            if not answered:
                errors.append(f'no answer from {api} in 90 s: screenshot shows the page before its data')
            extra = ''
            if path == '/' and answered:
                page.wait_for_function("(document.getElementById('ts')?.textContent || '').startsWith('updated')",
                                       timeout=30_000)  # render() ran on the /api/status answer
                rows = int(''.join(ch for ch in page.inner_text('#total') if ch.isdigit()) or 0)
                lake_err = [m for m in page.inner_text('#mood').splitlines() if "can't see the lake" in m]
                extra = f'  rows in the pond={rows:,}'
                errors += [f'home: {m.strip()}' for m in lake_err]
                if rows == 0 and not a.allow_empty:
                    errors.append('home shows 0 rows: lake not attached or empty (--allow-empty for an isolated lake)')
            page.wait_for_timeout(1500)
            name = 'home' if path == '/' else path.strip('/').replace('/', '_')
            file = out / f'{name}.png'
            page.screenshot(path=str(file), full_page=False)
            text = page.inner_text('body')
            print(f'{path:8} title={page.title()!r} text={len(text)} chars{extra}  -> {file}')
            for msg in errors + failed:
                print(f'    ! {msg[:200]}')
            bad += len(errors) + len(failed)
            page.close()
        browser.close()
    sys.exit(1 if bad else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('smoke')
    for name in ('launch', 'stop'):
        sub.add_parser(name).add_argument('--port', type=int, default=8799)
    s = sub.add_parser('shots')
    s.add_argument('--url', default='http://localhost:8765')
    s.add_argument('--out', default='/tmp/stock-lake-shots')
    s.add_argument('--allow-empty', action='store_true', help='0 rows on the home page is OK (isolated empty lake)')
    a = ap.parse_args()
    {'smoke': smoke, 'launch': launch, 'stop': stop, 'shots': shots}[a.cmd](a)


if __name__ == '__main__':
    main()
