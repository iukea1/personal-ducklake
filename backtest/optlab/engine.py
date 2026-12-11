"""Daily-bar options backtester behind the Optlab web app (webapp/).

Same accounting as the Nautilus runs (run.py / strategies/spy_put.py), but a plain Python loop so a
backtest takes seconds and every rule is a setting:

  - Entries and exits fill at the session close (BestPriceFillModel equivalent). Intraday TP/SL mode
    instead triggers on the option's daily high/low and fills at the trigger level (or the open on a gap).
  - Equity = cash + market value of open options (short premium is in cash at the fill, the short leg
    is a liability marked at the last close); the same convention reconciles run.py to the cent.
  - Intraday TP/SL: a single leg uses its own daily high/low; a multi-leg position is repriced at the
    underlying's high/low/open (Black-Scholes at each leg's current IV, anchored to the market close),
    since the legs' own extremes never happen at the same moment.
  - No historical greeks: delta comes from Black-Scholes IV backed out of each bar close
    (S = raw underlying close, q = trailing-12-month dividends / close, r = the Treasury par yield interpolated to
    the option's own days to expiry from lake.rates_daily (Config.rate_match='expiry', the default; a 60-day option
    gets the 2M rate), or the short rate (1M bill, 3M before 2001-07-31) for every option with rate_match='short').
  - A leg with no bar on a day keeps its last close (or a Black-Scholes mark at its last IV, setting
    mark_missing='model'); every such leg-day is counted as stale.
  - A position still open on its expiration session settles at intrinsic value against the raw close
    (cash-settled equivalent of assignment + selling the shares).
  - Premium handling (Config.premium): 'reinvest' keeps option P&L in the account, so % sizing compounds it.
    'money_market' sweeps each closed position's net P&L (premium kept after the cost to close and fees) into a
    money-market balance that earns the 1M T-bill daily and is left out of sizing; a loss draws on that balance
    first (it never goes below 0), then on capital, and later premium refills that capital shortfall before
    anything is swept again. 'pool' is the same balance, but at each entry it funds
    floor(free balance / requirement per contract) extra contracts on top of the normal size (free = balance
    minus the current requirement of pool-funded contracts still open). The balance is part of cash and equity.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field, replace

import numpy as np
import pandas as pd

from . import bs
from . import intraday
from . import journal
from . import quotes
from . import structures_ext as stx

# (kind, side, role): side -1 = short, +1 = long; a wing sits beyond its kind's main strike
# (puts: lower strike, calls: higher strike).
STRUCTURES = {
    'Short put': [('P', -1, 'main')],
    'Short call': [('C', -1, 'main')],
    'Short strangle': [('P', -1, 'main'), ('C', -1, 'main')],
    'Put credit spread': [('P', -1, 'main'), ('P', 1, 'wing')],
    'Call credit spread': [('C', -1, 'main'), ('C', 1, 'wing')],
    'Iron condor': [('P', -1, 'main'), ('P', 1, 'wing'), ('C', -1, 'main'), ('C', 1, 'wing')],
    'Long put': [('P', 1, 'main')],
    'Long call': [('C', 1, 'main')],
    'Put debit spread': [('P', 1, 'main'), ('P', -1, 'wing')],
    'Call debit spread': [('C', 1, 'main'), ('C', -1, 'wing')],
    # portfolio mode only: one short call per 100 shares of the ticker held in the sleeve (see simulate())
    'Covered call': [('C', -1, 'main')],
}
COVERED = {'Covered call'}                 # structures tied to the sleeve's shares (portfolio mode only)
stx.register(STRUCTURES, COVERED)          # Collar (covered), Calendar spread, Jade lizard, Put / Call ratio spread,
                                           # Long / Short box spread: optlab/structures_ext.py
BASIS_MODES = ['cost', 'net_premium']
BELOW_BASIS = ['next_strike', 'skip']
CALLED_AWAY = ['rebuy', 'rebuy_margin', 'cash']
PUT_ASSIGNED = ['cash', 'hold']
BP_BASES = ['excess', 'equity']             # portfolio overlay bp_pct base (DEBUGGING.md §4v / portfolio overlay)
BP_SPLITS = ['none', 'equal', 'weight']
EARLY_ASSIGNMENT = ['off', 'rule']
LIQUIDATION_ORDERS = ['largest_req', 'least_profitable', 'stock_first', 'options_first']
DD_STOP_SCOPES = ['options', 'all']
ROLL_ON = ['tested', 'dte', 'both']        # or None (off)
ROLL_FALLBACK = ['hold', 'close']
ROLL_QTY = ['same', 'resize']
ENTRY_FREQS = ['monthly', 'weekly', 'every_n', 'daily']
EVENT_KINDS = ('FOMC', 'CPI', 'NFP')
EVENT_WINDOWS = ['before_expiry']          # or an int: the next N sessions
PREMIUM_MODES = ['reinvest', 'money_market', 'pool']
RATE_MATCH = ['expiry', 'short']
SPLIT_HANDLING = ['roll', 'stale']         # DEBUGGING.md §4i
PRICING_MODELS = ['bs', 'binomial']        # DEBUGGING.md §4i
VIX_BUCKETS = [(None, 15, '<15'), (15, 20, '15-20'), (20, 30, '20-30'), (30, None, '≥30')]


@dataclass
class Config:
    ticker: str = 'SPY'
    start: str = '2024-11-08'
    end: str = '2026-11-06'
    # structure and strikes
    structure: str = 'Short put'
    put_delta: float = 0.30
    call_delta: float = 0.30
    wing_mode: str = 'width'               # width ($ beyond the main strike) | delta
    wing_width: float = 5.0                # Long / Short box spread: the box width K2 - K1 in points (wing_mode ignored)
    wing_delta: float = 0.10
    # entry schedule and expiry
    entry_freq: str = 'monthly'            # monthly (session after each monthly expiry) | weekly | every_n | daily
    every_n: int = 5
    target_dte: int = 30
    dte_min: int = 20
    dte_max: int = 60
    monthly_only: bool = True
    min_volume: int = 10                   # each leg must have traded this many contracts on the entry day
    max_delta_miss: float = 0.05           # skip if the closest main-leg |delta| is further than this from target
    # exits
    take_profit_pct: float | None = None   # close when P&L >= x% of entry premium
    stop_loss_pct: float | None = None     # close when loss >= x% of entry premium
    trigger: str = 'close'                 # close | intraday (daily high/low)
    exit_sessions_before_expiry: int = 1   # 0 = hold to expiration
    exit_at_dte: int | None = None         # close once calendar DTE <= x
    max_hold_days: int | None = None
    exit_on_breach: bool = False           # close when the underlying closes through a short strike
    mark_missing: str = 'last'             # last | model
    # sizing and margin
    sizing: str = 'bp_pct'                 # bp_pct | fixed | risk_pct
    bp_pct: float = 0.30
    fixed_qty: int = 1
    risk_pct: float = 0.02
    margin_model: str = 'reg_t'            # reg_t | cash | pm
    pm_move: float = 0.15
    max_contracts: int | None = None
    # guard rails
    max_bp_util: float = 1.0
    max_open: int | None = None
    min_credit: float = 0.0                # min net premium per share at entry (credit structures)
    iv_min: float | None = None
    iv_max: float | None = None
    trend_sma: int | None = None           # enter only when the adjusted close is above its n-session SMA
    avoid_earnings: bool = False
    dd_pause_pct: float | None = None      # no new entries while drawdown from peak exceeds x%
    # market-regime guard rails: evaluated on the entry session's own close (no look-ahead); all off by default
    vix_min: float | None = None           # VIX close (points)
    vix_max: float | None = None
    require_contango: bool = False         # VIX < VIX3M
    vix_pct_max: float | None = None       # skip when VIX's 252-session percentile (0-100) is above this
    iv_rank_min: float | None = None       # the underlying's 252-session IV rank (0-100); missing -> skip
    iv_rank_max: float | None = None
    # the underlying's IV30 (lake.iv_rank_daily) minus its 20-session realized vol (annualized close-to-close log
    # returns of close_tr through the entry close) must be >= this (fraction: 0.02 = 2 vol points); missing -> skip
    iv_rv_min: float | None = None
    avoid_events: list[str] = field(default_factory=list)   # subset of FOMC, CPI, NFP (scheduled FOMC only)
    event_window: str | int = 'before_expiry'               # 'before_expiry' or N = within the next N sessions
    margin_call: str = 'liquidate'         # liquidate | flag
    # account and costs
    capital: float = 150_000.0
    fee_pct: float = 0.01                  # of premium notional per fill (Nautilus taker_fee convention)
    commission: float = 0.0                # $ per contract per leg per fill
    slippage_pct: float = 0.0              # of option price, against you
    # realism (all off by default): volume-aware fills and early assignment; see simulate()
    max_volume_pct: float | None = None    # cap each entry and each exit fill (TP/SL/time exits) at this share (0-1) of
                                           # the leg's bar volume that session (several legs: the thinnest); an exit's
                                           # remainder stays open and retries at the next close; expiry always settles
    impact_coef: float = 0.0               # square-root market impact per leg, against you, on top of slippage_pct:
                                           # impact_coef x option price x sqrt(contracts / bar volume) per share
    early_assignment: str = 'off'          # off | rule: a short single-leg option within early_assign_dte sessions of
                                           # expiry and ITM by >= early_assign_itm x strike is assigned at the close when
                                           # its extrinsic value < the next session's dividend (calls) or the carry
                                           # K x r x days to expiry / 365 (puts)
    early_assign_dte: int = 4              # sessions to expiry (LEAN's DefaultOptionAssignmentModel: 4 days)
    early_assign_itm: float = 0.05         # in the money by at least this share of the strike (LEAN: 5%)
    # margin-call policy and risk controls (all off / today's rule by default): see risk_* below and simulate()
    maint_rate: float | None = None        # stock maintenance requirement (fraction of long stock value); None = the
                                           # margin model's (reg_t 0.25, pm pm_move); ignored in a cash account
    margin_buffer: float = 0.0             # margin call only when requirement > equity x (1 + buffer) (LEAN's buffer)
    liquidation_order: str = 'largest_req'  # largest_req (options by requirement, then stock pro rata: today) |
                                           # least_profitable (LEAN: every option position and stock holding by
                                           # unrealized P&L, worst first) | stock_first (stock pro rata, then options by
                                           # requirement) | options_first (options by P&L worst first, then stock)
    liquidate_to: float | None = None      # after a call, liquidate until requirement <= this x equity (e.g. 0.9);
                                           # None = until requirement <= equity (today)
    margin_warn_pct: float | None = None   # 'margin warning' event when headroom (equity - requirement) / equity <=
                                           # this (LEAN: 0.05) on a day without a call; stat margin_warnings
    portfolio_dd_stop: float | None = None  # drawdown from the peak above this (0.25 = 25%) -> flatten every option
                                           # (dd_stop_scope 'all': and sell all stock), then pause entries
    dd_stop_scope: str = 'options'         # options | all (also sell the stock and freeze rebalances while paused)
    dd_resume: float = 21                  # after a stop: >= 1 = resume after this many sessions; < 1 = resume when
                                           # the drawdown from the pre-stop peak is back under this; the peak resets
    max_name_exposure: float | None = None  # cap stock + short-put notional (strike x 100 x qty) per underlying at
                                           # this fraction of equity: new short-put entries are sized down or skipped
    max_sector_exposure: float | None = None  # the same, summed over every underlying in the entry's sector
                                           # (data.sectors: Yahoo sector, else SEC SIC, else its own 'Unknown:SYM')
    trailing_stop_pct: float | None = None  # close an option position once its P&L per share falls this share of its
                                           # entry premium below its best close-to-close P&L since entry (from 0)
    interest_on_cash: bool = False         # positive cash earns the 1M T-bill rate
    premium: str = 'reinvest'              # reinvest | money_market | pool (see the module docstring)
    rate_match: str = 'expiry'             # BS rate: Treasury curve at each option's DTE | 'short' (1M bill for all)
    # covered calls (structure 'Covered call', portfolio mode): see simulate(). All off / inert by default.
    min_strike_vs_basis: float | None = None   # strike >= cost basis x (1 + this); 0 = at basis; None = off
    basis_mode: str = 'cost'               # cost (avg price paid per share incl. DRIP buys) | net_premium (minus
                                           # the covered calls' realized net P&L per share)
    below_basis: str = 'next_strike'       # target strike below the floor: next_strike (lowest listed strike >= floor
                                           # in the same expiry) | skip (no call this cycle)
    called_away: str = 'rebuy'             # rebuy (buy the delivered shares back at the next session's close with free
                                           # cash only, never a loan; the rest retried on entry dates) | rebuy_margin
                                           # (buy them all back at the next close, may borrow) | cash (keep the
                                           # proceeds; only a scheduled/drift rebalance reinvests)
    cc_reenter_after_rebuy: bool = True    # covered call: the session a buy-back fills (called_away rebuy or
                                           # rebuy_margin), sell a new call on that holding's free round lots at that
                                           # close instead of waiting for the next scheduled entry date
    cc_underlyings: str | list[str] = 'all'    # covered call scope: 'all' = every holding (weight > 0), or a list
                                           # of holdings; each one gets its own chain, delta pick and share count.
                                           # `ticker` is ignored for a covered call (set to the first underlying).
    cc_round_lots: bool = False            # covered call: on each entry date, buy every covered holding up to its next
                                           # round lot from free cash (never a loan or a sale), cheapest first; and
                                           # scheduled/drift rebalances keep 100 x open calls of each holding
    # short puts on the holdings (structure 'Short put', portfolio mode): see simulate(). All off / inert by default.
    put_underlyings: str | list[str] = 'none'  # 'none' = one put book on `ticker` (today's rule); 'all' = one per
                                           # holding (weight > 0), or a list of holdings: each gets its own chain,
                                           # delta pick and size; `ticker` is ignored (set to the first underlying)
    put_assigned: str = 'cash'             # a put in the money at expiry (raw close < strike): cash (settled at
                                           # intrinsic, today's rule) | hold (assigned: 100 shares per contract are
                                           # delivered into that holding at the strike, paid from cash, and held)
    put_buy_holdings: bool = True          # with put_underlyings: false = the holdings only name the put universe
                                           # (and the bp_split weights): the account starts in cash, stock comes only
                                           # from put assignment, and no rebalance (initial, scheduled, drift) trades
    bp_split: str = 'none'                 # bp_pct sizing over several underlyings: none (each entry sizes on the full
                                           # bp_pct, today's rule) | equal (bp_pct / N each) | weight (bp_pct x weight
                                           # / sum of weights); equal and weight also let a session's later entries
                                           # see the margin of its earlier ones (max_bp_util room)
    bp_base: str = 'excess'                # portfolio overlay bp_pct / vix_steps / max_bp_util base: excess (equity -
                                           # the stock's initial requirement, and the stock counts toward
                                           # max_bp_util) | equity (the options' own requirement as a share of equity,
                                           # on top of the stock's; entries still need stock + options <= equity).
                                           # Options-only runs: no difference (no stock)
    # splits and American pricing (DEBUGGING.md §4i); roll is the default since 2026-11-09 (stale settled a short
    # put held over NVDA's 10:1 split at the old strike 980 against a post-split close of 117.93)
    split_handling: str = 'roll'           # roll (default: on the ex-date it becomes qty x qty_multiplier of its
                                           # successor in lake.option_split_successors, strike = new_strike, marked at
                                           # close x contract_multiplier / 100; no successor traded (method 'none') ->
                                           # closed at its last pre-split mark) | stale (the old behaviour: the option
                                           # keeps its old symbol, stale marks, settled against the post-split close)
    pricing_model: str = 'bs'              # IV and delta for contract selection and mark_missing='model': bs (European
                                           # Black-Scholes, continuous trailing yield q) | binomial (American CRR tree,
                                           # binomial.STEPS steps, discrete dividends projected from the last paid one;
                                           # index underlyings keep the continuous q)
    # rolling (credit structures; all off by default): see simulate() and roll_trigger()
    roll_on: str | None = None             # null (off) | tested (the underlying closes through a short strike, or a
                                           # short leg's |delta| > roll_delta) | dte (calendar DTE <= roll_dte) | both
    roll_delta: float | None = None        # tested: also roll once a short leg's |delta| exceeds this (0-1; null =
                                           # strike breach only); must be above the target delta
    roll_dte: int = 21                     # dte: roll once calendar days to expiry <= this (before expiry day only)
    roll_out_dte: int = 0                  # the new position's target/min/max DTE = the normal ones + this many days
    roll_for_credit: bool = False          # roll only when the new position's net premium >= the buy-back cost (both at
                                           # the session's closes); otherwise roll_fallback
    roll_fallback: str = 'hold'            # a roll that can't happen (credit rule, no qualifying contract, volume cap):
                                           # hold (keep the position, normal exits apply, retried next close) | close
    max_rolls: int | None = None           # rolls per original position (null = no cap); at the cap the trigger is
                                           # ignored and the position runs to its normal exits
    roll_qty: str = 'same'                 # the new position's contracts: same (the closed position's qty) | resize
                                           # (the normal sizing rule on today's equity, incl. bp_split)
    # VIX-stepped sizing, loss-streak sizing, same-strike rolls and the scenario-grid PM (JSON only; all off by
    # default; DEBUGGING.md §4r-§4u)
    vix_steps: list | None = None          # [[VIX upper, fraction], ..., [null, fraction]]: the entry close's VIX picks
                                           # the target total requirement as a fraction of equity (first row with VIX <
                                           # upper); entries fill up to it, never past max_bp_util; no forced cut when
                                           # VIX falls (entries just stop while the requirement is above the target)
    vix_tranche: float | None = None       # vix_steps: each entry adds at most this fraction of the target (at least
                                           # one contract while room is left); null = up to the whole target
    after_loss: dict | None = None         # {mode: martingale | anti, factor: 2, reset: win | step, cap_bp: null,
                                           # max_steps: null}: each entry's budget x factor^n (anti: / factor^n, never
                                           # below one contract) after n consecutive losing positions (or roll chains)
    roll: dict | None = None               # {at_dte: 21, when: unprofitable | always, target_dte: 45, dte_range: [30, 60],
                                           # same_strike: true, max_rolls: null}: at DTE <= at_dte buy the short leg back
                                           # and sell the same strike at the expiry nearest target_dte (Short put / call)
    pm_grid: dict | None = None            # margin_model pm: {moves: null (by underlying class) | [..], vol_shifts: [0],
                                           # min_per_contract: 37.5, house_move: null}: requirement = worst loss over
                                           # moves x IV shifts (Black-Scholes at each leg's IV + shift), per position
    # quote-based fills (JSON only; off by default; optlab/quotes.py, DEBUGGING.md §4v): SPX on
    # lake.optionsdx_spx_quotes (2010-2023): select on the mid, sell at the bid, buy at the ask, mark at the mid
    quotes: str | None = None              # null (option bars, today) | optionsdx (SPX end-of-day bid/ask)
    quote_series: str = 'both'             # quotes: both | pm (SPXW only) | am (AM-settled monthlies only)
    # collars and calendars (structures 'Collar', 'Calendar spread'; optlab/structures_ext.py). Inert otherwise.
    collar_put_mode: str = 'delta'         # collar long put: delta (|delta| closest to put_delta) | zero_cost (the OTM put
                                           # of the same expiry whose close is nearest the call's)
    collar_put_exercise: str = 'cash'      # collar put ITM at expiry (raw close < put strike): cash (settle at intrinsic,
                                           # keep the shares) | sell_shares (deliver 100 shares per covered unit at the
                                           # put strike; called_away then decides the buy-back)
    calendar_kind: str = 'put'             # calendar spread legs: put | call
    calendar_strike: str = 'atm'           # calendar strike: atm (nearest the close) | delta (put_delta / call_delta)
    far_dte: int = 60                      # calendar long leg: expiry nearest this DTE in [far_dte-20, far_dte+30], same
                                           # strike, at least 7 days after the near (short) expiry
    ratio_shorts: int = 2                  # Put / Call ratio spread: short options (wing rules: wing_mode / wing_delta /
                                           # wing_width) per long one (put_delta / call_delta); 2-5
    box_pricing: str = 'rate'              # Long / Short box spread: rate (default; every fill and mark modeled at
                                           # width x e^(-r_box T), r_box = the Treasury rate at the box's DTE + the
                                           # spread below) | closes (the legs' bar closes: asynchronous, noisy)
    box_rate_spread_bps: float = 0.0       # box_pricing 'rate': basis points over the Treasury rate (both sides)
    # [intraday] fill timing on 1-minute bars (optlab/intraday.py, DEBUGGING.md §4n); daily = today's close fills
    fill_resolution: str = 'daily'        # daily (every fill at the session close) | minute (scheduled entries at
                                           # entry_time, date-scheduled exits at exit_time, from lake.option_bars_1m;
                                           # no minute bar -> the close, counted in data_quality)
    entry_time: str = '10:00'             # ET; the first 1-minute bar at or after it (within minute_window)
    exit_time: str = '15:45'              # ET; scheduled exits (N sessions before expiry, DTE, max hold)
    minute_window: int = 30               # minutes after entry_time / exit_time to wait for a trade, else the close
    minute_price: str = 'close'           # close | vwap | mid_hl ((high + low) / 2) of that minute bar
    intraday_triggers: bool = False       # minute mode: take profit / stop loss / trailing stop checked on every
                                           # 1-minute bar, filled at the first bar that crosses (stops: the worse of
                                           # the bar open and the level; profit: the limit)

    def put_multi(self) -> bool:
        """Short puts on several holdings (put_underlyings set)."""
        return self.structure == 'Short put' and self.put_underlyings != 'none'

    def problems(self) -> list[str]:
        p, legs = stx.problems(self), structure_legs(self)
        u = self.cc_underlyings
        if not (u == 'all' or (isinstance(u, (list, tuple)) and len(u) > 0 and all(isinstance(x, str) for x in u))):
            p.append("cc_underlyings must be 'all' or a non-empty list of holdings.")
        u = self.put_underlyings
        if not (u in ('none', 'all') or (isinstance(u, (list, tuple)) and len(u) > 0
                                         and all(isinstance(x, str) for x in u))):
            p.append("put_underlyings must be 'none', 'all' or a non-empty list of holdings.")
        if self.max_volume_pct is not None and not 0 < self.max_volume_pct <= 1:
            p.append('max_volume_pct must be above 0 and at most 1 (0.10 = 10% of the bar volume).')
        if not self.impact_coef >= 0:
            p.append('impact_coef must be ≥ 0.')
        if self.early_assign_dte < 0 or not self.early_assign_itm >= 0:
            p.append('early_assign_dte and early_assign_itm must be ≥ 0.')
        p += risk_problems(self)
        for k, ok in (('put_assigned', PUT_ASSIGNED), ('bp_split', BP_SPLITS), ('early_assignment', EARLY_ASSIGNMENT),
                      ('bp_base', BP_BASES)):
            if getattr(self, k) not in ok:
                p.append(f"{k} must be one of: {', '.join(ok)}.")
        if self.structure != 'Short put' and (u != 'none' or self.put_assigned != 'cash'):
            p.append('put_underlyings and put_assigned apply to the Short put structure only.')
        if not self.put_buy_holdings and u == 'none':
            p.append("put_buy_holdings false needs put_underlyings ('all' or a list): the holdings name the put "
                     'universe.')
        if self.margin_model == 'cash' and self.structure not in COVERED \
                and any(k == 'C' and s < 0 and r == 'main' for k, s, r in legs) \
                and not any(k == 'C' and r in ('wing', 'far') for k, _, r in legs):
            p.append('A cash account cannot sell naked calls: use a margin model or a call spread.')
        if self.min_strike_vs_basis is not None and not -0.5 <= self.min_strike_vs_basis <= 1.0:
            p.append('min_strike_vs_basis must be between -0.5 and 1.0 (0 = strike at the cost basis).')
        for k, ok in (('basis_mode', BASIS_MODES), ('below_basis', BELOW_BASIS), ('called_away', CALLED_AWAY)):
            if getattr(self, k) not in ok:
                p.append(f"{k} must be one of: {', '.join(ok)}.")
        if self.dte_min > self.target_dte or self.target_dte > self.dte_max:
            p.append('Target DTE must lie within [min DTE, max DTE].')
        # exits that fire at (or before) entry for every expiry the DTE window allows: no position can be held
        if self.exit_sessions_before_expiry > 0 and self.exit_sessions_before_expiry >= self.dte_max * 5 / 7:
            p.append(f'exit_sessions_before_expiry {self.exit_sessions_before_expiry} is at least the ~'
                     f'{self.dte_max * 5 // 7} sessions in the longest allowed DTE ({self.dte_max} days): every position '
                     f'would close on entry. Lower it or raise dte_max/target_dte.')
        if self.exit_at_dte is not None and self.exit_at_dte >= self.dte_max:
            p.append(f'exit_at_dte {self.exit_at_dte} is at least dte_max {self.dte_max}: every position would close on '
                     f'entry. Lower it or raise dte_max/target_dte.')
        if pd.Timestamp(self.start) >= pd.Timestamp(self.end):
            p.append('Start must be before end.')
        for k in ('vix_min', 'vix_max'):
            if getattr(self, k) is not None and getattr(self, k) <= 0:
                p.append(f'{k} must be positive (VIX points).')
        if self.vix_min is not None and self.vix_max is not None and self.vix_min > self.vix_max:
            p.append('VIX min must be at most VIX max.')
        for k in ('vix_pct_max', 'iv_rank_min', 'iv_rank_max'):
            v = getattr(self, k)
            if v is not None and not 0 <= v <= 100:
                p.append(f'{k} must be between 0 and 100.')
        if self.iv_rank_min is not None and self.iv_rank_max is not None and self.iv_rank_min > self.iv_rank_max:
            p.append('IV rank min must be at most IV rank max.')
        if self.iv_rv_min is not None and not -1 <= self.iv_rv_min <= 1:
            p.append('iv_rv_min must be between -1 and 1 (IV minus realized vol, as a fraction).')
        if self.premium not in PREMIUM_MODES:
            p.append(f"premium must be one of: {', '.join(PREMIUM_MODES)}.")
        if self.rate_match not in RATE_MATCH:
            p.append(f"rate_match must be one of: {', '.join(RATE_MATCH)}.")
        for k, ok in (('split_handling', SPLIT_HANDLING), ('pricing_model', PRICING_MODELS)):
            if getattr(self, k) not in ok:
                p.append(f"{k} must be one of: {', '.join(ok)}.")
        bad = [e for e in self.avoid_events if e not in EVENT_KINDS]
        if bad:
            p.append(f"avoid_events: unknown event(s) {', '.join(map(str, bad))} (use {', '.join(EVENT_KINDS)}).")
        w = self.event_window
        if not (w == 'before_expiry' or (isinstance(w, int) and not isinstance(w, bool) and 1 <= w <= 252)):
            p.append("event_window must be 'before_expiry' or a number of sessions from 1 to 252.")
        p += roll_problems(self)
        p += ext_problems(self)            # vix_steps, after_loss, roll, pm_grid
        p += quotes.problems(self)         # quotes, quote_series
        if self.quotes is not None and self.structure in COVERED:
            p.append('quotes: a covered call needs shares (portfolio mode); quote runs are options runs on SPX.')
        p += intraday.problems(self)       # [intraday]
        return p

    def regime_active(self) -> bool:
        return any(x is not None for x in (self.vix_min, self.vix_max, self.vix_pct_max, self.iv_rank_min,
                                           self.iv_rank_max, self.iv_rv_min)) or self.require_contango or bool(self.avoid_events)


def roll_problems(c: Config) -> list[str]:
    """Config.problems() for the roll settings (none when roll_on is null and the rest are at valid values)."""
    p = []
    if c.roll_on is not None and c.roll_on not in ROLL_ON:
        p.append(f"roll_on must be null or one of: {', '.join(ROLL_ON)}.")
    for k, ok in (('roll_fallback', ROLL_FALLBACK), ('roll_qty', ROLL_QTY)):
        if getattr(c, k) not in ok:
            p.append(f"{k} must be one of: {', '.join(ok)}.")
    if c.roll_delta is not None and not 0 < c.roll_delta < 1:
        p.append('roll_delta must be above 0 and below 1 (0.35 = 35 delta).')
    if c.roll_dte < 0 or c.roll_out_dte < 0:
        p.append('roll_dte and roll_out_dte must be ≥ 0.')
    if c.max_rolls is not None and c.max_rolls < 1:
        p.append('max_rolls must be ≥ 1, or null for no cap.')
    if c.roll_on is None or c.roll_on not in ROLL_ON:
        return p
    legs = STRUCTURES.get(c.structure, [])
    shorts = [(k, r) for k, s, r in legs if s < 0]
    if not any(r == 'main' for _, r in shorts):     # long options and debit spreads (short wing only)
        p.append(f'roll_on applies to short-premium structures (short put/call, strangle, credit spreads, iron condor, '
                 f'covered call), not {c.structure}.')
        return p
    if c.roll_on in ('dte', 'both') and c.roll_dte >= c.target_dte + c.roll_out_dte:
        p.append(f'roll_dte ({c.roll_dte}) must be below the new position\'s target DTE (target_dte + roll_out_dte = '
                 f'{c.target_dte + c.roll_out_dte}), or every roll would trigger again the next session.')
    if c.roll_delta is not None and c.roll_on in ('tested', 'both'):
        tgt = max(c.put_delta if k == 'P' else c.call_delta for k, r in shorts if r == 'main')
        if c.roll_delta <= tgt:
            p.append(f'roll_delta ({c.roll_delta:g}) must be above the short legs\' target delta ({tgt:g}), or every '
                     'new position would trigger a roll at once.')
    return p


# ------------------------------------------------------- VIX steps, loss-streak sizing, same-strike rolls, PM grid

AFTER_LOSS_MODES = ['martingale', 'anti']
AFTER_LOSS_RESETS = ['win', 'step']
ROLL_WHEN = ['unprofitable', 'always']
ROLL_STRUCTURES = ('Short put', 'Short call')
AFTER_LOSS_DEFAULTS = {'mode': 'martingale', 'factor': 2.0, 'reset': 'win', 'cap_bp': None, 'max_steps': None}
SROLL_DEFAULTS = {'at_dte': 21, 'when': 'unprofitable', 'target_dte': 45, 'dte_range': [30, 60], 'same_strike': True,
                  'max_rolls': None}
PM_GRID_DEFAULTS = {'moves': None, 'vol_shifts': [0.0], 'min_per_contract': 37.5, 'house_move': None}
# FINRA Rule 4210(g)(2)(F) / Cboe Rule 10.4 valuation points: ten equidistant points over the up / down move of the
# portfolio type; (g)(7)(B): at least $0.375 x the multiplier per contract. ETF options are grouped with their index
# here (an interpretation: the rule text names index options only; set `moves` to override).
PM_HIGH_CAP = {'SPX', 'SPXW', 'XSP', 'NDX', 'NDXP', 'DJX', 'OEX', 'XEO', 'SPY', 'QQQ', 'DIA'}   # +6% / -8%
PM_BROAD = {'RUT', 'RUTW', 'MRUT', 'MID', 'IWM', 'MDY'}                                       # +/-10%
#                                                                                      everything else +/-15%


def _num_or_err(name, v, *, nullable=False, integer=False) -> float | int | None:
    if v is None and nullable:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ValueError(f'{name} must be a number' + (' or null' if nullable else ''))
    if integer:
        if v != int(v):
            raise ValueError(f'{name} must be a whole number')
        return int(v)
    return float(v)


def norm_vix_steps(v) -> list | None:
    """vix_steps as [[upper (float) | None, fraction (float)], ...] (types only; Config.problems() checks the rest)."""
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or not v:
        raise ValueError('vix_steps must be a non-empty list of [VIX upper | null, fraction] pairs')
    out = []
    for i, x in enumerate(v):
        if not isinstance(x, (list, tuple)) or len(x) != 2:
            raise ValueError(f'vix_steps[{i}] must be a [VIX upper | null, fraction] pair')
        out.append([_num_or_err(f'vix_steps[{i}] upper', x[0], nullable=True),
                    _num_or_err(f'vix_steps[{i}] fraction', x[1])])
    return out


def _norm_obj(name: str, v, defaults: dict, kinds: dict) -> dict | None:
    """A JSON object field with its defaults filled; unknown keys and wrong types raise ValueError."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError(f'{name} must be an object (keys: {", ".join(defaults)}) or null')
    bad = [k for k in v if k not in defaults]
    if bad:
        raise ValueError(f'{name}: unknown key(s) {", ".join(map(str, bad))} (allowed: {", ".join(defaults)})')
    out = {k: (list(x) if isinstance(x, list) else x) for k, x in defaults.items()}
    for k, x in v.items():
        kind = kinds[k]
        if kind == 'str':
            if not isinstance(x, str):
                raise ValueError(f'{name}.{k} must be a string')
            out[k] = x
        elif kind == 'bool':
            if not isinstance(x, bool):
                raise ValueError(f'{name}.{k} must be true or false')
            out[k] = x
        elif kind in ('float', 'float?', 'int', 'int?'):
            out[k] = _num_or_err(f'{name}.{k}', x, nullable=kind.endswith('?'), integer=kind.startswith('int'))
        elif kind in ('list', 'list?', 'pair'):
            if x is None and kind == 'list?':
                out[k] = None
                continue
            if not isinstance(x, (list, tuple)) or not x or (kind == 'pair' and len(x) != 2):
                raise ValueError(f'{name}.{k} must be a ' + ('[min, max] pair' if kind == 'pair' else
                                                             'non-empty list of numbers' + (' or null' if kind == 'list?'
                                                                                            else '')))
            out[k] = [_num_or_err(f'{name}.{k}[{i}]', y, integer=kind == 'pair') for i, y in enumerate(x)]
    return out


def norm_after_loss(v) -> dict | None:
    return _norm_obj('after_loss', v, AFTER_LOSS_DEFAULTS, {'mode': 'str', 'factor': 'float', 'reset': 'str',
                                                            'cap_bp': 'float?', 'max_steps': 'int?'})


def norm_roll(v) -> dict | None:
    return _norm_obj('roll', v, SROLL_DEFAULTS, {'at_dte': 'int', 'when': 'str', 'target_dte': 'int', 'dte_range': 'pair',
                                                 'same_strike': 'bool', 'max_rolls': 'int?'})


def norm_pm_grid(v) -> dict | None:
    return _norm_obj('pm_grid', v, PM_GRID_DEFAULTS, {'moves': 'list?', 'vol_shifts': 'list', 'min_per_contract': 'float',
                                                      'house_move': 'float?'})


EXT_NORMALIZERS = {'vix_steps': norm_vix_steps, 'after_loss': norm_after_loss, 'roll': norm_roll,
                   'pm_grid': norm_pm_grid}


def ext_problems(c: Config) -> list[str]:
    """Config.problems() for vix_steps / vix_tranche, after_loss, roll and pm_grid (none when all are null)."""
    p = []
    for k, f in EXT_NORMALIZERS.items():      # a Config built in Python (not through the API) gets the same checks
        try:
            f(getattr(c, k))
        except ValueError as e:
            p.append(str(e))
            return p
    covered = c.structure in COVERED
    if c.vix_steps is not None:
        st = norm_vix_steps(c.vix_steps)
        ups = [u for u, _ in st]
        if ups[-1] is not None or any(u is None for u in ups[:-1]):
            p.append('vix_steps: only the last row has a null upper bound (VIX at or above every other bound), '
                     'and it must have one.')
        elif any(b <= a for a, b in zip(ups[:-2], ups[1:-1])):
            p.append('vix_steps: the VIX upper bounds must increase.')
        if any(not 0 < f <= 1 for _, f in st):
            p.append('vix_steps: every fraction must be above 0 and at most 1 (0.25 = 25% of equity).')
    if c.vix_tranche is not None and (c.vix_steps is None or not 0 < c.vix_tranche <= 1):
        p.append('vix_tranche needs vix_steps and must be above 0 and at most 1 (a fraction of the VIX target).')
    if (c.vix_steps is not None or c.after_loss is not None) and (c.sizing != 'bp_pct' or covered):
        p.append('vix_steps and after_loss size bp_pct entries: set sizing "bp_pct" (not with a covered call).')
    a = norm_after_loss(c.after_loss)
    if a is not None:
        if a['mode'] not in AFTER_LOSS_MODES:
            p.append(f"after_loss.mode must be one of: {', '.join(AFTER_LOSS_MODES)}.")
        if a['reset'] not in AFTER_LOSS_RESETS:
            p.append(f"after_loss.reset must be one of: {', '.join(AFTER_LOSS_RESETS)}.")
        if not a['factor'] > 1:
            p.append('after_loss.factor must be above 1 (2 = double after each loss; anti divides by it).')
        if a['cap_bp'] is not None and not 0 < a['cap_bp'] <= 1:
            p.append('after_loss.cap_bp must be above 0 and at most 1 (a fraction of equity).')
        if a['max_steps'] is not None and a['max_steps'] < 1:
            p.append('after_loss.max_steps must be ≥ 1, or null for no cap.')
    r = norm_roll(c.roll)
    if r is not None:
        lo, hi = r['dte_range']
        if c.structure not in ROLL_STRUCTURES:
            p.append(f"roll applies to {' and '.join(ROLL_STRUCTURES)} (one short leg), not {c.structure}.")
        if c.roll_on is not None:
            p.append('roll and roll_on are two roll rules: set one of them.')
        if r['when'] not in ROLL_WHEN:
            p.append(f"roll.when must be one of: {', '.join(ROLL_WHEN)}.")
        if not 0 <= r['at_dte'] < lo <= r['target_dte'] <= hi:
            p.append(f"roll needs 0 ≤ at_dte < dte_range[0] ≤ target_dte ≤ dte_range[1] (got at_dte {r['at_dte']}, "
                     f"dte_range [{lo}, {hi}], target_dte {r['target_dte']}).")
        if r['max_rolls'] is not None and r['max_rolls'] < 1:
            p.append('roll.max_rolls must be ≥ 1, or null for no cap.')
        if c.max_volume_pct is not None:
            p.append('roll does not volume-cap its buy-back: unset max_volume_pct.')
    g = norm_pm_grid(c.pm_grid)
    if g is not None:
        if c.margin_model != 'pm':
            p.append('pm_grid needs margin_model "pm" (it replaces the ±pm_move sweep).')
        mv = (g['moves'] or []) + [g['house_move']] * (g['house_move'] is not None)
        if any(not -1 < x < 1 for x in mv) or any(not -1 < x < 2 for x in g['vol_shifts']):
            p.append('pm_grid: moves and house_move must lie in (-1, 1) (-0.08 = an 8% fall); vol_shifts in (-1, 2) '
                     '(vol points as a fraction: 0.05 = +5 points).')
        if g['min_per_contract'] < 0:
            p.append('pm_grid.min_per_contract must be ≥ 0 ($ per contract).')
    return p


def vix_target(steps: list, vix: float) -> float:
    """The vix_steps fraction for a VIX close: the first row whose upper bound is above it (null = no bound)."""
    for up, f in steps:
        if up is None or vix < up:
            return float(f)
    return float(steps[-1][1])


def pm_grid_points(cfg: Config, sym: str | None) -> tuple[np.ndarray, np.ndarray, str]:
    """(underlying moves, IV shifts, the rule used) of the PM grid for underlying sym. Default moves: FINRA 4210(g)
    ten equidistant points over -8%..+6% (high-cap broad index), -10%..+10% (other broad index), else -15%..+15%;
    plus the house move when set."""
    g = norm_pm_grid(cfg.pm_grid) or dict(PM_GRID_DEFAULTS)
    if g['moves'] is not None:
        mv, rule = list(g['moves']), 'configured'
    else:
        s = (sym or cfg.ticker or '').upper()
        dn, up, rule = (0.08, 0.06, 'high-cap broad index -8%/+6%') if s in PM_HIGH_CAP else \
            (0.10, 0.10, 'broad index ±10%') if s in PM_BROAD else (0.15, 0.15, 'equity ±15%')
        mv = [-dn * k / 5 for k in range(1, 6)] + [up * k / 5 for k in range(1, 6)]
    if g['house_move'] is not None:
        mv.append(float(g['house_move']))
        rule += f", house {g['house_move']:+.0%}"
    return np.asarray(mv, float), np.asarray(g['vol_shifts'], float), rule


def grid_requirement(legs, S: float, T: float, r: float, q: float, cfg: Config, sym: str | None = None) -> float:
    """pm_grid requirement per unit: the worst loss (dollars) of the position over every underlying move x IV shift,
    repriced with Black-Scholes at each leg's IV + shift (floored at 1 vol point), against its value at today's
    close; at least min_per_contract per contract. A long-only position is paid in full (premium + its worst loss,
    as margin_model 'pm')."""
    mv, vs, _ = pm_grid_points(cfg, sym)
    now = _model_cost(legs, [S], T, r, q)[0]
    loss = max(float((_model_cost(legs, S * (1 + mv), T, r, q, dv=v) - now).max()) for v in vs) * 100.0
    if not any(l.side < 0 for l in legs):
        return max(loss, 0.0) + sum(100 * l.mark for l in legs if l.side > 0)
    g = norm_pm_grid(cfg.pm_grid)
    return max(loss, g['min_per_contract'] * stx.n_contracts(legs), 0.0)


@dataclass
class Leg:
    contract: str
    kind: str
    side: int
    role: str
    strike: float
    entry_px: float
    mark: float
    iv: float
    bar: tuple | None = None
    stale: int = 0
    # after a split roll (split_handling='roll') into an adjusted root whose contract is not 100 shares: the payoff
    # is mult x intrinsic(strike, S), mult = deliverable / 100, strike = the per-share equivalent
    # (contract_multiplier x new_strike / deliverable), and the bars are read pre-scaled by contract_multiplier / 100
    # (so mark x 100 = dollars per contract). 1 otherwise.
    mult: float = 1.0
    xdays: int = 0         # days from the position's expiration to this leg's (calendar far leg; 0 otherwise)
    model: dict | None = None   # box_pricing 'rate': the inputs of the leg's last modeled price (S, T, r_box, q, iv)


@dataclass
class Position:
    pid: int
    entry_date: pd.Timestamp
    expiration: pd.Timestamp
    exit_idx: int
    legs: list[Leg]
    qty: int
    credit: float          # net premium per share at entry: > 0 credit, < 0 debit
    entry_fees: float
    entry_S: float
    entry_margin: float
    delta: float
    iv: float
    dte: int
    pool_qty: int = 0      # contracts funded by the money-market pool (premium='pool')
    sym: str = ''          # the underlying (covered calls on several holdings: each position has its own)
    reentry: bool = False  # covered call opened the session its shares were bought back (cc_reenter_after_rebuy)
    exit_pending: str = ''  # max_volume_pct: the exit reason whose fill the volume cap cut short (retried each close)
    roll_chain: int = 0     # roll_on: the pid of the chain's original position (0 = this position's own pid)
    rolls: int = 0          # roll_on: rolls so far in this chain (0 = the original position)
    box_r: float = math.nan  # box_pricing 'rate': r_box at entry (Treasury at the entry DTE + the spread)
    box_rt: float = math.nan  # ... and the Treasury rate itself
    strike_changed: bool = False  # roll (same strike): this leg's strike was not listed, the nearest one was used


@dataclass
class Result:
    config: dict
    daily: pd.DataFrame
    trades: pd.DataFrame
    events: pd.DataFrame
    picks: pd.DataFrame
    stats: dict
    data_quality: dict = field(default_factory=dict)
    cc_holdings: list = field(default_factory=list)    # covered call: one row per underlying (see simulate())
    # audit journal (optlab/journal.py): one row per economic action, daily account snapshots, reconciliation
    journal: pd.DataFrame | None = None
    account: pd.DataFrame | None = None
    journal_summary: dict | None = None
    # vix_steps / after_loss / roll / pm_grid runs: realized, cash and economic option P&L per month (options_monthly)
    options_monthly: pd.DataFrame | None = None


# ------------------------------------------------------------------------------------------- selection

_jm = journal._money
OPT_TABLE_ = journal.OPT_TABLE


def structure_legs(cfg: Config) -> list:
    """(kind, side, role) per leg: STRUCTURES, with the calendar's kind from calendar_kind."""
    return stx.structure_legs(cfg, STRUCTURES)


def entry_dates(cfg: Config, sessions: pd.DataFrame) -> list[pd.Timestamp]:
    lo, hi = pd.Timestamp(cfg.start), pd.Timestamp(cfg.end)
    s = sessions[(sessions.trade_date >= lo) & (sessions.trade_date <= hi)]
    if cfg.entry_freq == 'monthly':
        d = sessions.loc[sessions.is_monthly_expiry, 'next_session']
        d = d[(d >= lo) & (d <= hi)]
    elif cfg.entry_freq == 'weekly':
        d = s.groupby(s.trade_date.dt.to_period('W')).trade_date.min()
    elif cfg.entry_freq == 'every_n':
        d = s.trade_date.iloc[::max(1, int(cfg.every_n))]
    else:
        d = s.trade_date
    return sorted(pd.to_datetime(d).unique())


PROJ_DIVS = 4      # projected dividends per option (more than a 1-year option on a quarterly payer ever needs)


def projected_dividends(hist: pd.DataFrame | None, d, exps) -> tuple[np.ndarray, np.ndarray]:
    """Discrete dividends the binomial pricer expects on session d for options expiring at `exps`: the last dividend
    paid on or before d (amount A, ex-date L) repeated every G days (the median gap of the last 4 ex-dates, needs 2+
    dividends and L within 400 days of d), at L + kG for k >= 1 with d < L + kG <= expiry. Uses only dividends known
    on d (no look-ahead). Returns (amounts, times in years from d), shape (len(exps), PROJ_DIVS), zero-padded."""
    n = len(exps)
    amt, tt = np.zeros((n, PROJ_DIVS)), np.zeros((n, PROJ_DIVS))
    if hist is None or not len(hist):
        return amt, tt
    d = pd.Timestamp(d)
    h = hist[hist.ex_date <= d]
    if len(h) < 2 or (d - h.ex_date.iloc[-1]).days > 400:
        return amt, tt
    L, A = h.ex_date.iloc[-1], float(h.amount.iloc[-1])
    G = float(np.median(np.diff(h.ex_date.iloc[-5:].to_numpy('datetime64[D]')).astype(float)))
    if not G >= 7:
        return amt, tt
    k0 = max(1, int(math.floor((d - L).days / G)) + 1)
    ex = np.array([(L - d).days + (k0 + i) * G for i in range(PROJ_DIVS)], float)     # days from d, all > 0
    ed = np.asarray([(pd.Timestamp(e) - d).days for e in exps], float)[:, None]
    live = (ex[None, :] > 0) & (ex[None, :] <= ed)
    return np.where(live, A, 0.0), np.where(live, ex[None, :] / 365.0, 0.0)


def _div_rows(trade_dates, exps, hist) -> tuple[np.ndarray, np.ndarray]:
    """projected_dividends() for every row (one projection per session)."""
    td = pd.DatetimeIndex(trade_dates)
    ex = pd.DatetimeIndex(exps)
    amt, tt = np.zeros((len(td), PROJ_DIVS)), np.zeros((len(td), PROJ_DIVS))
    for d in td.unique():
        m = np.flatnonzero(td == d)
        amt[m], tt[m] = projected_dividends(hist, d, ex[m])
    return amt, tt


def model_greeks(model: str, px, is_call, S, K, T, r, q, divs=None) -> tuple[np.ndarray, np.ndarray]:
    """(IV, delta) per row under pricing_model `model`. 'binomial' with `divs` (from _div_rows) prices on the
    discrete dividends and ignores q; without divs (an index) it keeps the continuous q."""
    from . import binomial
    if model != 'binomial':
        iv = bs.implied_vol(px, is_call, S, K, T, r, q)
        return iv, bs.delta(is_call, S, K, T, r, q, np.nan_to_num(iv, nan=0.2))
    q_ = np.zeros_like(np.asarray(q, float)) if divs is not None else q
    iv = binomial.implied_vol(px, is_call, S, K, T, r, q_, divs=divs)
    ok = np.flatnonzero(iv == iv)
    dl = np.full(len(iv), np.nan)
    if len(ok):
        A = [np.asarray(x, float)[ok] if np.ndim(x) else np.full(len(ok), float(x)) for x in (S, K, T, r, q_)]
        dv = None if divs is None else (divs[0][ok], divs[1][ok])
        dl[ok] = binomial.delta(np.asarray(is_call, bool)[ok], *A, iv[ok], divs=dv)
    return iv, dl


def model_price(model: str, is_call, S, K, T, r, q, sig, divs=None) -> float:
    """One option's model value (mark_missing='model'): bs, or the American tree."""
    if model != 'binomial':
        return float(bs.price(is_call, S, K, T, r, q, sig))
    from . import binomial
    return float(binomial.price(np.array([is_call]), S, K, T, r, 0.0 if divs is not None else q, sig, divs=divs)[0])


def add_greeks(ch: pd.DataFrame, u: pd.DataFrame, rate_match: str = 'expiry', pricing_model: str = 'bs',
               divs: pd.DataFrame | None = None) -> pd.DataFrame:
    """IV (bisection) and delta for every row. S, r (short rate), q are joined from `u` unless the chain already
    carries them (Store.entry_chains joins them in SQL). Rows without an underlying close or a solvable IV drop.
    pricing_model='binomial': American CRR IV and delta, on dividends projected from `divs` (dividend_history)."""
    if 'S' not in ch:
        ch = ch.join(u[['close', 'r', 'q']].rename(columns={'close': 'S'}), on='trade_date')
    ch = ch.dropna(subset=['S'])
    if 'r_curve' in ch:   # the chain query's rate at each contract's DTE (data.curve_rate_sql); short rate if none
        if rate_match == 'expiry':
            ch['r'] = ch.r_curve.fillna(ch.r)
        ch = ch.drop(columns='r_curve')
    ch['dte'] = (ch.expiration - ch.trade_date).dt.days
    T = np.maximum(ch.dte.to_numpy(float), 0.5) / 365.0
    is_call = (ch.kind == 'C').to_numpy()
    args = [ch[k].to_numpy(float) for k in ('S', 'strike')] + [T] + [ch[k].to_numpy(float) for k in ('r', 'q')]
    if pricing_model == 'binomial':
        dv = _div_rows(ch.trade_date, ch.expiration, divs) if divs is not None else None
        ch['iv'], ch['delta'] = model_greeks('binomial', ch.close.to_numpy(float), is_call, *args, divs=dv)
        return ch.dropna(subset=['iv'])
    ch['iv'] = bs.implied_vol(ch.close.to_numpy(float), is_call, *args)
    ch['delta'] = bs.delta(is_call, *args, np.nan_to_num(ch.iv.to_numpy(float), nan=0.2))
    return ch.dropna(subset=['iv'])


def _divs_of(store, cfg) -> pd.DataFrame | None:
    """The dividend history the binomial pricer projects from (None: bs, an index underlying, or a test store)."""
    if cfg.pricing_model != 'binomial' or getattr(store, 'index', None):
        return None
    from . import data
    try:
        return data.dividend_history(store.ticker)
    except Exception:  # noqa: BLE001 - a store without a lake ticker prices on the continuous q
        return None


CHAIN_ORDER = ['trade_date', 'expiration', 'kind', 'strike']


def entry_chain(cfg: Config, store, dates: list) -> pd.DataFrame:
    """The entry sessions' chain with greeks, reduced to the expiry select() trades on each session (rows of other
    expiries only where no expiry qualifies), memoized in the Store with its greeks, so a sweep over deltas, sizing
    or exits solves IV once. Key: the chain filters plus target_dte, monthly_only and rate_match.

    Store.entry_chains picks the expiry in SQL before IVs exist. If dropping the rows whose IV can't be solved
    strips a leg kind from a session's chosen expiry, the unreduced rule could pick another expiry there, so those
    sessions are re-read in full (Store.chains) and solved like before: the result always leads to the picks of
    the unreduced chain."""
    kinds = sorted({k for k, _, _ in structure_legs(cfg)})
    args = (cfg.dte_min, cfg.dte_max, kinds, cfg.min_volume)
    key = ('entry_chain', tuple(dates), *args[:2], tuple(kinds), cfg.min_volume, int(cfg.target_dte),
           bool(cfg.monthly_only), cfg.rate_match) + ((cfg.pricing_model,) if cfg.pricing_model != 'bs' else ())
    dv = _divs_of(store, cfg)

    def build():
        raw = store.entry_chains(dates, *args, cfg.target_dte, cfg.monthly_only)
        if not len(raw):
            return raw
        ch = add_greeks(raw, store.underlying, cfg.rate_match, cfg.pricing_model, dv)
        chosen = raw.loc[raw.pre, 'trade_date'].unique()
        whole = ch[ch.pre].groupby('trade_date').kind.nunique()
        redo = [d for d in chosen if whole.get(d, 0) < len(kinds)]
        if redo:
            full = store.chains(sorted(redo), *args)
            full = add_greeks(full, store.underlying, cfg.rate_match, cfg.pricing_model, dv) if len(full) else full
            ch = pd.concat([ch[~ch.trade_date.isin(redo)], full]).sort_values(CHAIN_ORDER, kind='stable')
        return ch.drop(columns='pre').reset_index(drop=True)
    return store.memo(key, build)


def _leg_mark(x) -> float:
    """A pick row's mark at entry: its mid in quote mode (the fill is the bid / ask), else the fill (bar close)."""
    m = getattr(x, 'mark', None)
    return float(m) if m is not None and m == m else float(x.px)


def _leg_iv(x) -> float:
    """A pick row's IV for the leg: the vendor's in quote mode when it has one (pm_grid, model marks), else the IV
    solved from the mark."""
    v = getattr(x, 'iv_vendor', None)
    return float(v) if v is not None and v == v and v > 0 else float(x.iv)


def _num(x) -> float:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return math.nan
    return x


def _row(df: pd.DataFrame, d) -> dict:
    """The row of a date-indexed frame on session d (the entry session's own close: no look-ahead), or {}."""
    if df is None or not len(df) or d not in df.index:
        return {}
    r = df.loc[d]
    return (r.iloc[-1] if isinstance(r, pd.DataFrame) else r).to_dict()


def next_events(store, d, kinds=EVENT_KINDS) -> dict:
    """For each event kind, the first release strictly after session d: {kind: (date, sessions_to, days_to)}.
    sessions_to counts sessions after d up to the event (1 = the next session; a release on a holiday counts as
    the session after it would have been)."""
    sess = store.sessions.trade_date.to_numpy('datetime64[ns]')
    d64 = np.datetime64(pd.Timestamp(d), 'ns')
    out = {}
    for k in kinds:
        ev = store.events.get(k, np.array([], 'datetime64[ns]'))
        i = int(np.searchsorted(ev, d64, side='right'))
        if i >= len(ev):
            out[k] = None
            continue
        e = ev[i]
        n = int(np.searchsorted(sess, e, side='left') - np.searchsorted(sess, d64, side='right')) + 1
        out[k] = (pd.Timestamp(e), n, int((pd.Timestamp(e) - pd.Timestamp(d)).days))
    return out


def realized_vol(u: pd.DataFrame, d, n: int = 20) -> float:
    """Annualized close-to-close realized vol of the underlying's close_tr over the n sessions ending on d (sample
    std of log returns x sqrt(252)); NaN with fewer than n returns or no row on d."""
    if u is None or d not in u.index:
        return math.nan
    c = u.close_tr.loc[:d].tail(n + 1).to_numpy(dtype=float)
    if len(c) < n + 1 or not (c > 0).all():
        return math.nan
    return float(np.std(np.diff(np.log(c)), ddof=1) * math.sqrt(252))


def regime_blocks(cfg: Config, store, d, exp=None) -> list[tuple[str, str]]:
    """Every market-regime guard rail that blocks an entry on session d, as (field, reason), using that session's
    data only. `exp` is the chosen expiration (needed by avoid_events with event_window 'before_expiry')."""
    out = []
    if not cfg.regime_active():
        return out
    rg = _row(store.regime, d) if (cfg.vix_min is not None or cfg.vix_max is not None or cfg.require_contango
                                    or cfg.vix_pct_max is not None) else {}
    vix = _num(rg.get('vix'))
    if cfg.vix_min is not None or cfg.vix_max is not None:
        if vix != vix:
            out.append(('vix', 'no VIX data'))
        elif cfg.vix_min is not None and vix < cfg.vix_min:
            out.append(('vix', f'VIX {vix:.1f} below min {cfg.vix_min:g}'))
        elif cfg.vix_max is not None and vix > cfg.vix_max:
            out.append(('vix', f'VIX {vix:.1f} above max {cfg.vix_max:g}'))
    if cfg.require_contango:
        v3 = _num(rg.get('vix3m'))
        if vix != vix or v3 != v3:
            out.append(('contango', 'no VIX3M data'))
        elif not vix < v3:
            out.append(('contango', f'VIX backwardation (VIX {vix:.1f} ≥ VIX3M {v3:.1f})'))
    if cfg.vix_pct_max is not None:
        p = _num(rg.get('vix_pct_252')) * 100
        if p != p:
            out.append(('vix_pct', 'no VIX percentile'))
        elif p > cfg.vix_pct_max:
            out.append(('vix_pct', f'VIX 1-year percentile {p:.0f} above max {cfg.vix_pct_max:g}'))
    if cfg.iv_rank_min is not None or cfg.iv_rank_max is not None:
        r = _num(_row(store.iv_rank, d).get('iv_rank_252')) * 100
        if r != r:
            out.append(('iv_rank', 'no IV rank'))
        elif cfg.iv_rank_min is not None and r < cfg.iv_rank_min:
            out.append(('iv_rank', f'IV rank {r:.0f} below min {cfg.iv_rank_min:g}'))
        elif cfg.iv_rank_max is not None and r > cfg.iv_rank_max:
            out.append(('iv_rank', f'IV rank {r:.0f} above max {cfg.iv_rank_max:g}'))
    if cfg.iv_rv_min is not None:
        iv, rv = _num(_row(store.iv_rank, d).get('iv30')), realized_vol(store.underlying, d)
        if iv != iv or rv != rv:
            out.append(('iv_rv', 'no IV30 or 20-session realized vol'))
        elif iv - rv < cfg.iv_rv_min:
            out.append(('iv_rv', f'IV30 {iv:.1%} minus RV20 {rv:.1%} below min {cfg.iv_rv_min:+.1%}'))
    if cfg.avoid_events:
        nxt = next_events(store, d, cfg.avoid_events)
        hits = []
        for k in cfg.avoid_events:
            e = nxt.get(k)
            if e is None:
                continue
            if cfg.event_window == 'before_expiry':
                if exp is not None and e[0] <= pd.Timestamp(exp):
                    hits.append(f'{k} {e[0].date()}')
            elif e[1] <= int(cfg.event_window):
                hits.append(f'{k} {e[0].date()} ({e[1]} session{"s" if e[1] != 1 else ""})')
        if hits:
            where = 'before expiry' if cfg.event_window == 'before_expiry' else \
                f'within {cfg.event_window} session{"s" if cfg.event_window != 1 else ""}'
            out.append(('events', f'event {where}: ' + ', '.join(hits)))
    return out


def regime_snapshot(cfg: Config, store, d, exp=None) -> dict:
    """Session d's regime for the preview chips, plus every regime guard rail that would block an entry there."""
    rg = _row(store.regime, d)
    iv = _row(store.iv_rank, d)
    nxt = next_events(store, d)
    vix, v3 = _num(rg.get('vix')), _num(rg.get('vix3m'))
    approx = False
    if exp is None and cfg.avoid_events and cfg.event_window == 'before_expiry':
        exp, approx = pd.Timestamp(d) + pd.Timedelta(days=int(cfg.target_dte)), True
    return {
        'date': d, 'vix': vix, 'vix3m': v3, 'vix_term': _num(rg.get('vix_term')),
        'contango': (bool(vix < v3) if vix == vix and v3 == v3 else None),
        'vix_pct': _num(rg.get('vix_pct_252')) * 100, 'vvix': _num(rg.get('vvix')),
        'spx_drawdown': _num(rg.get('spx_drawdown')), 'spx_rv20': _num(rg.get('spx_rv20')),
        'iv_rank': _num(iv.get('iv_rank_252')) * 100, 'iv_pct': _num(iv.get('iv_pct_252')) * 100,
        'iv30': _num(iv.get('iv30')),
        'events': {k: (None if v is None else {'date': v[0], 'sessions': v[1], 'days': v[2]}) for k, v in nxt.items()},
        'expiration_used': exp, 'expiration_approx': approx,
        'blocks': [{'field': f, 'reason': r} for f, r in regime_blocks(cfg, store, d, exp)],
    }


def select(cfg: Config, store, dates=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Pick contracts for every scheduled entry (or the given dates). Returns (picks: one row per leg,
    skipped: entry, reason)."""
    store = quotes.wrap(store, cfg)       # quotes 'optionsdx': the chain comes from the SPX quotes
    qmode = cfg.quotes is not None
    legs = structure_legs(cfg)
    kinds = sorted({k for k, _, _ in legs})
    dates = entry_dates(cfg, store.sessions) if dates is None else list(dates)
    u = store.underlying
    ch = entry_chain(cfg, store, dates)
    monthly = set(store.sessions.loc[store.sessions.is_monthly_expiry, 'trade_date'])
    sma = u.close_tr.rolling(cfg.trend_sma).mean() if cfg.trend_sma else None
    groups = dict(tuple(ch.groupby('trade_date'))) if len(ch) else {}
    # the expiry per session, vectorized: every leg kind present (and a monthly expiry when monthly_only), closest
    # to target_dte, the earlier one on a tie (the same rule entry_chains applies in SQL)
    best = {}
    if len(ch):
        e = ch.groupby(['trade_date', 'expiration']).kind.nunique()
        e = e[e == len(kinds)].reset_index()[['trade_date', 'expiration']]
        if cfg.monthly_only:
            e = e[e.expiration.isin(monthly)]
        e = e.assign(k=((e.expiration - e.trade_date).dt.days - cfg.target_dte).abs())
        best = e.sort_values(['trade_date', 'k', 'expiration'], kind='stable').drop_duplicates('trade_date') \
            .set_index('trade_date').expiration.to_dict()
    regime = cfg.regime_active()
    picks, skipped = [], []
    xctx = stx.prepare(cfg, store, dates, entry_chain, STRUCTURES) if stx.hooks_select(cfg) else None

    def skip(d, why):
        skipped.append({'date': d, 'reason': why})

    for d in dates:
        c = groups.get(d)
        if c is None:
            skip(d, 'no option bars passing the volume/DTE filters' if not qmode else
                 'no quotes passing the volume/DTE filters' + ('' if d in store.quote_dates() else
                                                               ' (no quotes that session: source gap)'))
            continue
        if sma is not None and not (u.close_tr.get(d, np.nan) > sma.get(d, np.nan)):
            skip(d, f'trend filter: close below {cfg.trend_sma}-session SMA')
            continue
        if regime:
            blocks = regime_blocks(cfg, store, d)            # all but 'before_expiry' events (needs the expiry)
            if blocks:
                skip(d, blocks[0][1])
                continue
        exp = best.get(d)
        if exp is None:
            skip(d, 'no expiry in the DTE window with every leg kind' + (' (monthly only)' if cfg.monthly_only else ''))
            continue
        if cfg.avoid_earnings and len(store.earnings) and \
                ((store.earnings > np.datetime64(d)) & (store.earnings <= np.datetime64(exp))).any():
            skip(d, 'earnings before expiration')
            continue
        if regime and cfg.avoid_events and cfg.event_window == 'before_expiry':
            ev = [r for f, r in regime_blocks(cfg, store, d, exp) if f == 'events']
            if ev:
                skip(d, ev[0])
                continue
        cc = c[c.expiration == exp]
        rows, mains, bad = [], {}, None
        for i, (kind, side, role) in enumerate(legs):
            pool = cc[cc.kind == kind]
            if xctx is not None and stx.owns(cfg, kind, role):     # collar zero-cost put, calendar legs
                r, bad = stx.pick_leg(cfg, xctx, d, exp, kind, role, pool, rows)
                if bad:
                    break
                if role == 'main':
                    mains[kind] = r
                rows.append(stx.leg_row(d, i, kind, side, role, r))
                if qmode:           # quotes: fill at the bid (sell) / ask (buy); no bid -> no sell
                    bad = quotes.fill_row(rows[-1], r)
                    if bad:
                        break
                continue
            if role == 'main':
                target = cfg.put_delta if kind == 'P' else cfg.call_delta
                miss = (pool.delta.abs() - target).abs()
                j = miss.idxmin()
                if miss[j] > cfg.max_delta_miss:
                    bad = f'closest {kind} |delta| {abs(pool.delta[j]):.2f} misses target {target:.2f}'
                    break
                mains[kind] = pool.loc[j]
            else:
                km = mains[kind].strike
                pool = pool[pool.strike < km] if kind == 'P' else pool[pool.strike > km]
                if pool.empty:
                    bad = f'no {kind} wing strike beyond {km:g}'
                    break
                if cfg.wing_mode == 'width':
                    want = km - cfg.wing_width if kind == 'P' else km + cfg.wing_width
                    j = (pool.strike - want).abs().idxmin()
                else:
                    j = (pool.delta.abs() - cfg.wing_delta).abs().idxmin()
            r = cc.loc[j]
            rows.append({'entry_date': d, 'leg': i, 'kind': kind, 'side': side, 'role': role, 'contract': r.contract,
                         'expiration': exp, 'strike': r.strike, 'px': r.close, 'volume': r.volume, 'iv': r.iv,
                         'delta': r.delta, 'S': r.S, 'r': r.r, 'q': r.q, 'dte': int(r.dte)})
            if qmode:               # quotes: fill at the bid (sell) / ask (buy); no bid -> no sell
                bad = quotes.fill_row(rows[-1], r)
                if bad:
                    break
        if bad:
            skip(d, bad)
            continue
        net = sum(-x['side'] * x['px'] for x in rows)
        if qmode and net <= 0 < sum(-x['side'] * x['mark'] for x in rows):
            skip(d, f"no credit at the quotes: net {net:.2f} at bid/ask (mid credit "
                    f"{sum(-x['side'] * x['mark'] for x in rows):.2f})")
            continue
        main_iv = float(np.mean([x['iv'] for x in rows if x['role'] == 'main']))
        if cfg.iv_min is not None and main_iv < cfg.iv_min:
            skip(d, f'IV {main_iv:.1%} below min {cfg.iv_min:.1%}')
            continue
        if cfg.iv_max is not None and main_iv > cfg.iv_max:
            skip(d, f'IV {main_iv:.1%} above max {cfg.iv_max:.1%}')
            continue
        if net > 0 and net < cfg.min_credit:
            skip(d, f'credit {net:.2f} below min {cfg.min_credit:.2f}')
            continue
        picks += rows
    return pd.DataFrame(picks), pd.DataFrame(skipped, columns=['date', 'reason'])


def strike_ladder(cfg: Config, store, dates: list, picks: pd.DataFrame) -> dict:
    """For a covered call with the cost-basis guard: per entry session, every call of the picked expiry struck above
    the pick (same volume filter, with IV and delta), lowest strike first. Read from the memoized entry chain (the
    same `dates` as select(), so no new query). simulate() takes the lowest strike >= the basis floor from it."""
    if cfg.structure not in COVERED or cfg.min_strike_vs_basis is None or cfg.below_basis != 'next_strike' \
            or picks.empty:
        return {}
    ch = entry_chain(cfg, store, dates)
    p = picks[['entry_date', 'expiration', 'strike']].rename(columns={'entry_date': 'trade_date', 'strike': 'k0'})
    p = p[picks.kind == 'C']                       # a collar's put is not on the ladder
    m = ch[ch.kind == 'C'].merge(p, on=['trade_date', 'expiration'])
    m = m[m.strike > m.k0].sort_values(['trade_date', 'strike'], kind='stable')
    return {d: g.reset_index(drop=True) for d, g in m.groupby('trade_date')}


# ------------------------------------------------------------------------------------------- margin

def cost_bounds(legs) -> tuple[float, float]:
    """No-arbitrage range of a position's cost-to-close per share: a vertical can't be worth more than its width."""
    cal = stx.calendar_bounds(legs)     # calendar: same strike, two expiries
    if cal is not None:
        return cal
    bx = stx.box_bounds(legs)           # box spread: worth between 0 and its width
    if bx is not None:
        return bx
    lo = hi = 0.0
    side_hi = {}
    for k in ('P', 'C'):
        s = next((l for l in legs if l.kind == k and l.side < 0), None)
        g = next((l for l in legs if l.kind == k and l.side > 0), None)
        if s and g:
            w = abs(s.strike - g.strike)
            covered = (k == 'P' and g.strike >= s.strike) or (k == 'C' and g.strike <= s.strike)
            lo, side_hi[k] = (lo - w, 0.0) if covered else (lo, w)
            if abs(s.side) > abs(g.side):       # ratio spread: the extra shorts are naked
                side_hi[k] = math.inf
        elif s:
            side_hi[k] = math.inf
        elif g:
            lo = -math.inf
    if side_hi:  # both short sides can't finish in the money together
        hi = max(side_hi.values()) if len(side_hi) == 2 and all(v > 0 for v in side_hi.values()) \
            else sum(side_hi.values())
    return lo, hi


def pos_cost(legs, prices=None) -> tuple[float, bool]:
    """Cost to close one unit at `prices` (default: marks), clamped to cost_bounds; (cost, was_clamped)."""
    prices = [l.mark for l in legs] if prices is None else prices
    raw = sum(-l.side * p for l, p in zip(legs, prices))
    lo, hi = cost_bounds(legs)
    c = min(max(raw, lo), hi)
    return c, abs(c - raw) > 1e-9


def _intrinsic(kind, K, S):
    return max(K - S, 0.0) if kind == 'P' else max(S - K, 0.0)


def _model_cost(legs, S_grid, T, r, q, dv: float = 0.0):
    """Black-Scholes cost-to-close per unit for each underlying price in S_grid (IV held at each leg's last IV, or
    shifted by dv vol points, floored at 0.01)."""
    S_grid = np.asarray(S_grid, float)[:, None]
    is_call = np.array([l.kind == 'C' for l in legs])
    K = np.array([l.strike for l in legs])
    iv = np.array([l.iv if l.iv == l.iv else 0.3 for l in legs])
    if dv:
        iv = np.maximum(iv + dv, 0.01)
    side = np.array([l.side for l in legs], float)
    T = stx.model_T(legs, T)    # a calendar's far leg: T + its extra days
    return (bs.price(is_call, S_grid, K, T, r, q, iv) * -side).sum(axis=1)


def _stress(legs, S, T, r, q, move, n=13):
    """Worst increase in cost-to-close per unit (dollars) over underlying moves in [-move, +move], IV held."""
    v = _model_cost(legs, S * (1 + np.linspace(-move, move, n)), T, r, q)
    return max(float((v - _model_cost(legs, [S], T, r, q)[0]).max()), 0.0) * 100.0


def max_loss_at_expiry(legs, credit, S) -> float | None:
    """Defined-risk max loss per unit (dollars) or None when a short leg is uncovered (a call ratio spread's extra
    short calls too: unlimited above the upper breakeven)."""
    for k in ('P', 'C'):
        shorts = [l for l in legs if l.kind == k and l.side < 0]
        longs = [l for l in legs if l.kind == k and l.side > 0]
        if shorts and not longs:
            return None
        if k == 'C' and longs and -sum(l.side for l in shorts) > sum(l.side for l in longs):
            return None
    strikes = sorted({l.strike for l in legs})
    grid = [0.0] + strikes + [strikes[-1] * 3]
    pnl = [credit - sum(-l.side * _intrinsic(l.kind, l.strike, s) for l in legs) for s in grid]
    return max(0.0, -min(pnl)) * 100.0


def margin_unit(legs: list[Leg], S: float, T: float, r: float, q: float, cfg: Config, sym: str | None = None) -> float:
    """Requirement per unit (|side| contracts of each leg), dollars, from current marks. A ratio spread's extra shorts
    (|short side| > |long side|) add the naked requirement each (stx.ratio_naked()). A box spread has its own rule
    under every margin model (stx.box_margin(): both sides finish in the money, so the one-side rule below is wrong)."""
    bx = stx.box_margin(legs)
    if bx is not None:
        return bx
    if cfg.margin_model == 'pm' and cfg.pm_grid is not None:
        return grid_requirement(legs, S, T, r, q, cfg, sym)
    if cfg.margin_model == 'pm':
        return max(_stress(legs, S, T, r, q, cfg.pm_move), 0.0) + sum(100 * l.mark for l in legs if l.side > 0
                                                                       and not any(o.side < 0 for o in legs))
    side_req, defined, naked_prem = {}, {}, {}
    for k in ('P', 'C'):
        s = next((l for l in legs if l.kind == k and l.side < 0), None)
        lg = next((l for l in legs if l.kind == k and l.side > 0), None)
        if s is None and lg is None:
            continue
        if s is None:                                       # long option: paid in full
            side_req[k], defined[k] = 100 * lg.mark, True
        elif lg is not None and ((k == 'P' and lg.strike >= s.strike) or (k == 'C' and lg.strike <= s.strike)):
            side_req[k], defined[k] = 100 * max(lg.mark - s.mark, 0.0), True    # debit spread: paid in full
        elif lg is not None:                                # credit spread: max loss from here
            side_req[k] = 100 * max(abs(s.strike - lg.strike) - (s.mark - lg.mark), 0.0)
            defined[k] = True
        else:                                               # naked short
            otm = max(S - s.strike, 0.0) if k == 'P' else max(s.strike - S, 0.0)
            if cfg.margin_model == 'cash':
                side_req[k] = 100 * s.strike if k == 'P' else math.inf
            else:
                side_req[k] = 100 * (s.mark + max(0.20 * S - otm, 0.10 * (s.strike if k == 'P' else S)))
            defined[k], naked_prem[k] = False, 100 * s.mark
        if s is not None and lg is not None and abs(s.side) > abs(lg.side):   # ratio spread: + the extra shorts, naked
            side_req[k] += stx.ratio_naked(s, lg, S, cfg.margin_model == 'cash')
            defined[k] = False
    if len(side_req) == 2 and any(l.side < 0 for l in legs if l.kind == 'P') \
            and any(l.side < 0 for l in legs if l.kind == 'C'):
        big = max(side_req, key=side_req.get)                # only one side can finish in the money
        other = 'C' if big == 'P' else 'P'
        return side_req[big] + naked_prem.get(other, 0.0)
    return sum(side_req.values())


# ------------------------------------------------------------------------------------------- rolling

def roll_trigger(cfg: Config, pos: Position, d, S: float, T: float, r: float, q: float) -> str | None:
    """Why pos should roll at session d's close (None = no trigger). tested: the underlying's close is through a
    short strike (put: below, call: above), or a short leg's |delta| (Black-Scholes at today's IV of that leg, i.e.
    from its close) exceeds roll_delta; dte: calendar days to expiry <= roll_dte. Never on or after expiry day."""
    if cfg.roll_on is None or d >= pos.expiration or S != S:
        return None
    if cfg.roll_on in ('tested', 'both'):
        for l in pos.legs:
            if l.side > 0:
                continue
            if (l.kind == 'P' and S < l.strike) or (l.kind == 'C' and S > l.strike):
                return f'tested: close {S:.2f} through the {l.kind}{l.strike:g} strike'
            if cfg.roll_delta is not None and l.iv == l.iv:
                dl = abs(float(bs.delta(l.kind == 'C', S, l.strike, T, r, q, l.iv)))
                if dl > cfg.roll_delta:
                    return f'tested: {l.kind}{l.strike:g} |delta| {dl:.2f} > {cfg.roll_delta:g}'
    if cfg.roll_on in ('dte', 'both') and (pos.expiration - d).days <= cfg.roll_dte:
        return f'DTE {(pos.expiration - d).days} <= {cfg.roll_dte}'
    return None


def roll_stats(rolls: dict, trades: pd.DataFrame) -> dict:
    """Stats of a run with roll_on: rolls opened, those at a net credit (new premium >= buy-back, at closes), roll
    attempts skipped, the mean net roll credit per share, and chain_pnl = the net P&L of the closed trades of every
    chain that rolled at least once (roll_chains of them)."""
    rolled = trades[trades.roll_n > 0].roll_chain.unique() if len(trades) else []
    ch = trades[trades.roll_chain.isin(rolled)] if len(trades) else trades
    return {'rolls': rolls['n'], 'rolls_for_credit': int(rolls['credit']), 'rolls_skipped': rolls['skipped'],
            'avg_roll_credit': float(np.mean(rolls['net'])) if rolls['net'] else np.nan,
            'roll_chains': int(len(rolled)), 'chain_pnl': float(ch.pnl.sum()) if len(ch) else 0.0}


def roll_config(cfg: Config, sym: str) -> Config:
    """The selection settings of a roll's new position on underlying sym: the strategy's own, with target/min/max DTE
    pushed out by roll_out_dte."""
    out = int(cfg.roll_out_dte)
    return replace(cfg, ticker=sym, target_dte=cfg.target_dte + out, dte_min=cfg.dte_min + out,
                   dte_max=cfg.dte_max + out)


# ------------------------------------------------------------------------------------------- simulation

_NO_UNDERLYING = pd.DataFrame({c: pd.Series(dtype=float) for c in ('open', 'high', 'low', 'close', 'close_tr', 'r', 'q')},
                              index=pd.DatetimeIndex([], name='trade_date'))


def _parallel(fn, items) -> list:
    """fn over items in threads (each lake query takes its own cursor); in order. One item runs inline."""
    items = list(items)
    if len(items) <= 1:
        return [fn(x) for x in items]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(min(8, len(items))) as ex:
        return list(ex.map(fn, items))


def _why_none(rs: list[str]) -> str:
    """The most common of a holding's skip reasons (numbers folded), as one of its own texts."""
    if not rs:
        return 'no scheduled entry'
    s = pd.Series(rs)
    k = s.str.replace(r'[-\d.,$]+', '#', regex=True)
    top = k.value_counts().index[0]
    return s[k == top].iloc[-1]


def _vol_paths(store, contracts, lo, hi) -> dict:
    """{(contract, session): bar volume} for the given contracts (max_volume_pct / impact_coef), the same bars as
    Store.paths(): a session with two bars (index roots) keeps the regular session's, the last by bar_date."""
    from . import data
    if not contracts:
        return {}
    if hasattr(store, 'vol_paths'):     # quotes: the vendor's session volume (optlab/quotes.py)
        return store.vol_paths(list(contracts), lo, hi)
    cs = tuple(sorted(set(contracts)))
    lo, hi = pd.Timestamp(lo).date(), pd.Timestamp(hi).date()

    def load():
        df = data.q(f"""
            SELECT contract, session_date AS d, coalesce(volume, 0) AS volume FROM lake.option_bars_clean
            WHERE {store.cf} AND contract IN ({','.join(f"'{c}'" for c in cs)}) AND {data._bar_dates_sql(lo, hi)}
              AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND close > 0
            ORDER BY contract, session_date, bar_date""")
        return {(c, x): float(v) for c, x, v in zip(df.contract, pd.to_datetime(df.d), df.volume)}
    return store.memo(('vol_paths', cs, lo, hi), load)


# ------------------------------------------------------------------------------- margin policy and risk controls

def risk_problems(c: Config) -> list[str]:
    """Config.problems() for the margin-call policy and risk-control fields."""
    p = []
    if c.maint_rate is not None and not 0 < c.maint_rate <= 1:
        p.append('maint_rate must be above 0 and at most 1 (0.30 = 30% of long stock value).')
    if not 0 <= c.margin_buffer < 1:
        p.append('margin_buffer must be ≥ 0 and below 1 (0.10 = call at requirement > 110% of equity).')
    if c.liquidate_to is not None and not 0 < c.liquidate_to <= 1:
        p.append('liquidate_to must be above 0 and at most 1 (target requirement / equity after a call).')
    if c.margin_warn_pct is not None and not 0 < c.margin_warn_pct < 1:
        p.append('margin_warn_pct must be between 0 and 1 (LEAN warns at 0.05).')
    if c.portfolio_dd_stop is not None and not 0 < c.portfolio_dd_stop < 1:
        p.append('portfolio_dd_stop must be between 0 and 1 (0.25 = a 25% drawdown from the peak).')
    if not (c.dd_resume > 0 and (c.dd_resume < 1 or c.dd_resume == int(c.dd_resume))):
        p.append('dd_resume must be a drawdown fraction below 1 (resume when back under it) or a whole number of '
                 'sessions ≥ 1.')
    if c.max_name_exposure is not None and not c.max_name_exposure > 0:
        p.append('max_name_exposure must be above 0 (0.35 = 35% of equity per underlying).')
    if c.max_sector_exposure is not None and not c.max_sector_exposure > 0:
        p.append('max_sector_exposure must be above 0 (0.40 = 40% of equity per sector).')
    if c.trailing_stop_pct is not None and not c.trailing_stop_pct > 0:
        p.append('trailing_stop_pct must be above 0 (0.5 = 50% of the entry premium).')
    for k, ok in (('liquidation_order', LIQUIDATION_ORDERS), ('dd_stop_scope', DD_STOP_SCOPES)):
        if getattr(c, k) not in ok:
            p.append(f"{k} must be one of: {', '.join(ok)}.")
    return p


def margin_policy_on(c: Config) -> bool:
    """A margin-call setting other than today's rule (maint_rate alone only changes the sleeve's rate)."""
    return c.margin_buffer != 0 or c.liquidation_order != 'largest_req' or c.liquidate_to is not None


def simulate(cfg: Config, store, picks: pd.DataFrame, skipped: pd.DataFrame, sleeve=None, ladder=None,
             stores: dict | None = None) -> Result:
    """The daily loop. `sleeve` (optlab.portfolio.Sleeve, optional) adds an equity sleeve to the same account: it
    supplies the days, marks/trades the stock and accrues interest, and its value and requirement join equity, the
    margin-call check and option sizing. Without a sleeve this is the options-only backtest, unchanged. `store` may
    be None with a sleeve (no overlay).

    `stores` ({symbol: Store}, covered calls or put_underlyings) runs one book over several underlyings in the one
    account: picks
    carry a `symbol` column, every position keeps its own underlying (spot, q and short rate for marks, margin,
    expiry and breach), and entries run per underlying in `stores` order. Without it the only underlying is
    cfg.ticker (`store`), which is the single-ticker run exactly.

    Covered call (structure in COVERED; needs a sleeve holding every underlying):
      - size, per underlying: one call per 100 shares held (real shares = sleeve value / raw close, so DRIP shares
        count) that no open call on it already covers; 'fixed' sizing and max_contracts cap each entry. Nothing to
        cover -> that underlying's entry is skipped (below one contract, or every lot already covered).
      - margin: a covered contract adds no requirement (the shares are the collateral, already in the stock
        requirement). Contracts left uncovered later (a rebalance or margin call sold shares) carry naked-call
        margin (cash account: infinite -> a margin call closes them); a 'calls uncovered' event names the holding.
      - expiry: raw close > strike -> the covered contracts are assigned: 100 shares each leave that holding at the
        strike (cash += strike x shares; the option's exit cost is 0, so its P&L is the credit); uncovered ones
        settle at intrinsic. Then cfg.called_away: 'rebuy' buys the same share count back at the next session's
        close, 'cash' leaves the proceeds to the rebalance schedule. A dividend whose ex-date follows is not received.
      - cost-basis guard (min_strike_vs_basis): floor = that holding's basis x (1 + x); a pick struck below it moves
        to the lowest strike >= floor of the same expiry (`ladder[symbol]`, from strike_ladder()) or is skipped
        (below_basis='skip').
      - early assignment before an ex-dividend date: off by default; ITM calls whose extrinsic value was below the
        dividend the session before an ex-date are counted ('early assignment risk' events). early_assignment='rule'
        assigns them (see below).

    Short put with put_assigned='hold' (needs a sleeve holding every underlying): a put still open on its expiration
    session whose underlying's raw close is below the strike is assigned: 100 x qty real shares are delivered into
    that holding at the strike (Sleeve.assign_put: cash -= strike x shares, cost basis += the same, no trading cost),
    the option closes at 0 (its P&L is the credit) and the shares are held (dividends, margin and margin-call sales
    as for any stock). bp_split ('equal' | 'weight') gives each underlying its share of bp_pct and lets later entries
    of a session see earlier ones' margin.

    Volume-aware fills (max_volume_pct, impact_coef; off by default): an entry is capped at
    floor(max_volume_pct x the thinnest leg's entry-day volume) ('volume capped' event); a TP/SL/time/breach exit fills
    at most that share of the session's volume (no bar = 0), the rest stays open with `exit_pending` and retries at
    each later close ('partial exit' / 'exit deferred'); expiry and margin-call liquidations are never capped. Every
    non-settlement fill pays impact_coef x price x sqrt(min(qty / volume, 1)) per leg and share against it (a
    square-root impact model), on top of slippage_pct.

    Early assignment (early_assignment='rule'): step 2b. A short single-leg option (short put, short call, covered
    call) still open at a close, within early_assign_dte sessions of expiration, with a bar that session, in the money
    by >= early_assign_itm x K at the raw close, is assigned when its extrinsic value (close - intrinsic) is below the
    dividend going ex on the next session (calls; needs a sleeve holding the underlying) or the carry K x r x calendar
    days to expiry / 365 (puts; r = the curve at its DTE). Then the expiry paths run at that close: covered -> called
    away; put_assigned='hold' -> Sleeve.assign_put; otherwise settled at intrinsic. Exit reason 'early assignment'."""
    covered = cfg.structure in COVERED
    put_hold = cfg.structure == 'Short put' and cfg.put_assigned == 'hold' and sleeve is not None
    store = quotes.wrap(store, cfg)         # quotes 'optionsdx' (optlab/quotes.py); the plain Store otherwise
    if stores is not None:
        stores = {k: quotes.wrap(v, cfg) for k, v in stores.items()}
    if stores is None:
        stores = {cfg.ticker: store} if store is not None else {}
    elif store is None and stores:
        store = next(iter(stores.values()))
    syms = list(stores) or [cfg.ticker]
    prim, multi = syms[0], len(syms) > 1
    cj = {}
    if covered:
        miss = [s for s in syms if sleeve is None or s not in sleeve.syms]
        if sleeve is None or miss:
            raise ValueError(f"A covered call needs portfolio mode with {', '.join(miss) or cfg.ticker} among the "
                             'holdings (weight > 0).')
        cj = {s: sleeve.syms.index(s) for s in syms}
    elif put_hold:
        miss = [s for s in syms if s not in sleeve.syms]
        if miss:
            raise ValueError(f"put_assigned 'hold' needs {', '.join(miss)} among the holdings (weight > 0): assigned "
                             'shares are delivered into them.')
        cj = {s: sleeve.syms.index(s) for s in syms}
    puts = {'assigned': 0, 'shares': 0.0, 'cash': 0.0}      # put_assigned 'hold'
    colx = {'puts_itm': 0, 'put_payoff': 0.0, 'exercised': 0, 'shares_sold': 0.0}     # collar long puts at expiry
    # bp_split: each underlying's share of bp_pct (None = today's rule: the full bp_pct for every entry)
    split = None
    if cfg.bp_split != 'none' and not covered:
        w = {h['symbol']: h['weight'] for h in sleeve.pc.holdings} if sleeve is not None else {}
        tot = sum(w.get(s, 0.0) for s in syms)
        split = {s: (w.get(s, 0.0) / tot if cfg.bp_split == 'weight' and tot > 0 else 1.0 / len(syms)) for s in syms}
    # with a point-in-time universe the shares follow the members of the entry's period, not every name ever held
    uni = getattr(sleeve, 'universe', None) if split is not None else None

    def bp_share(d, s) -> float:
        if split is None:
            return 1.0
        if uni is not None:
            return uni.bp_split_on(d, syms, cfg.bp_split).get(s, 0.0)
        return split[s]
    ladder = ladder or {}                   # covered call: {symbol: {entry date: strikes above the pick}}
    pre = (lambda s: f'{s}: ') if multi else (lambda s: '')
    cc = {'contracts': 0, 'assigned': 0, 'shares_called': 0.0, 'raised': 0, 'skipped_basis': 0, 'early_risk': 0,
          'uncovered_days': 0, 'no_shares': 0}
    ccs = {s: {'contracts': 0, 'assigned': 0, 'shares_called': 0.0, 'raised': 0, 'skipped_basis': 0,
               'early_risk': 0, 'uncovered_days': 0, 'no_shares': 0, 'below_lot': 0, 'entries': 0,
               'reentries': 0, 'reentries_skipped': 0,
               'shares_first': None, 'shares_max': 0.0, 'why': []} for s in syms}

    def bump(s, k, n=1):
        cc[k] += n
        ccs[s][k] += n
    UL = {s: st.underlying for s, st in stores.items()} or {prim: _NO_UNDERLYING}
    u = UL[prim]
    sess = store.sessions if store is not None else sleeve.sessions
    lo, hi = pd.Timestamp(cfg.start), pd.Timestamp(cfg.end)
    if sleeve is None:
        days = sess.trade_date[(sess.trade_date >= lo) & (sess.trade_date <= hi)].tolist()
    else:
        days = sleeve.days
    sidx = dict(zip(sess.trade_date, sess.session_index))
    S_tab = {s: x.close.reindex(days).ffill() for s, x in UL.items()}
    curve = store.curve() if store is not None and cfg.rate_match == 'expiry' else {}

    def r_at(d, T, rr):
        """Rate for an option T years from expiry on session d: the curve interpolated at its DTE, else the
        underlying's short rate rr for today."""
        c = curve.get(d)
        return float(np.interp(T * 365.0, c[0], c[1])) if c is not None and len(c[0]) else rr
    if len(picks):
        if 'symbol' not in picks:
            picks = picks.assign(symbol=prim)
        grp = list(picks.groupby('symbol', sort=False))
        ps = _parallel(lambda g: stores[g[0]].paths(g[1].contract.unique().tolist(), g[1].entry_date.min(),
                                                    g[1].expiration.max()), grp)
        bars = {}
        for p in ps:
            bars.update({(c, d): (o, h, l_, cl) for c, d, o, h, l_, cl in
                         p[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
        entries = dict(tuple(picks.groupby('entry_date')))
    else:
        bars, entries = {}, {}
    # volume-aware fills (max_volume_pct, impact_coef): each leg's bar volume per session, read like the bars
    vol_on = cfg.max_volume_pct is not None or cfg.impact_coef > 0
    vols: dict = {}
    vol_loaded: set = set()
    fills = {'capped': 0, 'capped_entries': 0, 'share': [], 'impact': 0.0, 'partial': 0, 'deferred': 0}
    if vol_on and len(picks):
        for g, vv in zip(grp, _parallel(lambda g: _vol_paths(stores[g[0]], g[1].contract.unique().tolist(),
                                                              g[1].entry_date.min(), g[1].expiration.max()), grp)):
            vols.update(vv)
            vol_loaded.update(g[1].contract.unique())

    def vol_of(c, d, s) -> float:
        """Bar volume of contract c on session d (0 without a bar); contracts picked later (re-entries, a raised
        strike) are read on first use."""
        if c not in vol_loaded:
            vols.update(_vol_paths(stores[s], [c], d, pd.Timestamp(d) + pd.Timedelta(days=400)))
            vol_loaded.add(c)
        return vols.get((c, d), 0.0)

    def impact(pxs, vs, qty, ns) -> tuple[float, float]:
        """(square-root impact per share summed over the legs, the fill's largest leg participation): impact_coef x
        price x n x sqrt(min(qty x n / volume, 1)) per leg of n contracts per unit (ratio spread: |side|); a leg with
        no volume that session counts as 100% participation."""
        shares = [min(qty * n / v, 1.0) if v > 0 else 1.0 for v, n in zip(vs, ns)]
        return sum(cfg.impact_coef * p * n * math.sqrt(x) for p, x, n in zip(pxs, shares, ns)), max(shares)

    def vol_cap(vs, ns) -> int:
        """max_volume_pct: the units a fill may trade, each leg at most that share of its bar volume (n contracts of
        it per unit)."""
        return min(math.floor(cfg.max_volume_pct * v / n + 1e-9) for v, n in zip(vs, ns))
    # quotes 'optionsdx' (optlab/quotes.py, DEBUGGING.md §4v): fills at the bid / ask, marks at the mid
    qbook = {s_: st for s_, st in stores.items() if getattr(st, 'quote_mode', None)}
    qmode = bool(qbook)
    qs = {'exit_deferred': 0, 'missing_leg_days': 0, 'stale_fills': 0, 'am': 0, 'am_proxy': 0, 'pm': 0,
          'spread_cost': 0.0, 'no_bid': 0, 'am_fallback_dates': set()}
    qlast: dict = {}                    # pid -> per-leg quote fills of the close in progress (journal refs)
    qam: dict = {}                      # pid -> (value, how, (symbol, session, field)) of an AM settlement in progress

    def qcost(pos, d):
        """Quote mode: (cost to close per share at the quotes, gross premium, per-leg prices) on session d: a short
        leg buys back at the ask, a long leg sells at the bid; clamped to cost_bounds like pos_cost. None when a leg
        has no quote that session."""
        st = qbook.get(pos.sym)
        if st is None:
            return None
        pxs = []
        for l in pos.legs:
            x = st.ba.get((l.contract, d))
            if x is None:
                return None
            pxs.append(x[1] if l.side < 0 else x[0])
        raw = sum(-l.side * p for l, p in zip(pos.legs, pxs))
        lo_b, hi_b = cost_bounds(pos.legs)
        return min(max(raw, lo_b), hi_b), sum(stx.leg_n(l) * p for l, p in zip(pos.legs, pxs)), pxs
    early_on = cfg.early_assignment == 'rule'
    early = {'n': 0, 'days': 0}
    # split_handling 'roll' and pricing_model 'binomial' (DEBUGGING.md §4i)
    split_on = cfg.split_handling == 'roll' and bool(stores)
    succ = {}
    if split_on:
        from . import data as _data
        succ = {s: (_data.split_successors(st.ticker) if hasattr(st, 'ticker') else {}) for s, st in stores.items()}
    splits = {'rolls': 0, 'closed': 0}
    rolled_at: dict = {}                # id(leg) -> ex_date of the split it was last rolled over
    am_on = cfg.pricing_model == 'binomial' and cfg.mark_missing == 'model'
    am_obs: dict = {}                   # id(leg) -> (price per share, S, T, r, q, session, symbol) at its last bar
    am_iv: dict = {}                    # id(leg) -> (that session, American IV solved from it)
    dhist = {s: _divs_of(st, cfg) for s, st in stores.items()} if am_on else {}

    def am_mark(pos, l, d):
        """mark_missing='model' under pricing_model='binomial': the American value at the leg's American IV, solved
        once per observation from its last bar (BS IV if it can't be solved), dividends projected on session d."""
        from . import binomial
        o = am_obs.get(id(l))
        iv = l.iv
        if o is not None:
            hit = am_iv.get(id(l))
            if hit is None or hit[0] != o[5]:
                dv0 = _div_rows([o[5]], [pos.expiration], dhist.get(o[6])) if dhist.get(o[6]) is not None else None
                x = binomial.implied_vol([o[0]], [l.kind == 'C'], o[1], l.strike, o[2], o[3],
                                         0.0 if dv0 is not None else o[4], divs=dv0)[0]
                am_iv[id(l)] = hit = (o[5], float(x) if x == x else l.iv)
            iv = hit[1]
        T = T_of(pos, d)
        h = dhist.get(pos.sym)
        dv = _div_rows([d], [pos.expiration], h) if h is not None else None
        l.mark = model_price('binomial', l.kind == 'C', Sd[pos.sym], l.strike, T, r_at(d, T, rd[pos.sym]),
                             qd[pos.sym], iv, dv) * l.mult

    def roll_split(pos, d) -> None:
        """split_handling 'roll': on a split's ex-date (the first session on or after it in this run) every leg becomes
        its successor (lake.option_split_successors): qty x qty_multiplier contracts, strike new_strike (adjusted
        roots: per-share equivalent and Leg.mult), credit and entry prices / qty_multiplier, the mark carried over
        until the new contract's first bar. Method 'none', a leg missing from the table or legs that disagree on
        qty_multiplier -> the whole position closes at its last pre-split marks ('split: no successor')."""
        rows = []
        for l in pos.legs:
            cand = [x for x in succ.get(pos.sym, {}).get(l.contract, [])
                    if pos.entry_date < x['ex_date'] <= d and x['ex_date'] > rolled_at.get(id(l), pos.entry_date)]
            rows.append(cand[0] if cand else None)
        if all(x is None for x in rows):
            return
        exd = next(x['ex_date'] for x in rows if x is not None)
        qms = {round(float(x['qty_multiplier']), 6) for x in rows
               if x is not None and x['qty_multiplier'] is not None and x['qty_multiplier'] == x['qty_multiplier']}
        bad = [l.contract for l, x in zip(pos.legs, rows) if x is None or x['method'] == 'none' or not x['new_contract']]
        qm = next(iter(qms)) if len(qms) == 1 else None
        n_new = pos.qty * qm if qm else math.nan
        if bad or qm is None or abs(n_new - round(n_new)) > 1e-6 or round(n_new) < 1:
            why = (f"no successor traded for {', '.join(bad)}" if bad else
                   f'legs disagree on the qty multiplier ({sorted(qms)})' if qm is None else
                   f'{pos.qty} x {qm:g} is not a whole number of contracts')
            Sp = S_prev.get(pos.sym, Sd[pos.sym])
            close(pos, d, pos_cost(pos.legs)[0], 'split: no successor', Sp)
            splits['closed'] += 1
            if J is not None:
                J.ev = {'symbol': pos.sym, 'pid': pos.pid, 'ex_date': exd, 'why': why, 'qty': pos.qty,
                        'source': J.src('lake.option_split_successors', {'contracts': [l.contract for l in pos.legs]},
                                        'new_contract / method / qty_multiplier',
                                        [None if x is None else {k: x.get(k) for k in ('new_contract', 'method',
                                                                                       'qty_multiplier', 'ratio')}
                                         for x in rows])}
            events.append({'date': d, 'type': 'split roll', 'detail': f"{pos.sym} split (ex {exd.date()}): "
                           f"{' / '.join(l.contract for l in pos.legs)} x {pos.qty}: {why}; closed at the last "
                           f'pre-split mark{"s" if len(pos.legs) > 1 else ""}'})
            return
        n_new = int(round(n_new))
        new = [x['new_contract'] for x in rows]
        if any((c, d) not in bars for c in new):     # the successors' bars from the ex-date, read once
            pp = stores[pos.sym].paths(new, d, pos.expiration)
            for x in rows:
                k = float(x['contract_multiplier'] or 100.0) / 100.0
                sub = pp[pp.contract == x['new_contract']]
                bars.update({(c_, y): (o * k, h * k, l_ * k, cl * k) for c_, y, o, h, l_, cl in
                             sub[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
        what = []
        if J is not None:
            J.ev = {'symbol': pos.sym, 'pid': pos.pid, 'ex_date': exd, 'ratio': float(rows[0]['ratio']),
                    'qty_before': pos.qty, 'qty_after': n_new, 'qty_multiplier': qm, 'credit_before': pos.credit,
                    'credit_after': pos.credit / qm,
                    'legs': [{'old': l.contract, 'old_strike': l.strike, 'new': x['new_contract'],
                              'new_strike': x['new_strike'], 'method': x['method'],
                              'deliverable_shares': x['deliverable_shares'],
                              'contract_multiplier': x['contract_multiplier'], 'mark_before': l.mark,
                              'mark_after': l.mark / qm} for l, x in zip(pos.legs, rows)],
                    'source': J.src('lake.option_split_successors', {'contracts': [l.contract for l in pos.legs]},
                                    'new_contract, new_strike, qty_multiplier, method', [x['new_contract'] for x in rows]),
                    'cash_effect': 'none: the position is re-denominated (qty x m, prices / m), its value is unchanged'}
        for l, x in zip(pos.legs, rows):
            dlv = float(x['deliverable_shares'] or 100.0)
            cm = float(x['contract_multiplier'] or 100.0)
            old = (l.contract, l.strike)
            l.contract, l.mult = x['new_contract'], dlv / 100.0
            l.strike = float(x['new_strike']) * cm / dlv if dlv != cm else float(x['new_strike'])
            l.entry_px, l.mark, l.bar = l.entry_px / qm, l.mark / qm, None
            rolled_at[id(l)] = x['ex_date']
            am_obs.pop(id(l), None)
            what.append(f"{old[0]} (K {old[1]:g}) -> {l.contract} (K {l.strike:g}, {x['method']})")
        what = '; '.join(what)
        events.append({'date': d, 'type': 'split roll', 'detail': f'{pos.sym} {float(rows[0]["ratio"]):g}:1 split (ex '
                       f'{exd.date()}): {pos.qty} -> {n_new} contracts; {what}'})
        pos.credit /= qm
        pos.pool_qty = int(round(pos.pool_qty * qm))
        pos.qty = n_new
        splits['rolls'] += 1
    roll_on = cfg.roll_on is not None
    # vix_steps / after_loss / roll / pm_grid (DEBUGGING.md §4r-§4u); none of it runs at the defaults
    ur = norm_roll(cfg.roll)
    sroll_on = ur is not None
    chain_on = roll_on or sroll_on      # trades carry roll_chain / roll_n / entry_reason
    vix_on = cfg.vix_steps is not None and not covered
    al = norm_after_loss(cfg.after_loss)
    al_on = al is not None and not covered
    grid_on = cfg.margin_model == 'pm' and cfg.pm_grid is not None
    acct_on = vix_on or al_on or sroll_on        # a session's later entries see its earlier entries' margin
    ext_on = acct_on or grid_on                  # Result.options_monthly
    xs = {'vix_entries': 0, 'vix_target_skips': 0, 'streak': 0, 'max_streak': 0, 'scaled': 0, 'losses': 0,
          'wins': 0, 'partial': 0, 'no_room': 0, 'failed': 0, 'changed': 0, 'roll_credit': 0.0}
    chain_acc: dict = {}                # after_loss: chain id -> net P&L of its closed legs while the chain runs
    mrec: list = []                     # options_monthly: (session, cash flow cum, options value, rolled liability)
    mroll: dict = {}                    # options_monthly: session -> [roll credits, rolls]
    monthly_set = set(sess.loc[sess.is_monthly_expiry, 'trade_date']) if sroll_on else set()
    rolls = {'n': 0, 'credit': 0, 'skipped': 0, 'net': [], 'queries': 0}

    def al_result(tot: float) -> None:
        """after_loss: one closed position (or ended roll chain) with net P&L tot: a loss (< 0) lengthens the streak,
        a win (> 0) resets it ('win') or shortens it by one ('step'); exactly 0 leaves it."""
        if tot < 0:
            xs['streak'] += 1
            xs['losses'] += 1
            xs['max_streak'] = max(xs['max_streak'], xs['streak'])
        elif tot > 0:
            xs['wins'] += 1
            xs['streak'] = 0 if al['reset'] == 'win' else max(xs['streak'] - 1, 0)

    def size_ext(d, s, sized, stock_init, unit, bp, margin) -> tuple[int, str | None, dict]:
        """vix_steps / after_loss sizing of a new (non-roll) bp_pct entry: (contracts, why none, journal evidence).
        Budget B (requirement $ this entry may add): vix_steps -> max(vix_tranche x target, one contract) (no tranche:
        the whole target), target = the VIX row's fraction (capped at max_bp_util) x equity; else bp x (equity - stock
        initial requirement). after_loss x factor^n (martingale; its ceiling becomes cap_bp x equity, else
        max_bp_util, instead of the VIX target) or / factor^n (anti; at least one contract). Ceiling: the account's
        requirement after the entry stays <= the VIX target (or cap_bp)."""
        used = sum(margin.values()) + (stock_init if cfg.bp_base == 'excess' else 0.0)
        ev: dict = {'requirement_used': used, 'requirement_per_unit': unit}
        ceil = math.inf
        if vix_on:
            st_ = stores.get(s, store)
            vix = _num(_row(st_.regime, d).get('vix')) if st_ is not None else math.nan
            if vix != vix:
                return 0, f'{pre(s)}vix_steps: no VIX close on {pd.Timestamp(d).date()}', ev
            t = min(vix_target(cfg.vix_steps, vix), cfg.max_bp_util)
            tgt = t * sized
            B = max((cfg.vix_tranche if cfg.vix_tranche is not None else 1.0) * tgt, unit)
            ceil = tgt
            ev.update(vix=vix, target_pct=t, target=tgt, tranche=cfg.vix_tranche)
        else:
            B = bp * (sized - (stock_init if cfg.bp_base == 'excess' else 0.0))
        m = 1.0
        if al_on:
            n = xs['streak'] if al['max_steps'] is None else min(xs['streak'], al['max_steps'])
            m = al['factor'] ** (n if al['mode'] == 'martingale' else -n)
            if al['mode'] == 'martingale':
                ceil = al['cap_bp'] * sized if al['cap_bp'] is not None else math.inf
            ev.update(after_loss=al['mode'], loss_streak=xs['streak'], multiplier=m)
        budget = B * m
        if al_on and al['mode'] == 'anti':
            budget = max(budget, unit)
        budget = min(budget, ceil - used)
        qty = max(math.floor(budget / unit + 1e-9), 0)
        ev.update(budget_base=B, budget=budget, ceiling=ceil if math.isfinite(ceil) else None, qty_sized=qty)
        why = None
        if qty <= 0:
            if vix_on and used >= ceil - 1e-9 and not (al_on and al['mode'] == 'martingale'):
                xs['vix_target_skips'] += 1
                why = (f"{pre(s)}VIX {ev['vix']:.1f} target {ev['target_pct']:.0%} of equity ({ceil:,.0f}) reached: "
                       f'requirement {used:,.0f}')
            elif ceil - used < unit:
                why = f'{pre(s)}room to the ceiling {max(ceil - used, 0):,.0f} < one contract {unit:,.0f}'
        else:
            xs['vix_entries'] += vix_on
            xs['scaled'] += al_on and m != 1.0
        return qty, why, ev

    def sroll_pick(pos, d):
        """roll (same strike): the new short leg on pos's underlying at session d, as (rows, strike_changed, None)
        or (None, False, why). Expiry: listed that session (a bar with a close; monthly only when monthly_only) with
        calendar DTE in dte_range, nearest target_dte, the earlier on a tie. Strike: the old one with a close that
        session, else the nearest listed one below it (put) / above it (call) -> strike_changed. same_strike false:
        the strategy's delta selection at that DTE window instead."""
        s, l0 = pos.sym, pos.legs[0]
        lo_, hi_ = ur['dte_range']
        rolls['queries'] += 1
        if not ur['same_strike']:
            p, k = select(replace(cfg, ticker=s, target_dte=ur['target_dte'], dte_min=lo_, dte_max=hi_), stores[s],
                          dates=[d])
            if p.empty:
                return None, False, str(k.reason.iloc[0]) if len(k) else 'no trade'
            if p.contract.iloc[0] == l0.contract:
                return None, False, 'the selection picks the same contract'
            rows, changed = p.assign(symbol=s), False
        else:
            ch = stores[s].chains([d], lo_, hi_, [l0.kind], 0)
            if len(ch) and cfg.monthly_only:
                ch = ch[ch.expiration.isin(monthly_set)]
            if not len(ch):
                return None, False, (f'no {l0.kind} bars with {lo_}-{hi_} DTE' +
                                     (' (monthly only)' if cfg.monthly_only else ''))
            ex = pd.Series(ch.expiration.unique())
            k_ = ((ex - pd.Timestamp(d)).dt.days - ur['target_dte']).abs()
            exp = ex.iloc[sorted(range(len(ex)), key=lambda i: (k_.iloc[i], ex.iloc[i]))[0]]
            e = ch[ch.expiration == exp].drop_duplicates('contract', keep='last')
            K = l0.strike
            e = e[e.strike <= K + 1e-9] if l0.kind == 'P' else e[e.strike >= K - 1e-9]
            if not len(e):
                return None, False, f"no {l0.kind} strike {'at or below' if l0.kind == 'P' else 'at or above'} {K:g} " \
                                    f'on {exp.date()}'
            x = e.loc[e.strike.idxmax() if l0.kind == 'P' else e.strike.idxmin()]
            Sx, dte = Sd[s], int((exp - pd.Timestamp(d)).days)
            T = max(dte, 0.5) / 365.0
            rr = float(x.r_curve) if cfg.rate_match == 'expiry' and x.r_curve == x.r_curve else rd[s]
            iv = float(bs.implied_vol(np.array([float(x.close)]), np.array([l0.kind == 'C']), Sx, float(x.strike), T,
                                      rr, qd[s])[0])
            iv = iv if iv == iv else l0.iv
            dl = float(bs.delta(l0.kind == 'C', Sx, float(x.strike), T, rr, qd[s], iv))
            changed = abs(float(x.strike) - K) > 1e-9
            rows = pd.DataFrame([{'entry_date': d, 'leg': 0, 'kind': l0.kind, 'side': -1, 'role': 'main',
                                  'contract': x.contract, 'expiration': exp, 'strike': float(x.strike),
                                  'px': float(x.close), 'volume': float(x.volume), 'iv': iv, 'delta': dl, 'S': Sx,
                                  'r': rr, 'q': qd[s], 'dte': dte, 'symbol': s}])
            if qmode:           # quotes: the new short leg sells at its bid; bid 0 -> no fill (roll failed)
                row0 = rows.iloc[0].to_dict()
                no = quotes.fill_row(row0, x)
                if no:
                    return None, False, no
                rows = pd.DataFrame([row0])
        if any((c_, d) not in bars for c_ in rows.contract):
            pp = stores[s].paths(rows.contract.unique().tolist(), d, rows.expiration.max())
            bars.update({(c_, x_): (o, h, l_, cl) for c_, x_, o, h, l_, cl in
                         pp[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
        return rows, changed, None

    def try_sroll(pos, d, cost):
        """Step 2, roll: at calendar DTE <= at_dte (before expiry day; max_rolls per chain), when 'always' or the
        buy-back incl. slippage >= the position's credit ('unprofitable'), buy it back (exit_reason 'roll') and queue
        the new leg for step 4 -> 'rolled'. No new contract -> the position closes ('roll failed: no contract').
        Otherwise None (the normal exits run)."""
        s = pos.sym
        dte = (pos.expiration - d).days
        if d >= pos.expiration or dte > ur['at_dte'] or (ur['max_rolls'] is not None and pos.rolls >= ur['max_rolls']):
            return None
        gross = sum(stx.leg_n(l) * l.mark for l in pos.legs)
        buy = cost + cfg.slippage_pct * gross
        if ur['when'] == 'unprofitable' and buy < pos.credit - 1e-12:
            return None
        trig = f"DTE {dte} <= {ur['at_dte']}" + (f', buy-back {buy:.4f} >= credit {pos.credit:.4f}'
                                                 if ur['when'] == 'unprofitable' else '')
        rows, changed, no = sroll_pick(pos, d)
        old = pos.legs[0].contract
        chain = pos.roll_chain or pos.pid
        if rows is None:
            xs['failed'] += 1
            rolls['skipped'] += 1
            if J is not None:
                J.ev = {'symbol': s, 'pid': pos.pid, 'trigger': trig, 'why': no, 'buyback': cost, 'chain': chain,
                        'leg_no': pos.rolls}
            events.append({'date': d, 'type': 'roll failed', 'detail': f'{pre(s)}{old} x {pos.qty} ({trig}): {no}; '
                           'closed'})
            return ('roll failed: no contract', cost)
        new = float(rows.px.iloc[0])
        q = {'sym': s, 'rows': rows, 'chain': chain, 'n': pos.rolls + 1, 'qty': pos.qty, 'pool': pos.pool_qty,
             'buyback': cost, 'new': new, 'sroll': True, 'strike_changed': changed}
        close(pos, d, cost, 'roll', Sd[s])
        roll_q.append(q)
        xs['changed'] += changed
        r0 = rows.iloc[0]
        if J is not None:
            J.ev = {'symbol': s, 'pid': pos.pid, 'trigger': trig, 'buyback': cost, 'buyback_with_slippage': buy,
                    'credit': pos.credit, 'new_contract': r0.contract, 'new_premium': new, 'strike_old': pos.legs[0].strike,
                    'strike_new': float(r0.strike), 'strike_changed': changed, 'new_dte': int(r0.dte), 'chain': chain,
                    'leg_no': q['n'], 'source': J.src(quotes.TABLE, {'contract': r0.contract, 'quote_date': d}, 'bid', new)
                    if qmode else J.src(OPT_TABLE_, {'contract': r0.contract, 'session_date': d}, 'close', new)}
        events.append({'date': d, 'type': 'roll', 'detail': f"{pre(s)}{old} x {pos.qty} ({trig}): bought back at "
                       f"{cost:.2f}, new {r0.contract} ({int(r0.dte)} DTE) at {new:.2f}"
                       + (f' (strike_changed: {pos.legs[0].strike:g} not listed, {float(r0.strike):g} used)'
                          if changed else '') + f"; roll {q['n']} of #{chain}"})
        return 'rolled'
    roll_q: list = []                   # rolls bought back in step 2, opened in step 4 of the same session
    roll_sel: dict = {}                 # {(symbol, session): (picks or None, why not)} one selection per session
    events = [{'date': r.date, 'type': 'entry skipped', 'detail': r.reason} for r in skipped.itertuples()]
    if covered and len(skipped):            # selection skips per underlying (no data, delta miss, min credit, ...)
        for s, why in zip(skipped['symbol'] if 'symbol' in skipped else [prim] * len(skipped), skipped.reason):
            if s in ccs:
                ccs[s]['why'].append(str(why)[len(pre(s)):])
    # audit journal (optlab/journal.py): reads the numbers below, never feeds back into them
    J = None
    j_skips: dict = {}
    if journal.enabled():
        snap = store.meta.get('lake_snapshot') if store is not None else None
        if snap is None and sleeve is not None:
            from . import data as _jdata
            snap = _jdata.current_snapshot()
        J = journal.Journal(snap, {s: ('lake.silver.index_prices' if getattr(st, 'index', None) else 'lake.prices_adjusted')
                                   for s, st in stores.items()})
        events = journal.EvList(J, events)
        if sleeve is not None:
            sleeve.jr = J
            sleeve.events = journal.EvList(J, sleeve.events)
            J.price_field = 'close_tr' if sleeve.div is None else 'close_adj'
        for r_ in skipped.itertuples():     # selection skips: written on their session, before its entries
            j_skips.setdefault(pd.Timestamp(r_.date), []).append((getattr(r_, 'symbol', None), str(r_.reason)))
    j_model = (('binomial' if am_on else 'Black-Scholes') if cfg.mark_missing == 'model' else None)

    def j_imps(legs, pxs, vs, qty):
        """Per-leg square-root impact per share (the terms impact() sums)."""
        return [cfg.impact_coef * p * abs(l.side) * math.sqrt(min(qty * abs(l.side) / v, 1.0) if v > 0 else 1.0)
                for l, p, v in zip(legs, pxs, vs)]

    def j_close(pos, d, cost0, cost, fees, reason, S, settle, gross, imps, assigned):
        s = pos.sym
        # [intraday] a minute fill (or its fallback) cites lake.option_bars_1m / says why it used the close
        mrefs, mwhy = ix.close_refs(pos, d, J, j_model) if ix is not None and not settle else (None, None)
        if mrefs is not None:
            refs = mrefs
        elif settle and pos.pid in qam:                     # quotes: AM monthly settled on SET (or its fallback)
            v_, how_, (sym_, sd_, fld_) = qam[pos.pid]
            refs = []
            for l in pos.legs:
                x_ = (max(l.strike - v_, 0.0) if l.kind == 'P' else max(v_ - l.strike, 0.0)) * l.mult
                f_ = f'max({l.strike:g} - {v_:.2f}, 0)' if l.kind == 'P' else f'max({v_:.2f} - {l.strike:g}, 0)'
                refs.append((x_, f'intrinsic {f_}{"" if l.mult == 1 else f" x {l.mult:g}"} = {x_:.4f} at the AM '
                                 f'settlement value ({how_}' + ('' if how_ == 'SET' else '; no SET that session') + ')',
                             J.src('lake.silver.index_prices', {'symbol': sym_, 'trade_date': sd_}, fld_, v_)))
        elif settle:
            refs = [J.intrinsic_ref(l, d, S, s) for l in pos.legs]
        elif reason == 'near expiry':
            refs = [J.leg_ref(l, d, j_model) if l.xdays else J.intrinsic_ref(l, d, S, s) for l in pos.legs]
        elif box_on and pos.legs[0].model is not None:      # box_pricing 'rate': model-priced exit
            refs = [box_ref(l, d) for l in pos.legs]
        elif qmode and pos.pid in qlast:                    # quotes: the ask (buy back) / bid (sell) of the day
            refs = [(p, f"{'ask' if l.side < 0 else 'bid'} {p:.4f} (16:00 quote; mid {l.mark:.4f})",
                     J.src(quotes.TABLE, {'contract': l.contract, 'quote_date': d}, 'ask' if l.side < 0 else 'bid', p))
                    for l, p in zip(pos.legs, qlast[pos.pid])]
        else:
            refs = [J.leg_ref(l, d, j_model) for l in pos.legs]
        raw = sum(-l.side * r_[0] for l, r_ in zip(pos.legs, refs))
        lo_b, hi_b = cost_bounds(pos.legs)
        if mwhy:                        # [intraday]
            why = mwhy
        elif reason == 'put assigned' or (assigned and reason == 'early assignment' and put_hold):
            why = 'assigned: the put closes at 0 and 100 shares per contract are delivered at the strike (stock_buy row)'
        elif assigned:
            why = (f'{assigned} covered contract(s) called away: exit cost 0, shares delivered at the strike '
                   f'(stock_sell row); {pos.qty - assigned} uncovered settle at intrinsic')
        elif reason == 'settled (split)':
            why = 'settled at intrinsic against the close x the split factor'
        elif reason == 'put exercised':
            why = 'collar put exercised: covered units deliver shares at the put strike, the rest settle at intrinsic'
        elif not settle and abs(min(max(raw, lo_b), hi_b) - cost0) <= 1e-9 and abs(raw - cost0) > 1e-9:
            why = f'cost to close clamped to the no-arbitrage range [{lo_b:g}, {hi_b:g}] (pos_cost)'
        elif reason in ('take profit', 'stop loss') and cfg.trigger == 'intraday':
            why = f'{reason} at its intraday limit price'
        else:
            why = f'{reason}: position fill'
        kind = 'option_assigned' if assigned or reason == 'put assigned' else \
            'option_settle' if settle else 'option_close'
        nc = stx.n_contracts(pos.legs) * pos.qty
        fee_ev = {'fee_pct': cfg.fee_pct, 'premium_per_share': gross, 'commission': cfg.commission, 'contracts': nc,
                  'rule': f'{cfg.fee_pct:.2%} x premium {gross:.4f} x {pos.qty} x 100 + ${cfg.commission:g} x {nc} '
                          f'contracts = ${fees:,.2f}'}
        ev = [{'S': S, 'iv': l.iv, 'days_held': (d - pos.entry_date).days, 'entry_price': l.entry_px,
               'stale_sessions': l.stale, 'strike': l.strike, 'expiration': pos.expiration} for l in pos.legs]
        if chain_on:        # roll chains: the chain id (its first position's pid) and this position's leg number
            for e_ in ev:
                e_.update(chain=pos.roll_chain or pos.pid, leg_no=pos.rolls)
        J.fills(d, pos, pos.legs, False, cost, pos.qty, refs, 0.0 if settle else cfg.slippage_pct, imps, fees, fee_ev,
                reason, kind, why, ev)
    pre_re: dict = {}                   # {symbol: {session: (picks, skipped)}} prefetched re-entry selections
    cache = {'reentry_on_demand': 0, 'reentry_rounds': 0}
    cash, peak, pid = float(cfg.capital), float(cfg.capital), 0
    S_prev: dict = {}                   # each underlying's previous close (covered-call ex-date check)
    unc_prev: dict = {}                 # contracts left uncovered per underlying at the previous close
    open_pos: list[Position] = []
    trades, daily = [], []
    stale_fills = settle_count = 0
    clamped: set = set()
    flow = {'opt': 0.0, 'fees': 0.0}    # option cash flows before fees, and fees (portfolio attribution)
    sweep = cfg.premium != 'reinvest'
    mm = 0.0                            # money-market balance: an earmarked part of cash (premium / dividends)
    mmf = {'interest': 0.0, 'premium_in': 0.0, 'losses': 0.0, 'dividends_in': 0.0, 'pool_contracts': 0,
           'pool_entries': 0, 'deficit': 0.0, 'to_lots': 0.0, 'to_rebuys': 0.0}   # deficit: realized option losses the money market
    #                                                              couldn't cover; to_lots: spent on round-lot top-ups
    lots_on = covered and cfg.cc_round_lots and sleeve is not None
    reenter = covered and cfg.cc_reenter_after_rebuy and cfg.called_away != 'cash' and sleeve is not None
    if covered:
        sleeve.rebuy_mode = cfg.called_away
    o_start = min((getattr(st, 'options_start', None) or '0000') for st in stores.values()) if stores else '0000'
    cc_days = {x for x in entry_dates(cfg, sess) if x >= pd.Timestamp(o_start)} if covered else set()
    lot_days = cc_days if lots_on else set()

    def mv_of(positions):
        return sum(-pos_cost(x.legs)[0] * x.qty * 100 for x in positions)

    def T_of(pos, d, l=None):
        return max((pos.expiration - d).days + (l.xdays if l is not None else 0), 0.5) / 365.0

    box_on = stx.box_rate(cfg)          # box_pricing 'rate' (structures_ext.box_model)
    box_bp = float(cfg.box_rate_spread_bps) / 1e4

    def box_price(legs, d, s, T) -> tuple[float, float]:
        """box_pricing 'rate': price every leg of a box at r_box on session d (l.mark; Leg.model keeps the inputs);
        returns (r_box, Treasury rate). Not a box or no close for s that session: marks untouched, (nan, nan)."""
        Sx = Sd[s]
        if stx.box_of(legs) is None or Sx != Sx:
            return math.nan, math.nan
        rt = r_at(d, T, rd[s])
        rb = rt + box_bp
        px, ivs = stx.box_model(legs, Sx, T, rb, qd[s])
        for l, p in zip(legs, px):
            l.model = {'S': Sx, 'T': T, 'r_box': rb, 'r_treasury': rt, 'spread_bps': float(cfg.box_rate_spread_bps),
                       'q': qd[s], 'iv': ivs[l.strike], 'bar_close': l.bar[3] if l.bar is not None else None}
            l.mark = p
        return rb, rt

    def box_ref(l, d) -> tuple[float, str, dict]:
        """Journal reference of a leg priced by box_price() (its fill / mark and every input behind it)."""
        m = l.model
        bc = '' if m['bar_close'] is None else f"; bar close {m['bar_close']:.4f}"
        return (l.mark, f"modeled, not the market close: Black-Scholes at r_box {m['r_box']:.4%} (Treasury "
                        f"{m['r_treasury']:.4%} + {m['spread_bps']:g} bps), S {m['S']:.2f}, T {m['T'] * 365:.1f}d, "
                        f"q {m['q']:.4%}, IV {m['iv']:.2%} (the strike's call/put IV){bc}",
                J.src('model:box_rate', {'contract': l.contract, 'session_date': d}, 'price', l.mark,
                      **{k: (None if v is None else float(v)) for k, v in m.items()}))

    def lots_free(s) -> tuple[int, int]:
        """Covered call: (round lots of underlying s held, contracts open on it)."""
        return math.floor(sleeve.real_shares(cj[s]) / 100 + 1e-9), sum(x.qty for x in open_pos if x.sym == s)

    def uncovered() -> dict:
        """Covered call: {pid: contracts not covered by shares}, per underlying, the oldest positions covered
        first."""
        if not covered:
            return {}
        lots, out = {s: lots_free(s)[0] for s in syms}, {}
        for x in open_pos:
            c = min(x.qty, max(lots[x.sym], 0))
            lots[x.sym] -= c
            out[x.pid] = x.qty - c
        return out

    def cover_credit() -> float:
        """Covered call: the covered contracts' liability (cost to close), added back to equity in the margin test:
        the shares secure it, so a call rising with the stock never draws on cash or margin by itself."""
        if not covered:
            return 0.0
        unc = uncovered()
        return sum(pos_cost(x.legs)[0] * (x.qty - unc.get(x.pid, x.qty)) * 100 for x in open_pos)

    def req(pos, d, unc) -> float:
        """Margin requirement of a position (at its own underlying); a covered call's covered contracts need none."""
        Sx, rx, qx = Sd[pos.sym], rd[pos.sym], qd[pos.sym]
        if covered:
            n = unc.get(pos.pid, pos.qty)
            return margin_unit(pos.legs, Sx, T_of(pos, d), rx, qx, cfg, pos.sym) * n if n else 0.0
        return margin_unit(pos.legs, Sx, T_of(pos, d), rx, qx, cfg, pos.sym) * pos.qty

    def close(pos, d, cost, reason, S, settle=False, gross=None, assigned=0, keep=False, count=True):
        """Close pos (all of it) at `cost` per share. keep=True: pos is a split-off part (partial exit) that is not
        in open_pos. count=False: a settlement that is not at expiration (early assignment)."""
        nonlocal cash, stale_fills, settle_count, mm
        gross = sum(stx.leg_n(l) * l.mark for l in pos.legs) if gross is None else gross
        fees = 0.0
        if qmode and not settle:        # quotes: every non-settlement close fills at the quotes of the day
            qx = qcost(pos, d)
            if qx is not None:
                cost, gross, pxs = qx
                qlast[pos.pid] = pxs
                qs['spread_cost'] += sum(abs(p - l.mark) * stx.leg_n(l) for l, p in zip(pos.legs, pxs)) * pos.qty * 100
            else:                       # a forced close (margin call, stop) on a session without a quote: last mark
                qs['stale_fills'] += 1
                qlast.pop(pos.pid, None)
        cost0, imps = cost, None
        if not settle:
            cost += cfg.slippage_pct * gross
            if vol_on:
                imp, share = impact([l.mark for l in pos.legs], [vol_of(l.contract, d, pos.sym) for l in pos.legs],
                                    pos.qty, [stx.leg_n(l) for l in pos.legs])
                fills['share'].append(share)
                if cfg.impact_coef > 0:
                    cost += imp
                    fills['impact'] += imp * pos.qty * 100
                    if J is not None:
                        imps = j_imps(pos.legs, [l.mark for l in pos.legs],
                                      [vol_of(l.contract, d, pos.sym) for l in pos.legs], pos.qty)
            fees = cfg.fee_pct * gross * pos.qty * 100 + cfg.commission * stx.n_contracts(pos.legs) * pos.qty
            stale = any(l.bar is None for l in pos.legs) and not (box_on and pos.legs[0].model is not None)
            stale_fills += stale
        else:
            stale, settle_count = False, settle_count + count
        if J is not None:
            j_close(pos, d, cost0, cost, fees, reason, S, settle, gross, imps, assigned)
        cash -= cost * pos.qty * 100 + fees
        flow['opt'] -= cost * pos.qty * 100
        flow['fees'] += fees
        pnl = (pos.credit - cost) * pos.qty * 100 - pos.entry_fees - fees
        if sweep:   # net premium kept -> money market (after refilling capital); a loss draws on it first
            if pnl >= 0:
                refill = min(pnl, mmf['deficit'])
                mmf['deficit'] -= refill
                mmf['premium_in'] += pnl - refill
                mm += pnl - refill
            else:
                took = min(-pnl, mm)
                mmf['losses'] += took
                mmf['deficit'] += -pnl - took
                mm -= took
        prem = abs(pos.credit) * pos.qty * 100
        trades.append({
            'id': pos.pid, 'symbol': pos.sym, 'entry_date': pos.entry_date, 'exit_date': d,
            'expiration': pos.expiration,
            'legs': stx.legs_label(pos.legs),
            'contracts': ', '.join(l.contract for l in pos.legs), 'qty': pos.qty, 'dte': pos.dte,
            'entry_S': pos.entry_S, 'exit_S': S, 'delta': pos.delta, 'iv': pos.iv,
            'entry_premium': pos.credit, 'exit_cost': cost, 'pnl': pnl,
            'pnl_pct_premium': pnl / prem if prem else np.nan, 'return_on_margin': pnl / pos.entry_margin
            if pos.entry_margin else np.nan, 'fees': pos.entry_fees + fees, 'margin_at_entry': pos.entry_margin,
            'days_held': (d - pos.entry_date).days, 'exit_reason': reason, 'stale_exit_price': stale,
            'pool_qty': pos.pool_qty, **({'shares_called_away': assigned * 100,
                                          'entry_reason': 're-entry' if pos.reentry else 'scheduled'}
                                         if covered else {}), **({'shares_assigned': assigned * 100} if put_hold else {}),
            **({'roll_chain': pos.roll_chain or pos.pid, 'roll_n': pos.rolls,
                'entry_reason': 'roll' if pos.rolls else 're-entry' if pos.reentry else 'scheduled'}
               if chain_on else {}),
            **({'strike_changed': pos.strike_changed} if sroll_on else {}),
            **({'box_pricing': cfg.box_pricing, 'r_box': pos.box_r, 'r_treasury': pos.box_rt,
                'box_rate_spread_bps': float(cfg.box_rate_spread_bps) if box_on else math.nan}
               if cfg.structure in stx.BOXES else {})})
        if covered:                 # realized net premium per holding (basis_mode 'net_premium')
            sleeve.prem[cj[pos.sym]] += pnl
        if al_on:                   # after_loss: a position, or a roll chain once it ends, is one result
            key = pos.roll_chain or pos.pid
            tot = chain_acc.pop(key, 0.0) + pnl
            if reason == 'roll':
                chain_acc[key] = tot
            else:
                al_result(tot)
        if not keep:
            open_pos.remove(pos)

    def split_off(pos, n) -> Position:
        """A partial exit: the first n contracts of pos as their own Position (same id, legs and entry), with their
        share of entry fees, margin and pool contracts; pos keeps the rest."""
        f = n / pos.qty
        part = replace(pos, qty=n, entry_fees=pos.entry_fees * f, entry_margin=pos.entry_margin * f,
                       pool_qty=min(pos.pool_qty, n))
        pos.qty -= n
        pos.entry_fees -= part.entry_fees
        pos.entry_margin -= part.entry_margin
        pos.pool_qty -= part.pool_qty
        return part

    def next_div(s) -> float:
        """The dividend per real share whose ex-date is the next session (0 without a sleeve holding s)."""
        if sleeve is None or s not in sleeve.syms:
            return 0.0
        return sleeve.next_div_per_share(sleeve.syms.index(s))

    def roll_pick(s, d):
        """roll_on: the new position's legs on underlying s at session d by the strategy's normal selection
        (roll_config: DTE window + roll_out_dte), as (picks, None) or (None, why). Reuses the scheduled pick of that
        session when there is one and roll_out_dte is 0 (the same rule on the same date); otherwise one select() on
        that date. Loads the picks' bars and, for a covered call with the basis guard, its strike ladder."""
        if (s, d) in roll_sel:
            return roll_sel[(s, d)]
        c_s = roll_config(cfg, s)
        rows, why = None, None
        if cfg.roll_out_dte == 0 and d in entries:
            g = entries[d]
            g = g[g.symbol == s]
            rows = g if len(g) else None
        if rows is None:
            p, k = select(c_s, stores[s], dates=[d])
            rolls['queries'] += 1
            if p.empty:
                why = str(k.reason.iloc[0]) if len(k) else 'no trade'
            else:
                rows = p.assign(symbol=s)
                if any((c_, d) not in bars for c_ in rows.contract):
                    pp = stores[s].paths(rows.contract.unique().tolist(), d, rows.expiration.max())
                    bars.update({(c_, x): (o, h, l_, cl) for c_, x, o, h, l_, cl in
                                 pp[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
        if rows is not None and covered and cfg.min_strike_vs_basis is not None and cfg.below_basis == 'next_strike' \
                and d not in ladder.get(s, {}):
            ladder.setdefault(s, {}).update(strike_ladder(c_s, stores[s], [d], rows))
        roll_sel[(s, d)] = (rows, why)
        return rows, why

    def try_roll(pos, d, cost):
        """Step 2, roll_on: when pos's roll trigger fires at this close (and max_rolls allows), buy it back with
        exit_reason 'roll' and queue the new position for step 4 -> 'rolled'. A roll that can't happen (no qualifying
        contract, the same contract, roll_for_credit with less premium than the buy-back, a volume cap that can't fill
        the whole buy-back) is a 'roll skipped' event and roll_fallback: close -> the exit hit ('roll skipped', cost);
        hold -> None (the normal exits run). No trigger -> None."""
        s = pos.sym
        if cfg.max_rolls is not None and pos.rolls >= cfg.max_rolls:
            return None
        Sx, T = Sd[s], T_of(pos, d)
        trig = roll_trigger(cfg, pos, d, Sx, T, r_at(d, T, rd[s]), qd[s])
        if trig is None:
            return None
        rows, no = roll_pick(s, d)
        old = ' / '.join(l.contract for l in pos.legs)
        new = math.nan
        if rows is not None:
            new = float(sum(-x.side * x.px for x in rows.itertuples()))
            if set(rows.contract) & {l.contract for l in pos.legs}:
                no = 'the selection picks the same contract'
            elif cfg.roll_on in ('dte', 'both') and (rows.expiration.iloc[0] - d).days <= cfg.roll_dte:
                no = f'the new expiry ({(rows.expiration.iloc[0] - d).days} DTE) is within roll_dte {cfg.roll_dte}'
            elif cfg.roll_for_credit and new < cost - 1e-12:
                no = f'new premium {new:.2f} < buy-back {cost:.2f}'
            elif cfg.max_volume_pct is not None:
                v = min(vol_of(l.contract, d, s) for l in pos.legs)
                if vol_cap([vol_of(l.contract, d, s) for l in pos.legs], [stx.leg_n(l) for l in pos.legs]) < pos.qty:
                    no = f'volume cap: {cfg.max_volume_pct:.0%} of {v:,.0f} traded < {pos.qty} contracts to buy back'
        if no is None:
            q = {'sym': s, 'rows': rows, 'chain': pos.roll_chain or pos.pid, 'n': pos.rolls + 1, 'qty': pos.qty,
                 'pool': pos.pool_qty, 'buyback': cost, 'new': new}
            close(pos, d, cost, 'roll', Sx)
            roll_q.append(q)
            if J is not None:
                J.ev = {'symbol': s, 'pid': pos.pid, 'trigger': trig, 'buyback': cost, 'new_premium': new,
                        'new_contracts': list(rows.contract), 'chain': q['chain'], 'roll_n': q['n'], 'S': Sx,
                        'dte_left': (pos.expiration - d).days}
            events.append({'date': d, 'type': 'roll', 'detail': f"{pre(s)}{old} x {q['qty']} ({trig}): bought back at "
                           f"{cost:.2f}, new {' / '.join(rows.contract)} at {new:.2f} ({new - cost:+.2f} net); "
                           f"roll {q['n']} of #{q['chain']}"})
            return 'rolled'
        rolls['skipped'] += 1
        if J is not None:
            J.ev = {'symbol': s, 'pid': pos.pid, 'trigger': trig, 'why': no, 'buyback': cost,
                    'new_premium': None if new != new else new, 'fallback': cfg.roll_fallback}
        events.append({'date': d, 'type': 'roll skipped', 'detail': f'{pre(s)}{old} ({trig}): {no}; '
                       + ('closed instead' if cfg.roll_fallback == 'close' else 'held')})
        return ('roll skipped', cost) if cfg.roll_fallback == 'close' else None

    def reentry_groups(d) -> list:
        """cc_reenter_after_rebuy: for each holding whose buy-back filled today and that now has a free round lot,
        the call the normal selection picks on this unscheduled session (Store.entry_chains for that one date, then
        select()'s rules), with its strike ladder and bars; a holding with no qualifying contract logs a
        're-entry skipped' event and waits for the next scheduled entry date."""
        out = []
        for s in syms:
            if cj[s] not in sleeve.rebought_today:
                continue
            lots, held = lots_free(s)
            if lots - held <= 0:
                continue
            c_s = replace(cfg, ticker=s)
            if d in pre_re.get(s, {}):     # prefetched in one batch per holding (prefetch_reentries)
                p, k = pre_re[s][d]
            else:                          # a session no expiry predicted (e.g. a late rebuy): one-date query
                p, k = select(c_s, stores[s], dates=[d])
                cache['reentry_on_demand'] += 1
            if p.empty:
                ccs[s]['reentries_skipped'] += 1
                events.append({'date': d, 'type': 're-entry skipped', 'detail':
                               f"{s}: {k.reason.iloc[0] if len(k) else 'no trade'}"})
                continue
            if cfg.min_strike_vs_basis is not None and cfg.below_basis == 'next_strike':
                ladder.setdefault(s, {}).update(strike_ladder(c_s, stores[s], [d], p))
            if any((c_, d) not in bars for c_ in p.contract):
                pp = stores[s].paths(p.contract.unique().tolist(), d, p.expiration.max())
                bars.update({(c_, x): (o, h, l_, cl) for c_, x, o, h, l_, cl in
                             pp[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
            out.append((s, p.assign(symbol=s), True))
        return out

    def prefetch_reentries():
        """The sessions a re-entry can happen on are known up front: a call is called away on the first session on or
        after its expiration and bought back on the next one. For every pick's expiration that lands on an unscheduled
        session, select() runs once per holding over all those sessions (one Store.entry_chains query, in parallel
        threads), the bars of those picks are read in one query, and the re-entry picks' own expirations seed a
        second round. reentry_groups() reads the result; anything else falls back to a one-date query."""
        sd = sess.trade_date.to_numpy('datetime64[ns]')

        def after(e):
            i = int(np.searchsorted(sd, np.datetime64(pd.Timestamp(e), 'ns'), side='left'))
            return (pd.Timestamp(sd[i]), pd.Timestamp(sd[i + 1])) if i + 1 < len(sd) else (None, None)

        def itm(s, d1, k):     # only a call whose underlying closes above the strike on that session is called away
            x = S_tab[s].get(d1, np.nan) if d1 is not None else np.nan
            return x == x and x > k
        cols = ['symbol', 'expiration', 'strike']
        frontier = picks.loc[(picks.role == 'main') & (picks.kind == 'C'), cols].drop_duplicates() if len(picks) else pd.DataFrame()
        for _ in range(4):
            new = {}
            for s, e, k in frontier.itertuples(index=False):
                d1, d2 = after(e)
                if d2 is not None and lo <= d2 <= hi and d2 not in cc_days and d2 not in pre_re.get(s, {}) \
                        and itm(s, d1, k):
                    new.setdefault(s, set()).add(d2)
            if not new:
                break

            def one(s):
                ds = sorted(new[s])
                c_s = replace(cfg, ticker=s)
                p, k = select(c_s, stores[s], dates=ds)
                lad = strike_ladder(c_s, stores[s], ds, p) if len(p) else {}
                pp = stores[s].paths(p.contract.unique().tolist(), p.entry_date.min(), p.expiration.max()) \
                    if len(p) else None
                return s, ds, p, k, lad, pp
            rows = []
            for s, ds, p, k, lad, pp in _parallel(one, list(new)):
                gp = dict(tuple(p.groupby('entry_date'))) if len(p) else {}
                gk = dict(tuple(k.groupby('date'))) if len(k) else {}
                for x in ds:
                    pre_re.setdefault(s, {})[x] = (gp.get(x, p.iloc[:0]), gk.get(x, k.iloc[:0]))
                if lad:
                    ladder.setdefault(s, {}).update(lad)
                if pp is not None:
                    bars.update({(c_, x): (o, h, l_, cl) for c_, x, o, h, l_, cl in
                                 pp[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
                if len(p):
                    rows.append(p.loc[(p.role == 'main') & (p.kind == 'C'), ['expiration', 'strike']].drop_duplicates().assign(symbol=s)[cols])
            frontier = pd.concat(rows) if rows else pd.DataFrame()
            cache['reentry_rounds'] += 1

    def cover_entry(d, rows, s):
        """Covered call at entry on underlying s: (rows, None) to trade, possibly moved up to the cost-basis floor,
        or (rows, why)."""
        lots, held = lots_free(s)
        sh = sleeve.real_shares(cj[s])
        c = ccs[s]
        c['entries'] += 1
        c['shares_first'] = sh if c['shares_first'] is None else c['shares_first']
        c['shares_max'] = max(c['shares_max'], sh)
        if lots - held <= 0:
            bump(s, 'no_shares')
            if lots <= 0:
                c['below_lot'] += 1
                why = f'{sh:,.0f} shares, below one contract (100 shares)'
                c['why'].append(why)
                return rows, f'{s}: {why}'
            why = f'no uncovered shares ({lots} round lot(s) of {s} held, {held} already covered)'
            c['why'].append(why)
            return rows, pre(s) + why
        if cfg.min_strike_vs_basis is None:
            return rows, None
        basis = sleeve.basis(cj[s], net=cfg.basis_mode == 'net_premium')
        floor = basis * (1 + cfg.min_strike_vs_basis)
        k0 = float(rows.strike.iloc[0])
        if not floor == floor or k0 >= floor - 1e-9:
            return rows, None
        what = f"strike {k0:g} below the {'net ' if cfg.basis_mode == 'net_premium' else ''}cost-basis floor " \
               f'{floor:.2f} (basis {basis:.2f})'
        lad = ladder.get(s, {}).get(d)
        alt = lad[lad.strike >= floor - 1e-9] if cfg.below_basis == 'next_strike' and lad is not None else None
        if alt is None or alt.empty:
            bump(s, 'skipped_basis')
            why = what + ('' if cfg.below_basis == 'skip' else ': no listed strike at or above it')
            c['why'].append(why)
            return rows, pre(s) + why
        a = alt.iloc[0]
        if (a.contract, d) not in bars:     # bars for the replacement contract, read once
            p2 = stores[s].paths([a.contract], d, a.expiration)
            bars.update({(c_, x): (o, h, l_, cl) for c_, x, o, h, l_, cl in
                         p2[['contract', 'd', 'open', 'high', 'low', 'close']].itertuples(index=False)})
        bump(s, 'raised')
        events.append({'date': d, 'type': 'strike raised', 'detail': f'{pre(s)}{what}: sold {a.contract} '
                       f'(Δ {a.delta:.2f}) instead of {rows.contract.iloc[0]} (Δ {rows.delta.iloc[0]:.2f})'})
        new = dict(contract=a.contract, strike=float(a.strike), px=float(a.close), volume=a.volume,
                   iv=float(a.iv), delta=float(a.delta))
        if len(rows) > 1:                   # collar: only the call moves up, the put stays
            rows = rows.copy()
            i = rows.index[rows.kind == 'C'][0]
            for k, v in new.items():
                rows.at[i, k] = v
            return rows, None
        return rows.assign(**new), None

    # -- margin-call policy and risk controls (off by default: none of this runs, the loop is today's)
    if cfg.maint_rate is not None and sleeve is not None and cfg.margin_model != 'cash':
        sleeve.rate_m = float(cfg.maint_rate)
    pol_on, warn_on = margin_policy_on(cfg), cfg.margin_warn_pct is not None
    dd_on, xcap_on = cfg.portfolio_dd_stop is not None, cfg.max_name_exposure is not None
    trail_on, scap_on = cfg.trailing_stop_pct is not None, cfg.max_sector_exposure is not None
    risk_on = pol_on or warn_on or dd_on or xcap_on or scap_on or trail_on or cfg.maint_rate is not None
    sec_hist, sec_used = {}, {}
    if scap_on:     # sector of every holding (a universe: every member) and every overlay underlying, as of each
        from . import data as _sdata    # entry session (data.sector_history: dated evidence, else the current value)
        sec_hist = _sdata.sector_history(list(sleeve.syms if sleeve is not None else []) + syms)

    def sector_at(x, d) -> tuple:
        """(sector, source, evidence date) of x on session d (data.sector_as_of); every source used is kept for
        data_quality."""
        r = _sdata.sector_as_of(sec_hist, x, d)
        sec_used.setdefault(x, {})[r[1]] = r[0]
        return r
    sector_of = lambda x, d: sector_at(x, d)[0]
    rk = {'calls': 0, 'call_closes': 0, 'warn': 0, 'warn_days': 0, 'warn_prev': False, 'peak': float(cfg.capital),
          'paused': False, 'since': 0, 'n': 0, 'stops': 0, 'stop_closes': 0, 'paused_days': 0, 'frozen0': False,
          'xcap': 0, 'xcut': 0, 'scap': 0, 'scut': 0, 'trail': 0, 'best': {}}

    def stock_now() -> tuple[float, float]:
        return (sleeve.value(), sleeve.requirement(maintenance=True)) if sleeve is not None else (0.0, 0.0)

    def risk_warn(d, equity, stock_maint, margin) -> None:
        """margin_warn_pct: a 'margin warning' event when headroom (equity - requirement) / equity is at or under
        the level on a day that is not a margin call (one event per streak; every such day counts)."""
        R, E = sum(margin.values()) + stock_maint, equity + cover_credit()
        on = E > 0 and R <= E * (1 + cfg.margin_buffer) and (E - R) / E <= cfg.margin_warn_pct and R > 0
        if on:
            rk['warn_days'] += 1
            if not rk['warn_prev']:
                rk['warn'] += 1
                if J is not None:
                    J.ev = {'requirement': R, 'options_requirement': sum(margin.values()),
                            'stock_maintenance': stock_maint, 'equity': equity, 'cover_credit': E - equity,
                            'headroom_pct': (E - R) / E, 'warn_level': cfg.margin_warn_pct}
                events.append({'date': d, 'type': 'margin warning', 'detail': f'headroom {(E - R) / E:.1%} of equity '
                               f'(requirement {R:,.0f}, equity {E:,.0f}) ≤ {cfg.margin_warn_pct:.0%}'})
        rk['warn_prev'] = on

    def risk_margin_call(d, equity, stock, stock_maint, margin) -> tuple[float, float]:
        """The margin check under margin_buffer / liquidation_order / liquidate_to; returns (stock, equity)."""
        nonlocal cash
        R, E = sum(margin.values()) + stock_maint, equity + cover_credit()
        if not (R > E * (1 + cfg.margin_buffer) and (open_pos or stock > 0)):
            return stock, equity
        rk['calls'] += 1
        if J is not None:
            J.ev = {'requirement': R, 'options_requirement': sum(margin.values()), 'stock_maintenance': stock_maint,
                    'equity': equity, 'cover_credit': E - equity, 'buffer': cfg.margin_buffer,
                    'action': cfg.margin_call, 'liquidation_order': cfg.liquidation_order,
                    'liquidate_to': cfg.liquidate_to,
                    'positions': {str(k): v for k, v in margin.items()}}
        events.append({'date': d, 'type': 'margin call', 'detail': f'requirement {R:,.0f} > equity {equity:,.0f}'
                       + (f' × (1 + buffer {cfg.margin_buffer:.0%})' if cfg.margin_buffer else '')})
        if sleeve is not None:
            sleeve.margin_calls += 1
        if cfg.margin_call != 'liquidate':
            return stock, equity
        u = 1.0 if cfg.liquidate_to is None else cfg.liquidate_to

        def short() -> float:       # requirement over the target; <= 0: done
            v, m = stock_now()
            return sum(margin.values()) + m - u * (cash + mv_of(open_pos) + v + cover_credit())

        def close_opt(pos) -> None:
            close(pos, d, pos_cost(pos.legs)[0], 'margin call liquidation', Sd[pos.sym])
            margin.pop(pos.pid)
            rk['call_closes'] += 1

        def pnl_opt(pos) -> float:
            return (pos.credit - pos_cost(pos.legs)[0]) * pos.qty * 100 - pos.entry_fees

        def sell_stock(j=None) -> None:
            nonlocal cash
            if sleeve is not None and short() > 0:
                cash = sleeve.liquidate_to(d, cash, sum(margin.values()), mv_of(open_pos) + cover_credit(), u, j)

        def options_by(key) -> None:
            for pos in sorted(open_pos, key=key):
                if short() <= 0:
                    break
                close_opt(pos)
        order = cfg.liquidation_order
        if order == 'stock_first':
            sell_stock()
            options_by(lambda x: -margin[x.pid])
        elif order == 'least_profitable':     # LEAN: every holding by unrealized P&L, worst first
            book = [(pnl_opt(x), 0, x.pid, x) for x in open_pos]
            if sleeve is not None:
                book += [(float(sleeve.shares[j] * sleeve.price[j] - sleeve.cost[j]), 1, j, j)
                         for j in np.where(sleeve.shares > 0)[0]]
            for _, kind, _, x in sorted(book, key=lambda t: (t[0], t[1], t[2])):
                if short() <= 0:
                    break
                if kind == 0:
                    close_opt(x)
                else:
                    sell_stock(int(x))
        else:   # largest_req (today's order) | options_first (options by P&L, worst first); then stock pro rata
            options_by((lambda x: -margin[x.pid]) if order == 'largest_req' else pnl_opt)
            sell_stock()
        stock = stock_now()[0]
        return stock, cash + mv_of(open_pos) + stock

    def risk_dd_stop(d, equity) -> float:
        """portfolio_dd_stop: drawdown from the peak above the stop -> close every option (scope 'all': sell the stock
        too and freeze rebalances), pause entries until dd_resume; the peak then restarts at that day's equity.
        Returns equity."""
        nonlocal cash
        rk['n'] += 1
        rk['peak'] = max(rk['peak'], equity)
        if rk['paused']:
            rk['paused_days'] += 1
            dd = (rk['peak'] - equity) / rk['peak'] if rk['peak'] > 0 else 0.0
            back = rk['n'] - rk['since'] >= int(cfg.dd_resume) if cfg.dd_resume >= 1 else dd < cfg.dd_resume
            if back:
                rk['paused'] = False
                rk['peak'] = equity
                if cfg.dd_stop_scope == 'all' and sleeve is not None:
                    sleeve.frozen = rk['frozen0']
                if J is not None:
                    J.ev = {'sessions_paused': rk['n'] - rk['since'], 'drawdown': dd, 'resume_rule': cfg.dd_resume,
                            'peak_reset_to': equity}
                events.append({'date': d, 'type': 'drawdown resume', 'detail': (
                    f"{rk['n'] - rk['since']} sessions after the stop" if cfg.dd_resume >= 1 else
                    f'drawdown {dd:.1%} < {cfg.dd_resume:.0%}') + f'; entries resume, peak reset to {equity:,.0f}'})
            return equity
        dd = (rk['peak'] - equity) / rk['peak'] if rk['peak'] > 0 else 0.0
        if dd <= cfg.portfolio_dd_stop:
            return equity
        n_opt = len(open_pos)
        for pos in list(open_pos):
            close(pos, d, pos_cost(pos.legs)[0], 'drawdown stop', Sd[pos.sym])
        rk['stop_closes'] += n_opt
        sold = 0.0
        if cfg.dd_stop_scope == 'all' and sleeve is not None:
            sold = sleeve.value()
            cash = sleeve.liquidate_to(d, cash, 0.0, 0.0, 0.0, None, reason='drawdown stop')
            rk['frozen0'], sleeve.frozen = sleeve.frozen, True
        rk['paused'], rk['since'], rk['since_d'] = True, rk['n'], d
        rk['stops'] += 1
        equity = cash + mv_of(open_pos) + stock_now()[0]
        if J is not None:
            J.ev = {'drawdown': dd, 'stop': cfg.portfolio_dd_stop, 'peak': rk['peak'], 'positions_closed': n_opt,
                    'stock_sold': sold, 'scope': cfg.dd_stop_scope, 'equity_after': equity,
                    'resume_rule': cfg.dd_resume}
        events.append({'date': d, 'type': 'drawdown stop', 'detail': f'drawdown {dd:.1%} > stop '
                       f'{cfg.portfolio_dd_stop:.0%} (peak {rk["peak"]:,.0f}): closed {n_opt} option position(s)'
                       + (f', sold ${sold:,.0f} of stock' if sold else '') + '; entries paused until ' + (
                           f'{int(cfg.dd_resume)} sessions pass' if cfg.dd_resume >= 1
                           else f'the drawdown is back under {cfg.dd_resume:.0%}')})
        return equity

    def risk_name_cap(d, s, legs, qty, equity) -> int:
        """max_name_exposure: stock value of s + short-put notional (strike x 100 x qty) on s, incl. this entry, at
        most max_name_exposure x equity; the entry is sized down (event 'exposure capped'), to 0 = skipped."""
        unit = sum(l.strike * 100 * stx.leg_n(l) for l in legs if l.kind == 'P' and l.side < 0)
        if unit <= 0 or qty <= 0:
            return qty
        held = 0.0
        if sleeve is not None and s in sleeve.syms:
            j = sleeve.syms.index(s)
            held = float(sleeve.shares[j] * np.nan_to_num(sleeve.price[j]))
        held += sum(l.strike * 100 * stx.leg_n(l) * x.qty for x in open_pos if x.sym == s for l in x.legs
                    if l.kind == 'P' and l.side < 0)
        n = max(math.floor((cfg.max_name_exposure * equity - held) / unit), 0)
        if n >= qty:
            return qty
        rk['xcap'] += 1
        rk['xcut'] += qty - n
        if J is not None:
            J.ev = {'symbol': s, 'held_exposure': held, 'unit_notional': unit, 'limit_pct': cfg.max_name_exposure,
                    'equity': equity, 'limit': cfg.max_name_exposure * equity, 'contracts_before': qty,
                    'contracts_after': n, 'formula': 'floor((limit_pct x equity - held) / unit)'}
        events.append({'date': d, 'type': 'exposure capped', 'detail': f'{s}: {qty} -> {n} contracts (stock + short '
                       f'puts {held:,.0f} + {unit:,.0f}/contract vs {cfg.max_name_exposure:.0%} of equity '
                       f'{equity:,.0f})'})
        return n

    def risk_sector_cap(d, s, legs, qty, equity) -> int:
        """max_sector_exposure: stock value + short-put notional (strike x 100 x qty) over every underlying in s's
        sector (sleeve holdings and open positions), incl. this entry, at most max_sector_exposure x equity; the entry
        is sized down (event 'sector capped'), to 0 = skipped."""
        unit = sum(l.strike * 100 * stx.leg_n(l) for l in legs if l.kind == 'P' and l.side < 0)
        if unit <= 0 or qty <= 0:
            return qty
        sec, sec_source, sec_ev = sector_at(s, d)
        by = {}
        if sleeve is not None:
            for j, x in enumerate(sleeve.syms):
                v = float(sleeve.shares[j] * np.nan_to_num(sleeve.price[j]))
                if v and sector_of(x, d) == sec:
                    by[x] = by.get(x, 0.0) + v
        for x in open_pos:
            if sector_of(x.sym, d) == sec:
                v = sum(l.strike * 100 * stx.leg_n(l) * x.qty for l in x.legs if l.kind == 'P' and l.side < 0)
                if v:
                    by[x.sym] = by.get(x.sym, 0.0) + v
        held = sum(by.values())
        n = max(math.floor((cfg.max_sector_exposure * equity - held) / unit), 0)
        if n >= qty:
            return qty
        rk['scap'] += 1
        rk['scut'] += qty - n
        if J is not None:
            J.ev = {'symbol': s, 'sector': sec, 'sector_source': sec_source, 'sector_as_of': d,
                    'sector_evidence_date': sec_ev,
                    'member_sectors': {x: list(sector_at(x, d)[:2]) for x in by},
                    'held_exposure': held, 'members': by, 'unit_notional': unit, 'limit_pct': cfg.max_sector_exposure,
                    'equity': equity, 'limit': cfg.max_sector_exposure * equity, 'contracts_before': qty,
                    'contracts_after': n}
        mem = ', '.join(f'{k} {v:,.0f}' for k, v in sorted(by.items())) or 'none'
        events.append({'date': d, 'type': 'sector capped', 'detail': f'{s} ({sec}): {qty} -> {n} contracts (stock + '
                       f'short puts {held:,.0f} [{mem}] + {unit:,.0f}/contract vs {cfg.max_sector_exposure:.0%} of '
                       f'equity {equity:,.0f})'})
        return n

    def risk_trailing(d) -> None:
        """trailing_stop_pct: close a position whose P&L per share (entry credit - cost to close) is this share of its
        entry premium below its best since entry (starting at 0, so it also stops a loss from the start). Checked
        only on sessions where every leg has a bar."""
        for pos in list(open_pos):
            if d <= pos.entry_date or any(l.bar is None for l in pos.legs):
                continue
            if ix is not None and ix.scanned(pos, d):     # [intraday] decided on today's minute bars
                continue
            cost = pos_cost(pos.legs)[0]
            pnl = pos.credit - cost
            best = max(rk['best'].get(pos.pid, 0.0), pnl)
            rk['best'][pos.pid] = best
            if best - pnl >= cfg.trailing_stop_pct * abs(pos.credit) > 0:
                close(pos, d, cost, 'trailing stop', Sd[pos.sym])
                rk['trail'] += 1
                if J is not None:
                    J.ev = {'symbol': pos.sym, 'pid': pos.pid, 'pnl_per_share': pnl, 'best_per_share': best,
                            'stop_pct': cfg.trailing_stop_pct, 'premium': abs(pos.credit), 'cost_to_close': cost}
                rk['best'].pop(pos.pid, None)
                events.append({'date': d, 'type': 'trailing stop', 'detail': f"{pre(pos.sym)}{' / '.join(l.contract for l in pos.legs)} "
                               f'x {pos.qty}: P&L {pnl:+.2f}/share vs best {best:+.2f} (stop {cfg.trailing_stop_pct:.0%} '
                               f'of premium {abs(pos.credit):.2f})'})

    if reenter:
        prefetch_reentries()
    ix = intraday.make(cfg, days, J, rk, covered, picks)    # [intraday] None in daily mode (fill_resolution)
    for d in days:
        Sd = {s: float(S_tab[s].get(d, np.nan)) for s in S_tab}
        rd = {s: (float(x.r.get(d, x.r.iloc[-1])) if len(x) else 0.0) for s, x in UL.items()}
        qd = {s: (float(x.q.get(d, 0.0)) if d in x.index else 0.0) for s, x in UL.items()}
        S, r = Sd[prim], rd[prim]
        n_rows0 = len(sleeve.rows) if sleeve is not None else 0
        # 0) equity sleeve: today's prices; holdings that stopped trading for good are sold at their last price
        if sleeve is not None:
            cash = sleeve.open(d, cash)
            if sleeve.mm_in:            # dividends swept to the money market
                mm += sleeve.mm_in
                mmf['dividends_in'] += sleeve.mm_in
            # covered call over an ex-date: an ITM call whose extrinsic value (at the previous close, marks not yet
            # updated) is below the dividend would likely be exercised early. Not modeled: counted and logged.
            for pos in (open_pos if covered else []):
                dps, sp = sleeve.div_per_share(cj[pos.sym]), S_prev.get(pos.sym, math.nan)
                if not (dps > 0 and sp == sp):
                    continue
                l = pos.legs[0]
                ext = l.mark - max(sp - l.strike, 0.0)
                if sp > l.strike and ext < dps:
                    bump(pos.sym, 'early_risk')
                    events.append({'date': d, 'type': 'early assignment risk', 'detail':
                                   f'{l.contract} ITM before the ex-date (close {sp:.2f}, extrinsic {ext:.2f} < '
                                   f'dividend {dps:.2f}/share): ' + ('outside the early-assignment rule (DTE or '
                                                                      'ITM threshold), shares kept' if early_on else
                                                                      'early exercise not modeled, shares kept')})
        # 0b) split_handling 'roll': a position open over a split's ex-date becomes its successor contracts (§4i)
        for pos in (list(open_pos) if split_on else []):
            roll_split(pos, d)
        # 1) mark open legs; refresh each traded leg's IV from its close (one vectorized solve per day)
        traded = []
        for pos in open_pos:
            for l in pos.legs:
                l.bar = bars.get((l.contract, d))
                if l.bar is not None:
                    l.mark = l.bar[3]
                    if J is not None:
                        J.last_bar[id(l)] = d
                    if Sd[pos.sym] == Sd[pos.sym]:
                        traded.append((l, T_of(pos, d, l), pos.sym))
                else:
                    l.stale += 1
                    qs['missing_leg_days'] += qmode and d < pos.expiration   # not the settlement session
        if traded:
            ivs = bs.implied_vol([l.mark / l.mult for l, _, _ in traded], [l.kind == 'C' for l, _, _ in traded],
                                 [Sd[s] for _, _, s in traded], [l.strike for l, _, _ in traded],
                                 [t for _, t, _ in traded], [r_at(d, t, rd[s]) for _, t, s in traded],
                                 [qd[s] for _, _, s in traded])
            for (l, _, _), iv in zip(traded, ivs):
                l.iv = float(iv) if iv == iv else l.iv
            if qmode:   # quotes: the vendor's IV of the day where it has one (pm_grid, model marks, roll delta)
                for l, _, s_ in traded:
                    x = qbook[s_].ba.get((l.contract, d)) if s_ in qbook else None
                    if x is not None and x[2] == x[2] and x[2] > 0:
                        l.iv = x[2]
            if am_on:   # binomial model marks: remember each traded leg's last observation (solved lazily)
                for l, t, s in traded:
                    am_obs[id(l)] = (l.mark / l.mult, Sd[s], t, r_at(d, t, rd[s]), qd[s], d, s)
        if am_on:
            for pos in open_pos:
                if Sd[pos.sym] == Sd[pos.sym]:
                    for l in pos.legs:
                        if l.bar is None:
                            am_mark(pos, l, d)
        elif cfg.mark_missing == 'model':
            for pos in open_pos:
                Sx = Sd[pos.sym]
                if Sx != Sx:
                    continue
                for l in pos.legs:
                    if l.bar is None:
                        l.mark = float(bs.price(l.kind == 'C', Sx, l.strike, T_of(pos, d, l),
                                                r_at(d, T_of(pos, d, l), rd[pos.sym]), qd[pos.sym], l.iv)) * l.mult
        for pos in open_pos:            # calendar: no leg marked below intrinsic (asynchronous thin bars)
            if stx.is_calendar(pos.legs):
                stx.floor_intrinsic(pos.legs, Sd[pos.sym])
        if box_on:                      # box_pricing 'rate': every open box marked at width x e^(-r_box T)
            for pos in open_pos:
                box_price(pos.legs, d, pos.sym, T_of(pos, d))
        # 2) exits (each position at its own underlying's close)
        for pos in list(open_pos):
            if d <= pos.entry_date:
                continue
            Sx, rx, qx, s = Sd[pos.sym], rd[pos.sym], qd[pos.sym], pos.sym
            if d >= pos.expiration:
                if stx.is_calendar(pos.legs):   # calendar: near leg at intrinsic, the far leg sold at its mark
                    cost, gross = stx.near_expiry_cost(pos.legs, Sx)
                    close(pos, d, cost, 'near expiry', Sx, gross=gross)
                    continue
                K = pos.legs[0].strike
                lp = stx.collar_put(pos.legs) if covered else None
                f = stx.split_factor(UL[s], pos.entry_date, d) if lp is not None else 1.0
                if f != 1.0:    # collar across a split: the old contract settles at intrinsic vs close x split factor
                    unit = sum(-l.side * _intrinsic(l.kind, l.strike, Sx * f) for l in pos.legs)
                    close(pos, d, unit, 'settled (split)', Sx, settle=True)
                    events.append({'date': d, 'type': 'collar split', 'detail': f'{s}: {pos.legs[0].contract} / '
                                   f'{lp.contract} spanned a {f:.4g}:1 split: settled at intrinsic against close '
                                   f'{Sx:.2f} x {f:.4g} = {Sx * f:.2f} ({-unit * pos.qty * 100:+,.0f})'})
                    continue
                if lp is not None and Sx < lp.strike:   # collar: the long put finishes in the money
                    colx['puts_itm'] += 1
                    colx['put_payoff'] += (lp.strike - Sx) * 100 * pos.qty
                if covered and Sx > K:  # assigned: covered contracts deliver shares at K, the rest settle at intrinsic
                    n_unc = uncovered().get(pos.pid, pos.qty)
                    n_cov = pos.qty - n_unc
                    mu = pos.legs[0].mult       # 1 unless rolled into an adjusted root (split_handling 'roll')
                    close(pos, d, (Sx - K) * mu * n_unc / pos.qty, 'called away' if n_cov else 'expired (intrinsic)',
                          Sx, settle=True, assigned=n_cov)
                    if n_cov:
                        basis = sleeve.basis(cj[s])
                        cash = sleeve.call_away(d, cj[s], n_cov * 100 * mu, K, cash, rebuy=cfg.called_away != 'cash')
                        bump(s, 'assigned')
                        bump(s, 'shares_called', n_cov * 100)
                        if J is not None:
                            J.ev = {'symbol': s, 'pid': pos.pid, 'strike': K, 'close': Sx, 'contracts': n_cov,
                                    'shares': n_cov * 100 * mu, 'cost_basis': basis, 'rebuy': cfg.called_away}
                        events.append({'date': d, 'type': 'called away', 'detail':
                                       f'{n_cov * 100:,} {s} shares delivered at {K:g} (close {Sx:.2f}): '
                                       f'+${n_cov * 100 * K:,.0f} cash; cost basis {basis:.2f}/share, stock P&L '
                                       f'{(K - basis) * n_cov * 100:+,.0f}; ' + (
                                           'rebuy at the next close' + (' from free cash' if cfg.called_away == 'rebuy'
                                                                         else ' (may borrow)')
                                           if cfg.called_away != 'cash'
                                           else 'proceeds stay in cash')})
                    continue
                if lp is not None and Sx < lp.strike and cfg.collar_put_exercise == 'sell_shares' \
                        and sleeve.can_deliver(cj[s]):
                    # collar put exercised: covered units deliver 100 shares each at the put strike (the option's
                    # exit cost is 0 for them), uncovered ones settle at intrinsic
                    n_unc = uncovered().get(pos.pid, pos.qty)
                    n_cov = pos.qty - n_unc
                    unit = sum(-l.side * _intrinsic(l.kind, l.strike, Sx) for l in pos.legs)
                    close(pos, d, unit * n_unc / pos.qty, 'put exercised' if n_cov else 'expired (intrinsic)', Sx,
                          settle=True)
                    if n_cov:
                        cash = sleeve.call_away(d, cj[s], n_cov * 100, lp.strike, cash,
                                                rebuy=cfg.called_away != 'cash', reason='put exercised')
                        colx['exercised'] += 1
                        colx['shares_sold'] += n_cov * 100
                        events.append({'date': d, 'type': 'put exercised', 'detail':
                                       f'{n_cov * 100:,} {s} shares sold at the collar put strike {lp.strike:g} (close '
                                       f'{Sx:.2f}): +${n_cov * 100 * lp.strike:,.0f} cash; ' + (
                                           'rebuy at the next close' if cfg.called_away != 'cash'
                                           else 'proceeds stay in cash')})
                    continue
                if put_hold and Sx < K and sleeve.can_deliver(cj[s]):
                    # assigned: 100 shares per contract delivered into the holding at K, paid from cash; the option's
                    # exit cost is 0 (its P&L is the credit), the shares carry the loss from K to the close
                    n = pos.qty * 100 if pos.legs[0].mult == 1 else pos.qty * 100 * pos.legs[0].mult
                    close(pos, d, 0.0, 'put assigned', Sx, settle=True, assigned=pos.qty)
                    cash = sleeve.assign_put(d, cj[s], n, K, cash)
                    puts['assigned'] += 1
                    puts['shares'] += n
                    puts['cash'] += n * K
                    if J is not None:
                        J.ev = {'symbol': s, 'pid': pos.pid, 'strike': K, 'close': Sx, 'contracts': pos.qty,
                                'shares': n, 'cash': -n * K, 'rule': 'raw close below the strike at expiry'}
                    events.append({'date': d, 'type': 'put assigned', 'detail':
                                   f'{n:,} {s} shares delivered at {K:g} (close {Sx:.2f}): -${n * K:,.0f} cash, '
                                   f'held ({sleeve.real_shares(cj[s]):,.0f} {s} shares now)'})
                    continue
                if qmode and s in qbook:    # quotes: AM monthlies settle on the morning's value, SPXW on the close
                    if any(quotes.is_am(l.contract) for l in pos.legs):
                        Sx, how, src_ = qbook[s].am_settle(d)
                        qs['am'] += 1
                        if how != 'SET':
                            qs['am_proxy'] += 1
                            qs['am_fallback_dates'].add(d)
                        qam[pos.pid] = (Sx, how, src_)
                        if J is not None:
                            J.ev = {'symbol': s, 'pid': pos.pid, 'settlement_value': Sx, 'how': how,
                                    'source': {'table': 'lake.silver.index_prices', 'symbol': src_[0],
                                               'trade_date': src_[1], 'field': src_[2]},
                                    'fallback': how != 'SET', 'close': Sd[s]}
                        events.append({'date': d, 'type': 'AM settlement', 'detail': f"{' / '.join(l.contract for l in pos.legs)}"
                                       f' x {pos.qty}: settled against '
                                       + (f'SET {Sx:.2f}' if how == 'SET' else
                                          f'SPX {how} {Sx:.2f} (fallback: Cboe has no SET for {d:%Y-%m-%d})')
                                       + f' (close {Sd[s]:.2f})'})
                    else:
                        qs['pm'] += 1
                cost = sum(-l.side * _intrinsic(l.kind, l.strike, Sx) * l.mult for l in pos.legs)
                close(pos, d, cost, 'expired worthless' if cost == 0 else 'expired (intrinsic)', Sx, settle=True)
                qam.pop(pos.pid, None)
                continue
            cost, was = pos_cost(pos.legs)
            if was:
                clamped.add((pos.pid, d))
            qx_ = qcost(pos, d) if qmode else None
            if qx_ is not None:             # quotes: exits trigger and fill on the executable cost (ask / bid)
                cost = qx_[0]
            prem = stx.tp_basis(pos.legs) if covered and len(pos.legs) > 1 else abs(pos.credit)   # collar: the call's
            tp = cfg.take_profit_pct / 100 if cfg.take_profit_pct else None
            sl = cfg.stop_loss_pct / 100 if cfg.stop_loss_pct else None
            hit = None
            if (tp or sl) and cfg.trigger == 'intraday':
                if len(pos.legs) == 1:      # the option's own daily range
                    l = pos.legs[0]
                    hi_, lo_ = (l.bar[1], l.bar[2]) if l.bar else (l.mark, l.mark)
                    op_ = l.bar[0] if l.bar and l.bar[0] == l.bar[0] else l.mark
                    worst, best = -l.side * (hi_ if l.side < 0 else lo_), -l.side * (lo_ if l.side < 0 else hi_)
                    at_open = -l.side * op_
                else:
                    # Legs' highs/lows don't happen together: reprice the whole position at the underlying's
                    # high, low and open (BS at each leg's IV), anchored to the market close cost.
                    ux = UL[s]
                    U = ux.loc[d] if d in ux.index else None
                    pts = [U.high, U.low, U.open] if U is not None else [Sx, Sx, Sx]
                    pts = [p if p == p else Sx for p in pts]
                    model = _model_cost(pos.legs, pts + [Sx], T_of(pos, d), r_at(d, T_of(pos, d), rx), qx)
                    lo_b, hi_b = cost_bounds(pos.legs)
                    path = np.clip(cost + model[:3] - model[3], lo_b, hi_b)
                    worst, best, at_open = max(path[0], path[1], cost), min(path[0], path[1], cost), path[2]
                if sl and pos.credit - worst <= -sl * prem:
                    hit = ('stop loss', max(pos.credit + sl * prem, at_open))
                elif tp and pos.credit - best >= tp * prem:
                    hit = ('take profit', min(pos.credit - tp * prem, at_open))
            elif tp or sl:
                if sl and pos.credit - cost <= -sl * prem:
                    hit = ('stop loss', cost)
                elif tp and pos.credit - cost >= tp * prem:
                    hit = ('take profit', cost)
            if ix is not None:      # [intraday] intraday_triggers: the minute-bar TP/SL/trailing scan decides the day
                hit = ix.triggers(pos, d, hit, tp, sl, sidx)
            if hit is None and pos.exit_pending:    # an exit the volume cap cut short: retry at this close
                hit = (pos.exit_pending, cost)
            q_gap = qmode and qx_ is None           # quotes: no quote for a leg today -> no roll, exits wait
            if hit is None and roll_on and not q_gap:   # after TP/SL, before the time and breach exits
                hit = try_roll(pos, d, cost)
                if hit == 'rolled':
                    continue
            if hit is None and sroll_on and not q_gap:  # roll (same strike): the same place in the order
                hit = try_sroll(pos, d, cost)
                if hit == 'rolled':
                    continue
            if hit is None:
                if cfg.exit_sessions_before_expiry > 0 and sidx.get(d, 0) >= pos.exit_idx:
                    hit = (f'{cfg.exit_sessions_before_expiry} session(s) before expiry', cost)
                elif cfg.exit_at_dte is not None and (pos.expiration - d).days <= cfg.exit_at_dte:
                    hit = (f'DTE <= {cfg.exit_at_dte}', cost)
                elif cfg.max_hold_days and (d - pos.entry_date).days >= cfg.max_hold_days:
                    hit = (f'held {cfg.max_hold_days} days', cost)
                elif cfg.exit_on_breach and any(
                        l.side < 0 and ((l.kind == 'P' and Sx < l.strike) or (l.kind == 'C' and Sx > l.strike))
                        for l in pos.legs):
                    hit = ('short strike breached', cost)
            if ix is not None and hit:      # [intraday] a date-scheduled exit fills at exit_time's minute bar
                hit = ix.scheduled(pos, d, hit, sidx)
            if hit and q_gap:               # quotes: no quote for a leg today: exit at the next quoted session
                pos.exit_pending = hit[0]
                qs['exit_deferred'] += 1
                miss = [l.contract for l in pos.legs if (l.contract, d) not in qbook[s].ba]
                if J is not None:
                    J.ev = {'symbol': s, 'pid': pos.pid, 'exit': hit[0], 'no_quote': miss}
                events.append({'date': d, 'type': 'exit deferred (no quote)', 'detail': f"{pre(s)}{hit[0]}: no quote for "
                               f"{', '.join(miss)} on {pd.Timestamp(d).date()}; exits at the next quoted session"})
                hit = None
            if hit and cfg.max_volume_pct is not None:
                # volume cap: fill at most max_volume_pct of the thinnest leg's bar volume today; the rest stays open
                v = min(vol_of(l.contract, d, s) for l in pos.legs)
                n = min(pos.qty, vol_cap([vol_of(l.contract, d, s) for l in pos.legs], [stx.leg_n(l) for l in pos.legs]))
                if n < pos.qty:
                    what = f'{s}: {hit[0]} filled {n} of {pos.qty} contracts ({cfg.max_volume_pct:.0%} of {v:,.0f} ' \
                           f"traded{'' if all(l.bar is not None for l in pos.legs) else ', no bar'}); " \
                           f'{pos.qty - n} retry at the next close'
                    pos.exit_pending = hit[0]
                    if n == 0:
                        fills['deferred'] += 1
                        events.append({'date': d, 'type': 'exit deferred', 'detail': what})
                        hit = None
                    else:
                        fills['partial'] += 1
                        events.append({'date': d, 'type': 'partial exit', 'detail': what})
                        close(split_off(pos, n), d, hit[1], hit[0], Sx, keep=True, gross=hit[2] if len(hit) > 2 else None)
                        hit = None
            if hit:
                close(pos, d, hit[1], hit[0], Sx, gross=hit[2] if len(hit) > 2 else None)   # [intraday] gross
        # 2b) early assignment (early_assignment 'rule'): a short single-leg option still open at this close, within
        #     early_assign_dte sessions of expiry and ITM by >= early_assign_itm x K, whose extrinsic value (today's
        #     close - intrinsic) is below the holder's reason to exercise now: the dividend going ex the next session
        #     (calls) or the carry K x r x days to expiry / 365 (puts). Assigned at today's raw close like at expiry.
        for pos in (list(open_pos) if early_on else []):
            l, s = pos.legs[0], pos.sym
            Sx = Sd[s]
            if len(pos.legs) != 1 or l.side > 0 or d <= pos.entry_date or d >= pos.expiration or l.bar is None \
                    or Sx != Sx or l.mult != 1:      # an adjusted root (rolled over a split) is assigned at expiry
                continue
            left = pos.exit_idx + cfg.exit_sessions_before_expiry - sidx.get(d, 0)     # sessions to expiration
            K = l.strike
            itm = K - Sx if l.kind == 'P' else Sx - K
            if left > cfg.early_assign_dte or itm < cfg.early_assign_itm * K:
                continue
            ext, days_left = l.mark - itm, (pos.expiration - d).days
            if l.kind == 'C':
                thr = next_div(s)
                if not (thr > 0 and ext < thr):
                    continue
                why = f'extrinsic {ext:.2f} < dividend {thr:.2f} going ex next session'
            else:
                rr = r_at(d, T_of(pos, d), rd[s])
                thr = K * rr * days_left / 365
                if not ext < thr:
                    continue
                why = f'extrinsic {ext:.2f} < carry {thr:.2f} (K × r {rr:.2%} × {days_left}d / 365)'
            early['n'] += 1
            early['days'] += days_left
            head = f'{l.contract} x {pos.qty}: {left} session(s) to expiry, {itm / K:.1%} ITM (close {Sx:.2f}), {why}: '
            if covered:
                n_unc = uncovered().get(pos.pid, pos.qty)
                n_cov = pos.qty - n_unc
                close(pos, d, itm * n_unc / pos.qty, 'early assignment', Sx, settle=True, assigned=n_cov, count=False)
                if n_cov:
                    cash = sleeve.call_away(d, cj[s], n_cov * 100, K, cash, rebuy=cfg.called_away != 'cash')
                    bump(s, 'assigned')
                    bump(s, 'shares_called', n_cov * 100)
                head += f'{n_cov * 100:,} {s} shares called away at {K:g} (+${n_cov * 100 * K:,.0f})' + (
                    f', {n_unc} uncovered settled at intrinsic' if n_unc else '')
            elif put_hold and l.kind == 'P' and sleeve.can_deliver(cj[s]):
                n = pos.qty * 100
                close(pos, d, 0.0, 'early assignment', Sx, settle=True, assigned=pos.qty, count=False)
                cash = sleeve.assign_put(d, cj[s], n, K, cash)
                puts['assigned'] += 1
                puts['shares'] += n
                puts['cash'] += n * K
                head += f'{n:,} {s} shares delivered at {K:g} (-${n * K:,.0f} cash), held'
            else:
                close(pos, d, itm, 'early assignment', Sx, settle=True, count=False)
                head += f'settled at intrinsic {itm:.2f}'
            if J is not None:
                J.ev = {'symbol': s, 'pid': pos.pid, 'contract': l.contract, 'strike': K, 'close': Sx,
                        'sessions_left': left, 'itm': itm, 'itm_pct': itm / K, 'extrinsic': ext, 'threshold': thr,
                        'option_close': l.mark, 'rule': why}
            events.append({'date': d, 'type': 'early assignment', 'detail': head})
        if trail_on:                    # 2c) trailing stop on each position's option P&L
            risk_trailing(d)
        # 3) interest, equity, margin (with a sleeve: stock value joins equity, its maintenance requirement the check)
        #    the money-market balance earns the 1M T-bill whatever interest_on_cash says; the rest of cash follows it
        if sleeve is None:
            if cfg.interest_on_cash and cash - mm > 0:
                x_ = (cash - mm) * r / 252
                if J is not None:
                    J.add(d, 'interest', x_, reason='cash interest', price=r,
                          rule=f'{_jm(cash - mm)} x {r:.4%} / 252 = {_jm(x_)}',
                          evidence={'balance': cash - mm, 'rate': r, 'days_basis': 252},
                          source=J.src('lake.rates_daily', {'trade_date': d}, 'short_rate', r,
                                       note='as of the session (ASOF join on the underlying)'))
                cash += x_
            stock = stock_maint = 0.0
        else:
            cash = sleeve.interest(d, cash - mm) + mm
            stock, stock_maint = sleeve.value(), sleeve.requirement(maintenance=True)
        if mm > 0:
            x = mm * (sleeve.rate() if sleeve is not None else r) / 252
            mm += x
            cash += x
            if J is not None:
                rr_ = sleeve.rate() if sleeve is not None else r
                J.add(d, 'interest', x, reason='money-market interest', price=rr_,
                      rule=f'{_jm(mm - x)} x {rr_:.4%} / 252 = {_jm(x)}',
                      evidence={'balance': mm - x, 'rate': rr_, 'days_basis': 252},
                      source=J.src('lake.rates_daily', {'trade_date': d}, 'short_rate', rr_))
            mmf['interest'] += x
        mv = mv_of(open_pos)
        equity = cash + mv + stock
        unc = uncovered()
        margin = {pos.pid: req(pos, d, unc) for pos in open_pos}
        if warn_on:
            risk_warn(d, equity, stock_maint, margin)
        if pol_on:                      # margin_buffer / liquidation_order / liquidate_to
            stock, equity = risk_margin_call(d, equity, stock, stock_maint, margin)
            mv = mv_of(open_pos)
        elif sum(margin.values()) + stock_maint > equity + cover_credit() and (open_pos or stock > 0):
            rk['calls'] += 1
            if J is not None:
                J.ev = {'requirement': sum(margin.values()) + stock_maint, 'options_requirement': sum(margin.values()),
                        'stock_maintenance': stock_maint, 'equity': equity, 'cover_credit': cover_credit(),
                        'action': cfg.margin_call, 'positions': {str(k): v for k, v in margin.items()}}
            events.append({'date': d, 'type': 'margin call', 'detail': f'requirement '
                           f'{sum(margin.values()) + stock_maint:,.0f} > equity {equity:,.0f}'})
            if sleeve is not None:
                sleeve.margin_calls += 1
            if cfg.margin_call == 'liquidate':
                for pos in sorted(open_pos, key=lambda x: -margin[x.pid]):
                    if sum(margin.values()) + stock_maint <= cash + mv_of(open_pos) + stock + cover_credit():
                        break
                    close(pos, d, pos_cost(pos.legs)[0], 'margin call liquidation', Sd[pos.sym])
                    margin.pop(pos.pid)
                if sleeve is not None:      # then stock, pro rata, down to the maintenance requirement
                    cash = sleeve.liquidate(d, cash, sum(margin.values()), mv_of(open_pos) + cover_credit())
                    stock = sleeve.value()
                mv = mv_of(open_pos)
                equity = cash + mv + stock
        peak = max(peak, equity)
        if dd_on:                       # portfolio drawdown stop: flatten, pause entries
            equity = risk_dd_stop(d, equity)
            mv, stock = mv_of(open_pos), stock_now()[0]
        # 3b) equity sleeve: initial buy, scheduled or drift rebalance (before entries, so sizing sees the new stock)
        stock_init = 0.0
        if lots_on:                     # rebalances keep 100 x the open calls of each holding
            sleeve.keep[:] = 0.0
            for x in open_pos:
                sleeve.keep[cj[x.sym]] += 100 * x.qty
        if sleeve is not None:          # the money-market balance is never invested in stock
            sleeve.retry_today = d in cc_days
            cash = sleeve.rebalance(d, cash - mm, equity - mm, mm) + mm
            if sleeve.mm_spent:         # a buy-back from free cash drew on the money market
                mm -= sleeve.mm_spent
                mmf['to_rebuys'] += sleeve.mm_spent
            stock = sleeve.value()
            equity = cash + mv + stock
            stock_init = sleeve.requirement()
        # 3c) cc_round_lots: complete each covered holding's round lot from free cash (cash incl. the money-market
        #     balance, spent last), cheapest first, before the calls are sized
        if lots_on and d in lot_days and cash > 0:
            before = cash
            cash = sleeve.round_lots(d, cash, [cj[s] for s in syms])
            spent = before - cash
            if spent > before - mm + 1e-9:     # the plain cash ran out: the rest came from the money market
                take = min(spent - max(before - mm, 0.0), mm)
                mm -= take
                mmf['to_lots'] += take
            if spent:
                stock = sleeve.value()
                equity = cash + mv + stock
                stock_init = sleeve.requirement()
        # 4) entries (covered calls on several holdings: one entry per underlying, in `stores` order)
        if J is not None and d in j_skips:
            for s_, why_ in j_skips.pop(d):
                J.decision(d, 'entry skipped', why_, {'stage': 'selection', 'why': why_}, symbol=s_)
        groups = []
        if d in entries:
            allrows = entries[d]
            groups = [(s, rows, False) for s, rows in
                      (allrows.groupby('symbol', sort=False) if multi else [(prim, allrows)])]
        if reenter and sleeve.rebought_today and d not in cc_days:
            groups += reentry_groups(d)     # a holding bought back today sells a new call at today's close
        if roll_q:                          # rolls first: each replaces a position closed today (max_open unchanged)
            groups = [(q['sym'], q['rows'], False, q) for q in roll_q] + groups
            roll_q.clear()
        if groups:
            for s, rows, re_, *rq in groups:
                Sx, rx, qx = Sd[s], rd[s], qd[s]
                rl = rq[0] if rq else None  # roll_on: the roll this entry completes
                why = None
                why_sz, ev_sz = None, None  # vix_steps / after_loss: why the size is 0, and the sizing evidence
                sz = None                   # journal: the sizing numbers of this entry
                if rl is not None:          # a roll bypasses max_open and dd_pause_pct
                    pass
                elif cfg.max_open is not None and len(open_pos) >= cfg.max_open:
                    why = f'max open positions ({cfg.max_open})'
                elif cfg.dd_pause_pct is not None and (peak - equity) / peak * 100 > cfg.dd_pause_pct:
                    why = f'drawdown {(peak - equity) / peak:.1%} > pause level {cfg.dd_pause_pct:.0f}%'
                elif rk['paused']:
                    why = f"drawdown stop: entries paused since {rk['since_d']:%Y-%m-%d}"
                if why is None and covered:
                    rows, why = cover_entry(d, rows, s)
                elif why is not None:
                    if covered:
                        ccs[s]['why'].append(why)
                    why = pre(s) + why
                if why is None:
                    legs = [Leg(x.contract, x.kind, int(x.side), x.role, float(x.strike), float(x.px), _leg_mark(x),
                                _leg_iv(x)) for x in rows.itertuples()]
                    exp = rows.expiration.iloc[0]
                    if rows.expiration.nunique() > 1:      # calendar: the far leg's extra days
                        stx.set_xdays(legs, rows.expiration, exp)
                    if ix is not None and rl is None and not re_:   # [intraday] fill at entry_time's minute bar
                        ix.entry_fill(legs, d)
                    T = max((exp - d).days, 0.5) / 365.0
                    box_r = box_rt = math.nan
                    if box_on:          # box_pricing 'rate': fill every leg at its model price (stx.box_model)
                        box_r, box_rt = box_price(legs, d, s, T)
                        for l, x in zip(legs, rows.itertuples()):
                            if l.model is not None:
                                l.entry_px = l.mark
                                l.model['bar_close'] = float(x.px)
                    credit = sum(-l.side * l.entry_px for l in legs)
                    m_unit = 0.0 if covered else margin_unit(legs, Sx, T, rx, qx, cfg, s)  # covered: the shares secure it
                    sized = equity - mm             # % sizing leaves the money-market balance out
                    if covered:                     # one call per free round lot; fixed sizing caps it
                        lots, held = lots_free(s)
                        qty = lots - held if cfg.sizing != 'fixed' else min(int(cfg.fixed_qty), lots - held)
                    elif cfg.sizing == 'fixed':
                        qty = int(cfg.fixed_qty)
                    elif cfg.sizing == 'risk_pct':
                        risk = max_loss_at_expiry(legs, credit, Sx)
                        risk = _stress(legs, Sx, T, rx, qx, cfg.pm_move) if risk is None else risk
                        qty = math.floor(cfg.risk_pct * sized / risk) if risk > 0 else 0
                    else:   # with a sleeve: a share of the margin excess the stock leaves (equity - stock initial req)
                        bp = cfg.bp_pct * bp_share(d, s)
                        base_ = sized - (stock_init if cfg.bp_base == 'excess' else 0.0)
                        qty = math.floor(bp * base_ / m_unit) \
                            if m_unit > 0 and math.isfinite(m_unit) else 0
                        if (vix_on or al_on) and rl is None and m_unit > 0 and math.isfinite(m_unit):
                            qty, why_sz, ev_sz = size_ext(d, s, sized, stock_init, m_unit, bp, margin)
                    qty = max(qty, 0)
                    if J is not None:
                        sz = {'symbol': s, 'sizing': cfg.sizing, 'equity': equity, 'money_market': mm, 'sized_on': sized,
                              'stock_initial_requirement': stock_init, 'requirement_per_unit': m_unit,
                              'bp_pct': cfg.bp_pct, 'bp_share': bp_share(d, s) if cfg.sizing == 'bp_pct' else None,
                              'qty_sized': qty, 'margin_used_before': sum(margin.values()), 'bp_base': cfg.bp_base}
                        if ev_sz:
                            sz['ext_sizing'] = ev_sz
                        if rl is not None and chain_on:
                            sz.update(chain=rl['chain'], leg_no=rl['n'])
                    same = rl is not None and (cfg.roll_qty == 'same' or rl.get('sroll', False))
                    if same:                        # the closed position's contracts (covered: up to the free lots)
                        qty = min(rl['qty'], qty) if covered else rl['qty']
                    pool_qty = min(rl['pool'], qty) if same else 0
                    if cfg.premium == 'pool' and m_unit > 0 and math.isfinite(m_unit) and not same:
                        held = sum(margin[x.pid] / x.qty * x.pool_qty for x in open_pos if x.pool_qty)
                        pool_qty = max(math.floor((mm - held) / m_unit), 0)
                        qty += pool_qty
                    if cfg.max_contracts:
                        qty = min(qty, int(cfg.max_contracts))
                    room = cfg.max_bp_util * equity - sum(margin.values()) - stock_init
                    if cfg.bp_base == 'equity':     # options' own share of equity, and stock + options <= equity
                        room = min(cfg.max_bp_util * equity - sum(margin.values()),
                                   equity - sum(margin.values()) - stock_init)
                    cap = math.floor(room / m_unit) if m_unit > 0 and math.isfinite(m_unit) else qty
                    if J is not None:
                        sz.update({'pool_qty': pool_qty, 'max_contracts': cfg.max_contracts, 'qty_before_caps': qty,
                                   'max_bp_util': cfg.max_bp_util, 'room': room, 'bp_cap_contracts': cap})
                    if qty > cap:
                        if J is not None:
                            J.ev = dict(sz, contracts_before=qty, contracts_after=max(cap, 0))
                        events.append({'date': d, 'type': 'size capped', 'detail': f'{pre(s)}{qty} -> {max(cap, 0)} '
                                       f'contracts (buying-power use limit {cfg.max_bp_util:.0%})'})
                        qty = cap
                        if rl is not None and rl.get('sroll') and qty > 0:     # roll what fits; the rest stays closed
                            xs['partial'] += 1
                            if J is not None:
                                J.ev = {'symbol': s, 'chain': rl['chain'], 'leg_no': rl['n'], 'qty_bought_back': rl['qty'],
                                        'qty_rolled': qty, 'room': room, 'requirement_per_unit': m_unit}
                            events.append({'date': d, 'type': 'roll partial', 'detail': f"{pre(s)}roll {rl['n']} of "
                                           f"#{rl['chain']}: {qty} of {rl['qty']} contracts rolled (margin cap "
                                           f'{cfg.max_bp_util:.0%}); the other {rl["qty"] - qty} stay closed'})
                    if xcap_on and qty > 0:     # max_name_exposure: stock + short puts per underlying
                        qty = risk_name_cap(d, s, legs, qty, equity)
                    if scap_on and qty > 0:     # max_sector_exposure: the same over the entry's sector
                        qty = risk_sector_cap(d, s, legs, qty, equity)
                    vcap = None
                    if cfg.max_volume_pct is not None and qty > 0:     # at most this share of the thinnest leg
                        # the thinnest leg's volume per unit (a ratio leg trades |side| contracts per unit)
                        vmin = float(min(float(v) / stx.leg_n(l) for v, l in zip(rows.volume, legs)))
                        vcap = max(vol_cap([float(v) for v in rows.volume], [stx.leg_n(l) for l in legs]), 0)
                        if qty > vcap:
                            fills['capped'] += qty - vcap
                            fills['capped_entries'] += 1
                            if J is not None:
                                J.ev = {'symbol': s, 'contracts_before': qty, 'contracts_after': vcap,
                                        'max_volume_pct': cfg.max_volume_pct, 'thinnest_volume_per_unit': vmin,
                                        'leg_volumes': {l.contract: float(v) for v, l in zip(rows.volume, legs)},
                                        'source': J.src(OPT_TABLE_, {'contracts': list(rows.contract), 'session_date': d},
                                                        'volume', [float(v) for v in rows.volume])}
                            events.append({'date': d, 'type': 'volume capped', 'detail': f'{s}: capped {qty} -> '
                                           f'{vcap} contracts ({cfg.max_volume_pct:.0%} of {vmin:,.0f} traded)'})
                            qty = vcap
                    pool_qty = max(min(pool_qty, qty), 0)
                    if qty <= 0 and why_sz:
                        why = why_sz
                    elif qty <= 0:
                        why = f'{pre(s)}size 0 (equity {equity:,.0f}, requirement {m_unit:,.0f}/unit)' \
                            if vcap != 0 else f'{s}: volume cap: {cfg.max_volume_pct:.0%} of {vmin:,.0f} traded is ' \
                                              'under one contract'
                    else:
                        slip = cfg.slippage_pct * sum(stx.leg_n(l) * l.entry_px for l in legs)
                        credit -= slip
                        if qmode:       # quotes: the half-spread paid vs the mid (bid / ask fill)
                            qs['spread_cost'] += sum(abs(l.entry_px - l.mark) * stx.leg_n(l) for l in legs) * qty * 100
                        if vol_on:
                            imp, share = impact([l.entry_px for l in legs], [float(v) for v in rows.volume], qty,
                                                [stx.leg_n(l) for l in legs])
                            fills['share'].append(share)
                            if cfg.impact_coef > 0:
                                credit -= imp
                                fills['impact'] += imp * qty * 100
                        gross = sum(stx.leg_n(l) * l.entry_px for l in legs)
                        fees = cfg.fee_pct * gross * qty * 100 + cfg.commission * stx.n_contracts(legs) * qty
                        cash += credit * qty * 100 - fees
                        flow['opt'] += credit * qty * 100
                        flow['fees'] += fees
                        for l in legs:
                            l.bar = bars.get((l.contract, d))
                        exp_idx = sidx.get(exp) or int(sess.session_index[sess.trade_date >= exp].min())
                        pid += 1
                        mains = rows[rows.role == 'main']
                        open_pos.append(Position(
                            pid, d, exp, exp_idx - cfg.exit_sessions_before_expiry, legs, qty, credit, fees, Sx,
                            m_unit * qty, float(mains.delta.sum()), float(mains.iv.mean()), int(rows.dte.iloc[0]),
                            pool_qty, s, re_))
                        open_pos[-1].box_r, open_pos[-1].box_rt = box_r, box_rt
                        if J is not None:
                            np_ = open_pos[-1]
                            for l in legs:
                                J.last_bar[id(l)] = d
                            sz.update({'qty_final': qty, 'structure': cfg.structure, 'credit': credit,
                                       'requirement': m_unit * qty, 'expiration': exp, 'dte': int(rows.dte.iloc[0]),
                                       're_entry': bool(re_), 'roll_of': rl['chain'] if rl is not None else None})
                            if cfg.structure in stx.BOXES:
                                bx_ = stx.box_of(legs)
                                sz.update({'box_pricing': cfg.box_pricing, 'box_width': bx_[0] if bx_ else None,
                                           **({'r_box': box_r, 'r_treasury': box_rt,
                                               'box_rate_spread_bps': float(cfg.box_rate_spread_bps), 'T_years': T,
                                               'box_value_model': bx_[0] * math.exp(-box_r * T)}
                                              if box_on and bx_ else {})})
                            J.decision(d, 'entry', f"{qty} x {cfg.structure} {' / '.join(rows.contract)} @ "
                                       f"{credit:.2f} net (sized {sz['qty_sized']}, final {qty}), requirement "
                                       f"{m_unit * qty:,.0f}", sz, symbol=s, pid=np_.pid)
                            nc = stx.n_contracts(legs) * qty
                            refs = ([box_ref(l, d) for l in legs] if box_on and legs[0].model is not None else None) \
                                or (ix.open_refs(legs, d, J) if ix is not None else None) or \
                                ([(l.entry_px, f"{'bid' if l.side < 0 else 'ask'} {l.entry_px:.4f} (16:00 quote; mid "
                                   f'{l.mark:.4f})', J.src(quotes.TABLE, {'contract': l.contract, 'quote_date': d},
                                                           'bid' if l.side < 0 else 'ask', l.entry_px)) for l in legs]
                                 if qmode else None) or \
                                [(l.entry_px, f'bar close {l.entry_px:.4f} on the entry session',
                                  J.src(OPT_TABLE_, {'contract': l.contract, 'session_date': d}, 'close', l.entry_px))
                                 for l in legs]
                            imps_ = j_imps(legs, [l.entry_px for l in legs], [float(v) for v in rows.volume], qty) \
                                if vol_on and cfg.impact_coef > 0 else None
                            ev_ = [{k: getattr(x, k, None) for k in ('delta', 'iv', 'dte', 'strike', 'expiration', 'S',
                                                                     'r', 'q', 'volume')} for x in rows.itertuples()]
                            if chain_on:
                                for e_ in ev_:
                                    e_.update(chain=rl['chain'] if rl is not None else np_.pid,
                                              leg_no=rl['n'] if rl is not None else 0)
                            J.fills(d, np_, legs, True, credit, qty, refs, cfg.slippage_pct, imps_, fees,
                                    {'fee_pct': cfg.fee_pct, 'premium_per_share': gross, 'commission': cfg.commission,
                                     'contracts': nc, 'rule': f'{cfg.fee_pct:.2%} x premium {gross:.4f} x {qty} x 100 + '
                                                              f'${cfg.commission:g} x {nc} contracts = ${fees:,.2f}'},
                                    'entry', 'option_open', 'entry: position fill', ev_)
                        if rl is not None:      # the roll's new position joins its chain
                            open_pos[-1].roll_chain, open_pos[-1].rolls = rl['chain'], rl['n']
                            rolls['n'] += 1
                            rolls['net'].append(rl['new'] - rl['buyback'])
                            rolls['credit'] += rl['new'] >= rl['buyback']
                            if rl.get('sroll'):
                                open_pos[-1].strike_changed = bool(rl['strike_changed'])
                                xs['roll_credit'] += credit * qty * 100
                                mr = mroll.setdefault(d, [0.0, 0])
                                mr[0] += credit * qty * 100
                                mr[1] += 1
                        if split is not None or acct_on:   # later entries this session see this one's requirement
                            margin[pid] = m_unit * qty
                        if pool_qty:
                            mmf['pool_contracts'] += pool_qty
                            mmf['pool_entries'] += 1
                        if covered:
                            bump(s, 'contracts', qty)
                            ccs[s]['reentries'] += re_
                        events.append({'date': d, 'type': 'entry', 'detail': f"{qty} x {cfg.structure} "
                                       f"{' / '.join(rows.contract)} @ {credit:.2f} net, requirement {m_unit * qty:,.0f}"
                                       + (f' ({pool_qty} funded by the money-market pool)' if pool_qty else '')
                                       + (f' (covered by {qty * 100:,} of {sleeve.real_shares(cj[s]):,.0f} {s} shares)'
                                          if covered else '') + (' (re-entry after rebuy)' if re_ else '')
                                       + (f" (roll {rl['n']} of #{rl['chain']})" if rl is not None else '')
                                       + (f' (modeled at r_box {box_r:.4%}: Treasury {box_rt:.4%} + '
                                          f'{cfg.box_rate_spread_bps:g} bps)' if box_r == box_r else '')})
                if why:
                    if J is not None and sz is not None:
                        J.ev = dict(sz, why=why)
                    if re_:
                        ccs[s]['reentries_skipped'] += 1
                    if rl is not None:          # bought back in step 2, but the new position could not be opened
                        rolls['skipped'] += 1
                        if rl.get('sroll'):
                            xs['no_room'] += 1
                        if al_on and rl['chain'] in chain_acc:      # the chain ends with the buy-back
                            al_result(chain_acc.pop(rl['chain']))
                        why = f"new position of roll {rl['n']} of #{rl['chain']} not opened (the buy-back stands): {why}"
                    events.append({'date': d, 'type': 'roll skipped' if rl is not None else
                                   're-entry skipped' if re_ else 'entry skipped', 'detail': why})
        if ix is not None:      # [intraday] TP/SL/trailing on the entry session, from the bar after the entry fill
            for pos, hit in ix.same_day(open_pos, d):
                close(pos, d, hit[1], hit[0], Sd[pos.sym], gross=hit[2])
        mv = mv_of(open_pos)
        equity = cash + mv
        unc = uncovered()
        used = sum(req(pos, d, unc) for pos in open_pos)
        cc['uncovered_days'] += any(unc.values())
        if covered:     # per holding: uncovered days, and an event when a share sale leaves calls uncovered
            now = {}
            for x in open_pos:
                now[x.sym] = now.get(x.sym, 0) + unc.get(x.pid, 0)
            for s, n in now.items():
                if not n:
                    continue
                ccs[s]['uncovered_days'] += 1
                if n > unc_prev.get(s, 0):
                    sold = sorted({rw['reason'] for rw in sleeve.rows[n_rows0:] if rw['symbol'] == s
                                   and rw['shares_delta'] < 0})
                    by = {'scheduled': 'the scheduled rebalance', 'drift': 'a drift rebalance',
                          'margin call': 'a margin call', 'delisted': 'the delisting sale'}
                    what = ' and '.join(by.get(x, x) for x in sold) or 'a share sale'
                    lots = lots_free(s)[0]
                    events.append({'date': d, 'type': 'calls uncovered', 'detail':
                                   f'{s}: {what} left {n} of {sum(x.qty for x in open_pos if x.sym == s)} open call '
                                   f'contract(s) uncovered ({sleeve.real_shares(cj[s]):,.0f} shares = {lots} round '
                                   f'lot(s)): naked-call margin until they close'})
            unc_prev = now
        S_prev = Sd
        if sleeve is not None:
            opt_used = used
            equity += stock
            used += stock_init
        row = {'date': d, 'equity': equity, 'cash': cash, 'options_value': mv, 'margin': used,
               'bp_util': used / (equity + cover_credit()) if equity > 0 else np.nan, 'open': len(open_pos), 'S': S,
               'S_tr': u.close_tr.get(d, np.nan), 'money_market': mm}
        if sleeve is not None:
            row.update(sleeve.record(d, cash, equity), options_margin=opt_used,
                       options_pnl_cum=flow['opt'] - flow['fees'] + mv, option_fees_cum=flow['fees'])
        daily.append(row)
        if ext_on:      # options_monthly: option cash flows so far, open options value, open rolled chains' liability
            mrec.append((d, flow['opt'] - flow['fees'], mv,
                         sum(pos_cost(x.legs)[0] * x.qty * 100 for x in open_pos if x.rolls)))
        if J is not None:
            cc_ = cover_credit()
            marks, mv_legs = [], 0.0
            for x in open_pos:
                for l in x.legs:
                    how = 'box_rate' if box_on and l.model is not None else \
                        'bar' if l.bar is not None and J.last_bar.get(id(l)) == d else \
                        'model' if j_model and l.bar is None else 'stale'
                    lb = J.last_bar.get(id(l))
                    marks.append({'pid': x.pid, 'symbol': x.sym, 'contract': l.contract, 'side': l.side,
                                  'qty': x.qty, 'mark': l.mark, 'how': how,
                                  'bar_date': None if lb is None else str(pd.Timestamp(lb).date()),
                                  'value': l.side * l.mark * x.qty * 100})
                    # exposure tab: the inputs this leg was marked with (read only, never fed back), so
                    # optlab/greeks.py re-solves its IV and greeks with the run's own S, T, r (curve) and q
                    T_ = T_of(x, d, l)
                    marks[-1].update(kind=l.kind, strike=l.strike, mult=l.mult, S=Sd[x.sym], T=T_,
                                     r=r_at(d, T_, rd[x.sym]), q=qd[x.sym], iv=l.iv)
                    if how == 'box_rate':   # the inputs of the modeled mark itself (r_box, the strike's shared IV)
                        marks[-1].update(r=l.model['r_box'], iv=l.model['iv'], r_treasury=l.model['r_treasury'])
                    mv_legs += l.side * l.mark * x.qty * 100
            # the requirement per underlying, [options, stock initial] (the Anatomy tab's buying-power chart): the
            # same req() as `used` above and value x rate_i per holding (Sleeve.requirement() split by symbol)
            req_by: dict = {}
            for x in open_pos:
                v_ = req(x, d, unc)
                if v_:
                    req_by.setdefault(x.sym, [0.0, 0.0])[0] += v_
            if sleeve is not None:
                for j_, s_ in enumerate(sleeve.syms):
                    v_ = float(sleeve.shares[j_] * np.nan_to_num(sleeve.price[j_])) * sleeve.rate_i
                    if v_:
                        req_by.setdefault(s_, [0.0, 0.0])[1] += v_
            J.account(d, row, {
                'stock_value': row.get('stock_value', 0.0), 'options_value_legs': mv_legs,
                'options_margin': opt_used if sleeve is not None else used,
                'stock_initial_requirement': stock_init if sleeve is not None else 0.0,
                'stock_maintenance_requirement': sleeve.requirement(maintenance=True) if sleeve is not None else 0.0,
                'cover_credit': cc_, 'bp_used': used, 'bp_available': equity + cc_ - used,
                'entry_room': cfg.max_bp_util * equity - used, 'max_bp_util': cfg.max_bp_util,
                'loan': max(-cash, 0.0), 'marks': marks, 'req_by': req_by,
                # exposure tab: shares held per symbol (stock delta); value = real shares x raw close
                'holdings': [{'symbol': s_, 'shares': sleeve.real_shares(j_), 'value': float(sleeve.vals[sleeve.i, j_]),
                              'price': float(sleeve.raw[sleeve.i, j_]) if sleeve.raw is not None else None}
                             for j_, s_ in enumerate(sleeve.syms) if sleeve.shares[j_] > 0] if sleeve is not None else []})

    daily = pd.DataFrame(daily).set_index('date')
    daily['S_tr'] = daily.S_tr.ffill()
    trades = pd.DataFrame(trades)
    events = pd.DataFrame(events, columns=['date', 'type', 'detail']).sort_values('date', kind='stable')
    stale_days = sum(l.stale for pos in open_pos for l in pos.legs) + 0
    meta = store.meta if store is not None else {}
    dq = {'lake_snapshot': meta.get('lake_snapshot'), 'cache_pulled_at': meta.get('pulled_at'),
          'entries_scheduled': int(len(entry_dates(cfg, sess))), 'entries_skipped_at_selection': int(len(skipped)),
          'exits_at_a_stale_price': int(stale_fills),
          'position_days_clamped_to_spread_width': len(clamped), 'settled_at_expiration': int(settle_count),
          'max_abs_delta_miss': float((picks[picks.role == 'main'].delta.abs() - picks[picks.role == 'main'].kind.map(
              {'P': cfg.put_delta, 'C': cfg.call_delta})).abs().max()) if len(picks)
          and cfg.structure not in stx.BOXES else None,     # a box picks strikes by width, not delta
          'open_leg_stale_days_at_end': int(stale_days),
          **({'reentry_prefetch_rounds': cache['reentry_rounds'], 'reentry_on_demand_queries': cache['reentry_on_demand']}
             if reenter else {}),
          **({'box_pricing': cfg.box_pricing, 'box_rate_spread_bps': float(cfg.box_rate_spread_bps) if box_on else None,
              'box_pricing_note': stx.pricing_note(cfg.structure, cfg.box_pricing, cfg.box_rate_spread_bps)}
             if cfg.structure in stx.BOXES else {})}
    if scap_on:     # the sector map max_sector_exposure used, and where each came from (data.sector_as_of): every
        # source a symbol was looked up under in the run ('<src>: current (no history)' = no dated evidence that early)
        for x in sec_hist:
            if x not in sec_used:
                sector_at(x, cfg.start)
        dq.update({'sectors': {k: ' / '.join(dict.fromkeys(v.values())) for k, v in sec_used.items()},
                   'sector_sources': {k: '; '.join(v) for k, v in sec_used.items()}})
    st = stats(cfg, daily, trades)
    if len(daily):
        # P&L of the option positions alone (credits - buybacks/settlements - fees + open marks), without cash
        # interest; a portfolio run overwrites it with the same flow from its daily options_pnl_cum
        st['options_pnl'] = flow['opt'] - flow['fees'] + float(daily.options_value.iloc[-1])
    if sweep or mmf['dividends_in']:
        st.update({'money_market': mm, 'money_market_interest': mmf['interest'],
                   'money_market_premium_in': mmf['premium_in'], 'money_market_losses': mmf['losses'],
                   'money_market_dividends_in': mmf['dividends_in'], 'capital_shortfall': mmf['deficit'],
                   'trading_equity': st.get('final_equity', 0) - mm})
        if cfg.premium == 'pool':
            st.update({'pool_contracts': mmf['pool_contracts'], 'pool_entries': mmf['pool_entries']})
        if mmf['to_lots']:
            st['money_market_to_lots'] = mmf['to_lots']
        if mmf['to_rebuys']:
            st['money_market_to_rebuys'] = mmf['to_rebuys']
    if vol_on:
        st.update({'contracts_capped': fills['capped'], 'entries_capped': fills['capped_entries'],
                   'avg_fill_volume_share': float(np.mean(fills['share'])) if fills['share'] else np.nan,
                   'impact_cost': fills['impact'], 'partial_exits': fills['partial'],
                   'exits_deferred': fills['deferred']})
    if early_on:
        st.update({'early_assignments': early['n'], 'early_assignment_days_saved': early['days']})
    if qmode:           # quotes 'optionsdx' (DEBUGGING.md §4v)
        qd_ = next(iter(qbook.values()))
        have = qd_.quote_dates()
        lo_q, hi_q = min(have), max(have)
        run_days = [x for x in days if lo_q <= x <= hi_q]
        st.update({'quote_exits_deferred': qs['exit_deferred'], 'quote_missing_leg_days': qs['missing_leg_days'],
                   'quote_stale_fills': qs['stale_fills'], 'quote_spread_cost': qs['spread_cost'],
                   'quote_no_bid_skips': int(skipped.reason.astype(str).str.startswith('no bid').sum())
                   if len(skipped) else 0,
                   'am_settlements': qs['am'], 'am_settle_proxy': qs['am_proxy'], 'pm_settlements': qs['pm'],
                   'quote_gap_sessions': sum(1 for x in run_days if x not in have),
                   'quote_sessions_after_data': sum(1 for x in days if x > hi_q)})
        dq.update({'quotes': cfg.quotes, 'quote_series': cfg.quote_series, 'quote_table': quotes.TABLE,
                   'quote_span': [str(lo_q.date()), str(hi_q.date())],
                   'am_settlement_rule': "Cboe's SET (special opening quotation) of the settlement session "
                                         "(lake.silver.index_prices symbol 'SET'); without a SET row, the SPX open "
                                         'of that session (prior close when the open is missing or equals it)',
                   'am_settle_fallbacks': qs['am_proxy'],
                   'am_settle_fallback_dates': [str(x.date()) for x in sorted(qs['am_fallback_dates'])]})
    if split_on:
        st.update({'split_rolls': splits['rolls'], 'split_closes': splits['closed']})
    if risk_on:     # margin policy and risk controls: stats only for the settings that are on
        if sleeve is None:
            st['margin_calls'] = rk['calls']
        if pol_on:
            st['margin_call_closes'] = rk['call_closes']
        if warn_on:
            st.update({'margin_warnings': rk['warn'], 'margin_warning_days': rk['warn_days']})
        if dd_on:
            st.update({'dd_stops': rk['stops'], 'dd_stop_closes': rk['stop_closes'],
                       'dd_paused_sessions': rk['paused_days']})
        if xcap_on:
            st.update({'exposure_capped_entries': rk['xcap'], 'exposure_contracts_cut': rk['xcut']})
        if scap_on:
            st.update({'sector_capped_entries': rk['scap'], 'sector_contracts_cut': rk['scut']})
        if trail_on:
            st['trailing_stops'] = rk['trail']
    if roll_on:
        st.update(roll_stats(rolls, trades))
        dq['roll_selection_queries'] = rolls['queries']
    if sroll_on:        # roll (same strike): the roll_on stats plus partial / failed / strike-changed counts
        st.update(roll_stats(rolls, trades))
        st.update({'rolls_partial': xs['partial'], 'rolls_no_room': xs['no_room'], 'rolls_failed': xs['failed'],
                   'rolls_strike_changed': xs['changed'], 'roll_credits': xs['roll_credit']})
        dq['roll_selection_queries'] = rolls['queries']
    if vix_on:
        st.update({'vix_sized_entries': xs['vix_entries'], 'vix_target_skips': xs['vix_target_skips']})
    if al_on:
        st.update({'loss_streak_max': xs['max_streak'], 'loss_streak_end': xs['streak'],
                   'after_loss_scaled_entries': xs['scaled'], 'results_lost': xs['losses'], 'results_won': xs['wins']})
    if grid_on:
        if sleeve is None:
            st['margin_calls'] = rk['calls']
        dq['pm_grid'] = {s_: pm_grid_points(cfg, s_)[2] for s_ in syms}
    om = options_monthly(mrec, mroll, trades) if ext_on else None
    if cfg.structure == stx.COLLAR:
        st.update({'collar_puts_itm': colx['puts_itm'], 'collar_put_payoff': colx['put_payoff'],
                   'collar_puts_exercised': colx['exercised'], 'collar_shares_sold': colx['shares_sold']})
    if put_hold or cfg.put_multi():
        st['put_underlyings'] = len(syms)
    if put_hold:
        st.update({'put_assignments': puts['assigned'], 'put_shares_assigned': puts['shares'],
                   'put_cash_assigned': puts['cash']})
    hold = []
    if covered:
        tp = int((trades.exit_reason == 'take profit').sum()) if len(trades) else 0
        one = not multi
        st.update({'cc_contracts_sold': cc['contracts'], 'cc_take_profits': tp, 'cc_called_away': cc['assigned'],
                   'cc_shares_called_away': cc['shares_called'], 'cc_strikes_raised': cc['raised'],
                   'cc_skipped_below_basis': cc['skipped_basis'], 'cc_skipped_no_shares': cc['no_shares'],
                   'cc_early_assignment_risk': cc['early_risk'], 'cc_uncovered_days': cc['uncovered_days'],
                   'cc_underlyings': len(syms),
                   'cc_reentries': sum(c['reentries'] for c in ccs.values()),
                   'cc_rebuys_full': int(sleeve.rebuy_full.sum()), 'cc_rebuys_partial': int(sleeve.rebuy_partial.sum()),
                   'cc_rebuy_pending_shares': float(sum(sleeve.rebuy_n[cj[s]] for s in syms)),
                   'cc_rebuy_cleared_shares': float(sum(sleeve.rebuy_cleared[cj[s]] for s in syms)),
                   **({'cc_lot_topups': int(sleeve.lot_n.sum()), 'cc_shares_bought_for_lots': float(sleeve.lot_shares.sum()),
                       'cc_cash_used_for_lots': float(sleeve.lot_cash.sum()),
                       'cc_rebalances_held': int(sleeve.held_back.sum())} if lots_on else {}),
                   # one underlying: its shares and basis; several: see the per-holding rows (Result.cc_holdings)
                   'shares_end': sleeve.real_shares(cj[prim]) if one else None,
                   'cost_basis_end': sleeve.basis(cj[prim]) if one else None,
                   'net_basis_end': sleeve.basis(cj[prim], net=True) if one else None})
        for s in syms:
            j, c = cj[s], ccs[s]
            t = trades[trades.symbol == s] if len(trades) else trades
            opn = [x for x in open_pos if x.sym == s]
            mtm = sum((x.credit - pos_cost(x.legs)[0]) * x.qty * 100 - x.entry_fees for x in opn)
            prem = float((t.entry_premium.clip(lower=0) * t.qty * 100).sum()) if len(t) else 0.0
            prem += sum(max(x.credit, 0.0) * x.qty * 100 for x in opn)
            row = {'symbol': s, 'contracts_sold': c['contracts'], 'positions': int(len(t)) + len(opn),
                   'premium': prem, 'options_pnl': (float(t.pnl.sum()) if len(t) else 0.0) + mtm,
                   'take_profits': int((t.exit_reason == 'take profit').sum()) if len(t) else 0,
                   'expired_worthless': int((t.exit_reason == 'expired worthless').sum()) if len(t) else 0,
                   'called_away': c['assigned'], 'shares_called_away': c['shares_called'],
                   'dividends': float(sleeve.div_by[j] + sleeve.drip_by[j]),
                   'shares_start': c['shares_first'], 'shares_end': sleeve.real_shares(j),
                   'cost_basis_end': sleeve.basis(j), 'net_basis_end': sleeve.basis(j, net=True),
                   'open_contracts': sum(x.qty for x in opn), 'strikes_raised': c['raised'],
                   'skipped_below_basis': c['skipped_basis'], 'skipped_no_shares': c['no_shares'],
                   'skipped_below_one_contract': c['below_lot'], 'early_assignment_risk': c['early_risk'],
                   'uncovered_days': c['uncovered_days'], 'never_traded': None,
                   'lot_topups': int(sleeve.lot_n[j]), 'shares_bought_for_lots': float(sleeve.lot_shares[j]),
                   'cash_used_for_lots': float(sleeve.lot_cash[j]), 'lot_topups_unfunded': int(sleeve.lot_unfunded[j]),
                   'reentries': c['reentries'], 'reentries_skipped': c['reentries_skipped'],
                   'rebalances_held': int(sleeve.held_back[j]), 'rebuys_full': int(sleeve.rebuy_full[j]),
                   'rebuys_partial': int(sleeve.rebuy_partial[j]), 'rebuy_pending_shares': float(sleeve.rebuy_n[j])}
            if not c['contracts'] and lots_on and sleeve.lot_unfunded[j] and not sleeve.lot_n[j]:
                row['never_traded'] = (f"{c['shares_max']:,.0f} shares; free cash never covered the round-lot top-up "
                                       f"(cheapest ${sleeve.lot_need[j]:,.0f}, most free cash ${sleeve.lot_free[j]:,.0f})")
            elif not c['contracts']:
                row['never_traded'] = (f"{c['shares_max']:,.0f} shares, below one contract"
                                       if c['entries'] and c['below_lot'] == c['entries'] else
                                       'no option data in range' if c['why'] and all(
                                           w.startswith('no option bars') for w in c['why'])
                                       else _why_none(c['why']))
            hold.append(row)
    if ix is not None:      # [intraday] minute fills, fallbacks and coverage
        ix.report(st, dq)
    jr, ja, js = journal.finish(J, trades, cfg.capital)
    return Result(asdict(cfg), daily, trades, events, picks, st, dq, hold, jr, ja, js, options_monthly=om)


def options_monthly(mrec: list, mroll: dict, trades: pd.DataFrame) -> pd.DataFrame | None:
    """Three monthly views of the option book (vix_steps / after_loss / roll / pm_grid runs): realized = net P&L of
    the positions closed that month (a roll realizes the old leg); cash = premium received (roll credits included)
    - buy-backs and settlements - fees; economic = realized + the change in open positions' mark-to-market (= the
    month's change in options_pnl). Also roll_credit / rolls opened that month and the month-end buy-back value of
    open rolled chains."""
    if not mrec:
        return None
    df = pd.DataFrame(mrec, columns=['date', 'cash_cum', 'mv', 'rolled']).set_index('date')
    df.index = pd.DatetimeIndex(df.index)
    me = df.resample('ME').last().dropna(how='all')
    cash = me.cash_cum.diff().fillna(me.cash_cum)
    eco_cum = me.cash_cum + me.mv
    eco = eco_cum.diff().fillna(eco_cum)
    key = me.index.strftime('%Y-%m')
    real = trades.groupby(pd.DatetimeIndex(trades.exit_date).strftime('%Y-%m')).pnl.sum() if len(trades) else pd.Series(dtype=float)
    mr = pd.DataFrame.from_dict(mroll, orient='index', columns=['roll_credit', 'rolls']) if mroll else \
        pd.DataFrame(columns=['roll_credit', 'rolls'])
    mr.index = pd.DatetimeIndex(mr.index).strftime('%Y-%m') if len(mr) else mr.index
    mr = mr.groupby(level=0).sum() if len(mr) else mr
    out = pd.DataFrame({'month': key, 'realized': real.reindex(key).fillna(0.0).to_numpy(), 'cash': cash.to_numpy(),
                        'economic': eco.to_numpy(),
                        'roll_credit': mr.roll_credit.reindex(key).fillna(0.0).to_numpy() if len(mr) else 0.0,
                        'rolls': mr.rolls.reindex(key).fillna(0).astype(int).to_numpy() if len(mr) else 0,
                        'rolled_liability_end': me.rolled.to_numpy()})
    return out.reset_index(drop=True)


def preview(cfg: Config, store, when=None) -> dict:
    """The trade these settings would open on one session (default: the latest), with its risk profile."""
    store = quotes.wrap(store, cfg)
    if when is None and cfg.quotes is not None:     # quotes end in 2023: the latest quoted session
        when = min(store.underlying.index[-1], store.last_quote_date())
    when = pd.Timestamp(when) if when is not None else store.underlying.index[-1]
    picks, skipped = select(cfg, store, dates=[when])
    if picks.empty:
        return {'date': when, 'error': skipped.reason.iloc[0] if len(skipped) else 'no trade'}
    legs = [Leg(x.contract, x.kind, int(x.side), x.role, float(x.strike), float(x.px), _leg_mark(x), _leg_iv(x))
            for x in picks.itertuples()]
    S, r, q = float(picks.S.iloc[0]), float(picks.r.iloc[0]), float(picks.q.iloc[0])
    exp = picks.expiration.iloc[0]
    stx.set_xdays(legs, picks.expiration, exp)      # calendar: the far leg is valued (BS) when the near one expires
    T = max((exp - when).days, 0.5) / 365.0
    r_box = None
    if stx.box_rate(cfg) and stx.box_of(legs) is not None:     # box_pricing 'rate': the legs at their model prices
        r_box = r + float(cfg.box_rate_spread_bps) / 1e4      # picks.r: the Treasury rate at the box's DTE
        px, ivs = stx.box_model(legs, S, T, r_box, q)
        for l, p in zip(legs, px):
            l.entry_px = l.mark = p
            l.iv = ivs[l.strike]
        picks = picks.assign(close=picks.px, px=px, iv=[ivs[k] for k in picks.strike])
        r = r_box               # the "today" curve: each leg at r_box and its strike's IV, flat by parity
    credit = sum(-l.side * l.entry_px for l in legs)
    stk = 1.0 if cfg.structure in COVERED else 0.0     # a covered call's payoff includes its 100 shares (bought at S)
    val = lambda l, Sx: _intrinsic(l.kind, l.strike, Sx) if not l.xdays else float(stx.far_value(l, Sx, r, q))
    payoff = lambda Sx: (credit - sum(-l.side * val(l, Sx) for l in legs) + stk * (Sx - S)) * 100
    grid = np.linspace(0.7 * S, 1.3 * S, 241)
    expiry = np.array([payoff(x) for x in grid])
    today = (credit - _model_cost(legs, grid, T, r, q) + stk * (grid - S)) * 100
    wide = np.linspace(0.01 * S, 3 * S, 3000)
    wp = np.array([payoff(x) for x in wide])
    flips = np.where(np.diff(np.sign(wp)) != 0)[0]
    breakevens = [float(wide[i] - wp[i] * (wide[i + 1] - wide[i]) / (wp[i + 1] - wp[i])) for i in flips]
    max_loss = max_loss_at_expiry(legs, credit, S) if not stk else float(-min(wp.min(), payoff(0.0)))
    if max_loss is None:  # an uncovered short: puts lose down to S = 0, calls without limit
        max_loss = math.inf if -sum(l.side for l in legs if l.kind == 'C' and l.side < 0) > sum(
            l.side for l in legs if l.kind == 'C' and l.side > 0) else float(-min(wp.min(), payoff(0.0)))
    max_profit = float(wp.max()) if not (any(l.kind == 'C' and l.side > 0 for l in legs) and not any(
        l.kind == 'C' and l.side < 0 for l in legs)) else math.inf
    # probability of finishing profitable under a lognormal at the main legs' average IV (risk-neutral)
    sig = float(np.mean([l.iv for l in legs if l.role == 'main']))
    z = (np.log(wide / S) - (r - q - 0.5 * sig * sig) * T) / (sig * math.sqrt(T))
    cdf = bs.ndtr(z)
    pop = float(np.sum(np.diff(cdf) * ((wp[1:] + wp[:-1]) / 2 > 0)))
    return {'date': when, 'expiration': exp, 'dte': int((exp - when).days), 'S': S, 'legs': picks, 'credit': credit,
            'max_profit': max_profit if not stk else float(wp.max()), 'max_loss': max_loss, 'breakevens': breakevens,
            'pop': pop, 'margin': 0.0 if stk else margin_unit(legs, S, T, r, q, cfg), 'grid': grid,
            'expiry_pnl': expiry, 'today_pnl': today,
            'pricing_note': stx.pricing_note(cfg.structure, cfg.box_pricing, cfg.box_rate_spread_bps, r_box),
            'r_box': r_box}


def no_entry_warning(res: Result) -> str | None:
    """A run that opened no position at all: a warning naming what skipped the entries (the most common skip
    reasons, numbers and dates folded so one guard rail counts once), or None when anything was opened."""
    ev = res.events
    if len(res.trades) or (len(ev) and (ev.type == 'entry').any()):
        return None
    sk = ev[ev.type.isin(['entry skipped', 're-entry skipped'])].detail.astype(str) if len(ev) else pd.Series([], dtype=str)
    if not len(sk):
        return 'no position was opened: no entry date fell in the run window (check start/end and entry_freq)'
    import re
    key = sk.map(lambda x: x.split(':', 1)[0] if ':' in x else re.sub(r'[+-]?\d[\d.,%-]*', '#', x))
    top = key.value_counts()
    parts = [(f'{n}x {k} (e.g. "{sk[key == k].iloc[0]}")' if '#' not in k else f'{n}x like "{sk[key == k].iloc[0]}"')
             for k, n in top.head(3).items()]
    more = f'; {len(top) - 3} other reason(s)' if len(top) > 3 else ''
    return (f'no position was opened: all {len(sk)} scheduled entries were skipped. Blocking rule(s): '
            + '; '.join(parts) + more + '. Relax that guard rail or filter (journal --kind decision lists every skip).')


def run(cfg: Config, store) -> Result:
    store = quotes.wrap(store, cfg)
    picks, skipped = select(cfg, store)
    return simulate(cfg, store, picks, skipped)


# ------------------------------------------------------------------------------------------- stats

def _curve_stats(eq: pd.Series, base: float, rf: float = 0.0) -> dict:
    """Sharpe (rf = 0), volatility and max drawdown come from QuantStats (optlab/report.py), which uses the same
    definitions on the same daily returns. Total return, CAGR and Sortino stay ours because QuantStats defines them
    differently: CAGR from `base` over calendar days / 365.25 (QS: from the first close, sessions / 252), Sortino on
    the std of the losing days (QS: downside deviation over all days). Both sets are in a run's `report` block.
    `sharpe_excess` is the same QuantStats Sharpe net of `rf` (annual fraction, the mean 1M T-bill over the run:
    report.risk_free), i.e. report.metrics.sharpe; `sharpe` stays rf = 0 for compatibility."""
    ret = eq.pct_change().dropna()
    days = max((eq.index[-1] - eq.index[0]).days, 1)
    down = ret[ret < 0].std()
    sd = ret.std()
    if len(ret) >= 2:
        from . import report
        Q = report.qs().stats
        r = ret.copy()
        r.index = pd.DatetimeIndex(r.index)
        sharpe = Q.sharpe(r, periods=252) if sd > 0 else np.nan
        sharpe_x = Q.sharpe(r, rf=rf, periods=252) if sd > 0 else np.nan
        vol, mdd = Q.volatility(r, periods=252), Q.max_drawdown(r)
    else:
        sharpe, sharpe_x, vol, mdd = np.nan, np.nan, sd * math.sqrt(252), (eq / eq.cummax() - 1).min()
    return {'total_return': eq.iloc[-1] / base - 1, 'cagr': (eq.iloc[-1] / base) ** (365.25 / days) - 1,
            'max_drawdown': float(mdd), 'sharpe': sharpe, 'sharpe_excess': sharpe_x,
            'sortino': ret.mean() / down * math.sqrt(252) if down and down > 0 else np.nan,
            'volatility': vol}


def stats(cfg: Config, daily: pd.DataFrame, trades: pd.DataFrame) -> dict:
    if daily.empty:
        return {}
    from . import report
    rf, _ = report.risk_free(daily.index)
    s = _curve_stats(daily.equity, cfg.capital, rf)
    s['rf'] = rf
    bench = daily.S_tr.dropna()
    b = _curve_stats(bench, bench.iloc[0], rf) if len(bench) > 1 else {}
    s['calmar'] = s['cagr'] / abs(s['max_drawdown']) if s['max_drawdown'] < 0 else np.nan
    s['final_equity'] = daily.equity.iloc[-1]
    s.update({f'bench_{k}': v for k, v in b.items()})
    s['avg_bp_util'], s['max_bp_util'] = daily.bp_util.mean(), daily.bp_util.max()
    s['days_in_market'] = (daily.open > 0).mean()
    if len(trades):
        w, l = trades[trades.pnl > 0], trades[trades.pnl <= 0]
        s.update({'trades': len(trades), 'win_rate': len(w) / len(trades), 'avg_win': w.pnl.mean() if len(w) else 0,
                  'avg_loss': l.pnl.mean() if len(l) else 0, 'expectancy': trades.pnl.mean(),
                  'profit_factor': w.pnl.sum() / -l.pnl.sum() if len(l) and l.pnl.sum() < 0 else np.inf,
                  'worst_trade': trades.pnl.min(), 'best_trade': trades.pnl.max(),
                  'avg_days_held': trades.days_held.mean(), 'fees': trades.fees.sum(),
                  'premium': (trades.entry_premium.clip(lower=0) * trades.qty * 100).sum()})
    return s
