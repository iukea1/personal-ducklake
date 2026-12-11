"""Notebook server for the lake: marimo (`marimo edit`) over a folder of notebooks, behind a token.

    python -m stock_lake.notebooks            # deploy/compose.workspace.yaml runs this (service `notebooks`)
    python -m stock_lake.notebooks --dry-run  # print the marimo command line (token masked) and exit

Settings (env):
  NOTEBOOKS_TOKEN    required: the password the login page asks for. Handed to marimo on stdin
                     (--token-password-file -) and removed from the environment first, so it is in no argv, no log
                     and not in the kernel's os.environ.
  NOTEBOOKS_DIR      notebook folder (default <repo>/data/notebooks; the container binds data/notebooks there)
  NOTEBOOKS_HOST     bind address (default 127.0.0.1; 0.0.0.0 inside the container)
  NOTEBOOKS_PORT     default 2718
  NOTEBOOKS_ORIGINS  comma list of extra allowed origins (the tailnet https URL), for marimo's WebSocket origin check

The starter notebooks in <repo>/notebooks/ (tracked) are copied into NOTEBOOKS_DIR when a file of that name is absent,
so an edited copy is never overwritten.

Lake access comes from the container's env (deploy/notebooks.env): READ-ONLY credentials (role lake_ro, S3 identity
lake_ro; deploy/provision_readonly.sh). A notebook runs arbitrary Python, so the read-write .env is never mounted.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
import argparse
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STARTERS = ROOT / 'notebooks'


def settings(env: Mapping[str, str] = os.environ):
    return {
        'dir': Path(env.get('NOTEBOOKS_DIR') or ROOT / 'data' / 'notebooks'),
        'host': env.get('NOTEBOOKS_HOST', '127.0.0.1'),
        'port': int(env.get('NOTEBOOKS_PORT', '2718')),
        'origins': [o.strip().rstrip('/') for o in env.get('NOTEBOOKS_ORIGINS', '').split(',') if o.strip()],
    }


def seed(folder: Path, starters: Path = STARTERS):
    """Copy every starter notebook missing from folder; returns the names copied."""
    folder.mkdir(parents=True, exist_ok=True)
    copied = []
    for src in sorted(starters.glob('*.py')):
        dst = folder / src.name
        if not dst.exists():
            shutil.copyfile(src, dst)
            copied.append(src.name)
    return copied


def command(cfg: dict[str, Any]):
    """The marimo argv: headless editor on the folder, token from stdin, no update check, no sandbox prompts."""
    argv = ['marimo', '-q', 'edit', str(cfg['dir']), '--headless', '--host', cfg['host'], '--port', str(cfg['port']),
            '--token', '--token-password-file', '-', '--skip-update-check', '--no-sandbox']
    for o in cfg['origins']:
        argv += ['--allow-origins', o]
    return argv


def main(argv: list[str] | None = None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--dry-run', action='store_true', help='print the command line and exit')
    a = p.parse_args(argv)
    token = os.environ.pop('NOTEBOOKS_TOKEN', '').strip()
    if len(token) < 16:
        print('notebooks: NOTEBOOKS_TOKEN must be set (16+ characters; deploy/.env); not serving', file=sys.stderr)
        return 2
    cfg = settings()
    if a.dry_run:
        print(' '.join(command(cfg)), '<<< <token>')
        return 0
    copied = seed(cfg['dir'])
    if copied:
        print(f"notebooks: copied {', '.join(copied)} into {cfg['dir']}", flush=True)
    print(f"notebooks: marimo on {cfg['host']}:{cfg['port']}, folder {cfg['dir']}, origins "
          f"{', '.join(cfg['origins']) or '(same origin only)'}", flush=True)
    # The token travels through a pipe that becomes marimo's stdin (a short token fits the pipe buffer).
    r, w = os.pipe()
    os.write(w, token.encode())
    os.close(w)
    os.dup2(r, 0)
    os.close(r)
    os.chdir(cfg['dir'])
    os.execvp('marimo', command(cfg))


if __name__ == '__main__':
    sys.exit(main())
