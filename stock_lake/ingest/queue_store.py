"""Durable SQLite work queue. All times are UTC.

claim() leases a job for LEASE_MINUTES under a fresh lease_token; an expired lease makes the job claimable again, so a
dead worker never strands it. complete/defer/fail/renew act only while the caller still holds that token: a worker
whose lease expired and was reclaimed can't overwrite the new owner's outcome."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .coverage import job_scopes, merge_intervals

LEASE_MINUTES = 30


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _later(minutes: float = 0, seconds: float = 0):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes, seconds=seconds)).isoformat(timespec='seconds')


class LeaseLost(RuntimeError):
    """The job is no longer this worker's: its lease expired and another worker reclaimed (or finished) it."""


class Queue:
    def __init__(self, path: str | Path):
        self.path = path  # the worker's heartbeat thread opens its own Queue on it (sqlite connections are per thread)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=30, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA busy_timeout=30000')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS jobs (
          id INTEGER PRIMARY KEY AUTOINCREMENT, stage TEXT NOT NULL,
          job_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
          max_attempts INTEGER NOT NULL DEFAULT 5, next_run TEXT NOT NULL,
          leased_until TEXT, last_error TEXT, updated_at TEXT NOT NULL,
          row_count INTEGER NOT NULL DEFAULT 0, lease_token TEXT
        );
        CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(status,next_run);
        CREATE TABLE IF NOT EXISTS coverage (
          scope TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
          completed_at TEXT NOT NULL, source_job_key TEXT NOT NULL,
          PRIMARY KEY(scope,start_date,end_date)
        );
        CREATE INDEX IF NOT EXISTS coverage_scope ON coverage(scope,start_date,end_date);
        ''')
        if 'lease_token' not in {r['name'] for r in self.db.execute('PRAGMA table_info(jobs)')}:
            try:  # a queue created before lease tokens
                self.db.execute('ALTER TABLE jobs ADD COLUMN lease_token TEXT')
            except sqlite3.OperationalError as exc:
                if 'duplicate column' not in str(exc):  # another process starting at the same time added it first
                    raise

    def coverage_summary(self, scope: str | None = None):
        if scope:
            rows=self.db.execute('SELECT scope,start_date,end_date FROM coverage WHERE scope=? ORDER BY start_date',(scope,)).fetchall()
        else:
            rows=self.db.execute('SELECT scope,start_date,end_date FROM coverage ORDER BY scope,start_date').fetchall()
        by_scope={}
        for r in rows:
            by_scope.setdefault(r['scope'],[]).append((r['start_date'],r['end_date']))
        return {key:[(a.isoformat(),b.isoformat()) for a,b in merge_intervals(value)] for key,value in by_scope.items()}

    def _mark_coverage(self, stage: str, payload: dict[str, Any], job_key: str):
        now=utcnow()
        for scope,start,end in job_scopes(stage,payload):
            self.db.execute('INSERT INTO coverage(scope,start_date,end_date,completed_at,source_job_key) VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING', (scope,start,end,now,job_key))

    def enqueue(self, stage: str, key: str, payload: dict[str, Any], next_run: str | None = None):
        now = utcnow()
        cursor=self.db.execute('''INSERT INTO jobs(stage,job_key,payload,next_run,updated_at)
            VALUES (?,?,?,?,?) ON CONFLICT(job_key) DO NOTHING''',
            (stage, key, json.dumps(payload, sort_keys=True), next_run or now, now))
        return int(cursor.rowcount)

    def claim(self, lease_minutes: float = LEASE_MINUTES, stages: Sequence[str] | None = None):
        """Next runnable job, optionally limited to the given stages: the pre-claim row (defer() restores its
        `attempts`) with this claim's new `lease_token`."""
        now, until, token = utcnow(), _later(lease_minutes), uuid.uuid4().hex
        self.db.execute('BEGIN IMMEDIATE')
        try:
            only = f" AND stage IN ({','.join('?' * len(stages))})" if stages else ''
            r = self.db.execute(f'''SELECT * FROM jobs WHERE
                ((status IN ('pending','retry') AND next_run <= ?)
                 OR (status='running' AND leased_until < ?)){only}
                ORDER BY next_run,id LIMIT 1''', (now, now, *(stages or []))).fetchone()
            if r:
                self.db.execute('''UPDATE jobs SET status='running', attempts=attempts+1,
                  leased_until=?,lease_token=?,updated_at=? WHERE id=?''', (until, token, now, r['id']))
            self.db.execute('COMMIT')
            return dict(dict(r), lease_token=token) if r else None
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def renew(self, job: dict[str, Any], lease_minutes: float = LEASE_MINUTES):
        """Extend this claim's lease (the worker's heartbeat). False once the job is no longer this claim's."""
        cur = self.db.execute("UPDATE jobs SET leased_until=? WHERE id=? AND status='running' AND lease_token=?",
                              (_later(lease_minutes), job['id'], job['lease_token']))
        return cur.rowcount == 1

    def complete(self, job: dict[str, Any], row_count: int = 0):
        # DuckLake must commit first; SQLite coverage and queue completion commit together.
        self.db.execute('BEGIN IMMEDIATE')
        try:
            updated = self.db.execute("""UPDATE jobs SET status='done',leased_until=NULL,lease_token=NULL,row_count=?,
                last_error=NULL,updated_at=? WHERE id=? AND status='running' AND lease_token=?""",
                                      (row_count, utcnow(), job['id'], job['lease_token']))
            if updated.rowcount != 1:
                raise LeaseLost('job lease was lost before completion')
            self._mark_coverage(job['stage'],json.loads(job['payload']),job['job_key'])
            self.db.execute('COMMIT')
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def defer(self, job: dict[str, Any], seconds: float, reason: Any):
        """Put a rate-limited job back without spending an attempt. False (nothing changed) if the lease was lost."""
        # claim() already counted an attempt; restore the pre-claim count (job is the pre-claim row).
        cur = self.db.execute("""UPDATE jobs SET status='pending',attempts=?,last_error=?,leased_until=NULL,
            lease_token=NULL,next_run=?,updated_at=? WHERE id=? AND status='running' AND lease_token=?""",
                              (job['attempts'], str(reason)[:1000], _later(seconds=seconds), utcnow(), job['id'],
                               job['lease_token']))
        return cur.rowcount == 1

    def fail(self, job: dict[str, Any], exc: Any):
        """'retry' or 'failed'; None (nothing changed) if the lease was lost: the job's new owner decides its outcome."""
        attempts = job['attempts'] + 1
        state = 'failed' if attempts >= job['max_attempts'] else 'retry'
        cur = self.db.execute("""UPDATE jobs SET status=?,last_error=?,leased_until=NULL,lease_token=NULL,
            next_run=?,updated_at=? WHERE id=? AND status='running' AND lease_token=?""",
                              (state, str(exc)[:1000], _later(min(2 ** min(attempts, 8), 240)), utcnow(), job['id'],
                               job['lease_token']))
        return state if cur.rowcount == 1 else None

    def status(self):
        return self.db.execute('SELECT stage,status,count(*) n,sum(row_count) records FROM jobs GROUP BY 1,2 ORDER BY 1,2').fetchall()

    def retry_failed(self):
        self.db.execute("UPDATE jobs SET status='pending',attempts=0,next_run=?,updated_at=? WHERE status='failed'",(utcnow(),utcnow()))
