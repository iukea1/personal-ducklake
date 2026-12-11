"""gold_build.stale_asof_keys (late-input refresh), add_missing_columns and run_chunks on plain DuckDB tables."""
import threading
import time
from datetime import date

import duckdb
import pytest

import gold_build


def _db():
    db = duckdb.connect()
    db.execute('CREATE TABLE g (k DATE, d_used DATE, x INTEGER)')
    db.execute("""INSERT INTO g VALUES
        ('2026-11-02', '2026-11-02', 1), ('2026-11-02', '2026-11-02', 2),  -- own curve: fresh
        ('2026-11-03', '2026-11-02', 1),                                    -- carried forward
        ('2026-11-04', '2026-11-02', 1), ('2026-11-04', '2026-11-04', 2),  -- mixed: the oldest counts
        ('2026-11-05', NULL, 1),                                            -- had no input at all
        ('2026-11-06', '2026-11-02', 1)""")
    db.execute("CREATE TABLE i (d DATE)")
    db.execute("INSERT INTO i VALUES ('2026-11-02')")
    return db


def keys(db, since=None):
    return [str(k) for k in gold_build.stale_asof_keys(db, 'g', 'k', 'd_used', 'SELECT d FROM i', since=since)]


def test_stale_asof_keys():
    db = _db()
    # Only the 11-02 input exists: every key's oldest as-of (11-02) is the newest input <= it; 11-05 used none: stale.
    assert keys(db) == ['2026-11-05']
    db.execute("INSERT INTO i VALUES ('2026-11-04'), (NULL)")   # a late curve for 11-04
    assert keys(db) == ['2026-11-04', '2026-11-05', '2026-11-06']
    assert keys(db, since=date(2026, 11, 5)) == ['2026-11-05', '2026-11-06']
    db.execute("INSERT INTO i VALUES ('2026-11-03')")
    assert keys(db) == ['2026-11-03', '2026-11-04', '2026-11-05', '2026-11-06']
    db.execute("UPDATE g SET d_used = k")                        # every key rebuilt on its own date
    assert keys(db) == []


def test_stale_asof_keys_no_input_before_key():
    db = _db()
    db.execute('DELETE FROM i')
    db.execute("INSERT INTO i VALUES ('2026-11-10')")           # only a date after every key: nothing to use
    assert keys(db) == []


def test_add_missing_columns(monkeypatch):
    db = duckdb.connect()
    db.execute('CREATE TABLE t (a INTEGER)')
    monkeypatch.setattr(gold_build, 'column_types', lambda table: [('a', 'INTEGER'), ('b', 'DATE')])
    assert gold_build.add_missing_columns(db, 't', 'x', log=lambda _m: None) == ['b']
    assert [r[0] for r in db.execute('DESCRIBE t').fetchall()] == ['a', 'b']
    assert gold_build.add_missing_columns(db, 't', 'x', log=lambda _m: None) == []


# ------------------------------------------------------------------------------------------------- run_chunks
def test_run_chunks_order_and_cursors():
    db = duckdb.connect()
    db.execute('CREATE TABLE memory.main.src AS SELECT range AS x FROM range(100)')
    db.execute('CREATE TEMP TABLE only_caller (x INTEGER)')

    def work(cur, k):
        time.sleep(0.05 * (5 - k))  # later chunks finish first
        cur.execute(f'CREATE OR REPLACE TEMP TABLE mine AS SELECT x FROM memory.main.src WHERE x % 5 = {k}')
        return k, cur.execute('SELECT sum(x) FROM temp.mine').fetchone()[0]

    want = [work(db, k) for k in range(5)]
    assert gold_build.run_chunks(work, range(5), db=db, workers=1) == want
    assert gold_build.run_chunks(work, range(5), db=db, workers=3) == want
    with pytest.raises(duckdb.CatalogException):  # a chunk's cursor does not see the caller's temp tables
        gold_build.run_chunks(lambda cur, _k: cur.execute('SELECT * FROM temp.only_caller'), [1, 2], db=db, workers=2,
                              log=lambda _m: None)


def test_run_chunks_workers_1_runs_in_caller_on_db():
    db = duckdb.connect()
    seen = []
    gold_build.run_chunks(lambda cur, k: seen.append((cur is db, threading.current_thread().name, k)), [0, 1],
                          db=db, workers=1)
    assert seen == [(True, threading.current_thread().name, 0), (True, threading.current_thread().name, 1)]


def test_run_chunks_failure_stops_the_rest():
    db = duckdb.connect()
    started = []

    def work(cur, k):
        started.append(k)
        if k == 1:
            raise ValueError('chunk 1 broke')
        if k == 0:  # long-running: interrupted when chunk 1 fails
            cur.execute('SELECT sum(hash(range)) FROM range(100000000000)').fetchall()
        time.sleep(0.2)
        return k

    t = time.time()
    logs = []
    with pytest.raises(ValueError, match='chunk 1 broke'):
        gold_build.run_chunks(work, range(20), db=db, workers=2, log=logs.append)
    assert time.time() - t < 30 and len(started) < 20  # chunk 0 interrupted, queued chunks never started
    assert any('chunk 2/20 failed' in m for m in logs)


def test_gold_workers(monkeypatch):
    monkeypatch.setenv('GOLD_WORKERS', '5')
    assert gold_build.gold_workers() == 5
    monkeypatch.setenv('GOLD_WORKERS', '0')
    assert gold_build.gold_workers() == 1
    monkeypatch.delenv('GOLD_WORKERS')
    assert 1 <= gold_build.gold_workers() <= 3
