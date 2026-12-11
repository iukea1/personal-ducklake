"""American options on a Cox-Ross-Rubinstein binomial tree (LEAN's default BinomialCRR), vectorized over contracts.

Same call shape as optlab.bs (is_call, S, K, T, r, q, sig as arrays), plus optional discrete dividends:
  - continuous: q is a dividend yield (risk-neutral drift r - q), as in bs.
  - discrete: `divs` = (amounts (n, m), times in years from now (n, m)), zero-padded; an amount whose time is not in
    (0, T] is ignored. Escrowed-dividend model: the tree runs on S* = S - PV(dividends in the option's life) at vol
    sig, and a node's stock price (for early exercise and delta) is S* plus the PV of the dividends still to come.
    Use q = 0 with discrete dividends (otherwise they count twice).

Every node allows early exercise. One tree pass costs O(n x steps^2 / 2); 100-200 steps keeps a few thousand
contracts under a second. implied_vol(): Newton from the Black-Scholes IV with the Black-Scholes vega as slope, then
bisection on the rows that did not converge; NaN where the price is outside [value at SIG_LO, value at SIG_HI]
(e.g. below the American intrinsic value).
"""
from __future__ import annotations

import numpy as np

from . import bs

STEPS = 150
SIG_LO, SIG_HI = bs.SIG_LO, bs.SIG_HI


def _arr(*xs):
    out = np.broadcast_arrays(*[np.asarray(x, float) for x in xs])
    return [np.ascontiguousarray(x, float).ravel() for x in out]


def _pv_after(amt, tdiv, t, r, T):
    """PV at time t (per row, (n,)) of the dividends paid after t and by T, discounted at r."""
    if amt is None:
        return 0.0
    live = (tdiv > t[:, None]) & (tdiv <= T[:, None]) & (amt > 0)
    return np.where(live, amt * np.exp(-r[:, None] * (tdiv - t[:, None])), 0.0).sum(axis=1)


def _tree(is_call, S, K, T, r, q, sig, steps=STEPS, divs=None, want_delta=False):
    """(price, delta or None) per row."""
    is_call = np.asarray(is_call, bool).ravel()
    S, K, T, r, q, sig = _arr(S, K, T, r, q, sig)
    is_call = np.broadcast_to(is_call, S.shape)
    n, N = len(S), int(steps)
    if n == 0:
        return np.zeros(0), (np.zeros(0) if want_delta else None)
    T = np.maximum(T, 1e-6)
    amt = tdiv = None
    if divs is not None:
        amt, tdiv = (np.asarray(x, float).reshape(n, -1) for x in divs)
        if amt.shape[1] == 0 or not (amt > 0).any():
            amt = tdiv = None
    dt = T / N
    lu = sig * np.sqrt(dt)                       # log of the up factor
    u, d = np.exp(lu), np.exp(-lu)
    p = np.clip((np.exp((r - q) * dt) - d) / (u - d), 0.0, 1.0)[:, None]
    disc = np.exp(-r * dt)[:, None]
    sgn = np.where(is_call, 1.0, -1.0)[:, None]
    Kc = K[:, None]
    Sstar = S - (_pv_after(amt, tdiv, np.zeros(n), r, T) if amt is not None else 0.0)
    Sstar = np.maximum(Sstar, 1e-8)
    j = np.arange(N + 1, dtype=float)

    def stock(i):
        x = Sstar[:, None] * np.exp(lu[:, None] * (2.0 * j[:i + 1] - i))
        if amt is not None:
            x = x + _pv_after(amt, tdiv, dt * i, r, T)[:, None]
        return x

    V = np.maximum(sgn * (stock(N) - Kc), 0.0)
    V1 = S1 = None
    for i in range(N - 1, -1, -1):
        V = disc * (p * V[:, 1:] + (1.0 - p) * V[:, :-1])
        Si = stock(i)
        V = np.maximum(V, sgn * (Si - Kc))
        if i == 1 and want_delta:
            V1, S1 = V, Si
    price = V[:, 0]
    delta = None
    if want_delta:
        if N >= 1 and V1 is not None:
            delta = (V1[:, 1] - V1[:, 0]) / (S1[:, 1] - S1[:, 0])
        else:
            delta = np.full(n, np.nan)
    return price, delta


def price(is_call, S, K, T, r, q, sig, steps=STEPS, divs=None):
    return _tree(is_call, S, K, T, r, q, sig, steps, divs)[0]


def delta(is_call, S, K, T, r, q, sig, steps=STEPS, divs=None):
    return _tree(is_call, S, K, T, r, q, sig, steps, divs, want_delta=True)[1]


def price_delta(is_call, S, K, T, r, q, sig, steps=STEPS, divs=None):
    return _tree(is_call, S, K, T, r, q, sig, steps, divs, want_delta=True)


def _bs_vega(S, K, T, r, q, sig):
    T = np.maximum(T, 1e-6)
    d1 = (np.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * np.sqrt(T))
    return S * np.exp(-q * T) * np.exp(-0.5 * d1 * d1) / np.sqrt(2 * np.pi) * np.sqrt(T)


def _rows(divs, m):
    return None if divs is None else (divs[0][m], divs[1][m])


def implied_vol(px, is_call, S, K, T, r, q, steps=STEPS, divs=None, newton=8, bisect=40, tol=1e-5):
    """American implied vol per row; NaN where the price is outside the tree's [SIG_LO, SIG_HI] values."""
    px, S, K, T, r, q = _arr(px, S, K, T, r, q)
    is_call = np.broadcast_to(np.asarray(is_call, bool).ravel(), px.shape).copy()
    n = len(px)
    if n == 0:
        return np.zeros(0)
    if divs is not None:
        divs = tuple(np.asarray(x, float).reshape(n, -1) for x in divs)
    # start: the Black-Scholes IV on the escrowed spot (European; close to the American one off deep ITM)
    S_e = S - (_pv_after(divs[0], divs[1], np.zeros(n), r, np.maximum(T, 1e-6)) if divs is not None else 0.0)
    S_e = np.maximum(S_e, 1e-8)
    with np.errstate(all='ignore'):
        sig = bs.implied_vol(px, is_call, S_e, K, T, r, q, iters=40)
    sig = np.clip(np.nan_to_num(sig, nan=0.3), SIG_LO * 2, SIG_HI / 2)
    out = np.full(n, np.nan)
    act = np.arange(n)
    for _ in range(newton):
        if not len(act):
            break
        v = price(is_call[act], S[act], K[act], T[act], r[act], q[act], sig[act], steps, _rows(divs, act))
        err = v - px[act]
        done = np.abs(err) < tol * np.maximum(1.0, px[act])
        out[act[done]] = sig[act[done]]
        keep = ~done
        a = act[keep]
        if not len(a):
            act = a
            break
        vega = np.maximum(_bs_vega(S_e[a], K[a], T[a], r[a], q[a], sig[a]), 1e-4)
        nxt = sig[a] - err[keep] / vega
        sig[a] = np.clip(nxt, SIG_LO, SIG_HI)
        act = a
    if len(act):     # bisection on what Newton did not settle (and the out-of-range rows, which stay NaN)
        a = act
        c, dv = is_call[a], _rows(divs, a)
        lo, hi = np.full(len(a), SIG_LO), np.full(len(a), SIG_HI)
        pl = price(c, S[a], K[a], T[a], r[a], q[a], lo, steps, dv)
        ph = price(c, S[a], K[a], T[a], r[a], q[a], hi, steps, dv)
        ok = (px[a] > pl) & (px[a] < ph)
        b = a[ok]
        lo, hi = lo[ok], hi[ok]
        for _ in range(bisect if len(b) else 0):
            mid = 0.5 * (lo + hi)
            above = price(is_call[b], S[b], K[b], T[b], r[b], q[b], mid, steps, _rows(divs, b)) > px[b]
            hi, lo = np.where(above, mid, hi), np.where(above, lo, mid)
        out[b] = 0.5 * (lo + hi)
    return out
