"""Walkthrough datasets for the naked put vs put credit spread study (research/undefined_vs_defined_risk).

    .venv/bin/python research/walkthrough/export_udr.py OUTDIR

Reads the study's committed variants.csv and stress.csv (report.py output) and writes OUTDIR/udr_core.json and
OUTDIR/udr_selloffs.json = {rows, meta}. Nothing is computed here beyond reshaping, labels and rounding.
"""
import csv
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
STUDY = REPO / 'research/undefined_vs_defined_risk'
OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
SELF = Path(__file__).read_text()

SIZING = {'fixed': 'Same contracts (2 per entry)', 'bp_pm': 'Same PM buying power',
          'bp_regt': 'Same Reg-T buying power'}
STRUCT = {'naked': 'Naked put', 'w02': 'Spread, 2Δ wing', 'w05': 'Spread, 5Δ wing', 'w10': 'Spread, 10Δ wing'}
ERA = {'ERA1': '2010-2017', 'ERA2': '2018-2023'}
MONTH = {'2010-05': 'May 2010', '2011-08': 'Aug 2011', '2015-08': 'Aug 2015', '2018-02': 'Feb 2018',
         '2018-12': 'Dec 2018', '2020-03': 'Mar 2020', '2022-06': 'Jun 2022'}


def write(ds_id, rows, inputs):
    meta = [{'label': 'export_udr.py', 'value': SELF, 'type': 'code', 'lang': 'python'}]
    meta += [{'label': k, 'value': v} for k, v in inputs]
    (OUT / f'{ds_id}.json').write_text(json.dumps({'rows': rows, 'meta': meta}, ensure_ascii=False, indent=1))
    print(ds_id, len(rows))


var = list(csv.DictReader((STUDY / 'variants.csv').open()))
snap = sorted({r['lake_snapshot'] for r in var})
inp = [('Input', 'research/undefined_vs_defined_risk/variants.csv (report.py; Optlab on real SPX bid/ask 2010-2023)'),
       ('Lake', 'lake snapshot ' + ', '.join(snap))]
rows = []
for r in var:
    if r['group'] != 'CORE' or r['sizing'] not in SIZING:
        continue
    rows.append({'sizing': SIZING[r['sizing']], 'era': ERA[r['era']], 'structure': STRUCT[r['struct']],
                 'options_pnl': round(float(r['options_pnl'])), 'max_dd': round(float(r['max_dd_usd'])),
                 'cvar5_month': round(float(r['cvar5_month_econ'])), 'worst_month': round(float(r['worst_month_econ'])),
                 'pnl_over_dd': round(float(r['pnl_over_dd']), 2),
                 'short_notional_x': round(float(r['avg_short_notional_x']), 2),
                 'friction_pct': round(float(r['friction_pct']), 1), 'trades': int(r['trades'])})
order = {v: i for i, v in enumerate(list(SIZING.values()) + list(ERA.values()) + list(STRUCT.values()))}
rows.sort(key=lambda x: (order[x['sizing']], order[x['era']], order[x['structure']]))
write('udr_core', rows, inp)

inp = [('Input', 'research/undefined_vs_defined_risk/stress.csv (report.py: month-end equity change, 16Δ core runs)'),
       ('Lake', 'lake snapshot ' + ', '.join(snap))]
rows = [{'month': MONTH[r['month']], 'structure': STRUCT[r['struct']], 'pnl': round(float(r['pnl'])),
         'contracts_per_entry': float(r['contracts_per_entry'])}
        for r in csv.DictReader((STUDY / 'stress.csv').open()) if r['sizing'] == 'bp_pm' and r['month'] != '2018-02']
rows.sort(key=lambda x: (list(MONTH.values()).index(x['month']), list(STRUCT.values()).index(x['structure'])))
write('udr_selloffs', rows, inp)
