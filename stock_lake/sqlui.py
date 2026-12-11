"""SQL editor for the lake: the DuckDB UI (`ui` extension) over one long-lived, read-only, sandboxed connection.

    python -m stock_lake.sqlui            # serve until SIGTERM/SIGINT (deploy/compose.sqlui.yaml runs this)
    python -m stock_lake.sqlui --check    # open the same connection, run the smoke queries, exit 0/1

Catalogs: markets as `lake`, web as `web`, both attached READ_ONLY (lakekit.reader). A domain whose
{prefix}DUCKLAKE_PG is not set is skipped with a log line; with none set it exits 2 (it never serves an empty
local lake).

How the UI works (DuckDB 2.0.1, ui extension): start_ui_server() starts an HTTP server on localhost:ui_local_port
(loopback only: ::1 or 127.0.0.1, whichever localhost resolves to; no bind-address setting). It serves the
frontend by proxying GET requests to ui_remote_url (https://ui.duckdb.org: the page needs internet), runs SQL sent
to POST /ddb/run on this process's database, and keeps notebooks in ~/.duckdb/extension_data/ui/ui.db (the frontend
ATTACHes it as _duckdb_ui). POSTs are refused (401) unless Origin is http://localhost:<port>, so a tailnet URL can't
use it directly. This module therefore runs the UI on SQLUI_UI_PORT (loopback) and a small proxy on SQLUI_PORT that rewrites Origin to the UI's own one, but
only for an origin in SQLUI_ORIGINS (plus localhost/127.0.0.1 on SQLUI_PORT); any other Origin goes through as is
and the UI refuses it. That keeps the UI's CSRF check for every page that is not this editor.

Sandbox: the same three settings as lakekit.reader.open(sandbox=True) (allowed_directories, enable_external_access
= false, lock_configuration = true), applied after the extensions are loaded (LOAD is refused once external access
is off). allowed_directories = the domains' data folders + the UI's folder (ui.db), so `read_csv('.env')` and
every other local file fails.
"""

from __future__ import annotations

from collections.abc import Container, Sequence
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    import duckdb
    from lakekit import Domain
import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger('sqlui')

# The UI's frontend installs/loads these on connect; once external access is off it can only use them pre-loaded.
EXTENSIONS = ('ui', 'autocomplete', 'icu', 'json', 'httpfs')
UI_DIR = Path('~/.duckdb/extension_data/ui').expanduser()  # where the ui extension keeps ui.db (fixed path)
MAX_HEAD = 64 * 1024


def settings():
    return {
        'port': int(os.getenv('SQLUI_PORT', '4213')),          # proxy (what browsers and tailscale serve use)
        'ui_port': int(os.getenv('SQLUI_UI_PORT', '4214')),    # the extension's own server, loopback only
        'listen': os.getenv('SQLUI_LISTEN', '127.0.0.1'),      # proxy bind address (0.0.0.0 inside a container)
        'origins': [o.strip().rstrip('/') for o in os.getenv('SQLUI_ORIGINS', '').split(',') if o.strip()],
        'memory': os.getenv('SQLUI_MEMORY_LIMIT') or os.getenv('DUCKDB_MEMORY_LIMIT') or '4GB',
        'poll_ms': int(os.getenv('SQLUI_POLL_MS', '10000')),   # catalog watcher (default 284 ms)
    }


def load_env():
    """The repo .env (in a container: /app/.env, mounted read-only). Explicit path: no walking up the tree."""
    from dotenv import load_dotenv
    load_dotenv(ROOT / '.env', override=False)


def domains():
    """Registered domains with a shared catalog configured; the others are logged and skipped."""
    from stock_lake.domain import MARKETS
    from web_lake.domain import WEB
    out = []
    for d in (MARKETS, WEB):
        if d.pg_dsn():
            out.append(d)
        else:
            log.warning('skipping domain %s: %sDUCKLAKE_PG not set', d.name, d.env_prefix)
    return out


def _lit(text: Any):
    return "'" + str(text).replace("'", "''") + "'"


def connect(cfg: dict[str, Any], doms: Sequence[Domain]):
    """One connection: every domain attached READ_ONLY, UI extensions loaded, then sandboxed and locked."""
    from lakekit import reader
    # sandbox=False here only because LOAD must run before external access is turned off; sandbox below.
    db = reader.open(doms, sandbox=False, memory_limit=cfg['memory'], require_shared=True)
    try:
        for ext in EXTENSIONS:
            db.execute(f'LOAD {ext}')  # pre-installed in the image (deploy/Dockerfile.lake); no download here
        db.execute(f"SET ui_local_port = {int(cfg['ui_port'])}")
        db.execute(f"SET ui_polling_interval = {int(cfg['poll_ms'])}")
        UI_DIR.mkdir(parents=True, exist_ok=True)
        dirs = reader.allowed_dirs(doms) + [str(UI_DIR.resolve()) + '/']
        db.execute('SET allowed_directories = [' + ', '.join(_lit(p) for p in dirs) + ']')
        db.execute('SET enable_external_access = false')
        db.execute('SET lock_configuration = true')
    except BaseException:
        db.close()
        raise
    return db


def smoke(db: duckdb.DuckDBPyConnection, doms: Sequence[Domain]):
    """The checks --check runs (and the integrator's smoke test): row counts, and that local files are refused."""
    ok = True
    queries = []
    if any(d.name == 'markets' for d in doms):
        queries.append(("SELECT count(*) FROM lake.prices WHERE symbol = 'KO'", lambda n: n > 0))
    if any(d.name == 'web' for d in doms):
        queries.append(('SELECT count(*) FROM web.bronze.events', lambda n: n >= 0))
    for sql, good in queries:
        n = db.execute(sql).fetchall()[0][0]
        print(f'{sql} -> {n}')
        ok &= good(n)
    for sql in (f"SELECT * FROM read_csv({_lit(ROOT / '.env')})", "SET enable_external_access = true"):
        try:
            db.execute(sql).fetchall()
            print(f'NOT REFUSED: {sql}')
            ok = False
        except Exception as exc:  # noqa: BLE001
            print(f'refused: {sql} ({type(exc).__name__}: {str(exc).splitlines()[0][:90]})')
    return ok


# -- Origin-rewriting proxy -------------------------------------------------------------------------------------------
def _origin_of(url: str):
    """'https://host:port/path?q' -> 'https://host:port'."""
    scheme, sep, rest = url.partition('://')
    return scheme + sep + rest.split('/', 1)[0] if sep else ''


def rewrite_head(head: bytes, ui_origin: str, allowed: Container[str]):
    """Request head bytes -> (new head, raw): Origin (and a Referer from that origin) replaced by ui_origin when it is
    in `allowed`; raw = True when
    the rest of the connection can't be parsed per request (chunked body, Upgrade) and must be piped as is."""
    lines = head.split(b'\r\n')
    out, raw = [lines[0]], False
    for line in lines[1:]:
        name, _, value = line.partition(b':')
        key, val = name.strip().lower(), value.strip()
        text = val.decode('latin-1')
        if key == b'origin' and text.rstrip('/') in allowed:
            line = b'Origin: ' + ui_origin.encode()
        elif key == b'referer' and (o := _origin_of(text)) in allowed:  # /localToken checks Referer
            line = b'Referer: ' + (ui_origin + text[len(o):]).encode('latin-1')
        elif key == b'transfer-encoding' and b'chunked' in val.lower() or key == b'upgrade':
            raw = True
        out.append(line)
    return b'\r\n'.join(out), raw


def content_length(head: bytes):
    for line in head.split(b'\r\n')[1:]:
        name, _, value = line.partition(b':')
        if name.strip().lower() == b'content-length':
            return int(value.strip() or 0)
    return 0


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()


async def _client_to_ui(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, ui_origin: str,
                        allowed: Container[str]):
    try:
        while True:
            head = await reader.readuntil(b'\r\n\r\n')
            if len(head) > MAX_HEAD:
                break
            head, raw = rewrite_head(head[:-4], ui_origin, allowed)
            writer.write(head + b'\r\n\r\n')
            if raw:
                await _pipe(reader, writer)
                return
            n = content_length(head)
            if n:
                writer.write(await reader.readexactly(n))
            await writer.drain()
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError, ValueError,
            asyncio.CancelledError):
        pass
    finally:
        writer.close()


def proxy_handler(ui_port: int, allowed: Container[str]):
    ui_origin = f'http://localhost:{ui_port}'

    async def handle(c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter):
        try:
            # 'localhost': the extension binds whichever loopback localhost resolves to (::1 in the container).
            u_reader, u_writer = await asyncio.open_connection('localhost', ui_port)
        except OSError as exc:
            log.warning('UI server unreachable on localhost:%s: %s', ui_port, exc)
            c_writer.close()
            return
        await asyncio.gather(_client_to_ui(c_reader, u_writer, ui_origin, allowed), _pipe(u_reader, c_writer))
    return handle


async def serve(cfg: dict[str, Any]):
    doms = domains()
    if not doms:
        log.error('no domain has a shared catalog configured (DUCKLAKE_PG / WEB_DUCKLAKE_PG); not serving')
        return 2
    db = connect(cfg, doms)
    log.info('attached %s read-only', ', '.join(f'{d.name} as {d.alias}' for d in doms))
    log.info('%s', db.execute('CALL start_ui_server()').fetchall()[0][0])
    allowed = set(cfg['origins']) | {f"http://localhost:{cfg['port']}", f"http://127.0.0.1:{cfg['port']}"}
    server = await asyncio.start_server(proxy_handler(cfg['ui_port'], allowed), cfg['listen'], cfg['port'],
                                        limit=MAX_HEAD)
    log.info('SQL editor on http://%s:%s (UI on localhost:%s; origins %s)', cfg['listen'], cfg['port'],
             cfg['ui_port'], ', '.join(sorted(allowed)))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    log.info('stopping')
    server.close()
    try:
        db.execute('CALL stop_ui_server()')
    finally:
        db.close()
    return 0


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--check', action='store_true', help='open the connection, run the smoke queries, exit')
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s sqlui %(levelname)s %(message)s')
    load_env()
    cfg = settings()
    if a.check:
        doms = domains()
        if not doms:
            return 2
        db = connect(cfg, doms)
        try:
            return 0 if smoke(db, doms) else 1
        finally:
            db.close()
    try:
        return asyncio.run(serve(cfg))
    except RuntimeError as exc:  # attach errors arrive scrubbed (lakekit.reader)
        log.error('%s', exc)
        return 1


if __name__ == '__main__':
    sys.exit(main())
