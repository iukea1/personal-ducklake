"""Tech short-put wheel (tech_put_wheel.py rules) replayed on NautilusTrader 1.231.

Selection comes from slbt (same chain, greeks and picks as the daily-close sim); Nautilus does fills, the
account, and expiry (ITM puts settle physically into <SYM>-RAW.SIM shares, which are held). slbt.nautilus_ext adds
what 1.231 lacks: slippage+fee model, Reg-T margin model (locked/free only), interest + dividends (CashFlowModule),
and strategy-side maintenance calls. Per session (bars at the close, then timers):
  close+1ns  engine expiry (underlying = that close)      close+2ns  split closes, expiry bookkeeping, take profits
  close+3..7 one entry per symbol (sized on fresh equity)  close+10   maintenance check   close+11  equity mark
Writes results/tech_put_nautilus-<ts>/ (equity.csv, fills.csv, trades.csv, summary.md) and compares with slbt.wheel.

    uv run python run_tech_put_nautilus.py [--start 2024-02-01] [--capital 500000] [--skip-export]
"""
import argparse
import sys
import warnings
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig  # noqa: E402
from nautilus_trader.backtest.models import BestPriceFillModel  # noqa: E402
from nautilus_trader.config import LoggingConfig, StrategyConfig  # noqa: E402
from nautilus_trader.model.currencies import USD  # noqa: E402
from nautilus_trader.model.data import BarType  # noqa: E402
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, PriceType, TimeInForce  # noqa: E402
from nautilus_trader.model.identifiers import InstrumentId, Venue  # noqa: E402
from nautilus_trader.model.instruments import OptionContract  # noqa: E402
from nautilus_trader.model.objects import Money  # noqa: E402
from nautilus_trader.persistence.catalog import ParquetDataCatalog  # noqa: E402
from nautilus_trader.trading.strategy import Strategy  # noqa: E402

from slbt import greeks, lake, margin, metrics, wheel  # noqa: E402
from slbt.nautilus_ext import (CashFlowModule, MarginCallMixin, RegTOptionMarginModel, SlippageFeeModel,  # noqa: E402
                               catalog_for_basket, ny_date)

warnings.filterwarnings('ignore', message='Timestamp.utcnow is deprecated')
SYMS = ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'META']
VENUE = Venue('SIM')
CATALOG = HERE / 'catalog_slbt'
BAR = '1-DAY-LAST-EXTERNAL'


def raw_id(sym):
    return InstrumentId.from_str(f'{sym}-RAW.SIM')


def opt_id(contract):
    return InstrumentId.from_str(f'{contract}.SIM')


class TechPutConfig(StrategyConfig, frozen=True):
    strategy_id: str = 'TECH_PUT-001'


class TechPutStrategy(MarginCallMixin, Strategy):
    def __init__(self, p, picks, sessions, splits):
        super().__init__(TechPutConfig())
        self.p, self.picks, self.sessions, self.splits = p, picks, sessions, splits
        self.venue = VENUE
        self.syms = list(p.symbols)
        self.pos = {s: None for s in self.syms}
        self.trades, self.curve, self.events, self.margin_calls = [], [], [], []
        self.bar_day = {}     # instrument id -> session date of its last bar
        self._orders = {}     # client order id -> dict to receive the fill price

    # ---- wiring
    def on_start(self):
        for inst in self.cache.instruments():
            self.subscribe_bars(BarType.from_str(f'{inst.id}-{BAR}'))
        for d, close_ns in self.sessions.items():
            tag = d.strftime('%Y%m%d')
            self.clock.set_time_alert_ns(f'x{tag}', close_ns + 2, self._on_exits)
            for i, s in enumerate(self.syms):
                self.clock.set_time_alert_ns(f'e{tag}{s}', close_ns + 3 + i, self._on_entry)
            self.clock.set_time_alert_ns(f'm{tag}', close_ns + 10, self._on_maint)
            self.clock.set_time_alert_ns(f'r{tag}', close_ns + 11, self._on_record)

    def on_bar(self, bar):
        self.bar_day[bar.bar_type.instrument_id] = ny_date(bar.ts_event)

    def on_order_filled(self, event):
        hit = self._orders.get(event.client_order_id)
        if hit is not None:
            rec, key = hit
            rec[key] = float(event.last_px)
            if key == 'entry_px':
                rec['prem'] = rec['entry_px'] * (1 - self.p.slippage)

    # ---- state from Nautilus
    def last(self, iid):
        return self.cache.price(iid, PriceType.LAST).as_double()

    def equity(self):
        """nt_cash + shares at last close - short puts at last close (options at market value)."""
        e = self.nt_cash()
        for pos in self.cache.positions_open(venue=VENUE):
            inst = self.cache.instrument(pos.instrument_id)
            e += float(pos.signed_qty) * self.last(pos.instrument_id) * float(inst.multiplier)
        return e

    def put_margin(self):
        m = 0.0
        for pos in self.cache.positions_open(venue=VENUE):
            inst = self.cache.instrument(pos.instrument_id)
            if isinstance(inst, OptionContract) and pos.is_short:
                S = self.last(InstrumentId.from_str(f'{inst.underlying}.SIM'))
                m += margin.short_option(S, inst.strike_price.as_double(), self.last(inst.id)) * float(pos.quantity)
        return m

    def share_value(self):
        return sum(q * px for q, px in self.share_positions().values())

    def _submit(self, iid, side, qty, rec, tag):
        order = self.order_factory.market(iid, side, self.cache.instrument(iid).make_qty(qty),
                                          time_in_force=TimeInForce.DAY, tags=[tag])
        self._orders[order.client_order_id] = (rec, 'entry_px' if tag == 'ENTRY' else 'exit_fill')
        self.submit_order(order)

    # ---- daily steps
    def _on_exits(self, event):
        d = ny_date(event.ts_event)
        for s in self.syms:
            ratio = self.splits.get(s, {}).get(d)
            if ratio and self.share_positions().get(raw_id(s)):
                self.events.append((str(d.date()), f'{s} split x{ratio:g} with shares held: NOT modelled'))
            q = self.pos[s]
            if ratio and q:  # contract re-listed: buy back at its last mark
                rec = {**q, 'exit_date': str(d.date()), 'reason': 'split'}
                self._submit(opt_id(q['contract']), OrderSide.BUY, q['qty'], rec, 'SPLIT_EXIT')
                self.trades.append(rec)
                self.pos[s] = None
        for s in self.syms:
            q = self.pos[s]
            if not q:
                continue
            iid, S = opt_id(q['contract']), self.last(raw_id(s))
            if d >= q['exp']:
                open_ = self.cache.positions_open(instrument_id=iid)
                reason = 'assigned' if S < q['K'] else 'expired'
                if open_:
                    reason += ' (engine did not settle)'
                self.trades.append({**q, 'exit_date': str(d.date()), 'exit_fill': 0.0, 'reason': reason, 'S_exit': S})
                self.pos[s] = None
            elif self.bar_day.get(iid) == d and self.last(iid) <= (1 - self.p.take_profit) * q['prem']:
                rec = {**q, 'exit_date': str(d.date()), 'reason': 'take profit', 'S_exit': S}
                self._submit(iid, OrderSide.BUY, q['qty'], rec, 'TP_EXIT')
                self.trades.append(rec)
                self.pos[s] = None

    def _on_entry(self, event):
        d, s = ny_date(event.ts_event), event.name[9:]
        if self.pos[s] or (s, d) not in self.picks:
            return
        r, p = self.picks[(s, d)], self.p
        eq = self.equity()
        m = margin.short_option(r.S, r.strike, r.prem)
        avail = margin.buying_power(eq, self.put_margin(), self.share_value(), p.stock_init)
        n = int(max(0, min(np.floor(p.bp_pct * eq / len(self.syms) / m), np.floor(avail / m))))
        if n < 1:
            self.events.append((str(d.date()), f'{s}: 0 contracts (margin/contract {m:,.0f})'))
            return
        q = dict(symbol=s, contract=r.contract, K=r.strike, exp=r.expiration, qty=n, entry_date=str(d.date()),
                 S_entry=r.S, delta=round(r.delta, 3), iv=round(r.iv, 3), dte=int(r.dte), equity_at_entry=eq)
        self.pos[s] = q
        self._submit(opt_id(r.contract), OrderSide.SELL, n, q, 'ENTRY')

    def _on_maint(self, event):
        d = ny_date(event.ts_event)
        eq = self.equity()
        x, sells = self.maintenance_check(eq, self.put_margin(), self.p.maint_rate, self.p.maint_overshoot)
        if x > 0:
            self.margin_calls.append((str(d.date()), round(x), round(eq)))
            self.events.append((str(d.date()), f'MARGIN CALL: equity {eq:,.0f}; sell {x:,.0f}: '
                                + ', '.join(f'{i.symbol.value} {n:g}' for i, n in sells)))

    def _on_record(self, event):
        acct = self.portfolio.account(VENUE)
        self.curve.append(dict(date=ny_date(event.ts_event), equity=self.equity(), cash=self.nt_cash(),
                               shares_value=self.share_value(), put_margin=self.put_margin(),
                               nt_balance=acct.balance_total(USD).as_double(),
                               nt_locked=acct.balance_locked(USD).as_double(),
                               open_puts=sum(1 for q in self.pos.values() if q)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--start', default='2024-02-01')
    ap.add_argument('--capital', type=float, default=500_000)
    ap.add_argument('--skip-export', action='store_true', help='reuse catalog_slbt/')
    a = ap.parse_args()
    p = wheel.Params(symbols=SYMS, start=a.start, capital=a.capital)
    con = lake.connect()
    data = wheel.load(con, p)
    px, div, rate, ch, end = data
    picks = wheel.pick_map(ch, p)

    # IV/delta cross-check against Nautilus' own Black-Scholes on the picked rows
    sample = pd.DataFrame([r._asdict() for r in picks.values()])
    _, diff = greeks.check_against_nautilus(sample)
    print(f'greeks vs nautilus imply_vol_and_greeks on {len(sample)} picks: max |dIV| {diff["iv"]:.2e}, '
          f'max |ddelta| {diff["delta"]:.2e}')

    # reference: slbt sim, fractional (the default) and whole-share margin-call sales (as Nautilus must)
    sim = wheel.simulate(con, p, data, verbose=False)
    sim_w = wheel.simulate(con, replace(p, whole_shares=True), data, verbose=False)

    contracts = (sample.groupby('contract').agg(symbol=('symbol', 'first'), first=('d', 'min'),
                                                expiration=('expiration', 'first'), strike=('strike', 'first'))
                 .reset_index())
    if not a.skip_export:
        info = catalog_for_basket(con, SYMS, p.start, end, contracts, CATALOG)
        print(f"catalog_slbt: {info['options']} options, {info['option_bars']:,} option bars, "
              f"{info['equity_bars']:,} equity bars; contracts without bars: {len(info['no_bars'])}")
    sess = con.execute("""SELECT trade_date AS d, epoch_ns(close_at) AS close_ns FROM lake.sessions
        WHERE trade_date BETWEEN ? AND ? ORDER BY 1""", [pd.Timestamp(p.start).date(), end.date()]).df()
    sessions = dict(zip(pd.to_datetime(sess.d), sess.close_ns.astype('int64')))
    P = {s: g.set_index('trade_date') for s, g in px.groupby('symbol')}
    splits = {}
    for s, g in P.items():
        g = g.sort_index()
        r = g.split_factor / g.split_factor.shift()
        splits[s] = {d: float(v) for d, v in r[(r - 1).abs() > 1e-9].items()}
    days = sorted(set(px.trade_date))
    rser = rate.set_index('rate_date').r.reindex(pd.DatetimeIndex(days), method='ffill').bfill()
    dmap = {f'{s}-RAW': dict(zip(g.ex_date, g.amount)) for s, g in div.groupby('symbol')}

    # ---- engine
    engine = BacktestEngine(config=BacktestEngineConfig(trader_id='BACKTESTER-001',
                                                        logging=LoggingConfig(log_level='ERROR')))
    margin_model = RegTOptionMarginModel(p.stock_init, p.maint_rate)
    cashflow = CashFlowModule(rser, dmap, p.loan_spread)
    engine.add_venue(venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     starting_balances=[Money(p.capital, USD)], base_currency=USD, bar_execution=True,
                     fill_model=BestPriceFillModel(), margin_model=margin_model, modules=[cashflow],
                     fee_model=SlippageFeeModel(p.fee_per_contract, p.slippage, p.stock_bps))
    margin_model.bind(engine.cache)
    catalog = ParquetDataCatalog(str(CATALOG))
    insts = catalog.instruments()
    for inst in insts:
        engine.add_instrument(inst)
    start_ns = pd.Timestamp(p.start, tz='UTC').value
    end_ns = int(sessions[max(sessions)]) + 60_000_000_000
    bars = catalog.bars(bar_types=[f'{i.id}-{BAR}' for i in insts], start=start_ns, end=end_ns)
    engine.add_data(bars)
    strat = TechPutStrategy(p, picks, sessions, splits)
    engine.add_strategy(strat)
    print(f'engine: {len(insts)} instruments, {len(bars):,} bars, {len(sessions)} sessions')
    engine.run(start=pd.Timestamp(start_ns, tz='UTC'), end=pd.Timestamp(end_ns, tz='UTC'))

    # ---- outputs
    out = HERE / 'results' / f'tech_put_nautilus-{pd.Timestamp.now():%Y%m%d-%H%M%S}'
    out.mkdir(parents=True, exist_ok=True)
    fills = engine.trader.generate_fills_report()
    fills.to_csv(out / 'fills.csv')
    cv = pd.DataFrame(strat.curve).set_index('date')
    cv.to_csv(out / 'equity.csv')
    tr = pd.DataFrame(strat.trades)
    tr['exit_px'] = tr.exit_fill * (1 + p.slippage)   # 0 for engine expiry/assignment
    tr['pnl'] = (tr.prem - tr.exit_px) * tr.qty * 100 - np.where(tr.exit_fill > 0, 2, 1) * p.fee_per_contract * tr.qty
    tr.to_csv(out / 'trades.csv', index=False)

    # reconcile from fills: start + sum(sign x px x qty x multiplier) - commissions + interest + dividends
    #                       + open positions at last close (shares long, short puts negative)
    mult = {str(i.id): float(i.multiplier) for i in insts}
    sgn = fills.order_side.map({'SELL': 1, 'BUY': -1})
    flows = (sgn * fills.last_px.astype(float) * fills.last_qty.astype(float) * fills.instrument_id.astype(str).map(mult)).sum()
    comm = fills.commissions.astype(str).str.extract(r'([-\d.]+)')[0].astype(float).sum() if 'commissions' in fills \
        else fills.commission.astype(str).str.split().str[0].astype(float).sum()
    open_val = sum(float(pos.signed_qty) * strat.last(pos.instrument_id) * float(engine.cache.instrument(pos.instrument_id).multiplier)
                   for pos in engine.cache.positions_open(venue=VENUE))
    ledger = p.capital + flows - comm + cashflow.totals['interest'] + cashflow.totals['dividends'] + open_val
    final = cv.equity.iloc[-1]

    st, ss, sw = metrics.stats(cv.equity), metrics.stats(sim.curve.equity), metrics.stats(sim_w.curve.equity)
    reasons = tr.reason.value_counts()
    # trade-by-trade vs the whole-share sim
    keys = ['contract', 'entry_date']
    cmp_ = tr.merge(sim_w.trades, on=keys, how='outer', suffixes=('_nt', '_sim'), indicator=True)
    qty_diff = cmp_[(cmp_._merge == 'both') & (cmp_.qty_nt != cmp_.qty_sim)]
    only_nt, only_sim = cmp_[cmp_._merge == 'left_only'], cmp_[cmp_._merge == 'right_only']
    curve_diff = (cv.equity - sim_w.curve.equity.reindex(cv.index)).abs()
    nt_mc = len(strat.margin_calls)

    lines = [
        '# Tech short-put wheel on NautilusTrader 1.231', '',
        f'Range {cv.index[0].date()}..{cv.index[-1].date()}, capital {p.capital:,.0f}, rules as tech_put_wheel.py '
        f'({p.put_delta:.2f} delta, {p.target_dte} DTE in {p.dte_window}, TP {p.take_profit:.0%}, {p.bp_pct:.0%} BP, '
        'hold assigned).', '',
        '| run | final | total | CAGR | maxDD | Sharpe | trades | assigned | margin calls |', '|---|---:|---:|---:|---:|---:|---:|---:|---:|',
        f"| Nautilus | {final:,.2f} | {st['total']:+.1%} | {st['cagr']:+.1%} | {st['maxdd']:.1%} | {st['sharpe']:.2f} | "
        f"{len(tr)} | {reasons.get('assigned', 0)} | {nt_mc} |",
        f"| slbt sim, whole-share sales | {sw['final']:,.2f} | {sw['total']:+.1%} | {sw['cagr']:+.1%} | {sw['maxdd']:.1%} | "
        f"{sw['sharpe']:.2f} | {len(sim_w.trades)} | {(sim_w.trades.reason == 'assigned').sum()} | {len(sim_w.margin_calls)} |",
        f"| slbt sim (tech_put_wheel.py) | {ss['final']:,.2f} | {ss['total']:+.1%} | {ss['cagr']:+.1%} | {ss['maxdd']:.1%} | "
        f"{ss['sharpe']:.2f} | {len(sim.trades)} | {(sim.trades.reason == 'assigned').sum()} | {len(sim.margin_calls)} |", '',
        '## Reconciliation (from fills)', '',
        f'- start {p.capital:,.2f} + fill cash flows {flows:,.2f} - commissions (incl. 3% slippage) {comm:,.2f} '
        f"+ interest {cashflow.totals['interest']:,.2f} + dividends {cashflow.totals['dividends']:,.2f} "
        f'+ open positions at last close {open_val:,.2f} = **{ledger:,.2f}**',
        f'- strategy equity mark {final:,.2f} (diff {final - ledger:,.2f}: the account books the realized P&L of '
        'each share sale in whole cents against a float average cost; the fill sum above is unrounded); Nautilus balance '
        f"{cv.nt_balance.iloc[-1]:,.2f}, locked (RegTOptionMarginModel, fill-time) {cv.nt_locked.iloc[-1]:,.2f}",
        f"- whole-share sim: interest {sim_w.inc['interest']:,.2f}, dividends {sim_w.inc['div']:,.2f}; option fees + "
        f"slippage + stock bps {sim_w.inc['fees'] + ((sim_w.trades.prem / (1 - p.slippage) * p.slippage) * sim_w.trades.qty * 100).sum() + ((sim_w.trades.exit_px - sim_w.trades.exit_px / (1 + p.slippage)) * sim_w.trades.qty * 100).sum():,.2f}",
        '- Fractional vs whole-share sim: margin-call sales are rounded up to whole shares in Nautilus (Equity has '
        'size_precision 0), so slightly more stock is sold; that alone moves the final equity by '
        f"{sw['final'] - ss['final']:,.2f}.", '',
        '## Nautilus vs slbt sim', '',
        f'- Trades: {len(tr)} vs {len(sim_w.trades)} (whole shares) / {len(sim.trades)} (fractional); '
        + ', '.join(f'{k} {v}' for k, v in reasons.items()),
        f'- Same contract and entry date in both: {(cmp_._merge == "both").sum()}; only Nautilus {len(only_nt)}, '
        f'only sim {len(only_sim)}; quantity differs on {len(qty_diff)}',
        f'- Daily equity |Nautilus - whole-share sim|: max {curve_diff.max():,.2f} (on {curve_diff.idxmax().date()}), '
        f'final {final - sw["final"]:,.2f}; vs fractional sim final {final - ss["final"]:,.2f}',
        f"- Greeks vs imply_vol_and_greeks on the {len(sample)} picks: max |dIV| {diff['iv']:.2e}, max |ddelta| {diff['delta']:.2e}",
        '', '### Margin calls (Nautilus)', ''] + [f'- {e[0]}: {e[1]}' for e in strat.events if 'MARGIN' in e[1]] + [
        '', '### Other events', ''] + [f'- {e[0]}: {e[1]}' for e in strat.events if 'MARGIN' not in e[1]][:20]
    if len(qty_diff):
        lines += ['', '### Quantity differences', '', '```', qty_diff[keys + ['qty_nt', 'qty_sim']].to_string(index=False), '```']
    if len(only_nt) or len(only_sim):
        lines += ['', '### Unmatched trades', '', '```', cmp_[cmp_._merge != 'both'][keys + ['_merge']].to_string(index=False), '```']
    (out / 'summary.md').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines[4:20]))
    print(f'\nresults: {out}')


if __name__ == '__main__':
    main()
