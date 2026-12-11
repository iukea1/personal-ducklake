"""Write configs/spec_all.json from PLAN.md's grid. Rerunning it rewrites the same file."""
import json
from pathlib import Path

C = Path(__file__).resolve().parent / 'configs'
ERAS = {'ERA1': ['2010-01-04', '2017-12-29'], 'ERA2': ['2018-01-02', '2023-12-29']}
STRUCT = {
    'naked': {'options.structure': 'Short put'},
    'w10': {'options.structure': 'Put credit spread', 'options.wing_delta': 0.10},
    'w05': {'options.structure': 'Put credit spread', 'options.wing_delta': 0.05},
    'w02': {'options.structure': 'Put credit spread', 'options.wing_delta': 0.02},
}
SIZING = {
    'fixed': {'options.sizing': 'fixed', 'options.fixed_qty': 2},
    'bp_pm': {'options.sizing': 'bp_pct', 'options.bp_pct': 0.08, 'options.max_bp_util': 0.35},
    'bp_regt': {'options.sizing': 'bp_pct', 'options.bp_pct': 0.08, 'options.max_bp_util': 0.35,
                'options.margin_model': 'reg_t', 'options.pm_grid': None},
    'risk': {'options.sizing': 'risk_pct', 'options.risk_pct': 0.02},
}
HOLD = {'options.take_profit_pct': None, 'options.exit_at_dte': None}


def run(group, era, struct, sizing, delta=16, extra=None):
    s = {'options.put_delta': delta / 100, 'options.max_delta_miss': round(max(0.02, 0.25 * delta / 100), 4),
         **STRUCT[struct], **SIZING[sizing], **(extra or {})}
    return {'name': f'{group}_{era}_{sizing}_{struct}_{delta:02d}', 'window': ERAS[era], 'set': s}


if __name__ == '__main__':
    runs = [run('CORE', e, st, sz) for e in ERAS for sz in SIZING for st in STRUCT]
    runs += [run('D30', e, st, sz, 30) for e in ERAS for sz in ('fixed', 'bp_pm') for st in STRUCT]
    runs += [run('HOLD', e, st, sz, 16, HOLD) for e in ERAS for sz in ('fixed', 'bp_pm') for st in STRUCT]
    (C / 'spec_all.json').write_text(json.dumps({'base': 'base.json', 'runs': runs}, indent=1) + '\n')
    print(len(runs), 'runs')
