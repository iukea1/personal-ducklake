"""lakekit.maintain: a whole generic pass on a local SQLite domain (never prod), store hooks, lock, tiered tables."""
import duckdb
import pytest

import lakekit
from lakekit import RELEASES, RELEASES_TABLE, Domain, maintain


class Hook:
    name = 'fakestore'

    def __init__(self):
        self.calls = []

    def disk_gb(self):
        self.calls.append('du')
        return 1.5

    def vacuum(self):
        self.calls.append('vacuum')
        return None


@pytest.fixture
def tiny(tmp_path):
    d = Domain(name='tiny', alias='tiny', env_prefix='TINY_', tiered_tables=('hot',),
               tables={'events': ('n', 'n INTEGER'), 'hot': ('n', 'n INTEGER'), RELEASES_TABLE: RELEASES})
    try:
        lk = lakekit.Lake(d.local_root(tmp_path), domain=d)
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    for t in ('events', 'hot'):
        for i in range(3):
            lk.db.execute(f'INSERT INTO tiny.{t} SELECT range FROM range(?, ?)', [i * 100, i * 100 + 100])
    lk.close()
    return d


def test_full_pass_runs_hooks_and_compacts(tiny, tmp_path, capsys):
    hook = Hook()
    res = maintain.run(tiny, tmp_path, keep_hours=0, hooks=[hook])
    out = capsys.readouterr().out
    assert 'tiny (tiny): full pass' in out and ', 1.50 GB on disk' in out and 'fakestore vacuum ok' in out
    assert hook.calls == ['du', 'vacuum', 'du']
    assert res['before']['events'][0] == 3 and res['after']['events'][0] == 1
    assert (tmp_path / 'maintain_tiny.lock').exists()


def test_small_pass_tiers_only_tiered_tables_and_skips_hooks(tiny, tmp_path, capsys, monkeypatch):
    hook, tiered = Hook(), []
    monkeypatch.setattr(maintain, 'compact_tiers', lambda db, schema, name, *a, **k: tiered.append(name))
    maintain.run(tiny, tmp_path, small_only=8, hooks=[hook])
    assert hook.calls == [] and tiered == ['hot']
    assert 'small-only (<8 MB) pass' in capsys.readouterr().out


def test_held_lock_is_a_noop(tiny, tmp_path, capsys):
    import fcntl
    lock = tmp_path / 'custom.lock'
    with open(lock, 'w') as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert maintain.run(tiny, tmp_path, lock=lock, open_lake=lambda: pytest.fail('lake opened')) is None
    assert 'another maintain_lake run holds the lock; exiting' in capsys.readouterr().out


def test_domain_tiered_tables():
    from stock_lake.domain import MARKETS
    from web_lake.domain import WEB
    assert set(MARKETS.tiered_tables) == {'option_bars_1m', 'stock_bars_1m'} <= set(MARKETS.tables)
    assert WEB.tiered_tables == ()
