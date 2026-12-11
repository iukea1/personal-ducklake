"""maintain_lake SQL generation and tiered compaction (local SQLite lake, never prod)."""
import duckdb
import pytest

from stock_lake.ops import maintain_lake as ml


def test_merge_call_sql():
    assert ml.merge_call('t', 'main') == ("CALL ducklake_merge_adjacent_files('lake', ?, schema => ?)", ['t', 'main'])
    sql, params = ml.merge_call('t', 'silver', max_file_size=8, min_file_size=1, max_compacted_files=200)
    assert sql == ("CALL ducklake_merge_adjacent_files('lake', ?, max_file_size => ?, min_file_size => ?, "
                   "max_compacted_files => ?, schema => ?)")
    assert params == ['t', 8, 1, 200, 'silver']
    assert 'max_compacted_files' not in ml.merge_call('t', 'main', max_compacted_files=0)[0]


def test_tier_target_sql():
    assert ml.tier_target_sql('main', 'option_bars_1m', '5MB') == \
        "ALTER TABLE lake.main.option_bars_1m SET (target_file_size = '5MB')"
    assert ml.tier_target_sql('main', 'x', None) == 'ALTER TABLE lake.main.x RESET (target_file_size)'


def test_tiered_tables_and_tiers():
    assert {'option_bars_1m', 'stock_bars_1m'} <= ml.TIERED_TABLES
    assert [(lo, hi, t) for lo, hi, t in ml.TIERS] == [(0, 1 << 20, '5MB'), (1 << 20, 10 << 20, '32MB'),
                                                       (10 << 20, 64 << 20, '128MB')]


class Recorder:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((sql, params))
        return self

    def fetchall(self):
        return []


def test_compact_tiers_resets_target_even_on_error():
    db = Recorder()
    ml.compact_tiers(db, 'main', 'option_bars_1m', 200, run=lambda label, fn: fn())
    sqls = [c[0] for c in db.calls]
    assert sqls[0].endswith("SET (target_file_size = '5MB')")
    assert sqls[-1].endswith('RESET (target_file_size)')
    assert sum('merge_adjacent' in s for s in sqls) == 3

    def boom(label, fn):
        if 'tier merge' in label:
            raise RuntimeError('x')
        return fn()
    db = Recorder()
    with pytest.raises(RuntimeError):
        ml.compact_tiers(db, 'main', 'option_bars_1m', run=boom)
    assert db.calls[-1][0].endswith('RESET (target_file_size)')


def test_tiered_compaction_runs_on_local_lake(tmp_path):
    from stock_lake.core.lake import Lake
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    try:
        lk.db.execute('CREATE TABLE lake.main.tt (a INTEGER)')
        for i in range(3):
            lk.db.execute('INSERT INTO lake.main.tt SELECT range FROM range(?)', [2000 + i])
        ml.compact_tiers(lk.db, 'main', 'tt', 10, run=lambda label, fn: fn())
        assert lk.db.execute('SELECT count(*) FROM lake.main.tt').fetchone()[0] == 6003
        opts = lk.db.execute("SELECT option_name FROM ducklake_options('lake') WHERE scope = 'TABLE'").fetchall()
        assert ('target_file_size',) not in opts
        sql, params = ml.merge_call('tt', 'main', max_file_size=1 << 20, max_compacted_files=10)
        lk.db.execute(sql, params).fetchall()
    finally:
        lk.close()


def test_sql_names_the_domain_alias():
    assert ml.merge_call('events', 'main', alias='web')[0] == \
        "CALL ducklake_merge_adjacent_files('web', ?, schema => ?)"
    assert ml.tier_target_sql('main', 'events', None, alias='web') == 'ALTER TABLE web.main.events RESET (target_file_size)'


def test_full_pass_on_a_second_domain(tmp_path, monkeypatch, capsys):
    """--domain tiny: a whole pass on another SQLite catalog (alias tiny), its own lock, no ssh, markets untouched."""
    import sys
    from lakekit import RELEASES, RELEASES_TABLE, Domain
    from stock_lake.ingest import collectors
    tiny = Domain(name='tiny', alias='tiny', env_prefix='TINY_', sorted_by={'events': ('n',)},
                  tables={'events': ('n', 'n INTEGER, path VARCHAR'), RELEASES_TABLE: RELEASES})
    monkeypatch.setitem(ml.DOMAINS, 'tiny', tiny)
    monkeypatch.setattr(collectors, 'ROOT', tmp_path)
    monkeypatch.setattr(ml, 'lake_disk_gb', lambda: pytest.fail('ssh du runs only for markets'))
    monkeypatch.setattr(ml.subprocess, 'run', lambda *a, **k: pytest.fail('vacuum runs only for markets'))
    import lakekit
    try:
        lk = lakekit.Lake(tiny.local_root(tmp_path), domain=tiny)
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    for i in range(3):
        lk.db.execute('INSERT INTO tiny.events SELECT range, ? FROM range(?, ?)', ['/x', i * 100, i * 100 + 100])
    lk.close()
    monkeypatch.setattr(sys, 'argv', ['maintain_lake.py', '--domain', 'tiny', '--keep-hours', '0'])
    ml.main()
    out = capsys.readouterr().out
    assert 'tiny (tiny): full pass' in out and 'compacted events: 3 -> 1 files' in out
    assert (tmp_path / 'maintain_tiny.lock').exists() and not (tmp_path / 'maintain.lock').exists()
    assert not (tmp_path / 'lake').exists()  # the markets catalog was never opened
    lk = lakekit.Lake(tiny.local_root(tmp_path), domain=tiny, read_only=True)
    try:
        assert lk.db.execute('SELECT count(*), count(DISTINCT n) FROM tiny.events').fetchone() == (300, 300)
    finally:
        lk.close()
