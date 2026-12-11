"""Portfolio mode: a long stock/ETF portfolio, optionally with an options overlay in the same margin account.

One account, one daily loop. engine.simulate() runs the option book and calls the Sleeve below at fixed points
(with no sleeve it is the options-only backtest, unchanged). Order within a session:

  0) stock prices for the day; a holding that stopped trading for good is sold at its last price ('delisted');
     with dividends not reinvested, the ex-date's cash dividends are credited (to cash, or to the money market)
  1) option marks            2) option exits (TP/SL/time/breach/expiry)
  3) interest: positive cash x T-bill/252 (interest_on_cash); negative cash (a loan) x (T-bill + spread)/252
  4) margin check: options requirement + stock maintenance requirement > equity -> margin call; 'liquidate'
     closes options (largest requirement first), then sells stock pro rata down to the requirement
  5) stock trades: the initial buy (first session, or a holding's first priced session), scheduled or drift
     rebalances to leverage x weight x equity, cost_bps on traded value
  6) option entries, sized on the shared account: bp_pct of the margin excess (equity - stock initial
     requirement); room = max_bp_util x equity - (stock initial + options requirement)
  7) the daily record at the close

Dividends (PortfolioConfig.dividends):
  - 'reinvest' (DRIP): holdings trade and are valued at prices_adjusted.close_tr (split- and dividend-adjusted),
    so each dividend is reinvested in the same holding at the ex-date close.
  - 'cash': holdings trade at close_adj (split-adjusted only) and each dividend (data.equity_prices 'div') is paid
    into cash on its ex-date; the next scheduled or drift rebalance invests it; cash earns interest_on_cash.
  - 'money_market': paid the same way into the account's money-market balance (shared with the overlay's premium
    sweep, see engine.py), which earns the 1M T-bill, is never invested in stock and is left out of % sizing.
  'cash' with immediate reinvestment reproduces 'reinvest' exactly ('div' is backed out of close_tr).
Shares are fractional. A symbol with no price on a day keeps its last price. The benchmark is always close_tr.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace

import numpy as np
import pandas as pd

from . import data, engine
from . import structures_ext as stx
from .engine import Config

REBALANCES = ['none', 'monthly', 'quarterly', 'yearly', 'drift']
MARGIN_MODELS = ['reg_t', 'pm', 'cash']
MARGIN_CALLS = ['liquidate', 'flag']
DIVIDENDS = ['reinvest', 'cash', 'money_market']


@dataclass
class PortfolioConfig:
    holdings: list = field(default_factory=lambda: [{'symbol': 'SPY', 'weight': 1.0}])
    start: str = '2016-01-04'
    end: str = '2026-11-06'
    capital: float = 150_000.0
    rebalance: str = 'quarterly'           # none | monthly | quarterly | yearly | drift
    drift_pct: float = 5.0                 # percentage points off target that trigger a drift rebalance
    leverage: float = 1.0                  # stock exposure = leverage x weight x equity at each rebalance
    cost_bps: float = 5.0                  # per stock trade, on traded value
    margin_model: str = 'reg_t'            # reg_t | pm | cash (shared with the overlay)
    pm_move: float = 0.15
    interest_on_cash: bool = True          # positive cash earns the 1M T-bill
    margin_spread: float = 0.015           # a loan pays T-bill + spread
    margin_call: str = 'liquidate'         # liquidate | flag
    benchmark: str = 'SPY'
    dividends: str = 'reinvest'            # reinvest (DRIP) | cash | money_market (see the module docstring)
    universe: dict | None = None           # point-in-time universe instead of holdings (optlab/universe.py), e.g.
                                           # {"screen": "top_market_cap", "n": 10, "rebalance": "quarterly"}

    def symbols(self) -> list[str]:
        return [h['symbol'] for h in self.holdings if h['weight'] > 0]

    def problems(self) -> list[str]:
        p = []
        if pd.Timestamp(self.start) >= pd.Timestamp(self.end):
            p.append('Start must be before end.')
        syms = [h['symbol'] for h in self.holdings]
        if len(set(syms)) != len(syms):
            p.append('Each symbol may appear once in holdings.')
        if any(h['weight'] < 0 for h in self.holdings):
            p.append('Weights must be ≥ 0.')
        if sum(h['weight'] for h in self.holdings) > 1 + 1e-9:
            p.append('Weights must sum to at most 1 (the rest stays cash).')
        if self.capital <= 0:
            p.append('Capital must be positive.')
        if self.leverage <= 0:
            p.append('Leverage must be positive.')
        cap = {'reg_t': 2.0, 'cash': 1.0}.get(self.margin_model, 1 / self.pm_move if self.pm_move > 0 else 1.0)
        if self.leverage > cap + 1e-9:
            p.append(f'Leverage above {cap:g}× needs more than 100% of equity as {self.margin_model} initial margin.')
        if not 0 < self.pm_move < 1:
            p.append('pm_move must be between 0 and 1.')
        if self.cost_bps < 0 or self.margin_spread < 0:
            p.append('Costs and the margin spread must be ≥ 0.')
        if self.dividends not in DIVIDENDS:
            p.append(f"dividends must be one of: {', '.join(DIVIDENDS)}.")
        if self.rebalance == 'drift' and self.drift_pct <= 0:
            p.append('drift_pct must be positive.')
        if self.universe is not None:
            from . import universe
            p += universe.problems(self.universe)
        return p


def stock_rates(margin_model: str, pm_move: float) -> tuple[float, float]:
    """(initial, maintenance) requirement as a fraction of long stock value."""
    return {'reg_t': (0.50, 0.25), 'cash': (1.0, 1.0)}.get(margin_model, (pm_move, pm_move))


def overlay_config(options: Config, pc: PortfolioConfig) -> Config:
    """The overlay runs on the portfolio's range, capital and account rules. A covered call's `ticker` becomes its
    first underlying (labels, regime preview); the underlyings themselves come from cc_symbols()."""
    c = replace(options, start=pc.start, end=pc.end, capital=pc.capital, margin_model=pc.margin_model,
                pm_move=pc.pm_move, margin_call=pc.margin_call, interest_on_cash=pc.interest_on_cash)
    if c.structure in engine.COVERED and (c.cc_underlyings == 'all' or isinstance(c.cc_underlyings, (list, tuple))):
        syms = cc_symbols(pc, c)
        if syms and c.ticker != syms[0]:
            c = replace(c, ticker=syms[0])
    elif c.put_multi() and (c.put_underlyings == 'all' or isinstance(c.put_underlyings, (list, tuple))):
        syms = put_symbols(pc, c)
        if syms and c.ticker != syms[0]:
            c = replace(c, ticker=syms[0])
    return c


def put_symbols(pc: PortfolioConfig, options: Config) -> list[str]:
    """The holdings a short put overlay with put_underlyings writes on, in holdings order ('all' = every holding with
    weight > 0; a list keeps the listed holdings; check_covered() rejects the others)."""
    held, u = pc.symbols(), options.put_underlyings
    if u == 'all':
        return held
    want = {str(x).strip().upper() for x in u}
    return [s for s in held if s in want]


def put_label(pc: PortfolioConfig, options: Config) -> str:
    return 'all holdings' if options.put_underlyings == 'all' else ', '.join(put_symbols(pc, options)) or 'no holding'


def stock_from_puts_only(options: Config | None) -> bool:
    """put_buy_holdings false: the sleeve never trades (no initial buy, no rebalance); stock comes from assignment."""
    return options is not None and options.put_multi() and not options.put_buy_holdings


def cc_symbols(pc: PortfolioConfig, options: Config) -> list[str]:
    """The holdings a covered call writes on, in holdings order: every holding with weight > 0
    (cc_underlyings='all') or the listed ones that are holdings (check_covered() rejects the others)."""
    held = pc.symbols()
    u = options.cc_underlyings
    if u == 'all':
        return held
    want = {str(x).strip().upper() for x in u}
    return [s for s in held if s in want]


def cc_label(pc: PortfolioConfig, options: Config) -> str:
    """'all holdings' or 'AAPL, MSFT': the covered call's scope in words."""
    if options.cc_underlyings == 'all':
        return 'all holdings'
    return ', '.join(cc_symbols(pc, options)) or 'no holding'


def get_stores(syms: list[str], store=None, stores=None) -> dict:
    """{symbol: data.Store} for the underlyings, loaded in parallel. `stores` is a dict of loaded Stores or a
    callable symbol -> Store (the API's per-process cache); `store` is reused for its own ticker."""
    have = {}
    if store is not None:
        have[store.ticker] = store
    if isinstance(stores, dict):
        have.update(stores)
    get = stores if callable(stores) else data.Store
    need = [s for s in dict.fromkeys(syms) if s not in have]
    for s, st in zip(need, engine._parallel(get, need)):
        have[s] = st
    return {s: have[s] for s in syms}


def holdings_label(holdings) -> str:
    hs = [h for h in (holdings or []) if (h.get('weight') or 0) > 0]
    return ' / '.join(f"{h['symbol']} {h['weight'] * 100:.4g}" for h in hs) or 'cash'


# ------------------------------------------------------------------------------------------- sleeve

class Sleeve:
    """The stock side of the account; engine.simulate() calls it at fixed points of each session."""

    def __init__(self, pc: PortfolioConfig, days: list, sessions: pd.DataFrame, px: pd.DataFrame, last: pd.Series,
                 data_last, rates: pd.Series, bench: pd.Series, div: pd.DataFrame | None = None,
                 raw: pd.DataFrame | None = None, adj: pd.DataFrame | None = None, dv: pd.DataFrame | None = None):
        self.pc, self.days, self.sessions = pc, days, sessions
        self.syms = pc.symbols()
        w = {h['symbol']: h['weight'] for h in pc.holdings}
        self.target = pc.leverage * np.array([w[s] for s in self.syms], float)
        self.px = px.reindex(columns=self.syms).to_numpy(float)
        self.div = None if div is None else div.reindex(columns=self.syms).fillna(0.0).to_numpy(float)
        # raw (as-traded) and split-adjusted closes and the per-close_adj-share dividend, whatever the dividend mode:
        # real share counts (shares x px / raw), the cost basis with DRIP buys, and dividends per real share
        wide = lambda f: None if f is None else f.reindex(columns=self.syms).to_numpy(float)
        self.raw, self.adj = wide(raw), wide(adj)
        self.dv = None if dv is None else dv.reindex(columns=self.syms).fillna(0.0).to_numpy(float)
        self.dividends = self.mm_in = 0.0      # cash dividends received (total), and today's to the money market
        self.idx = {d: i for i, d in enumerate(days)}
        n = len(self.syms)
        self.shares, self.price = np.zeros(n), np.full(n, np.nan)
        # cost basis (average cost): $ paid for the shares held incl. costs and DRIP buys; covered calls' realized
        # net P&L on them (engine adds it); shares called away waiting to be bought back (real shares, from session)
        self.cost, self.prem = np.zeros(n), np.zeros(n)
        self.div_by, self.drip_by = np.zeros(n), np.zeros(n)     # dividends per holding: cash/money market, DRIP
        # covered call with cc_round_lots: real shares a scheduled/drift rebalance may not sell below (100 x open
        # calls, set by engine.simulate() each session), and the round-lot top-ups bought from cash per holding
        self.keep = np.zeros(n)
        self.lot_n, self.lot_shares, self.lot_cash = np.zeros(n, int), np.zeros(n), np.zeros(n)
        self.lot_unfunded, self.lot_need, self.lot_free = np.zeros(n, int), np.full(n, np.inf), np.zeros(n)
        self.held_back = np.zeros(n, int)       # rebalances that kept shares under open calls
        # called_away 'rebuy': buy-backs limited to free cash (engine sets rebuy_mode and retry_today each session)
        self.rebuy_mode, self.retry_today, self.mm_spent, self.rebought_today = 'rebuy_margin', False, 0.0, set()
        self.rebuy_full, self.rebuy_partial = np.zeros(n, int), np.zeros(n, int)
        self.rebuy_cleared = np.zeros(n)        # pending shares dropped by a scheduled/drift rebalance
        self.rebuy_n, self.rebuy_at = np.zeros(n), np.full(n, -1)
        self.called_value = 0.0
        self.frozen = False                     # put_buy_holdings false: rebalance() never trades (stock from puts)
        self.assigned_value = 0.0               # put_assigned 'hold': $ paid for shares delivered by assigned puts
        self.alive, self.pending = np.ones(n, bool), np.ones(n, bool)
        # PortfolioConfig.universe (universe.Universe.attach): target weights per reconstitution session, and the
        # delisting value (1 + terminal return) a member that stops trading is sold at; inert without a universe
        self.targets, self.universe = {}, None
        self.term_ret, self.term_kind = np.zeros(n), [None] * n
        self.last = [last.get(s) for s in self.syms]
        darr = np.array(days, dtype='datetime64[ns]')
        self.dead_at = np.full(n, -1)          # session index of the delisting sale (first session after the last)
        for j, ls in enumerate(self.last):
            if ls is not None and not pd.isna(ls) and ls < data_last:
                k = int(np.searchsorted(darr, np.datetime64(ls), side='right'))
                if k < len(days):
                    self.dead_at[j] = k
        self.rate_i, self.rate_m = stock_rates(pc.margin_model, pc.pm_move)
        dt = pd.DatetimeIndex(days)
        per = {'monthly': 'M', 'quarterly': 'Q', 'yearly': 'Y'}.get(pc.rebalance)
        self.scheduled = set(np.where(~dt.to_period(per).duplicated())[0]) - {0} if per and len(dt) else set()
        self.r = rates.reindex(dt).to_numpy(float)
        self.bench = bench.reindex(dt).to_numpy(float)
        self.vals = np.zeros((len(days), n))
        self.rows, self.events = [], []
        self.margin_calls = self.rebalance_days = 0
        self.earned = self.paid = self.costs = self.bought = self.sold = self.turnover_value = 0.0
        self.i = -1
        self.jr = None          # audit journal (optlab/journal.py), set by engine.simulate(); never read back
        self._recon = False     # journal: today's rebalance is a universe reconstitution

    # -- account values
    def value(self) -> float:
        return float(np.dot(self.shares, np.nan_to_num(self.price))) if len(self.syms) else 0.0

    def requirement(self, maintenance: bool = False) -> float:
        return self.value() * (self.rate_m if maintenance else self.rate_i)

    def real_shares(self, j) -> float:
        """Shares actually held (as traded, today): value / raw close. Sleeve units are close_tr or close_adj shares,
        so with DRIP the real count grows at each ex-date while the sleeve's unit count stays fixed."""
        p, rw = float(self.price[j]), float(self.raw[self.i, j]) if self.raw is not None else math.nan
        return float(self.shares[j]) * p / rw if self.shares[j] > 0 and p > 0 and rw > 0 else 0.0

    def basis(self, j, net: bool = False) -> float:
        """Average cost per real share (purchases incl. trading costs and reinvested dividends); net=True also
        subtracts the covered calls' realized net P&L attributed to the shares held. NaN with no shares."""
        n = self.real_shares(j)
        return (self.cost[j] - (self.prem[j] if net else 0.0)) / n if n > 0 else math.nan

    def div_per_share(self, j) -> float:
        """Today's cash dividend per real share (0 off the ex-date)."""
        i = self.i
        if self.dv is None or self.raw is None or i < 1 or not self.dv[i, j] > 0:
            return 0.0
        return float(self.dv[i, j] * self.raw[i - 1, j] / self.adj[i - 1, j])

    def next_div_per_share(self, j) -> float:
        """The cash dividend per real share going ex on the next session (0 if none, or on the last session): the
        early-assignment rule's call threshold. Same source and conversion as div_per_share(), one session ahead."""
        i = self.i
        if self.dv is None or self.raw is None or i < 0 or i + 1 >= len(self.days) or not self.dv[i + 1, j] > 0:
            return 0.0
        return float(self.dv[i + 1, j] * self.raw[i, j] / self.adj[i, j])

    def _reduce(self, j, before, dsh) -> None:
        """Average-cost basis: a sale of -dsh units takes its pro-rata share of cost and premium with it."""
        f = min(-dsh / before, 1.0) if before > 0 else 1.0
        self.cost[j] *= 1 - f
        self.prem[j] *= 1 - f
        if self.shares[j] <= 0:
            self.cost[j] = self.prem[j] = 0.0

    def call_away(self, d, j, n, K, cash, rebuy: bool, reason: str = 'called away') -> float:
        """A covered call assigned at expiry: deliver n real shares of holding j at strike K (cash += n x K, no
        trading cost). rebuy=True queues the same share count to be bought back at the next session's close.
        reason 'put exercised': a collar's long put sells the shares at its strike (same booking)."""
        rw, p = float(self.raw[self.i, j]), float(self.price[j])
        before = float(self.shares[j])
        dsh = min(n * rw / p, before)
        n = dsh * p / rw
        v = n * K
        self.shares[j] -= dsh
        if abs(self.shares[j]) < 1e-9:
            self.shares[j] = 0.0
        self._reduce(j, before, -dsh)
        self.sold += v
        self.turnover_value += v
        if reason == 'called away':
            self.called_value += v
        self.rows.append({'date': d, 'symbol': self.syms[j], 'shares_delta': -dsh, 'price': v / dsh if dsh else K,
                          'value': -v, 'cost': 0.0, 'reason': reason})
        if self.jr is not None:
            self.jr.stock(d, self.syms[j], -dsh, p, rw, -v, 0.0, reason, self.pc.cost_bps,
                          rule=f'{n:,.4f} shares delivered at the strike {K:g} = {v:,.2f} (no trading cost; raw close '
                               f'{rw:,.2f})', evidence={'strike': K, 'shares_delivered': n})
        if rebuy:
            self.rebuy_n[j] += n
            self.rebuy_at[j] = self.i + 1
        return cash + v

    def can_deliver(self, j) -> bool:
        """Holding j has today's price and raw close (needed to book shares delivered by an assigned put)."""
        p = float(self.price[j]) if self.i >= 0 else math.nan
        rw = float(self.raw[self.i, j]) if self.raw is not None and self.i >= 0 else math.nan
        return bool(self.alive[j]) and p > 0 and rw > 0

    def assign_put(self, d, j, n, K, cash) -> float:
        """A short put assigned at expiry: n real shares of holding j delivered at strike K (cash -= n x K, cost basis
        += n x K, no trading cost); the shares are held like any other."""
        rw, p = float(self.raw[self.i, j]), float(self.price[j])
        dsh = n * rw / p
        v = n * K
        self.shares[j] += dsh
        self.cost[j] += v
        self.bought += v
        self.turnover_value += v
        self.assigned_value += v
        self.rows.append({'date': d, 'symbol': self.syms[j], 'shares_delta': dsh, 'price': v / dsh, 'value': v,
                          'cost': 0.0, 'reason': 'put assigned'})
        if self.jr is not None:
            self.jr.stock(d, self.syms[j], dsh, p, rw, v, 0.0, 'put assigned', self.pc.cost_bps,
                          rule=f'{n:,.4f} shares delivered at the strike {K:g} = {v:,.2f} (no trading cost; raw close '
                               f'{rw:,.2f}, the loss to the close is now in the stock value)',
                          evidence={'strike': K, 'shares_delivered': n})
        return cash - v

    # -- trades
    def _trade(self, d, j, dsh, reason, cash, charge=True) -> float:
        p = float(self.price[j])
        v = dsh * p
        cost = abs(v) * self.pc.cost_bps / 1e4 if charge else 0.0
        before = float(self.shares[j])
        self.shares[j] += dsh
        if abs(self.shares[j]) < 1e-12:
            self.shares[j] = 0.0
        if dsh > 0:
            self.cost[j] += v + cost
        elif dsh < 0:
            self._reduce(j, before, dsh)
        self.costs += cost
        if v > 0:
            self.bought += v
        else:
            self.sold -= v
        if reason != 'initial':
            self.turnover_value += abs(v)
        self.rows.append({'date': d, 'symbol': self.syms[j], 'shares_delta': dsh, 'price': p, 'value': v,
                          'cost': cost, 'reason': reason})
        if self.jr is not None:
            self._journal_trade(d, j, dsh, p, v, cost, reason)
        return cash - v - cost

    J_REASONS = {'initial': 'initial buy', 'scheduled': 'scheduled rebalance', 'drift': 'drift rebalance',
                 'margin call': 'margin-call liquidation', 'drawdown stop': 'drawdown-stop liquidation',
                 'delisted': 'delisting sale', 'round lot': 'round-lot top-up'}

    def _journal_trade(self, d, j, dsh, p, v, cost, reason) -> None:
        J, i, s = self.jr, self.i, self.syms[j]
        rw = float(self.raw[i, j]) if self.raw is not None else math.nan
        why = self.J_REASONS.get(reason, reason)
        if self._recon and reason in ('scheduled', 'initial', 'drift'):
            why = 'universe reconstitution'
        src = ev = None
        if reason == 'delisted':
            ret = float(self.term_ret[j])
            ev = {'last_trade_date': str(pd.Timestamp(self.last[j]).date()), 'terminal_return': ret or None,
                  'kind': self.term_kind[j]}
            if ret:
                src = J.src('lake.delisting_returns', {'symbol': s}, 'terminal_value (as a return on the last close)',
                            ret, last_price=float(self.px[i, j]))
                why = 'delisting at terminal value'
            else:
                src = J.src('lake.prices_adjusted', {'symbol': s, 'trade_date': self.last[j]}, J.price_field, p)
                why = 'delisted: sold at the last price'
        J.stock(d, s, dsh, p, rw, v, cost, why, self.pc.cost_bps, src=src, evidence=ev)

    # -- hooks, in the order simulate() calls them
    def open(self, d, cash) -> float:
        self.i = i = self.idx[d]
        if self.div is None and self.dv is not None and i > 0 and (self.dv[i] > 0).any():
            # DRIP: the ex-date's dividend buys more shares at the close; it adds to the cost basis
            # (close_adj-equivalent shares held at the previous close x the dividend per close_adj share)
            x = np.nan_to_num(self.shares * self.px[i - 1] / self.adj[i - 1] * self.dv[i])
            self.cost += x
            self.drip_by += x
            if self.jr is not None:
                for j in np.where(x > 0)[0]:
                    self.jr.add(d, 'dividend', 0.0, symbol=self.syms[j], price=float(self.dv[i, j]), qty=float(
                        self.shares[j] * self.px[i - 1, j] / self.adj[i - 1, j]), reason='dividend reinvested (DRIP)',
                        rule=f'{float(x[j]):,.2f} reinvested at the close: no cash moves, the holding is valued at '
                             'close_tr', evidence={'amount': float(x[j]), 'per_close_adj_share': float(self.dv[i, j])},
                        source=self.jr.src('lake.prices_adjusted', {'symbol': self.syms[j], 'trade_date': d},
                                           'div backed out of close_tr', float(self.dv[i, j])))
        self.price = self.px[i]
        self.mm_in = 0.0
        if self.div is not None:
            x = float(np.dot(self.shares, self.div[i]))
            if x and self.jr is not None:
                for j in np.where(self.shares * self.div[i] != 0)[0]:
                    a = float(self.shares[j] * self.div[i, j])
                    self.jr.add(d, 'dividend', a, symbol=self.syms[j], price=float(self.div[i, j]),
                                qty=float(self.shares[j]), reason='cash dividend' + (
                                    ' (to the money market)' if self.pc.dividends == 'money_market' else ''),
                                rule=f'{float(self.shares[j]):,.4f} close_adj shares x {float(self.div[i, j]):.6f} = '
                                     f'{a:,.2f}',
                                evidence={'shares': float(self.shares[j]), 'per_share': float(self.div[i, j]),
                                          'per_real_share': self.div_per_share(j)},
                                source=self.jr.src('lake.prices_adjusted', {'symbol': self.syms[j], 'trade_date': d},
                                                   'div = close_adj[t-1] x close_tr[t] / close_tr[t-1] - close_adj[t]',
                                                   float(self.div[i, j]), see='lake.dividends_clean'))
            if x:
                self.div_by += self.shares * self.div[i]
                self.dividends += x
                if self.pc.dividends == 'money_market':
                    self.mm_in = x      # engine.simulate() earmarks it; it is part of cash either way
                cash += x
        for j in np.where(self.dead_at == i)[0]:
            s, ls = self.syms[j], pd.Timestamp(self.last[j]).date()
            if self.shares[j] != 0 and self.term_ret[j]:      # universe: sold at the terminal event's value
                self.price = self.price.copy()
                self.price[j] *= 1 + self.term_ret[j]
                v = self.shares[j] * self.price[j]
                cash = self._trade(d, j, -self.shares[j], 'delisted', cash, charge=False)
                self.events.append({'date': d, 'type': 'delisted', 'detail': f'{s} stopped trading after {ls} '
                                    f'({self.term_kind[j]}): sold at its last price x (1 {self.term_ret[j]:+.2%}) from '
                                    f'lake.delisting_returns (${v:,.0f}); its weight stays cash until the next '
                                    'reconstitution'})
            elif self.shares[j] != 0:
                v = self.shares[j] * self.price[j]
                cash = self._trade(d, j, -self.shares[j], 'delisted', cash, charge=False)
                self.events.append({'date': d, 'type': 'delisted', 'detail': f'{s} stopped trading after {ls}: '
                                    f'sold at its last price {self.price[j]:,.2f} (${v:,.0f}); its weight stays cash'})
            elif self.universe is not None:
                pass                # a former member delisted after it was sold: nothing held, nothing to say
            else:
                self.events.append({'date': d, 'type': 'delisted', 'detail': f'{s} stopped trading after {ls} '
                                    'before it was bought; its weight stays cash'})
            self.alive[j] = self.pending[j] = False
        return cash

    def rate(self) -> float:
        return float(self.r[self.i])

    def interest(self, d, cash) -> float:
        r = self.r[self.i]
        if cash > 0 and self.pc.interest_on_cash:
            x = cash * r / 252
            self.earned += x
        elif cash < 0:
            x = cash * (r + self.pc.margin_spread) / 252
            self.paid -= x
        else:
            return cash
        if self.jr is not None:
            loan = cash < 0
            rr = r + self.pc.margin_spread if loan else r
            self.jr.add(d, 'interest', x, reason='margin-loan interest' if loan else 'cash interest', price=float(rr),
                        rule=f'{cash:,.2f} x ({r:.4%}' + (f' + spread {self.pc.margin_spread:.2%}' if loan else '')
                             + f') / 252 = {x:,.2f}',
                        evidence={'balance': cash, 'rate': float(r), 'spread': self.pc.margin_spread if loan else 0.0,
                                  'days_basis': 252},
                        source=self.jr.src('lake.rates_daily', {'trade_date': d}, 'short_rate (latest on or before)',
                                           float(r)))
        return cash + x

    def liquidate(self, d, cash, opt_req, opt_mv) -> float:
        """Sell stock pro rata until options requirement + stock maintenance requirement <= equity."""
        V = self.value()
        if V <= 0:
            return cash
        E, R = cash + opt_mv + V, self.rate_m * V + opt_req
        if R <= E:
            return cash
        c = self.pc.cost_bps / 1e4
        f = 1.0 if self.rate_m <= c else min(1.0, (R - E) / ((self.rate_m - c) * V) * (1 + 1e-9))
        for j in np.where(self.shares > 0)[0]:
            cash = self._trade(d, j, -f * self.shares[j], 'margin call', cash)
        self.events.append({'date': d, 'type': 'margin call', 'detail': f'sold {f:.1%} of each holding '
                            f'(${f * V:,.0f}) to meet the maintenance requirement'})
        return cash

    def liquidate_to(self, d, cash, opt_req, opt_mv, target: float, j=None, reason: str = 'margin call') -> float:
        """Margin-call policy (engine risk controls): sell stock until options requirement + stock maintenance
        requirement <= target x equity. j=None: every holding pro rata (liquidate() at target 1); j: holding j only,
        at most all of it. target 0: sell everything (the drawdown stop with dd_stop_scope 'all')."""
        V = self.value()
        if V <= 0:
            return cash
        E, R, c = cash + opt_mv + V, self.rate_m * V + opt_req, self.pc.cost_bps / 1e4
        if target > 0 and R <= target * E:
            return cash
        k = self.rate_m - target * c        # requirement drop per $ sold, net of the equity the cost takes
        if j is None:
            f = 1.0 if target <= 0 or k <= 0 else min(1.0, (R - target * E) / (k * V) * (1 + 1e-9))
            for i in np.where(self.shares > 0)[0]:
                cash = self._trade(d, i, -f * self.shares[i], reason, cash)
            self.events.append({'date': d, 'type': reason, 'detail': f'sold {f:.1%} of each holding (${f * V:,.0f})'
                                + (f' to meet {target:.0%} of the maintenance requirement' if target > 0 else '')})
            return cash
        Vj = float(self.shares[j] * self.price[j])
        if Vj <= 0:
            return cash
        f = 1.0 if k <= 0 else min(1.0, (R - target * E) / (k * Vj) * (1 + 1e-9))
        cash = self._trade(d, j, -f * self.shares[j], reason, cash)
        self.events.append({'date': d, 'type': reason, 'detail': f'sold {f:.1%} of {self.syms[j]} (${f * Vj:,.0f}, '
                            f'least profitable first) toward {target:.0%} of the maintenance requirement'})
        return cash

    def rebalance(self, d, cash, equity, mm: float = 0.0) -> float:
        """`cash` is the operating cash (the money-market balance `mm` left out). called_away 'rebuy' may spend mm
        for a buy-back; the amount is left in self.mm_spent for engine.simulate() to take off its balance."""
        i, pc = self.i, self.pc
        self.mm_spent = 0.0
        self.rebought_today = set()     # holdings whose buy-back filled this session (cc_reenter_after_rebuy)
        self._recon = i in self.targets
        if i in self.targets:           # universe reconstitution: the new members' target weights
            self.target = self.targets[i]
        if self.frozen:
            return cash
        tradable = self.alive & np.isfinite(self.price) & (self.price > 0)
        if not tradable.any() or equity <= 0:
            return cash
        if self.rebuy_mode == 'rebuy':
            cash = self._rebuy_free_cash(d, cash, mm, tradable)
        for j in np.where((self.rebuy_n > 0) & (self.rebuy_at <= i) & tradable & (self.rebuy_mode == 'rebuy_margin'))[0]:
            # shares called away last session: buy the same count back at this close (cash account: what cash allows)
            dsh = self.rebuy_n[j] * self.raw[i, j] / self.price[j]
            if pc.margin_model == 'cash':
                dsh *= min(1.0, max(cash, 0.0) / (dsh * self.price[j] * (1 + pc.cost_bps / 1e4)))
            n0 = self.rebuy_n[j]
            self.rebuy_n[j] = 0.0
            if dsh * self.price[j] >= 0.01:
                self.rebuy_full[j] += 1
                self.rebought_today.add(int(j))
                cash = self._trade(d, j, dsh, 'rebuy after call-away', cash)
                self.events.append({'date': d, 'type': 'rebuy', 'detail': f'bought back {dsh * self.price[j] / self.raw[i, j]:,.0f} '
                                    f'of {n0:,.0f} {self.syms[j]} shares called away, at {self.raw[i, j]:.2f}'})
        reason = None
        if i == 0:
            reason = 'initial'
        elif i in self.scheduled:
            reason = 'scheduled'
        elif pc.rebalance == 'drift':
            held = tradable & ~self.pending
            w = self.shares * np.nan_to_num(self.price) / equity
            tgt = self.target
            if self.keep.any():     # a holding kept above target for its open calls is not drift
                tgt = np.maximum(tgt, np.minimum(w, np.nan_to_num(self.keep * self.raw[i] / equity)))
            if held.any() and (np.abs(w - tgt)[held] > pc.drift_pct / 100).any():
                reason = 'drift'
        # called_away 'rebuy': a scheduled/drift rebalance restores the target weights, so it replaces any pending
        # buy-back (incl. one queued by a call-away earlier this session). 'rebuy_margin' keeps the old behaviour:
        # the queued buy-back still runs the next session, on top of the rebalance.
        if reason in ('scheduled', 'drift') and self.rebuy_mode == 'rebuy' and (self.rebuy_n > 0).any():
            for j in np.where(self.rebuy_n > 0)[0]:
                self.rebuy_cleared[j] += self.rebuy_n[j]
                self.events.append({'date': d, 'type': 'rebuy cleared', 'detail': f'{self.syms[j]}: the {reason} '
                                    f'rebalance replaces the pending buy-back of {self.rebuy_n[j]:,.1f} shares'})
            self.rebuy_n[:] = 0.0
        mask = tradable if reason else tradable & self.pending
        if not mask.any():
            return cash
        reason = reason or 'initial'
        px = np.where(tradable, self.price, 1.0)
        c = pc.cost_bps / 1e4
        investable = equity
        for _ in range(2):      # size targets on equity net of this rebalance's own costs (no loan at 100%)
            dsh = np.where(mask, self.target * investable / px - self.shares, 0.0)
            investable = equity - c * float(np.abs(dsh * px).sum())
        dv = dsh * np.nan_to_num(self.price)
        dsh[np.abs(dv) < 0.01] = 0.0
        kept = 0.0          # sale proceeds given up to keep shares under open calls (cc_round_lots)
        if reason in ('scheduled', 'drift') and self.keep.any():
            for j in np.where((dsh < 0) & (self.keep > 0))[0]:
                floor_u = self.keep[j] * self.raw[i, j] / self.price[j]
                new = min(max(dsh[j], floor_u - self.shares[j]), 0.0)
                if new > dsh[j] + 1e-12:
                    kept += (new - dsh[j]) * self.price[j]
                    self.held_back[j] += 1
                    self.events.append({'date': d, 'type': 'rebalance held', 'detail':
                                        f'{self.syms[j]}: kept {self.keep[j]:,.0f} shares under open calls (target '
                                        f'{(self.shares[j] + dsh[j]) * self.price[j] / self.raw[i, j]:,.0f}); its '
                                        'weight stays above target until the calls close'})
                    dsh[j] = new if abs(new * self.price[j]) >= 0.01 else 0.0
            if kept > 0:    # proceeds kept back beyond this rebalance's buys: the unprotected holdings sell the
                #             rest pro rata, so keeping a lot never creates a loan
                bv = float((np.where(dsh > 0, dsh, 0.0) * px).sum())
                free = np.where(mask & (self.keep <= 0), (self.shares + np.where(dsh < 0, dsh, 0.0)) * px, 0.0)
                gap = kept - bv
                if gap > 0.01 and free.sum() > 0:
                    dsh = np.where(dsh > 0, 0.0, dsh) - np.minimum(gap / free.sum(), 1.0) * free / px
                    kept = 0.0
        n0, cost0 = len(self.rows), self.costs
        for j in np.where(dsh < 0)[0]:                         # sells first
            cash = self._trade(d, j, dsh[j], reason, cash)
        buys = np.where(dsh > 0)[0]
        if len(buys):
            scale = 1.0
            if kept > 0:            # buys shrink by the proceeds kept back, so holding the lot never adds a loan
                bv = float((dsh[buys] * self.price[buys]).sum())
                scale = max(bv - kept, 0.0) / bv if bv > 0 else 1.0
            if pc.margin_model == 'cash':                       # no loan: buy only with the cash there is
                need = float((dsh[buys] * self.price[buys]).sum()) * (1 + pc.cost_bps / 1e4)
                scale = min(scale, max(cash, 0.0) / need) if need > 0 else scale
            for j in buys:
                if scale * dsh[j] * self.price[j] >= 0.01:
                    cash = self._trade(d, j, scale * dsh[j], reason, cash)
        self.pending[mask] = False
        trades = self.rows[n0:]
        if trades:
            if reason in ('scheduled', 'drift'):
                self.rebalance_days += 1
            traded = sum(abs(t['value']) for t in trades)
            self.events.append({'date': d, 'type': 'rebalance' if reason != 'initial' else 'initial buy',
                                'detail': f'{reason}: {len(trades)} trade(s), ${traded:,.0f} traded, '
                                          f'cost ${self.costs - cost0:,.2f}'})
        return cash

    def _rebuy_free_cash(self, d, cash, mm, tradable) -> float:
        """called_away 'rebuy': buy back called-away shares at this close, only as many as free cash pays for
        (operating cash + the money-market balance, spent last; cash stays >= 0 after cost_bps; never a loan). The
        first attempt is the session after the call-away; an unbought remainder is retried on covered-call entry
        dates (retry_today) until a scheduled/drift rebalance clears it."""
        i, c, op0 = self.i, self.pc.cost_bps / 1e4, cash
        for j in np.where((self.rebuy_n > 0) & (self.rebuy_at <= i) & tradable)[0]:
            first = self.rebuy_at[j] == i
            if not (first or self.retry_today):
                continue
            rw, p = float(self.raw[i, j]), float(self.price[j])
            want = float(self.rebuy_n[j])                       # real shares
            free = max(cash + mm, 0.0)
            n = min(want, free / (rw * (1 + c)))
            if n * rw < 0.01:
                n = 0.0
            if n > 0:
                self.rebought_today.add(int(j))
                cash = self._trade(d, j, n * rw / p, 'rebuy after call-away', cash)
            left = want - n if want - n > 1e-6 else 0.0
            self.rebuy_n[j] = left
            if left == 0.0:
                self.rebuy_full[j] += 1
            elif n > 0:
                self.rebuy_partial[j] += 1
            if n > 0 or first:
                self.events.append({'date': d, 'type': 'rebuy', 'detail': (
                    f'{self.syms[j]}: bought back {n:,.1f} of {want:,.1f} shares at ${rw:,.2f} (${n * rw * (1 + c):,.0f}'
                    + (', all free cash' if left else '') + f'); {left:,.1f} pending') if left or not first else
                    f'bought back {n:,.0f} of {want:,.0f} {self.syms[j]} shares called away, at {rw:.2f}'})
        # the part of the spend beyond the operating cash came out of the money market
        self.mm_spent = min(mm, max(0.0, max(0.0, -cash) - max(0.0, -op0)))
        return cash

    def round_lots(self, d, cash, js) -> float:
        """cc_round_lots: for holdings js, buy each one's shortfall to its next round lot (ceil(real / 100) x 100
        real shares) at this close, cheapest to complete first, paid only from cash (cash stays >= 0 after cost_bps;
        never a loan, never a sale). A holding whose top-up doesn't fit the remaining cash is skipped."""
        i, c = self.i, self.pc.cost_bps / 1e4
        want = []
        for j in js:
            p, rw = float(self.price[j]), float(self.raw[i, j])
            if not (self.alive[j] and self.shares[j] > 0 and p > 0 and rw > 0):
                continue
            real = self.real_shares(j)
            n = math.ceil(real / 100 - 1e-9) * 100 - real
            if n > 1e-6:
                want.append((n * rw, j, n))
        for v, j, n in sorted(want):
            total = v * (1 + c)
            if total > cash + 1e-9:
                self.lot_unfunded[j] += 1
                self.lot_need[j] = min(self.lot_need[j], total)
                self.lot_free[j] = max(self.lot_free[j], cash)
                if self.lot_unfunded[j] == 1:
                    self.events.append({'date': d, 'type': 'round lot skipped', 'detail':
                                        f'{self.syms[j]}: {n:,.2f} shares (${total:,.0f} with costs) would complete '
                                        f'a round lot ({math.ceil(self.real_shares(j) / 100 - 1e-9) * 100:,.0f}); '
                                        f'free cash ${max(cash, 0):,.0f}. Retried each entry date (not logged again)'})
                continue
            before = cash
            target = math.ceil(self.real_shares(j) / 100 - 1e-9) * 100
            cash = self._trade(d, j, n * float(self.raw[i, j]) / float(self.price[j]), 'round lot', cash)
            self.lot_n[j] += 1
            self.lot_shares[j] += n
            self.lot_cash[j] += before - cash
            self.events.append({'date': d, 'type': 'round lot', 'detail':
                                f'{self.syms[j]}: bought {n:,.2f} shares (${before - cash:,.0f}) from cash to complete a '
                                f'round lot ({target:,.0f}); cash ${before:,.0f} → ${cash:,.0f}'})
        return cash

    def record(self, d, cash, equity) -> dict:
        V = self.value()
        if len(self.syms):
            self.vals[self.i] = self.shares * np.nan_to_num(self.price)
        return {'stock_value': V, 'loan': max(-cash, 0.0), 'gross_leverage': V / equity if equity > 0 else np.nan,
                'S_tr': self.bench[self.i], 'interest_cum': self.earned - self.paid, 'stock_costs_cum': self.costs}


# ------------------------------------------------------------------------------------------- run

@dataclass
class PortfolioResult:
    config: dict
    res: engine.Result                 # daily, trades (overlay), events (merged), data_quality
    stats: dict
    rebalances: pd.DataFrame
    holdings_series: dict
    attribution: dict
    warnings: list
    cc_holdings: list = field(default_factory=list)    # covered call: one row per underlying, then 'TOTAL'
    universe: dict | None = None                        # PortfolioConfig.universe: universe.Universe.log()


CC_SUM = ['contracts_sold', 'positions', 'premium', 'options_pnl', 'take_profits', 'expired_worthless', 'called_away',
          'shares_called_away', 'dividends', 'open_contracts', 'strikes_raised', 'skipped_below_basis',
          'skipped_no_shares', 'skipped_below_one_contract', 'early_assignment_risk', 'lot_topups',
          'shares_bought_for_lots', 'cash_used_for_lots', 'lot_topups_unfunded', 'rebalances_held', 'rebuys_full',
          'rebuys_partial', 'rebuy_pending_shares', 'reentries', 'reentries_skipped']


def cc_total(rows: list[dict]) -> dict:
    """The covered call's per-holding rows summed (additive fields; shares, bases and day counts are per holding,
    None here)."""
    return {**{k: None for k in rows[0]}, 'symbol': 'TOTAL', **{k: sum(r[k] or 0 for r in rows) for k in CC_SUM}}


def select_covered(cfg: Config, stores: dict, dates: list) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Covered-call picks on every underlying, selected in parallel threads (each Store's chain query and IV solve
    is independent; Store.entry_chains does the expiry pick in SQL). Picks carry `symbol`; with several
    underlyings each skip reason starts with 'SYM: '. Returns (picks, skipped, {symbol: strike ladder})."""
    syms, multi = list(stores), len(stores) > 1

    def one(s):
        c = replace(cfg, ticker=s)
        ds = [x for x in dates if x >= pd.Timestamp(data.options_start(s))]
        p, k = engine.select(c, stores[s], dates=ds)
        return p, k, engine.strike_ladder(c, stores[s], ds, p)
    out = engine._parallel(one, syms)
    ps = [p.assign(symbol=s) for s, (p, _, _) in zip(syms, out) if len(p)]
    picks = pd.concat(ps, ignore_index=True) if ps else pd.DataFrame()
    ks = [k.assign(symbol=s, reason=(f'{s}: ' if multi else '') + k.reason.astype(str))
          for s, (_, k, _) in zip(syms, out) if len(k)]
    skipped = pd.concat(ks, ignore_index=True) if ks else pd.DataFrame(columns=['date', 'reason', 'symbol'])
    return picks, skipped, {s: lad for s, (_, _, lad) in zip(syms, out)}


def load(pc: PortfolioConfig, since=None) -> dict:
    """Prices for the holdings and the benchmark; ValueError when a symbol has no prices from `since` on."""
    since = since or pc.start
    P = data.equity_prices(pc.symbols() + [pc.benchmark], since)
    missing = [s for s in dict.fromkeys(pc.symbols() + [pc.benchmark]) if s not in P['last'].index]
    if missing:
        raise ValueError(f"no prices in lake.prices_adjusted from {pd.Timestamp(since).date()} on: "
                         f"{', '.join(missing)}")
    return P


def overlay_start(options: Config, ticker: str | None = None) -> str:
    """First session with option data for the overlay: the quotes' first date in quote mode, else the ticker's bars."""
    if getattr(options, 'quotes', None):
        from . import quotes
        return quotes.FIRST
    return data.options_start(ticker or options.ticker)


def quote_overlay_problems(pc: PortfolioConfig, options: Config) -> list[str]:
    """quotes 'optionsdx' as a portfolio overlay (docs/DEBUGGING.md §4v): SPX index options on the quotes, cash-settled,
    written on top of the holdings (put_underlyings 'none'), so nothing that needs shares of SPX or one option chain
    per holding. Stock legs stay on lake.prices_adjusted."""
    p, s = [], options.structure
    if s in engine.COVERED:
        p.append(f"quotes 'optionsdx' overlay: SPX options are cash-settled and the holdings are not SPX, so a {s} "
                 "has no shares to cover it; use a put or spread structure.")
    if s == 'Short put' and options.put_underlyings != 'none':
        p.append("quotes 'optionsdx' overlay: the quotes are SPX only; set put_underlyings 'none' (puts on the "
                 "ticker SPX, not on each holding).")
    if s == 'Short put' and options.put_assigned == 'hold':
        p.append("quotes 'optionsdx' overlay: SPX puts settle in cash, nothing is delivered; set put_assigned "
                 "'cash'.")
    if getattr(options, 'early_assignment', 'off') != 'off':
        p.append("quotes 'optionsdx' overlay: SPX options are European; set early_assignment 'off'.")
    if pc.universe is not None:
        p.append("quotes 'optionsdx' overlay: a universe portfolio is not supported; list the holdings.")
    return p


def check_covered(pc: PortfolioConfig, options: Config | None) -> None:
    """A covered call needs holdings to write on: with cc_underlyings='all' at least one holding (weight > 0),
    with a list every listed symbol among the holdings. ValueError otherwise. A universe config has no holdings until
    universe.resolve(); run() checks again after it, so the early (config / API) call skips it."""
    if options is not None and getattr(options, 'quotes', None) is not None:
        bad = quote_overlay_problems(pc, options)
        if bad:
            raise ValueError(' '.join(bad))
    if pc.universe is not None and not pc.holdings:
        return
    if options is not None and options.structure not in engine.COVERED and options.structure == 'Short put':
        held, u = pc.symbols(), options.put_underlyings
        if u == 'all' and not held:
            raise ValueError("put_underlyings 'all' needs holdings (weight > 0): they name the put universe.")
        if isinstance(u, (list, tuple)):
            bad = [str(x).upper() for x in u if str(x).strip().upper() not in held]
            if bad:
                raise ValueError(f"put_underlyings: {', '.join(bad)} must be among the holdings (weight > 0).")
        if options.put_assigned == 'hold' and u == 'none' and options.ticker not in held:
            raise ValueError(f"put_assigned 'hold' delivers shares into a holding: add {options.ticker} to the "
                             "holdings or set put_underlyings.")
        return
    if options is None or options.structure not in engine.COVERED:
        return
    held, u = pc.symbols(), options.cc_underlyings
    if u == 'all':
        if not held:
            raise ValueError('A covered call needs holdings (weight > 0): the calls are covered by their shares.')
        return
    bad = [str(x).upper() for x in u if str(x).strip().upper() not in held]
    if bad:
        raise ValueError(f"A covered call on {', '.join(bad)} needs {'it' if len(bad) == 1 else 'them'} among the "
                         'holdings (weight > 0): the calls are covered by those shares.')


def warnings_for(pc: PortfolioConfig, P: dict, options: Config | None) -> list[str]:
    w, lo, hi = [], pd.Timestamp(pc.start), pd.Timestamp(pc.end)
    if options is not None and options.structure in engine.COVERED:
        if options.called_away == 'cash' and pc.rebalance == 'none':
            w.append('shares called away are not bought back (called_away cash, rebalance none): the proceeds stay '
                     'cash and later calls need shares to cover them')
        if options.exit_sessions_before_expiry > 0:
            w.append(f'calls are closed {options.exit_sessions_before_expiry} session(s) before expiry, so shares are '
                     'never called away; set it to 0 to hold to expiry')
    if options is not None and options.structure == 'Short put' and options.put_assigned == 'hold':
        if options.exit_sessions_before_expiry > 0:
            w.append(f'puts are closed {options.exit_sessions_before_expiry} session(s) before expiry, so none is ever '
                     'assigned; set exit_sessions_before_expiry to 0 to hold to expiry')
        if pc.rebalance != 'none' and not stock_from_puts_only(options):
            w.append(f'rebalance {pc.rebalance}: a scheduled/drift rebalance trades assigned shares back to the target '
                     'weights (use rebalance none to keep them)')
    note = stx.american_note(options) if options is not None else None    # box on American options
    if note:
        w.append(note)
    if stock_from_puts_only(options) and pc.rebalance != 'none':
        w.append(f'rebalance {pc.rebalance} is ignored: with put_buy_holdings false stock comes only from put '
                 'assignment and is never rebalanced')
    for s in pc.symbols():
        first, last = P['first'][s], P['last'][s]
        if first > lo + pd.Timedelta(days=7):
            w.append(f'{s} has no price before {first.date()}: its weight stays cash until then')
        if last < P['data_last'] and last < hi:
            w.append(f'{s} stopped trading after {last.date()}: it is sold at its last price into cash')
    if hi > P['data_last']:
        w.append(f'prices end on {P["data_last"].date()}: the backtest stops there')
    tk = None if options is None else options.ticker if not options.put_multi() else \
        (put_symbols(pc, options) or [options.ticker])[0]
    if options is not None and lo < pd.Timestamp(overlay_start(options, tk)):
        w.append(f'the overlay only trades from {overlay_start(options, tk)} (first option data); before that the account '
                 'holds stock and cash only')
    lev = pc.leverage * sum(h['weight'] for h in pc.holdings)
    if lev > 1 + 1e-9 and pc.margin_model != 'cash':
        w.append(f'stock exposure {lev:.0%} of equity: the excess is a margin loan at T-bill + '
                 f'{pc.margin_spread:.2%}')
    return w


def run(pc: PortfolioConfig, options: Config | None = None, store=None, stores=None) -> PortfolioResult:
    """`store`: the overlay ticker's Store. A covered call writes on cc_symbols() and needs a Store per underlying:
    `stores` (a dict, or a callable symbol -> Store) supplies them; missing ones are loaded in parallel."""
    pc0, uni = pc, None
    if pc.universe is not None:     # holdings = every member over the run; targets per reconstitution below
        from . import universe
        pc, uni = universe.resolve(pc)
    P = load(pc)
    sess = data.sessions()
    lo, hi = pd.Timestamp(pc.start), min(pd.Timestamp(pc.end), P['data_last'])
    days = sess.trade_date[(sess.trade_date >= lo) & (sess.trade_date <= hi)].tolist()
    if not days:
        raise ValueError(f'no sessions with prices between {pc.start} and {pc.end}')
    def on_days(w):
        return w.reindex(w.index.union(pd.DatetimeIndex(days))).ffill().reindex(days)
    bench = on_days(P['close_tr'])[pc.benchmark]
    drip = pc.dividends == 'reinvest'
    px = on_days(P['close_tr'] if drip else P['close_adj'])
    div = None if drip else P['div'].reindex(days).fillna(0.0)
    check_covered(pc, options)
    sleeve = Sleeve(pc, days, sess, px, P['last'], P['data_last'], data.rates_on(days), bench, div,
                    raw=on_days(P['close']), adj=on_days(P['close_adj']), dv=P['div'].reindex(days).fillna(0.0))
    sleeve.frozen = stock_from_puts_only(options)
    if uni is not None:
        uni.attach(sleeve, pc.leverage)
    ladder, ustores = None, None
    if options is not None:
        # with a universe the overlay writes on the members from the first option session on (picks are then
        # limited to each period's members below)
        opc = pc if uni is None else replace(pc, holdings=[h for h in pc.holdings if h['symbol'] in set(
            uni.overlay_symbols(data.options_start(options.ticker)))])
        cfg = overlay_config(options, opc)
        if cfg.structure in engine.COVERED:
            ustores = get_stores(cc_symbols(opc, cfg), store, stores)
            store = ustores[cfg.ticker]
        elif cfg.put_multi():           # short puts on each listed holding: one Store per underlying
            ustores = get_stores(put_symbols(opc, cfg), store, stores)
            store = ustores[cfg.ticker]
        elif store is None:
            store = get_stores([cfg.ticker], None, stores)[cfg.ticker]
        dates = [x for x in engine.entry_dates(cfg, store.sessions) if x >= pd.Timestamp(overlay_start(cfg))]
        if ustores is not None:
            picks, skipped, ladder = select_covered(cfg, ustores, dates)
        else:
            picks, skipped = engine.select(cfg, store, dates=dates)
        if uni is not None:
            picks, skipped = uni.filter_picks(picks, skipped)
    else:
        cfg = overlay_config(Config(), pc)
        store, dates = None, []
        picks, skipped = pd.DataFrame(), pd.DataFrame(columns=['date', 'reason'])
    res = engine.simulate(cfg, store, picks, skipped, sleeve=sleeve, ladder=ladder, stores=ustores)
    d = res.daily
    if len(sleeve.events):
        res.events = pd.concat([res.events, pd.DataFrame(sleeve.events)], ignore_index=True) \
            .sort_values('date', kind='stable').reset_index(drop=True)
    if ustores is not None:
        res.data_quality['put_underlyings' if cfg.put_multi() else 'cc_underlyings'] = list(ustores)
    res.data_quality.update({'entries_scheduled': len(dates) if options is not None else 0,
                             'stock_trades': len(sleeve.rows),
                             'holdings_delisted': int(sum(1 for j in range(len(sleeve.syms)) if not sleeve.alive[j]))})
    if options is None:
        res.data_quality.update({'lake_snapshot': data.current_snapshot()})

    # attribution: these sum to final equity - capital
    opt_fees = float(d.option_fees_cum.iloc[-1])
    opt_net = float(d.options_pnl_cum.iloc[-1])
    mm_int = float(res.stats.get('money_market_interest', 0.0))
    attribution = {'equity_sleeve': float(d.stock_value.iloc[-1]) + sleeve.sold - sleeve.bought,
                   'dividends': sleeve.dividends,
                   'options': opt_net + opt_fees, 'interest': sleeve.earned - sleeve.paid,
                   'money_market_interest': mm_int,
                   'stock_costs': -sleeve.costs, 'option_fees': -opt_fees}
    years = max((d.index[-1] - d.index[0]).days, 1) / 365.25
    st = dict(res.stats)
    st.update({'options_pnl': opt_net, 'interest_paid': sleeve.paid, 'interest_earned': sleeve.earned,
               'max_gross_leverage': float(d.gross_leverage.max()), 'avg_gross_leverage': float(d.gross_leverage.mean()),
               'max_loan': float(d.loan.max()), 'rebalance_count': sleeve.rebalance_days,
               'turnover': sleeve.turnover_value / float(d.equity.mean()) / years if d.equity.mean() > 0 else np.nan,
               'margin_calls': sleeve.margin_calls, 'stock_costs': sleeve.costs,
               'dividends_received': sleeve.dividends})
    # Fund expense ratios are charged inside each fund's NAV, so they are already in the prices above: this only
    # reports them (value held x ratio / 252 per session), it does not deduct them again.
    fees = data.fund_fees(sleeve.syms)
    if fees:
        er = np.array([fees.get(s, 0.0) for s in sleeve.syms])
        held = float(sleeve.vals.sum()) / 252
        st.update({'fund_expenses': float((sleeve.vals * er).sum()) / 252,
                   'avg_expense_ratio': float((sleeve.vals * er).sum()) / 252 / held if held > 0 else np.nan})
    st.setdefault('trades', 0)

    # weekly holding weights (last session of each week), as fractions of equity
    wk = ~pd.Series(d.index.to_period('W'), index=d.index).duplicated(keep='last').to_numpy()
    eq = d.equity.to_numpy()[wk]
    safe = np.where(eq > 0, eq, np.nan)
    weights = {s: sleeve.vals[wk, j] / safe for j, s in enumerate(sleeve.syms)}
    weights['cash'] = d.cash.to_numpy()[wk] / safe
    if options is not None:
        weights['options'] = d.options_value.to_numpy()[wk] / safe
    hs = {'date': list(d.index[wk]), 'weights': weights}
    rb = pd.DataFrame(sleeve.rows, columns=['date', 'symbol', 'shares_delta', 'price', 'value', 'cost', 'reason'])
    cch = res.cc_holdings + [cc_total(res.cc_holdings)] if res.cc_holdings else []
    warns = warnings_for(pc, P, options)
    if uni is not None:
        from . import universe
        warns = universe.filter_warnings(uni, warns)
    return PortfolioResult({'portfolio': asdict(pc0), 'options': asdict(cfg) if options is not None else None},
                           res, st, rb, hs, attribution,
                           warns + no_trade_warning(cfg, dates, skipped, st['trades'])
                           + never_traded_warning(res.cc_holdings, st['trades']), cch,
                           uni.log() if uni is not None else None)


def never_traded_warning(rows: list[dict], trades: int) -> list[str]:
    """Covered calls on several holdings: one warning listing the holdings that never sold a call, and why
    (e.g. 'META: 52 shares, below one contract'). Left out when nothing traded (no_trade_warning covers it)."""
    none = [r for r in rows if r.get('never_traded')]
    if not none or not trades:
        return []
    return ['covered calls never traded on ' + '; '.join(f"{r['symbol']}: {r['never_traded']}" for r in none)]


def no_trade_warning(cfg: Config, dates: list, skipped: pd.DataFrame, trades: int) -> list[str]:
    """One warning when an overlay was configured and every scheduled entry was skipped, naming the main reason."""
    if not dates or trades or skipped is None or not len(skipped):
        return []
    kinds = skipped['reason'].astype(str).str.replace(r'[-\d.,$]+', '#', regex=True).value_counts()
    top, n = kinds.index[0], int(kinds.iloc[0])
    msg = f'the overlay opened no trades: all {len(dates)} scheduled entries were skipped ({n} for "{top}"'
    msg += f'; {len(kinds) - 1} other reason(s))' if len(kinds) > 1 else ')'
    credit = skipped['reason'].astype(str).str.extract(r'^credit ([\d.]+) below min', expand=False).dropna().astype(float)
    if len(credit):
        msg += (f'. Min credit is per share: {cfg.min_credit:.2f}/share is ${cfg.min_credit * 100:,.0f} per contract, '
                f'while the credits offered were {credit.min():.2f}–{credit.max():.2f}/share')
    return [msg]


def preview(pc: PortfolioConfig, options: Config | None = None, store=None, as_of=None, stores=None) -> dict:
    """The portfolio bought at `capital` on one session (default: the latest), the requirement it leaves, and the
    overlay trade (engine.preview) sized from the shared account. A covered call previews every underlying (in
    parallel): `overlay_by_holding` has one row each (shares, round lots, contracts, the call and its credit);
    `overlay` is the first underlying that can trade (`overlay_symbol`)."""
    want = pd.Timestamp(as_of) if as_of is not None else None
    if pc.universe is not None:     # the universe's members and weights as of that session
        from . import universe
        pc = universe.preview_pc(pc, want)
    check_covered(pc, options)
    P = load(pc, since=min(pd.Timestamp(pc.start), want) if want is not None else pc.start)
    close = P['close']
    idx = close.index[close.index <= want] if want is not None else close.index
    if not len(idx):
        raise ValueError(f'no prices on or before {want.date()}')
    when = idx.max()
    last = close.loc[:when].ffill().iloc[-1]
    names = data.securities().set_index('symbol')['name']
    w = {h['symbol']: h['weight'] for h in pc.holdings}
    hold, warns = [], []
    for s in pc.symbols():
        p = last.get(s, np.nan)
        ok = p == p and p > 0 and P['first'][s] <= when
        if not ok:
            warns.append(f'{s} has no price on or before {when.date()}')
        v = pc.leverage * w[s] * pc.capital if ok and not stock_from_puts_only(options) else 0.0
        hold.append({'symbol': s, 'name': names.get(s), 'weight': w[s], 'price': p if ok else None,
                     'shares': v / p if ok else 0.0, 'value': v})
    sv = sum(h['value'] for h in hold)
    ri, rm = stock_rates(pc.margin_model, pc.pm_move)
    out = {'date': when, 'capital': pc.capital, 'holdings': hold, 'stock_value': sv, 'cash': pc.capital - sv,
           'loan': max(sv - pc.capital, 0.0), 'requirement': {'stock_initial': ri * sv, 'stock_maintenance': rm * sv},
           'buying_power_excess': pc.capital - ri * sv, 'overlay': None, 'overlay_contracts': None,
           'warnings': warns + [x for x in warnings_for(pc, P, options) if 'no price before' not in x]}
    if options is not None and options.structure in engine.COVERED:
        cfg = overlay_config(options, pc)
        syms = cc_symbols(pc, cfg)
        sts = get_stores(syms, store, stores)

        def one(s):
            ui = sts[s].underlying.index
            ui = ui[ui <= when]
            if not len(ui):
                return {'date': when, 'error': f'no {s} price on or before {when.date()}'}
            return engine.preview(replace(cfg, ticker=s), sts[s], ui.max())
        ps = engine._parallel(one, syms)
        rows = []
        for s, p in zip(syms, ps):
            sh = next((h['shares'] for h in hold if h['symbol'] == s), 0.0)
            lots = math.floor(sh / 100 + 1e-9)
            n = min(lots, cfg.fixed_qty) if cfg.sizing == 'fixed' else lots
            n = max(min(n, cfg.max_contracts) if cfg.max_contracts else n, 0)
            ok = 'error' not in p
            leg = p['legs'].iloc[0] if ok else None
            why = p.get('error') if not ok else \
                (f'{sh:,.0f} shares at the starting capital, below one contract (100 shares)' if lots < 1 else None)
            rows.append({'symbol': s, 'shares': sh, 'lots': lots, 'contracts': n if ok else 0, 'ok': ok and n > 0,
                         'reason': why, 'date': p['date'], 'spot': p.get('S'),
                         'contract': None if leg is None else leg.contract,
                         'strike': None if leg is None else float(leg.strike),
                         'delta': None if leg is None else float(leg.delta),
                         'iv': None if leg is None else float(leg.iv), 'credit': p.get('credit'),
                         'premium': p['credit'] * n * 100 if ok else 0.0, 'expiration': p.get('expiration'),
                         'dte': p.get('dte')})
            if ok and lots < 1:
                out['warnings'].append(f'{s}: {sh:,.0f} shares at the starting capital, below one contract (100 '
                                       'shares): no covered call on it until it holds 100')
        k = next((i for i, r in enumerate(rows) if r['ok']),
                 next((i for i, p in enumerate(ps) if 'error' not in p), 0))
        out.update(overlay=ps[k], overlay_contracts=rows[k]['contracts'], overlay_symbol=syms[k],
                   overlay_by_holding=rows)
    elif options is not None:
        cfg = overlay_config(options, pc)
        uidx = store.underlying.index
        uidx = uidx[uidx <= when]
        if not len(uidx):
            out['overlay'] = {'date': when, 'error': f'no {cfg.ticker} price on or before {when.date()}'}
            return out
        p = engine.preview(cfg, store, uidx.max())
        out['overlay'] = p
        if 'error' not in p:
            c = cfg
            if cfg.put_multi() and cfg.bp_split != 'none':     # the first underlying's share of bp_pct
                syms = put_symbols(pc, cfg)
                tot = sum(w.get(x, 0.0) for x in syms)
                share = w.get(cfg.ticker, 0.0) / tot if cfg.bp_split == 'weight' and tot > 0 else 1 / max(len(syms), 1)
                c = replace(cfg, bp_pct=cfg.bp_pct * share)
            out['overlay_contracts'] = contracts_from_account(c, p, pc.capital, ri * sv)
    return out


def contracts_from_account(c: Config, p: dict, equity: float, stock_initial: float) -> int:
    """Contracts the overlay would open: bp_pct of the margin excess (bp_base 'equity': of equity), capped by
    max_bp_util room (bp_base 'equity': the options' own share of equity, and stock + options <= equity)."""
    m = p['margin']
    if c.sizing == 'fixed':
        n = c.fixed_qty
    elif c.sizing == 'risk_pct':
        risk = p['max_loss'] if math.isfinite(p['max_loss']) else m
        n = math.floor(c.risk_pct * equity / risk) if risk > 0 and math.isfinite(risk) else 0
    else:
        base = equity - (stock_initial if c.bp_base == 'excess' else 0.0)
        n = math.floor(c.bp_pct * base / m) if m > 0 and math.isfinite(m) else 0
    if c.max_contracts:
        n = min(n, c.max_contracts)
    if m > 0 and math.isfinite(m):
        room = c.max_bp_util * equity - stock_initial if c.bp_base == 'excess' else \
            min(c.max_bp_util * equity, equity - stock_initial)
        n = min(n, math.floor(room / m))
    return max(int(n), 0)
