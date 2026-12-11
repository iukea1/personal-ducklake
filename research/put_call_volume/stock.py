"""Angle B + strategy C2: single-stock option-volume spikes -> forward abnormal returns; weekly spike baskets.

    .venv/bin/python research/put_call_volume/stock.py build            # lake (read-only) -> local Parquet scratch
    .venv/bin/python research/put_call_volume/stock.py report --train   # TRAIN screen only (fixes the picks)
    .venv/bin/python research/put_call_volume/stock.py report           # TRAIN + HOLDOUT -> out/stock_*.csv

Scratch Parquet (events, placebos, basket legs) goes to $TMPDIR/stock-lake-research/put_call_volume and is never
committed. Definitions: PLAN.md and stock_build.sql. Only aggregates are written to out/.
"""
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
OUT = HERE / 'out'
OUT.mkdir(exist_ok=True)
SCRATCH = Path(tempfile.gettempdir()) / 'stock-lake-research' / 'put_call_volume'
HS = [1, 5, 21]
N_PERM = 1000
COST = {True: 0.0010, False: 0.0030}  # one way: S&P 500 names, others


def build2():
    """Post-review light build (stock_build2.sql): candidate panel, daily returns, suspect-jump spike counts."""
    from research._lake import connect
    SCRATCH.mkdir(parents=True, exist_ok=True)
    db = connect('2GB')
    sql = (HERE / 'stock_build2.sql').read_text()
    sql = '\n'.join(ln for ln in sql.splitlines() if not ln.lstrip().startswith('--'))
    for stmt in sql.split(';'):
        if 'CREATE TEMP TABLE' not in stmt:
            continue
        name = stmt.split('CREATE TEMP TABLE')[1].split()[0]
        db.execute(stmt)
        print(name, db.execute(f'SELECT count(*) FROM {name}').fetchone()[0], flush=True)
    for t in ('cand2', 'pxd', 'jumps'):
        db.execute(f'SELECT * FROM {t}').df().to_parquet(SCRATCH / f'{t}.parquet')


def build3():
    """Iteration-2 corrected build (stock_build3.sql): corrected universe, returns, gaps, splits, ex-div flags."""
    from research._lake import connect
    SCRATCH.mkdir(parents=True, exist_ok=True)
    db = connect('2GB')
    sql = (HERE / 'stock_build3.sql').read_text()
    sql = '\n'.join(ln for ln in sql.splitlines() if not ln.lstrip().startswith('--'))
    for stmt in sql.split(';'):
        if 'CREATE TEMP TABLE' not in stmt:
            continue
        name = stmt.split('CREATE TEMP TABLE')[1].split()[0]
        db.execute(stmt)
        print(name, db.execute(f'SELECT count(*) FROM {name}').fetchone()[0], flush=True)
    for t in ('cand3', 'pxd3', 'gaps', 'univ_stats'):
        db.execute(f'SELECT * FROM {t}').df().to_parquet(SCRATCH / f'{t}.parquet')


def build():
    from research._lake import connect
    SCRATCH.mkdir(parents=True, exist_ok=True)
    db = connect('2GB')
    sql = (HERE / 'stock_build.sql').read_text()
    sql = '\n'.join(ln for ln in sql.splitlines() if not ln.lstrip().startswith('--'))  # comments may hold ';'
    for stmt in sql.split(';'):
        if 'CREATE TEMP TABLE' not in stmt:
            continue
        name = stmt.split('CREATE TEMP TABLE')[1].split()[0]
        if '{lo}' in stmt:  # monthly chunks, appended
            months = pd.date_range('2024-01-01', '2026-12-01', freq='MS')
            for i, mo in enumerate(months):
                lo, hi = mo.date(), (mo + pd.offsets.MonthEnd(0)).date()
                q = stmt.format(lo=lo, hi=hi)
                db.execute(q if i == 0 else q.replace(f'CREATE TEMP TABLE {name} AS', f'INSERT INTO {name}'))
                print(' ', name, lo, flush=True)
            continue
        db.execute(stmt)
        print(name, db.execute(f'SELECT count(*) FROM {name}').fetchone()[0], flush=True)
    for t in ('ev', 'plr', 'wk'):
        db.execute(f'SELECT * FROM {t}').df().to_parquet(SCRATCH / f'{t}.parquet')
    snap = db.execute('SELECT max(trade_date) FROM lake.option_volume_daily').fetchone()[0]
    (SCRATCH / 'snapshot.json').write_text(json.dumps({'option_volume_daily_max': str(snap)}))


# ------------------------------------------------------------------ statistics
def cl_t(v, groups):
    """t of mean(v) with SEs clustered by `groups` (CR1)."""
    v = np.asarray(v, float)
    m = v.mean()
    g = pd.Series(v - m).groupby(np.asarray(groups)).sum().to_numpy()
    G, n = len(g), len(v)
    if G < 2:
        return np.nan
    se = np.sqrt((g ** 2).sum() * G / (G - 1)) / n
    return m / se


def cl_t_diff(v, x, groups):
    """t of b in v = a + b x with clustered SEs (x = 0/1)."""
    v, x = np.asarray(v, float), np.asarray(x, float)
    X = np.column_stack([np.ones(len(x)), x])
    XtX_inv = np.linalg.inv(X.T @ X)
    b = XtX_inv @ X.T @ v
    u = X * (v - X @ b)[:, None]
    S = pd.DataFrame(u).groupby(np.asarray(groups)).sum().to_numpy()
    G = len(S)
    V = XtX_inv @ (S.T @ S) @ XtX_inv * G / (G - 1)
    return b[1], b[1] / np.sqrt(V[1, 1])


def prep():
    ev = pd.read_parquet(SCRATCH / 'ev.parquet')
    pl = pd.read_parquet(SCRATCH / 'plr.parquet')
    ev['d'] = pd.to_datetime(ev.d)
    ev['month'] = ev.d.dt.to_period('M').astype(str)
    for kind in ('random', 'matched'):
        p = pl[pl.kind == kind].groupby(['ticker', 'win', 'esi'])[['abn_t', 'abn1', 'abn5', 'abn21', 'raw5', 'raw21']]
        p = p.mean().add_prefix(f'{kind}_').reset_index().rename(columns={'esi': 'si'})
        ev = ev.merge(p, on=['ticker', 'win', 'si'], how='left')
    for h in HS:
        ev[f'd{h}'] = ev[f'abn{h}'] - ev[f'random_abn{h}']
        ev[f'm{h}'] = ev[f'abn{h}'] - ev[f'matched_abn{h}']
    for h in (5, 21):
        ev[f'draw{h}'] = ev[f'raw{h}'] - ev[f'random_raw{h}']
    # short-dated OTM share of the spike side's volume; premium spike on the spike side
    ev['sotm_share'] = np.where(ev.side == 'put', ev.sotm_p / ev.pv.clip(lower=1), ev.sotm_c / ev.cv.clip(lower=1))
    prem, base = np.where(ev.side == 'put', ev.prem_p, ev.prem_c), np.where(ev.side == 'put', ev.pp20, ev.pc20)
    ev['prem_spike'] = (prem >= 3 * np.maximum(base, 1)) & (prem >= 1e6)
    ev['prem_usd'] = prem
    return ev


def cell_stats(e, h, col='d'):
    v = e[[f'{col}{h}', 'd', 'month']].dropna(subset=[f'{col}{h}'])
    if len(v) < 30:
        return dict(n=len(v))
    x = v[f'{col}{h}']
    td, tm = cl_t(x, v.d), cl_t(x, v.month)
    return dict(n=len(v), n_dates=v.d.nunique(), effect=x.mean(), t_date=td, t_month=tm,
                t_min=np.sign(x.mean()) * min(abs(td), abs(tm)))


def shuffle_p95(e, side, h, rng):
    """Labels permuted within date across all spikes: p95 of |mean d(side) - mean d(all)| under the null."""
    v = e[['d', 'side', f'd{h}']].dropna()
    obs = v.loc[v.side == side, f'd{h}'].mean() - v[f'd{h}'].mean()
    lab = v.side.to_numpy()
    grp = v.groupby('d').indices
    vals = v[f'd{h}'].to_numpy()
    null = np.empty(N_PERM)
    for k in range(N_PERM):
        perm = lab.copy()
        for ix in grp.values():
            perm[ix] = rng.permutation(lab[ix])
        null[k] = vals[perm == side].mean() - vals.mean()
    return obs, np.quantile(np.abs(null), 0.95)


def call_put_spread(e, h, col, rng):
    v = e[e.side.isin(['call', 'put'])][['d', 'month', 'side', f'{col}{h}']].dropna()
    x = (v.side == 'call').astype(float).to_numpy()
    b, td = cl_t_diff(v[f'{col}{h}'], x, v.d)
    _, tm = cl_t_diff(v[f'{col}{h}'], x, v.month)
    lab = v.side.to_numpy()
    grp = v.groupby('d').indices
    vals = v[f'{col}{h}'].to_numpy()
    null = np.empty(N_PERM)
    for k in range(N_PERM):
        perm = lab.copy()
        for ix in grp.values():
            perm[ix] = rng.permutation(lab[ix])
        null[k] = vals[perm == 'call'].mean() - vals[perm == 'put'].mean()
    return dict(n=len(v), effect=b, t_date=td, t_month=tm, t_min=np.sign(b) * min(abs(td), abs(tm)),
                shuffle_p95=np.quantile(np.abs(null), 0.95))


def grid(ev, wins, sotm_med):
    rng = np.random.default_rng(20261208)
    rows = []
    for w in wins:
        e = ev[ev.win == w]
        for side in ('all', 'call', 'put'):
            es = e if side == 'all' else e[e.side == side]
            for h in HS:
                r = dict(window=w, family='primary', side=side, split='none', h=h,
                         day_t_abn=es.abn_t.mean(), event_abn=es[f'abn{h}'].mean(),
                         placebo_abn=es[f'random_abn{h}'].mean(), **cell_stats(es, h))
                m = cell_stats(es, h, 'm')
                r.update(matched_effect=m.get('effect'), matched_t_min=m.get('t_min'))
                if side != 'all':
                    obs, p95 = shuffle_p95(e, side, h, rng)
                    r.update(shuffle_obs=obs, shuffle_p95=p95)
                if h in (5, 21):
                    rw = cell_stats(es, h, 'draw')
                    r.update(raw_effect=rw.get('effect'))
                rows.append(r)
        for side in ('call', 'put'):
            es = e[e.side == side]
            splits = {'earnings': es.earn, 'pre_earnings': es.pre_earn & ~es.earn,
                      'non_earnings': ~es.earn & ~es.pre_earn, 'sp500': es.sp500, 'non_sp500': ~es.sp500,
                      'short_otm_high': es.sotm_share > sotm_med[side],
                      'short_otm_low': es.sotm_share <= sotm_med[side], 'premium_spike': es.prem_spike}
            for name, mask in splits.items():
                for h in HS:
                    sub = es[mask.fillna(False).to_numpy()]
                    r = dict(window=w, family='split', side=side, split=name, h=h, day_t_abn=sub.abn_t.mean(),
                             event_abn=sub[f'abn{h}'].mean(), placebo_abn=sub[f'random_abn{h}'].mean(),
                             **cell_stats(sub, h))
                    m = cell_stats(sub, h, 'm')
                    r.update(matched_effect=m.get('effect'), matched_t_min=m.get('t_min'))
                    rows.append(r)
        # primary spread: call-led minus put-led, vs matched-move placebo, 5 sessions (+ other horizons, descriptive)
        for h in HS:
            for col in ('m', 'd'):
                s = call_put_spread(e, h, col, rng)
                rows.append(dict(window=w, family='spread', side='call-put', split=f'vs_{"matched" if col == "m" else "random"}',
                                 h=h, **s))
    return pd.DataFrame(rows)


def picks_from(g):
    tr = g[g.window == 'TRAIN']
    picks = [('primary', 'spread', 'call-put', 'vs_matched', 5)]
    c = tr[(tr.family != 'spread') & (tr.side != 'all') & (tr.t_min.abs() >= 2.5)].copy()
    ok = []
    for _, r in c.iterrows():
        if r.family == 'primary':
            if abs(r.shuffle_obs) > r.shuffle_p95:
                ok.append(r)
        else:
            ok.append(r)  # split cells: label-shuffle bar checked on HOLDOUT via the matched placebo
    ok = sorted(ok, key=lambda r: (-abs(r.t_min), -r.h))[:2]
    picks += [('train_pick', r.family, r.side, r.split, int(r.h)) for r in ok]
    return picks


# ------------------------------------------------------------------ C2 baskets
def baskets(wins):
    wk = pd.read_parquet(SCRATCH / 'wk.parquet')
    wk['cost'] = wk.sp500.map(COST)
    rows, series = [], []
    for w in wins:
        x = wk[wk.win == w]
        out = {}
        for nm, leg in (('call', x[x.side == 'call']), ('put', x[x.side == 'put']), ('all', x)):
            gw = leg.groupby('wk')
            out[nm] = pd.DataFrame({'gross': gw.ret.mean(), 'spy': gw.spy_ret.first(),
                                    'cost': gw.cost.mean() * 2, 'n': gw.size()})
        forms = {
            'long call-led - SPY': out['call'].gross - out['call'].spy - out['call'].cost,
            'short put-led vs SPY': -(out['put'].gross - out['put'].spy) - out['put'].cost,
            'long all spikes - SPY (unfiltered)': out['all'].gross - out['all'].spy - out['all'].cost,
        }
        j = out['call'].add_suffix('_c').join(out['put'].add_suffix('_p'), how='inner')
        forms['long call-led / short put-led'] = j.gross_c - j.gross_p - j.cost_c - j.cost_p
        for nm, s in forms.items():
            s = s.dropna()
            gross = {'long call-led - SPY': out['call'].gross - out['call'].spy,
                     'short put-led vs SPY': -(out['put'].gross - out['put'].spy),
                     'long all spikes - SPY (unfiltered)': out['all'].gross - out['all'].spy,
                     'long call-led / short put-led': j.gross_c - j.gross_p}[nm].dropna()
            rows.append(dict(window=w, form=nm, weeks=len(s), mean_week_net=s.mean(), mean_week_gross=gross.mean(),
                             ir_net=s.mean() / s.std() * np.sqrt(52), t_net=s.mean() / (s.std() / np.sqrt(len(s))),
                             worst_week=s.min(), hit=(s > 0).mean(), cum_net=np.prod(1 + s) - 1,
                             names_per_week=(out['call'].n.mean() if 'call' in nm else out['put'].n.mean()
                                             if 'put' in nm else out['all'].n.mean())))
            series.append(pd.DataFrame({'window': w, 'form': nm, 'week': s.index, 'net': s.to_numpy(),
                                        'cum': np.cumprod(1 + s.to_numpy())}))
    return pd.DataFrame(rows), pd.concat(series)


def paths(ev, wins):
    """Mean abnormal path by side, -0 .. +21 sessions, event and random placebo (descriptive chart data)."""
    rows = []
    for w in wins:
        e = ev[ev.win == w]
        for side in ('call', 'put', 'mixed', 'all'):
            es = e if side == 'all' else e[e.side == side]
            rows.append(dict(window=w, side=side, n=len(es), day_t=es.abn_t.mean(), placebo_day_t=es.random_abn_t.mean(),
                             **{f'abn{h}': es[f'abn{h}'].mean() for h in HS},
                             **{f'placebo{h}': es[f'random_abn{h}'].mean() for h in HS},
                             **{f'matched{h}': es[f'matched_abn{h}'].mean() for h in HS},
                             share_up_day_t=(es.abn_t > 0).mean(), median_mult=(es.tv / es.a20).median()))
    return pd.DataFrame(rows)


def report(train_only):
    ev = prep()
    wins = ['TRAIN'] if train_only else ['TRAIN', 'HOLDOUT']
    tr = ev[ev.win == 'TRAIN']
    sotm_med = {s: tr.loc[tr.side == s, 'sotm_share'].median() for s in ('call', 'put')}
    g = grid(ev, wins, sotm_med)
    from math import erfc, sqrt
    g['p'] = [erfc(abs(t) / sqrt(2)) if t == t else np.nan for t in g.t_min]
    g['bh_q'] = np.nan
    for w in wins:  # Benjamini-Hochberg over each window's cells (descriptive)
        ix = (g.window == w) & g.p.notna()
        p = g.loc[ix, 'p'].to_numpy()
        o = np.argsort(p)
        q = np.empty(len(p))
        q[o] = np.minimum.accumulate((p[o] * len(p) / np.arange(1, len(p) + 1))[::-1])[::-1]
        g.loc[ix, 'bh_q'] = np.minimum(q, 1)
    picks = picks_from(g)
    sfx = '_train' if train_only else ''
    g.to_csv(OUT / f'stock_grid{sfx}.csv', index=False, float_format='%.6g')
    pk = pd.DataFrame(picks, columns=['kind', 'family', 'side', 'split', 'h']).merge(
        g, on=['family', 'side', 'split', 'h'])
    pk.to_csv(OUT / f'stock_picks{sfx}.csv', index=False, float_format='%.6g')
    cols = ['kind', 'family', 'side', 'split', 'h', 'window', 'n', 'effect', 't_date', 't_month', 't_min',
            'shuffle_p95', 'matched_effect', 'matched_t_min']
    print(pk[[c for c in cols if c in pk]].to_string())
    print('short-OTM medians (TRAIN):', sotm_med)
    if train_only:
        print(g.sort_values('t_min').to_string(max_rows=200))
        return
    b, s = baskets(wins)
    b.to_csv(OUT / 'stock_baskets.csv', index=False, float_format='%.6g')
    s.to_csv(OUT / 'stock_basket_weeks.csv', index=False, float_format='%.6g')
    paths(ev, wins).to_csv(OUT / 'stock_paths.csv', index=False, float_format='%.6g')
    cnt = ev.groupby(['win', 'side']).agg(events=('ticker', 'size'), tickers=('ticker', 'nunique'),
                                          dates=('d', 'nunique'), earn=('earn', 'mean'), sp500=('sp500', 'mean'),
                                          prem_spike=('prem_spike', 'mean'), median_prem_usd=('prem_usd', 'median'))
    cnt.to_csv(OUT / 'stock_counts.csv', float_format='%.6g')
    snap = json.loads((SCRATCH / 'snapshot.json').read_text())
    pd.DataFrame([dict(**snap, sotm_median_call=sotm_med['call'], sotm_median_put=sotm_med['put'])]).to_csv(
        OUT / 'stock_snapshot.csv', index=False)
    print(b.to_string())
    print(cnt.to_string())


if __name__ == '__main__':
    if sys.argv[1] == 'build':
        build()
    elif sys.argv[1] == 'build2':
        build2()
    elif sys.argv[1] == 'build3':
        build3()
    else:
        report('--train' in sys.argv)
