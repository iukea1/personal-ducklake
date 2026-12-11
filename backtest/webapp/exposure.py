"""Exposure tab endpoints (contract: webapp/API.md, "Exposure"; runbook: docs/DEBUGGING.md §4q).

  GET /api/runs/{id}/greeks[?date=YYYY-MM-DD]   greeks exposure per session from the run's audit-journal snapshots
                                                 (optlab/greeks.py), cached per run; ?date= adds that day's legs
  GET /api/runs/{id}/capacity                    the capacity-curve plan (optlab/capacity_curve.py): capital points,
                                                 friction overrides, the sweep request to send per point, a runtime
                                                 estimate and the assumptions; the UI streams the points through
                                                 POST /api/sweep or /api/portfolio/sweep, one per request

Read-only over saved runs: nothing here writes a run, a journal or the lake.
"""
from __future__ import annotations

import json
import threading
from collections import OrderedDict

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from optlab import capacity_curve, data, greeks, journal
from webapp import api

router = APIRouter()
_cache: OrderedDict = OrderedDict()      # (run_id, account file mtime) -> greeks.compute() result
_cache_lock = threading.Lock()
_key_locks: dict = {}
CACHE_MAX = 12

CONVENTIONS = {
    'delta_shares': 'share-equivalent delta: contracts × 100 × deliverable × Δ (+ shares held)',
    'delta_usd': '$ delta: share-equivalent delta × the underlying\'s raw close (+ stock value)',
    'gamma_shares': 'Γ: change of share-equivalent delta for a $1 move of the underlying',
    'gamma_usd_1pct': '$ gamma: change of $ delta for a +1% move (Γ_shares × S × 0.01 × S)',
    'vega_usd': 'vega: $ P&L for +1 vol point (0.01) on every leg',
    'theta_usd': 'theta: $ P&L for one calendar day passing (∂V/∂t / 365), spot and vol unchanged',
    'iv': 'IV re-solved from each session\'s mark with the run\'s S, T (calendar days / 365), r (Treasury curve at the '
          'DTE) and q; stale marks carry the leg\'s last solved IV; binomial runs use the CRR American tree',
    'sign': 'long legs and long stock positive; a short put has positive delta',
}


def _options_cfg(run: dict) -> dict:
    c = run.get('config') or {}
    return (c.get('options') or {}) if run.get('kind') == 'portfolio' else c


def _divs(sym: str):
    try:
        return data.dividend_history(sym)
    except Exception:  # noqa: BLE001 - no history: continuous q, as engine._divs_of
        return None


def _compute(run_id: str) -> tuple[dict, dict]:
    run = api.load_run(run_id)
    p, a = journal.paths(api.RUNS_DIR, run_id)
    if not p.exists() or not a.exists():
        raise HTTPException(404, f'run {run_id} has no audit journal (saved before journals existed, or with '
                                 'OPTLAB_JOURNAL=0): run its config again')
    key = (run_id, a.stat().st_mtime_ns)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit, run
        lk = _key_locks.setdefault(key, threading.Lock())
    with lk:
        with _cache_lock:
            hit = _cache.get(key)
        if hit is None:
            acct = pd.read_parquet(a)
            model = _options_cfg(run).get('pricing_model') or 'bs'
            try:
                hit = greeks.compute(acct, model, dividends=_divs, index_syms=tuple(data.INDEX_UNDERLYINGS))
            except greeks.NoInputs as e:
                raise HTTPException(409, str(e)) from e
            with _cache_lock:
                _cache[key] = hit
                while len(_cache) > CACHE_MAX:
                    _cache.popitem(last=False)
                _key_locks.pop(key, None)
    return hit, run


def _r(a, d=2):
    return [None if not np.isfinite(x) else round(float(x), d) for x in np.asarray(a, float)]


@router.get('/api/runs/{run_id}/greeks')
def run_greeks(run_id: str, date: str | None = None):
    """Per session: net delta (shares, $), gamma (shares per $1, $ per 1%), vega ($ per vol point), theta ($ per day)
    from open option legs plus stock delta from held shares; by underlying; leg counts by how they were marked and how
    their IV was found; the drawdown on the same dates. ?date= adds that session's legs with every input."""
    res, run = _compute(run_id)
    dates = res['dates']
    ds = [str(d.date()) for d in dates]
    ser = run.get('series') or {}
    dd = dict(zip(ser.get('date') or [], ser.get('drawdown') or []))
    eq = dict(zip(ser.get('date') or [], ser.get('equity') or []))
    out = {'run_id': run_id, 'kind': run.get('kind') or 'options', 'dates': ds,
           'drawdown': [dd.get(d) for d in ds], 'equity': [eq.get(d) for d in ds],
           'total': {k: _r(v, 3 if 'shares' in k else 2) for k, v in res['total'].items()},
           'by_symbol': {s: {k: _r(v, 3 if 'shares' in k else 2) for k, v in g.items()}
                         for s, g in res['by_symbol'].items()},
           'counts': {k: [int(x) for x in v] for k, v in res['counts'].items()},
           'summary': res['summary'], 'conventions': CONVENTIONS}
    if date:
        try:
            d = pd.Timestamp(date)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, f'date: not a date: {date!r}') from e
        if d not in set(dates):
            raise HTTPException(404, f'{date} is not a session of run {run_id}')
        legs = greeks.legs_on(res, d)
        i = list(dates).index(d)
        out = {'run_id': run_id, 'date': str(d.date()), 'legs': api.records(legs),
               'total': {k: float(v[i]) for k, v in res['total'].items()},
               'by_symbol': {s: {k: float(v[i]) for k, v in g.items()} for s, g in res['by_symbol'].items()},
               'conventions': CONVENTIONS}
    return api.ok(out)


def _symbols(run: dict) -> list[str]:
    o = _options_cfg(run)
    if run.get('kind') != 'portfolio':
        return [o.get('ticker')] if o.get('ticker') else []
    dq = run.get('data_quality') or {}
    syms = dq.get('put_underlyings') or dq.get('cc_underlyings')
    if isinstance(syms, list) and syms:
        return list(syms)
    t = pd.DataFrame(run.get('trades') or [])
    if len(t) and 'symbol' in t:
        return sorted(t.symbol.dropna().unique().tolist())
    return [o['ticker']] if o.get('ticker') else []


@router.get('/api/runs/{run_id}/capacity')
def run_capacity(run_id: str, points: int = Query(capacity_curve.POINTS, ge=2, le=api.MAX_SWEEP),
                 lo: float | None = Query(None, gt=0), hi: float | None = Query(None, gt=0),
                 max_volume_pct: float = Query(capacity_curve.MAX_VOLUME_PCT, gt=0, le=1)):
    """The capacity-curve plan: re-run this run's config at `points` log-spaced starting capitals with
    max_volume_pct and the calibrated impact_coef fixed, through the existing sweep endpoints (one value per request)."""
    run = api.load_run(run_id)
    pf = run.get('kind') == 'portfolio'
    o = _options_cfg(run)
    if not o:
        raise HTTPException(400, f'run {run_id} has no options overlay: there is no option capacity to measure')
    if not run.get('trades'):
        raise HTTPException(400, f'run {run_id} has no option trades: nothing to scale')
    cap = float((run['config'].get('portfolio') or {}).get('capital') if pf else o.get('capital'))
    syms = _symbols(run)
    fr = capacity_curve.frictions(syms, max_volume_pct)
    units = capacity_curve.entry_units(run['trades'])
    pts, why = capacity_curve.points(cap, points, lo, hi, units)
    over = {'max_volume_pct': fr['max_volume_pct'], 'impact_coef': fr['impact_coef']}
    if pf:
        req = {'url': '/api/portfolio/sweep', 'param': 'portfolio.capital',
               'body': {'portfolio': run['config']['portfolio'], 'options': {**o, **over}}}
    else:
        req = {'url': '/api/sweep', 'param': 'capital', 'body': {'config': {**o, **over}}}
    secs = float(run.get('seconds') or 1.0)
    capa = (run.get('report') or {}).get('capacity') or {}
    return api.ok({
        'run_id': run_id, 'kind': 'portfolio' if pf else 'options', 'capital': cap, 'points': pts,
        'range': why, 'median_entry_units': units, 'symbols': syms, 'frictions': fr,
        'run_frictions': {'max_volume_pct': o.get('max_volume_pct'), 'impact_coef': o.get('impact_coef'),
                          'fee_pct': o.get('fee_pct'), 'slippage_pct': o.get('slippage_pct')},
        'request': req,
        'estimate': {'runs': len(pts), 'seconds_per_run': round(secs + capacity_curve.EXTRA_SECONDS, 2),
                     'seconds': round(len(pts) * (secs + capacity_curve.EXTRA_SECONDS), 1),
                     'basis': f'this run took {secs:.1f} s; + ~{capacity_curve.EXTRA_SECONDS:g} s per point for the '
                              'bar-volume read'},
        'linear_estimate': {k: capa.get(k) for k in ('median', 'p5', 'pct')} if 'median' in capa else None,
        'assumptions': capacity_curve.ASSUMPTIONS})


api.mount(router)
