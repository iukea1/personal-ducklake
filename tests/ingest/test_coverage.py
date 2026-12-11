import json
from datetime import date
from coverage import covered_by_scope, gaps, merge_intervals, chunk_ranges, schedule
from queue_store import Queue


def covered(q, scope):
    return sorted(covered_by_scope(q, [scope])[scope])


def test_interior_and_edge_gaps():
    existing=[('2025-01-01','2025-01-10'),('2025-01-21','2025-01-31')]
    assert list(gaps('2025-01-01','2025-01-31',existing))==[('2025-01-11','2025-01-20')]
    assert list(gaps('2024-12-30','2025-02-02',existing))==[
        ('2024-12-30','2024-12-31'),('2025-01-11','2025-01-20'),('2025-02-01','2025-02-02')]


def test_overlapping_adjacent_and_leap_day():
    assert merge_intervals([('2024-03-01','2024-03-03'),('2024-02-27','2024-02-29')]) == [
        (date(2024,2,27),date(2024,3,3))]
    assert list(gaps('2024-02-28','2024-03-02',[('2024-02-29','2024-03-01')])) == [
        ('2024-02-28','2024-02-28'),('2024-03-02','2024-03-02')]
    assert list(chunk_ranges([('2024-02-28','2024-03-02')],2)) == [
        ('2024-02-28','2024-02-29'),('2024-03-01','2024-03-02')]


def test_completion_creates_coverage_and_rerun_deduplicates(tmp_path):
    q=Queue(tmp_path/'jobs.sqlite')
    assert schedule(q,'prices','2025-01-01','2025-01-10',ids=['AAPL'],days=5,adjustment='raw',feed='iex')==2
    assert schedule(q,'prices','2025-01-01','2025-01-10',ids=['AAPL'],days=5,adjustment='raw',feed='iex')==0
    first=q.claim();assert first
    q.complete(first,0) # Valid empty result from a successful API scan is covered.
    assert covered(q,'prices:AAPL:raw:iex')==[('2025-01-01','2025-01-05')]
    assert schedule(q,'prices','2025-01-01','2025-01-15',ids=['AAPL'],days=5,adjustment='raw',feed='iex')==1
    second=q.claim();q.complete(second,2)
    third=q.claim();q.complete(third,2)
    assert list(gaps('2025-01-01','2025-01-15',covered(q,'prices:AAPL:raw:iex')))==[]
    assert schedule(q,'prices','2025-01-01','2025-01-15',ids=['AAPL'],days=5,adjustment='raw',feed='iex')==0
    q.db.close()


def test_failure_does_not_record_coverage(tmp_path):
    q=Queue(tmp_path/'jobs.sqlite')
    schedule(q,'actions','2024-01-01','2024-03-01')
    job=q.claim();q.fail(job,RuntimeError('bad network'))
    assert covered(q,'actions:v3')==[]
    # Existing retry job is not duplicated.
    assert schedule(q,'actions','2024-01-01','2024-03-01')==0
    q.db.close()


def test_news_fetches_today_but_covers_only_final_days(tmp_path, monkeypatch):
    import coverage
    q=Queue(tmp_path/'jobs.sqlite')
    monkeypatch.setattr(coverage,'last_final_session',lambda now=None:'2026-11-23')  # morning of 11-24
    assert schedule(q,'news','2026-11-20','2026-11-24')==1
    job=q.claim();assert json.loads(job['payload'])['end']=='2026-11-24'  # today's partial news is still fetched
    q.complete(job,5)
    assert covered(q,'news:v1')==[('2026-11-20','2026-11-23')]
    assert schedule(q,'news','2026-11-20','2026-11-24')==1  # a later run today refetches just today, once
    q.complete(q.claim(),1)
    assert schedule(q,'news','2026-11-20','2026-11-24')==0  # same key: no loop
    assert covered(q,'news:v1')==[('2026-11-20','2026-11-23')]
    monkeypatch.setattr(coverage,'last_final_session',lambda now=None:'2026-11-24')  # next morning
    assert schedule(q,'news','2026-11-20','2026-11-25')==1  # just 11-24 (now final) and today, no older history
    job=q.claim();p=json.loads(job['payload']);assert (p['start'],p['end'])==('2026-11-24','2026-11-25')
    q.complete(job,5)
    assert q.coverage_summary('news:v1')=={'news:v1':[('2026-11-20','2026-11-24')]}
    q.db.close()


def test_separate_price_scopes(tmp_path):
    q=Queue(tmp_path/'jobs.sqlite')
    assert schedule(q,'prices','2025-01-01','2025-01-03',ids=['MSFT'],adjustment='raw',feed='iex')==1
    job=q.claim();q.complete(job,1)
    assert schedule(q,'prices','2025-01-01','2025-01-03',ids=['MSFT'],adjustment='raw',feed='sip')==1
    assert schedule(q,'prices','2025-01-01','2025-01-03',ids=['MSFT'],adjustment='split',feed='iex')==1
    q.db.close()


def test_per_contract_coverage(tmp_path):
    q=Queue(tmp_path/'jobs.sqlite')
    contracts=['AAPL261120C00150000','AAPL261120P00150000']
    assert schedule(q,'option_bars','2026-01-01','2026-01-03',ids=contracts)==2
    job=q.claim();q.complete(job,0)
    assert len(q.coverage_summary())==1
    assert schedule(q,'option_bars','2026-01-01','2026-01-03',ids=contracts)==0
    q.db.close()
