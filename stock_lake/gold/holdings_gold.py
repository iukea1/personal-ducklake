"""Gold holdings_option_candidates: covered-call and short-put candidates on the holdings in overrides/holdings.csv,
as of the newest session option_greeks_daily holds for them. scripts/build_gold.py --tables holdings_option_candidates
runs it (morning, after option_greeks_daily).

Per holding: spot, iv30 / IV rank (iv_rank_daily), 20-session realized vol (prices_adjusted), the next earnings
(earnings_latest); per kind (C = covered call, P = short put) and target DTE (30, 45): the expiration nearest the
target among those with at least MIN_CHAIN priced contracts of that kind; per target |delta| (0.15, 0.20, 0.30): the
contract nearest it on that expiry, with premium (bar close), premium/day, annualized yield, its session volume
(silver.option_bars) and latest open interest on or before the session (silver.option_contract_observations).

Full replace every run (a few dozen rows): the table is a snapshot of today's CSV, so its row count follows the CSV
and the size guard only refuses an empty result for a non-empty CSV, or a snapshot older than the stored one. A
missing CSV changes nothing; a CSV with no holdings empties the table. LOGIC_VERSION is stored per row (bump it when
the SQL changes; every run is a full rebuild anyway).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import csv
import time
from pathlib import Path

from stock_lake.core import gold_build

if TYPE_CHECKING:
    import duckdb

TABLE = 'holdings_option_candidates'
LOGIC_VERSION = {TABLE: 1}
ROOT = Path(__file__).resolve().parents[2]
HOLDINGS_CSV = ROOT / 'overrides' / 'holdings.csv'
TARGET_DTES = (30, 45)
TARGET_DELTAS = (0.15, 0.20, 0.30)
MIN_CHAIN = 5          # priced contracts of the kind an expiration needs to be picked
RV_SESSIONS = 20
OI_LOOKBACK_DAYS = 10  # open interest observations searched back from the session

SOURCES = {
    'greeks': 'lake.option_greeks_daily',
    'iv_rank': 'lake.iv_rank_daily',
    'prices': 'lake.prices_adjusted',
    'earnings': 'lake.earnings_latest',
    'bars': 'lake.silver.option_bars',
    'oi': 'lake.silver.option_contract_observations',
}


def read_holdings(path: str | Path | None = None):
    """CSV (symbol,shares; # comments; default HOLDINGS_CSV) -> [(SYMBOL, shares)], last line wins per symbol; None if
    the file is missing."""
    path = Path(path or HOLDINGS_CSV)
    if not path.exists():
        return None
    with open(path, newline='') as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith('#')]
    out = {}
    for i, rec in enumerate(csv.DictReader(lines), start=2):
        rec = {k.strip(): (v or '').strip() for k, v in rec.items() if k}
        sym = rec.get('symbol', '').upper()
        if not sym:
            raise ValueError(f'{path}: missing symbol on data line {i}: {rec}')
        try:
            shares = float(rec.get('shares') or 0)
        except ValueError:
            raise ValueError(f'{path}: bad shares on data line {i}: {rec}') from None
        out[sym] = shares
    return list(out.items())


def _in(values: Iterable[Any]):
    return '(' + ', '.join(str(v) for v in values) + ')'


# Inputs: temp.hoc_holdings (symbol, shares) and the session {asof}. Picks first (temp.hoc_pick), then the liquidity
# lookups touch only the picked contracts.
PICK_SQL = """
WITH chain AS (
  SELECT g.ticker, g.contract, g.expiration, g.strike, g.kind, g.close, g.spot, g.dte, g.iv, g.delta, g.theta
  FROM {greeks} g SEMI JOIN temp.hoc_holdings h ON h.symbol = g.ticker
  WHERE g.trade_date = DATE '{asof}' AND g.delta IS NOT NULL AND g.close > 0 AND g.dte > 0 AND g.spot > 0
    AND NOT regexp_matches(g.root, '[0-9]$')),
exps AS (
  SELECT ticker, kind, expiration, any_value(dte) AS dte FROM chain GROUP BY ALL HAVING count(*) >= {min_chain}),
pe AS (
  SELECT e.ticker, e.kind, e.expiration, t.target_dte FROM exps e, (SELECT unnest({dtes}) AS target_dte) t
  QUALIFY row_number() OVER (PARTITION BY e.ticker, e.kind, t.target_dte ORDER BY abs(e.dte - t.target_dte), e.dte) = 1)
SELECT pe.target_dte, d.target_delta, c.*
FROM pe JOIN chain c USING (ticker, kind, expiration), (SELECT unnest({deltas}) AS target_delta) d
QUALIFY row_number() OVER (PARTITION BY c.ticker, c.kind, pe.target_dte, d.target_delta
                           ORDER BY abs(abs(c.delta) - d.target_delta), c.contract) = 1"""

SELECT_SQL = """
WITH vol AS (
  SELECT b.contract, sum(b.volume)::BIGINT AS volume FROM {bars} b
  WHERE b.trade_date = DATE '{asof}' AND b.contract IN (SELECT contract FROM temp.hoc_pick) GROUP BY 1),
oi AS (
  SELECT o.contract, o.open_interest, o.open_interest_date FROM {oi} o SEMI JOIN temp.hoc_pick p ON p.contract = o.contract
  WHERE o.observed_at >= DATE '{asof}' - INTERVAL {oi_days} DAY AND o.open_interest_date <= DATE '{asof}'
    AND o.open_interest IS NOT NULL
  QUALIFY row_number() OVER (PARTITION BY o.contract ORDER BY o.open_interest_date DESC, o.observed_at DESC) = 1),
ivr AS (
  SELECT ticker, iv30, iv_rank_252, iv_pct_252 FROM {iv_rank}
  WHERE trade_date = DATE '{asof}' AND ticker IN (SELECT symbol FROM temp.hoc_holdings)),
rv AS (
  SELECT symbol, CASE WHEN count(r) >= {rv_n} THEN stddev_samp(r) * sqrt(252) END AS rv20 FROM (
    SELECT symbol, ln(close_adj / lag(close_adj) OVER (PARTITION BY symbol ORDER BY trade_date)) AS r,
           row_number() OVER (PARTITION BY symbol ORDER BY trade_date DESC) AS k
    FROM {prices} WHERE symbol IN (SELECT symbol FROM temp.hoc_holdings) AND traded AND close_adj > 0
      AND trade_date <= DATE '{asof}' AND trade_date > DATE '{asof}' - INTERVAL 60 DAY)
  WHERE k <= {rv_n} GROUP BY 1),
earn AS (
  SELECT symbol, earnings_date, timing, coalesce(reaction_session, earnings_date) AS reacts FROM {earnings}
  WHERE symbol IN (SELECT symbol FROM temp.hoc_holdings) AND coalesce(reaction_session, earnings_date) > DATE '{asof}'
  QUALIFY row_number() OVER (PARTITION BY symbol ORDER BY earnings_date) = 1)
SELECT DATE '{asof}' AS as_of_date, h.symbol, h.shares,
  CASE p.kind WHEN 'C' THEN 'covered_call' ELSE 'short_put' END AS strategy, p.kind,
  p.target_dte::INTEGER AS target_dte, p.target_delta::DOUBLE AS target_delta, p.contract, p.expiration,
  p.dte::INTEGER AS dte, p.strike, p.spot,
  CASE p.kind WHEN 'C' THEN p.strike / p.spot - 1 ELSE 1 - p.strike / p.spot END AS otm_pct,
  p.close AS premium, p.close / p.dte AS premium_per_day, p.close / p.spot * 365.0 / p.dte AS yield_ann,
  p.close / p.strike * 365.0 / p.dte AS yield_on_strike_ann,
  p.delta, p.iv, p.theta, coalesce(vol.volume, 0)::BIGINT AS contract_volume, oi.open_interest,
  oi.open_interest_date, floor(h.shares / 100)::INTEGER AS round_lots,
  ivr.iv30, ivr.iv_rank_252, ivr.iv_pct_252, rv.rv20,
  e.earnings_date AS next_earnings_date, e.timing AS earnings_timing,
  coalesce(e.reacts <= p.expiration, false) AS earnings_in_life
FROM temp.hoc_pick p JOIN temp.hoc_holdings h ON h.symbol = p.ticker
LEFT JOIN vol USING (contract) LEFT JOIN oi USING (contract)
LEFT JOIN ivr ON ivr.ticker = h.symbol LEFT JOIN rv ON rv.symbol = h.symbol LEFT JOIN earn e ON e.symbol = h.symbol"""


def fmt(sql: str, src: dict[str, str], asof: Any):
    return gold_build.fmt(sql, src, asof=asof, min_chain=MIN_CHAIN, dtes=list(TARGET_DTES),
                          deltas=[float(d) for d in TARGET_DELTAS], rv_n=RV_SESSIONS, oi_days=OI_LOOKBACK_DAYS)


def compute(db: duckdb.DuckDBPyConnection, holdings: list[tuple[str, float]], src: dict[str, str] | None = None, log: Callable[..., Any] = print):
    """Candidates into temp.hoc_new (no logic_version / derived_at). Returns (rows, as_of) — as_of None when the
    option greeks hold no session for any holding."""
    src = {**SOURCES, **(src or {})}
    db.execute('CREATE OR REPLACE TEMP TABLE hoc_holdings (symbol VARCHAR, shares DOUBLE)')
    if holdings:
        db.executemany('INSERT INTO temp.hoc_holdings VALUES (?, ?)', [list(h) for h in holdings])
    syms = [h[0] for h in holdings]
    asof = db.execute(f"SELECT max(trade_date) FROM {src['greeks']} WHERE ticker IN "
                      f"(SELECT symbol FROM temp.hoc_holdings)").fetchall()[0][0] if syms else None
    if asof is None:
        return 0, None
    db.execute(f'CREATE OR REPLACE TEMP TABLE hoc_pick AS {fmt(PICK_SQL, src, asof)}')
    db.execute(f'CREATE OR REPLACE TEMP TABLE hoc_new AS {fmt(SELECT_SQL, src, asof)}')
    n = db.execute('SELECT count(*) FROM temp.hoc_new').fetchall()[0][0]
    have = {r[0] for r in db.execute('SELECT DISTINCT symbol FROM temp.hoc_new').fetchall()}
    missing = [s for s in syms if s not in have]
    if missing:
        log(f'  {TABLE}: no option chain on {asof} for {", ".join(missing)}')
    return n, asof


def build(db: duckdb.DuckDBPyConnection, gold: str = f'lake.{TABLE}', full: bool = False, log: Callable[..., Any] = print, dry_run: bool = False, src: dict[str, str] | None = None, holdings: list[tuple[str, float]] | None = None):
    """Recompute the snapshot and replace the table in one transaction. holdings: [(symbol, shares)] (default: the
    CSV). full is accepted for build_all and ignored: every run is a full rebuild."""
    t = time.time()
    if holdings is None:
        holdings = read_holdings()
        if holdings is None:
            log(f'{TABLE}: {HOLDINGS_CSV} missing; table left as it was')
            return {'mode': 'skipped', 'rows': 0}
    n_old, old_asof = db.execute(f'SELECT count(*), max(as_of_date) FROM {gold}').fetchall()[0]
    new, asof = compute(db, holdings, src=src, log=log)
    log(f'{TABLE}: {len(holdings)} holdings, as of {asof}: {new} candidates ({time.time() - t:.1f}s); '
        f'replaces {n_old} (as of {old_asof})')
    if holdings and (new == 0 or (old_asof is not None and asof < old_asof)):
        log(f'  REFUSED: {"no candidates" if new == 0 else f"as of {asof} is older than the stored {old_asof}"}; '
            f'{TABLE} left as it was')
        return {'mode': 'full', 'refused': True, 'rows': new}
    select = (f'SELECT *, {LOGIC_VERSION[TABLE]} AS logic_version, now() AS derived_at FROM temp.hoc_new ORDER BY ALL'
              if holdings else f'SELECT * FROM {gold} WHERE false')
    gold_build.replace(db, gold, select, rows=new, replaces=n_old, empty_ok=True, min_share=0, what=TABLE, log=log,
                       dry_run=dry_run)
    return {'mode': 'full', 'rows': new, 'as_of': asof, 'seconds': time.time() - t}


BUILDERS = {TABLE: build}


def build_all(db: duckdb.DuckDBPyConnection, **kw: Any):
    """gold_build.build_all over BUILDERS (full, tables, log, dry_run, gold_schema). Returns {table: result}."""
    return gold_build.build_all(BUILDERS, db, **kw)
