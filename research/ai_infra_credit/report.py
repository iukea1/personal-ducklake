"""AI-infrastructure credit study: balance-sheet default risk vs what the options price (read-only).

    .venv/bin/python research/ai_infra_credit/report.py                      # as of 2026-12-03, writes summary.csv
    .venv/bin/python research/ai_infra_credit/report.py --as-of 2026-12-03 --ago 2026-09-03 --no-csv

Attaches the prod lake READ_ONLY and sandboxed (research/_lake.py). build.sql builds TEMP tables; this file computes
the ratios, Merton distance to default, flags and the rank test. Plan: PLAN.md; results: README.md.
"""
import argparse
import csv
import math
import random
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research._lake import connect  # noqa: E402

HERE = Path(__file__).resolve().parent
STALE_DAYS = 200      # fundamentals older than this before AS_OF are stale: shown, left out of the rank test
WORST = 999.0         # net debt / EBITDA when EBITDA <= 0 and net debt > 0; coverage when interest is 0


def phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def build(db, as_of, ago):
    sql = (HERE / 'build.sql').read_text().replace('{AS_OF}', as_of).replace('{AGO}', ago)
    for stmt in sql.split(';\n'):
        if all(not ln.strip() or ln.strip().startswith('--') for ln in stmt.splitlines()):
            continue
        t = time.time()
        db.execute(stmt)
        head = next(ln for ln in stmt.splitlines() if ln.strip() and not ln.strip().startswith('--'))
        print(f'-- {head.strip()[:70]} ({time.time() - t:.1f}s)', flush=True)


def rows(db, sql):
    cur = db.execute(sql)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def metrics(r, as_of):
    """Ratios, Altman Z'', Merton PD and the flag for one name (dict in, dict out)."""
    m = {}
    stale = r['p'] is None or (date.fromisoformat(as_of) - r['p']).days > STALE_DAYS
    m['stale'] = stale
    ann = 365.0 / r['days'] if r['days'] else None
    debt = (r['debt_core'] or 0.0) + (0.0 if r['incl_leases'] else (r['fin_lease'] or 0.0))
    cash = (r['cash'] or 0.0) + (r['sti'] or 0.0)
    m['debt'], m['cash'], m['net_debt'] = debt, cash, debt - cash
    m['rev_growth'] = (r['revenue'] / r['revenue_prior'] - 1) if r['revenue'] and r['revenue_prior'] else None
    ebit = r['op_inc'] if r['op_inc'] is not None else (
        r['pretax'] + (r['interest'] or 0) if r['pretax'] is not None else None)
    interest = r['interest'] if r['interest'] is not None else r['interest_paid']
    m['ebitda'] = (ebit + (r['da'] or 0.0)) * ann if ebit is not None and ann else None
    m['interest_ann'] = interest * ann if interest is not None and ann else None
    m['interest_q4'] = r['interest_q'] * 4 if r['interest_q'] else None
    if m['ebitda'] is None:
        m['nd_ebitda'] = None
    elif m['ebitda'] > 0:
        m['nd_ebitda'] = m['net_debt'] / m['ebitda']
    else:
        m['nd_ebitda'] = WORST if m['net_debt'] > 0 else -1.0
    if m['ebitda'] is None:
        m['coverage'] = None
    elif m['interest_ann'] is None and debt > 0:
        m['coverage'] = None          # debt but no interest tag: unknown, not infinite
    elif not m['interest_ann'] or m['interest_ann'] <= 0:
        m['coverage'] = WORST if debt <= 0 or m['ebitda'] > 0 else -WORST
    else:
        m['coverage'] = m['ebitda'] / m['interest_ann']
    m['fcf_debt'] = ((r['ocf'] - (r['capex'] or 0)) * ann / debt) if r['ocf'] is not None and ann and debt > 0 else None
    due = r['due_12m'] if r['due_12m'] is not None else r['debt_current']
    m['due_12m'] = due
    m['due_cash'] = (due / cash) if due is not None and cash > 0 else None
    if None not in (r['assets'], r['assets_cur'], r['liab_cur'], r['re'], r['equity'], r['liab'], ebit, ann) and r['liab']:
        a = r['assets']
        m['z2'] = (6.56 * (r['assets_cur'] - r['liab_cur']) / a + 3.26 * r['re'] / a + 6.72 * ebit * ann / a
                   + 1.05 * r['equity'] / r['liab'])
    else:
        m['z2'] = None
    # Merton (Bharath-Shumway naive), risk-neutral drift, T = 1
    for tag, sig_e in (('iv', r['iv30']), ('rv', r['rv252'])):
        e = r['market_cap']
        if not e or not sig_e:
            m[f'pd_{tag}'] = m[f'dd_{tag}'] = None
            continue
        if debt <= 0:
            m[f'pd_{tag}'], m[f'dd_{tag}'] = 0.0, None
            continue
        short = min(due if due is not None else 0.0, debt)
        f = short + 0.5 * (debt - short)
        sig_d = 0.05 + 0.25 * sig_e
        sig_v = e / (e + f) * sig_e + f / (e + f) * sig_d
        dd = (math.log((e + f) / f) + (r['r_1y'] - sig_v ** 2 / 2)) / sig_v
        m[f'dd_{tag}'], m[f'pd_{tag}'] = dd, phi(-dd)
    # option tail: risk-neutral P(S_T < K), annualized to a 1-year hazard
    if r['tail_d2'] is not None and r['tail_dte']:
        p = phi(-r['tail_d2'])
        t = r['tail_dte'] / 365.0
        m['tail_p'], m['tail_haz'] = p, 1 - (1 - p) ** (1 / t)
    else:
        m['tail_p'] = m['tail_haz'] = None
    m['pc_rel'] = (r['pc20'] / r['pc_med_1y']) if r['pc20'] is not None and r['pc_med_1y'] else None
    m['d_iv30'] = (r['iv30'] - r['iv30_ago']) if r['iv30'] is not None and r['iv30_ago'] is not None else None
    m['d_skew'] = (r['skew30'] - r['skew30_ago']) if r['skew30'] is not None and r['skew30_ago'] is not None else None
    hits = [m['pd_iv'] is not None and m['pd_iv'] > 0.02,
            m['z2'] is not None and m['z2'] < 1.1,
            m['coverage'] is not None and m['coverage'] < 2,
            m['nd_ebitda'] is not None and m['nd_ebitda'] > 5]
    m['hits'] = ''.join('PZCL'[i] if h else '.' for i, h in enumerate(hits))
    n = sum(hits)
    m['flag'] = 'high' if n >= 2 else 'elevated' if n == 1 else 'low'
    if stale:
        m['flag'] += ' (stale)'
    return m


def ranks(vals):
    """Average ranks (1 = smallest) of a list of floats."""
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    out = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        for k in range(i, j + 1):
            out[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return out


def mean_rank_score(items, keys):
    """Per item, the mean percentile rank over the keys it has (needs >= 2 of them); higher = riskier."""
    pct = {}
    for key, sign in keys:
        have = [(i, sign * it[key]) for i, it in enumerate(items) if it.get(key) is not None]
        rk = ranks([v for _, v in have])
        for (i, _), q in zip(have, rk):
            pct.setdefault(i, []).append(q / len(have))
    return [sum(pct[i]) / len(pct[i]) if len(pct.get(i, [])) >= 2 else None for i in range(len(items))]


def spearman(x, y):
    rx, ry = ranks(x), ranks(y)
    n = len(x)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    return cov / math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))


def fmt(v, kind='f', d=2):
    if v is None:
        return ''
    if kind == 'bn':
        return f'{v / 1e9:.1f}'
    if kind == 'pct':
        return f'{100 * v:.1f}%'
    if kind == 'x':
        return '∞' if abs(v) >= WORST else f'{v:.1f}x'
    return f'{v:.{d}f}'


def table(title, header, lines):
    print(f'\n### {title}\n')
    print('| ' + ' | '.join(header) + ' |')
    print('|' + '---|' * len(header))
    for ln in lines:
        print('| ' + ' | '.join(str(c) for c in ln) + ' |')


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--as-of', default='2026-12-03')
    ap.add_argument('--ago', default='2026-09-03')
    ap.add_argument('--no-csv', action='store_true')
    a = ap.parse_args(argv)
    db = connect('8GB')
    build(db, a.as_of, a.ago)
    res = rows(db, 'SELECT * FROM results ORDER BY grp, symbol')
    items = []
    for r in res:
        m = metrics(r, a.as_of)
        items.append({**r, **m})

    table(f'Balance sheet and default risk as of {a.as_of} (USD bn; flows annualized from the latest YTD/FY)',
          ['Symbol', 'Group', 'Mkt cap', 'Rev growth', 'Debt', 'Cash', 'Net debt / EBITDA', 'EBITDA / interest',
           'FCF / debt', 'Due 12 m / cash', "Z''", 'Merton PD (iv)', 'PD (rv)', '8-K 2.03 (1 y)', 'Hits', 'Flag'],
          [[i['symbol'], i['grp'], fmt(i['market_cap'], 'bn'), fmt(i['rev_growth'], 'pct'), fmt(i['debt'], 'bn'),
            fmt(i['cash'], 'bn'), fmt(i['nd_ebitda'], 'x'), fmt(i['coverage'], 'x'), fmt(i['fcf_debt'], 'pct'),
            fmt(i['due_cash'], 'x'), fmt(i['z2']), fmt(i['pd_iv'], 'pct'), fmt(i['pd_rv'], 'pct'), i['n_203'] or 0,
            i['hits'], i['flag']] for i in items])

    table(f'What the options price ({a.as_of}, median of 5 sessions; change vs {a.ago})',
          ['Symbol', 'Flag', 'iv30', 'Δ iv30 3 m', 'IV rank', 'Skew 25Δ−50Δ put', 'Δ skew 3 m',
           'P(S<½S) 1 y (tail)', 'tail DTE / K', 'Put/call 20 d', 'vs 1-y median', 'rv252'],
          [[i['symbol'], i['flag'], fmt(i['iv30'], 'pct'), fmt(i['d_iv30'], 'pct'), fmt(i['iv_rank'], 'pct'),
            fmt(i['skew30'], 'pct'), fmt(i['d_skew'], 'pct'), fmt(i['tail_haz'], 'pct'),
            f"{int(i['tail_dte'])} / {i['tail_k']:.2f}" if i['tail_dte'] else '', fmt(i['pc20']),
            fmt(i['pc_rel'], 'x'), fmt(i['rv252'], 'pct')] for i in items])

    # H1: balance-sheet risk score vs option-fear score, over fresh names
    fresh = [i for i in items if not i['stale']]
    bs_score = mean_rank_score(fresh, [('z2', -1), ('nd_ebitda', 1), ('coverage', -1)])
    op_score = mean_rank_score(fresh, [('skew30', 1), ('tail_haz', 1), ('iv30', 1)])
    pairs = [(i, b, o) for i, b, o in zip(fresh, bs_score, op_score) if b is not None and o is not None]
    x, y = [b for _, b, _ in pairs], [o for _, _, o in pairs]
    rho = spearman(x, y)
    rng = random.Random(20261206)
    perm = [spearman(x, rng.sample(y, len(y))) for _ in range(10000)]
    p = sum(1 for v in perm if v >= rho) / len(perm)
    n = len(pairs)
    bs_rk, op_rk = ranks(x), ranks(y)
    under = [it['symbol'] for (it, _, _), br, orr in zip(pairs, bs_rk, op_rk) if br > 2 * n / 3 and orr <= n / 3]
    over = [it['symbol'] for (it, _, _), br, orr in zip(pairs, bs_rk, op_rk) if br <= n / 3 and orr > 2 * n / 3]
    print(f'\n### H1: does option fear track balance-sheet risk?\n')
    print(f'Names with both scores: {n} (stale fundamentals left out: '
          f"{', '.join(i['symbol'] for i in items if i['stale']) or 'none'}). Spearman rho = {rho:.3f}, "
          f'one-sided permutation p = {p:.4f} (10,000 draws).')
    print(f"Top balance-sheet-risk tercile but bottom option-fear tercile (risk the options may under-price): "
          f"{', '.join(under) or 'none'}")
    print(f"Bottom balance-sheet-risk tercile but top option-fear tercile (fear without leverage): "
          f"{', '.join(over) or 'none'}")
    table('Scores (0-1, higher = riskier / more fear)', ['Symbol', 'Group', 'Balance-sheet score', 'Option-fear score'],
          [[it['symbol'], it['grp'], f'{b:.2f}', f'{o:.2f}'] for it, b, o in sorted(pairs, key=lambda t: -t[1])])

    by = {}
    for it, b, o in pairs:
        by.setdefault(it['grp'], []).append((b, o))
    table('By group (mean scores)', ['Group', 'Names', 'Balance-sheet score', 'Option-fear score'],
          [[g, len(v), f'{sum(b for b, _ in v) / len(v):.2f}', f'{sum(o for _, o in v) / len(v):.2f}']
           for g, v in sorted(by.items())])

    flagged = [i['symbol'] for i in items if i['flag'].startswith(('high', 'elevated'))]
    if flagged:
        hist = rows(db, f"""SELECT symbol, period_end, debt FROM debt_hist WHERE symbol IN ({', '.join(repr(s) for s in flagged)})
                            AND month(period_end) IN (3, 6, 9, 12) ORDER BY symbol, period_end""")
        ends = sorted({h['period_end'] for h in hist if h['period_end'] >= date(2024, 12, 1)})
        grid = {(h['symbol'], h['period_end']): h['debt'] for h in hist}
        table('Debt history of flagged names (USD bn, largest tagged total per quarter end)',
              ['Symbol'] + [e.isoformat() for e in ends],
              [[s] + [fmt(grid.get((s, e)), 'bn') for e in ends] for s in flagged])

    table('Data notes (debt tag chosen, its date; definitions disagreeing by > 25% are listed)',
          ['Symbol', 'Balance sheet', 'Debt tag', 'Debt as of', 'Tags found', 'Smallest tag total', 'Flows days',
           'Interest (latest quarter × 4)', 'Interest (annualized YTD)'],
          [[i['symbol'], i['p'] or '', i['debt_def'] or '', i['debt_asof'] or '', i['defs'] or 0,
            fmt(i['debt_min_def'], 'bn') + (' ⚠' if i['debt_min_def'] and i['debt_core']
                                             and i['debt_min_def'] < 0.75 * i['debt_core'] else ''),
            i['days'] or '', fmt(i['interest_q4'], 'bn'), fmt(i['interest_ann'], 'bn')] for i in items])

    if not a.no_csv:
        keys = ['symbol', 'grp', 'market_cap', 'p', 'stale', 'rev_growth', 'debt', 'debt_def', 'debt_asof', 'cash',
                'net_debt', 'ebitda', 'interest_ann', 'interest_q4', 'nd_ebitda', 'coverage', 'fcf_debt', 'due_12m',
                'due_cash', 'z2', 'dd_iv', 'pd_iv', 'pd_rv', 'n_203', 'iv30', 'd_iv30', 'iv_rank', 'skew30', 'd_skew',
                'tail_haz', 'tail_dte', 'tail_k', 'pc20', 'pc_rel', 'rv252', 'hits', 'flag']
        with open(HERE / 'summary.csv', 'w', newline='') as fh:
            w = csv.writer(fh)
            w.writerow(keys)
            for i in items:
                w.writerow(['' if i.get(k) is None else (f'{i[k]:.6g}' if isinstance(i[k], float) else i[k])
                            for k in keys])
        print(f'\nwrote {HERE / "summary.csv"}')


if __name__ == '__main__':
    main()
