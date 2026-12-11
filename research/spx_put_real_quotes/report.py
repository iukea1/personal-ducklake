"""Turn the harness payloads into the study's CSVs and README tables (PLAN.md has the rules).

    .venv/bin/python research/spx_put_real_quotes/report.py RUNDIR pick        # TRAIN table + pick.json
    .venv/bin/python research/spx_put_real_quotes/report.py RUNDIR journal     # spread cost by year, zero-volume fills
    .venv/bin/python research/spx_put_real_quotes/report.py RUNDIR all         # variants/monthly/trades CSVs + tables

RUNDIR holds train/, holdout/, sens/, r1/ (harness OUTDIRs). Outputs land in this folder: variants.csv, monthly.csv,
trades.csv (own fills of the HOLDOUT pick and base 16; no vendor quote rows), spread_by_year.csv (aggregates),
r1_compare.csv, pick.json.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
BACKTEST = HERE.parents[1] / 'backtest'
CAP = 1_000_000.0
# months with fewer than 15 quoted sessions in lake.optionsdx_spx_quotes (measured 2026-12-06: none quoted)
EXCLUDED = {f'2014-{m:02d}' for m in range(1, 13)} | {f'2021-{m:02d}' for m in range(1, 7)}
CONTROLS = {'cap35'}


def months_between(lo, hi):
    return [p.strftime('%Y-%m') for p in pd.period_range(lo[:7], hi[:7], freq='M')]


def load(rundir):
    runs = {}
    for sub in ('train', 'holdout', 'sens', 'r1'):
        d = Path(rundir) / sub
        if not d.exists():
            continue
        for f in sorted(d.glob('*.json')):
            if f.name.endswith('.cfg.json'):
                continue
            runs[f.stem] = (sub, json.loads(f.read_text()), f.with_name(f.stem + '.cfg.json'))
    return runs


def parse(name):
    tag, d, rule = name.split('_', 2)
    return tag, int(d), rule


def summarize(name, sub, p):
    tag, d, rule = parse(name)
    o, st, cfg = p['options_monthly'], p['stats'], p['config']
    win = months_between(cfg['start'], cfg['end'])
    om = {x['month']: x for x in o}
    ser = p['series']
    eq = pd.Series(ser['equity'], index=pd.to_datetime(ser['date']))
    bp = pd.Series(ser['bp_util'], index=eq.index)
    tr = pd.DataFrame(p['trades'])
    if len(tr):
        tr['m'] = tr.entry_date.str[:7]
        gross = (tr.entry_premium * tr.qty * 100).groupby(tr.m).sum()
    else:
        gross = pd.Series(dtype=float)
    rows = []
    for m in win:
        x = om.get(m, {})
        mb = bp[bp.index.strftime('%Y-%m') == m]
        rows.append({'run': name, 'window': tag, 'delta': d, 'variant': rule, 'month': m,
                     'net': x.get('realized', 0.0), 'cash': x.get('cash', 0.0), 'econ': x.get('economic', 0.0),
                     'gross_premium': float(gross.get(m, 0.0)), 'roll_credit': x.get('roll_credit', 0.0),
                     'rolls': x.get('rolls', 0), 'rolled_liability_end': x.get('rolled_liability_end', 0.0),
                     'margin_peak': float(mb.max()) if len(mb) else np.nan, 'excluded': int(m in EXCLUDED)})
    mdf = pd.DataFrame(rows)
    inc = mdf[mdf.excluded == 0]
    net = inc.net.to_numpy()
    t12 = pd.Series(net).rolling(12).mean().dropna().to_numpy()
    dd = float((eq - eq.cummax()).min())
    w = inc.loc[inc.net.idxmin()] if len(inc) else None
    s = {'run': name, 'phase': sub, 'window': tag, 'delta': d, 'variant': rule,
         'candidate': sub == 'train' and rule not in CONTROLS,
         'months': len(inc), 'net_mean': net.mean(), 'net_med': float(np.median(net)),
         'cash_mean': inc.cash.mean(), 'econ_mean': inc.econ.mean(), 'gross_mean': inc.gross_premium.mean(),
         'p10k': float((net >= 1e4).mean()), 'p15k': float((net >= 1.5e4).mean()),
         't12_p10k': float((t12 >= 1e4).mean()) if len(t12) else np.nan,
         't12_p15k': float((t12 >= 1.5e4).mean()) if len(t12) else np.nan,
         'losing': float((net < 0).mean()), 'worst_month': float(w.net), 'worst_month_at': w.month,
         'max_dd': dd, 'options_pnl': st['options_pnl'], 'margin_calls': st.get('margin_calls'),
         'max_bp_util': st.get('max_bp_util'), 'trades': st['trades'],
         'spread_paid': st.get('quote_spread_cost'), 'exits_deferred': st.get('quote_exits_deferred'),
         'no_bid_skips': st.get('quote_no_bid_skips'), 'am_settlements': st.get('am_settlements'),
         'pm_settlements': st.get('pm_settlements'), 'am_settle_proxy': st.get('am_settle_proxy'),
         'stale_fills': st.get('quote_stale_fills'), 'rolls': st.get('rolls'),
         'rolls_strike_changed': st.get('rolls_strike_changed'), 'loss_streak_max': st.get('loss_streak_max'),
         'lake_snapshot': p.get('lake_snapshot')}
    s['ok'] = bool(s['max_dd'] > -0.2 * CAP and (s['margin_calls'] or 0) == 0)
    return s, mdf


def nchg(rule):
    return 0 if rule == 'base' else len(rule.split('+'))


def pick(rundir):
    runs = load(rundir)
    v = pd.DataFrame([summarize(n, sub, p)[0] for n, (sub, p, _) in runs.items() if sub == 'train'])
    c = v[v.candidate]
    q = c[c.ok]
    out = {'qualified': int(len(q)), 'candidates': int(len(c))}
    if len(q):
        q = q.assign(n=q.variant.map(nchg)).sort_values(['net_mean', 'n', 'delta'], ascending=[False, True, True])
        top = q.iloc[0]
        out.update({'variant': top.variant, 'delta': int(top.delta), 'train_net_mean': float(top.net_mean),
                    'train_max_dd': float(top.max_dd), 'runner_up': q.iloc[1][['variant', 'delta', 'net_mean']]
                    .to_dict() if len(q) > 1 else None})
    (HERE / 'pick.json').write_text(json.dumps(out, indent=1, default=float) + '\n')
    print(json.dumps(out, indent=1, default=float))
    cols = ['run', 'net_mean', 'net_med', 'p10k', 'p15k', 'worst_month', 'max_dd', 'margin_calls', 'max_bp_util', 'ok']
    print(v.sort_values('net_mean', ascending=False)[cols].round(3).to_string(index=False))


RULE = re.compile(r'(bid|ask) ([0-9.]+) \(16:00 quote; mid ([0-9.]+)\)')


def journal(rundir):
    """Spread paid by year and zero-volume entry fills, from the journal's fill rows (fill vs the quote's mid)."""
    runs = load(rundir)
    pk = json.loads((HERE / 'pick.json').read_text())
    want = ['TRAIN_16_base', 'HOLDOUT_16_base', f"HOLDOUT_{pk['delta']:02d}_{pk['variant']}"]
    rows, zv = [], []
    for n in dict.fromkeys(want):
        if n not in runs:
            continue
        cfg = runs[n][2]
        p = subprocess.run(['uv', 'run', 'python', '-m', 'optlab.cli', 'journal', str(cfg), '--kind', 'option',
                            '--csv'], cwd=BACKTEST, capture_output=True, text=True)
        from io import StringIO
        j = pd.read_csv(StringIO(p.stdout))
        f = j[j.kind.isin(['option_open', 'option_close'])].copy()
        mm = f.rule.fillna('').str.extract(RULE)
        f['mid'] = pd.to_numeric(mm[2])
        f['fillpx'] = pd.to_numeric(mm[1])
        f = f[f.mid.notna()]
        f['spread_cost'] = (f.fillpx - f.mid).abs() * f.qty.abs() * 100
        f['premium_mid'] = f.mid * f.qty.abs() * 100
        f['y'] = f.date.str[:4]
        g = f.groupby('y').agg(fills=('spread_cost', 'size'), spread_cost=('spread_cost', 'sum'),
                               premium_at_mid=('premium_mid', 'sum'))
        g['spread_pct_of_mid'] = g.spread_cost / g.premium_at_mid
        g['months'] = [len([m for m in pd.period_range(f'{y}-01', f'{y}-12', freq='M').strftime('%Y-%m')
                            if m not in EXCLUDED]) for y in g.index]
        g['spread_cost_per_month'] = g.spread_cost / g.months
        g.insert(0, 'run', n)
        rows.append(g.reset_index())
        o = f[f.kind == 'option_open']
        vol = o.evidence.map(lambda e: json.loads(e).get('volume') if isinstance(e, str) else None)
        zv.append({'run': n, 'entry_fills': len(o), 'zero_volume_fills': int((vol.fillna(0) == 0).sum()),
                   'unmatched_rows': int(j.kind.isin(['option_open', 'option_close']).sum() - len(f))})
    pd.concat(rows).to_csv(HERE / 'spread_by_year.csv', index=False, float_format='%.4f')
    pd.DataFrame(zv).to_csv(HERE / 'zero_volume_fills.csv', index=False)
    print(pd.concat(rows).round(3).to_string(index=False))
    print(pd.DataFrame(zv).to_string(index=False))


def all_(rundir):
    runs = load(rundir)
    vs, ms = [], []
    for n, (sub, p, _) in runs.items():
        s, m = summarize(n, sub, p)
        vs.append(s)
        m.insert(1, 'phase', sub)
        ms.append(m)
    v = pd.DataFrame(vs)
    v.to_csv(HERE / 'variants.csv', index=False, float_format='%.4f')
    pd.concat(ms).to_csv(HERE / 'monthly.csv', index=False, float_format='%.2f')
    pk = json.loads((HERE / 'pick.json').read_text())
    keep = {'HOLDOUT_16_base', f"HOLDOUT_{pk['delta']:02d}_{pk['variant']}"}
    trs = []
    for n in keep:
        if n in runs:
            t = pd.DataFrame(runs[n][1]['trades'])
            t.insert(0, 'run', n)
            trs.append(t)
    cols = ['run', 'id', 'entry_date', 'exit_date', 'expiration', 'contracts', 'legs', 'qty', 'dte', 'delta', 'iv',
            'entry_S', 'exit_S', 'entry_premium', 'exit_cost', 'fees', 'pnl', 'exit_reason', 'days_held',
            'margin_at_entry', 'roll_chain', 'roll_n', 'entry_reason', 'strike_changed']
    t = pd.concat(trs)
    t[[c for c in cols if c in t.columns]].to_csv(HERE / 'trades.csv', index=False, float_format='%.4f')
    # round 1 model vs real quotes, base 16
    if 'R1CMP_16_base' in runs:
        r1 = pd.read_csv(HERE.parent / 'spx_put_income' / 'monthly.csv')
        r1 = r1[(r1.engine == 'B') & (r1.schedule == 'S1') & (r1.pm_move == 0.15) & (r1.window == 'HOLDOUT')
                & (r1.delta == 16)][['month', 'net', 'mtm', 'gross', 'peak_margin']]
        r1.columns = ['month', 'model_net', 'model_econ', 'model_gross', 'model_margin_peak']
        rq = pd.concat(ms)
        rq = rq[(rq.run == 'R1CMP_16_base')][['month', 'net', 'econ', 'gross_premium', 'margin_peak', 'excluded']]
        cmp = rq.merge(r1, on='month')
        cmp.to_csv(HERE / 'r1_compare.csv', index=False, float_format='%.2f')
        c = cmp[cmp.excluded == 0]
        print('R1 compare months', len(c), 'real net mean', round(c.net.mean()), 'model', round(c.model_net.mean()),
              'corr net', round(c.net.corr(c.model_net), 3), 'corr econ', round(c.econ.corr(c.model_econ), 3),
              'MAE net', round((c.net - c.model_net).abs().mean()))
        print(c[c.month.isin(['2018-02', '2018-03', '2018-10', '2018-12', '2020-02', '2020-03', '2020-04',
                              '2022-05', '2022-09'])].round(0).to_string(index=False))
    cols = ['run', 'months', 'net_mean', 'net_med', 'cash_mean', 'econ_mean', 'p10k', 'p15k', 't12_p10k', 't12_p15k',
            'worst_month', 'worst_month_at', 'max_dd', 'margin_calls', 'max_bp_util', 'spread_paid', 'ok']
    print(v[cols].round(3).to_string(index=False))


if __name__ == '__main__':
    {'pick': pick, 'journal': journal, 'all': all_}[sys.argv[2]](sys.argv[1])
