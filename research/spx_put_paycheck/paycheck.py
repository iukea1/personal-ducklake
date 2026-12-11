"""SPX put paycheck (PLAN.md): a fixed $10k monthly withdrawal from each put book and from the controls.

Reads the Optlab run payloads written by harness.py (RUNDIR/<name>.json: daily equity and benchmark), the 1M T-bill
and the 7-10y par yields from the lake (read-only, research/_lake.py), and round 1's engine-B monthly results for the
labelled 2007-2009 model stress. Writes into the study folder:

  returns_daily.csv   the daily % return streams used (date, segment, one column per book / control)
  historical.csv      the one real path 2010-01 .. latest: every account size, withdrawals paid, end, lows, drawdown
  paycheck.csv        10,000 bootstrapped paths per series x account size x horizon x variant: the pass-bar inputs
  runs.csv            one row per Optlab run: sharpe_excess, options_pnl, drawdown, worst month, snapshot
  smallest.csv        the smallest account that passes the bars, per series, horizon and variant
  model_stress.csv    2007-2009 on round 1's model (engine B, monthly), labelled model-only

    .venv/bin/python research/spx_put_paycheck/paycheck.py RUNDIR     # ~5 min; needs the 25 harness runs

Daily returns: equity.pct_change() of each run. Sessions inside the quote gaps (2014, 2021-01..06) and the first
session after each gap are dropped (their returns are stale marks plus the gap's accumulated move); January 2024 has
no option data, so the 2010-2023 quote era and the 2024-02.. bar era are separate segments. Bootstrap: stationary
block bootstrap of daily returns, mean block 63 sessions, blocks never cross a segment end; the same index paths for
every series (common random numbers), seed fixed. A path withdraws on every 21st session (session 0 first).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))

SEED, REPS, BLOCK, SESS_M, SESS_Y = 20261207, 10_000, 63, 21, 252
HORIZONS = {5: 5 * SESS_Y, 10: 10 * SESS_Y}
ACCOUNTS = [1_000_000, 1_500_000, 2_000_000, 2_500_000, 3_000_000]
W = 10_000.0
GAPS = [('2014-01-01', '2014-12-31'), ('2021-01-01', '2021-06-30')]
CONFIGS = ['base16', 'notp16', 'rollstop16', 'base8', 'base25']
MARGINS = ['grid', 'shock']
TAX_1256, TAX_LTCG, TAX_ORD = 0.6 * 0.20 + 0.4 * 0.37, 0.20, 0.37   # assumed federal rates, no state
PASS_OK, PASS_DD = 0.80, 0.10


def load_run(rundir: Path, name: str) -> pd.DataFrame | None:
    p = rundir / f'{name}.json'
    if not p.exists():
        return None
    s = json.loads(p.read_text())['series']
    return pd.DataFrame({'date': pd.to_datetime(s['date']), 'equity': s['equity'], 'bench': s['benchmark']})


def gap_mask(dates: pd.Series) -> np.ndarray:
    """True for sessions to drop: inside a quote gap, or the first session after one."""
    drop = np.zeros(len(dates), bool)
    for a, b in GAPS:
        inside = (dates >= a) & (dates <= b)
        drop |= inside.to_numpy()
        after = np.flatnonzero((dates > b).to_numpy())
        if inside.any() and len(after):
            drop[after[0]] = True
    return drop


def era_returns(df: pd.DataFrame, era: str) -> pd.DataFrame:
    r = pd.DataFrame({'date': df.date, 'book': df.equity.pct_change(), 'spx': df.bench.pct_change()}).iloc[1:]
    r = r[~gap_mask(r.date)].reset_index(drop=True)
    r['era'] = era
    return r


def lake_rates(dates: pd.Series) -> pd.DataFrame:
    from research._lake import connect
    db = connect('1GB')
    q = db.execute("""SELECT trade_date, r_1m, (r_7y + r_10y) / 2 AS y8 FROM lake.rates_daily
                      WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date""",
                   [dates.min().date(), dates.max().date()]).fetchall()
    db.close()
    rt = pd.DataFrame(q, columns=['date', 'r_1m', 'y8'])
    rt['date'] = pd.to_datetime(rt.date)
    rt = rt.set_index('date').reindex(pd.DatetimeIndex(dates)).ffill()
    tbill = (rt.r_1m.shift(1).bfill() / SESS_Y).to_numpy()
    y0, y1 = rt.y8.shift(1).bfill().to_numpy(), rt.y8.to_numpy()
    dur = np.where(y0 > 1e-6, (1 - (1 + y0 / 2) ** (-17)) / y0, 8.5)   # par bond, ~8.5 years, semiannual
    bond = y0 / SESS_Y - dur * (y1 - y0)
    return pd.DataFrame({'tbill': tbill, 'bond': bond})


def build(rundir: Path) -> pd.DataFrame:
    cols, dates = {}, None
    for c in CONFIGS:
        for m in MARGINS:
            parts = []
            for era, prefix in (('quotes', 'Q'), ('bars', 'B')):
                df = load_run(rundir, f'{prefix}_{c}_{m}')
                if df is not None:
                    parts.append(era_returns(df, era))
            if not parts:
                continue
            r = pd.concat(parts, ignore_index=True)
            cols[f'{c}_{m}'] = r.book.to_numpy()
            if dates is None:
                dates, eras, spx = r.date, r.era, r.spx.to_numpy()
            elif len(r) != len(dates) or (r.date.to_numpy() != dates.to_numpy()).any():
                raise SystemExit(f'{c}_{m}: dates differ from the first book')
    out = pd.DataFrame({'date': dates, 'era': eras, 'spx': spx, **cols})
    rt = lake_rates(out.date)
    out['tbill'] = rt.tbill
    out['s6040'] = 0.6 * out.spx + 0.4 * rt.bond
    seg = np.r_[0, np.cumsum((out.era.to_numpy()[1:] != out.era.to_numpy()[:-1])
                             | (out.date.diff().dt.days.to_numpy()[1:] > 7))]
    out.insert(2, 'segment', seg)
    return out


def boot_paths(seg: np.ndarray, n: int, rng: np.random.Generator) -> np.ndarray:
    idx = np.arange(len(seg))
    seg_end = pd.Series(idx).groupby(seg).transform('max').to_numpy()
    paths = np.empty((REPS, n), dtype=np.int32)
    for k in range(REPS):
        i, row = 0, paths[k]
        while i < n:
            s = rng.integers(len(seg))
            L = min(rng.geometric(1 / BLOCK), n - i, seg_end[s] - s + 1)
            row[i:i + L] = idx[s:s + L]
            i += L
    return paths


def simulate(R: np.ndarray, A: float, kind: str, variant: str) -> dict:
    """R: (paths, sessions) daily returns. kind: book | spx | tbill | s6040 (for the tax treatment)."""
    P, T = R.shape
    E = np.full(P, float(A))
    paid = np.ones(P, bool)
    peak, dd, low = E.copy(), np.zeros(P), E.copy()
    y_start, y_out = E.copy(), np.zeros(P)
    for t in range(T):
        if t % SESS_M == 0:
            need = W * (1.03 ** (t // SESS_Y) if variant == 'esc3' else 1.0)
            if variant == 'aftertax' and kind == 'spx':
                need = need / (1 - 0.5 * TAX_LTCG)      # half of each sale is gain at the LTCG rate
            paid &= E >= need
            E = np.maximum(E - need, 0.0)
            y_out += need
        E = E * (1 + R[:, t])
        if variant == 'aftertax' and t % SESS_Y == SESS_Y - 1 and kind in ('book', 'tbill', 's6040'):
            gain = E - y_start + y_out
            rate = TAX_1256 if kind == 'book' else TAX_ORD
            E = np.maximum(E - rate * np.maximum(gain, 0), 0.0)
            y_start, y_out = E.copy(), np.zeros(P)
        peak = np.maximum(peak, E)
        dd = np.maximum(dd, 1 - np.divide(E, peak, out=np.zeros(P), where=peak > 0))
        low = np.minimum(low, E)
    ok = paid & (E >= 0.75 * A)
    return {'p_ok': ok.mean(), 'p_paid_all': paid.mean(), 'p_end75': (E >= 0.75 * A).mean(),
            'p_dd40': (dd >= 0.40).mean(), 'p_below50': (low < 0.5 * A).mean(),
            'median_end': float(np.median(E)), 'p05_end': float(np.quantile(E, 0.05)),
            'passes': bool(ok.mean() >= PASS_OK and (dd >= 0.40).mean() <= PASS_DD)}


def historical(ret: pd.DataFrame, series: list[str]) -> pd.DataFrame:
    rows = []
    month = ret.date.dt.to_period('M')
    first = np.r_[True, (month.to_numpy()[1:] != month.to_numpy()[:-1])]
    for s in series:
        r = ret[s].to_numpy()
        for A in ACCOUNTS:
            E, peak, dd, low, paid, n_w = float(A), float(A), 0.0, float(A), True, 0
            for t in range(len(r)):
                if first[t]:
                    paid &= E >= W
                    E = max(E - W, 0.0)
                    n_w += 1
                E *= 1 + r[t]
                peak, low = max(peak, E), min(low, E)
                dd = max(dd, 1 - E / peak if peak > 0 else 1)
            rows.append({'series': s, 'account': A, 'start': ret.date.iloc[0].date(), 'end': ret.date.iloc[-1].date(),
                         'withdrawals': n_w, 'paid_all': paid, 'end_equity': round(E), 'low_equity': round(low),
                         'max_dd': round(dd, 4), 'ok_bar': paid and E >= 0.75 * A})
        mret = (1 + ret[s]).groupby(month).prod() - 1
        yret = (1 + ret[s]).groupby(ret.date.dt.year).prod() - 1
        for row in rows[-len(ACCOUNTS):]:
            row.update({'worst_month': str(mret.idxmin()), 'worst_month_ret': round(mret.min(), 4),
                        'worst_year': int(yret.idxmin()), 'worst_year_ret': round(yret.min(), 4)})
    return pd.DataFrame(rows)


def model_stress() -> pd.DataFrame:
    """Round 1 engine B (model prices), 2007-01..2009-12, monthly economic P&L on its $1M book as a % return."""
    import duckdb
    m = duckdb.sql(f"""SELECT delta, month, mtm FROM '{REPO}/research/spx_put_income/monthly.csv'
                       WHERE engine = 'B' AND schedule = 'S1' AND pm_move = 0.15 AND "window" = 'TRAIN'
                         AND delta IN (8, 16, 25) AND month BETWEEN '2007-01' AND '2009-12' ORDER BY delta, month""").df()
    rows = []
    for d, g in m.groupby('delta'):
        r = (g.mtm / 1e6).to_numpy()
        for A in ACCOUNTS:
            E, peak, dd, low, paid = float(A), float(A), 0.0, float(A), True
            for x in r:
                paid &= E >= W
                E = max(E - W, 0.0) * (1 + x)
                peak, low = max(peak, E), min(low, E)
                dd = max(dd, 1 - E / peak if peak > 0 else 1)
            rows.append({'model': 'round 1 engine B (model prices), monthly', 'config': f'base{d}', 'account': A,
                         'months': len(r), 'paid_all': paid, 'end_equity': round(E), 'low_equity': round(low),
                         'max_dd_monthly': round(dd, 4), 'worst_month': g.month.iloc[int(np.argmin(r))],
                         'worst_month_ret': round(r.min(), 4)})
    return pd.DataFrame(rows)


def runs_table(rundir: Path) -> pd.DataFrame:
    rows = []
    for p in sorted(rundir.glob('[QB]_*.json')):
        if p.name.endswith('.cfg.json'):
            continue
        d = json.loads(p.read_text())
        st, se = d['stats'], d['series']
        name = p.stem
        era, config, margin, *rest = name.split('_')
        eq = pd.Series(se['equity'], index=pd.to_datetime(se['date']))
        mret = eq.resample('ME').last().pct_change().dropna()
        rows.append({'run': name, 'era': 'quotes 2010-2023' if era == 'Q' else 'SPY x10 bars 2024-',
                     'config': config, 'margin': margin, 'slippage': d['config']['slippage_pct'],
                     'max_volume_pct': d['config'].get('max_volume_pct'),
                     'start': se['date'][0], 'end': se['date'][-1], 'final_equity': round(st['final_equity']),
                     'cagr': st['cagr'], 'max_drawdown': st['max_drawdown'], 'sharpe_excess': st.get('sharpe_excess'),
                     'options_pnl': st.get('options_pnl'), 'trades': st['trades'], 'margin_calls': st.get('margin_calls'),
                     'worst_trade': st.get('worst_trade'), 'worst_month': str(mret.idxmin().date())[:7],
                     'worst_month_ret': round(mret.min(), 4), 'spread_paid': st.get('quote_spread_cost'),
                     'am_settlements': st.get('am_settlements'), 'bench_cagr': st.get('bench_cagr'),
                     'bench_max_drawdown': st.get('bench_max_drawdown'), 'lake_snapshot': d.get('lake_snapshot')})
    return pd.DataFrame(rows)


def main() -> None:
    rundir = Path(sys.argv[1])
    runs_table(rundir).to_csv(HERE / 'runs.csv', index=False)
    ret = build(rundir)
    ret.round(8).to_csv(HERE / 'returns_daily.csv', index=False)
    books = [c for c in ret.columns if c.split('_')[0] in CONFIGS]
    controls = ['spx', 'tbill', 's6040']
    historical(ret, books + controls).to_csv(HERE / 'historical.csv', index=False)
    seg = ret.segment.to_numpy()
    rows = []
    for h, n in HORIZONS.items():
        paths = boot_paths(seg, n, np.random.default_rng(SEED + h))
        for s in books + controls:
            R = ret[s].to_numpy()[paths]
            kind = 'book' if s in books else s
            for variant in ('fixed', 'esc3', 'aftertax'):
                for A in ACCOUNTS:
                    rows.append({'series': s, 'horizon_years': h, 'variant': variant, 'account': A,
                                 **simulate(R, A, kind, variant)})
            print(h, s, flush=True)
    pc = pd.DataFrame(rows)
    pc.round(4).to_csv(HERE / 'paycheck.csv', index=False)
    sm = (pc[pc.passes].groupby(['series', 'horizon_years', 'variant']).account.min()
          .reindex(pd.MultiIndex.from_product([books + controls, list(HORIZONS), ['fixed', 'esc3', 'aftertax']],
                                              names=['series', 'horizon_years', 'variant'])).reset_index())
    sm = sm.rename(columns={'account': 'smallest_passing_account'})
    sm.to_csv(HERE / 'smallest.csv', index=False)
    model_stress().to_csv(HERE / 'model_stress.csv', index=False)
    print(sm[sm.variant == 'fixed'].to_string(index=False))


if __name__ == '__main__':
    main()
