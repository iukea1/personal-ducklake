"""Queue option_bars_1m and stock_bars_1m jobs: one calendar month per job, many ids per job, newest month first.

Which ids need which months comes from the daily tables, so no request is spent on a contract-month without a trade:
  options  contracts with daily option_bars in the month (2024-02 onward; the 2024-02 job also takes 2024-01-18..31,
           the minute history Alpaca has before the daily table starts)
  stocks   symbols with daily SIP prices in the month (2024-01 onward)
Jobs are packed by expected minute rows (from the daily bars) so each job is about --rows rows: big enough that
nearly every 10k-bar page comes back full, small enough for one commit. Windows already covered are skipped, so
re-running is safe. Months are queued newest first and the queue claims oldest-queued first, so the newest months
load first, options and stocks together.

    .venv/bin/python scripts/seed_minute_bars.py                                  # full scope
    .venv/bin/python scripts/seed_minute_bars.py --start 2025-03-01 --end 2025-03-31 \\
        --underlyings AAPL,MSFT,NVDA,GOOGL,META --symbols AAPL,MSFT,NVDA,GOOGL,META  # pilot
    .venv/bin/python scripts/seed_minute_bars.py --dry-run                        # count jobs only
"""
from __future__ import annotations

import argparse
import hashlib
from datetime import date, timedelta
from typing import Any

from stock_lake.ingest import collectors as c  # noqa: E402  (loads .env -> shared lake)
from stock_lake.ingest.coverage import gaps, last_final_session  # noqa: E402
from stock_lake.core.lake import Lake  # noqa: E402
from stock_lake.ingest.queue_store import Queue  # noqa: E402

# Expected minute bars per daily bar. Options: a session with n trades has ~0.3-0.9 x min(n, 390) traded minutes
# (OPTION_FILL measured in the 2025-03 pilot). Stocks (regular hours only, though the requests return extended
# hours too): a liquid name trades every minute of 09:30-16:00 (390); a thin one far fewer, estimated from volume.
OPTION_FILL = 0.6
OPTION_EST = f'{OPTION_FILL} * least(coalesce(trade_count, volume, 1), 390)'
STOCK_EST = 'least(390, 20 + volume / 1250)'  # regular hours only: at most 390 bars a session


def month_windows(start: str, end: str):
    """Calendar months [a, b] clipped to [start, end], newest first."""
    out, d = [], date.fromisoformat(start).replace(day=1)
    while d.isoformat() <= end:
        nxt = (d + timedelta(days=32)).replace(day=1)
        out.append((max(d.isoformat(), start), min((nxt - timedelta(days=1)).isoformat(), end)))
        d = nxt
    return out[::-1]


def coverage_map(q: Queue, stage: str):
    """scope -> covered intervals for every scope of the stage (one range scan of the coverage PK)."""
    out = {}
    for scope, a, b in q.db.execute('SELECT scope, start_date, end_date FROM coverage WHERE scope >= ? AND scope < ?',
                                    (f'{stage}:', f'{stage};')):
        out.setdefault(scope, []).append((a, b))
    return out


def pack(q: Queue, stage: str, field: str, window: tuple[str, str], items: list[tuple[str, float]],
         covered: dict[str, list[Any]], max_rows: float, max_ids: int, dry: bool):
    """items: [(id, est_rows)] sorted by id, for one window. Enqueue jobs of <= max_rows estimated rows and <= max_ids
    ids; ids whose window is partly covered get their own gap windows. Returns (jobs, ids, est_rows)."""
    groups = {}
    for ident, est in items:
        for a, b in gaps(*window, covered.get(f'{stage}:{ident}', [])):
            groups.setdefault((a, b), []).append((ident, est))
    jobs = ids = rows = 0
    for (a, b), group in groups.items():
        chunk, weight = [], 0.0
        for ident, est in group + [(None, 0)]:
            if chunk and (ident is None or weight + est > max_rows or len(chunk) >= max_ids):
                digest = hashlib.sha1(','.join(chunk).encode()).hexdigest()[:8]
                key = f'{stage}:{chunk[0]}+{len(chunk) - 1}:{a}:{b}:{digest}'
                jobs += 1 if dry else q.enqueue(stage, key, {field + 's': chunk, 'start': a, 'end': b})
                ids, rows, chunk, weight = ids + len(chunk), rows + weight, [], 0.0
            if ident is not None:
                chunk.append(ident)
                weight += est
    return jobs, ids, rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--stage', choices=['options', 'stocks', 'both'], default='both')
    p.add_argument('--start', default=c.STOCK_BARS_1M_START)
    p.add_argument('--end', default=None, help='default: last final session')
    p.add_argument('--underlyings', default='', help='option roots (option_bars.underlying), comma-separated; default all')
    p.add_argument('--symbols', default='', help='stock symbols, comma-separated; default all priced since --start')
    p.add_argument('--rows', type=float, default=1_000_000, help='expected rows per job')
    p.add_argument('--max-contracts', type=int, default=3000, help='contracts per request (3000 tested OK, ~57 KB URL)')
    p.add_argument('--max-symbols', type=int, default=500)
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args()
    end = min(a.end or last_final_session(), last_final_session())
    lst = lambda s: sorted({x.strip().upper() for x in s.split(',') if x.strip()})
    unds, syms = lst(a.underlyings), lst(a.symbols)

    q = Queue(c.ROOT / 'jobs.sqlite')
    lake = Lake(c.ROOT / 'lake', read_only=True)
    db = lake.db
    # Per (id, month) expected rows, aggregated once (one scan of each daily table), then read month by month.
    if a.stage in ('options', 'both'):
        db.execute(f"""CREATE TEMP TABLE opt AS SELECT contract AS id, date_trunc('month', trade_date)::DATE AS m,
                       sum({OPTION_EST})::DOUBLE AS est FROM lake.silver.option_bars
                       WHERE trade_date BETWEEN ? AND ? {'AND underlying IN (SELECT unnest(?::VARCHAR[]))' if unds else ''}
                       GROUP BY ALL""", [max(a.start, c.OPTION_BARS_1M_START), end] + ([unds] if unds else []))
    if a.stage in ('stocks', 'both'):
        db.execute(f"""CREATE TEMP TABLE stk AS SELECT symbol AS id, date_trunc('month', trade_date)::DATE AS m,
                       sum({STOCK_EST})::DOUBLE AS est FROM lake.silver.prices
                       WHERE adjustment = 'raw' AND feed = 'sip' AND volume > 0 AND trade_date BETWEEN ? AND ?
                       {'AND symbol IN (SELECT unnest(?::VARCHAR[]))' if syms else ''}
                       GROUP BY ALL""", [max(a.start, c.STOCK_BARS_1M_START), end] + ([syms] if syms else []))
    plan = []
    if a.stage in ('options', 'both'):
        plan.append(('option_bars_1m', 'contract', 'opt', max(a.start, c.OPTION_BARS_1M_START), a.max_contracts,
                     c.ALPACA_OCC))
    if a.stage in ('stocks', 'both'):
        plan.append(('stock_bars_1m', 'symbol', 'stk', max(a.start, c.STOCK_BARS_1M_START), a.max_symbols, c.ALPACA_STOCK))
    covered = {stage: coverage_map(q, stage) for stage, *_ in plan}
    totals = {stage: [0, 0, 0.0] for stage, *_ in plan}
    for m_start, m_end in month_windows(min(x[3] for x in plan), end):
        for stage, field, tmp, floor, max_ids, pattern in plan:
            if m_end < floor:
                continue
            window = (max(m_start, floor), m_end)
            month = date.fromisoformat(window[0]).replace(day=1)
            if stage == 'option_bars_1m' and month.isoformat() == '2024-01-01':
                continue  # January 2024 rides on the February jobs (no daily option bars before 2024-02-01)
            if stage == 'option_bars_1m' and month.isoformat() == '2024-02-01' and m_start <= '2024-02-01':
                window = (max(a.start, c.OPTION_BARS_1M_START), m_end)
            items = [(i, est) for i, est in db.execute(f'SELECT id, est FROM {tmp} WHERE m = ? ORDER BY id',
                                                       [month]).fetchall() if pattern.fullmatch(i)]
            jobs, ids, rows = pack(q, stage, field, window, items, covered[stage], a.rows, max_ids, a.dry_run)
            for i, v in enumerate((jobs, ids, rows)):
                totals[stage][i] += v
            print(f'{stage} {window[0]}..{window[1]}: {jobs:,} jobs, {ids:,} id-months, ~{rows / 1e6:.1f}M rows'
                  + (' (dry run)' if a.dry_run else ''), flush=True)
    for stage, (jobs, ids, rows) in totals.items():
        print(f'TOTAL {stage}: {jobs:,} jobs, {ids:,} id-months, ~{rows / 1e6:,.0f}M expected rows', flush=True)
    lake.close()


if __name__ == '__main__':
    main()
