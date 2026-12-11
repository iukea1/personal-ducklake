"""Intraday visuals over a SAVED run (webapp/intraday_api.py): a trade's minute path, every trade's MAE / MFE, and the
helpers the time-of-day sweep needs. Reads the lake READ_ONLY through optlab/intraday_bars.py; never re-runs the
engine and never changes a result.

Conventions (the same as optlab/intraday.py, docs/DEBUGGING.md §4p):
  per share   cost_t = sum over legs of -side x price (the cost to close one unit), clamped to engine.cost_bounds;
              P&L_t = credit - cost_t (gross of fees; credit = trades[].entry_premium, > 0 credit, < 0 debit);
              position value_t = -cost_t x qty x 100 (signed legs x price x qty x 100)
  prices      each leg's last 1-minute `minute_price` (the run's; 'close' for a daily run), carried forward from the
              previous session's close mark (lake.option_bars_clean close; the entry session: the entry fill) until it
              trades again. One leg: each bar's high / low also bound the path (the band, and MAE / MFE).
  window      from the bar after the entry fill (a fill at the close: the next session) to the exit fill's bar (a fill
              at the close: the whole exit session); fill times come from the run's audit journal (source.key.et).
  levels      take profit P&L = +tp x basis, stop loss = -sl x basis, trailing = best P&L so far - trail x |credit|
              (per share x qty x 100); basis = |credit| (a collar: the short call's entry premium, as in the engine).

MAE / MFE (excursions()):
  MAE = min(0, min P&L_t), MFE = max(0, max P&L_t) over the window, per share x qty x 100, and as a share of the basis.
  one leg     exact: the minute bars' low / high in the window; whole interior sessions read the daily high / low
              (lake.option_intraday_daily, else aggregated from the minute bars); sessions without minute bars read
              lake.option_bars_clean's daily high / low. A daily-mode intraday-trigger exit (fill time unknown) uses the
              exit session's whole range with the stop's side capped at the fill.
  several     from the minute path above (exact under the last-trade convention, the one the minute TP / SL scan
  legs        uses); a session where any leg lacks minute bars uses each leg's own daily extreme on the same side (a
              BOUND: legs' highs and lows rarely happen together, so it overstates both excursions). method says which.
"""
from __future__ import annotations

import json
import math
import re
import time
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import data
from . import intraday_bars as B
from .engine import cost_bounds

LEG_RE = re.compile(r'^([+-])(\d*)([PC])([\d.]+)$')
TRIGGER_EXITS = ('take profit', 'stop loss', 'trailing stop')
STEPS = (1, 2, 5, 10, 15, 30, 65)        # grid resolutions (minutes); 65 = 6 buckets a session
MAX_POINTS = 1600
OPEN_M, CLOSE_M = B.OPEN_M, B.CLOSE_M
MULTI_PAIR_CAP = 40_000                  # multi-leg contract-sessions read from minutes before falling back to the bound
TIME_GRID = ['09:45', '10:00', '10:30', '11:30', '13:00', '14:30', '15:30', '15:45']


# ------------------------------------------------------------------------------------------------ run context

@dataclass
class PLeg:
    """A trade's leg, duck-typed like engine.Leg for cost_bounds (kind, side, strike, xdays)."""
    contract: str
    side: int
    kind: str
    strike: float
    expiration: pd.Timestamp
    label: str
    xdays: int = 0


def parse_legs(trade: dict) -> list[PLeg]:
    """trades[].contracts ('A, B') and trades[].legs ('+P500 / -2P480'): same order, one side (with ratio) each."""
    cs = [c.strip() for c in str(trade.get('contracts') or '').split(',') if c.strip()]
    labs = [x.strip() for x in str(trade.get('legs') or '').split('/')]
    out = []
    for i, c in enumerate(cs):
        m = LEG_RE.match(labs[i]) if i < len(labs) else None
        n = int(m.group(2)) if m and m.group(2) else 1
        side = (-n if m.group(1) == '-' else n) if m else -1
        out.append(PLeg(c, side, c[-9], int(c[-8:]) / 1000.0, pd.Timestamp('20' + c[-15:-9]),
                        labs[i] if i < len(labs) else c))
    if out:
        e0 = min(l.expiration for l in out)
        for l in out:
            l.xdays = int((l.expiration - e0).days)
    return out


@dataclass
class Ctx:
    kind: str                     # 'options' | 'portfolio'
    cfg: dict                     # the options (overlay) config
    tp: float | None
    sl: float | None
    trail: float | None
    minute_price: str
    fill_resolution: str
    trigger: str
    collar: bool
    capital: float
    start: str
    end: str


def context(run: dict) -> Ctx:
    pf = run.get('kind') == 'portfolio'
    cfg = (run.get('config') or {}).get('options') if pf else run.get('config')
    cfg = cfg or {}
    rng = (run.get('config') or {}).get('portfolio', {}) if pf else cfg
    tp, sl = cfg.get('take_profit_pct'), cfg.get('stop_loss_pct')
    return Ctx('portfolio' if pf else 'options', cfg, tp / 100 if tp else None, sl / 100 if sl else None,
               cfg.get('trailing_stop_pct') or None, cfg.get('minute_price') or 'close',
               cfg.get('fill_resolution') or 'daily', cfg.get('trigger') or 'close',
               pf and cfg.get('structure') == 'Collar', float(rng.get('capital') or 0),
               str(rng.get('start') or ''), str(rng.get('end') or ''))


def basis(ctx: Ctx, credit: float, entry_fill: dict | None) -> float:
    """The TP / SL basis per share: |credit|; a collar's short call entry premium (engine: stx.tp_basis)."""
    if ctx.collar and entry_fill:
        b = sum(v['price'] for v in entry_fill.values() if v.get('side', 0) < 0)
        if b > 0:
            return b
    return abs(credit)


def trade_groups(run: dict) -> dict[int, dict]:
    """trades[] by id (partial exits share one id): the first row plus the summed qty / pnl, and each exit row."""
    out: dict[int, dict] = {}
    for t in run.get('trades') or []:
        g = out.get(t['id'])
        if g is None:
            out[t['id']] = {**t, 'rows': [t]}
        else:
            g['rows'].append(t)
            g['qty'] = g['qty'] + t['qty']
            g['pnl'] = g['pnl'] + t['pnl']
            g['fees'] = (g.get('fees') or 0) + (t.get('fees') or 0)
            if t.get('exit_date') and (g.get('exit_date') is None or t['exit_date'] > g['exit_date']):
                g['exit_date'], g['exit_reason'] = t['exit_date'], t['exit_reason']
    return out


# ------------------------------------------------------------------------------------------------ journal fills

def _hm(s) -> int | None:
    if not isinstance(s, str) or ':' not in s:
        return None
    h, m = s.split(':')[:2]
    return int(h) * 60 + int(m)


def fills(rows: pd.DataFrame | None, pid: int) -> dict:
    """The journal's fills of one position: {'entry': {contract: fill}, 'exits': {date: {contract: fill}},
    'adj': [rows]}; fill = {price, ref_price, minute (ET minute when a 1-minute bar filled it, else None), date, seq,
    kind, rule, source}. {} without a journal."""
    if rows is None or rows.empty:
        return {}
    r = rows[(rows.pid == pid) & rows.kind.isin(('option_open', 'option_close', 'option_settle', 'option_assigned',
                                                  'option_adj'))]
    out: dict = {'entry': {}, 'exits': {}, 'adj': []}
    for x in r.to_dict('records'):
        src = x.get('source')
        src = json.loads(src) if isinstance(src, str) else src if isinstance(src, dict) else {}
        d = pd.Timestamp(x['date'])
        minute = _hm((src.get('key') or {}).get('et')) if src.get('table') == B.OPT_1M else None
        f = {'price': _num(x.get('price')), 'ref_price': _num(x.get('ref_price')), 'minute': minute,
             'et': (src.get('key') or {}).get('et') if minute is not None else None, 'date': d.strftime('%Y-%m-%d'),
             'seq': int(x['seq']), 'kind': x['kind'], 'rule': x.get('rule'), 'action': x.get('action'),
             'qty': _num(x.get('qty')), 'contract': x.get('contract'), 'source_table': src.get('table'),
             'field': src.get('field'), 'value': _num(src.get('value'))}
        if x['kind'] == 'option_open':
            out['entry'].setdefault(x['contract'], f)
        elif x['kind'] == 'option_adj':
            out['adj'].append(f)
        else:
            out['exits'].setdefault(f['date'], {})[x['contract']] = f
    return out


def _num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# ------------------------------------------------------------------------------------------------ the minute path

def held_sessions(entry, exit_) -> list[pd.Timestamp]:
    s = data.sessions().trade_date
    return [pd.Timestamp(x) for x in s[(s >= pd.Timestamp(entry)) & (s <= pd.Timestamp(exit_))]]


def _px_col(mp: str) -> str:
    return {'close': 'close', 'vwap': 'coalesce(vwap, close)', 'mid_hl': '(high + low) / 2'}.get(mp, 'close')


def minute_arrays(df: pd.DataFrame, mp: str) -> dict:
    """(contract, session) -> {m, px, high, low, ts} numpy arrays from option_minutes()."""
    out = {}
    if df is None or df.empty:
        return out
    px = {'close': df.close, 'vwap': df.vwap.where(df.vwap.notna(), df.close),
          'mid_hl': (df.high + df.low) / 2}.get(mp, df.close)
    df = df.assign(px=px.astype(float))
    for (c, s), g in df.groupby(['contract', 'session_date'], sort=False):
        out[(c, pd.Timestamp(s))] = {'m': g.m.to_numpy(int), 'px': g.px.to_numpy(float),
                                     'high': g.high.to_numpy(float), 'low': g.low.to_numpy(float),
                                     'ts': g.ts_utc.tolist()}
    return out


@dataclass
class Block:
    """One held session of a path: events (minutes where any leg traded inside the window) and flags."""
    s: pd.Timestamp
    lo: int                                  # first ET minute of the window
    hi: int                                  # last ET minute of the window
    start_px: list
    m: np.ndarray = field(default_factory=lambda: np.zeros(0, int))
    cost: np.ndarray = field(default_factory=lambda: np.zeros(0))
    worst: np.ndarray = field(default_factory=lambda: np.zeros(0))     # cost at the adverse extreme (>= cost)
    best: np.ndarray = field(default_factory=lambda: np.zeros(0))      # cost at the favourable extreme
    px: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))   # leg prices after each event
    minute: bool = True                      # every leg had minute bars this session
    partial: bool = False                    # some legs did, some didn't
    daily: bool = False                      # no leg had minute bars: one point at the close from daily bars
    bars: int = 0
    covered: bool = True                     # the backfill has minute bars for the roots this session

    @property
    def flag(self) -> str:
        """minute | partial (a leg didn't trade: carried) | quiet (covered, nothing traded) | daily (not covered)."""
        if self.daily:
            return 'quiet' if self.covered else 'daily'
        return 'partial' if self.partial else 'minute'


def build_blocks(legs: list[PLeg], sessions, mins: dict, daily: dict, start_px: list, entry_m, exit_m,
                 covered: set | None = None) -> list[Block]:
    """The carried-forward path session by session. entry_m / exit_m: the fills' ET minutes (None = at the close).
    daily: (contract, session) -> (open, high, low, close) from lake.option_bars_clean. covered: sessions the minute
    backfill has for every leg's root (None: all)."""
    lo_b, hi_b = cost_bounds(legs)
    side = np.array([l.side for l in legs], float)
    one = len(legs) == 1
    px = list(start_px)
    out = []
    n = len(sessions)
    for si, s in enumerate(sessions):
        if si > 0:      # the previous close mark (bar close; a leg without a bar keeps its carried price)
            prev = sessions[si - 1]
            px = [daily[(l.contract, prev)][3] if (l.contract, prev) in daily else p for l, p in zip(legs, px)]
        lo = (entry_m + 1 if entry_m is not None else 24 * 60) if si == 0 else 0
        hi = exit_m if (si == n - 1 and exit_m is not None) else 24 * 60
        b = Block(s, lo, hi, list(px))
        b.covered = covered is None or s in covered
        bs = [mins.get((l.contract, s)) for l in legs]
        have = [x is not None for x in bs]
        b.minute, b.partial = all(have), any(have) and not all(have)
        b.bars = sum(len(x['m']) for x in bs if x is not None)
        if not any(have):
            if si == 0 and entry_m is None:
                b.daily = True          # entered at this close: nothing held during the session
                out.append(b)
                continue
            # no minute bars: one point at the close from the daily bars (a bound for several legs)
            b.daily = True
            d = [daily.get((l.contract, s)) for l in legs]
            cl = [x[3] if x is not None else p for x, p in zip(d, px)]
            hi_ = [x[1] if x is not None else p for x, p in zip(d, px)]
            lw_ = [x[2] if x is not None else p for x, p in zip(d, px)]
            cost = float(np.clip(np.sum(-side * cl), lo_b, hi_b))
            worst = float(np.clip(np.sum(np.maximum(-side * np.array(hi_), -side * np.array(lw_))), lo_b, hi_b))
            best = float(np.clip(np.sum(np.minimum(-side * np.array(hi_), -side * np.array(lw_))), lo_b, hi_b))
            b.m, b.cost, b.worst, b.best = np.array([CLOSE_M]), np.array([cost]), np.array([worst]), np.array([best])
            b.px = np.array([cl], float)
            px = cl
            out.append(b)
            continue
        ev = []
        for k, x in enumerate(bs):
            if x is None:
                continue
            sel = np.nonzero(x['m'] <= hi)[0]
            ev.extend((int(x['m'][i]), k, int(i)) for i in sel)
        ev.sort()
        ms, cs, ws, bs_, pxs = [], [], [], [], []
        cur = np.array(px, float)
        j = 0
        while j < len(ev):
            m = ev[j][0]
            ext_hi, ext_lo = None, None
            while j < len(ev) and ev[j][0] == m:
                _, k, i = ev[j]
                cur[k] = bs[k]['px'][i]
                if one:
                    ext_hi, ext_lo = bs[k]['high'][i], bs[k]['low'][i]
                j += 1
            if m < lo:
                continue
            cost = float(np.clip(np.sum(-side * cur), lo_b, hi_b))
            if one and ext_hi is not None:
                a, c = -side[0] * ext_hi, -side[0] * ext_lo
                w, bb = float(np.clip(max(a, c), lo_b, hi_b)), float(np.clip(min(a, c), lo_b, hi_b))
            else:
                w = bb = cost
            ms.append(m)
            cs.append(cost)
            ws.append(w)
            bs_.append(bb)
            pxs.append(cur.copy())
        b.m, b.cost, b.worst, b.best = np.array(ms, int), np.array(cs), np.array(ws), np.array(bs_)
        b.px = np.array(pxs, float).reshape(len(ms), len(legs))
        px = list(cur)
        out.append(b)
    return out


def _step(n_sessions: int) -> int:
    per = (CLOSE_M - OPEN_M)
    for k in STEPS:
        if n_sessions * (per // k + 1) <= MAX_POINTS:
            return k
    return STEPS[-1]


def _bucket(m: int, k: int) -> int:
    m = min(max(m, OPEN_M), CLOSE_M)
    return CLOSE_M if m >= CLOSE_M else OPEN_M + k * ((m - OPEN_M) // k)


def grid(blocks: list[Block], legs, credit: float, qty: float, k: int, entry_m, exit_m, trail_basis: float | None,
         start_cost: float) -> dict:
    """The path on a regular k-minute grid per session (overnight gaps removed): P&L (bucket last), lo / hi (bucket
    extremes), each leg's price, the trailing-stop level; dollars = per share x qty x 100."""
    mult = qty * 100
    side = np.array([l.side for l in legs], float)
    t, sess, mm, pnl, lo_, hi_, legpx, trail, flags = [], [], [], [], [], [], [], [], []
    best_pnl = 0.0
    last_cost = start_cost
    n = len(blocks)
    for bi, b in enumerate(blocks):
        first = _bucket(entry_m, k) if (bi == 0 and entry_m is not None) else (CLOSE_M if bi == 0 else OPEN_M)
        last = _bucket(exit_m, k) if (bi == n - 1 and exit_m is not None) else CLOSE_M
        if (bi == 0 and entry_m is None and not len(b.m)) or (b.daily and not b.covered):
            first = last = CLOSE_M      # nothing intraday to draw: one point at the close
        cur_cost = float(np.clip(np.sum(-side * np.array(b.start_px, float)), *cost_bounds(legs))) if bi > 0 else last_cost
        cur_px = np.array(b.start_px, float)
        # events are in time order, so their buckets are sorted: each grid point's events are one slice
        evb = np.where(b.m >= CLOSE_M, CLOSE_M, OPEN_M + k * ((np.maximum(b.m, OPEN_M) - OPEN_M) // k)) \
            if len(b.m) else np.zeros(0, int)
        flag = b.flag
        for g in range(first, last + 1, k):     # 390 minutes divide by every step, so CLOSE_M is on the grid
            i0, i1 = np.searchsorted(evb, g, 'left'), np.searchsorted(evb, g, 'right')
            lo_c = hi_c = cur_cost
            if i1 > i0:
                lo_c = min(cur_cost, float(b.best[i0:i1].min()))
                hi_c = max(cur_cost, float(b.worst[i0:i1].max()))
                # the trailing best ratchets on each event's cost (minute_price), as intraday.py
                best_pnl = max(best_pnl, credit - float(b.cost[i0:i1].min()))
                cur_cost = float(b.cost[i1 - 1])
                cur_px = b.px[i1 - 1]
            t.append(f"{b.s:%m-%d} {g // 60:02d}:{g % 60:02d}")
            sess.append(f'{b.s:%Y-%m-%d}')
            mm.append(g)
            pnl.append((credit - cur_cost) * mult)
            lo_.append((credit - hi_c) * mult)       # the adverse extreme (highest cost) is the lowest P&L
            hi_.append((credit - lo_c) * mult)
            legpx.append([float(x) for x in cur_px])
            trail.append((best_pnl - trail_basis) * mult if trail_basis else None)
            flags.append(flag)
        last_cost = cur_cost
    return {'t': t, 'session': sess, 'm': mm, 'pnl': pnl, 'lo': lo_, 'hi': hi_,
            'legs': [list(x) for x in zip(*legpx)] if legpx else [[] for _ in legs], 'trail': trail, 'flag': flags}


def underlying_on_grid(symbol: str | None, pts: dict, sessions) -> dict:
    """The underlying's close on each grid point (the latest bar starting at or before it, same session)."""
    if not symbol or not pts['t']:
        return {'symbol': symbol, 'source': None, 'bar_minutes': None, 'close': [], 'note': 'no underlying symbol'}
    k = 5 if len(sessions) <= 5 else 15
    try:
        df, src, bm = B.stock_bars(symbol, sessions[0], sessions[-1], k)
    except Exception as e:  # noqa: BLE001 - the underlying is context: a failure leaves it out
        return {'symbol': symbol, 'source': None, 'bar_minutes': None, 'close': [None] * len(pts['t']),
                'note': f'underlying read failed: {type(e).__name__}'}
    if df.empty:
        return {'symbol': symbol, 'source': None, 'bar_minutes': None, 'close': [None] * len(pts['t']),
                'note': f'no {symbol} stock minute bars for these sessions (none for index options; the stock '
                        'minute backfill may not have reached these months)'}
    by = {s: (g.m.to_numpy(int), g.close.to_numpy(float)) for s, g in df.groupby('session_date')}
    out = []
    for s, m in zip(pts['session'], pts['m']):
        x = by.get(pd.Timestamp(s))
        if x is None:
            out.append(None)
            continue
        i = np.searchsorted(x[0], m, side='right') - 1
        out.append(float(x[1][i]) if i >= 0 else None)
    return {'symbol': symbol, 'source': src, 'bar_minutes': bm, 'close': out, 'note': None}


def trade_path(run: dict, tid: int, rows: pd.DataFrame | None) -> dict:
    """GET /api/runs/{id}/trades/{tid}/intraday (webapp/API.md)."""
    t0 = time.perf_counter()
    ctx = context(run)
    groups = trade_groups(run)
    if tid not in groups:
        raise KeyError(tid)
    g = groups[tid]
    legs = parse_legs(g)
    if not legs:
        raise ValueError(f'trade {tid} has no option legs')
    f = fills(rows, tid)
    entry_d = pd.Timestamp(g['entry_date'])
    exit_d = pd.Timestamp(g['exit_date'] or ctx.end or g['entry_date'])
    sessions = held_sessions(entry_d, exit_d) or [entry_d]
    credit, qty = float(g['entry_premium']), float(g['qty'])
    contracts = [l.contract for l in legs]
    tq = time.perf_counter()
    dly = B.option_daily_bars(contracts, sessions[0], sessions[-1])
    daily = {(c, pd.Timestamp(s)): (o, h, lw, cl) for c, s, o, h, lw, cl in
             zip(dly.contract, dly.session_date, dly.open, dly.high, dly.low, dly.close)}
    mdf = B.option_minutes(contracts, sessions[0], sessions[-1])
    mins = minute_arrays(mdf, ctx.minute_price)
    t_lake = time.perf_counter() - tq
    ent = f.get('entry') or {}
    for l in legs:
        if l.contract in ent:
            ent[l.contract]['side'] = l.side
    entry_m = fill_minute([ent[c] for c in contracts if c in ent])
    start_px = [ent[l.contract]['price'] if l.contract in ent and ent[l.contract]['price'] is not None
                else daily.get((l.contract, sessions[0]), (None, None, None, credit))[3] for l in legs]
    exits = f.get('exits') or {}
    exit_m = fill_minute(exits.get(f'{exit_d:%Y-%m-%d}', {}).values())
    have = B.minute_sessions(sorted({B.root(c) for c in contracts}), sessions[0], sessions[-1])
    covered = set(sessions)
    for r in have.values():
        covered &= r
    blocks = build_blocks(legs, sessions, mins, daily, start_px, entry_m, exit_m, covered)
    b_ = basis(ctx, credit, ent)
    k = _step(max(1, sum(1 for b in blocks if b.covered)))     # uncovered sessions are one point each
    start_cost = float(np.clip(sum(-l.side * p for l, p in zip(legs, start_px)), *cost_bounds(legs)))
    pts = grid(blocks, legs, credit, qty, k, entry_m, exit_m, ctx.trail * abs(credit) if ctx.trail else None,
               start_cost)
    und_sym = g.get('symbol') or ctx.cfg.get('ticker')
    und = underlying_on_grid(und_sym, pts, sessions)
    pts['under'] = und.pop('close')
    mult = qty * 100
    markers = [{'kind': 'entry', 'idx': 0, 'pnl': (credit - start_cost) * mult, 'date': f'{entry_d:%Y-%m-%d}',
                'et': f"{entry_m // 60:02d}:{entry_m % 60:02d}" if entry_m is not None else 'close',
                'per_share': credit, 'rows': [ent[c] for c in contracts if c in ent]}]
    for row in g['rows']:
        if not row.get('exit_date'):
            continue
        xs = exits.get(row['exit_date'], {})
        xm = fill_minute(xs.values())
        tag = f"{pd.Timestamp(row['exit_date']):%m-%d} {(_bucket(xm, k) if xm is not None else CLOSE_M) // 60:02d}:" \
              f"{(_bucket(xm, k) if xm is not None else CLOSE_M) % 60:02d}"
        idx = pts['t'].index(tag) if tag in pts['t'] else len(pts['t']) - 1
        markers.append({'kind': 'exit', 'idx': idx, 'reason': row['exit_reason'],
                        'pnl': (credit - float(row['exit_cost'])) * mult if row.get('exit_cost') is not None else None,
                        'date': row['exit_date'], 'et': f'{xm // 60:02d}:{xm % 60:02d}' if xm is not None else 'close',
                        'per_share': row.get('exit_cost'), 'qty': row['qty'],
                        'rows': list(xs.values()) + [a for a in (f.get('adj') or []) if a['date'] == row['exit_date']]})
    held = blocks[1:] if entry_m is None and len(blocks) > 1 else blocks     # a close entry: held from the next session
    cov = {'sessions': len(held), 'minute_sessions': sum(1 for b in held if b.covered),
           'daily_sessions': sum(1 for b in held if not b.covered), 'bars': int(sum(b.bars for b in blocks)),
           'gold': B.gold_status()}
    cov['pct'] = cov['minute_sessions'] / cov['sessions'] if cov['sessions'] else None
    return {
        'run_id': run['id'], 'trade_id': tid, 'symbol': und_sym, 'qty': qty, 'credit': credit,
        'exit_cost': g.get('exit_cost'), 'pnl': g['pnl'], 'exit_reason': g.get('exit_reason'),
        'entry_date': g['entry_date'], 'exit_date': g.get('exit_date'), 'basis': b_,
        'legs': [{'contract': l.contract, 'side': l.side, 'label': l.label, 'kind': l.kind, 'strike': l.strike,
                  'expiration': f'{l.expiration:%Y-%m-%d}'} for l in legs],
        'fill_resolution': ctx.fill_resolution, 'minute_price': ctx.minute_price, 'trigger': ctx.trigger,
        'resolution_min': k, 'points': pts, 'markers': markers,
        'levels': {'tp': ctx.tp * b_ * mult if ctx.tp else None, 'sl': -ctx.sl * b_ * mult if ctx.sl else None,
                   'tp_pct': ctx.tp, 'sl_pct': ctx.sl, 'trailing_pct': ctx.trail},
        'sessions': [{'date': f'{b.s:%Y-%m-%d}', 'flag': b.flag, 'bars': b.bars} for b in blocks],
        'underlying': und, 'coverage': cov, 'journal': bool(f),
        'seconds': round(time.perf_counter() - t0, 3), 'lake_seconds': round(t_lake, 3)}


# ------------------------------------------------------------------------------------------------ MAE / MFE

def fill_minute(legs_fills) -> int | None:
    """A position's fill minute from its legs' journal rows: the latest leg minute (a multi-leg minute TP / SL is
    decided at a minute some leg trades; legs that hadn't traded cite their carried close mark, with no minute).
    None = filled at the close (no leg cites a 1-minute bar)."""
    ms = [x['minute'] for x in legs_fills if x.get('minute') is not None]
    return max(ms) if ms else None


def _fill_minutes(f: dict, contracts, exit_date) -> tuple[int | None, int | None]:
    ent = f.get('entry') or {}
    em = fill_minute([ent[c] for c in contracts if c in ent])
    xm = fill_minute(((f.get('exits') or {}).get(exit_date) or {}).values())
    return em, xm


def excursions(run: dict, rows: pd.DataFrame | None) -> dict:
    """GET /api/runs/{id}/excursions (webapp/API.md): MAE / MFE per trade; definitions in the module docstring."""
    t0 = time.perf_counter()
    ctx = context(run)
    groups = trade_groups(run)
    ses = data.sessions().trade_date
    plan = []
    for tid, g in groups.items():
        legs = parse_legs(g)
        if not legs or not g.get('entry_date'):
            continue
        exit_d = pd.Timestamp(g.get('exit_date') or ctx.end or g['entry_date'])
        f = fills(rows, tid)
        em, xm = _fill_minutes(f, [l.contract for l in legs], g.get('exit_date'))
        sess = [pd.Timestamp(x) for x in ses[(ses >= pd.Timestamp(g['entry_date'])) & (ses <= exit_d)]]
        plan.append({'g': g, 'legs': legs, 'f': f, 'em': em, 'xm': xm, 'sess': sess or [pd.Timestamp(g['entry_date'])],
                     'exit_d': exit_d})
    if not plan:
        return {'run_id': run['id'], 'trades': [], 'coverage': {'sessions': 0, 'minute_sessions': 0, 'pct': None},
                'sources': {}, 'tp_pct': ctx.tp, 'sl_pct': ctx.sl, 'trailing_pct': ctx.trail,
                'seconds': round(time.perf_counter() - t0, 3)}
    lo = min(p['sess'][0] for p in plan)
    hi = max(p['sess'][-1] for p in plan)
    all_contracts = sorted({l.contract for p in plan for l in p['legs']})
    tq = time.perf_counter()
    dly = B.option_daily_bars(all_contracts, lo, hi)
    daily = {(c, pd.Timestamp(s)): (o, h, lw, cl) for c, s, o, h, lw, cl in
             zip(dly.contract, dly.session_date, dly.open, dly.high, dly.low, dly.close)}
    single = [p for p in plan if len(p['legs']) == 1]
    multi = [p for p in plan if len(p['legs']) > 1]
    sources = {'daily_bars': B.OPT_DAILY}
    # one leg: interior sessions from the daily table (gold or aggregated), edge sessions from a windowed minute query
    idaily, wins = {}, []
    if single:
        od, src = B.option_daily({p['legs'][0].contract for p in single}, lo, hi)
        sources['daily_extremes'] = src
        idaily = {(c, pd.Timestamp(s)): (h, lw, he, le) for c, s, h, lw, he, le in
                  zip(od.contract, od.session_date, od.high, od.low, od.high_et, od.low_et)}
        for i, p in enumerate(single):
            c = p['legs'][0].contract
            s0, s1 = p['sess'][0], p['sess'][-1]
            if p['em'] is not None:
                wins.append((f'{i}:0', c, s0, p['em'] + 1, p['xm'] if (s0 == s1 and p['xm'] is not None) else 24 * 60))
            if s1 != s0 and p['xm'] is not None:
                wins.append((f'{i}:1', c, s1, 0, p['xm']))
    wx = B.window_extremes(pd.DataFrame(wins, columns=['key', 'contract', 'session_date', 'lo_m', 'hi_m'])) \
        if wins else pd.DataFrame(columns=['key', 'high', 'low', 'high_et', 'low_et', 'n'])
    wmap = {k: (h, lw, he, le, n) for k, h, lw, he, le, n in zip(wx.key, wx.high, wx.low, wx.high_et, wx.low_et, wx.n)}
    # several legs: the minute path (one read for every multi-leg contract-session), or the bound past the cap
    mins = {}
    pairs = sum(len(p['sess']) * len(p['legs']) for p in multi)
    multi_mode = 'minute' if multi and pairs <= MULTI_PAIR_CAP else ('bound' if multi else None)
    if multi_mode == 'minute':
        mdf = B.option_minutes(sorted({l.contract for p in multi for l in p['legs']}), lo, hi,
                               cols=('open', 'high', 'low', 'close', 'vwap'))
        mins = minute_arrays(mdf, ctx.minute_price)
        sources['multi_leg_minutes'] = B.OPT_1M
    t_lake = time.perf_counter() - tq
    have_min = B.minute_sessions(sorted({B.root(c) for c in all_contracts}), lo, hi)

    sidx = {id(p): i for i, p in enumerate(single)}
    out = []
    tot_s = tot_m = 0
    for p in plan:
        g, legs = p['g'], p['legs']
        credit, qty = float(g['entry_premium']), float(sum(r['qty'] for r in g['rows']))
        b_ = basis(ctx, credit, {c: {**v, 'side': next((l.side for l in legs if l.contract == c), 0)}
                                 for c, v in (p['f'].get('entry') or {}).items()})
        exit_cost = g['rows'][-1].get('exit_cost')
        exit_pnl = (credit - float(exit_cost)) if exit_cost is not None else None
        reason = g.get('exit_reason') or ''
        held = p['sess'] if p['em'] is not None else p['sess'][1:]     # a close entry holds from the next session
        if not held:
            held = p['sess'][-1:]
        cov_s = {s for s in p['sess'] if all(s in have_min.get(B.root(l.contract), set()) for l in legs)}
        n_min = sum(1 for s in held if s in cov_s)
        worst, best = 0.0, 0.0           # P&L per share; the entry fill is the 0 point
        w_at, b_at = g['entry_date'], g['entry_date']
        method = None
        if len(legs) == 1:
            l = legs[0]
            sd = -l.side            # cost per share = sd x price
            idx = sidx[id(p)]
            for j, s in enumerate(held):
                key = None
                if s == p['sess'][0] and p['em'] is not None:
                    key = f'{idx}:0'
                elif s == p['sess'][-1] and p['xm'] is not None and s != p['sess'][0]:
                    key = f'{idx}:1'
                hi_, lo_, he, le, src_ = None, None, None, None, None
                if key is not None:
                    w = wmap.get(key)
                    if w is not None:
                        hi_, lo_, he, le, src_ = w[0], w[1], w[2], w[3], 'minute'
                    elif (l.contract, s) not in idaily and (l.contract, s) in daily:
                        d = daily[(l.contract, s)]
                        hi_, lo_, src_ = d[1], d[2], 'daily'
                    else:
                        continue        # a window with no trade
                elif (l.contract, s) in idaily:
                    hi_, lo_, he, le = idaily[(l.contract, s)]
                    src_ = 'minute'
                elif (l.contract, s) in daily:
                    d = daily[(l.contract, s)]
                    hi_, lo_, src_ = d[1], d[2], 'daily'
                if hi_ is None or lo_ is None or hi_ != hi_ or lo_ != lo_:
                    continue
                c_hi, c_lo = sd * hi_, sd * lo_
                cw, cb = max(c_hi, c_lo), min(c_hi, c_lo)
                tw, tb = (he, le) if sd > 0 else (le, he)
                last_daily_trigger = (s == p['sess'][-1] and p['xm'] is None and reason in TRIGGER_EXITS
                                      and exit_pnl is not None)
                if last_daily_trigger:  # fill time unknown: the stop side can't go past the fill
                    if reason != 'take profit':
                        cw = min(cw, credit - exit_pnl)
                    else:
                        cb = max(cb, credit - exit_pnl)
                pw, pb = credit - cw, credit - cb
                if pw < worst:
                    worst, w_at = pw, f'{s:%Y-%m-%d}' + (f' {tw}' if tw else '')
                if pb > best:
                    best, b_at = pb, f'{s:%Y-%m-%d}' + (f' {tb}' if tb else '')
                method = src_ if method in (None, src_) else 'minute+daily'
        else:
            ent = p['f'].get('entry') or {}
            start_px = [ent[l.contract]['price'] if l.contract in ent and ent[l.contract]['price'] is not None
                        else daily.get((l.contract, p['sess'][0]), (None, None, None, 0.0))[3] for l in legs]
            use = mins if multi_mode == 'minute' else {}
            blocks = build_blocks(legs, p['sess'], use, daily, start_px, p['em'], p['xm'],
                                  cov_s if multi_mode == 'minute' else set())
            kinds = set()
            for b in blocks:
                if not len(b.m):
                    continue
                # a leg that didn't trade is carried (the convention, exact); only an uncovered session is a bound
                kinds.add('bound' if (b.daily and not b.covered) else 'minute')
                jw, jb = int(np.argmax(b.worst)), int(np.argmin(b.best))
                pw, pb = credit - float(b.worst[jw]), credit - float(b.best[jb])
                tm = lambda m: f' {m // 60:02d}:{m % 60:02d}' if not b.daily else ''  # noqa: E731
                if pw < worst:
                    worst, w_at = pw, f'{b.s:%Y-%m-%d}' + tm(int(b.m[jw]))
                if pb > best:
                    best, b_at = pb, f'{b.s:%Y-%m-%d}' + tm(int(b.m[jb]))
            method = '+'.join(sorted(kinds, key=['minute', 'bound'].index)) or None
        if exit_pnl is not None:        # the exit fill is on the path too
            if exit_pnl < worst:
                worst, w_at = exit_pnl, f"{g['exit_date']} exit"
            if exit_pnl > best:
                best, b_at = exit_pnl, f"{g['exit_date']} exit"
        mult = qty * 100
        prem_usd = b_ * mult
        tot_s += len(held)
        tot_m += n_min
        out.append({
            'id': g['id'], 'symbol': g.get('symbol') or ctx.cfg.get('ticker'), 'legs': g.get('legs'),
            'entry_date': g['entry_date'], 'exit_date': g.get('exit_date'), 'exit_reason': reason, 'qty': qty,
            'credit': credit, 'basis': b_, 'premium_usd': prem_usd, 'pnl': g['pnl'],
            'pnl_gross': exit_pnl * mult if exit_pnl is not None else None,
            'pnl_pct': g['pnl'] / prem_usd if prem_usd else None,
            'mae': worst * mult, 'mfe': best * mult,
            'mae_pct': worst / b_ if b_ else None, 'mfe_pct': best / b_ if b_ else None,
            'mae_at': w_at, 'mfe_at': b_at, 'method': method or 'none', 'legs_n': len(legs),
            'entry_et': f"{p['em'] // 60:02d}:{p['em'] % 60:02d}" if p['em'] is not None else 'close',
            'exit_et': f"{p['xm'] // 60:02d}:{p['xm'] % 60:02d}" if p['xm'] is not None else 'close',
            'sessions': len(held), 'minute_sessions': n_min})
    return {'run_id': run['id'], 'trades': out,
            'coverage': {'sessions': tot_s, 'minute_sessions': tot_m, 'pct': tot_m / tot_s if tot_s else None,
                         'trades_full_minute': sum(1 for x in out if x['sessions'] and x['minute_sessions'] == x['sessions']),
                         'trades_no_minute': sum(1 for x in out if x['minute_sessions'] == 0),
                         'multi_leg_mode': multi_mode, 'journal': rows is not None and not rows.empty},
            'sources': sources, 'tp_pct': ctx.tp, 'sl_pct': ctx.sl, 'trailing_pct': ctx.trail,
            'fill_resolution': ctx.fill_resolution, 'trigger': ctx.trigger,
            'seconds': round(time.perf_counter() - t0, 3), 'lake_seconds': round(t_lake, 3)}


# ------------------------------------------------------------------------------------------------ sweep helpers

# entry_time / exit_time in /api/sweep and /api/portfolio/sweep: values are ET minutes after midnight (600 = 10:00),
# the range Config.problems() accepts (09:30-16:14) in 15-minute steps
TIME_SWEEPABLE = {'entry_time': (570, 960, 15), 'exit_time': (570, 960, 15)}
SWEEP_EXTRA_KEYS = ('final_equity', 'minute_fill_coverage', 'minute_fills', 'minute_fallbacks', 'minute_trigger_exits')


def minutes_to_hhmm(v: float) -> str:
    """600 -> '10:00' (a time sweep value); ValueError when not a whole minute of the day."""
    if not math.isfinite(v) or v != int(v) or not 0 <= v < 24 * 60:
        raise ValueError(f'{v:g} is not a minute of the day (ET minutes after midnight, e.g. 600 = 10:00)')
    v = int(v)
    return f'{v // 60:02d}:{v % 60:02d}'


def fill_edge(rows: pd.DataFrame | None) -> dict:
    """Minute fills vs that session's daily close, from the run's journal (+ = better for the account: a sale above
    the close, a buy below it). Only fills whose source carries `daily_close` count: minute entries and minute
    SCHEDULED exits (the fills entry_time / exit_time move); TP / SL fills are at their level and are left out.
    minute_entry_edge / minute_exit_edge: mean per position, $ per share (one unit of the structure);
    minute_fill_edge: the total in dollars (x contracts x 100)."""
    out = {'minute_entry_edge': None, 'minute_exit_edge': None, 'minute_fill_edge': None}
    if rows is None or rows.empty:
        return out
    r = rows[rows.kind.isin(('option_open', 'option_close')) & rows.source.astype(str).str.contains('daily_close')]
    if r.empty:
        out['minute_fill_edge'] = 0.0
        return out
    per: dict = {}          # (kind, pid, date) -> [dollars, min leg contracts]
    for x in r.itertuples():
        src = json.loads(x.source) if isinstance(x.source, str) else x.source
        dc, px, q = _num(src.get('daily_close')), _num(x.price), _num(x.qty)
        if dc is None or px is None or not q:
            continue
        sell = str(x.action or '').startswith('sell')
        usd = (px - dc if sell else dc - px) * q * 100
        k = (x.kind, x.pid, str(x.date))
        a = per.setdefault(k, [0.0, q])
        a[0] += usd
        a[1] = min(a[1], q)
    ent = [u / (n * 100) for (k, _, _), (u, n) in per.items() if k == 'option_open']
    ext = [u / (n * 100) for (k, _, _), (u, n) in per.items() if k == 'option_close']
    out.update({'minute_entry_edge': sum(ent) / len(ent) if ent else None,
                'minute_exit_edge': sum(ext) / len(ext) if ext else None,
                'minute_fill_edge': sum(u for u, _ in per.values())})
    return out


def sweep_extras(stats: dict, journal_rows: pd.DataFrame | None) -> dict:
    """Extra columns of a time-sweep row: final equity, the minute fill stats, and the fill edge vs the close."""
    return {**{k: stats.get(k) for k in SWEEP_EXTRA_KEYS if k in stats}, **fill_edge(journal_rows)}


def run_roots(run: dict) -> list[str]:
    """The OCC roots a run traded (from its contracts), else its ticker's (index: SPX + SPXW...)."""
    roots = sorted({c.strip()[:-15] for t in run.get('trades') or [] for c in str(t.get('contracts') or '').split(',')
                    if len(c.strip()) > 15})
    if roots:
        return roots
    ctx = context(run)
    tk = ctx.cfg.get('ticker')
    return data.INDEX_ROOTS.get(tk, [tk]) if tk else []


def coverage(run: dict) -> dict:
    """GET /api/runs/{id}/intraday/coverage: minute-bar months for the run's roots over its range, and the suggested
    minute range (the latest fully loaded block, clipped to the run)."""
    ctx = context(run)
    start, end = ctx.start or ctx.cfg.get('start'), ctx.end or ctx.cfg.get('end')
    cov = B.months_coverage(run_roots(run), start, end)
    cov.update({'run_start': start, 'run_end': end, 'entry_time': ctx.cfg.get('entry_time'),
                'exit_time': ctx.cfg.get('exit_time'), 'fill_resolution': ctx.fill_resolution,
                'time_grid': TIME_GRID, 'time_sweepable': TIME_SWEEPABLE})
    return cov
