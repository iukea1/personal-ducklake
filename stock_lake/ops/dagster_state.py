"""What the Dagster stack is doing right now, for host tools (status.py, duckpond, ship.sh). Stdlib only.

    DagsterClient(url, timeout)   the GraphQL API: active_runs, locations, schedules (reads: empty if Dagster is
                                  down), start_schedule / stop_schedule / launch (writes: raise DagsterError)
    active_runs()     runs QUEUED / STARTING / STARTED, from the Dagster GraphQL API ([] if Dagster is down)
    locations()       code location names of the workspace (markets, platform, web, ...), None if Dagster is down
    schedules()       schedule states of every code location ([] if Dagster is down)
    run_containers()  running containers labelled dagster/run_id (`docker ps`; [] without docker)
    container_of(pid) the docker container id of a host pid (from /proc/<pid>/cgroup), else None
    dagster_job(pid)  'dagster:<job>' for a process inside a run container, else None

During the cron-to-Dagster move a job runs either as its cron script (scripts/morning.sh ...) or as a Dagster run
(job morning, nightly_minute_bars, weekly, option_snapshots); CRON_LOG maps a job to its cron log name. Processes in
a run container are ordinary host processes (/proc shows them, uid 1000, cwd /app, argv relative to /app).

    .venv/bin/python stock_lake/ops/dagster_state.py           # active runs, containers, schedules
    .venv/bin/python stock_lake/ops/dagster_state.py --busy    # one line per active run (ship.sh busy_jobs)
    .venv/bin/python stock_lake/ops/dagster_state.py --json
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

GRAPHQL_URL = os.getenv('DAGSTER_GRAPHQL_URL') or f"http://127.0.0.1:{os.getenv('DAGSTER_UI_PORT') or 3070}/graphql"
TIMEOUT = 3
ACTIVE = ('QUEUED', 'STARTING', 'STARTED')
REPOSITORY = '__repository__'  # the repository name of a Definitions-based code location
WORKSPACE_YAML = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'deploy', 'workspace.yaml')
CRON_LOG = {'morning': 'morning', 'nightly_minute_bars': 'nightly', 'weekly': 'weekly',
            'option_snapshots': 'option_snapshots'}  # Dagster job -> cron script / data/logs/<name>.log

RUNS_QUERY = '''query ActiveRuns($statuses: [RunStatus!]) {
  runsOrError(filter: {statuses: $statuses}) {
    __typename
    ... on Runs { results { runId jobName status startTime tags { key value } } }
    ... on PythonError { message }
  }
}'''
WORKSPACE_QUERY = '{ workspaceOrError { __typename ... on Workspace { locationEntries { name } } } }'
SCHEDULES_QUERY = '''query Schedules($location: String!) {
  schedulesOrError(repositorySelector: {repositoryLocationName: $location, repositoryName: "%s"}) {
    __typename
    ... on Schedules { results { name cronSchedule executionTimezone pipelineName scheduleState { status } } }
    ... on PythonError { message }
    ... on RepositoryNotFoundError { message }
  }
}''' % REPOSITORY
SCHEDULE_STATE_QUERY = '''query ScheduleState($selector: ScheduleSelector!) {
  scheduleOrError(scheduleSelector: $selector) {
    __typename
    ... on Schedule { name scheduleState { id status } }
    ... on PythonError { message }
    ... on ScheduleNotFoundError { message }
  }
}'''
SCHEDULE_RESULT = '''__typename
    ... on ScheduleStateResult { scheduleState { id status } }
    ... on PythonError { message }
    ... on UnauthorizedError { message }
    ... on ScheduleNotFoundError { message }'''
START_SCHEDULE = f'''mutation StartSchedule($selector: ScheduleSelector!) {{
  startSchedule(scheduleSelector: $selector) {{
    {SCHEDULE_RESULT}
  }}
}}'''
STOP_SCHEDULE = f'''mutation StopSchedule($id: String!) {{
  stopRunningSchedule(id: $id) {{
    {SCHEDULE_RESULT}
  }}
}}'''
LAUNCH_RUN = '''mutation LaunchRun($params: ExecutionParams!) {
  launchRun(executionParams: $params) {
    __typename
    ... on LaunchRunSuccess { run { runId } }
    ... on PythonError { message }
    ... on RunConfigValidationInvalid { errors { message } }
    ... on InvalidSubsetError { message }
    ... on PipelineNotFoundError { message }
    ... on RunConflict { message }
    ... on UnauthorizedError { message }
    ... on InvalidStepError { invalidStepKey }
    ... on InvalidOutputError { invalidOutputName }
  }
}'''
DOCKER_FORMAT = '\t'.join(('{{.ID}}', '{{.Names}}', '{{.Label "dagster/run_id"}}', '{{.Label "dagster/job_name"}}',
                           '{{.Status}}', '{{.CreatedAt}}'))
CGROUP_ID = re.compile(r'(?:docker-|/docker/)([0-9a-f]{64})')

_cache = {}


def _cached(key: Any, ttl: float, fn: Callable[[], Any]):
    """fn() memoized for ttl seconds (0: no cache). duckpond polls its pages every few seconds."""
    if ttl:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
    value = fn()
    _cache[key] = (time.monotonic(), value)
    return value


class DagsterError(RuntimeError):
    """A write (start/stop schedule, launch) that Dagster refused, or a server that didn't answer."""


def request(query: str, variables: dict[str, Any] | None = None, timeout: float = TIMEOUT, url: str | None = None):
    """(data, error) of a GraphQL answer: error is None on success, else a short text (unreachable, GraphQL errors)."""
    body = json.dumps({'query': query, 'variables': variables or {}}).encode()
    req = urllib.request.Request(url or GRAPHQL_URL, data=body, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = json.load(r)
    except Exception as e:  # noqa: BLE001  (down, refused, timeout, bad JSON: all mean "no Dagster")
        return None, f'Dagster GraphQL {url or GRAPHQL_URL} unreachable: {type(e).__name__}'
    if not isinstance(payload, dict):
        return None, 'Dagster GraphQL: not a JSON object'
    if payload.get('errors'):
        return None, '; '.join(str(e.get('message', e)) if isinstance(e, dict) else str(e) for e in payload['errors'])
    return payload.get('data'), None


def graphql(query: str, variables: dict[str, Any] | None = None, timeout: float = TIMEOUT, url: str | None = None):
    """The `data` of a GraphQL answer, or None if the server can't be reached or answers with errors."""
    return request(query, variables, timeout, url)[0]


def workspace_locations(path: str = WORKSPACE_YAML):
    """The location_name entries of deploy/workspace.yaml (regex, no yaml dependency); markets, platform, web if
    the file can't be read."""
    try:
        with open(path) as f:
            names = re.findall(r'^\s*location_name:\s*["\']?([A-Za-z0-9_.-]+)', f.read(), re.M)
    except OSError:
        names = []
    return tuple(names) or ('markets', 'platform', 'web')


LOCATIONS = workspace_locations()  # fallback only, when the workspace query fails but the server answers


# -- runs -----------------------------------------------------------------------------------------------------------

def parse_runs(data: dict[str, Any] | None):
    """runsOrError data -> [{run_id, job, status, start, tags, container_id, location}] (start: epoch s or None)."""
    res = (data or {}).get('runsOrError') or {}
    out = []
    for r in res.get('results') or []:
        tags = {t['key']: t['value'] for t in r.get('tags') or []}
        out.append({'run_id': r['runId'], 'job': r['jobName'], 'status': r['status'], 'start': r.get('startTime'),
                    'tags': tags, 'container_id': tags.get('docker/container_id'),
                    'location': tags.get('dagster/code_location')})
    return out


def parse_locations(data: dict[str, Any] | None):
    res = (data or {}).get('workspaceOrError') or {}
    return [e['name'] for e in res.get('locationEntries') or []]


def parse_schedules(data: dict[str, Any] | None, location: str):
    res = (data or {}).get('schedulesOrError') or {}
    return [{'location': location, 'name': s['name'], 'job': s.get('pipelineName'), 'cron': s.get('cronSchedule'),
             'timezone': s.get('executionTimezone'), 'status': (s.get('scheduleState') or {}).get('status')}
            for s in res.get('results') or []]


def _result(data: dict[str, Any] | None, field: str, ok_type: str, what: str):
    """The `field` union of a mutation answer if its __typename is ok_type, else DagsterError with Dagster's text."""
    res = (data or {}).get(field) or {}
    if res.get('__typename') == ok_type:
        return res
    detail = res.get('message') or '; '.join(e.get('message', '') for e in res.get('errors') or []) or json.dumps(res)
    raise DagsterError(f"{what}: {res.get('__typename') or 'no answer'}: {detail}")


class DagsterClient:
    """The Dagster GraphQL API at `url` (default GRAPHQL_URL). Reads return empty values when Dagster is down (host
    tools keep working without it); writes raise DagsterError, so a cutover script sees every refusal."""

    def __init__(self, url: str | None = None, timeout: float = TIMEOUT):
        self.url = url
        self.timeout = timeout

    def query(self, query: str, variables: dict[str, Any] | None = None):
        """`data` of the answer, None if Dagster is down or answers with errors."""
        return graphql(query, variables, self.timeout, self.url)

    def call(self, query: str, variables: dict[str, Any] | None = None):
        """`data` of the answer; DagsterError if Dagster is down or answers with GraphQL errors."""
        data, err = request(query, variables, self.timeout, self.url)
        if err:
            raise DagsterError(err)
        return data

    # reads
    def active_runs(self, ttl: float = 0):
        """Runs QUEUED, STARTING or STARTED; [] if Dagster is down."""
        return _cached(('runs', self.url), ttl, lambda: parse_runs(
            self.query(RUNS_QUERY, {'statuses': list(ACTIVE)})))

    def locations(self):
        """Code location names from the workspace (a new location shows up by itself), LOCATIONS when the server
        answers without them, None if Dagster is down."""
        data = self.query(WORKSPACE_QUERY)
        return None if data is None else (parse_locations(data) or list(LOCATIONS))

    def schedules(self, only: Iterable[str] | None = None, ttl: float = 0):
        """Every schedule of the workspace's code locations (or of `only`) with its state (RUNNING / STOPPED); []
        if Dagster is down."""
        def fetch():
            locs = list(only) if only else self.locations()
            if not locs:
                return []  # down: don't wait another timeout per location
            out = []
            for loc in locs:
                out += parse_schedules(self.query(SCHEDULES_QUERY, {'location': loc}), loc)
            return out
        return _cached(('schedules', tuple(only or ()), self.url), ttl, fetch)

    @staticmethod
    def selector(location: str, name: str):
        return {'repositoryLocationName': location, 'repositoryName': REPOSITORY, 'scheduleName': name}

    def schedule_state(self, location: str, name: str):
        """{'id', 'status'} of one schedule's state; DagsterError if Dagster is down or doesn't know it."""
        data = self.call(SCHEDULE_STATE_QUERY, {'selector': self.selector(location, name)})
        return _result(data, 'scheduleOrError', 'Schedule', f'schedule {location}/{name}')['scheduleState']

    # writes
    def start_schedule(self, location: str, name: str):
        """Start a schedule (the UI's toggle, `dagster schedule start`); returns its new status ('RUNNING')."""
        data = self.call(START_SCHEDULE, {'selector': self.selector(location, name)})
        return _result(data, 'startSchedule', 'ScheduleStateResult', f'start {location}/{name}')['scheduleState'][
            'status']

    def stop_schedule(self, location: str, name: str):
        """Stop a schedule; returns its new status ('STOPPED')."""
        state_id = self.schedule_state(location, name)['id']
        data = self.call(STOP_SCHEDULE, {'id': state_id})
        return _result(data, 'stopRunningSchedule', 'ScheduleStateResult', f'stop {location}/{name}')[
            'scheduleState']['status']

    def launch(self, location: str, job: str, run_config: dict[str, Any] | None = None, tags: dict[str, Any] | None = None):
        """Launch a run of `job` (queued behind the run coordinator); returns its run id."""
        params = {'selector': {'repositoryLocationName': location, 'repositoryName': REPOSITORY, 'jobName': job},
                  'runConfigData': run_config or {},
                  'executionMetadata': {'tags': [{'key': k, 'value': str(v)} for k, v in (tags or {}).items()]}}
        data = self.call(LAUNCH_RUN, {'params': params})
        return _result(data, 'launchRun', 'LaunchRunSuccess', f'launch {location}/{job}')['run']['runId']


def active_runs(timeout: float = TIMEOUT, ttl: float = 0, url: str | None = None):
    """Runs QUEUED, STARTING or STARTED; [] if Dagster is down."""
    return DagsterClient(url, timeout).active_runs(ttl)


def locations(timeout: float = TIMEOUT, url: str | None = None):
    """Code location names from the workspace (so a new location such as `web` shows up by itself); None if down."""
    return DagsterClient(url, timeout).locations()


def schedules(only: Iterable[str] | None = None, timeout: float = TIMEOUT, ttl: float = 0, url: str | None = None):
    """Every schedule of the workspace's code locations (or of `only`) with its state (RUNNING / STOPPED); [] if
    Dagster is down."""
    return DagsterClient(url, timeout).schedules(only, ttl)


def cron_jobs_running(runs: Iterable[dict[str, Any]]):
    """{cron log name: run} for the active runs of the cron-script jobs (morning, nightly, weekly, option_snapshots)."""
    return {CRON_LOG[r['job']]: r for r in runs if r['job'] in CRON_LOG}


# -- containers -----------------------------------------------------------------------------------------------------

def parse_docker_ps(text: str):
    """`docker ps --format DOCKER_FORMAT` -> [{id, name, run_id, job, status, created}]."""
    out = []
    for line in text.splitlines():
        f = line.split('\t')
        if len(f) < 6 or not f[2]:
            continue
        out.append({'id': f[0], 'name': f[1], 'run_id': f[2], 'job': f[3], 'status': f[4], 'created': f[5]})
    return out


def run_containers(timeout: float = 5, ttl: float = 0):
    """Running containers labelled dagster/run_id; [] if docker isn't there or fails."""
    def fetch():
        try:
            p = subprocess.run(['docker', 'ps', '--no-trunc', '--filter', 'label=dagster/run_id',
                                '--format', DOCKER_FORMAT], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            return []
        return parse_docker_ps(p.stdout) if p.returncode == 0 else []
    return _cached('containers', ttl, fetch)


def parse_cgroup(text: str | None):
    m = CGROUP_ID.search(text or '')
    return m[1] if m else None


def container_of(pid: int | str):
    """The 64-hex docker container id the process runs in, else None (a host process)."""
    try:
        with open(f'/proc/{pid}/cgroup') as f:
            return parse_cgroup(f.read())
    except OSError:
        return None


def job_of_container(cid: str | None, containers: Iterable[dict[str, Any]]):
    """The dagster job name of container `cid` (full or short id), else None (not a run container)."""
    if not cid:
        return None
    for c in containers:
        if c['id'].startswith(cid) or cid.startswith(c['id']):
            return c['job'] or '?'
    return None


def dagster_job(pid: int | str, containers: list[dict[str, Any]] | None = None):
    """'dagster:<job>' for a process inside a Dagster run container, else None."""
    cid = container_of(pid)
    if not cid:
        return None
    job = job_of_container(cid, run_containers(ttl=10) if containers is None else containers)
    return f'dagster:{job}' if job else None


# -- CLI ------------------------------------------------------------------------------------------------------------

def busy_lines(runs: Iterable[dict[str, Any]]):
    return [f"  dagster run {r['job']} {r['status']} {r['run_id'][:8]}"
            + (f" since {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['start']))}" if r['start'] else '')
            for r in runs]


def main(argv: list[str] | None = None):
    argv = sys.argv[1:] if argv is None else argv
    runs = active_runs()
    if '--busy' in argv:
        print('\n'.join(busy_lines(runs)) if runs else '', end='\n' if runs else '')
        return 0
    data = {'graphql': GRAPHQL_URL, 'active_runs': runs, 'run_containers': run_containers(), 'schedules': schedules()}
    if '--json' in argv:
        print(json.dumps(data, indent=1, default=str))
        return 0
    print('active runs:\n' + ('\n'.join(busy_lines(runs)) or '  none'))
    print('run containers:\n' + ('\n'.join(f"  {c['name']} {c['job']} {c['run_id'][:8]} {c['status']}"
                                           for c in data['run_containers']) or '  none'))
    print('schedules:\n' + ('\n'.join(f"  {s['location']}/{s['name']} {s['status']} ({s['cron']})"
                                      for s in data['schedules']) or '  none (Dagster down?)'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
