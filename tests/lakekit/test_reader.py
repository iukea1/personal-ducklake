"""lakekit.reader: read-only sandboxed connections for lake readers, and secret scrubbing in error text."""
import duckdb
import pytest

import lakekit
from lakekit import Domain, reader

TABLES = {'events': ('event_id', 'event_id VARCHAR, path VARCHAR'),
          lakekit.RELEASES_TABLE: lakekit.RELEASES}


def domain(name='web', prefix='WEB_'):
    return Domain(name=name, alias=name, env_prefix=prefix, tables=TABLES,
                  docs=lambda: ({'events': 'Events.', lakekit.RELEASES_TABLE: 'Releases.'}, {}))


@pytest.fixture
def web(tmp_path, monkeypatch):
    for v in ('WEB_DUCKLAKE_PG', 'WEB_DUCKLAKE_DATA_PATH'):
        monkeypatch.setenv(v, '')
    d = domain()
    try:
        lk = lakekit.Lake(tmp_path / 'web', domain=d)
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    lk.load('events', [('e1', '/run'), ('e2', '/x')])
    lk.close()
    return d, {d.name: tmp_path / 'web'}


def test_domain_helpers(monkeypatch):
    d = domain()
    assert d.metadata_db() == '__ducklake_metadata_web'
    monkeypatch.setenv('WEB_DUCKLAKE_PG', '')
    assert d.backend() == 'sqlite'
    monkeypatch.setenv('WEB_DUCKLAKE_PG', 'host=x dbname=y')
    assert d.backend() == 'postgres'


def test_open_sandboxed_reads_lake_only(web, tmp_path):
    d, roots = web
    outside = tmp_path / 'secret.csv'
    outside.write_text('a\n1\n')
    db = reader.open(d, roots=roots, memory_limit='1GB')
    try:
        assert db.execute('SELECT count(*) FROM web.events').fetchone() == (2,)
        settings = dict(db.execute("SELECT name, value FROM duckdb_settings() WHERE name IN "
                                   "('enable_external_access', 'lock_configuration', 'enable_progress_bar')").fetchall())
        assert settings == {'enable_external_access': 'false', 'lock_configuration': 'true',
                            'enable_progress_bar': 'false'}
        assert db.execute("SELECT current_setting('memory_limit')").fetchone()[0].startswith('953')  # 1GB in MiB
        with pytest.raises(duckdb.Error):
            db.execute(f"SELECT * FROM read_csv('{outside}')").fetchall()
        with pytest.raises(duckdb.Error):
            db.execute('SET enable_external_access = true')
        with pytest.raises(duckdb.Error):  # attached READ_ONLY
            db.execute("INSERT INTO web.events VALUES ('e3', '/y')")
    finally:
        db.close()


def test_open_unsandboxed_and_allowed_dirs(web, tmp_path):
    d, roots = web
    assert reader.allowed_dirs(d, roots) == [str((tmp_path / 'web' / 'parquet').resolve()) + '/']
    db = reader.open(d, sandbox=False, roots=roots)
    try:
        assert db.execute("SELECT current_setting('lock_configuration')").fetchone() == (False,)
        assert db.execute(f'SELECT count(*) FROM {d.metadata_db()}.ducklake_table').fetchone()[0] >= 1
    finally:
        db.close()


def test_require_shared_refuses_local(web):
    d, roots = web
    with pytest.raises(RuntimeError, match='WEB_DUCKLAKE_PG'):
        reader.open(d, roots=roots, require_shared=True)


def test_scrub_masks_domain_and_credential_values(monkeypatch):
    d = domain()
    monkeypatch.setenv('WEB_DUCKLAKE_PG', 'host=db.internal dbname=web user=webby')
    monkeypatch.setenv('WEB_PGPASSWORD', 'hunter2hunter2')
    monkeypatch.setenv('S3_SECRET_ACCESS_KEY', 'sk-abcdef')
    monkeypatch.setenv('SOME_API_TOKEN', 'tok-123456789')
    monkeypatch.setenv('MY_EXTRA', 'extra-value')
    text = ("IO Error: could not connect host=db.internal dbname=web user=webby password='hunter2hunter2' "
            "key sk-abcdef tok-123456789 extra-value password=plain1")
    out = reader.scrub(Exception(text), [d], extra=('MY_EXTRA',))
    for secret in ('db.internal', 'hunter2', 'sk-abcdef', 'tok-123456789', 'extra-value', 'plain1'):
        assert secret not in out
    assert out.startswith('IO Error: could not connect ***')
