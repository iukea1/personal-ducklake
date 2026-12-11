"""Summarise the harness payloads into variants.csv and print the verdict tables from PLAN.md.

    .venv/bin/python research/undefined_vs_defined_risk/report.py RUNDIR
"""
import csv
import json
import math
import re
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAP = 1_000_000.0
STRUCTS = ('naked', 'w10', 'w05', 'w02')


def metrics(p):
    st, name = p['stats'], p['label'].removeprefix('study ')
    group, era, *rest = name.split('_')
    struct, delta = rest[-2], int(rest[-1])
    sizing = '_'.join(rest[:-2])
    eq = p['series']['equity']
    peak, mdd = -math.inf, 0.0
    for v in eq:
        peak = max(peak, v)
        mdd = min(mdd, v - peak)
    # monthly P&L from the run's own series and trades, the same way for every margin model (Optlab returns
    # options_monthly only for PM / VIX-step runs): economic = month-end equity change, realized = closed trades
    month_end = {}
    for dt, v in zip(p['series']['date'], eq):
        month_end[dt[:7]] = v
    prev, econ = CAP, []
    for m in sorted(month_end):
        econ.append(month_end[m] - prev)
        prev = month_end[m]
    realized = dict.fromkeys(month_end, 0.0)
    for t in p['trades']:
        realized[t['exit_date'][:7]] = realized.get(t['exit_date'][:7], 0.0) + t['pnl']
    real = list(realized.values())
    econ.sort()
    k = max(1, math.ceil(0.05 * len(econ)))
    full, worst_mult, notional_days = 0, 0.0, 0.0
    d0, d1 = date.fromisoformat(p['config']['start']), date.fromisoformat(p['config']['end'])
    for t in p['trades']:
        strikes = [float(x) for x in re.findall(r'P(\d+(?:\.\d+)?)', t['legs'])]
        k_short = strikes[0]
        notional_days += t['qty'] * k_short * 100 * max(t['days_held'], 1)
        prem = t['entry_premium'] * 100 * t['qty']
        if prem > 0:
            worst_mult = min(worst_mult, t['pnl'] / prem)
        if len(strikes) == 2:
            maxloss = (abs(strikes[0] - strikes[1]) - t['entry_premium']) * 100 * t['qty']
            full += t['pnl'] <= -0.9 * maxloss
    return {
        'name': name, 'group': group, 'era': era, 'sizing': sizing, 'struct': struct, 'delta': delta,
        'trades': st['trades'], 'options_pnl': st['options_pnl'] or 0.0,
        'mean_month_realized': sum(real) / len(real) if real else 0.0,
        'max_dd_usd': mdd, 'cvar5_month_econ': sum(econ[:k]) / k, 'worst_month_econ': econ[0],
        'p_month_lt_5pct': sum(e < -0.05 * CAP for e in econ) / len(econ),
        'worst_trade': st['worst_trade'], 'worst_trade_x_premium': worst_mult, 'full_loss_trades': full,
        'win_rate': st['win_rate'], 'sharpe_excess': st['sharpe_excess'],
        'pnl_over_dd': st['options_pnl'] / abs(mdd) if mdd else math.inf,
        'avg_short_notional_x': notional_days / CAP / max((d1 - d0).days, 1),
        'max_bp_util': st['max_bp_util'], 'margin_calls': st.get('margin_calls', 0),
        'premium': st['premium'], 'fees': st['fees'], 'quote_spread_cost': st['quote_spread_cost'],
        'friction_pct': 100 * (st['quote_spread_cost'] + st['fees']) / st['premium'] if st['premium'] else None,
        'bench_max_dd_usd': st['bench_max_drawdown'] * CAP, 'lake_snapshot': p['lake_snapshot'],
    }


def k(x):
    return '—' if x is None else f'{x / 1000:,.1f}k'


def n(x, fmt='.2f'):
    return '—' if x is None or (isinstance(x, float) and math.isinf(x)) else format(x, fmt)


STRESS = ('2010-05', '2011-08', '2015-08', '2018-02', '2018-12', '2020-03', '2022-06')


def stress_months(rundir):
    """Mark-to-market P&L in the selloff months, plus contracts and credit per entry, for the 16Δ core runs."""
    print('\n## Selloff months (core 16Δ, month-end equity change)\n')
    print('| run | contracts / entry | credit / contract | ' + ' | '.join(STRESS) + ' |')
    print('|' + '---|' * (3 + len(STRESS)))
    out = []
    for f in sorted(Path(rundir).glob('CORE_*_16.json')):
        if '_risk_' in f.name:
            continue
        p = json.loads(f.read_text())
        me = {}
        for dt, v in zip(p['series']['date'], p['series']['equity']):
            me[dt[:7]] = v
        ks = sorted(me)
        prev = {m: (me[ks[i - 1]] if i else CAP) for i, m in enumerate(ks)}
        tr = p['trades']
        q = sum(t['qty'] for t in tr) / max(len(tr), 1)
        c = sum(t['entry_premium'] for t in tr) / max(len(tr), 1) * 100
        cells = [k(me[m] - prev[m]) if m in me else '' for m in STRESS]
        print(f"| {f.stem} | {q:.1f} | {c:,.0f} | " + ' | '.join(cells) + ' |')
        _, era, *rest = f.stem.split('_')
        out += [{'run': f.stem, 'era': era, 'sizing': '_'.join(rest[:-2]), 'struct': rest[-2], 'month': m,
                 'pnl': round(me[m] - prev[m], 2), 'contracts_per_entry': round(q, 2),
                 'credit_per_contract': round(c, 2)} for m in STRESS if m in me]
    with open(HERE / 'stress.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)


def main(rundir):
    rows = [metrics(json.loads(f.read_text())) for f in sorted(Path(rundir).glob('*.json'))
            if not f.name.endswith('.cfg.json')]
    with open(HERE / 'variants.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    by = {(r['group'], r['era'], r['sizing'], r['struct'], r['delta']): r for r in rows}
    for group, delta, sizings in (('CORE', 16, ('fixed', 'bp_pm', 'bp_regt', 'risk')),
                                  ('D30', 30, ('fixed', 'bp_pm')), ('HOLD', 16, ('fixed', 'bp_pm'))):
        print(f'\n## {group} ({delta}Δ)\n')
        print('| sizing | era | struct | options P&L | mean/month | max DD | CVaR5 month | worst month | '
              'worst trade | ×prem | full-loss | short notional × | P&L/|DD| | sharpe_x | calls |')
        print('|' + '---|' * 15)
        for sz in sizings:
            for era in ('ERA1', 'ERA2'):
                for s in STRUCTS:
                    r = by.get((group, era, sz, s, delta))
                    if not r:
                        continue
                    print(f"| {sz} | {era} | {s} | {k(r['options_pnl'])} | {k(r['mean_month_realized'])} | "
                          f"{k(r['max_dd_usd'])} | {k(r['cvar5_month_econ'])} | {k(r['worst_month_econ'])} | "
                          f"{k(r['worst_trade'])} | {n(r['worst_trade_x_premium'], '.1f')} | {r['full_loss_trades']} | "
                          f"{n(r['avg_short_notional_x'])} | {n(r['pnl_over_dd'])} | {n(r['sharpe_excess'])} | "
                          f"{r['margin_calls']} |")
        print()
        for sz in sizings:
            keys = [(group, e, sz, s, delta) for e in ('ERA1', 'ERA2') for s in STRUCTS]
            if not all(x in by for x in keys):
                continue
            cells = {e: {s: by[(group, e, sz, s, delta)] for s in STRUCTS} for e in ('ERA1', 'ERA2')}
            naked_less = all(abs(c['naked']['max_dd_usd']) < abs(c[s]['max_dd_usd'])
                             and abs(c['naked']['cvar5_month_econ']) < abs(c[s]['cvar5_month_econ'])
                             for c in cells.values() for s in STRUCTS[1:])
            spreads_less = all(abs(c[s]['max_dd_usd']) < abs(c['naked']['max_dd_usd'])
                               and abs(c[s]['cvar5_month_econ']) < abs(c['naked']['cvar5_month_econ'])
                               for c in cells.values() for s in STRUCTS[1:])
            radj = all(c['naked']['pnl_over_dd'] >= c[s]['pnl_over_dd'] for c in cells.values() for s in STRUCTS[1:])
            verdict = 'naked less risky' if naked_less else 'spreads less risky' if spreads_less else 'mixed'
            print(f'- {sz}: **{verdict}**; naked better risk-adjusted (P&L/|DD|, both eras): {"yes" if radj else "no"}')
    stress_months(rundir)
    bench = {r['era']: r['bench_max_dd_usd'] for r in rows}
    print('\nSPX buy & hold max DD on $1M:', {e: k(v) for e, v in sorted(bench.items())})
    print('lake snapshots:', sorted({r['lake_snapshot'] for r in rows}))


if __name__ == '__main__':
    main(sys.argv[1])
