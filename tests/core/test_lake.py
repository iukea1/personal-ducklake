"""DuckLake integration tests. Skipped when the ducklake extension can't be loaded."""
import duckdb
import pytest

from lake import Lake

NOW = '2026-11-07T00:00:00+00:00'


@pytest.fixture
def lake(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


def test_earnings_load_and_last_row_wins(lake):
    # earnings_events has no retrieved_at column; v3 failed here.
    rows = [('AAPL', '2026-10-30', '2026-10-30T20:30:00', 1.0, None, None, 'yfinance', NOW),
            ('AAPL', '2026-10-30', '2026-10-30T20:30:00', 1.1, 1.2, 9.0, 'yfinance', NOW)]
    assert lake.load('earnings_events', rows) == 1
    assert lake.db.execute('SELECT estimated_eps FROM lake.earnings_events').fetchall() == [(1.1,)]


def _fill_issuer_links(lk):
    """security_master (and options_derived, which reads it) is held until lake.issuer_links has rows."""
    lk.load('issuer_links', [('KO', '0000021344', 'sec_ticker', 'high', 'COCA COLA CO', NOW)])
    lk.sync_views()


def test_options_views(lake):
    _fill_issuer_links(lake)
    lake.load('prices', [('AAPL', '2026-11-05', 149, 149, 149, 149.0, 1, 'raw', 'sip', NOW),
                         ('AAPL', '2026-11-06', 150, 150, 150, 150.0, 1, 'raw', 'sip', NOW)])
    lake.load('treasury_yields', [('2026-11-05', 'par_nominal', '1M', 4.0, 'us_treasury', NOW),
                                  ('2026-11-05', 'par_nominal', '3M', 3.9, 'us_treasury', NOW)])
    eod = lambda c, kind, iv, delta, oi: (c, '2026-11-06', '2026-11-20', 150.0, kind, 2.0, 2.2, None,
                                          iv, delta, 10, oi, None, None, None, 'indicative', NOW)
    lake.load('options_eod', [eod('AAPL261120C00150000', 'C', 0.30, 0.50, 100),
                              eod('AAPL261120P00150000', 'P', 0.32, -0.26, 50),
                              eod('AAPL261120C00160000', 'C', 0.28, 0.24, 0)])
    d = lake.db.execute("""SELECT underlying_price, dte, moneyness, risk_free_rate, volume_oi_ratio
        FROM lake.options_derived WHERE contract = 'AAPL261120C00150000'""").fetchone()
    assert d == (150.0, 14, 1.0, 0.04, 0.1)
    s = lake.db.execute('SELECT atm_iv, put_25d_iv, call_25d_iv, put_call_oi_ratio FROM lake.options_surface_summary').fetchone()
    assert s == (0.30, 0.32, 0.28, 0.5)


def test_views_replace_v3_tables_and_depth(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    _fill_issuer_links(lk)
    lk.db.execute('DROP VIEW lake.options_derived')
    lk.db.execute('CREATE TABLE lake.options_derived (x INT)')  # simulate a v3 lake
    lk.close()
    lk = Lake(tmp_path / 'lake')
    try:
        lk.db.execute('SELECT underlying_price FROM lake.options_derived').fetchall()
        lk.load('dividends', [('KO', '1990-03-01', 0.1, 'yfinance', NOW), ('KO', '2026-03-01', 0.5, 'yfinance', NOW)])
        depth = {t: (str(lo), str(hi), n) for t, lo, hi, n in lk.depth('KO')}
        assert depth['dividends'] == ('1990-03-01', '2026-03-01', 2)
        assert 'treasury_yields' not in depth  # no symbol column
    finally:
        lk.close()


def test_load_big_ints_after_small_ones(lake):
    rows = [('AAA', f'2026-01-{d:02d}', 1.0, 1.0, 1.0, 1.0, 100, 'raw', 'iex', NOW) for d in range(1, 29)] * 200
    rows.append(('BBB', '2026-01-02', 1.0, 1.0, 1.0, 1.0, 9_000_000_000, 'raw', 'iex', NOW))
    lake.load('prices', rows)
    assert lake.db.execute("SELECT volume FROM lake.prices WHERE symbol = 'BBB'").fetchone()[0] == 9_000_000_000


def test_migrate_types_rewrites_varchar_numbers(tmp_path):
    import lake as lake_mod
    old = dict(lake_mod.TABLES)
    try:  # simulate the pre-typing schema
        lake_mod.TABLES['insider_transactions'] = (old['insider_transactions'][0], old['insider_transactions'][1]
                                                   .replace('shares DOUBLE', 'shares VARCHAR')
                                                   .replace('price_per_share DOUBLE', 'price_per_share VARCHAR'))
        try:
            lk = Lake(tmp_path / 'lake')
        except duckdb.Error as exc:
            pytest.skip(f'ducklake unavailable: {exc}')
        lk.db.execute("""INSERT INTO lake.insider_transactions VALUES
            ('1','a','non_derivative',0,'o','2024-01-01','S','200.0','',  'D','D','2026-01-01T00:00:00Z'),
            ('1','b','non_derivative',0,'o','2024-01-01','S','5',    '1.5','D','D','2026-01-01T00:00:00Z')""")
    finally:
        lake_mod.TABLES.update(old)
    assert lk.type_drift() == {'insider_transactions': [('shares', 'VARCHAR', 'DOUBLE'), ('price_per_share', 'VARCHAR', 'DOUBLE')]}
    lk.migrate_types(log=lambda *a: None)
    assert lk.type_drift() == {}
    assert lk.db.execute('SELECT shares, price_per_share FROM lake.insider_transactions ORDER BY accession_number').fetchall() == [(200.0, None), (5.0, 1.5)]
    lk.close()


def test_migrate_types_refuses_unconvertible_values(tmp_path):
    import lake as lake_mod
    old = dict(lake_mod.TABLES)
    try:
        lake_mod.TABLES['insider_transactions'] = (old['insider_transactions'][0],
                                                   old['insider_transactions'][1].replace('shares DOUBLE', 'shares VARCHAR'))
        try:
            lk = Lake(tmp_path / 'lake')
        except duckdb.Error as exc:
            pytest.skip(f'ducklake unavailable: {exc}')
        lk.db.execute("""INSERT INTO lake.insider_transactions VALUES
            ('1','a','non_derivative',0,'o','2024-01-01','S','lots',1.0,'D','D','2026-01-01T00:00:00Z')""")
    finally:
        lake_mod.TABLES.update(old)
    with pytest.raises(ValueError, match='1 values would not convert'):
        lk.migrate_types(log=lambda *a: None)
    assert lk.db.execute('SELECT shares FROM lake.insider_transactions').fetchone()[0] == 'lots'
    lk.close()


def test_migrate_types_keeps_partition_and_sort_keys(lake, monkeypatch):
    import lake as lake_mod
    from lake import PARTITIONED_BY, SORTED_BY, create_table_sql
    lk = lake
    key, ddl = lake_mod.TABLES['stock_bars_1m']
    # A partitioned minute table whose volume landed as VARCHAR. Recreated here, not by Lake(): the silver view's
    # volume < 0 rule can't bind to VARCHAR (views bind late, so dropping the table under it is fine).
    monkeypatch.setitem(lake_mod.TABLES, 'stock_bars_1m', (key, ddl.replace('volume BIGINT', 'volume VARCHAR')))
    lk.db.execute('DROP TABLE lake.stock_bars_1m')
    lk.db.execute(create_table_sql('stock_bars_1m'))
    monkeypatch.undo()
    lk.db.execute("""INSERT INTO lake.stock_bars_1m
        SELECT sym, d::TIMESTAMPTZ, d::DATE, 'regular', 1, 1, 1, 1, '100', 1, 1, 'sip', d::TIMESTAMPTZ
        FROM (VALUES ('BBB'), ('AAA')) s(sym), generate_series(DATE '2026-01-20', DATE '2026-02-10', INTERVAL 1 DAY) g(d)""")
    lk.apply_layout()  # lake options only
    assert lk.type_drift() == {'stock_bars_1m': [('volume', 'VARCHAR', 'BIGINT')]}
    lk.migrate_types(log=lambda *a: None)
    assert lk.type_drift() == {}
    assert lk.apply_layout() == []  # the swapped-in table has the declared sort and partition keys
    meta = '__ducklake_metadata_lake'
    parts = lk.db.execute(f'''SELECT pc.transform || '(' || c.column_name || ')' FROM {meta}.ducklake_partition_info pi
        JOIN {meta}.ducklake_partition_column pc USING (partition_id, table_id)
        JOIN {meta}.ducklake_table t ON t.table_id = pi.table_id AND t.end_snapshot IS NULL
        JOIN {meta}.ducklake_column c ON c.table_id = pc.table_id AND c.column_id = pc.column_id AND c.end_snapshot IS NULL
        WHERE pi.end_snapshot IS NULL AND t.table_name = 'stock_bars_1m' ORDER BY pc.partition_key_index''').fetchall()
    assert tuple(p for p, in parts) == PARTITIONED_BY['stock_bars_1m']
    sort = lk.db.execute(f'''SELECT e.expression FROM {meta}.ducklake_sort_info s
        JOIN {meta}.ducklake_sort_expression e USING (sort_id, table_id)
        JOIN {meta}.ducklake_table t USING (table_id)
        WHERE s.end_snapshot IS NULL AND t.end_snapshot IS NULL AND t.table_name = 'stock_bars_1m'
        ORDER BY e.sort_key_index''').fetchall()
    assert tuple(k for k, in sort) == SORTED_BY['stock_bars_1m']
    files = [f for f, in lk.db.execute("SELECT data_file FROM ducklake_list_files('lake', 'stock_bars_1m')").fetchall()]
    assert {f.split('year=2026/')[1].split('/')[0] for f in files} == {'month=1', 'month=2'}  # rewritten partitioned
    assert lk.db.execute('SELECT count(*), sum(volume) FROM lake.stock_bars_1m').fetchone() == (44, 4400)


def test_ddl_columns_split_on_top_level_commas_only():
    from lake import TABLES, column_types, ddl_columns, fields
    for table, (_, ddl) in TABLES.items():  # same answer as the old split-on-every-comma for every table today
        assert column_types(table) == [tuple(s.strip().split(' ')[:2]) for s in ddl.split(',')]
        assert fields(table) == [s.strip().split(' ')[0] for s in ddl.split(',')]
    assert ddl_columns('a DECIMAL(10,2), b STRUCT(x INTEGER, y VARCHAR[]), c MAP(VARCHAR, BIGINT), d BIGINT[]') == [
        ('a', 'DECIMAL(10,2)'), ('b', 'STRUCT(x INTEGER, y VARCHAR[])'), ('c', 'MAP(VARCHAR, BIGINT)'), ('d', 'BIGINT[]')]


def test_delete_where_in_then_append(lake):
    row = lambda sym, d, c: (sym, d, c, c, c, c, 1, 'raw', 'iex', NOW)
    lake.load('prices', [row('A', '2026-01-02', 1.0), row('B', '2026-01-02', 2.0)])
    lake.delete_where_in('prices', 'symbol', ['A'])
    lake.load('prices', [row('A', '2026-01-02', 3.0)], append=True)
    assert lake.db.execute('SELECT symbol, close FROM lake.prices ORDER BY 1').fetchall() == [('A', 3.0), ('B', 2.0)]
    with pytest.raises(ValueError):
        lake.delete_where_in('prices', 'symbol; DROP TABLE x', ['A'])


def test_transaction_rolls_back_any_error_and_retries_commit_conflicts(lake, tmp_path, monkeypatch):
    """lake.transaction: a non-conflict error rolls back (no retry) and leaves the connection usable; a real commit
    conflict (a second writer on the same table) reruns the body; the last conflict raises, rolled back too."""
    import lake as lake_mod
    sleeps = []
    monkeypatch.setattr(lake_mod.time, 'sleep', sleeps.append)
    db, other = lake.db, Lake(tmp_path / 'lake')
    lake.load('profiles', [('KO', 'Consumer', 'Beverages', 'EQUITY', NOW)])
    count = lambda: db.execute('SELECT count(*), min(sector) FROM lake.profiles').fetchone()

    def bad():  # a conversion error mid-transaction (as an INSERT of a bad value would raise)
        db.execute('DELETE FROM lake.profiles')
        db.execute("SELECT 'x'::INTEGER")
    with pytest.raises(duckdb.ConversionException):
        lake_mod.transaction(db, bad, attempts=3)
    assert count() == (1, 'Consumer') and sleeps == []  # rolled back, not retried, the connection works

    calls = []

    def write(conflicts):
        def body():
            calls.append(1)
            db.execute("UPDATE lake.profiles SET sector = 'Staples'")
            if len(calls) <= conflicts:  # another writer commits to the table first: our COMMIT conflicts
                other.db.execute("UPDATE lake.profiles SET industry = 'Soft drinks'")
            return 'done'
        return body
    logged = []
    assert lake_mod.transaction(db, write(2), attempts=3, wait=1, log=logged.append) == 'done'
    assert len(calls) == 3 and sleeps == [1, 2] and len(logged) == 2 and count() == (1, 'Staples')
    calls.clear()
    with pytest.raises(duckdb.TransactionException):
        lake_mod.transaction(db, write(9), attempts=2, wait=1)
    assert len(calls) == 2 and count() == (1, 'Staples')

    tries = []

    def conflict():
        tries.append(1)
        raise duckdb.TransactionException('conflict')
    with pytest.raises(duckdb.TransactionException):  # retry_conflicts: no BEGIN/COMMIT, same retry rule
        lake_mod.retry_conflicts(conflict, attempts=3, wait=0.5)
    assert len(tries) == 3 and sleeps[-2:] == [0.5, 1.0]
    other.close()


def test_apply_layout_is_idempotent_and_compaction_sorts(lake):
    from lake import LAKE_OPTIONS
    # Tables are created with their sort and partition keys inline, so a new lake only needs the options.
    assert lake.apply_layout() == [f'{n}={v}' for n, v in LAKE_OPTIONS.items()]
    assert lake.apply_layout() == []  # no snapshot churn on later runs
    for sym in ('ZZZ', 'AAA', 'MMM'):  # three appends -> three files, written out of order
        lake.load('prices', [(sym, f'2026-01-{d:02d}', 1, 1, 1, 1, 1, 'raw', 'iex', NOW) for d in range(20, 0, -1)],
                  append=True)
    lake.db.execute("CALL ducklake_merge_adjacent_files('lake', 'prices')").fetchall()
    assert lake.db.execute("SELECT file_count FROM ducklake_table_info('lake') WHERE table_name = 'prices'").fetchone() == (1,)
    path = lake.db.execute("SELECT data_file FROM ducklake_list_files('lake', 'prices')").fetchone()[0]
    rows = lake.db.execute(f"SELECT symbol, trade_date FROM read_parquet('{path}')").fetchall()
    assert rows == sorted(rows)
    codec = lake.db.execute(f"SELECT DISTINCT compression FROM parquet_metadata('{path}')").fetchall()
    assert codec == [('ZSTD',)]


def _bar(sym, d, high=2.0, low=1.0, close=1.5, volume=10):
    return (sym, d, 1.5, high, low, close, volume, 'raw', 'sip', NOW)


def test_silver_view_normalizes_and_excludes_rejected_rows(lake):
    rows = [_bar(' aapl ', '2026-01-02'),  # large table: a malformed key is rejected, not rewritten (file skipping)
            _bar('AAPL', '2026-01-05', high=0.5),  # high < low (and close outside)
            _bar('AAPL', '2026-01-06', volume=0)]  # flag only: stays in silver
    assert lake.load('prices', rows) == 3  # bronze keeps every row as received
    assert lake.db.execute('SELECT symbol, trade_date::VARCHAR FROM lake.silver.prices ORDER BY 2').fetchall() == [
        ('AAPL', '2026-01-06')]
    lake.load('dividends', [(' ko ', '2026-01-02', 0.5, 'yfinance', NOW)])  # small table: normalized in silver
    assert lake.db.execute('SELECT symbol FROM lake.silver.dividends').fetchall() == [('KO',)]
    assert [c[0] for c in lake.db.execute('DESCRIBE lake.silver.prices').fetchall()] == [
        c[0] for c in lake.db.execute('DESCRIBE lake.prices').fetchall()]
    lake.load('sec_filings', [('320193', '0000320193-26-000001', '10-K', '2026-01-02', None, None, None, NOW)])
    assert lake.db.execute('SELECT count(*) FROM lake.silver.sec_filings').fetchall() == [(0,)]  # unpadded CIK
    assert lake.db.execute('SELECT issuer_cik FROM lake.sec_filings').fetchall() == [('320193',)]


def test_silver_quarantine_lists_rejected_rows_with_rule(lake):
    lake.load('prices', [_bar('AAPL', '2026-01-02'), _bar('AAPL', '2026-01-05', high=0.5)])
    q = lake.db.execute("SELECT table_name, rule, row_key, row_json::JSON->>'high' FROM lake.silver.quarantine "
                        'ORDER BY rule').fetchall()
    assert q == [('prices', 'high_below_low', 'AAPL|2026-01-05|raw|sip', '0.5'),
                 ('prices', 'open_close_outside_range', 'AAPL|2026-01-05|raw|sip', '0.5')]


def test_silver_drops_placeholder_runs_of_20_sessions(lake):
    from datetime import date, timedelta
    from stock_lake.core.contracts import PLACEHOLDER_RUN
    days = [date(2026, 1, 5) + timedelta(d) for d in range(60)]
    days = [d for d in days if d.weekday() < 5]  # 44 sessions
    lake.load('trading_calendar', [(d, '09:30', '16:00', False, '04:00', '20:00', d, NOW) for d in days])
    n = PLACEHOLDER_RUN
    rows = [_bar('HALT', d, volume=0 if 2 <= i < 2 + n else 10) for i, d in enumerate(days[:n + 4])]  # a run of n
    rows += [_bar('THIN', d, volume=0 if 2 <= i < 1 + n else 10) for i, d in enumerate(days[:n + 4])]  # a run of n - 1
    rows += [_bar('TAIL', d, volume=0 if i >= 3 else 10) for i, d in enumerate(days)]  # stops trading for good
    rows += [_bar('GAPS', d, volume=0) for i, d in enumerate(days) if i % 2]  # zero bars, never two sessions in a row
    lake.load('prices', rows)
    got = dict(lake.db.execute('SELECT symbol, count(*) FROM lake.silver.prices GROUP BY 1').fetchall())
    assert got == {'HALT': 4, 'THIN': n + 4, 'TAIL': 3, 'GAPS': len(days) // 2}
    q = lake.db.execute("SELECT row_key.split('|')[1], count(*), min(row_json::JSON->>'zero_volume_run') "
                        "FROM lake.silver.quarantine WHERE rule = 'placeholder_run' GROUP BY 1 ORDER BY 1").fetchall()
    assert q == [('HALT', n, str(n)), ('TAIL', len(days) - 3, str(len(days) - 3))]
    assert lake.db.execute("SELECT count(*) FROM lake.silver.prices WHERE symbol = 'HALT' AND trade_date >= ?",
                           [days[2]]).fetchall() == [(2,)]  # a date filter sees the same rows


def test_requires_guard_keeps_view_until_its_table_has_rows(lake):
    import lake_views
    lake_views.VIEWS['guarded_probe'] = {'doc': 'probe', 'columns': {}, 'requires': ['silver.events_alpaca'],
                                         'sql': 'SELECT count(*) AS n FROM lake.silver.events_alpaca'}
    try:
        assert 'guarded_probe' not in lake.sync_views()
        assert not lake.db.execute("SELECT 1 FROM duckdb_views() WHERE view_name = 'guarded_probe'").fetchall()
        lake.load('silver.events_alpaca', [('a1', 'alpaca', 'KO', 'cash_dividend', '2026-03-02', 'source', None, 0.5,
                                            'USD', None, None, None, None, None, None, None, None, NOW, '{}', NOW)])
        assert lake.sync_views() == ['guarded_probe']
        assert lake.db.execute('SELECT n FROM lake.guarded_probe').fetchall() == [(1,)]
        lake.db.execute('DELETE FROM lake.silver.events_alpaca')
        lake_views.VIEWS['guarded_probe']['sql'] += ' WHERE true'  # changed definition, table empty again: kept
        assert lake.sync_views() == []
        assert '[definition' in lake.db.execute(
            "SELECT comment FROM duckdb_views() WHERE view_name = 'guarded_probe'").fetchone()[0]
    finally:
        del lake_views.VIEWS['guarded_probe']


def test_schema_qualified_tables_load_and_layout(lake):
    from lake import LAKE_OPTIONS
    assert lake.load('silver.events_yfinance', [('y1', 'yfinance', 'KO', 'cash_dividend', '2026-03-02', 'source', None,
                                                 0.5, 'USD', None, None, None, None, None, None, None, None, NOW, '{}',
                                                 NOW)]) == 1
    lake.delete_where_in('silver.events_yfinance', 'source_id', ['y1'])
    assert lake.db.execute('SELECT count(*) FROM lake.silver.events_yfinance').fetchone() == (0,)
    assert lake.apply_layout() == [f'{n}={v}' for n, v in LAKE_OPTIONS.items()]
    assert lake.apply_layout() == []
    assert lake.type_drift() == {}
    assert lake.sync_comments() == 0


def _insider(accession, tx_date):
    return ('0000919574', accession, 'non_derivative', 0, '1', tx_date, 'S', 1.0, 1.0, 'D', 'D', NOW)


def test_insider_date_rule_is_tied_to_the_accession_year_not_today(lake):
    import contracts
    lake.load('insider_transactions', [_insider('0000919574-06-005011', '2026-12-18'),  # typo for 2006-12-18
                                       _insider('0000919574-06-005012', '2006-12-19'),
                                       _insider('0000919574-06-005013', '2007-01-03')])  # year after: allowed
    assert lake.db.execute('SELECT accession_number FROM lake.silver.insider_transactions ORDER BY 1').fetchall() == [
        ('0000919574-06-005012',), ('0000919574-06-005013',)]
    # Once the calendar passes the typo date, a current_date bound alone would let it in; this rule doesn't.
    broken = contracts.any_broken('insider_transactions').replace('current_date', "DATE '2100-01-01'")
    assert lake.db.execute(f'SELECT t.accession_number FROM lake.insider_transactions t WHERE {broken}').fetchall() == [
        ('0000919574-06-005011',)]


def test_view_reading_a_derived_table_is_held_without_explicit_requires(lake):
    import lake_views
    from lake import view_requires
    assert view_requires({'sql': 'SELECT * FROM lake.main.split_history JOIN lake.silver.events_yfinance USING (symbol) '
                                 'JOIN lake.issuer_links USING (symbol) JOIN lake.prices USING (symbol)'}) == [
        'issuer_links', 'silver.events_yfinance', 'split_history']
    lake_views.VIEWS['derived_probe'] = {'doc': 'probe', 'columns': {}, 'sql': 'SELECT count(*) AS n FROM lake.issuer_links'}
    try:
        assert 'derived_probe' not in lake.sync_views()
        assert not lake.db.execute("SELECT 1 FROM duckdb_views() WHERE view_name = 'derived_probe'").fetchall()
        lake.load('issuer_links', [('KO', '0000021344', 'sec_ticker', 'high', 'COCA COLA CO', NOW)])
        assert 'derived_probe' in lake.sync_views()  # with security_master and the views reading it
        assert lake.db.execute('SELECT n FROM lake.derived_probe').fetchall() == [(1,)]
    finally:
        del lake_views.VIEWS['derived_probe']


def test_check_data_reports_a_failing_check_and_carries_on(lake, capsys):
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / 'scripts' / 'check_data.py'
    spec = importlib.util.spec_from_file_location('check_data', path)
    check_data = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check_data)
    assert check_data.run_check(lake, 'bad cast', 'warn', "SELECT 'x'::INTEGER AS v") == 1
    assert check_data.run_check(lake, 'missing table', 'error', 'SELECT * FROM lake.no_such_table') == 0  # skipped
    assert check_data.run_check(lake, *check_data.UNDECLARED) == 0  # warn
    lake.db.execute('CREATE TABLE lake.stray (x INT)')
    lake.db.execute('INSERT INTO lake.stray VALUES (1)')
    assert check_data.run_check(lake, *check_data.UNDECLARED) == 0
    out = capsys.readouterr().out
    assert 'ERROR  bad cast: check failed: ConversionException' in out
    assert 'skip  missing table' in out
    assert "('main', 'stray'" in out


def test_market_gold_implied_vol_round_trips():
    """market_gold's numpy Black-Scholes (no scipy): price -> IV -> price, and NaN below intrinsic."""
    import numpy as np
    import market_gold as mg
    S, K, T, r, q = np.array([600.0, 600, 600]), np.array([570.0, 600, 640]), np.array([0.08, 0.08, 0.08]), 0.04, 0.012
    is_call = np.array([False, True, True])
    sig = np.array([0.25, 0.18, 0.15])
    px = mg.bs_price(is_call, S, K, T, r, q, sig)
    assert np.allclose(mg.implied_vol(px, is_call, S, K, T, r, q), sig, atol=1e-6)
    assert np.isnan(mg.implied_vol(np.array([0.5]), np.array([False]), 600.0, 700.0, 0.08, r, q))[0]
    assert abs(mg.bs_delta(True, 600.0, 600.0, 0.08, r, q, 0.18) - 0.5) < 0.06


def test_breadth_picks_up_late_prices_for_old_sessions(lake):
    """market_breadth_daily: prices that arrive after a build for a session older than the redo window (a stalled
    loader catching up) are recomputed from that session forward, and the result equals a full rebuild."""
    from datetime import date, datetime, timedelta, timezone

    import market_gold as mg
    from lake import fields
    t1 = '2026-01-01T00:00:00+00:00'
    days = [str(date(2026, 10, 1) + timedelta(d)) for d in range(40)]
    days = [d for d in days if date.fromisoformat(d).weekday() < 5][:12]
    lake.load('trading_calendar', [(d, '09:30', '16:00', False, '04:00', '20:00', d, t1) for d in days])
    _fill_issuer_links(lake)
    ev = dict.fromkeys(fields('corporate_events'))
    ev.update(event_id='e1', symbol='ZZZ', event_type='split', ex_date='2020-01-02', status='suppressed')
    lake.load('corporate_events', [tuple(ev.values())])

    def bar(sym, i, at):
        px = 100.0 + (i if sym != 'CCC' else -i)
        return (sym, days[i], px, px, px, px, 50000, 'raw', 'sip', at)
    late = range(2, 4)  # CCC's bars for sessions 2-3 arrive after the first build
    lake.load('prices', [bar(s, i, t1) for s in ('AAA', 'BBB', 'CCC') for i in range(len(days))
                         if not (s == 'CCC' and i in late)])
    lake.sync_views()
    assert mg.build_table(lake.db, 'market_breadth_daily')['mode'] == 'full'
    universe = lambda: lake.db.execute('SELECT universe FROM lake.market_breadth_daily WHERE trade_date = ?',
                                       [days[2]]).fetchone()[0]
    assert universe() == 2

    lake.load('prices', [bar('CCC', i, datetime.now(timezone.utc).isoformat()) for i in late])
    res = mg.build_table(lake.db, 'market_breadth_daily')
    assert res['mode'] == 'incremental' and str(res['since']) == days[2]  # not the redo window's days[-5]
    assert universe() == 3

    def rows():
        cols = ', '.join(c for c in fields('market_breadth_daily') if c != 'derived_at')
        return lake.db.execute(f'SELECT {cols} FROM lake.market_breadth_daily ORDER BY trade_date').fetchall()
    incremental = rows()
    assert mg.build_table(lake.db, 'market_breadth_daily', full=True)['mode'] == 'full'
    assert incremental == rows()


def test_option_volume_class_by_security_type_and_volume_adj(lake):
    """option_volume_daily (LOGIC_VERSION 4): class by security type whatever the listing status today (a renamed
    ticker takes its successor's quote_type; a delisted company with only an Alpaca name or CIK is equity, a fund name
    etf; a bankrupt Q rename equity); volume_adj divides by the applied split factor before ex_date; premium_usd =
    volume x vwap x 100; listed = a price in the newest 10 price sessions and no merger/rename on or after it, and an
    incremental run rewrites the older rows of a ticker whose listed changed; the appended columns are added and
    filled in table order."""
    import json
    from datetime import date, timedelta

    import market_gold as mg
    from lake import fields
    days = [str(date(2026, 10, 1) + timedelta(d)) for d in range(20)]
    days = [d for d in days if date.fromisoformat(d).weekday() < 5][:14]
    lake.load('trading_calendar', [(d, '09:30', '16:00', False, '04:00', '20:00', d, NOW) for d in days])
    _fill_issuer_links(lake)
    lake.load('profiles', [('AAA', 'Tech', 'Software', 'EQUITY', NOW), ('EEE', None, None, 'ETF', NOW),
                           ('NEWT', 'Tech', 'Software', 'EQUITY', NOW), ('SPL', 'Tech', 'Chips', 'EQUITY', NOW),
                           ('MRG', 'Tech', 'Software', 'EQUITY', NOW)])
    lake.load('securities', [('GONE', 'g1', 'Gone Corp. Common Stock', 'NYSE', 'inactive', False, NOW),
                             ('FND', 'f1', 'Old Theme ETF', 'ARCA', 'inactive', False, NOW),
                             ('NEWT', 'n1', 'Newt Inc. Common Stock', 'NASDAQ', 'active', True, NOW)])
    px = lambda sym, ds: [(sym, d, 10.0, 10.0, 10.0, 10.0, 1000, 'raw', 'sip', NOW) for d in ds]
    lake.load('prices', px('AAA', days) + px('EEE', days) + px('NEWT', days) + px('SPL', days) + px('MRG', days)
              + px('GONE', days[:2]))
    rename = lambda i, old, new: (i, new, 'name_changes', '2026-09-01',
                                  json.dumps({'old_symbol': old, 'new_symbol': new}), NOW)
    lake.load('actions', [rename('nc1', 'OLDT', 'NEWT'), rename('nc2', 'SAVE', 'SAVEQ')])
    ev = dict.fromkeys(fields('corporate_events'))
    ev.update(event_id='s1', symbol='SPL', event_type='forward_split', ex_date=days[2], factor_kind='split',
              price_factor=0.1, status='applied')
    lake.load('corporate_events', [tuple(ev.values())])

    def bar(root, day, kind='C', volume=10, vwap=2.0):
        occ = f"{root}261120{kind}00010000"
        return (occ, root, '2026-11-20', kind, 10.0, day, 2.0, 2.0, 2.0, 2.0, volume, vwap, 1, 'historical', NOW)
    roots = ('AAA', 'EEE', 'OLDT', 'GONE', 'FND', 'SAVE', 'ZZZW', 'SPXW', 'SPL', 'MRG')
    lake.load('option_bars', [bar(r, d) for r in roots for d in days[:8]] + [bar('AAA', days[0], 'P', 4, None)])
    lake.sync_views()
    old = 'trade_date DATE, ticker VARCHAR, kind VARCHAR, volume BIGINT, bars INTEGER, class VARCHAR, logic_version INTEGER, derived_at TIMESTAMPTZ'
    lake.db.execute('DROP TABLE lake.option_volume_daily')
    lake.db.execute(f'CREATE TABLE lake.option_volume_daily ({old})')  # the table before the appended columns
    assert mg.build_table(lake.db, 'option_volume_daily')['mode'] == 'full'
    per = lambda col: dict(lake.db.execute(f'SELECT ticker, any_value({col}) FROM lake.option_volume_daily '
                                           'GROUP BY 1').fetchall())
    assert per('class') == {'AAA': 'equity', 'EEE': 'etf', 'OLDT': 'equity', 'GONE': 'equity', 'FND': 'etf',
                            'SAVE': 'equity', 'ZZZW': 'other', 'SPX': 'index', 'SPL': 'equity', 'MRG': 'equity'}
    listed = {'AAA': True, 'EEE': True, 'OLDT': False, 'GONE': False, 'FND': False, 'SAVE': False, 'ZZZW': False,
              'SPX': True, 'SPL': True, 'MRG': True}
    assert per('listed') == listed
    adj = lake.db.execute("SELECT trade_date::VARCHAR, volume, round(volume_adj, 6) FROM lake.option_volume_daily "
                          "WHERE ticker = 'SPL' ORDER BY 1 LIMIT 3").fetchall()
    assert adj == [(days[0], 10, 100.0), (days[1], 10, 100.0), (days[2], 10, 10.0)]
    prem = lake.db.execute("SELECT premium_usd FROM lake.option_volume_daily WHERE ticker = 'AAA' AND kind = 'P'"
                           ).fetchone()[0]
    assert prem == 4 * 2.0 * 100  # vwap NULL -> close
    assert [r[0] for r in lake.db.execute('DESCRIBE lake.option_volume_daily').fetchall()] == fields('option_volume_daily')

    # MRG is acquired on its last price day: the incremental run flips it on every row, also the older sessions
    lake.load('actions', [('m1', 'MRG', 'cash_mergers', days[-1],
                           json.dumps({'acquiree_symbol': 'MRG', 'effective_date': days[-1]}), NOW)])
    lake.sync_views()
    res = mg.build_table(lake.db, 'option_volume_daily')
    assert res['mode'] == 'incremental' and str(res['since']) > days[0]
    assert per('listed') == listed | {'MRG': False}
    assert lake.db.execute("SELECT count(DISTINCT listed), count(*) FROM lake.option_volume_daily WHERE ticker = 'MRG'"
                           ).fetchone() == (1, 8)


def test_activity_incremental_equals_full_rebuild(lake):
    """activity.py: an incremental run after new source rows (a late Form 4 with an old transaction date, a 4/A that
    repeats a line, a new rating, a new and a re-delivered news article) leaves the tables equal to a full rebuild."""
    import activity
    from lake import fields
    t1, t2 = '2026-11-01T12:00:00+00:00', '2026-11-07T12:00:00+00:00'
    cal = [(d, '09:30', '16:00', False, '04:00', '20:00', d, t1) for d in
           ('2026-10-29', '2026-10-30', '2026-11-02', '2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06')]
    lake.load('trading_calendar', cal)
    lake.load('actions', [('a1', 'KO', 'cash_dividends', '2026-01-02', '{}', t1)])
    lake.load('issuer_ticker_map', [('0000021344', 'KO', 'COCA COLA CO', t1)])
    lake.load('issuer_links', [('KO', '0000021344', 'sec_current', 'high', 'COCA COLA CO', t1)])
    lake.load('prices', [_bar('KO', '2026-10-30'), _bar('KO', '2026-11-02')])

    def ins(acc, idx, d, code, shares, px, at, ad='A'):
        return ('0000021344', acc, 'non_derivative', idx, '0000000001', d, code, shares, px, ad, 'D', at)
    lake.load('insider_transactions', [ins('0000021344-26-000001', 0, '2026-10-29', 'P', 1000, 50.0, t1),
                                       ins('0000021344-26-000001', 1, '2026-10-29', 'P', 1000, 50.0, t1),
                                       ins('0000021344-26-000002', 0, '2026-10-30', 'S', 10, 50.0, t1, 'D'),
                                       ins('0000021344-26-000002', 1, '2026-10-30', 'F', 5, 50.0, t1, 'D')])
    lake.load('analyst_rating_changes', [('KO', '2026-10-30T13:00:00+00:00', 'Firm A', 'up', 'Neutral', 'Buy', 'Raises',
                                          70.0, 60.0, t1)])

    def news(i, created, syms, at, updated=None):
        return (i, created, updated or created, f'h{i}', None, 'a', 'benzinga', 'u', syms, at)
    lake.load('news', [news(1, '2026-11-02T15:00:00+00:00', 'KO,PEP', t1), news(2, '2026-11-02T22:00:00+00:00', 'KO', t1)])
    lake.sync_views()  # news_symbols waits for news and its other required tables
    assert {r['mode'] for r in activity.build_all(lake.db).values()} == {'full'}

    # New arrivals: a 4/A repeating one of the two identical P lines, a late filing with an old date, a new rating,
    # a new KO article for session 2026-11-03 and article 2 (also 2026-11-03: after the close) re-delivered edited.
    lake.load('insider_transactions', [ins('0000021344-26-000009', 0, '2026-10-29', 'P', 1000, 50.0, t2),
                                       ins('0000021344-26-000010', 0, '2025-06-02', 'G', 100, 0.0, t2, 'D')])
    lake.load('analyst_rating_changes', [('KO', '2026-11-05T13:00:00+00:00', 'Firm B', 'main', 'Buy', 'Buy', 'Lowers',
                                          65.0, 70.0, t2)])
    lake.load('news', [news(3, '2026-11-03T14:00:00+00:00', 'KO', t2),
                       news(2, '2026-11-02T22:00:00+00:00', 'KO', t2, updated='2026-11-03T01:00:00+00:00')])
    res = activity.build_all(lake.db)
    assert {r['mode'] for r in res.values()} == {'incremental'}
    assert not any(r.get('refused') for r in res.values())

    def rows(t):
        cols = ', '.join(c for c in fields(t) if c != 'derived_at')
        return sorted(lake.db.execute(f'SELECT {cols} FROM lake.{t}').fetchall(), key=str)
    incremental = {t: rows(t) for t in activity.BUILDERS}
    assert {r['mode'] for r in activity.build_all(lake.db, full=True).values()} == {'full'}
    assert incremental == {t: rows(t) for t in activity.BUILDERS}
    assert lake.db.execute("SELECT count(*) FILTER (WHERE is_duplicate), count(*) FILTER (WHERE ticker = 'KO'), "
                           'count(*) FROM lake.insider_activity').fetchone() == (1, 6, 6)
    assert lake.db.execute('SELECT action, grade_change, round(pt_change_pct, 4) FROM lake.analyst_actions '
                           'ORDER BY graded_at').fetchall() == [('upgrade', 1, 0.1667), ('target_only', 0, -0.0714)]
    assert lake.db.execute("SELECT session_date::VARCHAR, articles FROM lake.news_mentions_daily WHERE ticker = 'KO' "
                           'ORDER BY 1').fetchall() == [('2026-11-02', 1), ('2026-11-03', 2)]


def _shared(lk):
    """Act as the shared (Postgres) lake: views and comments sync only from the deployed release."""
    lk.local = False
    return lk


def _view_comment_in_catalog(lk, name):
    row = lk.db.execute("SELECT comment FROM duckdb_views() WHERE view_name = ?", [name]).fetchone()
    return row[0] if row else None


def test_release_gate_skips_syncs_until_deployed(lake, capsys):
    import lake_views
    from lake import release_hash
    _shared(lake)
    lake_views.VIEWS['gate_probe'] = {'doc': 'probe', 'columns': {}, 'sql': 'SELECT 1 AS n'}
    try:
        assert lake.deployed_release() is None
        assert lake.sync_views() == [] and lake.sync_comments() == 0
        # every differing view counts, those the requires guard holds on this empty lake too
        n = len(lake.pending_views())
        assert n > 1 and capsys.readouterr().err.startswith(
            f'lake: {n} views differ from the deployed release; run `lake deploy`')
        assert _view_comment_in_catalog(lake, 'gate_probe') is None
        r = lake.deploy(git_sha='abc123')
        assert r['recorded'] and r['previous'] is None and 'gate_probe' in r['views']
        assert lake.db.execute('SELECT content_hash, git_sha FROM lake.lake_releases').fetchall() == [
            (release_hash(), 'abc123')]
        assert lake.db.execute('SELECT n FROM lake.gate_probe').fetchall() == [(1,)]
        assert not lake.deploy()['recorded']  # same hash: no second row
        assert lake.db.execute('SELECT count(*) FROM lake.lake_releases').fetchone() == (1,)
        # A checkout with another spec (worktree, old image) changes nothing and says so.
        lake_views.VIEWS['gate_probe']['sql'] = 'SELECT 2 AS n'
        assert lake.sync_views() == []
        assert f'lake: {len(lake.pending_views())} views differ' in capsys.readouterr().err
        assert lake.db.execute('SELECT n FROM lake.gate_probe').fetchall() == [(1,)]
        assert lake.sync_views(force=True) == ['gate_probe']
        assert lake.db.execute('SELECT n FROM lake.gate_probe').fetchall() == [(2,)]
    finally:
        del lake_views.VIEWS['gate_probe']


def test_release_gate_matching_hash_releases_held_view(lake, capsys):
    import lake_views
    _shared(lake)
    lake_views.VIEWS['held_probe'] = {'doc': 'probe', 'columns': {}, 'requires': ['silver.events_alpaca'],
                                      'sql': 'SELECT count(*) AS n FROM lake.silver.events_alpaca'}
    try:
        r = lake.deploy()
        assert r['recorded'] and 'held_probe' not in r['views']
        assert 'held_probe' in lake.pending_views()
        lake.load('silver.events_alpaca', [('a1', 'alpaca', 'KO', 'cash_dividend', '2026-03-02', 'source', None, 0.5,
                                            'USD', None, None, None, None, None, None, None, None, NOW, '{}', NOW)])
        assert lake.release_gate()
        assert lake.sync_views() == ['held_probe']  # derive on the released code still releases it
        assert lake.db.execute('SELECT n FROM lake.held_probe').fetchall() == [(1,)]
        assert capsys.readouterr().err == ''
    finally:
        del lake_views.VIEWS['held_probe']


def test_local_lake_always_syncs(lake):
    import lake_views
    assert lake.local and lake.deployed_release() is None
    lake_views.VIEWS['local_probe'] = {'doc': 'probe', 'columns': {}, 'sql': 'SELECT 1 AS n'}
    try:
        assert lake.sync_views() == ['local_probe']
    finally:
        del lake_views.VIEWS['local_probe']
