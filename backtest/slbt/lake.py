"""Typed read-only loaders over lakeread.connect(). Dates come back as pandas Timestamps."""
import pandas as pd

import lakeread
from export import contract_ranges, sql_strs

connect = lakeread.connect


def _date(x):
    return pd.Timestamp(x).date()


def last_session(con, symbol='SPY'):
    """Last priced session (the latest SPY bar)."""
    return pd.Timestamp(con.execute('SELECT max(trade_date) FROM lake.prices_adjusted WHERE symbol=?',
                                    [symbol]).fetchone()[0])


def prices(con, symbols, start, end):
    """symbol, trade_date, raw close, split_factor (cumulative: raw x split_factor is split-continuous)."""
    df = con.execute("""SELECT symbol, trade_date, close, split_factor FROM lake.prices_adjusted
        WHERE symbol IN (SELECT unnest(?)) AND trade_date BETWEEN ? AND ? AND traded""",
                     [list(symbols), _date(start), _date(end)]).df()
    df['trade_date'] = pd.to_datetime(df.trade_date)
    return df


def rates_1m(con, source='treasury'):
    """rate_date, r (fraction). 'treasury': treasury_yields par 1M; 'rates_daily': rates_daily.r_1m per session."""
    if source == 'rates_daily':
        sql = 'SELECT trade_date AS rate_date, r_1m AS r FROM lake.rates_daily WHERE r_1m IS NOT NULL ORDER BY 1'
    else:
        sql = """SELECT DISTINCT rate_date, yield_percent/100 AS r FROM lake.treasury_yields
            WHERE curve_type='par_nominal' AND tenor='1M' ORDER BY rate_date"""
    df = con.execute(sql).df()
    df['rate_date'] = pd.to_datetime(df.rate_date)
    return df


def dividends(con, symbols, start, lookback_days=400):
    """symbol, ex_date, amount (as paid), from start - lookback_days (for trailing yields)."""
    df = con.execute(f"""SELECT symbol, ex_date, amount FROM lake.dividends_clean
        WHERE symbol IN (SELECT unnest(?)) AND ex_date >= ?::DATE - INTERVAL {int(lookback_days)} DAY""",
                     [list(symbols), _date(start)]).df()
    df['ex_date'] = pd.to_datetime(df.ex_date)
    return df


def option_chain(con, symbol, start, end, kind='P', dte=(36, 54), moneyness=(0.6, 1.0), min_volume=5,
                 min_premium=0.0):
    """Daily candidate bars joined to the raw spot: symbol, d, contract, expiration, strike, prem, volume, dte, S.
    moneyness bounds strike / spot."""
    lo, hi = moneyness
    prem = f' AND o.close >= {float(min_premium)}' if min_premium else ''
    df = con.execute(f"""SELECT o.ticker AS symbol, o.session_date AS d, o.contract, o.expiration, o.strike,
            o.close AS prem, o.volume, o.dte_days AS dte, p.close AS S
        FROM lake.option_bars_clean o JOIN lake.prices_adjusted p ON p.symbol=o.ticker AND p.trade_date=o.session_date
        WHERE o.contract >= '{symbol}0' AND o.contract < '{symbol}:' AND o.ticker=? AND o.kind=? AND NOT o.is_adjusted
          AND o.dte_days BETWEEN {int(dte[0])} AND {int(dte[1])} AND o.strike BETWEEN {lo}*p.close AND {hi}*p.close
          AND o.volume >= {int(min_volume)} AND o.close > 0{prem} AND o.session_date BETWEEN ? AND ?
          AND o.bar_date BETWEEN CAST(? AS DATE) - INTERVAL 14 DAY AND ?""",
                     [symbol, kind, _date(start), _date(end), _date(start), _date(end)]).df()
    df['d'] = pd.to_datetime(df.d)
    df['expiration'] = pd.to_datetime(df.expiration)
    return df


def contract_bars(con, contracts, start, batch=400):
    """{contract: {session Timestamp: close}} from start on; batched, root-prefix filtered (file skipping)."""
    contracts = sorted(set(contracts))
    out = {c: {} for c in contracts}
    for i in range(0, len(contracts), batch):
        chunk = contracts[i:i + batch]
        df = con.execute(f"""SELECT o.contract, o.session_date, o.close FROM lake.option_bars_clean o
            WHERE {contract_ranges(chunk)} AND o.contract IN ({sql_strs(chunk)}) AND o.session_date >= ?
              AND o.bar_date >= CAST(? AS DATE) - INTERVAL 14 DAY
            ORDER BY o.contract, o.session_date, o.bar_date""", [_date(start), _date(start)]).df()
        for c, d, px in zip(df.contract, pd.to_datetime(df.session_date), df.close):
            out[c][d] = px
    return out
