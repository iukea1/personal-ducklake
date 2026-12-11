"""lake.quarantine_summary: written by scripts/derive.py from resolve_events.contract_counts, read by /issues."""
import importlib.util
from pathlib import Path

import duckdb
import pytest

import duckpond_issues
import resolve_events as R
from lake import Lake

NOW = '2026-11-07T00:00:00+00:00'


def load_derive():
    spec = importlib.util.spec_from_file_location(
        'derive_script', Path(__file__).resolve().parents[2] / 'scripts' / 'derive.py')
    D = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(D)
    return D


def test_summary_written_from_contract_counts_and_kept_when_empty(tmp_path):
    D = load_derive()
    try:
        lake = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    try:
        assert duckpond_issues._summary_counts(lake.db) is None  # empty table: /issues falls back to the view
        lake.load('prices', [('KO', '2024-01-02', 60.0, 59.0, 61.0, 60.0, 100, 'raw', 'sip', NOW),  # high < low
                             ('KO', '2024-01-03', 60.0, 61.0, 59.0, 60.0, 0, 'raw', 'sip', NOW)])  # flag volume_zero
        # the silver events build's own count, plus the rescan of the built table (0) under the same rule: summed
        R.contract_counts(lake.db, [('silver.events_alpaca', 'symbol_invalid', 'reject', 3)], log=lambda *a: None)
        assert D.quarantine_summary(lake) > 0
        q = lambda sql: lake.db.execute(sql).fetchall()
        got = q("SELECT table_name, rule, action, rows FROM lake.quarantine_summary WHERE rows > 0 ORDER BY ALL")
        assert got == [('prices', 'high_below_low', 'reject', 1), ('prices', 'open_close_outside_range', 'reject', 1),
                       ('prices', 'volume_zero', 'flag', 1), ('silver.events_alpaca', 'symbol_invalid', 'reject', 3)]
        # the bronze reject counts are those of the silver.quarantine view
        assert q("SELECT table_name, rule, count(*) FROM lake.silver.quarantine GROUP BY ALL ORDER BY ALL") == \
            q("SELECT table_name, rule, rows FROM lake.quarantine_summary WHERE action = 'reject' AND rows > 0 "
              "AND table_name NOT LIKE 'silver.%' ORDER BY ALL")
        s = duckpond_issues._summary_counts(lake.db)
        assert s['counts'][0] == {'table_name': 'silver.events_alpaca', 'rule': 'symbol_invalid', 'n': 3}
        assert set(R.CONTRACT_SKIP) <= set(s['not_counted'])  # option_bars, financial_facts, the minute tables
        before = q('SELECT * FROM lake.quarantine_summary ORDER BY ALL')
        lake.db.execute('DELETE FROM temp.contract_counts')  # nothing counted: the table is left as it was
        assert D.quarantine_summary(lake) == 0
        assert q('SELECT * FROM lake.quarantine_summary ORDER BY ALL') == before
    finally:
        lake.close()
