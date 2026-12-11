"""Audit journal: every economic action of a backtest, day by day, with the numbers and the source data behind it.

engine.simulate() (and the portfolio Sleeve it drives) call the recorder below at each point where cash moves or a
rule decides something, in execution order. Nothing here feeds back into the simulation: the journal only reads the
engine's numbers, so building it never changes a result (the 62 baselines are the proof). Turn it off with
OPTLAB_JOURNAL=0 (overhead measurement).

Rows (`Journal.rows`, one per action; `seq` orders them within a day):
  option_open / option_close / option_settle / option_assigned   one per LEG: contract, action, contracts, fill price,
      the reference price (bar close, last close, model mark, intrinsic) and the rule that turned it into the fill
  option_adj      a multi-leg position whose fill is not the sum of its legs' reference prices (spread clamp,
                  an intraday TP/SL limit fill, a partly assigned covered call): the difference, with the reason
  option_fee      fee_pct x premium + commission per contract
  stock_buy / stock_sell   real shares x raw close (the sleeve trades close_tr / close_adj units: same dollars)
  stock_cost      cost_bps on the traded value
  dividend        cash dividends (or a DRIP reinvestment, cash_delta 0)
  interest        cash interest, margin-loan interest, money-market interest
  decision        every engine / sleeve event (guard rails, skips, margin calls, splits, rolls...) with `evidence`
Every row has `cash_delta`. `evidence` and `source` are dicts (JSON strings in the Parquet sidecar).

Daily account snapshots (`Journal.acct`, one per session) hold cash, stock, options value and how each leg was
marked, equity, requirements (also per underlying: `req_by` {symbol: [options, stock initial]}), buying power used /
available, loan and interest; reconcile() proves
cash_t = cash_{t-1} + sum(cash_delta) and equity = cash + stock + options, and that each closed position's option
rows sum to its trades[].pnl.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
import pandas as pd

ROW_COLS = ['date', 'seq', 'kind', 'symbol', 'contract', 'pid', 'leg', 'action', 'qty', 'price', 'ref_price', 'rule',
            'cash_delta', 'reason', 'detail', 'evidence', 'source']
OPTION_KINDS = ('option_open', 'option_close', 'option_settle', 'option_assigned', 'option_adj', 'option_fee')
KINDS = OPTION_KINDS + ('stock_buy', 'stock_sell', 'stock_cost', 'dividend', 'interest', 'decision')
# events whose numbers are already rows (the entry's legs carry them; a sizing 'decision' row precedes them)
QUIET_EVENTS = {'entry'}
TOL = 0.01          # a cent: the reconciliation tolerance
OPT_TABLE = 'lake.option_bars_clean'


def enabled() -> bool:
    return os.environ.get('OPTLAB_JOURNAL', '1') not in ('0', 'false', 'off')


def _f(x):
    """JSON-safe float (None for NaN / inf)."""
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (pd.Timestamp, np.datetime64)):
        return str(pd.Timestamp(o).date())
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return _f(o)
    return o


def _money(x) -> str:
    return f'${x:,.2f}' if x >= 0 else f'-${-x:,.2f}'


class EvList(list):
    """The engine's / sleeve's `events` list: append() also writes a 'decision' row (with the evidence the call site
    left in Journal.ev)."""

    def __init__(self, J: 'Journal', items=()):
        super().__init__(items)
        self.J = J

    def append(self, e):
        super().append(e)
        self.J.event(e)


class Journal:
    def __init__(self, snapshot=None, underlying_src: dict | None = None, price_field: str = 'close_tr'):
        self.rows: list[dict] = []
        self.acct: list[dict] = []
        self.n = 0
        self.ev: dict | None = None             # evidence for the next event row (set right before events.append)
        self.last_bar: dict = {}                # id(leg) -> session of its last bar
        self.snapshot = snapshot
        self.u_src = underlying_src or {}       # symbol -> table of its raw close (prices_adjusted / index_prices)
        self.price_field = price_field          # sleeve valuation: close_tr (DRIP) or close_adj

    # -- generic
    def add(self, d, kind, cash=0.0, **kw) -> dict:
        row = {'date': d, 'n': self.n, 'kind': kind, 'cash_delta': float(cash), **kw}
        self.n += 1
        self.rows.append(row)
        return row

    def src(self, table, key, field, value, **extra) -> dict:
        return {'table': table, 'key': key, 'field': field, 'value': value, 'lake_snapshot': self.snapshot, **extra}

    def event(self, e) -> None:
        ev, self.ev = self.ev, None
        if e.get('type') in QUIET_EVENTS:
            return
        self.add(e['date'], 'decision', reason=e.get('type'), detail=e.get('detail'), evidence=ev,
                 symbol=(ev or {}).get('symbol'))

    def decision(self, d, reason, detail, evidence=None, symbol=None, pid=None) -> None:
        self.add(d, 'decision', reason=reason, detail=detail, evidence=evidence, symbol=symbol, pid=pid)

    # -- options
    def leg_ref(self, l, d, model: str | None) -> tuple[float, str, dict]:
        """A leg's reference price at session d: its bar close, a model mark or the last close carried forward."""
        lb = self.last_bar.get(id(l))
        scaled = '' if l.mult == 1 else f' (adjusted root: x {l.mult:g} deliverable)'
        if l.bar is not None and lb == d:
            return l.mark, f'bar close {l.mark:.4f}{scaled}', self.src(OPT_TABLE, {'contract': l.contract,
                                                                                   'session_date': d}, 'close', l.mark)
        if model:
            return l.mark, f'{model} model mark {l.mark:.4f} at IV {l.iv:.1%} (no bar this session)', \
                self.src('model', {'contract': l.contract, 'session_date': d}, 'mark', l.mark,
                         iv=_f(l.iv), last_bar=lb)
        when = f'from {pd.Timestamp(lb).date()}' if lb is not None else 'from entry'
        return l.mark, f'last close {l.mark:.4f} {when} (no bar this session){scaled}', \
            self.src(OPT_TABLE, {'contract': l.contract, 'session_date': lb}, 'close', l.mark, stale=True)

    def intrinsic_ref(self, l, d, S, sym) -> tuple[float, str, dict]:
        K = l.strike
        v = (max(K - S, 0.0) if l.kind == 'P' else max(S - K, 0.0)) * l.mult
        f = f'max({K:g} - {S:.2f}, 0)' if l.kind == 'P' else f'max({S:.2f} - {K:g}, 0)'
        return v, f'intrinsic {f}{"" if l.mult == 1 else f" x {l.mult:g}"} = {v:.4f} at the raw close', \
            self.src(self.u_src.get(sym, 'lake.prices_adjusted'), {'symbol': sym, 'trade_date': d}, 'close', _f(S))

    def fills(self, d, pos, legs, opening: bool, total: float, qty: int, refs: list, slip: float,
              imps: list | None, fees: float, fee_ev: dict, reason: str, kind: str, why_adj: str,
              evidence: list | None = None) -> None:
        """One row per leg (+ option_adj when the legs don't sum to the engine's fill, + option_fee). `total` is the
        position's per-share net (Σ -side x fill): the credit when opening, the cost to close when closing."""
        sgn_cash = 1.0 if opening else -1.0
        out, contrib = [], 0.0
        for i, (l, (ref, rule, src)) in enumerate(zip(legs, refs)):
            n = abs(l.side)
            buy = (opening and l.side > 0) or (not opening and l.side < 0)
            sg = 1.0 if buy else -1.0
            fill = ref
            parts = rule
            fric = {}       # the row's cash cost of slippage / impact (exact; the Anatomy waterfall splits them out)
            if slip:
                fill += sg * slip * ref
                parts += f' {"+" if buy else "-"} slippage {slip:.2%} ({slip * ref:.4f})'
                fric['slippage_cash'] = -slip * ref * n * qty * 100
            if imps:
                fill += sg * imps[i] / n
                parts += f' {"+" if buy else "-"} impact {imps[i] / n:.4f}'
                fric['impact_cash'] = -imps[i] * qty * 100
            if slip or imps:
                parts += f' = {fill:.4f}'
            contrib += -l.side * fill
            out.append([l, n, buy, fill, ref, parts, src, fric])
        resid = total - contrib
        adj = None
        if abs(resid) > 1e-9:
            if len(out) == 1:       # one leg: its fill is the engine's fill; say why it differs from the reference
                o = out[0]
                o[3] = total / -o[0].side
                o[5] += f'; {why_adj}: fill {o[3]:.4f}'
            else:
                adj = resid
        for i, (l, n, buy, fill, ref, rule, src, fric) in enumerate(out):
            cash = sgn_cash * -l.side * fill * qty * 100
            act = ('buy' if buy else 'sell') + (' to open' if opening else ' to close')
            if kind in ('option_settle', 'option_assigned'):
                act = 'assigned' if kind == 'option_assigned' else 'settled'
            ev = evidence[i] if evidence else None
            if fric:
                ev = {**(ev or {}), **{k: v for k, v in fric.items() if v}} or ev
            self.add(d, kind, cash, symbol=pos.sym, contract=l.contract, pid=pos.pid, leg=f'{l.role} {l.kind}',
                     action=act, qty=n * qty, price=fill, ref_price=ref, rule=rule, reason=reason, source=src,
                     evidence=ev)
        if adj is not None:
            self.add(d, 'option_adj', sgn_cash * adj * qty * 100, symbol=pos.sym, pid=pos.pid, qty=qty, price=adj,
                     rule=f'{why_adj}: position fill {total:.4f}/share vs the legs\' {contrib:.4f} '
                          f'({adj:+.4f} x {qty} x 100)', reason=reason,
                     evidence={'position_fill': total, 'legs_sum': contrib, 'qty': qty})
        if fees:
            self.add(d, 'option_fee', -fees, symbol=pos.sym, pid=pos.pid, qty=qty, reason=reason,
                     rule=fee_ev.pop('rule', ''), evidence=fee_ev)

    # -- stock (portfolio sleeve)
    def stock(self, d, sym, units, p, raw, value, cost, reason, cost_bps, kind=None, rule=None, src=None,
              evidence=None) -> None:
        real = units * p / raw if raw and raw > 0 and p and p > 0 else units
        px = abs(value / real) if real else p
        kind = kind or ('stock_buy' if units > 0 else 'stock_sell')
        rule = rule or f'{abs(real):,.4f} shares x raw close {px:,.4f} = {_money(abs(value))} ' \
                       f'({abs(units):,.4f} {self.price_field} units x {p:,.4f})'
        ev = {'units': units, 'unit_price': p, 'price_field': self.price_field, 'real_shares': real,
              'raw_close': _f(raw), 'value': value, **(evidence or {})}
        self.add(d, kind, -value, symbol=sym, qty=abs(real), price=px, ref_price=_f(raw), rule=rule, reason=reason,
                 evidence=ev, source=src or self.src('lake.prices_adjusted', {'symbol': sym, 'trade_date': d},
                                                     f'{self.price_field} (raw: close)', _f(p), raw_close=_f(raw),
                                                     note='the last price is carried on a session the symbol did '
                                                          'not trade'))
        if cost:
            self.add(d, 'stock_cost', -cost, symbol=sym, reason=reason, price=cost,
                     rule=f'{cost_bps:g} bps x {_money(abs(value))} = {_money(cost)}',
                     evidence={'cost_bps': cost_bps, 'traded_value': abs(value)})

    # -- the daily snapshot
    def account(self, d, row: dict, extra: dict) -> None:
        self.acct.append({'date': d, **{k: row.get(k) for k in ('cash', 'equity', 'options_value', 'margin', 'bp_util',
                                                                 'open', 'S', 'money_market', 'stock_value', 'loan',
                                                                 'gross_leverage', 'interest_cum')}, **extra})

    # -- output
    def frames(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        rows = pd.DataFrame(self.rows)
        if rows.empty:
            rows = pd.DataFrame(columns=ROW_COLS + ['n'])
        for c in ROW_COLS + ['n']:
            if c not in rows:
                rows[c] = None
        rows = rows.sort_values(['date', 'n'], kind='stable').reset_index(drop=True)
        rows['seq'] = rows.groupby('date').cumcount() + 1 if len(rows) else []
        for c in ('evidence', 'source'):
            rows[c] = [None if v is None or (isinstance(v, float) and v != v) else
                       json.dumps(_clean(v), allow_nan=False, separators=(',', ':')) for v in rows[c]]
        rows['pid'] = pd.array(rows['pid'], dtype='Int64')
        for c in ('qty', 'price', 'ref_price', 'cash_delta'):
            rows[c] = pd.to_numeric(rows[c], errors='coerce').astype(float)
        for c in ('kind', 'symbol', 'contract', 'leg', 'action', 'rule', 'reason', 'detail'):
            rows[c] = pd.Series([None if v is None or (isinstance(v, float) and v != v) else str(v)
                                 for v in rows[c]], index=rows.index, dtype=object)
        rows = rows[ROW_COLS]
        acct = pd.DataFrame(self.acct)
        if len(acct):
            for c in ('marks', 'req_by', 'holdings'):     # holdings: exposure tab
                if c in acct:
                    acct[c] = [json.dumps(_clean(m), allow_nan=False, separators=(',', ':')) for m in acct[c]]
        return rows, acct


def reconcile(rows: pd.DataFrame, acct: pd.DataFrame, trades: pd.DataFrame, capital: float) -> tuple[pd.DataFrame, dict]:
    """Adds cash_flow / cash_residual / equity_residual / n_rows to the daily snapshots and returns the summary:
    rows by kind, the largest residuals (cash, equity, option P&L per position vs trades[].pnl)."""
    if acct.empty:
        return acct, {'rows': int(len(rows)), 'by_kind': {}, 'days': 0}
    flow = rows.groupby('date').cash_delta.sum() if len(rows) else pd.Series(dtype=float)
    cnt = rows.groupby('date').size() if len(rows) else pd.Series(dtype=int)
    acct = acct.copy()
    dates = pd.DatetimeIndex(acct.date)
    acct['cash_flow'] = flow.reindex(dates).fillna(0.0).to_numpy()
    acct['n_rows'] = cnt.reindex(dates).fillna(0).astype(int).to_numpy()
    prev = acct.cash.shift(1).fillna(capital)
    acct['cash_residual'] = acct.cash - prev - acct.cash_flow
    stock = acct.stock_value.fillna(0.0) if 'stock_value' in acct else 0.0
    acct['equity_residual'] = acct.equity - (acct.cash + acct.options_value + stock)
    # rows before the first session or after the last (none expected) would escape the daily check
    stray = int((~rows.date.isin(set(dates))).sum()) if len(rows) else 0
    i = int(acct.cash_residual.abs().to_numpy().argmax())
    pnl_res, checked = 0.0, 0
    if len(trades) and len(rows):
        o = rows[rows.kind.isin(OPTION_KINDS) & rows.pid.notna()]
        by = o.groupby(o.pid.astype(int)).cash_delta.sum()
        tp = trades.groupby('id').pnl.sum()
        diff = (by.reindex(tp.index).fillna(0.0) - tp).abs()
        pnl_res, checked = float(diff.max()) if len(diff) else 0.0, int(len(tp))
    summ = {
        'rows': int(len(rows)), 'days': int(len(acct)), 'days_with_rows': int((acct.n_rows > 0).sum()),
        'by_kind': {str(k): int(v) for k, v in rows.kind.value_counts().items()} if len(rows) else {},
        'decisions': {str(k): int(v) for k, v in rows[rows.kind == 'decision'].reason.value_counts().items()}
        if len(rows) else {},
        'cash_residual_max': float(acct.cash_residual.abs().max()),
        'cash_residual_date': str(pd.Timestamp(acct.date.iloc[i]).date()),
        'cash_residual_cum': float(acct.cash.iloc[-1] - capital - acct.cash_flow.sum()),
        'equity_residual_max': float(acct.equity_residual.abs().max()),
        'trade_pnl_residual_max': pnl_res, 'trades_checked': checked, 'stray_rows': stray,
        'option_adj_rows': int((rows.kind == 'option_adj').sum()) if len(rows) else 0,
        'options_value_clamp_max': float((acct.options_value - acct.options_value_legs).abs().max())
        if 'options_value_legs' in acct else 0.0,
        'tolerance': TOL}
    summ['ok'] = bool(summ['cash_residual_max'] <= TOL and abs(summ['cash_residual_cum']) <= TOL
                      and summ['equity_residual_max'] <= TOL and summ['trade_pnl_residual_max'] <= TOL
                      and stray == 0)
    return acct, summ


def finish(J: Journal | None, trades: pd.DataFrame, capital: float):
    """(rows, account, summary) for a finished simulation, or (None, None, None) when the journal is off."""
    if J is None:
        return None, None, None
    rows, acct = J.frames()
    acct, summ = reconcile(rows, acct, trades, capital)
    summ['lake_snapshot'] = J.snapshot
    return rows, acct, summ


# ------------------------------------------------------------------------------------------- sidecar files

def paths(runs_dir: Path, run_id: str) -> tuple[Path, Path]:
    d = Path(runs_dir) / 'journals'
    return d / f'{run_id}.parquet', d / f'{run_id}.account.parquet'


def write(runs_dir: Path, run_id: str, rows: pd.DataFrame, acct: pd.DataFrame) -> Path:
    p, a = paths(runs_dir, run_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    for df, f in ((rows, p), (acct, a)):
        tmp = f.with_suffix(f'.tmp{os.getpid()}')
        df.to_parquet(tmp, index=False, compression='zstd')
        os.replace(tmp, f)
    return p


def read(runs_dir: Path, run_id: str) -> tuple[pd.DataFrame, pd.DataFrame] | None:
    p, a = paths(runs_dir, run_id)
    if not p.exists():
        return None
    rows = pd.read_parquet(p)
    acct = pd.read_parquet(a) if a.exists() else pd.DataFrame()
    return rows, acct


def remove(runs_dir: Path, run_id: str) -> None:
    for f in paths(runs_dir, run_id):
        f.unlink(missing_ok=True)


def filter_rows(rows: pd.DataFrame, start=None, end=None, kind=None, symbol=None, pid=None, date=None) -> pd.DataFrame:
    m = pd.Series(True, index=rows.index)
    d = pd.to_datetime(rows.date)
    if date:
        m &= d == pd.Timestamp(date)
    if start:
        m &= d >= pd.Timestamp(start)
    if end:
        m &= d <= pd.Timestamp(end)
    if kind:
        ks = [k.strip() for k in str(kind).split(',') if k.strip()]
        # 'option' / 'stock' match their families; 'decision:<reason>' one decision type
        want = pd.Series(False, index=rows.index)
        for k in ks:
            if k == 'option':
                want |= rows.kind.isin(OPTION_KINDS)
            elif k == 'stock':
                want |= rows.kind.isin(('stock_buy', 'stock_sell', 'stock_cost'))
            elif k.startswith('decision:'):
                want |= (rows.kind == 'decision') & (rows.reason == k.split(':', 1)[1])
            else:
                want |= rows.kind == k
        m &= want
    if symbol:
        ss = {s.strip().upper() for s in str(symbol).split(',') if s.strip()}
        m &= rows.symbol.str.upper().isin(ss) | rows.contract.fillna('').str.upper().isin(ss)
    if pid is not None:
        m &= rows.pid == int(pid)
    return rows[m]


def records(df: pd.DataFrame) -> list[dict]:
    """JSON rows: dates as YYYY-MM-DD, evidence / source / marks parsed back into objects."""
    out = []
    for r in df.to_dict('records'):
        for k, v in list(r.items()):
            if isinstance(v, pd.Timestamp):
                r[k] = str(v.date())
            elif k in ('evidence', 'source', 'marks', 'req_by', 'holdings'):     # holdings: exposure tab
                r[k] = json.loads(v) if isinstance(v, str) else None
            elif isinstance(v, float) and not math.isfinite(v):
                r[k] = None
            elif v is pd.NA:
                r[k] = None
            elif isinstance(v, (np.integer,)):
                r[k] = int(v)
            elif isinstance(v, (np.floating,)):
                r[k] = _f(v)
        out.append(r)
    return out
