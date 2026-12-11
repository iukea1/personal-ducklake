from datetime import date
from pathlib import Path
from coverage import job_scopes, schedule
from queue_store import Queue
from collectors import (
    cik10, normalize_companyfacts, normalize_submissions,
    normalize_earnings, parse_treasury, parse_ownership_xml,
)

NOW='2026-11-07T00:00:00+00:00'


def test_companyfacts_keeps_instant_and_amendments():
    body={'facts':{'us-gaap':{'Assets':{'units':{'USD':[
      {'end':'2025-12-31','val':12,'accn':'0001','filed':'2026-02-01'},
      {'end':'2025-12-31','val':13,'accn':'0002','filed':'2026-03-01'},
    ]}}}}}
    rows=normalize_companyfacts('0000000123',body,NOW)
    assert len(rows)==2
    assert rows[0][5] is None  # instant fact: start may be null
    assert rows[0][0]!=rows[1][0]
    assert rows[1][11]=='2026-03-01'


def test_submissions_normalization():
    body={'filings':{'recent':{
      'accessionNumber':['0000000123-26-000001'], 'form':['4'],
      'filingDate':['2026-11-04'],'reportDate':['2026-11-03'],
      'acceptanceDateTime':['2026-11-04T19:00:00.000Z'],
      'primaryDocument':['x.xml']}}}
    rows=normalize_submissions('0000000123',body,NOW)
    assert len(rows)==1 and '123/000000012326000001/x.xml' in rows[0][6]


def test_treasury_xml_with_namespaces():
    content=b'''<feed xmlns="http://www.w3.org/2005/Atom" xmlns:d="http://schemas.microsoft.com/ado/2007/08/dataservices"><entry><content><properties><d:NEW_DATE>2026-11-06T00:00:00</d:NEW_DATE><d:BC_1MONTH>3.8</d:BC_1MONTH><d:BC_10YEAR>4.12</d:BC_10YEAR></properties></content></entry></feed>'''
    rows=parse_treasury(content,2026,NOW)
    assert {(r[0],r[2],r[3]) for r in rows}=={('2026-11-06','1M',3.8),('2026-11-06','10Y',4.12)}


def test_parse_form4_transactions():
    raw=b'''<ownershipDocument><issuer><issuerCik>0001234567</issuerCik></issuer><reportingOwner><reportingOwnerId><rptOwnerCik>0007654321</rptOwnerCik></reportingOwnerId></reportingOwner><nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-11-03</value></transactionDate><transactionCoding><transactionCode>S</transactionCode></transactionCoding><transactionAmounts><transactionShares><value>100</value></transactionShares><transactionPricePerShare><value>123.45</value></transactionPricePerShare><transactionAcquiredDisposedCode><value>D</value></transactionAcquiredDisposedCode></transactionAmounts></nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>'''
    rows=parse_ownership_xml(raw,'0001234567','abc',NOW)
    assert len(rows)==1 and rows[0][5]=='2026-11-03'
    assert rows[0][6]=='S' and rows[0][7]=='100'


def test_submission_items_keep_only_filings_with_item_codes():
    from stock_lake.ingest.sources.sec import normalize_submission_items
    body={'filings':{'recent':{'accessionNumber':['A-1','A-2','A-3'],'form':['8-K','4','8-K/A'],
                               'items':['2.02,9.01','',' 5.02 ']}}}
    assert normalize_submission_items('0000000123',body,NOW)==[
        ('0000000123','A-1','8-K','2.02,9.01',NOW),('0000000123','A-3','8-K/A','5.02',NOW)]
    assert normalize_submission_items('0000000123',{'filings':{'recent':{'accessionNumber':['A-1']}}},NOW)==[]


def test_parse_form4_owners_roles_and_10b5_1():
    from stock_lake.ingest.sources.sec import parse_ownership_owners
    owner=lambda cik,rel: (f'<reportingOwner><reportingOwnerId><rptOwnerCik>{cik}</rptOwnerCik><rptOwnerName>N{cik}'
                           f'</rptOwnerName></reportingOwnerId><reportingOwnerRelationship>{rel}'
                           '</reportingOwnerRelationship></reportingOwner>')
    raw=('<ownershipDocument><issuer><issuerCik>1234567</issuerCik></issuer>'
         + owner('0000000111','<isDirector>1</isDirector><isOfficer>true</isOfficer><officerTitle>CEO</officerTitle>')
         + owner('0000000222','<isTenPercentOwner>1</isTenPercentOwner>')
         + '<aff10b5One>0</aff10b5One></ownershipDocument>').encode()
    assert parse_ownership_owners(raw,'0001234567','acc',NOW)==[
        ('0001234567','acc','0000000111',0,'N0000000111',True,True,False,False,'CEO',None,False,NOW),
        ('0001234567','acc','0000000222',1,'N0000000222',False,False,True,False,None,None,False,NOW)]
    no_box=raw.replace(b'<aff10b5One>0</aff10b5One>',b'')
    assert {r[11] for r in parse_ownership_owners(no_box,'0001234567','acc',NOW)}=={None}


def test_windowed_stages(tmp_path):
    q=Queue(tmp_path/'jobs.sqlite')
    assert schedule(q,'treasury','2026-01-01','2026-01-31')==1
    assert schedule(q,'actions','2026-01-01','2026-01-31')==1
    assert schedule(q,'insider_filings','2026-01-01','2026-01-31',ids=['0000320193'])==1
    assert schedule(q,'treasury','2026-01-01','2026-01-31')==0
    job=q.claim();q.complete(job,100)
    assert len(q.coverage_summary())==1
    q.db.close()


def test_legacy_multi_contract_job_scopes():
    p={'contracts':['A261120C00001000','B261120C00001000'],'start':'2026-01-01','end':'2026-01-02'}
    assert len(job_scopes('option_bars',p))==2
    assert job_scopes('profiles',{})==[]


def test_table_definitions():
    from lake import TABLES
    # + iv_daily (gold, scripts/build_iv_daily.py), fund_profiles (yfinance), 3 activity.py and 4 market_gold.py gold tables,
    # option_split_successors, option_bars_1m and stock_bars_1m (minute bars), cik_lineage,
    # option_intraday_daily and stock_bars_1h (minute_gold.py), quarantine_summary (derive.py),
    # sp500_constituents, sp500_changes (Wikipedia) and sp500_membership (sp500_gold.py), option_greeks_daily (greeks_gold.py), lake_releases (Lake.deploy),
    # cboe_options_daily (Cboe market statistics), factor_returns (Ken French factors), earnings_move (earnings_move.py)
    assert len(TABLES)==65
    assert not {'option_snapshots','option_contracts','options_derived','options_surface_summary'} & set(TABLES)


# --- canonical corporate events (events.py adapters) ---

def _ev(rows):
    from lake import fields
    cols = fields('silver.events_alpaca')
    return [dict(zip(cols, r)) for r in rows]


ALPACA_SAMPLE = {'corporate_actions': {
    'forward_splits': [{'id': 'fs1', 'symbol': 'AAPL', 'cusip': '037833100', 'new_rate': 4, 'old_rate': 1,
                        'ex_date': '2020-08-31', 'record_date': '2020-08-24', 'payable_date': '2020-08-28',
                        'process_date': '2020-08-31'}],
    'reverse_splits': [{'id': 'rs1', 'symbol': 'XYZ', 'new_symbol': 'XYZ', 'new_rate': 1, 'old_rate': 20,
                        'ex_date': '2024-05-01', 'process_date': '2024-05-01'},
                       {'id': 'rs2', 'symbol': 'ODD', 'new_rate': 3, 'old_rate': 1, 'ex_date': '2024-05-02'}],
    'cash_dividends': [
        {'id': 'cd1', 'symbol': 'COST', 'rate': 15.0, 'special': True, 'foreign': False, 'sub_type': None,
         'ex_date': '2023-12-28', 'record_date': '2023-12-29', 'payable_date': '2024-01-12', 'process_date': '2024-01-12'},
        {'id': 'cd2', 'symbol': 'REIT', 'rate': 0.1, 'special': False, 'foreign': True, 'sub_type': 'return_of_capital',
         'ex_date': '2024-03-01', 'process_date': '2024-03-15'}],
    'capital_gains_distributions': [{'id': 'cg1', 'symbol': 'FUND', 'long_term_rate': 0.5, 'short_term_rate': 0.25,
                                     'ex_date': '2024-12-20'},
                                    {'id': 'cg2', 'symbol': 'FUND', 'short_term_rate': 0.1, 'ex_date': '2023-12-20'}],
    'spin_offs': [{'id': 'so1', 'source_symbol': 'GE', 'source_rate': 4, 'new_symbol': 'GEHC', 'new_rate': 1,
                   'ex_date': '2023-01-04'}],
    'cash_mergers': [{'id': 'cm1', 'acquiree_symbol': 'FPRX', 'rate': 38, 'effective_date': '2021-04-16',
                      'process_date': '2021-04-16'}],
    'stock_and_cash_mergers': [{'id': 'scm1', 'acquiree_symbol': 'GWPH', 'acquiree_rate': 1, 'acquirer_symbol': 'JAZZ',
                                'acquirer_rate': 0.8, 'cash_rate': 200, 'effective_date': '2021-05-05'}],
    'stock_mergers': [{'id': 'sm1', 'acquiree_symbol': 'A', 'acquiree_rate': 0, 'acquirer_symbol': 'B',
                       'acquirer_rate': 1, 'effective_date': '2021-05-05'}],
    'name_changes': [{'id': 'nc1', 'old_symbol': 'FB', 'new_symbol': 'META', 'old_cusip': '30303M102',
                      'new_cusip': '30303M102', 'process_date': '2022-06-09'}],
    'brand_new_type': [{'id': 'u1', 'symbol': 'Q', 'process_date': '2026-01-02'}],
}}


def test_alpaca_events_map_every_group():
    from collectors import flatten_actions
    from events import alpaca_events
    ev = {e['source_id']: e for e in _ev(alpaca_events(flatten_actions(ALPACA_SAMPLE), NOW))}
    fs = ev['fs1']
    assert (fs['event_type'], fs['share_ratio'], fs['symbol'], fs['ex_date'], fs['ex_date_source']) == ('split', 4.0, 'AAPL', '2020-08-31', 'ex_date')
    assert fs['source'] == 'alpaca' and fs['known_at'] == '2020-08-31' and fs['flags'] is None and fs['other_symbol'] is None
    assert (ev['rs1']['event_type'], ev['rs1']['share_ratio']) == ('reverse_split', 0.05)
    assert (ev['rs2']['event_type'], ev['rs2']['flags']) == ('split', 'ratio_type_mismatch')
    assert (ev['cd1']['event_type'], ev['cd1']['cash_amount'], ev['cd1']['flags'], ev['cd1']['currency']) == ('special_dividend', 15.0, 'special', None)
    assert (ev['cd2']['event_type'], ev['cd2']['flags']) == ('return_of_capital', 'foreign,return_of_capital')
    assert ev['cg1']['event_type'] == 'capital_gain' and ev['cg1']['cash_amount'] == 0.75 and ev['cg2']['cash_amount'] == 0.1
    assert (ev['so1']['symbol'], ev['so1']['other_symbol'], ev['so1']['other_ratio']) == ('GE', 'GEHC', 0.25)
    cm = ev['cm1']
    assert (cm['event_type'], cm['symbol'], cm['terminal_cash'], cm['ex_date_source']) == ('cash_merger', 'FPRX', 38.0, 'effective_date')
    scm = ev['scm1']
    assert (scm['event_type'], scm['symbol'], scm['other_symbol'], scm['other_ratio'], scm['terminal_cash']) == ('stock_cash_merger', 'GWPH', 'JAZZ', 0.8, 200.0)
    assert ev['sm1']['other_ratio'] is None  # zero rate: no division error
    nc = ev['nc1']
    assert (nc['symbol'], nc['other_symbol'], nc['ex_date'], nc['ex_date_source'], nc['flags']) == ('FB', 'META', '2022-06-09', 'process_date', None)
    assert ev['u1']['event_type'] == 'brand_new_type'  # unknown group: silver leaves it out (contracts)
    assert '"type": "forward_splits"' in fs['payload']


def test_rows_from_actions_table_uses_payload_type():
    import json
    from events import rows_from_actions_table
    rec = {'id': 'w1', 'symbol': 'GGT.RT', 'process_date': '2024-07-29', 'type': 'worthless_removals'}
    (row,) = _ev(rows_from_actions_table([('w1', 'GGT.RT', 'other', '2024-07-29', json.dumps(rec), NOW)]))
    assert (row['event_type'], row['terminal_cash'], row['ex_date'], row['retrieved_at']) == ('worthless', 0.0, '2024-07-29', NOW)
    (row,) = _ev(rows_from_actions_table([('x', None, 'stock_dividends', None, json.dumps({'rate': 0.05, 'ex_date': '2019-05-03'}), NOW)]))
    assert (row['event_type'], row['share_ratio'], row['flags'], row['source_id']) == ('stock_dividend', 1.05, 'rate_as_fraction', 'x')


def test_yahoo_actions_bronze_rows_and_silver_events():
    """collectors.yahoo_action_rows keeps Yahoo's values as returned (bronze); events.yahoo_events_from_rows
    converts split-adjusted cash back to as paid (silver)."""
    import json
    import pandas as pd
    from collectors import yahoo_action_rows
    from events import yahoo_events, yahoo_events_from_rows
    idx = pd.DatetimeIndex(['2020-02-07', '2020-08-07', '2020-08-31', '2020-11-06'], name='Date').tz_localize('America/New_York')
    frame = pd.DataFrame({'Dividends': [0.1925, 0.205, 0.0, 0.205], 'Stock Splits': [0.0, 0.0, 4.0, 0.0]}, index=idx)
    bronze = yahoo_action_rows('BRK-B', frame, NOW)
    assert sorted(r[1:4] for r in bronze) == [('2020-02-07', 'dividend', 0.1925), ('2020-08-07', 'dividend', 0.205),
                                              ('2020-08-31', 'split', 4.0), ('2020-11-06', 'dividend', 0.205)]
    ev = {e['source_id']: e for e in _ev(yahoo_events_from_rows('BRK-B', [r[1:4] for r in bronze], NOW))}
    assert set(ev) == {'BRK.B:cash_dividend:2020-02-07', 'BRK.B:cash_dividend:2020-08-07',
                       'BRK.B:split:2020-08-31', 'BRK.B:cash_dividend:2020-11-06'}
    feb = ev['BRK.B:cash_dividend:2020-02-07']
    assert abs(feb['cash_amount'] - 0.77) < 1e-9 and json.loads(feb['payload']) == {'yahoo_amount': 0.1925, 'split_factor': 4.0}
    assert ev['BRK.B:cash_dividend:2020-11-06']['cash_amount'] == 0.205  # after the split: already as paid
    assert ev['BRK.B:split:2020-08-31']['share_ratio'] == 4.0 and feb['symbol'] == 'BRK.B' and feb['known_at'] == '2020-02-07'
    assert _ev(yahoo_events('BRK-B', frame, NOW)) == list(ev.values())  # the frame path shares the conversion
    rev = pd.DataFrame({'Dividends': [0.0], 'Stock Splits': [0.05], 'Capital Gains': [0.0]},
                       index=pd.DatetimeIndex(['2024-01-02']).tz_localize('America/New_York'))
    assert [e['event_type'] for e in _ev(yahoo_events('X', rev, NOW))] == ['reverse_split']


def test_yahoo_price_factors_flagged_and_as_paid_rounding():
    """GE as Yahoo returns it: spin-offs as non-integer 'splits' (flagged yahoo_price_factor, still undone for cash),
    and the as-paid amount rounded to the precision Yahoo keeps (0.049841 x 1.281 x 1.253 = 0.07999944 -> 0.08)."""
    from events import clean_split_ratio, yahoo_events_from_rows
    assert all(clean_split_ratio(r) for r in (2, 3, 1.5, 1.25, 4, 10, 0.125, 0.05, 1.333333, 0.4, 1000))
    assert not any(clean_split_ratio(r) for r in (1.04, 1.281, 1.253, 1.23, 1.28, 1.005, 1.0, None))
    rows = [('2018-02-23', 'dividend', 0.575092), ('2019-02-26', 'split', 1.04), ('2019-03-08', 'dividend', 0.049841),
            ('2021-08-02', 'split', 0.125), ('2022-03-07', 'dividend', 0.049841), ('2023-01-04', 'split', 1.281),
            ('2024-04-02', 'split', 1.253)]
    ev = {e['source_id']: e for e in _ev(yahoo_events_from_rows('GE', rows, NOW))}
    assert [ev[f'GE:cash_dividend:{d}']['cash_amount'] for d in ('2018-02-23', '2019-03-08', '2022-03-07')] == [0.12, 0.01, 0.08]
    assert {k: e['flags'] for k, e in ev.items() if e['share_ratio']} == {
        'GE:split:2019-02-26': 'yahoo_price_factor', 'GE:reverse_split:2021-08-02': None,
        'GE:split:2023-01-04': 'yahoo_price_factor', 'GE:split:2024-04-02': 'yahoo_price_factor'}


def test_build_silver_events_from_bronze(tmp_path):
    import json
    from collectors import flatten_actions
    from events import build_silver_events
    from lake import Lake
    lk = Lake(tmp_path / 'lake')
    try:
        records = flatten_actions(ALPACA_SAMPLE)
        lk.load('actions', [(r['id'], r.get('symbol'), r['type'], r.get('process_date'), json.dumps(r), NOW)
                            for r in records])
        lk.load('yahoo_actions', [('AAPL', '2020-02-07', 'dividend', 0.1925, NOW), ('AAPL', '2020-08-31', 'split', 4.0, NOW)])
        out = build_silver_events(lk, chunk=3, log=lambda *a: None)
        assert out['silver.events_alpaca']['rejects'] == {'event_type_unknown': 1}  # brand_new_type left out
        assert out['silver.events_alpaca']['rows'] == len(records) - 1 and out['silver.events_yfinance']['rows'] == 2
        assert build_silver_events(lk, log=lambda *a: None)['silver.events_alpaca']['rows'] == len(records) - 1  # full replace
        got = lk.db.execute("SELECT ex_date, known_at FROM lake.silver.events_alpaca WHERE source_id = 'nc1'").fetchall()[0]
        assert str(got[0]) == '2022-06-09' and got[1].year == 2022
        assert lk.db.execute("SELECT cash_amount FROM lake.silver.events_yfinance WHERE event_type = 'cash_dividend'"
                             ).fetchall() == [(0.77,)]
    finally:
        lk.close()


def test_self_mergers_become_splits():
    """Alpaca books recapitalizations / reverse splits as a merger of a symbol into itself (SIRI, CLBK, QGEN):
    a split row with the ratio, cash kept in cash_amount and flagged; ratio 1 keeps the merger type."""
    from events import alpaca_events
    sample = {'corporate_actions': {
        'stock_mergers': [
            {'id': 'siri', 'acquiree_symbol': 'SIRI', 'acquiree_rate': 1, 'acquirer_symbol': 'SIRI',
             'acquirer_rate': 0.1, 'effective_date': '2024-09-10'},
            {'id': 'clbk', 'acquiree_symbol': 'CLBK', 'acquiree_rate': 1, 'acquirer_symbol': 'clbk',
             'acquirer_rate': 2.2, 'effective_date': '2026-07-21'},
            {'id': 'well', 'acquiree_symbol': 'WELL', 'acquiree_rate': 1, 'acquirer_symbol': 'WELL',
             'acquirer_rate': 1, 'effective_date': '2022-04-01'}],
        'stock_and_cash_mergers': [
            {'id': 'qgen', 'acquiree_symbol': 'QGEN', 'acquiree_rate': 36, 'acquirer_symbol': 'QGEN',
             'acquirer_rate': 35, 'cash_rate': 1.26, 'effective_date': '2025-01-29'},
            {'id': 'real', 'acquiree_symbol': 'TGT', 'acquiree_rate': 2, 'acquirer_symbol': 'ACQ',
             'acquirer_rate': 1, 'cash_rate': 3.0, 'effective_date': '2025-01-29'}],
        'cash_mergers': [{'id': 'almc', 'acquiree_symbol': 'ALMC', 'acquirer_symbol': 'ALMC', 'rate': 0.25974,
                          'effective_date': '2024-06-25'}],
    }}
    from collectors import flatten_actions
    ev = {e['source_id']: e for e in _ev(alpaca_events(flatten_actions(sample), NOW))}
    cols = ('event_type', 'share_ratio', 'other_symbol', 'other_ratio', 'terminal_cash', 'cash_amount', 'flags')
    get = lambda i: tuple(ev[i][c] for c in cols)
    assert get('siri') == ('reverse_split', 0.1, None, None, None, None, 'self_merger')
    assert get('clbk') == ('split', 2.2, None, None, None, None, 'self_merger')
    assert get('qgen') == ('reverse_split', 35 / 36, None, None, None, 1.26, 'self_merger,self_merger_cash')
    assert get('well') == ('stock_merger', 1.0, 'WELL', 1.0, None, None, 'self_merger')
    assert get('almc') == ('cash_merger', None, 'ALMC', None, 0.25974, None, 'self_merger')
    # a real merger: cash per old share (not divided by acquiree_rate), stock ratio per old share
    assert get('real') == ('stock_cash_merger', None, 'ACQ', 0.5, 3.0, None, None)


def test_h_dividends_replaces_each_returned_symbols_history(tmp_path, monkeypatch):
    """Yahoo's history is a full snapshot per symbol: rows it no longer returns go; symbols without rows stay."""
    import collectors
    from lake import Lake
    lk = Lake(tmp_path / 'lake')
    try:
        lk.load('yahoo_actions', [('AAA', '2020-01-02', 'dividend', 0.5, NOW),  # re-dated by Yahoo below
                                  ('AAA', '2021-01-04', 'split', 2.0, NOW),
                                  ('BBB', '2020-01-02', 'dividend', 0.3, NOW)])  # not in this response
        fresh = [('AAA', '2020-01-03', 'dividend', 0.25, NOW), ('AAA', '2021-01-04', 'split', 2.0, NOW)]
        monkeypatch.setattr(collectors, 'yf_batch', lambda p, key, stage, fetch: list(fresh))
        assert collectors.h_dividends({'symbols': ['AAA', 'BBB']}, 'k', lk, NOW) == 3  # 2 actions + 1 dividend
        got = lk.db.execute('SELECT symbol, action_date::VARCHAR, action_type, value FROM lake.yahoo_actions '
                            'ORDER BY ALL').fetchall()
        assert got == [('AAA', '2020-01-03', 'dividend', 0.25), ('AAA', '2021-01-04', 'split', 2.0),
                       ('BBB', '2020-01-02', 'dividend', 0.3)]
    finally:
        lk.close()


FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'


def test_cboe_index_rows_parses_csv_and_window():
    import pytest
    from collectors import cboe_index_rows
    text = (FIXTURES / 'cboe_vix1y.csv').read_text()
    rows = cboe_index_rows('VIX1Y', text, '2000-01-01', '2026-11-26', NOW)
    assert len(rows) == 10  # 11 bars in the file, 2026-11-27 is past the end
    assert rows[0] == ('VIX1Y', 'cboe:VIX1Y', '2007-01-03', 15.0, 15.0, 15.0, 15.0, None, NOW)
    assert rows[-1][2] == '2026-11-25' and rows[-1][3:7] == (27.0, 27.5, 25.5, 26.0)
    bad = [r for r in rows if r[2] == '2018-12-03'][0]
    assert bad[4] < bad[5]  # kept as received: silver rejects high < low, bronze keeps it
    assert len(cboe_index_rows('VIX1Y', text, '2018-12-01', '2018-12-31', NOW)) == 2
    with pytest.raises(ValueError):
        cboe_index_rows('VIX1Y', 'Date,Close\n01/03/2007,15.00\n', '2000-01-01', '2026-12-31', NOW)


def test_cboe_index_rows_parses_one_value_layout():
    import pytest
    from collectors import cboe_index_rows
    text = (FIXTURES / 'cboe_set.csv').read_text()  # SET_History.csv layout, synthetic values
    rows = cboe_index_rows('SET', text, '2000-01-01', '2026-11-26', NOW, 'SET')
    assert [r[2] for r in rows][:3] == ['2005-03-18', '2020-01-17', '2020-03-19']  # 1998 is before the window
    # synthetic settlement values (the Cboe file is not redistributed), stored as a flat bar
    by_day = {r[2]: r for r in rows}
    assert by_day['2020-01-17'] == ('SET', 'cboe:SET', '2020-01-17', 3300.0, 3300.0, 3300.0, 3300.0, None, NOW)
    assert by_day['2020-03-20'][3:7] == (2400.0,) * 4
    assert '2020-10-16' not in by_day and rows[-1][2] == '2026-11-25'  # Cboe has no SET for 2020-10-16
    assert cboe_index_rows('SET', text, '2020-01-01', '2020-12-31', NOW) == rows[1:6]  # name defaults to sym
    with pytest.raises(ValueError):  # a one-value file must name the index it holds
        cboe_index_rows('VIX1Y', text, '2000-01-01', '2026-12-31', NOW)


def test_index_rows_window_and_order():
    import pandas as pd
    from collectors import index_rows
    idx = pd.DatetimeIndex(['2026-11-24', '2026-11-25', '2026-11-27'], tz='America/New_York')
    frame = pd.DataFrame({'Open': [1.0, 2, 3], 'High': [1.5, 2.5, 3.5], 'Low': [0.5, 1.5, 2.5],
                          'Close': [1.2, 2.2, 3.2], 'Volume': [0, 0, 0]}, index=idx)
    rows = index_rows('VIX6M', '^VIX6M', frame, '2026-11-25', '2026-11-26', NOW)
    assert rows == [('VIX6M', '^VIX6M', '2026-11-25', 2.0, 2.5, 1.5, 2.2, 0, NOW)]
    assert index_rows('VIX6M', '^VIX6M', pd.DataFrame(), '2026-01-01', '2026-12-31', NOW) == []


def test_index_prices_job_fails_when_one_index_is_empty(monkeypatch):
    import pandas as pd
    import pytest
    import sys
    import types
    import collectors
    texts = {n: (FIXTURES / f).read_text() for n, f in (('VIX1Y', 'cboe_vix1y.csv'), ('SET', 'cboe_set.csv'))}
    monkeypatch.setattr(collectors, 'last_final_session', lambda: '2026-11-27')
    monkeypatch.setattr(collectors, 'http_get', lambda url, **k: types.SimpleNamespace(
        text=texts[url.rsplit('/', 1)[1].removesuffix('_History.csv')]))
    monkeypatch.setattr(collectors, 'archive', lambda *a, **k: None)
    empty = {'^VIX6M'}

    class Ticker:
        def __init__(self, s):
            self.s = s

        def history(self, start, **k):  # one bar on the window's first day
            idx = pd.DatetimeIndex([start], tz='America/New_York')
            return pd.DataFrame() if self.s in empty else pd.DataFrame(
                {'Open': [1.0], 'High': [1.0], 'Low': [1.0], 'Close': [1.0], 'Volume': [0]}, index=idx)
    monkeypatch.setitem(sys.modules, 'yfinance', types.SimpleNamespace(Ticker=Ticker))
    monkeypatch.setattr(collectors, 'yf_call', lambda fn, **k: fn())

    class FakeLake:
        def load(self, table, rows):
            self.rows = rows
            return len(rows)
    lk = FakeLake()
    with pytest.raises(RuntimeError, match='VIX6M'):
        collectors.h_index_prices({'start': '2026-11-02', 'end': '2026-11-27'}, 'k', lk, NOW)
    # VIX6M starts 2008-01-02 and Cboe's VIX1Y 2007-01-03: a window before that may come back empty for them
    assert collectors.h_index_prices({'start': '2005-01-03', 'end': '2006-06-30'}, 'k', lk, NOW) == 11 + 1  # + SET
    empty.clear()
    assert collectors.h_index_prices({'start': '2026-11-02', 'end': '2026-11-27'}, 'k', lk, NOW) == 12 + 3 + 4
    assert {r[0] for r in lk.rows} == set(collectors.INDEX_SYMBOLS) | {'VIX1Y', 'SET'}
    assert [r for r in lk.rows if r[0] == 'VIX1Y'][-1][1:3] == ('cboe:VIX1Y', '2026-11-27')
    assert [r for r in lk.rows if r[0] == 'SET'][-1][1:7] == ('cboe:SET', '2026-11-27') + (7250.0,) * 4


def test_index_spot_registry_is_consistent():
    import collectors
    import sqlparts
    assert {sym for sym, _ in sqlparts.INDEX_SPOT.values()} <= set(collectors.INDEX_SYMBOLS)
    assert set(sqlparts.INDEX_SPOT) | set(sqlparts.INDEX_SPOT_SKIP) == set(sqlparts.INDEX_TICKERS)
    assert set(sqlparts.INDEX_SPOT) - {'VIX'} == set(sqlparts.Q_PROXY)
    assert sqlparts.INDEX_SPOT['DJX'] == ('DJI', 100) and sqlparts.INDEX_SPOT['XEO'] == ('OEX', 1)


# --- Cboe market statistics (sources/cboe.py) ---

def test_cboe_parse_daily_and_csv():
    import pytest
    from collectors import parse_daily, parse_pc_csv
    doc = {'ratios': [{'name': 'TOTAL PUT/CALL RATIO', 'value': '0.91'},
                      {'name': 'SPX + SPXW + SPXO PUT/CALL RATIO', 'value': '1.20'},
                      {'name': 'XSP PUT/CALL RATIO', 'value': '1.02'}],
           'SUM OF ALL PRODUCTS': [{'name': 'VOLUME', 'call': 8045481, 'put': 7301253, 'total': 15346734},
                                   {'name': 'OPEN INTEREST', 'call': 411369197, 'put': 306760810, 'total': 718130007}],
           'SPX + SPXW + SPXO': [{'name': 'VOLUME', 'call': 2785890, 'put': 3339665, 'total': 6125555},
                                 {'name': 'OPEN INTEREST', 'call': 10891423, 'put': 14819310, 'total': 25710733}]}
    rows = {(r[1], r[2]): r for r in parse_daily('2026-12-04', doc, 'now')}
    assert rows[('SPX + SPXW + SPXO', 'VOLUME')][3:8] == (2785890, 3339665, 6125555, 1.2, 'daily_json')
    assert rows[('SPX + SPXW + SPXO', 'OPEN INTEREST')][6] is None
    assert rows[('SUM OF ALL PRODUCTS', 'VOLUME')][6] == 0.91
    assert rows[('XSP', 'VOLUME')][3:7] == (None, None, None, 1.02)
    with pytest.raises(ValueError):
        parse_daily('2026-12-04', {'ratios': []}, 'now')
    # spxpc/vixpc order: ratio, puts, calls, total; indexpc: a PRODUCT line, then DATE,CALL,PUT,TOTAL,P/C Ratio
    spx = 'Disclaimer text,,,,\nDate,SPX Put/Call Ratio,SPX Put Volume,SPX Call Volume,Total SPX Options Volume\n7/6/2010,1.91,446308,233843,680151\n'
    assert parse_pc_csv('spxpc', spx, 'now') == [('2010-07-06', 'SPX', 'VOLUME', 233843, 446308, 680151, 1.91, 'csv:spxpc', 'now')]
    idx = 'Disclaimer\n, PRODUCT:INDEX,,EXCHANGE: Cboe,\nDATE,CALL,PUT,TOTAL,P/C Ratio\n10/04/2019, 783827, 1180047, 1963874, 1.51\n'
    assert parse_pc_csv('indexpc', idx, 'now')[0][:7] == ('2019-10-04', 'INDEX OPTIONS', 'VOLUME', 783827, 1180047, 1963874, 1.51)
