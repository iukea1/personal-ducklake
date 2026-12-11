"""Dagster code location `platform`: `dagster api grpc -m stock_lake.orchestration.platform` (port 4001).

Jobs that look after the host rather than a domain. Its run containers get docker.sock and the ssh config.

prune_run_containers (hourly): DockerRunLauncher leaves every run container behind (auto_remove stays off, run
monitoring looks containers up by id). Remove the EXITED ones labelled `dagster/run_id` that finished more than
PRUNE_AFTER_HOURS (default 24) ago, with their anonymous volumes, and only this project's: labelled
`stock-lake.project=lake-orch` (deploy/dagster.yaml run_launcher container_kwargs, since 2026-12-06) or, for older
containers, attached to the `lake-orch` network. Anything else is never touched: other compose projects (and any other
Dagster deployment) share this host. Then remove old lake images: per `lake-*` repo keep the 2 newest tags (the
current release and the previous one), plus dangling images built from deploy/Dockerfile.lake (label
stock-lake.image). Docker refuses to remove an image a container still uses; that image is skipped.

maintain_small (:20/:35/:50) and maintain_full (:05): `scripts/maintain_lake.py --small-only 8` and the full pass,
replacing scripts/maintain_loop.sh; built from the markets DomainOps (lake_dagster.domain_jobs). The full pass is a superset of the small one (merges every size, rewrites delete
files, vacuums SeaweedFS), so the small pass skips the full pass's slot. Both hold pool `maintenance` (limit 1,
deploy/release.sh) and maintain_lake.py's own data/maintain.lock: a lock held elsewhere (backfill.py, ship.sh, a
manual run) makes the pass log "another maintain_lake run holds the lock; exiting" and exit 0, a no-op success.
A schedule tick is skipped while a run of the same job (for the small pass: either job) is queued or running.

lake_size_guard (:10/:25/:40/:55): `ssh ci-runners sudo du -sb /srv/seaweedfs` against CAP_GB (op config, else env,
else 150). Over the cap it writes data/stop_minute_bars (first line `created-by: lake_size_guard`; the minute-bar
workers stop claiming, stock_lake/ingest/pipeline.py); back under the cap it removes that file, never one a human
wrote. Replaces maintain_loop's pkill. Its `lake host: N bytes` line goes to data/logs/maintain_loop.log as before.

catalog_backup (02:30 ET daily): pg_dump -Fc of every DomainOps' backup_databases (ducklake, dagster, web_lake,
web_ingest) in the ci-runners Postgres
container to /srv/ducklake-backups/daily/<db>-<YYYYmmddTHHMMZ>.dump (temp name, then rename), each verified with
`pg_restore --list`; keeps the newest BACKUP_KEEP per database. Any failure fails the run.

Named platform.py as the plan's module path; it is only ever imported as stock_lake.orchestration.platform, so it
doesn't shadow the stdlib module.
"""
import os
import re
import shlex
import subprocess
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import dagster as dg

from lake_dagster.domain_jobs import backup_databases, domain_jobs, ops as domain_ops
from lake_dagster.jobs import ACTIVE, Pools, command_job, et_schedule, idle  # noqa: F401  (ACTIVE, idle re-exported)
from lake_dagster.steps import data_dir, run_step, stamp  # noqa: F401

RUN_LABEL = 'dagster/run_id'
PROJECT_LABEL, PROJECT = 'stock-lake.project', 'lake-orch'   # this stack's compose project and network name
IMAGE_LABEL = 'stock-lake.image'
IMAGE_PREFIX = 'lake-'
KEEP_IMAGES = 2


def prune_after_hours():
    return float(os.getenv('PRUNE_AFTER_HOURS') or 24)


def parse_docker_time(s: str | None):
    """Docker's RFC 3339 time with nanoseconds ('2026-12-01T10:00:00.123456789Z') as an aware datetime; None for
    an empty value or Docker's zero time (a container that never ran)."""
    if not s or s.startswith('0001-01-01'):
        return None
    s = s.strip().replace('Z', '+00:00')
    main, _, rest = s.partition('.')
    if rest:  # cut the fraction to microseconds, keep the offset
        i = next((k for k, ch in enumerate(rest) if not ch.isdigit()), len(rest))
        s = f'{main}.{rest[:i][:6].ljust(6, "0")}{rest[i:]}'
    return datetime.fromisoformat(s)


def is_ours(c) -> bool:
    """A run container of this stack: labelled stock-lake.project=lake-orch, or (older ones) on the lake-orch network."""
    if (c.labels or {}).get(PROJECT_LABEL) == PROJECT:
        return True
    return PROJECT in ((c.attrs.get('NetworkSettings') or {}).get('Networks') or {})


def stale_run_containers(containers: Iterable[Any], now: datetime | None = None, hours: float | None = None):
    """The containers to remove: this stack's (is_ours), status exited, labelled dagster/run_id, finished (else
    created) more than `hours` ago. Anything else, including a container whose times can't be read, is kept."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=prune_after_hours() if hours is None else hours)
    out = []
    for c in containers:
        if RUN_LABEL not in (c.labels or {}) or c.status != 'exited' or not is_ours(c):
            continue
        state = c.attrs.get('State') or {}
        try:
            ended = parse_docker_time(state.get('FinishedAt')) or parse_docker_time(c.attrs.get('Created'))
        except ValueError:
            continue
        if ended is not None and ended < cutoff:
            out.append(c)
    return out


def _repo(tag: str):
    """'registry:5000/lake-markets:abc' -> ('registry:5000/lake-markets', 'lake-markets')."""
    repo = tag.rsplit(':', 1)[0] if ':' in tag.rsplit('/', 1)[-1] else tag
    return repo, repo.rsplit('/', 1)[-1]


def stale_images(images: Iterable[Any], keep: int = KEEP_IMAGES, protect: Iterable[str] = ()):
    """The lake images to remove: per `lake-*` repo every image but the `keep` newest (by Created), plus untagged
    images labelled stock-lake.image. Images with any tag outside `lake-*`, and image ids or tags in `protect`
    (DAGSTER_CURRENT_IMAGE), are kept."""
    protect = set(protect)
    by_repo, out = {}, []
    for im in images:
        tags = im.tags or []
        if any(t in protect for t in tags) or im.id in protect:
            continue
        if not tags:
            if ((im.labels or {}).get(IMAGE_LABEL) or '').startswith(IMAGE_PREFIX):
                out.append(im)
            continue
        repos = {_repo(t) for t in tags}
        if not all(name.startswith(IMAGE_PREFIX) for _, name in repos):
            continue
        for repo, _ in repos:
            by_repo.setdefault(repo, []).append(im)
    seen = {im.id for im in out}
    keep_ids = set()
    for ims in by_repo.values():
        ims = sorted(ims, key=lambda im: parse_docker_time(im.attrs.get('Created')) or datetime.min.replace(
            tzinfo=timezone.utc), reverse=True)
        keep_ids |= {im.id for im in ims[:keep]}
    for ims in by_repo.values():
        for im in ims:
            if im.id not in keep_ids and im.id not in seen:
                seen.add(im.id)
                out.append(im)
    return out


@dg.op(config_schema={'dry_run': dg.Field(bool, default_value=False),
                      'hours': dg.Field(dg.Noneable(float), default_value=None)})
def prune_op(context: dg.OpExecutionContext):
    import docker
    from docker.errors import APIError, NotFound

    dry = context.op_config['dry_run']
    hours = context.op_config['hours']
    client = docker.from_env()
    try:
        candidates = client.containers.list(all=True, filters={'label': RUN_LABEL, 'status': 'exited'})
        removed = 0
        for c in stale_run_containers(candidates, hours=hours):
            context.log.info(f"{'would remove' if dry else 'remove'} container {c.name} "
                             f"(run {c.labels.get(RUN_LABEL)}, finished {c.attrs.get('State', {}).get('FinishedAt')})")
            if not dry:
                try:
                    c.remove(v=True)
                    removed += 1
                except NotFound:
                    pass
                except APIError as e:
                    context.log.warning(f'container {c.name}: {e}')
        protect = [os.getenv('DAGSTER_CURRENT_IMAGE') or '']
        images = client.images.list(filters={'dangling': True}) + client.images.list()
        uniq = list({im.id: im for im in images}.values())
        dropped = 0
        for im in stale_images(uniq, protect=protect):
            context.log.info(f"{'would remove' if dry else 'remove'} image {im.short_id} {im.tags or '<none>'}")
            if not dry:
                try:
                    client.images.remove(im.id)
                    dropped += 1
                except NotFound:
                    pass
                except APIError as e:  # still used by a container (409): keep it
                    context.log.info(f'image {im.short_id} kept: {e.explanation or e}')
        context.log.info(f'removed {removed} containers, {dropped} images{" (dry run)" if dry else ""}')
    finally:
        client.close()


@dg.job(tags={'lake/job': 'prune_run_containers', 'dagster/max_runtime': 900})
def prune_run_containers():
    prune_op()


hello_platform = command_job('hello_platform', ['.venv/bin/python', '-c', "import lake, lakekit, docker; print('ok')"],
                             max_runtime=600)
hello_platform_op = hello_platform.op


# ---------------------------------------------------------------- shared
LAKE_HOST = 'ci-runners'
def ssh(remote: str, input: str | None = None, timeout: float = 600):
    """Run `remote` on ci-runners (deploy/ssh_config: key, known_hosts, BatchMode) and return the CompletedProcess."""
    return subprocess.run(['ssh', '-o', 'BatchMode=yes', LAKE_HOST, remote], input=input, capture_output=True,
                          text=True, timeout=timeout)


def append_log(job: str, line: str):
    """Append one line to data/logs/<job>.log (the format status.py and duckpond read)."""
    d = data_dir() / 'logs'
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f'{job}.log', 'a') as f:
        f.write(line + '\n')


def schedule(name: str, job: dg.JobDefinition, cron: str,
             status: dg.DefaultScheduleStatus = dg.DefaultScheduleStatus.STOPPED, **kw: Any):
    """An ET schedule that never skips a tick unless should_execute is given (lake_dagster.jobs.et_schedule)."""
    return et_schedule(job, cron, name=name, default=status, skip_if_active=False, **kw)


# ---------------------------------------------------------------- maintenance (replaces scripts/maintain_loop.sh)
# Built from the markets DomainOps (lake_dagster.domain_jobs): names, pool, crons and config are pinned there.
MARKETS_OPS = domain_ops('markets')
SMALL_MB = MARKETS_OPS.maintain[0].small_mb
MAINTAIN_DUCKDB_MEMORY = MARKETS_OPS.duckdb_memory  # as on the host; run containers have PLATFORM_MEM_LIMIT (12g)
MAINTAIN_CONFIG, MAINTAIN_ENV = MARKETS_OPS.config()
maintain_cmd = MARKETS_OPS.maintain_cmd
(maintain_small, maintain_full), (maintain_small_schedule, maintain_full_schedule) = domain_jobs('markets')
maintain_small_op, maintain_full_op = maintain_small.op, maintain_full.op


# ---------------------------------------------------------------- lake size guard
SEAWEED_DIR = '/srv/seaweedfs'
CAP_GB = 150
GUARD_MARK = 'created-by: lake_size_guard'


def stop_file():
    """data/stop_minute_bars, the file pipeline.minute_stopped() checks (same DATA_DIR rule)."""
    return data_dir() / 'stop_minute_bars'


def cap_gb(configured: float | None = None):
    return float(configured if configured is not None else (os.getenv('CAP_GB') or CAP_GB))


def parse_du(out: str | None):
    """Bytes from `du -sb DIR` output ('123\\t/srv/seaweedfs'); None if it isn't a number."""
    first = (out or '').split()
    return int(first[0]) if first and first[0].isdigit() else None


def guard_action(used_bytes: int, cap: float, stop_text: str | None):
    """What the guard does: 'create' (over the cap, no stop file), 'remove' (under the cap, the file is the guard's
    own), 'keep' (over the cap, a stop file already there) or 'none'. stop_text is the file's text, None if absent.
    A file without the guard's first line belongs to a human and is never removed."""
    if used_bytes > cap * 1e9:
        return 'keep' if stop_text is not None else 'create'
    if stop_text is not None and stop_text.splitlines()[:1] == [GUARD_MARK]:
        return 'remove'
    return 'none'


def stop_file_text(used_bytes: int, cap: float, now: datetime | None = None):
    now = now or datetime.now(timezone.utc)
    return (f'{GUARD_MARK}\n'
            f'reason: lake host {SEAWEED_DIR} at {used_bytes / 1e9:.1f} GB > cap {cap:g} GB\n'
            f'at: {now.isoformat(timespec="seconds")}\n'
            'The guard removes this file once usage is back under the cap. Free space: maintain_lake.py '
            '(--keep-hours 0 frees retired files now).\n')


@dg.op(config_schema={'cap_gb': dg.Field(dg.Noneable(float), default_value=None,
                                         description='cap in GB (default: env CAP_GB, else 150)')})
def lake_size_guard_op(context: dg.OpExecutionContext):
    cap = cap_gb(context.op_config['cap_gb'])
    r = ssh(f'sudo du -sb {SEAWEED_DIR}', timeout=300)
    used = parse_du(r.stdout) if r.returncode == 0 else None
    if used is None:
        raise dg.Failure(description=f'du on {LAKE_HOST} failed (exit {r.returncode}): {r.stderr.strip()[-300:]}')
    append_log('maintain_loop', f'== {stamp()} lake host: {used} bytes')
    path = stop_file()
    text = path.read_text() if path.exists() else None
    action = guard_action(used, cap, text)
    msg = f'lake host {used / 1e9:.1f} GB, cap {cap:g} GB: {action}'
    if action == 'create':
        path.write_text(stop_file_text(used, cap))
        append_log('maintain_loop', f'== cap {cap:g} GB reached: wrote {path} (minute-bar workers stop claiming)')
        context.log.warning(f'{msg} {path}: minute-bar workers stop claiming')
    elif action == 'remove':
        path.unlink(missing_ok=True)
        append_log('maintain_loop', f'== back under cap {cap:g} GB: removed {path}')
        context.log.info(f'{msg} {path}')
    elif action == 'keep':
        context.log.warning(f'{msg} ({path} already there)')
    else:
        context.log.info(msg + (f' ({path} is not the guard\'s: left alone)' if text is not None else ''))
    return action


@dg.job(tags={'lake/job': 'lake_size_guard', 'dagster/max_runtime': 600})
def lake_size_guard():
    lake_size_guard_op()


# ---------------------------------------------------------------- catalog backup
BACKUP_DIR = '/srv/ducklake-backups/daily'
BACKUP_DBS = backup_databases()  # every DomainOps' (ducklake, dagster, web_lake, web_ingest); a missing one fails the run
BACKUP_KEEP = 14
PG_USER = 'ducklake'  # the container's POSTGRES_USER (superuser)
PG_FILTERS = ('label=com.docker.compose.project=ducklake', 'label=com.docker.compose.service=postgres')
SAFE = re.compile(r'^[A-Za-z0-9_.-]+$')


def backup_stamp(now: datetime | None = None):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime('%Y%m%dT%H%MZ')


def dump_name(db: str, stamp_: str):
    return f'{db}-{stamp_}.dump'


def discover_cmd():
    """The ducklake Postgres container by compose labels, like deploy/provision_domain.sh."""
    filters = ' '.join(f'--filter {f}' for f in PG_FILTERS)
    return f"sudo -n docker ps {filters} --format '{{{{.Names}}}}'"


def list_cmd(directory: str = BACKUP_DIR):
    return f'sudo -n ls -1 {shlex.quote(directory)} 2>/dev/null || true'


def dump_script(container: str, db: str, stamp_: str, directory: str = BACKUP_DIR, user: str = PG_USER):
    """bash script (run with `ssh ci-runners bash -s`): pg_dump -Fc to a temp name, count the TOC entries with
    pg_restore --list (fail if none), rename into place, print `RESULT <bytes> <entries> <path>`."""
    for v in (container, db, user):
        if not SAFE.match(v):
            raise ValueError(f'unsafe name {v!r}')
    q = shlex.quote
    name = dump_name(db, stamp_)
    return f'''set -euo pipefail
dir={q(directory)}
final="$dir/{name}"
tmp="$dir/.{name}.tmp"
sudo -n mkdir -p "$dir"
sudo -n chmod 700 "$dir"
trap 'sudo -n rm -f "$tmp"' EXIT
sudo -n docker exec {container} pg_dump -U {user} -Fc {db} | sudo -n tee "$tmp" > /dev/null
n=$(sudo -n cat "$tmp" | sudo -n docker exec -i {container} pg_restore --list | grep -c '^[^;]' || true)
if [ "${{n:-0}}" -le 0 ]; then echo "pg_restore --list: no TOC entries in $tmp" >&2; exit 4; fi
sudo -n chmod 600 "$tmp"
sudo -n mv -f "$tmp" "$final"
echo "RESULT $(sudo -n stat -c %s "$final") $n $final"
'''


def parse_result(out: str | None):
    """(bytes, toc entries, path) from the script's RESULT line, else None."""
    for line in reversed((out or '').splitlines()):
        parts = line.split()
        if len(parts) == 4 and parts[0] == 'RESULT' and parts[1].isdigit() and parts[2].isdigit():
            return int(parts[1]), int(parts[2]), parts[3]
    return None


def expired_dumps(names: Iterable[str], db: str, keep: int = BACKUP_KEEP):
    """The dump file names of `db` beyond the `keep` newest (the timestamp in the name sorts by time). Names that
    aren't exactly <db>-<YYYYmmddTHHMMZ>.dump, temp files included, are never selected."""
    pat = re.compile(rf'^{re.escape(db)}-\d{{8}}T\d{{4}}Z\.dump$')
    mine = sorted((n for n in names if pat.match(n)), reverse=True)
    return mine[keep:]


def delete_cmd(names: Sequence[str], directory: str = BACKUP_DIR):
    for n in names:
        if not SAFE.match(n):
            raise ValueError(f'unsafe file name {n!r}')
    return 'sudo -n rm -f -- ' + ' '.join(shlex.quote(f'{directory}/{n}') for n in names)


def _check(r: subprocess.CompletedProcess[str], what: str):
    if r.returncode != 0:
        raise dg.Failure(description=f'{what} failed (exit {r.returncode})',
                         metadata={'stderr': dg.MetadataValue.text(r.stderr[-2000:])})
    return r.stdout


@dg.op(config_schema={'dry_run': dg.Field(bool, default_value=False),
                      'keep': dg.Field(int, default_value=BACKUP_KEEP),
                      'databases': dg.Field([str], default_value=list(BACKUP_DBS))})
def catalog_backup_op(context: dg.OpExecutionContext):
    cfg = context.op_config
    dry, keep = cfg['dry_run'], cfg['keep']
    if keep < 1:
        raise dg.Failure(description='keep must be >= 1')
    found = _check(ssh(discover_cmd(), timeout=60), 'container discovery').split()
    if len(found) != 1:
        raise dg.Failure(description=f'expected one ducklake postgres container on {LAKE_HOST}, found {found}')
    pg, st = found[0], backup_stamp()
    context.log.info(f'postgres container {pg}; stamp {st}; dir {BACKUP_DIR}{" (dry run)" if dry else ""}')
    errors = []
    for db in cfg['databases']:
        script = dump_script(pg, db, st)
        if dry:
            existing = _check(ssh(list_cmd(), timeout=60), 'list').split()
            context.log.info(f'{db}: would run on {LAKE_HOST} (bash -s):\n{script}')
            context.log.info(f'{db}: {len(existing)} files in {BACKUP_DIR}; would delete '
                             f'{expired_dumps(existing + [dump_name(db, st)], db, keep)}')
            continue
        r = ssh('bash -s', input=script, timeout=1800)
        res = parse_result(r.stdout) if r.returncode == 0 else None
        if res is None:
            errors.append(f'{db}: exit {r.returncode}: {r.stderr.strip()[-500:]}')
            context.log.error(errors[-1])
            continue
        size, entries, path = res
        context.log.info(f'{db}: {path} {size:,} bytes, {entries} TOC entries')
        context.add_output_metadata({f'{db}_bytes': size, f'{db}_toc_entries': entries, f'{db}_path': path})
        old = expired_dumps(_check(ssh(list_cmd(), timeout=60), 'list').split(), db, keep)
        if old:
            _check(ssh(delete_cmd(old), timeout=120), 'retention delete')
            context.log.info(f'{db}: deleted {len(old)} older dumps: {old}')
    if errors:
        raise dg.Failure(description='catalog_backup failed: ' + '; '.join(errors))


@dg.job(tags={'lake/job': 'catalog_backup', 'dagster/max_runtime': 3600})
def catalog_backup():
    catalog_backup_op()


# ---------------------------------------------------------------- definitions
prune_schedule = et_schedule(prune_run_containers, '17 * * * *', name='prune_run_containers_hourly',
                             default=dg.DefaultScheduleStatus.RUNNING, skip_if_active=False)
guard_schedule = et_schedule(lake_size_guard, '10,25,40,55 * * * *', name='lake_size_guard_15min')
backup_schedule = et_schedule(catalog_backup, '30 2 * * *', name='catalog_backup_daily',
                              default=dg.DefaultScheduleStatus.RUNNING, skip_if_active=False)

defs = dg.Definitions(
    jobs=[hello_platform, prune_run_containers, maintain_small, maintain_full, lake_size_guard, catalog_backup],
    schedules=[prune_schedule, maintain_small_schedule, maintain_full_schedule, guard_schedule, backup_schedule])
