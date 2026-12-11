"""Trading-cost calibration: suggested `slippage_pct` and `impact_coef` per underlying class from lake data.

    uv run python -m optlab.cli calibrate [--from D] [--to D] [--underlyings A,B] [--class equity|etf|index] [--json]

Reads the lake READ_ONLY (optlab.data.q) and writes nothing back; the result goes to cache/calibration/ and stdout.
It never changes Config defaults: the numbers are suggestions to pass as overrides. Method and limits:
docs/DEBUGGING.md §4m.

Sources, best first:
1. lake.options_eod (end-of-day indicative bid/ask, 16 strikes near spot): quoted half-spread (ask - bid) / 2 / mid.
   Used for slippage_pct once a class has QUOTE_MIN rows in the window; empty today, then reported as "no quote data".
2. lake.option_bars_1m (trades only, no quotes, no direction), for the contract-days of lake.option_bars_clean (the
   engine's fill bars; 1/--sample of the contracts by hash): per contract-day, from the minute bars,
   - Abdi-Ranaldo (2017) close-high-low, the slippage estimate: spread^2 = 4 E[(c_t - eta_t)(c_t - eta_t+1)],
     c = log close, eta = mid of log high/low, over consecutive minutes that both have >= 2 trades (a one-trade minute
     has high = low = close and would pull it to 0); half-spread = spread / 2. Its range also carries the
     underlying's move within the minute, so it leans high.
   - Roll (1984), reported only: half = sqrt(-E[d_t d_t-1]) on log minute-close changes, raw and delta-hedged
     (e = d - beta x ds, beta = delta x S / O, ds = the underlying's log minute-close change, stock_bars_1m ASOF;
     SPX -> SPY). Not used: beta is ~10-50, so the underlying's own minute autocorrelation (raw) or the timing gap
     between the option trade and the underlying's minute close (hedged) dominates the bounce.
   Each contract-day's moment is averaged over its minutes, then contract-days are averaged with equal weight (the
   engine fills once per contract-day), negatives kept (truncating per day biases up); the square root comes last.
   Needs >= MIN_PAIRS minute pairs, so contract-days with only a few trades (daily volume < ~10) rarely qualify.
   - Impact: per minute, y = |ln(vwap_t) - ln(close_t-1) - beta x ds_t| (the minute's average trade price vs the last
     trade before it, net of the underlying's move), x1 = sqrt(minute volume / contract-day volume) (participation,
     as the engine's sqrt(qty / bar volume)), x2 = sqrt(minutes since the previous bar) (diffusion control).
     Within-contract-day (fixed-effects) OLS of y on x1, x2: the x1 slope is impact_coef in impact = coef x price x
     sqrt(qty / volume). The fixed effect absorbs each contract-day's spread and volatility level. Limits: no trade
     sign, so |move| also carries volatility that coincides with volume (biases coef up) and bounce that varies with
     size; a minute's flow is many independent orders, not one parent order (so it measures the immediate price
     response, not a metaorder's); participation is within the day, not the engine's one-shot qty. A square-root-law
     reference (0.5 x the option's intraday realized vol) is printed next to it as the metaorder-style upper scale.
Buckets: class (equity / etf / index), |delta| (Black-Scholes from the daily close, raw spot, 1M T-bill, q = 0),
DTE (calendar), daily bar volume and option price. Suggested values use the TYPICAL bucket (the engine's usual
short-premium fill). Uncertainty: 90% bootstrap intervals over contract-days (BOOT draws).
"""
from __future__ import annotations

import json
import math
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from optlab import bs, data

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / 'cache' / 'calibration'

DEFAULT_UNDERLYINGS = {
    'equity': ['AAPL', 'MSFT', 'NVDA', 'GOOGL', 'META', 'AMZN', 'TSLA', 'AMD', 'KO', 'JPM', 'XOM'],
    'etf': ['SPY', 'QQQ', 'IWM', 'GLD', 'TLT', 'XLF'],
    'index': ['SPX'],
}
INDEX_ROOTS = {'SPX': ['SPX', 'SPXW'], 'NDX': ['NDX', 'NDXP'], 'RUT': ['RUT', 'RUTW']}
MINUTE_PROXY = {'SPX': 'SPY', 'NDX': 'QQQ', 'RUT': 'IWM'}   # stock_bars_1m has no index minutes; log moves ~ the ETF's
DEFAULT_FROM = '2026-08-03'          # option_bars_1m is fully loaded from Aug 2026 (earlier months still backfilling)
MIN_PAIRS = 3                        # minute pairs a contract-day needs for Roll / Abdi-Ranaldo / impact
QUOTE_MIN = 200                      # quote rows a class needs before quotes replace the minute-bar estimate
BOOT = 300
SLIP_SOURCE = 'minute bars (Abdi-Ranaldo on minutes with >= 2 trades)'

DELTA_EDGES = [0, 0.05, 0.15, 0.30, 0.50, 0.70, 1.0001]
DTE_EDGES = [0, 2, 8, 22, 46, 91, 100000]
VOL_EDGES = [1, 10, 100, 1000, 10000, 10 ** 12]
PX_EDGES = [0, 0.10, 0.50, 2.0, 10.0, 1e9]
# the engine's typical fill: short premium, 5-50 delta, 8-90 DTE, a liquid enough strike (min_volume ~10), priced
# >= $0.50 (sub-$0.50 options sit on the tick size and their relative spreads, 5-30%, would swamp an equal-weight mean)
TYPICAL = {'delta': (0.05, 0.50), 'dte': (8, 90), 'vol_min': 10, 'px_min': 0.50}


def _label(edges, fmt):
    return [fmt(lo, hi) for lo, hi in zip(edges[:-1], edges[1:])]


DELTA_LABELS = _label(DELTA_EDGES, lambda a, b: f'{a:.2f}-{min(b, 1):.2f}')
DTE_LABELS = _label(DTE_EDGES, lambda a, b: f'{a}-{b - 1}' if b < 100000 else f'{a}+')
VOL_LABELS = _label(VOL_EDGES, lambda a, b: f'{a:,}-{b - 1:,}' if b < 10 ** 12 else f'{a:,}+')
PX_LABELS = _label(PX_EDGES, lambda a, b: f'${a:g}-{b:g}' if b < 1e9 else f'${a:g}+')


# ------------------------------------------------------------------------------------------- lake reads

def classify(tickers) -> dict:
    """ticker -> 'equity' | 'etf' | 'index' (index roots by name, the rest from security_master.quote_type)."""
    out = {t: 'index' for t in tickers if t in INDEX_ROOTS}
    rest = [t for t in tickers if t not in out]
    if rest:
        df = data.q(f"SELECT symbol, quote_type FROM lake.security_master WHERE symbol IN ({_in(rest)})")
        qt = dict(zip(df.symbol, df.quote_type))
        for t in rest:
            out[t] = 'etf' if (qt.get(t) or '').upper() == 'ETF' else 'equity'
    return out


def _in(xs) -> str:
    for x in xs:
        if not data.TICKER_RE.match(x):
            raise ValueError(f'bad symbol: {x}')
    return ','.join(f"'{x}'" for x in xs)


def _roots(ticker: str) -> list[str]:
    return INDEX_ROOTS.get(ticker, [ticker.replace('.', '').replace('-', '')])


def daily_bars(ticker: str, lo: str, hi: str, sample: int) -> pd.DataFrame:
    """The engine's own fill bars (option_bars_clean: daily close and volume) per contract-day, 1/sample of the
    contracts (hash(contract), the same sample as minute_stats)."""
    samp = f'AND hash(contract) % {int(sample)} = 0' if sample > 1 else ''
    df = data.q(f"""
      SELECT contract, session_date, kind, strike, expiration, close AS close_day, volume AS vday
      FROM lake.option_bars_clean
      WHERE {data.contract_filter(ticker)} AND {data._bar_dates_sql(lo, hi)}
        AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND NOT is_adjusted AND close > 0 {samp}""")
    df['ticker'] = ticker
    return df


def minute_stats(ticker: str, lo: str, hi: str, cd: pd.DataFrame) -> pd.DataFrame:
    """Per contract-day sums from option_bars_1m (regular hours) for the contract-days in `cd` (contract,
    session_date, beta = option elasticity d ln O / d ln S at the daily close). The underlying's minute close
    (stock_bars_1m, ASOF the option bar; SPX -> SPY) gives ds; e = d - beta x ds is the delta-hedged log change."""
    roots = _roots(ticker)
    rng = ' OR '.join(f"(o.contract >= '{r}0' AND o.contract < '{r}:')" for r in roots)
    proxy = MINUTE_PROXY.get(ticker, ticker)
    cd = cd[['contract', 'session_date', 'beta']].assign(session_date=pd.to_datetime(cd.session_date).dt.date,
                                                         beta=cd.beta.fillna(0.0))
    sql = f"""
    WITH m AS (
      SELECT o.contract, o.session_date, o.ts, o.close, o.high, o.low, o.vwap, o.volume, o.trade_count, c.beta
      FROM lake.option_bars_1m o JOIN cd c ON o.contract = c.contract AND o.session_date = c.session_date::DATE
      WHERE o.session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND o.underlying IN ({_in(roots)}) AND ({rng})
        AND o.close > 0 AND o.low > 0 AND o.high >= o.low AND o.vwap > 0 AND o.volume > 0
        AND (o.ts AT TIME ZONE 'America/New_York')::TIME BETWEEN TIME '09:30' AND TIME '16:14:59'
    ), s AS (
      SELECT ts, ln(close) AS ls FROM lake.stock_bars_1m
      WHERE symbol = '{proxy}' AND session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND close > 0
    ), j AS (
      SELECT m.*, s.ls FROM m ASOF LEFT JOIN s ON m.ts >= s.ts
    ), a AS (
      SELECT *, ln(close) AS lc, (ln(high) + ln(low)) / 2 AS eta,
             ln(close) - lag(ln(close)) OVER w AS d,
             coalesce(ls - lag(ls) OVER w, 0) AS ds,
             lead((ln(high) + ln(low)) / 2) OVER w AS eta_next,
             lead(trade_count) OVER w AS tc_next,
             lag(close) OVER w AS prev_close,
             epoch(ts - lag(ts) OVER w) / 60.0 AS gap,
             sum(volume) OVER (PARTITION BY contract, session_date) AS vmin
      FROM j WINDOW w AS (PARTITION BY contract, session_date ORDER BY ts)
    ), a2 AS (SELECT *, d - beta * ds AS e FROM a
    ), b AS (
      SELECT *, lag(d) OVER w AS d_prev, lag(e) OVER w AS e_prev,
             CASE WHEN prev_close IS NOT NULL THEN sqrt(volume / vmin) END AS x1,
             CASE WHEN prev_close IS NOT NULL THEN sqrt(gap) END AS x2,
             CASE WHEN prev_close IS NOT NULL THEN abs(ln(vwap) - ln(prev_close) - beta * ds) END AS y
      FROM a2 WINDOW w AS (PARTITION BY contract, session_date ORDER BY ts)
    )
    SELECT contract, session_date, count(*) AS n_bars, max(vmin) AS vmin,
           sum(vwap * volume) / sum(volume) AS vwap_day, arg_max(close, ts) AS close_last,
           count(d * d_prev) AS r_n, sum(d * d_prev) AS r_xy, sum(e * e_prev) AS h_xy,
           sum(e * e) AS rv,
           count(CASE WHEN trade_count >= 2 AND tc_next >= 2 THEN eta_next END) AS ar_n,
           sum(CASE WHEN trade_count >= 2 AND tc_next >= 2 THEN (lc - eta) * (lc - eta_next) END) AS ar_s,
           count(y) AS i_n, sum(x1) AS i_x1, sum(x2) AS i_x2, sum(y) AS i_y,
           sum(x1 * x1) AS i_11, sum(x2 * x2) AS i_22, sum(x1 * x2) AS i_12, sum(x1 * y) AS i_1y, sum(x2 * y) AS i_2y
    FROM b GROUP BY contract, session_date
    """
    df = data.q(sql, cd=cd)
    df['session_date'] = pd.to_datetime(df.session_date).astype('datetime64[ns]')
    return df


def spots(tickers, lo, hi) -> pd.DataFrame:
    """(ticker, session_date) -> raw close (prices_adjusted.close; SPX/NDX/RUT from silver.index_prices)."""
    eq = [t for t in tickers if t not in INDEX_ROOTS]
    ix = [t for t in tickers if t in INDEX_ROOTS]
    parts = []
    if eq:
        parts.append(f"""SELECT symbol AS ticker, trade_date AS session_date, close AS spot FROM lake.prices_adjusted
                         WHERE symbol IN ({_in(eq)}) AND trade_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND close > 0""")
    if ix:
        parts.append(f"""SELECT symbol AS ticker, trade_date AS session_date, close AS spot FROM lake.silver.index_prices
                         WHERE symbol IN ({_in(ix)}) AND trade_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND close > 0""")
    return data.q(' UNION ALL '.join(parts)) if parts else pd.DataFrame(columns=['ticker', 'session_date', 'spot'])


def rates_1m(lo, hi) -> pd.DataFrame:
    return data.q(f"""SELECT trade_date AS session_date, r_1m AS r FROM lake.rates_daily
                      WHERE trade_date BETWEEN DATE '{lo}' - INTERVAL 10 DAY AND DATE '{hi}' AND r_1m IS NOT NULL""")


def quotes(tickers, lo, hi) -> pd.DataFrame:
    """options_eod rows (indicative bid/ask) for the tickers' roots in the window; empty frame when none."""
    root_of = {r: t for t in tickers for r in _roots(t)}
    try:
        df = data.q(f"""
          SELECT regexp_extract(contract, '^(.+?)[0-9]{{6}}[CP][0-9]{{8}}$', 1) AS root, contract, session_date,
                 expiration, strike, kind, bid, ask, delta, volume
          FROM lake.options_eod
          WHERE session_date BETWEEN DATE '{lo}' AND DATE '{hi}' AND bid > 0 AND ask > bid
            AND regexp_extract(contract, '^(.+?)[0-9]{{6}}[CP][0-9]{{8}}$', 1) IN ({_in(list(root_of))})""")
    except Exception as e:  # noqa: BLE001 - a missing table reads as "no quotes", not a crash
        return pd.DataFrame({'error': [str(e)]}).iloc[:0]
    df['ticker'] = df.root.map(root_of)
    return df


# ------------------------------------------------------------------------------------------- features

def add_features(df: pd.DataFrame, spot: pd.DataFrame, rate: pd.DataFrame, cls: dict) -> pd.DataFrame:
    df = df.copy()
    ns = 'datetime64[ns]'    # one resolution everywhere: merge_asof refuses [s] vs [us] keys
    df['session_date'] = pd.to_datetime(df.session_date).astype(ns)
    df['expiration'] = pd.to_datetime(df.expiration).astype(ns)
    spot = spot.assign(session_date=pd.to_datetime(spot.session_date).astype(ns))
    df = df.merge(spot, on=['ticker', 'session_date'], how='left')
    rate = rate.assign(session_date=pd.to_datetime(rate.session_date).astype(ns)).sort_values('session_date')
    df = pd.merge_asof(df.sort_values('session_date'), rate, on='session_date').reset_index(drop=True)
    df['cls'] = df.ticker.map(cls)
    df['dte'] = (df.expiration - df.session_date).dt.days
    px = df.close_day if 'close_day' in df else (df.bid + df.ask) / 2
    df['px'] = px
    if 'delta' in df and df['delta'].notna().any():
        df['absdelta'] = df['delta'].abs()
        df['beta'] = df['delta'] * df.spot / px
    else:
        T = (df.dte.clip(lower=0) + 0.5) / 365.0
        call = (df.kind == 'C').to_numpy()
        S, K, r = df.spot.to_numpy(float), df.strike.to_numpy(float), df.r.fillna(0.04).to_numpy(float)
        ok = np.isfinite(S) & (S > 0)
        iv = np.full(len(df), np.nan)
        if ok.any():
            iv[ok] = bs.implied_vol(px.to_numpy(float)[ok], call[ok], S[ok], K[ok], T.to_numpy()[ok], r[ok], 0.0)
        dl = np.full(len(df), np.nan)
        good = np.isfinite(iv)
        dl[good] = np.abs(bs.delta(call[good], S[good], K[good], T.to_numpy()[good], r[good], 0.0, iv[good]))
        # no IV (price below intrinsic / stale): deep ITM -> |delta| ~1, far OTM -> ~0, from moneyness
        mny = np.where(call, S / K - 1, K / S - 1)
        dl = np.where(good, dl, np.where(mny > 0.02, 0.99, np.where(mny < -0.02, 0.01, np.nan)))
        df['absdelta'] = dl
        # elasticity d ln O / d ln S = delta x S / O (puts negative): hedges the underlying's minute moves out
        df['beta'] = np.where(call, 1.0, -1.0) * dl * S / px.to_numpy(float)
    vol = df.vday if 'vday' in df else df.get('volume')
    df['b_delta'] = pd.cut(df.absdelta, DELTA_EDGES, right=False, labels=DELTA_LABELS)
    df['b_dte'] = pd.cut(df.dte, DTE_EDGES, right=False, labels=DTE_LABELS)
    df['b_vol'] = pd.cut(pd.to_numeric(vol, errors='coerce'), VOL_EDGES, right=False, labels=VOL_LABELS)
    df['b_px'] = pd.cut(df.px, PX_EDGES, right=False, labels=PX_LABELS)
    df['typical'] = (df.absdelta.between(*TYPICAL['delta']) & df.dte.between(*TYPICAL['dte'])
                     & (pd.to_numeric(vol, errors='coerce') >= TYPICAL['vol_min']) & (df.px >= TYPICAL['px_min']))
    return df


# ------------------------------------------------------------------------------------------- estimators

def _per_cd(df: pd.DataFrame) -> pd.DataFrame:
    """Per contract-day moments: roll_m = autocovariance of log minute-close changes, hroll_m = the same after
    hedging out the underlying (e = d - beta x ds), ar_m = Abdi-Ranaldo moment (x4 = spread^2)."""
    out = pd.DataFrame(index=df.index)
    # no per-day demeaning: on a few minute pairs the sample means add a spurious -var/n autocovariance; a minute's
    # expected log change is ~0
    n = df.r_n.where(df.r_n >= MIN_PAIRS)
    out['roll_m'] = df.r_xy / n
    out['hroll_m'] = df.h_xy / n
    out['ar_m'] = (df.ar_s / df.ar_n.where(df.ar_n >= MIN_PAIRS)) * 4
    out['gap'] = (np.log(df.close_day) - np.log(df.vwap_day)).abs() if 'vwap_day' in df else np.nan
    return out


def _roll(m):
    return math.sqrt(-m) if m is not None and np.isfinite(m) and m < 0 else 0.0


def _ar(m):
    return math.sqrt(m) / 2 if m is not None and np.isfinite(m) and m > 0 else 0.0


def spread_table(df: pd.DataFrame, by: str) -> list[dict]:
    """Minute-bar half-spread estimates (fractions of price) per class x bucket."""
    m = _per_cd(df)
    rows = []
    for (c, b), g in df.groupby(['cls', by], observed=True):
        mg = m.loc[g.index]
        rows.append({'class': c, 'bucket': str(b), 'contract_days': int(len(g)),
                     'n_roll': int(mg.roll_m.notna().sum()), 'n_ar': int(mg.ar_m.notna().sum()),
                     'roll_half': _roll(mg.roll_m.mean()), 'hroll_half': _roll(mg.hroll_m.mean()),
                     'ar_half': _ar(mg.ar_m.mean()), 'close_vwap_gap_median': float(mg.gap.median()),
                     'median_px': float(g.px.median())})
    return rows


def _boot_half(mvals: np.ndarray, kind: str, rng, n=BOOT):
    mvals = mvals[np.isfinite(mvals)]
    if len(mvals) < 20:
        return None, None
    idx = rng.integers(0, len(mvals), size=(n, len(mvals)))
    means = mvals[idx].mean(axis=1)
    h = np.sqrt(np.clip(-means, 0, None)) if kind == 'roll' else np.sqrt(np.clip(means, 0, None)) / 2
    return float(np.percentile(h, 5)), float(np.percentile(h, 95))


def impact_fit(df: pd.DataFrame, rng, n=BOOT) -> dict:
    """Within-contract-day OLS of |vwap - prev close| on sqrt(participation) and sqrt(gap minutes)."""
    g = df[df.i_n >= MIN_PAIRS]
    if len(g) < 20:
        return {'contract_days': int(len(g)), 'impact_coef': None}
    nn = g.i_n.to_numpy(float)
    s11 = (g.i_11 - g.i_x1 ** 2 / nn).to_numpy()
    s22 = (g.i_22 - g.i_x2 ** 2 / nn).to_numpy()
    s12 = (g.i_12 - g.i_x1 * g.i_x2 / nn).to_numpy()
    s1y = (g.i_1y - g.i_x1 * g.i_y / nn).to_numpy()
    s2y = (g.i_2y - g.i_x2 * g.i_y / nn).to_numpy()

    def solve(w):
        a11, a22, a12, b1, b2 = (float(np.dot(w, v)) for v in (s11, s22, s12, s1y, s2y))
        det = a11 * a22 - a12 * a12
        if det <= 0:
            return np.nan, np.nan
        return (b1 * a22 - b2 * a12) / det, (a11 * b2 - a12 * b1) / det

    b1, b2 = solve(np.ones(len(g)))
    # univariate (no gap control), for reference
    uni = float(s1y.sum() / s11.sum()) if s11.sum() > 0 else None
    boots = np.array([solve(np.bincount(rng.integers(0, len(g), len(g)), minlength=len(g)))[0] for _ in range(n)])
    boots = boots[np.isfinite(boots)]
    # square-root-law reference (Torre / Almgren; Toth et al. 2011): impact ~ Y x sigma_daily x sqrt(Q / V), Y ~ 0.5,
    # sigma_daily = the option's own intraday realized log vol (sqrt of the sum of squared minute-close changes;
    # bounce inflates it on thin contracts). As a fraction of price this IS impact_coef.
    rv = float(np.sqrt(g.rv.clip(lower=0)).median())
    return {'contract_days': int(len(g)), 'minutes': int(g.i_n.sum()), 'impact_coef': float(b1),
            'daily_rv_median': rv, 'sqrt_law_ref': 0.5 * rv,
            'ci90': [float(np.percentile(boots, 5)), float(np.percentile(boots, 95))] if len(boots) else None,
            'gap_coef': float(b2), 'impact_coef_no_gap_control': uni,
            'median_participation_per_minute': float((g.i_x1 / g.i_n).median() ** 2)}


def quote_table(qdf: pd.DataFrame, by: str) -> list[dict]:
    rows = []
    for (c, b), g in qdf.groupby(['cls', by], observed=True):
        rel = (g.ask - g.bid) / 2 / ((g.ask + g.bid) / 2)
        rows.append({'class': c, 'bucket': str(b), 'n': int(len(g)), 'half_median': float(rel.median()),
                     'half_mean': float(rel.mean()), 'median_px': float(g.px.median())})
    return rows


# ------------------------------------------------------------------------------------------- driver

def calibrate(lo: str = DEFAULT_FROM, hi: str | None = None, underlyings=None, klass: str | None = None,
              sample: int = 4, boot: int = BOOT, seed: int = 0, log=print) -> dict:
    hi = hi or str(date.today())
    if underlyings:
        tickers = [t.strip().upper() for t in underlyings if t.strip()]
    else:
        tickers = [t for c, ts in DEFAULT_UNDERLYINGS.items() if not klass or c == klass for t in ts]
    cls = classify(tickers)
    if klass:
        tickers = [t for t in tickers if cls[t] == klass]
    if not tickers:
        raise ValueError('no underlyings left after the --class filter')
    t0 = time.time()
    rng = np.random.default_rng(seed)
    spot, rate = spots(tickers, lo, hi), rates_1m(lo, hi)

    frames = []
    for t in tickers:
        cd = add_features(daily_bars(t, lo, hi, sample), spot, rate, cls)
        mm = minute_stats(t, lo, hi, cd) if len(cd) else None
        f = cd.merge(mm, on=['contract', 'session_date'], how='left') if mm is not None else cd
        log(f'  {t}: {len(f):,} contract-days, {int(f.n_bars.notna().sum()) if "n_bars" in f else 0:,} with minute '
            f'bars ({time.time() - t0:.0f} s)')
        frames.append(f)
    mdf = pd.concat(frames, ignore_index=True)
    mdf = mdf[np.isfinite(mdf.px) & (mdf.px > 0)].reset_index(drop=True)
    for col in ('r_n', 'ar_n', 'i_n'):
        mdf[col] = mdf[col].fillna(0)

    qdf = quotes(tickers, lo, hi)
    quote_rows = int(len(qdf))
    if quote_rows:
        qdf = add_features(qdf, spot, rate, cls)

    res = {'generated': time.strftime('%Y-%m-%d %H:%M:%S'), 'lake_snapshot': data.current_snapshot(),
           'window': [lo, hi], 'underlyings': {t: cls[t] for t in tickers}, 'contract_sample': f'1/{sample}',
           'minute_sessions': [str(mdf.session_date.min().date()), str(mdf.session_date.max().date())] if len(mdf) else None,
           'contract_days': int(len(mdf)), 'quote_rows': quote_rows,
           'quote_note': None if quote_rows else 'no quote data yet: lake.options_eod has no rows in the window',
           'spread': {}, 'quotes': {}, 'impact': {}, 'suggested': {}, 'seconds': None}
    for dim in ('b_delta', 'b_dte', 'b_vol', 'b_px'):
        res['spread'][dim[2:]] = spread_table(mdf, dim)
        if quote_rows:
            res['quotes'][dim[2:]] = quote_table(qdf, dim)

    per = _per_cd(mdf)
    for c in sorted(mdf.cls.unique()):
        g = mdf[mdf.cls == c]
        typ = g[g.typical]
        mt = per.loc[typ.index]
        roll, hroll, ar = _roll(mt.roll_m.mean()), _roll(mt.hroll_m.mean()), _ar(mt.ar_m.mean())
        ar_ci = _boot_half(mt.ar_m.to_numpy(), 'ar', rng, boot)
        imp_all = impact_fit(g, rng, boot)
        imp_typ = impact_fit(typ, rng, boot)
        res['impact'][c] = {'all': imp_all, 'typical': imp_typ}
        # slippage: Abdi-Ranaldo. Roll (raw or delta-hedged) is reported but not used: an option's log change is
        # its elasticity (delta x S / O, ~10-50) times the underlying's, so a tiny negative minute autocorrelation of
        # the underlying, or the timing gap between the option trade and the underlying's minute close in the hedge,
        # swamps the bounce. A quote estimate replaces it once options_eod has QUOTE_MIN rows for the class.
        src, slip, n, ci = SLIP_SOURCE, ar, int(mt.ar_m.notna().sum()), ar_ci
        qn = 0
        if quote_rows:
            qt = qdf[(qdf.cls == c) & qdf.typical]
            qn = int(len(qt))
            if qn >= QUOTE_MIN:
                rel = ((qt.ask - qt.bid) / 2 / ((qt.ask + qt.bid) / 2)).to_numpy()
                bm = [np.median(rel[rng.integers(0, qn, qn)]) for _ in range(boot)]
                src, slip, n = 'options_eod quotes (median half-spread / mid)', float(np.median(rel)), qn
                ci = (float(np.percentile(bm, 5)), float(np.percentile(bm, 95)))
        coef = imp_typ.get('impact_coef') if imp_typ.get('impact_coef') is not None else imp_all.get('impact_coef')
        ci_w = (ci[1] - ci[0]) / slip if ci and ci[0] is not None and slip else None
        conf = ('low' if n < 300 or ci_w is None or ci_w > 0.5 else 'medium' if n < 3000 or ci_w > 0.2 else 'high')
        if src == SLIP_SOURCE and conf == 'high':
            conf = 'medium'     # trades-only estimator: tight CI, but its bias (range carries underlying moves) is not
        px_med = float(typ.px.median()) if len(typ) else None
        res['suggested'][c] = {
            'slippage_pct': round(slip, 4), 'slippage_ci90': [round(x, 4) for x in ci] if ci and ci[0] is not None else None,
            'slippage_source': src, 'slippage_n': n, 'roll_half': round(roll, 4), 'hedged_roll_half': round(hroll, 4),
            'ar_half': round(ar, 4),
            'quote_rows_typical': qn, 'median_px': px_med,
            'half_spread_usd_at_median_px': round(slip * px_med, 4) if px_med else None,
            # floored at 0: a negative fit means "no measurable impact beyond the spread", not price improvement
            'impact_coef': round(max(coef, 0.0), 3) if coef is not None else None,
            'impact_sqrt_law_ref': round((imp_typ.get('sqrt_law_ref') or imp_all.get('sqrt_law_ref') or 0), 3),
            'impact_ci90': [round(x, 3) for x in (imp_typ.get('ci90') or imp_all.get('ci90') or [])] or None,
            'impact_n': imp_typ.get('contract_days') or imp_all.get('contract_days'),
            'confidence': conf,
            'scope': f"|delta| {TYPICAL['delta'][0]}-{TYPICAL['delta'][1]}, DTE {TYPICAL['dte'][0]}-"
                     f"{TYPICAL['dte'][1]}, daily volume >= {TYPICAL['vol_min']}, price >= ${TYPICAL['px_min']:.2f}"}
    res['seconds'] = round(time.time() - t0, 1)
    return res


def _clean(x):
    """Strict JSON: NaN/inf -> None, numpy scalars -> Python."""
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_clean(v) for v in x]
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


def to_json(res: dict) -> str:
    return json.dumps(_clean(res), indent=2, default=str, allow_nan=False)


def save(res: dict, path: str | None = None) -> Path:
    p = Path(path) if path else OUT_DIR / f"calibrate-{res['window'][0]}-{res['window'][1]}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_json(res))
    return p


def _p(x, d=2):
    return '-' if x is None or (isinstance(x, float) and not math.isfinite(x)) else f'{x * 100:.{d}f}%'


def report_lines(res: dict) -> list[str]:
    out = [f"Trading-cost calibration  window {res['window'][0]}..{res['window'][1]}  (minute sessions "
           f"{res['minute_sessions']}, contracts {res['contract_sample']}, lake snapshot {res['lake_snapshot']}, "
           f"{res['seconds']} s)",
           f"  underlyings: {', '.join(f'{t} ({c})' for t, c in res['underlyings'].items())}",
           f"  contract-days {res['contract_days']:,}; quotes: "
           + (f"{res['quote_rows']:,} options_eod rows" if res['quote_rows'] else res['quote_note']), '']
    names = {'delta': '|delta|', 'dte': 'DTE (days)', 'vol': 'daily volume', 'px': 'option price'}
    for dim, rows in res['spread'].items():
        out.append(f"Half-spread from minute bars by {names[dim]} (fraction of price; roll = Roll, h-roll = "
                   f"delta-hedged Roll (diagnostics only), AR = Abdi-Ranaldo (used), gap = median |ln close - ln vwap| "
                   f"(an upper bound: carries the day's drift))")
        out.append(f"  {'class':<7}{'bucket':<14}{'cdays':>8}{'n_roll':>8}{'roll':>9}{'h-roll':>9}{'AR':>9}"
                   f"{'gap':>9}{'med px':>9}")
        for r in rows:
            out.append(f"  {r['class']:<7}{r['bucket']:<14}{r['contract_days']:>8,}{r['n_roll']:>8,}"
                       f"{_p(r['roll_half']):>9}{_p(r['hroll_half']):>9}{_p(r['ar_half']):>9}"
                       f"{_p(r['close_vwap_gap_median']):>9}"
                       f"{r['median_px']:>9.2f}")
        q = res['quotes'].get(dim)
        if q:
            out.append(f"  quoted half-spread (options_eod) by {names[dim]}:")
            for r in q:
                out.append(f"  {r['class']:<7}{r['bucket']:<14}{r['n']:>8,}  median {_p(r['half_median'])}  "
                           f"mean {_p(r['half_mean'])}")
        out.append('')
    out.append('Impact: within-contract-day OLS of |ln vwap_t - ln close_t-1| on sqrt(minute vol / day vol), '
               'controlling sqrt(gap minutes)')
    for c, d in res['impact'].items():
        for k in ('all', 'typical'):
            i = d[k]
            if i.get('impact_coef') is None:
                out.append(f"  {c:<7}{k:<9} too few contract-days ({i['contract_days']})")
                continue
            out.append(f"  {c:<7}{k:<9} coef {i['impact_coef']:.3f}  90% CI [{i['ci90'][0]:.3f}, {i['ci90'][1]:.3f}]  "
                       f"(no gap control {i['impact_coef_no_gap_control']:.3f})  {i['contract_days']:,} contract-days, "
                       f"{i['minutes']:,} minutes; sqrt-law ref 0.5 x RV {i['sqrt_law_ref']:.3f}")
    out += ['', 'SUGGESTED (overrides, not defaults; scope: ' + next(iter(res['suggested'].values()), {}).get('scope', '')
            + ')']
    for c, s in res['suggested'].items():
        ci = s['slippage_ci90']
        ici = s['impact_ci90']
        out.append(f"  {c:<7} slippage_pct {s['slippage_pct']:.4f}"
                   + (f" [{ci[0]:.4f}, {ci[1]:.4f}]" if ci else '')
                   + f"  impact_coef {s['impact_coef']}" + (f" [{ici[0]}, {ici[1]}]" if ici else '')
                   + f"  n={s['slippage_n']:,}  confidence {s['confidence']}  (~${s['half_spread_usd_at_median_px']}"
                   f" at the median ${s['median_px']:.2f}; sqrt-law ref {s['impact_sqrt_law_ref']})")
    if res['suggested']:
        out.append(f"  slippage source: {next(iter(res['suggested'].values()))['slippage_source']}")
    if not res['quote_rows']:
        out.append('  no quote data yet: slippage comes from minute-bar estimators; re-run once options_eod fills.')
    return out


def cmd_calibrate(a) -> int:
    import sys
    log = (lambda *x: print(*x, file=sys.stderr)) if not a.quiet else (lambda *x: None)
    try:
        res = calibrate(a.from_ or DEFAULT_FROM, a.to, a.underlyings.split(',') if a.underlyings else None,
                        a.klass, a.sample, a.boot, log=log)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 2
    path = save(res, a.out)
    if a.json:
        print(to_json(res))
    else:
        print('\n'.join(report_lines(res)))
        print(f'\nwritten {path}')
    return 0
