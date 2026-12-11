"""Regime features at entry vs the outcome of a 45-DTE 16Δ SPX short put on real bid/ask (PLAN.md).

    # from the repo root, after harness.py wrote OUTDIR/dte21.json and OUTDIR/expiry.json
    DUCKDB_MEMORY_LIMIT=6GB .venv/bin/python research/spx_regime_signals/analyze.py OUTDIR

Reads the two Optlab payloads (our own fills) and, read-only through Optlab's lake connection, the SPX 30-day skew
(optlab.market_volatility, the Market-tab method), lake.market_regime_daily and the traded contracts' own quotes
(mark path for the max adverse move). Writes summary.csv and tests.csv here: aggregates only, never vendor rows.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'backtest'))
from optlab import data, market_volatility, quotes  # noqa: E402

TRAIN = ('2010-01-04', '2017-12-29')
HOLDOUT = ('2018-01-02', '2023-12-29')
FEATURES = ['skew_pct', 'ratio_pct', 'vix_term', 'backwardation', 'vix_pct']
EXITS = ['dte21', 'expiry']            # dte21 = primary (pre-registered), expiry = sensitivity
N_PLACEBO, SEED = 2000, 20261206


def trades(outdir: Path, name: str) -> pd.DataFrame:
    t = pd.DataFrame(json.loads((outdir / f'{name}.json').read_text())['trades'])
    t = t.assign(entry_date=pd.to_datetime(t.entry_date), exit_date=pd.to_datetime(t.exit_date),
                 pnl_pct=100 * t.pnl / (t.entry_premium * 100 * t.qty))
    return t[['entry_date', 'exit_date', 'contracts', 'qty', 'entry_premium', 'entry_S', 'pnl', 'pnl_pct',
              'exit_reason']].rename(columns={'contracts': 'contract'})


def features() -> pd.DataFrame:
    sk = market_volatility._spx_quotes_skew(data.q)      # trade_date, put25, call25, atm, skew, put_atm (uncached)
    return data.q("""
      WITH s AS (
        SELECT trade_date, skew, put_atm,
               list(skew) OVER w AS sl, list(put_atm) OVER w AS rl
        FROM sk WHERE skew IS NOT NULL
        WINDOW w AS (ORDER BY trade_date ROWS BETWEEN 251 PRECEDING AND CURRENT ROW)),
      sp AS (
        SELECT trade_date, skew, put_atm,
               CASE WHEN len(sl) >= 126 THEN len(list_filter(sl, lambda x: x <= skew)) / len(sl) END AS skew_pct,
               CASE WHEN len(rl) >= 126 THEN len(list_filter(rl, lambda x: x <= put_atm)) / len(rl) END AS ratio_pct
        FROM s),
      v AS (
        SELECT trade_date, vix, vix3m, vix / vix3m AS vix_term, list(vix) OVER w AS vl
        FROM lake.market_regime_daily WHERE trade_date BETWEEN DATE '2008-12-01' AND DATE '2023-12-31'
          AND vix IS NOT NULL AND vix3m IS NOT NULL
        WINDOW w AS (ORDER BY trade_date ROWS BETWEEN 251 PRECEDING AND CURRENT ROW))
      SELECT v.trade_date, sp.skew, sp.put_atm, sp.skew_pct, sp.ratio_pct, v.vix, v.vix_term,
             (v.vix_term >= 1)::INTEGER AS backwardation,
             len(list_filter(v.vl, lambda x: x <= v.vix)) / len(v.vl) AS vix_pct
      FROM v LEFT JOIN sp USING (trade_date) ORDER BY 1""", sk=sk).assign(
        trade_date=lambda d: pd.to_datetime(d.trade_date))


def path_stats(t: pd.DataFrame) -> pd.DataFrame:
    """Per trade: worst mark (mid floored at intrinsic, Optlab's mark) over (entry, exit] as % of the entry bid, and the
    lowest SPX (underlying_last) over the hold vs entry. From the traded contracts' own quote rows, aggregated here."""
    k = t[['contract', 'entry_date', 'exit_date', 'entry_premium']].drop_duplicates()
    where = (f"q.kind = 'P' AND q.quote_date BETWEEN DATE '{TRAIN[0]}' AND DATE '{HOLDOUT[1]}' "
             "AND q.strike IN (SELECT DISTINCT CAST(right(contract, 8) AS DOUBLE) / 1000 FROM k)")
    return data.q(f"""
      WITH {quotes.QuoteStore._base_sql(where)}
      SELECT k.contract, k.entry_date,
             100 * (max(c.close) - any_value(k.entry_premium)) / any_value(k.entry_premium) AS mae_pct,
             min(c.underlying_last) AS spx_min
      FROM k JOIN c ON c.contract = k.contract AND c.trade_date > k.entry_date AND c.trade_date <= k.exit_date
      GROUP BY ALL""", k=k).assign(entry_date=lambda d: pd.to_datetime(d.entry_date))


def window(t: pd.DataFrame, w) -> pd.DataFrame:
    lo, hi = pd.Timestamp(w[0]), pd.Timestamp(w[1])
    m = (t.entry_date >= lo) & (t.entry_date <= hi)
    if w == TRAIN:
        m &= t.exit_date <= hi              # purge: a TRAIN outcome must not resolve inside HOLDOUT
    return t[m & ~t.exit_reason.str.contains('end', case=False)]


def cuts(train: pd.DataFrame, f: str):
    if f == 'backwardation':
        return None
    return train[f].dropna().quantile([1 / 3, 2 / 3]).to_numpy()


def bucket(x: pd.Series, f: str, c) -> pd.Series:
    if f == 'backwardation':
        return x.map({0: 'contango', 1: 'backwardation'})
    b = np.where(x <= c[0], 'T1', np.where(x <= c[1], 'T2', 'T3'))
    return pd.Series(np.where(x.isna(), None, b), index=x.index)


def top_bottom(f):
    return ('backwardation', 'contango') if f == 'backwardation' else ('T3', 'T1')


def cluster_t(y: np.ndarray, d: np.ndarray, g: np.ndarray) -> float:
    """t of the slope in y = a + b d, CR1 standard errors clustered by g."""
    X = np.column_stack([np.ones_like(d), d])
    XtXi = np.linalg.inv(X.T @ X)
    b = XtXi @ X.T @ y
    u = y - X @ b
    meat = np.zeros((2, 2))
    for k in np.unique(g):
        s = X[g == k].T @ u[g == k]
        meat += np.outer(s, s)
    G, N = len(np.unique(g)), len(y)
    V = XtXi @ meat @ XtXi * G / (G - 1) * (N - 1) / (N - 2)
    return float(b[1] / np.sqrt(V[1, 1]))


def diff_stats(df: pd.DataFrame, f: str, c, rng) -> dict:
    top, bot = top_bottom(f)
    d = df.dropna(subset=[f]).copy()
    d['b'] = bucket(d[f], f, c)
    s = d[d.b.isin([top, bot])]
    D = s.loc[s.b == top, 'pnl_pct'].mean() - s.loc[s.b == bot, 'pnl_pct'].mean()
    y, ind = s.pnl_pct.to_numpy(float), (s.b == top).to_numpy(float)
    t_m = cluster_t(y, ind, s.entry_date.dt.to_period('M').astype(str).to_numpy())
    t_q = cluster_t(y, ind, s.entry_date.dt.to_period('Q').astype(str).to_numpy())
    # placebo: each entry gets a random other week's feature value (permutation within the window), same cut points
    x, pnl, P = d[f].to_numpy(), d.pnl_pct.to_numpy(float), []
    for _ in range(N_PLACEBO):
        bp = bucket(pd.Series(rng.permutation(x)), f, c).to_numpy()
        P.append(abs(pnl[bp == top].mean() - pnl[bp == bot].mean()))
    return dict(D=D, t_month=t_m, t_quarter=t_q, placebo_p95=float(np.quantile(P, 0.95)),
                placebo_p=float(np.mean(np.array(P) >= abs(D))), n_top=int((s.b == top).sum()),
                n_bottom=int((s.b == bot).sum()))


def describe(s: pd.DataFrame) -> dict:
    return dict(n=len(s), mean=s.pnl_pct.mean(), median=s.pnl_pct.median(), worst5=s.pnl_pct.quantile(0.05),
                win_rate=(s.pnl_pct > 0).mean(), mae_mean=s.mae_pct.mean(), mae_p95=s.mae_pct.quantile(0.95),
                spx_dd_mean=s.spx_dd.mean(), spx_dd_min=s.spx_dd.min())


def verdict(tr, ho) -> str:
    same = np.sign(tr['D']) == np.sign(ho['D'])
    if same and abs(ho['t_month']) >= 2 and abs(ho['D']) > ho['placebo_p95']:
        return 'validated' + ('' if abs(ho['t_month']) >= 2.58 else ' (fails Bonferroni 2.58)')
    return 'weak' if same and abs(ho['t_month']) >= 1 else 'noise'


def main():
    outdir = Path(sys.argv[1])
    fe = features()
    rows, tests, rng = [], [], np.random.default_rng(SEED)
    for ex in EXITS:
        t = trades(outdir, ex)
        t = t.merge(path_stats(t), on=['contract', 'entry_date'], how='left')
        t['mae_pct'] = t.mae_pct.fillna(-100.0).clip(lower=-100.0)   # no later quote (expired/settled next day)
        t['spx_dd'] = (t.spx_min.fillna(t.entry_S) / t.entry_S).clip(upper=1.0) - 1
        t = t.merge(fe, left_on='entry_date', right_on='trade_date', how='left')
        tr, ho = window(t, TRAIN), window(t, HOLDOUT)
        for wname, w in (('TRAIN', tr), ('HOLDOUT', ho)):
            rows.append(dict(exit=ex, window=wname, feature='all', bucket='all', lo=None, hi=None, **describe(w)))
        for f in FEATURES:
            c = cuts(tr, f)
            edges = {'T1': (None, c[0]), 'T2': (c[0], c[1]), 'T3': (c[1], None)} if c is not None else {}
            for wname, w in (('TRAIN', tr), ('HOLDOUT', ho)):
                d = w.dropna(subset=[f]).assign(b=lambda z: bucket(z[f], f, c))
                for b, s in d.groupby('b'):
                    lo, hi = edges.get(b, (None, None))
                    rows.append(dict(exit=ex, window=wname, feature=f, bucket=b, lo=lo, hi=hi, **describe(s)))
            a, b_ = diff_stats(tr, f, c, rng), diff_stats(ho, f, c, rng)
            tests.append(dict(exit=ex, feature=f, top_minus_bottom='-'.join(top_bottom(f)),
                              **{f'train_{k}': v for k, v in a.items()}, **{f'holdout_{k}': v for k, v in b_.items()},
                              verdict=verdict(a, b_)))
        print(f'{ex}: TRAIN {len(tr)} entries ({tr.skew_pct.isna().sum()} without skew_pct), '
              f'HOLDOUT {len(ho)} ({ho.skew_pct.isna().sum()} without skew_pct)')
    pd.DataFrame(rows).round(4).to_csv(HERE / 'summary.csv', index=False)
    tt = pd.DataFrame(tests).round(4)
    tt.to_csv(HERE / 'tests.csv', index=False)
    with pd.option_context('display.width', 250, 'display.max_columns', 30):
        print(tt[['exit', 'feature', 'train_D', 'train_t_month', 'holdout_D', 'holdout_t_month', 'holdout_t_quarter',
                  'holdout_placebo_p95', 'holdout_n_top', 'holdout_n_bottom', 'verdict']].to_string(index=False))


if __name__ == '__main__':
    main()
