"""Corporate-event resolution (resolve_events.py) and the views that read it, on a local lake.

Events go into lake.silver.events_alpaca; prices into bronze lake.prices, which resolution reads through the
lake.silver.prices view (resolve_events.SOURCES)."""
import os
from datetime import date, timedelta

import duckdb
import pytest

import resolve_events as R
from lake import Lake, typed_batch

NOW = '2026-11-07T00:00:00+00:00'
DAYS = [d for d in (date(2024, 1, 1) + timedelta(i) for i in range(70)) if d.weekday() < 5][:40]
EX = DAYS[20]
quiet = lambda *a: None


def open_lake(path):
    # Module-scoped fixtures run BEFORE conftest's function-scoped env stripping: once any test has imported
    # collectors (load_dotenv), DUCKLAKE_PG / DUCKLAKE_DATA_PATH point at the shared production lake. Strip here too.
    for k in ('DUCKLAKE_PG', 'DUCKLAKE_DATA_PATH'):
        os.environ.pop(k, None)
    try:
        return Lake(path)
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')


def insert(lake, table, rows):
    """Append rows (table may carry its schema: 'silver.events_alpaca'); one typed Arrow insert, one commit."""
    lake.db.register('rows_in', typed_batch(table, rows))
    lake.db.execute(f'INSERT INTO lake.{table} SELECT * FROM rows_in')
    lake.db.unregister('rows_in')


def bars(symbol, price, volume=lambda i: 1000):
    """One raw SIP bar per session; price(i) -> close (open = close)."""
    return [(symbol, d, price(i), price(i), price(i), price(i), volume(i), 'raw', 'sip', NOW) for i, d in enumerate(DAYS)]


def event(sid, symbol, event_type, ex_date, ratio=None, cash=None):
    return (sid, 'alpaca', symbol, event_type, ex_date, 'ex_date', ratio, cash, None, None, None, None, None,
            None, None, None, ex_date, NOW, '{}', NOW)


def derive(lake, overrides):
    R.load_overrides(lake, overrides, log=quiet)
    R.resolve(lake.db, log=quiet)
    R.rebuild(lake, 'corporate_events', R.CORPORATE_EVENTS, log=quiet)
    R.rebuild(lake, 'split_history', R.SPLIT_HISTORY, log=quiet)
    R.detect_issues(lake.db, log=quiet)
    counts = R.merge_issues(lake, log=quiet)
    lake.sync_views()  # views guarded by `requires` (prices_adjusted, dividends_clean) appear once events exist
    return counts


def seed(lake, tmp_path):
    insert(lake, 'prices', bars('SPL', lambda i: 100.0 if i < 20 else 25.0, lambda i: 1000 if i < 20 else 4000)
           + bars('DIV', lambda i: 50.0)
           + bars('NOM', lambda i: 3.0)
           + bars('CRS', lambda i: 20.0 if i < 20 else 10.0)
           # unrecorded 1:10 reverse split: volume / 10 after, and ex-day volume x20 (fires the spike rule if checked)
           + bars('REV', lambda i: 1.0 if i < 20 else 10.0,
                  lambda i: 100_000 if i < 20 else 2_000_000 if i == 20 else 10_000)
           # the same shape downwards (forward 10:1 candidate) keeps the spike disqualifier
           + bars('FWD', lambda i: 100.0 if i < 20 else 10.0,
                  lambda i: 1000 if i < 20 else 1_000_000 if i == 20 else 10_000)
           + bars('MIS', lambda i: 10.0 if i < 20 else 14.0))
    insert(lake, 'silver.events_alpaca', [
        event('a1', 'SPL', 'split', EX - timedelta(2), ratio=4.0),  # recorded two days early: snapped to the jump
        event('a2', 'DIV', 'cash_dividend', DAYS[10], cash=1.0),
        event('a3', 'DIV', 'cash_dividend', DAYS[10], cash=1.0),  # same dividend under a second id
        event('a4', 'NOM', 'reverse_split', EX, ratio=0.1),  # no price move at all
        event('a5', 'MIS', 'reverse_split', EX, ratio=0.1),  # prices rose 40%, not 10x
    ])
    csv = tmp_path / 'overrides.csv'
    csv.write_text('# comment\n' + ','.join(R.OVERRIDE_COLUMNS) + '\n')
    derive(lake, csv)
    return lake, csv


@pytest.fixture(scope='module')
def seeded(tmp_path_factory):
    """One derived lake shared by the read-only tests."""
    path = tmp_path_factory.mktemp('events')
    lk = open_lake(path / 'lake')
    yield seed(lk, path)
    lk.close()


@pytest.fixture
def fresh(tmp_path):
    """A derived lake of its own, for tests that change overrides."""
    lk = open_lake(tmp_path / 'lake')
    yield seed(lk, tmp_path)
    lk.close()


def q(lake, sql):
    return lake.db.execute(sql).fetchall()


def test_confirmed_split_is_snapped_and_smooth(seeded):
    lake, _ = seeded
    assert q(lake, "SELECT ex_date, ex_date_recorded, confidence, status, price_factor FROM lake.corporate_events "
                   "WHERE symbol = 'SPL'") == [(EX, EX - timedelta(2), 'confirmed', 'applied', 0.25)]
    assert q(lake, "SELECT ex_date, ratio, source, action_type FROM lake.split_history WHERE symbol = 'SPL'") == [
        (EX, 4.0, 'alpaca', 'forward_splits')]
    adj = q(lake, "SELECT DISTINCT close_adj, volume_adj, adj_confidence FROM lake.prices_adjusted "
                  "WHERE symbol = 'SPL' AND trade_date < DATE '%s'" % EX)
    assert adj == [(25.0, 4000.0, 'confirmed')]
    assert q(lake, "SELECT max(abs(return_tr)) FROM lake.prices_adjusted WHERE symbol = 'SPL'") == [(0.0,)]


def test_cash_dividend_factor_and_duplicate_ids(seeded):
    lake, _ = seeded
    assert q(lake, "SELECT source_ids, price_factor, status FROM lake.corporate_events WHERE symbol = 'DIV'") == [
        ('a2,a3', 0.98, 'applied')]
    f = q(lake, "SELECT trade_date < DATE '%s' AS before, min(dividend_factor), max(dividend_factor) "
                "FROM lake.prices_adjusted WHERE symbol = 'DIV' GROUP BY 1 ORDER BY 1" % DAYS[10])
    assert [(b, round(lo, 6), round(hi, 6)) for b, lo, hi in f] == [(False, 1.0, 1.0), (True, 0.98, 0.98)]
    assert q(lake, "SELECT amount, source_events, status FROM lake.dividends_clean WHERE symbol = 'DIV'") == [
        (1.0, 2, 'applied')]


def test_no_move_split_is_flagged_not_applied(seeded):
    lake, _ = seeded
    assert q(lake, "SELECT confidence, status FROM lake.corporate_events WHERE symbol = 'NOM'") == [('no_move', 'flagged')]
    assert q(lake, "SELECT count(*) FROM lake.split_history WHERE symbol = 'NOM'") == [(0,)]
    assert q(lake, "SELECT DISTINCT split_factor FROM lake.prices_adjusted WHERE symbol = 'NOM'") == [(1.0,)]
    assert q(lake, "SELECT status, suggested_override FROM lake.data_issues WHERE issue_type = 'split_no_move'") == [
        ('open', f'NOM,{EX},reverse_split,suppress,,,,,,"no price move within 14 days; spin-off or mislabel?"')]


def test_unexplained_crash_is_not_applied_as_split(seeded):
    lake, _ = seeded
    assert q(lake, "SELECT count(*) FROM lake.corporate_events WHERE symbol = 'CRS' AND status = 'applied'") == [(0,)]
    assert q(lake, "SELECT DISTINCT split_factor FROM lake.prices_adjusted WHERE symbol = 'CRS'") == [(1.0,)]
    # either a flagged weak inference or an unexplained jump, never silently smoothed
    assert q(lake, """SELECT count(*) > 0 FROM lake.data_issues WHERE symbol = 'CRS' AND status = 'open'
                      AND issue_type IN ('inferred_low', 'unexplained_jump')""") == [(True,)]


def test_override_suppress_and_issue_lifecycle(fresh):
    lake, csv = fresh
    first_seen = q(lake, "SELECT first_seen FROM lake.data_issues WHERE issue_type = 'split_no_move'")
    with open(csv, 'a') as f:
        f.write(f'SPL,{EX},split,suppress,,,,,,"test"\n')
        f.write(f'NOM,{EX},reverse_split,suppress,,,,,,"not a split"\n')
    counts = derive(lake, csv)
    assert q(lake, "SELECT status FROM lake.corporate_events WHERE symbol IN ('SPL', 'NOM') ORDER BY symbol") == [
        ('suppressed',), ('suppressed',)]
    assert q(lake, "SELECT count(*) FROM lake.split_history WHERE symbol IN ('SPL', 'NOM')") == [(0,)]
    # NOM's no-move issue is no longer detected, and an override covers it
    assert q(lake, "SELECT status, first_seen FROM lake.data_issues WHERE issue_type = 'split_no_move'") == [
        ('overridden', first_seen[0][0])]
    assert counts['resolved'] >= 1


def test_inferred_reverse_split_applies_despite_volume_spike(seeded):
    lake, _ = seeded
    (row,) = q(lake, "SELECT event_type, share_ratio, confidence, status, evidence FROM lake.corporate_events "
                     "WHERE symbol = 'REV'")
    assert row[:4] == ('reverse_split', 0.1, 'inferred_high', 'applied')
    assert R.evidence(row[4])['disqualifiers'] == [] and 'volume_scaling' in R.evidence(row[4])['corroborations']
    assert q(lake, "SELECT max(abs(return_tr)) < 1e-9 FROM lake.prices_adjusted WHERE symbol = 'REV'") == [(True,)]


def test_inferred_forward_split_keeps_spike_disqualifier(seeded):
    lake, _ = seeded
    (row,) = q(lake, "SELECT event_type, confidence, status, evidence FROM lake.corporate_events WHERE symbol = 'FWD'")
    assert row[:3] == ('split', 'inferred_low', 'flagged')
    assert R.evidence(row[3])['disqualifiers'] == ['volume_spike']
    assert q(lake, "SELECT DISTINCT split_factor FROM lake.prices_adjusted WHERE symbol = 'FWD'") == [(1.0,)]


def test_yahoo_price_factors_and_adr_dividends(tmp_path):
    """Yahoo non-clean 'splits' are never share splits; ADR dividends net of withholding agree with Yahoo's gross."""
    import events
    lake = open_lake(tmp_path / 'lake')
    try:
        insert(lake, 'prices', bars('GES', lambda i: 100.0) + bars('GEN', lambda i: 100.0) + bars('ADR', lambda i: 50.0)
               + bars('Y4', lambda i: 100.0 if i < 20 else 25.0, lambda i: 1000 if i < 20 else 4000))
        alpaca = [dict(source_id='so1', source='alpaca', symbol='GES', event_type='spin_off', ex_date=EX,
                       ex_date_source='ex_date', other_symbol='SPIN', other_ratio=0.25, known_at=EX, payload='{}',
                       retrieved_at=NOW),
                  dict(source_id='cd1', source='alpaca', symbol='ADR', event_type='cash_dividend', ex_date=DAYS[10],
                       ex_date_source='ex_date', cash_amount=0.323887, flags='foreign', known_at=DAYS[10],
                       payload='{}', retrieved_at=NOW)]
        insert(lake, 'silver.events_alpaca', [events._row(d) for d in alpaca])
        insert(lake, 'silver.events_yfinance',
               events.yahoo_events_from_rows('GES', [(EX, 'split', 1.281)], NOW)  # GEHC-style spin factor
               + events.yahoo_events_from_rows('GEN', [(EX, 'split', 1.281)], NOW)  # the same, no Alpaca event
               + events.yahoo_events_from_rows('Y4', [(EX, 'split', 4.0)], NOW)  # clean 4:1, Yahoo only
               + events.yahoo_events_from_rows('ADR', [(DAYS[10], 'dividend', 0.41)], NOW))  # gross
        csv = tmp_path / 'overrides.csv'
        csv.write_text(','.join(R.OVERRIDE_COLUMNS) + '\n')
        derive(lake, csv)

        # next to an Alpaca spin-off: corroboration of the spin-off, no split anywhere
        ((et, sources, ids, ev),) = q(lake, "SELECT event_type, sources, source_ids, evidence FROM lake.corporate_events "
                                            "WHERE symbol = 'GES'")
        assert (et, sources, ids) == ('spin_off', 'alpaca,yfinance', f'so1,GES:split:{EX}')
        assert R.evidence(ev)['yahoo_price_factor'] == 1.281
        # alone: flagged, not applied, with its own issue
        assert q(lake, "SELECT event_type, confidence, status FROM lake.corporate_events WHERE symbol = 'GEN'") == [
            ('split', 'conflict', 'flagged')]
        assert q(lake, "SELECT severity, status FROM lake.data_issues WHERE issue_type = 'yahoo_nonshare_factor'") == [
            ('warn', 'open')]
        assert q(lake, "SELECT DISTINCT split_factor FROM lake.prices_adjusted WHERE symbol = 'GEN'") == [(1.0,)]
        # a clean Yahoo ratio still fills a missing split, price-checked
        assert q(lake, "SELECT symbol, ratio, source FROM lake.split_history WHERE symbol IN ('GES', 'GEN', 'Y4')") == [
            ('Y4', 4.0, 'yfinance')]
        assert q(lake, "SELECT confidence, status FROM lake.corporate_events WHERE symbol = 'Y4'") == [('confirmed', 'applied')]
        # ADR: Alpaca net (79% of Yahoo's gross) agrees; Alpaca's net amount is applied
        ((cash, conf, ev),) = q(lake, "SELECT cash_amount, confidence, evidence FROM lake.corporate_events WHERE symbol = 'ADR'")
        assert (cash, conf, R.evidence(ev)['withholding_rate'], R.evidence(ev)['yahoo_gross']) == (0.323887, 'confirmed', 0.21, 0.41)
        assert q(lake, "SELECT count(*) FROM lake.data_issues WHERE issue_type = 'source_conflict'") == [(0,)]
    finally:
        lake.close()


def test_split_that_makes_the_move_worse_is_demoted(seeded):
    lake, _ = seeded
    assert q(lake, "SELECT confidence, status FROM lake.corporate_events WHERE symbol = 'MIS'") == [('conflict', 'flagged')]
    assert q(lake, "SELECT count(*) FROM lake.split_history WHERE symbol = 'MIS'") == [(0,)]
    ((sev, ov),) = q(lake, "SELECT severity, suggested_override FROM lake.data_issues WHERE issue_type = 'split_makes_worse'")
    assert sev == 'warn' and ov.startswith(f'MIS,{EX},reverse_split,set,0.714286,')
    assert q(lake, "SELECT count(*) FROM lake.data_issues WHERE severity = 'error'") == [(0,)]


def test_self_merger_split_and_yahoo_stock_dividend(tmp_path):
    """An Alpaca self-merger (symbol merged into itself at 1:10) is a price-confirmed reverse split; its cash raises
    an info issue. A Yahoo 1.05 'split' (non-clean: yahoo_price_factor) on an Alpaca 5% stock dividend's date
    corroborates it: one event, no conflict, one factor."""
    import json
    import events
    lake = open_lake(tmp_path / 'lake')
    try:
        insert(lake, 'prices', bars('SLF', lambda i: 2.67 if i < 20 else 26.7)
               + bars('SDV', lambda i: 105.0 if i < 20 else 100.0))
        rec = lambda **r: dict(r, type='stock_and_cash_mergers', effective_date=str(EX), process_date=str(EX))
        merger = rec(id='m1', acquiree_symbol='SLF', acquiree_rate=10, acquirer_symbol='SLF', acquirer_rate=1,
                     cash_rate=0.5)
        sdiv = dict(id='sd1', type='stock_dividends', symbol='SDV', rate=1.05, ex_date=str(EX), process_date=str(EX))
        insert(lake, 'silver.events_alpaca', events.rows_from_actions_table(
            [(r['id'], None, r['type'], None, json.dumps(r), NOW) for r in (merger, sdiv)]))
        insert(lake, 'silver.events_yfinance', events.yahoo_events_from_rows('SDV', [(EX, 'split', 1.05)], NOW))
        csv = tmp_path / 'overrides.csv'
        csv.write_text(','.join(R.OVERRIDE_COLUMNS) + '\n')
        derive(lake, csv)

        ((et, ratio, conf, status, flags, ev),) = q(lake, "SELECT event_type, share_ratio, confidence, status, flags, "
                                                         "evidence FROM lake.corporate_events WHERE symbol = 'SLF'")
        assert (et, ratio, conf, status, flags) == ('reverse_split', 0.1, 'confirmed', 'applied',
                                                    'self_merger,self_merger_cash')
        assert R.evidence(ev)['self_merger_cash'] == 0.5
        assert q(lake, "SELECT round(ratio, 9), source FROM lake.split_history WHERE symbol = 'SLF'") == [(0.1, 'alpaca')]
        assert q(lake, "SELECT max(abs(return_tr)) < 1e-9 FROM lake.prices_adjusted WHERE symbol = 'SLF'") == [(True,)]
        ((sev, ov),) = q(lake, "SELECT severity, suggested_override FROM lake.data_issues "
                               "WHERE issue_type = 'self_merger_cash'")
        assert sev == 'info' and ov.startswith(f'SLF,{EX},special_dividend,add,,0.5,')

        assert q(lake, "SELECT event_type, share_ratio, sources, status FROM lake.corporate_events "
                       "WHERE symbol = 'SDV'") == [('stock_dividend', 1.05, 'alpaca,yfinance', 'applied')]
        assert q(lake, "SELECT count(*) FROM lake.data_issues WHERE symbol = 'SDV' AND issue_type IN "
                       "('source_conflict', 'yahoo_nonshare_factor')") == [(0,)]
        assert q(lake, "SELECT round(ratio, 9) FROM lake.split_history WHERE symbol = 'SDV'") == [(1.05,)]
    finally:
        lake.close()


def test_derive_gate_refuses_incomplete_inputs(tmp_path, monkeypatch):
    """scripts/derive.py exits 2 and leaves gold as it was when bronze or silver looks incomplete."""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        'derive_script', Path(__file__).resolve().parents[2] / 'scripts' / 'derive.py')
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    lake = open_lake(tmp_path / 'lake')
    try:
        lake.load('corporate_events', [('e1', 'OLD', 'split', EX) + (None,) * 13
                                       + ('confirmed', 'applied', 'alpaca', 'a1', None, NOW, NOW)])
        before = q(lake, 'SELECT * FROM lake.corporate_events')
        with pytest.raises(SystemExit) as exc:  # empty bronze actions
            D.main([], lake=lake)
        assert exc.value.code == 2
        monkeypatch.setattr(D, 'MIN_BRONZE_ACTIONS', 0)
        with pytest.raises(SystemExit) as exc:  # bronze passes, silver.events_alpaca comes out empty
            D.main([], lake=lake)
        assert exc.value.code == 2
        assert q(lake, 'SELECT * FROM lake.corporate_events') == before
        assert D.check_inputs(lake, 'silver') and not D.check_inputs(lake, 'bronze')
    finally:
        lake.close()


def test_adr_jump_is_a_ratio_change_issue(tmp_path):
    """An unexplained one-day jump on an ADR (Alpaca 'foreign' dividends) is flagged adr_ratio_change with the
    nearest clean ratio as a suggested 'add'; the same jump on a plain stock stays unexplained_jump. Neither applied."""
    lake = open_lake(tmp_path / 'lake')
    try:
        jump = lambda i: 20.0 if i < 20 else 34.0  # +70%: no standard ratio within 5%, so never inferred
        insert(lake, 'prices', bars('ADS', jump) + bars('PLN', jump))
        adr_div = event('f1', 'ADS', 'cash_dividend', DAYS[5], cash=0.1)
        insert(lake, 'silver.events_alpaca', [adr_div[:9] + ('foreign',) + adr_div[10:]])
        csv = tmp_path / 'overrides.csv'
        csv.write_text(','.join(R.OVERRIDE_COLUMNS) + '\n')
        derive(lake, csv)
        rows = q(lake, "SELECT symbol, issue_type, severity, details, suggested_override FROM lake.data_issues "
                       "WHERE issue_type IN ('adr_ratio_change', 'unexplained_jump') ORDER BY symbol")
        assert [r[:3] for r in rows] == [('ADS', 'adr_ratio_change', 'warn'), ('PLN', 'unexplained_jump', 'warn')]
        d = R.evidence(rows[0][3])
        assert (d['jump'], round(d['clean_ratio'], 6)) == (1.7, 0.666667)
        assert rows[0][4].startswith(f'ADS,{EX},reverse_split,add,0.666667,')
        assert q(lake, "SELECT count(*) FROM lake.split_history") == [(0,)]
    finally:
        lake.close()
