"""schema.sql + PgStore against a real Postgres. Runs only when COLLECTOR_TEST_PG is set to a throwaway database
(postgresql:// URL), e.g. a temporary `docker run postgres` container; skipped otherwise."""
import asyncio
import os
import uuid
from datetime import datetime, timezone

import pytest

DSN = os.environ.get('COLLECTOR_TEST_PG')
pytestmark = pytest.mark.skipif(not DSN, reason='COLLECTOR_TEST_PG not set')
asyncpg = pytest.importorskip('asyncpg')

from web_collector.events import parse_event  # noqa: E402
from web_collector.store import PgStore  # noqa: E402


def test_schema_and_insert_idempotent():
    async def run():
        now = datetime.now(timezone.utc)
        for _ in range(2):          # schema applies twice without error
            s = PgStore({'dsn': DSN})
            await s.ping()
            await s.close()
        s = PgStore({'dsn': DSN})
        evs = [parse_event({'event_id': str(uuid.uuid4()), 'name': 'n', 'payload': {'a': [1, 'é']},
                            'user_key': 'u'}, now),
               parse_event({'name': 'm'}, now)]
        assert await s.insert('app_x', now, evs) == 2
        assert await s.insert('app_x', now, evs) == 0
        pool = await s._get()
        row = await pool.fetchrow("SELECT app, payload->'a'->>1 AS v, session_key, occurred_at "
                                  "FROM ingest.events_buffer WHERE event_id = $1", evs[0].event_id)
        assert row['app'] == 'app_x' and row['v'] == 'é' and row['session_key'] is None
        assert row['occurred_at'] == now
        await s.close()
    asyncio.run(run())
