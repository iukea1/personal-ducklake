"""SPY + SPX put overlay (PLAN.md): per-run table, the stitched 2016-2026 comparison, the verdict per arm, bootstrap.

    .venv/bin/python research/spy_spx_put_overlay/report.py RUNDIR      # ~1 min; reads the harness payloads + the T-bill

Writes into the study folder:
  runs.csv       one row per Optlab run: CAGR, max DD, sharpe_excess, options_pnl, trades, margin calls, worst month and
                 trade, peak margin use, up/down capture vs SPY (daily), lake snapshot
  stitched.csv   per arm and margin setting and SPY only: 2016-23 quote era chained to the 2024-26 bar era (each its own
                 $1M start; January 2024 has no option data and is not in either era): CAGR, max DD, sharpe_excess, the
                 verdict inputs and the verdict
  bootstrap.csv  10,000 paths of 10 years (stationary blocks of daily returns, mean 63, research/spx_put_paycheck's method
                 and seed rule): P(max DD >= 30%) and P(>= 40%) per series
  returns_daily.csv  the stitched daily return streams
Runs are named R<nn>_<arm>_<margin>_<era>[_variant] (configs/spec_*.json). Missing runs are skipped, so the bars era can
be reported before the quote era exists.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / 'research/spx_put_paycheck'))
import paycheck as P  # noqa: E402  (stationary block bootstrap, T-bill loader)

SERIES = {'armA_grid': 'Arm A: always roll (base grid)', 'armB_grid': 'Arm B: roll losers same strike (base grid)',
          'armA_shock': 'Arm A (grid + IV shock)', 'armB_shock': 'Arm B (grid + IV shock)', 'spy_only': 'SPY only',
          'ref_round3': 'SPY + round 3 base put rule (reference)'}
ERAS = {'quotes': 'SPX quotes 2016-2023', 'bars': 'SPY x10 bars 2024-2026', 'spxbars': 'SPX bars 2026'}


def load(rundir: Path) -> dict:
    out = {}
    for p in sorted(rundir.glob('R*.json')):
        if p.name.endswith('.cfg.json'):
            continue
        out[p.stem] = json.loads(p.read_text())
    return out


def parse(name: str) -> dict:
    parts = name.split('_')
    rest = parts[1:]
    if rest[0] in ('spy', 'ref'):
        key, era, var = '_'.join(rest[:2]), rest[2], rest[3:]
    else:
        key, era, var = '_'.join(rest[:2]), rest[2], rest[3:]
    return {'series': key, 'era': era, 'variant': '_'.join(var) or 'main'}


def run_row(name: str, d: dict) -> dict:
    st, se = d['stats'], d['series']
    eq = pd.Series(se['equity'], index=pd.to_datetime(se['date']))
    bm = pd.Series(se['benchmark'], index=pd.to_datetime(se['date']))
    r, b = eq.pct_change().dropna(), bm.pct_change().dropna()
    up, dn = b > 0, b < 0
    mret = eq.resample('ME').last().pct_change().dropna()
    bpu = se.get('bp_util') or [None]
    return {'run': name, **parse(name), 'start': se['date'][0], 'end': se['date'][-1], 'final_equity': round(st['final_equity']),
            'cagr': st['cagr'], 'max_drawdown': st['max_drawdown'], 'sharpe_excess': st.get('sharpe_excess'),
            'options_pnl': st.get('options_pnl'), 'trades': st.get('trades'), 'margin_calls': st.get('margin_calls'),
            'worst_trade': st.get('worst_trade'), 'worst_month': str(mret.idxmin().date())[:7] if len(mret) else None,
            'worst_month_ret': round(float(mret.min()), 4) if len(mret) else None,
            'peak_bp_util': st.get('max_bp_util'), 'up_capture': round(float(r[up].mean() / b[up].mean()), 3),
            'down_capture': round(float(r[dn].mean() / b[dn].mean()), 3), 'bench_cagr': st.get('bench_cagr'),
            'bench_max_drawdown': st.get('bench_max_drawdown'), 'spread_paid': st.get('quote_spread_cost'),
            'lake_snapshot': d.get('lake_snapshot')}


def stitched_returns(runs: dict) -> pd.DataFrame:
    cols = {}
    for key in SERIES:
        parts = []
        for era in ('quotes', 'bars'):
            name = next((n for n in runs if parse(n) == {'series': key, 'era': era, 'variant': 'main'}), None)
            if name:
                se = runs[name]['series']
                parts.append(pd.Series(se['equity'], index=pd.to_datetime(se['date'])).pct_change().dropna())
        if parts:
            cols[key] = pd.concat(parts)
    return pd.DataFrame(cols).sort_index()


def stats(r: pd.Series, rf: pd.Series) -> dict:
    r = r.dropna()
    eq = (1 + r).cumprod()
    dd = (eq / eq.cummax().clip(lower=1) - 1).min()
    yrs = len(r) / P.SESS_Y
    ex = r - rf.reindex(r.index).fillna(0)
    return {'sessions': len(r), 'cagr': eq.iloc[-1] ** (1 / yrs) - 1, 'max_drawdown': dd,
            'sharpe_excess': ex.mean() / ex.std() * np.sqrt(P.SESS_Y)}


def main() -> None:
    rundir = Path(sys.argv[1])
    runs = load(rundir)
    rt = pd.DataFrame([run_row(n, d) for n, d in runs.items()])
    rt.to_csv(HERE / 'runs.csv', index=False)
    ret = stitched_returns(runs)
    ret.round(8).to_csv(HERE / 'returns_daily.csv')
    rf = pd.Series(P.lake_rates(pd.Series(ret.index)).tbill.to_numpy(), index=ret.index)
    rows = []
    for key in ret.columns:
        s = stats(ret[key], rf)
        ops = rt[(rt.series == key) & (rt.variant == 'main') & rt.era.isin(['quotes', 'bars'])].set_index('era')
        s.update({'series': key, 'label': SERIES[key],
                  'options_pnl_quotes': ops.options_pnl.get('quotes'), 'options_pnl_bars': ops.options_pnl.get('bars'),
                  'margin_calls': int(ops.margin_calls.fillna(0).sum()) if len(ops) else None,
                  'eras': ', '.join(sorted(ops.index))})
        rows.append(s)
    sd = pd.DataFrame(rows)
    spy = sd[sd.series == 'spy_only'].iloc[0] if (sd.series == 'spy_only').any() else None
    verdicts = []
    for _, r in sd.iterrows():
        v = None
        if spy is not None and r.series in ('armA_grid', 'armB_grid'):
            shock = sd[sd.series == r.series.replace('grid', 'shock')]
            calls_grid, calls_shock = r.margin_calls or 0, int(shock.margin_calls.iloc[0] or 0) if len(shock) else None
            pnl_ok = all((x is not None and x == x and x > 0) for x in (r.options_pnl_quotes, r.options_pnl_bars))
            deeper = (spy.max_drawdown - r.max_drawdown) * 100      # points deeper than SPY only
            if pnl_ok and r.sharpe_excess >= spy.sharpe_excess + 0.10 and deeper <= 5 and calls_grid == 0 and calls_shock == 0:
                v = 'Adopt'
            elif pnl_ok and r.sharpe_excess >= spy.sharpe_excess and (5 < deeper <= 15 or (deeper <= 5 and calls_grid == 0)):
                v = 'Paper trade'
            else:
                v = 'Drop'
            if len(r.eras.split(', ')) < 2:
                v += ' (provisional: one era only)'
        verdicts.append(v)
    sd['verdict'] = verdicts
    sd.round(4).to_csv(HERE / 'stitched.csv', index=False)
    seg = np.r_[0, np.cumsum(np.diff(ret.index.values).astype('timedelta64[D]').astype(int) > 7)]
    paths = P.boot_paths(seg, P.HORIZONS[10], np.random.default_rng(P.SEED + 10))
    brows = []
    for key in ret.columns:
        R = ret[key].fillna(0).to_numpy()[paths]
        eq = np.cumprod(1 + R, axis=1)
        dd = (1 - eq / np.maximum.accumulate(np.maximum(eq, 1), axis=1)).max(axis=1)
        brows.append({'series': key, 'label': SERIES[key], 'p_dd30': (dd >= 0.30).mean(), 'p_dd40': (dd >= 0.40).mean(),
                      'median_dd': float(np.median(dd))})
    pd.DataFrame(brows).round(4).to_csv(HERE / 'bootstrap.csv', index=False)
    print(rt.to_string(index=False))
    print(sd.to_string(index=False))
    print(pd.DataFrame(brows).to_string(index=False))


if __name__ == '__main__':
    main()
