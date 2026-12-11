"""Write the run specs (configs/spec_*.json) from the PLAN.md menu. Rerunning it rewrites the same files."""
import json
from pathlib import Path

C = Path(__file__).resolve().parent / 'configs'
TRAIN, HOLDOUT, R1 = ['2010-01-04', '2017-12-29'], ['2018-01-02', '2023-12-29'], ['2013-01-02', '2023-12-29']
ROLL = {'at_dte': 21, 'when': 'unprofitable', 'target_dte': 45, 'dte_range': [30, 60], 'same_strike': True,
        'max_rolls': 3}
RULES = {
    'base': {},
    'notp': {'options.take_profit_pct': None},
    'tp25': {'options.take_profit_pct': 25.0}, 'tp75': {'options.take_profit_pct': 75.0},
    'sl200': {'options.stop_loss_pct': 100.0}, 'sl300': {'options.stop_loss_pct': 200.0},
    'uroll': {'options.roll': ROLL},
    'uroll+sl200': {'options.roll': ROLL, 'options.stop_loss_pct': 100.0},
    'mart': {'options.after_loss': {'mode': 'martingale', 'factor': 2.0, 'reset': 'win', 'cap_bp': 0.35,
                                    'max_steps': None}},
    'anti': {'options.after_loss': {'mode': 'anti', 'factor': 2.0, 'reset': 'win', 'cap_bp': None, 'max_steps': 3}},
    'cap35': {'options.after_loss': {'mode': 'martingale', 'factor': 1.000001, 'reset': 'win', 'cap_bp': 0.35,
                                     'max_steps': 1}},   # x1 (Optlab needs factor > 1), martingale's 35% ceiling
    'w05': {'options.structure': 'Put credit spread', 'options.wing_mode': 'delta', 'options.wing_delta': 0.05},
    's2': {'options.vix_steps': [[15, 0.10], [20, 0.15], [30, 0.20], [None, 0.25]]},
}
CONTROLS = {'cap35'}
MENU = [r for r in RULES if r != 'base']


def run(rule, d, window, tag, extra=None):
    s = {'options.put_delta': d / 100, 'options.max_delta_miss': round(max(0.02, 0.25 * d / 100), 4), **RULES[rule]}
    s.update(extra or {})
    return {'name': f'{tag}_{d:02d}_{rule}', 'window': window, 'set': s}


def write(name, runs):
    (C / name).write_text(json.dumps({'base': 'base.json', 'runs': runs}, indent=1) + '\n')


if __name__ == '__main__':
    write('spec_train.json', [run('base', d, TRAIN, 'TRAIN') for d in (4, 8, 16, 25, 32)]
          + [run(r, d, TRAIN, 'TRAIN') for d in (8, 16, 32) for r in MENU])
    write('spec_holdout_controls.json', [run('base', d, HOLDOUT, 'HOLDOUT') for d in (4, 8, 16, 25, 32)]
          + [run(r, 16, HOLDOUT, 'HOLDOUT') for r in ('uroll', 'uroll+sl200', 'mart', 'anti', 'cap35', 's2')])
    write('spec_r1.json', [run('base', 16, R1, 'R1CMP')])
    # after report.py ... pick: the pick on HOLDOUT (once) and the exchange-minimum-grid sensitivity
    pk_path = C.parent / 'pick.json'
    if pk_path.exists():
        pk = json.loads(pk_path.read_text())
        write('spec_holdout_pick.json', [run(pk['variant'], pk['delta'], HOLDOUT, 'HOLDOUT')])
        rule_grid = {'options.pm_grid': {}}
        write('spec_sens.json', [run(r, d, w, f'{t}RULEGRID', rule_grid) for t, w in (('TRAIN', TRAIN),
                                                                                    ('HOLDOUT', HOLDOUT))
                                 for r, d in dict.fromkeys([('base', 16), (pk['variant'], pk['delta'])])])
