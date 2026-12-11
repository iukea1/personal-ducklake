"""Walkthrough datasets for the studies finished on 2026-12-06/07: SPX put paycheck (round 6), AI-infrastructure credit
and bond-market stress on AI stocks.

    .venv/bin/python research/walkthrough/export_round6.py OUTDIR REPORTDIR

REPORTDIR holds the stdout of the two lake-SQL studies' reports, run from the repo (read-only, prod lake):
    .venv/bin/python research/ai_infra_credit/report.py --no-csv > REPORTDIR/ai_infra_credit.txt
    .venv/bin/python research/bond_stress_ai/report.py           > REPORTDIR/bond_stress_ai.txt   (rewrites betas.csv)
The paycheck study is read from its committed CSVs (research/spx_put_paycheck/paycheck.csv, smallest.csv,
historical.csv). Nothing is computed here beyond reshaping, labels and units (group means are a dash.calc on the page).
"""
import csv
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT, REP = Path(sys.argv[1]), Path(sys.argv[2])
OUT.mkdir(parents=True, exist_ok=True)
SELF = Path(__file__).read_text()


def write(ds_id, rows, inputs):
    meta = [{'label': 'export_round6.py', 'value': SELF, 'type': 'code', 'lang': 'python'}]
    meta += [{'label': k, 'value': v} for k, v in inputs]
    (OUT / f'{ds_id}.json').write_text(json.dumps({'rows': rows, 'meta': meta}, ensure_ascii=False, indent=1))
    print(ds_id, len(rows))


def num(v):
    v = v.strip().replace('−', '-').replace('%', '').replace('x', '')
    try:
        return float(v)
    except ValueError:
        return None


def pipe_table(text, title):
    """The markdown table under the '### <title...>' heading -> list of dicts (cells as text)."""
    lines = text.splitlines()
    i = next(k for k, l in enumerate(lines) if l.startswith('### ' + title))
    rows, head = [], None
    for l in lines[i + 1:]:
        if not l.startswith('|'):
            if head:
                break
            continue
        cells = [c.strip() for c in l.strip('|').split('|')]
        if head is None:
            head = cells
        elif not set(cells[0]) <= set('-'):
            rows.append(dict(zip(head, cells)))
    return rows


def tsv_block(text, header_start):
    lines = text.splitlines()
    i = next(k for k, l in enumerate(lines) if l.startswith(header_start))
    head, rows = lines[i].split('\t'), []
    for l in lines[i + 1:]:
        cells = l.split('\t')
        if len(cells) != len(head):
            break
        rows.append({h: (num(c) if num(c) is not None else c) for h, c in zip(head, cells)})
    return rows


# ---- SPX put paycheck (round 6) ----
P = REPO / 'research/spx_put_paycheck'
inp = [('Input', 'research/spx_put_paycheck/paycheck.csv, smallest.csv, historical.csv (paycheck.py; Optlab runs on lake snapshot 68905)')]
SER = {'base16_grid': 'Put book (16Δ base, headline)', 'rollstop16_grid': 'Roll + 2× stop (not chosen in advance)',
       'spx': 'S&P 500', 's6040': '60/40', 'tbill': 'T-bills'}
ACC = {1000000: '$1.0M', 1500000: '$1.5M', 2000000: '$2.0M', 2500000: '$2.5M', 3000000: '$3.0M'}
rows = []
for r in csv.DictReader((P / 'paycheck.csv').open()):
    if r['series'] in SER and r['variant'] == 'fixed':
        rows.append({'series': SER[r['series']], 'horizon': f"{r['horizon_years']} years", 'account': ACC[int(r['account'])],
                     'p_ok_pct': round(100 * float(r['p_ok']), 1), 'p_dd40_pct': round(100 * float(r['p_dd40']), 1),
                     'p_paid_all_pct': round(100 * float(r['p_paid_all']), 1),
                     'median_end': round(float(r['median_end'])), 'passes': r['passes'] == 'True'})
write('pay_bars', rows, inp)
rows = []
for r in csv.DictReader((P / 'smallest.csv').open()):
    if r['series'] in SER and r['variant'] in ('fixed', 'aftertax'):
        v = r['smallest_passing_account']
        rows.append({'series': SER[r['series']], 'horizon': f"{r['horizon_years']} years",
                     'variant': 'before tax' if r['variant'] == 'fixed' else 'after tax',
                     'smallest': ACC[int(float(v))] if v else 'none up to $3.0M'})
write('pay_smallest', rows, inp)
rows = []
for r in csv.DictReader((P / 'historical.csv').open()):
    if r['series'] in ('base16_grid', 'spx', 's6040', 'tbill'):
        rows.append({'series': SER[r['series']], 'account': ACC[int(r['account'])], 'paid_all': r['paid_all'] == 'True',
                     'end_equity': int(float(r['end_equity'])), 'low_equity': int(float(r['low_equity'])),
                     'max_dd_pct': round(100 * float(r['max_dd']), 1)})
write('pay_real', rows, inp)

# ---- AI-infrastructure credit ----
t = (REP / 'ai_infra_credit.txt').read_text()
inp = [('Input', 'research/ai_infra_credit/report.py --no-csv output, as of 2026-12-03 (rerun 2026-12-07)'),
       ('Input', 'research/ai_infra_credit/summary.csv (flags and ratios)')]
flags = {r['symbol']: r for r in csv.DictReader((REPO / 'research/ai_infra_credit/summary.csv').open())}
GRP = {'dc_host': 'Miners → AI hosts', 'neocloud': 'Neocloud', 'dc_reit': 'Data-center REIT', 'power_cooling': 'Power & cooling',
       'hyperscaler': 'Hyperscalers', 'hardware': 'Hardware'}
write('aic_scores', [{'symbol': r['Symbol'], 'group': GRP[r['Group']], 'flag': flags[r['Symbol']]['flag'],
                      'balance_sheet': num(r['Balance-sheet score']), 'option_fear': num(r['Option-fear score'])}
                     for r in pipe_table(t, 'Scores')], inp)
m = re.search(r'Names with both scores: (\d+).*?Spearman rho = ([\d.]+), one-sided permutation p = ([\d.]+)', t)
under = re.search(r'risk the options may under-price\): (.*)', t).group(1).strip()
fear = re.search(r'fear without leverage\): (.*)', t).group(1).strip()
write('aic_h1', [{'names': int(m.group(1)), 'rho': float(m.group(2)), 'p': float(m.group(3)),
                  'underpriced': under, 'fear_without_leverage': fear}], inp)
rows = []
for r in pipe_table(t, 'Balance sheet and default risk'):
    if r['Flag'].startswith(('high', 'elevated')):
        rows.append({'symbol': r['Symbol'], 'group': GRP[r['Group']], 'flag': r['Flag'], 'hits': r['Hits'],
                     'merton_pd_pct': num(r['Merton PD (iv)']), 'z2': num(r["Z''"]),
                     'nd_ebitda': r['Net debt / EBITDA'], 'coverage': r['EBITDA / interest']})
write('aic_flags', rows, inp)

# ---- Bond-market stress and AI stocks ----
t = (REP / 'bond_stress_ai.txt').read_text()
inp = [('Input', 'research/bond_stress_ai/report.py output, weekly data 2016-01-08 .. 2026-11-27 (rerun 2026-12-07)')]
BG = {'all_ai': 'All AI', 'levered_high': 'Levered (high flag)', 'cash_rich_low': 'Cash-rich (low flag)',
      'dc_host': 'Miners → AI hosts', 'hardware': 'Hardware', 'hyperscaler': 'Hyperscalers',
      'power_cooling': 'Power & cooling', 'neocloud': 'Neocloud', 'dc_reit': 'Data-center REITs'}
write('bsa_stress', [{'group': BG[r['grp']], 'era': r['era'], 'weeks': int(r['stress_weeks']),
                      'hy_stress_pct': r['avg_hy_stress_pct'], 'spy_pct': r['spy_pct'], 'group_pct': r['grp_pct'],
                      'vs_spy_pp': r['grp_minus_spy_pct']}
                     for r in tsv_block(t, 'grp\tera\tstress_weeks')], inp)
write('bsa_weeks', [{'week': r['week_end'], 'hy_stress_pct': r['hy_stress_pct'], 'spy_pct': r['spy_pct'],
                     'all_ai_pct': r['all_ai_pct']} for r in tsv_block(t, 'week_end\thy_stress_pct')], inp)
rows = []
for r in pipe_table(t, 'Part A: weekly factor betas'):
    cb = re.match(r'([+-][\d.]+) \(([+-][\d.]+)\)', r['Credit beta: % per 1% HY stress'])
    rb = re.match(r'([+-][\d.]+) \(([+-][\d.]+)\)', r['Rate beta: % per +10 bp 10y'])
    rows.append({'group': BG[r['Group']], 'window': r['Window'], 'weeks': int(r['Weeks']), 'market_beta': num(r['Market beta']),
                 'credit_beta': float(cb.group(1)), 'credit_t': float(cb.group(2)),
                 'rate_beta': float(rb.group(1)), 'rate_t': float(rb.group(2))})
write('bsa_betas', rows, inp)
write('bsa_next', [{'window': r['Window'], 'horizon': r['Horizon'], 'stressed_weeks': int(r['Stressed weeks']),
                    'after_stress_pct': num(r['After stress']), 'otherwise_pct': num(r['Otherwise']),
                    'diff_pp': num(r['Difference']), 'nw_t': num(r['NW t']), 'cell': r['Cell']}
                   for r in pipe_table(t, 'Part B: all-AI') if r['Signal'] == 'credit'], inp)
