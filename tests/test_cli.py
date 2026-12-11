"""`lake worker|backfill|dashboard` must produce the exact command lines the process guards match: maintain_loop's
150 GB guard and ship.sh's restarts pkill/pgrep by anchored patterns, and a worker they can't see is one the disk
guard can't stop."""
import re
from pathlib import Path

from stock_lake import cli

REPO = Path(__file__).resolve().parents[1]


def guard_patterns():
    text = (REPO / 'scripts/maintain_loop.sh').read_text() + (REPO / '.claude/skills/ship-change/scripts/ship.sh').read_text()
    return set(re.findall(r"(?:pkill|pgrep) -[a-z]*f '(\^\\\.venv/bin/python [^']+)'", text))


def test_long_running_commands_exec_the_guarded_command_lines(tmp_path, monkeypatch):
    (tmp_path / '.venv/bin').mkdir(parents=True)
    (tmp_path / '.venv/bin/python').touch()
    monkeypatch.setattr(cli, 'ROOT', tmp_path)
    lines = {cmd: ' '.join(cli.classic_argv(cmd, args)[1]) for cmd, args in [
        ('worker', ['--stages', 'option_bars_1m,stock_bars_1m', '--threads', '10', '--loop', '--max-jobs', '0']),
        ('backfill', ['--no-seed']),
        ('dashboard', []),
    ]}
    patterns = guard_patterns()
    assert patterns, 'no guard patterns found: did maintain_loop.sh or ship.sh change?'
    for pat in patterns:
        assert any(re.search(pat, line) for line in lines.values()), f'no lake command matches guard {pat!r}'
    assert set(lines) == cli.LONG_RUNNING


def test_without_venv_long_running_commands_do_not_exec(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'ROOT', tmp_path)
    assert cli.classic_argv('worker', []) is None


def test_deploy_is_a_one_shot_command():
    assert 'deploy' in cli.COMMANDS and 'deploy' not in cli.LONG_RUNNING
