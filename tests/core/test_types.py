from datetime import date, datetime, timezone

import pyarrow as pa
import pytest

from lake import typed_batch

NOW = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)


def test_mixed_int_and_float_bars_become_double_and_bigint():
    rows = [('AAPL', '2026-01-02', 1, 2.5, 1, 2, 9_000_000_000, 'raw', 'sip', NOW),
            ('AAPL', '2026-01-03', 1.25, 3, 1.0, 2.75, 100, 'raw', 'sip', NOW)]
    t = typed_batch('prices', rows)
    assert t.schema.field('open').type == pa.float64() and t.schema.field('volume').type == pa.int64()
    assert t.column('open').to_pylist() == [1.0, 1.25] and t.column('volume').to_pylist() == [9_000_000_000, 100]
    assert t.column('trade_date').to_pylist() == [date(2026, 1, 2), date(2026, 1, 3)]


def test_empty_strings_nan_and_numeric_text():
    row = ('0000320193', '0001-24-1', 'non_derivative', 0, '0000000111', '2024-01-02', 'S', '200.0', '', 'D', 'D', NOW)
    t = typed_batch('insider_transactions', [row, row[:8] + (float('nan'),) + row[9:]])
    assert t.column('shares').to_pylist() == [200.0, 200.0]
    assert t.column('price_per_share').to_pylist() == [None, None]


def test_timestamps_normalised_to_utc():
    naive, z = datetime(2026, 1, 1, 9, 30), '2026-01-01T14:30:00Z'
    rows = [('KO', '2026-01-01', naive, 1.0, 1.1, 10.0, 'yfinance', NOW),
            ('KO', '2026-01-02', z, None, None, None, 'yfinance', NOW)]
    ts = typed_batch('earnings_events', rows).column('actual_announcement_at').to_pylist()
    assert ts[0] == datetime(2026, 1, 1, 9, 30, tzinfo=timezone.utc)
    assert ts[1] == datetime(2026, 1, 1, 14, 30, tzinfo=timezone.utc)


@pytest.mark.parametrize('table,row,match', [
    ('prices', ('A', '2026-01-02', 1, 1, 1, 1, 10.5, 'raw', 'iex', NOW), r'prices\.volume: cannot store 10\.5 as BIGINT'),
    ('prices', ('A', 'not-a-date', 1, 1, 1, 1, 1, 'raw', 'iex', NOW), r'prices\.trade_date'),
    ('securities', ('A', 'id', 'n', 'x', 'active', 'maybe', NOW), r'securities\.has_options'),
    ('financial_facts', ('f', 'c', 't', 'c', 'u', None, '2024-01-01', 2**40, None, 1.0, '10-K', '2024-02-01', 'a', '', NOW),
     r'financial_facts\.fiscal_year: value out of range for INTEGER'),
])
def test_bad_values_fail_loudly_with_column_name(table, row, match):
    with pytest.raises(ValueError, match=match):
        typed_batch(table, [row])
