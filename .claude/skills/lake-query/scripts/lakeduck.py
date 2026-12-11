#!/usr/bin/env python3
"""The DuckDB CLI (agent mode for AI agents) on the prod stock-lake, every domain attached READ_ONLY and sandboxed.

    .venv/bin/python .claude/skills/lake-query/scripts/lakeduck.py                      # interactive shell
    .venv/bin/python .claude/skills/lake-query/scripts/lakeduck.py -c "SELECT count(*) FROM lake.prices"
    .venv/bin/python .claude/skills/lake-query/scripts/lakeduck.py -f query.sql        # any duckdb CLI argument

Builds the same ATTACH statements as lakekit.reader.open (lakekit.lake.attach_domain with read_only=True, S3 and
Postgres secrets in memory), then the same sandbox: allowed_directories = the domains' data folders,
enable_external_access = false (no file reads, no new ATTACH, no INSTALL), lock_configuration = true (no SET can
undo it). The statements reach the CLI through a named pipe passed as -init, so the credentials never touch disk,
the process list or the output; duckdb_secrets() shows them redacted. The markets catalog password goes in a postgres
secret too, and the CLI starts with every credential env var removed, so `.shell env` shows none. The CLI's .shell
still runs commands as you (DuckDB's -safe mode would block it, but it also blocks the setup's INSTALL/ATTACH).

Agent mode: the CLI turns it on by itself when AI_AGENT is set and stdout is not a terminal (Claude Code sets it);
-agent / -no-agent force it. Needs the DuckDB CLI at the version of the project's duckdb package (2.0.1), from
`DUCKDB_VERSION=2.0.1 sh <(curl -fsSL https://install.duckdb.org)`: ~/.duckdb/cli/latest/duckdb, linked from
~/.local/bin/duckdb.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path


def repo_root():
    for p in Path(__file__).resolve().parents:
        if (p / 'stock_lake' / 'core' / 'lake.py').exists():
            return p
    sys.exit('lakeduck: no stock-lake checkout (stock_lake/core/lake.py) above this script')


REPO = repo_root()
sys.path.insert(0, str(REPO))


def find_cli():
    for c in (os.getenv('DUCKDB_CLI'), shutil.which('duckdb'), str(Path.home() / '.duckdb/cli/latest/duckdb')):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return c
    sys.exit('lakeduck: no DuckDB CLI found; install it with DUCKDB_VERSION=2.0.1 sh <(curl -fsSL https://install.duckdb.org)')


class Recorder:
    """Stands in for a DuckDB connection: keeps the SQL that lakekit would run."""

    def __init__(self):
        self.sql = []

    def execute(self, sql):
        self.sql.append(sql.strip().rstrip(';') + ';')


def lit(text):
    return "'" + str(text).replace("'", "''") + "'"


MODE_FLAGS = {'-ascii', '-box', '-column', '-csv', '-duckbox', '-html', '-json', '-jsonlines', '-latex', '-line',
              '-list', '-markdown', '-quote', '-table', '-tabs'}


def output_mode(argv):
    """The .mode to restore after the silent setup: an explicit output flag, else agent mode's markdown, else the
    terminal default duckbox (agent mode: -agent, DUCKDB_AGENT_MODE=1, or AI_AGENT set with stdout not a terminal)."""
    flags = [a for a in argv if a in MODE_FLAGS]
    if flags:
        return flags[-1][1:]
    if '-no-agent' in argv or os.getenv('DUCKDB_AGENT_MODE') == '0':
        return 'duckbox'
    if '-agent' in argv or os.getenv('DUCKDB_AGENT_MODE') == '1' or (os.getenv('AI_AGENT') and not sys.stdout.isatty()):
        return 'markdown'
    return 'duckbox'


def init_sql(spill, mode):
    """The setup statements and the env names holding secrets (to drop from the CLI's environment)."""
    os.chdir(REPO)  # domains' local roots and .env resolve from the checkout, as in every other reader
    import collectors  # noqa: F401  loads .env; without it the attach would open an empty local lake
    from lakekit import reader
    from lakekit.lake import attach_domain
    from stock_lake.domain import DOMAINS
    domains = list(DOMAINS.values())
    missing = [d.env_prefix + 'DUCKLAKE_PG' for d in domains if not d.pg_dsn()]
    if missing:
        sys.exit(f"lakeduck: {', '.join(missing)} not set; refusing to open an empty local lake")
    rec = Recorder()
    rec.execute('.bail on')
    rec.execute('.mode trash')  # CREATE SECRET prints a Success row; keep the setup silent
    rec.execute(f"SET memory_limit = {lit(os.getenv('DUCKDB_MEMORY_LIMIT', '4GB'))}")
    rec.execute(f'SET temp_directory = {lit(spill)}')
    rec.execute(f"SET max_temp_directory_size = {lit(os.getenv('DUCKDB_MAX_TEMP', '8GB'))}")
    for d in domains:
        n = len(rec.sql)
        attach_domain(rec, d, d.local_root(Path('data')), read_only=True)
        # An unprefixed domain (markets) leaves its catalog password to libpq's PGPASSWORD. The CLI gets no secrets
        # in its environment (a .shell command could print them), so pass it as a postgres secret, as attach_domain
        # does for prefixed domains.
        pw = os.getenv('PGPASSWORD', '')
        if not d.env_prefix and pw and 'password=' not in d.pg_dsn() and 'META_SECRET' not in rec.sql[-1]:
            secret = f'{d.alias}_pg'
            rec.sql.insert(n, f'CREATE OR REPLACE SECRET {secret} (TYPE postgres, PASSWORD {lit(pw)});')
            att = rec.sql[-1]
            rec.sql[-1] = att[:att.rindex(')')] + f", META_SECRET '{secret}')" + att[att.rindex(')') + 1:]
    dirs = reader.allowed_dirs(domains) + [spill.rstrip('/') + '/']
    rec.execute('SET allowed_directories = [' + ', '.join(lit(p) for p in dirs) + ']')
    rec.execute('SET enable_external_access = false')
    rec.execute('SET lock_configuration = true')
    rec.execute(f'.mode {mode}')
    rec.execute('.bail off')
    secret_vals = reader.secret_values(domains) | ({os.getenv('PGPASSWORD')} - {None, ''})
    drop = {k for k, v in os.environ.items()
            if v and (v in secret_vals or v.strip() in secret_vals or reader.SECRET_NAME.search(k.upper()))}
    drop |= {k for k in os.environ if k.upper().endswith(('DUCKLAKE_PG', 'PGPASSWORD', 'S3_ACCESS_KEY_ID',
                                                            'S3_SECRET_ACCESS_KEY'))}
    # dot commands sit alone on their line without the trailing ';'
    return '\n'.join(s[:-1] if s.startswith('.') else s for s in rec.sql) + '\n', drop


def main(argv):
    cli = find_cli()
    private = tempfile.mkdtemp(prefix='lakeduck-')  # 0700
    spill = str(Path(tempfile.gettempdir()) / 'stock-lake-duckcli' / str(os.getpid()))
    Path(spill).mkdir(parents=True, exist_ok=True)
    fifo = os.path.join(private, 'init.sql')
    try:
        text, drop = init_sql(spill, output_mode(argv))
        os.mkfifo(fifo, 0o600)

        def feed():
            with open(fifo, 'w') as fh:  # blocks until the CLI opens the init file
                fh.write(text)
        threading.Thread(target=feed, daemon=True).start()
        env = {k: v for k, v in os.environ.items() if k not in drop}
        return subprocess.call([cli, '-init', fifo, *argv], env=env)
    finally:
        shutil.rmtree(private, ignore_errors=True)
        shutil.rmtree(spill, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
