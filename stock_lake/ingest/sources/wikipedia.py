"""sp500: Wikipedia S&P 500 constituents and change history."""

from __future__ import annotations

import os
from datetime import datetime
from typing import TYPE_CHECKING, Any

from .. import collectors
from ..coverage import EASTERN

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


# ---------- S&P 500 membership (Wikipedia) ----------
# The current list and the change history are two articles (the changes table moved off the list page in 2026).
WIKI_SP500 = 'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies'
WIKI_SP500_CHANGES = 'https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500'
# Wikimedia asks for a descriptive agent with a contact URL; never a personal email.
WIKI_USER_AGENT = os.getenv('WIKI_USER_AGENT', 'stock-lake/1.0 (market data research; https://github.com/iukea1/personal-ducklake)')


def html_table(html: str, table_id: str):
    """Rows of the <table id=table_id> in a MediaWiki page: [(is_header_row, [cell text, ...]), ...]. Footnote
    markers (<sup>) and inline styles are dropped; whitespace is collapsed. Raises when the table is missing."""
    from html.parser import HTMLParser

    class Grab(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.depth, self.skip, self.rows, self.cell, self.found = 0, 0, [], None, False

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
            if tag == 'table':
                if self.depth or dict(attrs).get('id') == table_id:
                    self.depth += 1
                    self.found = True
                return
            if not self.depth:
                return
            if tag in ('sup', 'style', 'script'):
                self.skip += 1
            elif self.depth == 1 and tag == 'tr':
                self.rows.append([True, []])
            elif self.depth == 1 and tag in ('td', 'th') and self.rows:
                self.rows[-1][0] &= tag == 'th'
                self.cell = []
            elif tag == 'br' and self.cell is not None:
                self.cell.append(' ')

        def handle_endtag(self, tag: str):
            if tag == 'table' and self.depth:
                self.depth -= 1
            elif not self.depth:
                return
            elif tag in ('sup', 'style', 'script'):
                self.skip = max(0, self.skip - 1)
            elif self.depth == 1 and tag in ('td', 'th') and self.cell is not None:
                self.rows[-1][1].append(' '.join(''.join(self.cell).split()))
                self.cell = None

        def handle_data(self, data: str):
            if self.depth and self.cell is not None and not self.skip:
                self.cell.append(data)

    g = Grab()
    g.feed(html)
    if not g.found:
        raise ValueError(f'Wikipedia layout changed: no table id={table_id!r}')
    return [(h, cells) for h, cells in g.rows if cells]


def _wiki_date(text: str, fmts: tuple[str, ...] =('%B %d, %Y', '%b %d, %Y', '%Y-%m-%d', '%d %B %Y')):
    for f in fmts:
        try:
            return datetime.strptime(text.strip(), f).date().isoformat()
        except ValueError:
            pass
    return None


def parse_sp500_constituents(html: str, as_of: str, now: str):
    """'List of S&P 500 companies' -> sp500_constituents rows (symbol, name, cik, added_date, as_of, retrieved_at).
    Columns are found by header name; a missing column, a row count outside the sanity bounds or a duplicate symbol
    raises (no partial load). An unparseable 'Date added' is stored NULL (silver flags it)."""
    rows = html_table(html, 'constituents')
    head = [c.lower() for c in rows[0][1]] if rows and rows[0][0] else []
    need = {'symbol': 'symbol', 'security': 'name', 'date added': 'added_date', 'cik': 'cik'}
    if not set(need) <= set(head):
        raise ValueError(f'Wikipedia layout changed: constituents header {head}')
    at = {k: head.index(k) for k in need}
    out = []
    for is_head, cells in rows[1:]:
        if is_head:
            continue
        if len(cells) != len(head):
            raise ValueError(f'Wikipedia layout changed: constituents row {cells[:3]} has {len(cells)} cells')
        cik = cells[at['cik']].strip()
        out.append((cells[at['symbol']].strip(), cells[at['security']].strip(), cik or None,
                    _wiki_date(cells[at['date added']][:10]), as_of, now))
    syms = [r[0] for r in out]
    if not collectors.SP500_MIN_MEMBERS <= len(out) <= collectors.SP500_MAX_MEMBERS or len(set(syms)) != len(syms):
        raise ValueError(f'Wikipedia layout changed: {len(out)} constituents ({len(set(syms))} distinct)')
    return out


def parse_sp500_changes(html: str, as_of: str, now: str):
    """'Historical components of the S&P 500' changes table -> sp500_changes rows (change_date, added_symbol,
    added_name, removed_symbol, removed_name, reason, as_of, row_index, retrieved_at), in page order. The table has
    two header rows (Effective Date | Added: Ticker, Security | Removed: Ticker, Security | Reason | Refs); any other
    shape, an unparseable date or fewer than SP500_MIN_CHANGES rows raises (no partial load). Empty cells -> NULL."""
    rows = html_table(html, 'changes')
    heads = [[c.lower() for c in cells] for h, cells in rows if h]
    if len(heads) < 2 or heads[0][:4] != ['effective date', 'added', 'removed', 'reason'] \
            or heads[1][:4] != ['ticker', 'security', 'ticker', 'security']:
        raise ValueError(f'Wikipedia layout changed: changes header {heads[:2]}')
    out = []
    for is_head, cells in rows:
        if is_head:
            continue
        if len(cells) not in (6, 7):
            raise ValueError(f'Wikipedia layout changed: changes row {cells[:3]} has {len(cells)} cells')
        day = _wiki_date(cells[0])
        if day is None:
            raise ValueError(f'Wikipedia changes: unparseable date {cells[0]!r}')
        v = [c.strip() or None for c in cells[1:6]]
        out.append((day, v[0], v[1], v[2], v[3], v[4], as_of, len(out), now))
    if len(out) < collectors.SP500_MIN_CHANGES:
        raise ValueError(f'Wikipedia layout changed: only {len(out)} change rows')
    return out


def h_sp500(p: dict[str, Any], key: str, lake: Lake, now: str):
    """S&P 500 constituents (snapshot) and change history from Wikipedia: one request per article. Both pages are
    parsed before anything loads, so a layout change fails the job with nothing written. Each run is a full
    snapshot stamped as_of (the run's ET date): upserts on (symbol, as_of) / (as_of, row_index)."""
    as_of = datetime.fromisoformat(now).astimezone(EASTERN).date().isoformat()
    headers = {'User-Agent': WIKI_USER_AGENT}
    pages = {u: collectors.http_get(u, headers=headers).text for u in (WIKI_SP500, WIKI_SP500_CHANGES)}
    members = parse_sp500_constituents(pages[WIKI_SP500], as_of, now)
    changes = parse_sp500_changes(pages[WIKI_SP500_CHANGES], as_of, now)
    collectors.archive('sp500', key, {'constituents': [r[:4] for r in members], 'changes': [r[:6] for r in changes]})
    return lake.load('sp500_constituents', members) + lake.load('sp500_changes', changes)
