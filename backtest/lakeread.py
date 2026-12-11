"""Read-only DuckDB connection to the stock-lake DuckLake.

Reimplements the lake's own attach (Postgres catalog + S3 data path) without importing
stock-lake code. Credentials come from backtest/.env. The attach is READ_ONLY, so nothing
here can write to the shared lake.
"""
import os
import tempfile
from pathlib import Path

import duckdb
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / '.env')


def _q(key, default=''):
    return (os.getenv(key) or default).strip().replace("'", "''")


def connect(memory_limit=None):
    """Return a DuckDB connection with the lake attached READ_ONLY as `lake`."""
    pg = os.getenv('DUCKLAKE_PG', '').strip()
    data = os.getenv('DUCKLAKE_DATA_PATH', '').strip().rstrip('/')
    if not pg or not data:
        raise RuntimeError('backtest/.env needs DUCKLAKE_PG and DUCKLAKE_DATA_PATH (see .env.example)')
    db = duckdb.connect(':memory:')
    db.execute(f"SET memory_limit='{memory_limit or _q('DUCKDB_MEMORY_LIMIT', '6GB')}'")
    db.execute('SET enable_progress_bar = false')
    # In-memory databases can only spill with a temp directory; one per process.
    spill = Path(tempfile.gettempdir()) / 'stock-lake-backtest-duckdb' / str(os.getpid())
    spill.mkdir(parents=True, exist_ok=True)
    db.execute(f"SET temp_directory='{spill.as_posix()}'")
    db.execute('INSTALL ducklake; LOAD ducklake; INSTALL postgres; LOAD postgres; INSTALL httpfs; LOAD httpfs;')
    if data.startswith('s3://'):
        missing = [k for k in ('S3_ENDPOINT', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY') if not os.getenv(k)]
        if missing:
            raise RuntimeError(f"s3:// DUCKLAKE_DATA_PATH needs {', '.join(missing)}")
        ssl = 'true' if _q('S3_USE_SSL', 'false').lower() == 'true' else 'false'
        bucket = data.split('/')[2]
        db.execute(f"""CREATE OR REPLACE SECRET lake_s3 (TYPE s3, KEY_ID '{_q('S3_ACCESS_KEY_ID')}',
            SECRET '{_q('S3_SECRET_ACCESS_KEY')}', ENDPOINT '{_q('S3_ENDPOINT')}', REGION '{_q('S3_REGION', 'us-east-1')}',
            URL_STYLE 'path', USE_SSL {ssl}, SCOPE 's3://{bucket}')""")
    pg_sql = pg.replace("'", "''")
    db.execute(f"ATTACH 'ducklake:postgres:{pg_sql}' AS lake (DATA_PATH '{data}/', READ_ONLY)")
    return db


if __name__ == '__main__':
    con = connect()
    print(con.execute("SELECT count(*) FROM duckdb_views() WHERE database_name = 'lake'").fetchall()[0][0], 'lake views')
