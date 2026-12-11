"""Historical ticker -> issuer CIK: resolve (symbol, as-of date, optional company name) to the SEC issuer that used
the ticker on that date, and to the lake symbol its prices are stored under when the lake has one.

Not to be confused with the lake view ticker_history (Alpaca renames, 2017 onward), which this module reads.

Strategies, each one set-based (one query over every input), in priority order:
    lake_symbol         the ticker (through ticker_history's rename chain: FB -> META) is a lake symbol whose
                        ticker_segments segment nearest the date has an issuer_cik. That CIK is today's security_master
                        CIK, so it too must pass the filing check below (reused tickers: DOW 2017 was Dow Chemical,
                        not Dow Inc; SE 2017 Spectra Energy, not Sea Ltd).
    sec_ticker_map      SEC's current ticker map (silver.issuer_ticker_map, BRK-B -> BRK.B)
    sec_entity_tickers  the tickers SEC lists per entity (silver.sec_entities.tickers)
    name                the company name, normalized (norm_name: case, punctuation, '&', Inc/Corp/Co/Ltd/Holdings/The,
                        share-class words and SEC state tags dropped), equals a current or former SEC name
                        (silver.sec_entities name / former_names), the name in use on the date: a former name until
                        its SEC 'to' date, the current name from the last rename, +- NAME_SLACK days (Kraft Foods Group
                        in 2015 is not Mondelez, whose former name KRAFT FOODS INC ended 2012-09-28)
    name_prefix         the normalized name is the start of an SEC name, whole words (Wikipedia shortens: 'Mead
                        Johnson' = MEAD JOHNSON NUTRITION CO, 'Heinz' = HEINZ H J CO); confidence never above medium.
                        Not for a name that normalizing cut to one word ('Crown Holdings' -> CROWN: any Crown company)
Filing check: a candidate CIK counts only if it filed a periodic report (10-K/10-Q/20-F/40-F, amendments too) from
ACTIVE_BEFORE days before to ACTIVE_AFTER days after the date (today when the date is NULL): a ticker or name another
issuer uses now, or used long before, is not the one on that date.
cik_lineage: a ticker candidate whose CIK replaced an earlier one (cik_lineage primary edge, the date inside the
predecessor's valid_from..valid_to) resolves to that predecessor, the issuer on that date; method 'cik_lineage' and
via_cik = the later CIK (the one security_master shows today).
A strategy answers only when exactly one CIK passes; two or more = ambiguous, never guessed (note names the count).
The first strategy that answers wins, with one exception: a ticker answer outside its lake segment whose CIK had no
name starting with the given name's first word on that date yields to a unique name answer (the ticker belonged to
another company then: SUN 2012 is Sunoco Inc, not Sunoco LP, then Susser Petroleum; CB 2010 is Chubb Corp, not ACE).
confidence: 'high' when two strategies agree or lake_symbol is inside its
segment (+-SEGMENT_SLACK days), else 'medium'. Any other ticker answer that a unique name answer contradicts is kept
and flagged in note (the name is often the subsidiary or the operating partnership: PCG / Pacific Gas & Electric).

chain_symbol: the end of the ticker's Alpaca rename chain (ticker_history view; the ticker itself when none),
whether or not the lake has it. prices_symbol: the rename chain's symbol when it is a lake security (security_master); else the one lake symbol
whose ticker_segments carry the resolved CIK (or via_cik), only when the date is before that symbol's first bar
(Ambac ABK 2008 -> OSG; but not Tyco TYC 2016-09 -> JCI: JCI's 2016 bars are Johnson Controls Inc's); else NULL.
prices_via says which ('symbol' / 'cik').

Pre-EDGAR dates (before about 1996) have no filings, so nothing passes the filing check: unresolved, by design.

    import ticker_history
    rows = ticker_history.resolve(db, [('FB', '2013-12-23', 'Facebook'), ('YHOO', '2017-06-19', 'Yahoo!')])

db is any connection with the lake attached as `lake` (Lake(read_only=True).db works). Reads silver and gold views
only. Writes only temp tables (th_*) on the connection.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

import pyarrow as pa

from stock_lake.core.sqlparts import PERIODIC_FORMS_WITH_AMENDMENTS, sec_ticker, sql_in

if TYPE_CHECKING:
    import duckdb

SEGMENT_SLACK = 10   # days around a ticker_segments segment still counted as inside it
ACTIVE_BEFORE, ACTIVE_AFTER = 400, 120  # a CIK is the issuer on a date only if it filed a periodic report from
# ACTIVE_BEFORE days before to ACTIVE_AFTER days after it: a removed issuer's last 10-Q precedes the date, an added
# spin-off's first follows within a quarter, and a later user of a reused ticker files only after that
MIN_NAME_LEN = 3     # normalized names shorter than this never match
NAME_SLACK = 30      # days a name still matches past its SEC rename (Yahoo: YAHOO INC until 2017-06-15, removed 06-19)
OUT_COLUMNS = ('qid', 'symbol', 'day', 'name', 'cik', 'via_cik', 'method', 'confidence', 'matched_name',
               'chain_symbol', 'prices_symbol', 'prices_via', 'note')
METHODS = ('lake_symbol', 'sec_ticker_map', 'sec_entity_tickers', 'cik_lineage', 'name', 'name_prefix')

# Company name -> match key. The same text as scripts/derive.py's NORM_NAME_MACRO (issuer_links); both create the
# same temp macro, so either may run first on a connection. TODO(parent): move it to sqlparts.py and import it.
NORM_NAME_MACRO = r'''
CREATE OR REPLACE TEMP MACRO norm_name(s) AS nullif(trim(regexp_replace(regexp_replace(regexp_replace(regexp_replace(regexp_replace(
  regexp_replace(upper(s), '\s*[/\\][A-Z .-]{1,12}[/\\]?\s*$', ''),
  '\b(EACH REPRESENTING|PAR VALUE|REPRESENTING)\b.*$', ''),
  '&', ' AND ', 'g'),
  '[^A-Z0-9]+', ' ', 'g'),
  '\b(CLASS [A-Z]|SERIES [A-Z]|COMMON STOCK|CAPITAL STOCK|COMMON SHARES|ORDINARY SHARES|SUBORDINATE VOTING SHARES|'
  || 'AMERICAN DEPOSITARY SHARES|AMERICAN DEPOSITARY RECEIPTS|AMERICAN DEPOSITARY|DEPOSITARY SHARES|SPONSORED|ADSS|ADS|ADRS|ADR|'
  || 'SHARES OF BENEFICIAL INTEREST|BENEFICIAL INTEREST|INCORPORATED|INC|CORPORATION|CORP|COMPANY|COS|CO|LIMITED|LTD|PLC|'
  || 'HOLDINGS|HOLDING|THE|LLC|L P|LP|N V|NV|S A|SA|AG|SE|STOCK|SHARES)\b', ' ', 'g'),
  ' +', ' ', 'g')), '')'''

# Each statement reads temp.th_in (qid, symbol, day, name) and the lake; the last one leaves temp.th_out.
STEPS = [
    # The rename chain's symbol (ticker_history spans within SEGMENT_SLACK of the day; NULL day = the open span).
    f'''CREATE OR REPLACE TEMP TABLE th_chain AS
    SELECT q.qid, coalesce(arg_min(h.current_symbol,
             CASE WHEN q.day IS NULL THEN 0
                  ELSE greatest(coalesce(h.valid_from, DATE '1900-01-01') - q.day,
                                q.day - coalesce(h.valid_to, DATE '9999-12-31'), 0) END), any_value(q.symbol)) AS psym
    FROM temp.th_in q LEFT JOIN lake.ticker_history h ON h.symbol = q.symbol
      AND (q.day IS NULL AND h.valid_to IS NULL
           OR q.day IS NOT NULL AND (h.valid_from IS NULL OR h.valid_from <= q.day + {SEGMENT_SLACK})
                                AND (h.valid_to IS NULL OR h.valid_to >= q.day - {SEGMENT_SLACK}))
    GROUP BY q.qid''',
    # Every SEC name with the dates it was in use: the current name from the last rename on, a former name up to its
    # 'to' date (callers allow +- NAME_SLACK); norm = norm_name().
    '''CREATE OR REPLACE TEMP TABLE th_names AS
    WITH former AS (
      SELECT issuer_cik, f.name AS sec_name, try_cast(f."to" AS DATE) AS valid_to
      FROM (SELECT issuer_cik, unnest(from_json(former_names, '[{"name": "VARCHAR", "to": "VARCHAR"}]')) AS f
            FROM lake.silver.sec_entities WHERE former_names IS NOT NULL)),
    names AS (
      SELECT e.issuer_cik, e.name AS sec_name, f.renamed AS valid_from, NULL::DATE AS valid_to
      FROM lake.silver.sec_entities e
      LEFT JOIN (SELECT issuer_cik, max(valid_to) AS renamed FROM former GROUP BY 1) f USING (issuer_cik)
      WHERE e.name IS NOT NULL
      UNION ALL
      SELECT issuer_cik, sec_name, NULL, valid_to FROM former)
    SELECT issuer_cik, sec_name, norm_name(sec_name) AS norm, valid_from, valid_to FROM names''',
    # Raw candidates of every strategy: (qid, cik, method, prio, matched_name, dist); dist 0 = inside the segment.
    f'''CREATE OR REPLACE TEMP TABLE th_raw AS
    WITH seg AS (  -- 1. lake symbol: the nearest segment of the chain's symbol
      SELECT c.qid, arg_min(g.issuer_cik, greatest(g.valid_from - coalesce(q.day, current_date),
                                                   coalesce(q.day, current_date) - g.valid_to, 0)) AS cik,
             min(greatest(g.valid_from - coalesce(q.day, current_date), coalesce(q.day, current_date) - g.valid_to, 0)) AS dist
      FROM temp.th_chain c JOIN temp.th_in q USING (qid)
      JOIN lake.ticker_segments g ON g.symbol = c.psym AND g.issuer_cik IS NOT NULL
      WHERE q.day IS NOT NULL OR g.is_latest
      GROUP BY c.qid),
    qn AS (SELECT qid, coalesce(day, current_date) AS d, norm_name(name) AS norm,  -- cut_to_one: normalizing left one word of several
             len(string_split(norm_name(name), ' ')) = 1
               AND len(string_split(trim(regexp_replace(upper(name), '[^A-Z0-9]+', ' ', 'g')), ' ')) > 1 AS cut_to_one
           FROM temp.th_in WHERE length(norm_name(name)) >= {MIN_NAME_LEN})
    SELECT qid, cik, 'lake_symbol' AS method, 1 AS prio, NULL AS matched_name,
           CASE WHEN dist <= {SEGMENT_SLACK} THEN 0 ELSE dist END AS dist FROM seg
    UNION ALL
    SELECT DISTINCT q.qid, m.issuer_cik, 'sec_ticker_map', 2, m.company_name, NULL
    FROM temp.th_in q JOIN lake.silver.issuer_ticker_map m ON {sec_ticker('m.ticker')} = q.symbol
    UNION ALL
    SELECT DISTINCT q.qid, e.issuer_cik, 'sec_entity_tickers', 3, e.name, NULL
    FROM temp.th_in q JOIN (SELECT issuer_cik, name, {sec_ticker('trim(t)')} AS symbol
                            FROM (SELECT issuer_cik, name, unnest(string_split(tickers, ',')) AS t
                                  FROM lake.silver.sec_entities WHERE tickers IS NOT NULL)
                            WHERE trim(t) <> '') e ON e.symbol = q.symbol
    UNION ALL
    SELECT qn.qid, n.issuer_cik, 'name', 5, min(n.sec_name), NULL
    FROM qn JOIN temp.th_names n ON n.norm = qn.norm
      AND (n.valid_from IS NULL OR qn.d >= n.valid_from - {NAME_SLACK}) AND (n.valid_to IS NULL OR qn.d <= n.valid_to + {NAME_SLACK})
    GROUP BY qn.qid, n.issuer_cik
    UNION ALL
    SELECT qn.qid, n.issuer_cik, 'name_prefix', 6, min(n.sec_name), NULL
    FROM qn JOIN temp.th_names n ON split_part(n.norm, ' ', 1) = split_part(qn.norm, ' ', 1) AND starts_with(n.norm, qn.norm || ' ')
      AND (n.valid_from IS NULL OR qn.d >= n.valid_from - {NAME_SLACK}) AND (n.valid_to IS NULL OR qn.d <= n.valid_to + {NAME_SLACK})
    WHERE NOT qn.cut_to_one
    GROUP BY qn.qid, n.issuer_cik''',
    # cik_lineage: a ticker candidate whose CIK replaced the one that used the ticker on that day -> the predecessor.
    '''CREATE OR REPLACE TEMP TABLE th_lin AS
    SELECT r.qid, r.method, r.cik AS via_cik, arg_min(l.predecessor_cik, l.hops) AS cik
    FROM temp.th_raw r JOIN temp.th_in q USING (qid)
    JOIN lake.cik_lineage l ON l.successor_cik = r.cik AND l.is_primary AND l.status <> 'suppressed'
      AND q.day BETWEEN l.valid_from AND l.valid_to
    WHERE r.prio < 5
    GROUP BY r.qid, r.method, r.cik''',
    # Apply lineage, then the filing check (only on the CIKs that need it).
    f'''CREATE OR REPLACE TEMP TABLE th_cand AS
    WITH c AS (
      SELECT r.qid, coalesce(l.cik, r.cik) AS cik, CASE WHEN l.cik IS NOT NULL THEN r.cik END AS via_cik,
             r.method, r.prio, r.matched_name, CASE WHEN l.cik IS NOT NULL THEN NULL ELSE r.dist END AS dist
      FROM temp.th_raw r LEFT JOIN temp.th_lin l ON l.qid = r.qid AND l.method = r.method AND l.via_cik = r.cik),
    per AS (
      SELECT DISTINCT issuer_cik, filing_date FROM lake.silver.sec_filings
      WHERE form IN {sql_in(PERIODIC_FORMS_WITH_AMENDMENTS)} AND issuer_cik IN (SELECT cik FROM c))
    SELECT c.*, CASE WHEN c.dist = 0 THEN 'segment' END AS how FROM c JOIN temp.th_in q USING (qid)
    WHERE EXISTS (
      SELECT 1 FROM per p WHERE p.issuer_cik = c.cik
        AND p.filing_date BETWEEN coalesce(q.day, current_date) - {ACTIVE_BEFORE}
                              AND coalesce(q.day, current_date) + {ACTIVE_AFTER})''',
    # One answer per strategy (exactly one CIK), then the first strategy that answers.
    f'''CREATE OR REPLACE TEMP TABLE th_out AS
    WITH per_method AS (
      SELECT qid, prio, method, count(DISTINCT cik) AS n, min(cik) AS cik, any_value(via_cik) AS via_cik,
             min(matched_name) AS matched_name, bool_or(how = 'segment') AS in_segment, bool_or(via_cik IS NOT NULL) AS lin
      FROM temp.th_cand GROUP BY qid, prio, method),
    ok AS (SELECT * FROM per_method WHERE n = 1),
    best0 AS (SELECT * FROM ok QUALIFY row_number() OVER (PARTITION BY qid ORDER BY prio) = 1),
    swap AS (  -- a ticker answer outside its lake segment whose CIK had no name like the given one on that date,
               -- while the name names one other filer: the ticker was someone else's then (SUN 2012: Sunoco, not Sunoco LP)
      SELECT b.qid, b.cik AS ticker_cik, b.method AS ticker_method FROM best0 b
      JOIN ok nm ON nm.qid = b.qid AND nm.method = 'name' JOIN temp.th_in q ON q.qid = b.qid
      WHERE b.prio < 5 AND NOT coalesce(b.in_segment, false) AND nm.cik NOT IN (b.cik, coalesce(b.via_cik, ''))
        AND NOT EXISTS (SELECT 1 FROM temp.th_names n WHERE n.issuer_cik = b.cik
                          AND split_part(n.norm, ' ', 1) = split_part(norm_name(q.name), ' ', 1)
                          AND (n.valid_from IS NULL OR coalesce(q.day, current_date) >= n.valid_from - {NAME_SLACK})
                          AND (n.valid_to IS NULL OR coalesce(q.day, current_date) <= n.valid_to + {NAME_SLACK}))),
    best AS (SELECT * FROM best0 WHERE qid NOT IN (SELECT qid FROM swap)
             UNION ALL SELECT ok.* FROM ok JOIN swap USING (qid) WHERE ok.method = 'name'),
    agree AS (SELECT b.qid, count(*) AS k FROM best b JOIN ok o ON o.qid = b.qid AND o.cik = b.cik GROUP BY 1),
    namecik AS (SELECT qid, cik FROM ok WHERE method = 'name'),
    amb AS (SELECT qid, string_agg(method || ' ' || n || ' CIKs', ', ' ORDER BY prio) AS txt
            FROM per_method WHERE n > 1 GROUP BY qid),
    res AS (
      SELECT q.qid, q.symbol, q.day, q.name, b.cik, b.via_cik,
        CASE WHEN b.lin THEN 'cik_lineage' ELSE b.method END AS method,
        CASE WHEN b.cik IS NULL THEN NULL WHEN b.method <> 'name_prefix' AND (b.in_segment OR a.k > 1) THEN 'high'
             ELSE 'medium' END AS confidence,
        b.matched_name, c.psym,
        concat_ws('; ',
          CASE WHEN b.cik IS NULL AND amb.txt IS NOT NULL THEN 'ambiguous: ' || amb.txt END,
          CASE WHEN b.method NOT IN ('name', 'name_prefix') AND nc.cik IS NOT NULL AND nc.cik NOT IN (b.cik, coalesce(b.via_cik, ''))
               THEN 'name matches another CIK ' || nc.cik END,
          CASE WHEN sw.qid IS NOT NULL THEN sw.ticker_method || ' gave CIK ' || sw.ticker_cik
               || ', a company of another name then' END) AS note
      FROM temp.th_in q JOIN temp.th_chain c USING (qid)
      LEFT JOIN best b USING (qid) LEFT JOIN agree a USING (qid) LEFT JOIN namecik nc USING (qid) LEFT JOIN amb USING (qid)
      LEFT JOIN swap sw USING (qid)),
    sym AS (SELECT DISTINCT symbol FROM lake.security_master),
    bycik AS (  -- the one lake symbol whose price segments carry the CIK, its bars all after the day
      SELECT o.qid, o.symbol FROM (
        SELECT r.qid, any_value(r.day) AS day, min(g.symbol) AS symbol FROM res r
        JOIN lake.ticker_segments g ON g.issuer_cik IN (r.cik, r.via_cik)
        GROUP BY r.qid HAVING count(DISTINCT g.symbol) = 1) o
      JOIN (SELECT symbol, min(valid_from) AS first_bar FROM lake.ticker_segments GROUP BY 1) f USING (symbol)
      WHERE o.day < f.first_bar - {SEGMENT_SLACK})
    SELECT r.qid, r.symbol, r.day, r.name, r.cik, r.via_cik, r.method, r.confidence, r.matched_name,
      r.psym AS chain_symbol,
      CASE WHEN s.symbol IS NOT NULL THEN r.psym ELSE bc.symbol END AS prices_symbol,
      CASE WHEN s.symbol IS NOT NULL THEN 'symbol' WHEN bc.symbol IS NOT NULL THEN 'cik' END AS prices_via,
      nullif(r.note, '') AS note
    FROM res r LEFT JOIN sym s ON s.symbol = r.psym LEFT JOIN bycik bc USING (qid)
    ORDER BY r.qid''',
]


def run(db: duckdb.DuckDBPyConnection):
    """Resolve every row of temp.th_in (qid INTEGER, symbol VARCHAR, day DATE, name VARCHAR) into temp.th_out
    (OUT_COLUMNS). For SQL consumers that build th_in themselves."""
    db.execute(NORM_NAME_MACRO)
    for sql in STEPS:
        db.execute(sql)


def resolve(db: duckdb.DuckDBPyConnection, rows: Iterable[tuple[Any, ...]]):
    """rows: (symbol, day, name) tuples (day: date / ISO string / None = today; name may be None). Returns one dict
    per row, in order, with OUT_COLUMNS (qid = the row's index)."""
    rows = list(rows)
    t = pa.table({'qid': pa.array(range(len(rows)), pa.int32()),
                  'symbol': pa.array([r[0] for r in rows], pa.string()),
                  'day': pa.array([None if r[1] is None else str(r[1]) for r in rows], pa.string()),
                  'name': pa.array([r[2] if len(r) > 2 else None for r in rows], pa.string())})
    db.register('th_in_arrow', t)
    try:
        db.execute('CREATE OR REPLACE TEMP TABLE th_in AS SELECT qid, symbol, day::DATE AS day, name FROM th_in_arrow')
    finally:
        db.unregister('th_in_arrow')
    run(db)
    out = db.execute(f"SELECT {', '.join(OUT_COLUMNS)} FROM temp.th_out ORDER BY qid").fetchall()
    return [dict(zip(OUT_COLUMNS, r)) for r in out]
