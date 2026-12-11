"""lake_dagster, the Dagster kit: command_job, et_schedule (skip_if_active), plans, drain, the old import paths.
Skipped where dagster isn't installed (the host venv)."""
import sys
from pathlib import Path

import pytest

dg = pytest.importorskip('dagster')

import lake_dagster as kit  # noqa: E402
from lake_dagster import steps as rs  # noqa: E402


def test_root_is_repo_root():
    assert (rs.ROOT / 'pyproject.toml').exists() and (rs.ROOT / 'lake_dagster').is_dir()
    assert rs.ROOT == Path(__file__).resolve().parents[2]


def test_old_import_paths_reexport_the_kit():
    from stock_lake.orchestration import markets, platform, run_step as old
    assert old.run_step is kit.run_step and old.mark is kit.mark and old.data_dir is kit.data_dir
    assert markets.Step is kit.Step and markets.Plan is kit.Plan and markets.op_name is kit.op_name
    assert platform.idle is kit.idle and platform.ACTIVE is kit.ACTIVE
    assert markets.GOLD == kit.Pools.GOLD == 'gold_writer'


def test_command_job_shape():
    job = kit.command_job('demo', [sys.executable, '-c', 'print(1)'], pool=kit.Pools.MAINTENANCE, max_runtime=60,
                          log='demo')
    assert job.name == 'demo' and job.op.name == 'demo_op' and job.op.pool == 'maintenance'
    assert job.tags == {'lake/job': 'demo', 'dagster/max_runtime': '60'}
    assert [n.name for n in job.graph.nodes] == ['demo_op']


def test_command_job_runs_with_env_from_config(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    cmd = [sys.executable, '-c', "import os; print('MEM=' + os.environ['DUCKDB_MEMORY_LIMIT'])"]
    job = kit.command_job('envdemo', cmd, log='envdemo', config={'mem': dg.Field(str, default_value='1GB')},
                          env_config={'DUCKDB_MEMORY_LIMIT': 'mem'})
    assert job.execute_in_process(run_config={'ops': {'envdemo_op': {'config': {'mem': '3GB'}}}}).success
    log = (tmp_path / 'logs' / 'envdemo.log').read_text()
    assert 'MEM=3GB' in log and 'envdemo exit 0' in log


def test_et_schedule_skip_if_active():
    job = kit.command_job('busy', ['true'])
    other = kit.command_job('other', ['true'])
    skip = kit.et_schedule(job, '*/10 * * * *', name='busy_10min')
    both = kit.et_schedule(job, '*/10 * * * *', name='busy_both', skip_if_active=('busy', 'other'))
    never = kit.et_schedule(job, '*/10 * * * *', skip_if_active=False)
    assert never.name == 'busy_schedule' and skip.execution_timezone == 'America/New_York'
    assert skip.default_status == dg.DefaultScheduleStatus.STOPPED
    with dg.instance_for_test() as inst:
        ctx = dg.build_schedule_context(instance=inst)
        assert skip.evaluate_tick(ctx).run_requests and both.evaluate_tick(ctx).run_requests
        inst.create_run_for_job(other, status=dg.DagsterRunStatus.STARTED)
        assert skip.evaluate_tick(ctx).run_requests and not both.evaluate_tick(ctx).run_requests
        inst.create_run_for_job(job, status=dg.DagsterRunStatus.STARTING)
        assert not skip.evaluate_tick(ctx).run_requests and never.evaluate_tick(ctx).run_requests


def test_web_load_schedule_skips_while_active():
    from web_lake import orchestration as o
    load, maint = o.SCHEDULES
    assert (load.name, load.cron_schedule, load.job_name) == ('load_web_events_10min', '*/10 * * * *',
                                                              'load_web_events')
    with dg.instance_for_test() as inst:
        ctx = dg.build_schedule_context(instance=inst)
        inst.create_run_for_job(o.load_web_events, status=dg.DagsterRunStatus.STARTED)
        assert not load.evaluate_tick(ctx).run_requests
        assert maint.evaluate_tick(ctx).run_requests


def test_plan_build_job_and_drain(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    seen = []
    plan = kit.Plan('demo_plan', 'demo_plan', None, items=(
        kit.Mark('start'), kit.Step('a b', 'x.py', pool='p1'),
        kit.Parallel((kit.Drain('s1,s2'), kit.Step('c', 'y.py'))), kit.Mark('done')), max_runtime=5,
        tags={'k': 'v'})
    job = kit.build_job(plan, lambda context, p, item: seen.append(kit.op_name(p, item)))
    assert job.tags['lake/job'] == 'demo_plan' and job.tags['k'] == 'v'
    assert {n.name for n in job.graph.nodes} == {'demo_plan__mark_start', 'demo_plan__a_b', 'demo_plan__drain_s1_s2',
                                                 'demo_plan__c', 'demo_plan__mark_done'}
    assert job.graph.node_named('demo_plan__a_b').definition.pool == 'p1'
    assert job.execute_in_process().success
    assert seen[0] == 'demo_plan__mark_start' and seen[-1] == 'demo_plan__mark_done' and len(seen) == 5

    calls, left = [], [2, 0]
    kit.drain(dg.build_op_context(), 'w', ['w'], lambda: left.pop(0), None,
              run=lambda *a, **k: calls.append(k), sleep=lambda s: None)
    assert len(calls) == 2 and calls[0]['soft'] is True
