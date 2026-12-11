"""Greeks exposure over time, computed after a run from its audit-journal account snapshots (optlab/journal.py).

Exposure tab, GET /api/runs/{id}/greeks (webapp/exposure.py). Nothing here touches a simulation: it reads the daily
snapshots a finished run wrote and re-prices each open option leg; results can't move (docs/DEBUGGING.md §4q).

Inputs per open leg and session (`marks` in the snapshot; the engine records the numbers it marked the leg with):
  mark (per contract / 100, adjusted roots pre-scaled by `mult`), how (bar / stale / model), kind, strike (per share),
  mult, S (the underlying's raw close), T (calendar days to the leg's expiry / 365, floored at 0.5 day, as
  engine.T_of), r (the Treasury curve at the leg's DTE when rate_match is 'expiry', else the short rate: engine.r_at),
  q (the underlying's continuous dividend yield that session) and iv (the engine's carried Black-Scholes IV).
Shares held (`holdings`, portfolio runs): real shares and value (= real shares x raw close) per symbol.

IV per leg-session, from the mark with those conventions:
  - bar / model marks: solved from mark / mult (Black-Scholes bisection, optlab.bs, exactly as the engine's daily IV
    refresh; or the CRR American tree with projected discrete dividends when the run's pricing_model is 'binomial',
    optlab.binomial, as entry selection does). A model mark returns the IV it was priced at.
  - stale marks (no bar that session: the last close carried forward against a moved spot): the leg's last solved IV,
    carried (re-solving a stale price against today's spot would invent a vol move).
  - unsolvable (the mark outside the model's range, e.g. a deep ITM close below intrinsic, or no spot): the leg's last
    solved IV if it had one, else the engine's IV (selection IV), else intrinsic-limit greeks (delta +-1 in the money,
    0 out; gamma, vega, theta 0). Counted per session: legs_no_iv, legs_carried, legs_intrinsic.

Greeks (per share, then x side x qty x 100 x mult per leg):
  delta   dV/dS                 share-equivalent: contracts x 100 x delta; $ delta = that x S
  gamma   d2V/dS2               shares per $1 move; $ gamma per 1% = gamma_shares x S x 0.01 x S (the change of
                                $ delta for a +1% move)
  vega    dV/dsigma x 0.01      $ per +1 vol point
  theta   dV/dt (time passing)  $ per calendar day (/ 365, the T convention); BS closed form; tree: (V(2dt, middle
                                node) - V0) / 2dt; binomial vega by +-1 vol point bump of the tree price
Stock adds delta only: shares, $ = value.
"""
from __future__ import annotations

import json
import math
import time

import numpy as np
import pandas as pd
from scipy.special import ndtr

from . import binomial, bs

GREEKS = ('delta_shares', 'delta_usd', 'gamma_shares', 'gamma_usd_1pct', 'vega_usd', 'theta_usd')
LEG_INPUTS = ('kind', 'strike', 'S', 'T', 'r', 'q')
COUNTS = ('legs', 'bar', 'stale', 'model', 'no_iv', 'carried', 'intrinsic')
_SQ2PI = math.sqrt(2.0 * math.pi)


class NoInputs(ValueError):
    """The snapshots predate the recorded leg inputs (runs saved before the Exposure tab): re-run the config."""


# ------------------------------------------------------------------------------------------- Black-Scholes

def bs_greeks(is_call, S, K, T, r, q, sig) -> dict:
    """Per-share BSM greeks with a continuous dividend yield (vectorized). theta is dV/dt per YEAR (time passing);
    vega per 1.00 of vol. delta equals optlab.bs.delta exactly."""
    is_call = np.asarray(is_call, bool)
    S, K, T, r, q, sig = (np.asarray(x, float) for x in (S, K, T, r, q, sig))
    T = np.maximum(T, 1e-6)
    sq = np.sqrt(T)
    d1 = (np.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * sq)
    d2 = d1 - sig * sq
    eq, er = np.exp(-q * T), np.exp(-r * T)
    pdf = np.exp(-0.5 * d1 * d1) / _SQ2PI
    delta = np.where(is_call, eq * ndtr(d1), -eq * ndtr(-d1))
    gamma = eq * pdf / (S * sig * sq)
    vega = S * eq * pdf * sq
    decay = -S * eq * pdf * sig / (2 * sq)
    theta = np.where(is_call, decay - r * K * er * ndtr(d2) + q * S * eq * ndtr(d1),
                     decay + r * K * er * ndtr(-d2) - q * S * eq * ndtr(-d1))
    return {'delta': delta, 'gamma': gamma, 'vega': vega, 'theta': theta}


# ------------------------------------------------------------------------------------------- binomial (CRR)

def tree_greeks(is_call, S, K, T, r, q, sig, divs=None, steps=binomial.STEPS) -> dict:
    """The optlab.binomial CRR tree (same steps, early exercise at every node, escrowed discrete dividends), read at
    its first two levels: price, delta (level 1, as binomial.delta), gamma (level 2), theta ((V2 middle - V0) / 2dt,
    per year). vega from a +-1 vol point bump of the tree price (per 1.00 of vol, like bs_greeks)."""
    is_call = np.asarray(is_call, bool).ravel()
    S, K, T, r, q, sig = binomial._arr(S, K, T, r, q, sig)
    n, N = len(S), int(steps)
    out = {k: np.zeros(n) for k in ('price', 'delta', 'gamma', 'theta', 'vega')}
    if n == 0:
        return out
    T = np.maximum(T, 1e-6)
    amt = tdiv = None
    if divs is not None:
        amt, tdiv = (np.asarray(x, float).reshape(n, -1) for x in divs)
        if amt.shape[1] == 0 or not (amt > 0).any():
            amt = tdiv = None
    dt = T / N
    lu = sig * np.sqrt(dt)
    u, d = np.exp(lu), np.exp(-lu)
    p = np.clip((np.exp((r - q) * dt) - d) / (u - d), 0.0, 1.0)[:, None]
    disc = np.exp(-r * dt)[:, None]
    sgn = np.where(is_call, 1.0, -1.0)[:, None]
    Kc = K[:, None]
    Sstar = np.maximum(S - (binomial._pv_after(amt, tdiv, np.zeros(n), r, T) if amt is not None else 0.0), 1e-8)
    j = np.arange(N + 1, dtype=float)

    def stock(i):
        x = Sstar[:, None] * np.exp(lu[:, None] * (2.0 * j[:i + 1] - i))
        if amt is not None:
            x = x + binomial._pv_after(amt, tdiv, dt * i, r, T)[:, None]
        return x

    V = np.maximum(sgn * (stock(N) - Kc), 0.0)
    lv = {}
    for i in range(N - 1, -1, -1):
        V = disc * (p * V[:, 1:] + (1.0 - p) * V[:, :-1])
        Si = stock(i)
        V = np.maximum(V, sgn * (Si - Kc))
        if i in (1, 2):
            lv[i] = (V, Si)
    out['price'] = V[:, 0]
    if N >= 2:
        V1, S1 = lv[1]
        V2, S2 = lv[2]
        out['delta'] = (V1[:, 1] - V1[:, 0]) / (S1[:, 1] - S1[:, 0])
        up = (V2[:, 2] - V2[:, 1]) / (S2[:, 2] - S2[:, 1])
        dn = (V2[:, 1] - V2[:, 0]) / (S2[:, 1] - S2[:, 0])
        out['gamma'] = (up - dn) / (0.5 * (S2[:, 2] - S2[:, 0]))
        out['theta'] = (V2[:, 1] - out['price']) / (2.0 * dt)
    h = np.full(n, 0.01)
    lo = np.maximum(sig - h, binomial.SIG_LO)
    dv = None if amt is None else (amt, tdiv)
    pu = binomial.price(is_call, S, K, T, r, q, sig + h, steps, dv)
    pl = binomial.price(is_call, S, K, T, r, q, lo, steps, dv)
    out['vega'] = (pu - pl) / (sig + h - lo)
    return out


# ------------------------------------------------------------------------------------------- snapshots -> legs

def legs_frame(acct: pd.DataFrame) -> pd.DataFrame:
    """One row per open leg and session from the snapshots' `marks` (JSON or lists)."""
    out = []
    for d, m in zip(pd.to_datetime(acct.date), acct['marks'] if 'marks' in acct else []):
        ms = json.loads(m) if isinstance(m, str) else (m or [])
        for x in ms:
            out.append({'date': d, **x})
    df = pd.DataFrame(out)
    if df.empty:
        return df
    if not set(LEG_INPUTS) <= set(df.columns) or df[list(LEG_INPUTS)].isna().all().any():
        raise NoInputs('this run\'s journal has no greek inputs per leg (saved before the Exposure tab existed): '
                       'run its config again')
    for c in ('mult',):
        df[c] = df[c].fillna(1.0) if c in df else 1.0
    if 'iv' not in df:
        df['iv'] = np.nan
    for c in ('mark', 'strike', 'mult', 'S', 'T', 'r', 'q', 'iv', 'side', 'qty'):
        df[c] = pd.to_numeric(df[c], errors='coerce').astype(float)
    return df.sort_values(['date', 'pid', 'contract'], kind='stable').reset_index(drop=True)


def holdings_frame(acct: pd.DataFrame) -> pd.DataFrame:
    out = []
    if 'holdings' not in acct:
        return pd.DataFrame(columns=['date', 'symbol', 'shares', 'value'])
    for d, h in zip(pd.to_datetime(acct.date), acct['holdings']):
        hs = json.loads(h) if isinstance(h, str) else (h if isinstance(h, list) else [])
        for x in hs:
            out.append({'date': d, 'symbol': x.get('symbol'), 'shares': x.get('shares') or 0.0,
                        'value': x.get('value') or 0.0, 'price': x.get('price')})
    return pd.DataFrame(out, columns=['date', 'symbol', 'shares', 'value', 'price'])


def _divs_for(L: pd.DataFrame, dividends) -> tuple[np.ndarray, np.ndarray] | None:
    """Projected discrete dividends per row (engine._div_rows) for the rows whose symbol has a history."""
    from . import engine
    if dividends is None:
        return None
    amt = np.zeros((len(L), engine.PROJ_DIVS))
    tt = np.zeros((len(L), engine.PROJ_DIVS))
    exps = L.date + pd.to_timedelta(np.round(L['T'].to_numpy() * 365.0), unit='D')
    any_ = False
    for s, idx in L.groupby('symbol').indices.items():
        h = dividends(s)
        if h is None or not len(h):
            continue
        a, t = engine._div_rows(L.date.iloc[idx], exps.iloc[idx], h)
        amt[idx], tt[idx] = a, t
        any_ = True
    return (amt, tt) if any_ else None


def solve(L: pd.DataFrame, pricing_model: str = 'bs', dividends=None, index_syms=()) -> pd.DataFrame:
    """Adds iv (used), iv_solved, iv_source, and per-share delta / gamma / vega / theta to the legs."""
    L = L.copy()
    n = len(L)
    if n == 0:
        return L
    is_call = (L.kind == 'C').to_numpy()
    px = (L.mark / L.mult).to_numpy(float)
    S, K, T, r, q = (L[c].to_numpy(float) for c in ('S', 'strike', 'T', 'r', 'q'))
    binom = pricing_model == 'binomial'
    dv = None
    if binom and dividends is not None:
        # stocks / ETFs: discrete dividends projected per session (engine._div_rows) and q = 0, as
        # engine.model_greeks; index rows keep zero dividends and their continuous q
        from . import engine
        noidx = ~L.symbol.isin(set(index_syms)).to_numpy()
        if noidx.any():
            amt, tt = np.zeros((n, engine.PROJ_DIVS)), np.zeros((n, engine.PROJ_DIVS))
            sub = _divs_for(L[noidx].reset_index(drop=True), dividends)
            if sub is not None:
                amt[noidx], tt[noidx] = sub
            dv = (amt, tt)
            q = np.where(noidx, 0.0, q)
    ok_in = np.isfinite(px) & np.isfinite(S) & (S > 0) & np.isfinite(K) & (K > 0) & (px > 0)
    want = ok_in & (L.how != 'stale').to_numpy()
    iv = np.full(n, np.nan)
    w = np.flatnonzero(want)
    if len(w):
        with np.errstate(all='ignore'):
            if binom:
                dsub = None if dv is None else (dv[0][w], dv[1][w])
                iv[w] = binomial.implied_vol(px[w], is_call[w], S[w], K[w], T[w], r[w], q[w], divs=dsub)
            else:
                iv[w] = bs.implied_vol(px[w], is_call[w], S[w], K[w], T[w], r[w], q[w])
    L['iv_solved'] = iv
    # carry the leg's last solved IV over stale / unsolvable sessions, then the engine's IV, else intrinsic greeks
    key = L.pid.astype(str) + '|' + L.contract.astype(str)
    carried = pd.Series(iv, index=L.index).groupby(key).ffill().to_numpy()
    used = np.where(np.isfinite(iv), iv, carried)
    eng = L['iv'].to_numpy(float)
    src = np.where(np.isfinite(iv), 'mark', np.where(np.isfinite(carried), 'carried', 'engine'))
    used = np.where(np.isfinite(used), used, eng)
    src = np.where(np.isfinite(used), src, 'intrinsic')
    L['iv_used'] = used
    L['iv_source'] = src
    L['no_iv'] = want & ~np.isfinite(iv)
    g = {k: np.zeros(n) for k in ('delta', 'gamma', 'vega', 'theta')}
    m = np.flatnonzero(np.isfinite(used) & np.isfinite(S) & (S > 0))
    if len(m):
        if binom:
            dsub = None if dv is None else (dv[0][m], dv[1][m])
            tg = tree_greeks(is_call[m], S[m], K[m], T[m], r[m], q[m], used[m], dsub)
            for k in g:
                g[k][m] = tg[k]
        else:
            bg = bs_greeks(is_call[m], S[m], K[m], T[m], r[m], q[m], used[m])
            for k in g:
                g[k][m] = bg[k]
    x = np.flatnonzero(~np.isfinite(used) & np.isfinite(S))       # intrinsic-limit: +-1 in the money, else 0
    if len(x):
        itm = np.where(is_call[x], S[x] > K[x], S[x] < K[x])
        g['delta'][x] = np.where(itm, np.where(is_call[x], 1.0, -1.0), 0.0)
    for k, v in g.items():
        L[k] = v
    # position scale: contracts (signed) x 100 shares x deliverable factor
    n_sh = L.side.to_numpy(float) * L.qty.to_numpy(float) * 100.0 * L.mult.to_numpy(float)
    L['delta_shares'] = n_sh * L.delta
    L['delta_usd'] = L.delta_shares * L.S
    L['gamma_shares'] = n_sh * L.gamma
    L['gamma_usd_1pct'] = L.gamma_shares * L.S * L.S * 0.01
    L['vega_usd'] = n_sh * L.vega * 0.01
    L['theta_usd'] = n_sh * L.theta / 365.0
    return L


def _series(df: pd.DataFrame, dates: pd.DatetimeIndex, cols) -> dict:
    g = df.groupby('date')[list(cols)].sum() if len(df) else pd.DataFrame(columns=list(cols))
    g = g.reindex(dates).fillna(0.0)
    return {c: g[c].to_numpy(float) for c in cols}


def compute(acct: pd.DataFrame, pricing_model: str = 'bs', dividends=None, index_syms=()) -> dict:
    """{dates, total, by_symbol, counts, summary, legs (the per-leg frame, for one-day detail)}."""
    t0 = time.perf_counter()
    dates = pd.DatetimeIndex(pd.to_datetime(acct.date))
    L = legs_frame(acct)
    L = solve(L, pricing_model, dividends, index_syms) if len(L) else L
    H = holdings_frame(acct)
    if len(H):
        H = H.assign(delta_shares=H.shares.astype(float), delta_usd=H['value'].astype(float),
                     gamma_shares=0.0, gamma_usd_1pct=0.0, vega_usd=0.0, theta_usd=0.0)
    syms = sorted((set(L.symbol.dropna()) if len(L) else set()) | (set(H.symbol.dropna()) if len(H) else set()))
    opt = _series(L, dates, GREEKS) if len(L) else {c: np.zeros(len(dates)) for c in GREEKS}
    stk = _series(H, dates, GREEKS) if len(H) else {c: np.zeros(len(dates)) for c in GREEKS}
    total = {c: opt[c] + stk[c] for c in GREEKS}
    total['option_delta_usd'], total['stock_delta_usd'] = opt['delta_usd'], stk['delta_usd']
    total['option_delta_shares'], total['stock_delta_shares'] = opt['delta_shares'], stk['delta_shares']
    by = {}
    for s in syms:
        a = _series(L[L.symbol == s], dates, GREEKS) if len(L) else {c: np.zeros(len(dates)) for c in GREEKS}
        b = _series(H[H.symbol == s], dates, GREEKS) if len(H) else {c: np.zeros(len(dates)) for c in GREEKS}
        by[s] = {c: a[c] + b[c] for c in GREEKS}
        by[s]['stock_delta_shares'] = b['delta_shares']
    counts = {}
    if len(L):
        c = L.assign(bar=L.how == 'bar', stale=L.how == 'stale', model=L.how.isin(['model', 'box_rate']),   # box_rate:
                     # a box priced at the Treasury rate (engine box_price): a model mark too
                     carried=L.iv_source.isin(['carried', 'engine']), intrinsic=L.iv_source == 'intrinsic',
                     legs=1)
        cc = c.groupby('date')[list(COUNTS)].sum().reindex(dates).fillna(0).astype(int)
        counts = {k: cc[k].to_numpy() for k in COUNTS}
    else:
        counts = {k: np.zeros(len(dates), int) for k in COUNTS}
    summ = {k: int(np.sum(v)) for k, v in counts.items()}
    summ['leg_days'] = summ.pop('legs')
    if len(L):
        b = L[(L.how == 'bar') & L.iv_solved.notna() & L.iv.notna()]
        summ['iv_vs_engine_max_abs'] = float((b.iv_solved - b.iv).abs().max()) if len(b) and pricing_model != 'binomial' else None
        bad = L[L.no_iv | (L.iv_source == 'intrinsic')].head(25)
        summ['no_iv_examples'] = [{'date': str(r.date.date()), 'contract': r.contract, 'how': r.how,
                                   'mark': r.mark, 'S': r.S, 'strike': r.strike, 'T_days': round(r.T * 365.0, 1),
                                   'intrinsic': max((r.S - r.strike) if r.kind == 'C' else (r.strike - r.S), 0.0)
                                   if r.S == r.S else None, 'iv_source': r.iv_source}
                                  for r in bad.itertuples()]
    summ['symbols'] = syms
    summ['pricing_model'] = pricing_model
    summ['seconds'] = round(time.perf_counter() - t0, 3)
    return {'dates': dates, 'total': total, 'by_symbol': by, 'counts': counts, 'summary': summ, 'legs': L}


LEG_COLS = ['pid', 'symbol', 'contract', 'kind', 'side', 'qty', 'mult', 'mark', 'how', 'bar_date', 'S', 'strike', 'T',
            'r', 'q', 'iv', 'iv_solved', 'iv_used', 'iv_source', 'delta', 'gamma', 'vega', 'theta'] + list(GREEKS)


def legs_on(res: dict, d) -> pd.DataFrame:
    L = res['legs']
    if not len(L):
        return pd.DataFrame(columns=LEG_COLS)
    x = L[L.date == pd.Timestamp(d)]
    return x[[c for c in LEG_COLS if c in x]]
