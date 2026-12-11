"""Stage sp500 (Wikipedia parsers, handler) and the sp500_membership backward walk (sp500_gold.py)."""
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import collectors
import sp500_gold as G

FIX = Path(__file__).resolve().parents[1] / 'fixtures'
NOW = '2026-11-29T15:00:00+00:00'
AS_OF = '2026-11-29'


@pytest.fixture
def small_bounds(monkeypatch):  # the fixtures are trimmed to a handful of rows
    monkeypatch.setattr(collectors, 'SP500_MIN_MEMBERS', 3)
    monkeypatch.setattr(collectors, 'SP500_MIN_CHANGES', 3)


def test_constituents_parser(small_bounds):
    rows = collectors.parse_sp500_constituents((FIX / 'sp500_constituents.html').read_text(), AS_OF, NOW)
    by = {r[0]: r for r in rows}
    assert set(by) == {'MMM', 'BRK.B', 'GOOGL', 'LHX', 'META', 'TSLA'}
    assert by['MMM'] == ('MMM', '3M', '0000066740', '1957-03-04', AS_OF, NOW)
    assert by['TSLA'][3] == '2020-12-21' and by['TSLA'][2] == '0001318605'
    assert all(r[3] and len(r[2]) == 10 for r in rows)


def test_changes_parser(small_bounds):
    rows = collectors.parse_sp500_changes((FIX / 'sp500_changes.html').read_text(), AS_OF, NOW)
    assert [r[7] for r in rows] == list(range(len(rows)))  # row_index in page order
    first = rows[0]
    assert first[:5] == ('2026-10-30', 'OKTA', 'Okta, Inc.', 'KVUE', 'Kenvue') and first[5].endswith('acquired Kenvue.')
    by_removed = {r[3]: r for r in rows if r[3]}
    by_added = {r[1]: r for r in rows if r[1]}
    assert by_removed['CTVA'][1] is None and by_removed['CTVA'][2] is None  # removal only
    assert by_added['VYLR'][3] is None  # spin-off added on its own
    assert by_removed['LEH'][0] == '2008-09-16'
    assert by_added['TSLA'][0] == '2020-12-21'
    assert 'ALLE |' in by_added  # bronze keeps the cell as received; silver trims the '|'
    assert all('[' not in (r[5] or '') for r in rows)  # footnote markers dropped


def test_parsers_fail_loudly_on_layout_change(small_bounds, monkeypatch):
    html = (FIX / 'sp500_constituents.html').read_text()
    with pytest.raises(ValueError, match='header'):
        collectors.parse_sp500_constituents(html.replace('>CIK</a>', '>Central key</a>'), AS_OF, NOW)
    with pytest.raises(ValueError, match='no table'):
        collectors.parse_sp500_constituents(html.replace('id="constituents"', 'id="members"'), AS_OF, NOW)
    chg = (FIX / 'sp500_changes.html').read_text()
    with pytest.raises(ValueError, match='header'):
        collectors.parse_sp500_changes(chg.replace('>Effective Date<', '>Date<'), AS_OF, NOW)
    with pytest.raises(ValueError, match='date'):
        collectors.parse_sp500_changes(chg.replace('>October 30, 2026<', '>Oct. 30th<'), AS_OF, NOW)
    monkeypatch.setattr(collectors, 'SP500_MIN_MEMBERS', 480)  # a trimmed (truncated) list is a layout change
    with pytest.raises(ValueError, match='constituents'):
        collectors.parse_sp500_constituents(html, AS_OF, NOW)


def test_handler_loads_both_or_nothing(small_bounds, monkeypatch):
    pages = {collectors.WIKI_SP500: (FIX / 'sp500_constituents.html').read_text(),
             collectors.WIKI_SP500_CHANGES: (FIX / 'sp500_changes.html').read_text()}
    agents = []

    def fake_get(url, headers=None, **k):
        agents.append(headers['User-Agent'])
        return types.SimpleNamespace(text=pages[url])
    monkeypatch.setattr(collectors, 'http_get', fake_get)
    monkeypatch.setattr(collectors, 'archive', lambda *a, **k: None)

    class FakeLake:
        def __init__(self):
            self.loads = {}

        def load(self, table, rows):
            self.loads[table] = rows
            return len(rows)
    lk = FakeLake()
    assert collectors.h_sp500({}, 'sp500:2026-11-29', lk, '2026-11-30T03:00:00+00:00') == 6 + 7
    assert {r[4] for r in lk.loads['sp500_constituents']} == {'2026-11-29'}  # as_of is the ET date
    assert all('@' not in a and 'stock-lake' in a for a in agents)
    pages[collectors.WIKI_SP500_CHANGES] = '<html><body>moved</body></html>'
    lk = FakeLake()
    with pytest.raises(ValueError):
        collectors.h_sp500({}, 'k', lk, NOW)
    assert lk.loads == {}


# Toy history: today A, B, C, D. D was DOLD when added (a rename the resolver knows); A left in 2016 and came back
# in 2020; Q was added in 2014 and its removal is missing from the list.
MEMBERS = [{'symbol': s, 'name': s, 'cik': c, 'added_date': None}
           for s, c in (('A', '1'), ('B', '2'), ('C', '3'), ('D', '4'))]
CHANGES = [
    {'change_date': '2020-01-10', 'added_symbol': 'A', 'removed_symbol': 'X', 'reason': 'r1'},
    {'change_date': '2018-05-01', 'added_symbol': 'B', 'removed_symbol': 'Y', 'reason': 'r2'},
    {'change_date': '2016-03-01', 'added_symbol': 'DOLD', 'removed_symbol': 'A', 'reason': 'r3'},
    {'change_date': '2015-01-01', 'added_symbol': 'Y', 'removed_symbol': 'Z', 'reason': 'r4'},
    {'change_date': '2014-06-01', 'added_symbol': 'Q', 'removed_symbol': None, 'reason': 'r5'},
]


def resolve(ticker, day):
    return ('D', '4') if ticker == 'DOLD' else None


def spans(spells):
    return sorted((s['symbol'], s['start_date'] or '', s['end_date'] or '') for s in spells)


def test_walk_toy_history():
    spells, stats = G.walk(MEMBERS, CHANGES, resolve)
    assert spans(spells) == [('A', '', '2016-03-01'), ('A', '2020-01-10', ''), ('B', '2018-05-01', ''), ('C', '', ''),
                             ('D', '2016-03-01', ''), ('Q', '2014-06-01', '2014-06-01'), ('X', '', '2020-01-10'),
                             ('Y', '2015-01-01', '2018-05-01'), ('Z', '', '2015-01-01')]
    d = [s for s in spells if s['symbol'] == 'D'][0]
    assert d['prices_symbol'] == 'D' and d['start_known'] and d['start_reason'] == 'r3'
    c = [s for s in spells if s['symbol'] == 'C'][0]
    assert c['start_date'] is None and not c['start_known']  # before the first recorded change: unknown
    assert 'end unknown' in [s for s in spells if s['symbol'] == 'Q'][0]['note']
    assert stats['adds_unmatched'] == 1 and stats['matched_by_symbol'] == 4
    assert G.members_on(spells, '2026-11-29') == {'A', 'B', 'C', 'D'}
    assert G.members_on(spells, '2020-01-09') == {'B', 'C', 'D', 'X'}
    assert G.members_on(spells, '2017-01-01') == {'C', 'D', 'X', 'Y'}
    assert G.members_on(spells, '2015-06-01') == {'A', 'C', 'X', 'Y'}
    assert G.members_on(spells, '2014-12-31') == {'A', 'C', 'X', 'Z'}
    assert G.members_on(spells, '2014-06-01') == {'A', 'C', 'X', 'Z'}  # Q (end unknown) is never counted
    assert G.max_members_since(spells, '2000-01-01')[0] == 4


def test_walk_date_added_fallback_and_missing_readd():
    members = [{'symbol': 'LHX', 'name': 'L3Harris', 'cik': '9', 'added_date': '2008-09-22'},
               {'symbol': 'T', 'name': 'AT&T', 'cik': '7', 'added_date': '1983-11-30'}]
    changes = [{'change_date': '2008-09-16', 'added_symbol': 'HRS', 'removed_symbol': 'LEH', 'reason': ''},
               {'change_date': '2005-11-18', 'added_symbol': None, 'removed_symbol': 'T', 'reason': ''}]
    spells, stats = G.walk(members, changes)
    lhx = [s for s in spells if s['symbol'] == 'LHX'][0]
    assert lhx['start_date'] == '2008-09-16' and 'HRS' in lhx['note'] and stats['matched_by_added_date'] == 1
    t_now = [s for s in spells if s['symbol'] == 'T' and s['end_date'] is None][0]
    assert t_now['start_date'] == '2005-11-18' and not t_now['start_known']  # lower bound: the re-add is missing
    assert G.members_on(spells, '2005-01-01') == {'T', 'LEH'}
    assert len([s for s in spells if s['symbol'] == 'T']) == 2


def test_spells_type_as_the_lake_table():
    from lake import typed_batch
    spells, _ = G.walk(MEMBERS, CHANGES, resolve)
    for s in spells:
        s.update(in_lake=False, as_of=AS_OF, derived_at=datetime(2026, 11, 29, tzinfo=timezone.utc), cik_method=None)
    batch = typed_batch(G.TABLE, [tuple(s[c] for c in G.COLUMNS) for s in spells])
    assert batch.num_rows == 9 and batch.column_names == list(G.COLUMNS)


def test_fill_cik_only_fills_identity_columns():
    """After the walk: the list's CIK for current members, resolve()'s for ended spells, and a lake prices symbol
    found through the CIK only where the walk's symbol is not a lake security."""
    spells, _ = G.walk(MEMBERS, CHANGES, resolve)
    before = {(s['symbol'], s['start_date'], s['end_date']) for s in spells}
    info = {('X', '2020-01-10'): {'cik': '24', 'method': 'name', 'prices_symbol': 'XNEW'},
            ('Z', '2015-01-01'): {'cik': None, 'method': None, 'prices_symbol': None},
            ('C', None): {'cik': '99', 'method': 'lake_symbol', 'prices_symbol': 'C'}}
    G.fill_cik(spells, info, known={'A', 'B', 'C', 'D', 'XNEW'})
    by = {s['symbol']: s for s in spells if s['end_date'] is None or s['symbol'] in 'XZ'}
    assert (by['X']['cik'], by['X']['cik_method'], by['X']['prices_symbol']) == ('24', 'name', 'XNEW')
    assert (by['Z']['cik'], by['Z']['cik_method'], by['Z']['prices_symbol']) == (None, None, 'Z')
    assert (by['C']['cik'], by['C']['cik_method']) == ('3', 'wikipedia')  # the list's CIK wins for members
    assert {(s['symbol'], s['start_date'], s['end_date']) for s in spells} == before


def test_silver_views_and_walk_inputs(small_bounds, tmp_path):
    """Bronze -> silver on a local lake: tickers trimmed ('ALLE |' -> 'ALLE'), the newest snapshot read, changes
    announced after as_of left out, a row with no ticker rejected."""
    import duckdb
    from lake import Lake
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    try:
        members = collectors.parse_sp500_constituents((FIX / 'sp500_constituents.html').read_text(), AS_OF, NOW)
        changes = collectors.parse_sp500_changes((FIX / 'sp500_changes.html').read_text(), AS_OF, NOW)
        changes.append(('2027-01-05', 'NEWCO', 'New Co', 'MMM', '3M', 'announced', AS_OF, len(changes), NOW))
        changes.append(('2020-01-01', None, None, None, None, 'blank row', AS_OF, len(changes), NOW))
        old = [r[:4] + ('2026-11-22',) + r[5:] for r in members[:3]]
        lk.load('sp500_constituents', members + old)
        lk.load('sp500_changes', changes)
        lk.sync_views()
        as_of, mem, chg = G.load_inputs(lk.db)
        assert str(as_of) == AS_OF and len(mem) == 6
        assert 'ALLE' in {c['added_symbol'] for c in chg} and 'NEWCO' not in {c['added_symbol'] for c in chg}
        assert len(chg) == 7  # the blank row is rejected, the announced one left out
        assert lk.db.execute("SELECT rule FROM lake.silver.quarantine WHERE table_name = 'sp500_changes'").fetchall() \
            == [('no_ticker',)]
    finally:
        lk.close()
