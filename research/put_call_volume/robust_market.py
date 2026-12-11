"""Post-review (2026-12-08) descriptive robustness for angle A. No picks, no verdict bars: reads only.

    .venv/bin/python research/put_call_volume/robust_market.py     # -> out/robust_market_*.csv

1. Regression across the grid: SPX forward return on the put/call percentile and the VIX percentile (both vs the
   previous 252 sessions), Newey-West t (lag = horizon), every product x horizon x window.
2. The primary's VIX-tercile effects and their day-weighted mean.
3. Drawdown odds (SPX >= 10% below the t+1 close within 63 sessions) after high / low states, all three products,
   with a stationary block bootstrap 90% interval of (state - all days) and the number of distinct episodes.
4. Open-interest put/call (Cboe daily JSON, 2019-10-07 on): high / low states vs SPX 21 sessions later.
5. Embargo check: the primary on TRAIN with signal dates whose forward window crosses 2015-01-01 dropped.
6. The weekly peak of the EQUITY r10 percentile around the 2025-03/04 sell-off.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
sys.path.insert(0, str(HERE))
import market as M  # noqa: E402
from research._lake import connect  # noqa: E402

OUT = HERE / 'out'
RNG = np.random.default_rng(20261208)


def load_extra():
    db = connect('2GB')
    oi = db.execute("""SELECT trade_date, product, oi_pc_ratio FROM lake.cboe_put_call_daily
        WHERE product IN ('TOTAL', 'EQUITY', 'INDEX', 'SPX') AND oi_pc_ratio > 0""").df()
    return oi


def main():
    pc, mk, ff, spy, snap = M.load()
    m = M.build(pc, mk)
    m['vix_pct'] = pd.Series(M.pct_rank_prev(m.vix), index=m.index)
    rows = []
    # 1. regression
    for w, (a, b) in M.WINDOWS.items():
        df = m.loc[a:b]
        for p in M.PRODUCTS:
            for h in M.HORIZONS:
                d = df[[f'{p}_p10', 'vix_pct', f'f{h}']].dropna()
                if len(d) < 300:
                    continue
                X = np.column_stack([np.ones(len(d)), d[f'{p}_p10'], d.vix_pct])
                y = d[f'f{h}'].to_numpy()
                XtX = np.linalg.inv(X.T @ X)
                beta = XtX @ X.T @ y
                u = X * (y - X @ beta)[:, None]
                S = u.T @ u
                for L in range(1, h + 1):
                    G = u[L:].T @ u[:-L]
                    S += (1 - L / (h + 1)) * (G + G.T)
                se = np.sqrt(np.diag(XtX @ S @ XtX))
                rows.append(dict(window=w, product=p, h=h, n=len(d), b_pc_pp=beta[1] * 100, t_pc=beta[1] / se[1],
                                 b_vix_pp=beta[2] * 100, t_vix=beta[2] / se[2],
                                 corr_pc_vix=np.corrcoef(d[f'{p}_p10'], d.vix_pct)[0, 1]))
    pd.DataFrame(rows).to_csv(OUT / 'robust_market_regression.csv', index=False, float_format='%.6g')

    # 2. VIX terciles, day-weighted
    ctl = pd.read_csv(OUT / 'market_controls.csv')
    v = ctl[ctl.control.str.startswith('vix_tercile')]
    vw = v.groupby('window').apply(lambda x: pd.Series({'weighted_effect_pp': (x.effect * x.n_state).sum() / x.n_state.sum() * 100,
                                                       'n_state': x.n_state.sum()}), include_groups=False).reset_index()
    vw.to_csv(OUT / 'robust_market_vix_weighted.csv', index=False, float_format='%.6g')

    # 3. drawdown odds with bootstrap and episodes
    rows = []
    for w, (a, b) in M.WINDOWS.items():
        df = m.loc[a:b]
        for p in ('EQUITY', 'TOTAL', 'INDEX', 'SPX'):
            d = df[[f'{p}_p10', 'dd10_63']].dropna()
            if len(d) < 300:
                continue
            y = d.dd10_63.to_numpy()
            for st in ('high', 'low'):
                s = ((d[f'{p}_p10'] >= .9) if st == 'high' else (d[f'{p}_p10'] <= .1)).to_numpy()
                diff = y[s].mean() - y.mean()
                bs = []
                for _ in range(2000):
                    ix = M.stationary_idx_fast(len(y), 63, RNG)
                    if s[ix].sum():
                        bs.append(y[ix][s[ix]].mean() - y[ix].mean())
                idx = np.flatnonzero(s)
                episodes = 1 + int((np.diff(idx) > 21).sum()) if len(idx) else 0
                rows.append(dict(window=w, product=p, state=st, n_days=int(s.sum()), episodes=episodes,
                                 pct_state=y[s].mean() * 100, pct_all=y.mean() * 100, diff_pp=diff * 100,
                                 lo90_pp=np.quantile(bs, .05) * 100, hi90_pp=np.quantile(bs, .95) * 100))
    pd.DataFrame(rows).to_csv(OUT / 'robust_market_drawdown.csv', index=False, float_format='%.6g')

    # 4. open-interest put/call, descriptive (2019-10-07 on: inside HOLDOUT)
    oi = load_extra()
    oi['trade_date'] = pd.to_datetime(oi.trade_date)
    rows = []
    for p in M.PRODUCTS:
        sr = oi[oi['product'] == p].set_index('trade_date').oi_pc_ratio.sort_index()
        sr = sr[sr.index.isin(m.index)]
        pct = pd.Series(M.pct_rank_prev(sr), index=sr.index)
        d = pd.DataFrame({'pct': pct}).join(m[['f21']]).dropna()
        y = d.f21.to_numpy()
        for st in ('high', 'low'):
            s = ((d.pct >= .9) if st == 'high' else (d.pct <= .1)).to_numpy().astype(float)
            if s.sum() < 20:
                continue
            b, t = M.nw_t(y, s, 21)
            rows.append(dict(product=p, state=st, start=d.index.min().date(), end=d.index.max().date(), n=len(d),
                             n_state=int(s.sum()), effect_pp=(y[s == 1].mean() - y.mean()) * 100, t_nw=t))
    pd.DataFrame(rows).to_csv(OUT / 'robust_market_oi.csv', index=False, float_format='%.6g')

    # 5. embargo: TRAIN primary without signals whose 21-session forward window reaches 2015
    tr = m.loc['2003-10-17':'2014-12-31']
    cut = tr.index[-(21 + 1)]
    bf = M.boot_factory()
    full = M.cell(tr, 'EQUITY_p10', 'high', 21, bf)
    emb = M.cell(tr.loc[:cut], 'EQUITY_p10', 'high', 21, bf)
    pd.DataFrame([dict(version='as run', **{k: full[k] for k in ('n', 'n_state', 'effect', 't_min')}),
                  dict(version=f'embargoed (signals to {cut.date()})', **{k: emb[k] for k in ('n', 'n_state', 'effect', 't_min')})]
                 ).to_csv(OUT / 'robust_market_embargo.csv', index=False, float_format='%.6g')

    # 6. peak percentile around the 2025 sell-off
    pk = m.loc['2025-02-15':'2025-05-31', ['EQUITY_p10', 'spx']]
    dd = (m.spx / m.spx.cummax() - 1).loc['2025-02-15':'2025-05-31']
    pd.DataFrame([dict(period='2025-02-15..2025-05-31', max_equity_r10_pct=pk.EQUITY_p10.max(),
                       date_of_max=pk.EQUITY_p10.idxmax().date(), spx_max_drawdown=dd.min(),
                       date_of_low=dd.idxmin().date())]).to_csv(OUT / 'robust_market_2025.csv', index=False,
                                                              float_format='%.6g')
    for f in ('regression', 'vix_weighted', 'drawdown', 'oi', 'embargo', '2025'):
        print(f, '\n', pd.read_csv(OUT / f'robust_market_{f}.csv').to_string(), flush=True)


if __name__ == '__main__':
    main()
