"""Black-Scholes-Merton with continuous dividend yield: price, delta, vectorized implied vol (bisection)."""
import numpy as np
from scipy.special import ndtr

SIG_LO, SIG_HI = 0.005, 4.0


def _d1(S, K, T, r, q, sig):
    return (np.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * np.sqrt(T))


def price(is_call, S, K, T, r, q, sig):
    T = np.maximum(T, 1e-6)
    d1 = _d1(S, K, T, r, q, sig)
    d2 = d1 - sig * np.sqrt(T)
    call = S * np.exp(-q * T) * ndtr(d1) - K * np.exp(-r * T) * ndtr(d2)
    put = K * np.exp(-r * T) * ndtr(-d2) - S * np.exp(-q * T) * ndtr(-d1)
    return np.where(is_call, call, put)


def delta(is_call, S, K, T, r, q, sig):
    T = np.maximum(T, 1e-6)
    d1 = _d1(S, K, T, r, q, sig)
    return np.where(is_call, np.exp(-q * T) * ndtr(d1), -np.exp(-q * T) * ndtr(-d1))


def implied_vol(px, is_call, S, K, T, r, q, iters=60):
    """NaN where the price is outside the model's [SIG_LO, SIG_HI] range (e.g. below intrinsic)."""
    px, S, K, T, r, q = (np.asarray(a, float) for a in (px, S, K, T, r, q))
    is_call = np.asarray(is_call, bool)
    lo, hi = np.full_like(px, SIG_LO), np.full_like(px, SIG_HI)
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        above = price(is_call, S, K, T, r, q, mid) > px
        hi, lo = np.where(above, mid, hi), np.where(above, lo, mid)
    ok = (px > price(is_call, S, K, T, r, q, lo * 0 + SIG_LO)) & (px < price(is_call, S, K, T, r, q, hi * 0 + SIG_HI))
    return np.where(ok, 0.5 * (lo + hi), np.nan)
