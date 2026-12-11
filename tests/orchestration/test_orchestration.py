"""Dagster code locations: prune selection (fake Docker objects, no daemon), run_step, Definitions load.
Skipped where dagster isn't installed (the host venv); run with `uv sync --group orchestration --group dev`."""
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

dg = pytest.importorskip('dagster')

from stock_lake.orchestration import markets, platform, run_step as rs  # noqa: E402

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%S.123456789Z')


def ctr(name, status='exited', labels=None, finished_h=48, created_h=None, network='lake-orch'):
    state = {'FinishedAt': iso(NOW - timedelta(hours=finished_h)) if finished_h is not None
             else '0001-01-01T00:00:00Z'}
    created = iso(NOW - timedelta(hours=created_h if created_h is not None else (finished_h or 0) + 1))
    return SimpleNamespace(name=name, status=status, labels=labels if labels is not None else {'dagster/run_id': name},
                           attrs={'State': state, 'Created': created,
                                  'NetworkSettings': {'Networks': {network: {}} if network else {}}})


def test_parse_docker_time():
    assert platform.parse_docker_time('2026-12-01T10:00:00.123456789Z') == datetime(
        2026, 12, 1, 10, 0, 0, 123456, tzinfo=timezone.utc)
    assert platform.parse_docker_time('2026-12-01T10:00:00Z').tzinfo is not None
    assert platform.parse_docker_time('0001-01-01T00:00:00Z') is None
    assert platform.parse_docker_time('') is None


def test_stale_run_containers_selects_only_old_exited_labelled():
    cs = [
        ctr('old'),                                          # exited 48 h ago, labelled: remove
        ctr('fresh', finished_h=2),                          # too recent
        ctr('running', status='running'),                    # not exited
        ctr('ledgerlight', labels={'com.docker.compose.project': 'ledgerlight'}),  # no dagster label
        ctr('nolabels', labels={}),
        ctr('never_ran', finished_h=None, created_h=30),     # zero FinishedAt: falls back to Created
        ctr('dead', status='dead'),
        ctr('other_dagster', network='other_default'),       # another project's Dagster run: never ours
        ctr('labelled_ours', network=None, labels={'dagster/run_id': 'x', 'stock-lake.project': 'lake-orch'}),
    ]
    assert [c.name for c in platform.stale_run_containers(cs, now=NOW, hours=24)] == ['old', 'never_ran', 'labelled_ours']
    assert [c.name for c in platform.stale_run_containers(cs, now=NOW, hours=72)] == []


def test_stale_run_containers_env_threshold(monkeypatch):
    monkeypatch.setenv('PRUNE_AFTER_HOURS', '1')
    assert {c.name for c in platform.stale_run_containers([ctr('a', finished_h=2), ctr('b', finished_h=0.5)],
                                                          now=NOW)} == {'a'}


def img(id_, tags, age_h, labels=None):
    return SimpleNamespace(id=id_, short_id=id_[:10], tags=tags, labels=labels or {},
                           attrs={'Created': iso(NOW - timedelta(hours=age_h))})


def test_stale_images_keeps_two_newest_per_lake_repo():
    ims = [
        img('m1', ['lake-markets:aaa'], 1),
        img('m2', ['lake-markets:bbb'], 2),
        img('m3', ['lake-markets:ccc'], 3),
        img('m4', ['lake-markets:ddd'], 4),
        img('w1', ['lake-web:aaa'], 10),
        img('w2', ['lake-web:bbb'], 20),
        img('pg', ['postgres:19'], 100),                                  # not ours
        img('mixed', ['lake-markets:old', 'other:keep'], 50),             # also tagged outside lake-*: keep
        img('dang', [], 30, labels={'stock-lake.image': 'lake-markets'}),  # dangling, ours
        img('dang_other', [], 30),                                        # dangling, someone else's
    ]
    assert sorted(i.id for i in platform.stale_images(ims)) == ['dang', 'm3', 'm4']
    assert sorted(i.id for i in platform.stale_images(ims, protect=['lake-markets:ddd'])) == ['dang', 'm3']


def test_definitions_load():
    assert markets.defs.get_job_def('hello').tags['lake/job'] == 'hello'
    pj = platform.defs.get_job_def('prune_run_containers')
    assert pj.tags['lake/job'] == 'prune_run_containers'
    [sched] = [s for s in platform.defs.schedules if s.name == 'prune_run_containers_hourly']
    assert sched.execution_timezone == 'America/New_York'
    assert platform.defs.get_job_def('hello_platform')


def _ctx():
    log = SimpleNamespace(info=lambda m: None, warning=lambda m: None)
    return SimpleNamespace(run_id='run-123', log=log)


def test_run_step_ok_soft_and_hard(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    py = sys.executable
    code = rs.run_step(_ctx(), 'ok', [py, '-c', "import os; print('hi', os.environ['DUCKDB_TEMP_DIR'])"],
                       env={'X': '1'}, log_job='testjob')
    assert code == 0
    log = (tmp_path / 'logs' / 'testjob.log').read_text()
    assert 'hi ' + str(tmp_path / 'scratch' / 'run-123' / 'ok') in log
    assert '== ' in log and ' ok exit 0' in log
    assert not (tmp_path / 'scratch' / 'run-123').exists()  # scratch removed

    assert rs.run_step(_ctx(), 'soft', [py, '-c', 'import sys; sys.exit(3)'], soft=True, log_job='testjob') == 3
    assert ' soft exit 3' in (tmp_path / 'logs' / 'testjob.log').read_text()

    with pytest.raises(dg.Failure) as e:
        rs.run_step(_ctx(), 'hard', f"{py} -c \"print('boom'); raise SystemExit(2)\"")
    assert e.value.metadata['exit_code'].value == 2
    assert 'boom' in e.value.metadata['tail'].text


def test_hello_job_runs_in_process(tmp_path, monkeypatch):
    """hello's real command needs .venv/bin/python under the repo root; run the job with run_step pointed at the
    current interpreter instead."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    real = rs.run_step

    def patched(context, name, cmd, **kw):
        return real(context, name, [sys.executable if a == '.venv/bin/python' else a for a in cmd], **kw)

    monkeypatch.setattr(markets, 'run_step', patched)
    assert markets.hello.execute_in_process().success
