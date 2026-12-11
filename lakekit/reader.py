"""Read-only DuckDB connections for lake readers (MCP server, lakecli, duckpond), and error scrubbing.

    db = reader.open(MARKETS)                          # sandboxed, one catalog attached as `lake`
    db = reader.open([MARKETS, WEB], require_shared=True)
    db = reader.open(MARKETS, sandbox=False)           # duckpond: reads Parquet footers and the catalog directly
    print(reader.scrub(exc, [MARKETS]))                # error text with connection secrets masked

open() attaches every domain READ_ONLY (lakekit.attach) under its alias. sandbox=True then limits file access to the
domains' own data paths (the spill folder stays allowed: DuckDB adds it itself), turns off external access and locks
the configuration, so a query can neither read local files (.env) nor undo the sandbox.
"""
import os
import re
from pathlib import Path

from lakekit.lake import attach

__all__ = ['open', 'scrub', 'allowed_dirs', 'secret_values']

# Env names (after a domain's prefix) whose values may appear in an error: a failed ATTACH can echo the DSN.
DOMAIN_SECRETS = ('DUCKLAKE_PG', 'PGPASSWORD', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY', 'S3_ENDPOINT',
                  'DUCKLAKE_DATA_PATH')
# Any other env var whose name looks like a credential is masked too (values of 8+ characters).
SECRET_NAME = re.compile(r'(SECRET|SECRET_KEY|PASSWORD|PASSWD|TOKEN|API_KEY|ACCESS_KEY|PRIVATE_KEY|_KEY_ID|_KEYS|_DSN'
                         r'|DUCKLAKE_PG)$')
PASSWORD_KV = re.compile(r"(password\s*=\s*)('(?:[^'\\]|\\.)*'|\S+)", re.IGNORECASE)


def _domains(domains):
    return [domains] if hasattr(domains, 'alias') else list(domains)


def allowed_dirs(domains, roots=None):
    """Each domain's data folder as DuckDB sees it ('s3://bucket/prefix/' or an absolute local path + '/'), the same
    rule attach_domain() uses: {prefix}DUCKLAKE_DATA_PATH, else <lake root>/parquet."""
    roots = roots or {}
    out = []
    for d in _domains(domains):
        data = d.data_path()
        if not data:
            data = str(Path(roots.get(d.name) or d.local_root(Path('data'))) / 'parquet')
        if not data.startswith('s3://'):
            data = str(Path(data).resolve())
        out.append(data.rstrip('/') + '/')
    return out


def open(domains, *, sandbox=True, memory_limit=None, require_shared=False, roots=None, allowed=None):  # noqa: A001
    """A DuckDB connection with every domain attached READ_ONLY under its alias (close it when done).

    domains        a Domain or a list of them (aliases must differ)
    sandbox        True: allowed_directories = the domains' data folders (or `allowed`), enable_external_access =
                   false, lock_configuration = true. Queries can't read other files or change settings afterwards.
    memory_limit   DuckDB memory_limit ('2GB'); None keeps lakekit's rule (DUCKDB_MEMORY_LIMIT, default 4GB)
    require_shared raise RuntimeError unless every domain has a Postgres catalog ({prefix}DUCKLAKE_PG): without one,
                   attach would open an empty local lake and every query would read "no data"
    roots          {domain name: lake root} for local catalogs and the spill folder (lakekit.attach)
    allowed        override the sandbox's allowed directories (list of folder paths/URLs)
    Errors from the attach are re-raised as RuntimeError with secrets scrubbed."""
    domains = _domains(domains)
    if require_shared:
        missing = [d.env_prefix + 'DUCKLAKE_PG' for d in domains if not d.pg_dsn()]
        if missing:
            raise RuntimeError(f"{', '.join(missing)} not set (load .env first); refusing to read an empty local lake")
    try:
        db = attach(domains, roots, read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f'attach failed: {scrub(exc, domains)}') from None
    try:
        if memory_limit:
            db.execute(f"SET memory_limit = '{str(memory_limit).replace(chr(39), '')}'")
        db.execute('SET enable_progress_bar = false')
        if sandbox:
            dirs = list(allowed) if allowed is not None else allowed_dirs(domains, roots)
            db.execute('SET allowed_directories = [' + ', '.join(_lit(p) for p in dirs) + ']')
            db.execute('SET enable_external_access = false')
            db.execute('SET lock_configuration = true')
    except BaseException:
        db.close()
        raise
    return db


def _lit(text):
    return "'" + str(text).replace("'", "''") + "'"


def secret_values(domains=(), extra=()):
    """Env values that must never reach an error message: every domain's connection settings (prefixed and
    unprefixed), the Postgres DSNs as attach builds them, `extra` env names, and any env var named like a credential."""
    vals = set()
    for d in _domains(domains):
        for k in DOMAIN_SECRETS:
            vals.update(v for v in (os.getenv(d.env_prefix + k, ''), os.getenv(k, '')) if len(v.strip()) >= 4)
        dsn = d.pg_dsn()
        if len(dsn) >= 4:
            vals.add(dsn)
    for k in extra:
        v = os.getenv(k, '')
        if len(v.strip()) >= 4:
            vals.add(v)
    for k, v in os.environ.items():
        if SECRET_NAME.search(k.upper()) and len(v.strip()) >= 8:
            vals.add(v)
    return {v.strip() for v in vals} | vals


def scrub(exc, domains=(), extra=()):
    """str(exc) with every secret value masked as ***, and any password=... in a libpq string. Longest first, so a
    DSN is masked whole before its parts."""
    text = str(exc)
    for v in sorted(secret_values(domains, extra), key=len, reverse=True):
        if v:
            text = text.replace(v, '***')
    return PASSWORD_KV.sub(r'\1***', text)
