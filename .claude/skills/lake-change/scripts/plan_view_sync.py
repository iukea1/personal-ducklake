#!/usr/bin/env python3
"""Dry run of what `lake deploy` would change in prod from a tree: read-only, writes nothing.

    .venv/bin/python .claude/skills/lake-change/scripts/plan_view_sync.py                       # this checkout
    .venv/bin/python .claude/skills/lake-change/scripts/plan_view_sync.py --tree .claude/worktrees/x
    .venv/bin/python .claude/skills/lake-change/scripts/plan_view_sync.py --tree /tmp/copy -v   # list every view

From a worktree (no .venv there) run the main checkout's interpreter on the worktree's copy of this script; the tree
goes first on sys.path, so its stock_lake/ and lakekit/ are the code under test, and prod is attached read-only.

`lake deploy` (and, for tables, every writable Lake() start) runs Lake._setup(): writers sync views only when their code is the deployed release.
CREATE missing lake.TABLES, sync_views() (re-create every view whose comment differs, unless held by `requires`),
sync_comments(); maintain_lake.py also runs apply_layout() (SORTED_BY / PARTITIONED_BY / LAKE_OPTIONS). This script
imports stock_lake.core.{lake, lake_views, contracts, lake_docs, sqlparts} and lakekit from --tree (first on
sys.path; the root lake.py etc. are alias shims), attaches prod READ_ONLY
(.env loaded from the tree's or this checkout's ancestors, as `import collectors` would), and reports:

  views     re-created (sql = definition hash changed, doc = comment only, new), HELD by the requires guard (and why),
            prod views no longer in VIEWS (sync never drops them)
  bind      every re-created view plus every view reading one (transitively), bound against prod with the new
            definitions as temp views (new tables as empty temp tables): errors, and column changes vs prod
  tables    new tables _setup would create, catalog tables not in lake.TABLES, type drift (migrate_types territory)
  comments  COMMENT ON statements sync_comments would run
  layout    sort / partition / option changes the next maintain_lake.py pass would apply

Exit 1 when a re-created view, or a view reading one, fails to bind; 2 when the tree doesn't import.
"""
import argparse
import importlib
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
LAKE_PY = Path('stock_lake/core/lake.py')  # the real module; the root lake.py is an alias shim
REF = re.compile(r'\blake\.(?:(main|silver)\.)?([A-Za-z_][A-Za-z0-9_]*)\b')
TAG = re.compile(r'\[definition ([0-9a-f]+)\]\s*$')


def repo_root():
    for p in HERE.parents:
        if (p / LAKE_PY).exists():
            return p
    sys.exit('plan_view_sync: no stock-lake checkout above this script')


def load_env(tree):
    from dotenv import load_dotenv
    for start in (tree, repo_root()):
        for p in [start, *start.parents]:
            if (p / '.env').is_file():
                load_dotenv(p / '.env')
                return
    sys.exit('plan_view_sync: no .env found above the tree or this checkout')


def key(schema, name):
    return name if schema in (None, '', 'main') else f'{schema}.{name}'


def refs(sql):
    return {key(s, n) for s, n in REF.findall(sql)}


def temp_name(name, kind):
    return f'temp.main.__p{kind}_' + name.replace('.', '__')


def rewrite(sql, mapping):
    """lake.x / lake.main.x / lake.silver.x -> the temp stand-in for names in mapping."""
    def sub(m):
        k = key(m.group(1), m.group(2))
        return mapping.get(k, m.group(0))
    return REF.sub(sub, sql)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--tree', default=None, help='checkout whose .py files would be deployed (default: this checkout)')
    ap.add_argument('-v', '--verbose', action='store_true', help='also list unchanged views and every comment change')
    a = ap.parse_args()
    tree = Path(a.tree).resolve() if a.tree else repo_root()
    if not (tree / LAKE_PY).exists():
        sys.exit(f'plan_view_sync: {tree} has no {LAKE_PY}')
    load_env(tree)
    if not os.getenv('DUCKLAKE_PG', '').strip():
        sys.exit('plan_view_sync: DUCKLAKE_PG not set after loading .env (would read an empty local lake)')
    sys.path.insert(0, str(tree))
    try:
        lake = importlib.import_module('stock_lake.core.lake')  # + the tree's lake_docs, lake_views, contracts, sqlparts
        lv = importlib.import_module('stock_lake.core.lake_views')
        lakekit = importlib.import_module('lakekit')
    except Exception as exc:  # noqa: BLE001  a tree that doesn't import would break every writer start
        print(f'IMPORT FAILED from {tree}: {type(exc).__name__}: {exc}')
        return 2
    for mod, want in ((lake, tree / LAKE_PY), (lakekit, tree / 'lakekit' / '__init__.py')):
        assert Path(mod.__file__).resolve() == want, f'imported {mod.__name__} from {mod.__file__}, not {want}'
    from stock_lake.core.lake_docs import COLUMN_DOCS, TABLE_DOCS

    scratch = Path(tempfile.gettempdir()) / 'stock-lake-ro'
    os.environ['DUCKDB_TEMP_DIR'] = str(scratch / 'duckdb_tmp')
    os.environ.setdefault('DUCKDB_MEMORY_LIMIT', '4GB')
    lk = lake.Lake(scratch / 'lake', read_only=True)
    db = lk.db
    spill = scratch / 'duckdb_tmp' / str(os.getpid())
    try:
        return report(a, tree, lake, lv, db, lk, TABLE_DOCS, COLUMN_DOCS)
    finally:
        lk.close()
        shutil.rmtree(spill, ignore_errors=True)


def report(a, tree, lake, lv, db, lk, TABLE_DOCS, COLUMN_DOCS):
    import duckdb
    VIEWS = lv.VIEWS
    print(f'tree {tree}  ({len(lake.TABLES)} tables, {len(VIEWS)} views)  vs prod (read-only)')
    tables = {lake.qualified(s, t) for s, t in db.execute(
        "SELECT schema_name, table_name FROM duckdb_tables() WHERE database_name = 'lake'").fetchall()}
    prod_views = {lake.qualified(s, v): c for s, v, c in db.execute(
        "SELECT schema_name, view_name, coalesce(comment, '') FROM duckdb_views() WHERE database_name = 'lake'").fetchall()}
    prod_cols = {}
    for s, t, c, ty in db.execute("""SELECT schema_name, table_name, column_name, data_type FROM duckdb_columns()
                                     WHERE database_name = 'lake' ORDER BY schema_name, table_name, column_index""").fetchall():
        prod_cols.setdefault(lake.qualified(s, t), []).append((c, ty))

    # ---- tables: what _setup would create; leftovers; type drift
    new_tables = [t for t in lake.TABLES if t not in tables]
    extra = sorted(tables - set(lake.TABLES) - set(VIEWS))
    drift = lk.type_drift()

    # ---- views: replicate sync_views (filled / held), classify the change
    filled, held, create, kinds = {}, [], [], {}

    def has_rows(t):
        if t not in filled:
            try:
                filled[t] = db.execute(f'SELECT 1 FROM lake.{t} LIMIT 1').fetchone() is not None
            except duckdb.CatalogException:
                filled[t] = False
        return filled[t]

    held_why = {}
    for view, spec in VIEWS.items():
        comment = lv.view_comment(view)
        have = prod_views.get(view)
        if have == comment:
            continue
        m = TAG.search(have or '')
        kinds[view] = 'new' if have is None else ('sql' if not m or m.group(1) != lv.view_tag(view) else 'doc')
        requires = lake.view_requires(spec)
        empty = [t for t in requires if not has_rows(t)]
        via = [h for h in held if re.search(rf'\blake\.{re.escape(h)}\b', spec['sql'])]
        if empty or via:
            held.append(view)
            held_why[view] = ('empty/missing ' + ', '.join(empty) if empty else '') + \
                             ('; ' if empty and via else '') + ('reads held ' + ', '.join(via) if via else '')
            continue
        create.append(view)
    orphans = sorted(set(prod_views) - set(VIEWS))

    print(f'\nVIEWS  re-created {len(create)}  held {len(held)}  unchanged {len(VIEWS) - len(create) - len(held)}'
          f'  prod-only {len(orphans)}')
    for v in create:
        print(f'  CREATE {kinds[v]:3}  {v}')
    for v in held:
        print(f'  HELD   {kinds[v]:3}  {v}: {held_why[v]}  '
              + ('(not created until then)' if kinds[v] == 'new' else '(prod keeps its current definition)'))
    for v in orphans:
        print(f'  PROD-ONLY  {v}: not in VIEWS; sync_views never drops it')
    if a.verbose:
        for v in VIEWS:
            if v not in kinds:
                print(f'  same       {v}')

    # ---- bind: changed views and everything that reads them, against the new definitions
    changed = set(create) | set(held)
    readers = {v: refs(s['sql']) for v, s in VIEWS.items()}
    affected = {v for v in changed if kinds[v] != 'doc'}  # a comment-only change can't break its readers
    seeds = len(affected)
    grow = True
    while grow:
        more = {v for v, r in readers.items() if v not in affected and r & affected}
        affected |= more
        grow = bool(more)
    mapping = {t: temp_name(t, 't') for t in new_tables}
    for t in new_tables:
        db.execute(f"CREATE TEMP TABLE {temp_name(t, 't').split('.', 2)[2]} ({lake.TABLES[t][1]})")
    errors, col_changes, failed = [], [], set()
    for view, spec in VIEWS.items():  # dict order: later views read earlier ones
        if view not in affected:
            continue
        name = temp_name(view, 'v')
        bad_dep = sorted(readers[view] & failed)
        try:
            if bad_dep:
                raise RuntimeError(f'reads {", ".join(bad_dep)}, which failed')
            db.execute(f"CREATE TEMP VIEW {name.split('.', 2)[2]} AS {rewrite(spec['sql'], mapping)}")
            cols = [(c, t) for c, t, *_ in db.execute(f'DESCRIBE SELECT * FROM {name}').fetchall()]
        except Exception as exc:  # noqa: BLE001
            failed.add(view)
            errors.append((view, ' '.join(str(exc).split())[:300]))
            continue
        mapping[view] = name
        old = prod_cols.get(view)
        if old is not None and old != cols:
            o, n = dict(old), dict(cols)
            diff = ([f'-{c}' for c in o if c not in n] + [f'+{c}' for c in n if c not in o]
                    + [f'{c} {o[c]}->{n[c]}' for c in n if c in o and o[c] != n[c]])
            if not diff:
                diff = ['column order changed']
            col_changes.append((view, diff))
    print(f'\nBIND   checked {len(affected)} views ({seeds} with new SQL + {len(affected) - seeds} reading them)'
          f'  errors {len(errors)}')
    for v, e in errors:
        print(f'  ERROR  {v}: {e}')
    for v, d in col_changes:
        print(f'  COLUMNS {v}: {", ".join(d)}')

    print(f'\nTABLES new {len(new_tables)}  catalog-only {len(extra)}  type drift {len(drift)}')
    for t in new_tables:
        print(f'  CREATE  {lake.create_table_sql(t, if_not_exists=True)[:200]}')
    for t in extra:
        print(f'  CATALOG-ONLY  {t}: not in lake.TABLES (check_data warns)')
    for t, cols in drift.items():
        print(f'  DRIFT   {t}: ' + ', '.join(f'{c} {have}->{want}' for c, have, want in cols)
              + '  (migrate_types with workers stopped)')

    # ---- comments: what sync_comments would run
    tcom = {(s, t): c for s, t, c in db.execute(
        "SELECT schema_name, table_name, coalesce(comment, '') FROM duckdb_tables() WHERE database_name = 'lake'").fetchall()}
    ccom = {(s, t, c): v for s, t, c, v in db.execute(
        "SELECT schema_name, table_name, column_name, coalesce(comment, '') FROM duckdb_columns() "
        "WHERE database_name = 'lake'").fetchall()}
    stm = [f'TABLE {t}' for t, doc in TABLE_DOCS.items() if tcom.get(lake.split_name(t), doc) != doc]
    stm += [f'COLUMN {t}.{c}' for t, docs in COLUMN_DOCS.items() for c, doc in docs.items()
            if ccom.get((*lake.split_name(t), c), doc) != doc]
    for t in new_tables:  # _setup creates them first, then sync_comments comments them in the same start
        stm += [f'TABLE {t}'] * (t in TABLE_DOCS) + [f'COLUMN {t}.{c}' for c in COLUMN_DOCS.get(t, {})]
    print(f'\nCOMMENTS {len(stm)} COMMENT ON statements' + (f": {', '.join(stm[:8])}{' ...' if len(stm) > 8 else ''}"
                                                          if stm and not a.verbose else ''))
    if a.verbose:
        for s in stm:
            print(f'  {s}')

    # ---- layout: what apply_layout (maintain_lake.py) would change
    lay = []
    opts = {n: v for n, v in db.execute(
        "SELECT option_name, value FROM ducklake_options('lake') WHERE scope = 'GLOBAL'").fetchall()}
    lay += [f'option {n}={v}' for n, v in lake.LAKE_OPTIONS.items() if opts.get(n) != str(v)]
    meta = '__ducklake_metadata_lake'
    cur = {}
    for s, t, e in db.execute(f'''SELECT sc.schema_name, t.table_name, e.expression FROM {meta}.ducklake_sort_info si
            JOIN {meta}.ducklake_sort_expression e USING (sort_id, table_id)
            JOIN {meta}.ducklake_table t USING (table_id)
            JOIN {meta}.ducklake_schema sc ON sc.schema_id = t.schema_id AND sc.end_snapshot IS NULL
            WHERE si.end_snapshot IS NULL AND t.end_snapshot IS NULL
            ORDER BY sc.schema_name, t.table_name, e.sort_key_index''').fetchall():
        cur.setdefault(lake.qualified(s, t), []).append(e)
    lay += [f'{t} sorted by {", ".join(k)} (now {", ".join(cur.get(t, [])) or "none"})'
            for t, k in lake.SORTED_BY.items() if t in tables and tuple(cur.get(t, ())) != k]
    parts = {}
    for s, t, tr, c in db.execute(f'''SELECT sc.schema_name, t.table_name, pc.transform, c.column_name
            FROM {meta}.ducklake_partition_info pi
            JOIN {meta}.ducklake_partition_column pc USING (partition_id, table_id)
            JOIN {meta}.ducklake_table t ON t.table_id = pi.table_id AND t.end_snapshot IS NULL
            JOIN {meta}.ducklake_schema sc ON sc.schema_id = t.schema_id AND sc.end_snapshot IS NULL
            JOIN {meta}.ducklake_column c ON c.table_id = pc.table_id AND c.column_id = pc.column_id AND c.end_snapshot IS NULL
            WHERE pi.end_snapshot IS NULL ORDER BY sc.schema_name, t.table_name, pc.partition_key_index''').fetchall():
        parts.setdefault(lake.qualified(s, t), []).append(f'{tr}({c})')
    lay += [f'{t} partitioned by {", ".join(k)} (new files only)' for t, k in lake.PARTITIONED_BY.items()
            if t in tables and tuple(parts.get(t, ())) != k]
    print(f'\nLAYOUT {len(lay)} change(s) on the next maintain_lake.py pass' + ''.join(f'\n  {x}' for x in lay))

    verdict = 'FAIL: fix the bind errors before any writer starts from this tree' if errors else 'OK: binds'
    print(f'\n{verdict}')
    return 1 if errors else 0


if __name__ == '__main__':
    sys.exit(main())
