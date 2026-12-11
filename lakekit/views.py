"""View specs and the release identity of a domain's catalog.

A domain's views are {name: {'doc', 'columns': {column: meaning}, 'sql', optional 'requires' / 'optional'}}, in
creation order (later views may read earlier ones). The view's comment stores doc + columns + a hash of the SQL, so
a view is re-created only when that comment changes."""
import hashlib
import json
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def view_tag(views, name):
    """Short hash of a view's SQL; stored in its comment to detect definition changes."""
    return hashlib.sha256(views[name]['sql'].encode()).hexdigest()[:12]


def view_comment(views, name):
    v = views[name]
    cols = '\n'.join(f'- {c}: {d}' for c, d in v['columns'].items())
    return f"{v['doc']}\n\nColumns:\n{cols}\n\n[definition {view_tag(views, name)}]"


@lru_cache(maxsize=None)
def ref_pattern(alias, schemas=('main', 'silver')):
    """Regex of a reference to a catalog object in SQL: <alias>.x or <alias>.<schema>.x; groups (schema, name)."""
    return re.compile(rf"\b{re.escape(alias)}\.(?:({'|'.join(map(re.escape, schemas))})\.)?([A-Za-z_][A-Za-z0-9_]*)\b")


def view_requires(spec, derived, alias='lake', schemas=('main', 'silver')):
    """Tables a view must find non-empty before sync_views deploys it: the spec's explicit `requires` plus every
    derived table (`derived`: names as table-map keys) its SQL names (alias.x, alias.main.x, alias.<schema>.x),
    except those the spec lists in `optional` (read in a way that stays correct while the table is empty, e.g. one
    arm of a UNION). Bronze tables never hold a view."""
    derived = set(derived) - set(spec.get('optional', ()))
    refs = {name if schema in ('', 'main') else f'{schema}.{name}'
            for schema, name in ref_pattern(alias, tuple(schemas)).findall(spec['sql'])}
    return sorted(set(spec.get('requires', ())) | (refs & derived))


def release_hash(views, table_docs, column_docs):
    """Content hash of what sync_views / sync_comments deploy: every view's name and comment (doc, columns and the
    hash of its SQL, as view_comment renders it) plus the table and column docs. Two checkouts with the same hash
    deploy the same catalog; the lake_releases table records which hash a catalog runs."""
    h = hashlib.sha256()
    for name in sorted(views):
        h.update(json.dumps([name, view_comment(views, name)]).encode())
    h.update(json.dumps([table_docs, column_docs], sort_keys=True).encode())
    return h.hexdigest()


def release_git_sha(root=None, paths=('lakekit/',)):
    """Code identity for a lake_releases row: env LAKE_RELEASE (container images set it), else `git rev-parse HEAD`
    of the repo (with '-dirty' if any of `paths` has uncommitted changes), else 'unknown'."""
    if os.getenv('LAKE_RELEASE', '').strip():
        return os.environ['LAKE_RELEASE'].strip()
    root = root or REPO_ROOT
    try:
        sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=root, capture_output=True, text=True,
                             check=True, timeout=10).stdout.strip()
        dirty = subprocess.run(['git', 'status', '--porcelain', '--', *paths], cwd=root,
                               capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 'unknown'
    return f"{sha}{'-dirty' if dirty else ''}" if sha else 'unknown'
