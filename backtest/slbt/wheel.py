"""Daily-close short-put engine: sell delta-targeted puts on a basket, buy back at a profit target, settle expiries on
the raw close (ITM -> shares assigned and held, or sold), Reg-T sizing and maintenance calls, cash interest / loan
cost, dividends, splits. All fills at the session close.

    res = simulate(con, Params(symbols=[...]))       # res.curve, res.trades, res.events, res.recon
"""
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from slbt import greeks, lake, margin


@dataclass
class Params:
    symbols: list
    start: str = '2024-02-01'
    capital: float = 500_000
    bp_pct: float = 0.30                # fraction of equity committed as Reg-T margin across the basket
    bp_split: str = 'equal'             # 'equal' | 'weight' (uses weights)
    weights: dict = None
    put_delta: float = 0.15
    delta_band: float = 0.06            # candidates within +-band of the target delta
    target_dte: int = 45
    dte_window: tuple = (36, 54)
    moneyness: tuple = (0.6, 1.0)       # strike / spot
    min_volume: int = 5
    take_profit: float = 0.70           # buy back when the close <= (1 - tp) x entry premium
    slippage: float = 0.03              # fraction of premium on each option fill
    fee_per_contract: float = 0.65
    stock_bps: float = 0.0005           # cost of share sales (margin calls, assigned='sell')
    stock_init: float = margin.STOCK_INIT
    maint_rate: float = margin.STOCK_MAINT
    maint_overshoot: float = 1.10
    loan_spread: float = 0.015          # negative cash pays the 1M rate + spread
    assigned: str = 'hold'              # 'hold' | 'sell' (sell at the assignment close)
    # data-audit options (2026-11-09), all off by default so the original run reproduces
    intrinsic_floor: bool = False       # mark and exit puts at max(close, K - S)
    split_roll: bool = False            # on a split, roll an open put to the re-listed strike/ratio contract
    min_premium: float = 0.0            # candidate puts need close >= this
    rates: str = 'treasury'             # 'treasury' | 'rates_daily'
    whole_shares: bool = False          # margin-call sales in whole shares (as an exchange would; Nautilus does)


@dataclass
class Result:
    params: Params
    curve: pd.DataFrame
    trades: pd.DataFrame
    events: list
    inc: dict
    shares: dict
    open_end: list
    margin_calls: list
    max_util: float
    end: pd.Timestamp
    px: pd.DataFrame
    picks: dict = field(repr=False, default=None)
    recon: float = None


def load(con, p, verbose=True):
    """(px, div, rate, chain with greeks, end)."""
    start = pd.Timestamp(p.start).date()
    end = lake.last_session(con)
    px = lake.prices(con, p.symbols, start, end)
    div = lake.dividends(con, p.symbols, start)
    rate = lake.rates_1m(con, p.rates)
    chains = []
    for s in p.symbols:
        c = lake.option_chain(con, s, start, end, 'P', p.dte_window, p.moneyness, p.min_volume, p.min_premium)
        chains.append(c)
        if verbose:
            print(f'  {s}: {len(c):,} candidate put bars')
    ch = greeks.add_greeks(pd.concat(chains, ignore_index=True), rate, div)
    return px, div, rate, ch, end


def pick_map(ch, p):
    best = greeks.pick_by_delta(ch, p.put_delta, p.target_dte, p.delta_band)
    return {(r.symbol, r.d): r for r in best.itertuples()}


def successor(contract, ratio):
    """OCC symbol of the same root/expiry/kind with strike / ratio (how the lake re-lists contracts on a split)."""
    k = int(contract[-8:]) / ratio
    return f'{contract[:-8]}{round(k):08d}' if abs(k - round(k)) < 1e-6 else None


def simulate(con, p, data=None, verbose=True):
    px, div, rate, ch, end = data or load(con, p, verbose)
    picks = pick_map(ch, p)
    syms = list(p.symbols)
    start = pd.Timestamp(p.start).date()
    SLIP, FEE = p.slippage, p.fee_per_contract
    P = {s: g.set_index('trade_date') for s, g in px.groupby('symbol')}
    days = sorted(set(px.trade_date))
    rser = rate.set_index('rate_date').r.reindex(pd.DatetimeIndex(days), method='ffill').bfill()
    dmap = {s: dict(zip(g.ex_date, g.amount)) for s, g in div.groupby('symbol')}
    bar_cache = lake.contract_bars(con, {r.contract for r in picks.values()}, start)

    def bars(contract):
        if contract not in bar_cache:
            bar_cache.update(lake.contract_bars(con, [contract], start))
        return bar_cache[contract]

    def alloc(s, eq):
        if p.bp_split == 'weight':
            return p.bp_pct * eq * p.weights[s]
        return p.bp_pct * eq / len(syms)

    cash, shares, pos = float(p.capital), {s: 0.0 for s in syms}, {s: None for s in syms}
    trades, curve, events, margin_calls = [], [], [], []
    inc = dict(div=0.0, interest=0.0, fees=0.0, sold=0.0)
    prev = None
    max_util = 0.0

    for d in days:
        def spot(s):
            return P[s].close[d] if d in P[s].index else P[s].close[:d].iloc[-1]

        def mark(q):
            """Update q's mark from today's bar (stale marks carry forward); returns it."""
            b = bars(q['contract'])
            if d in b:
                q['close'] = b[d]
            q['last'] = max(q['close'], q['K'] - spot(q['symbol'])) if p.intrinsic_floor else q['close']
            return q['last']

        def sell_shares(s, q):
            nonlocal cash
            cash += q * spot(s) * (1 - p.stock_bps)
            inc['fees'] += q * spot(s) * p.stock_bps
            inc['sold'] += q * spot(s)
            shares[s] -= q

        if prev is not None:
            rr = float(rser[prev])
            # interest on yesterday's balance, dividends on yesterday's shares
            i = cash * rr / 365 * (d - prev).days if cash >= 0 else cash * (rr + p.loan_spread) / 365 * (d - prev).days
            cash += i
            inc['interest'] += i
            for s in syms:
                if d in dmap.get(s, {}) and shares[s]:
                    cash += shares[s] * dmap[s][d]
                    inc['div'] += shares[s] * dmap[s][d]
                if s in P and d in P[s].index and prev in P[s].index:
                    ratio = P[s].split_factor[d] / P[s].split_factor[prev]
                    if abs(ratio - 1) > 1e-9 and shares[s]:
                        shares[s] *= ratio
                        events.append((str(d.date()), f'{s} split x{ratio:g}: shares -> {shares[s]:g}'))
                    q = pos[s]
                    if q and abs(ratio - 1) > 1e-9:
                        new = successor(q['contract'], ratio) if p.split_roll else None
                        nq = q['qty'] * ratio
                        if new and abs(nq - round(nq)) < 1e-9 and any(x >= d for x in bars(new)):
                            events.append((str(d.date()), f'{s} split x{ratio:g}: roll {q["contract"]} x{q["qty"]} '
                                                           f'-> {new} x{round(nq)}'))
                            q.update(contract=new, K=q['K'] / ratio, qty=int(round(nq)), prem=q['prem'] / ratio,
                                     close=q['close'] / ratio, last=q['last'] / ratio)
                            continue
                        # contract replaced by an adjusted one: close at last mark
                        cash -= q['qty'] * 100 * q['last'] * (1 + SLIP) + FEE * q['qty']
                        inc['fees'] += FEE * q['qty']
                        trades.append({**q, 'exit_date': str(d.date()), 'exit_px': q['last'] * (1 + SLIP),
                                       'reason': 'split'})
                        pos[s] = None
        # option exits (TP / expiry)
        for s in syms:
            q = pos[s]
            if not q or s not in P or d not in P[s].index:
                continue
            S = P[s].close[d]
            m = mark(q)
            if d >= q['exp']:
                if S < q['K']:
                    cash -= q['K'] * 100 * q['qty']
                    shares[s] += 100 * q['qty']
                    q['basis'] = q['K']
                    reason = 'assigned'
                    if p.assigned == 'sell':
                        sell_shares(s, 100 * q['qty'])
                else:
                    reason = 'expired'
                trades.append({**q, 'exit_date': str(d.date()), 'exit_px': 0.0, 'reason': reason, 'S_exit': S})
                pos[s] = None
            elif d in bars(q['contract']) and m <= (1 - p.take_profit) * q['prem']:
                px_b = m * (1 + SLIP)
                cash -= px_b * 100 * q['qty'] + FEE * q['qty']
                inc['fees'] += FEE * q['qty']
                trades.append({**q, 'exit_date': str(d.date()), 'exit_px': px_b, 'reason': 'take profit',
                               'S_exit': S})
                pos[s] = None

        def equity():
            e = cash
            for s in syms:
                if s in P and d in P[s].index:
                    e += shares[s] * P[s].close[d]
                elif shares[s]:
                    e += shares[s] * P[s].close[:d].iloc[-1]
                if pos[s]:
                    e -= pos[s]['qty'] * 100 * mark(pos[s])
            return e

        def put_margin():
            return sum(margin.short_option(P[x].close[d], pos[x]['K'], pos[x]['last']) * pos[x]['qty']
                       for x in syms if pos[x] and d in P[x].index)

        # entries
        for s in syms:
            if pos[s] or (s, d) not in picks:
                continue
            r = picks[(s, d)]
            eq = equity()
            prem = r.prem * (1 - SLIP)
            m = margin.short_option(r.S, r.strike, r.prem)
            sv = sum(shares[x] * spot(x) for x in syms)
            avail = margin.buying_power(eq, put_margin(), sv, p.stock_init)
            n = int(max(0, min(np.floor(alloc(s, eq) / m), np.floor(avail / m))))
            if n < 1:
                events.append((str(d.date()), f'{s}: 0 contracts (margin/contract {m:,.0f})'))
                continue
            cash += prem * 100 * n - FEE * n
            inc['fees'] += FEE * n
            pos[s] = dict(symbol=s, contract=r.contract, K=r.strike, exp=r.expiration, qty=n, prem=prem,
                          entry_date=str(d.date()), S_entry=r.S, delta=round(r.delta, 3), iv=round(r.iv, 3),
                          dte=int(r.dte), margin=m * n, last=r.prem, close=r.prem)
        # maintenance margin call: sell shares pro rata at the close
        eq = equity()
        sv = sum(shares[s] * spot(s) for s in syms)
        pm = sum(margin.short_option(spot(s), pos[s]['K'], pos[s]['last']) * pos[s]['qty'] for s in syms if pos[s])
        x = margin.maintenance_call(eq, sv, pm, p.maint_rate, p.maint_overshoot)
        if x > 0:
            frac = x / sv
            for s in syms:
                if shares[s]:
                    q = shares[s] * frac
                    if p.whole_shares:
                        q = min(shares[s], math.ceil(q))
                    sell_shares(s, q)
            req = p.maint_rate * sv + pm
            margin_calls.append((str(d.date()), round(x), round(eq)))
            events.append((str(d.date()), f'MARGIN CALL: equity {eq:,.0f} < req {req:,.0f}; sold {x:,.0f} of shares'))
            eq = equity()
        shv = sum(shares[s] * (P[s].close[d] if d in P[s].index else P[s].close[:d].iloc[-1]) for s in syms)
        pmar = put_margin()
        util = (pmar + 0.5 * shv) / eq if eq > 0 else 9
        max_util = max(max_util, util)
        curve.append(dict(date=d, equity=eq, cash=cash, shares_value=shv, put_margin=pmar, util=util,
                          open_puts=sum(1 for s in syms if pos[s])))
        prev = d

    tr = pd.DataFrame(trades)
    if len(tr):
        legs = np.where(tr.reason.isin(['take profit', 'split']), 2, 1)
        tr['pnl'] = (tr.prem - tr.exit_px) * tr.qty * 100 - legs * FEE * tr.qty
        # assigned: the put leg's loss at assignment (strike - close) x shares, as if the shares were sold there
        tr['pnl_at_assign'] = tr.pnl - np.where(tr.reason == 'assigned', (tr.K - tr.get('S_exit', 0)) * 100 * tr.qty, 0)
    res = Result(p, pd.DataFrame(curve).set_index('date'), tr, events, inc, shares,
                 [q for q in pos.values() if q], margin_calls, max_util, end, px, picks)
    res.recon = reconcile(res)
    return res


def reconcile(res):
    """Ledger: start + closed option P&L - fees + open put P&L + dividends + interest + share value - assignment
    cost + share sale proceeds. Equals the final equity when the cash bookkeeping is right."""
    tr, inc, cv = res.trades, res.inc, res.curve
    opt_closed = ((tr.prem - tr.exit_px) * tr.qty * 100).sum() - inc['fees']
    assigned = tr[tr.reason == 'assigned']
    assign_cost = (assigned.K * 100 * assigned.qty).sum()
    open_mtm = -sum(q['qty'] * 100 * q['last'] for q in res.open_end) + sum(q['prem'] * q['qty'] * 100
                                                                            for q in res.open_end)
    return (res.params.capital + opt_closed + open_mtm + inc['div'] + inc['interest'] + cv.shares_value.iloc[-1]
            - assign_cost + inc['sold'])
