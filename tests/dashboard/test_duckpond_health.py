"""The cron card: a run is running while its .sh runs or its Dagster job has a started run; end markers close runs."""
from datetime import datetime

from stock_lake.dashboard import duckpond_health as h
from stock_lake.dashboard.duckpond_health import ET


def ts(hh, mm=0, day=5):
    return datetime(2026, 12, day, hh, mm, tzinfo=ET)


def write_log(tmp_path, name, lines):
    (tmp_path / 'logs').mkdir(exist_ok=True)
    (tmp_path / 'logs' / f'{name}.log').write_text('\n'.join(lines) + '\n')


def card(tmp_path, name, runs=(), pid=None, monkeypatch=None, now=None):
    monkeypatch.setattr(h, '_script_pid', lambda script: pid if script == name else None)
    return next(c for c in h.cron_runs(tmp_path, now=now or ts(12, day=7).timestamp(), dagster_runs=list(runs))
                if c['name'] == name)


WEEKLY = [f'== {ts(6, 5).isoformat()} weekly refresh', 'DONE sp500 1 rows',
          f'== {ts(6, 5, day=7).isoformat()} weekly run stopped by its 48 h cap']


def test_weekly_48h_cap_closes_the_run(tmp_path, monkeypatch):
    write_log(tmp_path, 'weekly', WEEKLY)
    c = card(tmp_path, 'weekly', monkeypatch=monkeypatch)
    assert c['status'] == 'ok' and c['end'] == ts(6, 5, day=7).timestamp()


def test_weekly_dagster_stop_marker_closes_the_run(tmp_path, monkeypatch):
    write_log(tmp_path, 'weekly', WEEKLY[:2] + [f'== {ts(9).isoformat()} weekly run stopped'])
    assert card(tmp_path, 'weekly', monkeypatch=monkeypatch)['status'] == 'ok'


def test_no_end_marker_and_nothing_running_is_failed(tmp_path, monkeypatch):
    write_log(tmp_path, 'morning', [f'== {ts(9, 5).isoformat()} morning refresh', '== seed prices exit 0'])
    c = card(tmp_path, 'morning', monkeypatch=monkeypatch, now=ts(11).timestamp())
    assert c['status'] == 'failed' and 'no end marker' in c['failing'][-1]


def test_running_cron_script(tmp_path, monkeypatch):
    write_log(tmp_path, 'morning', [f'== {ts(9, 5).isoformat()} morning refresh'])
    c = card(tmp_path, 'morning', pid=4242, monkeypatch=monkeypatch, now=ts(9, 30).timestamp())
    assert c['status'] == 'running' and c['pid'] == 4242 and c['dagster_run'] is None


def test_running_dagster_run(tmp_path, monkeypatch):
    write_log(tmp_path, 'nightly', [f'== {ts(20, 5, day=4).isoformat()} nightly minute bars',
                                    f'== {ts(23, day=4).isoformat()} nightly done',
                                    f'== {ts(21, 5).isoformat()} nightly minute bars'])
    run = {'run_id': 'abcdef12-3456', 'job': 'nightly_minute_bars', 'status': 'STARTED', 'start': ts(21, 4).timestamp()}
    other = {'run_id': 'zz', 'job': 'maintain_full', 'status': 'STARTED', 'start': ts(21).timestamp()}
    c = card(tmp_path, 'nightly', runs=[other, run], monkeypatch=monkeypatch, now=ts(22).timestamp())
    assert c['status'] == 'running' and c['pid'] is None and c['dagster_run'] == 'abcdef12-3456'
    assert c['history'] == ['ok', 'running']


def test_queued_dagster_run_does_not_claim_the_previous_log_run(tmp_path, monkeypatch):
    write_log(tmp_path, 'morning', [f'== {ts(9, 5, day=4).isoformat()} morning refresh'])
    queued = {'run_id': 'q1', 'job': 'morning', 'status': 'QUEUED', 'start': None}
    c = card(tmp_path, 'morning', runs=[queued], monkeypatch=monkeypatch, now=ts(9, 6).timestamp())
    assert c['status'] == 'failed' and c['dagster_run'] == 'q1' and c['dagster_status'] == 'QUEUED'
    started_today = {'run_id': 's1', 'job': 'morning', 'status': 'STARTED', 'start': ts(9, 5).timestamp()}
    assert card(tmp_path, 'morning', runs=[started_today], monkeypatch=monkeypatch,
                now=ts(9, 6).timestamp())['status'] == 'failed'  # yesterday's run is not today's Dagster run
