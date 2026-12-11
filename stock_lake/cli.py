"""`lake`: one command for the whole pipeline.

    lake                       # list the commands
    lake seed prices --from-lake --start 2016-01-01
    lake worker --stages alpaca --loop --max-jobs 0
    lake derive --only cik_lineage
    lake check --quick --summary

Each command runs the existing script with the remaining arguments, exactly as `python <script> ...` would, so
every flag and `--help` is the script's own. Phase 1 of the package layout (ROADMAP.md): the modules still
live at the repo root and in scripts/, and the old `python pipeline.py ...` commands keep working.
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# command -> (script relative to the repo root, leading args, one-line help)
COMMANDS = {
    'seed':         ('pipeline.py', ['seed'], 'enqueue jobs for a stage (only uncovered windows)'),
    'worker':       ('pipeline.py', ['worker'], 'run queued jobs (--stages, --loop, --max-jobs 0)'),
    'status':       ('pipeline.py', ['status'], 'jobs and rows per stage'),
    'retry-failed': ('pipeline.py', ['retry-failed'], 'requeue failed jobs'),
    'coverage':     ('pipeline.py', ['coverage'], 'covered date windows (pipe to head, or --scope)'),
    'depth':        ('pipeline.py', ['depth'], 'earliest/latest date per table (opens a writable lake)'),
    'ops':          ('.claude/skills/lake-ops/scripts/status.py', [], 'processes, queue, freshness, cron logs (read-only)'),
    'derive':       ('scripts/derive.py', [], 'silver events + all gold; WRITES TO PROD'),
    'gold':         ('scripts/build_gold.py', [], 'incremental gold tables (--tables, --full, --dry-run)'),
    'iv':           ('scripts/build_iv_daily.py', [], '30-day ATM IV per underlying (--days N)'),
    'check':        ('scripts/check_data.py', [], 'data checks, read-only (--quick, --summary)'),
    'maintain':     ('scripts/maintain_lake.py', [], 'compact, expire, clean up the lake'),
    'backfill':     ('scripts/backfill.py', [], 'seed + worker pools + maintenance'),
    'rollback':     ('scripts/rollback_gold.py', [], 'restore a gold table from a snapshot (dry run by default)'),
    'seed-minute':  ('scripts/seed_minute_bars.py', [], 'queue monthly 1-minute bar jobs'),
    'seed-options': ('scripts/seed_option_bars.py', [], 'Alpaca contract list -> option_bars jobs'),
    'seed-delisted': ('scripts/seed_delisted_prices.py', [], 'queue prices for unpriced delisted symbols'),
    'macro':        ('scripts/load_macro_events.py', [], 'load FOMC/CPI/NFP dates from overrides/'),
    'optionsdx':    ('stock_lake/ops/load_optionsdx.py', [], 'load OptionsDX SPX EOD quote files by month (--dir, --dry-run)'),
    'dolthub':      ('stock_lake/ops/load_dolthub.py', [], 'load DoltHub option chains (bid/ask) by month (--symbol, --dry-run)'),
    'migrate':      ('scripts/migrate_types.py', [], 'column types vs lake.TABLES (stop workers first)'),
    'dashboard':    ('duckpond.py', [], 'Duck Pond dashboard on :8765 (read-only)'),
    'mcp':          ('mcp_lake.py', [], 'read-only MCP server over the lake'),
    'deploy':       (None, [], "make this checkout a catalog's release: sync views + comments, log it (--domain, --dry-run)"),
}


def usage():
    width = max(map(len, COMMANDS))
    lines = ['usage: lake <command> [args...]   (lake <command> --help for its flags)', '']
    lines += [f'  {name:<{width}}  {help_}' for name, (_, _, help_) in COMMANDS.items()]
    return '\n'.join(lines)


# Long-running processes are found by their command line: maintain_loop's 150 GB guard kills minute-bar workers by
# `^\.venv/bin/python pipeline\.py worker`, ship.sh sync-main stops and restarts workers by it, and status.py,
# duckpond /stack and the lake-ops skill list processes by `pipeline.py worker`, `scripts/backfill.py` and
# `duckpond.py`. So these commands don't run in this process: they exec the classic command line from the repo
# root, and a `lake worker ...` started under nohup is indistinguishable from `.venv/bin/python pipeline.py worker`.
LONG_RUNNING = {'worker', 'backfill', 'dashboard'}


def classic_argv(command: str, args: list[str]):
    """(executable, argv) for a long-running command: argv[0] is the relative `.venv/bin/python` and the script path
    is relative to ROOT, exactly the command line the pgrep patterns are anchored on. Python finds its venv from
    argv[0] resolved against the cwd, so this needs ROOT/.venv: None in a checkout without one (a worktree, where
    long-running writers don't belong anyway)."""
    script, lead, _ = COMMANDS[command]
    venv_python = ROOT / '.venv' / 'bin' / 'python'
    if not venv_python.exists():
        return None
    return str(venv_python), ['.venv/bin/python', script, *lead, *args]


def deploy(args: list[str]):
    """`lake deploy [--domain NAME] [--dry-run]`: views and comments on a shared catalog change only through this
    (writers check the domain's release_hash() against the newest lake_releases row of that catalog). Runs in this
    process: one short transaction."""
    import argparse
    p = argparse.ArgumentParser(prog='lake deploy', description=deploy.__doc__)
    p.add_argument('--dry-run', action='store_true', help='print the hashes and what would change; write nothing')
    p.add_argument('--git-sha', help='code identity to record (default: env LAKE_RELEASE, else git HEAD)')
    from stock_lake.domain import DOMAINS
    p.add_argument('--domain', default='markets', choices=sorted(DOMAINS), help='catalog to deploy (default markets)')
    a = p.parse_args(args)
    from stock_lake.ingest import collectors  # loads .env first, so Lake() attaches the shared lake
    from stock_lake.core.lake import Lake
    d = DOMAINS[a.domain]
    lk = Lake(d.local_root(collectors.ROOT), read_only=a.dry_run, domain=d)
    try:
        content = d.release_hash()
        if a.dry_run:
            deployed = lk.deployed_release()
            print(f'domain         {d.name} (catalog {d.alias})')
            print(f'release hash   {content}  ({a.git_sha or d.release_git_sha()})')
            print(f'deployed hash  {deployed or "(none: lake_releases is empty or missing)"}'
                  f'{"  (same)" if deployed == content else ""}')
            print(f'views differing: {len(lk.pending_views())}; table/column comments differing: '
                  f'{len(lk._comment_statements())}')
            print('dry run: nothing written')
            return 0
        r = lk.deploy(git_sha=a.git_sha)
        held = lk.pending_views()  # still differing: held back by the requires guard until their tables fill
    finally:
        lk.close()
    print(f'deployed {r["hash"]} (previous {r["previous"] or "none"}): {len(r["views"])} views, '
          f'{r["comments"]} comments changed; {"release recorded" if r["recorded"] else "release already newest"}')
    if held:
        print(f'{len(held)} views held until their tables have rows (derive releases them): {", ".join(held)}')
    return 0


def main(argv: list[str] | None = None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ('-h', '--help', 'help'):
        print(usage())
        return 0
    if argv[0] not in COMMANDS:
        print(f'lake: unknown command {argv[0]!r}\n\n{usage()}', file=sys.stderr)
        return 2
    if argv[0] == 'deploy':
        return deploy(argv[1:])
    classic = classic_argv(argv[0], argv[1:]) if argv[0] in LONG_RUNNING else None
    if classic:
        os.chdir(ROOT)            # the relative script path (and the pgrep patterns) assume the repo root
        sys.stdout.flush()
        os.execv(*classic)        # replaces this process: same pid, classic command line
    elif argv[0] in LONG_RUNNING:
        print(f'lake: no {ROOT}/.venv, so `lake {argv[0]}` runs in this process and the pgrep-based guards '
              f'(maintain_loop, ship.sh, status.py) will not see it', file=sys.stderr)
    script, lead, _ = COMMANDS[argv[0]]
    path = ROOT / script
    # As `python path ...` would: argv[0] is the script, its folder comes first on sys.path (scripts import
    # their neighbours and the repo root).
    sys.argv = [str(path), *lead, *argv[1:]]
    sys.path[:0] = [str(path.parent), str(ROOT)]
    runpy.run_path(str(path), run_name='__main__')
    return 0


if __name__ == '__main__':
    sys.exit(main())
