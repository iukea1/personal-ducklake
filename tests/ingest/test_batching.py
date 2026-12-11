import io
import json
import zipfile
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import bulk
import collectors as c
from coverage import job_scopes, schedule
from queue_store import Queue

NOW = datetime(2026, 11, 7, tzinfo=timezone.utc)


class FakeLake:
    def __init__(self):
        self.loads, self.deletes = [], []

    def load(self, table, rows, append=False):
        self.loads.append((table, list(rows)))
        return len(rows)

    def delete_where_in(self, table, column, values):
        self.deletes.append((table, column, sorted(set(values))))


@pytest.fixture
def q(tmp_path):
    return Queue(tmp_path / 'jobs.sqlite')


def test_schedule_batches_ids_sharing_a_window(q):
    n = schedule(q, 'prices', '2016-01-01', '2026-11-06', ['AAPL', 'KO', 'MSFT'], 4000, batch=2,
                 adjustment='raw', feed='sip')
    payloads = [json.loads(r[0]) for r in q.db.execute('SELECT payload FROM jobs ORDER BY id')]
    assert n == 2 and [p['symbols'] for p in payloads] == [['AAPL', 'KO'], ['MSFT']]
    # coverage is recorded per symbol for a batched job
    assert [s for s, *_ in job_scopes('prices', payloads[0])] == ['prices:AAPL:raw:sip', 'prices:KO:raw:sip']
    # re-running is a no-op
    assert schedule(q, 'prices', '2016-01-01', '2026-11-06', ['AAPL', 'KO', 'MSFT'], 4000, batch=2,
                    adjustment='raw', feed='sip') == 0


def test_prices_batch_is_one_request_and_one_commit(monkeypatch):
    calls = []

    def fake_pages(url, params):
        calls.append(params['symbols'])
        yield {'bars': {'AAPL': [{'t': '2026-01-02T05:00:00Z', 'c': 1}]}}
        yield {'bars': {'KO': [{'t': '2026-01-02T05:00:00Z', 'c': 2}]}}
    monkeypatch.setattr(c, 'pages', fake_pages)
    monkeypatch.setattr(c, 'archive', lambda *a: None)
    lake = FakeLake()
    n = c.h_prices({'symbols': ['AAPL', 'KO'], 'start': '2026-01-01', 'end': '2026-01-03',
                    'feed': 'iex', 'adjustment': 'raw'}, 'k', lake, NOW)
    assert calls == ['AAPL,KO'] and n == 2 and len(lake.loads) == 1


def test_yf_batch_records_misses_but_keeps_good_rows(monkeypatch):
    monkeypatch.setattr(c, 'archive', lambda *a: None)

    def fetch(sym):
        if sym == 'BAD':
            raise RuntimeError('404 Quote not found')
        return [(sym,)]
    assert c.yf_batch({'symbols': ['A', 'BAD', 'B']}, 'k', 'profiles', fetch) == [('A',), ('B',)]
    with pytest.raises(RuntimeError, match='all 1 symbols failed'):
        c.yf_batch({'symbols': ['BAD']}, 'k', 'profiles', fetch)


def test_yf_batch_rate_limit_defers_whole_job(monkeypatch):
    monkeypatch.setattr(c, 'archive', lambda *a: None)

    def fetch(sym):
        raise c.RateLimited('yfinance', 60)
    with pytest.raises(c.RateLimited):
        c.yf_batch({'symbols': ['A', 'B']}, 'k', 'profiles', fetch)


def zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for name, text in files.items():
            z.writestr(name, text)
    buf.seek(0)
    return buf


def test_form345_rows_match_xml_shape():
    tab = lambda *rows: '\n'.join('\t'.join(r) for r in rows) + '\n'
    z = zipfile.ZipFile(zip_bytes({
        'SUBMISSION.tsv': tab(['ACCESSION_NUMBER', 'ISSUERCIK'], ['0001-24-1', '0000320193']),
        'REPORTINGOWNER.tsv': tab(['ACCESSION_NUMBER', 'RPTOWNERCIK'], ['0001-24-1', '0000000111'],
                                  ['0001-24-1', '0000000222']),
        'NONDERIV_TRANS.tsv': tab(['ACCESSION_NUMBER', 'NONDERIV_TRANS_SK', 'TRANS_DATE', 'TRANS_CODE', 'TRANS_SHARES',
                                   'TRANS_PRICEPERSHARE', 'TRANS_ACQUIRED_DISP_CD', 'DIRECT_INDIRECT_OWNERSHIP'],
                                  ['0001-24-1', '20', '15-NOV-2022', 'S', '200.0', '21.97', 'D', 'D'],
                                  ['0001-24-1', '10', '14-NOV-2022', 'P', '100.0', '', 'A', 'I']),
        'DERIV_TRANS.tsv': tab(['ACCESSION_NUMBER', 'DERIV_TRANS_SK', 'TRANS_DATE', 'TRANS_CODE', 'TRANS_SHARES',
                                'TRANS_PRICEPERSHARE', 'TRANS_ACQUIRED_DISP_CD', 'DIRECT_INDIRECT_OWNERSHIP'],
                               ['0009-24-9', '1', '01-JAN-2024', 'M', '1', '1', 'A', 'D']),  # unknown accession
    }))
    rows = bulk.form345_rows(z, NOW)
    assert rows == [
        ('0000320193', '0001-24-1', 'non_derivative', 0, '0000000111', '2022-11-14', 'P', '100.0', None, 'A', 'I', NOW),
        ('0000320193', '0001-24-1', 'non_derivative', 1, '0000000111', '2022-11-15', 'S', '200.0', '21.97', 'D', 'D', NOW),
    ]


def test_sec_bulk_filings_reads_main_and_history_shards_for_its_part(tmp_path, monkeypatch):
    monkeypatch.setattr(bulk, 'CACHE', tmp_path)
    recent = lambda acc: {'accessionNumber': [acc], 'form': ['10-K'], 'filingDate': ['2020-01-01'],
                          'reportDate': [''], 'acceptanceDateTime': [''], 'primaryDocument': ['a.htm']}
    data = zip_bytes({'CIK0000000001.json': json.dumps({'filings': {'recent': recent('A-1')}}),
                      'CIK0000000001-submissions-001.json': json.dumps(recent('A-0')),
                      'CIK0000000002.json': json.dumps({'filings': {'recent': recent('B-1')}})})
    (tmp_path / 'sec').mkdir()
    (tmp_path / 'sec' / 'submissions-2026-11-07.zip').write_bytes(data.getvalue())
    part = bulk.zlib.crc32(b'0000000001') % 4
    lake = FakeLake()
    n = bulk.h_sec_bulk_filings({'as_of': '2026-11-07', 'part': part, 'parts': 4}, 'k', lake, NOW)
    accs = sorted(r[1] for _, rows in lake.loads for r in rows)
    assert n == 2 and accs == ['A-0', 'A-1']
    assert lake.deletes == [('sec_filings', 'issuer_cik', ['0000000001']),  # shard replaces only its CIKs
                            ('sec_filing_items', 'issuer_cik', ['0000000001'])]


def test_form345_owners_keep_every_owner_roles_and_10b5_1():
    tab = lambda *rows: '\n'.join('\t'.join(r) for r in rows) + '\n'
    z = zipfile.ZipFile(zip_bytes({
        'SUBMISSION.tsv': tab(['ACCESSION_NUMBER', 'ISSUERCIK', 'AFF10B5ONE'], ['0001-24-1', '320193', '1'],
                              ['0001-24-2', '0000320193', '']),
        'REPORTINGOWNER.tsv': tab(['ACCESSION_NUMBER', 'RPTOWNERCIK', 'RPTOWNERNAME', 'RPTOWNER_RELATIONSHIP',
                                   'RPTOWNER_TITLE', 'RPTOWNER_TXT'],
                                  ['0001-24-1', '0000000111', 'Cook Tim', 'Director,Officer', 'CEO', ''],
                                  ['0001-24-1', '0000000222', 'Fund LP', 'TenPercentOwner,Other', '', 'Group'],
                                  ['0001-24-2', '0000000111', 'Cook Tim', 'Officer', 'CEO', ''],
                                  ['0009-24-9', '0000000333', 'Nobody', 'Director', '', '']),  # unknown accession
    }))
    assert bulk.form345_owners(z, NOW) == [
        ('0000320193', '0001-24-1', '0000000111', 0, 'Cook Tim', True, True, False, False, 'CEO', None, True, NOW),
        ('0000320193', '0001-24-1', '0000000222', 1, 'Fund LP', False, False, True, True, None, 'Group', True, NOW),
        ('0000320193', '0001-24-2', '0000000111', 0, 'Cook Tim', False, True, False, False, 'CEO', None, None, NOW),
    ]


def test_download_waits_for_another_workers_file(tmp_path, monkeypatch):
    dest = tmp_path / 'f.zip'
    lock = tmp_path / 'f.zip.lock'
    lock.touch()
    sleeps = []

    def fake_sleep(s):
        sleeps.append(s)
        dest.write_bytes(b'done')  # the other worker finishes
    monkeypatch.setattr(bulk.time, 'sleep', fake_sleep)
    assert bulk.download('https://www.sec.gov/x.zip', dest) == dest and sleeps


def test_form345_links_parses_both_path_styles():
    html = ('<a href="/files/structureddata/data/insider-transactions-data-sets/2006q1_form345.zip">x</a>'
            '<a href="/files/datastandardsinnovation/data/insider-transactions-data-sets/2026q2_form345.zip">y</a>')
    assert [q for q, _ in bulk.form345_links(html)] == ['2006q1', '2026q2']
    assert bulk.form345_links(html)[1][1].startswith('https://www.sec.gov/files/datastandardsinnovation/')


def test_seed_batch_rejected_for_unbatchable_stage(q):
    import pipeline
    args = SimpleNamespace(stage='insider_filings', batch=10)
    with pytest.raises(ValueError, match='--batch is supported'):
        pipeline.seed(q, args)


def test_option_bars_skips_adjusted_and_caps_recent_end(monkeypatch):
    seen = []

    def fake_pages(url, params):
        seen.append(params)
        yield {'bars': {}}
    monkeypatch.setattr(c, 'pages', fake_pages)
    monkeypatch.setattr(c, 'archive', lambda *a: None)
    today = datetime.now(timezone.utc).date().isoformat()
    assert c.h_option_bars({'contracts': ['1KO240502P00055000'], 'start': '2024-02-01', 'end': '2024-05-02'},
                           'k', FakeLake(), NOW) == 0 and not seen
    c.h_option_bars({'contracts': ['1KO240502P00055000', 'KO261113C00045000'], 'start': '2024-02-01', 'end': today},
                    'k', FakeLake(), NOW)
    assert seen[0]['symbols'] == 'KO261113C00045000' and seen[0]['end'].endswith('Z')


def test_option_bars_splits_long_lists_into_requests_one_commit(monkeypatch):
    seen = []

    def fake_pages(url, params):
        seen.append(params['symbols'].split(','))
        yield {'bars': {params['symbols'].split(',')[0]: [{'t': '2026-11-09T05:00:00Z', 'c': 1.0, 'v': 3}]}}
    monkeypatch.setattr(c, 'pages', fake_pages)
    monkeypatch.setattr(c, 'archive', lambda *a: None)
    syms = [f'KO261120C{k:08d}' for k in range(4500)]
    lake = FakeLake()
    assert c.h_option_bars({'contracts': syms, 'start': '2026-11-09', 'end': '2026-11-13'}, 'k', lake, NOW) == 3
    assert len(seen) == 3 and all(len(s) <= 2000 for s in seen) and sum(seen, []) == syms  # 414 above ~64 KB
    assert [t for t, _ in lake.loads] == ['option_bars']  # one commit per job


def test_prune_cache_keeps_newest_and_referenced(tmp_path):
    sec = tmp_path / 'sec'
    sec.mkdir()
    for name in ('companyfacts-2026-11-05.zip', 'companyfacts-2026-11-06.zip', 'companyfacts-2026-11-07.zip',
                 'submissions-2026-11-06.zip', 'submissions-2026-11-07.zip.part'):
        (sec / name).write_bytes(b'x')
    old = bulk.time.time() - 2 * bulk.LOCK_STALE_SECONDS
    bulk.os.utime(sec / 'submissions-2026-11-07.zip.part', (old, old))
    removed = bulk.prune_cache({('companyfacts', '2026-11-06')}, cache=tmp_path)
    assert sorted(removed) == ['companyfacts-2026-11-05.zip', 'submissions-2026-11-07.zip.part']
    assert sorted(f.name for f in sec.iterdir()) == ['companyfacts-2026-11-06.zip', 'companyfacts-2026-11-07.zip',
                                                     'submissions-2026-11-06.zip']


def load_seeder():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('seed_option_bars',
                                                  Path(__file__).resolve().parents[2] / 'scripts' / 'seed_option_bars.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_option_batches_span_underlyings_and_expirations(q):
    seeder = load_seeder()
    items = [('2024-03-15', 'KO240315C00050000'), ('2024-06-21', 'AAPL240621P00150000'),
             ('2024-03-15', 'MSFT240315C00400000'), ('2025-01-17', 'KO250117C00045000')]
    assert seeder.enqueue_batches(q, items, 3, '2026-11-07') == 2
    jobs = [json.loads(p) for (p,) in q.db.execute("SELECT payload FROM jobs ORDER BY id")]
    assert jobs[0]['contracts'] == ['KO240315C00050000', 'MSFT240315C00400000', 'AAPL240621P00150000']
    assert jobs[0]['end'] == '2024-06-21' and jobs[1]['end'] == '2025-01-17'


def test_yf_profile_is_one_lean_request(monkeypatch):
    calls = []

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {'quoteSummary': {'result': [{'assetProfile': {'sector': 'Tech', 'industry': 'Chips'},
                                                 'quoteType': {'quoteType': 'EQUITY'}}]}}

    class FakeYfData:
        def get(self, url, params=None):
            calls.append((url, params))
            return Resp()
    import yfinance.data
    monkeypatch.setattr(yfinance.data, 'YfData', FakeYfData)
    assert c.yf_profile('NVDA') == ('Tech', 'Chips', 'EQUITY')
    assert calls == [(c.YF_SUMMARY + 'NVDA', {'modules': 'assetProfile,quoteType'})]


class MinuteLake:
    """Lake stand-in for the minute handlers: an empty table (clear_rerun finds nothing) and a calendar."""
    def __init__(self, calendar=()):
        self.calendar, self.loads = list(calendar), []
        self.db = SimpleNamespace(execute=self._execute)

    def _execute(self, sql, args=None):
        rows = self.calendar if 'trading_calendar' in sql else []
        return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: rows[0] if rows else None)

    def load(self, table, rows, append=False):
        assert append
        self.loads.append((table, rows.to_pylist()))
        return rows.num_rows


def _bar(t, px=1.0):
    return {'t': t, 'o': px, 'h': px, 'l': px, 'c': px, 'v': 5, 'vw': px, 'n': 1}


def test_stock_minute_bars_keep_regular_hours_only(monkeypatch):
    from datetime import date
    seen = []

    def fake_pages(url, params):
        seen.append(params)  # 04:00 EST (pre), 09:30 (regular), 19:59 EST = 00:59Z next UTC day (post)
        yield {'bars': {'AAPL': [_bar('2025-03-03T09:00:00Z'), _bar('2025-03-03T14:30:00Z'), _bar('2025-03-04T00:59:00Z')]}}
    monkeypatch.setattr(c, 'pages', fake_pages)
    monkeypatch.setattr(c, 'archive', lambda *a: pytest.fail('minute pages must not be archived'))
    lake = MinuteLake([(date(2025, 3, 3), '09:30', '16:00')])
    assert c.h_stock_bars_1m({'symbols': ['AAPL'], 'start': '2025-03-03', 'end': '2025-03-03'}, 'k', lake, NOW) == 1
    p = seen[0]
    assert (p['timeframe'], p['feed'], p['adjustment'], p['symbols']) == ('1Min', 'sip', 'raw', 'AAPL')
    assert p['start'].startswith('2025-03-03T05:00:00') and p['end'].startswith('2025-03-04T04:59:59')  # ET day
    rows = lake.loads[0][1]
    assert {r['session_date'] for r in rows} == {date(2025, 3, 3)}
    assert [(r['market_session'], r['ts'].hour) for r in rows] == [('regular', 14)]  # 09:30 EST; pre/post dropped


def test_option_minute_bars_split_long_symbol_lists_into_one_commit(monkeypatch):
    seen = []

    def fake_pages(url, params):
        seen.append(params['symbols'].split(','))
        yield {'bars': {seen[-1][0]: [_bar('2025-03-03T14:31:00Z')]}}
    monkeypatch.setattr(c, 'pages', fake_pages)
    contracts = [f'AMDL2703{19 + i // 1000:02d}C{i:08d}' for i in range(3000)]
    lake = MinuteLake()
    assert c.h_option_bars_1m({'contracts': contracts, 'start': '2025-03-01', 'end': '2025-03-31'}, 'k', lake, NOW) == 2
    assert len(seen) == 2 and sum(map(len, seen)) == 3000  # 414 above ~64 KB of symbols
    assert all(len(','.join(s)) + 2 * len(s) < c.MAX_SYMBOLS_CHARS for s in seen)
    row = lake.loads[0][1][0]
    assert (row['underlying'], row['kind'], str(row['session_date']), row['feed']) == ('AMDL', 'C', '2025-03-03', 'historical')
