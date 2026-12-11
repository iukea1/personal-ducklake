"""NautilusTrader 1.231 extensions for daily-close option books on a margin account.

What 1.231 does and doesn't do (checked in the installed source):
- Margin accounts: option fills are premium cash flows; equity fills move the balance only by realized P&L. So the
  sim's "cash" is balance - sum(long shares x avg_px_open) (`nt_cash`).
- Margins are computed only on fills (maintenance at avg_px_open), are clamped to the balance, and the risk engine
  skips margin checks for margin accounts: margin never blocks an order or forces a sale. Hence the Reg-T model
  below is for the locked/free numbers only, and maintenance calls are strategy-side (`MarginCallMixin`).
- No loan interest or dividends in backtest venues: `CashFlowModule` books both through exchange.adjust_account.
- Expiry settles at the instrument's expiration_ns against the underlying's cache LAST price (last bar close).
  catalog_for_basket stamps expiration at the expiry session's close + 1 ns, so the expiry-day close is used.
"""
import math
import shutil
from pathlib import Path

import pandas as pd
from nautilus_trader.accounting.margin_models import MarginModel
from nautilus_trader.backtest.config import SimulationModuleConfig
from nautilus_trader.backtest.models import FeeModel
from nautilus_trader.backtest.modules import SimulationModule
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.enums import OrderSide, PositionSide, PriceType, TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import OptionContract
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.catalog import ParquetDataCatalog

from export import RAW_SUFFIX, equity_bars, make_equity, make_option, option_bars, wrangle
from slbt import margin

NY = 'America/New_York'


def ny_date(ts_ns):
    return pd.Timestamp(ts_ns, tz='UTC').tz_convert(NY).tz_localize(None).normalize()


def underlying_id(option):
    return InstrumentId.from_str(f'{option.underlying}.{option.id.venue.value}')


def nt_cash(cache, venue):
    """Sim-equivalent cash: account balance minus the cost of held (non-option) positions."""
    cash = cache.account_for_venue(venue).balance_total(USD).as_double()
    for pos in cache.positions_open(venue=venue):
        if not isinstance(cache.instrument(pos.instrument_id), OptionContract):
            cash -= float(pos.signed_qty) * pos.avg_px_open
    return cash


class RegTOptionMarginModel(MarginModel):
    """Short options: 100 x qty x (premium + max(20% S - OTM, 10% K or S)), S = underlying LAST from the cache
    (bind(cache) first; falls back to the strike). Long options: premium. Equities: notional x init / maint."""

    def __init__(self, stock_init=margin.STOCK_INIT, stock_maint=margin.STOCK_MAINT):
        super().__init__()
        self.stock_init, self.stock_maint, self.cache = stock_init, stock_maint, None

    def bind(self, cache):
        self.cache = cache
        return self

    def _option(self, instrument, quantity, price, short):
        prem = price.as_double()
        if not short:
            return prem * float(quantity) * float(instrument.multiplier)
        K = instrument.strike_price.as_double()
        px = self.cache.price(underlying_id(instrument), PriceType.LAST) if self.cache is not None else None
        S = px.as_double() if px is not None else K
        kind = 'P' if instrument.option_kind.name == 'PUT' else 'C'
        return margin.short_option(S, K, prem, kind) * float(quantity) * float(instrument.multiplier) / 100.0

    def calculate_margin_init(self, instrument, quantity, price, leverage, use_quote_for_inverse=False):
        if isinstance(instrument, OptionContract):
            return Money(self._option(instrument, quantity, price, True), instrument.quote_currency)
        return Money(float(quantity) * price.as_double() * self.stock_init, instrument.quote_currency)

    def calculate_margin_maint(self, instrument, side, quantity, price, leverage, use_quote_for_inverse=False):
        if isinstance(instrument, OptionContract):
            if self.cache is not None:  # mark at the option's last price, not the entry price
                last = self.cache.price(instrument.id, PriceType.LAST)
                price = last if last is not None else price
            return Money(self._option(instrument, quantity, price, side == PositionSide.SHORT),
                         instrument.quote_currency)
        return Money(float(quantity) * price.as_double() * self.stock_maint, instrument.quote_currency)


class SlippageFeeModel(FeeModel):
    """Options: per-contract fee + slippage as a fraction of premium (premium x qty x multiplier). Other
    instruments: bps of notional. Engine expiry/assignment fills carry no commission (1.231 sets 0 itself)."""

    def __init__(self, per_contract=0.65, slippage=0.03, stock_bps=0.0005):
        super().__init__()
        self.per_contract, self.slippage, self.stock_bps = per_contract, slippage, stock_bps

    def get_commission(self, order, fill_qty, fill_px, instrument):
        q, px = float(fill_qty), fill_px.as_double()
        if isinstance(instrument, OptionContract):
            c = self.per_contract * q + self.slippage * px * q * float(instrument.multiplier)
        else:
            c = self.stock_bps * px * q
        return Money(c, instrument.quote_currency)


class CashFlowModule(SimulationModule):
    """Once per session, before that session's fills: interest on the previous close's cash for the calendar days
    elapsed (cash >= 0 earns r, a loan pays r + spread; r = rates[previous session]) and dividends on the previous
    close's shares for ex-dates today. rates: Series by session date (fraction); dividends: {instrument symbol:
    {Timestamp ex_date: amount}} keyed like 'AAPL-RAW'."""

    def __init__(self, rates, dividends, loan_spread=0.015):
        super().__init__(SimulationModuleConfig())
        self.rates, self.dividends, self.loan_spread = rates, dividends, loan_spread
        self.reset()

    def process(self, ts_now):
        d = ny_date(ts_now)
        if self._day is not None and d > self._day:
            self._apply(self._day, d)
        if self._day is None or d > self._day:
            self._day = d

    def _apply(self, prev, d):
        cache, venue = self.exchange.cache, self.exchange.id
        cash = nt_cash(cache, venue)
        r = float(self.rates[prev])
        days = (d - prev).days
        i = cash * r / 365 * days if cash >= 0 else cash * (r + self.loan_spread) / 365 * days
        div = 0.0
        for pos in cache.positions_open(venue=venue):
            amt = self.dividends.get(pos.instrument_id.symbol.value, {}).get(d)
            if amt and not isinstance(cache.instrument(pos.instrument_id), OptionContract):
                div += float(pos.signed_qty) * amt
        for x, key in ((i, 'interest'), (div, 'dividends')):
            m = Money(x, USD)
            if m.as_double() != 0:
                self.exchange.adjust_account(m)
                self.totals[key] += m.as_double()
                self.daily.append((d, key, m.as_double()))

    def log_diagnostics(self, logger):
        logger.info(f"CashFlowModule: interest {self.totals['interest']:,.2f}, dividends {self.totals['dividends']:,.2f}")

    def reset(self):
        self._day = None
        self.totals = {'interest': 0.0, 'dividends': 0.0}
        self.daily = []


class MarginCallMixin:
    """Strategy-side Reg-T maintenance check (Nautilus never liquidates). Needs self.cache, self.order_factory,
    self.submit_order, self.venue. Shares are the open non-option positions, valued at their last bar close."""

    def nt_cash(self):
        return nt_cash(self.cache, self.venue)

    def share_positions(self):
        """{instrument_id: (qty, last close)} for open long non-option positions."""
        out = {}
        for pos in self.cache.positions_open(venue=self.venue):
            if not isinstance(self.cache.instrument(pos.instrument_id), OptionContract) and pos.is_long:
                out[pos.instrument_id] = (float(pos.quantity),
                                          self.cache.price(pos.instrument_id, PriceType.LAST).as_double())
        return out

    def maintenance_check(self, equity, option_margin, maint, overshoot=1.10, tag='MARGIN_CALL'):
        """Sell shares pro rata (whole shares, rounded up) when equity < maint x shares + option margin.
        Returns (dollars to sell, [(instrument_id, qty)]) and submits the market sells."""
        held = self.share_positions()
        sv = sum(q * px for q, px in held.values())
        x = margin.maintenance_call(equity, sv, option_margin, maint, overshoot)
        sells = []
        if x > 0:
            for iid, (q, px) in held.items():
                n = min(q, math.ceil(q * x / sv))
                inst = self.cache.instrument(iid)
                self.submit_order(self.order_factory.market(iid, OrderSide.SELL, inst.make_qty(n),
                                                            time_in_force=TimeInForce.DAY, tags=[tag]))
                sells.append((iid, n))
        return x, sells


def catalog_for_basket(con, symbols, start, end, contracts, path):
    """Write <SYM>-RAW.SIM equities (raw daily bars start..end) and OptionContract instruments + bars to `path`
    (rmtree'd first; never pass catalog/). contracts: DataFrame contract, symbol, first (first session it may be
    traded), expiration. Bars are stamped at sessions.close_at; expiration_ns = expiry session close + 1 ns.
    Returns a summary dict."""
    path = Path(path)
    assert path.name not in ('catalog', 'catalog_spy'), 'catalog_for_basket writes its own catalog dir'
    start, end = pd.Timestamp(start), pd.Timestamp(end)
    last = max(end, pd.Timestamp(contracts.expiration.max()))
    rbars = equity_bars(con, pd.DataFrame([(s, start, last) for s in symbols], columns=['symbol', 'start', 'end']),
                        raw=True)
    win = contracts.rename(columns={'first': 'trade_date'}).assign(underlying=contracts.symbol.str.replace('.', '-'))
    obars = option_bars(con, win[['contract', 'underlying', 'trade_date', 'expiration']])
    sess = con.execute(f"""SELECT trade_date AS d, epoch_ns(open_at) AS open_ns, epoch_ns(close_at) AS close_ns
        FROM lake.sessions WHERE trade_date BETWEEN DATE '{start.date()}' AND DATE '{last.date()}' ORDER BY 1""").df()
    sess['d'] = pd.to_datetime(sess.d)
    sess = sess.set_index('d')
    shutil.rmtree(path, ignore_errors=True)
    catalog = ParquetDataCatalog(str(path))
    insts, bars = [], []
    for sym, frame in rbars.groupby('symbol', sort=True):
        inst = make_equity(sym, RAW_SUFFIX)
        insts.append(inst)
        bars += wrangle(inst, frame)
    groups = dict(tuple(obars.groupby('contract', sort=True)))
    no_bars = []
    for r in win.drop_duplicates('contract').itertuples(index=False):
        open_ns = sess.open_ns[sess.index >= pd.Timestamp(r.trade_date)].iloc[0]
        close_ns = sess.close_ns[sess.index <= pd.Timestamp(r.expiration)].iloc[-1]
        inst = make_option(r.contract, r.underlying + RAW_SUFFIX, r.strike if hasattr(r, 'strike') else
                           int(r.contract[-8:]) / 1000, open_ns, close_ns + 1)
        insts.append(inst)
        if r.contract in groups:
            bars += wrangle(inst, groups[r.contract])
        else:
            no_bars.append(r.contract)
    catalog.write_data(insts)
    catalog.write_data(bars)
    return dict(path=str(path), equities=len(symbols), options=len(insts) - len(rbars.symbol.unique()),
                equity_bars=len(rbars), option_bars=len(obars), no_bars=no_bars,
                sessions=sess.loc[start:end, ['close_ns']])
