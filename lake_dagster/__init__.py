"""lake_dagster: the Dagster kit every code location uses (markets, platform, web). Needs dagster: imported only in
the lake image (deploy/Dockerfile.lake, `uv sync --group orchestration`) and in tests that importorskip dagster.

    run_step(context, name, cmd, soft, env, log_job)   one classic command line as an op step (lake_dagster.steps)
    mark(context, text, log_job)                      a `== <ts> <text>` marker line
    Plan / Step / Mark / Drain / Parallel, build_job  a cron script as an ordered job (lake_dagster.plan)
    drain(context, name, argv, left, log_job)         rerun a worker while its stages have unfinished jobs
    command_job(name, cmd, *, pool, max_runtime, log, config, env_config)   one-command job (lake_dagster.jobs)
    et_schedule(job, cron, *, name, default, skip_if_active=True)           ET schedule, skips while active
    idle(*jobs), ACTIVE, Pools
    lake_dagster.assets: asset_specs(domain), asset_key, materializations, Check, check_job   the lake as external
                                                      assets ([domain, layer, table]) with read-only checks

Job, op and schedule names are live Dagster names (tests/orchestration/test_dagster_names_snapshot.py pins them).
"""
from lake_dagster.jobs import ACTIVE, ET_TZ, Pools, command_job, et_schedule, idle  # noqa: F401
from lake_dagster.plan import (PY, Drain, Mark, Parallel, Plan, Step, build_job, drain, job_tags,  # noqa: F401
                               op_name)
from lake_dagster.steps import ET, data_dir, mark, run_step, stamp  # noqa: F401
