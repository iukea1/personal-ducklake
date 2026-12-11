"""Optlab JSON API over optlab.engine (contract: webapp/API.md).

Every engine call runs in a sync handler (FastAPI's thread pool), so a 15 s first ticker load never blocks the
event loop. One Store per ticker is cached for the process; concurrent first requests for a ticker build it once.
Saved runs live in results/webapp/<id>.json with a small index.json for the history list.
"""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import asdict, fields, replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent                      # backtest/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from optlab import coverage, data, engine, intraday, journal, market, portfolio, quotes, report  # noqa: E402
from optlab import structures_ext as ext  # noqa: E402
from webapp import analysis  # noqa: E402
from optlab.engine import Config  # noqa: E402
from optlab.portfolio import PortfolioConfig, holdings_label  # noqa: E402
from optlab import universe  # noqa: E402
from optlab import fieldmeta  # noqa: E402
from optlab import capacity_curve  # noqa: E402  - exposure tab: capacity columns in sweep rows

fieldmeta.check()   # fail loudly: an engine field without UI metadata (or a HIDDEN entry) must not ship

DIST = HERE / 'frontend' / 'dist'
RUNS_DIR = ROOT / 'results' / 'webapp'
INDEX = RUNS_DIR / 'index.json'
RUN_ID_RE = re.compile(r'^\d{8}-\d{6}-[0-9a-f]{4}$')
MAX_EVENTS = 2000
MAX_SWEEP = 25

# ------------------------------------------------------------------------------------------- static metadata
# PRESETS, SWEEPABLE, SELL/BUY and DESC were first written for the (since removed) Streamlit prototype.

PRESETS = [
    ('SPY 30Δ put, 30% of buying power',
     'Monthly 30-delta short put near 30 DTE, sized at 30% of buying power, closed one session before expiry. '
     'Matches the Nautilus run (final equity $162,277).', {}),
    ('45 DTE 16Δ strangle, 50% take profit, close at 21 DTE',
     'Weekly 16-delta short strangle near 45 DTE; take profit at 50% of premium, otherwise close at 21 DTE. '
     'Up to 4 open, 10% of buying power each.', dict(
         structure='Short strangle', put_delta=0.16, call_delta=0.16, entry_freq='weekly', target_dte=45, dte_min=35,
         dte_max=60, monthly_only=False, take_profit_pct=50.0, exit_at_dte=21, exit_sessions_before_expiry=0,
         bp_pct=0.10, max_bp_util=0.50, max_open=4)),
    ('Iron condor 20Δ, $10 wings, 50% TP / 200% SL',
     'Weekly 20-delta iron condor with $10 wings near 35 DTE; 50% take profit, 200% stop loss, close at 7 DTE. '
     'Risks 3% of equity per trade.', dict(
         structure='Iron condor', put_delta=0.20, call_delta=0.20, wing_width=10.0, entry_freq='weekly', target_dte=35,
         dte_min=25, dte_max=50, monthly_only=False, take_profit_pct=50.0, stop_loss_pct=200.0, exit_at_dte=7,
         exit_sessions_before_expiry=0, sizing='risk_pct', risk_pct=0.03, max_open=5, max_bp_util=0.60)),
    ('Put credit spread 30Δ / $5, above 200-day SMA',
     'Weekly 30-delta put credit spread, $5 wide, near 30 DTE, opened only above the 200-session SMA; '
     '50% TP / 200% SL, 2% risk per trade.', dict(
         structure='Put credit spread', put_delta=0.30, wing_width=5.0, entry_freq='weekly', target_dte=30,
         dte_min=21, dte_max=45, monthly_only=False, take_profit_pct=50.0, stop_loss_pct=200.0, trend_sma=200,
         sizing='risk_pct', risk_pct=0.02, max_open=4, max_bp_util=0.60)),
    ('Long 40Δ call, +100% TP / -50% SL',
     'Monthly 40-delta long call near 60 DTE; take profit at +100%, stop at -50%, close at 21 DTE. '
     'Risks 2% of equity per trade.', dict(
         structure='Long call', call_delta=0.40, target_dte=60, dte_min=45, dte_max=90, monthly_only=True,
         take_profit_pct=100.0, stop_loss_pct=50.0, exit_at_dte=21, exit_sessions_before_expiry=0,
         sizing='risk_pct', risk_pct=0.02)),
    ('ATM put calendar 30/60 DTE, 10% of buying power',
     'Monthly at-the-money put calendar: sell the expiry near 30 DTE, buy the same strike near 60 DTE; both legs '
     'close when the near one expires. 10% of buying power (the net debit) per trade.', dict(
         structure='Calendar spread', calendar_kind='put', calendar_strike='atm', target_dte=30, dte_min=20,
         dte_max=45, far_dte=60, monthly_only=True, exit_sessions_before_expiry=0, bp_pct=0.10)),
    ('SPX long box 100 pts at the Treasury rate',
     'Lend at the box rate on SPX: a 100-point long box on the monthly expiry nearest 45 DTE, held to expiry, priced '
     'at the Treasury rate (modeled, not market closes), $0.65 per contract per leg, no fee or slippage. 30% of '
     'buying power (the debit) per trade. Set the ticker to SPX.', dict(
         ticker='SPX', start='2026-02-02', structure='Long box spread', wing_width=100.0, target_dte=45, dte_min=30,
         dte_max=60, monthly_only=True, exit_sessions_before_expiry=0, box_pricing='rate', box_rate_spread_bps=0.0,
         **ext.BOX_COSTS)),
]
SWEEPABLE = {'put_delta': (0.05, 0.50, 0.05), 'call_delta': (0.05, 0.50, 0.05), 'take_profit_pct': (10, 100, 10),
             'stop_loss_pct': (50, 400, 50), 'target_dte': (21, 60, 7), 'bp_pct': (0.05, 0.60, 0.05),
             'wing_width': (1, 25, 2), 'risk_pct': (0.005, 0.05, 0.005), 'exit_at_dte': (0, 28, 7),
             'vix_min': (10, 30, 2.5), 'iv_rank_min': (0, 80, 10), 'min_strike_vs_basis': (0.0, 0.20, 0.02)}
SELL = ['Short put', 'Short call', 'Short strangle', 'Put credit spread', 'Call credit spread', 'Iron condor',
        'Covered call', 'Collar', 'Jade lizard', 'Put ratio spread', 'Call ratio spread', 'Short box spread']
BUY = ['Long put', 'Long call', 'Put debit spread', 'Call debit spread', 'Calendar spread', 'Long box spread']
DESC = fieldmeta.STRUCTURE_HELP   # structure descriptions; field help lives in optlab/fieldmeta.py
CHOICES = {'structure': list(engine.STRUCTURES), 'entry_freq': engine.ENTRY_FREQS, 'wing_mode': ['width', 'delta'],
           'trigger': ['close', 'intraday'], 'mark_missing': ['last', 'model'],
           'sizing': ['bp_pct', 'fixed', 'risk_pct'], 'margin_model': ['reg_t', 'cash', 'pm'],
           'margin_call': ['liquidate', 'flag'], 'premium': engine.PREMIUM_MODES,
           'rate_match': engine.RATE_MATCH, 'basis_mode': engine.BASIS_MODES, 'below_basis': engine.BELOW_BASIS,
           'called_away': engine.CALLED_AWAY, 'put_assigned': engine.PUT_ASSIGNED, 'bp_split': engine.BP_SPLITS, 'bp_base': engine.BP_BASES,
           'early_assignment': engine.EARLY_ASSIGNMENT, 'liquidation_order': engine.LIQUIDATION_ORDERS,
           'dd_stop_scope': engine.DD_STOP_SCOPES,
           'split_handling': engine.SPLIT_HANDLING, 'pricing_model': engine.PRICING_MODELS,
           'roll_on': engine.ROLL_ON, 'roll_fallback': engine.ROLL_FALLBACK, 'roll_qty': engine.ROLL_QTY,
           'collar_put_mode': ext.COLLAR_PUT_MODES,
           'collar_put_exercise': ext.COLLAR_PUT_EXERCISE, 'calendar_kind': ext.CALENDAR_KINDS,
           'calendar_strike': ext.CALENDAR_STRIKES, 'box_pricing': ext.BOX_PRICINGS,
           'fill_resolution': intraday.FILL_RESOLUTIONS, 'minute_price': intraday.MINUTE_PRICES,   # [intraday]
           'quotes': quotes.SOURCES, 'quote_series': quotes.SERIES}
CC_STAT_KEYS = ['cc_contracts_sold', 'cc_take_profits', 'cc_called_away', 'cc_shares_called_away', 'cc_strikes_raised',
                'cc_skipped_below_basis', 'cc_skipped_no_shares', 'cc_early_assignment_risk', 'cc_uncovered_days',
                'cc_underlyings', 'shares_end', 'cost_basis_end', 'net_basis_end', 'cc_lot_topups',
                'cc_shares_bought_for_lots', 'cc_cash_used_for_lots', 'cc_rebalances_held', 'cc_rebuys_full',
                'cc_rebuys_partial', 'cc_rebuy_pending_shares', 'cc_rebuy_cleared_shares', 'cc_reentries']
PUT_STAT_KEYS = ['put_underlyings', 'put_assignments', 'put_shares_assigned', 'put_cash_assigned']
# collar stats (optlab/structures_ext.py): in the payload only for a Collar run
COLLAR_STAT_KEYS = ['collar_puts_itm', 'collar_put_payoff', 'collar_puts_exercised', 'collar_shares_sold']
# realism stats: in the payload only when the setting is on (max_volume_pct / impact_coef, early_assignment)
FILL_STAT_KEYS = ['contracts_capped', 'entries_capped', 'avg_fill_volume_share', 'impact_cost', 'partial_exits',
                  'exits_deferred', 'early_assignments', 'early_assignment_days_saved',
                  'split_rolls', 'split_closes',
                  'minute_fills', 'minute_fallbacks', 'minute_fill_coverage', 'minute_trigger_exits']   # [intraday]
# margin policy and risk controls: in the payload only when the setting is on (docs/DEBUGGING.md §4h)
RISK_STAT_KEYS = ['margin_calls', 'margin_call_closes', 'margin_warnings', 'margin_warning_days', 'dd_stops',
                  'dd_stop_closes', 'dd_paused_sessions', 'exposure_capped_entries', 'exposure_contracts_cut',
                  'sector_capped_entries', 'sector_contracts_cut', 'trailing_stops']
# rolling stats: in the payload only when roll_on is set
ROLL_STAT_KEYS = ['rolls', 'rolls_for_credit', 'rolls_skipped', 'avg_roll_credit', 'roll_chains', 'chain_pnl',
                  'rolls_partial', 'rolls_no_room', 'rolls_failed', 'rolls_strike_changed', 'roll_credits']
# vix_steps / after_loss stats: in the payload only when the setting is on (docs/DEBUGGING.md §4r, §4t)
SIZING_STAT_KEYS = ['vix_sized_entries', 'vix_target_skips', 'loss_streak_max', 'loss_streak_end',
                    'after_loss_scaled_entries', 'results_lost', 'results_won']
# quotes 'optionsdx' stats: in the payload only for a quote run (docs/DEBUGGING.md §4v)
QUOTE_STAT_KEYS = ['quote_exits_deferred', 'quote_missing_leg_days', 'quote_stale_fills', 'quote_spread_cost',
                   'quote_no_bid_skips', 'am_settlements', 'am_settle_proxy', 'pm_settlements', 'quote_gap_sessions',
                   'quote_sessions_after_data']
MM_STAT_KEYS = ['money_market', 'money_market_interest', 'money_market_premium_in', 'money_market_losses',
                'money_market_to_lots', 'money_market_to_rebuys',
                'money_market_dividends_in', 'capital_shortfall', 'trading_equity', 'pool_contracts', 'pool_entries']
PREMIUM_TEXT = {'reinvest': 'stays in the account (% sizing compounds it)',
                'money_market': 'each closed trade’s net premium is swept to a money market at the 1M T-bill; left '
                                'out of sizing; losses draw on it first, and refill capital before sweeping again',
                'pool': 'swept to a money market at the 1M T-bill; it funds one extra contract per full margin '
                        'requirement it holds (beyond what pool-funded open contracts use)'}
STAT_KEYS = ['total_return', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', 'rf', 'options_pnl', 'sortino', 'volatility', 'calmar', 'final_equity',
             'bench_total_return', 'bench_cagr', 'bench_max_drawdown', 'bench_sharpe', 'bench_sharpe_excess', 'bench_sortino',
             'bench_volatility', 'avg_bp_util', 'max_bp_util', 'days_in_market', 'trades', 'win_rate', 'avg_win',
             'avg_loss', 'expectancy', 'profit_factor', 'worst_trade', 'best_trade', 'avg_days_held', 'fees',
             'premium'] + MM_STAT_KEYS
SWEEP_KEYS = ('total_return', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', 'options_pnl', 'win_rate', 'trades',
              'max_bp_util')
FIELD_TYPES = {f.name: f.type for f in fields(Config)}   # strings: 'float', 'int | None', ...


# ------------------------------------------------------------------------------------------- JSON

def clean(x: Any) -> Any:
    """Recursively make x JSON-safe: NaN/±inf/NaT -> None, numpy/pandas scalars -> Python, dates -> YYYY-MM-DD."""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [clean(v) for v in x]
    if isinstance(x, np.ndarray):
        return [clean(v) for v in x.tolist()]
    if x is None or isinstance(x, (str, bool)):
        return x
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        x = float(x)
        return x if math.isfinite(x) else None
    if x is pd.NaT:
        return None
    if isinstance(x, (pd.Timestamp, datetime, date, np.datetime64)):
        t = pd.Timestamp(x)
        return None if pd.isna(t) else t.strftime('%Y-%m-%d')
    if isinstance(x, pd.Series):
        return clean(x.tolist())
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return str(x)


def ok(payload: Any) -> JSONResponse:
    return JSONResponse(clean(payload))


def records(df: pd.DataFrame) -> list[dict]:
    return [] if df is None or df.empty else clean(df.to_dict('records'))


# ------------------------------------------------------------------------------------------- stores

_stores: dict[str, data.Store] = {}
_store_locks: dict[str, threading.Lock] = {}
_stores_lock = threading.Lock()


def _ticker_lock(t: str) -> threading.Lock:
    with _stores_lock:
        return _store_locks.setdefault(t, threading.Lock())


def get_store(symbol: str) -> data.Store:
    t = (symbol or '').strip().upper()
    s = _stores.get(t)
    if s is not None:
        return s
    if not data.TICKER_RE.match(t):
        raise HTTPException(404, f'unknown ticker {t!r}')
    with _ticker_lock(t):                       # one build per ticker; other tickers load in parallel
        s = _stores.get(t)
        if s is None:
            try:
                s = data.Store(t)
            except ValueError as e:             # bad symbol or no prices in the lake
                raise HTTPException(404, str(e)) from e
            _stores[t] = s
    return s


def ticker_info(s: data.Store) -> dict:
    u = s.underlying
    return {'ticker': s.ticker, 'snapshot': s.snapshot, 'spot': float(u.close.iloc[-1]), 'last_date': u.index[-1],
            'first_price_date': u.index[0], 'options_start': s.options_start,
            'kind': 'index' if s.index else 'equity', 'note': (s.index or {}).get('note'),
            'loaded_at': s.loaded_at.isoformat(timespec='seconds')}


# ------------------------------------------------------------------------------------------- config

def _coerce(name: str, v: Any, types: dict | None = None, choices: dict | None = None) -> Any:
    typ = (types or FIELD_TYPES)[name]
    choices = CHOICES if choices is None else choices
    nullable = '| None' in typ
    base = typ.replace('| None', '').strip()
    if name == 'avoid_events' and typ == FIELD_TYPES.get(name):
        if v is None:
            return []
        if isinstance(v, str):
            v = [x for x in re.split(r'[,\s/+]+', v) if x]
        if not isinstance(v, (list, tuple)) or not all(isinstance(x, str) for x in v):
            raise ValueError(f"avoid_events must be a list of {', '.join(engine.EVENT_KINDS)}")
        want = {x.strip().upper() for x in v}
        bad = sorted(want - set(engine.EVENT_KINDS))
        if bad:
            raise ValueError(f"avoid_events: unknown event(s) {', '.join(bad)} (use {', '.join(engine.EVENT_KINDS)})")
        return [k for k in engine.EVENT_KINDS if k in want]
    if name == 'cc_underlyings' and typ == FIELD_TYPES.get(name):
        if v is None or (isinstance(v, str) and v.strip().lower() in ('all', 'all holdings', '')):
            return 'all'
        if isinstance(v, str):
            v = [x for x in re.split(r'[,\s/+]+', v) if x]
        if not isinstance(v, (list, tuple)) or not v or not all(isinstance(x, str) for x in v):
            raise ValueError("cc_underlyings must be 'all' or a non-empty list of holding symbols")
        out = list(dict.fromkeys(x.strip().upper() for x in v))
        bad = [x for x in out if not data.TICKER_RE.match(x)]
        if bad:
            raise ValueError(f"cc_underlyings: bad symbol(s) {', '.join(bad)}")
        return out
    if name == 'put_underlyings' and typ == FIELD_TYPES.get(name):
        if v is None or (isinstance(v, str) and v.strip().lower() in ('none', '')):
            return 'none'
        if isinstance(v, str) and v.strip().lower() in ('all', 'all holdings'):
            return 'all'
        if isinstance(v, str):
            v = [x for x in re.split(r'[,\s/+]+', v) if x]
        if not isinstance(v, (list, tuple)) or not v or not all(isinstance(x, str) for x in v):
            raise ValueError("put_underlyings must be 'none', 'all' or a non-empty list of holding symbols")
        out = list(dict.fromkeys(x.strip().upper() for x in v))
        bad = [x for x in out if not data.TICKER_RE.match(x)]
        if bad:
            raise ValueError(f"put_underlyings: bad symbol(s) {', '.join(bad)}")
        return out
    if name in engine.EXT_NORMALIZERS and typ == FIELD_TYPES.get(name):
        return engine.EXT_NORMALIZERS[name](v)       # vix_steps / after_loss / roll / pm_grid (JSON objects)
    if name == 'universe' and types is not None and typ == types.get('universe') and 'dict' in typ:
        return universe.coerce(v)       # PortfolioConfig.universe: validated in optlab/universe.py
    if name == 'event_window' and typ == FIELD_TYPES.get(name):
        if isinstance(v, str) and v.strip().lower() in ('before_expiry', 'before expiry', 'expiry'):
            return 'before_expiry'
        try:
            n = float(v) if not isinstance(v, bool) else math.nan
        except (TypeError, ValueError):
            n = math.nan
        if not math.isfinite(n) or n != int(n) or not 1 <= n <= 252:
            raise ValueError("event_window must be 'before_expiry' or a whole number of sessions from 1 to 252")
        return int(n)
    if v is None:
        if nullable:
            return None
        raise ValueError(f'{name} cannot be null')
    if name in ('start', 'end'):
        try:
            return pd.Timestamp(str(v)).strftime('%Y-%m-%d')
        except (ValueError, TypeError) as e:
            raise ValueError(f'{name}: not a date: {v!r}') from e
    if base == 'bool':
        if isinstance(v, bool):
            return v
        if v in (0, 1):
            return bool(v)
        raise ValueError(f'{name} must be true or false')
    if base == 'int':
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v != int(v):
            raise ValueError(f'{name} must be a whole number')
        return int(v)
    if base == 'float':
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ValueError(f'{name} must be a number')
        return float(v)
    if not isinstance(v, str):
        raise ValueError(f'{name} must be a string')
    if name in ('ticker', 'benchmark'):
        v = v.strip().upper()
        if name == 'benchmark' and not data.TICKER_RE.match(v):
            raise ValueError(f'{name}: bad symbol {v!r}')
    if name in choices and v not in choices[name]:
        raise ValueError(f"{name} must be one of: {', '.join(choices[name])}")
    return v


def config_kwargs(raw: dict | None) -> tuple[dict, list[str]]:
    """Config kwargs from a partial dict over the defaults, plus one message per field that failed to coerce
    (that field keeps its default)."""
    kw = asdict(Config())
    errs = []
    for k, v in (raw or {}).items():
        if k not in FIELD_TYPES:
            continue                                     # tolerate extra keys from the client
        try:
            kw[k] = _coerce(k, v)
        except ValueError as e:
            errs.append(str(e))
    return kw, errs


def make_config(raw: dict | None, check: bool = True) -> Config:
    """Config from a partial dict over the defaults; HTTP 400 on bad types, choices or Config.problems()."""
    kw, errs = config_kwargs(raw)
    if errs:
        raise HTTPException(400, '; '.join(errs))
    cfg = Config(**kw)
    if check:       # check=True: the options-only endpoints (overlays come through make_overlay with check=False)
        probs = cfg.problems() + options_only_problems(cfg)
        if probs:
            raise HTTPException(400, ' '.join(probs))
    return cfg


def options_only_problems(cfg: Config) -> list[str]:
    return ([f'{cfg.structure} needs portfolio mode: the calls are written on the holdings and covered by their '
             'shares.'] if cfg.structure in engine.COVERED else []) + \
        (["put_underlyings and put_assigned 'hold' need portfolio mode: the puts are written on the holdings and "
          'assigned shares are delivered into them.'] if cfg.put_underlyings != 'none' or cfg.put_assigned != 'cash'
         else [])


def cc_scope(c: Config) -> str:
    """A covered call's underlyings in words."""
    return 'every holding' if c.cc_underlyings == 'all' else ', '.join(c.cc_underlyings)


def contracts_at_start(c: Config, p: dict) -> int:
    """Contracts the sizing rule would open at the starting capital ."""
    m = p['margin']
    if c.sizing == 'fixed':
        n = c.fixed_qty
    elif c.sizing == 'risk_pct':
        risk = p['max_loss'] if math.isfinite(p['max_loss']) else m
        n = math.floor(c.risk_pct * c.capital / risk) if risk > 0 and math.isfinite(risk) else 0
    else:
        n = math.floor(c.bp_pct * c.capital / m) if m > 0 and math.isfinite(m) else 0
    if c.max_contracts:
        n = min(n, c.max_contracts)
    if m > 0 and math.isfinite(m):
        n = min(n, math.floor(c.max_bp_util * c.capital / m))
    return max(int(n), 0)


def regime_rules(c: Config) -> list[str]:
    """The market-regime guard rails in words (entry session's close; no look-ahead)."""
    out = []
    if c.vix_min is not None or c.vix_max is not None:
        out.append('VIX ' + (f'{c.vix_min:g}–{c.vix_max:g}' if c.vix_min is not None and c.vix_max is not None
                             else f'≥ {c.vix_min:g}' if c.vix_min is not None else f'≤ {c.vix_max:g}'))
    if c.require_contango:
        out.append('VIX < VIX3M (contango)')
    if c.vix_pct_max is not None:
        out.append(f'VIX 1y percentile ≤ {c.vix_pct_max:g}')
    if c.iv_rank_min is not None or c.iv_rank_max is not None:
        out.append('IV rank ' + (f'{c.iv_rank_min:g}–{c.iv_rank_max:g}' if c.iv_rank_min is not None and
                                 c.iv_rank_max is not None else f'≥ {c.iv_rank_min:g}' if c.iv_rank_min is not None
                                 else f'≤ {c.iv_rank_max:g}') + ' (skip when missing)')
    if c.avoid_events:
        w = 'before expiry' if c.event_window == 'before_expiry' else f'within {c.event_window} sessions'
        out.append(f"no {'/'.join(c.avoid_events)} {w}" + (' (scheduled FOMC)' if 'FOMC' in c.avoid_events else ''))
    return out


def rules_table(c: Config) -> list[dict]:
    """The plain-language rules table."""
    legs_txt = ', '.join(f"{'short' if sd < 0 else 'long'} {k}{' wing' if rl == 'wing' else ''}"
                         f"{' far expiry' if rl == 'far' else ''}" for k, sd, rl in engine.structure_legs(c))
    rows = [
        ('Universe', f'options on {cc_scope(c)} (each holding its own chain, spot, dividend yield and rate), '
                     f'not adjusted, ≥{c.min_volume} contracts traded on entry day' if c.structure in engine.COVERED else
                     f"{'/'.join(data.INDEX_ROOTS[c.ticker]) if c.ticker in data.INDEX_UNDERLYINGS else c.ticker} "
                     f'options (not adjusted), ≥{c.min_volume} contracts traded per leg on entry day'
                     + (f'; data from {data.options_start(c.ticker)}' if c.ticker in data.INDEX_UNDERLYINGS else '')
                     if not c.put_multi() else
                     f"options on {'every holding' if c.put_underlyings == 'all' else ', '.join(c.put_underlyings)} "
                     f'(each holding its own chain, spot, dividend yield and rate), not adjusted, ≥{c.min_volume} '
                     'contracts traded on entry day'),
        ('Structure', f'{c.structure}: {legs_txt}'),
        ('Selection', struct_selection(c) or
         f"main legs: BS |Δ| closest to put {c.put_delta:.2f} / call {c.call_delta:.2f} (skip if miss > "
                      f"{c.max_delta_miss:.2f}); wings: " + (f'${c.wing_width:g} beyond' if c.wing_mode == 'width'
                                                            else f'|Δ| {c.wing_delta:.2f}')),
        ('Entry', f"{c.entry_freq}{f' ({c.every_n})' if c.entry_freq == 'every_n' else ''}, expiry nearest "
                  f"{c.target_dte} DTE in [{c.dte_min}, {c.dte_max}]{', monthly only' if c.monthly_only else ''}; "
                  'fill at the close'),
        ('Exit', '; '.join(x for x in [
            c.take_profit_pct and f'TP {c.take_profit_pct:g}% of premium', c.stop_loss_pct and
            f'SL {c.stop_loss_pct:g}% of premium', (c.take_profit_pct or c.stop_loss_pct) and f'({c.trigger})',
            c.exit_sessions_before_expiry and f'{c.exit_sessions_before_expiry} session(s) before expiry',
            c.exit_at_dte is not None and f'DTE ≤ {c.exit_at_dte}', c.max_hold_days and f'max {c.max_hold_days}d',
            c.exit_on_breach and 'short strike breached',
            'otherwise expiry at intrinsic' if c.put_assigned != 'hold' else
            'otherwise held to expiry: raw close below the strike → assigned (100 shares per contract bought at the '
            'strike into that holding and held)'] if x)),
        ('Sizing', {'bp_pct': f'floor({c.bp_pct:.0%} × equity / requirement per contract)',
                    'fixed': f'{c.fixed_qty} contracts', 'risk_pct': f'floor({c.risk_pct:.1%} × equity / max loss)'}
         [c.sizing] + (f', max {c.max_contracts}' if c.max_contracts else '') + BP_SPLIT_TEXT.get(c.bp_split, '')
         * (c.sizing == 'bp_pct')),
        ('Margin', f'{c.margin_model}' + (f' (±{c.pm_move:.0%} stress)' if c.margin_model == 'pm' else '') +
         f'; margin call → {c.margin_call}'),
        ('Guard rails', '; '.join(x for x in [
            f'BP use ≤ {c.max_bp_util:.0%}', c.max_open and f'max {c.max_open} open',
            c.dd_pause_pct and f'pause at {c.dd_pause_pct:g}% DD', c.min_credit and f'min credit {c.min_credit:.2f}',
            c.iv_min is not None and f'IV ≥ {c.iv_min:.0%}', c.iv_max is not None and f'IV ≤ {c.iv_max:.0%}',
            c.trend_sma and f'close > SMA{c.trend_sma}', c.avoid_earnings and 'no earnings before expiry',
            *regime_rules(c)] if x)),
        ('Costs', f'{c.fee_pct:.1%} of premium + ${c.commission:.2f}/contract/leg + {c.slippage_pct:.1%} slippage'),
        *fill_rules(c),
        *risk_rules(c),
        *roll_rules(c),
        *ext_rules(c),
        ('Account', f'${c.capital:,.0f}; idle cash interest {"on" if c.interest_on_cash else "off"}'),
        ('Premium', PREMIUM_TEXT[c.premium]),
        ('Rates', 'option pricing uses the Treasury rate at each option’s own expiry (lake.rates_daily curve)'
         if c.rate_match == 'expiry' else 'option pricing uses the 1M T-bill (3M before Aug 2001) for every expiry'),
        ('Range', f'{c.start} → {c.end}; benchmark ' + (
            f"{c.ticker} price + {data.INDEX_UNDERLYINGS[c.ticker]['q_proxy']} trailing dividend yield"
            if c.ticker in data.INDEX_UNDERLYINGS else f'{c.ticker} total return')),
    ]
    if c.structure in engine.COVERED:
        rows = [(r, s) for r, s in rows if r != 'Sizing'] + covered_rules(c)
    note = ext.pricing_note(c.structure, c.box_pricing, c.box_rate_spread_bps)    # box: modeled or market closes
    if note:
        rows.append(('Box pricing', note + (' Fills at the session close (fill_resolution minute does not apply).'
                                            if ext.box_rate(c) and c.fill_resolution == 'minute' else '')))
    note = ext.american_note(c)         # a box on an American-style underlying: early assignment not modeled
    if note:
        rows.append(('Assignment risk', note))
    return [{'rule': r, 'setting': s} for r, s in rows]


def struct_selection(c: Config) -> str | None:
    """The Selection rule for Collar / Calendar spread / Put and Call ratio spread / box spreads
    (optlab/structures_ext.py); None for the others."""
    if c.structure in ext.BOXES:
        long_ = c.structure == ext.LONG_BOX
        return (f"{'+C K1 / −C K2 / +P K2 / −P K1' if long_ else '−C K1 / +C K2 / −P K2 / +P K1'}, one expiry and one "
                f'option root: among the strikes listed for both calls and puts, K1 nearest close − {c.wing_width:g} / 2, '
                f'K2 nearest K1 + {c.wing_width:g} (the box width); worth K2 − K1 at expiry whatever the close; margin '
                + ('= the box value (a debit, paid in full)' if long_ else '= 100 × the width (the credit stays in cash)')
                + ' under every margin model')
    if c.structure == ext.COLLAR:
        put = (f'long put |Δ| closest to {c.put_delta:.2f}' if c.collar_put_mode == 'delta' else
               'long put: the OTM put of the same expiry whose close is nearest the call’s (zero cost)')
        return (f'short call BS Δ closest to {c.call_delta:.2f} (skip if miss > {c.max_delta_miss:.2f}); {put}; '
                'put ITM at expiry → ' + ('settled at intrinsic, shares kept' if c.collar_put_exercise == 'cash' else
                                          '100 shares per covered unit sold at the put strike'))
    if c.structure in ext.RATIOS:
        k, dl, side = ('put', c.put_delta, 'below') if c.structure == ext.RATIO else ('call', c.call_delta, 'above')
        short = (f'${c.wing_width:g} {side}' if c.wing_mode == 'width' else f'|Δ| closest to {c.wing_delta:.2f}')
        return (f'long 1 {k} BS |Δ| closest to {dl:.2f} (skip if miss > {c.max_delta_miss:.2f}); short '
                f"{c.ratio_shorts} {k}s {short} (same expiry, {'lower' if k == 'put' else 'higher'} strike); Reg-T "
                f"margin = the {k} spread's debit + {c.ratio_shorts - 1} naked short {k}(s)"
                + ('; unlimited loss above the upper breakeven' if k == 'call' else ''))
    if c.structure == ext.CALENDAR:
        k = c.calendar_kind
        strike = ('strike nearest the close' if c.calendar_strike == 'atm' else
                  f"strike at BS |Δ| closest to {c.put_delta if k == 'put' else c.call_delta:.2f}")
        return (f'sell the near {k} (expiry nearest {c.target_dte} DTE), buy the same strike at the expiry nearest '
                f'{c.far_dte} DTE (in [{c.far_dte - ext.FAR_BELOW}, {c.far_dte + ext.FAR_ABOVE}], ≥{ext.MIN_GAP}d '
                f'later); {strike}; at the near expiry both legs close (far leg at its close); margin = net debit')
    return None


def fill_rules(c: Config) -> list[tuple[str, str]]:
    """Rules rows for the realism settings, only when they are on."""
    out = []
    if c.max_volume_pct is not None or c.impact_coef > 0:
        out.append(('Fills', '; '.join(x for x in [
            c.max_volume_pct is not None and f'at most {c.max_volume_pct:.0%} of each leg’s bar volume per entry and '
            'per exit fill (several legs: the thinnest); an exit’s remainder stays open and retries at the next close; '
            'expiry and margin-call liquidations uncapped',
            c.impact_coef > 0 and f'square-root impact {c.impact_coef:g} × price × √(contracts / bar volume) per leg, '
            'against you, on top of slippage'] if x)))
    if c.quotes is not None:
        out.append(('Quotes', f'{quotes.TABLE} (16:00 ET bid/ask, 2010-2023; no 2014, no 2021-01..06), series '
                    f'{c.quote_series}: selection on the mid (floored at intrinsic), sells fill at the bid and buys at '
                    'the ask (+ slippage_pct on top), marks at the mid; bid 0 never fills a sell; a leg without a quote '
                    'keeps its last mark and its exit waits for the next quoted session; AM monthlies settle on Cboe\'s '
                    'SET (special opening quotation) of their settlement morning, on the SPX open when Cboe has no '
                    'SET that day (am_settle_proxy counts these), SPXW on the close'))
    if c.early_assignment == 'rule':
        out.append(('Early assignment', f'short single-leg options within {c.early_assign_dte} session(s) of expiry '
                    f'and ≥ {c.early_assign_itm:.0%} in the money are assigned at the close when extrinsic value < '
                    'the dividend going ex next session (calls) or the carry K × r × days / 365 (puts)'))
    return out


LIQUIDATION_TEXT = {'largest_req': 'options by largest requirement, then stock pro rata',
                    'least_profitable': 'every option position and stock holding by unrealized P&L, worst first (LEAN)',
                    'stock_first': 'stock pro rata, then options by largest requirement',
                    'options_first': 'options by unrealized P&L (worst first), then stock pro rata'}


def risk_rules(c: Config) -> list[tuple[str, str]]:
    """Rules rows for the margin-call policy and risk controls, only when one is set."""
    out = []
    pol = [c.maint_rate is not None and f'stock maintenance {c.maint_rate:.0%}',
           c.margin_buffer and f'call at requirement > equity × {1 + c.margin_buffer:g}',
           c.liquidation_order != 'largest_req' and f'liquidate {LIQUIDATION_TEXT[c.liquidation_order]}',
           c.liquidate_to is not None and f'liquidate down to {c.liquidate_to:.0%} of equity',
           c.margin_warn_pct is not None and f'warn at ≤ {c.margin_warn_pct:.0%} headroom']
    if any(pol):
        out.append(('Margin policy', '; '.join(x for x in pol if x)))
    risk = [c.portfolio_dd_stop is not None and
            f"drawdown > {c.portfolio_dd_stop:.0%} → close all options{' and sell the stock' if c.dd_stop_scope == 'all' else ''}"
            ', pause entries until ' + (f'{int(c.dd_resume)} sessions pass' if c.dd_resume >= 1 else
                                        f'the drawdown is back under {c.dd_resume:.0%}'),
            c.max_name_exposure is not None and f'stock + short-put notional ≤ {c.max_name_exposure:.0%} of equity '
            'per underlying (entries sized down or skipped)',
            c.max_sector_exposure is not None and f'stock + short-put notional ≤ {c.max_sector_exposure:.0%} of '
            'equity per sector (entries sized down or skipped)',
            c.trailing_stop_pct is not None and f'trailing stop {c.trailing_stop_pct:.0%} of premium below the best P&L']
    if any(risk):
        out.append(('Risk controls', '; '.join(x for x in risk if x)))
    return out


def roll_rules(c: Config) -> list[tuple[str, str]]:
    """The Rolling row of the rules table, only when roll_on is set."""
    if c.roll_on is None:
        return []
    when = {'tested': 'the underlying closes through a short strike'
                      + (f' or a short leg’s |Δ| > {c.roll_delta:g}' if c.roll_delta is not None else ''),
            'dte': f'{c.roll_dte} calendar days or fewer to expiry'}
    trig = ' or '.join(when[k] for k in ('tested', 'dte') if c.roll_on in (k, 'both'))
    return [('Rolling', f'at the close when {trig} (after take profit / stop loss, never on expiry day): buy it back and '
             'open the same structure by the normal selection' + (f', {c.roll_out_dte} days further out'
                                                                  if c.roll_out_dte else '')
             + ('; only for a net credit' if c.roll_for_credit else '')
             + f"; {'same contracts' if c.roll_qty == 'same' else 're-sized on current equity'}"
             + (f'; at most {c.max_rolls} roll(s) per position' if c.max_rolls is not None else '')
             + f"; a roll that can’t happen → {'hold' if c.roll_fallback == 'hold' else 'close'}")]


def ext_rules(c: Config) -> list[tuple[str, str]]:
    """Rules rows for vix_steps, after_loss, roll (same strike) and pm_grid, only when set."""
    out = []
    if c.vix_steps is not None:
        st = engine.norm_vix_steps(c.vix_steps)
        bands, lo = [], None
        for up, f in st:
            bands.append(f"{'VIX ≥ ' + format(lo, 'g') if up is None else ('VIX < ' if lo is None else f'{lo:g}–')
                            + format(up, 'g')}: {f:.0%}")
            lo = up
        out.append(('VIX sizing', 'target total requirement by the entry close’s VIX (' + ', '.join(bands)
                    + f'), capped at {c.max_bp_util:.0%}; each entry adds '
                    + (f'{c.vix_tranche:.0%} of the target (at least one contract)' if c.vix_tranche is not None
                       else 'up to the target') + '; above the target (VIX fell) no entries, nothing is cut'))
    a = engine.norm_after_loss(c.after_loss)
    if a is not None:
        n = f" (n capped at {a['max_steps']})" if a['max_steps'] is not None else ''
        out.append(('After a loss', (f"martingale: entry budget × {a['factor']:g}^n after n consecutive losses{n}, "
                                     + (f"total requirement ≤ {a['cap_bp']:.0%} of equity" if a['cap_bp'] is not None
                                        else 'up to the buying-power limit') + ' instead of the VIX target'
                                     if a['mode'] == 'martingale' else
                                     f"anti-martingale: entry budget ÷ {a['factor']:g}^n after n consecutive losses{n}, "
                                     'at least one contract')
                    + '; a loss = a closed position (a roll chain: once it ends) with net P&L < 0; '
                    + ('a win resets n' if a['reset'] == 'win' else 'a win lowers n by one')))
    r = engine.norm_roll(c.roll)
    if r is not None:
        out.append(('Roll', f"at the close with ≤ {r['at_dte']} DTE"
                    + (' when the buy-back incl. slippage ≥ the credit' if r['when'] == 'unprofitable' else '')
                    + f": buy back, sell the expiry nearest {r['target_dte']} DTE in [{r['dte_range'][0]}, "
                    f"{r['dte_range'][1]}] " + ('at the same strike (else the nearest listed one further out of the '
                                                'money: strike_changed)' if r['same_strike'] else 'at the target delta')
                    + f'; the same contracts up to the {c.max_bp_util:.0%} buying-power limit (the rest closed)'
                    + (f"; at most {r['max_rolls']} roll(s) per chain" if r['max_rolls'] is not None else '')))
    if c.margin_model == 'pm' and c.pm_grid is not None:
        mv, vs, rule = engine.pm_grid_points(c, c.ticker)
        g = engine.norm_pm_grid(c.pm_grid)
        out.append(('PM grid', f'worst loss over {len(mv)} moves ({rule}) × IV shifts '
                    + ', '.join(f'{v:+.0%}' for v in vs) + f", per position; at least ${g['min_per_contract']:g} per "
                    'contract; requirement > equity → margin call'))
    return out


BP_SPLIT_TEXT = {'equal': '; split equally over the underlyings (bp_pct / N each), a session’s later entries see '
                          'its earlier ones’ margin',
                 'weight': '; split over the underlyings by holding weight (bp_pct × weight / sum of weights), a '
                           'session’s later entries see its earlier ones’ margin'}


def covered_rules(c: Config) -> list[tuple[str, str]]:
    """The covered-call rows of the rules table."""
    basis = {'cost': 'average price paid per share (incl. trading costs and DRIP buys)',
             'net_premium': 'average price paid per share minus the covered calls’ realized net P&L per share'}
    return [
        ('Sizing', f'per holding ({cc_scope(c)}): one call per 100 shares held and not already covered'
                   + (f', at most {c.fixed_qty} per entry' if c.sizing == 'fixed' else '')
                   + (f', max {c.max_contracts} per entry' if c.max_contracts else '')
                   + '; under 100 shares or no free round lot → that holding is skipped (logged)'),
        ('Covered call', f'no margin beyond the shares (contracts left uncovered by a share sale carry naked margin); '
                         f'ITM at expiry → shares called away at the strike, then '
                         + {'rebuy': 'bought back at the next session’s close, only as many as free cash (incl. the '
                                     'money market) pays for, never on margin; the rest is retried on entry dates until '
                                     'a scheduled/drift rebalance',
                            'rebuy_margin': 'all bought back at the next session’s close, on margin if cash is short',
                            'cash': 'the proceeds stay cash until a scheduled/drift rebalance'}[c.called_away]
                         + ('; early assignment before an ex-date by the rule (see Early assignment)'
                            if c.early_assignment == 'rule' else
                            '; early assignment before ex-dividend not modeled (flagged)')),
        ('Re-enter after rebuy', 'off: after a buy-back the next call waits for the next scheduled entry date'
         if not c.cc_reenter_after_rebuy or c.called_away == 'cash' else
         'sell a new call the day shares are bought back: the holding’s free round lots get a call at that session’s '
         'close (normal selection rules and basis guard), instead of waiting for the next scheduled entry date'),
        ('Round lots', 'off: a holding under a round lot waits until it grows' if not c.cc_round_lots else
         'on: each entry date, every covered holding is bought up to its next 100 shares from free cash (cash incl. '
         'the money market; never a loan or a sale), cheapest first; scheduled/drift rebalances keep 100 × open calls '
         'per holding, so weights drift above target while calls are open'),
        ('Cost-basis guard', 'off' if c.min_strike_vs_basis is None else
         f'strike ≥ each holding’s {basis[c.basis_mode]} × {1 + c.min_strike_vs_basis:.2f}; below it → '
         + ('the lowest listed strike at or above it (same expiry)' if c.below_basis == 'next_strike'
            else 'skip the cycle')),
    ]


# ------------------------------------------------------------------------------------------- run payload

def _result_body(res: engine.Result, stats: dict, capital: float, stat_keys) -> dict:
    """stats, series, monthly, yearly, trades, exit_reasons, event_summary, events, data_quality."""
    d = res.daily
    s = {k: stats.get(k) for k in stat_keys}
    s.update({k: stats[k] for k in FILL_STAT_KEYS + ROLL_STAT_KEYS + COLLAR_STAT_KEYS + SIZING_STAT_KEYS
              + QUOTE_STAT_KEYS if k in stats})
    s.update({k: stats[k] for k in RISK_STAT_KEYS if k in stats and k not in s})
    if s['trades'] is None:
        s['trades'] = 0
    first = d.S_tr.dropna()
    bench = d.S_tr / first.iloc[0] * capital if len(first) else d.S_tr * np.nan
    # monthly / yearly returns (calendar-month and calendar-year returns)
    me = d.equity.resample('ME').last()
    m = me.pct_change()
    m.iloc[0] = me.iloc[0] / capital - 1
    ye = d.equity.resample('YE').last()
    yr = ye / ye.shift(1).fillna(capital) - 1
    by = bench.resample('YE').last()
    bret = by / by.shift(1).fillna(capital) - 1
    t = res.trades
    exit_reasons = [] if t.empty else [
        {'reason': r, 'count': int(g.shape[0]), 'pnl': float(g.pnl.sum())}
        for r, g in sorted(t.groupby('exit_reason'), key=lambda kv: -len(kv[1]))]
    ev = res.events
    summ = ev[ev.type != 'entry'].groupby(['type', 'detail']).size().rename('count').reset_index() \
        .sort_values('count', ascending=False, kind='stable') if len(ev) else pd.DataFrame()
    return {
        'stats': s,
        'series': {'date': list(d.index), 'equity': d.equity.to_numpy(), 'benchmark': bench.to_numpy(),
                   'drawdown': (d.equity / d.equity.cummax() - 1).to_numpy(),
                   'bench_drawdown': (bench / bench.cummax() - 1).to_numpy(), 'bp_util': d.bp_util.to_numpy(),
                   'margin': d.margin.to_numpy(), 'open': d.open.to_numpy(), 'spot': d.S.to_numpy(),
                   **({'money_market': d.money_market.to_numpy()} if 'money_market' in d and
                      (d.money_market != 0).any() else {})},
        'monthly': [{'year': i.year, 'month': i.month, 'ret': v} for i, v in m.items()],
        'yearly': [{'year': i.year, 'ret': v, 'bench': bret.get(i, np.nan)} for i, v in yr.items()],
        'trades': records(t), 'exit_reasons': exit_reasons, 'event_summary': records(summ),
        'events': records(ev.head(MAX_EVENTS)), 'data_quality': res.data_quality,
        **({'options_monthly': records(res.options_monthly)} if res.options_monthly is not None else {})}


def _new_id() -> tuple[str, datetime]:
    created = datetime.now(timezone.utc)
    return f'{created:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}', created


def report_block(run: dict) -> dict:
    """The run's `report` (QuantStats extended metrics, top-10 drawdowns, rf used); never fails the run."""
    try:
        rep = clean(report.run_report(run))
    except Exception as e:  # noqa: BLE001 - extended stats are extra: a failure is reported, not raised
        return {'error': f'{type(e).__name__}: {e}'}
    capa = rep.get('capacity') or {}
    if 'median' in capa and isinstance(run.get('stats'), dict):     # estimated capacity in the run stats too
        run['stats'].update({'capacity_median': capa['median'], 'capacity_p5': capa['p5']})
    return rep


def run_payload(cfg: Config, res: engine.Result, store: data.Store, label: str | None, seconds: float) -> dict:
    rid, created = _new_id()
    run = {'id': rid, 'label': (label or '').strip() or f'{cfg.ticker} {cfg.structure}',
           'created_at': created.isoformat(timespec='seconds'), 'seconds': round(seconds, 2),
           'lake_snapshot': store.snapshot, 'config': res.config,
           **_result_body(res, res.stats, cfg.capital, STAT_KEYS), 'rules': rules_table(cfg)}
    w = engine.no_entry_warning(res)
    run['warnings'] = [w] if w else []
    run['data_warnings'] = coverage.safe_check(cfg, res.daily.index, res)     # optlab/coverage.py
    if res.journal_summary:     # the audit journal itself is a sidecar file (save_run), only its summary is here
        run['journal_summary'] = res.journal_summary
    run['report'] = report_block(run)
    return run


# ------------------------------------------------------------------------------------------- portfolio

PFIELD_TYPES = {f.name: f.type for f in fields(PortfolioConfig) if f.name != 'holdings'}
PCHOICES = {'rebalance': portfolio.REBALANCES, 'margin_model': portfolio.MARGIN_MODELS,
            'margin_call': portfolio.MARGIN_CALLS, 'dividends': portfolio.DIVIDENDS}
P_STAT_KEYS = STAT_KEYS + ['interest_paid', 'interest_earned', 'max_gross_leverage',
                           'avg_gross_leverage', 'max_loan', 'rebalance_count', 'turnover', 'margin_calls',
                           'stock_costs', 'dividends_received', 'fund_expenses', 'avg_expense_ratio'] + CC_STAT_KEYS \
    + PUT_STAT_KEYS
P_SWEEPABLE = {'leverage': (0.5, 2.0, 0.25), 'drift_pct': (1, 20, 1), 'cost_bps': (0, 50, 5),
               'margin_spread': (0.0, 0.05, 0.005)}
MAX_REBALANCES = 3000
_SPY_PUT = {}   # the default Config: SPY 30-delta monthly put, 30% of buying power
_STRANGLE = dict(structure='Short strangle', put_delta=0.16, call_delta=0.16, entry_freq='monthly', target_dte=45,
                 dte_min=35, dte_max=60, monthly_only=True, take_profit_pct=50.0, exit_at_dte=21,
                 exit_sessions_before_expiry=0, bp_pct=0.30, max_open=2, max_bp_util=0.90)
_COVERED = dict(ticker='KO', structure='Covered call', call_delta=0.15, target_dte=35, dte_min=28, dte_max=49,
                monthly_only=False, entry_freq='weekly', take_profit_pct=60.0, exit_sessions_before_expiry=0)
P_PRESETS = [
    ('100% SPY', 'Buy and hold the S&P 500 ETF, dividends reinvested, rebalanced quarterly (a no-op for one '
     'holding except to invest cash).', dict(holdings=[{'symbol': 'SPY', 'weight': 1.0}]), None),
    ('60/40 SPY/IEF', '60% S&P 500, 40% 7-10 year Treasuries, rebalanced quarterly.',
     dict(holdings=[{'symbol': 'SPY', 'weight': 0.6}, {'symbol': 'IEF', 'weight': 0.4}]), None),
    ('Megacap tech equal weight', 'AAPL, MSFT, NVDA, GOOGL, AMZN and META at 1/6 each, rebalanced quarterly.',
     dict(holdings=[{'symbol': s, 'weight': 1 / 6} for s in ('AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META')]),
     None),
    ('All-weather-ish', 'VTI 40%, TLT 30%, IEF 15%, GLD 15%, rebalanced quarterly.',
     dict(holdings=[{'symbol': 'VTI', 'weight': 0.40}, {'symbol': 'TLT', 'weight': 0.30},
                    {'symbol': 'IEF', 'weight': 0.15}, {'symbol': 'GLD', 'weight': 0.15}]), None),
    ('100% SPY + SPY 30Δ put overlay at 30% of margin excess',
     'Fully invested in SPY, plus a monthly 30-delta short SPY put near 30 DTE sized at 30% of the margin excess '
     'the shares leave (Reg-T). Starts 2024-02-01, where option data begins.',
     dict(holdings=[{'symbol': 'SPY', 'weight': 1.0}], start='2024-02-01'), _SPY_PUT),
    ('60/40 + SPY 16Δ strangle overlay',
     '60/40 SPY/IEF plus a monthly 16-delta SPY short strangle near 45 DTE (50% take profit, close at 21 DTE, '
     'up to 2 open), sized at 30% of the margin excess. Starts 2024-02-01.',
     dict(holdings=[{'symbol': 'SPY', 'weight': 0.6}, {'symbol': 'IEF', 'weight': 0.4}], start='2024-02-01'),
     _STRANGLE),
    ('KO + 15Δ covered call, 60% take profit',
     'About 1,000 KO shares (dividends paid to cash, no rebalancing) with one 15-delta call per 100 shares near '
     '35 DTE, checked weekly; closed at 60% of the premium, otherwise held to expiry. Shares called away are bought '
     'back at the next close. Starts 2024-02-01.',
     dict(holdings=[{'symbol': 'KO', 'weight': 1.0}], start='2024-02-01', capital=62_000.0, rebalance='none',
          dividends='cash'), _COVERED),
]


def _mix(*hs) -> dict:
    """Holdings from (symbol, weight) pairs, rebalanced yearly (famous mixes and factor sleeves below)."""
    return dict(holdings=[{'symbol': s, 'weight': w} for s, w in hs], rebalance='yearly')


# Famous asset mixes and factor sleeves, rebalanced yearly (docs/DEBUGGING.md §4 "Presets"). Every fund maps to an
# ETF in lake.prices_adjusted from 2016-01-04. Weights checked 2026-12-07 against Portfolio Charts
# (portfoliocharts.com/portfolios/<name>) and Lazy Portfolio ETF (lazyportfolioetf.com/allocation/<name>); where
# they differ, the author's book wins and the choice is noted. Substitutions (the source's fund -> the lake's ETF):
# 3-7y Treasuries (IEI) -> IEF; all-world ex-US (VEU) -> VEA (+ VWO for emerging markets where the source splits
# them); large-cap (VV) / S&P 500 fund (VOO) -> SPY; small-cap blend (IJR) -> IWM; international small-cap value
# (DLS) -> VEA (no developed small-value ETF in the lake); emerging-markets value -> VWO.
FAMOUS_P_PRESETS = [
    # John Bogle, The Little Book of Common Sense Investing; Vanguard Balanced Index (total stock / total bond).
    # Portfolio Charts uses intermediate Treasuries for the 40%; the total bond market (BND) follows Bogle's fund.
    ('Classic 60/40 (Bogle), yearly', 'VTI 60%, BND 40%, rebalanced yearly. Source: John Bogle, The Little Book of '
     'Common Sense Investing (Vanguard Balanced Index).', _mix(('VTI', 0.60), ('BND', 0.40)), None),
    # Ray Dalio via Tony Robbins, MONEY: Master the Game (2014): 30 stocks / 40 long Treasuries / 15 intermediate
    # Treasuries / 7.5 gold / 7.5 commodities (Portfolio Charts rounds the last two to 8 / 7).
    ('Dalio All Weather, yearly', 'VTI 30%, TLT 40%, IEF 15%, GLD 7.5%, DBC 7.5%, rebalanced yearly. Source: Ray '
     'Dalio in Tony Robbins, MONEY: Master the Game (2014); intermediate Treasuries IEI -> IEF.',
     _mix(('VTI', 0.30), ('TLT', 0.40), ('IEF', 0.15), ('GLD', 0.075), ('DBC', 0.075)), None),
    # Harry Browne, Fail-Safe Investing (1999): 25% each stocks, long Treasuries, T-bills, gold.
    ('Browne Permanent Portfolio, yearly', 'VTI, TLT, BIL (T-bills) and GLD at 25% each, rebalanced yearly. Source: '
     'Harry Browne, Fail-Safe Investing (1999).', _mix(('VTI', 0.25), ('TLT', 0.25), ('BIL', 0.25), ('GLD', 0.25)),
     None),
    # Tyler, Portfolio Charts ("The Golden Butterfly"): 20% each total market, small-cap value, long and short
    # Treasuries, gold.
    ('Golden Butterfly, yearly', 'VTI, IJS (small-cap value), TLT, SHY and GLD at 20% each, rebalanced yearly. '
     'Source: Tyler, Portfolio Charts (portfoliocharts.com).',
     _mix(('VTI', 0.20), ('IJS', 0.20), ('TLT', 0.20), ('SHY', 0.20), ('GLD', 0.20)), None),
    # Warren Buffett, 2013 Berkshire Hathaway shareholder letter: 90% a very low-cost S&P 500 index fund, 10%
    # short-term government bonds.
    ('Buffett 90/10, yearly', 'SPY 90%, SHY 10%, rebalanced yearly. Source: Warren Buffett, 2013 Berkshire '
     'Hathaway shareholder letter (S&P 500 index fund VOO -> SPY).', _mix(('SPY', 0.90), ('SHY', 0.10)), None),
    # Taylor Larimore, The Bogleheads' Guide to the Three-Fund Portfolio: international = 20% of the stocks; the
    # bond share is the investor's. Portfolio Charts' default 80/20 gives 64 / 16 / 20 (Lazy Portfolio ETF's
    # 50 / 30 / 20 uses a larger international share than Larimore suggests).
    ('Bogleheads three-fund, yearly', 'VTI 64%, VXUS 16%, BND 20%, rebalanced yearly. Source: Taylor Larimore, The '
     "Bogleheads' Guide to the Three-Fund Portfolio (international 20% of stocks; 80/20 per Portfolio Charts).",
     _mix(('VTI', 0.64), ('VXUS', 0.16), ('BND', 0.20)), None),
    # David Swensen, Unconventional Success (2005): 30 US stocks / 15 developed ex-US / 5 emerging / 20 REITs /
    # 15 TIPS / 15 US Treasuries (intermediate, per Portfolio Charts).
    ('Swensen (Unconventional Success), yearly', 'VTI 30%, VEA 15%, VWO 5%, VNQ 20%, TIP 15%, IEF 15%, rebalanced '
     'yearly. Source: David Swensen, Unconventional Success (2005).',
     _mix(('VTI', 0.30), ('VEA', 0.15), ('VWO', 0.05), ('VNQ', 0.20), ('TIP', 0.15), ('IEF', 0.15)), None),
    # Larry Swedroe and Kevin Grogan, Reducing the Risk of Black Swans (2014): 15 US small value / 7.5 developed
    # small value / 7.5 emerging value / 70 intermediate Treasuries (Portfolio Charts rounds to 8 / 7).
    ('Larry Swedroe (Larry Portfolio), yearly', 'IJS 15%, VEA 7.5%, VWO 7.5%, IEF 70%, rebalanced yearly. Source: '
     'Larry Swedroe and Kevin Grogan, Reducing the Risk of Black Swans (2014); international small value -> VEA, '
     'emerging value -> VWO (no value ETFs for them in the lake).',
     _mix(('IJS', 0.15), ('VEA', 0.075), ('VWO', 0.075), ('IEF', 0.70)), None),
    # Bill Schultheis, The Coffeehouse Investor: 40% bonds and 10% each large blend, large value, small blend,
    # small value, international, REITs.
    ('Coffeehouse (Schultheis), yearly', 'BND 40%; SPY, VTV, IWM, IJS, VEA and VNQ at 10% each, rebalanced yearly. '
     'Source: Bill Schultheis, The Coffeehouse Investor.',
     _mix(('BND', 0.40), ('SPY', 0.10), ('VTV', 0.10), ('IWM', 0.10), ('IJS', 0.10), ('VEA', 0.10), ('VNQ', 0.10)),
     None),
    # Mebane Faber and Eric Richardson, The Ivy Portfolio (2009): 20% each US stocks, foreign stocks, 10-year
    # Treasuries, REITs, commodities (the book's GSCI -> GSG). Buy and hold here; the book's timing rule is not
    # applied.
    ('Faber Ivy 5, yearly', 'VTI, VEA, IEF, VNQ and GSG at 20% each, rebalanced yearly (no timing rule). Source: '
     'Mebane Faber and Eric Richardson, The Ivy Portfolio (2009).',
     _mix(('VTI', 0.20), ('VEA', 0.20), ('IEF', 0.20), ('VNQ', 0.20), ('GSG', 0.20)), None),
    # Babylonian Talmud, Bava Metzia 42a ("a third in land, a third in merchandise, a third at hand"), as Roger
    # Gibson's Talmud portfolio on Lazy Portfolio ETF: stocks / real estate / bonds in thirds.
    ('Talmud 1/3s, yearly', 'VTI, VNQ and BND at 1/3 each, rebalanced yearly. Source: Babylonian Talmud, Bava Metzia '
     "42a (Roger Gibson's Talmud portfolio).", _mix(('VTI', 1 / 3), ('VNQ', 1 / 3), ('BND', 1 / 3)), None),
    # Factor sleeves: one ETF per factor, index per the issuer (Vanguard CRSP, S&P, MSCI).
    ('Factor: market (VTI), yearly', 'VTI 100% (CRSP US Total Market).', _mix(('VTI', 1.0)), None),
    ('Factor: small value (IJS), yearly', 'IJS 100% (S&P SmallCap 600 Value).', _mix(('IJS', 1.0)), None),
    ('Factor: value (VTV), yearly', 'VTV 100% (CRSP US Large Cap Value).', _mix(('VTV', 1.0)), None),
    ('Factor: growth (VUG), yearly', 'VUG 100% (CRSP US Large Cap Growth).', _mix(('VUG', 1.0)), None),
    ('Factor: momentum (MTUM), yearly', 'MTUM 100% (MSCI USA Momentum).', _mix(('MTUM', 1.0)), None),
    ('Factor: min-vol (USMV), yearly', 'USMV 100% (MSCI USA Minimum Volatility).', _mix(('USMV', 1.0)), None),
    ('Factor: quality (QUAL), yearly', 'QUAL 100% (MSCI USA Sector Neutral Quality).', _mix(('QUAL', 1.0)), None),
    ('Factor blend, equal weight, yearly', 'IJS (small value), VTV (value), MTUM (momentum), USMV (min-vol) and '
     'QUAL (quality) at 20% each, rebalanced yearly: the five factor tilts, no market or growth sleeve.',
     _mix(('IJS', 0.20), ('VTV', 0.20), ('MTUM', 0.20), ('USMV', 0.20), ('QUAL', 0.20)), None),
]
P_PRESETS += FAMOUS_P_PRESETS


# ---- Famous stock-picking rules: point-in-time universe screens (optlab/universe.py FAMOUS, docs/DEBUGGING.md §4k),
# rebuilt on the first session of each year from the previous close. Their own block so other preset blocks added to
# P_PRESETS merge cleanly. Sources: momentum Jegadeesh & Titman (1993); low volatility Baker, Bradley & Wurgler (2011);
# magic formula Greenblatt, The Little Book That Beats the Market (2005); F-score Piotroski (2000); Dogs of the Dow
# O'Higgins & Downes, Beating the Dow (1991). Lake prices start 2016-01-04: low volatility needs a year of them
# (first signal 2016-12-30, so the presets start 2017), momentum 12 months plus the skipped one (it starts 2018).
_YEARLY = dict(holdings=[], start='2017-01-03', rebalance='yearly')
P_PRESETS_FAMOUS_SCREENS = [
    ('Momentum: top 30 by 12-1 month return (yearly)',
     'Each January, the 30 stocks with the highest total return from 12 months to 1 month ago among the 500 largest '
     'US-listed companies by market cap, equal weight (Jegadeesh & Titman 1993).',
     dict(_YEARLY, start='2018-01-02', universe={'screen': 'momentum', 'n': 30, 'rebalance': 'yearly'}), None),
    ('Low volatility: 50 calmest of the top 500 (yearly)',
     'Each January, the 50 stocks with the lowest daily volatility over the past year among the 500 largest by market '
     'cap, equal weight (Baker, Bradley & Wurgler 2011).',
     dict(_YEARLY, universe={'screen': 'low_volatility', 'n': 50, 'rebalance': 'yearly'}), None),
    ('Magic formula: top 30 (yearly)',
     "Greenblatt's magic formula: each January, the 30 best combined ranks of earnings yield (EBIT / enterprise value) "
     'and return on capital (EBIT / (net working capital + net fixed assets)) among the 500 largest by market cap, '
     'financials and utilities excluded, from 10-K figures filed before the date (The Little Book That Beats the '
     'Market, 2005).',
     dict(_YEARLY, universe={'screen': 'magic_formula', 'n': 30, 'rebalance': 'yearly'}), None),
    ('Piotroski F-score 8-9 value stocks (yearly)',
     'Each January, the cheapest fifth by book-to-market of the 1,000 largest companies, keeping those with an '
     'F-score of 8 or 9 (profitability, leverage and efficiency signals from the latest 10-K), up to 30, equal '
     'weight (Piotroski 2000). Few names qualify in some years.',
     dict(_YEARLY, universe={'screen': 'piotroski', 'n': 30, 'base_n': 1000, 'min_fscore': 8,
                             'rebalance': 'yearly'}), None),
    ('Dogs of the Dow: 10 highest yields (yearly)',
     'Each January, the 10 Dow 30 stocks with the highest trailing 12-month dividend yield, equal weight '
     "(O'Higgins & Downes, Beating the Dow, 1991). Dow membership from the committed spells file "
     'optlab/reference/djia_components.csv.',
     dict(_YEARLY, universe={'screen': 'dogs_of_dow', 'n': 10, 'rebalance': 'yearly'}), None),
]
P_PRESETS += P_PRESETS_FAMOUS_SCREENS

def _preset_options(pc: PortfolioConfig, kw: dict | None) -> dict | None:
    return None if kw is None else asdict(portfolio.overlay_config(Config(**kw), pc))


def portfolio_kwargs(raw: dict | None) -> tuple[dict, list[str]]:
    """PortfolioConfig kwargs from a partial dict over the defaults, plus one message per bad field."""
    kw = asdict(PortfolioConfig())
    errs = []
    for k, v in (raw or {}).items():
        if k == 'holdings':
            if not isinstance(v, list):
                errs.append('holdings must be a list of {symbol, weight}')
                continue
            hs = []
            for h in v:
                if not isinstance(h, dict) or not isinstance(h.get('symbol'), str):
                    errs.append('each holding needs a symbol and a weight')
                    continue
                s, w = h['symbol'].strip().upper(), h.get('weight')
                if not data.TICKER_RE.match(s):
                    errs.append(f'bad symbol {s!r}')
                elif isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w):
                    errs.append(f'{s}: weight must be a number')
                else:
                    hs.append({'symbol': s, 'weight': float(w)})
            kw['holdings'] = hs
        elif k in PFIELD_TYPES:
            try:
                kw[k] = _coerce(k, v, PFIELD_TYPES, PCHOICES)
            except ValueError as e:
                errs.append(str(e))
    return kw, errs


def make_portfolio(raw: dict | None) -> PortfolioConfig:
    """PortfolioConfig from a partial dict over the defaults; HTTP 400 on bad values or problems()."""
    kw, errs = portfolio_kwargs(raw)
    if errs:
        raise HTTPException(400, '; '.join(errs))
    pc = PortfolioConfig(**kw)
    probs = pc.problems()
    if probs:
        raise HTTPException(400, ' '.join(probs))
    return pc


def make_overlay(raw: dict | None, pc: PortfolioConfig, check: bool = True) -> Config | None:
    """The overlay Config (None = no overlay) on the portfolio's range, capital and account rules."""
    if raw is None:
        return None
    cfg = portfolio.overlay_config(make_config(raw, check=False), pc)
    if check:
        probs = cfg.problems()
        if probs:
            raise HTTPException(400, 'options: ' + ' '.join(probs))
    return cfg


def portfolio_rules(pc: PortfolioConfig, cfg: Config | None) -> list[dict]:
    ri, rm = portfolio.stock_rates(pc.margin_model, pc.pm_move)
    if cfg is not None and cfg.maint_rate is not None and pc.margin_model == 'reg_t':
        rm = cfg.maint_rate                     # the overlay's maint_rate (see Overlay: margin policy)
    reb = {'none': 'none (buy and hold)', 'drift': f'when any weight is more than {pc.drift_pct:g} points off target',
           'monthly': 'first session of each month', 'quarterly': 'first session of each quarter',
           'yearly': 'first session of each year'}[pc.rebalance]
    cash_w = 1 - sum(h['weight'] for h in pc.holdings)
    rows = [
        ('Holdings', ', '.join(f"{h['symbol']} {h['weight']:.1%}" for h in pc.holdings if h['weight'] > 0) +
         (f'; {cash_w:.1%} cash' if cash_w > 1e-9 else '') if pc.symbols() else 'none (all cash)'),
        ('Valuation', {'reinvest': 'prices_adjusted close_tr (dividends reinvested, DRIP)',
                       'cash': 'prices_adjusted close_adj (split-adjusted); dividends paid to cash on the ex-date, '
                               'invested at the next rebalance',
                       'money_market': 'prices_adjusted close_adj (split-adjusted); dividends swept to a money market '
                                       'at the 1M T-bill, never reinvested'}[pc.dividends] +
                      '; fractional shares; a missing price keeps the last one; a delisted holding is sold at its '
                      'last price'),
        *([('Fund fees', ', '.join(f'{s} {fees[s]:.2%}/yr' for s in pc.symbols() if s in fees) +
                         ' (from Yahoo; already inside the fund prices, reported, not deducted again)')]
          if (fees := data.fund_fees(pc.symbols())) else []),
        ('Rebalance', f'{reb}; stock exposure = {pc.leverage:g}× weight × equity; {pc.cost_bps:g} bps of traded value'),
        ('Margin', {'reg_t': f'Reg-T: stock {ri:.0%} initial / {rm:.0%} maintenance',
                    'pm': f'portfolio margin: stock {ri:.0%} of value (±{pc.pm_move:.0%} move)',
                    'cash': 'cash account: no loan, stock paid in full'}[pc.margin_model] +
         f"; margin call → {'close options (largest requirement first), then sell stock pro rata' if pc.margin_call == 'liquidate' else 'flag only'}"),
        ('Interest', f"cash {'earns the 1M T-bill' if pc.interest_on_cash else 'earns nothing'}; a loan pays T-bill + "
                     f'{pc.margin_spread:.2%}, daily /252'),
        ('Account', f'${pc.capital:,.0f}, one margin account shared by the stock and the overlay'),
        ('Range', f'{pc.start} → {pc.end}; benchmark {pc.benchmark} total return'),
    ]
    out = [{'rule': r, 'setting': s} for r, s in rows]
    if pc.universe is not None:     # the holdings row lists the members over the run; say how they are chosen
        out.insert(0, {'rule': 'Universe', 'setting': universe.label(pc.universe) + '; rebuilt point in time from '
                       "the previous session's close, delisted names included (optlab/universe.py)"})
    if cfg is not None:
        for row in rules_table(cfg):
            if row['rule'] in ('Account', 'Range', 'Margin'):
                continue
            if row['rule'] == 'Sizing' and cfg.sizing == 'bp_pct' and cfg.structure not in engine.COVERED:
                row = {'rule': 'Sizing', 'setting': (f'floor({cfg.bp_pct:.0%} × margin excess (equity − stock initial '
                                                     'requirement) / requirement per contract)'
                                                     if cfg.bp_base == 'excess' else
                                                     f'floor({cfg.bp_pct:.0%} × equity / requirement per contract) '
                                                     '(bp_base equity: on top of the stock requirement; stock + '
                                                     'options requirement ≤ equity)') +
                                                    (f', max {cfg.max_contracts}' if cfg.max_contracts else '') +
                                                    BP_SPLIT_TEXT.get(cfg.bp_split, '')}
            out.append({'rule': f"Overlay: {row['rule'].lower()}", 'setting': row['setting']})
        out.append({'rule': 'Overlay: data', 'setting':
                    f'SPX quotes {quotes.FIRST}..{quotes.LAST} ({quotes.TABLE}); stock on prices_adjusted'
                    if cfg.quotes else f'option bars from {data.options_start(cfg.ticker)}; no trades before'})
        if cfg.structure in engine.COVERED:
            out.append({'rule': 'Overlay: underlyings', 'setting': ', '.join(portfolio.cc_symbols(pc, cfg)) or 'none'})
        elif cfg.put_multi():
            out.append({'rule': 'Overlay: underlyings', 'setting': ', '.join(portfolio.put_symbols(pc, cfg)) or 'none'})
        if cfg.structure == 'Short put' and cfg.put_assigned == 'hold':
            out.append({'rule': 'Overlay: put assignment', 'setting':
                        'raw close below the strike at expiry → 100 shares per contract delivered into that holding '
                        'at the strike (cash − strike × shares, no trading cost) and held; ' +
                        ('early assignment by the rule (see Overlay: early assignment)' if cfg.early_assignment == 'rule'
                         else 'early assignment not modeled') +
                        ('; the account starts in cash and never rebalances: stock comes only from '
                                     'assignment' if portfolio.stock_from_puts_only(cfg) else
                                     '; a scheduled/drift rebalance trades them back to target'
                                     if pc.rebalance != 'none' else '')})
    else:
        out.append({'rule': 'Overlay', 'setting': 'none'})
    return out


def portfolio_payload(pc: PortfolioConfig, cfg: Config | None, pr: portfolio.PortfolioResult, label: str | None,
                      seconds: float, snapshot) -> dict:
    res, d = pr.res, pr.res.daily
    body = _result_body(res, pr.stats, pc.capital, P_STAT_KEYS)
    body['series'].update({'stock_value': d.stock_value.to_numpy(), 'options_value': d.options_value.to_numpy(),
                           'cash': d.cash.to_numpy(), 'loan': d.loan.to_numpy(),
                           'gross_leverage': d.gross_leverage.to_numpy(), 'interest_cum': d.interest_cum.to_numpy(),
                           'options_pnl_cum': d.options_pnl_cum.to_numpy()})
    rid, created = _new_id()
    hl = universe.label(pc.universe) if pc.universe is not None else holdings_label(pc.holdings)
    default = hl + ('' if cfg is None else f' + covered calls on {portfolio.cc_label(pc, cfg)}'
                                             if cfg.structure in engine.COVERED else
                                             f' + short puts on {portfolio.put_label(pc, cfg)}' if cfg.put_multi()
                                             else f' + {cfg.ticker} {cfg.structure}')
    if portfolio.stock_from_puts_only(cfg):
        default = default.replace(hl + ' + ', 'cash + ', 1)
    run = {'id': rid, 'kind': 'portfolio', 'label': (label or '').strip() or default,
           'created_at': created.isoformat(timespec='seconds'), 'seconds': round(seconds, 2),
           'lake_snapshot': snapshot, 'config': pr.config, **body,
           'holdings_series': pr.holdings_series, 'attribution': pr.attribution,
           'rebalances': records(pr.rebalances.head(MAX_REBALANCES)),
           'warnings': list(pr.warnings) + ([w] if cfg is not None and (w := engine.no_entry_warning(res)) else []),
           'data_warnings': (coverage.safe_check(cfg, res.daily.index, res) if cfg is not None
                             and cfg.structure not in engine.COVERED and not cfg.put_multi() else []),
           'cc_holdings': clean(pr.cc_holdings),
           **({'universe': clean(pr.universe)} if pr.universe else {}),
           'rules': portfolio_rules(pc, cfg)}
    if res.journal_summary:
        run['journal_summary'] = res.journal_summary
    run['report'] = report_block(run)
    return run


def run_portfolio(pc: PortfolioConfig, cfg: Config | None) -> portfolio.PortfolioResult:
    try:
        portfolio.check_covered(pc, cfg)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    covered = cfg is not None and cfg.structure in engine.COVERED
    store = get_store(cfg.ticker) if cfg is not None and not covered else None
    try:     # a covered call loads one Store per underlying, in parallel, through the process cache
        return portfolio.run(pc, cfg, store, stores=get_store)
    except ValueError as e:                              # no prices for a symbol / no sessions in range
        raise HTTPException(400, str(e)) from e


# ------------------------------------------------------------------------------------------- saved runs

_runs_lock = threading.Lock()
# sharpe = rf 0 (kept for old runs and readers); sharpe_excess = net of the mean 1M T-bill over the run (report.rf);
# options_pnl = the option positions' own P&L (no cash interest). Old index rows lack the last two (null).
SUMMARY_STATS = ('total_return', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', 'options_pnl', 'trades')


def summary(run: dict) -> dict:
    c = run.get('config', {})
    st = {k: run.get('stats', {}).get(k) for k in SUMMARY_STATS}
    # runs made by the assistant's Improve carry origin 'assistant' and their improve set id
    org = {k: run[k] for k in ('origin', 'improve_set') if run.get(k)}
    if run.get('kind') == 'portfolio':
        pc, oc = c.get('portfolio') or {}, c.get('options') or {}
        tk = oc.get('ticker')
        if oc.get('structure') in engine.COVERED:     # covered calls: the scope, not the first underlying
            u = oc.get('cc_underlyings', 'all')
            tk = 'all holdings' if u == 'all' or not isinstance(u, list) else ', '.join(u)
        elif oc.get('put_underlyings', 'none') != 'none' and oc.get('structure') == 'Short put':
            u = oc['put_underlyings']
            tk = 'all holdings' if u == 'all' or not isinstance(u, list) else ', '.join(u)
        return {'id': run['id'], 'kind': 'portfolio', 'label': run.get('label'), 'created_at': run.get('created_at'),
                'ticker': tk, 'structure': oc.get('structure'), 'start': pc.get('start'),
                'end': pc.get('end'), 'holdings': holdings_label(pc.get('holdings')), **st, **org}
    return {'id': run['id'], 'kind': 'options', 'label': run.get('label'), 'created_at': run.get('created_at'),
            'ticker': c.get('ticker'), 'structure': c.get('structure'), 'start': c.get('start'), 'end': c.get('end'),
            **st, **org}


def _write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(f'.tmp{os.getpid()}')
    tmp.write_text(json.dumps(obj, allow_nan=False, separators=(',', ':')))
    os.replace(tmp, path)


def _read_index() -> list[dict]:
    """The index, rebuilt from the run files when it is missing or unreadable."""
    try:
        return json.loads(INDEX.read_text())
    except (OSError, ValueError):
        rows = []
        for p in RUNS_DIR.glob('*.json'):
            if RUN_ID_RE.match(p.stem):
                try:
                    rows.append(summary(json.loads(p.read_text())))
                except (OSError, ValueError, KeyError):
                    continue
        if RUNS_DIR.exists():
            _write_json(INDEX, rows)
        return rows


def save_run(run: dict, res: engine.Result | None = None) -> None:
    """Write the run file and the index, then index the run into the analysis store (never fails the save). With
    the engine Result, its audit journal goes to results/webapp/journals/<id>.parquet (+ .account.parquet)."""
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    if res is not None and res.journal is not None and run.get('journal_summary') is not None:
        journal.write(RUNS_DIR, run['id'], res.journal, res.account)
        run['journal_summary']['file'] = f"journals/{run['id']}.parquet"
    with _runs_lock:
        _write_json(RUNS_DIR / f"{run['id']}.json", run)
        rows = [r for r in _read_index() if r['id'] != run['id']] + [summary(run)]
        _write_json(INDEX, rows)
    try:
        analysis.index_run(run)
    except Exception as e:  # noqa: BLE001 - the JSON file is the record; the store is rebuilt from it on start
        analysis.log.warning('analysis store: could not index run %s: %s', run['id'], e)


def load_run(run_id: str) -> dict:
    return json.loads(run_path(run_id).read_text())


def execute_options(cfg: Config, label: str | None = None, extra: dict | None = None) -> dict:
    """Run an options backtest, save it (file, index, analysis store) and return the Run (clean JSON)."""
    store = get_store(cfg.ticker)
    t0 = time.perf_counter()
    res = engine.run(cfg, store)
    secs = time.perf_counter() - t0
    if res.daily.empty:
        raise HTTPException(400, f'No {cfg.ticker} sessions between {cfg.start} and {cfg.end}.')
    run = clean({**run_payload(cfg, res, store, label, secs), **(extra or {})})
    save_run(run, res)
    return run


def execute_portfolio(pc: PortfolioConfig, cfg: Config | None, label: str | None = None,
                      extra: dict | None = None) -> dict:
    """Run a portfolio backtest (cfg = the overlay or None), save it and return the Run (clean JSON)."""
    t0 = time.perf_counter()
    pr = run_portfolio(pc, cfg)
    secs = time.perf_counter() - t0
    snap = pr.res.data_quality.get('lake_snapshot')
    run = clean({**portfolio_payload(pc, cfg, pr, label, secs, snap), **(extra or {})})
    save_run(run, pr.res)
    return run


def run_path(run_id: str) -> Path:
    p = RUNS_DIR / f'{run_id}.json'
    if not RUN_ID_RE.match(run_id) or not p.exists():
        raise HTTPException(404, f'no saved run {run_id!r}')
    return p


# ------------------------------------------------------------------------------------------- app

app = FastAPI(title='Optlab API', version='1.0')
app.add_middleware(CORSMiddleware, allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'],
                   allow_methods=['*'], allow_headers=['*'], expose_headers=['Content-Disposition'])
app.add_middleware(GZipMiddleware, minimum_size=2048)      # /api/market is ~1.3 MB of JSON, ~0.3 MB gzipped


@app.exception_handler(RequestValidationError)
async def _bad_request(_: Request, exc: RequestValidationError):
    msg = '; '.join(f"{'.'.join(str(p) for p in e.get('loc', []))}: {e.get('msg')}" for e in exc.errors())
    return JSONResponse({'detail': msg or 'invalid request'}, status_code=400)


@app.exception_handler(Exception)
async def _server_error(_: Request, exc: Exception):
    return JSONResponse({'detail': f'{type(exc).__name__}: {exc}'}, status_code=500)


class PreviewBody(BaseModel):
    config: dict[str, Any] = {}
    as_of: str | None = None


class BacktestBody(BaseModel):
    config: dict[str, Any] = {}
    label: str | None = None


class SweepBody(BaseModel):
    config: dict[str, Any] = {}
    param: str
    values: list[float]


class PortfolioPreviewBody(BaseModel):
    portfolio: dict[str, Any] = {}
    options: dict[str, Any] | None = None
    as_of: str | None = None


class PortfolioBacktestBody(BaseModel):
    portfolio: dict[str, Any] = {}
    options: dict[str, Any] | None = None
    label: str | None = None


class PortfolioSweepBody(BaseModel):
    portfolio: dict[str, Any] = {}
    options: dict[str, Any] | None = None
    param: str
    values: list[float]


@app.get('/api/meta')
def meta():
    structures = [{'name': n, 'category': 'sell' if n in SELL else 'buy', 'description': DESC.get(n, ''),
                   'legs': [{'kind': k, 'side': s, 'role': r} for k, s, r in legs],
                   'portfolio_only': n in engine.COVERED}
                  for n, legs in engine.STRUCTURES.items()]
    pdefs = PortfolioConfig()
    ppresets = []
    for n, d, kw, okw in P_PRESETS:
        pc = PortfolioConfig(**{**asdict(pdefs), **kw})
        ppresets.append({'name': n, 'description': d, 'portfolio': asdict(pc), 'options': _preset_options(pc, okw)})
    regime = {'event_kinds': list(engine.EVENT_KINDS), 'event_windows': engine.EVENT_WINDOWS,
              'vix_buckets': [b[2] for b in engine.VIX_BUCKETS],
              'units': {'vix_min': 'VIX points', 'vix_max': 'VIX points', 'vix_pct_max': 'percentile 0-100',
                        'iv_rank_min': 'IV rank 0-100', 'iv_rank_max': 'IV rank 0-100',
                        'event_window': "'before_expiry' or N sessions"},
              'data': {'market_regime_daily': 'from 2000-01-03 (VIX3M from 2006-07-17)',
                       'iv_rank_daily': '~5,600 option underlyings from 2024-02; iv_rank_252 needs 60+ obs in the '
                                        'last 365 days (SPY from 2024-04-29), iv_rank_all needs 20+; SPX from '
                                        '2026-01-30 (rank_252 from 2026-04-27)',
                       'macro_calendar_daily': 'FOMC (scheduled), CPI, NFP release dates'}}
    index_tickers = {k: {'name': v['name'], 'options_start': v['options_start'], 'note': v['note'],
                         'roots': data.INDEX_ROOTS.get(k, [k])} for k, v in data.INDEX_UNDERLYINGS.items()}
    return ok({'options_start': data.OPTIONS_START, 'defaults': asdict(Config()), 'structures': structures,
               'regime': regime, 'index_tickers': index_tickers,
               'box_costs': ext.BOX_COSTS,      # the builder sets these when a box spread is picked
               'presets': [{'name': n, 'description': d, 'config': asdict(Config(**kw))} for n, d, kw in PRESETS],
               'fields': fieldmeta.payload(),
               'entry_freqs': engine.ENTRY_FREQS, 'sweepable': {k: list(v) for k, v in SWEEPABLE.items()},
               'sweepable_times': intraday_api.sweepable_times(),   # intraday tab: entry_time / exit_time (ET minutes)
               'portfolio': {'defaults': asdict(pdefs), 'presets': ppresets, 'rebalances': portfolio.REBALANCES,
                             'margin_models': portfolio.MARGIN_MODELS,
                             'sweepable': {f'portfolio.{k}': list(v) for k, v in P_SWEEPABLE.items()} |
                             {f'options.{k}': list(v) for k, v in SWEEPABLE.items()}}})


@app.get('/api/symbols')
def symbols(q: str = '', limit: int = 20, indexes: bool = False):
    limit = min(max(int(limit), 1), 100)
    return ok(records(data.search_symbols(q, limit, indexes=indexes)))


@app.get('/api/ticker/{symbol}')
def ticker(symbol: str):
    return ok(ticker_info(get_store(symbol)))


@app.post('/api/ticker/{symbol}/refresh')
def ticker_refresh(symbol: str):
    t = symbol.strip().upper()
    fresh = t not in _stores
    s = get_store(t)
    if not fresh:
        with _ticker_lock(t):
            s.refresh()
    try:
        analysis.refresh_regime()
    except Exception as e:  # noqa: BLE001
        analysis.log.warning('analysis store: regime reload failed: %s', e)
    return ok(ticker_info(s))


@app.post('/api/preview')
def preview(body: PreviewBody):
    cfg = make_config(body.config)
    store = get_store(cfg.ticker)
    idx = store.underlying.index
    if body.as_of:
        try:
            want = pd.Timestamp(body.as_of)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, f'as_of: not a date: {body.as_of!r}') from e
        avail = idx[idx <= want]
        if not len(avail):
            raise HTTPException(400, f'as_of {want.date()} is before the first {cfg.ticker} price ({idx[0].date()})')
        when = avail.max()
    else:
        when = idx[-1]
    p = engine.preview(cfg, store, when)
    return ok(preview_json(p, None if 'error' in p else contracts_at_start(cfg, p), regime_json(cfg, store, p)))


def regime_json(cfg: Config, store: data.Store, p: dict) -> dict | None:
    """The preview session's market regime and the regime guard rails that would block its entry (None when the
    regime tables cannot be read: the preview itself must not fail on them)."""
    try:
        r = engine.regime_snapshot(cfg, store, p['date'], p.get('expiration'))
    except Exception as e:  # noqa: BLE001
        analysis.log.warning('regime snapshot failed: %s', e)
        return None
    for k in ('vix', 'vix3m', 'vvix'):
        r[k] = round(r[k], 2) if r[k] == r[k] else None
    for k in ('vix_pct', 'iv_rank', 'iv_pct'):
        r[k] = round(r[k], 1) if r[k] == r[k] else None
    return r


def preview_json(p: dict, contracts: int | None, regime: dict | None = None) -> dict:
    """The /api/preview object from engine.preview() (plus the session's regime, when given)."""
    if 'error' in p:
        return {'ok': False, 'date': p['date'], 'reason': p['error'], 'regime': regime}
    legs = [{'contract': r.contract, 'kind': r.kind, 'side': int(r.side), 'role': r.role, 'strike': r.strike,
             'price': r.px, 'delta': r.delta, 'iv': r.iv, 'volume': int(r.volume),
             **({'close': r.close} if 'close' in p['legs'] else {})} for r in p['legs'].itertuples()]
    return {'ok': True, 'date': p['date'], 'expiration': p['expiration'], 'dte': p['dte'], 'spot': p['S'],
            'legs': legs, 'credit': p['credit'], 'max_profit': p['max_profit'], 'max_loss': p['max_loss'],
            'breakevens': p['breakevens'], 'pop': p['pop'], 'margin_per_contract': p['margin'],
            'contracts_at_start': contracts, 'regime': regime,
            'pricing_note': p.get('pricing_note'), 'r_box': p.get('r_box'),
            'payoff': {'spot': p['grid'], 'expiry': p['expiry_pnl'], 'today': p['today_pnl']}}


@app.post('/api/backtest')
def backtest(body: BacktestBody):
    return JSONResponse(execute_options(make_config(body.config), body.label))


@app.post('/api/sweep')
def sweep(body: SweepBody):
    if body.param in intraday_api.TIME_PARAMS: return intraday_api.time_sweep(body)  # noqa: E701  # intraday tab
    if body.param not in FIELD_TYPES or FIELD_TYPES[body.param].replace('| None', '').strip() not in ('int', 'float'):
        raise HTTPException(400, f'{body.param!r} is not a numeric setting')
    if not 1 <= len(body.values) <= MAX_SWEEP:
        raise HTTPException(400, f'give 1 to {MAX_SWEEP} values')
    base = make_config(body.config, check=False)
    cfgs = []
    for v in body.values:
        c = _swept_config(base, body.param, v)
        probs = c.problems() + options_only_problems(c)
        if probs:
            raise HTTPException(400, f'{body.param}={v:g}: ' + ' '.join(probs))
        cfgs.append(c)
    store = get_store(base.ticker)
    rows = []
    for v, c in zip(body.values, cfgs):
        res_ = engine.run(c, store)     # exposure tab: the Result, for the capacity columns below
        st = res_.stats
        rows.append({'value': v, **{k: st.get(k, 0 if k == 'trades' else None) for k in SWEEP_KEYS},
                     **capacity_curve.sweep_extra(st, res_.trades, c.capital)})     # exposure tab
    return ok({'param': body.param, 'rows': rows})


def _swept_config(base: Config, param: str, v: float) -> Config:
    """base with param = v (ints rounded); target_dte widens the DTE window, exit_at_dte drops the session exit."""
    if not math.isfinite(v):
        raise HTTPException(400, f'{param}: {v} is not a number')
    kw = asdict(base)
    kw[param] = int(round(v)) if FIELD_TYPES[param].startswith('int') else float(v)
    if param == 'target_dte':
        kw['dte_min'], kw['dte_max'] = min(kw['dte_min'], int(v)), max(kw['dte_max'], int(v))
    if param == 'exit_at_dte':
        kw['exit_sessions_before_expiry'] = 0
    return Config(**kw)


@app.post('/api/portfolio/preview')
def portfolio_preview(body: PortfolioPreviewBody):
    pc = make_portfolio(body.portfolio)
    cfg = make_overlay(body.options, pc)
    as_of = None
    if body.as_of:
        try:
            as_of = pd.Timestamp(body.as_of)
        except (ValueError, TypeError) as e:
            raise HTTPException(400, f'as_of: not a date: {body.as_of!r}') from e
    covered = cfg is not None and cfg.structure in engine.COVERED
    try:
        portfolio.check_covered(pc, cfg)
        store = get_store(cfg.ticker) if cfg is not None and not covered else None
        p = portfolio.preview(pc, cfg, store, as_of, stores=get_store)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    ov = p.pop('overlay')
    if covered and 'overlay_symbol' in p:     # the card shows the first holding that can trade
        store = get_store(p['overlay_symbol'])
        cfg = replace(cfg, ticker=p['overlay_symbol'])
    p['overlay'] = None if ov is None else preview_json(ov, p.pop('overlay_contracts'), regime_json(cfg, store, ov))
    p.pop('overlay_contracts', None)
    return ok(p)


@app.post('/api/portfolio/backtest')
def portfolio_backtest(body: PortfolioBacktestBody):
    pc = make_portfolio(body.portfolio)
    return JSONResponse(execute_portfolio(pc, make_overlay(body.options, pc), body.label))


@app.post('/api/portfolio/sweep')
def portfolio_sweep(body: PortfolioSweepBody):
    if body.param in intraday_api.PF_TIME_PARAMS: return intraday_api.time_pf_sweep(body)  # noqa: E701  # intraday tab
    if not 1 <= len(body.values) <= MAX_SWEEP:
        raise HTTPException(400, f'give 1 to {MAX_SWEEP} values')
    scope, _, name = body.param.partition('.')
    base_pc = make_portfolio(body.portfolio)
    runs_ = []
    if scope == 'portfolio':
        if name not in PFIELD_TYPES or PFIELD_TYPES[name] not in ('int', 'float'):   # exposure tab: capital allowed
            raise HTTPException(400, f'{body.param!r} is not a numeric portfolio setting')
        base_cfg = make_overlay(body.options, base_pc)
        for v in body.values:
            if not math.isfinite(v):
                raise HTTPException(400, f'{body.param}: {v} is not a number')
            pc = PortfolioConfig(**{**asdict(base_pc), name: float(v)})
            probs = pc.problems()
            if probs:
                raise HTTPException(400, f'{body.param}={v:g}: ' + ' '.join(probs))
            runs_.append((v, pc, base_cfg if base_cfg is None else portfolio.overlay_config(base_cfg, pc)))
    elif scope == 'options':
        if name not in FIELD_TYPES or FIELD_TYPES[name].replace('| None', '').strip() not in ('int', 'float') \
                or name == 'capital':
            raise HTTPException(400, f'{body.param!r} is not a numeric options setting')
        base_cfg = make_overlay(body.options, base_pc, check=False)
        if base_cfg is None:
            raise HTTPException(400, f'{body.param}: there is no options overlay to sweep')
        for v in body.values:
            c = _swept_config(base_cfg, name, v)
            probs = c.problems()
            if probs:
                raise HTTPException(400, f'{body.param}={v:g}: ' + ' '.join(probs))
            runs_.append((v, base_pc, c))
    else:
        raise HTTPException(400, "param must be 'portfolio.<field>' or 'options.<field>'")
    rows = []
    for v, pc, c in runs_:
        pr_ = run_portfolio(pc, c)      # exposure tab: the result, for the capacity columns below
        st = pr_.stats
        rows.append({'value': v, **{k: st.get(k, 0 if k == 'trades' else None) for k in SWEEP_KEYS},
                     'options_pnl': st.get('options_pnl'), 'max_gross_leverage': st.get('max_gross_leverage'),
                     **capacity_curve.sweep_extra(st, pr_.res.trades, pc.capital)})     # exposure tab
    return ok({'param': body.param, 'rows': rows})


@app.get('/api/runs')
def runs():
    with _runs_lock:
        rows = _read_index()
    for r in rows:
        r.setdefault('kind', 'options')
    # index order is chronological: reversed + stable sort keeps same-second runs newest first
    return ok(sorted(reversed(rows), key=lambda r: r.get('created_at') or '', reverse=True))


@app.get('/api/runs/{run_id}')
def run_get(run_id: str):
    return Response(run_path(run_id).read_bytes(), media_type='application/json')


@app.delete('/api/runs/{run_id}')
def run_delete(run_id: str):
    p = run_path(run_id)
    with _runs_lock:
        p.unlink(missing_ok=True)
        tearsheet_path(run_id).unlink(missing_ok=True)
        journal.remove(RUNS_DIR, run_id)
        _write_json(INDEX, [r for r in _read_index() if r['id'] != run_id])
    try:
        analysis.remove_run(run_id)
    except Exception as e:  # noqa: BLE001
        analysis.log.warning('analysis store: could not remove run %s: %s', run_id, e)
    return ok({'ok': True})


@app.get('/api/runs/{run_id}/regimes')
def run_regimes(run_id: str):
    """regime_breakdown for one run: trades, win rate and P&L by VIX bucket at entry, contango vs backwardation,
    and whether a FOMC/CPI/NFP release fell inside the trade. Each dimension's rows sum to the run's trade P&L."""
    p = run_path(run_id)
    if not analysis.has_run(run_id):
        analysis.index_run(json.loads(p.read_text()))
    return ok(analysis.regimes(run_id))


def tearsheet_path(run_id: str) -> Path:
    return RUNS_DIR / f'{run_id}.tearsheet.html'


@app.get('/api/runs/{run_id}/report')
def run_report_json(run_id: str):
    """The run's `report` block (QuantStats extended metrics); computed now for runs saved before it existed."""
    run = json.loads(run_path(run_id).read_text())
    return ok(run.get('report') or report_block(run))


@app.get('/api/runs/{run_id}/tearsheet')
def run_tearsheet(run_id: str, refresh: bool = False):
    """QuantStats HTML tear sheet vs the run's benchmark, built on first request and cached next to the run JSON
    (results/webapp/<id>.tearsheet.html); rebuilt when the run file is newer or with ?refresh=1."""
    p = run_path(run_id)
    out = tearsheet_path(run_id)
    if refresh or not out.exists() or out.stat().st_mtime < p.stat().st_mtime:
        run = json.loads(p.read_text())
        if len(run.get('series', {}).get('equity') or []) < 3:
            raise HTTPException(400, f'run {run_id} has fewer than 3 sessions: no tear sheet')
        report.tearsheet_html(run, out)
    return FileResponse(out, media_type='text/html')


@app.get('/api/runs/{run_id}/trades.csv')
def run_trades_csv(run_id: str):
    run = json.loads(run_path(run_id).read_text())
    csv = pd.DataFrame(run.get('trades') or []).to_csv(index=False)
    return Response(csv, media_type='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{run_id}-trades.csv"'})


@app.get('/api/runs/{run_id}/rebalances.csv')
def run_rebalances_csv(run_id: str):
    run = json.loads(run_path(run_id).read_text())
    if run.get('kind') != 'portfolio':
        raise HTTPException(404, f'run {run_id} is an options run: it has no rebalances')
    csv = pd.DataFrame(run.get('rebalances') or [],
                       columns=['date', 'symbol', 'shares_delta', 'price', 'value', 'cost', 'reason']).to_csv(index=False)
    return Response(csv, media_type='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{run_id}-rebalances.csv"'})


def _journal_of(run_id: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    run_path(run_id)
    j = journal.read(RUNS_DIR, run_id)
    if j is None:
        raise HTTPException(404, f'run {run_id} has no audit journal (saved before journals existed, or with '
                                 'OPTLAB_JOURNAL=0): run its config again')
    return j


@app.get('/api/runs/{run_id}/journal')
def run_journal(run_id: str, start: str | None = None, end: str | None = None, date: str | None = None,
                kind: str | None = None, symbol: str | None = None, pid: int | None = None,
                offset: int = Query(0, ge=0), limit: int = Query(500, ge=1, le=5000), dates: bool = False):
    """The audit journal (optlab/journal.py), filtered and paginated, in execution order. kind: comma-separated
    row kinds, 'option' / 'stock' families or 'decision:<reason>'; symbol: underlyings or contracts. dates=true adds
    every session that has a matching row (the UI's prev/next-with-activity)."""
    rows, _ = _journal_of(run_id)
    try:
        f = journal.filter_rows(rows, start, end, kind, symbol, pid, date)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, f'bad filter: {e}') from e
    out = {'total': int(len(f)), 'offset': offset, 'limit': limit,
           'rows': journal.records(f.iloc[offset:offset + limit]),
           'kinds': sorted(rows.kind.dropna().unique().tolist()),
           'symbols': sorted(rows.symbol.dropna().unique().tolist())}
    if dates:
        out['dates'] = sorted({str(pd.Timestamp(x).date()) for x in f.date.unique()})
    return ok(out)


@app.get('/api/runs/{run_id}/journal.csv')
def run_journal_csv(run_id: str, start: str | None = None, end: str | None = None, kind: str | None = None,
                    symbol: str | None = None, pid: int | None = None):
    rows, _ = _journal_of(run_id)
    f = journal.filter_rows(rows, start, end, kind, symbol, pid)
    f = f.assign(date=pd.to_datetime(f.date).dt.strftime('%Y-%m-%d'))
    return Response(f.to_csv(index=False), media_type='text/csv',
                    headers={'Content-Disposition': f'attachment; filename="{run_id}-journal.csv"'})


@app.get('/api/runs/{run_id}/account')
def run_account(run_id: str, start: str | None = None, end: str | None = None, marks: bool = False):
    """Daily account snapshots (one per session): cash, stock, options value, equity, requirements, buying power
    used / available, loan, interest, the day's cash flow and reconciliation residual; marks=true adds each open
    leg's mark and how it was marked (bar / stale / model)."""
    _, acct = _journal_of(run_id)
    a = acct
    if len(a):
        d = pd.to_datetime(a.date)
        if start:
            a = a[d >= pd.Timestamp(start)]
        if end:
            a = a[pd.to_datetime(a.date) <= pd.Timestamp(end)]
        if not marks:
            a = a.drop(columns=['marks', 'holdings'], errors='ignore')     # exposure tab: holdings
    run = json.loads(run_path(run_id).read_text())
    return ok({'rows': journal.records(a), 'summary': run.get('journal_summary')})


app.include_router(__import__('webapp.anatomy', fromlist=['router']).router)  # anatomy tab (webapp/anatomy.py)


@app.get('/api/credit/{symbol}')
def credit_lookup(symbol: str):
    """Market Overview "Credit risk vs option volatility": one stock's balance-sheet default risk, what its options
    price, and how the two moved together (optlab/market_credit.py; memoized 15 min per symbol)."""
    from optlab import market_credit
    try:
        return ok(market_credit.lookup(symbol))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@app.get('/api/market')
def market_dashboard(refresh: bool = False):
    """The Market section: equity, volatility, options-breadth, rates and calendar data in one payload, computed in
    DuckDB (optlab/market.py) and memoized for 15 min; refresh=true rebuilds it. Legacy: the page uses
    /api/market/{tab}; this payload reads the same memoized shared queries."""
    return ok(market.market(refresh=refresh))


@app.get('/api/market/{tab}')
def market_tab(tab: str, refresh: bool = False):
    """One Market tab's payload (optlab/market_<tab>.py via the registry optlab/market_tabs.py), memoized per tab
    for 15 min; refresh=true marks every Market memo stale and rebuilds this tab."""
    from optlab import market_tabs
    if tab not in market_tabs.TABS:
        raise HTTPException(404, f"unknown market tab '{tab}' (one of {', '.join(market_tabs.TABS)})")
    return ok(market_tabs.get(tab, refresh=refresh))


@app.api_route('/api/{rest:path}', methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'])
def api_not_found(rest: str):
    raise HTTPException(404, f'no API route /api/{rest}')


# ------------------------------------------------------------------------------------------- SPA

@app.get('/{path:path}', include_in_schema=False)
def spa(path: str):
    """The built frontend (checked per request, so a later `npm run build` is picked up without a restart)."""
    index = DIST / 'index.html'
    if not index.exists():
        return JSONResponse({'detail': 'frontend not built: cd backtest/webapp/frontend && npm run build'}, 404)
    if path:
        f = (DIST / path).resolve()
        if f.is_file() and DIST.resolve() in f.parents:
            cache = 'public, max-age=31536000, immutable' if path.startswith('assets/') else 'no-cache'
            return FileResponse(f, headers={'Cache-Control': cache})
    return FileResponse(index, headers={'Cache-Control': 'no-cache'})


# ------------------------------------------------------------------------------------------- assistant

def mount(router) -> None:
    """Include a router ahead of the /api catch-all and the SPA fallback (webapp/assistant.py calls this)."""
    app.include_router(router)
    tail = [r for r in app.router.routes if getattr(r, 'name', '') in ('api_not_found', 'spa')]
    for r in tail:
        app.router.routes.remove(r)
        app.router.routes.append(r)


# assistant.py imports the helpers above and mounts its router when it finishes loading (either import order works)
from webapp import assistant  # noqa: E402,F401
from webapp import strategies  # noqa: E402,F401  - /api/strategies (saved strategies), mounted the same way
from webapp import exposure  # noqa: E402,F401  - exposure tab: /api/runs/{id}/greeks and /capacity
from webapp import intraday_api  # noqa: E402  # intraday tab: trade path, excursions, coverage, time sweeps
from webapp import next_api  # noqa: E402,F401  - Optlab Next: /api/next/* and the /next/ SPA (webapp/next/)
