"""The Anatomy tab's aggregates (GET /api/runs/{id}/anatomy, /anatomy/rows): a saved run's P&L waterfall, buying
power by underlying, trade / guard-rail / universe timelines, computed from the audit journal sidecar
(optlab/journal.py) and the run JSON. Read-only; nothing here feeds back into a result.

Waterfall (docs/DEBUGGING.md §4l "Anatomy"): every journal row's cash_delta lands in exactly one bar (a few rows
are split between two bars by an exact amount: slippage / impact out of an option fill, a delivery at the strike
into the assignment bar, a DRIP reinvestment into dividends), and the run's end values join two bars (stock value
→ stock P&L, options value → open positions). So start equity + Σ bars = cash_T + stock_T + options_T = the last
account snapshot's equity, up to the journal's own residuals (cash_residual_cum + equity_residual, ~1e-9).
"""
from __future__ import annotations

import json
import math
import re

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from optlab import journal
from optlab import structures_ext as ext

router = APIRouter()        # mounted by webapp/api.py (one line); the routes are at the end of this file

# stock rows booked at an option strike instead of the close: their (strike - close) x shares is an assignment effect
DELIVERY = ('put assigned', 'called away', 'put exercised')

BARS: list[tuple[str, str, str]] = [
    ('premium', 'Premium received',
     'option_open rows that sell a leg (cash > 0) and option_adj rows of entries, at the reference price (before '
     'slippage and impact)'),
    ('long_legs', 'Long legs bought',
     'option_open rows that buy a leg (cash < 0: spread wings, collar puts, calendar far legs), before slippage and '
     'impact'),
    ('closes', 'Buybacks & closes',
     'option_close rows (take profit, stop loss, time / DTE exits, breach, roll, trailing / drawdown / margin-call '
     'closes, split rolls) and their option_adj rows, before slippage and impact'),
    ('settlements', 'Expiry settlements',
     'option_settle rows at expiration or a split settlement: intrinsic value against the raw close (0 when OTM)'),
    ('assignment', 'Assignment & call-away',
     'option_assigned rows (and early-assignment settlements) plus, for each stock row delivered at a strike (put '
     'assigned, called away, collar put exercised), strike vs raw close x the shares delivered'),
    ('stock', 'Stock P&L (marked)',
     'stock_buy / stock_sell rows at market value (deliveries re-priced at the close), plus the stock value at the '
     'end, minus DRIP reinvestments (they move to dividends)'),
    ('dividends', 'Dividends', 'dividend rows: cash dividends, and DRIP reinvestments (cash 0, evidence.amount)'),
    ('interest_in', 'Interest earned', 'interest rows: cash interest and money-market interest'),
    ('interest_loan', 'Loan interest', 'interest rows with reason "margin-loan interest" (T-bill + spread on the loan)'),
    ('fees', 'Fees & trading costs', 'option_fee rows (fee_pct x premium + commission) and stock_cost rows (cost_bps)'),
    ('friction', 'Slippage & impact',
     'the slippage_pct and volume-impact part of option fills (evidence.slippage_cash / impact_cash; older runs: '
     'parsed from the fill rule, rounded to 1e-4 per share)'),
    ('open_marks', 'Open positions at the end',
     'options value at the last session: minus the cost to close the positions still open (negative for shorts)'),
    ('other', 'Other', 'rows of a kind this tab does not know (none expected)'),
]
BAR_IDS = [b[0] for b in BARS]
OPEN_LIKE = ('option_open', 'option_close', 'option_settle', 'option_assigned')
SLIP_RE = re.compile(r'slippage [\d.]+% \(([\d.]+)\)')
IMP_RE = re.compile(r'impact ([\d.]+)')

GUARD_LANES: list[tuple[str, str, tuple[str, ...]]] = [
    ('name_cap', 'Name cap', ('exposure capped',)),
    ('sector_cap', 'Sector cap', ('sector capped',)),
    ('size_cap', 'Size cap (BP limit)', ('size capped',)),
    ('volume_cap', 'Volume cap', ('volume capped',)),
    ('drawdown', 'Drawdown stop / resume', ('drawdown stop', 'drawdown resume')),
    ('trailing', 'Trailing stop', ('trailing stop',)),
    ('margin_warning', 'Margin warning', ('margin warning',)),
    ('margin_call', 'Margin call', ('margin call',)),
]
SKIP_REASONS = ('entry skipped', 're-entry skipped', 'roll skipped')
SKIP_CLASSES: list[tuple[str, str]] = [
    (r'not in the universe', 'not a member'),
    (r'max open positions', 'max open'),
    (r'entries paused', 'drawdown stop'),
    (r'pause level', 'drawdown pause'),
    (r'size 0', 'size 0 (buying power)'),
    (r'volume cap', 'volume cap'),
    (r'no option bars|no expiry', 'no contract'),
    (r'trend filter', 'trend filter'),
    (r'earnings', 'earnings'),
    (r'\bIV [\d.]+% (below|above)', 'IV filter'),
    (r'credit [\d.-]+ below min', 'min credit'),
    (r'VIX|contango|backwardation|IV rank', 'regime filter'),
    (r'FOMC|CPI|NFP|release|event', 'event filter'),
    (r'round lot|one contract|uncovered shares|basis', 'no free shares'),
    (r'delta', 'delta miss'),
]
ASSIGN_EXITS = {'put assigned': 'assigned', 'early assignment': 'assigned', 'called away': 'called away',
                'put exercised': 'put exercised', 'split roll': 'split roll', 'settled (split)': 'split'}
LIQ_REASONS = ('margin-call liquidation', 'drawdown-stop liquidation')


def _ev(v):
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v:
        try:
            return json.loads(v)
        except ValueError:
            return {}
    return {}


def _f(x) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return 0.0
    return x if math.isfinite(x) else 0.0


def _day(x) -> str:
    return str(pd.Timestamp(x).date())


def capital_of(run: dict) -> float:
    c = run.get('config') or {}
    if run.get('kind') == 'portfolio':
        return float((c.get('portfolio') or {}).get('capital') or 0.0)
    return float(c.get('capital') or 0.0)


# ------------------------------------------------------------------------------------------- waterfall

def contributions(rows: pd.DataFrame, acct: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """One line per (row, bar) with the row's amount in that bar: [i (row index), bar, amount]. A row's amounts sum
    to its cash_delta. Plus the end values {stock_end, options_end} and whether friction was exact."""
    n = len(rows)
    out_i, out_b, out_a = [], [], []

    def put(i, b, a):
        out_i.append(i)
        out_b.append(b)
        out_a.append(a)

    if n:
        kind = rows.kind.to_numpy(object)
        cash = rows.cash_delta.fillna(0.0).to_numpy(float)
        reason = rows.reason.fillna('').to_numpy(object)
        rule = rows.rule.fillna('').to_numpy(object)
        qty = rows.qty.fillna(0.0).to_numpy(float)
        pid = rows.pid.to_numpy(object)
        dates = rows.date.to_numpy()
        evid = rows.evidence.to_numpy(object)
        # option_adj rows of a close follow the kind of the position's exit rows that day
        exit_kind = {}
        for i in range(n):
            if kind[i] in ('option_close', 'option_settle', 'option_assigned') and pid[i] is not pd.NA \
                    and pid[i] is not None:
                k0 = exit_kind.get((dates[i], pid[i]))
                if k0 is None or k0 == 'option_close':
                    exit_kind[(dates[i], pid[i])] = kind[i]
        approx = 0
        for i in range(n):
            k, c, r = kind[i], cash[i], reason[i]
            if k == 'decision':
                continue
            if k in OPEN_LIKE:
                if k == 'option_open':
                    b = 'premium' if c >= 0 else 'long_legs'
                elif k == 'option_close':
                    b = 'closes'
                elif k == 'option_settle':
                    b = 'assignment' if r == 'early assignment' else 'settlements'
                else:
                    b = 'assignment'
                fr = 0.0
                if 'slippage' in rule[i] or 'impact' in rule[i]:
                    e = _ev(evid[i])
                    if 'slippage_cash' in e or 'impact_cash' in e:
                        fr = _f(e.get('slippage_cash')) + _f(e.get('impact_cash'))
                    else:           # runs saved before the exact amounts: the rule's 4-decimal per-share numbers
                        s = SLIP_RE.search(rule[i])
                        m = IMP_RE.search(rule[i])
                        fr = -((float(s.group(1)) if s else 0.0) + (float(m.group(1)) if m else 0.0)) * qty[i] * 100
                        approx += 1
                put(i, b, c - fr)
                if fr:
                    put(i, 'friction', fr)
            elif k == 'option_adj':
                if r == 'entry':
                    b = 'premium'
                else:
                    ek = exit_kind.get((dates[i], pid[i]), 'option_close')
                    b = {'option_settle': 'assignment' if r == 'early assignment' else 'settlements',
                         'option_assigned': 'assignment'}.get(ek, 'closes')
                put(i, b, c)
            elif k in ('option_fee', 'stock_cost'):
                put(i, 'fees', c)
            elif k in ('stock_buy', 'stock_sell'):
                if r in DELIVERY:
                    e = _ev(evid[i])
                    mkt = abs(_f(e.get('units'))) * _f(e.get('unit_price'))
                    to_stock = -mkt if k == 'stock_buy' else mkt
                    put(i, 'stock', to_stock)
                    put(i, 'assignment', c - to_stock)
                else:
                    put(i, 'stock', c)
            elif k == 'dividend':
                put(i, 'dividends', c)
                if c == 0 and 'DRIP' in r:
                    a = _f(_ev(evid[i]).get('amount'))
                    if a:
                        put(i, 'dividends', a)
                        put(i, 'stock', -a)
            elif k == 'interest':
                put(i, 'interest_loan' if r == 'margin-loan interest' else 'interest_in', c)
            else:
                put(i, 'other', c)
    else:
        approx = 0
    con = pd.DataFrame({'i': np.array(out_i, int), 'bar': out_b, 'amount': np.array(out_a, float)})
    last = acct.iloc[-1] if len(acct) else None
    stock_end = _f(last.get('stock_value')) if last is not None else 0.0
    opt_end = _f(last.get('options_value')) if last is not None else 0.0
    return con, {'stock_end': stock_end, 'options_end': opt_end, 'friction_approx_rows': approx}


def waterfall(run: dict, rows: pd.DataFrame, acct: pd.DataFrame, con: pd.DataFrame, ends: dict) -> dict:
    capital = capital_of(run)
    sums = con.groupby('bar').amount.sum() if len(con) else pd.Series(dtype=float)
    cnt = con.groupby('bar').i.nunique() if len(con) else pd.Series(dtype=int)
    kinds = {}
    if len(con):
        kk = con.assign(kind=rows.kind.to_numpy(object)[con.i.to_numpy()])
        for b, g in kk.groupby('bar'):
            kinds[b] = {str(k): int(v) for k, v in g.drop_duplicates('i').kind.value_counts().items()}
    bars = []
    for bid, label, what in BARS:
        v = float(sums.get(bid, 0.0))
        extra = None
        if bid == 'stock':
            v += ends['stock_end']
            extra = {'stock_value_end': ends['stock_end']}
        if bid == 'open_marks':
            v = ends['options_end']
            extra = {'options_value_end': ends['options_end'],
                     'open_legs': int(len(_ev(acct.marks.iloc[-1]) or [])) if 'marks' in acct and len(acct) else 0}
        n_rows = int(cnt.get(bid, 0))
        if not n_rows and abs(v) < 0.005 and bid != 'open_marks':      # nothing behind it: no bar
            continue
        bars.append({'id': bid, 'label': label, 'value': v, 'rows': n_rows, 'kinds': kinds.get(bid, {}),
                     'definition': what, **({'end': extra} if extra else {})})
    total = sum(b['value'] for b in bars)
    eq_j = _f(acct.equity.iloc[-1]) if len(acct) else capital
    eq_s = (run.get('stats') or {}).get('final_equity')
    eq_s = float(eq_s) if eq_s is not None else None
    return {'start_equity': capital, 'final_equity': eq_j, 'final_equity_stats': eq_s, 'bars': bars,
            'sum_bars': total, 'residual': eq_j - (capital + total),
            'residual_stats': None if eq_s is None else eq_s - (capital + total),
            'friction_approx_rows': ends['friction_approx_rows'],
            'identity': 'start equity + Σ bars = final equity (cash_T + stock_T + options_T)'}


def bar_rows(rows: pd.DataFrame, acct: pd.DataFrame, con: pd.DataFrame, bar: str, offset: int, limit: int,
             sort: str) -> dict:
    """The journal rows behind one bar, with each row's amount in it."""
    if bar not in BAR_IDS:
        raise ValueError(f"unknown bar {bar!r} (one of {', '.join(BAR_IDS)})")
    c = con[con.bar == bar].groupby('i', sort=False).amount.sum()
    sub = rows.iloc[c.index.to_numpy()].assign(amount=c.to_numpy())
    if sort == 'amount':
        sub = sub.iloc[np.argsort(-np.abs(sub.amount.to_numpy()), kind='stable')]
    total = float(c.sum())
    out = {'bar': bar, 'total': int(len(sub)), 'amount': total, 'offset': offset, 'limit': limit,
           'rows': journal.records(sub.iloc[offset:offset + limit])}
    if len(acct):
        last = acct.iloc[-1]
        if bar == 'stock':
            out['end'] = {'label': f'stock value at the end ({_day(last.date)})', 'amount': _f(last.get('stock_value'))}
        if bar == 'open_marks':
            out['end'] = {'label': f'options value at the end ({_day(last.date)})', 'amount': _f(last.get('options_value'))}
            out['marks'] = _ev(last.get('marks')) or [] if isinstance(last.get('marks'), str) else []
    return out


# ------------------------------------------------------------------------------------------- buying power

def buying_power(rows: pd.DataFrame, acct: pd.DataFrame) -> dict:
    if not len(acct):
        return {'dates': []}
    a = acct
    dates = [_day(x) for x in a.date]
    r2 = lambda s: [round(_f(x), 2) for x in s]  # noqa: E731
    out = {'dates': dates, 'equity': r2(a.equity), 'bp_used': r2(a.bp_used), 'bp_available': r2(a.bp_available),
           'cover_credit': r2(a.cover_credit) if 'cover_credit' in a else None,
           'options': r2(a.options_margin), 'stock': r2(a.stock_initial_requirement),
           'per_underlying': 'req_by' in a and a.req_by.notna().any()}
    if out['per_underlying']:
        by: dict[str, list] = {}
        n = len(a)
        for t, v in enumerate(a.req_by):
            d = _ev(v)
            for s, pair in d.items():
                if s not in by:
                    by[s] = [np.zeros(n), np.zeros(n)]
                by[s][0][t] = _f(pair[0] if pair else 0)
                by[s][1][t] = _f(pair[1] if pair and len(pair) > 1 else 0)
        tot = np.zeros(n)
        for o, s_ in by.values():
            tot += o + s_
        un = a.bp_used.fillna(0.0).to_numpy(float) - tot
        order = sorted(by, key=lambda s: -float((by[s][0] + by[s][1]).max()))
        out['by'] = {s: {'options': r2(by[s][0]), 'stock': r2(by[s][1])} for s in order}
        out['unattributed'] = r2(un) if np.abs(un).max() > 0.01 else None
        out['unattributed_max'] = float(np.abs(un).max()) if n else 0.0
    # markers: margin warnings / calls, liquidations, drawdown stop / resume
    marks = []
    if len(rows):
        dec = rows[(rows.kind == 'decision') & rows.reason.isin(
            ['margin warning', 'margin call', 'drawdown stop', 'drawdown resume', 'trailing stop'])]
        for r in dec.itertuples():
            marks.append({'date': _day(r.date), 'type': r.reason, 'detail': r.detail, 'seq': int(r.seq)})
        liq = rows[(rows.kind == 'stock_sell') & rows.reason.isin(LIQ_REASONS)
                   | (rows.kind == 'option_close') & rows.reason.isin(['margin call', 'drawdown stop'])]
        for d, g in liq.groupby('date'):
            stock = float(g[g.kind == 'stock_sell'].cash_delta.sum())
            opts = g[g.kind == 'option_close'].pid.nunique()
            marks.append({'date': _day(d), 'type': 'liquidation',
                          'detail': ' · '.join(x for x in (
                              f'stock sold {stock:,.0f}' if stock else '',
                              f'{opts} option position(s) closed' if opts else '') if x)})
    out['markers'] = sorted(marks, key=lambda m: m['date'])
    return out


# ------------------------------------------------------------------------------------------- trades

def trade_timeline(run: dict, rows: pd.DataFrame, acct: pd.DataFrame) -> dict:
    trades = run.get('trades') or []
    default_sym = (run.get('config') or {}).get('ticker') or ((run.get('config') or {}).get('options') or {}).get('ticker')
    items = []
    for k, t in enumerate(trades):
        er = t.get('exit_reason') or ''
        items.append({'key': k, 'id': t.get('id'), 'symbol': t.get('symbol') or default_sym,
                      'entry': t.get('entry_date'), 'exit': t.get('exit_date'), 'pnl': t.get('pnl'),
                      'qty': t.get('qty'), 'legs': t.get('legs'), 'exit_reason': er,
                      'entry_reason': t.get('entry_reason'), 'chain': t.get('roll_chain'), 'roll_n': t.get('roll_n'),
                      'mark': ASSIGN_EXITS.get(er), 'open': False})
    # positions still open at the end: entry from their option_open rows, P&L = their option cash + the end marks
    closed = {t.get('id') for t in trades}
    if len(rows) and len(acct):
        last = acct.iloc[-1]
        mk = _ev(last.get('marks')) if isinstance(last.get('marks'), str) else []
        val: dict = {}
        for m in mk or []:
            val[m.get('pid')] = val.get(m.get('pid'), 0.0) + _f(m.get('value'))
        o = rows[rows.kind.isin(journal.OPTION_KINDS) & rows.pid.notna()]
        for p, g in o.groupby(o.pid.astype(int)):
            if p in closed or p not in val:
                continue
            first = g[g.kind == 'option_open']
            if not len(first):
                continue
            items.append({'key': len(items), 'id': int(p), 'symbol': first.symbol.iloc[0] or default_sym,
                          'entry': _day(first.date.iloc[0]), 'exit': _day(last.date), 'pnl': float(g.cash_delta.sum())
                          + val[p], 'qty': None, 'legs': ', '.join(x for x in first.contract.dropna()),
                          'exit_reason': 'open at the end (marked)', 'entry_reason': None, 'chain': None,
                          'roll_n': None, 'mark': None, 'open': True})
    links = []
    chains: dict = {}
    for it in items:
        if it['chain'] is not None:
            chains.setdefault(it['chain'], []).append(it)
    for ch in chains.values():
        ch.sort(key=lambda x: (x['roll_n'] or 0, x['entry'] or ''))
        for a, b in zip(ch, ch[1:]):
            if (b['roll_n'] or 0) == (a['roll_n'] or 0) + 1:
                links.append({'from': a['key'], 'to': b['key'], 'chain': a['chain'], 'n': b['roll_n']})
    first = {}
    for it in items:
        s = it['symbol'] or '?'
        if s not in first or (it['entry'] or '') < first[s]:
            first[s] = it['entry'] or ''
    lanes = sorted(first, key=lambda s: (first[s], s))
    return {'lanes': lanes, 'items': items, 'links': links,
            'start': _day(acct.date.iloc[0]) if len(acct) else None, 'end': _day(acct.date.iloc[-1]) if len(acct) else None}


# ------------------------------------------------------------------------------------------- guard rails

def _skip_class(detail: str) -> str:
    for pat, label in SKIP_CLASSES:
        if re.search(pat, detail or '', flags=re.I if label not in ('IV filter',) else 0):
            return label
    return 'other'


def _day_items(lid: str, g: pd.DataFrame, cuts: list | None) -> list[dict]:
    """One item per (lane, session): how many decisions, their symbols, contracts cut, seqs (for the evidence) and
    the first one's text."""
    g = g.assign(_cut=pd.array(cuts if cuts is not None else [None] * len(g), dtype='Float64'),
                 detail=g.detail.fillna(''))
    gg = g.groupby('date', sort=True)
    n = gg.size()
    seqs = gg.seq.agg(list)
    syms = gg.sym.agg(lambda s: [v for v in dict.fromkeys(s) if v])
    reasons = gg.reason.agg(lambda s: sorted(set(s)))
    det = gg.detail.first()
    cut = gg._cut.sum(min_count=1)
    return [{'lane': lid, 'date': _day(d), 'n': int(n[d]), 'reasons': reasons[d], 'symbols': syms[d],
             'seqs': [int(v) for v in seqs[d]], 'cut': None if pd.isna(cut[d]) else int(cut[d]),
             'detail': det[d] if len(det[d]) <= 220 else det[d][:217] + '...'} for d in n.index]


def guardrails(rows: pd.DataFrame) -> dict:
    """Lanes per rule with counts (and contracts cut for the caps); items aggregated per lane and session."""
    if not len(rows):
        return {'lanes': [], 'items': []}
    dec = rows[rows.kind == 'decision']
    lanes, items = [], []
    for lid, label, reasons in GUARD_LANES:
        g = dec[dec.reason.isin(reasons)]
        if not len(g):
            continue
        ev = [_ev(v) for v in g.evidence]
        cuts = [int(_f(e['contracts_before']) - _f(e['contracts_after']))
                if 'contracts_before' in e and 'contracts_after' in e else None for e in ev]
        g = g.assign(sym=[s or e.get('symbol') for s, e in zip(g.symbol, ev)])
        items += _day_items(lid, g, cuts)
        cc = [c for c in cuts if c is not None]
        lanes.append({'id': lid, 'label': label, 'count': int(len(g)),
                      'contracts_cut': int(sum(cc)) if lid.endswith('_cap') else None,
                      'by_reason': {str(k): int(v) for k, v in g.reason.value_counts().items()}})
    sk = dec[dec.reason.isin(SKIP_REASONS)]
    if len(sk):
        det = sk.detail.fillna('')
        sym = [s if s else (t.split(':', 1)[0].strip() if ':' in t[:12] else None) for s, t in zip(sk.symbol, det)]
        sk = sk.assign(cls=[_skip_class(x) for x in det], sym=sym)
        for c, g in sorted(sk.groupby('cls'), key=lambda x: -len(x[1])):
            lid = 'skip:' + c
            items += _day_items(lid, g, None)
            lanes.append({'id': lid, 'label': f'Skipped: {c}', 'count': int(len(g)), 'contracts_cut': None,
                          'by_reason': {str(k): int(v) for k, v in g.reason.value_counts().items()}})
    return {'lanes': lanes, 'items': items}


# ------------------------------------------------------------------------------------------- universe

CUT_WARN = re.compile(r'universe: (\S+) is a reused ticker: sold when its (\d{4}-\d{2}-\d{2}) segment ended')


def universe_timeline(run: dict, rows: pd.DataFrame, end: str | None) -> dict | None:
    u = run.get('universe')
    if not u or not u.get('periods'):
        return None
    ps = u['periods']
    periods = []
    for k, p in enumerate(ps):
        nxt = ps[k + 1]['date'] if k + 1 < len(ps) else end
        periods.append({'start': p['date'], 'end': nxt, 'signal_date': p.get('signal_date'),
                        'members': p.get('members') or [], 'weights': p.get('weights') or {},
                        'adds': p.get('adds') or [], 'drops': p.get('drops') or []})
    cuts = []
    if u.get('segment_cuts') is not None:
        for c in u['segment_cuts']:
            cuts.append({'symbol': c['symbol'], 'date': c.get('sold_on') or c.get('segment_end'),
                         'segment_end': c.get('segment_end'), 'later_periods': c.get('later_periods'),
                         'source': 'universe.segment_cuts'})
    else:       # runs saved before segment_cuts: only cuts with a later pick were warned
        for w in u.get('warnings') or []:
            m = CUT_WARN.search(w)
            if m:
                cuts.append({'symbol': m.group(1), 'date': m.group(2), 'segment_end': m.group(2),
                             'later_periods': None, 'source': 'warning'})
    delist = []
    if len(rows):
        g = rows[(rows.kind == 'stock_sell') & rows.reason.fillna('').str.contains('delist')]
        for r in g.itertuples():
            delist.append({'symbol': r.symbol, 'date': _day(r.date), 'reason': r.reason,
                           'value': float(r.cash_delta)})
    syms = list(dict.fromkeys(s for p in periods for s in p['members']))
    return {'label': u.get('label'), 'symbols': syms, 'periods': periods, 'cuts': cuts, 'delistings': delist,
            'reconstitutions': u.get('reconstitutions'), 'turnover_names': u.get('turnover_names')}


# ------------------------------------------------------------------------------------------- payload

def build(run: dict, rows: pd.DataFrame, acct: pd.DataFrame) -> dict:
    con, ends = contributions(rows, acct)
    end = _day(acct.date.iloc[-1]) if len(acct) else None
    return {'run_id': run.get('id'), 'kind': run.get('kind') or 'options',
            'start': _day(acct.date.iloc[0]) if len(acct) else None, 'end': end,
            'waterfall': waterfall(run, rows, acct, con, ends),
            'bp': buying_power(rows, acct),
            'trades': trade_timeline(run, rows, acct),
            'guardrails': guardrails(rows),
            'universe': universe_timeline(run, rows, end),
            'journal_ok': (run.get('journal_summary') or {}).get('ok'),
            'pricing_note': pricing_note(run)}


def pricing_note(run: dict) -> str | None:
    """A box spread's pricing label (modeled at the Treasury rate, or market closes); None for anything else. A run
    saved before box_pricing existed priced from the closes."""
    c = run.get('config') or {}
    if 'portfolio' in c:                # portfolio run: {'portfolio': ..., 'options': ... | None}
        c = c.get('options') or {}
    return ext.pricing_note(c.get('structure'), c.get('box_pricing', 'closes'), c.get('box_rate_spread_bps', 0.0))


# ------------------------------------------------------------------------------------------- routes

def _load(run_id: str) -> tuple[dict, pd.DataFrame, pd.DataFrame]:
    """(run JSON, journal rows, account snapshots); 404 for an unknown run or one without a journal sidecar."""
    from webapp import api      # api.py mounts this router: import it lazily (no cycle at import time)
    rows, acct = api._journal_of(run_id)
    return json.loads(api.run_path(run_id).read_text()), rows, acct


@router.get('/api/runs/{run_id}/anatomy')
def run_anatomy(run_id: str):
    """Waterfall, buying power by underlying, trade / guard-rail / universe timelines (webapp/API.md "Anatomy")."""
    from webapp import api
    run, rows, acct = _load(run_id)
    return api.ok(build(run, rows, acct))


@router.get('/api/runs/{run_id}/anatomy/rows')
def run_anatomy_rows(run_id: str, bar: str, offset: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000),
                     sort: str = 'amount'):
    """The journal rows behind one waterfall bar, each with its amount in that bar (sort 'amount' | 'date')."""
    from webapp import api
    if bar not in BAR_IDS:
        raise HTTPException(400, f"unknown bar {bar!r} (one of {', '.join(BAR_IDS)})")
    _, rows, acct = _load(run_id)
    con, _ = contributions(rows, acct)
    return api.ok(bar_rows(rows, acct, con, bar, offset, limit, sort))
