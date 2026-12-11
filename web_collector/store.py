"""Postgres buffer store (asyncpg). The app takes any object with the `Store` methods, so tests inject a fake."""
from __future__ import annotations

import asyncio
import logging
import os
import shlex
from pathlib import Path
from typing import Protocol

from .events import Event

SCHEMA_SQL = (Path(__file__).with_name('schema.sql')).read_text()
log = logging.getLogger('web_collector')

INSERT_SQL = """
INSERT INTO ingest.events_buffer (event_id, app, received_at, occurred_at, user_key, session_key, name, payload)
SELECT e.event_id, $1, $2, e.occurred_at, e.user_key, e.session_key, e.name, e.payload::jsonb
  FROM unnest($3::text[], $4::timestamptz[], $5::text[], $6::text[], $7::text[], $8::text[])
       AS e(event_id, occurred_at, user_key, session_key, name, payload)
ON CONFLICT (event_id) DO NOTHING
RETURNING event_id
"""


class Store(Protocol):
    async def insert(self, app: str, received_at, events: list[Event]) -> int: ...   # rows inserted
    async def ping(self) -> None: ...
    async def close(self) -> None: ...


def pg_settings(env=os.environ) -> dict:
    """Connection kwargs from WEB_INGEST_PG (libpq `key=value ...` or a postgresql:// URL) or, failing that, the
    WEB_INGEST_PGHOST/PGPORT/PGUSER/PGDATABASE lines deploy/provision_domain.sh writes. The password comes only
    from WEB_INGEST_PGPASSWORD."""
    dsn = (env.get('WEB_INGEST_PG') or '').strip()
    kw: dict = {}
    if dsn.startswith(('postgres://', 'postgresql://')):
        kw['dsn'] = dsn
    elif dsn:
        names = {'host': 'host', 'port': 'port', 'dbname': 'database', 'user': 'user', 'sslmode': 'ssl'}
        for part in shlex.split(dsn):
            k, _, v = part.partition('=')
            if k == 'password':
                raise ValueError('WEB_INGEST_PG must not hold the password; use WEB_INGEST_PGPASSWORD')
            if k in names:
                kw[names[k]] = v
    else:
        for var, k in (('PGHOST', 'host'), ('PGPORT', 'port'), ('PGUSER', 'user'), ('PGDATABASE', 'database')):
            if env.get('WEB_INGEST_' + var):
                kw[k] = env['WEB_INGEST_' + var]
    if 'dsn' not in kw and 'host' not in kw:
        raise ValueError('set WEB_INGEST_PG (or WEB_INGEST_PGHOST ...)')
    if 'port' in kw:
        kw['port'] = int(kw['port'])
    if env.get('WEB_INGEST_PGPASSWORD'):
        kw['password'] = env['WEB_INGEST_PGPASSWORD']
    return kw


class PgStore:
    """Lazily connected pool: the process starts (and /healthz answers) while Postgres is down; the schema is
    applied on the first successful connection."""

    def __init__(self, settings: dict, apply_schema: bool = True, max_size: int = 5):
        self._settings, self._apply, self._max = settings, apply_schema, max_size
        self._pool = None
        self._lock = asyncio.Lock()

    async def _get(self):
        if self._pool is not None:
            return self._pool
        async with self._lock:
            if self._pool is None:
                import asyncpg
                pool = await asyncpg.create_pool(min_size=1, max_size=self._max, timeout=5,
                                                 command_timeout=10, **self._settings)
                if self._apply:
                    async with pool.acquire() as c:
                        await c.execute(SCHEMA_SQL)
                    log.info('schema applied', extra={'event': 'schema'})
                self._pool = pool
        return self._pool

    async def insert(self, app, received_at, events):
        pool = await self._get()
        rows = await pool.fetch(
            INSERT_SQL, app, received_at,
            [e.event_id for e in events], [e.occurred_at for e in events], [e.user_key for e in events],
            [e.session_key for e in events], [e.name for e in events], [e.payload for e in events])
        return len(rows)

    async def ping(self):
        pool = await self._get()
        await pool.fetchval('SELECT 1')

    async def close(self):
        if self._pool is not None:
            await self._pool.close()
            self._pool = None


async def migrate(settings: dict) -> None:
    import asyncpg
    conn = await asyncpg.connect(timeout=10, **settings)
    try:
        await conn.execute(SCHEMA_SQL)
    finally:
        await conn.close()
