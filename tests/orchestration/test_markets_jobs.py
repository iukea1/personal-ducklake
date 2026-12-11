"""markets jobs vs the cron scripts they replace.

Drift detector: each scripts/*.sh runs under bash (FORCE=1) in a temp copy of the repo whose .venv/bin/python is a
stub that records its argv, and the recorded command lines must equal the job's, in order (weekly's three parallel
drains as a set). Hard/soft: the stub fails one command at a time; the script must exit nonzero exactly for the
job's hard steps. Then the jobs run in process with run_step pointed at fake commands: hard stops the run, soft
goes on, the logs keep duckpond's markers.
Skipped where dagster isn't installed (the host venv)."""
import os
import shutil
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

dg = pytest.importorskip('dagster')

from stock_lake.orchestration import markets as m, run_step as rs  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = {'morning': 'morning.sh', 'option_snapshots': 'option_snapshots.sh',
           'nightly_minute_bars': 'nightly.sh', 'weekly': 'weekly.sh'}

STUB = '''#!{py}
import os, shlex, sys
argv = ['.venv/bin/python', *sys.argv[1:]]
if sys.argv[1:2] == ['-']:  # weekly.sh's unfinished() heredoc: nothing left
    sys.stdin.read()
    print(0)
    sys.exit(0)
cmd = shlex.join(argv)
with open(os.environ['REC'], 'a') as f:
    f.write(cmd + '\\n')
sys.exit(1 if cmd == os.environ.get('FAIL_CMD') else 0)
'''


@pytest.fixture(scope='module')
def fake_repo(tmp_path_factory):
    root = tmp_path_factory.mktemp('repo')
    (root / 'scripts').mkdir()
    for name in SCRIPTS.values():
        shutil.copy(REPO / 'scripts' / name, root / 'scripts' / name)
    stub = root / '.venv' / 'bin' / 'python'
    stub.parent.mkdir(parents=True)
    stub.write_text(STUB.format(py=sys.executable))
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    return root


def run_script(root, job, fail=None, syms=None):
    rec = root / f'rec-{os.getpid()}.txt'
    rec.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items() if k not in ('SYMS', 'CHAIN_SYMS', 'FAIL_CMD', 'WEEKLY_CAPPED')}
    env.update(FORCE='1', WEEKLY_CAPPED='1', REC=str(rec), **({'FAIL_CMD': fail} if fail else {}),
               **({'SYMS': syms} if syms else {}))
    p = subprocess.run(['bash', str(root / 'scripts' / SCRIPTS[job])], env=env, capture_output=True, text=True,
                       timeout=60)
    cmds = rec.read_text().splitlines() if rec.exists() else []
    return p.returncode, cmds


def flat(expected):
    return [c for x in expected for c in (x if isinstance(x, list) else [x])]


def align(expected, got):
    """Sort the recorded commands at each Parallel group's position (they ran concurrently)."""
    out, i = [], 0
    for x in expected:
        if isinstance(x, list):
            out.append(sorted(got[i:i + len(x)]))
            i += len(x)
        else:
            out.append(got[i] if i < len(got) else None)
            i += 1
    return out + got[i:]


@pytest.mark.parametrize('job', list(SCRIPTS))
def test_job_commands_match_script(fake_repo, job):
    code, got = run_script(fake_repo, job)
    assert code == 0
    expected = m.commands(m.PLANS[job], now=datetime.now(timezone.utc))
    assert align(expected, got) == expected


def test_option_snapshots_syms_override(fake_repo):
    _, got = run_script(fake_repo, 'option_snapshots', syms='AAPL,KO')
    assert got == m.commands(m.OPTION_SNAPSHOTS, syms='AAPL,KO')
    assert '--symbols AAPL,KO' in got[0]


def _soft_flags(plan):
    out = []
    for item in plan.items:
        items = item.items if isinstance(item, m.Parallel) else (item,)
        out += [getattr(i, 'soft', True) for i in items if not isinstance(i, m.Mark)]
    return out


@pytest.mark.parametrize('job', list(SCRIPTS))
def test_hard_soft_match_script(fake_repo, job):
    plan = m.PLANS[job]
    cmds = flat(m.commands(plan))
    for cmd, soft in zip(cmds, _soft_flags(plan), strict=True):
        code, got = run_script(fake_repo, job, fail=cmd)
        assert cmd in got
        assert (code == 0) == soft, f'{job}: {cmd} soft={soft} but script exit {code}'


def test_dates_fixed_now():
    # Saturday 2026-02-28 22:00 ET (03:00 UTC next day): ET date, not UTC
    d = m.dates(datetime(2026, 3, 1, 3, 0, tzinfo=timezone.utc), syms='X')
    assert d == {'today': '2026-02-28', 'd7': '2026-02-21', 'd10': '2026-02-18', 'd30': '2026-01-29',
                 'month1': '2026-01-01', 'last_jan1': '2025-01-01', 'exp': '2026-03-06', 'syms': 'X',
                 'chain_syms': m.CHAIN_SYMS_DEFAULT}
    fri = m.dates(datetime(2026, 12, 4, 15, 30, tzinfo=m.ET))
    assert fri['exp'] == '2026-12-11' and fri['syms'] == m.SYMS_DEFAULT  # a week out on a Friday
    assert m.dates(datetime(2026, 12, 3, 15, 30, tzinfo=m.ET))['exp'] == '2026-12-04'
    jan = m.dates(datetime(2026, 1, 15, 21, 5, tzinfo=m.ET))
    assert (jan['month1'], jan['d30'], jan['last_jan1']) == ('2025-12-01', '2025-12-16', '2025-01-01')


def test_dates_match_gnu_date():
    if not shutil.which('date'):
        pytest.skip('no date')
    now = datetime.now(m.ET)
    d = m.dates(now)

    def gnu(expr):
        return subprocess.run(['date', '-d', expr, '+%F'], env={'TZ': 'America/New_York'}, capture_output=True,
                              text=True).stdout.strip()

    first = now.strftime('%Y-%m-01')
    assert d['month1'] == gnu(f'{first} -1 month')
    assert d['d30'] == gnu('-30 days') and d['d10'] == gnu('-10 days') and d['d7'] == gnu('-7 days')


def test_definitions():
    defs = m.defs
    for name, plan in m.PLANS.items():
        job = defs.get_job_def(name)
        assert job.tags['lake/job'] == name
        [s] = [s for s in defs.schedules if s.job_name == name]
        assert s.cron_schedule == plan.cron
        assert s.execution_timezone == 'America/New_York'
        assert s.default_status == dg.DefaultScheduleStatus.STOPPED
    assert {n: m.PLANS[n].cron for n in m.PLANS} == {
        'morning': '5 9 * * 1-5', 'option_snapshots': '30 15 * * 1-5',
        'nightly_minute_bars': '5 21 * * 1-5', 'weekly': '5 6 * * 6'}
    assert defs.get_job_def('morning').tags['dagster/max_runtime'] == '5400'
    assert defs.get_job_def('weekly').tags['dagster/max_runtime'] == '172800'
    assert defs.get_job_def('backfill').tags['lake/job'] == 'backfill'
    gold = {n.name for n in defs.get_job_def('morning').graph.node_defs if n.pool == m.GOLD}
    assert gold == {'morning__derive', 'morning__build_iv_daily', 'morning__build_gold',
                    'morning__build_gold_option_greeks_daily', 'morning__build_gold_holdings_option_candidates'}
    assert {n.name for n in defs.get_job_def('weekly').graph.node_defs if n.pool == m.GOLD} == {'weekly__derive'}
    assert {n.name for n in defs.get_job_def('nightly_minute_bars').graph.node_defs
            if n.pool == m.GOLD} == {'nightly_minute_bars__minute_gold'}


# -- jobs in process --------------------------------------------------------------------------------------------------

@pytest.fixture
def fake_steps(tmp_path, monkeypatch):
    """run_step runs `python -c exit(N)` instead of each command; N from `fail` (step name -> exit code)."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.delenv('SYMS', raising=False)
    monkeypatch.delenv('CHAIN_SYMS', raising=False)
    calls, fail = [], {}
    real = rs.run_step

    def patched(context, name, cmd, **kw):
        calls.append((name, list(cmd), kw.get('env')))
        return real(context, name, [sys.executable, '-c', f'print({name!r}); raise SystemExit({fail.get(name, 0)})'],
                    **kw)

    monkeypatch.setattr(m, 'run_step', patched)
    monkeypatch.setattr(m, 'sleep', lambda s: None)
    return calls, fail, tmp_path


def test_morning_soft_failure_continues(fake_steps):
    calls, fail, data = fake_steps
    fail['derive'] = 2
    assert m.morning.execute_in_process().success
    assert [' '.join(c[1]) for c in calls] == flat(m.commands(m.MORNING))
    log = (data / 'logs' / 'morning.log').read_text()
    assert ' derive exit 2' in log

    from stock_lake.dashboard import duckpond_health as dh
    start, end_re = dh.CRON['morning'][:2]
    [run] = dh.parse_runs(log.splitlines(), start, end_re)
    assert run['end'] is not None  # `check_data --quick exit N` closed it
    assert [f for f in run['failing'] if 'exit' in f] == [next(l for l in log.splitlines() if l.endswith(' derive exit 2'))]


def test_morning_hard_failure_stops(fake_steps):
    calls, fail, data = fake_steps
    fail['seed calendar'] = 1
    r = m.morning.execute_in_process(raise_on_error=False)
    assert not r.success
    assert [c[0] for c in calls] == ['seed option_contracts', 'seed calendar']


def test_option_snapshots_hard_steps_and_syms_tag(fake_steps):
    calls, fail, data = fake_steps
    assert m.option_snapshots.execute_in_process(tags={'lake/syms': 'KO'}).success
    assert calls[0][1][-4:-2] == ['--symbols', 'KO']
    assert calls[2][1][-6:] == ['--symbols', m.CHAIN_SYMS_DEFAULT, '--dte', '0-60', '--strike-range', '0.75,1.05']
    fail['seed option_snapshots chains'] = 1  # soft: the stock snapshots still run
    calls.clear()
    assert m.option_snapshots.execute_in_process().success
    assert [c[0] for c in calls][-1] == 'snapshot worker'
    fail.clear()
    fail['seed prices'] = 1
    calls.clear()
    assert not m.option_snapshots.execute_in_process(raise_on_error=False).success
    assert len(calls) == 1
    lines = (data / 'logs' / 'option_snapshots.log').read_text().splitlines()
    from stock_lake.dashboard import duckpond_health as dh
    assert len(dh.parse_runs(lines, *dh.CRON['option_snapshots'][:2])) == 3


def test_nightly_end_marker(fake_steps):
    calls, fail, data = fake_steps
    fail['minute bars worker'] = 1
    assert m.nightly_minute_bars.execute_in_process().success
    from stock_lake.dashboard import duckpond_health as dh
    [run] = dh.parse_runs((data / 'logs' / 'nightly.log').read_text().splitlines(), *dh.CRON['nightly'][:2])
    assert run['end'] is not None and any('minute bars worker exit 1' in f for f in run['failing'])


def test_weekly_drains_rerun_while_unfinished(fake_steps, monkeypatch):
    calls, fail, data = fake_steps
    left = {'asset_lookup,news': [2, 0], 'sec,yfinance': [0], 'yfinance': [5, 1, 0]}
    monkeypatch.setattr(m, 'unfinished', lambda stages: left[stages].pop(0))
    assert m.weekly.execute_in_process().success
    workers = [c[0] for c in calls if c[0].startswith('worker ')]
    assert sorted(workers) == sorted(['worker asset_lookup,news'] * 2 + ['worker sec,yfinance']
                                     + ['worker yfinance'] * 3)
    names = [c[0] for c in calls]
    assert names[-3:] == ['prune SEC cache', 'derive', 'check_data --quick']
    log = (data / 'logs' / 'weekly.log').read_text()
    assert ' workers done' in log
    from stock_lake.dashboard import duckpond_health as dh
    [run] = dh.parse_runs(log.splitlines(), *dh.CRON['weekly'][:2])
    assert run['end'] is not None


def test_unfinished_reads_queue(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    db = sqlite3.connect(tmp_path / 'jobs.sqlite')
    db.execute('CREATE TABLE jobs (stage TEXT, status TEXT)')
    db.executemany('INSERT INTO jobs VALUES (?, ?)', [('news', 'pending'), ('news', 'done'), ('profiles', 'retry'),
                                                      ('profiles', 'running'), ('prices', 'failed')])
    db.commit()
    db.close()
    assert m.unfinished(['news']) == 1
    assert m.unfinished(['news', 'profiles', 'prices']) == 3
    assert m.unfinished('yfinance') == 2  # a source expands to its stages
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'missing'))
    assert m.unfinished(['news']) == 0  # unreadable queue: 0, as the script's `|| echo 0`


def test_backfill_workers_drain(fake_steps, monkeypatch):
    calls, fail, data = fake_steps
    monkeypatch.setattr(m, 'backfill_stages', lambda pool: [pool])
    left = {'alpaca': [1, 0], 'sec': [0]}
    monkeypatch.setattr(m, 'unfinished', lambda stages: left[stages[0]].pop(0))
    cfg = {'ops': {'backfill_plan': {'config': {'workers': 'alpaca=1,sec=1', 'seed': False,
                                                'duckdb_memory_gb': 16.0}}}}
    assert m.backfill.execute_in_process(run_config=cfg).success
    assert sorted(c[0] for c in calls) == ['worker alpaca', 'worker alpaca', 'worker sec,treasury,yfinance']
    assert all(c[2] == {'DUCKDB_MEMORY_LIMIT': '8192MB'} for c in calls)
    assert all('--loop' not in c[1] for c in calls)
    assert (data / 'logs' / 'worker-alpaca-1.log').exists()


def test_backfill_seeds_like_backfill_py(fake_steps, monkeypatch):
    from stock_lake.ops.backfill import SEEDS
    calls, fail, data = fake_steps
    monkeypatch.setattr(m, 'backfill_stages', lambda pool: [pool])
    monkeypatch.setattr(m, 'unfinished', lambda stages: 0)
    cfg = {'ops': {'backfill_plan': {'config': {'workers': 'yfinance=1'}}}}
    assert m.backfill.execute_in_process(run_config=cfg).success
    seeds = [c[1][3:] for c in calls if c[0].startswith('seed ')]
    assert seeds == [list(s) for s in SEEDS]
    assert [c[0] for c in calls].index('universe worker') == 2


def test_parse_workers():
    assert m.parse_workers('alpaca=2,sec=1') == [('alpaca_1', 'alpaca'), ('alpaca_2', 'alpaca'), ('sec_1', 'sec')]
    for bad in ('nope=1', 'alpaca', ''):
        with pytest.raises(dg.Failure):
            m.parse_workers(bad)


def test_run_step_signal_exit_status():
    assert rs.exit_status(-15) == 143 and rs.exit_status(-9) == 137 and rs.exit_status(3) == 3
