"""Extended performance stats and HTML tear sheets for Optlab runs, computed with QuantStats.

    from optlab import report
    m = report.metrics(equity, benchmark, rf=0.042)      # dict of extended stats (QuantStats definitions)
    report.drawdown_table(equity, top=10)                # DataFrame: start, valley, end, days, max_drawdown
    report.monthly_returns(equity)                       # pivot: year x JAN..DEC + EOY
    report.tearsheet_html(run, 'out.html')               # QuantStats HTML report vs the run's benchmark
    report.run_report(run)                               # the payload's `report` block for a run JSON

Every function takes the daily equity curve (session-indexed). Returns are `equity.pct_change()` from the first
session's close, the same series `engine._curve_stats` uses, so Sharpe (rf=0), volatility and max drawdown agree with
the engine's pinned stats bit for bit. Where QuantStats defines a metric differently (CAGR, Sortino, total return,
Sharpe with rf), both numbers are kept: the engine's in `stats`, QuantStats' here. See docs/DEBUGGING.md §11.

Risk-free rate: the mean of lake.rates_daily.short_rate (1M Treasury, the T-bill the engine accrues cash at) over the
run's sessions, annualised, as a constant; 0 when the lake can't be read. `rf_source` says which.
QuantStats is imported lazily (it pulls in matplotlib and seaborn, ~1.5 s).
"""
from __future__ import annotations

import logging
import math
import re
import threading
import warnings
from html import escape
from pathlib import Path

import numpy as np
import pandas as pd

PERIODS = 252                  # sessions per year, as the engine annualises
_qs_mod = None
_qs_lock = threading.Lock()     # QuantStats' plots use pyplot's global state: one tear sheet at a time
_html_lock = threading.Lock()


def qs():
    """quantstats, imported on first use, with matplotlib on Agg and its font-fallback warnings silenced."""
    global _qs_mod
    if _qs_mod is None:
        with _qs_lock:
            if _qs_mod is None:
                import matplotlib
                matplotlib.use('Agg')
                logging.getLogger('matplotlib.font_manager').setLevel(logging.ERROR)
                import quantstats
                _qs_mod = quantstats
    return _qs_mod


def version() -> str:
    from importlib.metadata import version as v
    return f'quantstats {v("quantstats")}'


def returns(equity: pd.Series) -> pd.Series:
    """Daily simple returns of an equity curve, from the first session's close (no capital base)."""
    eq = pd.Series(equity, dtype=float).dropna()
    eq.index = pd.DatetimeIndex(eq.index)
    return eq.pct_change().dropna()


def _f(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


# ------------------------------------------------------------------------------------------- risk-free rate

def risk_free(dates) -> tuple[float, str]:
    """(annual rf as a fraction, source): the mean lake.rates_daily.short_rate over these sessions, else 0."""
    idx = pd.DatetimeIndex(pd.to_datetime(list(dates)))
    if not len(idx):
        return 0.0, 'none: rf = 0'
    try:
        from optlab import data
        r = data.rates()
        r.index = pd.DatetimeIndex(r.index)
        s = r.reindex(r.index.union(idx)).ffill().reindex(idx).dropna()
        if not len(s):
            return 0.0, 'none (no T-bill rate for these sessions): rf = 0'
        v = float(s.mean())
        return v, (f'mean 1M T-bill (lake.rates_daily.short_rate) over {len(s)} sessions '
                   f'{idx[0]:%Y-%m-%d}..{idx[-1]:%Y-%m-%d} = {v:.4%}')
    except Exception as e:  # noqa: BLE001 - no lake: report against rf = 0 and say so
        return 0.0, f'none (rates unavailable: {type(e).__name__}): rf = 0'


# ------------------------------------------------------------------------------------------- metrics

def metrics(equity: pd.Series, benchmark: pd.Series | None = None, rf: float = 0.0) -> dict:
    """Extended stats, QuantStats definitions, 252 periods a year. `rf` is an annual fraction (Sharpe, Sortino,
    probabilistic Sharpe use it; `sharpe_rf0` doesn't). Values are fractions (0.12 = 12%), days are calendar days."""
    Q = qs()
    s = Q.stats
    ret = returns(equity)
    if len(ret) < 2:
        return {}
    out: dict = {}
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        dd = s.to_drawdown_series(ret)
        det = s.drawdown_details(dd)
        m = ret.resample('ME').apply(lambda x: (1 + x).prod() - 1)
        out.update({
            'end': f'{ret.index[-1]:%Y-%m-%d}', 'sessions': int(len(ret) + 1),
            'total_return': s.comp(ret), 'cagr': s.cagr(ret, periods=PERIODS),
            'volatility': s.volatility(ret, periods=PERIODS),
            'sharpe': s.sharpe(ret, rf=rf, periods=PERIODS), 'sharpe_rf0': s.sharpe(ret, periods=PERIODS),
            'sortino': s.sortino(ret, rf=rf, periods=PERIODS), 'sortino_rf0': s.sortino(ret, periods=PERIODS),
            'smart_sharpe': s.smart_sharpe(ret, rf=rf, periods=PERIODS),
            'prob_sharpe': s.probabilistic_sharpe_ratio(ret, rf=rf, periods=PERIODS),
            'calmar': s.calmar(ret), 'max_drawdown': s.max_drawdown(ret),
            'longest_dd_days': int(det['days'].max()) if len(det) else 0,
            'ulcer_index': s.ulcer_index(ret), 'recovery_factor': s.recovery_factor(ret),
            'var_95': s.value_at_risk(ret), 'cvar_95': s.cvar(ret),
            'skew': s.skew(ret), 'kurtosis': s.kurtosis(ret),
            'best_day': ret.max(), 'worst_day': ret.min(),
            'best_month': m.max(), 'worst_month': m.min(),
            'win_rate_day': s.win_rate(ret), 'win_rate_month': float((m > 0).sum() / (m != 0).sum()) if (m != 0).any() else None,
            'omega': s.omega(ret, rf=rf, periods=PERIODS), 'tail_ratio': s.tail_ratio(ret),
        })
        if benchmark is not None:
            b = returns(benchmark).reindex(ret.index)
            if b.notna().sum() > 2:
                g = s.greeks(ret, b, periods=PERIODS)
                out.update({'alpha': g['alpha'], 'beta': g['beta'], 'r_squared': s.r_squared(ret, b),
                            'information_ratio': s.information_ratio(ret, b),
                            'bench_total_return': s.comp(b.dropna()), 'bench_cagr': s.cagr(b.dropna(), periods=PERIODS),
                            'bench_sharpe': s.sharpe(b.dropna(), rf=rf, periods=PERIODS),
                            'bench_max_drawdown': s.max_drawdown(b.dropna())})
    out = {'start': f'{pd.Timestamp(pd.Series(equity).dropna().index[0]):%Y-%m-%d}', **out}
    return {k:(_f(v) if not isinstance(v, (str, int)) else v) for k, v in out.items()}


def drawdown_table(equity: pd.Series, top: int = 10) -> pd.DataFrame:
    """The `top` deepest drawdowns: start, valley, end (recovery, or the last session if still open), days
    (calendar, QuantStats' count: end - start + 1), max_drawdown (a fraction, < 0), recovered."""
    ret = returns(equity)
    cols = ['start', 'valley', 'end', 'days', 'max_drawdown', 'recovered']
    if len(ret) < 2:
        return pd.DataFrame(columns=cols)
    s = qs().stats
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        det = s.drawdown_details(s.to_drawdown_series(ret))
    if not len(det):
        return pd.DataFrame(columns=cols)
    det = det.sort_values('max drawdown').head(top).reset_index(drop=True)
    last = f'{ret.index[-1]:%Y-%m-%d}'
    eq = pd.Series(equity, dtype=float).dropna()
    eq.index = pd.DatetimeIndex(eq.index)
    out = pd.DataFrame({'start': det['start'].astype(str), 'valley': det['valley'].astype(str),
                        'end': det['end'].astype(str), 'days': det['days'].astype(int),
                        'max_drawdown': det['max drawdown'].astype(float) / 100})
    # QuantStats puts an open drawdown's end at the last session: mark it so it isn't read as a recovery
    out['recovered'] = [not (e == last and eq.iloc[-1] < eq.loc[:e].max()) for e in out['end']]
    return out


def monthly_returns(equity: pd.Series) -> pd.DataFrame:
    """Calendar-month returns, compounded, as a year x JAN..DEC pivot plus EOY (fractions)."""
    ret = returns(equity)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        return qs().stats.monthly_returns(ret, eoy=True, compounded=True)


# ------------------------------------------------------------------------------------------- runs

def run_series(run: dict) -> tuple[pd.Series, pd.Series | None]:
    """(equity, benchmark) from a run JSON's `series` (the API/CLI shape)."""
    se = run['series']
    idx = pd.DatetimeIndex(pd.to_datetime(se['date']))
    eq = pd.Series(se['equity'], index=idx, dtype=float)
    b = se.get('benchmark')
    bench = pd.Series(b, index=idx, dtype=float) if b is not None else None
    if bench is not None and bench.notna().sum() < 2:
        bench = None
    return eq, bench


def benchmark_name(run: dict) -> str:
    c = run.get('config') or {}
    if run.get('kind') == 'portfolio':
        return f"{(c.get('portfolio') or {}).get('benchmark') or 'SPY'} (total return)"
    return f"{c.get('ticker') or 'underlying'} (total return)"


# ------------------------------------------------------------------------------------------- capacity

CAPACITY_PCT = 0.10             # participation threshold: a fill may be at most this share of the leg's bar volume
# exits that are settlements, not fills in the market (no volume is taken)
SETTLE_EXITS = {'put assigned', 'expired worthless', 'expired (intrinsic)', 'early assignment', 'called away'}


def run_capital(run: dict) -> float | None:
    c = run.get('config') or {}
    v = (c.get('portfolio') or {}).get('capital') if run.get('kind') == 'portfolio' else c.get('capital')
    return _f(v)


def _fill_volumes(fills: pd.DataFrame) -> dict:
    """{(contract, session): bar volume} from lake.option_bars_clean for the fills' legs, one query: contract
    ranges per OCC root (the table is sorted by contract) and a bar_date range."""
    from optlab import data
    roots = sorted({c[:-15] for c in fills.contract if len(c) > 15})
    if not roots:
        return {}
    rng = ' OR '.join(f"(o.contract >= '{r}0' AND o.contract < '{r}:')" for r in roots)
    lo, hi = fills.date.min(), fills.date.max()
    df = data.q(f"""SELECT o.contract, o.session_date AS d, sum(coalesce(o.volume, 0)) AS volume
                    FROM lake.option_bars_clean o JOIN (SELECT DISTINCT contract, date::DATE AS d FROM f) w
                      ON o.contract = w.contract AND o.session_date = w.d
                    WHERE ({rng}) AND o.{data._bar_dates_sql(lo, hi)}
                    GROUP BY ALL""", f=fills[['contract', 'date']])
    return {(c, pd.Timestamp(d)): float(v) for c, d, v in zip(df.contract, df.d, df.volume)}


def capacity(run: dict, pct: float = CAPACITY_PCT) -> dict | None:
    """Estimated strategy capacity (in the spirit of LEAN's Estimated Strategy Capacity): the starting capital at
    which a fill would trade `pct` of its leg's bar volume that session, assuming every order scales linearly with
    capital. Per fill (each entry, and each exit that is not a settlement) and leg: capital x pct x volume / qty;
    a trade's capacity is its tightest fill. Reports the median trade, the binding 5th percentile and the lowest-
    capacity contract (LEAN's "Lowest Capacity Asset"). None for a run without option trades."""
    cap = run_capital(run)
    tr = pd.DataFrame(run.get('trades') or [])
    if tr.empty or not cap or 'contracts' not in tr:
        return None
    rows = []
    for k, t in tr.reset_index(drop=True).iterrows():
        legs = [c.strip() for c in str(t['contracts']).split(',') if c.strip()]
        qty = _f(t.get('qty')) or 0
        if not legs or qty <= 0:
            continue
        # contracts per unit of each leg from the ledger's legs label ('-2P480': a ratio spread's short leg), else 1
        ns = [int(m.group(1) or 1) if (m := re.match(r'^[+-](\d*)[PC]', x.strip())) else 1
              for x in str(t.get('legs') or '').split(' / ')]
        ns = ns if len(ns) == len(legs) else [1] * len(legs)
        sides = [('entry', t['entry_date'])]
        if t.get('exit_reason') not in SETTLE_EXITS and t.get('exit_date'):
            sides.append(('exit', t['exit_date']))
        for side, d in sides:
            for c, n in zip(legs, ns):
                rows.append({'trade': k, 'symbol': t.get('symbol'), 'side': side, 'date': pd.Timestamp(d),
                             'contract': c, 'qty': qty * n})
    if not rows:
        return None
    f = pd.DataFrame(rows)
    vol = _fill_volumes(f)
    f['volume'] = [vol.get((c, d), 0.0) for c, d in zip(f.contract, f.date)]
    f['participation'] = np.where(f.volume > 0, f.qty / f.volume.where(f.volume > 0), np.nan)
    f['capacity'] = cap * pct * f.volume / f.qty
    ok = f[f.volume > 0]
    if ok.empty:
        return {'pct': pct, 'capital': cap, 'fills': len(f), 'fills_no_volume': len(f), 'trades': 0}
    per_trade = ok.groupby('trade').capacity.min()
    low = ok.loc[ok.capacity.idxmin()]
    return {'pct': pct, 'capital': cap, 'trades': int(len(per_trade)), 'fills': int(len(f)),
            'fills_no_volume': int((f.volume <= 0).sum()),
            'median': float(per_trade.median()), 'p5': float(per_trade.quantile(0.05)),
            'min': float(per_trade.min()),
            'participation_median': float(ok.participation.median()),
            'participation_max': float(ok.participation.max()),
            'lowest': {'contract': low.contract, 'symbol': low.symbol, 'side': low.side,
                       'date': f'{low.date:%Y-%m-%d}', 'qty': float(low.qty), 'volume': float(low.volume),
                       'capacity': float(low.capacity)}}


def capacity_text(c: dict | None) -> str:
    if not c or 'median' not in c:
        return 'capacity: n/a (no option fills with bar volume)'
    lo = c['lowest']
    return (f"capacity ({c['pct']:.0%} of bar volume): median trade ${c['median']:,.0f}, binding (p5) ${c['p5']:,.0f}; "
            f"lowest {lo['contract']} ({lo['side']} {lo['date']}: {lo['qty']:,.0f} of {lo['volume']:,.0f} traded, "
            f"${lo['capacity']:,.0f})")


def run_report(run: dict, rf: float | None = None, top: int = 10) -> dict:
    """The `report` block a run payload carries: QuantStats metrics for the strategy, the drawdown table, rf used,
    and the capacity estimate (`capacity`; its median and p5 also in metrics as capacity_median / capacity_p5)."""
    eq, bench = run_series(run)
    src = 'given'
    if rf is None:
        rf, src = risk_free(eq.index)
    m = metrics(eq, bench, rf)
    dd = drawdown_table(eq, top)
    try:
        capa = capacity(run)
    except Exception as e:  # noqa: BLE001 - no lake (or a bad trade row): the rest of the report stands
        capa = {'error': f'{type(e).__name__}: {e}'}
    if capa and 'median' in capa:
        m.update({'capacity_median': capa['median'], 'capacity_p5': capa['p5']})
    return {'library': version(), 'periods_per_year': PERIODS, 'rf': rf, 'rf_source': src,
            'benchmark': benchmark_name(run) if bench is not None else None,
            'metrics': m, 'drawdowns': dd.to_dict('records'), 'capacity': capa}


def tearsheet_html(run: dict, path: str | Path, rf: float | None = None) -> dict:
    """Write QuantStats' full HTML tear sheet for a run (vs its benchmark) to `path`; returns the run_report block."""
    eq, bench = run_series(run)
    src = 'given'
    if rf is None:
        rf, src = risk_free(eq.index)
    Q = qs()
    ret = returns(eq)
    b = returns(bench).reindex(ret.index) if bench is not None else None
    label = run.get('label') or run.get('id') or 'Optlab run'
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    import matplotlib.pyplot as plt
    with _html_lock, warnings.catch_warnings():
        warnings.simplefilter('ignore')
        try:
            Q.reports.html(ret, benchmark=b, rf=rf, title=escape(label), output=str(tmp), periods_per_year=PERIODS,
                           benchmark_title=benchmark_name(run) if b is not None else None,
                           strategy_title='Strategy', download_filename=path.name)
        finally:
            plt.close('all')
    html = tmp.read_text()
    rep = run_report(run, rf=rf)
    capa = rep.get('capacity')
    note = (f'<p style="font-size:12px;color:#666">Optlab run {escape(str(run.get("id") or ""))} &middot; '
            f'{version()} &middot; rf {rf:.4%} ({escape(src)}) &middot; returns from the first session close; Optlab\'s own stats (CAGR from '
            f'capital, Sortino on the std of losing days) are in the run JSON <code>stats</code>.'
            + (f'<br>Estimated strategy {escape(capacity_text(capa))}' if capa and 'median' in capa else '')
            + '</p>')
    html = html.replace('</h1>', '</h1>' + note, 1) if '</h1>' in html else note + html
    html = re.sub(r'<title>.*?</title>', lambda _: f'<title>{escape(label)} - tear sheet</title>', html, count=1,
                  flags=re.S)
    tmp.write_text(html)
    tmp.replace(path)
    rep['rf_source'] = src
    return rep
