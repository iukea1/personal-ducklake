"""Gold lake.sp500_membership: point-in-time S&P 500 membership spells, rebuilt in full by scripts/derive.py.

Inputs: the newest snapshot (as_of) of lake.silver.sp500_constituents and lake.silver.sp500_changes (stage sp500,
Wikipedia). The walk starts from today's members and goes back through the changes, newest first: past an
"X added, Y removed on D" row, X stops being a member (its spell starts on D) and Y becomes one (a spell that ends on
D). A member never seen added keeps start_date NULL: it joined before the first recorded change, and nothing is
guessed. Wikipedia's change list is thin before about 2010 (0 rows for 2001-2002, 8 for 2008), so spells that
reach back there are only as good as that list.

Tickers change (FB -> META) and get reused (DOW: Dow Chemical until 2017, Dow Inc since 2019). Every (ticker, date,
company name) of the list is resolved by ticker_history.resolve() (the module, not the view of that name) to the
issuer CIK on that date and the lake symbol its prices are stored under: lake symbol, SEC ticker maps, cik_lineage,
then the company name against SEC's current and former names; cik_method records which. A change is matched to an
open spell by ticker or prices symbol first, then by CIK. Rows that cannot be matched are counted (walk stats) and
noted on the spell, never dropped silently.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import time
from datetime import date

from stock_lake.gold import ticker_history

if TYPE_CHECKING:
    import duckdb

TABLE = 'sp500_membership'
COLUMNS = ('symbol', 'prices_symbol', 'cik', 'name', 'start_date', 'end_date', 'start_known', 'start_reason',
           'end_reason', 'wiki_added_date', 'in_lake', 'note', 'as_of', 'derived_at', 'cik_method')
MIN_ROWS = 480  # fewer spells than today's members = a bad snapshot; refuse the build
ADDED_DATE_DAYS = 7  # an unlinked add may match the one current member whose 'Date added' is this close
# walk() links an add to an open spell by CIK when no ticker matches. Off, it sees no resolved CIKs and its spells
# are exactly those of the symbol-only walk (PR #44); on, Tesoro's 2007 add (TSO) closes Andeavor's 2018 removal
# (ANDV) and 4 'end unknown' adds go away (see docs/ETL.md 7.7 sp500_membership).
MATCH_BY_CIK = True  # on since PR #48 (2026-11-29): 902 -> 898 spells, every change checked as a fix


def walk(members: Sequence[Mapping[Any, Any]], changes: Sequence[Mapping[Any, Any]], resolve: Callable[[Any, Any], Any] | None = None, added_days: int = ADDED_DATE_DAYS):
    """members: dicts (symbol, name, cik, added_date); changes: dicts (change_date, added_symbol, added_name,
    removed_symbol, removed_name, reason); resolve(ticker, day) -> (prices_symbol, cik) or None.
    Returns (spells, stats). A spell is a dict with symbol, prices_symbol, cik, name, start_date (None = before the
    first recorded change), end_date (None = current; the removal's effective date, so a member on d means
    start_date <= d < end_date), start_reason, end_reason, wiki_added_date and note.

    An add is matched to an open spell by ticker or prices symbol, else by CIK when exactly one open spell has it
    (share classes share a CIK), else to the one current member that no change ever adds and whose Wikipedia
    'Date added' is within added_days of the change (renames the lake cannot link: PCLN -> BKNG). An add that still matches nothing keeps
    end_date = start_date (a member from that day until an unrecorded removal: never counted) and a note. A
    removal of a ticker that is already a member later (same ticker) closes that later spell with start_date =
    the removal date (a lower bound; start_known false): its re-add is missing from the list, or the ticker was
    reused (AT&T Corp's T before 2005, SBC's after)."""
    resolve = resolve or (lambda t, d: None)
    stats = {'members': len(members), 'changes': len(changes), 'matched_by_symbol': 0, 'matched_by_cik': 0,
             'matched_by_added_date': 0, 'adds_unmatched': 0, 'removes_already_member': 0}
    open_, done = [], []

    def ident(ticker: str, day: Any):
        got = resolve(ticker, day) or (None, None)
        return got[0] or ticker, got[1]

    def spell(symbol: Any, psym: Any, cik: Any, name: Any, start: Any = None, end: Any = None, start_reason: Any = None, end_reason: Any = None, added: Any = None,
              note: Any = None):
        return {'symbol': symbol, 'prices_symbol': psym, 'cik': cik, 'name': name, 'start_date': start,
                'end_date': end, 'start_reason': start_reason, 'end_reason': end_reason, 'wiki_added_date': added,
                'note': note}

    added = set()  # every ticker / prices symbol / CIK the list ever adds: those members wait for their own add
    for c in changes:
        if c.get('added_symbol'):
            psym, cik = ident(c['added_symbol'], c['change_date'])
            added |= {c['added_symbol'], psym, cik} - {None}
    for m in members:
        open_.append(spell(m['symbol'], ident(m['symbol'], None)[0], m.get('cik'), m.get('name'),
                           added=m.get('added_date')))

    def find(ticker: str, day: Any, by_cik: bool):
        psym, cik = ident(ticker, day)
        names = {ticker, psym}
        for s in open_:
            if names & {s['symbol'], s['prices_symbol']}:
                return s, 'matched_by_symbol'
        same = [s for s in open_ if cik and s['cik'] == cik]
        if by_cik and len(same) == 1:
            return same[0], 'matched_by_cik'
        return None, None

    def near(a: Any, b: Any):
        return abs((date.fromisoformat(str(a)) - date.fromisoformat(str(b))).days) <= added_days

    def note(s: dict[str, Any], text: str):
        s['note'] = f"{s['note']}; {text}" if s['note'] else text

    by_day = {}
    for c in changes:
        by_day.setdefault(c['change_date'], []).append(c)
    for day in sorted(by_day, reverse=True):
        adds = [c for c in by_day[day] if c.get('added_symbol')]
        left = []
        for c in adds:  # adds first: before `day` the added names were not members yet
            s, how = find(c['added_symbol'], day, True)
            if s is None:
                left.append(c)
                continue
            stats[how] += 1
            open_.remove(s)
            s['start_date'], s['start_reason'] = day, c.get('reason')
            done.append(s)
        for c in left:
            cands = [s for s in open_ if s['end_date'] is None and s['wiki_added_date'] and near(s['wiki_added_date'], day)
                     and not {s['symbol'], s['prices_symbol'], s['cik']} & added]
            psym, cik = ident(c['added_symbol'], day)
            if len(cands) == 1:
                stats['matched_by_added_date'] += 1
                s = cands[0]
                open_.remove(s)
                s['start_date'], s['start_reason'] = day, c.get('reason')
                note(s, f"added as {c['added_symbol']} (matched by Wikipedia 'Date added')")
                done.append(s)
                continue
            stats['adds_unmatched'] += 1
            done.append(spell(c['added_symbol'], psym, cik, c.get('added_name'), start=day, end=day,
                              start_reason=c.get('reason'),
                              note='end unknown: no later removal or current member matches this add'))
        for c in by_day[day]:
            if not c.get('removed_symbol'):
                continue
            s, _ = find(c['removed_symbol'], day, False)
            if s is not None:  # still a member after this removal: its later re-add is missing from the list
                stats['removes_already_member'] += 1
                open_.remove(s)
                s['start_date'] = day  # a lower bound: it rejoined on or after this removal (start_known false)
                note(s, f'start unknown: rejoined after its removal on {day}; the re-add is not recorded')
                done.append(s)
            psym, cik = ident(c['removed_symbol'], day)
            open_.append(spell(c['removed_symbol'], psym, cik, c.get('removed_name'), end=day,
                               end_reason=c.get('reason')))
    spells = done + open_
    for s in spells:
        s['start_known'] = s['start_date'] is not None and not (s['note'] or '').startswith('start unknown')
    return spells, stats


def members_on(spells: list[dict[str, Any]], day: Any):
    """Symbols that are members on `day` (start_date <= day < end_date; NULL start = before records)."""
    return {s['symbol'] for s in spells
            if (s['start_date'] is None or s['start_date'] <= day) and (s['end_date'] is None or day < s['end_date'])}


LATEST = '(SELECT max(as_of) FROM lake.silver.{t})'


def load_inputs(db: duckdb.DuckDBPyConnection):
    """Newest snapshot of both silver tables (the same as_of: one run loads both). Returns (as_of, members,
    changes); as_of None when the tables are empty or the newest snapshots differ. Changes announced ahead
    (change_date after as_of) are left out: the list does not reflect them yet."""
    a = db.execute(f"SELECT {LATEST.format(t='sp500_constituents')}, {LATEST.format(t='sp500_changes')}").fetchall()[0]
    if a[0] is None or a[0] != a[1]:
        return None, [], []
    as_of = a[0]
    mem = db.execute('SELECT symbol, name, cik, added_date FROM lake.silver.sp500_constituents WHERE as_of = ? '
                     'ORDER BY symbol', [as_of]).fetchall()
    chg = db.execute('SELECT change_date, added_symbol, added_name, removed_symbol, removed_name, reason '
                     'FROM lake.silver.sp500_changes WHERE as_of = ? AND change_date <= as_of ORDER BY row_index', [as_of]).fetchall()
    members = [dict(zip(('symbol', 'name', 'cik', 'added_date'), r)) for r in mem]
    changes = [dict(zip(('change_date', 'added_symbol', 'added_name', 'removed_symbol', 'removed_name', 'reason'), r))
               for r in chg]
    return as_of, members, changes


def lake_resolver(db: duckdb.DuckDBPyConnection, members: Sequence[Mapping[Any, Any]], changes: Sequence[Mapping[Any, Any]]):
    """One ticker_history.resolve() over every (ticker, day, name) of the snapshot: members on day None (today),
    change tickers on their change_date. Returns (resolve, info): resolve(ticker, day) -> (chain symbol, CIK or,
    unless MATCH_BY_CIK, None) for walk(), info[(ticker, day)] -> the full resolve() row. The walk sees the rename
    chain's symbol, never a symbol found through a name-matched CIK: 'Kraft Foods' (KRFT, 2015) name-matches
    Mondelez's former name, and walking it as MDLZ would end Mondelez's spell."""
    names = {}
    for m in members:
        names.setdefault((m['symbol'], None), m.get('name'))
    for c in changes:
        for k, n in (('added_symbol', 'added_name'), ('removed_symbol', 'removed_name')):
            if c.get(k):
                key = (c[k], c['change_date'])
                if names.get(key) is None:
                    names[key] = c.get(n)
    keys = sorted(names, key=lambda k: (k[0], str(k[1] or '')))
    info = {k: r for k, r in zip(keys, ticker_history.resolve(db, [(k[0], k[1], names[k]) for k in keys]))}
    return (lambda ticker, day: ((r := info.get((ticker, day))) and
                                 (r['chain_symbol'], r['cik'] if MATCH_BY_CIK else None))), info


def fill_cik(spells: list[dict[str, Any]], info: Mapping[Any, Mapping[Any, Any]], known: set[str]):
    """After the walk, fill only cik / prices_symbol / cik_method from resolve() of the spell's ticker on its end date
    (today for current members). cik: the list's for current members ('wikipedia'), else resolve()'s; NULL method =
    no CIK. prices_symbol: when the walk's symbol is not a lake security, the one lake symbol of the resolved CIK
    (Ambac ABK -> OSG, Eastman Kodak EK -> KODK)."""
    for s in spells:
        r = info.get((s['symbol'], s['end_date'])) or {}
        if s['end_date'] is None and s['cik'] is not None:
            s['cik_method'] = 'wikipedia'
        else:
            s['cik'], s['cik_method'] = r.get('cik'), r.get('method')
        if s['prices_symbol'] not in known and r.get('prices_symbol'):
            s['prices_symbol'] = r['prices_symbol']


def build(db: duckdb.DuckDBPyConnection, log: Callable[..., Any] = print, dry_run: bool = False):
    """Walk the newest snapshot and replace lake.sp500_membership (unless dry_run). Returns (spells, stats);
    stats is None when there is nothing to build (the table is left as it was)."""
    from stock_lake.core.gold_build import replace
    t0 = time.time()
    snap, members, changes = load_inputs(db)
    if snap is None:
        log(f'{TABLE}: no complete sp500 snapshot in silver, left as it was')
        return [], None
    resolve, info = lake_resolver(db, members, changes)
    spells, stats = walk(members, changes, resolve)
    known = {r[0] for r in db.execute('SELECT symbol FROM lake.security_master').fetchall()}
    fill_cik(spells, info, known)
    # fetchall, not fetchone: DuckDB 2.0 refuses db.register() below while a fetchone() result is still open
    now = db.execute('SELECT now()').fetchall()[0][0]
    for s in spells:
        s['in_lake'] = s['prices_symbol'] in known
        s['as_of'], s['derived_at'] = snap, now
    stats['not_in_lake'] = len({s['prices_symbol'] for s in spells if not s['in_lake']})
    stats['no_cik'] = sum(s['cik'] is None for s in spells)
    for s in spells:
        stats[f"cik_{s['cik_method']}"] = stats.get(f"cik_{s['cik_method']}", 0) + 1
    stats['spells'] = len(spells)
    log(f'{TABLE}: {stats}')
    if dry_run:
        return spells, stats
    from stock_lake.core.lake import column_types, typed_batch
    frame = typed_batch(TABLE, [tuple(s[c] for c in COLUMNS) for s in spells])
    if len(spells) < MIN_ROWS:
        log(f'  REFUSED: {len(spells)} spells is under {MIN_ROWS}; {TABLE} left as it was')
        return spells, stats
    have = {r[0] for r in db.execute("SELECT column_name FROM duckdb_columns() WHERE database_name = 'lake' "
                                     "AND table_name = ?", [TABLE]).fetchall()}
    for col, sql_type in column_types(TABLE):  # columns added after the table existed (cik_method, 2026-11-29)
        if col not in have:
            db.execute(f'ALTER TABLE lake.{TABLE} ADD COLUMN {col} {sql_type}')
            log(f'{TABLE}: added column {col} {sql_type}')
    db.register('sp500_spells', frame)
    try:
        replace(db, f'lake.{TABLE}', 'SELECT * FROM sp500_spells', attempts=6, wait=5, log=log)
    finally:
        db.unregister('sp500_spells')
    log(f'{TABLE}: {len(spells):,} rows ({time.time() - t0:.0f}s)')
    return spells, stats


def max_members_since(spells: list[dict[str, Any]], start: Any = '2000-01-01'):
    """(max count, day) of members over every change date since start (counts only change on those days)."""
    days = sorted({s[k] for s in spells for k in ('start_date', 'end_date') if s[k] and str(s[k]) >= str(start)})
    best = (0, None)
    for d in days:
        best = max(best, (len(members_on(spells, d)), d))
    return best

