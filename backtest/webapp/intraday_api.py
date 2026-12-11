"""Intraday visuals of a saved run (contract: webapp/API.md, "Intraday"; runbook: docs/DEBUGGING.md §4p).

  GET /api/runs/{id}/trades/{tid}/intraday   one trade's minute path (legs, P&L, underlying, levels, fills)
  GET /api/runs/{id}/excursions              MAE / MFE of every trade (memoized per run for 15 min)
  GET /api/runs/{id}/intraday/coverage       minute-bar months for the run's roots, the suggested minute range
  time sweeps                                POST /api/sweep (param entry_time | exit_time) and /api/portfolio/sweep
                                             (options.entry_time | options.exit_time) hand off here (one marked line
                                             each in webapp/api.py): values are ET minutes after midnight (600 = 10:00)

The computations are optlab/intraday_paths.py; the lake reads (gold tables + their on-the-fly fallback) are
optlab/intraday_bars.py. Nothing here writes to the lake or to disk.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import replace

from fastapi import APIRouter, HTTPException

from optlab import engine, journal
from optlab import intraday_paths as P
from webapp import api

TIME_PARAMS = set(P.TIME_SWEEPABLE)                         # /api/sweep param
PF_TIME_PARAMS = {f'options.{k}' for k in P.TIME_SWEEPABLE}  # /api/portfolio/sweep param


def sweepable_times() -> dict:
    """GET /api/meta 'sweepable_times': {param: [lo, hi, step]} in ET minutes."""
    return {k: list(v) for k, v in P.TIME_SWEEPABLE.items()}


def _times(param: str, values: list[float]) -> list[str]:
    if not 1 <= len(values) <= api.MAX_SWEEP:
        raise HTTPException(400, f'give 1 to {api.MAX_SWEEP} values')
    try:
        return [P.minutes_to_hhmm(v) for v in values]
    except ValueError as e:
        raise HTTPException(400, f'{param}: {e}') from e


def _row(v, st: dict, rows, extra: dict | None = None) -> dict:
    return {'value': v, **{k: st.get(k, 0 if k == 'trades' else None) for k in api.SWEEP_KEYS}, **(extra or {}),
            **P.sweep_extras(st, rows)}


def time_sweep(body):
    """POST /api/sweep with param entry_time / exit_time: the options config at each time (same rows as the numeric
    sweep, plus final_equity, the minute fill stats and the fill edge vs the daily close)."""
    hh = _times(body.param, body.values)
    base = api.make_config(body.config, check=False)
    cfgs = []
    for v, h in zip(body.values, hh):
        c = replace(base, **{body.param: h})
        probs = c.problems() + api.options_only_problems(c)
        if probs:
            raise HTTPException(400, f'{body.param}={h}: ' + ' '.join(probs))
        cfgs.append(c)
    store = api.get_store(base.ticker)
    out = []
    for v, c in zip(body.values, cfgs):
        res = engine.run(c, store)
        out.append(_row(v, res.stats, res.journal))
    return api.ok({'param': body.param, 'rows': out})


def time_pf_sweep(body):
    """POST /api/portfolio/sweep with param options.entry_time / options.exit_time."""
    name = body.param.partition('.')[2]
    hh = _times(body.param, body.values)
    pc = api.make_portfolio(body.portfolio)
    base = api.make_overlay(body.options, pc, check=False)
    if base is None:
        raise HTTPException(400, f'{body.param}: there is no options overlay to sweep')
    cfgs = []
    for h in hh:
        c = replace(base, **{name: h})
        probs = c.problems()
        if probs:
            raise HTTPException(400, f'{body.param}={h}: ' + ' '.join(probs))
        cfgs.append(c)
    out = []
    for v, c in zip(body.values, cfgs):
        pr = api.run_portfolio(pc, c)
        st = pr.stats
        out.append(_row(v, st, pr.res.journal, {'options_pnl': st.get('options_pnl'),
                                                 'max_gross_leverage': st.get('max_gross_leverage')}))
    return api.ok({'param': body.param, 'rows': out})

router = APIRouter()
TTL = 900
_memo: dict = {}
_locks: dict = {}
_lock = threading.Lock()


def _run(run_id: str) -> tuple[dict, float]:
    p = api.run_path(run_id)
    return json.loads(p.read_text()), p.stat().st_mtime


def _rows(run_id: str):
    j = journal.read(api.RUNS_DIR, run_id)
    return None if j is None else j[0]


def _memoized(key, mtime, fn, refresh=False):
    with _lock:
        lk = _locks.setdefault(key, threading.Lock())
    with lk:        # one computation per key; concurrent requests wait for it
        hit = _memo.get(key)
        if not refresh and hit and hit[1] == mtime and time.time() - hit[0] < TTL:
            return {**hit[2], 'cached': True}
        val = fn()
        _memo[key] = (time.time(), mtime, val)
        if len(_memo) > 64:     # small LRU: drop the oldest
            for k in sorted(_memo, key=lambda k: _memo[k][0])[:len(_memo) - 64]:
                _memo.pop(k, None)
        return {**val, 'cached': False}


@router.get('/api/runs/{run_id}/trades/{tid}/intraday')
def trade_intraday(run_id: str, tid: int):
    run, _ = _run(run_id)
    try:
        out = P.trade_path(run, tid, _rows(run_id))
    except KeyError:
        raise HTTPException(404, f'run {run_id} has no trade #{tid}') from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return api.ok(out)


@router.get('/api/runs/{run_id}/excursions')
def run_excursions(run_id: str, refresh: bool = False):
    run, mt = _run(run_id)
    return api.ok(_memoized(('exc', run_id), mt, lambda: P.excursions(run, _rows(run_id)), refresh))


@router.get('/api/runs/{run_id}/intraday/coverage')
def run_intraday_coverage(run_id: str):
    run, mt = _run(run_id)
    return api.ok(_memoized(('cov', run_id), mt, lambda: P.coverage(run)))


api.mount(router)
