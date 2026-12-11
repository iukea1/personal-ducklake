"""Platform jobs: size-guard decisions and stop file, backup retention and commands, maintenance commands, defs.
No ssh: the guard op runs with ssh() patched. Skipped where dagster isn't installed (the host venv)."""
import subprocess
from datetime import datetime, timezone

import pytest

dg = pytest.importorskip('dagster')

from stock_lake.orchestration import platform as p  # noqa: E402

GB = 10 ** 9


def test_guard_action():
    mark = p.GUARD_MARK + '\nreason: ...\n'
    assert p.guard_action(151 * GB, 150, None) == 'create'
    assert p.guard_action(151 * GB, 150, mark) == 'keep'
    assert p.guard_action(151 * GB, 150, 'human\n') == 'keep'
    assert p.guard_action(150 * GB, 150, None) == 'none'          # at the cap is not over it (maintain_loop: -gt)
    assert p.guard_action(100 * GB, 150, mark) == 'remove'
    assert p.guard_action(100 * GB, 150, '') == 'none'             # empty file: a human's, keep it
    assert p.guard_action(100 * GB, 150, 'stop it\n' + p.GUARD_MARK) == 'none'   # mark must be the first line


def test_parse_du_and_cap(monkeypatch):
    assert p.parse_du('87150213577\t/srv/seaweedfs\n') == 87150213577
    assert p.parse_du('') is None and p.parse_du('du: cannot access') is None
    monkeypatch.delenv('CAP_GB', raising=False)
    assert p.cap_gb() == 150
    monkeypatch.setenv('CAP_GB', '120')
    assert p.cap_gb() == 120 and p.cap_gb(90.0) == 90


def test_stop_file_text_marks_first_line():
    t = p.stop_file_text(160 * GB, 150, datetime(2026, 12, 2, tzinfo=timezone.utc))
    assert t.splitlines()[0] == p.GUARD_MARK and '160.0 GB > cap 150 GB' in t and '2026-12-02' in t
    assert p.guard_action(1, 150, t) == 'remove'


def _run_guard(monkeypatch, tmp_path, used, cap):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(p, 'ssh', lambda *a, **k: subprocess.CompletedProcess(a, 0, f'{used}\t/srv/seaweedfs\n', ''))
    r = p.lake_size_guard.execute_in_process(run_config={'ops': {'lake_size_guard_op': {'config': {'cap_gb': cap}}}})
    return r.output_for_node('lake_size_guard_op')


def test_guard_job_creates_and_removes_its_file(monkeypatch, tmp_path):
    stop = tmp_path / 'stop_minute_bars'
    assert _run_guard(monkeypatch, tmp_path, 200 * GB, 150.0) == 'create'
    assert stop.read_text().startswith(p.GUARD_MARK)
    assert _run_guard(monkeypatch, tmp_path, 200 * GB, 150.0) == 'keep'
    assert _run_guard(monkeypatch, tmp_path, 100 * GB, 150.0) == 'remove' and not stop.exists()
    stop.write_text('')                                    # a human's file
    assert _run_guard(monkeypatch, tmp_path, 100 * GB, 150.0) == 'none' and stop.exists()
    assert 'lake host: 100000000000 bytes' in (tmp_path / 'logs' / 'maintain_loop.log').read_text()


def test_guard_job_fails_when_du_fails(monkeypatch, tmp_path):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(p, 'ssh', lambda *a, **k: subprocess.CompletedProcess(a, 255, '', 'ssh: connect refused'))
    r = p.lake_size_guard.execute_in_process(raise_on_error=False)
    assert not r.success and not (tmp_path / 'stop_minute_bars').exists()


def test_expired_dumps_keeps_newest_per_db():
    names = [p.dump_name('ducklake', f'202611{d:02d}T0730Z') for d in range(1, 21)]
    names += [p.dump_name('dagster', '20261101T0730Z'), '.ducklake-20261121T0730Z.dump.tmp',
              'ducklake-final.dump', 'ducklake-20261101T0730Z.dump.bak']
    old = p.expired_dumps(names, 'ducklake', keep=14)
    assert old == [p.dump_name('ducklake', f'202611{d:02d}T0730Z') for d in range(6, 0, -1)]
    assert p.expired_dumps(names, 'dagster', keep=14) == []
    assert p.expired_dumps(names, 'dagster', keep=0) == ['dagster-20261101T0730Z.dump']


def test_backup_commands():
    assert p.backup_stamp(datetime(2026, 12, 2, 2, 30, tzinfo=timezone.utc)) == '20261202T0230Z'
    s = p.dump_script('ducklake-postgres-1', 'dagster', '20261202T0730Z')
    assert 'set -euo pipefail' in s
    assert 'docker exec ducklake-postgres-1 pg_dump -U ducklake -Fc dagster | sudo -n tee "$tmp"' in s
    assert 'pg_restore --list' in s and 'mv -f "$tmp" "$final"' in s
    assert 'final="$dir/dagster-20261202T0730Z.dump"' in s and 'dir=/srv/ducklake-backups/daily' in s
    with pytest.raises(ValueError):
        p.dump_script('pg; rm -rf /', 'dagster', 'x')
    assert '--filter label=com.docker.compose.project=ducklake' in p.discover_cmd()
    assert "--format '{{.Names}}'" in p.discover_cmd()
    assert p.delete_cmd(['ducklake-20261101T0730Z.dump']) == \
        'sudo -n rm -f -- /srv/ducklake-backups/daily/ducklake-20261101T0730Z.dump'
    with pytest.raises(ValueError):
        p.delete_cmd(['../x y'])
    assert p.parse_result('noise\nRESULT 593024 195 /srv/x/ducklake-1.dump\n') == (593024, 195, '/srv/x/ducklake-1.dump')
    assert p.parse_result('RESULT x 1 y') is None


def test_maintain_cmd():
    assert p.maintain_cmd() == ['.venv/bin/python', 'scripts/maintain_lake.py']
    assert p.maintain_cmd(8) == ['.venv/bin/python', 'scripts/maintain_lake.py', '--small-only', '8']


def test_platform_defs():
    want = {  # schedule: (job, cron, default status)
        'maintain_small_15min': ('maintain_small', '20,35,50 * * * *', 'STOPPED'),
        'maintain_full_hourly': ('maintain_full', '5 * * * *', 'STOPPED'),
        'lake_size_guard_15min': ('lake_size_guard', '10,25,40,55 * * * *', 'STOPPED'),
        'catalog_backup_daily': ('catalog_backup', '30 2 * * *', 'RUNNING'),
        'prune_run_containers_hourly': ('prune_run_containers', '17 * * * *', 'RUNNING'),
    }
    got = {s.name: (s.job_name, s.cron_schedule, s.default_status.value) for s in p.defs.schedules}
    assert got == want
    assert all(s.execution_timezone == 'America/New_York' for s in p.defs.schedules)
    for job in ('maintain_small', 'maintain_full', 'lake_size_guard', 'catalog_backup'):
        j = p.defs.get_job_def(job)
        assert j.tags['lake/job'] == job and 'dagster/max_runtime' in j.tags
    for job in ('maintain_small', 'maintain_full'):
        [node] = p.defs.get_job_def(job).nodes
        assert node.definition.pool == 'maintenance'


def test_schedule_skips_while_a_run_is_active():
    with dg.instance_for_test() as inst:
        ctx = dg.build_schedule_context(instance=inst)
        assert p.maintain_small_schedule.evaluate_tick(ctx).run_requests
        inst.create_run_for_job(p.maintain_full, status=dg.DagsterRunStatus.STARTED)
        assert not p.maintain_small_schedule.evaluate_tick(ctx).run_requests
        assert p.guard_schedule.evaluate_tick(ctx).run_requests
