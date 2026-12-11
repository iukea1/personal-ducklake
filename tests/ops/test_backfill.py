"""Maintenance scheduling in scripts/backfill.py (no processes are started)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('backfill', Path(__file__).resolve().parents[2] / 'scripts' / 'backfill.py')
backfill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backfill)


class FakeProc:
    def __init__(self, args, **_):
        self.args, self.returncode, self.done, self.pid = args, 0, False, 1
        FakeProc.started.append(args[1:])

    def poll(self):
        return 0 if self.done else None

    def wait(self):
        self.done = True


def test_schedule_small_between_full_passes(monkeypatch, tmp_path):
    clock = [1000.0]
    FakeProc.started = []
    monkeypatch.setattr(backfill.time, 'time', lambda: clock[0])
    monkeypatch.setattr(backfill.subprocess, 'Popen', FakeProc)
    monkeypatch.setattr(backfill, 'ROOT', tmp_path)
    (tmp_path / 'data' / 'logs').mkdir(parents=True)
    m = backfill.Maintenance(full_minutes=60, small_minutes=15, small_mb=8, memory_gb=4)

    def at(minutes):
        clock[0] = 1000 + minutes * 60
        m.tick()
        if m.proc:
            m.proc.done = True

    at(5)
    assert FakeProc.started == []  # workers just started
    at(15)
    m.proc.done = False
    at(30)  # previous pass still running: nothing new starts
    small, full, derive = ['scripts/maintain_lake.py', '--small-only', '8'], ['scripts/maintain_lake.py'], ['scripts/derive.py']
    assert FakeProc.started == [small]
    m.proc.done = True
    at(31)
    at(60)
    at(70)  # a full pass resets the small-pass clock; derive runs after it
    assert FakeProc.started == [small, small, full, derive]
    m.derive.done = False
    at(130)
    at(131)  # the next full pass ended while derive still runs: no second derive
    assert FakeProc.started == [small, small, full, derive, full]
    m.final()
    assert FakeProc.started[-1] == full
