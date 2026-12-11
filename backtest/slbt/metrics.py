"""Equity-curve statistics and an equal-weight buy & hold benchmark."""
import numpy as np
import pandas as pd


def stats(eq):
    """final, total, cagr, maxdd, sharpe (daily, sqrt(252)) of an equity Series indexed by date."""
    r = eq.pct_change().dropna()
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    return dict(final=eq.iloc[-1], total=eq.iloc[-1] / eq.iloc[0] - 1, cagr=(eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1,
                maxdd=(eq / eq.cummax() - 1).min(), sharpe=r.mean() / r.std() * np.sqrt(252))


def buy_hold(px, capital):
    """Equal-weight buy & hold from the first common session, split-continuous price return (no dividends).
    px: prices(...) frame with symbol, trade_date, close, split_factor."""
    c = pd.concat({s: g.set_index('trade_date').close * g.set_index('trade_date').split_factor
                   for s, g in px.groupby('symbol', sort=False)}, axis=1, sort=True).dropna()
    return (c / c.iloc[0]).mean(axis=1) * capital
