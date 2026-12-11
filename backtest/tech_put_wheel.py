"""Tech basket: 15-delta / 45-DTE short puts, 30% of equity in Reg-T margin, buy back at 70% profit,
hold any shares assigned (no calls). Daily-close simulation straight from the lake (read-only), on slbt.wheel.

Rules
- Universe AAPL MSFT NVDA GOOGL META, start flat in cash (stock arrives only through assignment).
- Each session, every name without an open put sells one: the listed expiry nearest 45 DTE (36..54), the strike whose
  Black-Scholes delta (IV backed out of that day's put close, r = 1M par yield, q = TTM dividends / S) is closest to -0.15.
- Size: floor(0.30 x equity / 5 / Reg-T margin per contract), capped by Reg-T buying power left (equity - open put
  margin - 50% of held shares); margin = 100 x (premium + max(20% S - OTM, 10% K)).
- Exit: buy back at the close once the put's close <= 30% of the entry premium; else hold to expiry.
  Expiry settles on the raw close: S < K -> assigned (cash -= K x 100 x n, shares += 100 x n, held), else worthless.
- Costs: 3% of premium slippage on each option fill + $0.65/contract. Cash earns the 1M yield; a negative balance
  (margin loan) pays yield + 1.5%. Dividends on held shares credited on the ex-date. Maintenance call when equity <
  30% of shares + put margin: sell shares pro rata to 10% past compliance (5 bps).

    uv run python tech_put_wheel.py [--start 2024-02-01] [--bp 0.30] [--capital 500000] [--tp 0.70] [--delta 0.15]
        [--audit-fixes | --intrinsic-floor --split-roll --dte-window 7,90 --min-premium 0.05 --rates rates_daily]
        [--whole-shares] [--assigned hold|sell] [--out tech_put_wheel]
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from slbt import lake, metrics, wheel

SYMS = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'META']
RESULTS = Path(__file__).resolve().parent / 'results'


def report(res, out):
    p, cv, tr, inc = res.params, res.curve, res.trades, res.inc
    out.mkdir(parents=True, exist_ok=True)
    cv.to_csv(out / 'equity.csv')
    tr.to_csv(out / 'trades.csv', index=False)
    st = metrics.stats(cv.equity)
    sb = metrics.stats(metrics.buy_hold(res.px, p.capital).reindex(cv.index).ffill())
    opt_closed = ((tr.prem - tr.exit_px) * tr.qty * 100).sum() - inc['fees']
    assigned = tr[tr.reason == 'assigned']
    on = [k for k in ('intrinsic_floor', 'split_roll', 'whole_shares') if getattr(p, k)]
    on += [f'dte_window={p.dte_window}'] * (tuple(p.dte_window) != (36, 54))
    on += [f'min_premium={p.min_premium}'] * bool(p.min_premium) + [f'rates={p.rates}'] * (p.rates != 'treasury')
    on += [f'assigned={p.assigned}'] * (p.assigned != 'hold')
    print(f"\nTech short puts {p.put_delta:.2f}d/{p.target_dte}dte TP{p.take_profit:.0%}, {p.bp_pct:.0%} BP, "
          f"{p.assigned} assigned | {cv.index[0].date()}..{cv.index[-1].date()}" + (f" | options: {', '.join(on)}" if on else ''))
    print(f"  final {st['final']:,.2f}  total {st['total']:+.1%}  CAGR {st['cagr']:+.1%}  maxDD {st['maxdd']:.1%}  Sharpe {st['sharpe']:.2f}")
    print(f"  B&H   {sb['final']:,.0f}  total {sb['total']:+.1%}  CAGR {sb['cagr']:+.1%}  maxDD {sb['maxdd']:.1%}  Sharpe {sb['sharpe']:.2f}")
    print(f"  reconcile: sim {st['final']:,.2f} vs ledger {res.recon:,.2f} (diff {st['final'] - res.recon:,.2f})")
    print(f"  trades {len(tr)}: " + ', '.join(f'{k} {v}' for k, v in tr.reason.value_counts().items()))
    print(f"  option P&L closed {opt_closed:,.0f}  dividends {inc['div']:,.0f}  interest {inc['interest']:,.0f}  fees {inc['fees']:,.0f}")
    print(f"  assignments {len(assigned)}; shares end " + ', '.join(f'{k} {v:g}' for k, v in res.shares.items() if v))
    print(f"  min cash {cv.cash.min():,.0f}  max margin util {res.max_util:.2f}x  max put margin {cv.put_margin.max():,.0f}")
    w = tr.pnl_at_assign.idxmin()
    print(f"  worst trade {tr.pnl_at_assign.min():,.0f} incl. assignment loss ({tr.loc[w, 'contract']}), "
          f"best {tr.pnl.max():,.0f}")
    print(f"  margin calls {len(res.margin_calls)}: " + '; '.join(f'{d} sold {x:,}' for d, x, _ in res.margin_calls[:12]))
    print('  events:', *[e for e in res.events if 'MARGIN' in e[1] or 'roll' in e[1]][:14], sep='\n    ')
    json.dump(dict(stats=st, bench=sb, recon=res.recon, inc=inc, params=vars(p)), open(out / 'stats.json', 'w'),
              default=str, indent=1)
    return st


def params_from_args(a):
    fix = a.audit_fixes
    win = tuple(int(x) for x in (a.dte_window or ('7,90' if fix else '36,54')).split(','))
    return wheel.Params(symbols=SYMS, start=a.start, capital=a.capital, bp_pct=a.bp, put_delta=a.delta,
                        take_profit=a.tp, assigned=a.assigned, dte_window=win,
                        intrinsic_floor=a.intrinsic_floor or fix, split_roll=a.split_roll or fix,
                        min_premium=a.min_premium if a.min_premium is not None else (0.05 if fix else 0.0),
                        rates=a.rates or ('rates_daily' if fix else 'treasury'), whole_shares=a.whole_shares)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--start', default='2024-02-01')
    ap.add_argument('--capital', type=float, default=500_000)
    ap.add_argument('--bp', type=float, default=0.30)
    ap.add_argument('--delta', type=float, default=0.15)
    ap.add_argument('--tp', type=float, default=0.70)
    ap.add_argument('--assigned', default='hold', choices=['hold', 'sell'])
    ap.add_argument('--audit-fixes', action='store_true', help='all data-audit options on (defaults below)')
    ap.add_argument('--intrinsic-floor', action='store_true', help='mark/exit puts at max(close, K - S)')
    ap.add_argument('--split-roll', action='store_true', help='roll an open put to the re-listed strike/ratio contract')
    ap.add_argument('--dte-window', help='candidate DTE window lo,hi (default 36,54; 7,90 with --audit-fixes)')
    ap.add_argument('--min-premium', type=float, help='candidate put close >= this (0.05 with --audit-fixes)')
    ap.add_argument('--rates', choices=['treasury', 'rates_daily'], help='1M rate source (rates_daily with --audit-fixes)')
    ap.add_argument('--whole-shares', action='store_true', help='margin-call sales in whole shares')
    ap.add_argument('--out', default='tech_put_wheel', help='results/<out>/')
    a = ap.parse_args()
    res = wheel.simulate(lake.connect(), params_from_args(a))
    report(res, RESULTS / a.out)
