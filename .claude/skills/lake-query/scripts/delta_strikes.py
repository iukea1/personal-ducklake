#!/usr/bin/env python3
"""Option strikes by Black-Scholes delta from the prod lake (read-only): "30-delta MSFT put at 30/60/90 DTE",
"SPX 45 DTE 30-delta put", "AAPL 20-delta strangle".

    .venv/bin/python .claude/skills/lake-query/scripts/delta_strikes.py --symbol MSFT --delta 0.30 --side put --dte 30,60,90
    .venv/bin/python .claude/skills/lake-query/scripts/delta_strikes.py --symbol SPX --delta -0.30 --dte 45
    .venv/bin/python .claude/skills/lake-query/scripts/delta_strikes.py --symbol AAPL --delta 0.20 --side strangle \
        --dte 30,45 --dollar-premium

Data: spot = raw close of the session (silver.prices; SPX/NDX/RUT/VIX from silver.index_prices, XSP = SPX / 10);
chain = option_bars_clean bars of that session (adjusted contracts left out; for index roots the regular-session
close from option_intraday_daily when the minute summary has the day, since the daily bar can end on an overnight
trade); r = rates_daily curve (latest on or before the session) interpolated at the DTE; q = trailing-365-day
applied cash dividends (dividends_clean) / spot, for an index its ETF's (SPY, QQQ, IWM). IV is inverted from each
close and delta computed with market_gold.implied_vol / bs_delta (the spy_skew_daily solver). Per target DTE the
nearest expiration with at least 3 traded strikes of the side is used; per side the strike whose delta_fit (delta
from the median IV of the 5 nearest traded strikes, robust to one stale print) is nearest the target.
"""
import argparse
import re
import sys
from datetime import date as Date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lakecli import connect  # noqa: E402  (importing it puts the repo root on sys.path)

import numpy as np  # noqa: E402
import sqlparts  # noqa: E402
from market_gold import CURVE_SQL, bs_delta, implied_vol  # noqa: E402

DIVIDEND_PROXY = {'SPX': 'SPY', 'XSP': 'SPY', 'NDX': 'QQQ', 'RUT': 'IWM', 'MRUT': 'IWM'}
INDEX_SPOT = {'SPX': ('SPX', 1.0), 'XSP': ('SPX', 0.1), 'NDX': ('NDX', 1.0), 'RUT': ('RUT', 1.0), 'VIX': ('VIX', 1.0),
              'MRUT': ('RUT', 0.1)}


def roots_for(ticker):
    """OCC roots whose bars carry this ticker (SPX -> SPX, SPXW; BRK.B -> BRKB)."""
    if ticker in sqlparts.INDEX_TICKERS:
        return [ticker] + [r for r, t in sqlparts.INDEX_ROOT_TICKER.items() if t == ticker]
    return [ticker.replace('.', '')]


def contract_ranges(roots):
    """SQL predicate + params: OCC symbols are root + yymmdd, so [ROOT0, ROOT:) holds the root (and its adjusted
    roots, filtered later) and lets DuckLake skip every other root's files."""
    pred = ' OR '.join('(o.contract >= ? AND o.contract < ?)' for _ in roots)
    return f'({pred})', [x for r in roots for x in (r + '0', r + ':')]


def one(db, sql, params):
    row = db.execute(sql, params).fetchone()
    return row[0] if row else None


def spot_sql(ticker):
    if ticker in INDEX_SPOT:
        sym, mult = INDEX_SPOT[ticker]
        return (f'SELECT trade_date, close * {mult} FROM lake.silver.index_prices WHERE symbol = ? '
                'AND trade_date <= ? ORDER BY trade_date DESC LIMIT 1', sym, f'silver.index_prices {sym}'
                + (f' x {mult}' if mult != 1 else ''))
    return (f'SELECT trade_date, close FROM lake.silver.prices WHERE symbol = ? AND {sqlparts.RAW_SIP} '
            'AND trade_date <= ? ORDER BY trade_date DESC LIMIT 1', ticker, 'silver.prices raw close')


def dividend_yield(db, ticker, day, spot):
    """(q, note): trailing-365-day applied cash dividends / close, as spy_skew_daily does."""
    sym = DIVIDEND_PROXY.get(ticker, None if ticker in sqlparts.INDEX_TICKERS else ticker)
    if sym is None:
        return 0.0, 'q = 0 (no dividend proxy)'
    divs = one(db, """SELECT coalesce(sum(amount), 0) FROM lake.dividends_clean WHERE symbol = ? AND status = 'applied'
                      AND ex_date > ?::DATE - INTERVAL 365 DAY AND ex_date <= ?""", [sym, day, day])
    base = spot if sym == ticker else one(db, f"""SELECT close FROM lake.silver.prices WHERE symbol = ? AND {sqlparts.RAW_SIP}
                                                  AND trade_date <= ? ORDER BY trade_date DESC LIMIT 1""", [sym, day])
    q = divs / base if base else 0.0
    return q, f'q {q:.4f} ({sym} trailing 365 d dividends {divs:.2f})'


def curve(db, day):
    """(curve date, days array, rate array) from rates_daily: the latest curve on or before `day`."""
    rows = db.execute(f"""SELECT trade_date, days, r FROM {CURVE_SQL} WHERE r IS NOT NULL
                          AND trade_date = (SELECT max(trade_date) FROM lake.rates_daily WHERE trade_date <= ?)
                          ORDER BY days""", [day]).fetchall()
    if not rows:
        return None, np.array([30.0]), np.array([0.0])
    return rows[0][0], np.array([r[1] for r in rows], float), np.array([r[2] for r in rows], float)


CHAIN_SQL = """
WITH o AS (
  SELECT o.contract, o.expiration, o.kind, o.strike, o.volume, o.trade_count, o.dte_days AS dte,
         {close} AS close, {close_src} AS close_src
  FROM lake.option_bars_clean o {intraday}
  WHERE {ranges} AND o.ticker = ? AND NOT o.is_adjusted AND o.session_date = ?
    AND o.bar_date BETWEEN ?::DATE - INTERVAL 7 DAY AND ? AND o.close > 0 AND o.volume >= ?
    AND o.kind IN (SELECT unnest(?::VARCHAR[])) AND o.strike BETWEEN ? AND ? AND o.dte_days >= 1
  QUALIFY row_number() OVER (PARTITION BY o.contract ORDER BY o.bar_date DESC) = 1),  -- index roots: the session's own bar
o2 AS (  -- SPX + SPXW share monthly expiries: one contract per strike, the most traded
  SELECT * FROM o QUALIFY row_number() OVER (PARTITION BY expiration, kind, strike ORDER BY volume DESC, contract) = 1),
e AS (  -- expirations with at least 3 traded strikes on every requested side
  SELECT expiration, any_value(dte) AS dte
  FROM (SELECT expiration, kind, any_value(dte) AS dte, count(*) AS n FROM o2 GROUP BY 1, 2)
  WHERE n >= 3 {monthly}
  GROUP BY 1 HAVING count(*) = ?),
t AS (
  SELECT tgt, e.expiration, e.dte FROM (SELECT unnest(?::INTEGER[]) AS tgt), e
  QUALIFY row_number() OVER (PARTITION BY tgt ORDER BY abs(e.dte - tgt), e.expiration) = 1)
SELECT t.tgt, o2.* FROM t JOIN o2 USING (expiration) ORDER BY t.tgt, o2.kind, o2.strike"""


def chain(db, ticker, day, spot, kinds, targets, min_volume, monthly, band):
    roots = roots_for(ticker)
    ranges, rparams = contract_ranges(roots)
    gth = any(r in sqlparts.GTH_ROOTS for r in roots)
    intraday = ('LEFT JOIN lake.option_intraday_daily i ON i.contract = o.contract AND i.session_date = o.session_date '
                'AND i.volume > 0') if gth else ''
    close = 'coalesce(i.close, o.close)' if gth else 'o.close'
    close_src = "CASE WHEN i.close IS NULL THEN 'daily bar' ELSE 'regular session' END" if gth else "'daily bar'"
    # monthly expiry = third Friday, or the session before it on a holiday (sessions.is_monthly_expiry)
    mon = 'AND expiration IN (SELECT trade_date FROM lake.sessions WHERE is_monthly_expiry)' if monthly else ''
    sql = CHAIN_SQL.format(close=close, close_src=close_src, intraday=intraday, ranges=ranges, monthly=mon)
    params = rparams + [ticker, day, day, day, min_volume, kinds, spot * (1 - band), spot * (1 + band), len(kinds),
                        targets]
    return db.execute(sql, params).df(), gth


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--symbol', required=True, help="ticker as in prices (MSFT, BRK.B) or an index (SPX, XSP, NDX, RUT)")
    ap.add_argument('--date', help='as-of session (default: newest session with both a spot close and option bars)')
    ap.add_argument('--delta', type=float, required=True, help='target delta, e.g. 0.30; negative means a put')
    ap.add_argument('--side', choices=('put', 'call', 'strangle'), help='default: put if --delta < 0, else call')
    ap.add_argument('--dte', default='30', help='target days to expiry, comma list (default 30)')
    ap.add_argument('--dollar-premium', action='store_true', help='add premium per contract in $ (close x 100)')
    ap.add_argument('--monthly', action='store_true', help='only monthly (third-Friday) expirations')
    ap.add_argument('--min-volume', type=int, default=1, help='minimum contracts traded that session (default 1)')
    ap.add_argument('--band', type=float, default=0.5, help='strikes within spot x (1 +- band) (default 0.5)')
    a = ap.parse_args()

    ticker = a.symbol.strip().upper()
    if not re.fullmatch(r'[A-Z]{1,6}(\.[A-Z]{1,3})?', ticker):
        sys.exit(f'delta_strikes: not a ticker: {a.symbol!r}')
    side = a.side or ('put' if a.delta < 0 else 'call')
    target = abs(a.delta)
    if not 0 < target < 1:
        sys.exit('delta_strikes: --delta must be between 0 and 1 in absolute value')
    targets = sorted({int(x) for x in a.dte.split(',') if x.strip()})
    kinds = {'put': ['P'], 'call': ['C'], 'strangle': ['P', 'C']}[side]

    db, spill = connect(None)
    try:
        ssql, ssym, ssrc = spot_sql(ticker)
        day = a.date
        if not day:  # newest session with option bars for the roots, then the spot on or before it
            ranges, rparams = contract_ranges(roots_for(ticker))
            bars_max = one(db, f'SELECT max(o.trade_date) FROM lake.silver.option_bars o WHERE {ranges} '
                               'AND o.trade_date >= current_date - 30', rparams)
            spot_max = one(db, f'SELECT max(trade_date) FROM ({ssql})', [ssym, str(Date.today())])
            if not bars_max or not spot_max:
                sys.exit(f'delta_strikes: no recent option bars or spot for {ticker}')
            day = str(min(bars_max, spot_max))
        row = db.execute(ssql, [ssym, day]).fetchone()
        if not row or str(row[0]) != str(day):
            sys.exit(f'delta_strikes: no {ssrc} close for {ticker} on {day} (newest before it: {row and row[0]})')
        spot = float(row[1])
        q, qnote = dividend_yield(db, ticker, day, spot)
        cdate, cdays, crates = curve(db, day)
        ch, gth = chain(db, ticker, day, spot, kinds, targets, a.min_volume, a.monthly, a.band)
        if ch.empty:
            sys.exit(f'delta_strikes: no {"/".join(kinds)} bars for {ticker} on {day} (check option_bars_clean coverage)')

        T = ch.dte.to_numpy(float) / 365.0
        r = np.interp(ch.dte.to_numpy(float), cdays, crates)
        is_call = (ch.kind == 'C').to_numpy()
        S, K, px = np.full(len(ch), spot), ch.strike.to_numpy(float), ch.close.to_numpy(float)
        iv = implied_vol(px, is_call, S, K, T, r, np.full(len(ch), q))
        dl = bs_delta(is_call, S, K, T, r, np.full(len(ch), q), np.nan_to_num(iv, nan=0.2))
        ch = ch.assign(iv=iv, delta=np.where(np.isnan(iv), np.nan, dl), r=r)
        ch['tgt_delta'] = np.where(is_call, target, -target)
        ok = ch[ch.delta.notna()].sort_values(['tgt', 'kind', 'strike']).copy()
        # A stale print can land one strike near the target by accident (XSP 671P at -0.16 between -0.07 and -0.08):
        # pick on delta_fit, the delta from the median IV of the 5 nearest traded strikes; show the raw delta too.
        ok['iv_fit'] = ok.groupby(['tgt', 'kind']).iv.transform(lambda v: v.rolling(5, center=True, min_periods=1).median())
        fit_args = [(ok.kind == 'C').to_numpy(), np.full(len(ok), spot), ok.strike.to_numpy(float),
                    ok.dte.to_numpy(float) / 365.0, ok.r.to_numpy(float), np.full(len(ok), q), ok.iv_fit.to_numpy(float)]
        ok['delta_fit'] = bs_delta(*fit_args) if len(ok) else []
        ok['err'] = (ok.delta_fit - ok.tgt_delta).abs()
        picks = ok.loc[ok.groupby(['tgt', 'kind']).err.idxmin()].sort_values(['tgt', 'kind'], ascending=[True, False])

        oi = {}
        if len(picks):
            oi = dict(db.execute("""SELECT contract, arg_max(open_interest, open_interest_date) FROM lake.open_interest_history
                                    WHERE contract IN (SELECT unnest(?::VARCHAR[])) AND open_interest_date <= ? GROUP BY 1""",
                                 [list(picks.contract), day]).fetchall())

        print(f'{ticker} {day}  spot {spot:,.2f} ({ssrc})  r {cdate} curve  {qnote}')
        cols = ['tgt', 'expiration', 'dte', 'contract', 'strike', 'otm%', 'close', 'iv', 'delta', 'delta_fit', 'neighbors',
                'vol', 'trades',
                'oi'] + (['$/contract'] if a.dollar_premium else [])
        out = []
        for _, p in picks.iterrows():
            same = ok[(ok.tgt == p.tgt) & (ok.kind == p.kind)].sort_values('strike')
            idx = list(same.strike).index(p.strike)
            nb = ' / '.join(f'{s.strike:g} {s.delta_fit:+.2f}' for _, s in same.iloc[[i for i in (idx - 1, idx + 1)
                                                                                 if 0 <= i < len(same)]].iterrows())
            out.append([p.tgt, str(p.expiration)[:10], p.dte, p.contract, f'{p.strike:g}', f'{(p.strike / spot - 1) * 100:+.1f}',
                        f'{p.close:.2f}', f'{p.iv:.3f}', f'{p.delta:+.3f}' + ('!' if abs(p.delta - p.delta_fit) > 0.05 else ''),
                        f'{p.delta_fit:+.3f}', nb, int(p.volume),
                        int(p.trade_count) if p.trade_count == p.trade_count else '', oi.get(p.contract, '')]
                       + ([f'{p.close * 100:,.0f}'] if a.dollar_premium else []))
        w = [max(len(str(c)), *(len(str(r[i])) for r in out)) if out else len(c) for i, c in enumerate(cols)]
        print('  '.join(str(c).ljust(w[i]) for i, c in enumerate(cols)))
        for r_ in out:
            print('  '.join(str(v).ljust(w[i]) for i, v in enumerate(r_)))
        if side == 'strangle':
            for tgt, g in picks.groupby('tgt'):
                if len(g) == 2:
                    print(f'strangle {tgt} DTE: {g.close.sum():.2f} credit per share'
                          + (f', ${g.close.sum() * 100:,.0f} per pair' if a.dollar_premium else '')
                          + f'; breakevens {g[g.kind == "P"].strike.iloc[0] - g.close.sum():,.2f}'
                            f' / {g[g.kind == "C"].strike.iloc[0] + g.close.sum():,.2f}')
        missing = sorted(set(targets) - set(picks.tgt))
        notes = ['closes are last trades (time of day unknown), not quotes, and not synchronous with the spot close',
                 'IV/delta are European Black-Scholes on calendar days; American early exercise ignored',
                 f'{len(ch) - len(ok)} of {len(ch)} bars had no IV (price outside model range, e.g. below intrinsic)']
        if cdate is None or (Date.fromisoformat(str(day)) - cdate).days > 7:
            notes.append(f'rates_daily curve is from {cdate}, over a week before {day} (treasury_yields stale?)')
        if gth:
            n_reg = int((ch.close_src == 'regular session').sum())
            notes.append(f'index roots: {n_reg} of {len(ch)} closes from the regular session (option_intraday_daily); '
                         'the rest are daily bars, which can end on an overnight (GTH) trade')
        if ticker == 'VIX':
            notes.append('VIX options price off VIX futures, not spot: these deltas are not meaningful')
        if missing:
            notes.append(f'no expiration for DTE {missing}')
        if (abs(picks.delta - picks.delta_fit) > 0.05).any():
            notes.append('delta marked !: its close disagrees with the neighboring strikes (stale or odd print)')
        if (picks.trade_count < 5).any():
            notes.append('some picks traded fewer than 5 times that session: treat the close as stale')
        print('notes: ' + '\n       '.join(notes))
        return 0
    finally:
        import shutil
        shutil.rmtree(spill, ignore_errors=True)


if __name__ == '__main__':
    sys.exit(main())
