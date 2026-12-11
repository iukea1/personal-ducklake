"""Angle A + strategy C1: Cboe put/call ratio extremes -> SPX forward returns; P/C market-timing rules.

    .venv/bin/python research/put_call_volume/market.py            # writes research/put_call_volume/out/market_*.csv

Read-only lake (research/_lake.py). Signals per PLAN.md: per product, r1 (daily ratio) and r10 (10-session mean),
percentile rank vs the previous 252 sessions; high >= 0.90, low <= 0.10; used from the close of t+1.
Only aggregates are written (Cboe data is personal-use: no raw rows leave the lake).
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from research._lake import connect  # noqa: E402

OUT = HERE / 'out'
OUT.mkdir(exist_ok=True)
PRODUCTS = ['TOTAL', 'EQUITY', 'INDEX', 'SPX']
HORIZONS = [1, 5, 21, 63]
WINDOWS = {'TRAIN': ('2003-10-17', '2014-12-31'), 'HOLDOUT': ('2015-01-01', '2026-12-31')}
SEAMS = ['2012-06-11', '2019-10-07']
RNG = np.random.default_rng(20261208)
N_SHIFT = 2000
N_BOOT = 500


def load():
    db = connect('2GB')
    pc = db.execute(f"""SELECT trade_date, product, volume_pc_ratio AS r FROM lake.cboe_put_call_daily
        WHERE product IN ({','.join(repr(p) for p in PRODUCTS)}) AND volume_pc_ratio > 0""").df()
    mk = db.execute("SELECT trade_date, spx, vix FROM lake.market_regime_daily ORDER BY 1").df()
    ff = db.execute("SELECT trade_date, mkt_rf + rf AS mkt, rf FROM lake.factor_returns_daily "
                    "WHERE trade_date >= '2003-01-01' ORDER BY 1").df()
    spy = db.execute("SELECT trade_date, return_tr AS spy FROM lake.prices_adjusted WHERE symbol = 'SPY' "
                     "ORDER BY 1").df()
    snap = db.execute("SELECT max(trade_date) FROM lake.cboe_put_call_daily").fetchone()[0]
    return pc, mk, ff, spy, snap


def pct_rank_prev(x, n=252):
    """Share of the previous n values <= today's value (NaN until n values exist)."""
    v = x.to_numpy()
    out = np.full(len(v), np.nan)
    for i in range(n, len(v)):
        prev = v[i - n:i]
        prev = prev[~np.isnan(prev)]
        if len(prev) == n and not np.isnan(v[i]):
            out[i] = (prev <= v[i]).mean()
    return out


def build(pc, mk):
    m = mk.set_index('trade_date').sort_index()
    m.index = pd.to_datetime(m.index)
    lspx = np.log(m.spx)
    for h in HORIZONS:  # signal on t, entry at close t+1, exit close t+1+h
        m[f'f{h}'] = lspx.shift(-(1 + h)) - lspx.shift(-1)
    # drawdown story: does SPX fall >= 10% from the t+1 close within the next 63 sessions?
    fut_min = pd.concat([m.spx.shift(-k) for k in range(2, 65)], axis=1).min(axis=1)
    m['dd10_63'] = np.where(m.spx.shift(-64).notna(), (fut_min / m.spx.shift(-1) - 1 <= -0.10).astype(float), np.nan)
    pc = pc.copy()
    pc['trade_date'] = pd.to_datetime(pc.trade_date)
    for p in PRODUCTS:
        s = pc[pc['product'] == p].set_index('trade_date').r.sort_index()
        s = s[s.index.isin(m.index)]
        r10 = s.rolling(10).mean()
        m[f'{p}_r1'] = s
        m[f'{p}_p1'] = pd.Series(pct_rank_prev(s), index=s.index)
        m[f'{p}_p10'] = pd.Series(pct_rank_prev(r10), index=s.index)
    return m


def nw_t(y, x, lag):
    """OLS y = a + b x; Newey-West t of b."""
    X = np.column_stack([np.ones(len(x)), x])
    XtX_inv = np.linalg.inv(X.T @ X)
    b = XtX_inv @ X.T @ y
    e = y - X @ b
    u = X * e[:, None]
    S = u.T @ u
    for L in range(1, lag + 1):
        w = 1 - L / (lag + 1)
        G = u[L:].T @ u[:-L]
        S += w * (G + G.T)
    V = XtX_inv @ S @ XtX_inv
    return b[1], b[1] / np.sqrt(V[1, 1])


def stationary_idx(n, mean_block, rng):
    idx = np.empty(n, dtype=np.int64)
    p = 1.0 / mean_block
    i = rng.integers(n)
    for k in range(n):
        idx[k] = i
        i = rng.integers(n) if rng.random() < p else (i + 1) % n
    return idx


def cell(df, sig, state, h, boot_idx):
    d = df[[sig, f'f{h}']].dropna()
    if len(d) < 300:
        return None
    y = d[f'f{h}'].to_numpy()
    s = (d[sig] >= 0.90) if state == 'high' else (d[sig] <= 0.10)
    s = s.to_numpy().astype(float)
    if s.sum() < 20:
        return None
    eff = y[s == 1].mean() - y.mean()
    b, t_nw = nw_t(y, s, h)
    # stationary block bootstrap of the effect (indices precomputed for this length)
    bs = []
    for ix in boot_idx(len(y)):
        yy, ss = y[ix], s[ix]
        if ss.sum() > 0:
            bs.append(yy[ss == 1].mean() - yy.mean())
    t_bs = eff / np.std(bs) if len(bs) > 10 else np.nan
    # circular-shift placebo
    n = len(y)
    offs = RNG.integers(252, n - 252, N_SHIFT) if n > 600 else RNG.integers(1, n, N_SHIFT)
    pl = np.array([abs(y[np.roll(s, o) == 1].mean() - y.mean()) for o in offs])
    return dict(n=len(y), n_state=int(s.sum()), share=s.mean(), mean_state=y[s == 1].mean(), mean_all=y.mean(),
                effect=eff, t_nw=t_nw, t_boot=t_bs, t_min=np.sign(eff) * min(abs(t_nw), abs(t_bs)),
                placebo_p95=np.quantile(pl, 0.95), beyond_placebo=abs(eff) > np.quantile(pl, 0.95),
                hit_state=(y[s == 1] > 0).mean(), hit_all=(y > 0).mean())


def boot_factory():
    cache = {}

    def f(n):
        if n not in cache:
            rng = np.random.default_rng(n)
            cache[n] = [stationary_idx_fast(n, 63, rng) for _ in range(N_BOOT)]
        return cache[n]
    return f


def grid(m):
    rows = []
    bf = boot_factory()
    for w, (a, b) in WINDOWS.items():
        df = m.loc[a:b]
        for p in PRODUCTS:
            for tr in ('p1', 'p10'):
                for st in ('high', 'low'):
                    for h in HORIZONS:
                        r = cell(df, f'{p}_{tr}', st, h, bf)
                        if r:
                            rows.append(dict(window=w, product=p, transform='r1' if tr == 'p1' else 'r10',
                                             state=st, h=h, **r))
            for h in HORIZONS:  # continuous: slope of forward return on the r10 percentile
                d = df[[f'{p}_p10', f'f{h}']].dropna()
                if len(d) > 300:
                    bb, t = nw_t(d[f'f{h}'].to_numpy(), d[f'{p}_p10'].to_numpy(), h)
                    rows.append(dict(window=w, product=p, transform='r10', state='slope', h=h, n=len(d),
                                     effect=bb, t_nw=t, t_min=t))
    return pd.DataFrame(rows)


def bh(p):
    p = np.asarray(p)
    n = len(p)
    o = np.argsort(p)
    q = np.empty(n)
    q[o] = np.minimum.accumulate((p[o] * n / np.arange(1, n + 1))[::-1])[::-1]
    return np.minimum(q, 1)


def pick(g):
    tr = g[(g.window == 'TRAIN') & (g.state != 'slope')].copy()
    picks = [('primary', 'EQUITY', 'r10', 'high', 21)]
    cand = tr[(tr.t_min.abs() >= 2.5) & tr.beyond_placebo].copy()
    cand['abs_t'] = cand.t_min.abs()
    cand = cand.sort_values(['abs_t', 'h'], ascending=[False, False])
    used = set()
    for _, r in cand.iterrows():
        key = (r['product'], r.transform, r.state, int(r.h))
        if r['product'] in used or key == picks[0][1:]:
            continue
        picks.append(('train_pick', *key))
        used.add(r['product'])
        if len(picks) == 4:
            break
    return picks


def controls(m, picks):
    rows = []
    bf = boot_factory()
    for kind, p, tr, st, h in picks:
        sig = f"{p}_{'p1' if tr == 'r1' else 'p10'}"
        for w, (a, b) in WINDOWS.items():
            df = m.loc[a:b]
            # VIX terciles (within window)
            q = df.vix.quantile([1 / 3, 2 / 3]).to_numpy()
            for k, (lo, hi) in enumerate([(-1, q[0]), (q[0], q[1]), (q[1], 1e9)]):
                sub = df[(df.vix > lo) & (df.vix <= hi)]
                d = sub[[sig, f'f{h}']].dropna()
                s = (d[sig] >= .9) if st == 'high' else (d[sig] <= .1)
                if s.sum() >= 5:
                    rows.append(dict(kind=kind, product=p, transform=tr, state=st, h=h, window=w,
                                     control=f'vix_tercile_{k + 1}', n_state=int(s.sum()),
                                     effect=d[f'f{h}'][s].mean() - d[f'f{h}'].mean()))
            # seams dropped
            keep = pd.Series(True, index=df.index)
            for sd in SEAMS:
                i0 = m.index.searchsorted(pd.Timestamp(sd))
                keep &= ~df.index.isin(m.index[i0:i0 + 252])
            r = cell(df[keep], sig, st, h, bf)
            if r:
                rows.append(dict(kind=kind, product=p, transform=tr, state=st, h=h, window=w,
                                 control='seams_dropped', n_state=r['n_state'], effect=r['effect'],
                                 t_min=r['t_min']))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- C1 strategies
def timing(m, ff, sig, state, hold, mode, cost=0.0005):
    """mode 'exit': in the market except `hold` sessions after a state day; 'entry': in only during them.
    State on t acts from the close of t+1: day t+2 .. t+1+hold returns are affected."""
    d = m[[sig]].join(ff.set_index('trade_date'), how='inner').dropna(subset=['mkt'])
    st = ((d[sig] >= .9) if state == 'high' else (d[sig] <= .1)).to_numpy()
    n = len(d)
    flag = np.zeros(n, bool)
    for i in np.flatnonzero(st):
        flag[i + 2:i + 2 + hold] = True
    inmkt = ~flag if mode == 'exit' else flag
    inmkt[np.isnan(d[sig].to_numpy())] = mode == 'exit'  # before the signal exists: B&H for exit, cash for entry
    r = np.where(inmkt, d.mkt.to_numpy(), d.rf.to_numpy())
    sw = np.abs(np.diff(inmkt.astype(int), prepend=int(inmkt[0])))
    r = r - sw * cost
    return pd.DataFrame({'r': r, 'rf': d.rf.to_numpy(), 'bh': d.mkt.to_numpy(), 'in': inmkt, 'sw': sw},
                        index=d.index)


def sharpe_x(r, rf):
    x = r - rf
    return x.mean() / x.std() * np.sqrt(252)


def stats(r, rf, inm=None, sw=None):
    eq = np.cumprod(1 + r)
    dd = (eq / np.maximum.accumulate(eq) - 1).min()
    yrs = len(r) / 252
    out = dict(sharpe_excess=sharpe_x(r, rf), cagr=eq[-1] ** (1 / yrs) - 1, max_dd=dd, years=yrs)
    if inm is not None:
        out.update(time_in=inm.mean(), switches_per_year=sw.sum() / yrs)
    return out


def boot_diff(r, b, rf, n=10000, seed=20261208):
    rng = np.random.default_rng(seed)
    T = len(r)
    diffs = np.empty(n)
    xa, xb = r - rf, b - rf
    for k in range(n):
        ix = stationary_idx_fast(T, 63, rng)
        a_, b_ = xa[ix], xb[ix]
        diffs[k] = (a_.mean() / a_.std() - b_.mean() / b_.std()) * np.sqrt(252)
    return np.quantile(diffs, [0.05, 0.95])


def stationary_idx_fast(n, mean_block, rng):
    starts = rng.random(n) < 1 / mean_block
    starts[0] = True
    blk = np.cumsum(starts) - 1
    s0 = rng.integers(0, n, blk[-1] + 1)
    pos = np.arange(n) - np.flatnonzero(starts)[blk]
    return (s0[blk] + pos) % n


def strategies(m, ff, spy, picks, g):
    ff = ff.copy()
    ff['trade_date'] = pd.to_datetime(ff.trade_date)
    rules = [('C1a complacency exit', 'EQUITY_p10', 'low', 21, 'exit'),
             ('C1b fear exit', 'EQUITY_p10', 'high', 21, 'exit')]
    tp = [p for p in picks if p[0] == 'train_pick']
    if tp:
        _, p, tr, st, h = tp[0]
        e = g[(g.window == 'TRAIN') & (g['product'] == p) & (g.transform == tr) & (g.state == st) & (g.h == h)]
        mode = 'entry' if e.effect.iloc[0] > 0 else 'exit'
        rules.append((f'C1c TRAIN pick {p} {tr} {st} {h}d ({mode})', f"{p}_{'p1' if tr == 'r1' else 'p10'}",
                      st, h, mode))
    rows, curves = [], []
    spy = spy.copy()
    spy['trade_date'] = pd.to_datetime(spy.trade_date)
    spyff = spy.set_index('trade_date').join(ff.set_index('trade_date')[['rf']], how='inner').reset_index()
    spyff = spyff.rename(columns={'spy': 'mkt'})
    for name, sig, st, hold, mode in rules:
        for base, src, wins in (('FF market', ff, WINDOWS), ('SPY', spyff, {'SPY 2016-': ('2016-01-01', '2026-12-31')})):
            if base == 'SPY' and 'HOLDOUT' not in WINDOWS:
                continue
            full = timing(m, src, sig, st, hold, mode)
            for w, (a, b) in wins.items():
                d = full.loc[a:b]
                if w == 'TRAIN':
                    d = d.loc['2004-11-01':]  # first full signal year
                s = stats(d.r.to_numpy(), d.rf.to_numpy(), d['in'].to_numpy(), d.sw.to_numpy())
                sb = stats(d.bh.to_numpy(), d.rf.to_numpy())
                ci = boot_diff(d.r.to_numpy(), d.bh.to_numpy(), d.rf.to_numpy()) if base == 'FF market' else (np.nan, np.nan)
                rows.append(dict(rule=name, base=base, window=w, start=d.index[0].date(), end=d.index[-1].date(),
                                 **{k: v for k, v in s.items()}, bh_sharpe_excess=sb['sharpe_excess'],
                                 bh_cagr=sb['cagr'], bh_max_dd=sb['max_dd'],
                                 diff=s['sharpe_excess'] - sb['sharpe_excess'], diff_lo90=ci[0], diff_hi90=ci[1]))
                if base == 'FF market':
                    cc = pd.DataFrame({'date': d.index, 'rule': name, 'window': w,
                                       'strategy': np.cumprod(1 + d.r.to_numpy()),
                                       'buy_hold': np.cumprod(1 + d.bh.to_numpy()), 'in_market': d['in'].to_numpy()})
                    curves.append(cc)
    return pd.DataFrame(rows), pd.concat(curves)


def story(m):
    """Descriptive: SPX drawdown odds after states; monthly percentile series around crises (derived only)."""
    rows = []
    for w, (a, b) in WINDOWS.items():
        df = m.loc[a:b]
        for p in ('EQUITY', 'TOTAL', 'INDEX'):
            d = df[[f'{p}_p10', 'dd10_63']].dropna()
            for st, s in (('high', d[f'{p}_p10'] >= .9), ('low', d[f'{p}_p10'] <= .1), ('all', d[f'{p}_p10'] >= 0)):
                rows.append(dict(window=w, product=p, state=st, n=int(s.sum()), p_dd10_63=d.dd10_63[s].mean()))
    dd = pd.DataFrame(rows)
    # weekly series for the chart (post-review 2026-12-08): the week's highest EQUITY r10 percentile and the S&P 500's
    # lowest daily drawdown from its running peak; derived only (no raw Cboe ratio, no VIX level)
    d = m[['EQUITY_p10', 'spx']].copy()
    d['spx_dd'] = d.spx / d.spx.cummax() - 1
    wk = d.resample('W-FRI').agg({'EQUITY_p10': 'max', 'spx_dd': 'min', 'spx': 'last'}).dropna(subset=['spx'])
    wk = wk.rename(columns={'EQUITY_p10': 'EQUITY_p10_max'}).drop(columns='spx')
    return dd, wk


def main():
    global WINDOWS
    train_only = '--train' in sys.argv
    if train_only:  # the TRAIN screen: picks are fixed from this run before HOLDOUT is read
        WINDOWS = {'TRAIN': WINDOWS['TRAIN']}
    pc, mk, ff, spy, snap = load()
    m = build(pc, mk)
    g = grid(m)
    from math import erfc, sqrt
    g['p'] = [erfc(abs(t) / sqrt(2)) if t == t else np.nan for t in g.t_min]
    g['bh_q'] = np.nan
    for w in WINDOWS:
        ix = g.window == w
        g.loc[ix, 'bh_q'] = bh(g.loc[ix, 'p'].fillna(1).to_numpy())
    picks = pick(g)
    pk = pd.DataFrame(picks, columns=['kind', 'product', 'transform', 'state', 'h'])
    res = pk.merge(g, on=['product', 'transform', 'state', 'h'])
    if train_only:
        g.to_csv(OUT / 'market_grid_train.csv', index=False, float_format='%.6g')
        res.to_csv(OUT / 'market_picks_train.csv', index=False, float_format='%.6g')
        print(res[['kind', 'product', 'transform', 'state', 'h', 'n_state', 'effect', 't_nw', 't_boot',
                   'placebo_p95', 'beyond_placebo']].to_string())
        print(g.sort_values('t_min').to_string(max_rows=200))
        return
    ctl = controls(m, picks)
    strat, curves = strategies(m, ff, spy, picks, g)
    dd, wk = story(m)
    g.to_csv(OUT / 'market_grid.csv', index=False, float_format='%.6g')
    res.to_csv(OUT / 'market_picks.csv', index=False, float_format='%.6g')
    ctl.to_csv(OUT / 'market_controls.csv', index=False, float_format='%.6g')
    strat.to_csv(OUT / 'market_strategies.csv', index=False, float_format='%.6g')
    curves.to_csv(OUT / 'market_strategy_curves.csv', index=False, float_format='%.6g')
    dd.to_csv(OUT / 'market_drawdown_odds.csv', index=False, float_format='%.6g')
    wk.to_csv(OUT / 'market_weekly_story.csv', float_format='%.6g')
    pd.DataFrame([dict(cboe_max_date=snap, spx_last=m.index.max().date(), ff_last=ff.trade_date.max())]).to_csv(
        OUT / 'market_snapshot.csv', index=False)
    print(res[['kind', 'product', 'transform', 'state', 'h', 'window', 'n_state', 'effect', 't_nw', 't_boot',
               'placebo_p95', 'beyond_placebo']].to_string())
    print(strat[['rule', 'base', 'window', 'sharpe_excess', 'bh_sharpe_excess', 'diff', 'diff_lo90', 'diff_hi90',
                 'max_dd', 'bh_max_dd', 'time_in']].to_string())


if __name__ == '__main__':
    main()
