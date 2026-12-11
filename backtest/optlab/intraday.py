"""Intraday fill mode (Config.fill_resolution='minute'): option fills at 1-minute bars (lake.option_bars_1m).

The daily engine (engine.simulate) stays the clock: selection, marks, margin, sizing, interest and the daily record
all happen at each session's close exactly as in daily mode. This module only moves the PRICE of some fills to a
minute bar of the same session, through a few marked hooks in simulate() (search for `[intraday]`):

  entries      a scheduled entry's legs fill at the first 1-minute bar at or after entry_time (ET) within
               minute_window minutes, each leg at its own first trade there, priced by minute_price (close | vwap |
               mid_hl = (high + low) / 2). The contract is still chosen from that session's daily close (delta / IV /
               min_credit / min_volume come from the daily bar, i.e. from after the fill time; delta and IV are NOT
               recomputed from the minute price). Rolls and covered-call re-entries keep the close (their buy-back /
               rebuy happens at the close).
  scheduled    an exit due by date (N sessions before expiry, exit_at_dte, max_hold_days) fills at the first bar at or
    exits      after exit_time within minute_window. Breach exits, rolls, margin calls, drawdown stops, split closes,
               volume-cap retries and expiry settlement stay at the close.
  triggers     intraday_triggers=True: take profit, stop loss and the trailing stop are checked on every 1-minute bar
               from the open (the entry session: from the bar after the entry fill) to exit_time on a day a
               scheduled exit is due, else to the close, and the position closes at the FIRST bar that crosses:
                 one leg   the bar's high/low against the level (a short leg: high for the stop, low for the profit)
                           stop loss / trailing stop: fill = the worse of the bar's open and the stop level (a gap
                             through the level fills at the open); take profit: fill = the limit level, never better
                           both crossed in one bar: the stop wins (conservative)
                 legs      each leg's last minute price (minute_price), carried forward from the previous close mark
                           until it trades; the position's cost to close (clamped like pos_cost) is checked at every
                           minute any leg trades: stop -> that cost (>= the level), profit -> the limit level
               The trailing stop's best P&L is updated with each bar's minute_price (not its extreme).
  fallback     no usable minute bar (the backfill hasn't reached that month, the contract didn't trade in the
               window, an adjusted root) -> that fill uses the daily close as in daily mode; a trigger day without
               minute bars for a leg that has a daily bar is checked the daily way (Config.trigger). Every fallback is
               counted (data_quality minute_*) and named in the journal row's rule and source (minute_fallback).

Journal: minute fills cite lake.option_bars_1m {contract, ts (UTC bar start), session_date, et} with the field and
value used; option_adj rows carry a multi-leg fill's difference from its legs, as for any clamp or limit fill.
"""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd

FILL_RESOLUTIONS = ['daily', 'minute']
MINUTE_PRICES = ['close', 'vwap', 'mid_hl']
TABLE = 'lake.option_bars_1m'
DAILY_TABLE = 'lake.option_bars_clean'
TZ = 'America/New_York'
SESSION_OPEN, SESSION_LAST = 9 * 60 + 30, 16 * 60 + 14     # regular-session minute starts used for fills and scans
_HHMM = re.compile(r'^(\d{1,2}):(\d{2})$')


def hhmm(s) -> int | None:
    """'10:00' -> minutes after midnight (600); None when malformed."""
    m = _HHMM.match(str(s).strip()) if s is not None else None
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    return h * 60 + mi if 0 <= h < 24 and 0 <= mi < 60 else None


def _fmt(m: int) -> str:
    return f'{m // 60:02d}:{m % 60:02d}'


def problems(c) -> list[str]:
    """Config.problems() for the intraday fields (none in daily mode with valid values)."""
    p = []
    if c.fill_resolution not in FILL_RESOLUTIONS:
        p.append(f"fill_resolution must be one of: {', '.join(FILL_RESOLUTIONS)}.")
    if c.minute_price not in MINUTE_PRICES:
        p.append(f"minute_price must be one of: {', '.join(MINUTE_PRICES)}.")
    for k in ('entry_time', 'exit_time'):
        t = hhmm(getattr(c, k))
        if t is None or not 9 * 60 + 30 <= t <= 16 * 60 + 14:
            p.append(f"{k} must be a time 'HH:MM' (ET) between 09:30 and 16:14.")
    if not 1 <= c.minute_window <= 390:
        p.append('minute_window must be 1 to 390 minutes.')
    if c.intraday_triggers and c.fill_resolution != 'minute':
        p.append("intraday_triggers needs fill_resolution 'minute'.")
    return p


def make(cfg, days, J, rk, covered, picks):
    """The fill model for a minute-mode run, or None in daily mode (the engine then never calls this module)."""
    if getattr(cfg, 'fill_resolution', 'daily') != 'minute':
        return None
    from . import structures_ext as stx
    if stx.box_rate(cfg):       # a box priced at the Treasury rate fills at its model price: no minute fills
        return None
    return Intraday(cfg, days, J, rk, covered, picks)


def _q(sql: str, **frames) -> pd.DataFrame:
    from . import data
    return data.q(sql, **frames)


def _lit(xs) -> str:
    return ', '.join("'" + str(x).replace("'", "''") + "'" for x in xs)


class Intraday:
    def __init__(self, cfg, days, J, rk, covered, picks):
        self.cfg, self.J, self.rk, self.covered = cfg, J, rk, covered
        self.t_in, self.t_out, self.win = hhmm(cfg.entry_time), hhmm(cfg.exit_time), int(cfg.minute_window)
        self.trail = cfg.trailing_stop_pct
        self.trig = bool(cfg.intraday_triggers) and bool(cfg.take_profit_pct or cfg.stop_loss_pct or self.trail)
        self.days = list(days)
        self.bars: dict = {}            # (contract, session) -> dict of numpy arrays (one session's minute bars)
        self.done: set = set()          # (contract, session) already queried (empty result = no minute bars)
        self.ranged: set = set()        # contracts read over a whole holding period
        self.pend: dict = {}            # (pid, session) -> ('minute', refs, why) | ('fallback', why)
        self.eref: dict = {}            # id(first leg) -> ('minute', [(leg ref)...], minute) | ('fallback', why)
        self.alive: list = []
        self.prev: dict = {}            # id(leg) -> its mark at the previous close (multi-leg start values)
        self.covered_today: set = set()  # (pid, session) whose triggers the minute scan decided
        self.n = {'entry_minute': 0, 'entry_fallback': 0, 'exit_minute': 0, 'exit_fallback': 0,
                  'trigger_minute': 0, 'trigger_fallback': 0, 'scan_days': 0, 'scan_fallback_days': 0,
                  'same_day_hits': 0, 'queries': 0, 'bars_read': 0}
        self.why: dict = {}             # fallback reason -> count
        if picks is not None and len(picks):     # every scheduled entry's contracts on their entry session, one query
            pr = picks[['contract', 'entry_date']].drop_duplicates()
            self._load(pr.contract.unique().tolist(), pr.entry_date.min(), pr.entry_date.max(),
                       sessions=sorted(pr.entry_date.unique()))

    # ------------------------------------------------------------------ lake reads
    def _load(self, contracts, lo, hi, sessions=None) -> None:
        contracts = [c for c in contracts if isinstance(c, str) and len(c) > 15]
        if not contracts:
            return
        lo, hi = pd.Timestamp(lo), pd.Timestamp(hi)
        roots = sorted({c[:-15] for c in contracts})
        when = (f"session_date IN ({_lit(pd.Timestamp(x).strftime('%Y-%m-%d') for x in sessions)})" if sessions
                else 'TRUE')
        # regular session only: minute starts 09:30-16:14 ET (ETF/index options trade to 16:15). option_bars_1m also
        # holds pre-open prints and index roots' overnight trades; a 1-contract 08:54 print once fired a take profit
        # (DEBUGGING.md §4n). The Intraday tab and lake.option_intraday_daily use the same window.
        df = _q(f"""
            SELECT * FROM (
            SELECT contract, session_date, ts, strftime(ts AT TIME ZONE 'UTC', '%Y-%m-%dT%H:%MZ') AS ts_utc,
                   hour(ts AT TIME ZONE '{TZ}') * 60 + minute(ts AT TIME ZONE '{TZ}') AS m,
                   open, high, low, close, vwap, volume
              FROM {TABLE}
             WHERE underlying IN ({_lit(roots)}) AND contract IN ({_lit(contracts)})
               AND session_date BETWEEN DATE '{lo:%Y-%m-%d}' AND DATE '{hi:%Y-%m-%d}' AND {when})
             WHERE m BETWEEN {SESSION_OPEN} AND {SESSION_LAST}
             ORDER BY contract, ts""")
        self.n['queries'] += 1
        self.n['bars_read'] += len(df)
        days = [pd.Timestamp(x) for x in sessions] if sessions else [x for x in self.days if lo <= x <= hi]
        for c in contracts:
            for x in days:
                self.done.add((c, x))
        if df.empty:
            return
        df['session_date'] = pd.to_datetime(df.session_date)
        for (c, x), g in df.groupby(['contract', 'session_date'], sort=False):
            vw = g.vwap.to_numpy(dtype=float)
            cl = g.close.to_numpy(dtype=float)
            self.bars[(c, pd.Timestamp(x))] = {
                'm': g.m.to_numpy(dtype=int), 'open': g.open.to_numpy(dtype=float), 'high': g.high.to_numpy(dtype=float),
                'low': g.low.to_numpy(dtype=float), 'close': cl, 'vwap': np.where(np.isfinite(vw), vw, cl),
                'volume': g.volume.to_numpy(dtype=float), 'ts': g.ts_utc.tolist()}

    def _day(self, c, d):
        d = pd.Timestamp(d)
        if (c, d) not in self.done:
            self._load([c], d, d)
        return self.bars.get((c, d))

    def _hold(self, pos, d) -> None:
        """Triggers: each leg's minute bars from the entry session to expiration, read once per contract."""
        need = [l.contract for l in pos.legs if l.contract not in self.ranged]
        if need:
            self._load(need, pos.entry_date, max(pos.expiration, pd.Timestamp(d)))
            self.ranged.update(need)

    def _px(self, b, i) -> float:
        mp = self.cfg.minute_price
        if mp == 'mid_hl':
            return (b['high'][i] + b['low'][i]) / 2
        return float(b[mp][i])

    def _field(self) -> str:
        return {'close': 'close', 'vwap': 'vwap', 'mid_hl': '(high + low) / 2'}[self.cfg.minute_price]

    def _src(self, c, d, b, i, field, value, **extra) -> dict:
        key = {'contract': c, 'ts': b['ts'][i], 'session_date': pd.Timestamp(d), 'et': _fmt(int(b['m'][i]))}
        if self.J is None:
            return {'table': TABLE, 'key': key, 'field': field, 'value': value}
        return self.J.src(TABLE, key, field, value, **extra)

    def _at(self, c, d, t):
        """(bar dict, index) of the first bar at or after minute t within the window, or (None, why)."""
        b = self._day(c, d)
        if b is None:
            return None, f'no 1-minute bars for {c} on {pd.Timestamp(d).date()}'
        hi = t + self.win
        idx = np.nonzero((b['m'] >= t) & (b['m'] < hi))[0]
        if not len(idx):
            return None, f'{c}: no trade {_fmt(t)}-{_fmt(hi)} ET'
        return b, int(idx[0])

    def _miss(self, why: str) -> None:
        k = re.sub(r'[A-Z]+\d{6}[CP]\d{8}', '<contract>', why)
        k = re.sub(r'\d{4}-\d{2}-\d{2}', '<date>', k)
        self.why[k] = self.why.get(k, 0) + 1

    # ------------------------------------------------------------------ entries
    def entry_fill(self, legs, d) -> None:
        """Step 4 hook: reprice a scheduled entry's legs at entry_time (l.entry_px only; marks stay at the close).
        Counted in same_day() once the position opened (an entry later sized to 0 is not a fill)."""
        got, why = [], None
        self.alive.append(legs[0])      # eref is keyed by id(): keep the leg alive so the id is never reused
        for l in legs:
            if l.mult != 1:
                why = f'{l.contract}: adjusted contract'
                break
            b, i = self._at(l.contract, d, self.t_in)
            if b is None:
                why = i
                break
            got.append((l, b, i))
        if why is not None:
            self.eref[id(legs[0])] = ('fallback', why)
            return
        refs = []
        for l, b, i in got:
            px = self._px(b, i)
            refs.append((px, f'1-minute bar {_fmt(int(b["m"][i]))} ET {self._field()} {px:.4f} (entry_time '
                             f'{self.cfg.entry_time}; daily close {l.entry_px:.4f})',
                         self._src(l.contract, d, b, i, self._field(), px, daily_close=l.entry_px)))
            l.entry_px = px
        self.eref[id(legs[0])] = ('minute', refs, max(int(b['m'][i]) for _, b, i in got))

    def open_refs(self, legs, d, J):
        """Journal refs for an entry's legs (None: not a minute-eligible entry, the engine's default refs)."""
        e = self.eref.get(id(legs[0]))
        if e is None:
            return None
        if e[0] == 'minute':
            return e[1]
        return [(l.entry_px, f'bar close {l.entry_px:.4f} on the entry session (minute fallback: {e[1]})',
                 J.src(DAILY_TABLE, {'contract': l.contract, 'session_date': d}, 'close', l.entry_px,
                       minute_fallback=e[1])) for l in legs]

    # ------------------------------------------------------------------ exits
    def due(self, pos, d, sidx) -> str | None:
        """The scheduled exit reason simulate() step 2 gives pos at session d (same rules, same order)."""
        c = self.cfg
        if c.exit_sessions_before_expiry > 0 and sidx.get(d, 0) >= pos.exit_idx:
            return f'{c.exit_sessions_before_expiry} session(s) before expiry'
        if c.exit_at_dte is not None and (pos.expiration - d).days <= c.exit_at_dte:
            return f'DTE <= {c.exit_at_dte}'
        if c.max_hold_days and (d - pos.entry_date).days >= c.max_hold_days:
            return f'held {c.max_hold_days} days'
        return None

    def scheduled(self, pos, d, hit, sidx):
        """Step 2 hook (before the volume cap): a date-scheduled exit fills at exit_time; anything else unchanged."""
        if not hit or pos.exit_pending or hit[0] != self.due(pos, d, sidx) or (pos.pid, d) in self.pend:
            return hit
        from .engine import pos_cost
        got, why = [], None
        for l in pos.legs:
            if l.mult != 1:
                why = f'{l.contract}: adjusted contract'
                break
            b, i = self._at(l.contract, d, self.t_out)
            if b is None:
                why = i
                break
            got.append((l, b, i))
        if why is not None:
            self.n['exit_fallback'] += 1
            self._miss(why)
            self.pend[(pos.pid, d)] = ('fallback', why)
            return hit
        pxs = [self._px(b, i) for _, b, i in got]
        cost = pos_cost(pos.legs, pxs)[0]
        refs = [(px, f'1-minute bar {_fmt(int(b["m"][i]))} ET {self._field()} {px:.4f} (exit_time '
                     f'{self.cfg.exit_time}; daily close {l.mark:.4f})',
                 self._src(l.contract, d, b, i, self._field(), px, daily_close=l.mark)) for (l, b, i), px in zip(got, pxs)]
        self.pend[(pos.pid, d)] = ('minute', refs, f'{hit[0]}: filled at exit_time {self.cfg.exit_time}')
        self.n['exit_minute'] += 1
        return (hit[0], cost, sum(abs(l.side) * px for l, px in zip(pos.legs, pxs)))

    def close_refs(self, pos, d, J, model):
        """(refs, why) for the journal rows of pos's exit at d, or (None, None) when no minute decision was made."""
        e = self.pend.pop((pos.pid, d), None)
        if e is None:
            return None, None
        if e[0] == 'minute':
            return e[1], e[2]
        refs = []
        for l in pos.legs:
            ref, rule, src = J.leg_ref(l, d, model)
            refs.append((ref, f'{rule} (minute fallback: {e[1]})', dict(src, minute_fallback=e[1])))
        return refs, None

    # ------------------------------------------------------------------ triggers
    def _levels(self, pos, tp, sl):
        prem = self.prem(pos)
        return (pos.credit + sl * prem if sl else None, pos.credit - tp * prem if tp else None,
                self.trail * abs(pos.credit) if self.trail else None)

    def prem(self, pos) -> float:
        from . import structures_ext as stx
        return stx.tp_basis(pos.legs) if self.covered and len(pos.legs) > 1 else abs(pos.credit)

    def _scan(self, pos, d, tp, sl, start, end):
        """('hit', reason, cost, gross, refs, why) | ('none',) | ('fallback', why) for pos's minute bars at d in
        [start, end)."""
        from .engine import cost_bounds
        legs = pos.legs
        bs_ = []
        for l in legs:
            if l.mult != 1:
                return ('fallback', f'{l.contract}: adjusted contract')
            b = self._day(l.contract, d)
            if b is None and l.bar is not None:
                return ('fallback', f'no 1-minute bars for {l.contract} on {pd.Timestamp(d).date()}')
            bs_.append(b)
        self.today = pd.Timestamp(d)
        L, T, stop = self._levels(pos, tp, sl)
        best = max(self.rk['best'].get(pos.pid, 0.0), 0.0) if stop else 0.0
        hi_ = end if end is not None else 24 * 60
        lo_b, hi_b = cost_bounds(legs)
        cr = pos.credit
        if len(legs) == 1:
            l, b = legs[0], bs_[0]
            s = -l.side
            ix = [] if b is None else np.nonzero((b['m'] >= start) & (b['m'] < hi_))[0]
            for i in ix:
                o, h, lw = b['open'][i], b['high'][i], b['low'][i]
                c_open = s * o
                worst, bst = max(s * h, s * lw), min(s * h, s * lw)
                wf, bf = ('high', 'low') if s > 0 else ('low', 'high')
                wv, bv = (h, lw) if s > 0 else (lw, h)
                lvl = cr - (best - stop) if stop else None
                for reason, level in (('stop loss', L), ('trailing stop', lvl)):
                    if level is not None and worst >= level - 1e-12 and (reason != 'trailing stop' or stop > 0):
                        fill = max(c_open, level)
                        rule = (f'1-minute bar {_fmt(int(b["m"][i]))} ET {wf} {wv:.4f} crossed the {reason} level '
                                f'{abs(level):.4f}; fill = worse of open {o:.4f} and the level')
                        return self._hit(pos, d, reason, fill, abs(fill),
                                         [(wv, rule, self._src(l.contract, d, b, i, wf, wv, open=o, level=abs(level)))],
                                         f'{reason} on a 1-minute bar (worse of the bar open and the level)', best)
                if T is not None and bst <= T + 1e-12:
                    rule = (f'1-minute bar {_fmt(int(b["m"][i]))} ET {bf} {bv:.4f} reached the take-profit limit '
                            f'{abs(T):.4f}; fill = the limit')
                    return self._hit(pos, d, 'take profit', T, abs(T),
                                     [(bv, rule, self._src(l.contract, d, b, i, bf, bv, open=o, level=abs(T)))],
                                     'take profit at its limit on a 1-minute bar', best)
                if stop:
                    best = max(best, cr - s * self._px(b, i))
            self._end(pos, best)
            return ('none',)
        # several legs: each leg's last minute price, carried forward from the previous close mark
        start_px = [self.prev.get(id(l), (l.entry_px, pos.entry_date)) for l in legs]
        if start > 0 and d == pos.entry_date:   # entry session: from the entry fills
            start_px = [(l.entry_px, None) for l in legs]
        px = [p for p, _ in start_px]
        at: list = [None] * len(legs)     # (bar, i) each carried price came from
        ev = []
        for k, b in enumerate(bs_):
            if b is None:
                continue
            for i in np.nonzero((b['m'] < hi_))[0]:
                ev.append((int(b['m'][i]), k, int(i)))
        ev.sort()
        j = 0
        while j < len(ev):
            m = ev[j][0]
            while j < len(ev) and ev[j][0] == m:
                _, k, i = ev[j]
                px[k], at[k] = self._px(bs_[k], i), (bs_[k], i)
                j += 1
            if m < start:
                continue
            raw = sum(-l.side * p for l, p in zip(legs, px))
            cost = min(max(raw, lo_b), hi_b)
            lvl = cr - (best - stop) if stop else None
            hit = None
            for reason, level in (('stop loss', L), ('trailing stop', lvl)):
                if level is not None and cost >= level - 1e-12 and (reason != 'trailing stop' or stop > 0):
                    hit = (reason, cost, f'{reason}: the position\'s cost to close {cost:.4f} at {_fmt(m)} ET '
                                         f'crossed {abs(level):.4f} (legs at their last 1-minute {self._field()})')
                    break
            if hit is None and T is not None and cost <= T + 1e-12:
                hit = ('take profit', T, f'take profit: the position\'s cost to close {cost:.4f} at {_fmt(m)} ET '
                                         f'reached the limit {T:.4f}; fill = the limit')
            if hit is not None:
                refs = []
                for l, p, a, (_, pd_) in zip(legs, px, at, start_px):
                    if a is None:
                        refs.append((p, f'no trade yet this session: carried {p:.4f} ('
                                        + (f'close mark of {pd_.date()}' if pd_ is not None else 'the entry fill') + ')',
                                     self._src_mark(l, d, p, pd_)))
                    else:
                        b, i = a
                        refs.append((p, f'last 1-minute bar {_fmt(int(b["m"][i]))} ET {self._field()} {p:.4f} '
                                        f'(as of {_fmt(m)} ET)', self._src(l.contract, d, b, i, self._field(), p)))
                return self._hit(pos, d, hit[0], hit[1], sum(abs(l.side) * p for l, p in zip(legs, px)), refs,
                                 hit[2], best)
            if stop:
                best = max(best, cr - cost)
        self._end(pos, best)
        return ('none',)

    def _src_mark(self, l, d, p, when) -> dict:
        """Source of a carried price: the leg's close mark of `when` (None: its entry fill this session)."""
        key = {'contract': l.contract, 'session_date': when if when is not None else pd.Timestamp(d)}
        field = 'close' if when is not None else 'entry fill'
        if self.J is None:
            return {'table': DAILY_TABLE, 'key': key, 'field': field, 'value': p}
        return self.J.src(DAILY_TABLE, key, field, p, note=f'carried into {pd.Timestamp(d).date()} until the leg '
                                                           'trades (a stale or model mark when it had no bar)')

    def _hit(self, pos, d, reason, cost, gross, refs, why, best):
        self.pend[(pos.pid, d)] = ('minute', refs, why)
        self.n['trigger_minute'] += 1
        if reason == 'trailing stop':
            self.rk['trail'] += 1
        self.rk['best'].pop(pos.pid, None)
        return ('hit', reason, cost, gross)

    def _end(self, pos, best) -> None:
        if self.trail:
            self.rk['best'][pos.pid] = best
        self._mark(pos)

    def _mark(self, pos, d=None) -> None:
        """Remember each leg's close mark (the next session's carried start value)."""
        for l in pos.legs:
            self.prev[id(l)] = (l.mark, self.today if d is None else d)

    def triggers(self, pos, d, hit, tp, sl, sidx):
        """Step 2 hook (after the daily TP/SL check): with intraday_triggers, the minute scan replaces the daily
        check for the day (to exit_time when a scheduled exit is due); no minute bars -> the daily hit stands."""
        if not self.trig:
            return hit
        self._hold(pos, d)
        due = self.due(pos, d, sidx)
        r = self._scan(pos, d, tp, sl, 0, self.t_out if due else None)
        if r[0] == 'fallback':
            self.n['scan_fallback_days'] += 1
            self._mark(pos, d)
            if hit:
                self.n['trigger_fallback'] += 1
                self._miss(r[1])
                self.pend[(pos.pid, d)] = ('fallback', r[1])
            return hit
        self.n['scan_days'] += 1
        self.covered_today.add((pos.pid, d))
        return (r[1], r[2], r[3]) if r[0] == 'hit' else None

    def scanned(self, pos, d) -> bool:
        """The trailing stop of pos at d was decided on minute bars (step 2c skips it)."""
        return (pos.pid, d) in self.covered_today

    def same_day(self, open_pos, d) -> list:
        """After step 4: positions opened today at a minute fill, scanned from the bar after the fill to the close.
        Returns [(pos, hit)] to close at d. Skipped with max_volume_pct (no partial same-day exits)."""
        out = []
        tp = self.cfg.take_profit_pct / 100 if self.cfg.take_profit_pct else None
        sl = self.cfg.stop_loss_pct / 100 if self.cfg.stop_loss_pct else None
        for pos in list(open_pos):
            if pos.entry_date != d:
                continue
            e = self.eref.get(id(pos.legs[0]))
            if e is not None:       # counted here: only entries that opened a position
                self.n['entry_minute' if e[0] == 'minute' else 'entry_fallback'] += 1
                if e[0] != 'minute':
                    self._miss(e[1])
            if not self.trig or e is None or e[0] != 'minute' or self.cfg.max_volume_pct is not None \
                    or d >= pos.expiration:
                self._mark(pos, d)
                continue
            self._hold(pos, d)
            r = self._scan(pos, d, tp, sl, e[2] + 1, None)
            if r[0] == 'hit':
                self.n['same_day_hits'] += 1
                out.append((pos, (r[1], r[2], r[3])))
            elif r[0] == 'fallback':
                self._mark(pos, d)
        return out

    # ------------------------------------------------------------------ report
    def report(self, st: dict, dq: dict) -> None:
        n = self.n
        fills = n['entry_minute'] + n['exit_minute'] + n['trigger_minute']
        falls = n['entry_fallback'] + n['exit_fallback'] + n['trigger_fallback']
        cov = fills / (fills + falls) if fills + falls else math.nan
        st.update({'minute_fills': fills, 'minute_fallbacks': falls, 'minute_fill_coverage': cov,
                   'minute_trigger_exits': n['trigger_minute']})
        dq.update({'fill_resolution': 'minute', 'entry_time': self.cfg.entry_time, 'exit_time': self.cfg.exit_time,
                   'minute_price': self.cfg.minute_price, 'minute_window': self.win,
                   'intraday_triggers': self.trig, 'minute_fills': fills, 'minute_fallbacks': falls,
                   'minute_fill_coverage': cov,
                   'minute_entry_fills': n['entry_minute'], 'minute_entry_fallbacks': n['entry_fallback'],
                   'minute_exit_fills': n['exit_minute'], 'minute_exit_fallbacks': n['exit_fallback'],
                   'minute_trigger_exits': n['trigger_minute'], 'minute_trigger_fallbacks': n['trigger_fallback'],
                   'minute_same_day_exits': n['same_day_hits'],
                   'minute_scan_days': n['scan_days'], 'minute_scan_fallback_days': n['scan_fallback_days'],
                   'minute_fallback_reasons': dict(sorted(self.why.items(), key=lambda kv: -kv[1])),
                   'minute_queries': n['queries'], 'minute_bars_read': n['bars_read']})
