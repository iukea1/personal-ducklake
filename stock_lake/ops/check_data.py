"""Data-quality checks over the lake (read-only). Prints each failing check with sample rows.

    .venv/bin/python scripts/check_data.py            # all checks
    .venv/bin/python scripts/check_data.py --quick    # skip the full-table duplicate-key and quarantine scans

Exit status 1 when an `error` check finds rows; `warn` checks only report.
Rule: `error` means our load or a view is broken (fix it and reload); `warn` means the source data is odd
(known quirks we keep in bronze, documented in docs/ETL.md section 9).
Checks come from contracts.py: reject rules (bronze rows the silver views leave out) and flag rules (rows that
stay in silver) are warnings, LAKE_CHECKS (cross-table) keep their severity, and FRESHNESS_CHECKS are errors: a
scheduled table whose newest row is too old (its stage stopped). Errors also: every silver view must bind, natural
keys must be unique (bronze, and silver where a key column is normalized), and no open data_issues row may have
severity 'error'. Without --quick, the reject-rule counts of lake.quarantine_summary (written by derive.py) are
printed at the end. Every run ends by writing data/check_data_last.json (heartbeat.py: when, mode, exit code, failing
counts), which duckpond and the lake-ops status script flag when it is missing or too old.
The rules of one table run as one scan (rule_scan); every other check is one query.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from typing import Any

from stock_lake.ingest import collectors  # noqa: E402,F401  (loads .env -> shared lake)
import duckdb  # noqa: E402
from stock_lake.core import contracts  # noqa: E402
from stock_lake.ingest import heartbeat  # noqa: E402
from stock_lake.core.lake import SORTED_BY, TABLES, VIEWS, Lake, split_name  # noqa: E402


def _rows(r: contracts.Rule):
    """FROM item for a rule: the normalized bronze rows for reject rules, the silver rows for flags."""
    if r.action == 'reject' or '.' in r.table:
        return contracts.source_sql(r.table)
    return f'({contracts.silver_sql(r.table)}) AS t'


def _bad(r: contracts.Rule):
    """The rule's predicate over contracts.source_sql(r.table) (alias t): the rows of _rows(r) it selects.
    A flag on a bronze table reads silver, i.e. the source rows that break no reject rule."""
    if r.action == 'reject' or '.' in r.table:
        return f'({r.where})'
    return f'(NOT {contracts.any_broken(r.table)}) AND ({r.where})'


def _by_rowid(table: str):
    """True when contracts.source_sql reads the table itself (no NORMALIZE or CONTEXT subquery), so t.rowid exists."""
    return table not in contracts.NORMALIZE and table not in contracts.CONTEXT


def _pick(table: str, bad: str):
    """Aggregate over the source rows (alias t) picking the first 3 rows where `bad` holds, in the table's
    lake.SORTED_BY order (its file layout), then a unique tie-break. A base table yields row(<sort cols>, rowid)
    structs, and rule_samples reads those rows by rowid: carrying whole rows, or a key such as financial_facts'
    64-char fact_id, through a 126M-row scan to keep 3 of them takes over a minute. A NORMALIZE table is read
    through a subquery, which has no rowid, but is small: whole rows (structs), natural key as the tie-break."""
    sort = [f't.{c}' for c in SORTED_BY.get(table, ())]
    if _by_rowid(table):
        return f'min(row({", ".join(sort + ["t.rowid"])}), 3) FILTER (WHERE {bad})'
    key = sort + [f't.{k}' for k in TABLES[table][0].split(',') if f't.{k}' not in sort]
    return f'min_by(t, row({", ".join(key)}), 3) FILTER (WHERE {bad})'


def rule_scan(table: str, idx: list[int]):
    """One query over the table's source rows for the rules contracts.RULES[i], i in idx: per rule, the count of
    offending rows and the _pick of its first 3, side by side. It replaces a count query plus a LIMIT 3 query
    per rule, so the table is scanned once (option_bars: 7 scans -> 1)."""
    cols = []
    for i in idx:
        bad = _bad(contracts.RULES[i])
        cols += [f'count(*) FILTER (WHERE {bad})', _pick(table, bad)]
    return sampled(f'SELECT {", ".join(cols)} FROM {contracts.source_sql(table)}{sample_where(table)}')


def sample_where(table: str, conj: str = 'WHERE'):
    """' WHERE <sessions filter>' for the minute tables (contracts.SAMPLED), '' for every other table."""
    pred = contracts.SAMPLED.get(table)
    return f' {conj} {pred}' if pred else ''


SESSIONS = ["DATE '1900-01-01'"]  # DATE literals for contracts.SAMPLED / MINUTE_CHECKS; set by minute_sessions()


def sampled(sql: str):
    """Fill the {sessions} placeholder of minute-table checks."""
    return sql.replace('{sessions}', SESSIONS[0])


def minute_sessions(lake: Lake, extra: int):
    """The newest session loaded in either minute table plus `extra` random sessions from the loaded range, as DATE
    literals. Bounds come from the catalog's file stats (no scan); a lake without minute bars samples nothing."""
    lo, hi = lake.db.execute("""
        SELECT min(s.min_value::DATE), max(s.max_value::DATE) FROM __ducklake_metadata_lake.ducklake_file_column_stats s
        JOIN __ducklake_metadata_lake.ducklake_data_file f USING (data_file_id, table_id)
        JOIN __ducklake_metadata_lake.ducklake_table t ON t.table_id = s.table_id AND t.end_snapshot IS NULL
        JOIN __ducklake_metadata_lake.ducklake_column c
          ON c.table_id = s.table_id AND c.column_id = s.column_id AND c.end_snapshot IS NULL
        WHERE f.end_snapshot IS NULL AND t.table_name IN ('option_bars_1m', 'stock_bars_1m')
          AND c.column_name = 'session_date'""").fetchone()
    if hi is None:
        return SESSIONS[0]
    days = [hi] + [r[0] for r in lake.db.execute(
        'SELECT trade_date FROM lake.trading_calendar WHERE trade_date BETWEEN ? AND ? AND trade_date <> ? '
        'ORDER BY random() LIMIT ?', [lo, hi, hi, extra]).fetchall()]
    SESSIONS[0] = ', '.join(f"DATE '{d}'" for d in sorted(days))
    return SESSIONS[0]


def rule_samples(lake: Lake, table: str, picks: Sequence[Any]):
    """Sample rows (tuples, columns as in SELECT *) for each rule's _pick list, in the same order."""
    if not _by_rowid(table):
        return [[tuple(s.values()) for s in p or []] for p in picks]
    ids = sorted({s[-1] for p in picks for s in p or []})
    rows = {}
    if ids:
        rows = {r[0]: r[1:] for r in lake.db.execute(
            f'SELECT t.rowid, t.* FROM {contracts.source_sql(table)} WHERE t.rowid IN ({", ".join(map(str, ids))})'
            + sampled(sample_where(table, 'AND'))
        ).fetchall()}
    return [[rows[s[-1]] for s in p or [] if s[-1] in rows] for p in picks]


def _label(r: contracts.Rule):
    if '.' in r.table:  # silver.events_*: tables built by scripts/derive.py
        return f'{r.table}: {r.name} (silver row breaking a reject rule)' if r.action == 'reject' else f'flag: {r.table}: {r.name}'
    return (f'{r.table}: {r.name} (bronze rows excluded from silver; source quirk)' if r.action == 'reject'
            else f'flag: {r.table}: {r.name}')


SILVER = [v for v in VIEWS if v.startswith('silver.')]
# Catalog drift: a table in the lake that lake.TABLES doesn't declare (a leftover of an earlier layout, or a table
# created by hand). A VIEWS name is allowed: v3 stored derived datasets as tables, and sync_views replaces them.
_KNOWN = ', '.join(sorted({"'" + '.'.join(split_name(n)) + "'" for n in [*TABLES, *VIEWS]}))
UNDECLARED = ('lake: table in the catalog but not in lake.TABLES (drop it, or declare it)', 'warn',
              "SELECT schema_name, table_name, estimated_size FROM duckdb_tables() WHERE database_name = 'lake' "
              f"AND schema_name || '.' || table_name NOT IN ({_KNOWN})")
# One per contracts.RULES entry, same order. run_checks runs them grouped by table (rule_scan); this SQL is the
# per-rule fallback when a table's grouped query fails.
RULE_CHECKS = [(_label(r), 'warn', f'SELECT * FROM {_rows(r)} WHERE ({r.where}){sample_where(r.table, "AND")}')
               for r in contracts.RULES]
CHECKS = (RULE_CHECKS + contracts.FRESHNESS_CHECKS + contracts.LAKE_CHECKS + contracts.MINUTE_CHECKS + [UNDECLARED]
          + [(f'{v}: view does not bind', 'error', f'SELECT * FROM lake.{v} LIMIT 0') for v in SILVER]
          + [('data_issues: open error issues', 'error',
              "SELECT issue_id, issue_type, symbol, event_date, details FROM lake.data_issues "
              "WHERE severity = 'error' AND status = 'open'")])


def dup_check(table: str, source: str | None = None):
    keys = TABLES[table][0]
    source = source or f'lake.{table}'
    return (f'{source}: duplicate natural key ({keys})', 'error',
            f'SELECT {keys}, count(*) AS n FROM {source} GROUP BY ALL HAVING count(*) > 1')


def dup_checks():
    out = [dup_check(t) for t in TABLES if t not in contracts.SAMPLED]  # minute tables: MINUTE_CHECKS, sampled
    # Normalizing a key column (symbol, issuer_cik) could merge two bronze keys into one silver key.
    out += [dup_check(t, f'lake.silver.{t}') for t in contracts.bronze_tables()
            if set(contracts.NORMALIZE.get(t, ())) & set(TABLES[t][0].split(','))]
    return out


def quarantine_counts(lake: Lake):
    """Print the reject-rule counts per (table, rule) from lake.quarantine_summary: scripts/derive.py's counts, a
    lookup. It leaves out option_bars and financial_facts, whose reject rules the rule checks above counted with the
    same predicates. Until derive.py has filled it, count the silver.quarantine view (every bronze row; minutes)."""
    t = time.time()
    try:
        rows = lake.db.execute("SELECT table_name, rule, rows, derived_at FROM lake.quarantine_summary "
                               "WHERE action = 'reject' ORDER BY 1, 2").fetchall()
    except MISSING:
        rows = []
    if rows:
        left_out = sorted({r.table for r in contracts.RULES if r.action == 'reject' and '.' not in r.table}
                          - {r[0] for r in rows})
        print(f'  info  quarantine_summary (derive.py, {max(r[3] for r in rows):%Y-%m-%d %H:%M %Z}): '
              f'{sum(r[2] for r in rows):,} rows left out of silver'
              + (f'; not in it: {", ".join(left_out)} (see their rule checks above)' if left_out else ''))
        for table, rule, n, _ in rows:
            if n:
                print(f'          {table}: {rule}: {n:,}')
        return
    try:
        skip = ', '.join(f"'{t}'" for t in contracts.SAMPLED)  # billions of rows; their rules ran on sampled sessions
        rows = lake.db.execute('SELECT table_name, rule, count(*) FROM lake.silver.quarantine '
                               f'WHERE table_name NOT IN ({skip}) GROUP BY ALL ORDER BY 1, 2').fetchall()
    except duckdb.Error as e:
        print(f'  skip  silver.quarantine ({str(e).splitlines()[0][:80]})')
        return
    print(f'  info  silver.quarantine: {sum(r[2] for r in rows):,} bronze rows left out of silver ({time.time() - t:.1f}s)')
    for table, rule, n in rows:
        print(f'          {table}: {rule}: {n:,}')


# Errors that mean "not created yet" (a table, column or view the lake doesn't have): the check is skipped.
MISSING = (duckdb.CatalogException, duckdb.BinderException, duckdb.InvalidInputException)


def run_check(lake: Lake, name: str, severity: str, sql: str):
    """Run one check and print its result. Returns 1 when it counts as a failing error check, else 0.
    Any other DuckDB error (a cast that fails on some row, an S3 read error) fails this check only."""
    t = time.time()
    sql = sampled(sql)
    try:
        n = lake.db.execute(f'SELECT count(*) FROM ({sql})').fetchone()[0]
        samples = lake.db.execute(f'SELECT * FROM ({sql}) LIMIT 3').fetchall() if n else []
    except MISSING as e:
        if name.endswith('view does not bind'):  # a missing or broken silver view is the error itself
            print(f' ERROR  {name}: {str(e).splitlines()[0][:120]}', flush=True)
            FAILED.setdefault('error', []).append(name)
            return 1
        print(f'  skip  {name} ({str(e).splitlines()[0][:80]})')  # table/column not created yet
        return 0
    except duckdb.Error as e:
        print(f' ERROR  {name}: check failed: {type(e).__name__}: {str(e).splitlines()[0][:160]}', flush=True)
        FAILED.setdefault('error', []).append(name)
        return 1
    return report(name, severity, n, samples, time.time() - t)


FAILED = {}  # severity -> names of the checks that found rows (the heartbeat's counts)
PASSED = [0]
SUMMARY = False  # --summary: print only failing checks plus one totals line


def report(name: str, severity: str, n: int, samples: list[Any], seconds: float):
    """Print one check's result. Returns 1 when it counts as a failing error check, else 0."""
    mark = 'ok' if n == 0 else severity.upper()
    if n:
        FAILED.setdefault(severity, []).append(name)
    else:
        PASSED[0] += 1
        if SUMMARY:  # --summary: passing checks are only counted (saves agent tokens)
            return 0
    print(f'{mark:>6}  {name}: {n:,} rows ({seconds:.1f}s)', flush=True)
    for row in samples:
        print('          ', tuple(str(v)[:60] for v in row))
    return int(bool(n) and severity == 'error')


def run_rule_scan(lake: Lake, table: str, idx: list[int]):
    """Run rule_scan(table, idx) and fetch the samples. Returns {i: (n, samples, seconds)}: the time goes on the
    first rule, 0.0 on the others. Returns {} if a query fails; those rules then run one by one through
    run_check, which reports a missing table as a skip and any other error against the rule that raised it."""
    t = time.time()
    lake.db.execute('BEGIN')  # one snapshot: the rowids the scan picked are still those rows when fetched
    try:
        row = lake.db.execute(rule_scan(table, idx)).fetchone()
        samples = rule_samples(lake, table, row[1::2])
    except duckdb.Error:
        return {}
    finally:
        lake.db.execute('ROLLBACK')
    seconds = time.time() - t
    return {i: (row[2 * k], samples[k], seconds if k == 0 else 0.0) for k, i in enumerate(idx)}


def run_checks(lake: Lake, checks: list[tuple[str, str, str]]):
    """Run the checks in order and print each result; returns the number of failing error checks. The first
    len(RULE_CHECKS) checks are contracts.RULES in order: the first rule of a table runs rule_scan for all of
    that table's rules, and the later ones print from its result."""
    by_table = {}
    for i, r in enumerate(contracts.RULES):
        by_table.setdefault(r.table, []).append(i)
    scanned, results, errors = set(), {}, 0
    for i, (name, severity, sql) in enumerate(checks):
        if i < len(RULE_CHECKS):
            table = contracts.RULES[i].table
            if table not in scanned:
                scanned.add(table)
                results.update(run_rule_scan(lake, table, by_table[table]))
            if i in results:
                errors += report(name, severity, *results.pop(i))
                continue
        errors += run_check(lake, name, severity, sql)
    return errors


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--quick', action='store_true',
                   help='skip duplicate-key scans and the quarantine count (they read every row)')
    p.add_argument('--summary', action='store_true',
                   help='print only failing checks and a totals line (use from agents: ~190 fewer lines)')
    a = p.parse_args()
    global SUMMARY
    SUMMARY = a.summary
    t, code, errors = time.time(), 2, None
    try:
        checks = CHECKS + ([] if a.quick else dup_checks())
        lake = Lake(collectors.ROOT / 'lake', read_only=True)
        try:
            print(f'  info  minute-bar checks sample sessions {minute_sessions(lake, 1 if a.quick else 5)}')
        except duckdb.Error as e:
            print(f'  skip  minute-bar session sample ({str(e).splitlines()[0][:80]})')
        errors = run_checks(lake, checks)
        if not a.quick:
            quarantine_counts(lake)
        lake.close()
        print(f'{errors} failing error check{"s" * (errors != 1)}, {len(FAILED.get("warn", []))} warnings, '
              f'{PASSED[0]} ok')
        code = 1 if errors else 0
    finally:  # heartbeat.py: duckpond and lake-ops status flag a run that stopped happening (2 = crashed)
        try:
            heartbeat.write({'mode': 'quick' if a.quick else 'full', 'exit_code': code, 'errors': errors,
                             'warnings': len(FAILED.get('warn', [])), 'failing': FAILED.get('error', [])[:20],
                             'seconds': round(time.time() - t, 1)}, collectors.ROOT)
        except OSError as e:
            print(f'  heartbeat not written: {e}')
    sys.exit(code)


if __name__ == '__main__':
    main()
