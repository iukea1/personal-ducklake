import sqlite3
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from queue_store import LeaseLost, Queue
from collectors import parse_occ
from pipeline import seed


def args(**kw):
    base = dict(ids='', from_lake=False, limit=100, contracts=None, start='1970-01-01', end='2026-11-07',
                days=0, adjustment='raw', feed='iex', option_feed='indicative', expiration=None)
    return SimpleNamespace(**{**base, **kw})


def test_occ():
    assert parse_occ('AAPL260116C00150000') == ('2026-01-16', 'C', 150.0)
    assert parse_occ('oops') is None


def test_queue_resume_and_deduplicate(tmp_path):
    q = Queue(tmp_path / 'q.sqlite')
    q.enqueue('profiles', 'profiles:AAPL', {'symbol': 'AAPL'})
    q.enqueue('profiles', 'profiles:AAPL', {'symbol': 'AAPL'})
    job = q.claim(); assert job['job_key'] == 'profiles:AAPL'
    assert q.claim() is None
    q.complete(job, 1)
    assert q.claim() is None
    assert q.status()[0]['n'] == 1
    q.db.close()


def test_price_seed_uses_coverage_planner(tmp_path):
    q = Queue(tmp_path / 'q.sqlite')
    a = args(stage='prices', ids='aapl', start='2024-01-01', end='2025-12-31')
    assert seed(q, a) == 3  # 731 days in 365-day windows
    assert seed(q, a) == 0  # already queued
    assert q.claim()['stage'] == 'prices'
    q.db.close()


def test_cik_ids_are_zero_padded(tmp_path):
    q = Queue(tmp_path / 'q.sqlite')
    assert seed(q, args(stage='insider_filings', ids='320193', start='2026-01-01', end='2026-01-31')) == 1
    assert seed(q, args(stage='insider_filings', ids='0000320193', start='2026-01-01', end='2026-01-31')) == 0
    assert seed(q, args(stage='sec_filings', ids='320193')) == 1
    job = q.claim()
    assert {'cik': '0000320193'}.items() <= __import__('json').loads(job['payload']).items()
    q.db.close()


def test_option_bars_floor_and_global_snapshots(tmp_path):
    q = Queue(tmp_path / 'q.sqlite')
    manifest = tmp_path / 'c.txt'
    manifest.write_text('contract\nAAPL261120C00150000\n')
    assert seed(q, args(stage='option_bars', contracts=str(manifest), start='2020-01-01', end='2024-02-10')) == 1
    assert seed(q, args(stage='identities')) == 1
    assert seed(q, args(stage='identities')) == 0
    q.db.close()


def test_claim_filters_by_stage_and_sources_cover_all_stages(tmp_path):
    from pipeline import SOURCES, STAGE_IDS, expand_stages
    assert sorted(sum(SOURCES.values(), [])) == sorted(STAGE_IDS)  # every stage has exactly one source
    assert expand_stages('treasury,earnings') == ['earnings', 'treasury']
    assert expand_stages('') is None
    q = Queue(tmp_path / 'q.sqlite')
    q.enqueue('prices', 'p', {})
    q.enqueue('sec_filings', 's', {})
    assert q.claim(stages=expand_stages('treasury')) is None
    assert q.claim(stages=expand_stages('sec'))['job_key'] == 's'
    assert q.claim()['job_key'] == 'p'
    q.db.close()


def expire(q):  # every running lease ran out (a worker outlived it)
    q.db.execute("UPDATE jobs SET leased_until='2000-01-01T00:00:00+00:00' WHERE status='running'")


def one_job(tmp_path):
    q = Queue(tmp_path / 'q.sqlite')
    q.enqueue('profiles', 'profiles:X', {'symbol': 'X'})
    return q


def test_wrong_lease_token_cannot_complete_defer_fail_or_renew(tmp_path):
    q = one_job(tmp_path)
    job = q.claim()
    stale = dict(job, lease_token='someone-else')
    with pytest.raises(LeaseLost):
        q.complete(stale, 1)
    assert q.defer(stale, 60, 'x') is False
    assert q.fail(stale, RuntimeError('x')) is None
    assert q.renew(stale) is False
    assert tuple(q.db.execute('SELECT status, attempts, lease_token, last_error FROM jobs').fetchone()) == (
        'running', 1, job['lease_token'], None)
    q.complete(job, 1)
    q.db.close()


def test_expired_lease_is_reclaimed_and_stale_worker_cannot_overwrite_done(tmp_path):
    q = one_job(tmp_path)
    a = q.claim()
    expire(q)
    b = q.claim()
    assert b['id'] == a['id'] and b['lease_token'] != a['lease_token'] and b['attempts'] == 1
    with pytest.raises(LeaseLost):
        q.complete(a, 5)
    q.complete(b, 7)
    assert q.fail(a, RuntimeError('late')) is None  # done stays done
    assert q.defer(a, 60, 'late') is False
    assert tuple(q.db.execute('SELECT status, row_count, attempts, last_error, lease_token FROM jobs').fetchone()) == (
        'done', 7, 2, None, None)
    q.db.close()


def test_renew_extends_the_lease(tmp_path):
    q = one_job(tmp_path)
    job = q.claim()
    expire(q)
    assert q.renew(job)
    until = datetime.fromisoformat(q.db.execute('SELECT leased_until FROM jobs').fetchone()[0])
    assert until > datetime.now(timezone.utc) + timedelta(minutes=29)
    assert q.claim() is None  # still ours
    q.db.close()


def test_heartbeat_renews_from_its_own_connection(tmp_path):
    from pipeline import heartbeat
    q = one_job(tmp_path)
    job = q.claim()
    expire(q)
    with heartbeat(q.path, job, every=0.05):
        time.sleep(0.3)
    assert q.claim() is None
    q.db.close()


def test_lease_lost_at_completion_does_not_fail_the_job(tmp_path, monkeypatch, capsys):
    import pipeline
    q = one_job(tmp_path)

    def handle(stage, payload, key, lake, now):  # outlives its lease: another worker reclaims and finishes the job
        other = Queue(tmp_path / 'q.sqlite')
        expire(other)
        other.complete(other.claim(), 9)
        other.db.close()
        return 3
    monkeypatch.setattr(pipeline, 'handle', handle)
    slots = iter([True, False])
    pipeline._work(q, None, None, SimpleNamespace(loop=False, poll_seconds=0), lambda refund=False: next(slots))
    assert 'LEASE LOST profiles:X' in capsys.readouterr().out
    assert tuple(q.db.execute('SELECT status, row_count, attempts, last_error FROM jobs').fetchone()) == (
        'done', 9, 2, None)
    q.db.close()


def test_old_queue_gets_the_lease_token_column(tmp_path):
    path = tmp_path / 'old.sqlite'
    db = sqlite3.connect(path)
    db.executescript('''CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, stage TEXT NOT NULL,
        job_key TEXT NOT NULL UNIQUE, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 5, next_run TEXT NOT NULL,
        leased_until TEXT, last_error TEXT, updated_at TEXT NOT NULL, row_count INTEGER NOT NULL DEFAULT 0);
        INSERT INTO jobs(stage, job_key, payload, next_run, updated_at)
        VALUES ('profiles', 'profiles:X', '{}', '2000-01-01', '2000-01-01');''')
    db.commit()
    db.close()
    q = Queue(path)
    Queue(path).db.close()  # reopening a migrated queue is a no-op
    assert 'lease_token' in {r['name'] for r in q.db.execute('PRAGMA table_info(jobs)')}
    job = q.claim()
    q.complete(job, 1)
    assert q.db.execute('SELECT status FROM jobs').fetchone()[0] == 'done'
    q.db.close()
