"""Monthly value rebalance: hold the signal file's names at their target weights.

Signals (signals/value_equity.parquet: trade_date, symbol, weight) are already free of
look-ahead: trade_date is the session after the month-end the signal was computed on.

On each trade_date a time alert fires after that session's close. By then the engine has
processed the session's daily bars (stamped at the close), so the matching engine's book
sits at the close and market orders fill there.

The rebalance runs in two phases because the account is a CASH account. Nautilus
credits the proceeds of a sell only when it fills, and an account whose balance would go
negative raises. The sells go out first; the buys follow a minute later, capped by the
free cash.
"""
from __future__ import annotations

import math
from collections import defaultdict

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.instruments import Equity
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.catalog import ParquetDataCatalog
from nautilus_trader.trading.strategy import Strategy

VENUE = Venue("SIM")
STARTING_CASH = 1_000_000
# Alerts in UTC on each trade_date. The latest regular close is 16:00 ET = 21:00 UTC
# (EST), so 22:00 UTC is after every session's close and before the next session's bars.
SELL_AT = pd.Timedelta(hours=22)
BUY_AT = pd.Timedelta(hours=22, minutes=1)
# Weights are applied to equity × (1 − CASH_BUFFER). The buffer covers the 5 bps fees on
# both legs, so the buys never ask for more cash than the sells freed.
CASH_BUFFER = 0.005


def instrument_id(symbol: str) -> InstrumentId:
    return InstrumentId.from_str(f"{symbol.replace('.', '-')}.{VENUE}")


def bar_type(iid: InstrumentId) -> BarType:
    return BarType.from_str(f"{iid}-1-DAY-LAST-EXTERNAL")


class ValueEquityConfig(StrategyConfig, frozen=True):
    cash_buffer: float = CASH_BUFFER


class ValueEquityStrategy(Strategy):
    def __init__(self, config: ValueEquityConfig, targets: dict[pd.Timestamp, dict[InstrumentId, float]]):
        super().__init__(config)
        self.targets = targets  # trade_date (UTC midnight) -> {instrument_id: weight}
        self.pending: dict[InstrumentId, int] = {}  # target qty for the buy phase
        self.skipped: list[tuple[str, str, str]] = []  # (trade_date, instrument, reason)

    # -- lifecycle --------------------------------------------------------------------
    def on_start(self) -> None:
        ids = {iid for weights in self.targets.values() for iid in weights}
        for iid in sorted(ids, key=str):
            if self.cache.instrument(iid) is not None:
                self.subscribe_bars(bar_type(iid))
        now = self.clock.utc_now()
        for day in sorted(self.targets):
            if day + SELL_AT <= now:
                continue
            tag = day.strftime("%Y%m%d")
            self.clock.set_time_alert(f"rebalance-sell-{tag}", day + SELL_AT, callback=self._on_sell_phase)
            self.clock.set_time_alert(f"rebalance-buy-{tag}", day + BUY_AT, callback=self._on_buy_phase)

    # -- helpers ----------------------------------------------------------------------
    def _close(self, iid: InstrumentId) -> float | None:
        bar = self.cache.bar(bar_type(iid))
        return None if bar is None else bar.close.as_double()

    def _held(self) -> dict[InstrumentId, int]:
        held: dict[InstrumentId, int] = defaultdict(int)
        for pos in self.cache.positions_open(venue=VENUE, strategy_id=self.id):
            held[pos.instrument_id] += int(pos.signed_qty)
        return {k: v for k, v in held.items() if v}

    def _equity(self) -> float:
        account = self.portfolio.account(VENUE)
        cash = account.balance_total(USD).as_double()
        value = 0.0
        for iid, qty in self._held().items():
            px = self._close(iid)
            if px is None:  # no bar yet: fall back to the entry price
                px = next(p.avg_px_open for p in self.cache.positions_open(instrument_id=iid))
            value += qty * px
        return cash + value

    def _submit(self, iid: InstrumentId, side: OrderSide, qty: int) -> None:
        instrument = self.cache.instrument(iid)
        order = self.order_factory.market(
            instrument_id=iid,
            order_side=side,
            quantity=instrument.make_qty(qty),
            time_in_force=TimeInForce.DAY,
        )
        self.submit_order(order)

    # -- rebalance --------------------------------------------------------------------
    def _on_sell_phase(self, event) -> None:
        day = pd.Timestamp(event.ts_event, unit="ns", tz="UTC").normalize()
        weights = self.targets.get(day, {})
        equity = self._equity()
        budget = equity * (1.0 - self.config.cash_buffer)
        tag = day.date().isoformat()

        targets: dict[InstrumentId, int] = {}
        for iid, weight in weights.items():
            if self.cache.instrument(iid) is None:
                self.skipped.append((tag, str(iid), "no instrument in catalog"))
                continue
            px = self._close(iid)
            if px is None or px <= 0:
                self.skipped.append((tag, str(iid), "no bar on or before trade_date"))
                continue
            qty = math.floor(weight * budget / px)
            if qty > 0:
                targets[iid] = qty

        held = self._held()
        for iid, qty in sorted(held.items(), key=lambda kv: str(kv[0])):
            delta = targets.get(iid, 0) - qty
            if delta < 0:
                self._submit(iid, OrderSide.SELL, -delta)
        self.pending = targets
        self.log.info(f"Rebalance {tag}: equity={equity:,.0f} targets={len(targets)} held={len(held)}")

    def _on_buy_phase(self, event) -> None:
        targets, self.pending = self.pending, {}
        held = self._held()
        free = self.portfolio.account(VENUE).balance_free(USD).as_double()
        for iid, target in sorted(targets.items(), key=lambda kv: str(kv[0])):
            delta = target - held.get(iid, 0)
            if delta <= 0:
                continue
            instrument = self.cache.instrument(iid)
            px = self._close(iid)
            cost_per = px * (1.0 + float(instrument.taker_fee))
            affordable = math.floor(free / cost_per)
            qty = min(delta, affordable)
            if qty < delta:
                day = pd.Timestamp(event.ts_event, unit="ns", tz="UTC").date().isoformat()
                self.skipped.append((day, str(iid), f"cash-capped {delta} -> {qty}"))
            if qty <= 0:
                continue
            self._submit(iid, OrderSide.BUY, qty)
            free -= qty * cost_per


def load_targets(signals: pd.DataFrame, start: pd.Timestamp, end: pd.Timestamp) -> dict[pd.Timestamp, dict[InstrumentId, float]]:
    df = signals.copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"]).dt.tz_localize("UTC")
    df = df[(df["trade_date"] >= start.normalize()) & (df["trade_date"] <= end)]
    targets: dict[pd.Timestamp, dict[InstrumentId, float]] = {}
    for day, grp in df.groupby("trade_date"):
        targets[day] = {instrument_id(s): float(w) for s, w in zip(grp["symbol"], grp["weight"]) if w > 0}
    return targets


def build(
    engine: BacktestEngine,
    catalog: ParquetDataCatalog,
    signals: pd.DataFrame,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> None:
    targets = load_targets(signals, start, end)
    if not targets:
        raise SystemExit(f"value_equity: no signal trade_dates in [{start.date()}, {end.date()}]")

    engine.add_venue(
        venue=VENUE,
        oms_type=OmsType.NETTING,
        account_type=AccountType.CASH,
        base_currency=USD,
        starting_balances=[Money(STARTING_CASH, USD)],
        bar_execution=True,
    )

    wanted = sorted({str(iid) for weights in targets.values() for iid in weights})
    instruments = [i for i in catalog.instruments(instrument_type=Equity, instrument_ids=wanted)]
    found = {str(i.id) for i in instruments}
    missing = sorted(set(wanted) - found)
    if missing:
        print(f"value_equity: {len(missing)} signal symbols have no catalog instrument, e.g. {missing[:5]}")
    for instrument in instruments:
        engine.add_instrument(instrument)

    bar_types = [str(bar_type(i.id)) for i in instruments]
    bars = catalog.bars(bar_types=bar_types, start=start.value, end=end.value) if bar_types else []
    if not bars:
        raise SystemExit("value_equity: catalog has no bars for the signal symbols in range")
    engine.add_data(bars)
    print(f"value_equity: {len(targets)} rebalances, {len(instruments)} instruments, {len(bars):,} bars")

    engine.add_strategy(ValueEquityStrategy(ValueEquityConfig(), targets))
