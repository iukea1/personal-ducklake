"""Gold option_split_successors: every option contract listed before a split, mapped to the contract it became.

OCC adjusts listed options on a split (or stock dividend, reverse split) in one of two ways, and the bars show which:
    relisted       whole-number forward split (2:1, 10:1): contracts x ratio, strike / ratio, deliverable stays 100
                   shares, SAME root. The old OCC symbol stops on the last session before ex_date and the successor
                   symbol (strike / ratio) trades from ex_date. NVDA 2024-06-10: NVDA240719P01000000 -> NVDA240719P00100000.
    adjusted_root  any other ratio (3:2, 1:10, a 5% stock dividend), and whole splits of some ADRs (HDB, WIMI): same
                   number of contracts, a new root (root + digit, APG1), deliverable 100 x ratio shares. Strike rule,
                   chosen per split as the one matching the most old contracts: 'div' (strike / ratio, premium
                   multiplier 100 x ratio, aggregate strike unchanged: APG1 3:2, CBSH1 5% stock dividend) or 'same'
                   (strike and multiplier 100 kept: reverse splits, share exchanges such as CLBK's 2.2).
                   With several new adjusted roots (ITUB2, ITUB3) the root matching the most old contracts wins.
    unadjusted     ratio within 1/1.2 .. 1.2, no adjusted root appeared for the split and the old symbol kept trading
                   after ex_date: OCC left the contracts alone (SCCO's and PHG's small elective stock dividends).
    none           nothing matching traded in the window. For whole forward splits new_contract still holds the symbol
                   the OCC rule gives (it may trade later); otherwise NULL.

Scope: applied splits in split_history (ratio <> 1) with ex_date after the first option session (2024-02-01), for the
standard root (ticker without the dot: BRK.B -> BRKB). Old contracts are those of the standard root with a bar in
the WINDOW_DAYS calendar days before ex_date and expiring on or after it; successors must trade within WINDOW_DAYS
from ex_date. Old contracts of an earlier adjusted root are not mapped.

Reads: one query per split over lake.silver.option_bars restricted to the contract range [ROOT0, ROOT:) (standard and
adjusted roots, nothing else: OCC symbols are root + yymmdd) and the +-WINDOW_DAYS dates, so DuckLake reads only
that root's files (~0.03 s a split). Splits whose root has no option bars at all are skipped up front.

scripts/derive.py calls build() then write() after split_history; scripts/derive.py --only option_split_successors
runs this step alone. write() replaces the table in one transaction, and refuses (table left as it was) when the
build has under MIN_SHARE_OF_PREVIOUS of the current rows.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import time

from stock_lake.gold.resolve_events import rebuild

if TYPE_CHECKING:
    import duckdb

TABLE = 'option_split_successors'
BUILD = 'oss_build'
OPTIONS_START = '2024-02-01'  # first option_bars session
WINDOW_DAYS = 45
STRIKE_TOL = 0.0051  # OCC rounds adjusted strikes to the cent (50 / 1.5 -> 33.33); nearest strike within this wins
MIN_SHARE_OF_PREVIOUS = 0.9
# 'unadjusted' only for ratios this close to 1 (small stock dividends). After a reverse split the standard root lists
# NEW contracts that can reuse old symbols (EMKR 1:10, 2024-04-02: EMKR240517C00002500 went 0.03 -> 0.28 when OCC's
# EMKR1 never traded), so an old symbol trading on proves nothing there.
UNADJUSTED_MAX = 1.2

SPLITS_SQL = f"""
CREATE OR REPLACE TEMP TABLE oss_splits AS
WITH roots AS (  -- a prefilter only (bars are read from silver below); DISTINCT over the bronze column takes ~0.2 s
  SELECT DISTINCT regexp_replace(underlying, '[0-9]+$', '') AS root FROM lake.main.option_bars)
SELECT row_number() OVER (ORDER BY s.symbol, s.ex_date)::INTEGER AS split_id, s.symbol, replace(s.symbol, '.', '') AS root,
  s.ex_date, s.ratio, s.source AS split_source,
  s.ratio >= 2 AND abs(s.ratio - round(s.ratio)) < 1e-9 AS whole
FROM lake.split_history s
WHERE s.ex_date > DATE '{OPTIONS_START}' AND s.ratio > 0 AND abs(s.ratio - 1) > 1e-9
  AND replace(s.symbol, '.', '') IN (SELECT root FROM roots)"""

BARS_DDL = ('split_id INTEGER, contract VARCHAR, underlying VARCHAR, expiration DATE, kind VARCHAR, strike DOUBLE, '
            'trade_date DATE')

# One split's bars: its root's contract range, the window, contracts expiring on or after ex_date.
BARS_SQL = """
INSERT INTO temp.oss_bars
SELECT ? AS split_id, contract, underlying, expiration, kind, strike, trade_date
FROM lake.silver.option_bars
WHERE contract >= ? AND contract < ? AND trade_date BETWEEN ?::DATE - {w} AND ?::DATE + {w} AND expiration >= ?::DATE
  AND (underlying = ? OR regexp_full_match(underlying, ? || '[0-9]+'))"""

MATCH_SQL = f"""
CREATE OR REPLACE TEMP TABLE {BUILD} AS
WITH sp AS (SELECT * FROM temp.oss_splits),
c AS (  -- one row per contract and split window
  SELECT b.split_id, b.contract, any_value(b.underlying) AS underlying, any_value(b.underlying = sp.root) AS is_std,
    any_value(b.expiration) AS expiration, any_value(b.kind) AS kind, any_value(b.strike) AS strike,
    max(b.trade_date) FILTER (WHERE b.trade_date < sp.ex_date) AS last_before,
    min(b.trade_date) FILTER (WHERE b.trade_date >= sp.ex_date) AS first_after
  FROM temp.oss_bars b JOIN sp USING (split_id) GROUP BY 1, 2),
old AS (
  SELECT c.split_id, c.contract AS old_contract, c.expiration, c.kind, c.strike AS old_strike,
    c.last_before AS old_last_session, c.first_after AS old_first_after,
    CASE WHEN sp.ratio > 1 THEN c.strike / sp.ratio ELSE c.strike END AS target
  FROM c JOIN sp USING (split_id) WHERE c.is_std AND c.last_before IS NOT NULL),
rel AS (  -- whole forward splits: same root, strike / ratio, trading from ex_date
  SELECT o.split_id, o.old_contract, n.contract, n.underlying, n.strike, n.first_after
  FROM old o JOIN sp USING (split_id)
  JOIN c n ON n.split_id = o.split_id AND n.is_std AND n.expiration = o.expiration AND n.kind = o.kind
    AND n.first_after IS NOT NULL AND abs(n.strike - o.target) <= {STRIKE_TOL}
  WHERE sp.whole
  QUALIFY row_number() OVER (PARTITION BY o.split_id, o.old_contract ORDER BY abs(n.strike - o.target), n.contract) = 1),
newadj AS (  -- adjusted-root contracts that first trade on or after ex_date (none before it in the window)
  SELECT * FROM c WHERE NOT is_std AND last_before IS NULL AND first_after IS NOT NULL),
adjc AS (  -- strike rule 'div' (strike / ratio, ratios above 1: APG1, CBSH1) or 'same' (strike kept: reverse splits,
           -- and share exchanges such as CLBK's 2.2 second-step conversion)
  SELECT o.split_id, o.old_contract, n.contract, n.underlying, n.strike, n.first_after, r.rule,
    abs(n.strike - CASE r.rule WHEN 'div' THEN o.old_strike / sp.ratio ELSE o.old_strike END) AS err
  FROM old o JOIN sp USING (split_id)
  CROSS JOIN (VALUES ('div'), ('same')) r(rule)
  JOIN newadj n ON n.split_id = o.split_id AND n.expiration = o.expiration AND n.kind = o.kind
  WHERE (r.rule = 'same' OR sp.ratio > 1)
    AND abs(n.strike - CASE r.rule WHEN 'div' THEN o.old_strike / sp.ratio ELSE o.old_strike END) <= {STRIKE_TOL}
  QUALIFY row_number() OVER (PARTITION BY o.split_id, o.old_contract, n.underlying, r.rule ORDER BY err, n.contract) = 1),
aroot AS (  -- the adjusted root and strike rule this split created: the pair that matches the most old contracts
  SELECT split_id, underlying AS new_root, rule FROM adjc GROUP BY 1, 2, 3
  QUALIFY row_number() OVER (PARTITION BY split_id ORDER BY count(*) DESC, rule, underlying) = 1),
adj AS (SELECT a.* FROM adjc a JOIN aroot r ON r.split_id = a.split_id AND r.new_root = a.underlying AND r.rule = a.rule),
m AS (
  SELECT o.*, sp.symbol, sp.root, sp.ex_date, sp.ratio, sp.split_source, sp.whole,
    coalesce(rel.contract, adj.contract) AS new_contract, coalesce(rel.underlying, adj.underlying) AS new_root,
    coalesce(rel.strike, adj.strike) AS new_strike, coalesce(rel.first_after, adj.first_after) AS new_first_session,
    adj.rule AS adj_rule,
    CASE WHEN rel.contract IS NOT NULL THEN 'relisted'
         WHEN adj.contract IS NOT NULL THEN 'adjusted_root'
         WHEN sp.ratio BETWEEN 1 / {UNADJUSTED_MAX} AND {UNADJUSTED_MAX} AND o.old_first_after IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM newadj n WHERE n.split_id = o.split_id) THEN 'unadjusted'
         ELSE 'none' END AS method
  FROM old o JOIN sp USING (split_id)
  LEFT JOIN rel ON rel.split_id = o.split_id AND rel.old_contract = o.old_contract
  LEFT JOIN adj ON adj.split_id = o.split_id AND adj.old_contract = o.old_contract),
x AS (  -- OCC strike for an unmatched whole split: exact to 1/1000 when it is, else rounded to the cent
  SELECT *, CASE WHEN abs(target * 1000 - round(target * 1000)) < 1e-6 THEN round(target * 1000)
                 ELSE round(target * 100) * 10 END::BIGINT AS occ_strike
  FROM m)
SELECT symbol AS ticker, root, ex_date, ratio, split_source, old_contract, expiration, kind, old_strike,
  old_last_session, method,
  CASE method WHEN 'unadjusted' THEN old_contract
              WHEN 'none' THEN CASE WHEN whole THEN root || strftime(expiration, '%y%m%d') || kind
                                                 || lpad(occ_strike::VARCHAR, 8, '0') END
              ELSE new_contract END AS new_contract,
  CASE method WHEN 'unadjusted' THEN root WHEN 'none' THEN CASE WHEN whole THEN root END ELSE new_root END AS new_root,
  CASE method WHEN 'unadjusted' THEN old_strike WHEN 'none' THEN CASE WHEN whole THEN occ_strike / 1000.0 END
              ELSE new_strike END AS new_strike,
  CASE WHEN method = 'relisted' OR (method = 'none' AND whole) THEN ratio
       WHEN method IN ('adjusted_root', 'unadjusted') THEN 1 END::DOUBLE AS qty_multiplier,
  CASE WHEN method = 'relisted' OR (method = 'none' AND whole) OR method = 'unadjusted' THEN 100
       WHEN method = 'adjusted_root' THEN 100 * ratio END::DOUBLE AS deliverable_shares,
  CASE WHEN method = 'relisted' OR (method = 'none' AND whole) OR method = 'unadjusted' THEN 100
       WHEN method = 'adjusted_root' THEN CASE adj_rule WHEN 'div' THEN 100 * ratio ELSE 100 END
       END::DOUBLE AS contract_multiplier,
  CASE method WHEN 'unadjusted' THEN old_first_after ELSE new_first_session END AS new_first_session,
  now() AS derived_at
FROM x"""


def build(db: Any, log: Callable[..., Any] = print):
    """Compute the table into temp.oss_build; returns its row count. Reads only (temp tables), so it also runs on a
    read-only lake."""
    t = time.time()
    db.execute(SPLITS_SQL)
    splits = db.execute('SELECT split_id, root, ex_date FROM temp.oss_splits ORDER BY root, ex_date').fetchall()
    db.execute(f'CREATE OR REPLACE TEMP TABLE oss_bars ({BARS_DDL})')
    sql = BARS_SQL.format(w=WINDOW_DAYS)
    for split_id, root, ex in splits:
        db.execute(sql, [split_id, root + '0', root + ':', ex, ex, ex, root, root])
    nbars = db.execute('SELECT count(*) FROM temp.oss_bars').fetchone()[0]
    db.execute(MATCH_SQL)
    n = db.execute(f'SELECT count(*) FROM temp.{BUILD}').fetchone()[0]
    log(f'   {TABLE}: {len(splits)} splits with option roots, {nbars:,} bars read, {n:,} rows '
        f'({time.time() - t:.0f}s)')
    return n


def write(lake: Any, log: Callable[..., Any] = print):
    """Replace lake.option_split_successors with temp.oss_build (one transaction). Refuses, leaving the table as it
    was, when the build has under MIN_SHARE_OF_PREVIOUS of the current rows. Returns True when written."""
    n = lake.db.execute(f'SELECT count(*) FROM temp.{BUILD}').fetchone()[0]
    prev = lake.db.execute(f'SELECT count(*) FROM lake.{TABLE}').fetchone()[0]
    if n == 0:
        log(f'   {TABLE}: built 0 rows; left as it was ({prev:,} rows)')
        return False
    if n < MIN_SHARE_OF_PREVIOUS * prev:
        log(f'   {TABLE}: refusing to replace {prev:,} rows with {n:,} (< {MIN_SHARE_OF_PREVIOUS:.0%}); left as it was')
        return False
    from stock_lake.core.lake import column_types
    cols = ', '.join(c for c, _ in column_types(TABLE))
    rebuild(lake, TABLE, f'SELECT {cols} FROM temp.{BUILD} ORDER BY ticker, ex_date, old_contract', log=log)
    return True
