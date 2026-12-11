"""SPX short-put income study: one rule simulator, two pricers (PLAN.md).

    # from the repo root of a checkout (read-only lake; ~2-4 min for everything)
    .venv/bin/python research/spx_put_income/sim.py all          # every engine/cell/window -> monthly.csv, summary.csv
    .venv/bin/python research/spx_put_income/sim.py report       # the README tables from summary.csv / monthly.csv
    .venv/bin/python research/spx_put_income/sim.py optlab-mode  # the simulator in Optlab's constant sizing, then
    .venv/bin/python research/spx_put_income/sim.py optlab-compare SPX.json SPY.json   # vs Optlab (README "Rerun")

Engine B (model): SPX and VIX closes 2000-2026 from lake.market_regime_daily, Black-Scholes with r = 1M bill,
q = trailing SPY dividends x 10 / SPX, IV = VIX x the skew model in skew_fit.json (calibrate.py).
Engine A (real): each contract's daily close, IV and delta from lake.option_greeks_daily (volume from
option_bars_clean); SPY 2024-02..2026-12 in SPX-equivalent units (10 SPY contracts) and SPX 2026-03..2026-12.
Both run the same rule: weekly ~45 DTE entries at a target delta, 50% take profit or close at 21 DTE, VIX-step
target PM requirement (S1/S2) under a 35% cap, PM requirement = loss on a pm_move fall at today's IV, margin calls
liquidate largest requirement first, realized balance above $1M withdrawn monthly (the income).
"""
import argparse
import csv
import json
import math
import sys
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

CAPITAL = 1_000_000.0
CAP = 0.35
DELTAS = [0.04, 0.08, 0.12, 0.16, 0.20, 0.25, 0.32]
SCHEDULES = {'S1': [(15, 0.20), (20, 0.25), (30, 0.30), (math.inf, 0.35)],
             'S2': [(15, 0.10), (20, 0.15), (30, 0.20), (math.inf, 0.25)]}
WINDOWS = {'TRAIN': ('2000-01-03', '2012-12-31'), 'HOLDOUT': ('2013-01-02', '2023-12-29'),
           'OVERLAP': ('2024-01-02', '2026-12-03')}
A_WINDOWS = {'SPY': ('2024-02-01', '2026-12-03'), 'SPX': ('2026-03-02', '2026-12-03')}
TP, EXIT_DTE, TARGET_DTE, DTE_LO, DTE_HI = 0.50, 21, 45, 35, 55
SLIP, MIN_SLIP, FEE = 0.02, 0.05, 0.01      # MIN_SLIP in SPX-equivalent $ per share


# ------------------------------------------------------------------ Black-Scholes (scalar; few positions per day)

def ncdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_put(S, K, T, r, q, s):
    T = max(T, 0.5 / 365)
    s = max(s, 1e-4)
    d1 = (math.log(S / K) + (r - q + 0.5 * s * s) * T) / (s * math.sqrt(T))
    d2 = d1 - s * math.sqrt(T)
    return K * math.exp(-r * T) * ncdf(-d2) - S * math.exp(-q * T) * ncdf(-d1)


def bs_put_delta(S, K, T, r, q, s):
    T = max(T, 0.5 / 365)
    d1 = (math.log(S / K) + (r - q + 0.5 * s * s) * T) / (s * math.sqrt(T))
    return -math.exp(-q * T) * ncdf(-d1)


# ------------------------------------------------------------------ data (read-only lake)

def load_market(db):
    m = pd.DataFrame(db.execute("""
        SELECT m.trade_date, m.spx, m.vix, r.short_rate
        FROM lake.market_regime_daily m LEFT JOIN lake.rates_daily r USING (trade_date)
        WHERE m.spx IS NOT NULL AND m.vix IS NOT NULL ORDER BY 1""").fetchall(),
        columns=['d', 'spx', 'vix', 'r'])
    m['d'] = pd.to_datetime(m.d)
    m['r'] = m.r.astype(float).ffill().fillna(0.0)
    dv = pd.DataFrame(db.execute("SELECT ex_date, amount FROM lake.dividends_clean WHERE symbol = 'SPY' "
                                 "ORDER BY 1").fetchall(), columns=['ex', 'amt'])
    ex = pd.to_datetime(dv.ex).to_numpy()
    cum = np.concatenate([[0.0], np.cumsum(dv.amt.astype(float).to_numpy())])
    dd = m.d.to_numpy()
    hi = np.searchsorted(ex, dd, side='right')
    lo = np.searchsorted(ex, dd - np.timedelta64(365, 'D'), side='right')
    m['q'] = (cum[hi] - cum[lo]) * 10.0 / m.spx       # SPY trailing dividends x 10 / SPX
    return m.set_index('d')


def load_chain(db, ticker, lo, hi):
    lo_c, hi_c = (ticker + '0', ticker + ':') if ticker != 'SPX' else ('SPX', 'SPXZ')   # SPX, SPXW, SPXO roots
    rows = db.execute(f"""
        WITH g AS (
          SELECT contract, trade_date, expiration, strike, close, spot, r, q, iv, delta, dte
          FROM lake.option_greeks_daily
          WHERE ticker = '{ticker}' AND kind = 'P' AND trade_date BETWEEN DATE '{lo}' AND DATE '{hi}'
            AND dte BETWEEN 5 AND 60 AND strike BETWEEN spot * 0.4 AND spot * 1.15),
        b AS (
          SELECT contract, session_date AS trade_date, volume FROM lake.option_bars_clean
          WHERE contract >= '{lo_c}' AND contract < '{hi_c}' AND ticker = '{ticker}' AND kind = 'P'
            AND bar_date BETWEEN DATE '{lo}' - 7 AND DATE '{hi}' + 7
            AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND dte_days BETWEEN 5 AND 60)
        SELECT g.*, coalesce(b.volume, 0) AS volume FROM g LEFT JOIN b USING (contract, trade_date)
        ORDER BY trade_date, expiration, strike""").fetchall()
    c = pd.DataFrame(rows, columns=['contract', 'd', 'exp', 'K', 'close', 'spot', 'r', 'q', 'iv', 'delta', 'dte',
                                    'volume'])
    c['d'] = pd.to_datetime(c.d)
    c['exp'] = pd.to_datetime(c.exp)
    return c


# ------------------------------------------------------------------ pricers

class ModelPricer:
    """Engine B: SPX index, BS with the VIX-scaled skew model."""
    scale, name = 1.0, 'B'

    def __init__(self, mkt, coef):
        self.m, self.c = mkt, coef

    def day(self, d):
        row = self.m.loc[d]
        self.S, self.v, self.r, self.q = float(row.spx), float(row.vix) / 100.0, float(row.r), float(row.q)

    def iv(self, K, T, S=None):
        S = self.S if S is None else S
        c, v = self.c, self.v
        F = S * math.exp((self.r - self.q) * T)
        x = max(min(math.log(K / F) / (v * math.sqrt(max(T, 1 / 365))), 3.0), -6.0)
        L = math.log(v / 0.20)
        tau = math.log(min(max(T * 365, 5), 70) / 30.0)
        ratio = c[0] + c[1] * x + c[2] * x * x + c[3] * L + c[4] * x * L + c[5] * tau
        return v * min(max(ratio, 0.4), 3.0)

    def select(self, d, delta):
        T = TARGET_DTE / 365.0
        lo, hi = self.S * 0.3, self.S * 1.2
        for _ in range(60):
            K = 0.5 * (lo + hi)
            if -bs_put_delta(self.S, K, T, self.r, self.q, self.iv(K, T)) < delta:
                lo = K
            else:
                hi = K
        K = max(5.0, round(K / 5.0) * 5.0)
        s = self.iv(K, T)
        return {'K': K, 'exp': d + pd.Timedelta(days=TARGET_DTE), 'px': bs_put(self.S, K, T, self.r, self.q, s),
                'iv': s, 'delta': -bs_put_delta(self.S, K, T, self.r, self.q, s), 'contract': None}

    def mark(self, pos, d):
        T = (pos['exp'] - d).days / 365.0
        s = self.iv(pos['K'], T)
        pos['iv'] = s
        return bs_put(self.S, pos['K'], T, self.r, self.q, s)

    def stress(self, pos, d, move):
        T = (pos['exp'] - d).days / 365.0
        return bs_put(self.S * (1 - move), pos['K'], T, self.r, self.q, pos['iv'])


class RealPricer:
    """Engine A: real daily closes per contract (SPY scaled x10 to SPX-equivalent units, or SPX)."""
    name = 'A'

    def __init__(self, chain, ticker, model=None):
        self.ticker = ticker
        self.scale = 10.0 if ticker == 'SPY' else 1.0
        self.by_day = {d: g for d, g in chain.groupby('d')}
        self.bar = {(r.contract, r.d): (r.close, r.iv) for r in chain.itertuples(index=False)}
        u = chain.groupby('d').agg(S=('spot', 'first'), r=('r', 'median'), q=('q', 'median'))
        self.u = u
        self.model = model          # ModelPricer for the entry-premium comparison (model at the real K, exp)
        self.entry_cmp = []

    def day(self, d):
        if d in self.u.index:
            row = self.u.loc[d]
            self.S, self.r, self.q = float(row.S), float(row.r), float(row.q)
        if self.model is not None:
            self.model.day(d)

    def select(self, d, delta):
        g = self.by_day.get(d)
        if g is None:
            return None
        g = g[(g.volume >= 10) & g.iv.notna() & g.dte.between(DTE_LO, DTE_HI)]
        if not len(g):
            return None
        exps = g.groupby('exp').dte.first()
        exp = exps.index[np.lexsort((exps.index.values, (exps - TARGET_DTE).abs().values))[0]]
        e = g[g.exp == exp]
        i = (-e.delta - delta).abs().idxmin()
        row = e.loc[i]
        if abs(-row.delta - delta) > max(0.02, 0.25 * delta):
            return None
        out = {'K': float(row.K), 'exp': row.exp, 'px': float(row.close), 'iv': float(row.iv),
               'delta': float(-row.delta), 'contract': row.contract}
        if self.model is not None:          # model premium at the same strike/expiry, in index terms
            T = (row.exp - d).days / 365.0
            miv = self.model.iv(out['K'], T, S=self.S)
            mp = bs_put(self.S, out['K'], T, self.r, self.q, miv)
            self.entry_cmp.append({'d': d, 'delta': delta, 'real': out['px'], 'model': mp,
                                   'real_iv': out['iv'], 'model_iv': miv})
        return out

    def mark(self, pos, d):
        b = self.bar.get((pos['contract'], d))
        if b is not None:
            if b[1] is not None and not math.isnan(b[1]):
                pos['iv'] = b[1]
            return float(b[0])
        T = (pos['exp'] - d).days / 365.0
        return bs_put(self.S, pos['K'], T, self.r, self.q, pos['iv'])

    def stress(self, pos, d, move):
        T = (pos['exp'] - d).days / 365.0
        return bs_put(self.S * (1 - move), pos['K'], T, self.r, self.q, pos['iv'])


# ------------------------------------------------------------------ the rule

def target_pct(schedule, vix):
    if isinstance(schedule, float):
        return schedule
    for hi, pct in SCHEDULES[schedule]:
        if vix < hi:
            return pct
    return CAP


def simulate(pricer, mkt, lo, hi, delta, schedule='S1', pm_move=0.15, mode='rule', min_slip=MIN_SLIP):
    """Run the rule on sessions [lo, hi]. mode 'rule' = PLAN sizing; 'optlab' = Optlab's bp_pct sizing (schedule is
    then the constant bp_pct), for the cross-check. Returns (months, trades, daily)."""
    days = [d for d in mkt.index if pd.Timestamp(lo) <= d <= pd.Timestamp(hi)]
    if isinstance(pricer, RealPricer):
        days = [d for d in days if d in pricer.u.index]
    mult = 100.0 * pricer.scale
    mslip = min_slip / pricer.scale
    weeks = pd.Series(days).groupby(pd.Series(days).dt.to_period('W')).min()
    entry_days = set(weeks)
    R, wd = CAPITAL, 0.0                 # realized balance; cumulative withdrawals
    cum_real = 0.0
    open_pos, trades, daily = [], [], []
    mon = defaultdict(lambda: defaultdict(float))
    ruined, nid = False, 0

    def slip(p):
        return max(SLIP * p, mslip)

    def close(pos, d, p, why):
        nonlocal R, cum_real
        fill = p + slip(p)
        fee = FEE * fill * mult * pos['qty']
        pnl = (pos['fill'] - fill) * mult * pos['qty'] - pos['fee'] - fee
        R += pnl
        cum_real += pnl
        mk = d.strftime('%Y-%m')
        mon[mk]['net'] += pnl
        mon[mk]['closed'] += 1
        trades.append({'id': pos['id'], 'entry': pos['entry'].date().isoformat(), 'exit': d.date().isoformat(),
                       'why': why, 'K': pos['K'], 'exp': pos['exp'].date().isoformat(), 'qty': pos['qty'],
                       'entry_px': pos['px'], 'exit_px': p, 'pnl': pnl, 'contract': pos['contract'],
                       'delta': pos['delta']})

    for i, d in enumerate(days):
        pricer.day(d)
        vix = float(mkt.loc[d, 'vix'])
        mk = d.strftime('%Y-%m')
        m = mon[mk]
        m['vix_sum'] += vix
        m['n_days'] += 1
        # 1. marks and exits
        keep = []
        for pos in open_pos:
            p = pricer.mark(pos, d)
            pos['mark'] = p
            dte = (pos['exp'] - d).days
            if p <= TP * pos['fill']:
                close(pos, d, p, 'tp')
            elif dte <= EXIT_DTE:
                close(pos, d, p, 'dte')
            else:
                keep.append(pos)
        open_pos = keep

        def req_of(pos):
            return max(pricer.stress(pos, d, pm_move) - pos['mark'], 0.0) * mult * pos['qty']

        def equity():
            return R + sum((pos['fill'] - pos['mark']) * mult * pos['qty'] - pos['fee'] for pos in open_pos)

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
                close(pos, d, pos['mark'], 'margin_call')
            E = equity()
            req = sum(req_of(p) for p in open_pos)
        if E <= 0:
            ruined = True
            m['ruin'] = 1
        # 3. entries
        if d in entry_days and not ruined:
            pick = pricer.select(d, delta)
            if pick is not None and pick['px'] > mslip:
                probe = {'K': pick['K'], 'exp': pick['exp'], 'iv': pick['iv'], 'mark': pick['px'], 'qty': 1}
                unit = req_of(probe)
                fill = pick['px'] - slip(pick['px'])
                if unit > 0 and fill > 0:
                    if mode == 'optlab':
                        n = int(min(target_pct(schedule, vix) * E, CAP * E - req) // unit)
                    else:
                        tgt = min(target_pct(schedule, vix), CAP) * E
                        room = tgt - req
                        n = int(max(min(room, max(tgt / 3.0, unit)), 0.0) // unit)
                    if n >= 1:
                        nid += 1
                        fee = FEE * fill * mult * n
                        open_pos.append({'id': nid, 'K': pick['K'], 'exp': pick['exp'], 'iv': pick['iv'],
                                         'px': pick['px'], 'fill': fill, 'fee': fee, 'qty': n, 'mark': pick['px'],
                                         'entry': d, 'contract': pick['contract'], 'delta': pick['delta']})
                        m['gross'] += fill * mult * n
                        m['contracts'] += n
                        m['entries'] += 1
                        req += unit * n
        # 4. end of day: equity, margin use, interest, month-end withdrawal
        E = equity()
        req = sum(req_of(p) for p in open_pos)
        util = req / E if E > 0 else math.inf
        m['peak_margin'] = max(m['peak_margin'], util)
        m['days_over_cap'] += util > CAP + 1e-9
        notional = sum(p['K'] * mult * p['qty'] for p in open_pos)
        m['peak_notional'] = max(m['peak_notional'], notional / max(E, 1.0))
        nxt = days[i + 1] if i + 1 < len(days) else d + pd.Timedelta(days=1)
        m['interest'] += max(R, 0.0) * float(mkt.loc[d, 'r']) * (nxt - d).days / 365.0
        open_mtm = sum((p['fill'] - p['mark']) * mult * p['qty'] - p['fee'] for p in open_pos)
        daily.append((d, cum_real + open_mtm, util, E))
        if i + 1 == len(days) or nxt.month != d.month:
            m['mtm_end'] = cum_real + open_mtm
            w = max(R - CAPITAL, 0.0)
            R -= w
            wd += w
            m['withdrawn'] = w
        if ruined:
            break
    months = []
    prev = 0.0
    for mk in sorted(mon):
        m = mon[mk]
        months.append({'month': mk, 'gross': m['gross'], 'net': m['net'], 'mtm': m['mtm_end'] - prev,
                       'interest': m['interest'], 'peak_margin': m['peak_margin'],
                       'margin_calls': int(m['margin_calls']),
                       'days_over_cap': int(m['days_over_cap']), 'contracts': int(m['contracts']),
                       'peak_notional': m['peak_notional'], 'vix_avg': m['vix_sum'] / max(m['n_days'], 1),
                       'ruin': int(m.get('ruin', 0))})
        prev = m['mtm_end']
    return months, trades, daily


def summarize(months, daily):
    net = np.array([m['net'] for m in months])
    gross = np.array([m['gross'] for m in months])
    t12 = pd.Series(net).rolling(12).mean().dropna().to_numpy()
    t12s = pd.Series(net).rolling(12).sum().dropna().to_numpy()
    cum = np.array([x[1] for x in daily])
    dd = float((cum - np.maximum.accumulate(np.maximum(cum, 0.0))).min()) if len(cum) else 0.0
    w = int(np.argmin(net)) if len(net) else 0
    return {'months': len(net), 'gross_mean': gross.mean(), 'gross_med': float(np.median(gross)),
            'net_mean': net.mean(), 'net_med': float(np.median(net)),
            'p10k': float((net >= 10_000).mean()), 'p15k': float((net >= 15_000).mean()),
            't12_p10k': float((t12 >= 10_000).mean()) if len(t12) else math.nan,
            't12_p15k': float((t12 >= 15_000).mean()) if len(t12) else math.nan,
            'losing': float((net < 0).mean()), 'worst_month': float(net.min()),
            'worst_month_at': months[w]['month'] if months else None,
            'worst_12m': float(t12s.min()) if len(t12s) else math.nan, 'max_dd': dd,
            'peak_margin': max(x[2] for x in daily) if daily else 0.0,
            'margin_calls': sum(m['margin_calls'] for m in months), 'ruin': max(m['ruin'] for m in months),
            'interest_mean': float(np.mean([m['interest'] for m in months])),
            'mtm_mean': float(np.mean([m['mtm'] for m in months])),
            'peak_notional': max(m['peak_notional'] for m in months)}


# ------------------------------------------------------------------ drivers

def run_all(a):
    from research._lake import connect
    db = connect('6GB')
    coef = json.loads((HERE / 'skew_fit.json').read_text())['coef']
    mkt = load_market(db)
    model = ModelPricer(mkt, coef)
    real = {tk: RealPricer(load_chain(db, tk, *A_WINDOWS[tk]), tk, model=ModelPricer(mkt, coef))
            for tk in ('SPY', 'SPX')}
    db.close()
    configs = []      # (engine, underlying, schedule, pm, window, lo, hi, pricer factory)
    for sch in ('S1', 'S2'):
        for wn, (lo, hi) in WINDOWS.items():
            configs.append(('B', 'SPX', sch, 0.15, wn, lo, hi))
    for wn, (lo, hi) in WINDOWS.items():
        configs.append(('B', 'SPX', 'S1', 0.08, wn, lo, hi))
    for tk, (lo, hi) in A_WINDOWS.items():      # B on A's exact dates, for the model-vs-real gap
        configs.append(('B', 'SPX', 'S1', 0.15, 'A_' + tk, lo, hi))
        configs.append(('B', 'SPX', 'S2', 0.15, 'A_' + tk, lo, hi))
        for sch in ('S1', 'S2'):
            configs.append(('A', tk, sch, 0.15, 'A_' + tk, lo, hi))
    mrows, srows, cmp_rows = [], [], []
    for eng, und, sch, pm, wn, lo, hi in configs:
        for delta in DELTAS:
            if eng == 'B':
                pr = model
            else:
                pr = real[und]
                pr.entry_cmp = []
            months, trades, daily = simulate(pr, mkt, lo, hi, delta, sch, pm)
            s = summarize(months, daily)
            key = {'engine': eng, 'underlying': und, 'schedule': sch, 'pm_move': pm, 'window': wn,
                   'delta': int(round(delta * 100)), 'trades': len(trades)}
            srows.append({**key, **s})
            for m in months:
                mrows.append({**{k: key[k] for k in ('engine', 'underlying', 'schedule', 'pm_move', 'window',
                                                     'delta')}, **m})
            if eng == 'A':
                for c in pr.entry_cmp:
                    cmp_rows.append({'underlying': und, 'schedule': sch, **c})
            print(f"{eng} {und} {sch} pm{pm:.2f} {wn:<8} d{delta:.2f}: n={s['months']:>3} "
                  f"gross {s['gross_mean']:>9,.0f} net {s['net_mean']:>9,.0f} med {s['net_med']:>9,.0f} "
                  f"p10 {s['p10k']:.2f} p15 {s['p15k']:.2f} "
                  f"lose {s['losing']:.2f} worst {s['worst_month']:>10,.0f} dd {s['max_dd']:>10,.0f} "
                  f"pk {s['peak_margin']:.2f} calls {s['margin_calls']} ruin {s['ruin']} tr {len(trades)}", flush=True)
    rnd = {'gross': 2, 'net': 2, 'mtm': 2, 'interest': 2, 'peak_margin': 4, 'peak_notional': 3, 'vix_avg': 2}
    with open(HERE / 'monthly.csv', 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(mrows[0]))
        w.writeheader()
        for r in mrows:
            w.writerow({k: (round(v, rnd[k]) if k in rnd else v) for k, v in r.items()})
    pd.DataFrame(srows).to_csv(HERE / 'summary.csv', index=False, float_format='%.4f')
    cmp = pd.DataFrame(cmp_rows)
    cmp = cmp[cmp.schedule == 'S1'].drop_duplicates(['underlying', 'd', 'delta'])
    cmp['ratio'] = cmp.model / cmp.real
    cmp['iv_err'] = (cmp.model_iv - cmp.real_iv) * 100
    g = cmp.groupby(['underlying', 'delta']).agg(n=('ratio', 'size'), ratio_med=('ratio', 'median'),
                                                 ratio_mean=('ratio', 'mean'), iv_err_med=('iv_err', 'median'))
    g.reset_index().to_csv(HERE / 'entry_premium_check.csv', index=False, float_format='%.4f')
    print(g.to_string())


def run_optlab_mode(a):
    """Simulator in Optlab's constant sizing (bp_pct 0.25, no $0.05 slippage floor), SPX and SPY 16 delta, to compare
    trade by trade with the Optlab runs in optlab_check/."""
    from research._lake import connect
    db = connect('6GB')
    mkt = load_market(db)
    out = {}
    for tk, (lo, hi) in A_WINDOWS.items():
        ch = load_chain(db, tk, lo, hi)
        pr = RealPricer(ch, tk)
        months, trades, daily = simulate(pr, mkt, lo, hi, 0.16, 0.25, 0.15, mode='optlab', min_slip=0.0)
        out[tk] = trades
        tot = sum(t['pnl'] for t in trades)
        print(f'{tk}: {len(trades)} trades, options P&L {tot:,.0f}')
    dest = Path(a.out) if a.out else HERE / 'optlab_check' / 'sim_trades.json'
    dest.write_text(json.dumps(out, indent=0, default=str))


def optlab_compare(a):
    """Trade-by-trade: Optlab `run --json` outputs (a.files: SPX then SPY) vs optlab_check/sim_trades.json."""
    sim = json.loads((HERE / 'optlab_check' / 'sim_trades.json').read_text())
    for fn, tk in zip(a.files, ('SPX', 'SPY')):
        o = json.loads(Path(fn).read_text())
        sc = 10 if tk == 'SPY' else 1
        ob = {(x['entry_date'], x['contracts']): x for x in o['trades']}
        sb = {(x['entry'], x['contract']): x for x in sim[tk]}
        common = sorted(set(ob) & set(sb))
        same_exit = sum(ob[k]['exit_date'] == sb[k]['exit'] for k in common)
        fill = max((abs(ob[k]['entry_premium'] - sb[k]['entry_px'] * (1 - SLIP)) for k in common), default=0.0)
        print(f"{tk}: Optlab {len(ob)} trades (options P&L {o['stats']['options_pnl']:,.0f}, snapshot "
              f"{o.get('lake_snapshot')}), simulator {len(sb)} (options P&L {sum(x['pnl'] for x in sim[tk]):,.0f}); "
              f"same entry date + contract {len(common)}, same exit date {same_exit}, max entry fill gap {fill:.4f}; "
              f"P&L per contract-trade Optlab "
              f"{sum(x['pnl'] for x in o['trades']) / sum(x['qty'] for x in o['trades']):,.0f}"
              f" vs simulator {sum(x['pnl'] for x in sim[tk]) / sum(x['qty'] * sc for x in sim[tk]):,.0f}")


def fmt_k(v):
    return 'n/a' if pd.isna(v) else f'{v / 1000:,.1f}k'


def pct(v):
    return 'n/a' if pd.isna(v) else f'{v:.0%}'


def pooled(a=None):
    """Engine B, base PM: TRAIN + HOLDOUT + OVERLAP months pooled (each window started from a fresh $1M; trailing
    12-month windows are taken inside a window, never across a reset)."""
    m = pd.read_csv(HERE / 'monthly.csv')
    m = m[(m.engine == 'B') & m.window.isin(list(WINDOWS))]
    print('\n#### Engine B, all windows pooled (2000-01..2026-11, %d months)\n' % m[m.delta == 4].query(
        "schedule == 'S1' and pm_move == 0.15").shape[0])
    print('| schedule | PM | Δ | gross mean | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | T12≥15k | losing | '
          'worst month | months > 35% cap | margin-call months |')
    print('|' + '---|' * 14)
    for (sch, pm, dl), g in m.groupby(['schedule', 'pm_move', 'delta']):
        t12 = pd.concat([w.sort_values('month').net.rolling(12).mean().dropna() for _, w in g.groupby('window')])
        print(f'| {sch} | {pm:.0%} | {dl} | {fmt_k(g.gross.mean())} | {fmt_k(g.net.mean())} | '
              f'{fmt_k(g.net.median())} | '
              f'{(g.net >= 1e4).mean():.0%} | {(g.net >= 1.5e4).mean():.0%} | {(t12 >= 1e4).mean():.0%} | '
              f'{(t12 >= 1.5e4).mean():.0%} | {(g.net < 0).mean():.0%} | {fmt_k(g.net.min())} '
              f'({g.loc[g.net.idxmin(), "month"]}) | {(g.days_over_cap > 0).sum()} | {(g.margin_calls > 0).sum()} |')


def report(a):
    s = pd.read_csv(HERE / 'summary.csv')
    cols = ['delta', 'gross_mean', 'gross_med', 'net_mean', 'net_med', 'p10k', 'p15k', 't12_p10k', 't12_p15k',
            'losing', 'worst_month', 'worst_12m', 'max_dd', 'peak_margin', 'margin_calls', 'ruin', 'interest_mean']
    for (eng, und, sch, pm, wn), g in s.groupby(['engine', 'underlying', 'schedule', 'pm_move', 'window'], sort=False):
        print(f'\n#### {eng} {und} {sch} PM {pm:.0%} {wn} ({int(g.months.iloc[0])} months)\n')
        print('| Δ | gross mean | gross med | net mean | net med | P(≥10k) | P(≥15k) | T12≥10k | T12≥15k | losing | '
              'worst month | worst 12m | max DD | peak margin | calls | ruin | T-bill/mo |')
        print('|' + '---|' * 17)
        for r in g[cols].itertuples(index=False):
            print(f'| {r.delta} | {fmt_k(r.gross_mean)} | {fmt_k(r.gross_med)} | {fmt_k(r.net_mean)} | '
                  f'{fmt_k(r.net_med)} | {r.p10k:.0%} | {r.p15k:.0%} | {pct(r.t12_p10k)} | {pct(r.t12_p15k)} | '
                  f'{r.losing:.0%} | {fmt_k(r.worst_month)} | {fmt_k(r.worst_12m)} | {fmt_k(r.max_dd)} | '
                  f'{r.peak_margin:.0%} | {int(r.margin_calls)} | {"yes" if r.ruin else "no"} | '
                  f'{fmt_k(r.interest_mean)} |')
    pooled()


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cmd', choices=['all', 'report', 'optlab-mode', 'optlab-compare'])
    ap.add_argument('files', nargs='*', help='optlab-compare: the SPX and SPY Optlab run --json outputs')
    ap.add_argument('--out')
    a = ap.parse_args()
    {'all': run_all, 'report': report, 'optlab-mode': run_optlab_mode, 'optlab-compare': optlab_compare}[a.cmd](a)
