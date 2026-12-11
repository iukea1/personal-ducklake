"""SQL fragments that several modules repeat (contracts.py, lake_views.py, scripts/derive.py, market_gold.py,
activity.py, cik_lineage.py, resolve_events.py, scripts/build_iv_daily.py): one definition each, so a new index root
or form reaches every query. A fragment's text is part of every view built from it: changing one here re-creates
those views on the next writer start (and changes gold SQL: bump the LOGIC_VERSION of incremental tables using it).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any


def sql_in(values: Iterable[Any]):
    """('a', 'b') -> "('a', 'b')": a SQL list of string literals for IN."""
    return '(' + ', '.join(f"'{v}'" for v in values) + ')'


# ---------------------------------------------------------------------------------------------------- option roots
# OCC root of the OCC symbol in column `contract` (SPXW261204P05000000 -> SPXW, BRKB... -> BRKB).
OCC_ROOT = "regexp_extract(contract, '^(.+?)[0-9]{6}[CP][0-9]{8}$', 1)"
# Index roots that also trade Cboe's overnight (GTH) session: bars before 09:30 / after 16:15 ET and bars Alpaca
# dates on Sundays or holidays are normal for them. SPXO: Cboe's AM-settled SPX weeklies, trading from 2026-11-09.
GTH_ROOTS = ('SPX', 'SPXW', 'SPXO', 'XSP', 'VIX', 'VIXW')
# Every Cboe index option root: cash-settled, no stock bars.
INDEX_ROOTS = ('SPX', 'SPXW', 'SPXO', 'XSP', 'VIX', 'VIXW', 'NDX', 'NDXP', 'RUT', 'RUTW', 'DJX', 'DJXW', 'OEX', 'XEO', 'MRUT')
# DJXW: Dow weeklies, in option_bars from 2026-05-18 (until 2026-11-29 they were a stock root 'DJXW' everywhere
# but option_volume_daily).
# Weekly / PM-settled roots, and SPXO, -> the index ticker; every other index root is its own ticker. SPXO (AM-settled
# Wednesday expiries, from 2026-11-09) joins SPX like the AM-settled SPX monthlies do: ticker 'SPX' carries SPX, SPXW
# and SPXO bars, so a chain by ticker can hold two roots on one expiry (filter on root to pick a settlement).
# Optlab picks contracts by root (backtest/optlab/data.py INDEX_ROOTS), and iv_daily keeps SPX = SPX + SPXW
# (scripts/build_iv_daily.py UNIVERSE_INDEXES).
INDEX_ROOT_TICKER = {'SPXW': 'SPX', 'SPXO': 'SPX', 'VIXW': 'VIX', 'NDXP': 'NDX', 'RUTW': 'RUT', 'DJXW': 'DJX'}
VOLUME_ROOT_TICKER = INDEX_ROOT_TICKER  # option_volume_daily's map; it held DJXW -> DJX before INDEX_ROOT_TICKER did
# Index tickers after that mapping: ('SPX', 'XSP', 'VIX', 'NDX', 'RUT', 'DJX', 'OEX', 'XEO', 'MRUT').
INDEX_TICKERS = tuple(dict.fromkeys(INDEX_ROOT_TICKER.get(r, r) for r in INDEX_ROOTS))


# Index spot for option pricing: option index ticker -> (index_prices symbol, divisor); spot = close / divisor.
# XSP and MRUT are the mini-index options (1/10 of SPX / RUT), DJX trades at DJIA / 100. OEX (American) and XEO
# (European) both settle on the S&P 100 (^OEX). VIX / VIXW are skipped on purpose: a VIX option is priced off the
# VIX future, not the spot index. Every symbol must be in collectors.INDEX_SYMBOLS (tests/test_collectors.py).
INDEX_SPOT = {'SPX': ('SPX', 1), 'XSP': ('SPX', 10), 'NDX': ('NDX', 1), 'RUT': ('RUT', 1), 'MRUT': ('RUT', 10),
              'DJX': ('DJI', 100), 'OEX': ('OEX', 1), 'XEO': ('OEX', 1)}
INDEX_SPOT_SKIP = ('VIX',)
# Dividend-yield proxy per index ticker: the trailing yield of this ETF stands in for the index yield.
Q_PROXY = {'SPX': 'SPY', 'XSP': 'SPY', 'NDX': 'QQQ', 'RUT': 'IWM', 'MRUT': 'IWM', 'DJX': 'DIA', 'OEX': 'OEF',
           'XEO': 'OEF'}


def sql_values(rows: Iterable[Iterable[Any]]):
    """Rows of str / number -> "VALUES ('a', 1), ('b', 2)" (strings quoted; no escaping: constants only)."""
    return 'VALUES ' + ', '.join('(' + ', '.join(f"'{v}'" if isinstance(v, str) else str(v) for v in r) + ')'
                                 for r in rows)


def index_spot_values():
    """VALUES list of (ticker, index_prices symbol, divisor) for INDEX_SPOT."""
    return sql_values((t, s, d) for t, (s, d) in INDEX_SPOT.items())


def index_ticker_case(col: str, default: str, roots: Mapping[str, str] = INDEX_ROOT_TICKER, per_line: int | None = None,
                      indent: str = ''):
    """CASE mapping the root in `col` to its index ticker (SPXW -> SPX), else `default`. per_line / indent only lay
    the WHENs out over several lines."""
    whens = [f"WHEN '{r}' THEN '{t}'" for r, t in roots.items()]
    n = per_line or len(whens)
    lines = (' '.join(whens[i:i + n]) for i in range(0, len(whens), n))
    return f'CASE {col} ' + ('\n' + indent).join(lines) + f' ELSE {default} END'


# OCC roots that drop a share-class dot -> the dotted symbol (BRKB -> BRK.B), when the undotted root isn't a symbol
# itself. Every other plain root is its own ticker. Built from silver.securities alone: the same map as
# security_master.option_root on all 8,145 roots (checked 2026-11-09), without rebuilding security_master (prices,
# all option bars, actions JSON: ~15 s cold) on every option query. A subquery: (root, ticker).
CLASS_ROOT_MAP = """(SELECT replace(symbol, '.', '') AS root, min(symbol) AS ticker FROM lake.silver.securities
      WHERE symbol LIKE '%.%' AND replace(symbol, '.', '') NOT IN (SELECT symbol FROM lake.silver.securities)
      GROUP BY 1)"""

# ------------------------------------------------------------------------------------------------------ stock bars
# Daily stock bars as traded: the raw (unadjusted) SIP rows of prices / silver.prices.
RAW_SIP = "adjustment = 'raw' AND feed = 'sip'"
# A gap of more than this many calendar days between a symbol's bars starts a new ticker_segments segment (often
# another issuer under a reused ticker); prices_adjusted.return_tr does not chain across it.
SEGMENT_GAP_DAYS = 60
# Cumulative factor for a bar before ex_date = product over this and every later event of the symbol:
# exp(sum(ln(f)) OVER (LATER_EVENTS)) over rows (symbol, ex_date, f).
LATER_EVENTS = 'PARTITION BY symbol ORDER BY ex_date DESC ROWS UNBOUNDED PRECEDING'


def cum_factor(expr: str):
    """Product of `expr` over this and every later event of the symbol (see LATER_EVENTS)."""
    return f'exp(sum(ln({expr})) OVER ({LATER_EVENTS}))'


# ------------------------------------------------------------------------------------------------------------- SEC
def sec_ticker(col: str):
    """SEC's ticker spelling -> the lake's symbol (BRK-B -> BRK.B)."""
    return f"replace({col}, '-', '.')"


# Periodic reports (annual and quarterly, US and foreign filers). issuer_links' name matching and cik_lineage's
# first report count originals only; ticker_segments counts any report, amendments included.
PERIODIC_FORMS = ('10-K', '10-Q', '20-F', '40-F')
PERIODIC_FORMS_WITH_AMENDMENTS = PERIODIC_FORMS + tuple(f'{f}/A' for f in PERIODIC_FORMS)
