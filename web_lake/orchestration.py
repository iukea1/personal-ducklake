"""Dagster code location `web`: `dagster api grpc -m web_lake.orchestration` (port 4002, deploy/compose.yaml web-code).

    load_web_events   every 10 min   buffer -> web.bronze.events, then web gold (pool web_gold)      max 30 min
    maintain_web      hourly :45     scripts/maintain_lake.py --domain web (pool maintenance)       max 1 h
                                     (built from the web DomainOps, lake_dagster.domain_jobs)
    web_asset_checks  hourly :25     read-only checks on the web assets (new, STOPPED)              max 15 min

Catalog: every web table and view is an external asset ([web, layer, table], lake_dagster.assets); the load and gold
ops log an AssetMaterialization for the tables they wrote once their command exits 0.

Both schedules start STOPPED: enable them at cutover (`dagster schedule start load_web_events_10min`). Each step runs
its classic command line through run_step (output in data/logs/web.log / maintain_web.log, `== ... exit N` markers).
Every job carries a `lake/job` tag (dagster.yaml allows one run per value), so a slow load never overlaps the next,
and a schedule tick is skipped while the job is still queued or running (lake_dagster.et_schedule's skip_if_active),
so ticks don't pile up in the queue behind a slow load.
"""
import dagster as dg

from lake_dagster import PY, Pools, et_schedule, run_step
from lake_dagster.domain_jobs import domain_jobs, ops
from lake_dagster.plan import report_writes
from web_lake.domain import EVENTS, GOLD_TABLES, WEB

GOLD = Pools.WEB_GOLD  # its own pool: web gold writes another catalog, so it never waits on markets derive
LOG = 'web'

LOAD_CMD = [PY, '-m', 'web_lake.loader', 'load']
GOLD_CMD = [PY, '-m', 'web_lake.loader', 'gold']
MAINTAIN_CMD = ops('web').maintain_cmd()  # [PY, 'scripts/maintain_lake.py', '--domain', 'web']


@dg.op(description=' '.join(LOAD_CMD))
def load_web_events__load(context):
    if run_step(context, 'web load', LOAD_CMD, log_job=LOG) == 0:
        report_writes(context, 'web', (EVENTS,), job='load_web_events', step='web load')


@dg.op(ins={'after': dg.In(dg.Nothing)}, pool=GOLD, description=' '.join(GOLD_CMD))
def load_web_events__gold(context):
    if run_step(context, 'web gold', GOLD_CMD, log_job=LOG) == 0:
        report_writes(context, 'web', GOLD_TABLES, job='load_web_events', step='web gold')


@dg.job(tags={'lake/job': 'load_web_events', 'dagster/max_runtime': 30 * 60},
        description='web_lake.loader: Postgres buffer -> web.bronze.events (upsert on event_id), then web gold')
def load_web_events():
    load_web_events__gold(after=load_web_events__load())


# maintain_web and its schedule come from the web DomainOps (lake_dagster.domain_jobs)
(maintain_web,), (maintain_schedule,) = domain_jobs('web')
maintain_web_op = maintain_web.op  # exit 0 also when another run holds data/maintain_web.lock (the pass is skipped)


# -- catalog: web tables and views as external assets, plus read-only checks ------------------------------------------

def checks():
    """web_asset_checks: silver.events binds and natural keys are unique (error); bronze.events received a load in
    the last 2 days (warn: the apps may simply be quiet)."""
    from lakekit.contracts import freshness_check
    from lake_dagster.assets import Check
    name, _, sql = freshness_check(EVENTS, 'loaded_at', 'days', 2, alias='web')
    out = [Check(name, 'warn', sql, EVENTS, 'fresh'),
           Check('silver.events: view does not bind', 'error', 'SELECT * FROM web.silver.events LIMIT 0',
                 'silver.events', 'binds')]
    out += [Check(f'{t}: duplicate natural key ({WEB.tables[t][0]})', 'error',
                  f'SELECT {WEB.tables[t][0]}, count(*) AS n FROM web.{t} GROUP BY ALL HAVING count(*) > 1', t,
                  'unique_key') for t in (EVENTS, *GOLD_TABLES)]
    return out


def _load_env():
    from web_lake.loader import load_env
    load_env()


def _catalog():
    from lake_dagster.assets import asset_specs, check_job
    chk, job = check_job(WEB, checks, 'web_asset_checks', max_runtime=15 * 60, load_env=_load_env, memory_limit='2GB',
                         description='Read-only checks on the web assets; never writes')
    return asset_specs(WEB), chk, job


ASSETS, ASSET_CHECKS, web_asset_checks = _catalog()

SCHEDULES = [et_schedule(load_web_events, '*/10 * * * *', name='load_web_events_10min'), maintain_schedule]
CHECK_SCHEDULES = [et_schedule(web_asset_checks, '25 * * * *', name='web_asset_checks_hourly')]

defs = dg.Definitions(jobs=[load_web_events, maintain_web, web_asset_checks], schedules=SCHEDULES + CHECK_SCHEDULES,
                      assets=ASSETS, asset_checks=[ASSET_CHECKS])
