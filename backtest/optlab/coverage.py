"""Data-coverage warnings for a backtest run (docs/DEBUGGING.md §4w): does the option data the run reads cover its
window? Warnings only; the run always goes ahead.

The source follows the config: quotes 'optionsdx' reads lake.optionsdx_spx_quotes (per quote_series: 'am' needs an
AM-settled row that session, 'pm' a PM one), no quotes reads the trades in lake.option_bars_clean for the ticker's
roots. 'dolthub' (lake.dolthub_option_quotes) and 'alpaca' (lake.options_eod, indicative feed) are described here
too, so a future quote mode inherits the coverage check and its source caveat ('source' warning).

Per run, against the run's sessions (the engine's daily rows, or lake.sessions with an underlying close between
start and end):
  - sessions with any usable row for the underlying and source (one aggregate query per source and ticker, memoized
    per process for data.MEMO_TTL so a source that is still loading shows new days within 15 min);
  - the source's first and last date;
  - every run of more than GAP_SESSIONS window sessions without data;
  - after the run, how often the target delta/DTE matched: entries opened / (entries opened + selection skips for
    want of a contract: no expiry in the DTE window, delta miss, no wing strike, no bid).

Warnings, as {kind, source, message, ...}:
  coverage  some window sessions have no data (missing, pct_missing, first, last, window_start, window_end)
  gap       a run of > GAP_SESSIONS sessions without data inside the window (start, end, sessions); at most
            MAX_GAPS listed, the rest folded into one
  match     the target matched on < MATCH_MIN of the attempted entries (matched, attempted, rate, top_reason)
  source    the source itself is a caveat (DoltHub's thin chains, Alpaca's indicative quotes)
The API puts them in the run JSON as `data_warnings`, the CLI prints a `WARNING: data coverage` block, the web app a
banner on the run result."""
from __future__ import annotations

import re

import pandas as pd

from . import data

GAP_SESSIONS = 5          # a run of more than this many sessions without data is a gap
MAX_GAPS = 8
MATCH_MIN = 0.90          # warn when fewer attempted entries than this found their target contract
MATCH_SKIPS = re.compile(r'^(no expiry in the DTE window|closest [CP] \|delta\||no [CP] wing strike|no bid)')

SOURCES = {
    'bars': {'label': '{t} option bars (trades)', 'noun': 'option bars', 'table': 'lake.option_bars_clean',
             'note': None},
    'optionsdx': {'label': 'SPX quotes (OptionsDX)', 'noun': 'quotes', 'table': 'lake.optionsdx_spx_quotes',
                  'note': None},
    'dolthub': {'label': '{t} quotes (DoltHub)', 'noun': 'quotes', 'table': 'lake.dolthub_option_quotes',
                'note': 'DoltHub chains are thin: about 3 expiries x 11 strikes near spot a day, so far-OTM or '
                        '45-DTE targets are often missing; early dates are every other session.'},
    'alpaca': {'label': '{t} snapshots (Alpaca, indicative)', 'noun': 'snapshots', 'table': 'lake.options_eod',
               'note': 'Alpaca indicative quotes, not OPRA NBBO: a 15:30 ET snapshot whose bid/ask can be wider or '
                       'staler than the real market.'},
}


def _roots_filter(ticker: str, col: str = 'contract') -> str:
    roots = data.INDEX_ROOTS.get(ticker, [ticker.replace('.', '').replace('-', '')])
    return '(' + ' OR '.join(f"({col} >= '{r}0' AND {col} < '{r}:')" for r in roots) + ')'


def _dates_sql(source: str, ticker: str, series: str) -> str:
    """One aggregate query: the sessions with at least one usable row of `source` for `ticker`."""
    if source == 'optionsdx':
        cond = {'am': "settlement_inferred = 'AM'", 'pm': "settlement_inferred = 'PM'"}.get(series, 'true')
        return (f'SELECT quote_date AS d FROM lake.optionsdx_spx_quotes WHERE bid IS NOT NULL AND ask > 0 '
                f'GROUP BY 1 HAVING bool_or({cond})')
    if source == 'dolthub':
        return (f"SELECT quote_date AS d FROM lake.dolthub_option_quotes WHERE symbol = '{ticker}' "
                'AND bid IS NOT NULL AND ask > 0 GROUP BY 1')
    if source == 'alpaca':
        return (f'SELECT session_date AS d FROM lake.options_eod WHERE {_roots_filter(ticker)} '
                'AND bid IS NOT NULL AND ask > 0 GROUP BY 1')
    return (f'SELECT session_date AS d FROM lake.option_bars_clean WHERE {data.contract_filter(ticker)} '
            'AND NOT is_adjusted AND close > 0 GROUP BY 1')


def available(source: str, ticker: str, series: str = 'both') -> pd.DatetimeIndex:
    """Sorted sessions with usable data (memoized per process for data.MEMO_TTL)."""
    if source not in SOURCES:
        raise ValueError(f'unknown source {source!r}')
    if not data.TICKER_RE.match(ticker or ''):
        raise ValueError(f'bad ticker {ticker!r}')
    key = ('coverage', source, ticker, series if source == 'optionsdx' else '')
    return data._gmemoized(key, lambda: pd.DatetimeIndex(sorted(pd.to_datetime(
        data.q(_dates_sql(source, ticker, series)).d))))


def source_of(cfg) -> str:
    return getattr(cfg, 'quotes', None) or 'bars'


def label(source: str, ticker: str) -> str:
    return SOURCES[source]['label'].format(t=ticker)


def window(cfg, days=None) -> pd.DatetimeIndex:
    """The run's sessions: `days` (the engine's daily index) when given, else lake.sessions in [start, end] up to
    the last session before today."""
    if days is not None:
        return pd.DatetimeIndex(sorted(pd.to_datetime(pd.Index(days))))
    s = data.sessions().trade_date
    lo, hi = pd.Timestamp(cfg.start), min(pd.Timestamp(cfg.end), pd.Timestamp.now().normalize() - pd.Timedelta(days=1))
    return pd.DatetimeIndex(s[(s >= lo) & (s <= hi)])


def _gaps(win: pd.DatetimeIndex, missing) -> list[tuple[pd.Timestamp, pd.Timestamp, int]]:
    out, i, n = [], 0, len(win)
    while i < n:
        if missing[i]:
            j = i
            while j + 1 < n and missing[j + 1]:
                j += 1
            if j - i + 1 > GAP_SESSIONS:
                out.append((win[i], win[j], j - i + 1))
            i = j + 1
        else:
            i += 1
    return out


def _d(x) -> str:
    return f'{pd.Timestamp(x):%Y-%m-%d}'


def check(cfg, days=None, res=None) -> list[dict]:
    """The data warnings for one options config (an options run or a portfolio's single-ticker overlay). `days`: the
    run's sessions (default: lake.sessions in the window); `res`: the engine Result, for the match rate."""
    src, t = source_of(cfg), cfg.ticker
    if src not in SOURCES:
        return []
    meta = SOURCES[src]
    lab, noun = label(src, t), meta['noun']
    out = []
    if meta['note']:
        out.append({'kind': 'source', 'source': src, 'message': f'{lab}: {meta["note"]}'})
    win = window(cfg, days)
    if not len(win):
        return out
    have = available(src, t, getattr(cfg, 'quote_series', 'both'))
    missing = ~win.isin(have)
    nmiss = int(missing.sum())
    first, last = (have[0], have[-1]) if len(have) else (None, None)
    ws, we = win[0], win[-1]
    if nmiss:
        if first is None:
            span = f'{lab}: none in the lake'
            where = f'your window {_d(ws)}..{_d(we)}'
        else:
            span = f'{lab} cover {_d(first)}..{_d(last)}'
            edges = ([f'starts {_d(ws)}'] if ws < first else []) + ([f'ends {_d(we)}'] if we > last else [])
            where = 'your window ' + (' and '.join(edges) if edges else f'{_d(ws)}..{_d(we)}')
        out.append({'kind': 'coverage', 'source': src, 'ticker': t,
                    'message': f'{span}; {where}: {nmiss:,} sessions ({nmiss / len(win):.0%}) have no {noun}. '
                               'No new positions are opened there.',
                    'first': None if first is None else _d(first), 'last': None if last is None else _d(last),
                    'window_start': _d(ws), 'window_end': _d(we), 'window_sessions': len(win),
                    'missing': nmiss, 'pct_missing': round(nmiss / len(win), 4)})
        gaps = _gaps(win, missing)
        for a, b, n in gaps[:MAX_GAPS]:
            why = (', before the source starts' if first is not None and b < first else
                   ', after the source ends' if last is not None and a > last else '')
            out.append({'kind': 'gap', 'source': src, 'ticker': t, 'start': _d(a), 'end': _d(b), 'sessions': n,
                        'message': f'{lab}: no {noun} {_d(a)}..{_d(b)} ({n} sessions{why}).'})
        if len(gaps) > MAX_GAPS:
            rest = gaps[MAX_GAPS:]
            out.append({'kind': 'gap', 'source': src, 'ticker': t, 'start': _d(rest[0][0]), 'end': _d(rest[-1][1]),
                        'sessions': sum(n for *_, n in rest),
                        'message': f'{lab}: {len(rest)} more gaps of > {GAP_SESSIONS} sessions '
                                   f'({sum(n for *_, n in rest)} sessions) {_d(rest[0][0])}..{_d(rest[-1][1])}.'})
    m = match_rate(res)
    if m and m['rate'] < MATCH_MIN:
        out.append({'kind': 'match', 'source': src, 'ticker': t, **m,
                    'message': f"{lab}: the target delta/DTE matched on {m['matched']} of {m['attempted']} "
                               f"attempted entries ({m['rate']:.0%}); most common miss: {m['top_reason']}."})
    return out


def match_rate(res) -> dict | None:
    """Entries opened vs selection skips for want of a contract (MATCH_SKIPS), from the run's events."""
    ev = getattr(res, 'events', None)
    if ev is None or not len(ev):
        return None
    opened = int((ev.type == 'entry').sum())
    sk = ev[ev.type.isin(['entry skipped', 're-entry skipped'])].detail.astype(str)
    miss = sk[sk.str.match(MATCH_SKIPS)]
    attempted = opened + len(miss)
    if not attempted:
        return None
    top = miss.str.replace(r'[+-]?\d[\d.,]*', '#', regex=True).value_counts()
    return {'matched': opened, 'attempted': attempted, 'rate': round(opened / attempted, 4),
            'top_reason': (miss[miss.str.replace(r'[+-]?\d[\d.,]*', '#', regex=True) == top.index[0]].iloc[0]
                           if len(top) else None)}


def safe_check(cfg, days=None, res=None) -> list[dict]:
    """check() that never fails a run: a lake error becomes one 'error' warning."""
    try:
        return check(cfg, days, res)
    except Exception as e:  # noqa: BLE001 - coverage is advisory
        return [{'kind': 'error', 'source': source_of(cfg), 'message': f'data coverage check failed: {e}'}]


def text_block(warnings: list[dict]) -> list[str]:
    """The CLI's `WARNING: data coverage` block (empty when there is nothing to say)."""
    if not warnings:
        return []
    return ['  WARNING: data coverage'] + [f"    - {w['message']}" for w in warnings]
