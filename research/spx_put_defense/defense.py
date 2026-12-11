"""SPX short-put defense study (PLAN.md): the round-1 rule plus profit taking, stops, entry filters, put spreads,
martingale and anti-martingale, on real option prices (engine A), with a labeled model stress appendix (engine B).

    # from the repo root of a checkout (read-only lake; DUCKDB_MEMORY_LIMIT <= 6GB)
    .venv/bin/python research/spx_put_defense/defense.py regress   # base == round 1 engine A SPY S1 (2024-02..2026-12)
    .venv/bin/python research/spx_put_defense/defense.py train     # TRAIN menu + sensitivities + combos -> pick
    .venv/bin/python research/spx_put_defense/defense.py holdout   # the pick + 3 controls on HOLDOUT, SPX direct
    .venv/bin/python research/spx_put_defense/defense.py stress    # model appendix: 2008/2020/2022 + rolling years
    .venv/bin/python research/spx_put_defense/defense.py roll      # amendment 3: unprofitable-roll family, real prices
    .venv/bin/python research/spx_put_defense/defense.py rollstress  # amendment 3: its model appendix
    .venv/bin/python research/spx_put_defense/defense.py report    # README tables from the CSVs

Outputs (this folder): variants.csv (one row per run), monthly.csv, trades.csv (every simulated trade), stress.csv,
stress_roll.csv, pick.json. Round 1's engine (research/spx_put_income/sim.py) supplies Black-Scholes, the market
loader, the model pricer and the constants; it is imported, never changed.
"""
import argparse
import csv
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'research' / 'spx_put_income'))
import sim as r1  # noqa: E402  round-1 engine (unchanged)

CAPITAL, CAP, SCHEDULES = r1.CAPITAL, r1.CAP, r1.SCHEDULES
SLIP, MIN_SLIP, FEE = r1.SLIP, r1.MIN_SLIP, r1.FEE
TARGET_DTE, DTE_LO, DTE_HI, PM_MOVE = 45, 35, 55, 0.15
bs_put, bs_put_delta = r1.bs_put, r1.bs_put_delta

TRAIN = ('2024-02-01', '2025-06-30')
HOLDOUT = ('2025-07-01', '2026-12-03')
FULL = ('2024-02-01', '2026-12-03')
SPX_WIN = ('2026-03-02', '2026-12-03')
ALL_DELTAS = [0.04, 0.08, 0.12, 0.16, 0.20, 0.25, 0.32]
MENU_DELTAS = [0.08, 0.16, 0.32]
BASE = {'tp': 0.50, 'dte_mode': 'close', 'sl': None, 'dstop': None, 'dd': None, 'filter': None, 'wing': None,
        'sizing': 'base', 'trigger': 'close', 'uroll': False}
SINGLES = {
    'base': {},
    'tp25': {'tp': 0.25}, 'tp75': {'tp': 0.75}, 'notp': {'tp': None}, 'roll21': {'dte_mode': 'roll'},
    'sl150': {'sl': 1.5}, 'sl200': {'sl': 2.0}, 'sl300': {'sl': 3.0},
    'dstop40': {'dstop': 0.40}, 'dstop50': {'dstop': 0.50}, 'dd05': {'dd': 0.05}, 'dd10': {'dd': 0.10},
    'contango': {'filter': 'contango'}, 'vixjump': {'filter': 'vixjump'},
    'w05': {'wing': 0.05}, 'w10': {'wing': 0.10},
    'mart': {'sizing': 'mart'}, 'anti': {'sizing': 'anti'},
    'cap35': {'sizing': 'cap35'},   # amendment 4a: base tranche capped by 35% of equity (martingale's cap), no doubling
    'uroll': {'uroll': True},       # PLAN amendment 3 (user): roll unprofitable puts at 21 DTE, same strike
}
UROLL_BEST_FROM = ['tp25', 'tp75', 'notp', 'sl150', 'sl200', 'sl300', 'dstop40', 'dstop50', 'dd05', 'dd10']
MAX_ROLLS, ROLL_DTE_LO, ROLL_DTE_HI = 3, 30, 60
CONTROLS = {'cap35'}               # run and reported, never pick candidates (amendment 4a)
PICK_FIXED = ('mart', 16)          # the pre-registered pick (first TRAIN pass); amendment 4: not re-made
PARTIAL_SESSIONS = 15              # amendment 4d: months with fewer sessions are left out of monthly statistics
TP_FAMILY = ['base', 'tp25', 'tp75', 'notp', 'roll21']
STOP_FAMILY = ['sl150', 'sl200', 'sl300', 'dstop40', 'dstop50', 'dd05', 'dd10']
FILTER_FAMILY = ['contango', 'vixjump']
INTRADAY = ['base', 'sl150', 'sl200', 'sl300']


def rule_of(name):
    """'tp25+sl200+contango' -> the merged rule dict; '@intraday' suffix -> trigger intraday."""
    r = dict(BASE)
    base_name, _, trig = name.partition('@')
    for part in base_name.split('+'):
        r.update(SINGLES[part])
    if trig:
        r['trigger'] = trig
    return r


def n_changes(name):
    return 0 if name == 'base' else len(name.split('@')[0].split('+'))


# ------------------------------------------------------------------ data (read-only lake)

def load_market(db):
    m = r1.load_market(db)
    v3 = pd.DataFrame(db.execute('SELECT trade_date, vix3m FROM lake.market_regime_daily ORDER BY 1').fetchall(),
                      columns=['d', 'vix3m'])
    v3['d'] = pd.to_datetime(v3.d)
    m = m.join(v3.set_index('d'))
    m['vix_jump'] = m.vix / m.vix.shift(1) - 1          # one-session VIX change, known at that close
    return m


def load_chain(db, ticker, lo, hi):
    """Puts 5-60 DTE: close / IV / delta from option_greeks_daily, open / high / low / volume from option_bars_clean."""
    lo_c, hi_c = (ticker + '0', ticker + ':') if ticker != 'SPX' else ('SPX', 'SPXZ')   # SPX, SPXW, SPXO roots
    rows = db.execute(f"""
        WITH g AS (
          SELECT contract, trade_date, expiration, strike, close, spot, r, q, iv, delta, dte
          FROM lake.option_greeks_daily
          WHERE ticker = '{ticker}' AND kind = 'P' AND trade_date BETWEEN DATE '{lo}' AND DATE '{hi}'
            AND dte BETWEEN 5 AND 60 AND strike BETWEEN spot * 0.4 AND spot * 1.5),
        b AS (
          SELECT contract, session_date AS trade_date, volume, open, high, low FROM lake.option_bars_clean
          WHERE contract >= '{lo_c}' AND contract < '{hi_c}' AND ticker = '{ticker}' AND kind = 'P'
            AND bar_date BETWEEN DATE '{lo}' - 7 AND DATE '{hi}' + 7
            AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND dte_days BETWEEN 5 AND 60)
        SELECT g.*, coalesce(b.volume, 0) AS volume, b.open, b.high, b.low
        FROM g LEFT JOIN b USING (contract, trade_date)
        ORDER BY trade_date, expiration, strike""").fetchall()
    c = pd.DataFrame(rows, columns=['contract', 'd', 'exp', 'K', 'close', 'spot', 'r', 'q', 'iv', 'delta', 'dte',
                                    'volume', 'open', 'high', 'low'])
    c['d'] = pd.to_datetime(c.d)
    c['exp'] = pd.to_datetime(c.exp)
    return c


# ------------------------------------------------------------------ pricers: legs are dicts (K, exp, iv, contract)

class RealBook:
    """Engine A: each leg's real daily close (and IV, delta, open/high/low); SPY scaled x10 to SPX units."""
    name = 'A'

    def __init__(self, chain, ticker, floor=True):
        self.floor = floor              # amendment 4c: model marks >= intrinsic (off only for `regress`)
        self.ticker = ticker
        self.scale = 10.0 if ticker == 'SPY' else 1.0
        self.by_day = {d: g for d, g in chain.groupby('d')}
        self.bar = {(r.contract, r.d): (r.close, r.iv, r.delta, r.open, r.high, r.low)
                    for r in chain.itertuples(index=False)}
        self.u = chain.groupby('d').agg(S=('spot', 'first'), r=('r', 'median'), q=('q', 'median'))

    def days(self):
        return set(self.u.index)

    def day(self, d):
        if d in self.u.index:
            row = self.u.loc[d]
            self.S, self.r, self.q = float(row.S), float(row.r), float(row.q)

    def select(self, d, delta, exp=None, below=None):
        g = self.by_day.get(d)
        if g is None:
            return None
        g = g[(g.volume >= 10) & g.iv.notna() & g.delta.notna()]
        if exp is None:
            g = g[g.dte.between(DTE_LO, DTE_HI)]
            if not len(g):
                return None
            exps = g.groupby('exp').dte.first()
            exp = exps.index[np.lexsort((exps.index.values, (exps - TARGET_DTE).abs().values))[0]]
        e = g[(g.exp == exp) & ((g.K < below) if below is not None else True)]
        if not len(e):
            return None
        row = e.loc[(-e.delta - delta).abs().idxmin()]
        if abs(-row.delta - delta) > max(0.02, 0.25 * delta):
            return None
        return {'K': float(row.K), 'exp': row.exp, 'px': float(row.close), 'iv': float(row.iv),
                'delta': float(-row.delta), 'contract': row.contract}

    def roll_target(self, d, K):
        """Expiry nearest 45 DTE within 30-60 listed that session, then strike K with a close that session, else the
        nearest strike below K with one (strike_changed). No volume minimum (a close implies a trade)."""
        g = self.by_day.get(d)
        if g is None:
            return None
        g = g[g.dte.between(ROLL_DTE_LO, ROLL_DTE_HI) & (g.close > 0)]
        if not len(g):
            return None
        exps = g.groupby('exp').dte.first()
        exp = exps.index[np.lexsort((exps.index.values, (exps - TARGET_DTE).abs().values))[0]]
        e = g[(g.exp == exp) & (g.K <= K + 1e-9)]
        if not len(e):
            return None
        row = e.loc[e.K.idxmax()]
        iv = None if row.iv is None or math.isnan(row.iv) else float(row.iv)
        dl = None if row.delta is None or math.isnan(row.delta) else float(-row.delta)
        return {'K': float(row.K), 'exp': row.exp, 'px': float(row.close), 'iv': iv, 'delta': dl,
                'contract': row.contract, 'strike_changed': abs(float(row.K) - K) > 1e-9}

    def mark(self, leg, d):
        """Today's close (and refresh IV/delta/bar), else BS at the leg's last IV (no bar that session)."""
        b = self.bar.get((leg['contract'], d))
        T = (leg['exp'] - d).days / 365.0
        if b is not None:
            if b[1] is not None and not math.isnan(b[1]):
                leg['iv'] = b[1]
            leg['delta'] = -b[2] if b[2] is not None and not math.isnan(b[2]) else \
                -bs_put_delta(self.S, leg['K'], T, self.r, self.q, leg['iv'])
            leg['bar'] = None if b[4] is None or math.isnan(b[4]) else (b[3], b[4], b[5])
            leg['src'] = 'close'
            return float(b[0])
        leg['delta'] = -bs_put_delta(self.S, leg['K'], T, self.r, self.q, leg['iv'])
        leg['bar'] = None
        leg['src'] = 'model'
        p = bs_put(self.S, leg['K'], T, self.r, self.q, leg['iv'])
        return max(p, leg['K'] - self.S, 0.0) if self.floor else p

    def stress(self, leg, d, move):
        T = (leg['exp'] - d).days / 365.0
        p = bs_put(self.S * (1 - move), leg['K'], T, self.r, self.q, leg['iv'])
        return max(p, leg['K'] - self.S * (1 - move), 0.0) if self.floor else p


class ModelBook:
    """Engine B (stress appendix only): round 1's model pricer (BS, IV = VIX x skew fit) on SPX closes."""
    name = 'B'
    scale = 1.0

    def __init__(self, mkt, coef, floor=True):
        self.floor = floor
        self.p = r1.ModelPricer(mkt, coef)
        self.m = mkt

    def days(self):
        return set(self.m.index)

    def day(self, d):
        self.p.day(d)
        self.S, self.r, self.q = self.p.S, self.p.r, self.p.q

    def select(self, d, delta, exp=None, below=None):
        exp = d + pd.Timedelta(days=TARGET_DTE) if exp is None else exp
        T = (exp - d).days / 365.0
        lo, hi = self.S * 0.3, (below if below is not None else self.S * 1.2)
        for _ in range(60):
            K = 0.5 * (lo + hi)
            if -bs_put_delta(self.S, K, T, self.r, self.q, self.p.iv(K, T)) < delta:
                lo = K
            else:
                hi = K
        K = max(5.0, round(K / 5.0) * 5.0)
        if below is not None and K >= below:
            K = below - 5.0
        s = self.p.iv(K, T)
        return {'K': K, 'exp': exp, 'px': bs_put(self.S, K, T, self.r, self.q, s), 'iv': s,
                'delta': -bs_put_delta(self.S, K, T, self.r, self.q, s), 'contract': None}

    def roll_target(self, d, K):
        exp = d + pd.Timedelta(days=TARGET_DTE)
        T = TARGET_DTE / 365.0
        s = self.p.iv(K, T)
        px = bs_put(self.S, K, T, self.r, self.q, s)
        return {'K': K, 'exp': exp, 'px': max(px, K - self.S, 0.0) if self.floor else px, 'iv': s,
                'delta': -bs_put_delta(self.S, K, T, self.r, self.q, s), 'contract': None, 'strike_changed': False}

    def mark(self, leg, d):
        T = (leg['exp'] - d).days / 365.0
        leg['iv'] = self.p.iv(leg['K'], T)
        leg['delta'] = -bs_put_delta(self.S, leg['K'], T, self.r, self.q, leg['iv'])
        leg['bar'] = None
        leg['src'] = 'model'
        p = bs_put(self.S, leg['K'], T, self.r, self.q, leg['iv'])
        return max(p, leg['K'] - self.S, 0.0) if self.floor else p

    def stress(self, leg, d, move):
        T = (leg['exp'] - d).days / 365.0
        p = bs_put(self.S * (1 - move), leg['K'], T, self.r, self.q, leg['iv'])
        return max(p, leg['K'] - self.S * (1 - move), 0.0) if self.floor else p


# ------------------------------------------------------------------ the simulator

def simulate(book, mkt, lo, hi, delta, rule, schedule='S1', run_id=''):
    """One run from a fresh $1M over sessions [lo, hi]. Returns (months, trades, daily, info)."""
    have = book.days()
    days = sorted(d for d in mkt.index if pd.Timestamp(lo) <= d <= pd.Timestamp(hi) and d in have)
    mult = 100.0 * book.scale
    mslip = MIN_SLIP / book.scale
    wk = pd.Series(days)
    entry_days = set(wk.groupby(wk.dt.to_period('W')).min())
    R = CAPITAL
    cum_real, peak_cum = 0.0, 0.0
    paused, ruined, trip_S = False, False, None
    streak = 0                          # consecutive losing closed trades (martingale / anti)
    open_pos, trades, daily = [], [], []
    mon = defaultdict(lambda: defaultdict(float))
    info = defaultdict(int)
    nid = 0
    vix_jump = mkt.vix_jump

    def slip(p):
        return max(SLIP * p, mslip)

    def value(pos):                     # cost to close per share at marks, before slippage
        v = sum(-l['side'] * l['mark'] for l in pos['legs'])
        if book.floor and len(pos['legs']) > 1 and any(l.get('src') == 'model' for l in pos['legs']):
            v = max(v, sum(-l['side'] * max(l['K'] - book.S, 0.0) for l in pos['legs']))   # amendment 4c
        return v

    chains = {}                         # chain id -> {'rolls', 'pnl', 'open'}

    def close(pos, d, why, raw_short=None, roll_reason='', chain_ends=True):
        """Buy back the short (at raw_short if an intraday level, else its mark) and sell the wing, + slippage.
        Returns the trade row (a roll fills its new_credit / net_roll_credit fields later)."""
        nonlocal R, cum_real, streak
        fills, cost = [], 0.0
        for l in pos['legs']:
            raw = raw_short if (raw_short is not None and l['side'] < 0) else l['mark']
            f = raw + slip(raw) if l['side'] < 0 else max(raw - slip(raw), 0.0)
            fills.append((l, raw, f))
            cost += f if l['side'] < 0 else -f
        fee = sum(FEE * f * mult * pos['qty'] for _, _, f in fills)
        pnl = (pos['credit'] - cost) * mult * pos['qty'] - pos['fee'] - fee
        R += pnl
        cum_real += pnl
        mk = d.strftime('%Y-%m')
        mon[mk]['net'] += pnl
        mon[mk]['cash'] -= cost * mult * pos['qty'] + fee
        streak = streak + 1 if pnl < 0 else (0 if pnl > 0 else streak)
        ch = chains[pos['chain']]
        ch['pnl'] += pnl
        ch['open'] = not chain_ends
        sh = pos['legs'][0]
        wing = pos['legs'][1] if len(pos['legs']) > 1 else None
        trades.append({
            'run': run_id, 'pos_id': pos['id'], 'entry_date': pos['entry'].date().isoformat(),
            'exit_date': d.date().isoformat(), 'exit_reason': why, 'expiration': sh['exp'].date().isoformat(),
            'short_contract': sh['contract'] or f"model P{sh['K']:g}", 'short_strike': sh['K'],
            'short_delta_entry': round(sh['delta0'], 4), 'short_entry_close': round(sh['px'], 4),
            'short_entry_fill': round(sh['fill'], 4), 'short_exit_close': round(sh['mark'], 4),
            'short_exit_raw': round(fills[0][1], 4), 'short_exit_fill': round(fills[0][2], 4),
            'short_exit_source': 'intraday_level' if raw_short is not None else sh.get('src', 'close'),
            'wing_contract': (wing['contract'] or f"model P{wing['K']:g}") if wing else '',
            'wing_strike': wing['K'] if wing else '', 'wing_entry_close': round(wing['px'], 4) if wing else '',
            'wing_entry_fill': round(wing['fill'], 4) if wing else '',
            'wing_exit_close': round(wing['mark'], 4) if wing else '',
            'wing_exit_fill': round(fills[1][2], 4) if wing else '',
            'wing_exit_source': wing.get('src', 'close') if wing else '',
            'units': pos['qty'], 'native_contracts_per_leg': int(pos['qty'] * book.scale),
            'net_credit': round(pos['credit'], 4), 'close_cost': round(cost, 4),
            'fees': round(pos['fee'] + fee, 2), 'pnl': round(pnl, 2), 'sizing_mult': pos['mult'],
            'chain_id': pos['chain'], 'leg_no': pos['leg_no'], 'roll_reason': roll_reason,
            'buyback': round(cost * mult * pos['qty'], 2), 'exit_fee': round(fee, 2), 'new_credit': '',
            'net_roll_credit': '', 'rolled_units': '', 'new_contract': '', 'strike_changed': '',
            'chain_credit_cum': round(ch['credit'], 2), 'chain_pnl_cum': round(ch['pnl'], 2)})
        return trades[-1]

    def req_of(pos):
        stressed = sum(-l['side'] * book.stress(l, d, PM_MOVE) for l in pos['legs'])
        return max(stressed - value(pos), 0.0) * mult * pos['qty']

    def equity():
        return R + sum((p['credit'] - value(p)) * mult * p['qty'] - p['fee'] for p in open_pos)

    def blocked(d):
        if paused:
            return 'dd_breaker'
        row = mkt.loc[d]
        if rule['filter'] == 'contango' and not math.isnan(row.vix3m) and row.vix >= row.vix3m:
            return 'contango'
        if rule['filter'] == 'vixjump':
            i = mkt.index.get_loc(d)
            if (vix_jump.iloc[max(i - 4, 0):i + 1] > 0.20).any():
                return 'vixjump'
        return None

    def open_new(d, qty_fn, why_tag):
        """Pick legs, size with qty_fn(unit), open. Returns the position or None."""
        nonlocal nid
        sh = book.select(d, delta)
        if sh is None:
            info['skip_no_contract'] += 1
            return None
        legs = [dict(sh, side=-1, mark=sh['px'], delta0=sh['delta'])]
        if rule['wing']:
            w = book.select(d, rule['wing'], exp=sh['exp'], below=sh['K'])
            if w is None:
                info['skip_no_wing'] += 1
                return None
            legs.append(dict(w, side=1, mark=w['px'], delta0=w['delta']))
        for l in legs:
            l['fill'] = l['px'] - slip(l['px']) if l['side'] < 0 else l['px'] + slip(l['px'])
        credit = sum(-l['side'] * l['fill'] for l in legs)
        if credit <= 0:
            info['skip_no_credit'] += 1
            return None
        probe = {'legs': legs, 'qty': 1}
        unit = req_of(probe)
        if unit <= 0:
            return None
        n, m = qty_fn(unit)
        if n < 1:
            info['skip_no_room'] += 1
            return None
        nid += 1
        fee = sum(FEE * l['fill'] * mult * n for l in legs)
        pos = {'id': nid, 'legs': legs, 'qty': n, 'credit': credit, 'fee': fee, 'entry': d, 'mult': m,
               'chain': nid, 'leg_no': 0, 'rolls': 0}
        chains[nid] = {'rolls': 0, 'pnl': 0.0, 'open': True, 'credit': credit * mult * n}
        open_pos.append(pos)
        mk = d.strftime('%Y-%m')
        mon[mk]['cash'] += credit * mult * n - fee
        mon[mk]['gross'] += legs[0]['fill'] * mult * n
        mon[mk]['net_credit'] += credit * mult * n
        mon[mk]['contracts'] += n
        info['entries_' + why_tag] += 1
        return pos

    def roll_open(d, old, row, E):
        nonlocal nid
        tgt = book.roll_target(d, old['legs'][0]['K'])
        if tgt is None:
            info['uroll_no_contract'] += 1
            row['roll_reason'] += ';no_contract_closed'
            return None
        if tgt['iv'] is None:                       # close below the model's range: keep the old leg's IV
            tgt['iv'] = old['legs'][0]['iv']
            T = (tgt['exp'] - d).days / 365.0
            tgt['delta'] = -bs_put_delta(book.S, tgt['K'], T, book.r, book.q, tgt['iv'])
        leg = dict(tgt, side=-1, mark=tgt['px'], delta0=tgt['delta'])
        leg['fill'] = leg['px'] - slip(leg['px'])
        if leg['fill'] <= 0:
            row['roll_reason'] += ';no_credit_closed'
            return None
        unit = req_of({'legs': [leg], 'qty': 1})
        room = CAP * E - sum(req_of(p) for p in open_pos)
        n = old['qty'] if unit <= 0 else int(min(old['qty'], max(room, 0.0) // unit))
        if n < 1:
            info['uroll_no_room'] += 1
            row['roll_reason'] += ';no_room_closed'
            return None
        if n < old['qty']:
            info['uroll_partial'] += 1
            row['roll_reason'] += f';partial_{n}_of_{old["qty"]}'
        nid += 1
        fee = FEE * leg['fill'] * mult * n
        ch = chains[old['chain']]
        ch['rolls'] += 1
        ch['open'] = True
        ch['credit'] += leg['fill'] * mult * n
        pos = {'id': nid, 'legs': [leg], 'qty': n, 'credit': leg['fill'], 'fee': fee, 'entry': d, 'mult': 1.0,
               'chain': old['chain'], 'leg_no': old['leg_no'] + 1, 'rolls': old['rolls'] + 1}
        open_pos.append(pos)
        new_credit = leg['fill'] * mult * n
        row.update({'new_credit': round(new_credit, 2), 'rolled_units': n, 'new_contract': leg['contract'] or
                    f"model P{leg['K']:g}", 'strike_changed': bool(tgt['strike_changed']),
                    'net_roll_credit': round(new_credit - row['buyback'] - row['exit_fee'] - fee, 2),
                    'chain_credit_cum': round(ch['credit'], 2)})
        info['uroll_rolls'] += 1
        info['uroll_strike_changed'] += bool(tgt['strike_changed'])
        mk = d.strftime('%Y-%m')
        mon[mk]['gross'] += new_credit
        mon[mk]['net_credit'] += new_credit
        mon[mk]['roll_credit'] += new_credit
        mon[mk]['cash'] += new_credit - fee
        mon[mk]['contracts'] += n
        mon[mk]['rolls'] += 1
        return nid

    for i, d in enumerate(days):
        book.day(d)
        vix = float(mkt.loc[d, 'vix'])
        mk = d.strftime('%Y-%m')
        m = mon[mk]
        m['vix_sum'] += vix
        m['n_days'] += 1
        # 1. marks, then exits at this close: stops, take profit, 21 DTE (close or roll)
        rolls, keep, urolls = [], [], []
        for pos in open_pos:
            for l in pos['legs']:
                l['mark'] = book.mark(l, d)
            v, c = value(pos), pos['credit']
            sh = pos['legs'][0]
            dte = (sh['exp'] - d).days
            naked = len(pos['legs']) == 1
            if rule['trigger'] == 'intraday' and naked and sh.get('bar') is not None:
                op, hi_, lo_ = sh['bar']
                op = op if op is not None and not math.isnan(op) else sh['mark']
                if rule['sl'] and hi_ >= rule['sl'] * c:
                    close(pos, d, 'stop_loss_intraday', raw_short=max(rule['sl'] * c, op))
                    continue
                if rule['tp'] and lo_ <= (1 - rule['tp']) * c:
                    close(pos, d, 'take_profit_intraday', raw_short=min((1 - rule['tp']) * c, op))
                    continue
            if rule['sl'] and v >= rule['sl'] * c:
                close(pos, d, 'stop_loss')
            elif rule['dstop'] and sh['delta'] >= rule['dstop']:
                close(pos, d, 'delta_stop')
            elif rule['tp'] and v <= (1 - rule['tp']) * c:
                close(pos, d, 'take_profit')
            elif dte <= 21 and rule['uroll'] and naked and v + slip(v) >= c:     # not profitable (amendment 3)
                if pos['rolls'] < MAX_ROLLS:
                    row = close(pos, d, 'dte21_unprofitable_roll', roll_reason='unprofitable_at_21dte',
                                chain_ends=False)
                    urolls.append((pos, row))
                else:
                    close(pos, d, 'dte21_max_rolls_closed')
            elif dte <= 21:
                close(pos, d, 'dte21' if rule['dte_mode'] == 'close' else 'dte21_roll')
                if rule['dte_mode'] == 'roll':
                    rolls.append(pos['qty'])
            else:
                keep.append(pos)
        open_pos = keep
        # 2. margin call: requirement > equity -> buy back, largest requirement first
        E = equity()
        req = sum(req_of(p) for p in open_pos)
        if open_pos and req > E:
            m['margin_calls'] += 1
            m['peak_margin'] = max(m['peak_margin'], req / max(E, 1.0))
            for pos in sorted(open_pos, key=req_of, reverse=True):
                if req <= equity() or equity() <= 0:
                    break
                req -= req_of(pos)
                open_pos.remove(pos)
                close(pos, d, 'margin_call')
            E = equity()
            req = sum(req_of(p) for p in open_pos)
        if E <= 0:
            ruined = True
            m['ruin'] = 1
        # 3. circuit breaker state from the cumulative mark-to-market P&L at this close
        cum_now = cum_real + sum((p['credit'] - value(p)) * mult * p['qty'] - p['fee'] for p in open_pos)
        peak_cum = max(peak_cum, cum_now)
        if rule['dd']:
            gap = peak_cum - cum_now
            if not paused and gap > rule['dd'] * CAPITAL:
                paused, trip_S = True, book.S
                info['breaker_trips'] += 1
            elif paused and (gap <= rule['dd'] * CAPITAL / 2 or book.S >= trip_S):
                paused = False   # P&L back within half the limit, or the underlying regained its trip-day close
        # 4. rolls (same quantity, up to the 35% cap), then the weekly entry
        if not ruined:
            for old, row in urolls:          # amendment 3: same strike, ~45 DTE, same units up to the 35% cap
                nid_roll = roll_open(d, old, row, E)
                if nid_roll is None:
                    chains[old['chain']]['open'] = False
        elif urolls:
            for old, row in urolls:
                chains[old['chain']]['open'] = False
        if not ruined:
            why = blocked(d)
            for q in rolls:
                if why:
                    info['roll_blocked_' + why] += 1
                    continue
                room = CAP * E - sum(req_of(p) for p in open_pos)
                open_new(d, lambda unit, q=q: (int(min(q, max(room, 0.0) // unit)), 1.0), 'roll')
            if d in entry_days:
                if why:
                    info['entry_blocked_' + why] += 1
                else:
                    tgt = min(r1.target_pct(schedule, vix), CAP) * E
                    cur = sum(req_of(p) for p in open_pos)

                    def qty_fn(unit):
                        base_budget = max(tgt / 3.0, unit)
                        if rule['sizing'] == 'mart':
                            mlt = 2.0 ** streak
                            budget = min(base_budget * mlt, CAP * E - cur)
                        elif rule['sizing'] == 'cap35':     # amendment 4a: martingale's cap, no doubling
                            mlt = 1.0
                            budget = min(base_budget, CAP * E - cur)
                        elif rule['sizing'] == 'anti':      # shrink, but never below one unit (amendment 2)
                            mlt = max(0.5 ** streak, 0.125)
                            budget = min(max(base_budget * mlt, unit), tgt - cur)
                        else:
                            mlt = 1.0
                            budget = min(base_budget, tgt - cur)
                        return int(max(budget, 0.0) // unit), mlt
                    open_new(d, qty_fn, 'weekly')
        # 5. end of day: margin use, notional, interest, month-end withdrawal
        E = equity()
        req = sum(req_of(p) for p in open_pos)
        util = req / E if E > 0 else math.inf
        m['peak_margin'] = max(m['peak_margin'], util)
        m['days_over_cap'] += util > CAP + 1e-9
        notional = sum(p['legs'][0]['K'] * mult * p['qty'] for p in open_pos)
        m['peak_notional'] = max(m['peak_notional'], notional / max(E, 1.0))
        nxt = days[i + 1] if i + 1 < len(days) else d + pd.Timedelta(days=1)
        m['interest'] += max(R, 0.0) * float(mkt.loc[d, 'r']) * (nxt - d).days / 365.0
        open_mtm = sum((p['credit'] - value(p)) * mult * p['qty'] - p['fee'] for p in open_pos)
        daily.append((d, cum_real + open_mtm, util, E))
        if i + 1 == len(days) or nxt.month != d.month:
            m['mtm_end'] = cum_real + open_mtm
            m['liab_end'] = sum(value(p) * mult * p['qty'] for p in open_pos)
            m['rolled_liab_end'] = sum(value(p) * mult * p['qty'] for p in open_pos if p['rolls'] > 0)
            m['rolled_open_end'] = sum(p['rolls'] > 0 for p in open_pos)
            m['margin_end'] = util
            R -= max(R - CAPITAL, 0.0)
        if ruined:
            break
    if open_pos and days:                # amendment 4b: debit open positions' buyback value (mark) in the last month
        last = mon[d.strftime('%Y-%m')]
        debit = sum(value(p) * mult * p['qty'] for p in open_pos)
        last['cash'] -= debit
        last['cash_end_debit'] += debit
    months, prev = [], 0.0
    for mk in sorted(mon):
        x = mon[mk]
        months.append({'month': mk, 'gross': x['gross'], 'net_credit': x['net_credit'], 'net': x['net'],
                       'mtm': x['mtm_end'] - prev, 'interest': x['interest'], 'peak_margin': x['peak_margin'],
                       'margin_calls': int(x['margin_calls']), 'days_over_cap': int(x['days_over_cap']),
                       'contracts': int(x['contracts']), 'peak_notional': x['peak_notional'],
                       'vix_avg': x['vix_sum'] / max(x['n_days'], 1), 'ruin': int(x.get('ruin', 0)),
                       'cash': x['cash'], 'roll_credit': x['roll_credit'], 'rolls': int(x['rolls']),
                       'liab_end': x['liab_end'], 'rolled_liab_end': x['rolled_liab_end'],
                       'rolled_open_end': int(x['rolled_open_end']), 'margin_end': x['margin_end'],
                       'cash_end_debit': x['cash_end_debit'], 'sessions': int(x['n_days']),
                       'partial': int(x['n_days'] < PARTIAL_SESSIONS)})
        prev = x['mtm_end']
    full_idx = [i for i, x in enumerate(months) if not x['partial']]
    for x in months:
        x['cash_carry'] = 0.0
    if months and months[-1]['partial'] and full_idx:
        # amendment 4b/4d: the stats stop at the last full month, so the cash view's buyback debit goes there too
        # (positions open at that month end, at their month-end marks), and is credited back in the partial month
        j = full_idx[-1]
        carry = months[j]['liab_end']
        months[j]['cash'] -= carry
        months[j]['cash_end_debit'] += carry
        months[-1]['cash'] += carry
        months[-1]['cash_carry'] = carry
    for c in chains.values():
        info[f"chains_rolled_{c['rolls']}"] += 1
        info['chains_closed_at_loss'] += (not c['open']) and c['pnl'] < 0
        info['chains_open_at_end'] += c['open']
    info['max_rolled_liab_month_end'] = round(max((x['rolled_liab_end'] for x in mon.values()), default=0.0), 2)
    return months, trades, daily, dict(info)


def summarize(months, trades, daily, include_partial=False):
    """Monthly statistics over full months only (amendment 4d); calls, ruin, notional and max DD over everything."""
    full = months if include_partial else [m for m in months if not m.get('partial')]
    s = r1.summarize(full, daily)
    s['margin_calls'] = sum(m['margin_calls'] for m in months)
    s['ruin'] = max((m['ruin'] for m in months), default=0)
    s['peak_notional'] = max((m['peak_notional'] for m in months), default=0.0)
    s['partial_months_excluded'] = len(months) - len(full)
    s['model_exits'] = sum(t.get('short_exit_source') == 'model' for t in trades)
    months = full
    s['trades'] = len(trades)
    s['win_rate'] = float(np.mean([t['pnl'] > 0 for t in trades])) if trades else math.nan
    s['worst_trade'] = min((t['pnl'] for t in trades), default=0.0)
    s['net_total'] = float(sum(m['net'] for m in months))
    cash = np.array([m['cash'] for m in months])
    s['cash_mean'], s['cash_med'] = float(cash.mean()), float(np.median(cash))
    s['cash_p10k'], s['cash_p15k'] = float((cash >= 1e4).mean()), float((cash >= 1.5e4).mean())
    s['econ_mean'] = s['mtm_mean']
    s['econ_med'] = float(np.median([m['mtm'] for m in months]))
    return s


# ------------------------------------------------------------------ drivers

def connect():
    from research._lake import connect as c
    return c('6GB')


class Out:
    """Appends runs to variants.csv / monthly.csv / trades.csv (rewritten per phase)."""

    def __init__(self, phase):
        self.phase = phase
        self.v, self.m, self.t = [], [], []

    def add(self, run_id, key, months, trades, daily, info):
        s = summarize(months, trades, daily)
        self.v.append({'run': run_id, 'phase': self.phase, **key, **s,
                       'info': json.dumps(info, sort_keys=True)})
        for x in months:
            self.m.append({'run': run_id, 'phase': self.phase, **key, **x})
        self.t.extend({'phase': self.phase, **t} for t in trades)
        return s

    def write(self):
        for name, rows in (('variants', self.v), ('monthly', self.m), ('trades', self.t)):
            fn = HERE / f'{name}.csv'
            old = pd.read_csv(fn) if fn.exists() else pd.DataFrame()
            if len(old) and 'phase' in old:
                old = old[old.phase != self.phase]
            new = pd.concat([old, pd.DataFrame(rows)], ignore_index=True)
            new.to_csv(fn, index=False, float_format='%.4f')


def log(run_id, s):
    print(f"{run_id:<44} n={s['months']:>2} net {s['net_mean']:>9,.0f} med {s['net_med']:>9,.0f} "
          f"p10 {s['p10k']:.2f} p15 {s['p15k']:.2f} worst {s['worst_month']:>9,.0f} dd {s['max_dd']:>9,.0f} "
          f"pk {s['peak_margin']:.2f} calls {s['margin_calls']} tr {s['trades']}", flush=True)


def ok(s):
    return s['max_dd'] > -0.20 * CAPITAL and s['margin_calls'] == 0 and not s['ruin']


def rank_key(row):
    return (not ok(row), -row['net_mean'], n_changes(row['variant']), row['delta'])


def phase_regress(a):
    """The base rule on 2024-02-01..2026-12-03 must reproduce round 1's engine A SPY S1 rows."""
    db = connect()
    mkt = load_market(db)
    chain = load_chain(db, 'SPY', *FULL)
    book = RealBook(chain, 'SPY', floor=False)        # round 1 has no intrinsic floor (amendment 4c)
    floored = RealBook(chain, 'SPY')
    db.close()
    r1s = pd.read_csv(ROOT / 'research' / 'spx_put_income' / 'summary.csv')
    r1s = r1s[(r1s.engine == 'A') & (r1s.underlying == 'SPY') & (r1s.schedule == 'S1')].set_index('delta')
    bad = 0
    for dl in ALL_DELTAS:
        months, trades, daily, info = simulate(book, mkt, *FULL, dl, rule_of('base'))
        s = summarize(months, trades, daily, include_partial=True)
        mo2, tr2, da2, _ = simulate(floored, mkt, *FULL, dl, rule_of('base'))
        s2 = summarize(mo2, tr2, da2, include_partial=True)
        print(f"    with the intrinsic floor: net {s2['net_mean']:,.2f} ({s2['net_mean'] - s['net_mean']:+,.2f}), "
              f"max DD {s2['max_dd']:,.2f}; exits at a model price {s2['model_exits']}")
        ref = r1s.loc[int(round(dl * 100))]
        same = all(abs(s[k] - ref[k]) < 0.01 for k in ('net_mean', 'gross_mean', 'max_dd', 'worst_month'))
        bad += not same
        print(f"{int(dl * 100):>2}Δ net {s['net_mean']:,.2f} vs round 1 {ref.net_mean:,.2f}; "
              f"gross {s['gross_mean']:,.2f} "
              f"vs {ref.gross_mean:,.2f}; max DD {s['max_dd']:,.2f} vs {ref.max_dd:,.2f}: "
              f"{'identical' if same else 'DIFFERENT'}")
    print('regression', 'OK' if not bad else f'FAILED ({bad})')
    return bad


def train_run(book, mkt, out, name, dl, rows):
    rid = f'A-SPY|TRAIN|{int(dl * 100):02d}|{name}'
    months, trades, daily, info = simulate(book, mkt, *TRAIN, dl, rule_of(name), run_id=rid)
    s = out.add(rid, {'engine': 'A', 'underlying': 'SPY', 'window': 'TRAIN', 'delta': int(round(dl * 100)),
                      'variant': name, 'candidate': '@' not in name and name not in CONTROLS}, months, trades,
                     daily, info)
    log(rid, s)
    rows.append({'variant': name, 'delta': int(round(dl * 100)), **s})
    return s


def phase_train(a):
    db = connect()
    mkt = load_market(db)
    book = RealBook(load_chain(db, 'SPY', *TRAIN), 'SPY')
    db.close()
    out, rows = Out('train'), []
    for dl in ALL_DELTAS:
        train_run(book, mkt, out, 'base', dl, rows)
    for dl in MENU_DELTAS:
        for name in SINGLES:
            if name in ('base', 'uroll') or (name == 'w10' and dl <= 0.10) or (name == 'w05' and dl <= 0.05):
                continue
            train_run(book, mkt, out, name, dl, rows)
        for name in INTRADAY:
            train_run(book, mkt, out, name + '@intraday', dl, rows)
    # combinations: best 2 profit-taking x best 2 stops x the better entry defense, per delta (PLAN)
    combos = {}
    for dl in MENU_DELTAS:
        d100 = int(round(dl * 100))
        fam = {r['variant']: r for r in rows if r['delta'] == d100}
        tps = sorted(TP_FAMILY, key=lambda n: rank_key(fam[n]))[:2]
        sls = sorted(STOP_FAMILY, key=lambda n: rank_key(fam[n]))[:2]
        flt = sorted(FILTER_FAMILY, key=lambda n: rank_key(fam[n]))[0]
        combos[d100] = {'tp': tps, 'stop': sls, 'filter': flt}
        for tp in tps:
            for sl in sls:
                name = '+'.join(x for x in (tp, sl, flt) if x != 'base')
                train_run(book, mkt, out, name, dl, rows)
    out.write()
    cand = [r for r in rows if '@' not in r['variant'] and r['variant'] not in CONTROLS]
    top = sorted(cand, key=rank_key)[0]
    pick = next(r for r in cand if (r['variant'], r['delta']) == PICK_FIXED)
    res = {'variant': pick['variant'], 'delta': pick['delta'], 'constraints_met': ok(pick),
           'train_net_mean': pick['net_mean'], 'train_max_dd': pick['max_dd'], 'combos_chosen': combos,
           'candidates': len(cand), 'n_runs': len(rows), 'n_constraint_ok': sum(ok(r) for r in cand),
           'note': 'pick fixed to the pre-registered first-pass pick (PLAN amendment 4); top_now = what the ranking '
                   'gives on this rerun', 'top_now': {'variant': top['variant'], 'delta': top['delta'],
                                                      'train_net_mean': top['net_mean'], 'ok': ok(top)}}
    (HERE / 'pick.json').write_text(json.dumps(res, indent=1) + '\n')
    print(json.dumps(res, indent=1))


def phase_holdout(a):
    pick = json.loads((HERE / 'pick.json').read_text())
    dl = pick['delta'] / 100
    db = connect()
    mkt = load_market(db)
    books = {'SPY': RealBook(load_chain(db, 'SPY', *HOLDOUT), 'SPY'),
             'SPX': RealBook(load_chain(db, 'SPX', *SPX_WIN), 'SPX')}
    db.close()
    out = Out('holdout')
    runs = [('SPY', HOLDOUT, pick['variant'], 'pick'), ('SPY', HOLDOUT, 'base', 'control'),
            ('SPY', HOLDOUT, 'mart', 'control'), ('SPY', HOLDOUT, 'anti', 'control'),
            ('SPY', HOLDOUT, 'cap35', 'control'),
            ('SPX', SPX_WIN, pick['variant'], 'pick'), ('SPX', SPX_WIN, 'base', 'control'),
            ('SPX', SPX_WIN, 'cap35', 'control')]
    seen = set()
    for und, win, name, role in runs:
        if (und, name) in seen:
            continue
        seen.add((und, name))
        rid = f'A-{und}|HOLDOUT|{pick["delta"]:02d}|{name}'
        months, trades, daily, info = simulate(books[und], mkt, *win, dl, rule_of(name), run_id=rid)
        s = out.add(rid, {'engine': 'A', 'underlying': und, 'window': 'HOLDOUT' if und == 'SPY' else 'HOLDOUT_SPX',
                          'delta': pick['delta'], 'variant': name, 'candidate': role}, months, trades, daily, info)
        log(rid, s)
    out.write()


def phase_stress(a):
    """Model appendix: the pick, base, mart, anti at the pick's delta on three crash windows + rolling years."""
    pick = json.loads((HERE / 'pick.json').read_text())
    dl = pick['delta'] / 100
    db = connect()
    mkt = load_market(db)
    db.close()
    coef = json.loads((ROOT / 'research' / 'spx_put_income' / 'skew_fit.json').read_text())['coef']
    book = ModelBook(mkt, coef)
    names = list(dict.fromkeys([pick['variant'], 'base', 'cap35', 'mart', 'anti']))
    wins = {'2008': ('2008-07-01', '2009-06-30', '2008-10'), '2020': ('2020-01-02', '2020-12-31', '2020-03'),
            '2022': ('2022-01-03', '2022-12-30', None)}
    out, rows = Out('stress'), []
    for name in names:
        for wn, (lo, hi, crash) in wins.items():
            rid = f'B-SPX|STRESS{wn}|{pick["delta"]:02d}|{name}'
            months, trades, daily, info = simulate(book, mkt, lo, hi, dl, rule_of(name), run_id=rid)
            s = out.add(rid, {'engine': 'B', 'underlying': 'SPX', 'window': 'STRESS' + wn, 'delta': pick['delta'],
                              'variant': name, 'candidate': 'appendix'}, months, trades, daily, info)
            mm = {x['month']: x for x in months}
            cm = crash or min(mm, key=lambda k: mm[k]['net'])
            rows.append({'kind': 'window', 'variant': name, 'window': wn, 'crash_month': cm,
                         'crash_month_net': mm[cm]['net'], 'window_net': s['net_total'], 'max_dd': s['max_dd'],
                         'margin_calls': s['margin_calls'], 'ruin': s['ruin'], 'peak_margin': s['peak_margin']})
            log(rid, s)
        starts = pd.date_range('2000-01-01', '2025-10-01', freq='QS')
        res = []
        for st in starts:
            months, trades, daily, info = simulate(book, mkt, st, st + pd.DateOffset(years=1) - pd.Timedelta(days=1),
                                                   dl, rule_of(name))
            s = summarize(months, trades, daily)
            res.append(s)
        rows.append({'kind': 'rolling', 'variant': name, 'window': '2000Q1-2025Q4 (12m starts)', 'n': len(res),
                     'p_margin_call': np.mean([r['margin_calls'] > 0 for r in res]),
                     'p_dd20': np.mean([r['max_dd'] < -0.20 * CAPITAL for r in res]),
                     'p_dd50': np.mean([r['max_dd'] < -0.50 * CAPITAL for r in res]),
                     'p_ruin': np.mean([r['ruin'] > 0 for r in res]),
                     'worst_12m_net': min(r['net_total'] for r in res),
                     'mean_monthly_net': np.mean([r['net_mean'] for r in res])})
        print(rows[-1], flush=True)
    out.write()
    pd.DataFrame(rows).to_csv(HERE / 'stress.csv', index=False, float_format='%.4f')


def uroll_variants():
    """Amendment 3: per menu delta, uroll, uroll + the best TRAIN single stop / profit-take, uroll + mart."""
    v = pd.read_csv(HERE / 'variants.csv')
    v = v[(v.phase == 'train') & (v.window == 'TRAIN')]
    out = []
    for dl in MENU_DELTAS:
        d100 = int(round(dl * 100))
        rows = [dict(r._asdict()) for r in v[(v.delta == d100) & v.variant.isin(UROLL_BEST_FROM)].itertuples()]
        best = sorted(rows, key=rank_key)[0]['variant']
        out += [(dl, 'uroll'), (dl, 'uroll+' + best), (dl, 'uroll+mart'), (dl, 'uroll+cap35')]
    return out


def chain_stats(info):
    return {k: info.get(k, 0) for k in ('chains_rolled_0', 'chains_rolled_1', 'chains_rolled_2', 'chains_rolled_3',
                                        'chains_closed_at_loss', 'chains_open_at_end', 'uroll_rolls',
                                        'uroll_strike_changed', 'uroll_partial', 'uroll_no_room',
                                        'max_rolled_liab_month_end')}


def phase_roll(a):
    """Amendment 3 on real prices: TRAIN and HOLDOUT (SPY x10), SPX direct for uroll at 16 delta."""
    vs = uroll_variants()
    db = connect()
    mkt = load_market(db)
    books = {'TRAIN': RealBook(load_chain(db, 'SPY', *TRAIN), 'SPY'),
             'HOLDOUT': RealBook(load_chain(db, 'SPY', *HOLDOUT), 'SPY'),
             'HOLDOUT_SPX': RealBook(load_chain(db, 'SPX', *SPX_WIN), 'SPX')}
    db.close()
    wins = {'TRAIN': TRAIN, 'HOLDOUT': HOLDOUT, 'HOLDOUT_SPX': SPX_WIN}
    out, rows = Out('roll'), []
    runs = [(w, dl, n) for w in ('TRAIN', 'HOLDOUT') for dl, n in vs] + [('HOLDOUT_SPX', 0.16, 'uroll')]
    for w, dl, name in runs:
        und = 'SPX' if w == 'HOLDOUT_SPX' else 'SPY'
        rid = f'A-{und}|{w.split("_")[0]}|{int(round(dl * 100)):02d}|{name}'
        months, trades, daily, info = simulate(books[w], mkt, *wins[w], dl, rule_of(name), run_id=rid)
        s = out.add(rid, {'engine': 'A', 'underlying': und, 'window': w, 'delta': int(round(dl * 100)),
                          'variant': name, 'candidate': 'roll_family'}, months, trades, daily, info)
        log(rid, s)
        print('   ', chain_stats(info), flush=True)
    out.write()


def phase_rollstress(a):
    """Amendment 3, model appendix: the nine roll variants on the crash windows and the 104 rolling starts."""
    db = connect()
    mkt = load_market(db)
    db.close()
    coef = json.loads((ROOT / 'research' / 'spx_put_income' / 'skew_fit.json').read_text())['coef']
    book = ModelBook(mkt, coef)
    wins = {'2008': ('2008-07-01', '2009-06-30', '2008-10'), '2020': ('2020-01-02', '2020-12-31', '2020-03'),
            '2022': ('2022-01-03', '2022-12-30', None)}
    out, rows = Out('roll_stress'), []
    for dl, name in uroll_variants():
        d100 = int(round(dl * 100))
        for wn, (lo, hi, crash) in wins.items():
            rid = f'B-SPX|STRESS{wn}|{d100:02d}|{name}'
            months, trades, daily, info = simulate(book, mkt, lo, hi, dl, rule_of(name), run_id=rid)
            s = out.add(rid, {'engine': 'B', 'underlying': 'SPX', 'window': 'STRESS' + wn, 'delta': d100,
                              'variant': name, 'candidate': 'appendix'}, months, trades, daily, info)
            mm = {x['month']: x for x in months}
            cm = crash or min(mm, key=lambda k_: mm[k_]['net'])
            x = mm[cm]
            rows.append({'kind': 'window', 'delta': d100, 'variant': name, 'window': wn, 'crash_month': cm,
                         'crash_month_net': x['net'], 'crash_month_cash': x['cash'], 'crash_month_econ': x['mtm'],
                         'crash_month_end_rolled_liab': x['rolled_liab_end'], 'crash_month_end_liab': x['liab_end'],
                         'crash_month_peak_margin': x['peak_margin'], 'window_net': s['net_total'],
                         'window_cash': float(sum(m_['cash'] for m_ in months)), 'max_dd': s['max_dd'],
                         'margin_calls': s['margin_calls'], 'ruin': s['ruin'], 'peak_margin': s['peak_margin'],
                         **chain_stats(info)})
            log(rid, s)
        res = []
        for st in pd.date_range('2000-01-01', '2025-10-01', freq='QS'):
            months, trades, daily, info = simulate(book, mkt, st, st + pd.DateOffset(years=1) - pd.Timedelta(days=1),
                                                   dl, rule_of(name))
            res.append(summarize(months, trades, daily))
        rows.append({'kind': 'rolling', 'delta': d100, 'variant': name, 'window': '2000Q1-2025Q4 (12m starts)',
                     'n': len(res), 'p_margin_call': np.mean([r['margin_calls'] > 0 for r in res]),
                     'p_dd20': np.mean([r['max_dd'] < -0.20 * CAPITAL for r in res]),
                     'p_dd50': np.mean([r['max_dd'] < -0.50 * CAPITAL for r in res]),
                     'p_ruin': np.mean([r['ruin'] > 0 for r in res]),
                     'worst_12m_net': min(r['net_total'] for r in res),
                     'mean_monthly_net': np.mean([r['net_mean'] for r in res]),
                     'mean_monthly_cash': np.mean([r['cash_mean'] for r in res])})
        print(rows[-1], flush=True)
    out.write()
    pd.DataFrame(rows).to_csv(HERE / 'stress_roll.csv', index=False, float_format='%.4f')


def k(v):
    return 'n/a' if pd.isna(v) else f'{v / 1000:,.1f}k'


def phase_report(a):
    v = pd.read_csv(HERE / 'variants.csv')
    cols = '| run | realized mean | realized med | cash mean | economic mean | gross mean | P(≥10k) | P(≥15k) | ' \
           'T12≥10k | losing | worst month | max DD | peak margin | calls | trades | ok |'
    for ph, g in v.groupby('phase', sort=False):
        print(f'\n#### {ph}\n\n{cols}\n|' + '---|' * 16)
        for r in g.itertuples(index=False):
            t12 = 'n/a' if pd.isna(r.t12_p10k) else f'{r.t12_p10k:.0%}'
            print(f'| {r.run} | {k(r.net_mean)} | {k(r.net_med)} | {k(r.cash_mean)} | {k(r.econ_mean)} | '
                  f'{k(r.gross_mean)} | {r.p10k:.0%} | {r.p15k:.0%} | {t12} | {r.losing:.0%} | {k(r.worst_month)} | '
                  f'{k(r.max_dd)} | {r.peak_margin:.0%} | {int(r.margin_calls)} | {int(r.trades)} | '
                  f'{"yes" if ok(r._asdict()) else "no"} |')
    for fn in ('stress.csv', 'stress_roll.csv'):
        if (HERE / fn).exists():
            print(f'\n#### {fn}\n')
            print(pd.read_csv(HERE / fn).round(3).to_string(index=False))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cmd', choices=['regress', 'train', 'holdout', 'stress', 'roll', 'rollstress', 'report'])
    a = ap.parse_args()
    r = {'regress': phase_regress, 'train': phase_train, 'holdout': phase_holdout, 'stress': phase_stress,
         'roll': phase_roll, 'rollstress': phase_rollstress, 'report': phase_report}[a.cmd](a)
    sys.exit(1 if a.cmd == 'regress' and r else 0)
