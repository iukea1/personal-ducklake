"""Point-in-time universe selection for portfolio runs (PortfolioConfig.universe), instead of fixed holdings.

    "portfolio": {"universe": {"screen": "top_market_cap", "n": 10, "rebalance": "quarterly",
                               "weighting": "equal", "exclude": [], "min_price": 5}, ...}

At the first session of the run and of each period (`rebalance`: monthly | quarterly | yearly) the universe is rebuilt
from the lake as of the PREVIOUS session's close (no look-ahead), then the sleeve trades to the new target weights at
that session's close (members dropped are sold, new ones bought; cost_bps on the traded value). Screens:

  top_market_cap     the n largest by market cap = SEC shares outstanding x close (lake.valuation_daily, which is
                     shares_outstanding on today's basis x close_adj), with export.py's exclusions (one symbol per
                     issuer, ETFs/funds, 20-F filers, BRK.A/BRK.B/V, market cap > 5000 x 30-day dollar volume). Where
                     valuation_daily has no market cap (an issuer that changed CIK: XOM, DIS; Alphabet before 2024),
                     the cap falls back to the latest SEC cover-page / balance-sheet share count of the symbol's CIK or
                     its earlier CIKs (lake.cik_lineage; the hard-coded PREDECESSOR_CIKS only while that table is
                     empty), put on today's basis with the symbol's own split factor (fallback_caps()).
  top_dollar_volume  the n largest by average raw close x volume over `lookback` sessions (default 63), stocks only
                     (ETFs/funds dropped), one symbol per issuer.
  optionable_liquid  the n stocks with the most option contracts traded per session over `lookback` sessions
                     (lake.option_volume_daily, class equity, from 2024-02-01), at least `min_option_volume` a day.
  insider_clusters   stocks with an insider cluster buy known by the signal date and at most `hold_days` (default 90)
                     calendar days old: 3+ distinct officers/directors (lake.insider_activity_roles role officer or
                     director) filing open-market purchases (code P, acquired, not a duplicate or future-dated line,
                     filed within 30 days of the trade, < $500M) with filing dates inside one 30-day window, as
                     research/insider_clusters/build.sql (which used a name-based person proxy; the roles view gives
                     the real flag). Ranked by the dollars bought in the window (the n largest), $1M+ 20-session
                     average dollar volume. `latency` says when a cluster is known: 'filing' = its SEC filing date
                     (the third buyer's Form 4; a same-day Form 4 feed), 'quarterly_dataset' = when SEC's quarterly
                     Form 345 data set holding that filing date's quarter is published, which is how the lake gets
                     Form 4 transactions: quarter end + DATASET_LAG_DAYS.

Reused tickers (one symbol, two companies over time: APC = Anadarko to 2019-08, ARKO from 2026-02) are split into
segments at price gaps over 60 days (lake.ticker_segments): screens dedupe issuers per segment, a segment whose issuer
is not the symbol's current CIK gets no market cap from that CIK, and a member is sold when its segment ends (the
symbol's later bars are another company's). Every screen also needs a raw close >= `min_price` on the signal date and
drops `exclude`. The candidate pool is every
symbol the lake priced that day, including names delisted since (security_master keeps them): a member that stops
trading is sold at its last close times (1 + lake.delisting_returns.terminal_return) when the lake has that terminal
event (cash or stock merger value), else at its last close. `weighting` 'cap' weights members by market cap on the
signal date (equal for the period when a member has no cap). Overlays with put_underlyings / cc_underlyings 'all'
write only on the current members (picks for other symbols are skipped as 'not in the universe').

Nothing here writes to the lake. docs/DEBUGGING.md §4k.
"""
from __future__ import annotations

import difflib
from pathlib import Path
import math
from dataclasses import replace

import numpy as np
import pandas as pd

from . import data

FAMOUS = ('momentum', 'low_volatility', 'magic_formula', 'piotroski', 'dogs_of_dow')   # famous stock-picking rules
SCREENS = ('top_market_cap', 'top_dollar_volume', 'optionable_liquid', 'insider_clusters') + FAMOUS
RECONSTITUTIONS = ('weekly', 'monthly', 'quarterly', 'yearly')
LATENCIES = ('filing', 'quarterly_dataset')
WEIGHTINGS = ('equal', 'cap')
DEFAULTS = {'screen': 'top_market_cap', 'n': 10, 'rebalance': 'quarterly', 'weighting': 'equal', 'exclude': [],
            'min_price': 5.0, 'lookback': 63, 'min_option_volume': 1000.0, 'delisting_returns': True,
            'hold_days': 90, 'latency': 'filing', 'base_n': 500, 'min_fscore': 8}
DATA_START = '2016-01-04'           # first lake.prices / valuation_daily session

# ---- insider_clusters. SEC publishes the Form 345 data set of a quarter (keyed by filing date) a few days after the
# quarter ends. Last-Modified of the zips on sec.gov, read 2026-12-06 (files SEC never re-uploaded): 2022q3 Oct 6,
# 2022q4 Jan 5, 2025q4 Jan 7, 2026q1 Apr 7, 2026q2 Jul 9, 2026q3 Oct 7 = 5-9 days after the quarter end. 2025q3 shows
# Nov 18 (the Oct 1 - Nov 12 2025 shutdown) and 2016q1-2022q2 / 2023q1-2025q2 a 2022 / 2025 re-upload, so those dates
# say nothing about the original release. The lake's own arrival times can't calibrate it: every quarter was
# (re)loaded at once (insider_bulk 2026-11-07, reload 2026-12-06). 10 days covers every clean observation.
DATASET_LAG_DAYS = 10
INSIDER_MIN_BUYERS, INSIDER_WINDOW_DAYS, INSIDER_MAX_FILE_LAG = 3, 30, 30
INSIDER_MIN_ADV, INSIDER_ADV_DAYS = 1e6, 20     # the study's tradability filter (with min_price)

# ---- exclusions shared with export.py (the Nautilus value screen); export.py imports these, never copies them.
# valuation_daily.market_cap is close x SEC shares outstanding. That is wrong for ADRs (shares are the
# ordinary shares behind them: BCH = 200 per ADS shows a $2.7T cap) and for ETFs/ETNs/grantor trusts
# (GLD has a "P/E"; GLDI carries its issuing bank's shares). So both screens drop symbols Yahoo calls a
# fund and issuers that filed a 20-F in the FPI_LOOKBACK_DAYS before the screen date (point in time).
FUND_TYPES, FPI_FORMS, FPI_LOOKBACK_DAYS = ('ETF', 'MUTUALFUND'), ('20-F', '20-F/A'), 550
# Multi-class issuers whose SEC share counts can't be priced against one class (per-class or custom
# concepts only), so their market cap is wrong or missing: excluded from both screens.
EXCLUDE_SYMBOLS = ('BRK.A', 'BRK.B', 'V')
# Liquidity sanity: market cap / 30-day average dollar volume. Real names sit at ~140 (p90 ~320); 1000x share-count
# errors (FRHC $4.5T, NCDL, RPAY, AKTX, BV, CCZ), baby bonds/preferreds (NMFCZ, KIM.PRN) and illiquid share classes
# carrying the issuer's whole cap (TAP.A, WSO.B) sit at 1e5+. Applied before the one-row-per-issuer pick.
MAX_CAP_TO_ADV, ADV_DAYS = 5000, 30

# Issuers whose SEC CIK changed (a new holding company) while the ticker stayed: lake.shares_outstanding sits under
# the old CIK, which nothing links to the ticker, so valuation_daily has no market cap before the change. The ETL's
# gold lake.cik_lineage links them (8-K12B + delisting notice + identical XBRL facts); this list is only the fallback
# while that table is empty or missing (lineage_ciks()). Found with audit() (top dollar-volume names with no cap).
PREDECESSOR_CIKS = {
    'XOM': ['0000034088'],      # Exxon Mobil Corp -> ExxonMobil Holdings Corp (0002115436) in 2026
    'DIS': ['0001001039'],      # Walt Disney Co (now TWDC Enterprises 18) -> 0001744489 in 2019
    'AVGO': ['0001649338', '0001441634'],   # Broadcom Pte. Ltd. (2016-18), Avago Technologies (to 2016)
    'GOOGL': ['0001288776'],    # Google Inc. -> Alphabet (0001652044) in 2015; Alphabet's own counts in
    'GOOG': ['0001288776'],     # financial_facts start with its first 10-K (2016-02)
}
FALLBACK_MIN_ADV = 20e6             # fallback caps only for names trading >= $20M a day (the screens' contenders)
FALLBACK_MAX_AGE = 400              # days from the share count's date to the screen date
# share counts in order of preference within one filing: cover page, balance sheet, then the diluted weighted
# average (Google Inc.'s last count before Alphabet's first 10-K)
SHARE_CONCEPTS = {('dei', 'EntityCommonStockSharesOutstanding'): 1, ('us-gaap', 'CommonStockSharesOutstanding'): 2,
                  ('us-gaap', 'WeightedAverageNumberOfDilutedSharesOutstanding'): 3}
ADR_NAME_RE = r'american depositary|\bADRs?\b|\bADSs?\b'   # security_master.name of depositary receipts
SANITY_CAP = 4e12                   # audit(): caps above this are reported (NVDA, AAPL, MSFT pass it from 2025 on)
def sql_dates(dates) -> str:
    return ', '.join(f"DATE '{pd.Timestamp(d).date()}'" for d in dates) or 'NULL'


def sql_strs(values) -> str:
    return ', '.join("'" + str(v).replace("'", "''") + "'" for v in values) or 'NULL'


def valuations(dates_sql: str, source: str = 'lake.valuation_daily') -> str:
    """SQL: eligible valuation rows on the given dates, one symbol per issuer (GOOG/GOOGL). `source` has
    valuation_daily's columns (trade_date, symbol, issuer_cik, close, market_cap, pe); export.py uses the view itself,
    universe screens a frame with fallback caps filled in."""
    return f"""
        SELECT * FROM (
            SELECT v.trade_date, v.symbol, coalesce(v.issuer_cik, v.symbol) AS issuer,
                   v.close, v.market_cap, v.pe
            FROM {source} v
            LEFT JOIN (SELECT symbol, quote_type FROM lake.security_master) m USING (symbol)
            JOIN (SELECT d.trade_date, p.symbol, avg(p.close * p.volume) AS adv
                  FROM lake.prices_adjusted p JOIN (SELECT unnest([{dates_sql}]) AS trade_date) d
                    ON p.trade_date BETWEEN d.trade_date - {ADV_DAYS} AND d.trade_date
                  WHERE p.traded GROUP BY ALL) liq ON liq.trade_date = v.trade_date AND liq.symbol = v.symbol
            WHERE v.trade_date IN ({dates_sql}) AND v.market_cap > 0 AND v.close > 0
              AND v.market_cap < {MAX_CAP_TO_ADV} * liq.adv
              AND coalesce(m.quote_type, '') NOT IN ({sql_strs(FUND_TYPES)})
              AND v.symbol NOT IN ({sql_strs(EXCLUDE_SYMBOLS)})
              AND NOT EXISTS (
                  SELECT 1 FROM lake.sec_filings f
                  WHERE f.form IN ({sql_strs(FPI_FORMS)}) AND f.issuer_cik = v.issuer_cik
                    AND f.filing_date <= v.trade_date AND f.filing_date > v.trade_date - {FPI_LOOKBACK_DAYS})
        )
        QUALIFY row_number() OVER (PARTITION BY trade_date, issuer ORDER BY market_cap DESC, symbol) = 1"""


# ------------------------------------------------------------------------------------------- config

def coerce(v) -> dict | None:
    """The universe spec from JSON: defaults filled, keys and values checked (ValueError naming the field)."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError('universe must be an object like {"screen": "top_market_cap", "n": 10} or null')
    bad = [k for k in v if k not in DEFAULTS]
    if bad:
        hint = {k: difflib.get_close_matches(k, list(DEFAULTS), 1) for k in bad}
        raise ValueError('universe: unknown field(s) ' + ', '.join(
            f"{k}" + (f" (did you mean {hint[k][0]}?)" if hint[k] else '') for k in bad))
    out = {**DEFAULTS, **v}
    for k, allowed in (('screen', SCREENS), ('rebalance', RECONSTITUTIONS), ('weighting', WEIGHTINGS),
                       ('latency', LATENCIES)):
        if out[k] not in allowed:
            raise ValueError(f"universe.{k} must be one of: {', '.join(allowed)}")
    for k in ('n', 'lookback', 'hold_days', 'base_n'):
        x = out[k]
        if isinstance(x, bool) or not isinstance(x, (int, float)) or x != int(x) or x < 1:
            raise ValueError(f'universe.{k} must be a whole number >= 1')
        out[k] = int(x)
    for k in ('min_price', 'min_option_volume'):
        x = out[k]
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0:
            raise ValueError(f'universe.{k} must be a number >= 0')
        out[k] = float(x)
    x = out['min_fscore']
    if isinstance(x, bool) or not isinstance(x, (int, float)) or x != int(x) or not 0 <= x <= 9:
        raise ValueError('universe.min_fscore must be a whole number 0-9')
    out['min_fscore'] = int(x)
    ex = out['exclude']
    if isinstance(ex, str):
        ex = [x for x in ex.replace('/', ',').replace(' ', ',').split(',') if x]
    if not isinstance(ex, (list, tuple)) or not all(isinstance(x, str) for x in ex):
        raise ValueError('universe.exclude must be a list of symbols')
    out['exclude'] = list(dict.fromkeys(x.strip().upper() for x in ex))
    if not isinstance(out['delisting_returns'], bool):
        raise ValueError('universe.delisting_returns must be true or false')
    return out


def problems(spec) -> list[str]:
    try:
        coerce(spec)
    except ValueError as e:
        return [str(e)]
    return []


def label(spec: dict) -> str:
    s = coerce(spec)
    if s['screen'] in FAMOUS:
        what = {'momentum': f"12-1 month momentum among the top {s['base_n']} by market cap",
                'low_volatility': f"lowest 1-year volatility among the top {s['base_n']} by market cap",
                'magic_formula': f"Greenblatt magic formula among the top {s['base_n']} by market cap",
                'piotroski': f"Piotroski F-score >= {s['min_fscore']} in the cheapest book-to-market quintile of the top "
                             f"{s['base_n']} by market cap",
                'dogs_of_dow': 'highest dividend yield among the Dow 30'}[s['screen']]
        return f"{'top' if s['screen'] != 'piotroski' else 'up to'} {s['n']} by {what} ({s['weighting']} weight, {s['rebalance']})"
    if s['screen'] == 'insider_clusters':
        when = {'filing': 'known at the SEC filing', 'quarterly_dataset': 'known when the quarterly SEC data set '
                f'is out (quarter end + {DATASET_LAG_DAYS} days)'}[s['latency']]
        return (f"up to {s['n']} insider cluster buys of the last {s['hold_days']} days by dollars, {when} "
                f"({s['weighting']} weight, {s['rebalance']})")
    what = {'top_market_cap': 'market cap', 'top_dollar_volume': 'dollar volume',
            'optionable_liquid': 'option volume'}[s['screen']]
    return f"top {s['n']} by {what} ({s['weighting']} weight, {s['rebalance']})"


SCHEMA = {'anyOf': [{'type': 'null'}, {
    'type': 'object', 'additionalProperties': False,
    'properties': {'screen': {'enum': list(SCREENS), 'default': DEFAULTS['screen']},
                   'n': {'type': 'integer', 'minimum': 1, 'default': DEFAULTS['n']},
                   'rebalance': {'enum': list(RECONSTITUTIONS), 'default': DEFAULTS['rebalance'],
                                 'description': 'reconstitution: rebuild the universe at the first session of each period'},
                   'weighting': {'enum': list(WEIGHTINGS), 'default': DEFAULTS['weighting']},
                   'exclude': {'type': 'array', 'items': {'type': 'string'}, 'default': []},
                   'min_price': {'type': 'number', 'minimum': 0, 'default': DEFAULTS['min_price'],
                                 'description': 'raw close on the signal date, $'},
                   'lookback': {'type': 'integer', 'minimum': 1, 'default': DEFAULTS['lookback'],
                                'description': 'sessions averaged for dollar volume / option volume'},
                   'min_option_volume': {'type': 'number', 'minimum': 0, 'default': DEFAULTS['min_option_volume'],
                                         'description': 'optionable_liquid: contracts per session, average'},
                   'delisting_returns': {'type': 'boolean', 'default': True,
                                         'description': 'sell a delisted member at lake.delisting_returns value'},
                   'hold_days': {'type': 'integer', 'minimum': 1, 'default': DEFAULTS['hold_days'],
                                 'description': 'insider_clusters: calendar days a cluster stays eligible after it '
                                                'becomes known'},
                   'latency': {'enum': list(LATENCIES), 'default': DEFAULTS['latency'],
                               'description': 'insider_clusters: when a cluster is known: filing = its SEC filing '
                                              'date; quarterly_dataset = quarter end + '
                                              f'{DATASET_LAG_DAYS} days (SEC Form 345 data set)'},
                   'base_n': {'type': 'integer', 'minimum': 1, 'default': DEFAULTS['base_n'],
                              'description': 'momentum / low_volatility / magic_formula / piotroski: the candidate base '
                                             'is the top base_n by market cap (top_market_cap rules)'},
                   'min_fscore': {'type': 'integer', 'minimum': 0, 'maximum': 9, 'default': DEFAULTS['min_fscore'],
                                  'description': 'piotroski: lowest F-score kept (of 9 signals)'}}}],
    'default': None,
    'description': 'point-in-time universe instead of fixed holdings (holdings are then ignored); docs/DEBUGGING.md §4k'}


# ------------------------------------------------------------------------------------------- lake reads

def _lake_has(name: str) -> bool:
    return bool(data.q(f"""SELECT count(*) AS n FROM duckdb_tables() WHERE database_name = 'lake' AND table_name = '{name}'
                           UNION ALL SELECT count(*) FROM duckdb_views() WHERE database_name = 'lake'
                             AND view_name = '{name}'""").n.sum())


def lineage_ciks(symbols) -> pd.DataFrame:
    """symbol, cik, valid_to: each symbol's earlier CIKs (its current CIK's primary, active chain in lake.cik_lineage);
    a predecessor's share counts apply to periods ending on or before valid_to. While the table is empty or missing:
    PREDECESSOR_CIKS with valid_to NaT (no limit, as before the table existed)."""
    def load():
        if _lake_has('cik_lineage') and int(data.q('SELECT count(*) AS n FROM lake.cik_lineage').n.iloc[0]):
            return data.q("""SELECT m.symbol, l.predecessor_cik AS cik, l.valid_to
                             FROM lake.cik_lineage l JOIN lake.security_master m ON m.issuer_cik = l.successor_cik
                             WHERE l.is_primary AND l.status = 'active'""")
        return pd.DataFrame([(s, c, None) for s, cs in PREDECESSOR_CIKS.items() for c in cs],
                            columns=['symbol', 'cik', 'valid_to'])
    out = data._gmemoized(('universe_lineage',), load)
    out = out[out.symbol.isin(set(symbols))].copy()
    out['valid_to'] = pd.to_datetime(out.valid_to)
    return out


def _ciks(symbols) -> pd.DataFrame:
    """symbol, cik, valid_to: the symbol's security_master CIK (valid_to NaT) and its earlier CIKs."""
    sm = data.q(f"SELECT symbol, issuer_cik FROM lake.security_master WHERE symbol IN ({sql_strs(symbols)})")
    own = pd.DataFrame([(s, c, None) for s, c in zip(sm.symbol, sm.issuer_cik) if c],
                       columns=['symbol', 'cik', 'valid_to'])
    own['valid_to'] = pd.to_datetime(own.valid_to)
    return pd.concat([own, lineage_ciks(symbols)], ignore_index=True).drop_duplicates(['symbol', 'cik'])


def segments() -> pd.DataFrame:
    """Segments of the symbols with more than one (lake.ticker_segments): symbol, segment, segments, valid_from,
    valid_to, is_latest, issuer_cik, issuer_key. Memoized."""
    def load():
        out = data.q("""SELECT symbol, segment, segments, valid_from, valid_to, is_latest, issuer_cik, issuer_key
                        FROM lake.ticker_segments WHERE segments > 1""")
        for c in ('valid_from', 'valid_to'):
            out[c] = pd.to_datetime(out[c])
        return out
    return data._gmemoized(('universe_segments',), load)


def _segment_join(alias: str, sym: str, day: str) -> str:
    """LEFT JOIN of the registered `segs` frame (segments()) on a (symbol, date) pair."""
    return (f'LEFT JOIN segs {alias} ON {alias}.symbol = {sym} '
            f'AND {day}::DATE BETWEEN {alias}.valid_from::DATE AND {alias}.valid_to::DATE')


def _segment_caps(v: pd.DataFrame) -> pd.DataFrame:
    """Reused tickers: on a segment whose issuer is not the symbol's current CIK (APC's Anadarko years under ARKO's
    CIK), that CIK's share counts belong to another company: no market cap, and the issuer is the segment's own
    (NULL = unknown, so the screens dedupe it by symbol)."""
    sg = segments()
    if not len(v) or not len(sg):
        return v
    m = data.q(f"""SELECT v.trade_date, v.symbol, s.issuer_cik AS seg_cik
                   FROM v {_segment_join('s', 'v.symbol', 'v.trade_date')} WHERE s.symbol IS NOT NULL""",
               v=v[['trade_date', 'symbol']], segs=sg)
    if not len(m):
        return v
    m['trade_date'] = pd.to_datetime(m.trade_date)
    v = v.merge(m.assign(_seg=True), on=['trade_date', 'symbol'], how='left')
    bad = v._seg.eq(True) & (v.seg_cik.isna() | (v.seg_cik != v.issuer_cik))
    v.loc[bad, 'market_cap'] = np.nan
    v.loc[bad, 'cap_source'] = None
    v.loc[bad, 'issuer_cik'] = v.loc[bad, 'seg_cik']
    return v.drop(columns=['seg_cik', '_seg'])


def fallback_caps(dates, have: pd.DataFrame) -> pd.DataFrame:
    """Market caps for liquid names valuation_daily leaves NULL on `dates` (see the module docstring): the latest
    dei EntityCommonStockSharesOutstanding or us-gaap CommonStockSharesOutstanding of the symbol's CIK or its
    earlier CIKs (lineage_ciks(): counts for periods up to the CIK change) filed on or before the date (count dated within FALLBACK_MAX_AGE days), times the symbol's split
    factor since the filing (close / close_adj then, as lake.shares_outstanding.split_factor), times close_adj on
    the date. Columns as valuation_daily, plus
    `cap_source`."""
    ds = sql_dates(dates)
    cand = data.q(f"""
        SELECT x.d AS trade_date, p.symbol, avg(p.close * p.volume) AS adv
        FROM lake.prices p JOIN (SELECT unnest([{ds}]) AS d) x ON p.trade_date BETWEEN x.d - {ADV_DAYS} AND x.d
        WHERE p.trade_date >= DATE '{(pd.Timestamp(min(dates)) - pd.Timedelta(days=ADV_DAYS)).date()}'
          AND p.trade_date <= DATE '{pd.Timestamp(max(dates)).date()}'
        GROUP BY ALL HAVING adv >= {FALLBACK_MIN_ADV}""")
    if not len(cand):
        return pd.DataFrame()
    cand['trade_date'] = pd.to_datetime(cand.trade_date)
    h = have[have.market_cap > 0][['trade_date', 'symbol']].assign(_h=1)
    cand = cand.merge(h, on=['trade_date', 'symbol'], how='left')
    cand = cand[cand._h.isna()].drop(columns='_h')
    if not len(cand):
        return pd.DataFrame()
    syms = sorted(cand.symbol.unique())
    ck = _ciks(syms)
    if not len(ck):
        return pd.DataFrame()
    out = data.q(f"""
        WITH c AS (SELECT * FROM ck),
        f AS (SELECT issuer_cik AS cik, taxonomy, concept, period_end, filed_date, value AS shares,
                     CASE {' '.join(f"WHEN concept = '{c}' THEN {k}" for (_, c), k in SHARE_CONCEPTS.items())} END AS pref
              FROM lake.financial_facts
              WHERE issuer_cik IN ({sql_strs(ck.cik.unique())}) AND unit = 'shares' AND value > 0
                AND (taxonomy, concept) IN ({', '.join(f"('{t}', '{c}')" for t, c in SHARE_CONCEPTS)})),
        px AS (SELECT symbol, trade_date, close, close_adj FROM lake.prices_adjusted
               WHERE symbol IN ({sql_strs(syms)}) AND traded AND close > 0 AND close_adj > 0),
        pick AS (
            SELECT d.trade_date::DATE AS trade_date, d.symbol, f.cik, f.taxonomy || ':' || f.concept AS cap_source, f.period_end,
                   f.filed_date, f.shares
            FROM cand d JOIN c ON c.symbol = d.symbol JOIN f ON f.cik = c.cik
            WHERE f.filed_date <= d.trade_date::DATE AND f.period_end >= d.trade_date::DATE - {FALLBACK_MAX_AGE}
              AND (c.valid_to IS NULL OR f.period_end <= c.valid_to::DATE)  -- a predecessor's counts up to the change
            QUALIFY row_number() OVER (PARTITION BY d.trade_date, d.symbol
                                       ORDER BY f.filed_date DESC, f.pref, f.period_end DESC) = 1),
        -- the split factor when the count was FILED (a 10-Q filed after a split restates its balance-sheet count
        -- to the new basis: Alphabet's 2022-06-30 count is post 20:1); before the symbol's first bar (prices start
        -- 2016-01-04), its first bar's factor (a split between the filing and that bar would be missed)
        f0 AS (SELECT symbol, arg_min(close / close_adj, trade_date) AS f FROM px GROUP BY 1),
        k2 AS (SELECT k.*, coalesce(then_.close / then_.close_adj, f0.f) AS f
               FROM pick k ASOF LEFT JOIN px then_ ON then_.symbol = k.symbol AND then_.trade_date <= k.filed_date
               LEFT JOIN f0 ON f0.symbol = k.symbol)
        SELECT k.trade_date, k.symbol, sm.issuer_cik, now_.close, now_.close_adj, k.shares * k.f AS shares,
               now_.close_adj * k.shares * k.f AS market_cap,
               k.cap_source || ' ' || k.cik || ' ' || strftime(k.period_end, '%Y-%m-%d') AS cap_source
        FROM k2 k
        JOIN px now_ ON now_.symbol = k.symbol AND now_.trade_date = k.trade_date
        LEFT JOIN (SELECT symbol, issuer_cik FROM lake.security_master) sm ON sm.symbol = k.symbol""",
                 cand=cand, ck=ck)
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


def caps(dates) -> pd.DataFrame:
    """valuation_daily (trade_date, symbol, issuer_cik, close, market_cap, pe, cap_source) on `dates`, with
    fallback_caps() filling liquid names that have no market cap. Memoized per process."""
    key = ('universe_caps', tuple(pd.Timestamp(d) for d in dates))

    def load():
        v = data.q(f"""SELECT trade_date, symbol, issuer_cik, close, market_cap, pe FROM lake.valuation_daily
                       WHERE trade_date IN ({sql_dates(dates)})""")
        v['trade_date'] = pd.to_datetime(v.trade_date)
        v['cap_source'] = np.where(v.market_cap > 0, 'valuation_daily', None)
        fb = fallback_caps(dates, v)
        if len(fb):
            v = v.merge(fb[['trade_date', 'symbol', 'market_cap', 'cap_source', 'issuer_cik', 'close']],
                        on=['trade_date', 'symbol'], how='outer', suffixes=('', '_fb'))
            use = ~(v.market_cap > 0) & (v.market_cap_fb > 0)
            for c in ('market_cap', 'cap_source', 'issuer_cik', 'close'):
                v[c] = np.where(use, v[c + '_fb'], v[c])
            v = v.drop(columns=[c for c in v.columns if c.endswith('_fb')])
            v['market_cap'] = v.market_cap.astype(float)
            v['close'] = v.close.astype(float)
        return _segment_caps(v)
    return data._gmemoized(key, load)


def _screen_cap(dates, spec) -> pd.DataFrame:
    v = caps(dates)
    out = data.q(f"SELECT * FROM ({valuations(sql_dates(dates), source='(SELECT trade_date::DATE AS trade_date, symbol, issuer_cik, close, market_cap, pe FROM caps)')}) x", caps=v)
    out['trade_date'] = pd.to_datetime(out.trade_date)
    out = out.merge(v[['trade_date', 'symbol', 'cap_source']], on=['trade_date', 'symbol'], how='left')
    # ADRs: SEC counts the ordinary shares behind them, priced here at the ADS price (BeOne/BeiGene, ONC: 13
    # ordinary shares per ADS, a $440B "cap" in 2021). 20-F filers are already out; this drops 10-K filing ADRs.
    adr = data.q(f"""SELECT symbol FROM lake.security_master WHERE symbol IN ({sql_strs(out.symbol.unique())})
                      AND regexp_matches(coalesce(name, ''), '{ADR_NAME_RE}', 'i')""").symbol
    out = out[~out.symbol.isin(set(adr))]
    return out.rename(columns={'market_cap': 'metric'}).assign(market_cap=lambda x: x.metric)


def _windows(dates, lookback: int) -> str:
    return f"""(SELECT d.trade_date AS signal_date, s.trade_date
                FROM lake.sessions d JOIN lake.sessions s
                  ON s.session_index BETWEEN d.session_index - {lookback - 1} AND d.session_index
                WHERE d.trade_date IN ({sql_dates(dates)}))"""


def _screen_dollar_volume(dates, spec) -> pd.DataFrame:
    lo = (pd.Timestamp(min(dates)) - pd.Timedelta(days=int(spec['lookback'] * 1.6) + 10)).date()
    out = data.q(f"""
        WITH w AS {_windows(dates, spec['lookback'])},
        dv AS (SELECT w.signal_date AS trade_date, p.symbol, sum(p.close * p.volume) / {spec['lookback']} AS adv
               FROM lake.prices p JOIN w ON p.trade_date = w.trade_date
               WHERE p.trade_date >= DATE '{lo}' GROUP BY ALL),
        px AS (SELECT symbol, trade_date, close FROM lake.prices WHERE trade_date IN ({sql_dates(dates)}))
        SELECT dv.trade_date, dv.symbol, coalesce(sg.issuer_key, m.issuer_cik, dv.symbol) AS issuer, px.close,
          dv.adv AS metric
        FROM dv JOIN px USING (symbol, trade_date)
        LEFT JOIN (SELECT symbol, issuer_cik, quote_type FROM lake.security_master) m USING (symbol)
        {_segment_join('sg', 'dv.symbol', 'dv.trade_date')}
        WHERE coalesce(m.quote_type, '') NOT IN ({sql_strs(FUND_TYPES)}) AND dv.adv > 0
        QUALIFY row_number() OVER (PARTITION BY dv.trade_date, issuer ORDER BY dv.adv DESC, dv.symbol) = 1""",
                 segs=segments())
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


def _screen_options(dates, spec) -> pd.DataFrame:
    out = data.q(f"""
        WITH w AS {_windows(dates, spec['lookback'])},
        -- point in time: class equity includes delisted names (gold LOGIC_VERSION 4) and `listed` (today's status) is
        -- deliberately not used; a name is only eligible on dates it traded: px below needs a real trade (volume > 0)
        -- on the signal date, because bronze prices keep zero-volume placeholder bars after a delisting (67 dead
        -- optionable tickers on 2026-12-08), and `days` needs 20+ sessions of option volume in the lookback.
        ov AS (SELECT w.signal_date AS trade_date, o.ticker AS symbol, sum(o.volume) / {spec['lookback']} AS vol,
                      count(DISTINCT o.trade_date) AS days
               FROM lake.option_volume_daily o JOIN w ON o.trade_date = w.trade_date
               WHERE o.class = 'equity' GROUP BY ALL),
        px AS (SELECT symbol, trade_date, close FROM lake.prices WHERE trade_date IN ({sql_dates(dates)})
               AND volume > 0)
        SELECT ov.trade_date, ov.symbol, coalesce(sg.issuer_key, m.issuer_cik, ov.symbol) AS issuer, px.close,
               ov.vol AS metric, ov.days
        FROM ov JOIN px USING (symbol, trade_date)
        LEFT JOIN (SELECT symbol, issuer_cik, quote_type FROM lake.security_master) m USING (symbol)
        {_segment_join('sg', 'ov.symbol', 'ov.trade_date')}
        WHERE coalesce(m.quote_type, '') NOT IN ({sql_strs(FUND_TYPES)}) AND ov.vol >= {spec['min_option_volume']}
          AND ov.days >= least(20, {spec['lookback']})
        QUALIFY row_number() OVER (PARTITION BY ov.trade_date, issuer ORDER BY ov.vol DESC, ov.symbol) = 1""",
                 segs=segments())
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


def insider_events() -> pd.DataFrame:
    """Every insider cluster qualifying date: issuer_cik, symbol (the price symbol on the latest filing in the
    window), filing_date (the date the latest buyer's filing made it a cluster), n_owners, val_window ($ bought in
    the window). A date qualifies when INSIDER_MIN_BUYERS distinct officers/directors filed purchases on it or in the
    INSIDER_WINDOW_DAYS - 1 days before; each date of an episode qualifies (membership keeps the newest). Memoized."""
    def load():
        out = data.q(f"""
            WITH b AS (SELECT issuer_cik, ticker, reporting_owner_cik AS owner, value_usd, accession_number,
                              transaction_date
                       FROM lake.insider_activity_roles
                       WHERE transaction_code = 'P' AND acquired_disposed = 'A' AND NOT is_duplicate
                         AND NOT coalesce(is_future_dated, false) AND role IN ('officer', 'director')
                         AND coalesce(value_usd, 0) < 5e8),
            f AS (SELECT accession_number, min(filing_date) AS filing_date FROM lake.sec_filings
                  WHERE accession_number IN (SELECT DISTINCT accession_number FROM b) GROUP BY 1),
            o AS (SELECT b.issuer_cik, b.owner, f.filing_date, sum(b.value_usd) AS val,
                         any_value(b.ticker) FILTER (WHERE b.ticker IS NOT NULL) AS ticker
                  FROM b JOIN f USING (accession_number)
                  WHERE f.filing_date BETWEEN b.transaction_date AND b.transaction_date + {INSIDER_MAX_FILE_LAG}
                  GROUP BY ALL)
            SELECT a.issuer_cik, a.filing_date, count(DISTINCT o.owner) AS n_owners, sum(o.val) AS val_window,
                   arg_max(o.ticker, o.filing_date) FILTER (WHERE o.ticker IS NOT NULL) AS symbol
            FROM (SELECT DISTINCT issuer_cik, filing_date FROM o) a
            JOIN o ON o.issuer_cik = a.issuer_cik
             AND o.filing_date BETWEEN a.filing_date - {INSIDER_WINDOW_DAYS - 1} AND a.filing_date
            GROUP BY ALL HAVING count(DISTINCT o.owner) >= {INSIDER_MIN_BUYERS}""")
        out = out[out.symbol.notna()].copy()
        out['filing_date'] = pd.to_datetime(out.filing_date)
        return out.reset_index(drop=True)
    return data._gmemoized(('universe_insider_events',), load)


def known_date(filing_date: pd.Series, latency: str) -> pd.Series:
    """When a cluster filed on `filing_date` is known: that day, or its quarter's Form 345 data set release."""
    fd = pd.to_datetime(filing_date)
    if latency == 'filing':
        return fd
    return fd.dt.to_period('Q').dt.end_time.dt.normalize() + pd.Timedelta(days=DATASET_LAG_DAYS)


def _screen_insider(dates, spec) -> pd.DataFrame:
    ev = insider_events().copy()
    ev['known'] = known_date(ev.filing_date, spec['latency'])
    ev = ev[['issuer_cik', 'symbol', 'known', 'val_window', 'n_owners']]
    d = pd.DataFrame({'trade_date': [pd.Timestamp(x) for x in dates]})
    lo = (pd.Timestamp(min(dates)) - pd.Timedelta(days=int(INSIDER_ADV_DAYS * 1.6) + 10)).date()
    out = data.q(f"""
        WITH m AS (SELECT d.trade_date::DATE AS trade_date, e.symbol, any_value(e.issuer_cik) AS issuer_cik,
                          max(e.val_window) AS metric, max(e.n_owners) AS n_owners
                   FROM d JOIN ev e ON e.known::DATE <= d.trade_date::DATE
                    AND e.known::DATE > d.trade_date::DATE - {spec['hold_days']}
                   GROUP BY ALL),
        w AS {_windows(dates, INSIDER_ADV_DAYS)},
        dv AS (SELECT w.signal_date AS trade_date, p.symbol, sum(p.close * p.volume) / {INSIDER_ADV_DAYS} AS adv
               FROM lake.prices p JOIN w ON p.trade_date = w.trade_date
               WHERE p.trade_date >= DATE '{lo}' AND p.symbol IN (SELECT DISTINCT symbol FROM m) GROUP BY ALL),
        px AS (SELECT symbol, trade_date, close FROM lake.prices
               WHERE trade_date IN ({sql_dates(dates)}) AND symbol IN (SELECT DISTINCT symbol FROM m))
        SELECT m.trade_date, m.symbol, coalesce(sg.issuer_key, m.issuer_cik, m.symbol) AS issuer, px.close,
               m.metric, m.n_owners
        FROM m JOIN px USING (symbol, trade_date) JOIN dv USING (symbol, trade_date)
        LEFT JOIN (SELECT symbol, quote_type FROM lake.security_master) sm USING (symbol)
        {_segment_join('sg', 'm.symbol', 'm.trade_date')}
        WHERE dv.adv >= {INSIDER_MIN_ADV} AND coalesce(sm.quote_type, '') NOT IN ({sql_strs(FUND_TYPES)})
        QUALIFY row_number() OVER (PARTITION BY m.trade_date, issuer ORDER BY m.metric DESC, m.symbol) = 1""",
                 d=d, ev=ev, segs=segments())
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


# ------------------------------------------------------------------------------------------- famous stock-picking rules
# All five screen on the signal session (the previous session's close) with data known then: prices to that close,
# SEC facts by filed_date (never period end), dividends by ex-date, Dow membership by its effective date.
MOM_LONG, MOM_SKIP = 252, 21            # 12-1 momentum: return from t-252 to t-21 sessions (Jegadeesh & Titman 1993;
                                        # the skip-month version of Asness, Moskowitz & Pedersen 2013 / MSCI Momentum)
LOWVOL_DAYS, LOWVOL_MIN_OBS = 252, 200  # 1-year daily volatility (Baker, Bradley & Wurgler 2011; MSCI Min Vol uses
                                        # covariance optimisation, this is the simpler lowest-volatility sort)
PIOTROSKI_MIN_SIGNALS = 7                # an F-score needs 7 of its 9 signals computable from the 10-K
FACT_MAX_AGE = 450                      # days from the 10-K's filed date to the signal date
FY_FORMS = ('10-K', '10-K405', '10-KT')  # original annual reports (amendments can be partial)
FIN_SECTORS = ('Financial Services', 'Utilities')   # security_master.sector (Yahoo) excluded by the magic formula
DJIA_CSV = Path(__file__).with_name('reference') / 'djia_components.csv'
FACTS = {   # concept -> role. Each issuer's latest 10-K gives the current fiscal year and, from its comparative
            # columns, the prior one (as filed then: no later restatement leaks in).
    'OperatingIncomeLoss': 'ebit', 'AssetsCurrent': 'ca', 'LiabilitiesCurrent': 'cl',
    'IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest': 'pretax',
    'InterestExpense': 'intexp',
    'PropertyPlantAndEquipmentNet': 'ppe',
    # ASC 842 filers (2019 on) often tag net PP&E with finance-lease right-of-use assets folded in
    'PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization': 'ppe2',
    'CashAndCashEquivalentsAtCarryingValue': 'cash',
    'LongTermDebt': 'ltd', 'LongTermDebtNoncurrent': 'ltd_nc', 'LongTermDebtCurrent': 'ltd_c', 'DebtCurrent': 'debt_c',
    'NetIncomeLoss': 'ni', 'Assets': 'assets', 'NetCashProvidedByUsedInOperatingActivities': 'cfo',
    'GrossProfit': 'gp', 'Revenues': 'rev1', 'RevenueFromContractWithCustomerExcludingAssessedTax': 'rev2',
    'SalesRevenueNet': 'rev3', 'CostOfRevenue': 'cogs1', 'CostOfGoodsAndServicesSold': 'cogs2', 'CostOfGoodsSold': 'cogs3',
    'StockholdersEquity': 'equity', 'WeightedAverageNumberOfDilutedSharesOutstanding': 'shares'}


def _base(dates, spec) -> pd.DataFrame:
    """The candidate base: the top base_n by market cap (top_market_cap's rules and exclusions) on each date."""
    b = screen({'screen': 'top_market_cap', 'n': spec['base_n'], 'min_price': spec['min_price'],
                'exclude': spec['exclude']}, dates)
    return b[b['rank'] <= spec['base_n']][['trade_date', 'symbol', 'issuer', 'close', 'market_cap']].copy()


def _screen_momentum(dates, spec) -> pd.DataFrame:
    b = _base(dates, spec)
    out = data.q(f"""
        WITH w AS (SELECT d.trade_date AS sig, s1.trade_date AS d1, s0.trade_date AS d0 FROM lake.sessions d
                   JOIN lake.sessions s1 ON s1.session_index = d.session_index - {MOM_SKIP}
                   JOIN lake.sessions s0 ON s0.session_index = d.session_index - {MOM_LONG}
                   WHERE d.trade_date IN ({sql_dates(dates)}))
        SELECT b.trade_date, b.symbol, b.issuer, b.close, b.market_cap, p1.close_tr / p0.close_tr - 1 AS metric
        FROM b JOIN w ON w.sig = b.trade_date::DATE
        JOIN lake.prices_adjusted p1 ON p1.symbol = b.symbol AND p1.trade_date = w.d1
        JOIN lake.prices_adjusted p0 ON p0.symbol = b.symbol AND p0.trade_date = w.d0
        WHERE p0.close_tr > 0 AND p1.close_tr > 0 AND p1.symbol IN ({sql_strs(b.symbol.unique())})""", b=b)
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


def _screen_lowvol(dates, spec) -> pd.DataFrame:
    b = _base(dates, spec)
    out = data.q(f"""
        WITH w AS {_windows(dates, LOWVOL_DAYS)},
        r AS (SELECT w.signal_date, p.symbol, stddev_samp(ln(1 + p.return_tr)) * sqrt(252) AS vol, count(p.return_tr) AS obs
              FROM lake.prices_adjusted p JOIN w ON p.trade_date = w.trade_date
              WHERE p.symbol IN ({sql_strs(b.symbol.unique())}) AND p.return_tr > -1 GROUP BY ALL)
        SELECT b.trade_date, b.symbol, b.issuer, b.close, b.market_cap, -r.vol AS metric, r.vol, r.obs
        FROM b JOIN r ON r.signal_date = b.trade_date::DATE AND r.symbol = b.symbol
        WHERE r.obs >= {LOWVOL_MIN_OBS}""", b=b)
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


def annual_facts(dates, ciks) -> pd.DataFrame:
    """Per (signal date, issuer): the latest original 10-K filed before the date (within FACT_MAX_AGE days) and,
    from that filing, each FACTS role for its fiscal year (`cur`) and the year before (`prev`): instants at the year
    ends, durations of 350-380 days ending there. Wide frame: trade_date, issuer_cik, accession, fy_end, filed_date,
    <role>, <role>_prev."""
    dates = sorted({pd.Timestamp(d) for d in dates})
    ciks = sorted({c for c in ciks if c})
    key = ('universe_annual_facts', tuple(dates), tuple(ciks))

    def load():
        d = pd.DataFrame({'trade_date': dates})
        f = data.q(f"""
            WITH ff AS (SELECT issuer_cik, accession_number, concept, period_start, period_end, value, filed_date
                        FROM lake.silver.financial_facts
                        WHERE taxonomy = 'us-gaap' AND form IN ({sql_strs(FY_FORMS)}) AND fiscal_period = 'FY'
                          AND concept IN ({sql_strs(FACTS)}) AND issuer_cik IN ({sql_strs(ciks)})
                          AND filed_date >= DATE '{(dates[0] - pd.Timedelta(days=FACT_MAX_AGE)).date()}'
                          AND filed_date < DATE '{dates[-1].date()}'),
            acc AS (SELECT issuer_cik, accession_number, min(filed_date) AS filed_date, max(period_end) AS fy_end
                    FROM ff WHERE concept = 'Assets' GROUP BY 1, 2),
            pick AS (SELECT d.trade_date, a.* FROM d JOIN acc a
                     ON a.filed_date < d.trade_date::DATE AND a.filed_date > d.trade_date::DATE - {FACT_MAX_AGE}
                     QUALIFY row_number() OVER (PARTITION BY d.trade_date, a.issuer_cik
                                                ORDER BY a.filed_date DESC, a.fy_end DESC) = 1)
            SELECT p.trade_date, p.issuer_cik, p.accession_number, p.fy_end, p.filed_date, ff.concept,
                   CASE WHEN ff.period_end = p.fy_end THEN 'cur' ELSE 'prev' END AS yr, any_value(ff.value) AS value
            FROM pick p JOIN ff USING (issuer_cik, accession_number)
            WHERE (ff.period_end = p.fy_end OR ff.period_end BETWEEN p.fy_end - 380 AND p.fy_end - 350)
              AND (ff.period_start IS NULL OR date_diff('day', ff.period_start, ff.period_end) BETWEEN 350 AND 380)
            GROUP BY ALL""", d=d)
        if not len(f):
            return pd.DataFrame(columns=['trade_date', 'issuer_cik'])
        f['col'] = f.concept.map(FACTS) + np.where(f.yr == 'prev', '_prev', '')
        w = f.pivot_table(index=['trade_date', 'issuer_cik', 'accession_number', 'fy_end', 'filed_date'],
                          columns='col', values='value', aggfunc='first').reset_index()
        w.columns.name = None
        for r in FACTS.values():
            for c in (r, r + '_prev'):
                if c not in w:
                    w[c] = np.nan
        w['trade_date'] = pd.to_datetime(w.trade_date)
        return w
    return data._gmemoized(key, load)


def _with_facts(b: pd.DataFrame, dates) -> pd.DataFrame:
    """Base rows joined to their issuer's annual facts and sector (rows with no 10-K in the window drop out)."""
    cik = data.q(f"""SELECT symbol, issuer_cik, sector FROM lake.security_master
                     WHERE symbol IN ({sql_strs(b.symbol.unique())})""")
    b = b.merge(cik, on='symbol', how='left')
    f = annual_facts(dates, b.issuer_cik.dropna().unique())
    if not len(f):
        return b.iloc[0:0]
    return b.merge(f, on=['trade_date', 'issuer_cik'], how='inner')


def _first(df, cols):
    out = pd.Series(np.nan, index=df.index)
    for c in cols:
        out = out.fillna(df[c])
    return out


def _screen_magic(dates, spec) -> pd.DataFrame:
    """Greenblatt, The Little Book That Beats the Market (2005/2010) and magicformulainvesting.com: rank by earnings
    yield EBIT / EV and by return on capital EBIT / (net working capital + net fixed assets), buy the best combined
    rank; financials and utilities out. EV = market cap + debt - cash; NWC = current assets - current liabilities,
    floored at 0 (the book's 'excess cash' and short-term-debt adjustments are not separable in the XBRL tags used)."""
    b = _with_facts(_base(dates, spec), dates)
    b = b[~b.sector.isin(FIN_SECTORS)].copy()
    debt = _first(b, ['ltd']).fillna(b.ltd_nc.fillna(0) + _first(b, ['ltd_c', 'debt_c']).fillna(0))
    b['ev'] = b.market_cap + debt - b.cash.fillna(0)
    b['ebit'] = b.ebit.fillna(b.pretax + b.intexp.fillna(0))     # no operating-income tag: pre-tax income + interest
    b['capital'] = (b.ca - b.cl).clip(lower=0) + _first(b, ['ppe', 'ppe2'])
    b = b[b.ebit.notna() & (b.ev > 0) & (b.capital > 0)].copy()
    b['ey'], b['roc'] = b.ebit / b.ev, b.ebit / b.capital
    g = b.groupby('trade_date')
    b['rank_sum'] = g.ey.rank(ascending=False, method='min') + g.roc.rank(ascending=False, method='min')
    b['metric'] = -b.rank_sum + b.ey.rank(pct=True) * 1e-3     # best combined rank first; ties by earnings yield
    return b[['trade_date', 'symbol', 'issuer', 'close', 'market_cap', 'metric', 'ey', 'roc']].reset_index(drop=True)


def _screen_piotroski(dates, spec) -> pd.DataFrame:
    """Piotroski (2000), 'Value Investing: The Use of Historical Financial Statement Information to Separate Winners
    from Losers': among the cheapest book-to-market quintile, the F-score, one point per signal:
    1 ROA > 0, 2 CFO > 0, 3 ROA up, 4 CFO > net income, 5 leverage (long-term debt / assets) down (or zero both
    years), 6 current ratio up, 7 no dilution (diluted weighted shares not up), 8 gross margin up, 9 asset turnover up.
    ROA uses year-end assets in both years (one 10-K has two balance sheets, not the three the paper's averages need).
    A signal is scored only when the filing has its inputs; names with fewer than PIOTROSKI_MIN_SIGNALS computable
    signals are dropped, and the rest get round(9 x points / computable signals): current assets / liabilities (signal
    6) and gross profit (signal 8) are the tags most often missing."""
    b = _with_facts(_base(dates, spec), dates)
    b = b[(b.equity > 0) & b.ni.notna() & b.assets.notna() & (b.assets > 0)].copy()
    b['bm'] = b.equity / b.market_cap
    b = b[b.groupby('trade_date').bm.rank(pct=True, ascending=False) <= 0.2].copy()   # cheapest quintile
    rev, rev_p = _first(b, ['rev1', 'rev2', 'rev3']), _first(b, ['rev1_prev', 'rev2_prev', 'rev3_prev'])
    cogs, cogs_p = _first(b, ['cogs1', 'cogs2', 'cogs3']), _first(b, ['cogs1_prev', 'cogs2_prev', 'cogs3_prev'])
    gm, gm_p = b.gp.fillna(rev - cogs) / rev, b.gp_prev.fillna(rev_p - cogs_p) / rev_p
    lev = _first(b, ['ltd_nc', 'ltd']).fillna(0) / b.assets
    lev_p = _first(b, ['ltd_nc_prev', 'ltd_prev']).fillna(0) / b.assets_prev
    roa, roa_p = b.ni / b.assets, b.ni_prev / b.assets_prev
    cr, cr_p = b.ca / b.cl, b.ca_prev / b.cl_prev
    turn, turn_p = rev / b.assets, rev_p / b.assets_prev
    pairs = {'f_roa': (roa, roa * 0), 'f_cfo': (b.cfo, b.cfo * 0), 'f_droa': (roa, roa_p), 'f_accrual': (b.cfo, b.ni),
             'f_lev': (-lev, -lev_p), 'f_liq': (cr, cr_p), 'f_eq': (-b.shares, -b.shares_prev), 'f_gm': (gm, gm_p),
             'f_turn': (turn, turn_p)}
    sig = pd.DataFrame({k: np.where(x.notna() & y.notna(), (x > y).astype(float), np.nan) for k, (x, y) in pairs.items()},
                       index=b.index)
    sig['f_lev'] = np.where(lev.notna() & lev_p.notna() & (lev == 0) & (lev_p == 0), 1.0, sig.f_lev)
    sig['f_eq'] = np.where(b.shares.notna() & b.shares_prev.notna() & (b.shares == b.shares_prev), 1.0, sig.f_eq)
    b['signals'] = sig.notna().sum(axis=1)
    b['points'] = sig.sum(axis=1)
    # F-score on 9: points scaled to the signals computable from the filing (at least MIN_SIGNALS of 9)
    b['fscore'] = np.round(9 * b.points / b.signals.where(b.signals > 0))
    b = b[b.signals >= PIOTROSKI_MIN_SIGNALS]
    b = pd.concat([b, sig.loc[b.index]], axis=1)
    b = b[b.fscore >= spec['min_fscore']].copy()
    b['metric'] = b.fscore + b.groupby('trade_date').bm.rank(pct=True) * 0.999   # F first, then cheaper first
    return b[['trade_date', 'symbol', 'issuer', 'close', 'market_cap', 'metric', 'fscore', 'points', 'signals', 'bm']
             ].reset_index(drop=True)


def djia_members(date) -> list[str]:
    """Dow 30 on a date from the committed spells file (reference/djia_components.csv, sourced there)."""
    t = djia_spells()
    d = pd.Timestamp(date)
    return list(t[(t.start <= d) & (t.end.isna() | (d < t.end))].symbol)


def djia_spells() -> pd.DataFrame:
    t = pd.read_csv(DJIA_CSV, comment='#')
    t['start'], t['end'] = pd.to_datetime(t.start), pd.to_datetime(t.end)
    return t


def _screen_dogs(dates, spec) -> pd.DataFrame:
    """Dogs of the Dow (Michael O'Higgins, 'Beating the Dow', 1991): the Dow 30 members with the highest trailing
    12-month dividend yield. Yield = ordinary cash dividends with ex-dates in the 365 days to the signal date, each
    put on the signal date's share basis (x close_adj / close on its ex-date), over the signal date's close_adj."""
    rows = [{'trade_date': pd.Timestamp(d), 'symbol': s} for d in dates for s in djia_members(d)]
    m = pd.DataFrame(rows)
    out = data.q(f"""
        WITH px AS (SELECT symbol, trade_date, close, close_adj FROM lake.prices_adjusted
                    WHERE symbol IN ({sql_strs(m.symbol.unique())}) AND trade_date >= DATE '{(min(dates) - pd.Timedelta(days=400)).date()}'),
        dv AS (SELECT m.trade_date, m.symbol, sum(v.amount * p.close_adj / p.close) AS div_adj
               FROM m JOIN lake.dividends_clean v ON v.symbol = m.symbol
                AND v.ex_date > m.trade_date::DATE - 365 AND v.ex_date <= m.trade_date::DATE
               JOIN px p ON p.symbol = v.symbol AND p.trade_date = (SELECT max(trade_date) FROM px x
                                                                   WHERE x.symbol = v.symbol AND x.trade_date <= v.ex_date)
               WHERE v.status = 'applied' AND v.event_type = 'cash_dividend' AND v.dividend_type = 'ordinary'
               GROUP BY ALL)
        SELECT m.trade_date, m.symbol, coalesce(sm.issuer_cik, m.symbol) AS issuer, s.close, coalesce(dv.div_adj, 0) / s.close_adj AS metric
        FROM m JOIN px s ON s.symbol = m.symbol AND s.trade_date = m.trade_date::DATE
        LEFT JOIN dv ON dv.trade_date = m.trade_date AND dv.symbol = m.symbol
        LEFT JOIN (SELECT symbol, issuer_cik FROM lake.security_master) sm ON sm.symbol = m.symbol""", m=m)
    out['trade_date'] = pd.to_datetime(out.trade_date)
    return out


def screen(spec: dict, dates) -> pd.DataFrame:
    """Every eligible candidate on each signal date, ranked: trade_date, symbol, close, metric, rank (1 = top)."""
    spec = coerce(spec)
    dates = sorted({pd.Timestamp(d) for d in dates})
    key = ('universe_screen', spec['screen'], spec['lookback'], spec['min_option_volume'], tuple(dates)) + (
        (spec['hold_days'], spec['latency']) if spec['screen'] == 'insider_clusters' else ()) + (
        (spec['base_n'], spec['min_fscore'], spec['min_price'], tuple(spec['exclude'])) if spec['screen'] in FAMOUS else ())

    def load():
        f = {'top_market_cap': _screen_cap, 'top_dollar_volume': _screen_dollar_volume,
             'optionable_liquid': _screen_options, 'insider_clusters': _screen_insider,
             'momentum': _screen_momentum, 'low_volatility': _screen_lowvol, 'magic_formula': _screen_magic,
             'piotroski': _screen_piotroski, 'dogs_of_dow': _screen_dogs}[spec['screen']]
        return f(dates, spec)
    out = data._gmemoized(key, load).copy()
    out = out[(out.close >= spec['min_price']) & ~out.symbol.isin(spec['exclude'])]
    out = out.sort_values(['trade_date', 'metric', 'symbol'], ascending=[True, False, True], kind='stable')
    out['rank'] = out.groupby('trade_date').cumcount() + 1
    return out.reset_index(drop=True)


# ------------------------------------------------------------------------------------------- the universe

class Universe:
    """Members per period, the union of symbols, per-session targets for the Sleeve and the payload log."""

    def __init__(self, spec: dict, periods: list[dict], warnings: list[str]):
        self.spec, self.periods, self.warnings = spec, periods, warnings
        self.symbols = list(dict.fromkeys(s for p in periods for s in p['members']))
        self.cuts: list[dict] = []      # reused-ticker segment cuts (_cut_segments), for the payload log

    def members_on(self, d) -> list[str]:
        d = pd.Timestamp(d)
        cur = []
        for p in self.periods:
            if p['date'] <= d:
                cur = p['members']
            else:
                break
        return cur

    def period_on(self, d) -> dict | None:
        """The reconstitution period session d falls in (None before the first)."""
        d = pd.Timestamp(d)
        cur = None
        for p in self.periods:
            if p['date'] <= d:
                cur = p
            else:
                break
        return cur

    def bp_split_on(self, d, syms, mode: str) -> dict:
        """bp_split shares on session d over the CURRENT members among the overlay's symbols: 'equal' = 1/n,
        'weight' = the period's target weights renormalized over them. Non-members get nothing (absent)."""
        p = self.period_on(d)
        if p is None:
            return {}
        cur = [s for s in syms if s in set(p['members'])]
        if not cur:
            return {}
        w = p['weights']
        tot = sum(w.get(s, 0.0) for s in cur)
        if mode == 'weight' and tot > 0:
            return {s: w.get(s, 0.0) / tot for s in cur}
        return {s: 1.0 / len(cur) for s in cur}

    def overlay_symbols(self, since) -> list[str]:
        """Members of every period still running on or after `since` (the overlay's first option session)."""
        since = pd.Timestamp(since)
        out = []
        for i, p in enumerate(self.periods):
            nxt = self.periods[i + 1]['date'] if i + 1 < len(self.periods) else pd.Timestamp.max
            if nxt > since:
                out += p['members']
        return list(dict.fromkeys(out))

    def attach(self, sleeve, leverage: float) -> None:
        """Hook the Sleeve: target weights per reconstitution session, the extra scheduled rebalances, delisting
        values. Sessions are the Sleeve's own `days`."""
        idx = {pd.Timestamp(d): i for i, d in enumerate(sleeve.days)}
        cols = {s: j for j, s in enumerate(sleeve.syms)}
        sleeve.targets = {}
        for p in self.periods:
            i = idx.get(p['date'])
            if i is None:
                continue
            t = np.zeros(len(sleeve.syms))
            for s, w in p['weights'].items():
                t[cols[s]] = leverage * w
            sleeve.targets[i] = t
            if i > 0:
                sleeve.scheduled.add(i)
        if 0 in sleeve.targets:
            sleeve.target = sleeve.targets[0]
        sleeve.universe = self
        self._cut_segments(sleeve)
        if self.spec['delisting_returns']:
            # the terminal value (cash + ratio x acquirer close) against the sleeve's last raw close: the lake's
            # last_trade_date can be a session later than the last traded bar the sleeve keeps (ATVI: 10-13 vs 10-12)
            for s, (value, kind, last, term) in delisting_values(sleeve.syms).items():
                j = cols[s]
                k = int(sleeve.dead_at[j])
                ls = sleeve.last[j]
                if k < 1 or ls is None or pd.isna(ls) or sleeve.raw is None:
                    continue
                ls = pd.Timestamp(ls)
                raw = float(sleeve.raw[k - 1, j])
                if ls <= last <= ls + pd.Timedelta(days=10) and term <= ls + pd.Timedelta(days=30) and raw > 0:
                    sleeve.term_ret[j] = value / raw - 1
                    sleeve.term_kind[j] = kind

    def _cut_segments(self, sleeve) -> None:
        """Reused tickers: a member picked in a segment that is not the symbol's last one stops trading at that
        segment's end (its later bars are another company's), so the Sleeve sells it there (at the delisting value
        when the lake has the terminal event) instead of carrying it into the other company's prices. The symbol's
        column then stays dead: picks of it in a later segment are not bought (warned)."""
        sg = segments()
        if not len(sg) or sleeve.raw is None:
            return
        sg = sg[sg.symbol.isin(set(sleeve.syms)) & ~sg.is_latest]
        darr = np.array(sleeve.days, dtype='datetime64[ns]')
        for s, g in sg.groupby('symbol'):
            picked = [p['signal_date'] for p in self.periods if s in p['members']]
            cut = [r.valid_to for r in g.sort_values('segment').itertuples()
                   if any(r.valid_from <= d <= r.valid_to for d in picked)]
            if not cut:
                continue
            j = sleeve.syms.index(s)
            end = pd.Timestamp(cut[0])
            k = int(np.searchsorted(darr, np.datetime64(end), side='right'))
            if k >= len(sleeve.days) or (sleeve.dead_at[j] >= 0 and sleeve.dead_at[j] <= k):
                continue
            sleeve.last[j], sleeve.dead_at[j] = end, k
            later = [d for d in picked if d > end]
            self.cuts.append({'symbol': s, 'segment_end': end.strftime('%Y-%m-%d'),
                              'sold_on': pd.Timestamp(sleeve.days[k]).strftime('%Y-%m-%d'),
                              'later_periods': len(later)})
            if later:
                self.warnings.append(f'universe: {s} is a reused ticker: sold when its {end.date()} segment ended; '
                                     f'not bought again for the later issuer ({len(later)} period(s) from '
                                     f'{min(later).date()})')

    def filter_picks(self, picks: pd.DataFrame, skipped: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Overlay entries only on the members of the period the entry date falls in."""
        if picks is None or not len(picks) or 'symbol' not in picks:
            return picks, skipped
        dcol = 'entry_date' if 'entry_date' in picks else 'date'
        keep = np.array([s in set(self.members_on(d)) for d, s in zip(picks[dcol], picks['symbol'])], bool)
        if keep.all():
            return picks, skipped
        out = picks[~keep][[dcol, 'symbol']].drop_duplicates()
        sk = pd.DataFrame({'date': out[dcol].to_numpy(), 'symbol': out.symbol.to_numpy(),
                           'reason': [f'{s}: not in the universe on this date' for s in out.symbol]})
        return picks[keep].reset_index(drop=True), pd.concat([skipped, sk], ignore_index=True)

    def log(self) -> dict:
        """The payload's `universe` block: the spec, and per reconstitution its members, weights, adds and drops."""
        rows = []
        for p in self.periods:
            rows.append({'date': p['date'].strftime('%Y-%m-%d'), 'signal_date': p['signal_date'].strftime('%Y-%m-%d'),
                         'members': p['members'], 'weights': {k: round(v, 6) for k, v in p['weights'].items()},
                         'adds': p['adds'], 'drops': p['drops'],
                         'metric': {k: (None if v is None or not math.isfinite(v) else float(v))
                                    for k, v in p['metric'].items()},
                         'cap_source': p.get('cap_source', {})})
        return {'spec': self.spec, 'label': label(self.spec), 'symbols': self.symbols, 'periods': rows,
                'reconstitutions': len(rows), 'turnover_names': sum(len(r['adds']) for r in rows[1:]),
                'warnings': self.warnings, 'segment_cuts': self.cuts}


def delisting_values(symbols) -> dict:
    """{symbol: (terminal_value per share, kind, last_trade_date, terminal_date)} from lake.delisting_returns
    (priced, applied events)."""
    syms = tuple(sorted(set(symbols)))
    if not syms:
        return {}

    def load():
        r = data.q(f"""SELECT symbol, terminal_value, kind, last_trade_date, terminal_date FROM lake.delisting_returns
                       WHERE symbol IN ({sql_strs(syms)}) AND terminal_value IS NOT NULL
                         AND last_trade_date IS NOT NULL AND status = 'applied'""")
        return {s: (float(v), k, pd.Timestamp(d), pd.Timestamp(t)) for s, v, k, d, t in
                zip(r.symbol, r.terminal_value, r.kind, r.last_trade_date, r.terminal_date)}
    return data._gmemoized(('delisting_values', syms), load)


def schedule(spec: dict, start, end) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """(reconstitution session, signal session = the one before) for the first session in [start, end] and the
    first session of every later period."""
    s = data.sessions()
    days = s[(s.trade_date >= pd.Timestamp(start)) & (s.trade_date <= pd.Timestamp(end))]
    if not len(days):
        return []
    per = {'weekly': 'W', 'monthly': 'M', 'quarterly': 'Q', 'yearly': 'Y'}[spec['rebalance']]
    first = ~days.trade_date.dt.to_period(per).duplicated()
    first.iloc[0] = True
    pick = days[first.to_numpy()]
    return list(zip(pick.trade_date, pick.prev_session))


def build(spec: dict, start, end) -> Universe:
    spec = coerce(spec)
    sched = schedule(spec, start, end)
    if not sched:
        raise ValueError(f'universe: no sessions between {start} and {end}')
    warns = []
    sig = []
    for d, p in sched:
        q = p
        if q < pd.Timestamp(DATA_START) <= d:
            q = pd.Timestamp(DATA_START)      # the lake's first priced session screens on its own close
            warns.append(f'universe: lake prices start {DATA_START}; the {d.date()} universe uses that '
                         "session's close (one session of look-ahead)")
        sig.append(q)
    ranked = screen(spec, sig)
    by = {d: g for d, g in ranked.groupby('trade_date')}
    cap_tab = caps(sig) if spec['weighting'] == 'cap' or spec['screen'] == 'top_market_cap' else None
    periods, prev, held_class, no_cap, short = [], [], {}, {}, []
    last_px = data.securities().set_index('symbol').last_price_date
    for (d, _), q in zip(sched, sig):
        g = by.get(q)
        top = g.head(spec['n']).copy() if g is not None else pd.DataFrame(columns=['symbol', 'issuer', 'metric'])
        # one share class per issuer, and the one already held stays (GOOG/GOOGL swap the top spot on a few cents)
        inc = [held_class.get(i) for i in top.issuer]
        top['symbol'] = [h if h and h != s and pd.Timestamp(last_px.get(h) or pd.NaT) >= q else s
                         for s, h in zip(top.symbol, inc)]
        held_class = dict(zip(top.issuer, top.symbol))
        mem = list(top.symbol)
        if len(mem) < spec['n'] and spec['screen'] == 'insider_clusters':
            short.append(len(mem))      # clusters come and go: one summary warning below, not one per period
        elif len(mem) < spec['n']:
            warns.append(f"universe: {d.date()}: only {len(mem)} of {spec['n']} names pass the "
                         f"{spec['screen']} screen on {q.date()}" + (' (option volume starts 2024-02-01)'
                                                                      if spec['screen'] == 'optionable_liquid' else ''))
        w = {s: 1.0 / len(mem) for s in mem} if mem else {}
        srcs = {}
        if cap_tab is not None and mem:
            c = cap_tab[(cap_tab.trade_date == q) & cap_tab.symbol.isin(mem)].set_index('symbol')
            srcs = {s: c.cap_source.get(s) for s in mem if s in c.index and c.cap_source.get(s) != 'valuation_daily'}
            if spec['weighting'] == 'cap':
                # EXCLUDE_SYMBOLS' SEC counts can't be priced against one class (BRK.B shows $0.2B): no cap
                cv = {s: float(c.market_cap.get(s)) if s in c.index and c.market_cap.get(s) == c.market_cap.get(s)
                      and s not in EXCLUDE_SYMBOLS else math.nan for s in mem}
                have = [v for v in cv.values() if v > 0]
                for s_, v in cv.items():
                    if not v > 0:       # no market cap (V, 20-F filers, new listings): the median member's
                        no_cap[s_] = no_cap.get(s_, 0) + 1
                        cv[s_] = float(np.median(have)) if have else 1.0
                tot = sum(cv.values())
                w = {s_: v / tot for s_, v in cv.items()}
        periods.append({'date': pd.Timestamp(d), 'signal_date': pd.Timestamp(q), 'members': mem, 'weights': w,
                        'adds': [s for s in mem if s not in prev], 'drops': [s for s in prev if s not in mem],
                        'metric': dict(zip(top.symbol, top.metric.astype(float))), 'cap_source': srcs})
        prev = mem
    if short:
        warns.append(f"universe: {len(short)} of {len(periods)} periods held fewer than {spec['n']} insider cluster "
                     f"names (fewest {min(short)}, median {int(np.median(short))}); empty periods hold cash")
    if no_cap:
        warns.append('universe: cap weights: no market cap for ' + ', '.join(
            f'{s} ({n} period{"s" if n > 1 else ""})' for s, n in sorted(no_cap.items(), key=lambda x: -x[1]))
            + ': weighted at the median member cap')
    return Universe(spec, periods, warns)


def resolve(pc):
    """(PortfolioConfig with holdings = every member over the run, at equal weights, Universe). The weights only
    mark the symbols as holdings; the Sleeve's targets come from Universe.attach()."""
    uni = build(pc.universe, pc.start, pc.end)
    syms = uni.symbols
    if not syms:
        raise ValueError('universe: no member passed the screen on any reconstitution date')
    return replace(pc, holdings=[{'symbol': s, 'weight': 1.0 / len(syms)} for s in syms]), uni


def preview_pc(pc, as_of=None):
    """PortfolioConfig holding the universe as of `as_of` (default: the end), for portfolio.preview()."""
    d = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp(pc.end)
    s = data.sessions()
    d = s.trade_date[s.trade_date <= d].max()
    uni = build(pc.universe, d, d)
    p = uni.periods[-1]
    return replace(pc, holdings=[{'symbol': k, 'weight': v} for k, v in p['weights'].items()])


def filter_warnings(uni: Universe, warns: list[str]) -> list[str]:
    """Drop the fixed-holdings warnings that every universe member would raise (no price before the start, stopped
    trading) and add the universe's own."""
    syms = set(uni.symbols)
    keep = [w for w in warns if not any(w.startswith(f'{s} has no price before') or
                                        w.startswith(f'{s} stopped trading after') for s in syms)]
    return keep + uni.warnings


# ------------------------------------------------------------------------------------------- audit

def audit(date, top: int = 40) -> dict:
    """Data check on one screen date: the `top` names by 30-day dollar volume (stocks) that valuation_daily gives no
    market cap, whether the fallback fills them, and every cap above SANITY_CAP before and after the screen's
    exclusions."""
    d = pd.Timestamp(date)
    v = caps([d])
    dv = data.q(f"""
        SELECT p.symbol, avg(p.close * p.volume) AS adv FROM lake.prices p
        WHERE p.trade_date BETWEEN DATE '{(d - pd.Timedelta(days=ADV_DAYS)).date()}' AND DATE '{d.date()}'
        GROUP BY 1 ORDER BY adv DESC LIMIT {top * 3}""")
    sm = data.q(f"SELECT symbol, quote_type FROM lake.security_master WHERE symbol IN ({sql_strs(dv.symbol)})")
    dv = dv.merge(sm, on='symbol', how='left')
    dv = dv[~dv.quote_type.isin(FUND_TYPES)].head(top)
    raw = data.q(f"""SELECT symbol, market_cap FROM lake.valuation_daily WHERE trade_date = DATE '{d.date()}'
                     AND symbol IN ({sql_strs(dv.symbol)})""").set_index('symbol').market_cap
    vv = v[v.trade_date == d].set_index('symbol')
    nulls = [{'symbol': s, 'adv': float(a), 'valuation_daily': None,
              'fallback': (float(vv.market_cap[s]) if s in vv.index and vv.market_cap[s] > 0 else None),
              'source': vv.cap_source.get(s) if s in vv.index else None}
             for s, a in zip(dv.symbol, dv.adv) if not (raw.get(s, math.nan) > 0)]
    big_raw = vv[vv.market_cap > SANITY_CAP][['market_cap', 'cap_source']]
    scr = screen({'screen': 'top_market_cap', 'n': 10, 'min_price': 0}, [d])
    big_scr = scr[scr.market_cap > SANITY_CAP][['symbol', 'market_cap']]
    return {'date': f'{d.date()}', 'top_dollar_volume_without_cap': nulls,
            'caps_above_4T_raw': [{'symbol': s, 'market_cap': float(c), 'source': src}
                                  for s, c, src in zip(big_raw.index, big_raw.market_cap, big_raw.cap_source)],
            'caps_above_4T_after_exclusions': big_scr.to_dict('records'),
            'top10': scr.head(10)[['symbol', 'market_cap', 'cap_source']].to_dict('records')}
