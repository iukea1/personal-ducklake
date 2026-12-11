"""ticker_history.resolve(): (ticker, date, name) -> issuer CIK, each strategy on a toy in-memory 'lake'."""
import json

import duckdb
import pytest

import ticker_history as T


def filings(cik, *years):
    return [(cik, '10-K', f'{y}-03-01') for y in years]


@pytest.fixture
def db():
    con = duckdb.connect(':memory:')
    con.execute("ATTACH ':memory:' AS lake")
    con.execute('CREATE SCHEMA lake.silver')
    con.execute('CREATE TABLE lake.ticker_history (symbol VARCHAR, valid_from DATE, valid_to DATE, current_symbol VARCHAR)')
    con.execute('CREATE TABLE lake.ticker_segments (symbol VARCHAR, valid_from DATE, valid_to DATE, issuer_cik VARCHAR, '
                'is_latest BOOLEAN)')
    con.execute('CREATE TABLE lake.security_master (symbol VARCHAR)')
    con.execute('CREATE TABLE lake.cik_lineage (successor_cik VARCHAR, predecessor_cik VARCHAR, hops INTEGER, '
                'valid_from DATE, valid_to DATE, is_primary BOOLEAN, status VARCHAR)')
    con.execute('CREATE TABLE lake.silver.issuer_ticker_map (issuer_cik VARCHAR, ticker VARCHAR, company_name VARCHAR)')
    con.execute('CREATE TABLE lake.silver.sec_entities (issuer_cik VARCHAR, name VARCHAR, former_names VARCHAR, '
                'tickers VARCHAR)')
    con.execute('CREATE TABLE lake.silver.sec_filings (issuer_cik VARCHAR, form VARCHAR, filing_date DATE)')
    # AAA: a lake symbol since 2016 (CIK 1); the same ticker belonged to Old Alpha (CIK 11) until 2005.
    con.execute("INSERT INTO lake.ticker_segments VALUES ('AAA', '2016-01-04', '2026-11-27', '1', true), "
                "('MTX', '2016-01-04', '2026-11-27', '9', true), ('KDX', '2016-01-04', '2026-11-27', '12', true)")
    con.execute("INSERT INTO lake.security_master VALUES ('AAA'), ('MTX'), ('KDX')")
    con.execute("INSERT INTO lake.ticker_history VALUES ('FBX', NULL, '2022-06-08', 'MTX'), ('MTX', '2022-06-09', NULL, 'MTX')")
    con.execute("INSERT INTO lake.silver.issuer_ticker_map VALUES ('2', 'BRK-B', 'BERKSHIRE'), ('40', 'DDD', 'DELTA NEW')")
    con.execute("INSERT INTO lake.cik_lineage VALUES ('40', '4', 1, '2000-01-01', '2018-12-31', true, 'active')")
    ents = [('1', 'ALPHA INC', None, None), ('11', 'OLD ALPHA CORP', None, None), ('2', 'BERKSHIRE', None, None),
            ('3', 'CHARLIE INC', None, 'CCC,CCD'), ('4', 'DELTA OLD INC', None, None), ('40', 'DELTA NEW INC', None, None),
            ('5', 'ECHO GLOBAL INC', json.dumps([{'name': 'ECHO CORP', 'from': '2001-01-01', 'to': '2012-09-28'}]), None),
            ('7', 'FOXTROT INC /CT/', None, None), ('8', 'FOXTROT INC /PA/', None, None),
            ('9', 'METRO INC', None, None), ('10', 'GOLF NUTRITION CO', None, None), ('12', 'KILO CO', None, None),
            ('13', 'HOTEL HOLDINGS INC', None, None), ('14', 'HOTEL SUPPLY CO', None, None)]
    con.executemany('INSERT INTO lake.silver.sec_entities VALUES (?, ?, ?, ?)', ents)
    rows = (filings('1', 2019, 2020, 2021) + filings('11', 2004, 2005) + filings('2', 2020) + filings('3', 2020)
            + filings('4', 2015) + filings('40', 2020) + filings('5', 2010, 2015) + filings('7', 2016)
            + filings('8', 2016, 2010) + filings('9', 2018) + filings('10', 2013) + filings('12', 2013, 2014)
            + filings('13', 2013) + filings('14', 2013))
    con.executemany('INSERT INTO lake.silver.sec_filings VALUES (?, ?, ?)', rows)
    yield con
    con.close()


def one(db, symbol, day, name=None):
    return T.resolve(db, [(symbol, day, name)])[0]


def test_lake_symbol_and_rename_chain(db):
    r = one(db, 'AAA', '2020-06-01', 'Alpha')
    assert (r['cik'], r['method'], r['confidence'], r['prices_symbol'], r['prices_via']) == \
        ('1', 'lake_symbol', 'high', 'AAA', 'symbol')
    r = one(db, 'FBX', '2018-05-01')  # renamed FBX -> MTX: prices and CIK under MTX
    assert (r['cik'], r['method'], r['chain_symbol'], r['prices_symbol']) == ('9', 'lake_symbol', 'MTX', 'MTX')


def test_reused_ticker_falls_through_to_the_name(db):
    r = one(db, 'AAA', '2005-06-01', 'Old Alpha Corporation')  # CIK 1 filed nothing near 2005
    assert (r['cik'], r['method'], r['matched_name']) == ('11', 'name', 'OLD ALPHA CORP')


def test_sec_ticker_map_and_entity_tickers(db):
    r = one(db, 'BRK.B', '2020-06-01')
    assert (r['cik'], r['method'], r['prices_symbol']) == ('2', 'sec_ticker_map', None)
    r = one(db, 'CCD', '2020-06-01', 'Charlie, Inc.')
    assert (r['cik'], r['method'], r['confidence']) == ('3', 'sec_entity_tickers', 'high')  # the name agrees


def test_cik_lineage_gives_the_issuer_on_that_date(db):
    r = one(db, 'DDD', '2015-06-01')
    assert (r['cik'], r['via_cik'], r['method']) == ('4', '40', 'cik_lineage')
    r = one(db, 'DDD', '2020-06-01')
    assert (r['cik'], r['method']) == ('40', 'sec_ticker_map')


def test_former_name_only_while_in_use(db):
    assert one(db, 'ECH', '2010-06-01', 'Echo Corp.')['cik'] == '5'
    r = one(db, 'ECH', '2015-06-01', 'Echo Corp.')  # renamed 2012: another company could be 'Echo' by then
    assert r['cik'] is None and r['method'] is None


def test_ambiguous_tie_is_never_guessed(db):
    r = one(db, 'FOX', '2016-06-01', 'Foxtrot')  # FOXTROT INC /CT/ and /PA/ both filed in 2016
    assert r['cik'] is None and r['note'] == 'ambiguous: name 2 CIKs'
    assert one(db, 'FOX', '2010-06-01', 'Foxtrot')['cik'] == '8'  # only /PA/ filed in 2010


def test_name_prefix_and_its_limits(db):
    r = one(db, 'GLF', '2013-06-01', 'Golf')
    assert (r['cik'], r['method'], r['confidence']) == ('10', 'name_prefix', 'medium')
    assert one(db, 'HTL', '2013-06-01', 'Hotel Holdings')['cik'] == '13'  # exact after normalizing
    assert one(db, 'HTL', '2013-06-01', 'Hotel Group Holdings')['cik'] is None  # no exact, no prefix
    assert one(db, 'HTX', '2013-06-01', 'Hotel Holdings Corp')['cik'] == '13'


def test_prices_symbol_by_cik_only_before_the_lake_symbol(db):
    r = one(db, 'KO1', '2014-06-01', 'Kilo')  # an old ticker of CIK 12, now KDX in the lake (bars from 2016)
    assert (r['cik'], r['prices_symbol'], r['prices_via']) == ('12', 'KDX', 'cik')


def test_pre_edgar_and_batch_order(db):
    db.execute("INSERT INTO lake.silver.sec_filings VALUES ('1', '10-Q', current_date - 30)")
    out = T.resolve(db, [('AAA', '1980-01-02', 'Alpha'), ('AAA', None, None), ('ZZZ', '2020-01-01', None)])
    assert [r['qid'] for r in out] == [0, 1, 2]
    assert out[0]['cik'] is None and out[2]['cik'] is None
    assert (out[1]['cik'], out[1]['method']) == ('1', 'lake_symbol')  # NULL day = today: the latest segment


def test_ticker_of_another_company_then_yields_to_the_name(db):
    db.execute("INSERT INTO lake.silver.issuer_ticker_map VALUES ('20', 'SNX', 'SUNNY LP')")
    db.executemany('INSERT INTO lake.silver.sec_entities VALUES (?, ?, ?, ?)', [
        ('20', 'SUNNY LP', json.dumps([{'name': 'SUSSER PARTNERS LP', 'from': '2010-01-01', 'to': '2014-10-01'}]), None),
        ('21', 'SUNNY INC', None, None)])
    db.executemany('INSERT INTO lake.silver.sec_filings VALUES (?, ?, ?)', filings('20', 2012, 2016) + filings('21', 2012))
    r = one(db, 'SNX', '2012-06-01', 'Sunny')  # SNX was Susser's then; Sunny Inc is the only 'Sunny' filing
    assert (r['cik'], r['method']) == ('21', 'name') and 'sec_ticker_map gave CIK 20' in r['note']
    r = one(db, 'SNX', '2016-06-01', 'Sunny')
    assert (r['cik'], r['method'], r['confidence']) == ('20', 'sec_ticker_map', 'high')
