"""Plans: a job as an ordered list of classic command lines (the cron scripts' shape), built into a Dagster job.

    Step(name, cmd, soft, pool, writes, reads)   one command line (argv after PY), `{key}` placeholders filled when
                                  the op runs; writes/reads: the domain tables it loads / reads (lineage only)
    Mark(text)                    a `== <ts> <text>` marker line only
    Drain(stages, writes)         `pipeline.py worker --stages S --max-jobs 0`, rerun while jobs are unfinished
    Parallel((item, ...))         items that run side by side after the previous item
    Plan(job, log, cron, items, max_runtime, stop_marker, description, tags, domain)

build_job(plan, run_item) makes one op per item, chained in order (a Parallel group fans out and the next item waits
for all of it). The op and job names come from op_name() and plan.job: they are the live Dagster names, so a change
to either detaches the job's schedule state and run history.

Lineage: when run_item returns 0 for an item with `writes` (the command exited 0; a soft step that failed returns
its nonzero code), the op logs one AssetMaterialization per written table, keyed [plan.domain, layer, table]
(lake_dagster.assets). It changes nothing the command does; writes=() (or plan.domain None) logs none.
"""
import re
import shlex
import time
from dataclasses import dataclass, field

import dagster as dg

from lake_dagster.steps import run_step

PY = '.venv/bin/python'
DRAIN_SLEEP_SECONDS = 60


@dataclass(frozen=True)
class Step:
    """One command line. `name` is the marker name (`== <ts> <name> exit N`); `cmd` is the argv after PY (unless it
    starts with a path), with `{key}` placeholders filled from the plan's dates when the op runs."""
    name: str
    cmd: str
    soft: bool = True
    pool: str | None = None
    writes: tuple = ()       # domain tables the command loads (Domain.tables keys): materialized on exit 0
    reads: tuple = ()        # domain tables/views it reads (materialization metadata only)

    def argv(self, d):
        return [PY] + [a.format(**d) for a in shlex.split(self.cmd)]


@dataclass(frozen=True)
class Mark:
    """A `== <ts> <text>` line only (the scripts' `echo "== $(date -Is) ..."`)."""
    text: str


@dataclass(frozen=True)
class Drain:
    """weekly.sh's drain(): run the worker (soft), rerun it after 60 s while unfinished(stages) > 0."""
    stages: str
    writes: tuple = ()

    @property
    def name(self):
        return f'worker {self.stages}'

    def argv(self, d=None):
        return [PY, 'pipeline.py', 'worker', '--stages', self.stages, '--max-jobs', '0']


@dataclass(frozen=True)
class Parallel:
    items: tuple


@dataclass(frozen=True)
class Plan:
    job: str
    log: str                 # data/logs/<log>.log, the cron script's log
    cron: str | None
    items: tuple
    max_runtime: int | None = None
    stop_marker: str | None = None  # written when the run is terminated (max_runtime or by hand)
    description: str = ''
    tags: dict = field(default_factory=dict)
    domain: str | None = None  # lakekit domain whose tables `writes` names (None: no materializations)


def drain(context, name, argv, left, log_job, env=None, *, run=None, sleep=None):
    """Run the worker (soft) until left() is 0. A worker without --loop also exits while jobs are only deferred
    (commit conflict, rate limit), hence the rerun. run/sleep default to run_step/time.sleep (test seams)."""
    run = run or run_step
    sleep = sleep or time.sleep
    while True:
        code = run(context, name, argv, soft=True, env=env, log_job=log_job)
        n = left()
        if n <= 0:
            return code  # the last worker run's exit code
        context.log.info(f'{name}: {n} jobs unfinished, rerun in {DRAIN_SLEEP_SECONDS} s')
        sleep(DRAIN_SLEEP_SECONDS)


def _slug(text):
    return re.sub(r'[^A-Za-z0-9]+', '_', text).strip('_').lower()


def op_name(plan, item):
    """The live op name of a plan item: <job>__<step slug>, <job>__mark_<text slug>, <job>__drain_<stages slug>."""
    if isinstance(item, Mark):
        return f'{plan.job}__mark_{_slug(item.text.split("{")[0]) or "header"}'
    if isinstance(item, Drain):
        return f'{plan.job}__drain_{_slug(item.stages)}'
    return f'{plan.job}__{_slug(item.name)}'


def job_tags(name, max_runtime=None, extra=None):
    """A job's tags: `lake/job` (dagster.yaml allows one run per value), then extra, then dagster/max_runtime."""
    tags = {'lake/job': name, **(extra or {})}
    if max_runtime:
        tags['dagster/max_runtime'] = max_runtime
    return tags


def written(plan, item):
    """(table, ...) whose materializations the item's op logs after exit 0: item.writes when plan.domain is set."""
    return tuple(getattr(item, 'writes', ()) or ()) if plan.domain else ()


def report_writes(context, domain, tables, **metadata):
    """Log one AssetMaterialization per table (lake_dagster.assets keys). Never raises: lineage must not fail a run
    whose command succeeded."""
    if not tables:
        return
    try:
        from lake_dagster.assets import materializations
        for event in materializations(domain, tables, **metadata):
            context.log_event(event)
    except Exception as e:  # noqa: BLE001
        context.log.warning(f'lineage: could not log materializations for {", ".join(tables)}: {e}')


def _make_op(plan, item, run_item):
    tables = written(plan, item)
    if tables:  # fail at location load, not in a run, on a table the domain doesn't have
        from lake_dagster.assets import materializations
        materializations(plan.domain, tables)

    @dg.op(name=op_name(plan, item), ins={'after': dg.In(dg.Nothing)},
           pool=getattr(item, 'pool', None), description=getattr(item, 'cmd', None) or getattr(item, 'text', None)
           or getattr(item, 'stages', None))
    def _op(context):
        code = run_item(context, plan, item)
        if tables and code == 0:
            report_writes(context, plan.domain, tables, step=item.name, job=plan.job,
                          reads=', '.join(getattr(item, 'reads', ())) or None)
    return _op


def build_job(plan, run_item):
    """The plan as a Dagster job named plan.job; each op calls run_item(context, plan, item)."""
    ops = [[_make_op(plan, i, run_item) for i in item.items] if isinstance(item, Parallel)
           else _make_op(plan, item, run_item) for item in plan.items]

    @dg.job(name=plan.job, tags=job_tags(plan.job, plan.max_runtime, plan.tags), description=plan.description)
    def _job():
        prev = None
        for o in ops:
            if isinstance(o, list):
                prev = [x(after=prev) if prev is not None else x() for x in o]
            else:
                prev = o(after=prev) if prev is not None else o()
    return _job
