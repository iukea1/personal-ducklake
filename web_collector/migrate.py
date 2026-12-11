"""python -m web_collector.migrate: apply schema.sql (idempotent) with the WEB_INGEST_* settings."""
import asyncio
import sys

from .store import migrate, pg_settings


def main() -> int:
    try:
        asyncio.run(migrate(pg_settings()))
    except Exception as e:
        print(f'migrate failed: {type(e).__name__}: {e}', file=sys.stderr)
        return 1
    print('ingest.events_buffer schema applied')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
