"""scripts/rollback_gold.py on the local SQLite lake: DuckLake time travel restores a derived table."""
import importlib.util
from pathlib import Path

import duckdb
import pytest

from lake import Lake

spec = importlib.util.spec_from_file_location('rollback_gold', Path(__file__).resolve().parents[2] / 'scripts' / 'rollback_gold.py')
rb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rb)

NOW = '2026-11-07T00:00:00+00:00'
quiet = lambda *_: None  # noqa: E731


@pytest.fixture
def lake(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


def _split(sym, ex_date, ratio):
    return [sym, ex_date, None, 'forward', 1.0, ratio, ratio, 'alpaca', None, None, f'a-{sym}', NOW]


def _rows(lk):
    return sorted(lk.db.execute('SELECT * FROM lake.split_history').fetchall())


def _head(lk):
    return lk.db.execute('SELECT max(snapshot_id) FROM lake.snapshots()').fetchone()[0]


def test_rollback_restores_a_derived_table(lake, tmp_path):
    empty = _head(lake)  # split_history exists, no rows yet
    lake.load('split_history', [_split('AAA', '2024-01-02', 2.0), _split('BBB', '2024-03-04', 3.0)])
    good, before = _head(lake), _rows(lake)
    lake.db.execute("DELETE FROM lake.split_history WHERE symbol = 'AAA'")  # a bad build: AAA lost, BBB wrong, CCC new
    lake.load('split_history', [_split('BBB', '2024-03-04', 30.0), _split('CCC', '2024-05-06', 4.0)])
    bad, bad_head = _rows(lake), _head(lake)
    assert lake.db.execute(f'SELECT count(*) FROM lake.split_history AT (VERSION => {good})').fetchone()[0] == 2

    # Dry run on a READ_ONLY attach (what --list / the dry run use): counts and diff, nothing written.
    ro = Lake(tmp_path / 'lake', read_only=True)
    try:
        p = rb.rollback(ro, 'split_history', snapshot=good, log=quiet)
        assert (p['current'], p['target'], p['only_current'], p['only_target']) == (2, 2, 2, 2)
        assert 'new_snapshot' not in p
        listed = rb.list_snapshots(ro, 'split_history')
        assert [s['snapshot_id'] for s in listed][:2] == [bad_head, bad_head - 1]
        assert any(s['snapshot_id'] == good and s['rows'] == 2 for s in listed)
        when = ro.db.execute('SELECT snapshot_time FROM lake.snapshots() WHERE snapshot_id = ?', [good]).fetchone()[0]
        assert rb.resolve_snapshot(ro, at_time=when)[0] == good  # --to-time: last snapshot at or before
    finally:
        ro.close()
    assert _rows(lake) == bad and _head(lake) == bad_head

    p = rb.rollback(lake, 'split_history', snapshot=good, apply=True, log=quiet)
    assert _rows(lake) == before
    assert p['new_count'] == 2 and p['new_snapshot'] == _head(lake) > bad_head
    assert lake.db.execute('SELECT author FROM lake.snapshots() WHERE snapshot_id = ?',
                           [p['new_snapshot']]).fetchone()[0] == 'rollback_gold.py'
    after = _head(lake)
    assert 'new_snapshot' not in rb.rollback(lake, 'split_history', snapshot=good, apply=True, log=quiet)  # no-op
    assert _head(lake) == after

    with pytest.raises(rb.Refused, match='empty'):  # the table existed but had no rows
        rb.rollback(lake, 'split_history', snapshot=empty, apply=True, log=quiet)
    with pytest.raises(rb.Refused, match='did not exist'):
        rb.rollback(lake, 'split_history', snapshot=0, apply=True, log=quiet)
    with pytest.raises(rb.Refused, match='expired or does not exist'):
        rb.rollback(lake, 'split_history', snapshot=10**9, apply=True, log=quiet)
    lake.db.execute(f"CALL ducklake_expire_snapshots('lake', versions => [{good}])")
    with pytest.raises(rb.Refused, match='expired'):
        rb.rollback(lake, 'split_history', snapshot=good, apply=True, log=quiet)
    assert _rows(lake) == before


def test_rollback_refuses_non_derived_tables(lake):
    lake.load('prices', [['AAA', '2024-01-02', 1.0, 1.0, 1.0, 1.0, 10, 'raw', 'sip', NOW]])
    snap = _head(lake)
    lake.load('prices', [['AAA', '2024-01-03', 1.0, 1.0, 1.0, 1.0, 10, 'raw', 'sip', NOW]])
    for table in ('prices', 'option_bars', 'silver.prices', 'nope'):
        with pytest.raises(rb.Refused, match='not a derived table'):
            rb.rollback(lake, table, snapshot=snap, apply=True, log=quiet)
    with pytest.raises(rb.Refused, match='not a derived table'):
        rb.list_snapshots(lake, 'prices')
    assert lake.db.execute('SELECT count(*) FROM lake.prices').fetchone()[0] == 2
    rb.check_table('silver.events_alpaca')  # silver.events_* are derived
