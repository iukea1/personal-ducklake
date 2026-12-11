"""lake_dagster.domain_jobs: the per-domain maintain jobs keep their live names, commands, pools, config and skip rules.
Skipped where dagster isn't installed (the host venv)."""
import pytest

dg = pytest.importorskip('dagster')

from lake_dagster import domain_jobs as dj  # noqa: E402


def skip_jobs(schedule):
    """The job names an idle() should_execute checks (None when the schedule never skips)."""
    fn = schedule._should_execute
    if fn is None or fn.__qualname__ != 'idle.<locals>.check':
        return None
    return tuple(fn.__closure__[0].cell_contents)


def test_markets_jobs():
    (small, full), (s_small, s_full) = dj.domain_jobs('markets')
    assert (small.name, full.name, small.op.name, full.op.name) == (
        'maintain_small', 'maintain_full', 'maintain_small_op', 'maintain_full_op')
    assert small.op.pool == full.op.pool == 'maintenance'
    assert small.tags == {'lake/job': 'maintain_small', 'dagster/max_runtime': '1800'}
    assert full.tags == {'lake/job': 'maintain_full', 'dagster/max_runtime': '10800'}
    assert set(small.op.config_schema.as_field().config_type.fields) == {'duckdb_memory_limit'}
    assert (s_small.name, s_small.cron_schedule, s_full.name, s_full.cron_schedule) == (
        'maintain_small_15min', '20,35,50 * * * *', 'maintain_full_hourly', '5 * * * *')
    assert s_small.execution_timezone == 'America/New_York'
    assert s_small.default_status == s_full.default_status == dg.DefaultScheduleStatus.STOPPED
    assert skip_jobs(s_small) == ('maintain_small', 'maintain_full') and skip_jobs(s_full) == ('maintain_full',)
    spec = dj.ops('markets')
    assert spec.maintain_cmd(8) == ['.venv/bin/python', 'scripts/maintain_lake.py', '--small-only', '8']
    assert spec.log_name == 'maintain_loop'


def test_web_job():
    (job,), (sched,) = dj.domain_jobs('web')
    assert (job.name, job.op.name, job.op.pool) == ('maintain_web', 'maintain_web_op', 'maintenance')
    assert job.op.description == '.venv/bin/python scripts/maintain_lake.py --domain web'
    assert job.op.config_schema is None or not getattr(job.op.config_schema.as_field().config_type, 'fields', None)
    assert (sched.name, sched.cron_schedule) == ('maintain_web_hourly', '45 * * * *')
    assert skip_jobs(sched) is None


def test_locations_use_the_same_objects():
    from stock_lake.orchestration import platform
    from web_lake import orchestration as web
    assert dj.domain_jobs('markets')[0] == [platform.maintain_small, platform.maintain_full]
    assert dj.domain_jobs('web')[0] == [web.maintain_web]
    assert platform.BACKUP_DBS == ('ducklake', 'dagster', 'web_lake', 'web_ingest')
    assert platform.catalog_backup_op.config_schema.as_field().config_type.fields['databases'].default_value == [
        'ducklake', 'dagster', 'web_lake', 'web_ingest']


def test_default_ops_for_a_new_domain():
    spec = dj.ops('crypto')
    assert spec.maintain_cmd() == ['.venv/bin/python', 'scripts/maintain_lake.py', '--domain', 'crypto']
    (job,), (sched,) = dj.domain_jobs('crypto')
    assert (job.name, sched.name, job.op.pool) == ('maintain_crypto', 'maintain_crypto_hourly', 'maintenance')
    assert spec.backup_databases == ()
    dj._BUILT.pop('crypto', None)
