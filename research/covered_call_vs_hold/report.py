"""Covered call vs buy-and-hold on dividend stocks: build the cycles, chain them per ticker, print every statistic.

    .venv/bin/python research/covered_call_vs_hold/report.py              # full report (~2-3 min)
    .venv/bin/python research/covered_call_vs_hold/report.py --headline   # primary cell only: per-cycle + rolling + verdict
    .venv/bin/python research/covered_call_vs_hold/report.py --as-of 2026-12-03

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py). build.sql creates TEMP tables only; the rolling
chain runs in pandas on ticker-level series. Plan (fixed before any outcome query): PLAN.md. Results: README.md.
"""
import argparse
import importlib.util
import math
import re
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect  # noqa: E402

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('premium_report', HERE.parent / 'premium_iv_filters' / 'report.py')
P = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(P)
q = P.q

LAST_ENTRY = date(2026, 10, 26)
NAMED = ['KO', 'JNJ', 'PG', 'XOM', 'MSFT', 'AAPL', 'JPM', 'O', 'T', 'VZ', 'SPY']
CELLS = [(0.30, 30), (0.15, 30), (0.30, 45), (0.15, 45)]
pd.set_option('display.width', 220)
pd.set_option('display.max_columns', 40)
pd.set_option('display.max_rows', 200)


# ---------------------------------------------------------------- per-cycle (SQL)

def cycle_sql(where, by, val='diff'):
    """Per group: n, mean/median CC, hold, diff (pp of spot), CC-won share, month-clustered t of mean diff."""
    return f"""
WITH x AS (SELECT {by}, ev_month, cc_ret, hold_ret, {val} AS v FROM cyc WHERE {where}),
m AS (SELECT {by}, avg(v) AS m, count(*) AS n FROM x GROUP BY ALL),
cm AS (SELECT {by}, ev_month, sum(v - m.m) AS s FROM x JOIN m USING ({by}) GROUP BY ALL),
sm AS (SELECT {by}, count(*) AS g, sum(s * s) AS ss FROM cm GROUP BY ALL)
SELECT {by}, m.n AS cycles, any_value(sm.g) AS months,
  round(100 * avg(x.cc_ret), 2) AS cc_mean_pct, round(100 * avg(x.hold_ret), 2) AS hold_mean_pct,
  round(100 * m.m, 2) AS diff_mean_pp, round(100 * median(x.v), 2) AS diff_med_pp,
  round(m.m / (sqrt(any_value(sm.g) / (any_value(sm.g) - 1) * any_value(sm.ss)) / m.n), 2) AS t_month,
  round(100 * avg((x.v > 0)::INT), 1) AS cc_won_pct,
  round(100 * median(x.cc_ret), 2) AS cc_med_pct, round(100 * median(x.hold_ret), 2) AS hold_med_pct
FROM x JOIN m USING ({by}) JOIN sm USING ({by}) GROUP BY {by}, m.n, m.m ORDER BY ALL"""


PRIMARY = 'target = 0.30 AND tdte = 30'


def per_cycle(db, full):
    q(db, 'Per-cycle, primary cell (0.30 delta, ~30 DTE): HOLDOUT = other, TRAIN = sp500; diff = CC - hold, pp of spot',
      cycle_sql(PRIMARY, 'universe'))
    q(db, 'Per-cycle, primary cell, by universe and security type', cycle_sql(PRIMARY, 'universe, sectype'))
    q(db, 'Per-cycle, primary cell: what the stock did over the cycle (stocks only)',
      cycle_sql(f"{PRIMARY} AND sectype = 'stock'", 'universe, stock_move'))
    q(db, 'Per-cycle, primary cell: market regime (SPY total return over the same dates), stocks only',
      cycle_sql(f"{PRIMARY} AND sectype = 'stock'", 'universe, spy_regime'))
    q(db, 'Per-cycle, primary cell: share of cycles called away (S_T > K), premium % of spot, stocks only', f"""
    SELECT universe, count(*) cycles, round(100 * avg(assigned::INT), 1) AS assigned_pct,
      round(100 * avg(prem_net / s0), 2) AS prem_net_pct_spot, round(100 * avg(greatest(st - strike, 0) / s0), 2) AS give_up_pct_spot,
      round(100 * avg(greatest(st - strike, 0) / s0) FILTER (WHERE assigned), 2) AS give_up_when_assigned_pct,
      round(100 * avg(divs_in_life / s0), 2) AS divs_pct_spot, round(avg(dte), 1) AS avg_dte, round(avg(delta), 3) AS avg_delta
    FROM cyc WHERE {PRIMARY} AND sectype = 'stock' GROUP BY ALL ORDER BY ALL""")
    if not full:
        return
    q(db, 'Per-cycle, all four cells by universe (verdict on the primary only)', cycle_sql('true', 'universe, target, tdte'))
    q(db, 'Per-cycle, all four cells, stocks only', cycle_sql("sectype = 'stock'", 'universe, target, tdte'))
    q(db, 'Sensitivity (a): no haircut (bar close - $0.0065/share), primary cell',
      cycle_sql(PRIMARY, 'universe, sectype', 'diff_mid'))
    q(db, 'Sensitivity (b): early assignment on the last cum-dividend session when the exdiv at-risk condition holds',
      cycle_sql(PRIMARY, 'universe, sectype', 'diff_early'))
    q(db, 'Early-assignment flags (primary cell)', f"""
    SELECT universe, count(*) cycles, count(*) FILTER (WHERE early_risk) AS early_flagged,
      round(100 * avg(early_risk::INT), 2) AS early_pct FROM cyc WHERE {PRIMARY} GROUP BY ALL ORDER BY ALL""")
    q(db, 'Per-cycle, SPY only (all cells)', cycle_sql("ticker = 'SPY'", 'target, tdte'))
    q(db, 'Per-cycle, SPY only, primary cell, by SPY move', cycle_sql(f"ticker = 'SPY' AND {PRIMARY}", 'stock_move'))
    q(db, 'Per-cycle, primary cell, all security types by market regime', cycle_sql(PRIMARY, 'universe, spy_regime'))


def sample(db):
    q(db, 'Sample: picks, dropped (split in life, no close at expiry), kept cycles', """
    SELECT universe, target, tdte, count(*) AS picks, count(*) FILTER (WHERE split_in_life) AS split_dropped,
      count(*) FILTER (WHERE NOT split_in_life AND (s0 IS NULL OR st IS NULL)) AS no_close_dropped,
      count(DISTINCT ticker) AS tickers FROM trades GROUP BY ALL ORDER BY ALL""")
    q(db, 'Kept cycles by universe and security type (primary cell)', f"""
    SELECT universe, sectype, count(*) AS cycles, count(DISTINCT ticker) AS tickers FROM cyc WHERE {PRIMARY}
    GROUP BY ALL ORDER BY ALL""")
    q(db, 'Check: entry spot in option_greeks_daily vs prices_adjusted close (should match)', """
    SELECT count(*) AS n, round(100 * avg((abs(spot - s0) / s0 > 0.005)::INT), 2) AS pct_off_over_half_pct
    FROM cyc""")


# ---------------------------------------------------------------- rolling chain (pandas)

def load_rolling_inputs(db):
    tr = db.execute("""
        SELECT target, tdte, ticker, d, exp_sess, strike, prem_net, prem_mid, s0, st, split_in_life, is_sp500
        FROM trades""").df()
    px = db.execute('SELECT ticker, trade_date, idx, idx_raw FROM tri ORDER BY ticker, trade_date').df()
    weeks = [r[0] for r in db.execute('SELECT d FROM weeks ORDER BY d').fetchall()]
    rf = db.execute("""SELECT trade_date, r_1m FROM lake.rates_daily
                       WHERE trade_date BETWEEN DATE '2024-01-15' AND DATE '2026-12-31' ORDER BY 1""").df()
    sm = db.execute("""SELECT symbol AS ticker, any_value(quote_type) AS quote_type FROM lake.security_master
                       WHERE symbol IN (SELECT DISTINCT ticker FROM trades) GROUP BY 1""").df()
    for df, cols in ((tr, ['d', 'exp_sess']), (px, ['trade_date']), (rf, ['trade_date'])):
        for c in cols:
            df[c] = pd.to_datetime(df[c]).dt.date
    weeks = [w if isinstance(w, date) else pd.Timestamp(w).date() for w in weeks]
    sectype = {r.ticker: ('stock' if r.quote_type == 'EQUITY' else 'etf' if r.quote_type == 'ETF' else 'other')
               for r in sm.itertuples()}
    rfs = pd.Series(rf.r_1m.values, index=pd.to_datetime(rf.trade_date)).sort_index()
    return tr, px, weeks, rfs, sectype


def chain(tk_picks, s_idx, weeks, prem_col):
    """Periods (start, end, kind, hold_r, cc_r, assigned) for one ticker; s_idx: Series date -> TR index."""
    dates = s_idx.index
    first, last = dates[0], dates[-1]
    picks = {r.d: r for r in tk_picks.itertuples()}
    usable = sorted(d for d, r in picks.items() if not r.split_in_life and not pd.isna(r.st) and not pd.isna(r.s0))
    if not usable:
        return []

    def idx(d):
        return s_idx.loc[d] if d in s_idx.index else s_idx.asof(d)

    i = weeks.index(usable[0])
    out = []
    while i < len(weeks):
        e = weeks[i]
        if e > last or e < first:
            break
        p = picks.get(e) if e <= LAST_ENTRY else None
        if p is not None and (pd.isna(p.st) or pd.isna(p.s0)):
            break  # no close at expiry (delisted in life): end the chain here
        if p is not None:
            end = p.exp_sess
            if end > last:
                break
            h = idx(end) / idx(e) - 1
            if p.split_in_life:
                out.append((e, end, 'split', h, h, False, p.is_sp500))
            else:
                c = h + (getattr(p, prem_col) - max(p.st - p.strike, 0.0)) / p.s0
                out.append((e, end, 'call', h, c, bool(p.st > p.strike), p.is_sp500))
            j = next((k for k in range(i + 1, len(weeks)) if weeks[k] > end), None)
            if j is None or weeks[j] > last:
                break
            if weeks[j] > end:
                g = idx(weeks[j]) / idx(end) - 1
                out.append((end, weeks[j], 'gap', g, g, False, None))
            i = j
        else:
            if i + 1 >= len(weeks) or weeks[i + 1] > last:
                break
            g = idx(weeks[i + 1]) / idx(e) - 1
            out.append((e, weeks[i + 1], 'stock', g, g, False, None))
            i += 1
    while out and out[-1][2] != 'call':
        out.pop()
    return out


def metrics(periods, rfs):
    df = pd.DataFrame(periods, columns=['start', 'end', 'kind', 'hold', 'cc', 'assigned', 'sp500'])
    days = np.array([(e - s).days for s, e in zip(df.start, df.end)], dtype=float)
    span = (df.end.iloc[-1] - df.start.iloc[0]).days
    yrs = span / 365.25
    rf = np.array([rfs.asof(pd.Timestamp(s)) for s in df.start]) * days / 365.0
    n_per_yr = len(df) / yrs
    res = {'start': df.start.iloc[0], 'end': df.end.iloc[-1], 'years': yrs, 'periods': len(df),
           'calls': int((df.kind == 'call').sum()),
           'call_cover': days[(df.kind == 'call').values].sum() / max(span, 1),
           'assigned_pct': 100 * df.assigned[df.kind == 'call'].mean() if (df.kind == 'call').any() else np.nan,
           'sp500_share': df.sp500[df.kind == 'call'].astype(float).mean() if (df.kind == 'call').any() else np.nan}
    for leg in ('cc', 'hold'):
        r = df[leg].values
        eq = np.cumprod(1 + r)
        tot = eq[-1] - 1
        vol = np.std(r, ddof=1) * math.sqrt(n_per_yr) if len(r) > 2 else np.nan
        ex = r - rf
        res[f'{leg}_tr'] = tot
        res[f'{leg}_cagr'] = (1 + tot) ** (1 / yrs) - 1 if tot > -1 else -1.0
        res[f'{leg}_vol'] = vol
        res[f'{leg}_sharpe'] = ex.mean() * n_per_yr / vol if vol and vol > 0 else np.nan
        peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))
        res[f'{leg}_mdd'] = (np.concatenate([[1.0], eq]) / peak - 1).min()
    return res


def rolling(inputs, target, tdte, prem_col='prem_net', idx_col='idx'):
    tr, px, weeks, rfs, sectype = inputs
    cell = tr[(tr.target.round(2) == target) & (tr.tdte == tdte)]
    rows = []
    for tk, g in cell.groupby('ticker'):
        s = px[px.ticker == tk]
        if s.empty:
            continue
        s_idx = pd.Series(s[idx_col].values, index=s.trade_date.values).dropna()
        if s_idx.empty:
            continue
        per = chain(g, s_idx, weeks, prem_col)
        if not per:
            continue
        m = metrics(per, rfs)
        m['ticker'] = tk
        m['sectype'] = sectype.get(tk, 'other')
        rows.append(m)
    df = pd.DataFrame(rows)
    df['universe'] = np.where(df.sp500_share >= 0.5, 'TRAIN sp500', np.where(df.sp500_share == 0, 'HOLDOUT other', 'mixed'))
    df['incl'] = (df.years >= 1.0) & (df.call_cover >= 0.5)
    df['gap_pp'] = 100 * (df.cc_cagr - df.hold_cagr)
    df['dsharpe'] = df.cc_sharpe - df.hold_sharpe
    return df


def summarize(df, by):
    d = df[df.incl & (df.universe != 'mixed')]
    g = d.groupby(by)
    out = pd.DataFrame({
        'tickers': g.size(),
        'cc_beat_tr_pct': g.apply(lambda x: 100 * (x.cc_tr > x.hold_tr).mean()),
        'gap_med_pp': g.gap_pp.median(), 'gap_mean_pp': g.gap_pp.mean(),
        'cc_cagr_mean': 100 * g.cc_cagr.mean(), 'hold_cagr_mean': 100 * g.hold_cagr.mean(),
        'cc_cagr_med': 100 * g.cc_cagr.median(), 'hold_cagr_med': 100 * g.hold_cagr.median(),
        'cc_beat_sharpe_pct': g.apply(lambda x: 100 * (x.cc_sharpe > x.hold_sharpe).mean()),
        'dsharpe_med': g.dsharpe.median(),
        'cc_sharpe_med': g.cc_sharpe.median(), 'hold_sharpe_med': g.hold_sharpe.median(),
        'cc_vol_med': 100 * g.cc_vol.median(), 'hold_vol_med': 100 * g.hold_vol.median(),
        'cc_mdd_med': 100 * g.cc_mdd.median(), 'hold_mdd_med': 100 * g.hold_mdd.median(),
        'years_med': g.years.median(), 'cover_med': 100 * g.call_cover.median(), 'assigned_med': g.assigned_pct.median(),
    })
    return out.round(2)


def by_tercile(df):
    d = df[df.incl & (df.universe != 'mixed')].copy()
    d['hold_tercile'] = d.groupby(['universe', 'sectype']).hold_cagr.transform(
        lambda s: pd.qcut(s.rank(method='first'), 3, labels=['1 low', '2 mid', '3 high']))
    g = d.groupby(['universe', 'sectype', 'hold_tercile'], observed=True)
    return pd.DataFrame({
        'tickers': g.size(), 'hold_cagr_med': 100 * g.hold_cagr.median(), 'cc_cagr_med': 100 * g.cc_cagr.median(),
        'gap_med_pp': g.gap_pp.median(), 'cc_beat_tr_pct': g.apply(lambda x: 100 * (x.cc_tr > x.hold_tr).mean()),
        'cc_beat_sharpe_pct': g.apply(lambda x: 100 * (x.cc_sharpe > x.hold_sharpe).mean()),
        'dsharpe_med': g.dsharpe.median()}).round(2)


def named(df):
    d = df[df.ticker.isin(NAMED)].set_index('ticker').reindex(NAMED)
    out = pd.DataFrame({
        'universe': d.universe, 'years': d.years, 'calls': d.calls, 'assigned_pct': d.assigned_pct,
        'cc_tr_pct': 100 * d.cc_tr, 'hold_tr_pct': 100 * d.hold_tr, 'gap_pp_yr': d.gap_pp,
        'cc_vol': 100 * d.cc_vol, 'hold_vol': 100 * d.hold_vol, 'cc_sharpe': d.cc_sharpe, 'hold_sharpe': d.hold_sharpe,
        'cc_mdd': 100 * d.cc_mdd, 'hold_mdd': 100 * d.hold_mdd, 'cover_pct': 100 * d.call_cover})
    return out.round(2)


def verdict(df):
    s = summarize(df, ['universe', 'sectype'])

    def bucket(u):
        if (u, 'stock') not in s.index:
            return ('n/a', 'n/a', None)
        r = s.loc[(u, 'stock')]
        gap, beat, bs, ds = r.gap_med_pp, r.cc_beat_tr_pct, r.cc_beat_sharpe_pct, r.dsharpe_med
        if gap < -1 and beat < 40:
            t = 'CC trailed hold'
        elif gap > 1 and beat > 60:
            t = 'CC beat hold'
        elif abs(gap) <= 1:
            t = 'CC matched'
        else:
            t = 'mixed'
        ra = 'better' if bs > 60 and ds > 0.10 else 'worse' if bs < 40 and ds < -0.10 else 'similar'
        return t, ra, r

    ho, tr_ = bucket('HOLDOUT other'), bucket('TRAIN sp500')
    print(f"\nHOLDOUT stocks: {ho[0]} (median gap {ho[2].gap_med_pp:+.2f} pp/yr, CC beat {ho[2].cc_beat_tr_pct:.1f}%); "
          f"risk-adjusted {ho[1]} (CC beat sharpe_excess {ho[2].cc_beat_sharpe_pct:.1f}%, median d {ho[2].dsharpe_med:+.2f})")
    print(f"TRAIN stocks:   {tr_[0]} (median gap {tr_[2].gap_med_pp:+.2f} pp/yr, CC beat {tr_[2].cc_beat_tr_pct:.1f}%); "
          f"risk-adjusted {tr_[1]} (CC beat sharpe_excess {tr_[2].cc_beat_sharpe_pct:.1f}%, median d {tr_[2].dsharpe_med:+.2f})")
    v = ho[0] if ho[0] == tr_[0] else f'{ho[0]} on HOLDOUT, {tr_[0]} on TRAIN (they disagree: weaker statement)'
    va = ho[1] if ho[1] == tr_[1] else f'{ho[1]} on HOLDOUT, {tr_[1]} on TRAIN'
    build = ho[2].cc_beat_tr_pct < 50 or abs(ho[2].gap_med_pp) >= 1
    print(f'VERDICT total return: {v}. Risk-adjusted: {va}. Build the "vs just holding" line: {"yes" if build else "optional"}',
          flush=True)


def show_df(title, df):
    print(f'\n### {title}', flush=True)
    print(df.to_string(), flush=True)


def rolling_report(db, full):
    inputs = load_rolling_inputs(db)
    prim = rolling(inputs, 0.30, 30)
    d = prim
    show_df('Rolling chain coverage, primary cell (included = span >= 1 yr and calls cover >= 50% of it)',
            d.groupby(['universe', 'sectype']).agg(tickers=('ticker', 'size'), included=('incl', 'sum'),
                                                   years_med=('years', 'median'), cover_med=('call_cover', 'median')).round(2))
    show_df('ROLLING per ticker, primary cell (0.30 delta, ~30 DTE): CC vs hold, by universe and type '
            '(CAGR, vol, MDD in %; gap = CC CAGR - hold CAGR, pp/yr)', summarize(d, ['universe', 'sectype']))
    show_df('ROLLING, primary cell, all types pooled per universe', summarize(d, ['universe']))
    verdict(d)
    show_df('ROLLING, primary cell: gap by tercile of the stock\'s own hold CAGR', by_tercile(d))
    show_df('Named tickers, primary cell (rolling, % unless noted; gap pp/yr)', named(d))
    if not full:
        return
    for t, dte in CELLS[1:]:
        show_df(f'ROLLING, cell {t} delta / {dte} DTE, by universe and type', summarize(rolling(inputs, t, dte),
                                                                                         ['universe', 'sectype']))
        show_df(f'Named tickers, cell {t} delta / {dte} DTE', named(rolling(inputs, t, dte))[
            ['cc_tr_pct', 'hold_tr_pct', 'gap_pp_yr', 'cc_sharpe', 'hold_sharpe']])
    show_df('Sensitivity (a): no haircut, primary cell', summarize(rolling(inputs, 0.30, 30, prem_col='prem_mid'),
                                                                   ['universe', 'sectype']))
    show_df('Sensitivity (c): raw close_tr total return instead of return_tr_clean, primary cell',
            summarize(rolling(inputs, 0.30, 30, idx_col='idx_raw'), ['universe', 'sectype']))
    inc = d[d.incl & (d.universe != 'mixed')]
    show_df('Distribution of the CAGR gap (pp/yr) per universe x type, primary cell',
            inc.groupby(['universe', 'sectype']).gap_pp.describe(percentiles=[.1, .25, .5, .75, .9]).round(2))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--as-of', default='2026-12-03', help='last session used for expiries (default: the published run)')
    ap.add_argument('--headline', action='store_true', help='primary cell only')
    ap.add_argument('--memory', default='4GB', help='DuckDB memory_limit (default 4GB)')
    a = ap.parse_args()
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', a.as_of):
        sys.exit('--as-of must be YYYY-MM-DD')
    db = connect(a.memory)
    try:
        P.snapshot(db)
        P.run_sql_file(db, HERE / 'build.sql', a.as_of)
        if not a.headline:
            sample(db)
        per_cycle(db, not a.headline)
        rolling_report(db, not a.headline)
    finally:
        db.close()


if __name__ == '__main__':
    main()
