"""Move buffered web events from Postgres into web.bronze.events, then build the web gold tables.

    .venv/bin/python -m web_lake.loader load [--batch N]     buffer -> bronze only
    .venv/bin/python -m web_lake.loader gold [--full]        gold only
    .venv/bin/python -m web_lake.loader all                  both (default)

The buffer is ingest.events_buffer in the web_ingest Postgres database (schema owned by web_collector/): id
BIGSERIAL, event_id TEXT UNIQUE, app, received_at, occurred_at, user_key, session_key, name, payload JSONB. It is
read through DuckDB's postgres extension (no extra dependency), connection from env WEB_INGEST_PG (libpq string,
no password; else built from WEB_INGEST_PGHOST/PGPORT/PGDATABASE/PGUSER) plus WEB_INGEST_PGPASSWORD.

load_buffer() reads the rows up to the max(id) it sees at start, in id order and batches of `batch`, upserts each
batch on event_id (lake.load) stamped with loaded_at (the batch's load time, the gold watermark), and only after that DuckLake commit deletes exactly those ids from the buffer. A crash
between the two leaves the rows in the buffer; the next run loads them again, and the upsert makes that a no-op, so
a rerun never duplicates. Rows committed to the buffer after the start (or out of id order) wait for the next run:
ids are deleted one by one, never by range.

Env: .env at the repo root (/app/.env in the run containers) is read first, never a parent folder's, so a run from a
worktree finds no WEB_DUCKLAKE_PG and uses a local lake.
"""
import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from web_lake.domain import EVENTS, WEB

ROOT = Path(__file__).resolve().parents[1]
BUFFER = 'web_ingest.ingest.events_buffer'
COLUMNS = ('event_id', 'app', 'received_at', 'occurred_at', 'user_key', 'session_key', 'name', 'payload')


def load_env():
    """Read ROOT/.env (only that file) without overriding variables already set."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / '.env', override=False)


def data_dir():
    d = Path(os.getenv('DATA_DIR') or 'data')
    return d if d.is_absolute() else ROOT / d


def ingest_dsn():
    """libpq string of the web_ingest database (WEB_INGEST_PG + WEB_INGEST_PGPASSWORD). Raises when unset."""
    dsn = (os.getenv('WEB_INGEST_PG') or '').strip()
    if not dsn:  # the names `deploy/provision_domain.sh web_ingest --db-only` writes
        parts = {k: (os.getenv(f'WEB_INGEST_PG{v}') or '').strip()
                 for k, v in (('host', 'HOST'), ('port', 'PORT'), ('dbname', 'DATABASE'), ('user', 'USER'))}
        if not (parts['host'] and parts['user']):
            raise RuntimeError('WEB_INGEST_PG (or WEB_INGEST_PGHOST + WEB_INGEST_PGUSER) is not set')
        dsn = ' '.join(f'{k}={v}' for k, v in parts.items() if v)
    pw = os.getenv('WEB_INGEST_PGPASSWORD', '')
    if pw and 'password=' not in dsn:
        dsn += " password='" + pw.replace('\\', '\\\\').replace("'", "\\'") + "'"
    return dsn


def connect_buffer(dsn=None):
    """A DuckDB connection with the web_ingest Postgres database attached as `web_ingest` (BUFFER readable)."""
    db = duckdb.connect(':memory:')
    try:
        db.execute('INSTALL postgres; LOAD postgres;')
        db.execute("ATTACH ? AS web_ingest (TYPE postgres)", [dsn or ingest_dsn()])
    except BaseException:
        db.close()
        raise
    return db


def load_buffer(lake, pg_conn, batch=50_000, relation=BUFFER, log=print):
    """Move the buffer's rows (up to its max(id) now) into bronze.events, then delete them from the buffer.

    lake: a writable lakekit.Lake of WEB. pg_conn: a DuckDB connection in which `relation` (default BUFFER, the
    Postgres table attached by connect_buffer) can be read and deleted from; tests pass a local DuckDB table.
    Returns {'rows': loaded, 'batches': n, 'max_id': the id read up to}."""
    top = pg_conn.execute(f'SELECT max(id) FROM {relation}').fetchall()[0][0]
    if top is None:
        log('buffer empty')
        return {'rows': 0, 'batches': 0, 'max_id': None}
    cols = ', '.join(c if c != 'payload' else 'payload::VARCHAR AS payload' for c in COLUMNS)
    after, total, batches = None, 0, 0
    while True:
        rows = pg_conn.execute(
            f'SELECT id, {cols} FROM {relation} WHERE id <= ? AND (? IS NULL OR id > ?) ORDER BY id LIMIT ?',
            [top, after, after, batch]).fetchall()
        if not rows:
            break
        ids = [r[0] for r in rows]
        loaded_at = datetime.now(timezone.utc)  # one value per batch: the gold watermark
        lake.load(EVENTS, [(*r[1:], loaded_at) for r in rows])  # commits (upsert on event_id) before anything is deleted
        pg_conn.execute(f'DELETE FROM {relation} WHERE id IN (SELECT unnest(?::BIGINT[]))', [ids])
        total, batches, after = total + len(rows), batches + 1, ids[-1]
        log(f'  batch {batches}: {len(rows):,} events (ids {ids[0]}..{ids[-1]})')
    log(f'loaded {total:,} events in {batches} batches (buffer ids up to {top})')
    return {'rows': total, 'batches': batches, 'max_id': top}


def open_lake(read_only=False):
    import lakekit
    return lakekit.Lake(WEB.local_root(data_dir()), read_only=read_only, domain=WEB)


def main(argv=None):
    p = argparse.ArgumentParser(prog='python -m web_lake.loader', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('step', nargs='?', default='all', choices=('load', 'gold', 'all'))
    p.add_argument('--batch', type=int, default=50_000, help='buffer rows per lake commit (default 50000)')
    p.add_argument('--full', action='store_true', help='gold: rebuild every table in full')
    p.add_argument('--tables', help='gold: only these tables (comma-separated, e.g. gold.sessions)')
    a = p.parse_args(argv)
    load_env()
    from web_lake import gold

    lake = open_lake()
    try:
        if a.step in ('load', 'all'):
            buf = connect_buffer()
            try:
                load_buffer(lake, buf, batch=a.batch)
            finally:
                buf.close()
        if a.step in ('gold', 'all'):
            out = gold.build_all(lake.db, full=a.full, tables=a.tables.split(',') if a.tables else None)
            if any('error' in r for r in out.values()):
                return 1
    finally:
        lake.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
