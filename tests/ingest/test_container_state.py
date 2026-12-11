"""Ingestion state shared by several containers over one bind-mounted data/ directory."""
import os
import sys
from pathlib import Path

import pytest

from stock_lake.ingest import apilog, collectors, heartbeat, pipeline


def test_stop_file_blocks_only_minute_stages(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(pipeline, '_stop_logged', False)
    assert not pipeline.minute_stopped('option_bars_1m')
    (tmp_path / 'stop_minute_bars').write_text('')
    assert pipeline.minute_stopped('option_bars_1m') and pipeline.minute_stopped('stock_bars_1m')
    assert not pipeline.minute_stopped('prices')
    pipeline.minute_stopped('stock_bars_1m')
    out = capsys.readouterr().out
    assert out.count('minute bars stopped by') == 1 and str(tmp_path / 'stop_minute_bars') in out
    (tmp_path / 'stop_minute_bars').unlink()
    assert not pipeline.minute_stopped('option_bars_1m')


def test_set_cooldown_unique_temp_names(tmp_path, monkeypatch):
    monkeypatch.setattr(collectors, 'COOLDOWN_DIR', tmp_path / 'ratelimit')
    monkeypatch.setattr(os, 'getpid', lambda: 1)  # every container is pid 1
    collectors.set_cooldown('alpaca', 30)
    collectors.set_cooldown('sec', 30)
    assert sorted(p.name for p in (tmp_path / 'ratelimit').iterdir()) == ['alpaca', 'sec']
    assert collectors.cooldown_until('alpaca') > 0


def test_apilog_name_parsing():
    assert apilog.parse_name('1234-2026120112.jsonl') == {'host': None, 'pid': 1234, 'hour': '2026120112', 'n': 0}
    assert apilog.parse_name('abc123-7-2026120112-2.jsonl') == {'host': 'abc123', 'pid': 7, 'hour': '2026120112', 'n': 2}
    assert apilog.parse_name('1234-2026120112-1.jsonl')['n'] == 1
    assert apilog.parse_name('notes.txt') is None


def test_apilog_writes_host_pid_name_and_prune_reads_both(tmp_path, monkeypatch):
    monkeypatch.setattr(apilog, 'DIR', str(tmp_path))
    monkeypatch.setattr(apilog, '_state', {'pid': None, 'fh': None, 'hour': None, 'size': 0})
    apilog.write({'source': 'x'})
    names = [p.name for p in tmp_path.glob('*.jsonl')]
    assert len(names) == 1 and names[0].startswith(f'{apilog.HOST}-{os.getpid()}-')
    assert apilog.parse_name(names[0])['pid'] == os.getpid()
    old = tmp_path / '99-2020010100.jsonl'
    old.write_text('{}\n')
    os.utime(old, (0, 0))
    apilog.prune(tmp_path)
    assert not old.exists() and (tmp_path / names[0]).exists()


def test_data_dir_honoured(tmp_path, monkeypatch):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(apilog, 'DIR', None)
    assert apilog.log_dir() == tmp_path.resolve() / 'apilog'
    assert heartbeat.path().parent == tmp_path.resolve()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('DATA_DIR', 'rel')
    assert apilog.log_dir() == (tmp_path / 'rel').resolve() / 'apilog'
