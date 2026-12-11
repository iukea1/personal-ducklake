"""run_step: run one classic command line (`.venv/bin/python pipeline.py ...`) as a Dagster op step.

The command runs from the repo root (/app in the image), like the cron scripts. Output lines go to the step's
stdout, which Dagster's compute log manager keeps (the run's stdout/stderr tab), and, with log_job, to
data/logs/<log_job>.log with the cron scripts' `== <ts> <name> exit N` markers, so a log keeps one format across the
cron-to-Dagster move. Only the start, the exit and the last lines of a failure go to the event log (context.log):
a worker prints thousands of lines and each event-log line is a Postgres row.

DuckDB spills to data/scratch/<run_id>/<name> (DUCKDB_TEMP_DIR), removed when the step ends, so a killed run
leaves at most one stale folder per step.
"""
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import dagster as dg

ROOT = Path(__file__).resolve().parents[1]  # repo root (/app in the image)
ET = ZoneInfo('America/New_York')
TAIL_LINES = 40
STOP_GRACE_SECONDS = 30


def data_dir():
    """DATA_DIR (absolute, or relative to the repo root), else ROOT/data."""
    d = Path(os.getenv('DATA_DIR') or 'data')
    return d if d.is_absolute() else ROOT / d


def stamp():
    """ISO time in ET to the second, like `TZ=America/New_York date -Is` in the cron scripts."""
    return datetime.now(ET).isoformat(timespec='seconds')


def _slug(name):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', name).strip('_') or 'step'


def _stop(proc):
    """SIGTERM the step's process group (workers finish their job and exit), then SIGKILL after the grace period."""
    if proc.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, STOP_GRACE_SECONDS), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


def log_path(log_job):
    d = data_dir() / 'logs'
    d.mkdir(parents=True, exist_ok=True)
    return d / f'{log_job}.log'


def mark(context, text, log_job=None):
    """Write a `== <ts> <text>` marker line (a run header like `morning refresh`, or an end marker like `nightly
    done`) to stdout and, with log_job, to data/logs/<log_job>.log, like the cron scripts' `echo "== $(date -Is) ..."`."""
    line = f'== {stamp()} {text}'
    sys.stdout.write(line + '\n')
    sys.stdout.flush()
    if log_job:
        with open(log_path(log_job), 'a') as f:
            f.write(line + '\n')
    context.log.info(text)


def exit_status(code):
    """A shell-style exit status: a process killed by signal N (Popen's -N) is 128+N, as `$?` would show it, so the
    `== ... exit N` marker always matches duckpond's `exit (\\d+)`."""
    return 128 - code if code is not None and code < 0 else code


def run_step(context, name, cmd, soft=False, env=None, log_job=None):
    """Run cmd (a list, or a string split like a shell would) from the repo root and return its exit code.

    soft=False: a nonzero exit raises dagster.Failure (the step fails, later steps don't run).
    soft=True: a nonzero exit logs a warning and returns the code, like the cron scripts' `|| echo "== ... exit $?"`.
    env: extra variables over the run's environment (e.g. DUCKDB_MEMORY_LIMIT for this step).
    log_job: also append the output and the `==` markers to data/logs/<log_job>.log.
    """
    argv = shlex.split(cmd) if isinstance(cmd, str) else [str(a) for a in cmd]
    scratch = data_dir() / 'scratch' / _slug(context.run_id) / _slug(name)
    scratch.mkdir(parents=True, exist_ok=True)
    full_env = {**os.environ, **(env or {}), 'DUCKDB_TEMP_DIR': str(scratch)}
    log = open(log_path(log_job), 'a', buffering=1) if log_job else None
    tail = deque(maxlen=TAIL_LINES)

    def emit(line):
        sys.stdout.write(line + '\n')
        if log:
            log.write(line + '\n')

    code = None
    try:
        emit(f'== {stamp()} {name}')
        context.log.info(f'{name}: {shlex.join(argv)}')
        proc = subprocess.Popen(argv, cwd=ROOT, env=full_env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors='replace', bufsize=1,
                                start_new_session=True)
        try:
            for line in proc.stdout:
                line = line.rstrip('\n')
                tail.append(line)
                emit(line)
            code = exit_status(proc.wait())
        except BaseException:  # run terminated (max_runtime, UI) or op interrupted: stop the command, log its exit
            _stop(proc)
            emit(f'== {stamp()} {name} exit {exit_status(proc.returncode) if proc.returncode is not None else 143}')
            raise
        finally:
            _stop(proc)  # don't leave the command running in the container
        emit(f'== {stamp()} {name} exit {code}')
    finally:
        if log:
            log.close()
        shutil.rmtree(scratch, ignore_errors=True)
        try:
            scratch.parent.rmdir()  # the run folder, once its last step is done
        except OSError:
            pass
        sys.stdout.flush()

    if code == 0:
        context.log.info(f'{name}: exit 0')
        return code
    text = '\n'.join(tail)
    if soft:
        context.log.warning(f'{name}: exit {code} (soft step, run continues)\n{text}')
        return code
    raise dg.Failure(description=f'{name} exited {code}',
                     metadata={'exit_code': code, 'command': shlex.join(argv), 'tail': dg.MetadataValue.text(text)})
