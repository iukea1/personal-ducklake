"""Lake reads for the intraday visuals (trade path, MAE / MFE, time-of-day coverage): READ_ONLY, nothing cached on disk.

Two gold tables are read first. Where they have no rows for the range (sessions the gold build has not reached yet,
or a missing table / changed schema), the same thing is aggregated on the fly from the minute tables for just the
run's contracts / symbols, in ONE grouped query each. All of that fallback SQL is in FALLBACK below:

  lake.option_intraday_daily   key (contract, session_date); underlying, expiration, kind, strike, open, high, low,
                               close, vwap, volume, trade_count, minutes_traded, first_trade_et, last_trade_et,
                               high_et, low_et (TIME, ET minute start, first occurrence), px_1000 ... px_1545 (+ _et),
                               volume_30m BIGINT[13], pre_* / post_*, ... Regular session only (open -> close + 15 min;
                               pre / post minutes are excluded from OHLC and times), raw prices, no row for a
                               contract-day without a regular-session trade.
                               -> option_daily() reads contract, session_date, high, low, close, high_et, low_et,
                               minutes_traded (filtered on underlying); a table without those columns counts as missing
  lake.stock_bars_1h           key (symbol, bar_start); session_date, bar_start, bar_end, open, high, low, close,
                               volume, vwap, trade_count, minutes_traded; session-aligned (09:30, 10:30 ... 14:30, half
                               bar 15:30-16:00; early close ends 12:30-13:00), regular hours, raw prices
                               -> stock_bars() reads session_date, bar_start, open, high, low, close: when it has rows
                               for the range the underlying is drawn hourly; otherwise lake.stock_bars_1m (regular
                               session) is aggregated to 5- or 15-minute bars

The minute tables (lake.option_bars_1m, lake.stock_bars_1m) are always filtered on the OCC root / symbol, the
contract and session_date (their sort and partition keys). ET minutes are minutes after midnight in America/New_York
(570 = 09:30, 960 = 16:00) of the bar START (ts is the UTC bar start).
"""
from __future__ import annotations

import time

import pandas as pd

from . import data

TZ = 'America/New_York'
OPT_1M = 'lake.option_bars_1m'
STK_1M = 'lake.stock_bars_1m'
OPT_DAILY = 'lake.option_bars_clean'          # the engine's own daily bars (sessions the minute backfill hasn't reached)
GOLD_OPT_DAILY = 'lake.option_intraday_daily'
GOLD_STK_1H = 'lake.stock_bars_1h'
OPEN_M, CLOSE_M = 9 * 60 + 30, 16 * 60
REG_LAST_M = 16 * 60 + 14       # last regular-session minute start (ETF / index options trade to 16:15)
TTL = 900
_memo: dict = {}


def _memo_get(key, fn, ttl=TTL):
    hit = _memo.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _memo[key] = (time.time(), val)
    return val


def lit(xs) -> str:
    return ', '.join("'" + str(x).replace("'", "''") + "'" for x in xs)


def day(x) -> str:
    return pd.Timestamp(x).strftime('%Y-%m-%d')


def root(contract: str) -> str:
    """OCC root of a contract symbol ('SPY261016P00762000' -> 'SPY')."""
    return contract[:-15]


def _m(col='ts') -> str:
    return f"(hour({col} AT TIME ZONE '{TZ}') * 60 + minute({col} AT TIME ZONE '{TZ}'))"


# ------------------------------------------------------------------------------------------------ gold detection

def columns(table: str) -> dict[str, str]:
    """{column: type} of a lake table or view ({} when it doesn't exist); memoized for TTL."""
    name = table.split('.', 1)[1]

    def load():
        try:
            df = data.q(f"""SELECT column_name, data_type FROM information_schema.columns
                            WHERE table_catalog = 'lake' AND table_name = '{name}'""")
        except Exception:  # noqa: BLE001 - a catalog hiccup means "not usable", never a failed request
            return {}
        return dict(zip(df.column_name.str.lower(), df.data_type.str.upper()))
    return _memo_get(('cols', table), load)


def _ts_col(cols: dict) -> str | None:
    """stock_bars_1h's bar start column (`bar_start`; a TIMESTAMP [WITH TIME ZONE] or a TIME)."""
    for c in ('bar_start', 'ts', 'bar_ts', 'hour_start'):
        if c in cols and ('TIMESTAMP' in cols[c] or cols[c].startswith('TIME')):
            return c
    return None


def _m_any(col: str, typ: str) -> str:
    """ET minute of a bar start column: a TIMESTAMP WITH TIME ZONE is converted to ET; a naive TIMESTAMP or a TIME is
    taken as ET wall time."""
    return _m(col) if 'WITH TIME ZONE' in typ else f'(hour({col}) * 60 + minute({col}))'


def gold_status() -> dict:
    """Whether each gold table exists with the columns read here (the UI shows it next to the coverage)."""
    od = columns(GOLD_OPT_DAILY)
    sh = columns(GOLD_STK_1H)
    return {'option_intraday_daily': {'contract', 'session_date', 'high', 'low', 'close'} <= set(od),
            'stock_bars_1h': {'symbol', 'session_date', 'open', 'high', 'low', 'close'} <= set(sh)
                             and _ts_col(sh) is not None}


# ------------------------------------------------------------------------------------------------ fallback SQL
# The ONLY place that rebuilds a gold table from the minute tables. Drop an entry (and its caller's except branch)
# once that gold table is live in prod. Placeholders: {roots} {contracts} / {symbol} {lo} {hi} {k}.

FALLBACK = {
    # lake.option_intraday_daily for the given contracts: the regular session's (09:30 to the close + 15 min, as the
    # gold table; pre / post-market prints excluded) high / low / last close and when they happened (first occurrence).
    # Early-close days keep minutes up to 16:14 here (the gold table stops at 13:15): rare and thin.
    'option_intraday_daily': f"""
        SELECT contract, session_date, min(low) AS low, max(high) AS high, arg_max(close, ts) AS close,
               strftime(arg_max(ts, (high, -epoch(ts))) AT TIME ZONE '{TZ}', '%H:%M') AS high_et,
               strftime(arg_min(ts, (low, epoch(ts))) AT TIME ZONE '{TZ}', '%H:%M') AS low_et,
               count(*) AS minutes_traded
          FROM {OPT_1M}
         WHERE underlying IN ({{roots}}) AND contract IN ({{contracts}})
           AND session_date BETWEEN DATE '{{lo}}' AND DATE '{{hi}}'
           AND {_m()} BETWEEN {OPEN_M} AND {REG_LAST_M}
         GROUP BY contract, session_date""",
    # lake.stock_bars_1h stand-in: the regular session aggregated to k-minute bars aligned on 09:30
    'stock_bars_1h': f"""
        SELECT session_date, {OPEN_M} + {{k}} * floor(({_m()} - {OPEN_M}) / {{k}})::INTEGER AS m,
               arg_min(open, ts) AS open, max(high) AS high, min(low) AS low, arg_max(close, ts) AS close,
               sum(volume) AS volume
          FROM {STK_1M}
         WHERE symbol = '{{symbol}}' AND market_session = 'regular'
           AND session_date BETWEEN DATE '{{lo}}' AND DATE '{{hi}}'
         GROUP BY ALL""",
}


# ------------------------------------------------------------------------------------------------ option reads

def option_daily(contracts, lo, hi) -> tuple[pd.DataFrame, str]:
    """Per (contract, session_date) in [lo, hi]: high, low, close, high_et, low_et ('HH:MM' or None),
    minutes_traded, from lake.option_intraday_daily, else aggregated from the minute bars (FALLBACK). Only sessions
    with minute bars are returned. -> (frame, source table)."""
    contracts = sorted({c for c in contracts if isinstance(c, str) and len(c) > 15})
    cols = ['contract', 'session_date', 'high', 'low', 'close', 'high_et', 'low_et', 'minutes_traded']
    if not contracts:
        return pd.DataFrame(columns=cols), GOLD_OPT_DAILY
    roots = sorted({root(c) for c in contracts})
    if gold_status()['option_intraday_daily']:
        gc = columns(GOLD_OPT_DAILY)
        opt = {k: (f'CAST({k} AS VARCHAR)' if k in gc else 'NULL') for k in ('high_et', 'low_et')}
        mt = 'minutes_traded' if 'minutes_traded' in gc else 'NULL'
        und = f"underlying IN ({lit(roots)}) AND " if 'underlying' in gc else ''
        try:
            df = data.q(f"""
                SELECT contract, session_date, high, low, close, {opt['high_et']} AS high_et,
                       {opt['low_et']} AS low_et, {mt} AS minutes_traded
                  FROM {GOLD_OPT_DAILY}
                 WHERE {und}contract IN ({lit(contracts)})
                   AND session_date BETWEEN DATE '{day(lo)}' AND DATE '{day(hi)}'""")
            if len(df):
                return _norm_daily(df), GOLD_OPT_DAILY
        except Exception:  # noqa: BLE001 - schema drift in a table being built: use the fallback
            pass
    df = data.q(FALLBACK['option_intraday_daily'].format(roots=lit(roots), contracts=lit(contracts), lo=day(lo),
                                                         hi=day(hi)))
    return _norm_daily(df), f'{OPT_1M} (aggregated: {GOLD_OPT_DAILY} not available)'


def _norm_daily(df: pd.DataFrame) -> pd.DataFrame:
    df['session_date'] = pd.to_datetime(df.session_date)
    for k in ('high_et', 'low_et'):
        df[k] = [None if v is None or v != v else str(v)[:5] for v in df[k]]
    return df


def option_minutes(contracts, lo, hi, cols=('open', 'high', 'low', 'close', 'vwap', 'volume')) -> pd.DataFrame:
    """Every 1-minute bar of the contracts over sessions [lo, hi]: contract, session_date, m (ET minute of the bar
    start), ts_utc ('YYYY-MM-DDTHH:MMZ', the journal's key) and cols, ordered by contract, ts."""
    contracts = sorted({c for c in contracts if isinstance(c, str) and len(c) > 15})
    if not contracts:
        return pd.DataFrame(columns=['contract', 'session_date', 'm', 'ts_utc', *cols])
    roots = sorted({root(c) for c in contracts})
    df = data.q(f"""
        SELECT contract, session_date, {_m()} AS m, strftime(ts AT TIME ZONE 'UTC', '%Y-%m-%dT%H:%MZ') AS ts_utc,
               {', '.join(cols)}
          FROM {OPT_1M}
         WHERE underlying IN ({lit(roots)}) AND contract IN ({lit(contracts)})
           AND session_date BETWEEN DATE '{day(lo)}' AND DATE '{day(hi)}'
         ORDER BY contract, ts""")
    df['session_date'] = pd.to_datetime(df.session_date)
    return df


def window_extremes(windows: pd.DataFrame) -> pd.DataFrame:
    """Per window (key, contract, session_date, lo_m, hi_m; minutes inclusive): the minute bars' min low / max high
    inside it and the ET time of each, in one grouped query. Windows without a bar are absent."""
    if windows is None or windows.empty:
        return pd.DataFrame(columns=['key', 'high', 'low', 'high_et', 'low_et', 'n'])
    w = windows[['key', 'contract', 'session_date', 'lo_m', 'hi_m']].copy()
    w['session_date'] = pd.to_datetime(w.session_date).dt.date
    roots = sorted({root(c) for c in w.contract})
    lo, hi = min(w.session_date), max(w.session_date)
    df = data.q(f"""
        SELECT w.key, max(b.high) AS high, min(b.low) AS low,
               strftime(arg_max(b.ts, (b.high, -epoch(b.ts))) AT TIME ZONE '{TZ}', '%H:%M') AS high_et,
               strftime(arg_min(b.ts, (b.low, epoch(b.ts))) AT TIME ZONE '{TZ}', '%H:%M') AS low_et, count(*) AS n
          FROM {OPT_1M} b JOIN w ON b.contract = w.contract AND b.session_date = w.session_date
         WHERE b.underlying IN ({lit(roots)}) AND b.contract IN ({lit(sorted(set(w.contract)))})
           AND b.session_date BETWEEN DATE '{day(lo)}' AND DATE '{day(hi)}'
           AND {_m('b.ts')} BETWEEN w.lo_m AND w.hi_m
           AND {_m('b.ts')} BETWEEN {OPEN_M} AND {REG_LAST_M}     -- the regular session, as option_intraday_daily
         GROUP BY w.key""", w=w)
    return df


def option_daily_bars(contracts, lo, hi) -> pd.DataFrame:
    """The engine's daily bars (lake.option_bars_clean) for the contracts: contract, session_date, open, high, low,
    close. Used for sessions the minute backfill hasn't reached and as each leg's close mark (intraday.py carries a
    leg from its previous close mark until it trades)."""
    contracts = sorted({c for c in contracts if isinstance(c, str) and len(c) > 15})
    if not contracts:
        return pd.DataFrame(columns=['contract', 'session_date', 'open', 'high', 'low', 'close'])
    blo = (pd.Timestamp(lo) - pd.Timedelta(days=data.BAR_DATE_SLACK)).strftime('%Y-%m-%d')
    df = data.q(f"""
        SELECT contract, session_date, open, high, low, close FROM {OPT_DAILY}
         WHERE contract IN ({lit(contracts)}) AND bar_date BETWEEN DATE '{blo}' AND DATE '{day(hi)}'
           AND session_date BETWEEN DATE '{day(lo)}' AND DATE '{day(hi)}'""")
    df['session_date'] = pd.to_datetime(df.session_date)
    return df


# ------------------------------------------------------------------------------------------------ underlying

def stock_bars(symbol: str, lo, hi, k: int) -> tuple[pd.DataFrame, str, int]:
    """The underlying's regular-session bars over sessions [lo, hi]: session_date, m (ET bar start), open, high, low,
    close. lake.stock_bars_1h when it has rows for the range, else lake.stock_bars_1m aggregated to k-minute bars
    (FALLBACK). -> (frame, source, bar minutes). Empty for a symbol without stock bars (index options)."""
    if gold_status()['stock_bars_1h']:
        gc = columns(GOLD_STK_1H)
        tc = _ts_col(gc)            # bar_start
        try:
            df = data.q(f"""
                SELECT session_date, {_m_any(tc, gc[tc])} AS m, open, high, low, close
                  FROM {GOLD_STK_1H}
                 WHERE symbol = '{symbol.replace("'", "''")}'
                   AND session_date BETWEEN DATE '{day(lo)}' AND DATE '{day(hi)}'
                 ORDER BY session_date, {tc}""")
            if len(df):
                df['session_date'] = pd.to_datetime(df.session_date)
                return df, GOLD_STK_1H, 60
        except Exception:  # noqa: BLE001 - schema drift in a table being built: use the fallback
            pass
    df = data.q(FALLBACK['stock_bars_1h'].format(symbol=symbol.replace("'", "''"), lo=day(lo), hi=day(hi), k=int(k))
                + ' ORDER BY session_date, m')
    df['session_date'] = pd.to_datetime(df.session_date)
    return df, f'{STK_1M} ({k}-minute bars: {GOLD_STK_1H} not available)', int(k)


# ------------------------------------------------------------------------------------------------ coverage

def minute_sessions(roots, lo, hi) -> dict[str, set]:
    """{root: set of session Timestamps that have option minute bars} over [lo, hi] (memoized for TTL: the backfill
    adds whole months, newest first)."""
    roots = sorted(set(roots))

    def load():
        if not roots:
            return {}
        df = data.q(f"""SELECT DISTINCT underlying, session_date FROM {OPT_1M}
                         WHERE underlying IN ({lit(roots)})
                           AND session_date BETWEEN DATE '{day(lo)}' AND DATE '{day(hi)}'""")
        out = {r: set() for r in roots}
        for r, d in zip(df.underlying, pd.to_datetime(df.session_date)):
            out[r].add(d)
        return out
    return _memo_get(('msess', tuple(roots), day(lo), day(hi)), load)


def months_coverage(roots, lo, hi) -> dict:
    """Per month of [lo, hi]: trading sessions and sessions with minute bars for EVERY root; the latest contiguous
    block of fully loaded months (>= 95% of sessions) as the suggested minute range, clipped to [lo, hi]."""
    lo, hi = pd.Timestamp(lo), pd.Timestamp(hi)
    ses = data.sessions()
    days = ses.trade_date[(ses.trade_date >= lo) & (ses.trade_date <= min(hi, pd.Timestamp.today().normalize()))]
    have = minute_sessions(roots, lo, hi)
    both = set(days)
    for r in have.values():
        both &= r
    months = []
    for mo, g in days.groupby(days.dt.to_period('M')):
        n, k = len(g), sum(1 for d in g if d in both)
        months.append({'month': str(mo), 'sessions': n, 'minute_sessions': k, 'pct': k / n if n else 0.0,
                       'first': g.min(), 'last': g.max()})
    block = []
    for m in reversed(months):          # newest first: the backfill loads newest months first
        if m['pct'] >= 0.95:
            block.append(m)
        elif block:
            break
    total = len(days)
    covered = sum(m['minute_sessions'] for m in months)
    sug = None
    if block:
        sug = {'start': min(m['first'] for m in block), 'end': max(m['last'] for m in block),
               'months': len(block)}
    return {'roots': sorted(set(roots)), 'months': [{k: v for k, v in m.items() if k not in ('first', 'last')}
                                                     for m in months],
            'sessions': total, 'minute_sessions': covered, 'pct': covered / total if total else None,
            'first_minute_session': min(both) if both else None, 'last_minute_session': max(both) if both else None,
            'suggested': sug, 'gold': gold_status()}
