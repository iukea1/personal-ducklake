"""Monthly cash-secured short puts, replayed from signals/short_put.parquet.

The trade list (which put, how many, when to exit) is computed in export.py.
This strategy only executes it on daily bars:

- trade_date: after that session's bar, sell `quantity` puts at market. The
  order fills against the bar just processed, i.e. that session's close.
- exit_date: buy to close at that session's close. If the contract has no bar
  on exit_date, close on the first later bar up to the expiry-day close.
  If there is none, the position is left to the engine's expiry handling and
  the trade is recorded in `unclosed_at_expiry`.

Expiry in Nautilus 1.231 (OrderMatchingEngine.check_instrument_expiration):
at `expiration_ns` the engine looks up the underlying `<OptionContract.underlying>.SIM`
and its last price (trade tick, else last bar close). OTM puts are closed at
0.00; ITM puts are physically settled: the option closes at 0.00 and a long
underlying position opens at the strike. Without that underlying instrument
and price the engine only logs "No underlying instrument ..." and the short
put stays open (marked at its last bar). build() therefore adds the underlying
equities and their bars when the catalog has them, and the strategy sells any
assigned shares at the next underlying bar's close.

Attributes for run.py (read them after engine.run()):
- premium_collected: float, sum of entry fill price x qty x multiplier (USD, before fees)
- unclosed_at_expiry: list[dict], trades the strategy could not close itself
  (no bar between exit_date and expiry); `handled_by` says what the engine did
- assigned: list[dict], assigned share lots and the price they were sold at
- open_at_end: list[dict], trades still open when the run ended before expiry
- skipped_entries: list[dict], trades whose entry bar never arrived (no fill)
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import BestPriceFillModel
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
from nautilus_trader.model.events import OrderFilled, PositionClosed
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.instruments import OptionContract
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.catalog import ParquetDataCatalog
from nautilus_trader.trading.strategy import Strategy

VENUE = Venue("SIM")
BAR_SPEC = "1-DAY-LAST-EXTERNAL"
NY = "America/New_York"
STARTING_BALANCE = Money(1_000_000, USD)

# Client order id fragments of the engine's expiry settlement fills.
_EXPIRY_KINDS = {"-LEG-OTM-": "engine: expired worthless",
                 "-LEG-EX-": "engine: assigned (physical)",
                 "-LEG-CASH-": "engine: cash settled",
                 "EXPIRATION-LEG-": "engine: closed at market"}


def instrument_id(symbol: str) -> InstrumentId:
    return InstrumentId.from_str(f"{symbol.replace('.', '-')}.SIM")


def bar_type(symbol: str) -> BarType:
    return BarType.from_str(f"{instrument_id(symbol)}-{BAR_SPEC}")


def session_date(ts_ns: int):
    """Session (New York) date of a bar stamped at the session close."""
    return pd.Timestamp(ts_ns, tz="UTC").tz_convert(NY).date()


@dataclass
class Trade:
    contract: str
    underlying: str
    quantity: int
    trade_date: object  # datetime.date
    exit_date: object
    expiration: object
    state: str = "pending"  # pending -> opening -> open -> closing -> closed
    entry_px: float | None = None
    exit_px: float | None = None
    exit_session: object = None
    closed_by: str | None = None  # "strategy" or one of _EXPIRY_KINDS values


class ShortPutConfig(StrategyConfig, frozen=True):
    strategy_id: str | None = "SHORT_PUT-001"


class ShortPutStrategy(Strategy):
    def __init__(self, config: ShortPutConfig, trades: list[Trade], underlyings: list[str] = ()):
        super().__init__(config)
        self.trades = trades
        self.underlyings = list(underlyings)  # instrument id strings with bars in the engine
        self._by_contract: dict[str, list[Trade]] = {}
        for t in trades:
            self._by_contract.setdefault(t.contract, []).append(t)
        self._order_trade: dict = {}  # ClientOrderId -> Trade
        self._engine_fill: dict = {}  # option InstrumentId -> (px, kind) of the engine's expiry fill
        self.premium_collected = 0.0
        self.unclosed_at_expiry: list[dict] = []
        self.assigned: list[dict] = []
        self.open_at_end: list[dict] = []
        self.skipped_entries: list[dict] = []
        self.skipped = self.skipped_entries  # name run.py counts for every strategy

    # -- lifecycle --------------------------------------------------------
    def on_start(self) -> None:
        for contract in self._by_contract:
            if self.cache.instrument(instrument_id(contract)) is None:
                self.log.warning(f"no instrument for {contract}; its trades are skipped")
                continue
            self.subscribe_bars(bar_type(contract))
        for u in self.underlyings:
            self.subscribe_bars(BarType.from_str(f"{u}-{BAR_SPEC}"))

    def on_bar(self, bar: Bar) -> None:
        iid = bar.bar_type.instrument_id
        instrument = self.cache.instrument(iid)
        if not isinstance(instrument, OptionContract):
            self._sell_assigned(iid, bar)
            return
        day = session_date(bar.ts_event)
        # Only bars strictly before expiry trade. If expiration_ns is the
        # expiry-day close, the engine settles the option before that bar
        # reaches the strategy (observed in the 1.231 smoke run).
        tradable = bar.ts_event < instrument.expiration_ns
        for t in self._by_contract.get(iid.symbol.value, ()):
            if t.state == "pending" and day == t.trade_date and tradable:
                self._submit(t, instrument, OrderSide.SELL, reduce_only=False)
                t.state = "opening"
            elif t.state == "open" and day >= t.exit_date and tradable:
                self._submit(t, instrument, OrderSide.BUY, reduce_only=True)
                t.state = "closing"
                t.exit_session = day

    def _submit(self, t: Trade, instrument, side: OrderSide, reduce_only: bool) -> None:
        order = self.order_factory.market(
            instrument_id=instrument.id,
            order_side=side,
            quantity=instrument.make_qty(t.quantity),
            time_in_force=TimeInForce.DAY,
            reduce_only=reduce_only,
            tags=["ENTRY" if side == OrderSide.SELL else "EXIT"],
        )
        self._order_trade[order.client_order_id] = t
        self.submit_order(order)

    def _sell_assigned(self, iid: InstrumentId, bar: Bar) -> None:
        # The strategy never trades underlyings, so any open one came from assignment.
        for pos in self.cache.positions_open(instrument_id=iid, strategy_id=self.id):
            self.assigned.append({
                "underlying": iid.symbol.value,
                "shares": float(pos.quantity),
                "assigned_px": float(pos.avg_px_open),
                "sold_session": str(session_date(bar.ts_event)),
                "sold_close": float(bar.close),
            })
            self.close_position(pos, tags=["ASSIGNED_EXIT"])

    def on_order_filled(self, event: OrderFilled) -> None:
        t = self._order_trade.get(event.client_order_id)
        px = float(event.last_px)
        if t is None:
            cid = event.client_order_id.value
            for frag, kind in _EXPIRY_KINDS.items():
                if frag in cid:
                    self._engine_fill[event.instrument_id] = (px, kind)
            return
        order = self.cache.order(event.client_order_id)
        done = order is not None and order.is_closed
        if event.order_side == OrderSide.SELL:
            instrument = self.cache.instrument(event.instrument_id)
            self.premium_collected += px * float(event.last_qty) * float(instrument.multiplier)
            t.entry_px = px
            if done:
                t.state = "open"
        else:
            t.exit_px = px
            if done:
                t.state = "closed"
                t.closed_by = "strategy"

    def on_position_closed(self, event: PositionClosed) -> None:
        # A close of an option that we did not order is the engine's expiry handling.
        if event.instrument_id not in self._engine_fill:
            return
        px, kind = self._engine_fill.pop(event.instrument_id)
        for t in self._by_contract.get(event.instrument_id.symbol.value, ()):
            if t.state in ("open", "opening", "closing"):
                t.state = "closed"
                t.closed_by = kind
                t.exit_px = px
                self.unclosed_at_expiry.append(
                    self._row(t, handled_by=kind, realized_pnl=float(event.realized_pnl))
                )

    def on_stop(self) -> None:
        now = self.clock.timestamp_ns()
        for t in self.trades:
            if t.state == "pending":
                if t.trade_date <= session_date(now):
                    self.skipped_entries.append(self._row(t))
                continue
            if t.state == "closed":
                continue
            instrument = self.cache.instrument(instrument_id(t.contract))
            if instrument is not None and instrument.expiration_ns <= now:
                # Expired, but the engine could not settle it (no underlying price).
                self.unclosed_at_expiry.append(self._row(t, handled_by="none: still open"))
            else:
                self.open_at_end.append(self._row(t))

    @staticmethod
    def _row(t: Trade, **extra) -> dict:
        return {
            "contract": t.contract,
            "underlying": t.underlying,
            "quantity": t.quantity,
            "trade_date": str(t.trade_date),
            "exit_date": str(t.exit_date),
            "expiration": str(t.expiration),
            "entry_px": t.entry_px,
            "exit_px": t.exit_px,
            **extra,
        }


def summary_notes(engine: BacktestEngine) -> list[str]:
    """Extra summary.md lines; run.py calls this hook after the run."""
    lines = ["## Short-put notes", ""]
    for s in engine.trader.strategies():
        if not isinstance(s, ShortPutStrategy):
            continue
        by_strategy = sum(t.closed_by == "strategy" for t in s.trades)
        kinds = pd.Series([r["handled_by"] for r in s.unclosed_at_expiry], dtype=object).value_counts()
        lines += [
            f"- Premium collected (entry fill x qty x 100, before fees): {s.premium_collected:,.2f} USD",
            f"- Trades: {len(s.trades)}; closed by the strategy at exit_date or the next bar: {by_strategy}",
            f"- No bar from exit_date to expiry, left to Nautilus expiry: {len(s.unclosed_at_expiry)}"
            + (" (" + ", ".join(f"{k}: {v}" for k, v in kinds.items()) + ")" if len(kinds) else ""),
        ]
        for r in s.unclosed_at_expiry:
            lines.append(f"  - {r['contract']} x{r['quantity']} (entry {r['trade_date']} @ {r['entry_px']}, "
                         f"exit_date {r['exit_date']}): {r['handled_by']}, close px {r['exit_px']}")
        if s.assigned:
            pnl = sum((a["sold_close"] - a["assigned_px"]) * a["shares"] for a in s.assigned)
            lines.append(f"- Assigned share lots sold at the next close: {len(s.assigned)} "
                         f"(sale vs strike, before fees: {pnl:,.2f} USD)")
        if s.open_at_end:
            lines.append(f"- Still open when the run ended (before expiry): {len(s.open_at_end)}")
        if s.skipped_entries:
            lines.append(f"- Entries with no bar on trade_date (not traded): {len(s.skipped_entries)}")
    return lines


# -- engine wiring (called by run.py) ---------------------------------------
def _utc(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def build(
    engine: BacktestEngine,
    catalog: ParquetDataCatalog,
    signals: pd.DataFrame,
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> ShortPutStrategy:
    """Add the SIM venue, the traded option instruments (plus their underlyings
    when the catalog has them), their bars in [start, end] and the strategy to
    `engine`. Returns the strategy so the caller can read its attributes after
    the run (it is also in engine.trader.strategies())."""
    start, end = _utc(start), _utc(end)
    if end == end.normalize():  # a bare date means the whole day
        end = end + pd.Timedelta(days=1) - pd.Timedelta(1, "ns")

    sig = signals.copy()
    for col in ("trade_date", "exit_date", "expiration"):
        sig[col] = pd.to_datetime(sig[col]).dt.date
    sig = sig[(sig["trade_date"] >= start.date()) & (sig["trade_date"] <= end.date())]
    sig = sig[sig["quantity"] > 0]

    if VENUE not in engine.list_venues():
        engine.add_venue(
            venue=VENUE,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            starting_balances=[STARTING_BALANCE],
            base_currency=USD,
            bar_execution=True,
            # Unlimited size at the bar's close. The default L1 model only offers part
            # of the bar volume at the close and fills the rest one tick worse.
            fill_model=BestPriceFillModel(),
        )

    contracts = sorted(sig["contract"].unique())
    options = catalog.instruments(instrument_ids=[str(instrument_id(c)) for c in contracts]) if contracts else []
    found = {i.id.symbol.value for i in options}
    missing = [c for c in contracts if c not in found]
    if missing:
        print(f"short_put: {len(missing)} contracts missing from catalog, skipped: {missing[:5]}")
        sig = sig[~sig["contract"].isin(missing)]

    # Underlyings: the engine needs them (and a last price) to settle expiring options.
    wanted = sorted({str(InstrumentId.from_str(f"{i.underlying}.SIM")) for i in options})
    unders = catalog.instruments(instrument_ids=wanted) if wanted else []
    under_ids = sorted(str(i.id) for i in unders)
    if len(unders) < len(wanted):
        print(f"short_put: {len(wanted) - len(unders)} of {len(wanted)} underlyings not in catalog; "
              "options on them that reach expiry stay open (engine needs the underlying price)")

    for inst in [*options, *unders]:
        engine.add_instrument(inst)

    bar_types = [str(bar_type(c)) for c in sorted(found)] + [f"{u}-{BAR_SPEC}" for u in under_ids]
    bars = catalog.bars(bar_types=bar_types, start=start.value, end=end.value) if bar_types else []
    if bars:
        engine.add_data(bars)
    print(f"short_put: {len(options)} options, {len(unders)} underlyings, {len(bars)} bars, {len(sig)} trades")

    trades = [
        Trade(
            contract=r.contract,
            underlying=r.underlying,
            quantity=int(r.quantity),
            trade_date=r.trade_date,
            exit_date=r.exit_date,
            expiration=r.expiration,
        )
        for r in sig.sort_values(["trade_date", "contract"]).itertuples()
    ]
    strategy = ShortPutStrategy(ShortPutConfig(), trades, under_ids)
    engine.add_strategy(strategy)
    return strategy
