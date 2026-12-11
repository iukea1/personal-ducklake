"""lake_dagster.locations / manifest and the deploy/ files generated from them: the generated files are current,
compose.yaml and release.sh agree with the manifest, and the live location names, ports and pools don't move.

Runs on the host venv too (no dagster): the lake_dagster package __init__ imports dagster, so without it the tests
load locations/manifest under a stub package. Pool tests need dagster (the scratch / image venv).
"""
import importlib
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / 'deploy'
RELEASE = DEPLOY / 'release.sh'


@pytest.fixture(scope='module')
def mf():
    try:
        import dagster  # noqa: F401
    except ImportError:
        pass
    else:
        yield importlib.import_module('lake_dagster.manifest')
        return
    saved = {k: sys.modules.get(k) for k in ('lake_dagster', 'lake_dagster.locations', 'lake_dagster.manifest')}
    stub = types.ModuleType('lake_dagster')
    stub.__path__ = [str(ROOT / 'lake_dagster')]
    sys.modules['lake_dagster'] = stub
    for k in ('lake_dagster.locations', 'lake_dagster.manifest'):
        sys.modules.pop(k, None)
    try:
        yield importlib.import_module('lake_dagster.manifest')
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def bash_array(name):
    """Rows of a bash array NAME=( "..." ... ) in release.sh (comments skipped)."""
    m = re.search(rf'^{name}=\(\n(.*?)^\)', RELEASE.read_text(), re.S | re.M)
    assert m, f'{name} not found in release.sh'
    return [line.strip().strip('"').split() for line in m.group(1).splitlines()
            if line.strip() and not line.strip().startswith('#')]


def bash_scalar(name):
    m = re.search(rf'^{name}="([^"]*)"', RELEASE.read_text(), re.M)
    assert m, f'{name} not found in release.sh'
    return m.group(1).split()


# -- live names -----------------------------------------------------------------------------------------------------
def test_live_locations_are_pinned(mf):
    locs = [(loc.name, loc.module, loc.port, loc.service, loc.mem_env, loc.mem_default) for loc in mf.locations()]
    assert locs == [
        ('markets', 'stock_lake.orchestration.markets', 4000, 'markets-code', 'MARKETS_MEM_LIMIT', '24g'),
        ('platform', 'stock_lake.orchestration.platform', 4001, 'platform-code', 'PLATFORM_MEM_LIMIT', '12g'),
        ('web', 'web_lake.orchestration', 4002, 'web-code', 'WEB_MEM_LIMIT', '4g'),
    ]
    assert mf.services() == ['markets-code', 'platform-code', 'web-code', 'dagster-webserver', 'dagster-daemon']


def test_new_domain_gets_a_derived_location(mf):
    L = sys.modules['lake_dagster.locations']
    specs = {'markets': 'stock_lake.domain:MARKETS', 'web': 'web_lake.domain:WEB', 'games': 'games_lake.domain:GAMES'}
    locs = {loc.name: loc for loc in L.locations(specs)}
    g = locs['games']
    assert (g.module, g.port, g.mem_env, g.mem_default, g.service) == \
        ('games_lake.orchestration', 4003, 'GAMES_MEM_LIMIT', '4g', 'games-code')
    assert [loc.port for loc in L.locations(specs)] == [4000, 4001, 4002, 4003]


# -- generated files --------------------------------------------------------------------------------------------------
def test_workspace_yaml_is_current(mf):
    assert (DEPLOY / 'workspace.yaml').read_text() == mf.workspace_yaml(), \
        'run `python -m lake_dagster.manifest workspace --write`'


def test_compose_locations_yaml_is_current(mf):
    assert (DEPLOY / 'compose.locations.yaml').read_text() == mf.compose_yaml(), \
        'run `python -m lake_dagster.manifest compose --write`'


def test_compose_yaml_includes_locations_and_waits_on_every_code_server(mf):
    text = (DEPLOY / 'compose.yaml').read_text()
    assert re.search(r'^include:\n  - compose.locations.yaml$', text, re.M)
    block = re.search(r'^  depends_on:\n((?:    .*\n)+)', text, re.M).group(1)
    assert re.findall(r'^    (\S+):$', block, re.M) == [loc.service for loc in mf.locations()]
    # the code servers live only in the generated file
    for loc in mf.locations():
        assert not re.search(rf'^  {loc.service}:$', text, re.M)


def test_container_context_is_valid_json_after_folding(mf):
    import json
    for loc in mf.locations():
        folded = ' '.join(line.strip() for line in mf._container_context(loc).splitlines())
        ctx = json.loads(folded)['docker']['container_kwargs']
        assert ctx['volumes'][:2] == ['${LAKE_REPO}/data:/app/data', '${LAKE_REPO}/.env:/app/.env:ro']
        assert ctx['volumes'][2:] == list(loc.extra_mounts)
        assert ctx.get('group_add', []) == list(loc.group_add)
        assert ctx['mem_limit'] == f'${{{loc.mem_env}:-{loc.mem_default}}}'


# -- release.sh -------------------------------------------------------------------------------------------------------
def test_release_sh_parses():
    subprocess.run(['bash', '-n', str(RELEASE)], check=True)


def test_release_sh_images_match_manifest(mf):
    rows = bash_array('IMAGES')
    assert [r[:5] for r in rows] == [[i['repo'], i['dockerfile'], i['context'], i['env'], i['stack']]
                                    for i in mf.IMAGES]
    stacks = [r[0] for r in bash_array('STACKS')]
    assert {i['stack'] for i in mf.IMAGES} <= set(stacks)
    for i in mf.IMAGES:
        assert (ROOT / i['dockerfile']).exists()


def test_release_sh_stacks_point_at_compose_files():
    for stack, path, gate in bash_array('STACKS'):
        assert (ROOT / path).exists(), path


def test_release_sh_legacy_lists_match_today(mf):
    """The fallback for images older than the manifest = what those images served."""
    assert bash_scalar('LEGACY_SERVICES') == mf.services()
    assert bash_scalar('LEGACY_DOMAINS') == [f"{d['name']}:{d['env_prefix']}" for d in mf.domains()]


def test_pools_from_definitions(mf):
    pytest.importorskip('dagster')
    assert list(mf.pools().items()) == [('maintenance', 1), ('gold_writer', 1), ('web_gold', 1)]
    assert bash_scalar('LEGACY_POOLS') == [f'{k}={v}' for k, v in mf.pools().items()]


def test_cli_outputs(mf, capsys):
    mf.main(['services'])
    assert capsys.readouterr().out.split() == mf.services()
    mf.main(['images'])
    assert len(capsys.readouterr().out.splitlines()) == len(mf.IMAGES)
    mf.main(['workspace'])
    assert capsys.readouterr().out == mf.workspace_yaml()
