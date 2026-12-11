"""cik_lineage.py on a local lake: the 8-K12B + notice + identical-XBRL evidence, chains, overrides, incremental."""
import duckdb
import pytest

import cik_lineage as CL
from lake import Lake, fields

T1, T2 = '2026-11-01T12:00:00+00:00', '2026-11-07T12:00:00+00:00'
P1, S1, S2, NOISE, LISTED = '0000000001', '0000000002', '0000000004', '0000000003', '0000000005'


@pytest.fixture
def lake(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


def filing(cik, form, d, at=T1, n=1):
    return (cik, f'{cik}-{d[2:4]}-{n:06d}', form, d, None, None, None, at)


def facts(cik, year, n, start=0, filed=None):
    """n us-gaap USD facts for quarters of `year` (values that repeat across CIKs when start matches)."""
    filed = filed or f'{year + 1}-02-15'
    acc = f'{cik}-{filed[2:4]}-000099'
    return [(f'{cik}-{year}-{i}', cik, 'us-gaap', f'Concept{i}', 'USD', f'{year}-01-01', f'{year}-09-30', year, 'FY',
             1e7 + start + i, '10-K', filed, acc, None, T1) for i in range(n)]


def seed(lk):
    lk.load('issuer_ticker_map', [(S2, 'NEWCO', 'NEWCO HOLDINGS', T1), (LISTED, 'LST', 'LISTED CO', T1)])
    lk.load('sec_entities', [(P1, 'OLDCO INC', None, None, None, None, T1), (S1, 'NEWCO INC', None, None, None, None, T1),
                             (S2, 'NEWCO HOLDINGS', None, 'NEWCO', None, None, T1)])
    lk.load('sec_filings', [
        filing(P1, '10-K', '2015-03-01'), filing(P1, '25-NSE', '2020-01-03'),
        filing(S1, '8-K12B', '2020-01-02'), filing(S1, '10-K', '2021-02-15', n=2), filing(S1, '15-12B', '2022-06-01', n=3),
        filing(NOISE, '25-NSE', '2020-01-05'), filing(LISTED, '15-12G', '2020-01-06'),
        filing(S2, '8-K12B', '2022-06-01')])
    lk.load('financial_facts',
            facts(P1, 2019, 40) + facts(S1, 2019, 40, filed='2021-02-15')       # S1 repeats P1's 2019 numbers
            + facts(NOISE, 2019, 5) + facts(LISTED, 2019, 40)                  # too few / still listed
            + facts(S1, 2021, 35, start=500, filed='2022-02-15')
            + facts(S2, 2021, 35, start=500, filed='2023-02-15'))              # S2 repeats S1's 2021 numbers


def rows(lk):
    cols = ', '.join(c for c in fields('cik_lineage') if c not in ('derived_at', 'source_max_retrieved_at'))
    return sorted(lk.db.execute(f'SELECT {cols} FROM lake.cik_lineage').fetchall(), key=str)


def test_evidence_chain_and_override(lake, tmp_path):
    seed(lake)
    res = CL.run(lake, full=True, log=lambda m: None)
    assert res['written'] and res['mode'] == 'full'
    got = {(s, p): (h, via, str(vt), prim, st) for s, p, h, via, _, _, vt, prim, st, *_ in rows(lake)}
    assert got == {(S1, P1): (1, S1, '2020-01-01', True, 'active'),
                   (S2, S1): (1, S2, '2022-05-31', True, 'active'),
                   (S2, P1): (2, S1, '2020-01-01', True, 'active')}  # chain: P1 -> S1 -> S2
    assert lake.db.execute(f"SELECT symbols, facts_matched, notice_form FROM lake.cik_lineage "
                           f"WHERE successor_cik = '{S2}' AND predecessor_cik = '{S1}'").fetchone() == ('NEWCO', 35, '15-12B')

    ov = tmp_path / 'ov.csv'
    ov.write_text('successor_cik,predecessor_cik,succession_date,op,note\n4,2,,suppress,"test"\n')
    CL.build(lake.db, full=True, log=lambda m: None, overrides=CL.read_overrides(ov))
    assert CL.write(lake, log=lambda m: None, min_share=0)  # the guard would refuse 3 -> 2 rows
    got = {(s, p): (prim, st) for s, p, h, via, _, _, vt, prim, st, *_ in rows(lake)}
    assert got == {(S1, P1): (True, 'active'), (S2, S1): (False, 'suppressed')}

    ov.write_text('successor_cik,predecessor_cik,succession_date,op,note\n4,1,2022-06-01,add,"test add"\n')
    CL.build(lake.db, full=True, log=lambda m: None, overrides=CL.read_overrides(ov))
    assert CL.write(lake, log=lambda m: None, min_share=0)  # the guard would refuse 3 -> 2 rows
    got = {(s, p): (h, m, prim) for s, p, h, via, _, _, vt, prim, st, m, *_ in rows(lake)}
    # the add is S2's primary edge; the automatic S2 <- S1 edge stays, demoted
    assert got == {(S1, P1): (1, 'sec_succession', True), (S2, S1): (1, 'sec_succession', False),
                   (S2, P1): (1, 'override', True)}


def test_bad_override_line_raises(tmp_path):
    ov = tmp_path / 'ov.csv'
    ov.write_text('successor_cik,predecessor_cik,succession_date,op,note\n4,4,2022-06-01,add,x\n')
    with pytest.raises(ValueError):
        CL.read_overrides(ov)


def test_incremental_equals_full(lake):
    seed(lake)
    CL.run(lake, full=True, log=lambda m: None)
    # a new successor arrives later: Q (8-K12B 2024-03-01) replaces R, whose notice and facts arrived with it
    q, r = '0000000007', '0000000006'
    lake.load('sec_filings', [filing(q, '8-K12B', '2024-03-01', at=T2), filing(r, '15-12B', '2024-03-04', at=T2)])
    lake.load('financial_facts', facts(r, 2023, 31, start=900) + facts(q, 2023, 31, start=900, filed='2025-02-15'))
    res = CL.run(lake, log=lambda m: None)
    assert res['mode'] == 'incremental' and res['written']
    inc = rows(lake)
    assert (q, r) in {(x[0], x[1]) for x in inc}
    CL.run(lake, full=True, log=lambda m: None)
    assert inc == rows(lake)
