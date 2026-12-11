"""Famous portfolios vs the S&P 500 (PLAN.md here): per-run metrics, stress windows, capture, turnover, the paired
bootstrap of the Sharpe difference vs SPY and the pre-registered labels.

    .venv/bin/python research/famous_portfolios/report.py RUNDIR      # ~2 min; reads the harness payloads + the T-bill

Writes into the study folder (small CSVs):
  results.csv     one row per Optlab run: sharpe_excess (Optlab, net of the run's mean 1M T-bill), CAGR, final equity,
                  volatility, max DD, worst calendar year, the four stress windows, up/down capture vs SPY, turnover
                  per year, rebalances, lake snapshot
  bootstrap.csv   per preset (common window; momentum also on its own window): the Sharpe difference vs SPY over the
                  same sessions (daily T-bill), its 5-95% and family-wise (1 - 0.10/24) intervals, the label, whether
                  it survives, and the descriptive flags (CAGR, max DD, stress losses vs SPY)
  yearly.csv      calendar-year returns per run (2017 from the first close; 2026 to the latest session)
  screens.csv     stock screens: names held after each yearly reconstitution
Runs are named R<nn>_<key>[_w18] (configs/spec.json). Bootstrap: research/spx_put_paycheck/paycheck.py boot_paths
(stationary blocks, mean 63 sessions, 10,000 resamples, its SEED), the same index paths for the preset and SPY.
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
sys.path.insert(0, str(REPO / 'research/spx_put_paycheck'))
import paycheck as P  # noqa: E402  (stationary block bootstrap, T-bill loader, SEED, REPS, BLOCK)

STRESS = {'q4_2018': ('2018-10-01', '2018-12-31'), 'covid_2020': ('2020-02-19', '2020-03-23'),
          'cal_2022': ('2021-12-31', '2022-12-30'), 'tariff_2025': ('2025-02-19', '2025-04-08')}
N_FAMILY = 24
LO, HI = 5.0, 95.0
FLO, FHI = 100 * 0.10 / N_FAMILY / 2, 100 * (1 - 0.10 / N_FAMILY / 2)


def load(rundir: Path) -> dict:
    return {p.stem: json.loads(p.read_text()) for p in sorted(rundir.glob('R*.json')) if not p.name.endswith('.cfg.json')}


def key(name: str) -> str:
    return name.split('_', 1)[1]


def equity(d: dict) -> pd.Series:
    se = d['series']
    return pd.Series(se['equity'], index=pd.to_datetime(se['date']), dtype=float)


def window_ret(eq: pd.Series, a: str, b: str) -> float:
    """Close at the first session on/after a (the last on/before a for calendar 2022: 2021-12-31) to b's close."""
    s = eq[eq.index >= pd.Timestamp(a)]
    e = eq[eq.index <= pd.Timestamp(b)]
    return float(e.iloc[-1] / s.iloc[0] - 1) if len(s) and len(e) else np.nan


def run_row(name: str, d: dict, spec: dict) -> dict:
    st, se = d['stats'], d['series']
    eq = equity(d)
    bm = pd.Series(se['benchmark'], index=eq.index, dtype=float)
    r, b = eq.pct_change().dropna(), bm.pct_change().dropna()
    up, dn = b > 0, b < 0
    yr = pd.DataFrame(d['yearly'])
    worst = yr.loc[yr.ret.idxmin()]
    reb = pd.DataFrame(d.get('rebalances') or [])
    traded = float(reb.loc[reb.reason != 'initial', 'value'].abs().sum()) if len(reb) else 0.0
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    row = {'run': name, 'key': key(name), 'group': spec.get('group'), 'label': d['label'],
           'start': se['date'][0], 'end': se['date'][-1], 'sessions': len(eq),
           'sharpe_excess': st.get('sharpe_excess'), 'sharpe_rf0': st.get('sharpe'), 'rf_mean': st.get('rf'),
           'cagr': st['cagr'], 'final_equity': round(st['final_equity']), 'volatility': st.get('volatility'),
           'max_drawdown': st['max_drawdown'], 'worst_year': int(worst.year), 'worst_year_ret': float(worst.ret)}
    for k, (a, z) in STRESS.items():
        row[k] = window_ret(eq, a, z)
    row.update({'up_capture': float(r[up].mean() / b[up].mean()), 'down_capture': float(r[dn].mean() / b[dn].mean()),
                'turnover_per_year': traded / float(eq.mean()) / yrs, 'rebalances': st.get('rebalance_count'),
                'stock_costs': st.get('stock_costs'), 'fund_expenses': st.get('fund_expenses'),
                'interest_earned': st.get('interest_earned'), 'warnings': ' | '.join(map(str, d.get('warnings') or [])),
                'lake_snapshot': d.get('lake_snapshot')})
    return row


def screen_names(name: str, d: dict) -> list[dict]:
    hs = d.get('holdings_series') or {}
    dates, W = hs.get('date') or [], hs.get('weights') or {}
    if not dates or not W:
        return []
    w = pd.DataFrame(W, index=pd.to_datetime(dates)).drop(columns=['cash'], errors='ignore')   # 'cash' is not a name
    out = []
    for y, g in w.groupby(w.index.year):
        first = g.iloc[0]
        out.append({'run': name, 'year': int(y), 'as_of': str(g.index[0].date()), 'names_held': int((first > 1e-6).sum())})
    return out


def sharpe_x(R: np.ndarray, F: np.ndarray) -> np.ndarray:
    """Annualized Sharpe of R - F along the last axis (ddof 1, as QuantStats)."""
    X = R - F
    return X.mean(axis=-1) / X.std(axis=-1, ddof=1) * np.sqrt(P.SESS_Y)


def bootstrap(runs: dict, rows: pd.DataFrame, presets: list[str], spy: str, seed_off: int) -> list[dict]:
    eqs = {n: equity(runs[n]) for n in presets + [spy]}
    idx = eqs[spy].index
    for n in presets:
        if not eqs[n].index.equals(idx):
            raise SystemExit(f'{n}: sessions differ from {spy}')
    ret = pd.DataFrame({n: e.pct_change() for n, e in eqs.items()}).iloc[1:]
    rf = P.lake_rates(pd.Series(ret.index)).tbill.to_numpy()
    paths = P.boot_paths(np.zeros(len(ret), int), len(ret), np.random.default_rng(P.SEED + seed_off))
    F = rf[paths]
    s_spy = sharpe_x(ret[spy].to_numpy()[paths], F)
    pt_spy = sharpe_x(ret[spy].to_numpy(), rf)
    srow = rows.set_index('run').loc[spy]
    out = []
    for n in presets:
        diff = sharpe_x(ret[n].to_numpy()[paths], F) - s_spy
        lo, hi, flo, fhi = np.percentile(diff, [LO, HI, FLO, FHI])
        pt = float(sharpe_x(ret[n].to_numpy(), rf) - pt_spy)
        label = 'beat' if lo > 0 else 'trailed' if hi < 0 else 'indistinguishable'
        survives = (flo > 0 or fhi < 0) if label != 'indistinguishable' else None
        r = rows.set_index('run').loc[n]
        out.append({'run': n, 'key': key(n), 'window': f"{ret.index[0].date()}..{ret.index[-1].date()}",
                    'sessions': len(ret), 'sharpe_x_daily': float(sharpe_x(ret[n].to_numpy(), rf)),
                    'spy_sharpe_x_daily': float(pt_spy), 'diff': pt, 'diff_p05': lo, 'diff_p95': hi,
                    'diff_fw_lo': flo, 'diff_fw_hi': fhi, 'p_diff_gt0': float((diff > 0).mean()), 'label': label,
                    'survives_family': survives, 'cagr_above_spy': bool(r.cagr > srow.cagr),
                    'smaller_maxdd_than_spy': bool(r.max_drawdown > srow.max_drawdown),
                    **{f'smaller_loss_{k}': bool(r[k] > srow[k]) for k in STRESS}})
        print(f'  {n:<26} diff {pt:+.3f} [{lo:+.3f}, {hi:+.3f}] fw [{flo:+.3f}, {fhi:+.3f}] {label}', flush=True)
    return out


def main() -> None:
    rundir = Path(sys.argv[1])
    spec = {r['name']: r for r in json.loads((HERE / 'configs/spec.json').read_text())['runs']}
    runs = load(rundir)
    missing = [n for n in spec if n not in runs]
    if missing:
        print('missing runs:', missing)
    rows = pd.DataFrame([run_row(n, d, spec[n]) for n, d in runs.items()])
    rows.to_csv(HERE / 'results.csv', index=False, float_format='%.6g')
    pd.DataFrame([{'run': n, 'year': y['year'], 'ret': y['ret'], 'spy': y['bench']} for n, d in runs.items()
                  for y in d['yearly']]).to_csv(HERE / 'yearly.csv', index=False, float_format='%.6g')
    pd.DataFrame([x for n, d in runs.items() if spec[n]['group'] == 'screen' for x in screen_names(n, d)]).to_csv(
        HERE / 'screens.csv', index=False)
    common = [n for n in runs if spec[n]['group'] != 'control' and not n.endswith('_w18')]
    print(f'bootstrap: {len(common)} presets on the common window')
    b = bootstrap(runs, rows, common, 'R25_ctl_spy', 0)
    print('bootstrap: momentum on its own window')
    b += bootstrap(runs, rows, ['R27_scr_momentum_w18'], 'R28_ctl_spy_w18', 18)
    pd.DataFrame(b).to_csv(HERE / 'bootstrap.csv', index=False, float_format='%.6g')
    print(rows[['run', 'sharpe_excess', 'cagr', 'max_drawdown', 'worst_year', 'worst_year_ret', *STRESS,
                'up_capture', 'down_capture', 'turnover_per_year']].round(3).to_string(index=False))


if __name__ == '__main__':
    main()
