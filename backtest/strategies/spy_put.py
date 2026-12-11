"""SPY 30-delta short put, monthly, sized to 30% of buying power; replays signals/spy_put.parquet.

Execution is ShortPutStrategy's (sell at the trade_date close, buy back at the exit_date close,
engine expiry/assignment otherwise). Only sizing differs: at entry,

    contracts = floor(BP_FRACTION x account equity / Reg-T margin per contract)
    Reg-T margin per contract = 100 x (premium + max(20% x S - OTM, 10% x K)),  OTM = max(S - K, 0)

with equity = balance + unrealized PnL of open positions, premium = the entry bar's close and
S = SPY's raw close that session (from the signal row).
"""
from __future__ import annotations

import math

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import BestPriceFillModel
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import AccountType, OmsType, PriceType
from nautilus_trader.model.instruments import OptionContract
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from strategies import short_put
from strategies.short_put import VENUE, ShortPutConfig, ShortPutStrategy, Trade, session_date

STARTING_BALANCE = Money(150_000, USD)
BP_FRACTION = 0.30


def reg_t_margin(S: float, K: float, premium: float) -> float:
    return 100.0 * (premium + max(0.20 * S - max(S - K, 0.0), 0.10 * K))


class SpyPutStrategy(ShortPutStrategy):
    def __init__(self, config, trades, underlyings, spot: dict):
        super().__init__(config, trades, underlyings)
        self.spot = spot  # contract -> SPY raw close on its trade_date
        self.sizing: list[dict] = []

    def _equity(self) -> float:
        account = self.portfolio.account(VENUE)
        eq = account.balance_total(USD).as_double()
        for pos in self.cache.positions_open(venue=VENUE):
            px = self.cache.price(pos.instrument_id, PriceType.LAST)
            px = pos.avg_px_open if px is None else px.as_double()
            inst = self.cache.instrument(pos.instrument_id)
            # Option premium is already in the balance (see run.py EquityRecorder): count options at market value.
            base = 0.0 if isinstance(inst, OptionContract) else pos.avg_px_open
            eq += float(pos.signed_qty) * (px - base) * float(inst.multiplier)
        return eq

    def on_bar(self, bar: Bar) -> None:
        instrument = self.cache.instrument(bar.bar_type.instrument_id)
        if isinstance(instrument, OptionContract):
            day = session_date(bar.ts_event)
            for t in self._by_contract.get(instrument.id.symbol.value, ()):
                if t.state == "pending" and day == t.trade_date:
                    S, K, prem = self.spot[t.contract], float(instrument.strike_price), float(bar.close)
                    eq, margin = self._equity(), reg_t_margin(S, K, prem)
                    t.quantity = math.floor(BP_FRACTION * eq / margin)
                    self.sizing.append({"trade_date": str(day), "contract": t.contract, "equity": round(eq, 2),
                                        "margin_per_contract": round(margin, 2), "contracts": t.quantity,
                                        "notional": t.quantity * K * 100})
                    if t.quantity <= 0:
                        t.state, t.closed_by = "closed", "skipped: 0 contracts"
                        self.skipped_entries.append(self._row(t, reason="equity too small for one contract"))
        super().on_bar(bar)


def summary_notes(engine: BacktestEngine) -> list[str]:
    lines = short_put.summary_notes(engine)
    for s in engine.trader.strategies():
        if not isinstance(s, SpyPutStrategy) or not s.sizing:
            continue
        sz = pd.DataFrame(s.sizing)
        lines += ["", "## Sizing (30% of Reg-T buying power)", "",
                  f"- Contracts per entry: {sz.contracts.min()}..{sz.contracts.max()} (mean {sz.contracts.mean():.1f}); "
                  f"strike notional {sz.notional.min():,.0f}..{sz.notional.max():,.0f} USD "
                  f"({(sz.notional / sz.equity).mean():.2f}x equity on average)", "",
                  "| entry | contract | equity | margin/contract | contracts |", "|---|---|---:|---:|---:|"]
        lines += [f"| {r.trade_date} | {r.contract} | {r.equity:,.0f} | {r.margin_per_contract:,.0f} | {r.contracts} |"
                  for r in sz.itertuples()]
        trades = pd.DataFrame([s._row(t) for t in s.trades if t.entry_px is not None and t.exit_px is not None])
        if len(trades):
            trades["pnl"] = (trades.entry_px - trades.exit_px) * trades.quantity * 100
            lines += ["", f"- Winning closed cycles (before fees): {(trades.pnl > 0).sum()} of {len(trades)}; "
                      f"worst {trades.pnl.min():,.0f} USD ({trades.loc[trades.pnl.idxmin(), 'contract']}), "
                      f"best {trades.pnl.max():,.0f} USD"]
    return lines


def build(engine: BacktestEngine, catalog: ParquetDataCatalog, signals: pd.DataFrame,
          start: pd.Timestamp, end: pd.Timestamp) -> SpyPutStrategy:
    sig = signals.copy()
    for col in ("trade_date", "exit_date", "expiration"):
        sig[col] = pd.to_datetime(sig[col]).dt.date
    sig = sig[(sig.trade_date >= start.date()) & (sig.trade_date <= end.date())]
    engine.add_venue(venue=VENUE, oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
                     starting_balances=[STARTING_BALANCE], base_currency=USD, bar_execution=True,
                     fill_model=BestPriceFillModel())
    insts = catalog.instruments()
    for inst in insts:
        engine.add_instrument(inst)
    under_ids = [str(i.id) for i in insts if not isinstance(i, OptionContract)]
    bar_types = [f"{i.id}-{short_put.BAR_SPEC}" for i in insts]
    bars = catalog.bars(bar_types=bar_types, start=start.value, end=end.value)
    engine.add_data(bars)
    print(f"spy_put: {len(insts) - len(under_ids)} options, {len(bars)} bars, {len(sig)} entries")
    trades = [Trade(contract=r.contract, underlying=r.underlying, quantity=0, trade_date=r.trade_date,
                    exit_date=r.exit_date, expiration=r.expiration) for r in sig.itertuples()]
    strategy = SpyPutStrategy(ShortPutConfig(strategy_id="SPY_PUT-001"), trades, under_ids,
                              dict(zip(sig.contract, sig.underlying_close.astype(float))))
    engine.add_strategy(strategy)
    return strategy
