"""Capacity curve (Exposure tab): a run's config re-run at increasing starting capital with realistic frictions on.

The UI streams the points through the existing sweep endpoints (POST /api/sweep param 'capital', POST
/api/portfolio/sweep param 'portfolio.capital'), one point per request so it shows progress and can stop between
points; GET /api/runs/{id}/capacity (webapp/exposure.py) returns the plan: the capital points, the friction overrides
and the cost estimate. docs/DEBUGGING.md §4q.

Frictions (fixed for every point, whatever the run used):
  - max_volume_pct = 0.10: an entry trades at most 10% of the thinnest leg's bar volume that session (engine §4f), an
    exit at most 10% of that session's volume (the rest retries later).
  - impact_coef per underlying class: the latest `optlab.cli calibrate` output (cache/calibration/*.json,
    suggested[class].impact_coef) when present, else the documented values (§4m: equity 0.004, etf 0.001, index 0).
    A square-root impact model: coef x price x sqrt(qty / bar volume) per leg and share, against you.
    The engine takes one coefficient per run: an overlay over several classes uses the largest (stated in the plan).
  - fee_pct, slippage_pct stay as the run set them (the 1% fee proxy already covers the half-spread, §4m).
No quote data yet (lake.options_eod is empty): impact is calibrated from minute trade bars, not from a book.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

MAX_VOLUME_PCT = 0.10
DOC_IMPACT = {'equity': 0.004, 'etf': 0.001, 'index': 0.0}     # docs/DEBUGGING.md §4m, 2026-11-09
DOC_SOURCE = 'documented per-class values (docs/DEBUGGING.md §4m, window 2026-08-03..2026-11-06)'
POINTS = 8
LO_DIV, HI_MULT = 4.0, 100.0
CAP_MAX = 100_000_000.0          # never sweep a single account past $100M
MIN_UNITS = 5                    # the smallest point trades >= this many units at the median entry (lot rounding)
EXTRA_SECONDS = 0.5              # per point: the bar-volume read the volume cap adds

ASSUMPTIONS = [
    'Capacity under a square-root impact model calibrated from minute bars; no quote data yet (lake.options_eod '
    'is empty), so the spread itself stays inside the 1% fee proxy.',
    'Every point re-runs the same rules from that starting capital: entries sized by the same rule, then capped at '
    '10% of the thinnest leg\'s bar volume that session; exits fill at most 10% of that session\'s volume and the '
    'rest waits (partial / deferred exits).',
    'Impact per fill and leg = impact_coef × price × √(contracts / bar volume), paid against you on entry and every '
    'non-settlement exit; expiry settlement and margin-call liquidations are uncapped and free of impact.',
    'Volumes are daily OPRA trade counts for the contract; other participants, quotes and hidden liquidity are not '
    'modelled, and a larger account does not move later prices (no permanent impact).',
]


def _latest_calibration(out_dir: Path) -> tuple[dict | None, Path | None]:
    files = sorted(Path(out_dir).glob('calibrate-*.json'), key=lambda p: p.stat().st_mtime) if Path(out_dir).exists() else []
    for p in reversed(files):
        try:
            return json.loads(p.read_text()), p
        except (OSError, ValueError):
            continue
    return None, None


_cls_cache: dict[str, str] = {}


def classes(symbols) -> tuple[dict, str | None]:
    """symbol -> 'equity' | 'etf' | 'index' (optlab.calibrate.classify: security_master.quote_type, index roots by
    name). On a lake error the non-index symbols count as equity (the larger coefficient) and a note says so."""
    from . import calibrate
    want = [s for s in symbols if s not in _cls_cache]
    note = None
    if want:
        try:
            _cls_cache.update(calibrate.classify(want))
        except Exception as e:  # noqa: BLE001 - no lake: conservative default
            note = f'class lookup failed ({type(e).__name__}); treated as equity'
            return {s: _cls_cache.get(s) or ('index' if s in calibrate.INDEX_ROOTS else 'equity') for s in symbols}, note
    return {s: _cls_cache[s] for s in symbols}, note


def frictions(symbols, max_volume_pct: float = MAX_VOLUME_PCT) -> dict:
    """The fixed overrides for a capacity sweep and where the impact coefficient came from."""
    from . import calibrate
    cls, note = classes(symbols)
    cal, path = _latest_calibration(calibrate.OUT_DIR)
    per = {}
    for s in symbols:
        c = cls[s]
        sug = ((cal or {}).get('suggested') or {}).get(c) or {}
        if sug.get('impact_coef') is not None:
            per[s] = {'class': c, 'impact_coef': float(sug['impact_coef']), 'source': f'calibration {path.name}'}
        else:
            per[s] = {'class': c, 'impact_coef': DOC_IMPACT.get(c, DOC_IMPACT['equity']), 'source': 'documented'}
    coefs = {v['impact_coef'] for v in per.values()}
    coef = max(coefs) if coefs else DOC_IMPACT['equity']
    src = (f"calibration file {path.name} (generated {cal.get('generated')}, window {' .. '.join(cal.get('window') or [])})"
           if cal and any(v['source'].startswith('calibration') for v in per.values()) else DOC_SOURCE)
    return {'max_volume_pct': max_volume_pct, 'impact_coef': coef, 'by_symbol': per, 'source': src,
            'mixed_classes': len({v['class'] for v in per.values()}) > 1,
            'note': note if note else (f'one impact_coef per run: the largest over {len(per)} underlyings '
                                       f'({", ".join(sorted({v["class"] for v in per.values()}))})'
                                       if len(coefs) > 1 else None)}


def _nice(x: float) -> float:
    if x <= 0:
        return x
    p = 10 ** (math.floor(math.log10(x)) - 1)
    return float(round(x / p) * p)


def entry_units(trades: list[dict]) -> float | None:
    """Median entry size (units) over the run's positions (partial exits share an id)."""
    t = pd.DataFrame(trades or [])
    if t.empty or 'qty' not in t:
        return None
    by = t.groupby('id').qty.sum() if 'id' in t else t.qty
    by = by[by > 0]
    return float(by.median()) if len(by) else None


def points(capital: float, n: int = POINTS, lo: float | None = None, hi: float | None = None,
           units: float | None = None) -> tuple[list[float], str]:
    """Log-spaced capitals: capital / 4 .. capital x 100 (capped at CAP_MAX); the low end is raised until the median
    entry is >= MIN_UNITS units (fewer contracts means floor() lot rounding, not capacity, drives the return)."""
    why = f'capital ÷ {LO_DIV:g} to × {HI_MULT:g}'
    if lo is None:
        lo = capital / LO_DIV
        if units and units > 0 and capital * MIN_UNITS / units > lo:
            lo = capital * MIN_UNITS / units
            why = (f'from the capital where the median entry is {MIN_UNITS} units (the run\'s median is '
                   f'{units:g} at {capital:,.0f}: smaller accounts are lot-rounded) to capital × {HI_MULT:g}')
    if hi is None:
        hi = min(capital * HI_MULT, CAP_MAX)
    hi = min(hi, CAP_MAX)
    if hi <= lo * 1.5:
        hi = min(lo * HI_MULT, CAP_MAX)
        lo = min(lo, hi / 1.5)
    n = max(2, min(int(n), 25))
    xs = [_nice(float(x)) for x in np.geomspace(lo, hi, n)]
    out = []
    for x in xs:
        if not out or x > out[-1]:
            out.append(x)
    if hi >= CAP_MAX and capital * HI_MULT > CAP_MAX:
        why += f' (capped at ${CAP_MAX:,.0f})'
    return out, why


def sweep_extra(stats: dict, trades: pd.DataFrame, capital: float) -> dict:
    """Per sweep row: what the capacity curve plots besides CAGR / Sharpe. capped_share = contracts the volume cap cut
    / contracts the sizing rule wanted (units for multi-leg); impact_share = impact cost / (P&L + impact cost), the
    share of the pre-impact account P&L that impact took (None when that is <= 0); impact_share_options = the same
    over the options P&L (portfolio runs, whose account P&L includes the stock)."""
    traded = float(trades.qty.sum()) if trades is not None and len(trades) and 'qty' in trades else 0.0
    capped = stats.get('contracts_capped')
    impact = stats.get('impact_cost')
    fe = stats.get('final_equity')
    pnl = fe - capital if fe is not None else None
    want = traded + (capped or 0)
    gross = (pnl + impact) if pnl is not None and impact is not None else None
    opt = stats.get('options_pnl')      # portfolio runs: the overlay's own P&L (the account's includes the stock)
    ogross = (opt + impact) if opt is not None and impact is not None else None
    return {'capital': capital, 'final_equity': fe, 'pnl': pnl, 'units_traded': traded,
            'contracts_capped': capped, 'entries_capped': stats.get('entries_capped'),
            'capped_share': (capped / want) if capped is not None and want > 0 else None,
            'impact_cost': impact, 'impact_share': (impact / gross) if gross and gross > 0 else None,
            'impact_share_options': (impact / ogross) if ogross and ogross > 0 else None,
            'avg_fill_volume_share': stats.get('avg_fill_volume_share'),
            'partial_exits': stats.get('partial_exits'), 'exits_deferred': stats.get('exits_deferred'),
            'options_pnl': stats.get('options_pnl')}


def half_return(rows: list[dict], key: str = 'cagr') -> dict | None:
    """The capital where `key` first falls to half of the smallest account's, interpolated in log capital between the
    two points around it (None when the smallest point's value is <= 0); 'beyond' when it never does."""
    rs = sorted((r for r in rows if r.get(key) is not None and r.get('value')), key=lambda r: r['value'])
    if not rs or rs[0][key] <= 0:
        return None
    ref = rs[0][key]
    half = ref / 2
    for a, b in zip(rs, rs[1:]):
        if b[key] <= half:
            la, lb = math.log(a['value']), math.log(b['value'])
            f = (a[key] - half) / (a[key] - b[key]) if a[key] != b[key] else 1.0
            return {'capital': math.exp(la + f * (lb - la)), 'ref': ref, 'half': half, 'beyond': False}
    return {'capital': None, 'ref': ref, 'half': half, 'beyond': True, 'max_tested': rs[-1]['value']}
