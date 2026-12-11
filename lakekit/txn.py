"""Commit conflicts: every DuckLake commit takes the next catalog snapshot, so concurrent writers (workers, derive,
maintenance) conflict even on different tables. Only duckdb.TransactionException is retried; any other error raises."""
import random
import time

import duckdb


def _pause(attempt, wait, jitter, log, exc):
    if log:
        log(f'  commit conflict, retrying ({exc.__class__.__name__})')
    time.sleep(wait * (attempt + 1) + random.random() * jitter)


def retry_conflicts(fn, attempts=8, wait=1.0, jitter=0.0, log=None):
    """fn(), retried while it raises duckdb.TransactionException: up to `attempts` calls, sleeping
    wait * n + random() * jitter seconds after the n-th; the last conflict raises. For autocommit statements or a
    step that runs its own transactions; transaction() wraps one BEGIN ... COMMIT."""
    for attempt in range(attempts):
        try:
            return fn()
        except duckdb.TransactionException as exc:
            if attempt == attempts - 1:
                raise
            _pause(attempt, wait, jitter, log, exc)


def transaction(db, body, attempts=1, wait=1.0, jitter=0.0, log=None):
    """BEGIN, body(), COMMIT on connection db; returns body()'s result. Any exception (in body or the COMMIT) rolls
    back first, so db is never left inside a failed transaction; the ROLLBACK's own error is ignored (a failed COMMIT
    may already have ended it) and the original error raised. Commit conflicts (duckdb.TransactionException) rerun
    the whole transaction, as in retry_conflicts(); log, if given, gets one line per retry."""
    for attempt in range(attempts):
        db.execute('BEGIN TRANSACTION')  # outside the try: a connection already in a transaction is not retried
        try:
            result = body()
            db.execute('COMMIT')
            return result
        except BaseException as exc:
            try:
                db.execute('ROLLBACK')
            except duckdb.Error:
                pass
            if not isinstance(exc, duckdb.TransactionException) or attempt == attempts - 1:
                raise
            _pause(attempt, wait, jitter, log, exc)
