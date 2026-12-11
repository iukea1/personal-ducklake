"""Lake -> signal files + Nautilus ParquetDataCatalog.

Reads the lake views (sessions, valuation_daily, listing_risk_daily, prices_adjusted,
option_bars_clean) through a READ_ONLY attach and writes:

  signals/value_equity.parquet  trade_date DATE, symbol VARCHAR, weight DOUBLE
  signals/short_put.parquet     trade_date, contract, underlying, expiration, strike, quantity INT, exit_date
  catalog/                      Equity + OptionContract instruments and 1-DAY-LAST-EXTERNAL bars

Ids follow the shared contract: equities are <SYMBOL>.SIM with '.' replaced by '-' (BRK-B.SIM,
total-return-adjusted bars, value symbols), options are <OCC>.SIM whose `underlying` is
'<SYMBOL>-RAW'; each option underlying has an Equity <SYMBOL>-RAW.SIM with raw (unadjusted) bars, which
Nautilus uses to settle expiries against raw strikes. Symbols in both signal files use the dashed form
without -RAW. Bars are stamped at sessions.close_at (UTC ns). Each run deletes and rewrites signals/
and catalog/.

    uv run python export.py [--equity-start 2017-01-01 --equity-end 2026-10-31]
                            [--options-start 2024-03-01 --options-end 2026-10-31]
"""
import argparse
import shutil
import time
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

import lakeread
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AssetClass, OptionKind
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import Equity, OptionContract
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.persistence.catalog import ParquetDataCatalog
from nautilus_trader.persistence.wranglers import BarDataWrangler

HERE = Path(__file__).resolve().parent
SIGNALS = HERE / 'signals'
CATALOG = HERE / 'catalog'
VENUE = 'SIM'
# Option underlyings get their own RAW (unadjusted) equity series, <TICKER>-RAW.SIM: Nautilus settles an
# expiring option against the last close of <OptionContract.underlying>.SIM, and strikes are raw prices.
RAW_SUFFIX = '-RAW'

UNIVERSE_SIZE, VALUE_PICKS = 500, 50            # value equity: top-500 market cap, 50 lowest P/E
PUT_UNDERLYINGS, PUT_MONEYNESS, PUT_MIN_VOLUME = 20, 0.95, 10
EQUITY_FEE, OPTION_FEE = Decimal('0.0005'), Decimal('0.03')
# The market-cap screen's exclusions (ETFs/funds, 20-F filers, BRK.A/BRK.B/V, cap / ADV sanity, one symbol per
# issuer) live in optlab/universe.py, shared with Optlab's point-in-time universe (PortfolioConfig.universe).
from optlab.universe import (ADV_DAYS, EXCLUDE_SYMBOLS, FPI_FORMS, FPI_LOOKBACK_DAYS, FUND_TYPES,  # noqa: E402,F401
                             MAX_CAP_TO_ADV, valuations)
BAR_COLS = ['open', 'high', 'low', 'close', 'volume']  # BarDataWrangler reads data.values in this order


def nsym(symbol):
    """Lake symbol -> Nautilus symbol (BRK.B -> BRK-B)."""
    return symbol.replace('.', '-')


def bar_type(instrument_id):
    return BarType.from_str(f'{instrument_id}-1-DAY-LAST-EXTERNAL')


def sql_dates(dates):
    return ', '.join(f"DATE '{pd.Timestamp(d).date()}'" for d in dates) or 'NULL'


def sql_strs(values):
    return ', '.join("'" + str(v).replace("'", "''") + "'" for v in values) or 'NULL'


def contract_ranges(contracts, col='o.contract'):
    """OR'd per-root ranges ('KO0' <= contract < 'KO:') for a set of OCC symbols. option_bars is stored sorted by
    contract and OCC symbols start with the root (the symbol minus its last 15 characters), so DuckLake skips every
    file outside them on its min/max stats."""
    roots = sorted({str(c)[:-15] for c in contracts if len(str(c)) > 15})
    return '(' + (' OR '.join(f"({col} >= '{r}0' AND {col} < '{r}:')" for r in roots) or 'FALSE') + ')'


def bar_dates(lo, hi, col='o.bar_date'):
    """Raw bar-date range for sessions lo..hi. session_date comes from an ASOF join (the first session on or after
    the bar's own date), so a filter on it is applied after the scan; this one pushes into it. 14 days of slack
    covers any market closure before a session."""
    lo = (pd.Timestamp(lo) - pd.Timedelta(days=14)).date()
    return f"{col} BETWEEN DATE '{lo}' AND DATE '{pd.Timestamp(hi).date()}'"


def timed(label, fn):
    t = time.time()
    out = fn()
    print(f'  {label}: {time.time() - t:.1f}s', flush=True)
    return out


# ---------------------------------------------------------------- signals

def value_equity_signals(con, start, end):
    """Month-end screen; trade_date = the session after the month-end (no look-ahead)."""
    me = con.execute("""
        SELECT trade_date AS signal_date, next_session AS trade_date FROM lake.sessions
        WHERE is_month_end AND next_session BETWEEN ? AND ? ORDER BY 1""", [start, end]).df()
    if me.empty:
        return pd.DataFrame({'trade_date': pd.Series(dtype='datetime64[ns]'),
                             'symbol': pd.Series(dtype=str), 'weight': pd.Series(dtype=float)})
    con.register('month_ends', me)
    d = sql_dates(me.signal_date)
    return con.execute(f"""
        WITH val AS (   -- exclusions (deficiency, penny) apply before the top-500 cut; "no pe" after it
            SELECT v.trade_date AS signal_date, v.symbol, v.market_cap, v.pe
            FROM ({valuations(d)}) v
            LEFT JOIN (SELECT symbol, trade_date, deficiency, is_penny FROM lake.listing_risk_daily
                       WHERE trade_date IN ({d})) r USING (symbol, trade_date)
            WHERE NOT coalesce(r.deficiency, false) AND NOT coalesce(r.is_penny, false)
        ),
        universe AS (
            SELECT * FROM val
            QUALIFY row_number() OVER (PARTITION BY signal_date ORDER BY market_cap DESC, symbol) <= {UNIVERSE_SIZE}
        ),
        picks AS (
            SELECT * FROM universe WHERE pe IS NOT NULL
            QUALIFY row_number() OVER (PARTITION BY signal_date ORDER BY pe, symbol) <= {VALUE_PICKS}
        )
        SELECT m.trade_date::DATE AS trade_date, replace(p.symbol, '.', '-') AS symbol,
               1.0 / count(*) OVER (PARTITION BY m.trade_date) AS weight
        FROM picks p JOIN month_ends m USING (signal_date)
        ORDER BY trade_date, symbol""").df()


def short_put_signals(con, start, end, capital):
    """Each session after a monthly expiry: one put per top-20 underlying, expiring next monthly expiry."""
    entries = con.execute("""
        WITH x AS (SELECT trade_date FROM lake.sessions WHERE is_monthly_expiry)
        SELECT s.next_session AS trade_date,
               (SELECT min(trade_date) FROM x WHERE x.trade_date > s.next_session) AS expiration
        FROM lake.sessions s
        WHERE s.is_monthly_expiry AND s.next_session BETWEEN ? AND ? ORDER BY 1""", [start, end]).df()
    entries = entries.merge(con.execute(f"""
        SELECT trade_date AS expiration, prev_session AS exit_date FROM lake.sessions
        WHERE trade_date IN ({sql_dates(entries.expiration)})""").df(), on='expiration', how='left')
    con.register('entries', entries)
    return con.execute(f"""
        WITH puts AS (
            SELECT o.session_date AS trade_date, o.contract, o.ticker, o.expiration, o.strike
            FROM lake.option_bars_clean o JOIN entries e
              ON o.session_date = e.trade_date AND o.expiration = e.expiration
            WHERE {bar_dates(entries.trade_date.min(), entries.trade_date.max())}
              AND o.session_date IN ({sql_dates(entries.trade_date)})
              AND o.expiration IN ({sql_dates(entries.expiration)})
              AND o.kind = 'P' AND NOT o.is_adjusted AND NOT o.is_index AND o.volume >= {PUT_MIN_VOLUME}
        ),
        und AS (   -- underlyings with a liquid put that day, one per issuer, top 20 by market cap
            SELECT * FROM ({valuations(sql_dates(entries.trade_date))}) v
            WHERE (v.symbol, v.trade_date) IN (SELECT (ticker, trade_date) FROM puts)
            QUALIFY row_number() OVER (PARTITION BY trade_date ORDER BY market_cap DESC, symbol) <= {PUT_UNDERLYINGS}
        ),
        pick AS (
            SELECT p.*, u.close
            FROM puts p JOIN und u ON p.ticker = u.symbol AND p.trade_date = u.trade_date
            QUALIFY row_number() OVER (PARTITION BY p.trade_date, p.ticker
                                       ORDER BY abs(p.strike - {PUT_MONEYNESS} * u.close), p.strike) = 1
        )
        SELECT p.trade_date::DATE AS trade_date, p.contract, replace(p.ticker, '.', '-') AS underlying,
               p.expiration::DATE AS expiration, p.strike,
               floor(({capital} / {PUT_UNDERLYINGS}) / (p.strike * 100))::INT AS quantity,
               e.exit_date::DATE AS exit_date
        FROM pick p JOIN entries e ON p.trade_date = e.trade_date
        ORDER BY trade_date, underlying""").df()


# ---------------------------------------------------------------- bars

def equity_bars(con, windows, raw=False):
    """Daily bars for (symbol, start, end) windows; `symbol` is the lake symbol.

    Adjusted (default): raw OHLC x split_factor x dividend_factor (= close_tr / close), volume_adj.
    raw=True: the unadjusted OHLC and volume that actually traded (for option underlyings)."""
    adj = '' if raw else ' * p.split_factor * p.dividend_factor'
    vol = 'p.volume' if raw else 'p.volume_adj'
    close = 'p.close' if raw else 'p.close_tr'   # close_tr = close * split_factor * dividend_factor
    con.register('eq_windows', windows)
    syms = sql_strs(windows.symbol.unique())
    lo, hi = windows.start.min(), windows.end.max()
    return con.execute(f"""
        WITH b AS (
            SELECT p.symbol, p.trade_date,
                   p.open{adj} AS o, p.high{adj} AS h, p.low{adj} AS l, {close} AS c, {vol} AS volume
            FROM lake.prices_adjusted p
            WHERE p.symbol IN ({syms}) AND p.trade_date BETWEEN DATE '{lo.date()}' AND DATE '{hi.date()}'
              AND p.traded AND p.close > 0 AND p.close_tr IS NOT NULL
              AND EXISTS (SELECT 1 FROM eq_windows w WHERE w.symbol = p.symbol
                          AND p.trade_date BETWEEN w.start AND w.end)
        )
        SELECT b.symbol, epoch_ns(s.close_at) AS ts,
               coalesce(b.o, b.c) AS open, greatest(b.o, b.h, b.l, b.c) AS high,
               least(b.o, b.h, b.l, b.c) AS low, b.c AS close, coalesce(b.volume, 0) AS volume
        FROM b JOIN lake.sessions s ON s.trade_date = b.trade_date
        ORDER BY b.symbol, ts""").df()


def option_bars(con, signals):
    """Raw option bars for each signal contract from its trade_date through expiration."""
    win = signals[['contract', 'underlying', 'trade_date', 'expiration']].copy()
    win['ticker'] = signals.underlying.str.replace('-', '.')
    con.register('opt_windows', win)
    return con.execute(f"""
        SELECT o.contract, epoch_ns(s.close_at) AS ts,
               coalesce(o.open, o.close) AS open, greatest(o.open, o.high, o.low, o.close) AS high,
               least(o.open, o.high, o.low, o.close) AS low, o.close, o.volume
        FROM lake.option_bars_clean o
        JOIN opt_windows w ON o.contract = w.contract AND o.session_date BETWEEN w.trade_date AND w.expiration
        JOIN lake.sessions s ON s.trade_date = o.session_date
        WHERE {contract_ranges(win.contract.unique())}
          AND o.ticker IN ({sql_strs(win.ticker.unique())}) AND o.contract IN ({sql_strs(win.contract.unique())})
          AND {bar_dates(win.trade_date.min(), win.expiration.max())}
          AND o.session_date BETWEEN DATE '{win.trade_date.min().date()}' AND DATE '{win.expiration.max().date()}'
          AND o.close > 0
        ORDER BY o.contract, ts""").df()


# ---------------------------------------------------------------- instruments

def make_equity(lake_symbol, suffix=''):
    """<SYMBOL>.SIM (adjusted bars) or, with suffix RAW_SUFFIX, <SYMBOL>-RAW.SIM (raw bars)."""
    iid = InstrumentId.from_str(f'{nsym(lake_symbol)}{suffix}.{VENUE}')
    return Equity(
        instrument_id=iid, raw_symbol=Symbol(lake_symbol), currency=USD,
        price_precision=4, price_increment=Price.from_str('0.0001'), lot_size=Quantity.from_int(1),
        ts_event=0, ts_init=0, maker_fee=EQUITY_FEE, taker_fee=EQUITY_FEE)


def make_option(occ, underlying, strike, activation_ns, expiration_ns):
    """OCC symbol: <root><yymmdd><C|P><strike x 1000, 8 digits>; underlying is '<TICKER>-RAW'."""
    return OptionContract(
        instrument_id=InstrumentId.from_str(f'{occ}.{VENUE}'), raw_symbol=Symbol(occ),
        asset_class=AssetClass.EQUITY, currency=USD,
        price_precision=2, price_increment=Price.from_str('0.01'), multiplier=Quantity.from_int(100),
        lot_size=Quantity.from_int(1), underlying=underlying,
        option_kind=OptionKind.PUT if occ[-9] == 'P' else OptionKind.CALL,
        strike_price=Price(float(strike), 2), activation_ns=int(activation_ns),
        expiration_ns=int(expiration_ns), ts_event=0, ts_init=0,
        maker_fee=OPTION_FEE, taker_fee=OPTION_FEE)


def wrangle(instrument, frame):
    """Bars via BarDataWrangler, ts_event = ts_init = session close (UTC ns).

    BarDataWrangler.process() hands DataFrame.values to a typed memoryview, which pandas 3
    (copy-on-write: .values is read-only) rejects. So call its per-row builder on a writable copy."""
    wrangler = BarDataWrangler(bar_type(instrument.id), instrument)
    values = np.array(frame[BAR_COLS].to_numpy(dtype='float64'), dtype='float64', copy=True, order='C')
    return [wrangler._build_bar(v, ts, ts) for v, ts in zip(values, frame.ts.astype('int64').tolist())]


def write_signal(df, path):
    """Parquet with DATE (date32) columns, as the contract says, not the timestamps pandas holds."""
    out = df.copy()
    for col in ('trade_date', 'expiration', 'exit_date'):
        if col in out:
            out[col] = pd.to_datetime(out[col]).dt.date
    table = pa.Table.from_pandas(out, preserve_index=False)
    table = table.cast(pa.schema([pa.field(f.name, pa.string() if pa.types.is_large_string(f.type) or
                                           f.type == pa.string() else f.type) for f in table.schema]))
    pq.write_table(table, path)


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--equity-start', default='2017-01-01')
    ap.add_argument('--equity-end', default='2026-10-31')
    ap.add_argument('--options-start', default='2024-03-01')
    ap.add_argument('--options-end', default='2026-10-31')
    ap.add_argument('--options-capital', type=float, default=1_000_000,
                    help='account equity used for the signal file quantity (default 1,000,000)')
    a = ap.parse_args()
    eq_start, eq_end = pd.Timestamp(a.equity_start), pd.Timestamp(a.equity_end)
    op_start, op_end = pd.Timestamp(a.options_start), pd.Timestamp(a.options_end)
    t0 = time.time()
    con = lakeread.connect()

    print('signals', flush=True)
    value = timed('value_equity', lambda: value_equity_signals(con, eq_start.date(), eq_end.date()))
    puts = timed('short_put', lambda: short_put_signals(con, op_start.date(), op_end.date(), a.options_capital))

    # Equity bar windows: value symbols (adjusted) over the equity range + 5 sessions; option underlyings
    # (raw, <TICKER>-RAW) over the options range through the last signal expiration.
    eq_tail = con.execute("""SELECT max(trade_date) FROM (SELECT trade_date FROM lake.sessions
        WHERE trade_date > ? ORDER BY trade_date LIMIT 5)""", [eq_end.date()]).fetchall()[0][0] or eq_end.date()
    cols = ['symbol', 'start', 'end']
    windows = pd.DataFrame([(s.replace('-', '.'), eq_start, pd.Timestamp(eq_tail)) for s in value.symbol.unique()],
                           columns=cols)
    op_last = max(op_end, pd.Timestamp(puts.expiration.max())) if len(puts) else op_end
    raw_windows = pd.DataFrame([(s.replace('-', '.'), op_start, op_last) for s in puts.underlying.unique()],
                               columns=cols)

    print('bars', flush=True)
    ebars = timed('equity bars', lambda: equity_bars(con, windows)) if len(windows) else pd.DataFrame()
    rbars = timed('raw underlying bars', lambda: equity_bars(con, raw_windows, raw=True)) \
        if len(raw_windows) else pd.DataFrame()
    obars = timed('option bars', lambda: option_bars(con, puts)) if len(puts) else pd.DataFrame()

    # Option instrument timing: activation = open of the first exported bar's session, expiration = close of
    # the expiration session (16:00 ET; 13:00 on early closes).
    if len(puts):
        meta = con.execute(f"""
            SELECT trade_date AS d, epoch_ns(open_at) AS open_ns, epoch_ns(close_at) AS close_ns
            FROM lake.sessions WHERE trade_date IN ({sql_dates(pd.concat([puts.trade_date, puts.expiration]))})""").df()
        meta['d'] = pd.to_datetime(meta.d)
        sess = meta.set_index('d')

    # ---- write (only after every query succeeded)
    for path in (SIGNALS, CATALOG):
        shutil.rmtree(path, ignore_errors=True)
    SIGNALS.mkdir(parents=True)
    write_signal(value, SIGNALS / 'value_equity.parquet')
    write_signal(puts, SIGNALS / 'short_put.parquet')
    catalog = ParquetDataCatalog(str(CATALOG))

    equities, n_eq_bars = [], 0
    for sym, frame in (ebars.groupby('symbol', sort=True) if len(ebars) else []):
        inst = make_equity(sym)
        equities.append(inst)
        bars = wrangle(inst, frame)
        catalog.write_data(bars)
        n_eq_bars += len(bars)
    raws, n_raw_bars = [], 0
    for sym, frame in (rbars.groupby('symbol', sort=True) if len(rbars) else []):
        inst = make_equity(sym, RAW_SUFFIX)
        raws.append(inst)
        bars = wrangle(inst, frame)
        catalog.write_data(bars)
        n_raw_bars += len(bars)
    if equities or raws:
        catalog.write_data(equities + raws)

    options, n_opt_bars, no_bars = [], 0, []
    groups = dict(tuple(obars.groupby('contract', sort=True))) if len(obars) else {}
    for row in puts.drop_duplicates('contract').itertuples(index=False):
        inst = make_option(row.contract, row.underlying + RAW_SUFFIX, row.strike,
                           sess.loc[pd.Timestamp(row.trade_date), 'open_ns'],
                           sess.loc[pd.Timestamp(row.expiration), 'close_ns'])
        frame = groups.get(row.contract)
        options.append(inst)
        if frame is None:
            no_bars.append(row.contract)
            continue
        bars = wrangle(inst, frame)
        catalog.write_data(bars)
        n_opt_bars += len(bars)
    if options:
        catalog.write_data(options)

    # ---- report
    eq_ids = {i.id.symbol.value for i in equities + raws}
    missing_eq = sorted((set(value.symbol) | {u + RAW_SUFFIX for u in puts.underlying}) - eq_ids)
    if len(value) and len(ebars):
        have = set(zip(ebars.symbol.str.replace('.', '-'),
                       pd.to_datetime(ebars.ts, utc=True).dt.tz_convert('America/New_York').dt.date))
        no_entry_bar = sum((s, pd.Timestamp(d).date()) not in have for s, d in zip(value.symbol, value.trade_date))
    else:
        no_entry_bar = len(value)
    if len(puts) and len(obars):
        obars_d = set(zip(obars.contract, pd.to_datetime(obars.ts, utc=True).dt.tz_convert('America/New_York').dt.date))
        no_exit_bar = sorted(c for c, d in zip(puts.contract, puts.exit_date) if (c, pd.Timestamp(d).date()) not in obars_d)
    else:
        no_exit_bar = list(puts.contract) if len(puts) else []
    print()
    print(f'value_equity.parquet: {len(value)} rows, {value.trade_date.nunique() if len(value) else 0} rebalance dates, '
          f'{value.symbol.nunique() if len(value) else 0} symbols; {no_entry_bar} rows without a bar on trade_date')
    print(f'short_put.parquet:    {len(puts)} rows, {puts.trade_date.nunique() if len(puts) else 0} entry dates, '
          f'{puts.underlying.nunique() if len(puts) else 0} underlyings; '
          f'{int((puts.quantity == 0).sum()) if len(puts) else 0} rows with quantity 0; '
          f'{len(no_exit_bar)} contracts without a bar on exit_date')
    print(f'instruments: {len(equities)} Equity (adjusted), {len(raws)} Equity (-RAW underlyings), '
          f'{len(options)} OptionContract')
    print(f'bars: {n_eq_bars} equity, {n_raw_bars} raw underlying, {n_opt_bars} option')
    if missing_eq:
        print(f'  signal symbols with no bars (no Equity instrument): {", ".join(missing_eq[:20])}'
              f'{" ..." if len(missing_eq) > 20 else ""}')
    if no_exit_bar:
        print(f'  short puts without a bar on exit_date (engine expiry handling applies): '
              f'{", ".join(no_exit_bar[:20])}{" ..." if len(no_exit_bar) > 20 else ""}')
    if no_bars:
        print(f'  option contracts with no bars: {", ".join(no_bars[:20])}')
    print(f'catalog: {CATALOG}  signals: {SIGNALS}  ({time.time() - t0:.0f}s)')


if __name__ == '__main__':
    main()
