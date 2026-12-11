"""Iteration-2 (data audit, 2026-12-08) corrections and sensitivities for angle A. Descriptive except the corrected
primary, which is rerun once.

    .venv/bin/python research/put_call_volume/market_corrected.py   # -> out/corrected_market_*.csv

I2  INDEX definition seam is 2006-11-01 in the stored data (archive INDEX includes ETF options before it): INDEX is
    used from 2006-11-01 with percentiles computed within that era; the seam control drops 252 sessions after
    2006-11-01 and 2019-10-07 (it used 2012-06-11 before).
    Sensitivity of the primary: r10 as the 10-session mean of ln(P/C), the 10-session median, and the mean of the
    daily ratio winsorized at its trailing-252 p99.
I1  Cboe's ratios are Cboe-venue volume. Cross-check 2024+ against the all-exchange (OPRA) single-stock P/C from
    option_volume_daily (non-ETF tickers, gap sessions dropped).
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
ERA = {'INDEX': '2006-11-01'}


def pct_era(s, start=None):
    s = s if start is None else s[s.index >= start]
    return pd.Series(M.pct_rank_prev(s), index=s.index)


def main():
    pc, mk, ff, spy, snap = M.load()
    m = M.build(pc, mk)
    pc = pc.copy()
    pc['trade_date'] = pd.to_datetime(pc.trade_date)
    # corrected INDEX: within-era percentiles from 2006-11-01
    s = pc[pc['product'] == 'INDEX'].set_index('trade_date').r.sort_index()
    s = s[s.index.isin(m.index)]
    m['INDEX_p1'] = pct_era(s, ERA['INDEX']).reindex(m.index)
    m['INDEX_p10'] = pct_era(s.rolling(10).mean(), ERA['INDEX']).reindex(m.index)
    # primary sensitivities (EQUITY)
    e = pc[pc['product'] == 'EQUITY'].set_index('trade_date').r.sort_index()
    e = e[e.index.isin(m.index)]
    m['EQ_ln'] = pd.Series(M.pct_rank_prev(np.log(e).rolling(10).mean()), index=e.index).reindex(m.index)
    m['EQ_med'] = pd.Series(M.pct_rank_prev(e.rolling(10).median()), index=e.index).reindex(m.index)
    p99 = e.rolling(252).quantile(0.99).shift(1)
    m['EQ_win'] = pd.Series(M.pct_rank_prev(e.clip(upper=p99).rolling(10).mean()), index=e.index).reindex(m.index)

    bf = M.boot_factory()
    rows = []
    for w, (a, b) in M.WINDOWS.items():
        df = m.loc[a:b]
        for lab, sig in (('primary as defined (EQUITY r10 mean)', 'EQUITY_p10'), ('r10 = mean of ln(P/C)', 'EQ_ln'),
                         ('r10 = 10-session median', 'EQ_med'), ('r10 = mean, daily ratio winsorized at trailing p99', 'EQ_win')):
            r = M.cell(df, sig, 'high', 21, bf)
            rows.append(dict(window=w, version=lab, n_state=r['n_state'], effect_pp=r['effect'] * 100, t_min=r['t_min'],
                             placebo_p95_pp=r['placebo_p95'] * 100))
        # seam control with the corrected seams
        keep = pd.Series(True, index=df.index)
        for sd in ('2006-11-01', '2019-10-07'):
            i0 = m.index.searchsorted(pd.Timestamp(sd))
            keep &= ~df.index.isin(m.index[i0:i0 + 252])
        r = M.cell(df[keep], 'EQUITY_p10', 'high', 21, bf)
        rows.append(dict(window=w, version='seams dropped (2006-11-01, 2019-10-07)', n_state=r['n_state'],
                         effect_pp=r['effect'] * 100, t_min=r['t_min'], placebo_p95_pp=r['placebo_p95'] * 100))
    pd.DataFrame(rows).to_csv(OUT / 'corrected_market_primary.csv', index=False, float_format='%.6g')

    # corrected INDEX cells (descriptive; would any pass the TRAIN screen?)
    rows = []
    for w, (a, b) in M.WINDOWS.items():
        df = m.loc[a:b]
        for tr in ('p1', 'p10'):
            for st in ('high', 'low'):
                for h in M.HORIZONS:
                    r = M.cell(df, f'INDEX_{tr}', st, h, bf)
                    if r:
                        rows.append(dict(window=w, product='INDEX (from 2006-11-01)', transform='r1' if tr == 'p1' else 'r10',
                                         state=st, h=h, n_state=r['n_state'], effect_pp=r['effect'] * 100,
                                         t_min=r['t_min'], beyond_placebo=r['beyond_placebo']))
    pd.DataFrame(rows).to_csv(OUT / 'corrected_market_index_cells.csv', index=False, float_format='%.6g')

    # I1: OPRA all-exchange single-stock P/C, 2024+
    db = connect('2GB')
    op = db.execute("""
        WITH u AS (SELECT DISTINCT o.ticker FROM lake.option_volume_daily o LEFT JOIN lake.security_master s ON s.symbol = o.ticker
                   WHERE o.class IN ('equity', 'other') AND coalesce(s.quote_type, '') NOT IN ('ETF', 'MUTUALFUND')),
        d AS (SELECT trade_date, sum(volume) FILTER (WHERE kind = 'P') AS p, sum(volume) FILTER (WHERE kind = 'C') AS c,
                     sum(volume) AS v FROM lake.option_volume_daily WHERE ticker IN (SELECT ticker FROM u) GROUP BY 1)
        SELECT trade_date, p / c AS opra_pc, v FROM d ORDER BY 1""").df()
    op['trade_date'] = pd.to_datetime(op.trade_date)
    op = op.set_index('trade_date')
    op = op[op.v >= 0.6 * op.v.rolling(21, center=True, min_periods=5).median()]  # drop source-gap sessions
    j = pd.DataFrame({'opra': op.opra_pc, 'cboe': e}).dropna()
    j['opra10'], j['cboe10'] = j.opra.rolling(10).mean(), j.cboe.rolling(10).mean()
    jj = j.dropna()
    top_o = jj.opra10 >= jj.opra10.quantile(0.9)
    top_c = jj.cboe10 >= jj.cboe10.quantile(0.9)
    opct = pd.Series(M.pct_rank_prev(j.opra10), index=j.index)
    d = pd.DataFrame({'p': opct}).join(m[['f21', 'EQUITY_p10']]).dropna()
    y = d.f21.to_numpy()
    s_hi = (d.p >= .9).to_numpy().astype(float)
    b_, t_ = M.nw_t(y, s_hi, 21) if s_hi.sum() >= 5 else (np.nan, np.nan)
    pd.DataFrame([dict(start=j.index.min().date(), end=j.index.max().date(), days=len(j),
                       corr_daily=j.opra.corr(j.cboe), corr_r10=jj.opra10.corr(jj.cboe10),
                       top_decile_days_opra=int(top_o.sum()), top_decile_shared=int((top_o & top_c).sum()),
                       mean_opra_pc=j.opra.mean(), mean_cboe_pc=j.cboe.mean(),
                       opra_high_days=int(s_hi.sum()), opra_high_start=d.index.min().date(),
                       opra_high_effect21_pp=(y[s_hi == 1].mean() - y.mean()) * 100 if s_hi.sum() else np.nan,
                       opra_high_t=t_, opra_high_overlap_with_cboe_high=int(((d.p >= .9) & (d.EQUITY_p10 >= .9)).sum()))]
                 ).to_csv(OUT / 'corrected_market_opra.csv', index=False, float_format='%.6g')
    # iteration 3: OPRA fear episodes, April 2025 share, first top-tenth dates in the 2025 sell-off
    idx = np.flatnonzero(s_hi == 1)
    apr = (d.index >= '2025-04-01') & (d.index <= '2025-04-30') & (s_hi == 1)
    ex = (s_hi == 1) & ~((d.index >= '2025-04-01') & (d.index <= '2025-04-30'))
    first_o = d.index[(d.p >= .9) & (d.index >= '2025-03-01')].min()
    cb = m.loc['2025-03-01':'2025-05-31', 'EQUITY_p10']
    pd.DataFrame([dict(opra_high_days=int(s_hi.sum()), episodes=1 + int((np.diff(idx) > 21).sum()) if len(idx) else 0,
                       days_in_april_2025=int(apr.sum()),
                       effect21_without_april_2025_pp=(y[ex].mean() - y.mean()) * 100,
                       opra_first_top_tenth_2025=first_o.date(), cboe_first_top_tenth_2025=cb[cb >= .9].index.min().date())]
                 ).to_csv(OUT / 'corrected_market_opra_episodes.csv', index=False, float_format='%.6g')

    # iteration 3: C1c, the corrected INDEX TRAIN pick as a rule (entry form: its TRAIN effect is positive),
    # in the market only for 1 session after an INDEX r1 high day, else T-bills; 5 bp per switch
    ffd = ff.copy()
    ffd['trade_date'] = pd.to_datetime(ffd.trade_date)
    full = M.timing(m, ffd, 'INDEX_p1', 'high', 1, 'entry')
    rows = []
    for w, (a, b) in M.WINDOWS.items():
        dd_ = full.loc[a:b].dropna(subset=['r'])
        if w == 'TRAIN':
            dd_ = dd_.loc['2007-11-01':]
        st = M.stats(dd_.r.to_numpy(), dd_.rf.to_numpy(), dd_['in'].to_numpy(), dd_.sw.to_numpy())
        sb = M.stats(dd_.bh.to_numpy(), dd_.rf.to_numpy())
        ci = M.boot_diff(dd_.r.to_numpy(), dd_.bh.to_numpy(), dd_.rf.to_numpy())
        rows.append(dict(rule='C1c INDEX r1 high, 1 session (entry)', window=w, start=dd_.index[0].date(),
                         end=dd_.index[-1].date(), **st, bh_sharpe_excess=sb['sharpe_excess'], bh_cagr=sb['cagr'],
                         bh_max_dd=sb['max_dd'], diff=st['sharpe_excess'] - sb['sharpe_excess'], diff_lo90=ci[0], diff_hi90=ci[1]))
    pd.DataFrame(rows).to_csv(OUT / 'corrected_market_c1c.csv', index=False, float_format='%.6g')

    # iteration 3: drawdown odds after EQUITY fear days within VIX terciles (window-specific terciles)
    rows = []
    for w, (a, b) in M.WINDOWS.items():
        df = m.loc[a:b, ['EQUITY_p10', 'dd10_63', 'vix']].dropna()
        df['vt'] = pd.qcut(df.vix, 3, labels=[1, 2, 3])
        tot_n, tot = 0, 0.0
        for t, g in df.groupby('vt', observed=True):
            h = g.EQUITY_p10 >= .9
            if h.sum():
                diff = (g.dd10_63[h].mean() - g.dd10_63.mean()) * 100
                rows.append(dict(window=w, vix_tercile=int(t), n_high=int(h.sum()), pct_high=g.dd10_63[h].mean() * 100,
                                 pct_all=g.dd10_63.mean() * 100, diff_pp=diff))
                tot += diff * h.sum()
                tot_n += h.sum()
        rows.append(dict(window=w, vix_tercile=0, n_high=tot_n, diff_pp=tot / tot_n))  # 0 = weighted over terciles
    pd.DataFrame(rows).to_csv(OUT / 'corrected_market_dd_vix.csv', index=False, float_format='%.6g')

    for f in ('primary', 'index_cells', 'opra', 'opra_episodes', 'c1c', 'dd_vix'):
        print(f, '\n', pd.read_csv(OUT / f'corrected_market_{f}.csv').to_string(), flush=True)


if __name__ == '__main__':
    main()
