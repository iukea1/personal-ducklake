"""Iteration-2 (data audit, 2026-12-08): the single-stock primary rerun ONCE on corrected data, plus the corrected
side table, path and weekly baskets. Needs `stock.py build3` (stock_build3.sql) scratch files.

    .venv/bin/python research/put_call_volume/stock_corrected.py     # -> out/corrected_stock_*.csv

Corrections: B1 universe (non-ETF option tickers incl. delisted / renamed firms), B2 return_tr with suspect jumps
(version A keeps all, version B drops uncorroborated ones and every window containing one), I3 spikes the session
before an ex-dividend date excluded (reported separately), I4 events with a split in [t-20, t] excluded, I5 source
gap sessions NULL in the volume bases, base floor a20 >= 100. Placebos are rebuilt the same way as the study's
(5 random same-stock days; 5 same-stock days in the same day-t move quintile) plus the post-review nearest-move one.
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stock as S  # noqa: E402
from robust_stock import fe_reg, side_of  # noqa: E402

OUT = HERE / 'out'
SCR = Path(tempfile.gettempdir()) / 'stock-lake-research' / 'put_call_volume'
HS = [1, 5, 21]
RNG = np.random.default_rng(20261208)


def placebo_means(ev, pool, cols, how):
    """Mean of `cols` over 5 placebo days per event. how: random | quintile | nearest."""
    out = {}
    pg = {k: g for k, g in pool.groupby(['ticker', 'win'])}
    for key, e in ev.groupby(['ticker', 'win']):
        g = pg.get(key)
        if g is None or not len(g):
            continue
        if how == 'nearest':
            g = g.sort_values('abn_t')
            a = g.abn_t.to_numpy()
            vals = g[cols].to_numpy()
            for i, x in zip(e.index, e.abn_t.to_numpy()):
                j = np.searchsorted(a, x)
                c = np.arange(max(0, j - 5), min(len(a), j + 5))
                out[i] = np.nanmean(vals[c[np.argsort(np.abs(a[c] - x))[:5]]], axis=0)
        elif how == 'random':
            vals = g[cols].to_numpy()
            perm = RNG.permutation(len(g))
            for k, i in enumerate(e.index):
                pick = perm[(5 * k) % len(g):(5 * k) % len(g) + 5]
                if len(pick):
                    out[i] = np.nanmean(vals[pick], axis=0)
        else:  # quintile of the day-t move
            for q, eq in e.groupby('mq'):
                gq = g[g.mq == q]
                if not len(gq):
                    continue
                vals = gq[cols].to_numpy()
                perm = RNG.permutation(len(gq))
                for k, i in enumerate(eq.index):
                    pick = perm[(5 * k) % len(gq):(5 * k) % len(gq) + 5]
                    if len(pick):
                        out[i] = np.nanmean(vals[pick], axis=0)
    return pd.DataFrame.from_dict(out, orient='index', columns=[f'{how}_{c}' for c in cols])


def robust(c, spikes, pool):
    """Iteration 3: balance table, 1-point caliper and ticker fixed-effects regression on the corrected data,
    versions A and B (ex-dividend and split spikes out; B also drops dropped-jump events)."""
    bal, cal, reg = [], [], []
    for pre, ver in (('a', 'A'), ('b', 'B')):
        ev = spikes[~spikes.split_recent & ~spikes.exdiv_next].copy()
        if pre == 'b':
            ev = ev[~ev.drop_t]
        ev = ev[ev.side.isin(['call', 'put', 'mixed'])]
        cols = ['abn_t'] + [f'{pre}{h}' for h in HS]
        ev = ev.join(placebo_means(ev, pool, cols, 'nearest'))
        ev['gap'] = (ev.abn_t - ev.nearest_abn_t).abs()
        for h in HS:
            ev[f'n{h}'] = ev[f'{pre}{h}'] - ev[f'nearest_{pre}{h}']
            ev[f'c{h}'] = ev[f'n{h}'].where(ev.gap <= 0.01)
        for w in ('TRAIN', 'HOLDOUT'):
            e = ev[ev.win == w]
            for sd in ('call', 'put'):
                es = e[e.side == sd]
                k = es.gap <= 0.01
                bal.append(dict(version=ver, window=w, side=sd, n=len(es), event_day_t_pct=es.abn_t.mean() * 100,
                                nearest_day_t_pct=es.nearest_abn_t.mean() * 100, share_gap_over_1pt=(~k).mean(),
                                event_day_t_within_pct=es.abn_t[k].mean() * 100,
                                nearest_day_t_within_pct=es.nearest_abn_t[k].mean() * 100))
            for col, lab in (('n', 'nearest-move'), ('c', 'nearest-move, gap <= 1 pt')):
                r = S.call_put_spread(e, 5, col, np.random.default_rng(20261208))
                cal.append(dict(version=ver, window=w, placebo=lab, n=r['n'], spread_pp=r['effect'] * 100,
                                t_min=r['t_min'], shuffle_p95_pp=r['shuffle_p95'] * 100))
        keep = c[c.ticker.isin(set(ev.ticker))].copy()
        keep = keep[~keep.split_recent & ~(keep.spike & keep.exdiv_next)]
        if pre == 'b':
            keep = keep[~(keep.spike & keep.drop_t)]
        for w in ('TRAIN', 'HOLDOUT'):
            df = keep[keep.win == w].copy()
            df['side'] = np.where(df.spike, df.side, 'none')
            knots = np.quantile(df.abn_t, [.01, .05, .1, .25, .5, .75, .9, .95, .99])
            for h in HS:
                reg.append(dict(version=ver, window=w, h=h, **fe_reg(df, f'{pre}{h}', knots)))
    pd.DataFrame(bal).to_csv(OUT / 'corrected_stock_balance.csv', index=False, float_format='%.6g')
    pd.DataFrame(cal).to_csv(OUT / 'corrected_stock_caliper.csv', index=False, float_format='%.6g')
    pd.DataFrame(reg).to_csv(OUT / 'corrected_stock_regression.csv', index=False, float_format='%.6g')
    x = spikes[spikes.drop_t & ~spikes.exdiv_next & ~spikes.split_recent]
    x.groupby(['win', 'side']).abn_t.agg(['size', 'mean', 'median', 'max', 'min']).mul(
        [1, 100, 100, 100, 100]).reset_index().to_csv(OUT / 'corrected_stock_dropped_jumps.csv', index=False, float_format='%.6g')


def main():
    c = pd.read_parquet(SCR / 'cand3.parquet')
    c['d'] = pd.to_datetime(c.d)
    c['month'] = c.d.dt.to_period('M').astype(str)
    c['side'] = np.where(c.spike, side_of(c), 'none')
    stats = pd.read_parquet(SCR / 'univ_stats.parquet')
    gaps = pd.read_parquet(SCR / 'gaps.parquet')
    old = pd.read_parquet(SCR / 'ev.parquet')[['ticker', 'si']].assign(in_original=True)
    c = c.merge(old, on=['ticker', 'si'], how='left')
    c['in_original'] = c.in_original.fillna(False).astype(bool)

    spikes = c[c.spike]
    counts = spikes.groupby(['win', 'side']).agg(spikes=('ticker', 'size'), split_recent=('split_recent', 'sum'),
                                                exdiv_next=('exdiv_next', 'sum'), on_jump_day=('jump_t', 'sum'),
                                                on_dropped_jump=('drop_t', 'sum'), in_original=('in_original', 'sum'),
                                                delisting_return_used=('delist_used', 'sum')).reset_index()
    counts.to_csv(OUT / 'corrected_stock_counts.csv', index=False)
    stats.assign(gap_sessions=len(gaps), gap_dates=', '.join(str(x.date()) for x in pd.to_datetime(gaps.d))).to_csv(
        OUT / 'corrected_stock_universe.csv', index=False)

    pool = c[~c.spike & ~c.split_recent]
    rows, side_rows = [], []
    for ver, pre in (('A: return_tr, all jumps kept', 'a'), ('B: uncorroborated jumps dropped', 'b')):
        for excl_div in (True, False):
            ev = spikes[~spikes.split_recent & (~spikes.exdiv_next if excl_div else True)].copy()
            if pre == 'b':
                ev = ev[~ev.drop_t]
            ev = ev[ev.side.isin(['call', 'put', 'mixed'])]
            bps = ev.groupby('win').abn_t.quantile([.2, .4, .6, .8]).unstack()
            def q(df):
                b = bps.loc[df.win].to_numpy()
                return 1 + (df.abn_t.to_numpy()[:, None] > b).sum(axis=1)
            ev['mq'] = q(ev)
            pl = pool[pool.win.isin(ev.win.unique())].copy()
            pl['mq'] = q(pl)
            cols = ['abn_t'] + [f'{pre}{h}' for h in HS]
            for how in ('random', 'quintile', 'nearest'):
                ev = ev.join(placebo_means(ev, pl, cols, how))
            for h in HS:
                ev[f'd{h}'] = ev[f'{pre}{h}'] - ev[f'random_{pre}{h}']
                ev[f'm{h}'] = ev[f'{pre}{h}'] - ev[f'quintile_{pre}{h}']
                ev[f'n{h}'] = ev[f'{pre}{h}'] - ev[f'nearest_{pre}{h}']
            rng_state = np.random.default_rng(20261208)
            for w in ('TRAIN', 'HOLDOUT'):
                e = ev[ev.win == w]
                for col, lab in (('m', 'quintile-matched (pre-registered design)'), ('n', 'nearest-move'), ('d', 'random')):
                    r = S.call_put_spread(e, 5, col, rng_state)
                    rows.append(dict(version=ver, exdiv_excluded=excl_div, window=w, placebo=lab, n=r['n'],
                                     spread_pp=r['effect'] * 100, t_min=r['t_min'], shuffle_p95_pp=r['shuffle_p95'] * 100))
                if excl_div:
                    for s in ('call', 'put'):
                        es = e[e.side == s]
                        r = dict(version=ver, window=w, side=s, n=len(es), day_t_pct=es.abn_t.mean() * 100,
                                 quintile_placebo_day_t_pct=es.quintile_abn_t.mean() * 100,
                                 nearest_placebo_day_t_pct=es.nearest_abn_t.mean() * 100)
                        for h in HS:
                            st = S.cell_stats(es, h, 'd')
                            r[f'effect{h}_pp'] = st.get('effect', np.nan) * 100
                            r[f't{h}'] = st.get('t_min')
                        side_rows.append(r)
            if pre == 'a' and excl_div:
                ev_a = ev
    pd.DataFrame(rows).to_csv(OUT / 'corrected_stock_primary.csv', index=False, float_format='%.6g')
    pd.DataFrame(side_rows).to_csv(OUT / 'corrected_stock_sides.csv', index=False, float_format='%.6g')

    # ex-dividend call spikes, split out (version A)
    ex = spikes[spikes.exdiv_next & ~spikes.split_recent]
    ex.groupby(['win', 'side']).agg(n=('ticker', 'size'), day_t_pct=('abn_t', lambda x: x.mean() * 100),
                                    a5_pct=('a5', lambda x: x.mean() * 100)).reset_index().to_csv(
        OUT / 'corrected_stock_exdiv.csv', index=False, float_format='%.6g')

    # corrected path (version B returns, version A event set minus dropped-jump days) and weekly baskets (version A)
    px = pd.read_parquet(SCR / 'pxd3.parquet')
    px['a'] = px.rb - px.spy_r  # path uses version B: uncorroborated jumps count as 0
    A = px.pivot_table(index='symbol', columns='si', values='a')
    R = px.pivot_table(index='symbol', columns='si', values='rb')  # baskets on version B returns (dropped jumps count as 0)
    spy = px.drop_duplicates('si').set_index('si').spy_r.sort_index()
    pos = {s: i for i, s in enumerate(A.columns)}
    offs = np.arange(-5, 22)

    def car(tick, si):
        r = A.index.get_indexer(tick)
        out = np.zeros((len(tick), len(offs)))
        for j, o in enumerate(offs):
            cc = np.array([pos.get(s + o, -1) for s in si])
            ok = (r >= 0) & (cc >= 0)
            v = np.full(len(tick), np.nan)
            v[ok] = A.to_numpy()[r[ok], cc[ok]]
            out[:, j] = np.nan_to_num(v)
        return np.cumsum(out, axis=1)

    rows = []
    for w in ('TRAIN', 'HOLDOUT'):
        for s in ('call', 'put'):
            e = ev_a[(ev_a.win == w) & (ev_a.side == s) & ~ev_a.drop_t]
            M_ = car(e.psym.to_numpy(), e.si.to_numpy())  # prices live under the (renamed) price symbol
            for j, o in enumerate(offs):
                v = M_[:, j]
                g = pd.Series(v - v.mean()).groupby(e.d.to_numpy()).sum().to_numpy()
                se = np.sqrt((g ** 2).sum() * len(g) / (len(g) - 1)) / len(v)
                rows.append(dict(window=w, side=s, offset=int(o), n=len(v), car_pct=v.mean() * 100,
                                 lo95_pct=(v.mean() - 1.96 * se) * 100, hi95_pct=(v.mean() + 1.96 * se) * 100))
    pd.DataFrame(rows).to_csv(OUT / 'corrected_stock_car.csv', index=False, float_format='%.6g')

    ses = c.drop_duplicates('si').set_index('si').d.sort_index()
    wk_of = ses.dt.to_period('W-SUN')
    last_si = ses.groupby(wk_of).apply(lambda x: x.index.max())
    Rv = R.to_numpy()
    rp = {s: i for i, s in enumerate(R.columns)}

    def hold(tick, ent):
        r = R.index.get_indexer([tick])[0]
        cols = [rp[s] for s in range(ent + 1, ent + 6) if s in rp]
        v = Rv[r, cols]
        v = v[~np.isnan(v)]
        sp = spy.reindex(range(ent + 1, ent + 6)).dropna().to_numpy()
        return np.prod(1 + v) - 1, np.prod(1 + sp) - 1

    legs = []
    for _, e in ev_a.iterrows():
        wk = wk_of[e.si]
        ent = last_si[wk] + 1
        if ent + 5 > ses.index.max():
            continue
        r_, s_ = hold(e.psym, ent)
        legs.append(dict(win=e.win, side=e.side, wk=str(wk), ticker=e.ticker, ret=r_, spy=s_))
    lg = pd.DataFrame(legs).drop_duplicates(['wk', 'ticker', 'side'])
    rows = []
    for w in ('TRAIN', 'HOLDOUT'):
        x = lg[lg.win == w]
        cw = x[x.side == 'call'].groupby('wk').agg(g=('ret', 'mean'), s=('spy', 'first'), n=('ticker', 'size'))
        pw = x[x.side == 'put'].groupby('wk').agg(g=('ret', 'mean'), s=('spy', 'first'), n=('ticker', 'size'))
        aw = x.groupby('wk').agg(g=('ret', 'mean'), s=('spy', 'first'), n=('ticker', 'size'))
        jw = cw.join(pw, lsuffix='_c', rsuffix='_p', how='inner') if False else cw.add_suffix('_c').join(pw.add_suffix('_p'), how='inner')
        forms = {'long call-led - SPY': (cw.g - cw.s, 2, cw.n), 'short put-led vs SPY': (-(pw.g - pw.s), 2, pw.n),
                 'long call-led / short put-led': (jw.g_c - jw.g_p, 4, jw.n_c + jw.n_p),
                 'long all spikes - SPY (control)': (aw.g - aw.s, 2, aw.n)}
        for nm, (gross, legs_n, n) in forms.items():
            for cost in (0.001, 0.003):
                net = gross - legs_n / 2 * 2 * cost
                rows.append(dict(window=w, form=nm, one_way_cost_bp=cost * 1e4, weeks=len(net),
                                 mean_week_gross_pct=gross.mean() * 100, mean_week_net_pct=net.mean() * 100,
                                 t_net=net.mean() / (net.std() / np.sqrt(len(net))), names_per_week=n.mean()))
    pd.DataFrame(rows).to_csv(OUT / 'corrected_stock_baskets.csv', index=False, float_format='%.6g')

    robust(c, spikes, pool)
    for f in ('counts', 'universe', 'primary', 'sides', 'exdiv', 'baskets', 'balance', 'caliper', 'regression', 'dropped_jumps'):
        print(f, '\n', pd.read_csv(OUT / f'corrected_stock_{f}.csv').to_string(), flush=True)


if __name__ == '__main__':
    main()
