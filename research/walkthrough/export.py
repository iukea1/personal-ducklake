"""Build the datasets of the visual research walkthrough (a claude.ai dashboard artifact) from the studies' outputs.

    python3 export.py REPO OUTDIR REPORTDIR

REPORTDIR holds the stdout of each lake-SQL study's report, run from REPO (read-only, prod lake):
    .venv/bin/python research/insider_clusters/report.py   > REPORTDIR/insider_clusters.txt
    .venv/bin/python research/premium_iv_filters/report.py > REPORTDIR/premium_iv_filters.txt
    .venv/bin/python research/earnings_in_life/report.py   > REPORTDIR/earnings_in_life.txt
    .venv/bin/python research/jump_rule_audit/report.py    > REPORTDIR/jump_rule_audit.txt
    .venv/bin/python research/exdiv_assignment/report.py   > REPORTDIR/exdiv_assignment.txt
The SPX put-income study is read from its own CSVs (research/spx_put_income/summary.csv, monthly.csv).
The short-put study ran on Optlab; its numbers come from the tables in research/short_put_robustness/README.md.
Each dataset is written as OUTDIR/<id>.json = {rows, meta}; nothing is computed here beyond reshaping and units.
"""
import json
import re
import sys
from pathlib import Path

REPO, OUT, REP = (Path(a) for a in sys.argv[1:4])
OUT.mkdir(parents=True, exist_ok=True)
SELF = Path(__file__).read_text()


def table_list(path):
    """'### title' blocks of tab-separated rows -> [(title, [dict])] in report order; numbers become floats."""
    out, title, head = [], None, None
    for line in path.read_text().splitlines():
        if line.startswith('### '):
            title, head = line[4:].strip(), None
            out.append((title, []))
        elif title is None or not line.strip() or line.startswith('-- '):
            continue
        elif head is None:
            head = line.split('\t')
        else:
            cells = line.split('\t')
            if len(cells) != len(head):   # free-text lines a report prints after a table ('PICK ...', 'VERDICT ...')
                continue
            row = {}
            for k, v in zip(head, cells):
                try:
                    row[k] = float(v)
                except ValueError:
                    row[k] = v
            out[-1][1].append(row)
    return out


def tables(path):
    """Same as table_list, as {title: rows} (titles that repeat keep their first block)."""
    d = {}
    for k, v in table_list(path):
        d.setdefault(k, v)
    return d


def pick(tabs, prefix):
    hits = [t for t in tabs if t.startswith(prefix)]
    assert len(hits) == 1, (prefix, hits)
    return tabs[hits[0]]


def snapshot(path):
    m = re.search(r'lake snapshot (\d+) \(([^)]+)\)', path.read_text())
    return f'lake snapshot {m.group(1)} ({m.group(2)[:16]} UTC)' if m else 'lake snapshot not printed by this report'


def write(ds_id, rows, inputs):
    meta = [{'label': 'export.py', 'value': SELF, 'type': 'code', 'lang': 'python'}]
    meta += [{'label': k, 'value': v} for k, v in inputs]
    (OUT / f'{ds_id}.json').write_text(json.dumps({'rows': rows, 'meta': meta}, ensure_ascii=False, indent=1))
    print(ds_id, len(rows))


# ---- index of studies (text from docs/RESEARCH.md and each study README) ----
STUDIES = [
    {'order': 1, 'study': 'Insider cluster buys', 'kind': 'Signal (lake SQL)',
     'question': 'Do insider cluster or large purchases predict tradable abnormal returns at the lake\'s latency?',
     'verdict': 'No', 'decision': 'Keep the quarterly insider_bulk cadence; no weekly refresh for signal use',
     'folder': 'research/insider_clusters/', 'section': 'insider'},
    {'order': 2, 'study': 'SPY/SPX short put robustness', 'kind': 'Strategy (Optlab)',
     'question': 'Does any filter make the best saved short put robustly better, net of the T-bill?',
     'verdict': 'No', 'decision': 'Don\'t promote a short-put rule; Optlab now reports sharpe_excess and options_pnl',
     'folder': 'research/short_put_robustness/', 'section': 'shortput'},
    {'order': 3, 'study': 'IV filters for the premium screener', 'kind': 'Signal (lake SQL)',
     'question': 'Do 30-delta / 30-DTE short options keep more of their premium when IV is rich?',
     'verdict': 'No', 'decision': 'The screener keeps its yield ordering',
     'folder': 'research/premium_iv_filters/', 'section': 'ivfilters'},
    {'order': 4, 'study': 'Earnings inside a short option\'s life', 'kind': 'Signal (lake SQL)',
     'question': 'Should the screener drop or prefer expirations that span earnings?',
     'verdict': 'Not decided', 'decision': 'Flag only; recheck calls on data after 2026-12-04',
     'folder': 'research/earnings_in_life/', 'section': 'earnings'},
    {'order': 5, 'study': 'Suspect-jump rule audit', 'kind': 'Data quality (lake SQL)',
     'question': 'How often is a daily move above 45% that return_tr_clean zeroes a real move rather than a bad print?',
     'verdict': 'Tighten', 'decision': 'Keep zeroing; list the real-looking days so backtests can opt in',
     'folder': 'research/jump_rule_audit/', 'section': 'jumps'},
    {'order': 6, 'study': 'Ex-dividend early assignment', 'kind': 'Signal (lake SQL)',
     'question': 'How often is a screener covered call worth exercising early the day before an ex-dividend date?',
     'verdict': 'Act (narrowly)', 'decision': 'Flag covered calls at risk of early assignment before ex-dividend dates',
     'folder': 'research/exdiv_assignment/', 'section': 'exdiv'},
    {'order': 7, 'study': '$1M portfolio-margin SPX put income', 'kind': 'Strategy (model + real bid/ask, 4 rounds)',
     'question': 'Can a $1M PM account selling ~45 DTE SPX puts (4-32 delta, up to 35% of buying power) net $10-15k a month?',
     'verdict': 'No', 'decision': 'Plan on about $5-6k a month per $1M on real prices; a 5-year $10k average happens 3-6% of the time, and needs about $1.8M. As a fixed $10k paycheck: see study 10',
     'folder': 'research/spx_put_income/', 'section': 'spxincome'},
    {'order': 8, 'study': 'SPX put defense rules (real prices)', 'kind': 'Strategy (real prices + model stress)',
     'question': 'Do profit-taking, stops, entry filters, spreads, martingale or the 21-DTE roll make $10-15k a month likely?',
     'verdict': 'No', 'decision': 'Best rules add $1-2k a month on real prices; martingale and rolling carry the crash tail',
     'folder': 'research/spx_put_defense/', 'section': 'spxdefense'},
    {'order': 9, 'study': 'Naked put vs put credit spread', 'kind': 'Strategy (Optlab, real bid/ask)',
     'question': 'Is a naked short put less risky than a put credit spread? 16-delta SPX puts, 2010-2023, four ways of sizing',
     'verdict': 'Depends on sizing', 'decision': 'Keep naked puts when sizing by PM buying power; spreads cut risk only at the same contract count, with a wide wing',
     'folder': 'research/undefined_vs_defined_risk/', 'section': 'udrisk'},
    {'order': 10, 'study': 'SPX put paycheck ($10k a month taken out)', 'kind': 'Strategy (Optlab real bid/ask + daily bootstrap, round 6)',
     'question': 'How much capital does a fixed $10k monthly withdrawal from the SPX put book need to survive 5 and 10 years, and does it beat the S&P 500 with the same withdrawals?',
     'verdict': 'No', 'decision': 'No account up to $3M passes the pre-registered bars for the base rule (about half of 10-year paths fall 40%+); a 60/40 portfolio passes at $2.0M',
     'folder': 'research/spx_put_paycheck/', 'section': 'paycheck'},
    {'order': 11, 'study': 'AI-infrastructure credit risk', 'kind': 'Signal (lake SQL)',
     'question': 'Which AI-infrastructure growth names carry real default risk, and does the option market price it?',
     'verdict': 'Act', 'decision': 'Exclude or cap short puts on the high-risk names, size elevated ones down; build the issuer credit gold table',
     'folder': 'research/ai_infra_credit/', 'section': 'aicredit'},
    {'order': 12, 'study': 'Bond-market stress and AI stocks', 'kind': 'Signal (lake SQL)',
     'question': 'Do AI stocks fall more than their market beta when credit or rates crack, and does credit stress predict the next month?',
     'verdict': 'No', 'decision': 'No bond-stress guard rail for short puts on AI names; size levered AI names for their market beta',
     'folder': 'research/bond_stress_ai/', 'section': 'bondstress'},
]
write('studies', STUDIES, [('Input', 'docs/RESEARCH.md study table and each research/<study>/README.md (2026-12-07)')])

# ---- insider clusters ----
p = REP / 'insider_clusters.txt'
t = tables(p)
inp = [('Input', 'research/insider_clusters/report.py output'), ('Lake', snapshot(p))]
HOR = {21.0: '1 month', 63.0: '3 months', 126.0: '6 months'}
KIND = {'cluster': 'Cluster buys', 'large_buy': 'Large single buys', 'placebo': 'Placebo (random dates)'}
rows = [{'horizon': HOR[r['h']], 'series': KIND[r['kind']], 'mean_pct': r['mean_pct'], 'n': int(r['n']),
         't_month': r['t_cl_month']}
        for r in pick(t, 'MAIN: abnormal return vs SPY') if r['kind'] in KIND]
write('insider_returns', rows, inp)
rows = [{'kind': KIND[r['kind']], 'horizon': HOR[r['h']], 'event_pct': r['mean_pct'], 'placebo_pct': r['placebo_pct'],
         'diff_pp': r['diff_pct'], 't_diff': r['t_diff']}
        for r in pick(t, 'Difference vs same-stock random-date placebo') if r['kind'] in KIND]
write('insider_vs_placebo', rows, inp)
rows = []
for comp, prefix in (('Overnight gap', 'Of which: overnight gap'), ('Entry day', 'Of which: entry-day open')):
    for r in pick(t, prefix):
        if r['kind'] in KIND:
            rows.append({'component': comp, 'series': KIND[r['kind']], 'mean_pct': r['mean_pct'],
                         't_month': r['t_cl_month'], 'n': int(r['n'])})
write('insider_gap', rows, inp)
lat = pick(t, 'Data latency')[0]
p10, p50, p90 = json.loads(lat['delay_p10_p50_p90'])
write('insider_latency', [{'filings': int(lat['filings']), 'p10_days': p10, 'median_days': p50, 'p90_days': p90}], inp)

# ---- short put robustness (README tables) ----
md = (REPO / 'research/short_put_robustness/README.md').read_text()
inp = [('Input', 'research/short_put_robustness/README.md §2 and §5 (Optlab runs, lake snapshots 65016-65075)')]


def md_rows(after_header):
    lines = md.split(after_header, 1)[1].splitlines()[2:]
    rows = []
    for ln in lines:
        if not ln.startswith('|'):
            break
        rows.append([c.strip().strip('*').strip() for c in ln.strip('|').split('|')])
    return rows


def num(s):
    s = s.replace('$', '').replace(',', '').replace('%', '').replace('−', '-').replace('*', '').strip()
    try:
        return float(s)
    except ValueError:
        return None


rows = []
for c in md_rows('| variant | trades | total ret |'):
    label = c[0]
    rows.append({'variant': label, 'trades': int(num(c[1])), 'total_ret_pct': num(c[2]), 'max_dd_pct': num(c[4]),
                 'sharpe_rf': num(c[5]), 'options_pnl': num(c[8]), 'baseline': label.startswith('B0')})
write('sp_variants', rows, inp)
rows = []
for c in md_rows('| rule | Sharpe (rf) train → test |'):
    tr, te = (num(x) for x in c[1].split('→'))
    ptr, pte = (num(x) for x in c[2].split('→'))
    rows.append({'rule': c[0], 'window': 'TRAIN', 'sharpe_rf': tr, 'options_pnl': ptr})
    rows.append({'rule': c[0], 'window': 'TEST', 'sharpe_rf': te, 'options_pnl': pte})
for c in md_rows('| run | trades | total ret | CAGR |'):
    if c[0].startswith('SPY buy & hold'):
        rows.append({'rule': 'SPY buy & hold', 'window': 'TEST', 'sharpe_rf': num(c[5]), 'options_pnl': None})
write('sp_train_test', rows, inp)

# ---- IV filters ----
p = REP / 'premium_iv_filters.txt'
t = tables(p)
inp = [('Input', 'research/premium_iv_filters/report.py output'), ('Lake', snapshot(p))]
KN = {'C': 'Calls', 'P': 'Puts'}
FEAT = {'iv30': 'IV level (iv30)', 'iv_pct_252': 'IV percentile (1y)', 'iv_rank_252': 'IV rank (1y)',
        'iv_rv': 'IV / realized vol (20d)'}
rows = []
for r in pick(t, 'TRAIN selection'):
    f, k = r['grp'].split()
    rows.append({'feature': FEAT[f], 'kind': KN[k], 'diff_pp': r['diff_pp'], 't_month': r['t_month'],
                 'n': int(r['n_top'] + r['n_bot'])})
write('iv_train_select', rows, inp)
rows = []
blocks = table_list(p)
for f in ('iv30', 'iv_pct_252'):
    for win in ('TRAIN', 'HOLDOUT'):
        # each feature's real block is followed by its own placebo block (titles repeat per feature)
        i = next(j for j, (title, _) in enumerate(blocks) if title.startswith(f'{win}: {f}, top - bottom'))
        assert blocks[i + 1][0].startswith(f'{win} placebo: same stock'), blocks[i + 1][0]
        for test, (_, block) in (('Real feature', blocks[i]), ('Placebo feature', blocks[i + 1])):
            for r in block:
                rows.append({'feature': FEAT[f], 'kind': KN[r['grp']], 'window': win, 'test': test,
                             'series': f'{win} · {test.split()[0].lower()}', 'diff_pp': r['diff_pp'],
                             't_month': r['t_month']})
write('iv_tests', rows, inp)
rows = [{'window': r['win'], 'kind': KN[r['kind']], 'n': int(r['n']), 'capture_pct': r['capture_pct'],
         'median_pct': r['capture_med_pct'], 't_month': r['t_month'], 'win_pct': r['win_pct'],
         'worst_pct': r['worst_capture_pct']}
        for r in pick(t, 'Unfiltered rule')]
write('iv_unfiltered', rows, inp)

# ---- earnings in life ----
p = REP / 'earnings_in_life.txt'
t = tables(p)
inp = [('Input', 'research/earnings_in_life/report.py output'), ('Lake', snapshot(p))]
rows = []
for win in ('TRAIN', 'HOLDOUT'):
    for test, prefix in (('Real earnings', f'{win}: in-life minus other'), ('Placebo dates', f'{win} placebo: fake')):
        for r in pick(t, prefix):
            rows.append({'kind': KN[r['grp']], 'window': win, 'test': test,
                         'series': f'{win} · {test.split()[0].lower()}', 'diff_pp': r['diff_pp'],
                         't_month': r['t_month'], 'n': int(r['n_top'] + r['n_bot'])})
write('earn_split', rows, inp)
rows = []
for r in pick(t, 'Mechanism: ATM straddle'):
    rows.append({'window': r['win'], 'events': int(r['events']), 'implied_med_pct': r['implied_med_pct'],
                 'realized_med_pct': r['realized_med_pct'], 'gross_bp': r['gross_bp'],
                 'net_bp': r['short_straddle_bp'], 't_month': r['t_month']})
write('earn_straddle', rows, inp)

# ---- suspect-jump rule audit ----
p = REP / 'jump_rule_audit.txt'
t = tables(p)
inp = [('Input', 'research/jump_rule_audit/report.py output'), ('Lake', snapshot(p))]
LAB = {'REAL': 'Real move', 'BAD': 'Spike and revert', 'SPLIT': 'Unrecorded split', 'GAP': 'Gap in history',
       'UNKNOWN': 'No share counts to label'}
rows = [{'window': r['half'], 'label': LAB[r['label']], 'n': int(r['n']), 'pct': r['pct'], 'n_ge_5usd': int(r['n_ge_5usd'])}
        for r in pick(t, 'Labels by half')]
write('jump_labels', rows, inp)
RULE = {'R0': 'R0 · zero every flagged day (today)', 'R1': 'R1 · keep if volume >= 3x median',
        'R2': 'R2 · keep if volume >= 5x median', 'R3': 'R3 · R1 and price >= $5',
        'R4': 'R4 · R1 and raw price really moved'}
rows = []
for win, prefix in (('TRAIN', 'TRAIN: candidate rules'), ('HOLDOUT', 'HOLDOUT: candidate rules')):
    for r in pick(t, prefix):
        rows.append({'window': win, 'rule': RULE[r['rule']], 'recall_pct': r['recall_pct'], 'leak_pct': r['leak_pct'],
                     'n_real': int(r['n_real']), 'n_not_real': int(r['n_not_real'])})
write('jump_rules', rows, inp)
imp = {r['is_penny']: r for r in pick(t, 'Impact, both halves')}
write('jump_impact', [{'price': 'Close >= $5', 'real_days_zeroed': int(imp['False']['real_days'])},
                      {'price': 'Penny (< $5)', 'real_days_zeroed': int(imp['True']['real_days'])}], inp)

# ---- ex-dividend assignment ----
p = REP / 'exdiv_assignment.txt'
t = tables(p)
inp = [('Input', 'research/exdiv_assignment/report.py output'), ('Lake', snapshot(p))]
UNI = {'other': 'HOLDOUT (non-S&P 500)', 'sp500': 'TRAIN (S&P 500)'}
rows = [{'window': UNI[r['universe']], 'calls': int(r['calls']), 'n_exdiv': int(r['n_exdiv']),
         'at_risk_pct': r['at_risk_pct'], 'at_risk_no_stale_pct': r['at_risk_no_stale_pct'], 'n_at_risk': int(r['n_at_risk']),
         'cost_pct_premium': r['cost_pct_premium'], 'drag_pct_all_premium': r['drag_pct_all_premium']}
        for r in pick(t, 'Primary cell')]
write('exdiv_primary', rows, inp)
BUCK = {'1 <0.25%': 'Under 0.25% of spot', '2 0.25-0.5%': '0.25-0.5%', '3 0.5-1%': '0.5-1%', '4 >=1%': '1% or more'}
rows = [{'window': UNI[r['universe']], 'dividend': BUCK[r['div_bucket']], 'n_exdiv': int(r['n_exdiv']),
         'at_risk_pct': r['at_risk_pct']}
        for r in pick(t, 'At-risk calls by dividend yield')]
write('exdiv_buckets', rows, inp)
rows = [{'ticker': r['ticker'], 'n_exdiv': int(r['n_exdiv']), 'at_risk_pct': r['at_risk_pct'], 'n_at_risk': int(r['n_at_risk'])}
        for r in pick(t, 'The 7 holdings')]
write('exdiv_holdings', rows, inp)

# ---- $1M SPX put income (the study's own CSVs) ----
import csv
d = REPO / 'research/spx_put_income'
inp = [('Input', 'research/spx_put_income/summary.csv and monthly.csv (engine B = 2000-2026 model, A = real prices)')]
summ = list(csv.DictReader((d / 'summary.csv').open()))
real = {r['delta']: float(r['net_mean']) for r in summ
        if r['engine'] == 'A' and r['underlying'] == 'SPY' and r['schedule'] == 'S1'}
rows = []
for r in summ:
    if r['engine'] == 'B' and r['schedule'] == 'S1' and float(r['pm_move']) == 0.15 and r['window'] == 'HOLDOUT':
        rows.append({'delta': f"{r['delta']} delta", 'gross_mean': round(float(r['gross_mean'])),
                     'net_mean': round(float(r['net_mean'])), 'net_median': round(float(r['net_med'])),
                     'p10k_pct': round(100 * float(r['p10k']), 1), 'p15k_pct': round(100 * float(r['p15k']), 1),
                     't12_p10k_pct': round(100 * float(r['t12_p10k']), 1), 'worst_month': round(float(r['worst_month'])),
                     'worst_month_at': r['worst_month_at'], 'max_dd': round(float(r['max_dd'])),
                     'peak_margin_pct': round(100 * float(r['peak_margin'])),
                     'real_net_mean': round(real[r['delta']]) if r['delta'] in real else None})
write('spx_cells', rows, inp)
rows = []
for r in csv.DictReader((d / 'monthly.csv').open()):
    if r['engine'] == 'B' and r['schedule'] == 'S1' and float(r['pm_move']) == 0.15 and r['window'] in ('TRAIN', 'HOLDOUT'):
        rows.append({'month': r['month'], 'delta': f"{r['delta']} delta", 'window': r['window'],
                     'net': round(float(r['net'])), 'gross': round(float(r['gross'])), 'vix_avg': float(r['vix_avg'])})
rows.sort(key=lambda x: (int(x['delta'].split()[0]), x['month']))
write('spx_monthly', rows, inp)

# ---- SPX put defense rules (round 2; the study's own CSVs) ----
d = REPO / 'research/spx_put_defense'
inp = [('Input', 'research/spx_put_defense/variants.csv, stress.csv, stress_roll.csv (SPY x10 real prices; stress = model)')]
LBL = {'base': 'Base: take profit 50%, close at 21 DTE', 'tp25': 'Take profit at 25%', 'tp75': 'Take profit at 75%',
       'notp': 'No take-profit (close at 21 DTE)', 'roll21': 'Close and reopen at 21 DTE', 'sl150': 'Stop at 1.5x credit',
       'sl200': 'Stop at 2x credit', 'sl300': 'Stop at 3x credit', 'dstop40': 'Stop at 0.40 delta',
       'dstop50': 'Stop at 0.50 delta', 'dd05': 'Pause after a 5% drawdown', 'dd10': 'Pause after a 10% drawdown',
       'contango': 'Skip when the VIX curve is inverted', 'vixjump': 'Skip after a 20% VIX jump',
       'w05': 'Put spread, 5-delta wing', 'w10': 'Put spread, 10-delta wing', 'mart': 'Martingale (double after a loss)',
       'anti': 'Anti-martingale (halve after a loss)', 'cap35': 'Base at a flat 35% cap (control)',
       'roll21+dd10+vixjump': 'Reopen 21 DTE + 10% pause + VIX jump', 'roll21+sl200+vixjump': 'Reopen 21 DTE + 2x stop + VIX jump',
       'dd10+vixjump': '10% pause + VIX jump', 'sl200+vixjump': '2x stop + VIX jump',
       'uroll': 'Your 21-DTE roll (same strike, ~45 DTE)', 'uroll+dd10': 'Your roll + 10% pause',
       'uroll+mart': 'Your roll + martingale', 'uroll+cap35': 'Your roll at a flat 35% cap'}
var = list(csv.DictReader((d / 'variants.csv').open()))
def rowv(r):
    return {'rule': LBL[r['variant']], 'variant': r['variant'], 'net_mean': round(float(r['net_mean'])),
            'net_median': round(float(r['net_med'])), 'p10k_pct': round(100 * float(r['p10k']), 1),
            'p15k_pct': round(100 * float(r['p15k']), 1), 'max_dd': round(float(r['max_dd'])),
            'worst_month': round(float(r['worst_month'])), 'margin_calls': int(float(r['margin_calls'] or 0))}
rows = [rowv(r) for r in var if r['window'] == 'TRAIN' and r['delta'] == '16' and r['underlying'] == 'SPY'
        and r['variant'] in LBL]
write('def_train', rows, inp)
rows = [rowv(r) for r in var if r['window'] == 'HOLDOUT' and r['delta'] == '16' and r['underlying'] == 'SPY'
        and r['variant'] in LBL]
write('def_holdout', rows, inp)
rows = []
for r in csv.DictReader((d / 'stress_roll.csv').open()):
    if r['kind'] == 'window' and r['delta'] == '16' and r['variant'] == 'uroll':
        rows.append({'crash': {'2008': 'Oct 2008', '2020': 'Mar 2020', '2022': 'May 2022'}[r['window']],
                     'realized': round(float(r['crash_month_net'])), 'cash': round(float(r['crash_month_cash'])),
                     'economic': round(float(r['crash_month_econ'])),
                     'rolled_liability': round(float(r['crash_month_end_rolled_liab']))})
write('def_roll_stress', rows, inp)
rows = []
for r in csv.DictReader((d / 'stress.csv').open()):
    if r['kind'] == 'window' and r['window'] in ('2008', '2020') and r['variant'] in ('base', 'mart', 'anti'):
        rows.append({'crash': {'2008': 'Oct 2008', '2020': 'Mar 2020'}[r['window']], 'rule': LBL[r['variant']],
                     'crash_month_net': round(float(r['crash_month_net'])), 'max_dd': round(float(r['max_dd'])),
                     'margin_calls': int(float(r['margin_calls'] or 0))})
write('def_mart_stress', rows, inp)
