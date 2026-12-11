"""Canonical corporate events: the one schema every source's corporate actions are normalized into.

Bronze: lake.actions (Alpaca records, full JSON payload) and lake.yahoo_actions (Yahoo Ticker.actions as returned).
Silver: lake.silver.events_alpaca and lake.silver.events_yfinance share lake.EVENT_DDL. scripts/derive.py rebuilds
both from bronze (build_silver_events), AS PAID on that day's share basis (Yahoo's split-adjusted dividends are
converted back). The pure Python adapters here define the rules; alpaca_sql / yahoo_sql are the same adapters in
DuckDB SQL, which the build runs set-based. Rows breaking a contracts.py reject rule are left out.
Gold: scripts/derive.py then resolves silver against prices into lake.corporate_events (resolve_events.py).

Row conventions (all adapters):
  share_ratio    new shares per old share: 10 = 10-for-1, 0.05 = 1-for-20, 1.05 = 5% stock dividend
  cash_amount    dollars (currency) per share, as paid
  other_symbol   spun-off company, acquirer, new ticker (name change) or rights symbol
  other_ratio    shares of other_symbol received per share of symbol
  terminal_cash  cash per share received when the symbol stops trading (cash merger, redemption, worthless = 0)
  flags          comma-separated, sorted: foreign, special, return_of_capital, ratio_type_mismatch,
                 self_merger (Alpaca merger of a symbol into itself; a split when the ratio is not 1),
                 self_merger_cash (such a split also paid cash, kept in cash_amount),
                 yahoo_price_factor (a Yahoo 'split' whose ratio is not a clean p:q: spin-off or foreign stock dividend)
  known_at       earliest time the event was knowable (point-in-time): Alpaca declared_date, else process_date;
                 Yahoo ex_date (its history is retrospective)
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any


# Every event_type a source adapter may emit. contracts.py rejects anything else from silver.
EVENT_TYPES = (
    'split', 'reverse_split', 'stock_dividend', 'unit_split',            # share-count changes
    'cash_dividend', 'special_dividend', 'capital_gain', 'return_of_capital',  # cash distributions
    'spin_off', 'rights',                                                # distributions of other securities
    'cash_merger', 'stock_merger', 'stock_cash_merger', 'worthless',     # terminal events
    'redemption', 'partial_call', 'reorganization', 'name_change',
)
SPLIT_TYPES = ('split', 'reverse_split', 'stock_dividend')
CASH_TYPES = ('cash_dividend', 'special_dividend', 'capital_gain', 'return_of_capital')
TERMINAL_TYPES = ('cash_merger', 'stock_merger', 'stock_cash_merger', 'worthless', 'redemption')

# corporate_events.confidence, strongest first; corporate_events.status
CONFIDENCE = ('override', 'confirmed', 'source_only', 'inferred_high', 'conflict', 'no_move', 'inferred_low', 'outlier')
STATUS = ('applied', 'flagged', 'suppressed')
# factor_kind: which prices_adjusted factor an applied event feeds
FACTOR_KINDS = ('split', 'dividend', 'distribution')


# ---------------------------------------------------------------------------------------------------------------
# Source adapters: pure functions (no I/O) from source records to canonical rows in lake.fields('events_*') order.

import json
from functools import lru_cache

if TYPE_CHECKING:
    from datetime import datetime
    from stock_lake.core.lake import Lake


@lru_cache(maxsize=None)
def _columns():
    from stock_lake.core.lake import fields  # lazy: lake may import this module (via contracts)
    return tuple(fields('silver.events_alpaca'))


def _row(d: dict[str, Any]):
    return tuple(d.get(c) for c in _columns())


def _num(v: Any):
    """Float or None; '' / None / non-numeric / NaN -> None."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f or f in (float('inf'), float('-inf')) else f


def _ratio(num: Any, den: Any):
    """num / den, or None when either is missing or den is zero."""
    n, d = _num(num), _num(den)
    return None if n is None or not d else n / d


def _text(v: Any):
    return v.strip() or None if isinstance(v, str) else v


def _sym(v: Any):
    """Ticker as the rest of the lake writes it: upper case, Yahoo's class dash as a dot (BRK-B -> BRK.B)."""
    v = _text(v)
    return v.upper().replace('-', '.') if isinstance(v, str) else v


def _flags(*names: str | None):
    out = sorted({n for n in names if n})
    return ','.join(out) or None


# Alpaca corporate-action group key -> default event_type (splits re-derive theirs from the ratio)
ALPACA_TYPES = {
    'cash_dividends': 'cash_dividend', 'capital_gains_distributions': 'capital_gain',
    'forward_splits': 'split', 'reverse_splits': 'reverse_split', 'stock_dividends': 'stock_dividend',
    'unit_splits': 'unit_split', 'spin_offs': 'spin_off', 'rights_distributions': 'rights',
    'cash_mergers': 'cash_merger', 'stock_mergers': 'stock_merger', 'stock_and_cash_mergers': 'stock_cash_merger',
    'worthless_removals': 'worthless', 'name_changes': 'name_change', 'redemptions': 'redemption',
    'partial_calls': 'partial_call', 'reorganizations': 'reorganization',
}


SELF_MERGER_KINDS = ('cash_mergers', 'stock_mergers', 'stock_and_cash_mergers')


def _self_merger(e: dict[str, Any], flags: list[str]):
    """Alpaca books some recapitalizations and reverse splits as a merger of a symbol into itself (new CUSIP, same
    ticker): SIRI 2024-09-10 1:10, AZN 2026-02-02 1:2, CLBK 2026-07-21 2.2:1, QGEN 2026-01-08 0.95 + cash. Prices
    confirm the ratio, so a ratio away from 1 becomes a split / reverse_split (share_ratio = acquirer_rate /
    acquiree_rate), not a terminal event. One row per source id: any cash stays in cash_amount (and the payload),
    flagged 'self_merger_cash' (resolution raises an info issue; the cash is not applied as a dividend). A ratio of
    ~1 (or none: cash_mergers) keeps the merger type, flagged 'self_merger'."""
    flags.append('self_merger')
    ratio = e.get('other_ratio')
    if ratio is None or ratio <= 0 or abs(ratio - 1) <= 0.001:
        if ratio is not None:
            e['share_ratio'] = ratio
        return
    cash = e.pop('terminal_cash', None)
    e.update(event_type='split' if ratio > 1 else 'reverse_split', share_ratio=ratio, other_symbol=None,
             other_ratio=None)
    if cash:
        e['cash_amount'] = cash
        flags.append('self_merger_cash')


def alpaca_event(r: Any, now: datetime | None):
    """One Alpaca corporate-action record (with 'type' = its group key) -> one canonical row dict."""
    kind = r.get('type')
    e = {'event_type': ALPACA_TYPES.get(kind, kind), 'symbol': _text(r.get('symbol'))}
    flags = []
    if kind == 'cash_dividends':
        special, roc = bool(r.get('special')), r.get('sub_type') == 'return_of_capital'
        e['event_type'] = 'return_of_capital' if roc else 'special_dividend' if special else 'cash_dividend'
        e['cash_amount'] = _num(r.get('rate'))
        e['currency'] = _text(r.get('currency'))  # Alpaca sends none: NULL means USD
        flags += ['foreign' if r.get('foreign') else None, 'special' if special else None,
                  'return_of_capital' if roc else None]
        if r.get('sub_type') and not roc:
            flags.append(str(r['sub_type']))
    elif kind == 'capital_gains_distributions':
        parts = [x for x in (_num(r.get('long_term_rate')), _num(r.get('short_term_rate'))) if x is not None]
        e['cash_amount'] = sum(parts) if parts else None
    elif kind in ('forward_splits', 'reverse_splits'):
        ratio = _ratio(r.get('new_rate'), r.get('old_rate'))
        e['share_ratio'] = ratio
        if ratio is not None:
            e['event_type'] = 'split' if ratio > 1 else 'reverse_split' if ratio < 1 else ALPACA_TYPES[kind]
            if e['event_type'] != ALPACA_TYPES[kind] or ratio == 1:
                flags.append('ratio_type_mismatch')
        new_symbol = _text(r.get('new_symbol'))
        if new_symbol and new_symbol != e['symbol']:
            e['other_symbol'] = new_symbol
    elif kind == 'stock_dividends':
        rate = _num(r.get('rate'))  # already new shares per old share (1.05 = 5%)
        if rate is not None and 0 < rate < 1:
            rate += 1
            flags.append('rate_as_fraction')
        e['share_ratio'] = rate
    elif kind == 'unit_splits':
        e['symbol'] = _text(r.get('old_symbol'))
        e['other_symbol'] = _text(r.get('new_symbol'))
        e['other_ratio'] = _ratio(r.get('new_rate'), r.get('old_rate'))
    elif kind == 'spin_offs':
        e['symbol'] = _text(r.get('source_symbol'))
        e['other_symbol'] = _text(r.get('new_symbol'))
        e['other_ratio'] = _ratio(r.get('new_rate'), r.get('source_rate'))
    elif kind == 'rights_distributions':
        e['symbol'] = _text(r.get('source_symbol'))
        e['other_symbol'] = _text(r.get('new_symbol'))
        e['other_ratio'] = _num(r.get('rate'))
    elif kind == 'cash_mergers':
        e['symbol'] = _text(r.get('acquiree_symbol'))
        e['other_symbol'] = _text(r.get('acquirer_symbol'))
        e['terminal_cash'] = _num(r.get('rate'))
        e['currency'] = _text(r.get('currency'))
    elif kind in ('stock_mergers', 'stock_and_cash_mergers'):
        e['symbol'] = _text(r.get('acquiree_symbol'))
        e['other_symbol'] = _text(r.get('acquirer_symbol'))
        e['other_ratio'] = _ratio(r.get('acquirer_rate'), r.get('acquiree_rate'))
        if kind == 'stock_and_cash_mergers':
            # cash per OLD share, not per acquiree_rate shares: QGEN 2025-01-29 (36 -> 35 shares + $1.26) paid
            # ~$280M on ~222M shares, and the price moved like (P - 1.26) x 36/35, not P x 36/35
            e['terminal_cash'] = _num(r.get('cash_rate'))
    elif kind == 'worthless_removals':
        e['terminal_cash'] = 0.0
    elif kind == 'name_changes':
        e['symbol'] = _text(r.get('old_symbol'))
        e['other_symbol'] = _text(r.get('new_symbol'))
        if _text(r.get('old_cusip')) != _text(r.get('new_cusip')):
            flags.append('cusip_changed')
    elif kind == 'redemptions':
        e['terminal_cash'] = _num(r.get('rate'))
    elif kind == 'partial_calls':
        e['cash_amount'] = _num(r.get('price'))
    elif kind == 'reorganizations':
        moves = [m for m in (r.get('stock_movements') or []) if isinstance(m, dict)]
        if moves:
            e['other_symbol'] = _text(moves[0].get('symbol'))
            e['other_ratio'] = _ratio(moves[0].get('new_rate'), moves[0].get('source_rate'))
        e['terminal_cash'] = _num(r.get('cash_rate'))
    # unknown kinds keep event_type = the raw group key; silver leaves them out (contracts: event_type_unknown)
    if kind in SELF_MERGER_KINDS and e.get('symbol') and _sym(e['symbol']) == _sym(e.get('other_symbol')):
        _self_merger(e, flags)

    for field in ('ex_date', 'effective_date', 'process_date'):
        if _text(r.get(field)):
            e['ex_date'], e['ex_date_source'] = r[field], field
            break
    declared = _text(r.get('declaration_date')) or _text(r.get('declared_date'))
    process = _text(r.get('process_date'))
    e.update(source='alpaca', source_id=_text(str(r['id'])) if r.get('id') is not None else None,
             declared_date=declared, record_date=_text(r.get('record_date')),
             payable_date=_text(r.get('payable_date')), process_date=process,
             known_at=declared or process, flags=_flags(*flags),
             payload=json.dumps(r, sort_keys=True, default=str), retrieved_at=now)
    for col in ('symbol', 'other_symbol'):
        e[col] = _sym(e.get(col))
    if e.get('currency'):
        e['currency'] = e['currency'].upper()
    return e


def alpaca_events(records: Iterable[dict[str, Any]], now: datetime | None):
    """collectors.flatten_actions(body) records -> silver.events_alpaca rows. Records without an id are skipped."""
    return [_row(alpaca_event(r, now)) for r in records if r.get('id')]


def rows_from_actions_table(rows: Iterable[tuple[Any, ...]], now: datetime | None = None):
    """lake.actions rows (action_id, symbol, action_type, process_date, payload, retrieved_at) ->
    silver.events_alpaca rows. The payload is the full Alpaca record; its 'type' wins over action_type. retrieved_at is kept unless
    `now` is given."""
    out = []
    for action_id, _symbol, action_type, _process, payload, retrieved_at in rows:
        record = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
        record.setdefault('id', action_id)
        if not record.get('type'):
            record['type'] = action_type
        out.append(_row(alpaca_event(record, now or retrieved_at)))
    return out


# yfinance Ticker.actions column -> bronze yahoo_actions.action_type (collectors.yahoo_action_rows writes these).
# Funds rarely get a 'Capital Gains' column: yfinance drops it when every value is 0, and Yahoo folds most fund
# distributions (December capital gains included) into 'Dividends'.
YAHOO_ACTION_TYPES = {'Dividends': 'dividend', 'Stock Splits': 'split', 'Capital Gains': 'capital_gain'}


def clean_split_ratio(ratio: Any, tol: float = 0.001):
    """True when `ratio` reads as a share split: p/q (forward) or q/p (reverse) with q <= 10 and p <= 100 (any k:1
    or 1:k when q = 1), p != q, within `tol`. 2, 3, 1.5, 1.25, 4, 10, 0.125 and 0.05 are clean; GE's 1.04 / 1.281 /
    1.253 (spin-offs) and TSM's 1.23 / 1.005 (Taiwan stock dividends) are not. The tolerance is 0.1%, not 0.5%:
    Yahoo stores real ratios to ~6 decimals (4:3 = 1.333333), and at 0.5% 1.281 would pass as 9/7 and 1.253 as 5/4."""
    r = _num(ratio)
    if r is None or r <= 0:
        return False
    x = r if r >= 1 else 1 / r
    for q in range(1, 11):
        p = round(x * q)
        if p > q and (p <= 100 or q == 1) and abs(p / (q * x) - 1) <= tol:
            return True
    return False


def _as_paid(amount: float, factor: float):
    """Yahoo's adjusted amount x the later split factor, rounded to the precision it really has. Yahoo keeps 6
    decimals of the ADJUSTED amount, so the product's noise grows with the factor: GE's 2021 $0.08 is stored as
    0.049841 and comes back as 0.07999944 (factor 1.281 x 1.253). Round to 6 decimals, one fewer per power of 10
    in the factor (0.08 here; 6 decimals when the factor is <= 1), never below 2."""
    import math
    digits = 6 - max(0, math.ceil(math.log10(factor))) if factor > 1 else 6
    return round(amount * factor, max(2, digits))


def yahoo_events_from_rows(symbol: str, rows: Iterable[tuple[Any, Any, Any]], now: datetime | None):
    """Bronze yahoo_actions rows (action_date, action_type, value) of ONE symbol -> silver.events_yfinance rows.

    action_type is 'dividend', 'split' or 'capital_gain'; value is as Yahoo returns it (0 = no event). Yahoo's cash
    amounts are adjusted for every later split, so each is multiplied back by the product of the split ratios
    dated strictly after its ex-date (one response holds both, so they share a basis).

    Yahoo also books spin-offs (GE 2023-01-04: 1.281) and foreign stock dividends (TSM 1999-2009: 1.23, 1.005) as
    'Stock Splits' with a non-integer ratio. Those are price-adjustment factors, not share-count changes. They still
    divide the earlier cash amounts back to as paid (Yahoo applied them to its adjusted cash, so undoing them is
    right), and the split row is still emitted, flagged 'yahoo_price_factor' (see clean_split_ratio): resolution
    never applies one as a share split on its own."""
    sym = _sym(symbol)
    by = {}
    for d, kind, v in rows:
        v = _num(v)
        if v is not None and v > 0:
            by[(str(d)[:10], kind)] = v
    days = sorted({d for d, _ in by})
    splits = [(d, by[(d, 'split')]) for d in days if (d, 'split') in by]
    out = []

    def emit(day: str, event_type: str, raw: dict[str, Any], **cols: Any):
        out.append(_row(dict(cols, source='yfinance', source_id=f'{sym}:{event_type}:{day}', symbol=sym,
                             event_type=event_type, ex_date=day, ex_date_source='ex_date', known_at=day,
                             payload=json.dumps(raw, sort_keys=True), retrieved_at=now)))

    for day in days:
        ratio = by.get((day, 'split'))
        if ratio:
            emit(day, 'split' if ratio > 1 else 'reverse_split', {'yahoo_split': ratio}, share_ratio=ratio,
                 flags=None if clean_split_ratio(ratio) else 'yahoo_price_factor')
        factor = 1.0
        for split_day, r in splits:
            if split_day > day:
                factor *= r
        for kind, event_type in (('dividend', 'cash_dividend'), ('capital_gain', 'capital_gain')):
            amount = by.get((day, kind))
            if amount:
                emit(day, event_type, {'yahoo_amount': amount, 'split_factor': factor},
                     cash_amount=_as_paid(amount, factor))
    return out


def yahoo_events(symbol: str, frame: Any, now: datetime | None):
    """yfinance Ticker(symbol).actions frame -> silver.events_yfinance rows (see yahoo_events_from_rows).

    The frame has a tz-aware DatetimeIndex (America/New_York midnight) and columns 'Dividends', 'Stock Splits'
    and sometimes 'Capital Gains'; 0 means no event that day."""
    if frame is None or getattr(frame, 'empty', True):
        return []
    rows = [(idx.date() if hasattr(idx, 'date') else idx, kind, v)
            for col, kind in YAHOO_ACTION_TYPES.items() if col in frame.columns for idx, v in frame[col].items()]
    return yahoo_events_from_rows(symbol, rows, now)


# ---------------------------------------------------------------------------------------------------------------
# The same adapters in DuckDB SQL, set-based over all of bronze. scripts/derive.py builds silver with these; the
# Python adapters above stay the reference (tests use them, and lake_docs names them). The SQL reproduces them
# column for column: on the full prod bronze of 2026-11-09 (389,855 actions, 429,111 yahoo_actions) no row differed
# on any column. silver.events_alpaca.payload is bronze's payload text as stored (id and type merged in when
# missing), not re-serialized with json.dumps(record, sort_keys=True): the same JSON, and on prod the same text too,
# but a key order Alpaca changes would show here and not in the Python adapter. Changing a rule? Change both, then
# diff them on bronze (row counts per event_type, every column).

# Payload keys the Alpaca adapter reads, extracted as text in one parse per row (column j_<key>) ...
ALPACA_KEYS = ('id', 'type', 'symbol', 'ex_date', 'effective_date', 'process_date', 'declaration_date',
               'declared_date', 'record_date', 'payable_date', 'rate', 'currency', 'special', 'foreign', 'sub_type',
               'long_term_rate', 'short_term_rate', 'new_rate', 'old_rate', 'new_symbol', 'old_symbol',
               'source_symbol', 'source_rate', 'acquiree_symbol', 'acquirer_symbol', 'acquiree_rate',
               'acquirer_rate', 'cash_rate', 'old_cusip', 'new_cusip', 'price')
# ... and the ones whose JSON type matters (Python truthiness, setdefault), as json_type (column t_<key>)
ALPACA_TYPED_KEYS = ('id', 'type', 'special', 'foreign', 'sub_type')

# TEMP macros the two SELECTs use; build_silver_events creates them on the lake connection.
SQL_MACROS = [
    # _text: str.strip(), '' -> NULL
    "CREATE OR REPLACE TEMP MACRO ev_text(x) AS "
    "nullif(trim(x, ' ' || chr(9) || chr(10) || chr(11) || chr(12) || chr(13)), '')",
    # _sym: upper case, Yahoo's class dash as a dot
    "CREATE OR REPLACE TEMP MACRO ev_sym(x) AS upper(replace(ev_text(x), '-', '.'))",
    # _num: a number or numeric text; booleans, NaN, inf and anything else -> NULL
    'CREATE OR REPLACE TEMP MACRO ev_num(x) AS CASE WHEN isfinite(TRY_CAST(x AS DOUBLE)) THEN TRY_CAST(x AS DOUBLE) END',
    # _ratio: NULL when either is missing or the denominator is 0
    'CREATE OR REPLACE TEMP MACRO ev_ratio(n, d) AS CASE WHEN coalesce(ev_num(d), 0) <> 0 THEN ev_num(n) / ev_num(d) END',
    # Python bool() of a JSON value, from its json_type t and its text s
    """CREATE OR REPLACE TEMP MACRO ev_truthy(t, s) AS coalesce(CASE t WHEN 'BOOLEAN' THEN s = 'true'
         WHEN 'VARCHAR' THEN s <> '' WHEN 'ARRAY' THEN s <> '[]' WHEN 'OBJECT' THEN s <> '{}' WHEN 'NULL' THEN false
         ELSE TRY_CAST(s AS DOUBLE) <> 0 END, false)""",
    # lake.typed_batch: DATE is str(v)[:10] as an ISO date; a naive ISO timestamp is UTC; DOUBLE inf -> NULL
    'CREATE OR REPLACE TEMP MACRO ev_date(x) AS TRY_CAST(left(x, 10) AS DATE)',
    r"""CREATE OR REPLACE TEMP MACRO ev_ts(x) AS CASE WHEN length(x) > 10 AND regexp_matches(x, '(Z|[+-]\d\d:?\d\d)$')
         THEN TRY_CAST(x AS TIMESTAMPTZ) ELSE TRY_CAST(x AS TIMESTAMP) AT TIME ZONE 'UTC' END""",
    'CREATE OR REPLACE TEMP MACRO ev_finite(x) AS CASE WHEN isfinite(x) THEN x END',
    # clean_split_ratio: p/q or q/p with q <= 10 and p <= 100 (any k:1), p != q, within 0.1% (Python round = half-even)
    """CREATE OR REPLACE TEMP MACRO ev_clean_split(r) AS coalesce(r > 0 AND len(list_filter(
         list_transform(range(1, 11), lambda q: {'q': q, 'x': CASE WHEN r >= 1 THEN r ELSE 1 / r END,
                                                 'p': round_even(q * CASE WHEN r >= 1 THEN r ELSE 1 / r END, 0)}),
         lambda c: c.p > c.q AND (c.p <= 100 OR c.q = 1) AND abs(c.p / (c.q * c.x) - 1) <= 0.001)) > 0, false)""",
    # _as_paid: amount x factor, rounded like Python's round() (correctly rounded, half-even; printf does the same)
    """CREATE OR REPLACE TEMP MACRO ev_as_paid(amount, factor) AS CAST(printf('%.' || greatest(2,
         CASE WHEN factor > 1 THEN 6 - greatest(0, ceil(log10(factor))) ELSE 6 END)::INTEGER || 'f', amount * factor)
         AS DOUBLE)""",
]

_MERGERS = "('cash_mergers', 'stock_mergers', 'stock_and_cash_mergers')"
_SPLITS = "('forward_splits', 'reverse_splits')"


def alpaca_sql(src: str = 'lake.main.actions'):
    """SELECT of silver.events_alpaca rows (lake.fields order, plus `untypable`: a value typed_batch could not store)
    from bronze actions `src`: rows_from_actions_table + alpaca_event, set-based. Needs SQL_MACROS."""
    paths = ', '.join(f"'$.\"{k}\"'" for k in ALPACA_KEYS)
    tpaths = ', '.join(f"'$.\"{k}\"'" for k in ALPACA_TYPED_KEYS)
    cols = ', '.join([f's[{i}] AS j_{k}' for i, k in enumerate(ALPACA_KEYS, 1)]
                     + [f'jt[{i}] AS t_{k}' for i, k in enumerate(ALPACA_TYPED_KEYS, 1)])
    default_type = 'CASE kind ' + ' '.join(f"WHEN '{k}' THEN '{v}'" for k, v in ALPACA_TYPES.items()) + ' ELSE kind END'
    return f"""
    WITH a AS (
      SELECT action_id, action_type, payload, retrieved_at, {cols}
      FROM (SELECT *, json_extract_string(payload, [{paths}]) AS s, json_type(payload, [{tpaths}]) AS jt FROM {src})),
    k AS (  -- rows_from_actions_table: the record's 'type' wins over action_type; 'id' defaults to action_id
      SELECT *, CASE WHEN ev_truthy(t_type, j_type) THEN j_type ELSE action_type END AS kind,
        CASE WHEN t_id IS NULL THEN ev_text(action_id) WHEN t_id <> 'NULL' THEN ev_text(j_id) END AS source_id,
        CASE WHEN t_id IS NOT NULL AND ev_truthy(t_type, j_type) THEN payload
             ELSE json_merge_patch(json_merge_patch(coalesce(payload, '{{}}'),
                    CASE WHEN t_id IS NULL THEN json_object('id', action_id) ELSE '{{}}' END),
                    CASE WHEN ev_truthy(t_type, j_type) THEN '{{}}' ELSE json_object('type', action_type) END)::VARCHAR
        END AS payload_out,
        ev_truthy(t_special, j_special) AS special,
        coalesce(t_sub_type = 'VARCHAR' AND j_sub_type = 'return_of_capital', false) AS roc,
        coalesce(ev_text(j_declaration_date), ev_text(j_declared_date)) AS declared,
        ev_text(j_process_date) AS process,
        CASE WHEN ev_text(j_ex_date) IS NOT NULL THEN 'ex_date' WHEN ev_text(j_effective_date) IS NOT NULL
             THEN 'effective_date' WHEN ev_text(j_process_date) IS NOT NULL THEN 'process_date' END AS ex_source
      FROM a),
    e AS (  -- alpaca_event, per kind
      SELECT *,
        CASE WHEN kind IN ('unit_splits', 'name_changes') THEN ev_text(j_old_symbol)
             WHEN kind IN ('spin_offs', 'rights_distributions') THEN ev_text(j_source_symbol)
             WHEN kind IN {_MERGERS} THEN ev_text(j_acquiree_symbol) ELSE ev_text(j_symbol) END AS sym0,
        CASE WHEN kind = 'reorganizations' THEN list_filter(json_extract(payload, '$.stock_movements[*]'),
                                                            lambda m: json_type(m) = 'OBJECT')[1] END AS move,
        CASE WHEN kind IN {_SPLITS} THEN ev_ratio(j_new_rate, j_old_rate) END AS split_ratio,
        CASE WHEN kind = 'stock_dividends' THEN ev_num(j_rate) END AS sd_rate,
        CASE ex_source WHEN 'ex_date' THEN j_ex_date WHEN 'effective_date' THEN j_effective_date
                       WHEN 'process_date' THEN j_process_date END AS ex_raw
      FROM k),
    f AS (
      SELECT *,
        CASE kind
          WHEN 'cash_dividends' THEN CASE WHEN roc THEN 'return_of_capital' WHEN special THEN 'special_dividend'
                                          ELSE 'cash_dividend' END
          WHEN 'forward_splits' THEN CASE WHEN split_ratio < 1 THEN 'reverse_split' ELSE 'split' END
          WHEN 'reverse_splits' THEN CASE WHEN split_ratio > 1 THEN 'split' ELSE 'reverse_split' END
          ELSE {default_type} END AS type0,
        CASE kind WHEN 'cash_dividends' THEN ev_num(j_rate) WHEN 'partial_calls' THEN ev_num(j_price)
          WHEN 'capital_gains_distributions' THEN
            CASE WHEN ev_num(j_long_term_rate) IS NOT NULL OR ev_num(j_short_term_rate) IS NOT NULL
                 THEN coalesce(ev_num(j_long_term_rate), 0) + coalesce(ev_num(j_short_term_rate), 0) END
        END AS cash0,
        CASE WHEN kind IN {_SPLITS} THEN split_ratio
             WHEN kind = 'stock_dividends' THEN CASE WHEN sd_rate > 0 AND sd_rate < 1 THEN sd_rate + 1 ELSE sd_rate END
        END AS share0,
        CASE WHEN kind IN ('cash_dividends', 'cash_mergers') THEN upper(ev_text(j_currency)) END AS currency,
        CASE WHEN kind IN {_SPLITS} THEN CASE WHEN ev_text(j_new_symbol) IS DISTINCT FROM ev_text(j_symbol)
                                              THEN ev_text(j_new_symbol) END
             WHEN kind IN ('unit_splits', 'spin_offs', 'rights_distributions', 'name_changes') THEN ev_text(j_new_symbol)
             WHEN kind IN {_MERGERS} THEN ev_text(j_acquirer_symbol)
             WHEN kind = 'reorganizations' THEN ev_text(move->>'symbol') END AS other0,
        CASE kind WHEN 'unit_splits' THEN ev_ratio(j_new_rate, j_old_rate)
          WHEN 'spin_offs' THEN ev_ratio(j_new_rate, j_source_rate)
          WHEN 'rights_distributions' THEN ev_num(j_rate)
          WHEN 'stock_mergers' THEN ev_ratio(j_acquirer_rate, j_acquiree_rate)
          WHEN 'stock_and_cash_mergers' THEN ev_ratio(j_acquirer_rate, j_acquiree_rate)
          WHEN 'reorganizations' THEN ev_ratio(move->>'new_rate', move->>'source_rate') END AS oratio0,
        CASE kind WHEN 'cash_mergers' THEN ev_num(j_rate) WHEN 'stock_and_cash_mergers' THEN ev_num(j_cash_rate)
          WHEN 'worthless_removals' THEN 0.0::DOUBLE WHEN 'redemptions' THEN ev_num(j_rate)
          WHEN 'reorganizations' THEN ev_num(j_cash_rate) END AS term0
      FROM e),
    g AS (  -- _self_merger: a merger of a symbol into itself; a ratio away from 1 makes it a split
      SELECT *, kind IN {_MERGERS} AND sym0 IS NOT NULL AND coalesce(ev_sym(sym0) = ev_sym(other0), false) AS self_merger,
        kind IN {_MERGERS} AND sym0 IS NOT NULL AND coalesce(ev_sym(sym0) = ev_sym(other0), false)
          AND coalesce(oratio0 > 0 AND abs(oratio0 - 1) > 0.001, false) AS self_split
      FROM f),
    h AS (
      SELECT *, self_split AND coalesce(term0, 0) <> 0 AS self_cash,
        ev_date(ex_raw) AS ex_date, ev_date(declared) AS declared_date, ev_date(ev_text(j_record_date)) AS record_date,
        ev_date(ev_text(j_payable_date)) AS payable_date, ev_date(process) AS process_date,
        ev_ts(coalesce(declared, process)) AS known_at
      FROM g)
    SELECT source_id, 'alpaca' AS source, ev_sym(sym0) AS symbol,
      CASE WHEN self_split THEN CASE WHEN oratio0 > 1 THEN 'split' ELSE 'reverse_split' END ELSE type0 END AS event_type,
      ex_date, ex_source AS ex_date_source,
      ev_finite(CASE WHEN self_merger AND oratio0 IS NOT NULL THEN oratio0 ELSE share0 END) AS share_ratio,
      ev_finite(CASE WHEN self_cash THEN term0 ELSE cash0 END) AS cash_amount,
      currency,
      nullif(array_to_string(list_sort(list_distinct(list_filter([
          CASE WHEN kind = 'cash_dividends' AND ev_truthy(t_foreign, j_foreign) THEN 'foreign' END,
          CASE WHEN kind = 'cash_dividends' AND special THEN 'special' END,
          CASE WHEN kind = 'cash_dividends' AND roc THEN 'return_of_capital' END,
          CASE WHEN kind = 'cash_dividends' AND ev_truthy(t_sub_type, j_sub_type) AND NOT roc THEN j_sub_type END,
          CASE WHEN kind IN {_SPLITS} AND split_ratio IS NOT NULL AND (split_ratio = 1
                    OR type0 <> CASE kind WHEN 'forward_splits' THEN 'split' ELSE 'reverse_split' END)
               THEN 'ratio_type_mismatch' END,
          CASE WHEN kind = 'stock_dividends' AND sd_rate > 0 AND sd_rate < 1 THEN 'rate_as_fraction' END,
          CASE WHEN kind = 'name_changes' AND ev_text(j_old_cusip) IS DISTINCT FROM ev_text(j_new_cusip)
               THEN 'cusip_changed' END,
          CASE WHEN self_merger THEN 'self_merger' END,
          CASE WHEN self_cash THEN 'self_merger_cash' END], lambda x: x <> ''))), ','), '') AS flags,
      CASE WHEN NOT self_split THEN ev_sym(other0) END AS other_symbol,
      ev_finite(CASE WHEN NOT self_split THEN oratio0 END) AS other_ratio,
      ev_finite(CASE WHEN NOT self_split THEN term0 END) AS terminal_cash,
      declared_date, record_date, payable_date, process_date, known_at, payload_out AS payload, retrieved_at,
      (ex_raw IS NOT NULL AND ex_date IS NULL) OR (declared IS NOT NULL AND declared_date IS NULL)
        OR (ev_text(j_record_date) IS NOT NULL AND record_date IS NULL)
        OR (ev_text(j_payable_date) IS NOT NULL AND payable_date IS NULL)
        OR (process IS NOT NULL AND process_date IS NULL)
        OR (coalesce(declared, process) IS NOT NULL AND known_at IS NULL) AS untypable
    FROM h"""


def yahoo_sql(src: str = 'lake.main.yahoo_actions'):
    """SELECT of silver.events_yfinance rows (lake.fields order, plus `untypable`) from bronze yahoo_actions `src`:
    yahoo_events_from_rows per symbol, set-based. Each cash amount x the product of that symbol's split ratios dated
    strictly after it, multiplied in date order from 1.0 as the Python loop does (so the floats match bit for bit).
    Needs SQL_MACROS."""
    return f"""
    WITH y AS (
      SELECT symbol AS raw_symbol, action_date AS d, action_type AS kind, value AS v,
        max(retrieved_at) OVER (PARTITION BY symbol) AS latest_at  -- the symbol's latest retrieval, every row counted
      FROM {src} WHERE symbol IS NOT NULL),
    e AS (SELECT * FROM y WHERE isfinite(v) AND v > 0 AND kind IN ('split', 'dividend', 'capital_gain')),
    sp AS (SELECT raw_symbol, list({{'d': d, 'r': v}} ORDER BY d) AS splits FROM e WHERE kind = 'split' GROUP BY 1),
    ev AS (
      SELECT e.*, ev_sym(raw_symbol) AS sym,
        CASE kind WHEN 'split' THEN CASE WHEN v > 1 THEN 'split' ELSE 'reverse_split' END
                  WHEN 'dividend' THEN 'cash_dividend' ELSE 'capital_gain' END AS event_type,
        CASE WHEN kind <> 'split' THEN coalesce(list_reduce(list_transform(list_filter(sp.splits, lambda s: s.d > e.d),
                                                                           lambda s: s.r),
                                                            lambda a, b: a * b, 1.0::DOUBLE), 1.0::DOUBLE) END AS factor
      FROM e LEFT JOIN sp USING (raw_symbol))
    SELECT coalesce(sym, 'None') || ':' || event_type || ':' || d::VARCHAR AS source_id, 'yfinance' AS source,
      sym AS symbol, event_type, d AS ex_date, 'ex_date' AS ex_date_source,
      CASE WHEN kind = 'split' THEN v END AS share_ratio,
      CASE WHEN kind <> 'split' THEN ev_as_paid(v, factor) END AS cash_amount,
      NULL::VARCHAR AS currency,
      CASE WHEN kind = 'split' AND NOT ev_clean_split(v) THEN 'yahoo_price_factor' END AS flags,
      NULL::VARCHAR AS other_symbol, NULL::DOUBLE AS other_ratio, NULL::DOUBLE AS terminal_cash,
      NULL::DATE AS declared_date, NULL::DATE AS record_date, NULL::DATE AS payable_date, NULL::DATE AS process_date,
      d::TIMESTAMP AT TIME ZONE 'UTC' AS known_at,
      CASE WHEN kind = 'split' THEN '{{"yahoo_split": ' || v::VARCHAR || '}}'
           ELSE '{{"split_factor": ' || factor::VARCHAR || ', "yahoo_amount": ' || v::VARCHAR || '}}' END AS payload,
      latest_at AS retrieved_at, false AS untypable
    FROM ev"""


# ---------------------------------------------------------------------------------------------------------------
# Silver build: bronze -> silver.events_* (scripts/derive.py). Each table is one full replace in a transaction;
# rows breaking a contracts.py reject rule for the table are left out and counted (data_issues: bronze_excluded).

def _replace(lake: Any, table: str, select: str, rejects: dict[str, int], log: Callable[..., Any]):
    """Full replace of lake.<table> with the rows of `select` (alpaca_sql / yahoo_sql), minus rows with an
    untypable value or breaking a contract reject rule (both counted in `rejects`)."""
    from stock_lake.core import contracts
    from stock_lake.gold.resolve_events import rebuild
    name = 'silver_rows_' + table.split('.')[-1]
    lake.db.execute(f'CREATE OR REPLACE TEMP TABLE {name} AS {select}')
    try:
        bad = lake.db.execute(f'SELECT count(*) FROM {name} WHERE untypable').fetchone()[0]
        if bad:
            rejects['untypable'] = bad
        if contracts.rules(table):
            for rule, n in lake.db.execute(f'SELECT unnest({contracts.broken_rules(table)}) AS rule, count(*) '
                                           f'FROM {name} AS t WHERE NOT untypable GROUP BY 1').fetchall():
                rejects[rule] = rejects.get(rule, 0) + n
        # one row per source_id, deterministically: the latest retrieved_at, then the payload
        sql = (f'SELECT * EXCLUDE (untypable) FROM {name} AS t WHERE NOT untypable AND NOT {contracts.any_broken(table)} '
               'QUALIFY row_number() OVER (PARTITION BY source_id '
               'ORDER BY retrieved_at DESC NULLS LAST, payload DESC NULLS LAST) = 1')
        return rebuild(lake, table, sql, log)
    finally:
        lake.db.execute(f'DROP TABLE IF EXISTS {name}')


def build_silver_events(lake: Lake, chunk: Any = None, log: Callable[..., Any] = print):
    """Rebuild lake.silver.events_alpaca from bronze lake.actions and lake.silver.events_yfinance from bronze
    lake.yahoo_actions, in SQL (alpaca_sql, yahoo_sql). Returns {table: {'rows': n, 'seconds': s, 'rejects':
    {rule: n}}}. `chunk` is unused (the old Python path fetched bronze in chunks)."""
    import time
    for m in SQL_MACROS:
        lake.db.execute(m)
    out = {}
    for table, select in (('silver.events_alpaca', alpaca_sql()), ('silver.events_yfinance', yahoo_sql())):
        t, rejects = time.time(), {}
        n = _replace(lake, table, select, rejects, log)
        out[table] = {'rows': n, 'seconds': round(time.time() - t, 1), 'rejects': rejects}
    for table, r in out.items():
        if r['rejects']:
            log(f"  {table}: left out {sum(r['rejects'].values()):,} rows {r['rejects']}")
    return out
