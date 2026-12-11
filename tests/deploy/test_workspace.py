"""Workspace stack (deploy/compose.workspace.yaml): the portal page, the notebook launcher, the starter notebook, the
read-only env writer and the provision script. Offline: no Docker, no Dagster, no lake."""
import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from stock_lake import notebooks, portal

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / 'deploy'


def fake_status(**services):
    up = {'up': True, 'detail': 'HTTP 200', 'ms': 3}
    down = {'up': False, 'detail': 'ConnectionRefusedError', 'ms': 1}
    return {
        'at': '2026-12-03T02:00:00+00:00',
        'services': {k: (up if services.get(k, True) else down)
                     for k in ('DAGSTER', 'SQL', 'NOTEBOOKS', 'DUCKPOND', 'OPTLAB', 'COLLECTOR')},
        'facts': {
            'lake_size': {'bytes': 82_700_000_000, 'at': '2026-12-02T21:40:09-05:00'},
            'schedules': {'running': 12, 'stopped': 2, 'reachable': True},
            'last_runs': {'morning': {'status': 'SUCCESS', 'start': 1796220301.0, 'source': 'cron', 'failed_steps': 0},
                          'nightly': {'status': 'FAILURE', 'start': 1796263503.0, 'source': 'dagster'}},
            'check_data': {'errors': 3, 'warnings': 30, 'finished_at': '2026-12-02T14:24:34+00:00', 'mode': 'quick'},
        },
    }


@pytest.fixture
def cfg(tmp_path):
    return portal.settings({'PORTAL_BASE': 'https://box.example.ts.net/', 'PORTAL_DATA_DIR': str(tmp_path),
                            'PORTAL_OPTLAB_URL': 'https://elsewhere:1', 'PORTAL_COLLECTOR_CHECK': '-'})


# -- portal -----------------------------------------------------------------------------------------------------------
def test_portal_links_follow_base_and_overrides(cfg):
    urls = {s['key']: s['url'] for s in cfg['services']}
    assert urls['DAGSTER'] == 'https://box.example.ts.net:13070'
    assert urls['SQL'] == 'https://box.example.ts.net:14213'
    assert urls['NOTEBOOKS'] == 'https://box.example.ts.net:12718'
    assert urls['DUCKPOND'] == 'https://box.example.ts.net:18765'
    assert urls['OPTLAB'] == 'https://elsewhere:1'
    assert {s['key']: s['check'] for s in cfg['services']}['COLLECTOR'] == ''


def test_portal_page_renders_badges_and_facts(cfg):
    page = portal.render(cfg, fake_status(NOTEBOOKS=False))
    assert page.startswith('<!DOCTYPE html>') and 'width=device-width' in page
    nb = re.search(r'id="svc-notebooks">(.*?)</div></div>|id="svc-notebooks">(.*?)open', page, re.S)
    assert nb and 'badge down' in page[nb.start():nb.start() + 400]
    assert page.count('badge up') == 5
    for text in ('lake 82.7 GB', 'schedules 12 running / 2 stopped', 'morning success', 'nightly failure',
                 'check_data 3 errors, 30 warnings'):
        assert text in page, text
    assert 'https://box.example.ts.net:18765/catalog' in page and 'https://box.example.ts.net:18765/lake' in page
    assert 'docs/ARCHITECTURE.md' in page and 'docs/OPERATIONS.md' in page


def test_portal_page_escapes_service_text(cfg):
    st = fake_status()
    st['services']['SQL'] = {'up': False, 'detail': '"><script>x</script>', 'ms': 0}
    st['facts']['last_runs']['morning']['status'] = '<b>'
    page = portal.render(cfg, st)
    assert '<script>x' not in page and '<b> ' not in page


def test_portal_page_when_everything_is_missing(cfg):
    st = fake_status()
    st['facts'] = {'lake_size': None, 'schedules': {'running': 0, 'stopped': 0, 'reachable': False},
                   'last_runs': {'morning': None, 'nightly': None}, 'check_data': None}
    page = portal.render(cfg, st)
    assert 'lake size n/a' in page and 'Dagster unreachable' in page and 'morning: no run' in page


def test_portal_http_routes_and_cache(cfg):
    calls = []

    def collector(c):
        calls.append(1)
        return fake_status()
    cfg['ttl'] = 60
    srv = ThreadingHTTPServer(('127.0.0.1', 0), portal.handler(cfg, portal.Status(cfg, collector)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_address[1]}'
    try:
        with urllib.request.urlopen(base + '/') as r:
            assert r.status == 200 and 'badge up' in r.read().decode()
            assert "default-src 'none'" in r.headers['Content-Security-Policy']
        with urllib.request.urlopen(base + '/api/status') as r:
            assert json.load(r)['services']['DAGSTER']['up'] is True
        with urllib.request.urlopen(base + '/healthz') as r:
            assert r.status == 200
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(base + '/nope')
        assert e.value.code == 404
    finally:
        srv.shutdown()
        srv.server_close()
    assert len(calls) == 1  # cached for ttl


def test_portal_probe_down_and_disabled():
    assert portal.probe('')['up'] is None
    assert portal.probe('http://127.0.0.1:9/', timeout=1)['up'] is False


def test_portal_facts_from_files(tmp_path):
    logs = tmp_path / 'logs'
    logs.mkdir()
    (logs / 'maintain_loop.log').write_text('== 2026-12-01T10:00:00-05:00 lake host: 100 bytes\nnoise\n'
                                            '== 2026-12-02T21:40:09-05:00 lake host: 82713451728 bytes\n')
    assert portal.lake_size(tmp_path) == {'bytes': 82713451728, 'at': '2026-12-02T21:40:09-05:00'}
    (logs / 'morning.log').write_text('== 2026-12-01T09:05:01-05:00 morning refresh\n== step exit 2\n'
                                      '== 2026-12-02T09:05:01-05:00 morning refresh\nline exit 1 inside text\n'
                                      '== 2026-12-02T09:10:00-05:00 build_gold x exit 2\n'
                                      '== 2026-12-02T09:24:34-05:00 check_data --quick exit 0\n')
    r = portal.cron_run(tmp_path, 'morning.log', 'morning refresh')
    assert r['status'] == 'FAILURE' and r['failed_steps'] == 1 and r['source'] == 'cron'
    assert portal.cron_run(tmp_path, 'nightly.log', 'nightly minute bars') is None
    (tmp_path / 'check_data_last.json').write_text(json.dumps({'errors': 0, 'warnings': 4, 'finished_at': 'x'}))
    assert portal.check_data(tmp_path)['warnings'] == 4
    assert portal.lake_size(tmp_path / 'missing') is None


# -- notebooks launcher + starter ----------------------------------------------------------------------------------------
def test_notebooks_command_keeps_the_token_out_of_argv(monkeypatch, capsys):
    cfg = notebooks.settings({'NOTEBOOKS_DIR': '/nb', 'NOTEBOOKS_HOST': '0.0.0.0',
                              'NOTEBOOKS_ORIGINS': 'https://a.ts.net:12718/, https://b'})
    argv = notebooks.command(cfg)
    assert argv[:3] == ['marimo', '-q', 'edit'] and '/nb' in argv and '--headless' in argv
    assert argv[argv.index('--token-password-file') + 1] == '-' and '--token-password' not in argv
    assert [argv[i + 1] for i, a in enumerate(argv) if a == '--allow-origins'] == ['https://a.ts.net:12718', 'https://b']
    monkeypatch.setenv('NOTEBOOKS_TOKEN', 'x' * 32)
    assert notebooks.main(['--dry-run']) == 0
    assert 'x' * 32 not in capsys.readouterr().out
    assert 'NOTEBOOKS_TOKEN' not in os.environ  # popped before marimo (and its kernels) start
    monkeypatch.setenv('NOTEBOOKS_TOKEN', 'short')
    assert notebooks.main(['--dry-run']) == 2


def test_notebooks_seed_never_overwrites(tmp_path):
    src = tmp_path / 'src'
    src.mkdir()
    (src / 'a.py').write_text('new')
    (src / 'b.py').write_text('new')
    dst = tmp_path / 'dst'
    dst.mkdir()
    (dst / 'a.py').write_text('edited')
    assert notebooks.seed(dst, src) == ['b.py']
    assert (dst / 'a.py').read_text() == 'edited'


def test_starter_notebook_parses_and_reads_read_only():
    path = ROOT / 'notebooks' / 'lake_starter.py'
    text = path.read_text()
    ast.parse(text)
    assert 'reader.open(' in text and 'from stock_lake.domain import DOMAINS' in text
    for needle in ('FROM lake.', 'FROM web.', 'AT (VERSION =>', 'engine=db'):
        assert needle in text, needle
    if importlib.util.find_spec('marimo') and shutil.which('marimo'):
        subprocess.run(['marimo', 'check', str(path)], check=True)


# -- read-only env + provisioning ---------------------------------------------------------------------------------------
def load_notebooks_env():
    spec = importlib.util.spec_from_file_location('notebooks_env', DEPLOY / 'notebooks_env.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_notebooks_env_has_only_read_only_credentials(tmp_path):
    ne = load_notebooks_env()
    (tmp_path / '.env').write_text(
        'DUCKLAKE_PG=host=db.example port=5432 dbname=ducklake user=ducklake password=RWPASS\n'
        'PGPASSWORD=RWPASS\nDUCKLAKE_DATA_PATH=s3://lake/\nS3_ENDPOINT=db.example:8333\n'
        'S3_ACCESS_KEY_ID=RWKEY\nS3_SECRET_ACCESS_KEY=RWSECRET\nALPACA_API_KEY=APIKEY\n'
        "WEB_DUCKLAKE_PG='host=db.example port=5432 dbname=web_lake user=web'\nWEB_PGPASSWORD=WEBRW\n"
        'WEB_DUCKLAKE_DATA_PATH=s3://web-lake/\n')
    (tmp_path / 'ro.env').write_text('LAKE_RO_PGUSER=lake_ro\nLAKE_RO_PGPASSWORD=ROPW\n'
                                     'LAKE_RO_S3_ACCESS_KEY_ID=ROKEY\nLAKE_RO_S3_SECRET_ACCESS_KEY=ROSECRET\n')
    (tmp_path / 'deploy.env').write_text('LAKE_REPO=/x\n')
    out = tmp_path / 'notebooks.env'
    assert ne.main(['--env', str(tmp_path / '.env'), '--ro', str(tmp_path / 'ro.env'), '--out', str(out),
                    '--deploy-env', str(tmp_path / 'deploy.env'), '--token']) == 0
    text = out.read_text()
    assert oct(out.stat().st_mode & 0o777) == '0o600'
    for bad in ('RWPASS', 'RWKEY', 'RWSECRET', 'APIKEY', 'WEBRW', 'user=ducklake', 'user=web\n'):
        assert bad not in text, bad
    env = ne.read_env(out)
    assert env['DUCKLAKE_PG'] == 'host=db.example port=5432 dbname=ducklake user=lake_ro'
    assert env['WEB_DUCKLAKE_PG'] == 'host=db.example port=5432 dbname=web_lake user=lake_ro'
    assert env['PGPASSWORD'] == env['WEB_PGPASSWORD'] == 'ROPW'
    assert env['S3_ACCESS_KEY_ID'] == env['WEB_S3_ACCESS_KEY_ID'] == 'ROKEY'
    assert env['DUCKLAKE_DATA_PATH'] == 's3://lake/' and env['S3_ENDPOINT'] == 'db.example:8333'
    tok = ne.read_env(tmp_path / 'deploy.env')['NOTEBOOKS_TOKEN']
    assert len(tok) == 40
    ne.ensure_token(str(tmp_path / 'deploy.env'), False)  # idempotent
    assert ne.read_env(tmp_path / 'deploy.env')['NOTEBOOKS_TOKEN'] == tok


def test_notebooks_env_refuses_without_ro_creds(tmp_path):
    ne = load_notebooks_env()
    with pytest.raises(SystemExit, match='read-only credentials missing'):
        ne.build({'DUCKLAKE_PG': 'host=h dbname=d'}, {})


def test_provision_readonly_parses_and_rejects_bad_names():
    script = DEPLOY / 'provision_readonly.sh'
    subprocess.run(['bash', '-n', str(script)], check=True)
    r = subprocess.run(['bash', str(script), 'Bad-Name', '--dry-run'], capture_output=True, text=True)
    assert r.returncode == 2
    text = script.read_text()
    assert 'Read:$b List:$b' in text and 'Write' not in re.findall(r'ACTIONS\+="([^"]*)"', text)[0]


def test_workspace_compose_never_mounts_the_rw_env():
    text = (DEPLOY / 'compose.workspace.yaml').read_text()
    body = '\n'.join(line.split('#', 1)[0] for line in text.splitlines())
    mounts = re.findall(r'^\s*- (\S+:/\S+)', body, re.M)
    assert mounts and not [m for m in mounts if '.env' in m], mounts  # no .env bind mount of any kind
    assert 'notebooks.env' in body and 'NOTEBOOKS_TOKEN' in body
    # every service stays on the project's own network (no host network), published on 127.0.0.1 only
    assert 'network_mode' not in body and body.count('networks: [lake-orch]') == 2
    published = re.findall(r'^\s*- "([^"]+:\d+)"', body, re.M)
    assert published and all(p.startswith(('127.0.0.1:', '${NOTEBOOKS_BIND:-127.0.0.1}:')) for p in published), published
