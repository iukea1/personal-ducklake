"""ASGI app: POST /v1/events, GET /healthz (process up), GET /readyz (Postgres reachable).

Auth is `Authorization: Bearer <key>`; the app name comes from the key (COLLECTOR_KEYS), never from the body.
A request is all-or-nothing: any invalid event rejects the whole batch with per-event errors (400), so a client
fixes and resends it; event_id makes the resend idempotent.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .events import parse_batch
from .keys import KeyRing
from .ratelimit import TokenBuckets

log = logging.getLogger('web_collector')

MAX_BODY = 1024 * 1024
MAX_EVENTS = 500


class _TooLarge(Exception):
    pass


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg and any `extra` fields. Never payloads or keys."""
    _skip = set(vars(logging.LogRecord('', 0, '', 0, '', None, None))) | {'message', 'asctime', 'color_message'}

    def format(self, r: logging.LogRecord) -> str:
        out = {'ts': datetime.fromtimestamp(r.created, timezone.utc).isoformat(timespec='milliseconds'),
               'level': r.levelname.lower(), 'logger': r.name, 'msg': r.getMessage()}
        out.update({k: v for k, v in vars(r).items() if k not in self._skip})
        if r.exc_info:
            out['exc'] = self.formatException(r.exc_info).splitlines()[-1]
        return json.dumps(out, default=str)


def setup_logging(level: str = 'INFO') -> None:
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)
    for name in ('uvicorn', 'uvicorn.error', 'uvicorn.access'):
        logging.getLogger(name).handlers[:] = []
        logging.getLogger(name).propagate = True


def _err(status: int, msg: str, **extra) -> JSONResponse:
    return JSONResponse({'error': msg, **extra}, status_code=status)


async def _read_body(request: Request, limit: int) -> bytes:
    cl = request.headers.get('content-length')
    if cl and cl.isdigit() and int(cl) > limit:
        raise _TooLarge
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise _TooLarge
    return bytes(buf)


def create_app(store, keys: KeyRing, *, rate: float = 50.0, burst: float = 100.0, max_body: int = MAX_BODY,
               max_events: int = MAX_EVENTS, clock=time.monotonic, now=lambda: datetime.now(timezone.utc),
               db_timeout: float = 10.0) -> Starlette:
    buckets = TokenBuckets(rate, burst, clock)

    def _log(level, msg, **kw):
        log.log(level, msg, extra=kw)

    async def events(request: Request) -> JSONResponse:
        t0 = time.perf_counter()
        peer = request.client.host if request.client else None
        auth = request.headers.get('authorization', '')
        scheme, _, token = auth.partition(' ')
        app = keys.app_for(token.strip()) if scheme.lower() == 'bearer' and token.strip() else None
        if app is None:
            _log(logging.WARNING, 'unauthorized', status=401, peer=peer)
            return JSONResponse({'error': 'missing or invalid API key'}, status_code=401,
                                headers={'WWW-Authenticate': 'Bearer'})
        wait = buckets.take(app)
        if wait:
            _log(logging.WARNING, 'rate limited', status=429, app=app, peer=peer)
            return JSONResponse({'error': 'rate limit exceeded'}, status_code=429,
                                headers={'Retry-After': str(max(1, int(wait + 0.999)))})
        try:
            body = await _read_body(request, max_body)
        except _TooLarge:
            _log(logging.WARNING, 'body too large', status=413, app=app, peer=peer)
            return _err(413, f'request body larger than {max_body} bytes')
        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            _log(logging.INFO, 'bad json', status=400, app=app, peer=peer, bytes=len(body))
            return _err(400, 'body is not valid JSON')
        if not isinstance(data, (dict, list)) or data == []:
            return _err(400, 'body must be an event object or a non-empty array of events')
        received = now()
        try:
            batch, errors = parse_batch(data, received, max_events)
        except OverflowError as e:
            _log(logging.WARNING, 'too many events', status=413, app=app, peer=peer, events=len(data))
            return _err(413, str(e))
        if errors:
            _log(logging.INFO, 'invalid events', status=400, app=app, peer=peer, events=len(data) if
                 isinstance(data, list) else 1, invalid=len(errors))
            return _err(400, 'invalid events; nothing was stored', errors=errors[:100])
        unique = list({e.event_id: e for e in batch}.values())
        try:
            inserted = await asyncio.wait_for(store.insert(app, received, unique), db_timeout)
        except Exception as e:      # DB down or slow: the client retries; event_id keeps it idempotent
            _log(logging.ERROR, 'buffer insert failed', status=503, app=app, peer=peer, events=len(unique),
                 error=type(e).__name__)
            return JSONResponse({'error': 'buffer unavailable; retry later'}, status_code=503,
                                headers={'Retry-After': '5'})
        res = {'accepted': inserted, 'duplicate': len(batch) - inserted,
               'event_ids': [e.event_id for e in batch]}
        _log(logging.INFO, 'events', status=202, app=app, peer=peer, events=len(batch), accepted=inserted,
             duplicate=res['duplicate'], bytes=len(body), ms=round((time.perf_counter() - t0) * 1000, 1))
        return JSONResponse(res, status_code=202)

    async def healthz(request: Request) -> JSONResponse:
        return JSONResponse({'status': 'ok', 'keys': len(keys)})

    async def readyz(request: Request) -> JSONResponse:
        try:
            await asyncio.wait_for(store.ping(), 3)
        except Exception as e:
            _log(logging.WARNING, 'not ready', error=type(e).__name__)
            return JSONResponse({'status': 'unavailable', 'db': 'down'}, status_code=503)
        return JSONResponse({'status': 'ok', 'db': 'up'})

    @asynccontextmanager
    async def lifespan(app):
        if not len(keys):
            _log(logging.WARNING, 'COLLECTOR_KEYS is empty: every POST is refused')
        try:                         # connect and apply the schema early, but start even if Postgres is down
            await asyncio.wait_for(store.ping(), 10)
        except Exception as e:
            _log(logging.WARNING, 'postgres not reachable at start; will retry per request', error=type(e).__name__)
        yield
        await store.close()

    return Starlette(routes=[Route('/v1/events', events, methods=['POST']),
                             Route('/healthz', healthz, methods=['GET']),
                             Route('/readyz', readyz, methods=['GET'])],
                     lifespan=lifespan)


def app_from_env(env=os.environ) -> Starlette:
    from .store import PgStore, pg_settings
    try:
        settings = pg_settings(env)
    except ValueError as e:
        log.error('postgres settings: %s', e)
        settings = {'host': '127.0.0.1', 'port': 1}        # stays up: /healthz ok, /readyz and POST 503
    store = PgStore(settings, apply_schema=env.get('COLLECTOR_APPLY_SCHEMA', '1') != '0')
    return create_app(store, KeyRing.from_spec(env.get('COLLECTOR_KEYS')),
                      rate=float(env.get('COLLECTOR_RATE', 50)), burst=float(env.get('COLLECTOR_BURST', 100)))
