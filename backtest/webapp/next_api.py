"""Optlab Next: read-only helpers for the redesigned front end (webapp/next/), plus its SPA mount at /next/.

Every endpoint here reads saved runs (results/webapp/) and, read-only, the lake through optlab.data; nothing is
written anywhere. Contract: webapp/API.md, "Optlab Next".

- GET  /api/next/goals                goal gallery: each goal with its latest saved run (or null)
- GET  /api/next/landing              landing-page proof points (showcase run, popular-ideas honesty count, scale)
- GET  /api/next/runs/{id}/context    worst stretch in $, where the gain vs SPY came from, regime-coverage badge
- GET  /api/next/runs/{id}/compare    sibling runs of the same plan (same holdings, structure, window, capital)
- POST /api/next/premortem            how often a move of a given size happened in the underlying's history
- GET  /api/next/bounds?symbols=A,B   data bounds for the advanced builder (option start, last session, per symbol)
"""
from __future__ import annotations

import json
import threading
from typing import Any, Literal

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from optlab import data
from webapp import api

router = APIRouter()
NEXT_DIST = api.HERE / 'next' / 'dist'
SHOWCASE_ID = '20261110-012144-b6af'      # SPY shares + a monthly put, $550k, 2024-02-01 .. 2026-11-06
BEAR = -0.20                              # S&P 500 at least 20% under its 52-week closing high

# The goal gallery. `pin` is the curated showcase run for a goal (same runs as the design canvas, full test window);
# without one (or if its file is gone) `match` picks the latest non-assistant saved run of that plan; `answers`
# are the builder's three answers (webapp/next/src/lib/plan.ts turns them into an engine config).
GOALS: list[dict[str, Any]] = [
    {'id': 'index-plus-put', 'pin': '20261110-012144-b6af', 'title': 'Beat the index with shares I own',
     'blurb': 'Hold SPY and sell one put a month on top of it for extra premium.',
     'answers': {'start': 'shares', 'ticker': 'SPY', 'strategy': 'put_overlay', 'risk': 'balanced'},
     'match': {'kind': 'portfolio', 'structure': 'Short put', 'holdings': 'SPY 100'}},
    {'id': 'paid-to-wait', 'pin': '20261129-030220-6985', 'title': 'Get paid while I wait to buy',
     'blurb': 'Start in cash and sell a cash-secured SPY put each month.',
     'answers': {'start': 'cash', 'ticker': 'SPY', 'strategy': 'cash_put', 'risk': 'balanced', 'capital': 150000},
     'match': {'kind': 'options', 'structure': 'Short put', 'ticker': 'SPY'}},
    {'id': 'margin-put', 'pin': '20261129-045432-3f95', 'title': 'Sell a 30-delta put on margin',
     'blurb': 'Sell a SPY put about 45 days out at 30 delta, using up to 30% of buying power, and buy it back '
              'once it has made 65% of its maximum profit.',
     'answers': {'start': 'cash', 'ticker': 'SPY', 'strategy': 'margin_put', 'risk': 'balanced', 'capital': 150000},
     'match': {'kind': 'options', 'structure': 'Short put', 'ticker': 'SPY'}},
    {'id': 'income-on-shares', 'pin': '20261109-050049-14c7', 'title': 'Earn income from a stock I hold',
     'blurb': 'Own one stock and sell covered calls against it.',
     'answers': {'start': 'shares', 'ticker': 'MSFT', 'strategy': 'covered_call', 'risk': 'cautious'},
     'match': {'kind': 'portfolio', 'structure': 'Covered call', 'single_holding': True}},
    {'id': 'calm-markets', 'pin': '20261108-072536-0cdb', 'title': 'Profit when markets stay calm',
     'blurb': 'Sell a put and a call (a strangle) on SPY and keep the premium if it stays in range.',
     'answers': {'start': 'cash', 'ticker': 'SPY', 'strategy': 'strangle', 'risk': 'cautious'},
     'match': {'kind': 'options', 'structure': 'Short strangle', 'ticker': 'SPY'}},
    {'id': 'protect-shares', 'title': 'Protect my shares from a crash',
     'blurb': 'Own SPY, buy a put below and sell a call above it (a collar).',
     'answers': {'start': 'shares', 'ticker': 'SPY', 'strategy': 'collar', 'risk': 'cautious'},
     'match': {'kind': 'portfolio', 'structure': 'Collar', 'holdings': 'SPY 100'}},
    {'id': 'defined-risk-income', 'pin': '20261109-034513-0e48', 'title': 'Collect income with a capped loss',
     'blurb': 'Sell a SPY put credit spread: smaller premium, but the worst case is known.',
     'answers': {'start': 'cash', 'ticker': 'SPY', 'strategy': 'put_spread', 'risk': 'balanced'},
     'match': {'kind': 'options', 'structure': 'Put credit spread', 'ticker': 'SPY'}},
]


def _matches(row: dict, m: dict) -> bool:
    if row.get('origin') == 'assistant' or (row.get('kind') or 'options') != m['kind']:
        return False
    if row.get('structure') != m['structure']:
        return False
    if 'ticker' in m and row.get('ticker') != m['ticker']:
        return False
    if 'holdings' in m and row.get('holdings') != m['holdings']:
        return False
    if m.get('single_holding') and not str(row.get('holdings') or '').endswith(' 100'):
        return False
    return True


def _index_rows() -> list[dict]:
    with api._runs_lock:
        rows = api._read_index()
    return sorted(rows, key=lambda r: r.get('created_at') or '')


_run_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def _run(run_id: str) -> dict:
    """A saved run, cached by file mtime (run files are 0.3-1 MB)."""
    p = api.run_path(run_id)
    mt = p.stat().st_mtime
    with _cache_lock:
        hit = _run_cache.get(run_id)
        if hit and hit[0] == mt:
            return hit[1]
    run = json.loads(p.read_text())
    with _cache_lock:
        if len(_run_cache) > 64:
            _run_cache.clear()
        _run_cache[run_id] = (mt, run)
    return run


def _bench_symbol(run: dict) -> str:
    c = run.get('config') or {}
    if run.get('kind') == 'portfolio':
        return (c.get('portfolio') or {}).get('benchmark') or 'SPY'
    return c.get('ticker') or 'SPY'


def _capital(run: dict) -> float:
    c = run.get('config') or {}
    return float(((c.get('portfolio') or c) if run.get('kind') == 'portfolio' else c).get('capital') or 0)


def _brief(run: dict) -> dict:
    """The figures a card needs: final vs the benchmark's buy-and-hold over the same window."""
    st = run.get('stats') or {}
    cap = _capital(run)
    final = st.get('final_equity')
    bt = st.get('bench_total_return')
    bench_final = cap * (1 + bt) if bt is not None else None
    s = run.get('series') or {}
    dates = s.get('date') or []
    return {'id': run['id'], 'label': run.get('label'), 'created_at': run.get('created_at'), 'kind': run.get('kind'),
            'start': dates[0] if dates else None, 'end': dates[-1] if dates else None, 'capital': cap,
            'final_equity': final, 'bench_symbol': _bench_symbol(run), 'bench_final': bench_final,
            'total_return': st.get('total_return'), 'bench_total_return': bt,
            'max_drawdown': st.get('max_drawdown'), 'bench_max_drawdown': st.get('bench_max_drawdown'),
            'sharpe': st.get('sharpe'), 'trades': st.get('trades'),
            'vs_bench': (final - bench_final) if final is not None and bench_final is not None else None,
            'beat_bench': (final >= bench_final) if final is not None and bench_final is not None else None}


def _goals() -> list[dict]:
    rows = _index_rows()
    out = []
    for g in GOALS:
        latest = None
        pin = g.get('pin')
        if pin and api.run_path(pin).exists():     # the pinned run's file, even if the index lacks it
            try:
                latest = _brief(_run(pin))
            except (HTTPException, OSError, ValueError, KeyError):
                latest = None
        hit = None if latest else next((r for r in reversed(rows) if _matches(r, g['match'])), None)
        if hit:
            try:
                latest = _brief(_run(hit['id']))
            except HTTPException:
                latest = None
        out.append({k: v for k, v in g.items() if k not in ('match', 'pin')} | {'latest': latest})
    return out


@router.get('/api/next/goals')
def goals():
    return api.ok({'goals': _goals()})


# ------------------------------------------------------------------------------------------- worst stretch

def worst_stretch(dates: list[str], equity: list[float]) -> dict | None:
    """The largest dollar drop from a running peak: peak date and value, trough date and value, the first session
    back at the peak (null = not recovered by the end) and the same drop as a fraction of the peak."""
    e = np.asarray([np.nan if v is None else v for v in equity], dtype=float)
    if len(e) < 2 or np.all(np.isnan(e)):
        return None
    e = pd.Series(e).ffill().bfill().to_numpy()
    peak = np.maximum.accumulate(e)
    drop = e - peak
    t = int(np.argmin(drop))
    if drop[t] >= 0:
        return {'dollars': 0.0, 'pct': 0.0, 'peak_date': None, 'trough_date': None, 'recovered_date': None,
                'peak': float(e[0]), 'trough': float(e[0]), 'days': 0}
    p = int(np.argmax(e[:t + 1]))
    rec = next((i for i in range(t + 1, len(e)) if e[i] >= e[p]), None)
    end = dates[rec] if rec is not None else dates[-1]
    days = (pd.Timestamp(end) - pd.Timestamp(dates[p])).days
    return {'dollars': float(drop[t]), 'pct': float(drop[t] / e[p]), 'peak_date': dates[p], 'peak': float(e[p]),
            'trough_date': dates[t], 'trough': float(e[t]), 'recovered_date': dates[rec] if rec is not None else None,
            'days': int(days)}


# ------------------------------------------------------------------------------------------- market context

def _spy_tr() -> pd.Series:
    """SPY total-return closes from the lake (read-only, process memo for 15 min)."""
    def load():
        df = data.q("SELECT trade_date, close_tr FROM lake.prices_adjusted WHERE symbol = 'SPY' AND traded "
                    "AND close_tr > 0 ORDER BY trade_date")
        return pd.Series(df.close_tr.to_numpy(), index=pd.to_datetime(df.trade_date))
    return data._gmemoized(('next_spy_tr',), load)


def regime_badge(start: str, end: str) -> dict:
    """Market conditions inside [start, end]: SPY total return and max drawdown, the highest VIX close, the deepest
    S&P 500 fall from its 52-week high, whether that reached a bear market (≤ −20%), and the last bear market before
    the window."""
    s0, s1 = pd.Timestamp(start), pd.Timestamp(end)
    out: dict[str, Any] = {'start': start, 'end': end}
    try:
        spy = _spy_tr()
        w = spy[(spy.index >= s0) & (spy.index <= s1)]
        if len(w) > 1:
            out['spy_return'] = float(w.iloc[-1] / w.iloc[0] - 1)
            dd = w / w.cummax() - 1
            out['spy_max_drawdown'] = float(dd.min())
            out['spy_max_drawdown_date'] = str(dd.idxmin().date())
    except Exception as e:  # noqa: BLE001 - the badge is an extra: say what failed, never fail the request
        out['spy_error'] = f'{type(e).__name__}: {e}'
    try:
        rg = data.regime()
        w = rg[(rg.index >= s0) & (rg.index <= s1)]
        if len(w):
            v = w.vix.dropna()
            if len(v):
                out['vix_max'] = float(v.max())
                out['vix_max_date'] = str(v.idxmax().date())
                out['vix_median'] = float(v.median())
                out['vix_days_over_30'] = int((v >= 30).sum())
                out['sessions'] = int(len(v))
            d = w.spx_drawdown.dropna()
            if len(d):
                out['spx_worst_drawdown'] = float(d.min())
                out['spx_worst_drawdown_date'] = str(d.idxmin().date())
                out['bear_market'] = bool(d.min() <= BEAR)
            before = rg[(rg.index < s0) & (rg.spx_drawdown <= BEAR)]
            out['last_bear_before'] = str(before.index.max().date()) if len(before) else None
            out['regime_source'] = 'lake.market_regime_daily'
    except Exception as e:  # noqa: BLE001
        out['regime_error'] = f'{type(e).__name__}: {e}'
    bear = out.get('bear_market')
    out['label'] = ('Tested through a bear market' if bear else 'Tested through: no bear market yet' if bear is False
                    else 'Market conditions unknown')
    return out


def attribution_vs_bench(run: dict) -> dict:
    """Where the gain over the benchmark's buy-and-hold came from. Rows sum to final − benchmark final exactly.
    Portfolio runs: the run's attribution with the stock sleeve shown net of the benchmark's own gain. Options runs:
    closed-trade P&L, everything else (interest, open marks), minus the benchmark's gain."""
    st = run.get('stats') or {}
    cap = _capital(run)
    final = float(st.get('final_equity') or 0)
    bt = st.get('bench_total_return')
    sym = _bench_symbol(run)
    if bt is None:
        return {'rows': [], 'total': None, 'bench_symbol': sym}
    bench_gain = cap * bt
    rows: list[dict] = []
    a = run.get('attribution')
    if run.get('kind') == 'portfolio' and a:
        labels = [('equity_sleeve', 'Shares, beyond plain buy-and-hold'), ('options', 'Option P&L (before fees)'),
                  ('option_fees', 'Option fees'), ('interest', 'Interest on cash and loans'),
                  ('money_market_interest', 'Money-market interest'), ('dividends', 'Dividends paid out'),
                  ('stock_costs', 'Stock trading costs')]
        for k, label in labels:
            v = a.get(k)
            if v is None:
                continue
            if k == 'equity_sleeve':
                v = v - bench_gain
            if abs(v) < 0.005 and k != 'equity_sleeve':
                continue
            rows.append({'key': k, 'label': label, 'value': float(v)})
        other = (final - cap) - sum(float(a.get(k) or 0) for k, _ in labels)
        if abs(other) >= 0.01:
            rows.append({'key': 'other', 'label': 'Other (rounding, fund fees inside prices)', 'value': other})
    else:
        closed = float(sum((t.get('pnl') or 0) for t in run.get('trades') or []))
        rows.append({'key': 'options', 'label': 'Option trades, closed (net of fees)', 'value': closed})
        rest = (final - cap) - closed
        rows.append({'key': 'other', 'label': 'Interest on cash and positions still open', 'value': rest})
        rows.append({'key': 'bench', 'label': f'Minus what {sym} buy-and-hold made', 'value': -bench_gain})
    total = final - (cap + bench_gain)
    return {'rows': rows, 'total': total, 'sum': float(sum(r['value'] for r in rows)), 'bench_symbol': sym,
            'bench_gain': bench_gain, 'gain': final - cap}


@router.get('/api/next/runs/{run_id}/context')
def run_context(run_id: str):
    run = _run(run_id)
    s = run.get('series') or {}
    dates = s.get('date') or []
    if not dates:
        raise HTTPException(400, f'run {run_id} has no sessions')
    ws = worst_stretch(dates, s.get('equity') or [])
    bws = worst_stretch(dates, s.get('benchmark') or [])
    trades = run.get('trades') or []
    worst = min(trades, key=lambda t: t.get('pnl') or 0) if trades else None
    return api.ok({'run_id': run_id, 'brief': _brief(run), 'worst_stretch': ws, 'bench_worst_stretch': bws,
                   'worst_trade': worst and {k: worst.get(k) for k in ('id', 'symbol', 'entry_date', 'exit_date',
                                                                        'legs', 'qty', 'pnl', 'exit_reason')},
                   'attribution': attribution_vs_bench(run), 'regime': regime_badge(dates[0], dates[-1])})


# ------------------------------------------------------------------------------------------- compare

def _family(row: dict) -> tuple:
    return ((row.get('kind') or 'options'), row.get('structure'), row.get('ticker'), row.get('holdings'),
            row.get('start'), row.get('end'))


@router.get('/api/next/runs/{run_id}/compare')
def run_compare(run_id: str):
    """Runs of the same plan family: same kind, structure, option underlying, holdings and window (the assistant's
    Improve variants of a run qualify), with return, drawdown and Sharpe, for the return-vs-drawdown scatter."""
    api.run_path(run_id)
    rows = _index_rows()
    me = next((r for r in rows if r['id'] == run_id), None)
    if me is None:
        raise HTTPException(404, f'run {run_id} is not in the index')
    fam = _family(me)
    sets = {me.get('improve_set')} - {None}
    sibs = [r for r in rows if _family(r) == fam or (r.get('improve_set') and r.get('improve_set') in sets)]
    sibs = sibs[-60:]
    if not any(r['id'] == run_id for r in sibs):
        sibs.append(me)
    out = []
    for r in sibs:
        try:
            b = _brief(_run(r['id']))
        except HTTPException:
            continue
        out.append(b | {'origin': r.get('origin') or 'ui', 'improve_set': r.get('improve_set'), 'this': r['id'] == run_id})
    run = _run(run_id)
    st = run.get('stats') or {}
    bench = {'symbol': _bench_symbol(run), 'total_return': st.get('bench_total_return'),
             'max_drawdown': st.get('bench_max_drawdown'), 'sharpe': st.get('bench_sharpe')}
    beat = sum(1 for b in out if b.get('beat_bench'))
    return api.ok({'run_id': run_id, 'family': {'kind': fam[0], 'structure': fam[1], 'ticker': fam[2],
                                                'holdings': fam[3], 'start': fam[4], 'end': fam[5]},
                   'runs': out, 'bench': bench, 'tested': len(out), 'beat_bench': beat})


# ------------------------------------------------------------------------------------------- pre-mortem

class Check(BaseModel):
    id: str = Field(max_length=40)
    side: Literal['down', 'up']
    move: float = Field(ge=-0.95, le=5.0)       # fraction: −0.06 = a 6% fall


class PremortemBody(BaseModel):
    ticker: str
    start: str
    end: str | None = None
    horizon_days: int = Field(ge=1, le=400)
    checks: list[Check] = Field(min_length=1, max_length=6)


def _horizon_returns(close: pd.Series, h: int) -> pd.DataFrame:
    """For each session t: the close on the first session at or after t + h calendar days, vs close(t)."""
    idx = close.index
    target = idx + pd.Timedelta(days=h)
    pos = idx.searchsorted(target)
    ok = pos < len(idx)
    out = pd.DataFrame({'start': idx[ok], 'end': idx[pos[ok]],
                        'ret': close.to_numpy()[pos[ok]] / close.to_numpy()[ok] - 1})
    return out


@router.post('/api/next/premortem')
def premortem(body: PremortemBody):
    """How often the underlying moved at least `move` over `horizon_days` calendar days, over its whole price
    history in the lake and inside the test window; monthly entries (first session of each month in the window)
    that ended past the move; the worst calendar month and the worst h-day move in the window. Raw closes."""
    store = api.get_store(body.ticker)
    close = store.underlying.close.dropna()
    s0 = pd.Timestamp(body.start)
    s1 = pd.Timestamp(body.end) if body.end else close.index[-1]
    allr = _horizon_returns(close, body.horizon_days)
    win = allr[(allr.start >= s0) & (allr.end <= s1)]
    firsts = close[(close.index >= s0) & (close.index <= s1)]
    firsts = firsts.groupby([firsts.index.year, firsts.index.month]).head(1).index
    monthly = win[win.start.isin(firsts)]

    def hit(df: pd.DataFrame, c: Check) -> pd.Series:
        return df.ret <= c.move if c.side == 'down' else df.ret >= c.move

    checks = []
    for c in body.checks:
        h_all, h_win, h_mon = hit(allr, c), hit(win, c), hit(monthly, c)
        checks.append({'id': c.id, 'side': c.side, 'move': c.move,
                       'all': {'n': int(len(allr)), 'hits': int(h_all.sum()),
                               'share': float(h_all.mean()) if len(allr) else None},
                       'window': {'n': int(len(win)), 'hits': int(h_win.sum()),
                                  'share': float(h_win.mean()) if len(win) else None},
                       'monthly': {'n': int(len(monthly)), 'hits': int(h_mon.sum()),
                                   'dates': [str(d.date()) for d in monthly.start[h_mon]][:24]}})
    wc = close[(close.index >= s0) & (close.index <= s1)]
    me = wc.groupby([wc.index.year, wc.index.month]).last()
    prev = close[close.index < s0]
    base = pd.concat([pd.Series([prev.iloc[-1]]) if len(prev) else pd.Series([wc.iloc[0]]), me.reset_index(drop=True)])
    mret = (base.pct_change().iloc[1:]).to_numpy()
    worst_month = None
    if len(mret):
        i = int(np.argmin(mret))
        y, m = me.index[i]
        worst_month = {'month': f'{y}-{m:02d}', 'ret': float(mret[i])}
    worst_move = None
    if len(win):
        k = int(win.ret.idxmin())
        worst_move = {'start': str(win.start[k].date()), 'end': str(win.end[k].date()), 'ret': float(win.ret[k])}
    return api.ok({'ticker': store.ticker, 'horizon_days': body.horizon_days, 'start': str(s0.date()),
                   'end': str(s1.date()), 'history_start': str(close.index[0].date()),
                   'price': 'raw close (lake.prices_adjusted.close; index: silver.index_prices)',
                   'checks': checks, 'worst_month': worst_month, 'worst_move': worst_move})


# ------------------------------------------------------------------------------------------- landing

_landing_memo: dict[str, Any] = {}


@router.get('/api/next/landing')
def landing():
    """Proof points for the landing page, all computed from saved runs and the lake: the showcase run vs SPY, how
    many of the gallery's backtested ideas trailed SPY, and the scale of the data behind them."""
    p = api.INDEX
    key = (p.stat().st_mtime if p.exists() else 0)
    if _landing_memo.get('key') == key:
        return api.ok(_landing_memo['val'])
    show = None
    try:
        run = _run(SHOWCASE_ID)
        s = run['series']
        trades = run.get('trades') or []
        worst = min(trades, key=lambda t: t.get('pnl') or 0) if trades else None
        show = _brief(run) | {'worst_stretch': worst_stretch(s['date'], s['equity']),
                              'worst_trade': worst and {k: worst.get(k) for k in ('id', 'pnl', 'entry_date', 'exit_date')},
                              'journal_ok': (run.get('journal_summary') or {}).get('ok'),
                              'journal_rows': (run.get('journal_summary') or {}).get('rows')}
    except HTTPException:
        show = None
    gl = _goals()
    tested = [g for g in gl if g['latest']]
    trailed = [g for g in tested if g['latest'].get('beat_bench') is False]
    rows = _index_rows()
    n_trades = sum(int(r.get('trades') or 0) for r in rows)
    scale: dict[str, Any] = {'saved_runs': len(rows), 'simulated_trades': n_trades}
    try:
        rg = data.regime()
        scale['regime_sessions'] = int(len(rg))
        scale['regime_start'] = str(rg.index.min().date())
        scale['regime_end'] = str(rg.index.max().date())
        scale['options_start'] = data.options_start('SPY')
    except Exception as e:  # noqa: BLE001
        scale['error'] = f'{type(e).__name__}: {e}'
    val = {'showcase': show,
           'ideas': {'tested': len(tested), 'trailed': len(trailed),
                     'rows': [{'goal': g['id'], 'title': g['title'], 'run_id': g['latest']['id'],
                               'total_return': g['latest']['total_return'],
                               'bench_total_return': g['latest']['bench_total_return'],
                               'bench_symbol': g['latest']['bench_symbol'],
                               'beat_bench': g['latest']['beat_bench']} for g in tested]},
           'scale': scale}
    _landing_memo.update(key=key, val=val)
    return api.ok(val)


# ------------------------------------------------------------------------------------------- data bounds

def _iso(v: Any) -> str | None:
    if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NaT:
        return None
    try:
        return str(pd.Timestamp(v).date())
    except (TypeError, ValueError):
        return None


@router.get('/api/next/bounds')
def bounds(symbols: str = ''):
    """Date bounds the advanced builder needs, without loading a ticker's Store: the lake's first option session,
    first stock price, last final session (SPY's last priced session in lake.security_master), the index
    underlyings, and per requested symbol (comma-separated, ≤ 50) its price range from lake.security_master
    (index underlyings: their option start, no prices)."""
    sec = data.securities()
    spy = sec[sec._u == 'SPY']
    last = _iso(spy.last_price_date.iloc[0]) if len(spy) else None
    first = _iso(spy.first_price_date.iloc[0]) if len(spy) else None
    out: dict[str, Any] = {'options_start': data.OPTIONS_START, 'stock_start': first, 'last_session': last,
                           'index_tickers': {k: {'name': v['name'], 'options_start': v['options_start'],
                                                 'note': v['note']} for k, v in data.INDEX_UNDERLYINGS.items()},
                           'symbols': {}}
    want = [s.strip().upper() for s in symbols.split(',') if s.strip()][:50]
    for s in want:
        if s in data.INDEX_UNDERLYINGS:
            v = data.INDEX_UNDERLYINGS[s]
            out['symbols'][s] = {'symbol': s, 'name': v['name'], 'kind': 'index', 'known': True, 'has_options': True,
                                 'first_price_date': None, 'last_price_date': last, 'delisted_on': None,
                                 'options_start': v['options_start'], 'note': v['note']}
            continue
        row = sec[sec._u == s]
        if not len(row):
            out['symbols'][s] = {'symbol': s, 'known': False}
            continue
        r = row.iloc[0]
        out['symbols'][s] = {'symbol': s, 'name': r['name'] if isinstance(r['name'], str) else None, 'kind': 'equity',
                             'known': True, 'has_options': bool(r.has_options),
                             'first_price_date': _iso(r.first_price_date), 'last_price_date': _iso(r.last_price_date),
                             'delisted_on': _iso(r.delisted_on), 'options_start': data.options_start(s), 'note': None}
    return api.ok(out)


# ------------------------------------------------------------------------------------------- SPA at /next/

@router.get('/next', include_in_schema=False)
@router.get('/next/{path:path}', include_in_schema=False)
def next_spa(path: str = ''):
    """The Optlab Next build (webapp/next/dist), checked per request; unknown paths fall back to its index.html."""
    index = NEXT_DIST / 'index.html'
    if not index.exists():
        return JSONResponse({'detail': 'Optlab Next not built: cd backtest/webapp/next && npm run build'}, 404)
    if path:
        f = (NEXT_DIST / path).resolve()
        if f.is_file() and NEXT_DIST.resolve() in f.parents:
            cache = 'public, max-age=31536000, immutable' if path.startswith('assets/') else 'no-cache'
            return FileResponse(f, headers={'Cache-Control': cache})
    return FileResponse(index, headers={'Cache-Control': 'no-cache'})


api.mount(router)
