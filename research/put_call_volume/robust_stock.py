"""Post-review (2026-12-08) descriptive robustness for angle B / C2. No picks, no verdict bars: reads only.

    .venv/bin/python research/put_call_volume/stock.py build2      # lake -> scratch cand2 / pxd / jumps parquet
    .venv/bin/python research/put_call_volume/robust_stock.py      # -> out/robust_stock_*.csv

1. Balance of the day-t move: events vs random, original matched-move and nearest-move placebos.
2. Nearest-move placebo: per event the 5 non-spike days of the same stock and window with the closest day-t move.
3. Regression: forward abnormal return on a linear spline of the day-t move + call / put / mixed spike dummies,
   ticker fixed effects (within transform), SEs clustered by date; sample = every candidate day of spike stocks.
4. Raw control: the primary with `return_tr` (suspect-jump days kept in forward windows) instead of the clean return.
5. Cumulative abnormal return (sum of daily stock - SPY) from 5 sessions before to 21 after, events vs random placebo,
   95% intervals clustered by event date.
6. Embargo: TRAIN events whose 21-session window crosses 2025-07-01 dropped.
7. C2 details: names per leg, weekly turnover, entry lag (sessions from the spike to the basket entry).
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stock as S  # noqa: E402

OUT = HERE / 'out'
SCR = Path(tempfile.gettempdir()) / 'stock-lake-research' / 'put_call_volume'
HS = [1, 5, 21]


def side_of(df):
    cm = df.cv / np.maximum(df.c20, 1)
    pm = df.pv / np.maximum(df.p20, 1)
    return np.where((cm >= 3) & (cm >= 2 * pm), 'call', np.where((pm >= 3) & (pm >= 2 * cm), 'put', 'mixed'))


def nearest(events, pool, k=5):
    """Per event, mean forward returns of the k pool days (same ticker, window) with the closest abn_t."""
    out = []
    pg = {key: g.sort_values('abn_t') for key, g in pool.groupby(['ticker', 'win'])}
    cols = ['abn_t', 'abn1', 'abn5', 'abn21', 'raw1', 'raw5', 'raw21']
    for key, ev in events.groupby(['ticker', 'win']):
        g = pg.get(key)
        if g is None or len(g) == 0:
            continue
        a = g.abn_t.to_numpy()
        vals = g[cols].to_numpy()
        for i, x in zip(ev.index, ev.abn_t.to_numpy()):
            j = np.searchsorted(a, x)
            lo, hi = max(0, j - k), min(len(a), j + k)
            cand = np.arange(lo, hi)
            pick = cand[np.argsort(np.abs(a[cand] - x))[:k]]
            out.append((i, len(pick), *np.nanmean(vals[pick], axis=0)))
    return pd.DataFrame(out, columns=['idx', 'n_match'] + [f'nm_{c}' for c in cols]).set_index('idx')


def spline(x, knots):
    return np.column_stack([x] + [np.maximum(x - k, 0) for k in knots])


def fe_reg(df, ycol, knots):
    """y ~ spline(abn_t) + call + put + mixed, ticker FE (demeaned), date-clustered SEs."""
    d = df[['ticker', 'd', ycol, 'abn_t', 'side']].dropna(subset=[ycol])
    X = np.column_stack([spline(d.abn_t.to_numpy(), knots),
                         (d.side == 'call').to_numpy(float), (d.side == 'put').to_numpy(float),
                         (d.side == 'mixed').to_numpy(float)])
    y = d[ycol].to_numpy()
    g = d.ticker.to_numpy()
    Xd = X - pd.DataFrame(X).groupby(g).transform('mean').to_numpy()
    yd = y - pd.Series(y).groupby(g).transform('mean').to_numpy()
    XtX = np.linalg.pinv(Xd.T @ Xd)
    b = XtX @ Xd.T @ yd
    u = Xd * (yd - Xd @ b)[:, None]
    Sg = pd.DataFrame(u).groupby(d.d.to_numpy()).sum().to_numpy()
    G = len(Sg)
    V = XtX @ (Sg.T @ Sg) @ XtX * G / (G - 1)
    k = X.shape[1]
    ic, ip, im = k - 3, k - 2, k - 1
    cp = b[ic] - b[ip]
    se_cp = np.sqrt(V[ic, ic] + V[ip, ip] - 2 * V[ic, ip])
    return dict(n=len(d), n_dates=G, call_pp=b[ic] * 100, t_call=b[ic] / np.sqrt(V[ic, ic]),
                put_pp=b[ip] * 100, t_put=b[ip] / np.sqrt(V[ip, ip]), mixed_pp=b[im] * 100,
                t_mixed=b[im] / np.sqrt(V[im, im]), call_minus_put_pp=cp * 100, t_call_minus_put=cp / se_cp)


def main():
    c2 = pd.read_parquet(SCR / 'cand2.parquet')
    c2['d'] = pd.to_datetime(c2.d)
    c2['side'] = np.where(c2.spike, side_of(c2), 'none')
    ev0 = S.prep()  # the study's events with the original placebos (random, matched)
    ev = ev0.merge(c2[['ticker', 'si', 'raw1', 'raw5', 'raw21']].rename(columns=lambda c: c if c in ('ticker', 'si') else c + '_new'),
                   on=['ticker', 'si'], how='left')
    pool = c2[~c2.spike]
    nm = nearest(ev, pool)
    ev = ev.join(nm)
    for h in HS:
        ev[f'n{h}'] = ev[f'abn{h}'] - ev[f'nm_abn{h}']

    # 1. balance
    rows = []
    for (w, s), e in ev[ev.side.isin(['call', 'put'])].groupby(['win', 'side']):
        rows.append(dict(window=w, side=s, events=len(e), event_abn_t_pct=e.abn_t.mean() * 100,
                         random_abn_t_pct=e.random_abn_t.mean() * 100,
                         orig_matched_abn_t_pct=e.matched_abn_t.mean() * 100,
                         orig_matched_missing=int(e.matched_abn_t.isna().sum()),
                         orig_matched_missing_mean_abn_t_pct=e.loc[e.matched_abn_t.isna(), 'abn_t'].mean() * 100,
                         nearest_abn_t_pct=e.nm_abn_t.mean() * 100, nearest_missing=int(e.nm_abn_t.isna().sum()),
                         nearest_median_abs_gap_pct=(e.abn_t - e.nm_abn_t).abs().median() * 100,
                         nearest_share_gap_over_1pt=((e.abn_t - e.nm_abn_t).abs() > 0.01).mean(),
                         nearest_abn_t_pct_gap_le_1pt=e.loc[(e.abn_t - e.nm_abn_t).abs() <= 0.01, 'nm_abn_t'].mean() * 100,
                         event_abn_t_pct_gap_le_1pt=e.loc[(e.abn_t - e.nm_abn_t).abs() <= 0.01, 'abn_t'].mean() * 100))
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_balance.csv', index=False, float_format='%.6g')

    # 2. primary spread and sides vs the nearest-move placebo (+ the original figures for reference)
    rows = []
    for w in ('TRAIN', 'HOLDOUT'):
        e = ev[ev.win == w]
        for h in HS:
            for col, lab in (('m', 'original matched (partly move-matched)'), ('n', 'nearest-move matched'),
                             ('c', 'nearest-move, gap <= 1 pt'), ('d', 'random same-stock')):
                e = e.assign(**{f'c{h}': e[f'n{h}'].where((e.abn_t - e.nm_abn_t).abs() <= 0.01)})
                v = e[e.side.isin(['call', 'put'])][['d', 'month', 'side', f'{col}{h}']].dropna()
                x = (v.side == 'call').astype(float).to_numpy()
                b, td = S.cl_t_diff(v[f'{col}{h}'], x, v.d)
                _, tm = S.cl_t_diff(v[f'{col}{h}'], x, v.month)
                r = dict(window=w, h=h, placebo=lab, n=len(v), spread_pp=b * 100, t_min=np.sign(b) * min(abs(td), abs(tm)))
                for s in ('call', 'put'):
                    st = S.cell_stats(e[e.side == s], h, col)
                    r[f'{s}_pp'] = st.get('effect', np.nan) * 100
                    r[f'{s}_t'] = st.get('t_min')
                rows.append(r)
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_matched.csv', index=False, float_format='%.6g')

    # 3. fixed-effects regression on every candidate day of spike stocks
    rows = []
    tick = set(ev.ticker)
    for w in ('TRAIN', 'HOLDOUT'):
        df = c2[(c2.win == w) & c2.ticker.isin(tick)]
        knots = np.quantile(df.abn_t, [.01, .05, .1, .25, .5, .75, .9, .95, .99])
        for h in HS:
            rows.append(dict(window=w, h=h, **fe_reg(df, f'abn{h}', knots)))
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_regression.csv', index=False, float_format='%.6g')

    # 4. raw control (forward windows keep suspect-jump days, return_tr)
    pl = pd.read_parquet(SCR / 'plr.parquet')
    pr = pl[pl.kind == 'random'].merge(c2[['ticker', 'si', 'raw1', 'raw5', 'raw21']], left_on=['ticker', 'psi'],
                                       right_on=['ticker', 'si'], how='left', suffixes=('_old', ''))
    prm = pr.groupby(['ticker', 'win', 'esi'])[['raw1', 'raw5', 'raw21']].mean().add_prefix('pr_').reset_index()
    ev = ev.merge(prm.rename(columns={'esi': 'si'}), on=['ticker', 'win', 'si'], how='left')
    rows = []
    for w in ('TRAIN', 'HOLDOUT'):
        e = ev[ev.win == w]
        for h in HS:
            e = e.assign(**{f'q{h}': e[f'raw{h}_new'] - e[f'pr_raw{h}']})
            for s in ('call', 'put'):
                cl, rw = S.cell_stats(e[e.side == s], h, 'd'), S.cell_stats(e[e.side == s], h, 'q')
                rows.append(dict(window=w, side=s, h=h, clean_pp=cl.get('effect', np.nan) * 100, clean_t=cl.get('t_min'),
                                 raw_pp=rw.get('effect', np.nan) * 100, raw_t=rw.get('t_min'),
                                 events_with_jump_in_window=int((e[e.side == s][f'raw{h}_new'] - e[e.side == s][f'abn{h}']).abs().gt(1e-9).sum())))
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_raw.csv', index=False, float_format='%.6g')
    pd.read_parquet(SCR / 'jumps.parquet').to_csv(OUT / 'robust_stock_jumps.csv', index=False)

    # 5. cumulative abnormal return paths -5..+21
    px = pd.read_parquet(SCR / 'pxd.parquet')
    px['a'] = px.r.fillna(0) - px.spy_r
    A = px.pivot_table(index='symbol', columns='si', values='a')
    cols_si = A.columns.to_numpy()
    Av = A.to_numpy()
    pos = {s: i for i, s in enumerate(cols_si)}
    offs = np.arange(-5, 22)

    def car(tick, si):
        r = A.index.get_indexer(tick)
        out = np.full((len(tick), len(offs)), np.nan)
        for j, o in enumerate(offs):
            c = np.array([pos.get(s + o, -1) for s in si])
            ok = (r >= 0) & (c >= 0)
            out[ok, j] = Av[r[ok], c[ok]]
        out = np.where(np.isnan(out), 0, out)
        return np.cumsum(out, axis=1)

    rows = []
    prand = pl[pl.kind == 'random'][['ticker', 'win', 'esi', 'psi']]
    for w in ('TRAIN', 'HOLDOUT'):
        for s in ('call', 'put', 'mixed'):
            e = ev[(ev.win == w) & (ev.side == s)]
            ce = car(e.ticker.to_numpy(), e.si.to_numpy())
            p = prand.merge(e[['ticker', 'si', 'd']], left_on=['ticker', 'esi'], right_on=['ticker', 'si'])
            cp = car(p.ticker.to_numpy(), p.psi.to_numpy())
            for lab, M, dates in (('event', ce, e.d.to_numpy()), ('placebo', cp, p.d.to_numpy())):
                for j, o in enumerate(offs):
                    v = M[:, j]
                    g = pd.Series(v - v.mean()).groupby(dates).sum().to_numpy()
                    se = np.sqrt((g ** 2).sum() * len(g) / (len(g) - 1)) / len(v)
                    rows.append(dict(window=w, side=s, series=lab, offset=int(o), n=len(v), car_pct=v.mean() * 100,
                                     lo95_pct=(v.mean() - 1.96 * se) * 100, hi95_pct=(v.mean() + 1.96 * se) * 100))
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_car.csv', index=False, float_format='%.6g')

    # 6. embargo: drop TRAIN events within 21 sessions of 2025-07-01
    last_tr = ev[ev.win == 'TRAIN'].si.max()
    rows = []
    for lab, e in (('as run', ev[ev.win == 'TRAIN']), ('embargoed', ev[(ev.win == 'TRAIN') & (ev.si <= last_tr - 21)])):
        v = e[e.side.isin(['call', 'put'])][['d', 'month', 'side', 'm5']].dropna()
        b, td = S.cl_t_diff(v.m5, (v.side == 'call').astype(float), v.d)
        _, tm = S.cl_t_diff(v.m5, (v.side == 'call').astype(float), v.month)
        rows.append(dict(version=lab, n=len(v), spread_pp=b * 100, t_min=np.sign(b) * min(abs(td), abs(tm))))
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_embargo.csv', index=False, float_format='%.6g')

    # 7. C2 details
    wk = pd.read_parquet(SCR / 'wk.parquet')
    wk['wk'] = pd.to_datetime(wk.wk)
    evw = ev[['ticker', 'si', 'd']].assign(wk=ev.d.dt.to_period('W-SUN').dt.start_time)
    last = evw.sort_values('si').groupby(['ticker', 'wk']).si.last().reset_index()
    wk = wk.merge(last, on=['ticker', 'wk'], how='left')
    wk['lag'] = wk.ent - wk.si
    rows = []
    for w in ('TRAIN', 'HOLDOUT'):
        x = wk[wk.win == w].sort_values('wk')
        weeks = sorted(x.wk.unique())
        for leg in ('call', 'put', 'all'):
            y = x if leg == 'all' else x[x.side == leg]
            names = y.groupby('wk').ticker.apply(set)
            turn = [1 - len(names[b] & names[a]) / len(names[b]) for a, b in zip(weeks[:-1], weeks[1:])
                    if a in names and b in names and len(names[b])]
            rows.append(dict(window=w, leg=leg, weeks=len(names), names_per_week=y.groupby('wk').size().mean(),
                             turnover_mean=np.mean(turn), entry_lag_mean=y.lag.mean(), entry_lag_max=y.lag.max(),
                             entry_lag_min=y.lag.min()))
        both = x[x.side.isin(['call', 'put'])].groupby('wk').size()
        rows.append(dict(window=w, leg='call+put (L/S both legs)', weeks=len(both), names_per_week=both.mean()))
    pd.DataFrame(rows).to_csv(OUT / 'robust_stock_c2.csv', index=False, float_format='%.6g')

    for f in ('balance', 'matched', 'regression', 'raw', 'jumps', 'embargo', 'c2'):
        print(f, '\n', pd.read_csv(OUT / f'robust_stock_{f}.csv').to_string(), flush=True)
    car_ = pd.read_csv(OUT / 'robust_stock_car.csv')
    print(car_[car_.offset.isin([-5, -1, 0, 1, 5, 21])].to_string())


if __name__ == '__main__':
    main()
