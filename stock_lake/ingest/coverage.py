"""Coverage planner for date-window stages. Dates are inclusive.

Coverage means a successful API scan of a window, not proof that every
session in it has data. Failed jobs never record coverage.

Daily bars (FINAL_ONLY stages) are only requested and covered through the last finished
session, so a mid-session bar is never stored as final or marked covered.
COVER_FINAL stages (news, actions, treasury) are still requested through today, since a partial day is
useful, but covered only through the last finished session: the next run fetches that day again and
its upsert by natural key replaces the partial rows.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from .queue_store import Queue

ONE = timedelta(days=1)
EASTERN = ZoneInfo('America/New_York')
SESSION_FINAL = time(20, 15)  # ET: regular close 16:00 + extended hours + settling of the daily bar
FINAL_ONLY = {'prices', 'option_bars', 'index_prices', 'option_bars_1m', 'stock_bars_1m', 'cboe_options'}
# News (UTC days), corporate actions and the Treasury curve (published late afternoon) keep arriving during the day.
COVER_FINAL = FINAL_ONLY | {'news', 'actions', 'treasury'}


def last_final_session(now: datetime | None = None):
    """Latest calendar date (ET) whose daily bars are final: today after 20:15 ET, else yesterday.
    Weekends and holidays in the window are harmless; they just have no bars."""
    et = (now or datetime.now(timezone.utc)).astimezone(EASTERN)
    return (et.date() if et.time() >= SESSION_FINAL else et.date() - ONE).isoformat()

# stage -> (id field, scopes(payload) -> list, default window days)
WINDOWED = {
    # Batched jobs carry 'symbols'; single-symbol jobs carry 'symbol'.
    'prices': ('symbol', lambda p: [f"prices:{s}:{p['adjustment']}:{p['feed']}"
                                    for s in p.get('symbols') or [p['symbol']]], 365),
    # Older queued jobs may carry a 'contracts' list; new jobs carry one 'contract'.
    'option_bars': ('contract', lambda p: [f'option_bars:{c}:historical'
                                           for c in p.get('contracts') or [p['contract']]], 90),
    # v3 scope: actions now also feed dividend_events, so older 'actions:all' windows rescan once.
    'actions': (None, lambda p: ['actions:v3'], 90),
    'treasury': (None, lambda p: ['treasury:par_nominal'], 365),
    # All indices in one job: one request per index whatever the window, so the whole 2000+ history is one window.
    # v2 scope: VIX6M and VIX1Y joined in 2026-11, so the history is fetched once more for them.
    # v4 scope: SET (Cboe) joined 2026-12, so the history is fetched once more for it.
    'index_prices': (None, lambda p: ['index_prices:v4'], 36500),
    'news': (None, lambda p: ['news:v1'], 7),
    # Cboe daily market-statistics JSON: one request per session, so a month window is ~21 requests (~30 s).
    'cboe_options': (None, lambda p: ['cboe_options:v1'], 31),  # ~1-2k articles a day; a week is ~150 pages of 50
    'insider_filings': ('cik', lambda p: [f"insider_filings:{p['cik']}"], 36500),
    # Minute bars: scripts/seed_minute_bars.py queues one calendar month per job, packed by expected rows.
    'option_bars_1m': ('contract', lambda p: [f'option_bars_1m:{c}' for c in p.get('contracts') or [p['contract']]], 31),
    'stock_bars_1m': ('symbol', lambda p: [f'stock_bars_1m:{s}' for s in p.get('symbols') or [p['symbol']]], 31),
}


def merge_intervals(intervals: Iterable[tuple[str | date, str | date]]):
    merged = []
    for a, b in sorted((date.fromisoformat(str(a)), date.fromisoformat(str(b))) for a, b in intervals):
        if a > b:
            raise ValueError('invalid coverage interval')
        if merged and a <= merged[-1][1] + ONE:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def gaps(start: str | date, end: str | date, intervals: Iterable[tuple[str | date, str | date]]):
    """Inclusive missing ranges between start and end."""
    lo, hi = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    if lo > hi:
        raise ValueError('start must not exceed end')
    cursor = lo
    for a, b in merge_intervals(intervals):
        if b < cursor:
            continue
        if a > hi:
            break
        if a > cursor:
            yield cursor.isoformat(), min(a - ONE, hi).isoformat()
        cursor = max(cursor, b + ONE)
        if cursor > hi:
            return
    if cursor <= hi:
        yield cursor.isoformat(), hi.isoformat()


def chunk_ranges(ranges: Iterable[tuple[str, str]], days: int):
    if days < 1:
        raise ValueError('days must be positive')
    for start, end in ranges:
        a, z = date.fromisoformat(start), date.fromisoformat(end)
        while a <= z:
            b = min(a + timedelta(days=days - 1), z)
            yield a.isoformat(), b.isoformat()
            a = b + ONE


def job_scopes(stage: str, payload: dict[str, Any]):
    """(scope, start, end) rows a completed job covers."""
    if stage not in WINDOWED:
        return []
    end = payload['end']
    if stage in COVER_FINAL:  # jobs queued with an end of today cover only the finished days
        end = min(end, last_final_session())
        if payload['start'] > end:
            return []
    return [(s, payload['start'], end) for s in WINDOWED[stage][1](payload)]


def covered_by_scope(q: Queue, scopes: Iterable[str], chunk: int = 500):
    """scope -> covered (start, end) intervals for many scopes, in one query per `chunk` scopes."""
    out = {s: [] for s in scopes}
    keys = list(out)
    for i in range(0, len(keys), chunk):
        part = keys[i:i + chunk]
        for r in q.db.execute(f"SELECT scope, start_date, end_date FROM coverage WHERE scope IN ({','.join('?' * len(part))})",
                              part):
            out[r[0]].append((r[1], r[2]))
    return out


def schedule(q: Queue, stage: str, start: str | date, end: str | date, ids: Iterable[str] | None = None,
             days: int | None = None, batch: int = 1, **extra: Any):
    """Enqueue only uncovered windows. Safe to re-run.

    batch > 1 groups ids that need the same window into one job carrying '<field>s'
    (e.g. 'symbols'), so one request and one commit cover many ids."""
    field, scopes, size = WINDOWED[stage]
    if stage in FINAL_ONLY:
        end = min(str(end), last_final_session())
        if str(start) > end:
            return 0
    total = 0
    windows = {}  # (a, b) -> ids needing that window
    idents = sorted(set(ids or [])) if field else [None]
    bases = [dict(extra, **({field: ident} if field else {})) for ident in idents]
    names = [scopes(base)[0] for base in bases]
    covered = covered_by_scope(q, names)  # one lookup per 500 ids, not one per id
    for ident, base, scope in zip(idents, bases, names):
        for a, b in chunk_ranges(gaps(start, end, covered[scope]), days or size):
            if batch > 1 and field:
                windows.setdefault((a, b), []).append(ident)
            else:
                total += q.enqueue(stage, f'{scope}:{a}:{b}', {**base, 'start': a, 'end': b})
    for (a, b), group in windows.items():
        for i in range(0, len(group), batch):
            chunk = group[i:i + batch]
            scope = scopes(dict(extra, **{field: chunk[0]}))[0]
            total += q.enqueue(stage, f'{scope}+{len(chunk) - 1}:{a}:{b}',
                               {**extra, field + 's': chunk, 'start': a, 'end': b})
    return total
