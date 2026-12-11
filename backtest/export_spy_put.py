"""Lake -> signals/spy_put.parquet + catalog_spy/ for the SPY 30-delta short put.

Each session after a monthly expiry, pick the put on the next monthly expiry whose Black-Scholes
delta is closest to -TARGET_DELTA. The lake has no historical greeks (option_bars is OHLCV only), so
implied vol is backed out of that session's put close with S = SPY raw close, r = 1-month par
Treasury yield, q = SPY trailing-12-month dividends / close, T = calendar days to expiry / 365.

Quantity is not decided here: the strategy sizes at entry from live account equity (see
strategies/spy_put.py). The signal row carries what it needs (underlying_close, strike).

    uv run python export_spy_put.py [--start 2024-11-08] [--end 2026-11-06] [--delta 0.30]
"""
import argparse
import shutil
import time
from pathlib import Path

import numpy as np
import pandas as pd
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.enums import AssetClass, OptionKind
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import OptionContract
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog
from scipy.special import ndtr

import lakeread
from export import RAW_SUFFIX, SIGNALS, VENUE, equity_bars, make_equity, option_bars, sql_dates, write_signal, wrangle

HERE = Path(__file__).resolve().parent
CATALOG = HERE / 'catalog_spy'
SYMBOL = 'SPY'
MIN_VOLUME = 10
# Commission + half the bid/ask on a ~$5-10 SPY put: ~1% of premium.
OPTION_FEE = __import__('decimal').Decimal('0.01')

def ncdf(x):
    """Standard normal CDF, vectorized in C (scipy's ndtr, as optlab/bs.py uses)."""
    return ndtr(np.asarray(x, float))


def bs_put(S, K, T, r, q, sig):
    d1 = (np.log(S / K) + (r - q + 0.5 * sig * sig) * T) / (sig * np.sqrt(T))
    d2 = d1 - sig * np.sqrt(T)
    return K * np.exp(-r * T) * ncdf(-d2) - S * np.exp(-q * T) * ncdf(-d1), d1


def implied_vol(px, S, K, T, r, q):
    """Vectorized bisection on sigma in [0.005, 3]; NaN when the price is below intrinsic-ish bounds."""
    lo, hi = np.full_like(px, 0.005), np.full_like(px, 3.0)
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        p, _ = bs_put(S, K, T, r, q, mid)
        hi = np.where(p > px, mid, hi)
        lo = np.where(p > px, lo, mid)
    iv = 0.5 * (lo + hi)
    p_lo, _ = bs_put(S, K, T, r, q, np.full_like(px, 0.005))
    p_hi, _ = bs_put(S, K, T, r, q, np.full_like(px, 3.0))
    return np.where((px > p_lo) & (px < p_hi), iv, np.nan)


def candidates(con, start, end):
    """All SPY puts on the next monthly expiry, on each session after a monthly expiry, with S, r, q."""
    return con.execute(f"""
        WITH x AS (SELECT trade_date FROM lake.sessions WHERE is_monthly_expiry),
        entries AS (
            SELECT s.next_session AS trade_date,
                   (SELECT min(trade_date) FROM x WHERE x.trade_date > s.next_session) AS expiration
            FROM lake.sessions s WHERE s.is_monthly_expiry AND s.next_session BETWEEN ? AND ?),
        e AS (SELECT e.*, s.prev_session AS exit_date FROM entries e JOIN lake.sessions s ON s.trade_date = e.expiration),
        px AS (SELECT trade_date, close FROM lake.prices_adjusted
               WHERE symbol = '{SYMBOL}' AND trade_date BETWEEN ? AND ? AND traded),
        rate AS (SELECT DISTINCT rate_date, yield_percent / 100 AS r FROM lake.treasury_yields
                 WHERE curve_type = 'par_nominal' AND tenor = '1M'),
        divs AS (SELECT ex_date, amount FROM lake.dividends_clean WHERE symbol = '{SYMBOL}')
        SELECT o.session_date AS trade_date, o.contract, o.expiration, e.exit_date, o.strike, o.close AS put_close,
               o.volume, p.close AS S, rt.r,
               (SELECT coalesce(sum(amount), 0) FROM divs WHERE ex_date > e.trade_date - INTERVAL 365 DAY
                  AND ex_date <= e.trade_date) / p.close AS q
        FROM lake.option_bars_clean o
        JOIN e ON o.session_date = e.trade_date AND o.expiration = e.expiration
        JOIN px p ON p.trade_date = o.session_date
        ASOF LEFT JOIN rate rt ON rt.rate_date <= o.session_date
        WHERE o.contract >= '{SYMBOL}0' AND o.contract < '{SYMBOL}:'   -- OCC symbols start with the root: file skipping
          AND o.ticker = '{SYMBOL}' AND o.kind = 'P' AND NOT o.is_adjusted AND o.volume >= {MIN_VOLUME}
          AND o.close > 0 AND o.session_date BETWEEN ? AND ?
          AND o.bar_date BETWEEN CAST(? AS DATE) - INTERVAL 14 DAY AND ?   -- pushes into the scan (session_date can't)
        ORDER BY o.session_date, o.strike""", [start, end, start, end + pd.Timedelta(days=45),
                                               start, end, start, end]).df()


def pick(c, target):
    c = c.copy()
    c['dte'] = (pd.to_datetime(c.expiration) - pd.to_datetime(c.trade_date)).dt.days
    T = c.dte.to_numpy(float) / 365.0
    S, K, r, q, px = (c[k].to_numpy(float) for k in ('S', 'strike', 'r', 'q', 'put_close'))
    c['iv'] = implied_vol(px, S, K, T, r, q)
    _, d1 = bs_put(S, K, T, r, q, c.iv.to_numpy(float))
    c['delta'] = -np.exp(-q * T) * ncdf(-d1)
    c = c.dropna(subset=['iv'])
    c['miss'] = (c.delta + target).abs()
    best = c.sort_values(['trade_date', 'miss', 'strike']).groupby('trade_date', as_index=False).head(1)
    return best.sort_values('trade_date').reset_index(drop=True)


def make_option(occ, strike, activation_ns, expiration_ns):
    return OptionContract(
        instrument_id=InstrumentId.from_str(f'{occ}.{VENUE}'), raw_symbol=Symbol(occ),
        asset_class=AssetClass.EQUITY, currency=USD, price_precision=2, price_increment=Price.from_str('0.01'),
        multiplier=Quantity.from_int(100), lot_size=Quantity.from_int(1), underlying=SYMBOL + RAW_SUFFIX,
        option_kind=OptionKind.PUT, strike_price=Price(float(strike), 2), activation_ns=int(activation_ns),
        expiration_ns=int(expiration_ns), ts_event=0, ts_init=0, maker_fee=OPTION_FEE, taker_fee=OPTION_FEE)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--start', default='2024-11-08')
    ap.add_argument('--end', default='2026-11-06')
    ap.add_argument('--delta', type=float, default=0.30)
    a = ap.parse_args()
    start, end = pd.Timestamp(a.start).date(), pd.Timestamp(a.end).date()
    t0 = time.time()
    con = lakeread.connect()

    c = candidates(con, start, end)
    sig = pick(c, a.delta)
    sig['underlying'] = SYMBOL
    sig = sig.rename(columns={'S': 'underlying_close', 'put_close': 'entry_close'})
    sig = sig[['trade_date', 'contract', 'underlying', 'expiration', 'strike', 'exit_date', 'underlying_close',
               'entry_close', 'iv', 'delta', 'dte', 'r', 'q']]
    for col in ('trade_date', 'expiration', 'exit_date'):
        sig[col] = pd.to_datetime(sig[col])

    last = max(pd.Timestamp(end), sig.expiration.max())
    rbars = equity_bars(con, pd.DataFrame([(SYMBOL, pd.Timestamp(start), last)], columns=['symbol', 'start', 'end']),
                        raw=True)
    obars = option_bars(con, sig)
    sess = con.execute(f"""SELECT trade_date AS d, epoch_ns(open_at) AS open_ns, epoch_ns(close_at) AS close_ns
        FROM lake.sessions WHERE trade_date IN ({sql_dates(pd.concat([sig.trade_date, sig.expiration]))})""").df()
    sess['d'] = pd.to_datetime(sess.d)
    sess = sess.set_index('d')

    shutil.rmtree(CATALOG, ignore_errors=True)
    SIGNALS.mkdir(exist_ok=True)
    write_signal(sig, SIGNALS / 'spy_put.parquet')
    catalog = ParquetDataCatalog(str(CATALOG))
    under = make_equity(SYMBOL, RAW_SUFFIX)
    catalog.write_data(wrangle(under, rbars))
    insts, n_obars = [under], 0
    groups = dict(tuple(obars.groupby('contract')))
    for r in sig.itertuples():
        inst = make_option(r.contract, r.strike, sess.loc[r.trade_date, 'open_ns'], sess.loc[r.expiration, 'close_ns'])
        insts.append(inst)
        if r.contract in groups:
            bars = wrangle(inst, groups[r.contract])
            catalog.write_data(bars)
            n_obars += len(bars)
    catalog.write_data(insts)

    pd.set_option('display.width', 200)
    print(sig[['trade_date', 'contract', 'dte', 'underlying_close', 'strike', 'entry_close', 'iv', 'delta']]
          .assign(trade_date=sig.trade_date.dt.date).round(3).to_string(index=False))
    print(f'\n{len(sig)} entries, {len(rbars)} SPY raw bars, {n_obars} option bars; '
          f'delta {sig.delta.min():.3f}..{sig.delta.max():.3f}; catalog {CATALOG} ({time.time() - t0:.0f}s)')


if __name__ == '__main__':
    main()
