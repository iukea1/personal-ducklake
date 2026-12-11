"""Guardrail: the live Dagster names stay identical across refactors.

Every code location in deploy/workspace.yaml (markets, platform, web) is reduced to what the running instance keys
on: job names and tags (lake/job, dagster/max_runtime, ...), each job's op nodes (handle, op name, pool), and every
schedule's name, job, cron, timezone and default status. Run history, schedule state and pool limits are stored by
these names, so a rename silently orphans them. The golden is snapshots/dagster_names.json; regenerate it only for
an intended change: `python -m tests.guardrails.update --i-mean-it`. Skipped where dagster isn't installed.
"""
import importlib
import json
from pathlib import Path

import pytest

GOLDEN = Path(__file__).parent / 'snapshots' / 'dagster_names.json'
LOCATIONS = {   # location name (deploy/workspace.yaml) -> module holding its `defs`
    'markets': 'stock_lake.orchestration.markets',
    'platform': 'stock_lake.orchestration.platform',
    'web': 'web_lake.orchestration',
}


def _nodes(graph, prefix=''):
    out = {}
    for node in graph.nodes:
        handle = prefix + node.name
        d = node.definition
        if hasattr(d, 'nodes'):         # a nested graph: recurse into its ops
            out.update(_nodes(d, handle + '.'))
        else:
            out[handle] = {'op': d.name, 'pool': getattr(d, 'pool', None)}
    return out


def location_snapshot(defs):
    repo = defs.get_repository_def()
    jobs = {}
    for job in sorted(repo.get_all_jobs(), key=lambda j: j.name):
        if job.name.startswith('__'):   # dagster's implicit asset job
            continue
        jobs[job.name] = {'tags': {k: str(v) for k, v in sorted(job.tags.items())}, 'ops': _nodes(job.graph)}
    schedules = {}
    for s in sorted(repo.schedule_defs, key=lambda s: s.name):
        schedules[s.name] = {'job': s.job_name, 'cron': s.cron_schedule, 'timezone': s.execution_timezone,
                             'default_status': s.default_status.value}
    sensors = sorted(s.name for s in repo.sensor_defs)
    return {'jobs': jobs, 'schedules': schedules, 'sensors': sensors}


def snapshot():
    return {name: location_snapshot(importlib.import_module(mod).defs) for name, mod in LOCATIONS.items()}


def test_dagster_names_match_golden():
    pytest.importorskip('dagster')
    golden = json.loads(GOLDEN.read_text())
    current = snapshot()
    assert sorted(current) == sorted(golden)
    for loc in golden:
        g, c = golden[loc], current[loc]
        assert sorted(c['jobs']) == sorted(g['jobs']), f'{loc}: job names changed'
        assert sorted(c['schedules']) == sorted(g['schedules']), f'{loc}: schedule names changed'
        assert c['sensors'] == g['sensors'], f'{loc}: sensor names changed'
        for job in g['jobs']:
            assert c['jobs'][job]['tags'] == g['jobs'][job]['tags'], f'{loc}/{job}: tags changed'
            assert c['jobs'][job]['ops'] == g['jobs'][job]['ops'], f'{loc}/{job}: op names or pools changed'
        for s in g['schedules']:
            assert c['schedules'][s] == g['schedules'][s], f'{loc}/{s}: schedule changed'
    assert current == golden


def test_every_workspace_location_is_snapshotted():
    workspace = (Path(__file__).parents[2] / 'deploy' / 'workspace.yaml').read_text()
    names = {line.split(':', 1)[1].strip() for line in workspace.splitlines() if 'location_name:' in line}
    assert names == set(LOCATIONS)
