"""dagster_state parses the GraphQL answers and `docker ps` output; every failure means "no Dagster", never an error."""
import json
import urllib.request

import pytest

from stock_lake.ops import dagster_state as ds

RUNS = {'runsOrError': {'__typename': 'Runs', 'results': [
    {'runId': 'a1b2c3d4-0000-0000-0000-000000000001', 'jobName': 'nightly_minute_bars', 'status': 'STARTED',
     'startTime': 1796187904.6, 'tags': [{'key': 'dagster/code_location', 'value': 'markets'},
                                         {'key': 'docker/container_id', 'value': 'f' * 64}]},
    {'runId': 'b1b2c3d4-0000-0000-0000-000000000002', 'jobName': 'maintain_small', 'status': 'QUEUED',
     'startTime': None, 'tags': []}]}}
SCHEDULES = {'schedulesOrError': {'__typename': 'Schedules', 'results': [
    {'name': 'maintain_full_hourly', 'cronSchedule': '5 * * * *', 'executionTimezone': 'America/New_York',
     'pipelineName': 'maintain_full', 'scheduleState': {'status': 'RUNNING'}},
    {'name': 'weekly_schedule', 'cronSchedule': '5 6 * * 6', 'executionTimezone': 'America/New_York',
     'pipelineName': 'weekly', 'scheduleState': {'status': 'STOPPED'}}]}}
CID = '1e06b243c97dcc904d11448e19779f6de881d27d1c84f60fd0b8041975c5efd6'
PS = (f'{CID}\tdreamy_ptolemy\ta1b2c3d4-0000-0000-0000-000000000001\tnightly_minute_bars\tUp 3 minutes\t'
      '2026-12-02 00:01:05 -0500 EST\n'
      f'{"0" * 64}\tother\t\t\tUp 1 hour\t2026-12-01 23:00:00 -0500 EST\n')


def test_parse_runs():
    runs = ds.parse_runs(RUNS)
    assert [(r['job'], r['status']) for r in runs] == [('nightly_minute_bars', 'STARTED'), ('maintain_small', 'QUEUED')]
    assert runs[0]['container_id'] == 'f' * 64 and runs[0]['location'] == 'markets' and runs[1]['start'] is None
    assert ds.parse_runs(None) == [] and ds.parse_runs({'runsOrError': {'__typename': 'PythonError'}}) == []
    assert set(ds.cron_jobs_running(runs)) == {'nightly'}


def test_parse_schedules():
    s = ds.parse_schedules(SCHEDULES, 'platform')
    assert [(x['location'], x['name'], x['job'], x['status']) for x in s] == [
        ('platform', 'maintain_full_hourly', 'maintain_full', 'RUNNING'), ('platform', 'weekly_schedule', 'weekly', 'STOPPED')]
    assert ds.parse_schedules({'schedulesOrError': {'__typename': 'RepositoryNotFoundError'}}, 'x') == []


def test_parse_docker_ps_and_cgroup():
    cs = ds.parse_docker_ps(PS)
    assert len(cs) == 1 and cs[0]['job'] == 'nightly_minute_bars' and cs[0]['name'] == 'dreamy_ptolemy'
    assert ds.parse_cgroup(f'0::/system.slice/docker-{CID}.scope\n') == CID
    assert ds.parse_cgroup(f'12:memory:/docker/{CID}\n') == CID
    assert ds.parse_cgroup('0::/user.slice/user-1000.slice/session-3.scope\n') is None
    assert ds.job_of_container(CID, cs) == 'nightly_minute_bars'
    assert ds.job_of_container(CID[:12], cs) == 'nightly_minute_bars'
    assert ds.job_of_container('0' * 64, cs) is None and ds.job_of_container(None, cs) is None


def test_dagster_job(monkeypatch):
    monkeypatch.setattr(ds, 'container_of', lambda pid: CID if pid == 7 else None)
    cs = ds.parse_docker_ps(PS)
    assert ds.dagster_job(7, cs) == 'dagster:nightly_minute_bars'
    assert ds.dagster_job(8, cs) is None


def test_graphql_down_means_empty(monkeypatch):
    def boom(*a, **k):
        raise OSError('refused')
    monkeypatch.setattr(urllib.request, 'urlopen', boom)
    assert ds.active_runs() == [] and ds.schedules() == []


def test_graphql_answers(monkeypatch):
    class Resp:
        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return json.dumps({'data': self.data}).encode()

    def fake(req, timeout):
        assert timeout == ds.TIMEOUT
        q = json.loads(req.data)['query']
        if 'workspaceOrError' in q:
            return Resp({'workspaceOrError': {'__typename': 'Workspace', 'locationEntries': [
                {'name': 'markets'}, {'name': 'platform'}, {'name': 'web'}]}})
        return Resp(RUNS if 'runsOrError' in q else SCHEDULES)
    monkeypatch.setattr(urllib.request, 'urlopen', fake)
    assert len(ds.active_runs()) == 2
    assert [s['location'] for s in ds.schedules()] == ['markets'] * 2 + ['platform'] * 2 + ['web'] * 2
    assert ds.locations() == ['markets', 'platform', 'web']
    assert ds.busy_lines(ds.active_runs())[1] == '  dagster run maintain_small QUEUED b1b2c3d4'


def test_docker_missing(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError('docker')
    monkeypatch.setattr(ds.subprocess, 'run', boom)
    assert ds.run_containers() == []


def _fake_server(monkeypatch, answers, seen):
    """urlopen answering by the GraphQL operation's first field: answers[field] is the `data` (or a callable)."""
    class Resp:
        def __init__(self, payload):
            self.payload = payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return json.dumps(self.payload).encode()

    def fake(req, timeout):
        body = json.loads(req.data)
        seen.append(body)
        for key, data in answers.items():
            if key in body['query']:
                return Resp({'data': data(body['variables']) if callable(data) else data})
        return Resp({'errors': [{'message': 'unknown query'}]})
    monkeypatch.setattr(urllib.request, 'urlopen', fake)


def test_client_schedule_mutations(monkeypatch):
    seen = []
    state = {'id': 'origin::selector', 'status': 'STOPPED'}
    _fake_server(monkeypatch, {
        'startSchedule': lambda v: {'startSchedule': {'__typename': 'ScheduleStateResult',
                                                      'scheduleState': {'id': state['id'], 'status': 'RUNNING'}}},
        'scheduleOrError': {'scheduleOrError': {'__typename': 'Schedule', 'name': 'x', 'scheduleState': state}},
        'stopRunningSchedule': lambda v: {'stopRunningSchedule': {
            '__typename': 'ScheduleStateResult', 'scheduleState': {'id': v['id'], 'status': 'STOPPED'}}},
    }, seen)
    c = ds.DagsterClient('http://dagster.test/graphql')
    assert c.start_schedule('web', 'load_web_events_10min') == 'RUNNING'
    assert seen[-1]['variables']['selector'] == {'repositoryLocationName': 'web', 'repositoryName': '__repository__',
                                                 'scheduleName': 'load_web_events_10min'}
    assert c.stop_schedule('web', 'load_web_events_10min') == 'STOPPED'
    assert seen[-1]['variables'] == {'id': 'origin::selector'}


def test_client_errors_raise_on_writes_only(monkeypatch):
    seen = []
    _fake_server(monkeypatch, {
        'startSchedule': {'startSchedule': {'__typename': 'ScheduleNotFoundError', 'message': 'Schedule nope'}},
        'launchRun': {'launchRun': {'__typename': 'RunConfigValidationInvalid', 'errors': [{'message': 'bad op'}]}},
    }, seen)
    c = ds.DagsterClient()
    with pytest.raises(ds.DagsterError, match='ScheduleNotFoundError: Schedule nope'):
        c.start_schedule('web', 'nope')
    with pytest.raises(ds.DagsterError, match='bad op'):
        c.launch('markets', 'hello', run_config={'ops': {}})
    with pytest.raises(ds.DagsterError, match='unknown query'):
        c.schedule_state('web', 'x')
    assert c.active_runs() == []  # a read with GraphQL errors means "no Dagster", not an exception


def test_client_launch(monkeypatch):
    seen = []
    _fake_server(monkeypatch, {'launchRun': {'launchRun': {'__typename': 'LaunchRunSuccess', 'run': {'runId': 'r1'}}}},
                 seen)
    assert ds.DagsterClient().launch('markets', 'backfill', {'ops': {}}, tags={'lake/syms': 'KO', 'n': 2}) == 'r1'
    p = seen[-1]['variables']['params']
    assert p['selector'] == {'repositoryLocationName': 'markets', 'repositoryName': '__repository__',
                             'jobName': 'backfill'}
    assert p['executionMetadata']['tags'] == [{'key': 'lake/syms', 'value': 'KO'}, {'key': 'n', 'value': '2'}]


def test_client_down_on_write(monkeypatch):
    def boom(*a, **k):
        raise OSError('refused')
    monkeypatch.setattr(urllib.request, 'urlopen', boom)
    with pytest.raises(ds.DagsterError, match='unreachable'):
        ds.DagsterClient().start_schedule('web', 'x')
    assert ds.DagsterClient().locations() is None and ds.locations() is None


def test_location_fallback_from_workspace(tmp_path):
    assert ds.workspace_locations() == ('markets', 'platform', 'web')
    f = tmp_path / 'workspace.yaml'
    f.write_text('load_from:\n  - grpc_server:\n      location_name: markets\n  - grpc_server:\n'
                 '      location_name: "crypto"\n')
    assert ds.workspace_locations(f) == ('markets', 'crypto')
    assert ds.workspace_locations(tmp_path / 'missing.yaml') == ('markets', 'platform', 'web')
