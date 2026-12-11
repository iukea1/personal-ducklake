"""Vectorized Black-Scholes puts, IV bisection, chain greeks and delta-targeted picks."""
import numpy as np
import pandas as pd
from scipy.special import ndtr


def bs_put(S, K, T, r, q, sig):
    """Put price and d1."""
    d1 = (np.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * np.sqrt(T))
    d2 = d1 - sig * np.sqrt(T)
    return K * np.exp(-r * T) * ndtr(-d2) - S * np.exp(-q * T) * ndtr(-d1), d1


def implied_vol(px, S, K, T, r, q, lo=0.005, hi=4.0, iters=70):
    """Put IV by bisection on [lo, hi]; NaN where px is outside the [lo, hi] price range."""
    a, b = np.full_like(px, lo), np.full_like(px, hi)
    for _ in range(iters):
        mid = 0.5 * (a + b)
        p, _ = bs_put(S, K, T, r, q, mid)
        b = np.where(p > px, mid, b)
        a = np.where(p > px, a, mid)
    iv = 0.5 * (a + b)
    plo, _ = bs_put(S, K, T, r, q, np.full_like(px, lo))
    phi, _ = bs_put(S, K, T, r, q, np.full_like(px, hi))
    return np.where((px > plo) & (px < phi), iv, np.nan)


def put_delta(S, K, T, r, q, sig):
    _, d1 = bs_put(S, K, T, r, q, sig)
    return -np.exp(-q * T) * ndtr(-d1)


def add_greeks(ch, rates, divs):
    """Add r (1M, as of d), q (trailing-365d dividends / S), iv and delta to a chain; drop rows without an IV.
    T = dte / 365 calendar days."""
    ch = pd.merge_asof(ch.sort_values('d'), rates, left_on='d', right_on='rate_date').drop(columns='rate_date')
    ttm = []
    for sym, g in ch.groupby('symbol'):
        dv = divs[divs.symbol == sym]
        by_day = {d: dv[(dv.ex_date > d - pd.Timedelta(days=365)) & (dv.ex_date <= d)].amount.sum()
                  for d in g.d.unique()}
        ttm.append(g.d.map(by_day))
    ch['q'] = pd.concat(ttm).reindex(ch.index) / ch.S
    T = ch.dte.to_numpy(float) / 365
    S, K, r, q, p = (ch[k].to_numpy(float) for k in ('S', 'strike', 'r', 'q', 'prem'))
    ch['iv'] = implied_vol(p, S, K, T, r, q)
    ch['delta'] = put_delta(S, K, T, r, q, ch.iv.to_numpy(float))
    return ch.dropna(subset=['iv'])


def pick_by_delta(chain, target_delta, target_dte, band=0.06):
    """One row per (symbol, d): the expiry nearest target_dte (earlier on a tie), then within it the delta nearest
    -target_delta. Rows more than `band` from the target delta are never candidates."""
    ch = chain[(chain.delta + target_delta).abs() < band].copy()
    ch['edist'] = (ch.dte - target_dte).abs()
    ch['miss'] = (ch.delta + target_delta).abs()
    first_exp = ch.sort_values(['symbol', 'd', 'edist', 'expiration']).groupby(['symbol', 'd']).head(1)[
        ['symbol', 'd', 'expiration']]
    inx = ch.merge(first_exp, on=['symbol', 'd', 'expiration'])
    return inx.sort_values(['symbol', 'd', 'miss']).groupby(['symbol', 'd']).head(1)


def check_against_nautilus(sample):
    """Compare our IV/delta with nautilus imply_vol_and_greeks (b = r - q) on chain rows with S, strike, dte, r, q,
    prem, iv, delta. Returns the per-row frame and {'iv': max abs diff, 'delta': max abs diff}."""
    from nautilus_trader.core.nautilus_pyo3 import imply_vol_and_greeks
    rows = []
    for x in sample.itertuples():
        g = imply_vol_and_greeks(float(x.S), float(x.r), float(x.r - x.q), False, float(x.strike),
                                 float(x.dte) / 365, float(x.prem))
        rows.append((g.vol, g.delta))
    out = sample.assign(nt_iv=[v for v, _ in rows], nt_delta=[d for _, d in rows])
    return out, {'iv': float((out.iv - out.nt_iv).abs().max()), 'delta': float((out.delta - out.nt_delta).abs().max())}
