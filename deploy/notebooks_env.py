#!/usr/bin/env python3
"""Write deploy/notebooks.env: the notebook container's lake settings, with READ-ONLY credentials only. Stdlib.

    python3 deploy/notebooks_env.py [--dry-run]     # .env (non-secret settings) + the lake_ro creds -> deploy/notebooks.env
    python3 deploy/notebooks_env.py --token         # also add NOTEBOOKS_TOKEN to deploy/.env if it has none

Read-only credentials come from deploy/.secrets/lake_ro.env (deploy/provision_readonly.sh), else from LAKE_RO_* lines
in deploy/.env once the operator moved them there. From the repo .env it copies only connection settings that are no
secret: for each domain prefix P (every P that has a PDUCKLAKE_PG line: '' = markets, WEB_ = web)
  PDUCKLAKE_PG          rebuilt from host / port / dbname / sslmode with user=lake_ro (its user and password dropped)
  PDUCKLAKE_DATA_PATH, PS3_ENDPOINT, PS3_REGION, PS3_USE_SSL    copied when set
and adds the read-only secrets: PGPASSWORD (markets; libpq reads it) or PPGPASSWORD (prefixed domains), and
PS3_ACCESS_KEY_ID / PS3_SECRET_ACCESS_KEY. Nothing else from .env (API keys, rw passwords) is written.

The file is written with mode 600 and never printed; --dry-run prints its variable NAMES only.
"""
import argparse
import os
import secrets
import shlex
import string
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
COPY = ('DUCKLAKE_DATA_PATH', 'S3_ENDPOINT', 'S3_REGION', 'S3_USE_SSL')
DSN_KEEP = ('host', 'hostaddr', 'port', 'dbname', 'sslmode')
RO_KEYS = ('LAKE_RO_PGUSER', 'LAKE_RO_PGPASSWORD', 'LAKE_RO_S3_ACCESS_KEY_ID', 'LAKE_RO_S3_SECRET_ACCESS_KEY')


def read_env(path):
    """NAME=value lines of a dotenv file (export prefix, quotes and comments handled), {} if it is missing."""
    out = {}
    try:
        text = Path(path).read_text()
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, _, v = line.partition('=')
        k = k.strip().removeprefix('export ').strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'':
            v = v[1:-1]
        out[k] = v
    return out


def dsn_fields(dsn):
    """libpq key=value string -> dict (values may be quoted)."""
    try:
        parts = shlex.split(dsn)
    except ValueError:
        parts = dsn.split()
    return {k.strip(): v for k, _, v in (p.partition('=') for p in parts) if k.strip()}


def ro_dsn(dsn, user):
    f = dsn_fields(dsn)
    if 'dbname' not in f or not ('host' in f or 'hostaddr' in f):
        raise SystemExit(f'cannot rebuild a read-only DSN: no host/dbname in it (keys: {", ".join(sorted(f))})')
    return ' '.join(f'{k}={f[k]}' for k in DSN_KEEP if k in f) + f' user={user}'


def prefixes(env):
    return sorted(k[:-len('DUCKLAKE_PG')] for k in env if k.endswith('DUCKLAKE_PG') and env[k])


def build(env, ro):
    """{name: value} of notebooks.env."""
    missing = [k for k in RO_KEYS if not ro.get(k)]
    if missing:
        raise SystemExit(f'read-only credentials missing: {", ".join(missing)} (run deploy/provision_readonly.sh)')
    pres = prefixes(env)
    if '' not in pres:
        raise SystemExit('no DUCKLAKE_PG in .env: the markets catalog is not configured')
    out = {}
    for p in pres:
        out[p + 'DUCKLAKE_PG'] = ro_dsn(env[p + 'DUCKLAKE_PG'], ro['LAKE_RO_PGUSER'])
        out['PGPASSWORD' if not p else p + 'PGPASSWORD'] = ro['LAKE_RO_PGPASSWORD']
        for k in COPY:
            if env.get(p + k):
                out[p + k] = env[p + k]
        # A prefixed domain falls back to the unprefixed S3_* keys (lakekit Domain.s3); set its own anyway, so a
        # rw WEB_S3_* key could never be picked up from elsewhere.
        out[p + 'S3_ACCESS_KEY_ID'] = ro['LAKE_RO_S3_ACCESS_KEY_ID']
        out[p + 'S3_SECRET_ACCESS_KEY'] = ro['LAKE_RO_S3_SECRET_ACCESS_KEY']
    for k, v in out.items():
        if '\n' in v:
            raise SystemExit(f'{k}: value has a newline')
    return out


def write(path, values):
    body = '# Written by deploy/notebooks_env.py: READ-ONLY lake settings for the notebooks container. Do not edit.\n'
    body += ''.join(f'{k}={v}\n' for k, v in values.items())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(body)
    os.chmod(path, 0o600)


def ensure_token(path, dry):
    """Append NOTEBOOKS_TOKEN=<40 random chars> to deploy/.env unless it has one (in place: keeps mode/owner)."""
    if read_env(path).get('NOTEBOOKS_TOKEN'):
        print(f'NOTEBOOKS_TOKEN already in {path}: unchanged')
        return
    if dry:
        print(f'+ add NOTEBOOKS_TOKEN=<secret> to {path}')
        return
    tok = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(40))
    with open(path, 'r+') as f:
        text = f.read()
        f.write(('' if not text or text.endswith('\n') else '\n') + f'NOTEBOOKS_TOKEN={tok}\n')
    print(f'added NOTEBOOKS_TOKEN to {path} (not shown; read it there to log in)')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('--env', default=str(REPO / '.env'), help='repo .env (source of the non-secret settings)')
    p.add_argument('--deploy-env', default=str(HERE / '.env'), help='deploy/.env')
    p.add_argument('--ro', default=str(HERE / '.secrets' / 'lake_ro.env'), help='read-only credentials file')
    p.add_argument('--out', default=str(HERE / 'notebooks.env'))
    p.add_argument('--token', action='store_true', help='add NOTEBOOKS_TOKEN to deploy/.env if missing')
    p.add_argument('--dry-run', action='store_true', help='print the variable names only; write nothing')
    a = p.parse_args(argv)
    if a.token:
        if not Path(a.deploy_env).exists():
            raise SystemExit(f'missing {a.deploy_env}')
        ensure_token(a.deploy_env, a.dry_run)
    ro = read_env(a.ro) or {k: v for k, v in read_env(a.deploy_env).items() if k.startswith('LAKE_RO_')}
    values = build(read_env(a.env), ro)
    if a.dry_run:
        print(f'+ write {a.out} (mode 600): ' + ', '.join(values))
        return 0
    write(a.out, values)
    print(f'wrote {a.out} (mode 600): {len(values)} variables: ' + ', '.join(values))
    return 0


if __name__ == '__main__':
    sys.exit(main())
