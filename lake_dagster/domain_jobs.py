"""Per-domain Dagster jobs built from one spec: the maintain_lake.py passes and the catalog databases to back up.

    DomainOps(domain, maintain, log, pool, duckdb_memory, backup_databases, args)   what a domain runs
    Maintain(job, schedule, cron, small_mb, max_runtime, skip_if_active, op_description)   one maintain pass
    OPS                          {domain name: DomainOps} for the registered domains (lakekit.registry names)
    ops(name)                    a domain's DomainOps; a registered domain without an entry gets default_ops(name)
    domain_jobs(name)            (jobs, schedules) of that domain; built once per name, so every code location that
                                 asks gets the same job objects
    backup_databases()           every domain's backup_databases in registry order (catalog_backup's default)

The spec stays in lake_dagster (not on lakekit.Domain): it is orchestration only, and lakekit never imports dagster.
Names are live Dagster names (tests/orchestration/test_dagster_names_snapshot.py pins them): a renamed job, op or
schedule detaches its schedule state and run history, so the markets passes keep maintain_small / maintain_full and
web keeps maintain_web, whatever a new domain's defaults would be.

A maintain job is command_job(job, [PY, 'scripts/maintain_lake.py', *args, '--small-only', N]) on pool `pool`,
appending to data/logs/<log>.log; with duckdb_memory set its op takes config duckdb_memory_limit (default that value)
and passes it as DUCKDB_MEMORY_LIMIT. args defaults to ('--domain', name), except markets (maintain_lake.py's
default domain, so its command line stays the classic one).
"""
from dataclasses import dataclass

import dagster as dg

from lake_dagster.jobs import Pools, command_job, et_schedule
from lake_dagster.plan import PY

MAINTAIN_SCRIPT = 'scripts/maintain_lake.py'
DEFAULT_DOMAIN = 'markets'   # maintain_lake.py without --domain
MEM_DESCRIPTION = 'DUCKDB_MEMORY_LIMIT for the pass (spills beyond it)'


@dataclass(frozen=True)
class Maintain:
    """One maintain_lake.py pass: job `job` scheduled as `schedule` on `cron` (America/New_York).

    small_mb: --small-only N (None = the full pass). skip_if_active: et_schedule's (True: while this job is active;
    a tuple of job names: while any is; False: never skip). op_description: text for the op; '{cmd}' is replaced
    by the command line."""
    job: str
    schedule: str
    cron: str
    small_mb: float = None
    max_runtime: int = 3600
    skip_if_active: object = True
    op_description: str = None
    default_status: dg.DefaultScheduleStatus = dg.DefaultScheduleStatus.STOPPED


@dataclass(frozen=True)
class DomainOps:
    domain: str                              # lakekit.registry name
    maintain: tuple = ()                     # Maintain passes, in job order
    log: str = None                          # data/logs/<log>.log (default maintain_<domain>)
    pool: str = Pools.MAINTENANCE            # every domain's passes share it (limit 1, deploy/release.sh)
    duckdb_memory: str = None                # config duckdb_memory_limit default; None = no config, inherit env
    backup_databases: tuple = ()             # Postgres databases catalog_backup dumps (a missing one fails it)
    args: tuple = None                       # maintain_lake.py arguments before --small-only (default --domain D)

    @property
    def log_name(self):
        return self.log or f'maintain_{self.domain}'

    def maintain_args(self):
        if self.args is not None:
            return tuple(self.args)
        return () if self.domain == DEFAULT_DOMAIN else ('--domain', self.domain)

    def maintain_cmd(self, small_mb=None):
        cmd = [PY, MAINTAIN_SCRIPT, *self.maintain_args()]
        return cmd + ['--small-only', f'{small_mb:g}'] if small_mb else cmd

    def config(self):
        if not self.duckdb_memory:
            return None, None
        return ({'duckdb_memory_limit': dg.Field(str, default_value=self.duckdb_memory, description=MEM_DESCRIPTION)},
                {'DUCKDB_MEMORY_LIMIT': 'duckdb_memory_limit'})


def default_ops(name):
    """A registered domain without an OPS entry: one full pass hourly at :45 as maintain_<name>, no backups."""
    return DomainOps(name, maintain=(Maintain(f'maintain_{name}', f'maintain_{name}_hourly', '45 * * * *',
                                              skip_if_active=False, op_description='{cmd}'),))


OPS = {
    # markets: the classic maintain_loop.sh passes. The full pass (:05) is a superset of the small one, so the small
    # pass skips while either runs. 'dagster' (the orchestrator's run storage, same Postgres) is listed here to keep
    # catalog_backup's live default order: ducklake, dagster, web_lake, web_ingest.
    'markets': DomainOps(
        'markets', log='maintain_loop', duckdb_memory='8GB', backup_databases=('ducklake', 'dagster'),
        maintain=(Maintain('maintain_small', 'maintain_small_15min', '20,35,50 * * * *', small_mb=8, max_runtime=1800,
                           skip_if_active=('maintain_small', 'maintain_full'),
                           op_description='Exit 0 also when another run holds data/maintain.lock (the pass is '
                                          'skipped, see the step output).'),
                  Maintain('maintain_full', 'maintain_full_hourly', '5 * * * *', max_runtime=3 * 3600))),
    # web: one hourly full pass; exit 0 also when another run holds data/maintain_web.lock (the pass is skipped).
    'web': DomainOps(
        'web', log='maintain_web', backup_databases=('web_lake', 'web_ingest'),
        maintain=(Maintain('maintain_web', 'maintain_web_hourly', '45 * * * *', skip_if_active=False,
                           op_description='{cmd}'),)),
}


def domain_names():
    """Registered domain names (lakekit.registry, no domain module imported); OPS names not registered follow."""
    from lakekit import registry
    names = list(registry.names())
    return names + [n for n in OPS if n not in names]


def ops(name):
    return OPS.get(name) or default_ops(name)


def backup_databases():
    """catalog_backup's default: every domain's backup_databases, registry order, first occurrence wins."""
    out = []
    for n in domain_names():
        out += [db for db in ops(n).backup_databases if db not in out]
    return tuple(out)


def maintain_job(spec, m):
    cmd = spec.maintain_cmd(m.small_mb)
    config, env_config = spec.config()
    desc = m.op_description.replace('{cmd}', ' '.join(cmd)) if m.op_description else None
    return command_job(m.job, cmd, pool=spec.pool, max_runtime=m.max_runtime, log=spec.log_name, config=config,
                       env_config=env_config, op_description=desc)


_BUILT = {}


def domain_jobs(name):
    """(jobs, schedules) for domain `name`, in spec order. Cached: Dagster requires one definition per job name
    within a location, and tests compare objects."""
    if name not in _BUILT:
        spec = ops(name)
        jobs, schedules = [], []
        for m in spec.maintain:
            job = maintain_job(spec, m)
            skip = tuple(m.skip_if_active) if isinstance(m.skip_if_active, (list, tuple)) else m.skip_if_active
            jobs.append(job)
            schedules.append(et_schedule(job, m.cron, name=m.schedule, default=m.default_status, skip_if_active=skip))
        _BUILT[name] = (tuple(jobs), tuple(schedules))
    jobs, schedules = _BUILT[name]
    return list(jobs), list(schedules)
