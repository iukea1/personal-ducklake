"""Gold cik_lineage: issuers whose SEC CIK changed while the ticker stayed (a new holding company, a redomicile, a
reorganization), each successor CIK linked to the CIK(s) it replaced.

Why: lake.shares_outstanding, eps_quarterly and financial_facts sit under the CIK that filed them, and
security_master gives a symbol only its CURRENT CIK. So before a CIK change nothing links the ticker to its share counts
(XOM before 2026-07 is under Exxon Mobil Corp 0000034088; DIS before 2019-03 under TWDC Enterprises 18 0001001039;
AVGO under Broadcom Pte 0001649338 and Avago 0001441634; GOOGL/GOOG before 2016 under Google Inc. 0001288776).

Evidence, all from the lake (no name matching, no hand list):
    1. the successor filed an 8-K12B / 8-K12G3 (SEC's "successor issuer" registration under Rule 12g-3) on date D;
    2. the predecessor filed a delisting or deregistration notice (25, 25-NSE, 15-12B, 15-12G, 15-15D) between
       D - NOTICE_BEFORE and D + NOTICE_AFTER days, and has no ticker in SEC's current ticker map (it is gone);
    3. the successor's financial statements carry the predecessor's history: at least MIN_FACTS us-gaap USD facts
       (|value| >= $1M) for periods ending in the FACT_LOOKBACK days before D with the same concept, period and value
       in both CIKs' XBRL (Alphabet's first 10-K repeats Google's 2013-2014 numbers: 665 matches; unrelated pairs
       that file on the same day match 0-20 by rounding coincidence).
is_primary marks, per successor, the predecessor whose shares the ticker carried: the most matched facts, and the
runner-up under AMBIGUOUS_SHARE of it (a merger of equals with two predecessors of similar weight gets no primary:
Pinnacle/Synovus 2026). A chain (Avago -> Broadcom Pte -> Broadcom Inc.) is followed along primary edges, so every
earlier CIK of the current issuer has its own row (hops = 2 for Avago under Broadcom Inc.).

Overrides: overrides/cik_lineage.csv (successor_cik, predecessor_cik, succession_date, op, note), op 'add' (a link the
evidence can't make: no XBRL overlap, no 8-K12B; it becomes the primary edge of its successor) or 'suppress' (an
automatic link that is wrong: kept with status 'suppressed', out of every chain). Reloaded in full on every run.

Incremental (docs/ETL.md 7.7): the fact matching is the expensive part (~20 s over every successor), so a run
recomputes only the successors whose evidence can still change: an 8-K12B within RECHECK_DAYS (the successor's first
10-K with the comparatives is still to come), any successor/notice filing that arrived (retrieved_at) after the
table's watermark - OVERLAP, and every successor named by an override or holding an override/suppressed row. Other
successors keep their stored direct edges. Chains are then recomputed over all edges and the whole (small) table is
replaced in one transaction. Full rebuild: full=True, an empty table, or a stored logic_version <> LOGIC_VERSION
(bump it when the SQL changes). A full build under MIN_SHARE_OF_PREVIOUS of the current rows writes nothing.

scripts/derive.py runs build() + write() right after issuer_links (shares_outstanding and the backtest read it);
`scripts/derive.py --only cik_lineage [--gold-full]` runs this step alone. sql_script() renders the read-only build
as one SQL script (the prod dry run: every statement only creates temp tables).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import csv
import time
from pathlib import Path

import duckdb

from stock_lake.core import gold_build
from stock_lake.core.sqlparts import PERIODIC_FORMS, sec_ticker, sql_in

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

TABLE = 'cik_lineage'
BUILD = 'cl_build'
LOGIC_VERSION = 1
OVERRIDES_CSV = Path(__file__).resolve().parents[2] / 'overrides' / 'cik_lineage.csv'
SUCCESSOR_FORMS = ('8-K12B', '8-K12B/A', '8-K12G3', '8-K12G3/A')
NOTICE_FORMS = ('25', '25-NSE', '15-12B', '15-12G', '15-15D')
NOTICE_BEFORE, NOTICE_AFTER = 30, 90     # days around the successor's 8-K12B
FACT_LOOKBACK = 1100                     # days of predecessor periods the successor's comparatives can repeat
MIN_FACT_USD = 1e6
MIN_FACTS = 30
AMBIGUOUS_SHARE = 0.5
RECHECK_DAYS = 730
OVERLAP = '6 hours'
MAX_HOPS = 6
MIN_SHARE_OF_PREVIOUS = 0.9

# Relations the SQL reads; tests point these elsewhere.
SOURCES = {
    'filings': 'lake.silver.sec_filings',
    'facts': 'lake.silver.financial_facts',
    'entities': 'lake.silver.sec_entities',
    'ticker_map': 'lake.silver.issuer_ticker_map',
}

COLUMNS = ('successor_cik', 'predecessor_cik', 'hops', 'via_cik', 'succession_date', 'valid_from', 'valid_to',
           'is_primary', 'status', 'method', 'symbols', 'successor_name', 'predecessor_name', 'facts_matched',
           'facts_runner_up', 'successor_form', 'notice_form', 'notice_date', 'note', 'source_max_retrieved_at',
           'logic_version', 'derived_at')


def _q(v: Any):
    return 'NULL' if v is None or v == '' else "'" + str(v).replace("'", "''") + "'"


def read_overrides(path: str | Path = OVERRIDES_CSV):
    """overrides/cik_lineage.csv -> [(successor_cik, predecessor_cik, succession_date, op, note)]; CIKs zero-padded.
    A malformed line raises (derive.py then fails loudly instead of building a wrong lineage)."""
    path = Path(path)
    if not path.exists():
        return []
    with open(path, newline='') as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith('#')]
    out = []
    for i, rec in enumerate(csv.DictReader(lines), start=2):
        rec = {k.strip(): (v or '').strip() for k, v in rec.items() if k}
        s, p, op = rec.get('successor_cik', ''), rec.get('predecessor_cik', ''), rec.get('op', '')
        d = rec.get('succession_date') or None
        if not (s.isdigit() and p.isdigit()) or s.zfill(10) == p.zfill(10) or op not in ('add', 'suppress') \
                or (op == 'add' and not d):
            raise ValueError(f'{path}: bad cik_lineage override line {i}: {rec}')
        out.append((s.zfill(10), p.zfill(10), d, op, rec.get('note') or None))
    return out


def _overrides_sql(rows: Iterable[tuple[Any, ...]]):
    vals = ', '.join(f'({_q(s)}, {_q(p)}, {_q(d)}::DATE, {_q(op)}, {_q(n)})' for s, p, d, op, n in rows)
    if not vals:
        return ('CREATE OR REPLACE TEMP TABLE cl_ov AS SELECT NULL::VARCHAR AS successor_cik, NULL::VARCHAR AS '
                'predecessor_cik, NULL::DATE AS succession_date, NULL::VARCHAR AS op, NULL::VARCHAR AS note LIMIT 0')
    return (f'CREATE OR REPLACE TEMP TABLE cl_ov AS SELECT * FROM (VALUES {vals}) '
            't(successor_cik, predecessor_cik, succession_date, op, note)')


def statements(full: bool = True, watermark: Any = None, gold: str = 'lake.cik_lineage', overrides: list[tuple[Any, ...]] | None = None, src: dict[str, str] | None = None):
    """The build as a list of SQL statements; every one creates or fills a TEMP table, so the list runs on a
    read-only lake. full=False needs `watermark` (the table's max source_max_retrieved_at) and reads `gold`."""
    s = {**SOURCES, **(src or {})}
    ov = read_overrides() if overrides is None else overrides
    succ_forms, notice_forms = sql_in(SUCCESSOR_FORMS), sql_in(NOTICE_FORMS)
    sym = sec_ticker('ticker')
    if full:
        scope = 'SELECT s FROM cl_succ'
        keep = 'SELECT * FROM cl_edges_new LIMIT 0'
    else:
        wm = f"TIMESTAMPTZ '{watermark}' - INTERVAL '{OVERLAP}'"
        scope = f'''
          SELECT s FROM cl_succ WHERE d >= current_date - {RECHECK_DAYS} OR r > {wm}
          UNION SELECT c.s FROM cl_succ c JOIN {s['filings']} n ON n.form IN {notice_forms} AND n.retrieved_at > {wm}
            AND n.filing_date BETWEEN c.d - {NOTICE_BEFORE} AND c.d + {NOTICE_AFTER}
          UNION SELECT successor_cik FROM cl_ov
          UNION SELECT successor_cik FROM {gold} WHERE method = 'override' OR status = 'suppressed' '''
        keep = f'''
          SELECT successor_cik, predecessor_cik, succession_date, is_primary, status, method, facts_matched,
            facts_runner_up, successor_form, notice_form, notice_date, note
          FROM {gold}
          WHERE hops = 1 AND method = 'sec_succession' AND successor_cik NOT IN (SELECT s FROM cl_scope)'''
    return [
        _overrides_sql(ov),
        # successors: first successor-issuer registration per CIK
        f'''CREATE OR REPLACE TEMP TABLE cl_succ AS
            SELECT issuer_cik AS s, min(filing_date) AS d, arg_min(form, filing_date) AS form, max(retrieved_at) AS r
            FROM {s['filings']} WHERE form IN {succ_forms} GROUP BY 1''',
        f'CREATE OR REPLACE TEMP TABLE cl_scope AS SELECT DISTINCT s FROM ({scope}) x WHERE s IS NOT NULL',
        # predecessor candidates: a notice near D, not in SEC's current ticker map; the nearest notice per pair
        f'''CREATE OR REPLACE TEMP TABLE cl_cand AS
            SELECT c.s, c.d, c.form AS successor_form, n.issuer_cik AS p, n.form AS notice_form,
              n.filing_date AS notice_date
            FROM cl_succ c JOIN cl_scope USING (s)
            JOIN {s['filings']} n ON n.form IN {notice_forms} AND n.issuer_cik <> c.s
              AND n.filing_date BETWEEN c.d - {NOTICE_BEFORE} AND c.d + {NOTICE_AFTER}
            WHERE n.issuer_cik NOT IN (SELECT issuer_cik FROM {s['ticker_map']} WHERE issuer_cik IS NOT NULL)
            QUALIFY row_number() OVER (PARTITION BY c.s, n.issuer_cik
                                       ORDER BY abs(n.filing_date - c.d), n.filing_date, n.form) = 1''',
        # successor facts for periods before D (its comparatives), predecessor facts for the candidates
        f'''CREATE OR REPLACE TEMP TABLE cl_sf AS
            SELECT DISTINCT f.issuer_cik, f.concept, f.period_start, f.period_end, f.value
            FROM {s['facts']} f JOIN (SELECT DISTINCT s, d FROM cl_cand) c ON c.s = f.issuer_cik
            WHERE f.taxonomy = 'us-gaap' AND f.unit = 'USD' AND abs(f.value) >= {MIN_FACT_USD}
              AND f.period_end < c.d AND f.period_end >= c.d - {FACT_LOOKBACK}''',
        f'''CREATE OR REPLACE TEMP TABLE cl_pf AS
            SELECT DISTINCT f.issuer_cik, f.concept, f.period_start, f.period_end, f.value
            FROM {s['facts']} f
            WHERE f.issuer_cik IN (SELECT p FROM cl_cand) AND f.taxonomy = 'us-gaap' AND f.unit = 'USD'
              AND abs(f.value) >= {MIN_FACT_USD}''',
        f'''CREATE OR REPLACE TEMP TABLE cl_match AS
            SELECT c.s, c.p, count(*) AS n
            FROM cl_cand c
            JOIN cl_sf a ON a.issuer_cik = c.s AND a.period_end >= c.d - {FACT_LOOKBACK}
            JOIN cl_pf b ON b.issuer_cik = c.p AND b.concept = a.concept AND b.period_end = a.period_end
              AND b.period_start IS NOT DISTINCT FROM a.period_start AND b.value = a.value
            GROUP BY 1, 2''',
        # direct edges recomputed this run: automatic ones, then the overrides (suppress / add)
        f'''CREATE OR REPLACE TEMP TABLE cl_auto AS
            SELECT c.s AS successor_cik, c.p AS predecessor_cik, c.d AS succession_date, m.n AS facts_matched,
              coalesce(lead(m.n) OVER w, 0) AS facts_runner_up, row_number() OVER w AS rk,
              c.successor_form, c.notice_form, c.notice_date
            FROM cl_cand c JOIN cl_match m USING (s, p)
            WHERE m.n >= {MIN_FACTS}
            WINDOW w AS (PARTITION BY c.s ORDER BY m.n DESC, c.p)''',
        f'''CREATE OR REPLACE TEMP TABLE cl_edges_new AS
            SELECT * FROM (
            SELECT a.successor_cik, a.predecessor_cik, a.succession_date,
              a.rk = 1 AND a.facts_runner_up < {AMBIGUOUS_SHARE} * a.facts_matched
                AND NOT EXISTS (SELECT 1 FROM cl_ov o WHERE o.op = 'add' AND o.successor_cik = a.successor_cik)
                AS is_primary,
              CASE WHEN EXISTS (SELECT 1 FROM cl_ov o WHERE o.op = 'suppress' AND o.successor_cik = a.successor_cik
                                AND o.predecessor_cik = a.predecessor_cik) THEN 'suppressed' ELSE 'active' END AS status,
              'sec_succession' AS method, a.facts_matched, a.facts_runner_up, a.successor_form, a.notice_form,
              a.notice_date,
              (SELECT any_value(o.note) FROM cl_ov o WHERE o.op = 'suppress' AND o.successor_cik = a.successor_cik
                 AND o.predecessor_cik = a.predecessor_cik) AS note
            FROM cl_auto a
            WHERE NOT EXISTS (SELECT 1 FROM cl_ov o WHERE o.op = 'add' AND o.successor_cik = a.successor_cik
                              AND o.predecessor_cik = a.predecessor_cik)
            UNION ALL
            SELECT successor_cik, predecessor_cik, succession_date, true, 'active', 'override', NULL::BIGINT,
              NULL::BIGINT, NULL, NULL, NULL::DATE, note
            FROM cl_ov WHERE op = 'add') x
            QUALIFY row_number() OVER (PARTITION BY successor_cik, predecessor_cik ORDER BY method = 'override' DESC) = 1''',
        # a suppressed primary edge is no primary; edges kept from the table for successors not recomputed
        '''UPDATE cl_edges_new SET is_primary = false WHERE status = 'suppressed' ''',
        f'CREATE OR REPLACE TEMP TABLE cl_edges AS SELECT * FROM cl_edges_new UNION ALL BY NAME ({keep})',
        # chains along active primary edges: every earlier CIK of a successor, with the date it stopped
        f'''CREATE OR REPLACE TEMP TABLE cl_chain AS
            WITH RECURSIVE ch(successor_cik, predecessor_cik, hops, via_cik, succession_date, path) AS (
              SELECT successor_cik, predecessor_cik, 1, successor_cik, succession_date, [successor_cik, predecessor_cik]
              FROM cl_edges WHERE status = 'active' AND is_primary
              UNION ALL
              SELECT ch.successor_cik, e.predecessor_cik, ch.hops + 1, e.successor_cik, e.succession_date,
                list_append(ch.path, e.predecessor_cik)
              FROM ch JOIN cl_edges e ON e.successor_cik = ch.predecessor_cik AND e.status = 'active' AND e.is_primary
              WHERE ch.hops < {MAX_HOPS} AND NOT list_contains(ch.path, e.predecessor_cik))
            SELECT successor_cik, predecessor_cik, hops, via_cik, succession_date FROM ch WHERE hops > 1
            QUALIFY row_number() OVER (PARTITION BY successor_cik, predecessor_cik ORDER BY hops) = 1''',
        f'''CREATE OR REPLACE TEMP TABLE {BUILD} AS
            WITH rows AS (
              SELECT successor_cik, predecessor_cik, 1 AS hops, successor_cik AS via_cik, succession_date, is_primary,
                status, method, facts_matched, facts_runner_up, successor_form, notice_form, notice_date, note
              FROM cl_edges
              UNION ALL
              SELECT c.successor_cik, c.predecessor_cik, c.hops, c.via_cik, c.succession_date, true, 'active', e.method,
                e.facts_matched, e.facts_runner_up, e.successor_form, e.notice_form, e.notice_date, e.note
              FROM cl_chain c JOIN cl_edges e ON e.successor_cik = c.via_cik AND e.predecessor_cik = c.predecessor_cik
              WHERE NOT EXISTS (SELECT 1 FROM cl_edges d WHERE d.successor_cik = c.successor_cik
                                AND d.predecessor_cik = c.predecessor_cik)),
            first_periodic AS (
              SELECT issuer_cik, min(filing_date) AS first_d FROM {s['filings']}
              WHERE form IN {sql_in(PERIODIC_FORMS)} AND issuer_cik IN (SELECT predecessor_cik FROM rows) GROUP BY 1),
            tick AS (
              SELECT issuer_cik, string_agg(DISTINCT {sym}, ',' ORDER BY {sym}) AS symbols
              FROM {s['ticker_map']} WHERE issuer_cik IN (SELECT successor_cik FROM rows) GROUP BY 1),
            nm AS (SELECT issuer_cik, name FROM {s['entities']}
                   WHERE issuer_cik IN (SELECT successor_cik FROM rows UNION SELECT predecessor_cik FROM rows)),
            wm AS (SELECT max(retrieved_at) AS r FROM {s['filings']} WHERE form IN {succ_forms} OR form IN {notice_forms})
            SELECT r.successor_cik, r.predecessor_cik, r.hops::INTEGER AS hops, r.via_cik, r.succession_date,
              fp.first_d AS valid_from, (r.succession_date - 1)::DATE AS valid_to, r.is_primary, r.status, r.method,
              t.symbols, sn.name AS successor_name, pn.name AS predecessor_name, r.facts_matched::INTEGER AS facts_matched,
              r.facts_runner_up::INTEGER AS facts_runner_up, r.successor_form, r.notice_form, r.notice_date, r.note,
              (SELECT r FROM wm) AS source_max_retrieved_at, {LOGIC_VERSION} AS logic_version, now() AS derived_at
            FROM rows r
            LEFT JOIN first_periodic fp ON fp.issuer_cik = r.predecessor_cik
            LEFT JOIN tick t ON t.issuer_cik = r.successor_cik
            LEFT JOIN nm sn ON sn.issuer_cik = r.successor_cik
            LEFT JOIN nm pn ON pn.issuer_cik = r.predecessor_cik''',
    ]


def sql_script(full: bool = True, watermark: Any = None, src: dict[str, str] | None = None):
    """The build as one SQL script ending with a SELECT of the result (read-only dry run, e.g. through the DuckDB CLI)."""
    stmts = statements(full=full, watermark=watermark, src=src)
    return ';\n'.join(stmts) + f';\nSELECT * FROM {BUILD} ORDER BY successor_cik, hops, predecessor_cik;\n'


def _needs_full(db: duckdb.DuckDBPyConnection, gold: str):
    """(reason or None, watermark): full when the table is missing, empty, holds another logic_version or has no
    watermark (gold_build.needs_full)."""
    try:
        reason, _, wm = gold_build.needs_full(db, gold, LOGIC_VERSION, 'source_max_retrieved_at')
    except duckdb.Error:
        return 'no table', None
    if reason is None and wm is None:
        reason = 'no watermark'
    return reason, wm


def build(db: Any, full: bool = False, gold: str = 'lake.cik_lineage', log: Callable[..., Any] = print, src: dict[str, str] | None = None, overrides: list[tuple[Any, ...]] | None = None):
    """Compute the table into temp.cl_build. Reads only (temp tables), so it also runs on a read-only lake.
    Returns {'mode', 'rows', 'scope'}."""
    t = time.time()
    reason, wm = ('--full', None) if full else _needs_full(db, gold)
    mode = 'full' if reason else 'incremental'
    for sql in statements(full=bool(reason), watermark=wm, gold=gold, overrides=overrides, src=src):
        db.execute(sql)
    n, scope = db.execute(f'SELECT (SELECT count(*) FROM temp.{BUILD}), (SELECT count(*) FROM temp.cl_scope)').fetchone()
    log(f'   {TABLE}: {mode}' + (f' ({reason})' if reason else f' from watermark {wm}') +
        f', {scope:,} successors checked, {n:,} rows ({time.time() - t:.0f}s)')
    return {'mode': mode, 'rows': n, 'scope': scope}


def write(lake: Any, mode: str = 'full', gold: str = 'lake.cik_lineage', log: Callable[..., Any] = print, min_share: float = MIN_SHARE_OF_PREVIOUS):
    """Replace the table with temp.cl_build in one transaction (resolve_events.rebuild). No rows while the table has
    some, or a full build under MIN_SHARE_OF_PREVIOUS of the current rows, writes nothing. Returns True when written."""
    from stock_lake.gold.resolve_events import rebuild
    n = lake.db.execute(f'SELECT count(*) FROM temp.{BUILD}').fetchone()[0]
    prev = lake.db.execute(f'SELECT count(*) FROM {gold}').fetchone()[0]
    if n == 0 and prev:
        log(f'   {TABLE}: built 0 rows; left as it was ({prev:,} rows)')
        return False
    if mode == 'full' and n < min_share * prev:
        log(f'   {TABLE}: refusing to replace {prev:,} rows with {n:,} (< {min_share:.0%}); left as it was')
        return False
    rebuild(lake, TABLE, f'SELECT {", ".join(COLUMNS)} FROM temp.{BUILD} '
                         'ORDER BY successor_cik, hops, predecessor_cik', log=log)
    return True


def run(lake: Lake, full: bool = False, log: Callable[..., Any] = print):
    """build() + write() on a writable Lake. A failure leaves the table as it was and does not raise."""
    try:
        res = build(lake.db, full=full, log=log)
        written = write(lake, mode=res['mode'], log=log)
        return {**res, 'written': written}
    except duckdb.Error as exc:  # a malformed overrides line (ValueError) stops derive, like corporate_events.csv
        log(f'   {TABLE} failed, left as it was: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}')
        return {'error': str(exc)}
