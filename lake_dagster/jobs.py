"""Single-command jobs, America/New_York schedules and the op pools every code location shares.

    command_job(name, cmd, ...)        job `name` with one op `<name>_op` running cmd through run_step
    et_schedule(job, cron, ...)        ScheduleDefinition in ET, STOPPED by default, skipped while the job is active
    idle(*jobs)                        should_execute: no run of `jobs` queued or in progress
    Pools                              op pool names (limits set in deploy/release.sh)

Names here are live Dagster names: a renamed job, op or schedule detaches its schedule state and run history.
"""
import dagster as dg

from lake_dagster.plan import job_tags
from lake_dagster.steps import run_step

ET_TZ = 'America/New_York'
ACTIVE = [dg.DagsterRunStatus.QUEUED, dg.DagsterRunStatus.NOT_STARTED, dg.DagsterRunStatus.STARTING,
          dg.DagsterRunStatus.STARTED, dg.DagsterRunStatus.CANCELING]


class Pools:
    """Op pools (deploy/release.sh sets their limits)."""
    GOLD = 'gold_writer'       # markets gold writers (derive, build_gold, build_iv_daily)
    MAINTENANCE = 'maintenance'  # maintain_lake.py passes of every domain, limit 1
    WEB_GOLD = 'web_gold'      # web gold: another catalog, never waits on markets derive


def command_job(name, cmd, *, pool=None, max_runtime=None, log=None, config=None, env_config=None, step=None,
                op_name=None, description=None, op_description=None, tags=None, run=None):
    """Job `name` (tags lake/job=name, dagster/max_runtime) with one op (default `<name>_op`) that runs cmd (a list)
    through run_step as step `step` (default name), appending to data/logs/<log>.log when log is set.

    config: the op's config_schema ({key: dg.Field}); env_config: {ENV_VAR: config key}, extra environment for the
    command read from the op config (e.g. {'DUCKDB_MEMORY_LIMIT': 'duckdb_memory_limit'}).
    run: the run_step to call (resolved when the op runs; a test seam), default lake_dagster.steps.run_step.
    """
    step = step or name
    argv = list(cmd)

    @dg.op(name=op_name or f'{name}_op', pool=pool, config_schema=config, description=op_description)
    def _op(context):
        env = {k: context.op_config[v] for k, v in (env_config or {}).items()} or None
        kw = {'log_job': log} if log else {}
        if env:
            kw['env'] = env
        (run or run_step)(context, step, argv, **kw)

    @dg.job(name=name, tags=job_tags(name, max_runtime, tags), description=description)
    def _job():
        _op()
    _job.op = _op
    return _job


def idle(*jobs):
    """should_execute for a schedule: skip the tick while a run of any of `jobs` is queued or in progress."""
    def check(context):
        return not any(context.instance.get_runs_count(dg.RunsFilter(job_name=j, statuses=ACTIVE)) for j in jobs)
    return check


def et_schedule(job, cron, *, name=None, default=dg.DefaultScheduleStatus.STOPPED, skip_if_active=True, **kw):
    """A schedule for `job` in America/New_York, named `name` (default `<job>_schedule`).

    skip_if_active: True skips a tick while a run of this job is queued or running; a list of job names skips it
    while any of them is; False never skips (a slow run then queues the next one behind it)."""
    if skip_if_active and 'should_execute' not in kw:
        kw['should_execute'] = idle(*((job.name,) if skip_if_active is True else skip_if_active))
    return dg.ScheduleDefinition(name=name or f'{job.name}_schedule', job=job, cron_schedule=cron,
                                 execution_timezone=ET_TZ, default_status=default, **kw)
