"""Stage ff_factors (Ken French daily factors, sources/french.py): parser, handler, silver rules, gold pivot.
Fixtures are the real zips cut to a few rows (2026-12-06 files: 1963-07-01..03 and 2026-09-28..30, momentum also
1926-11-03/04)."""
import io
import types
import zipfile
from pathlib import Path

import duckdb
import pytest

import collectors
from lake import Lake

FIX = Path(__file__).resolve().parents[1] / 'fixtures'
NOW = '2026-12-06T15:00:00+00:00'
FF5, MOM = 'F-F_Research_Data_5_Factors_2x3_daily', 'F-F_Momentum_Factor_daily'


def blob(dataset):
    return (FIX / f'{dataset}_CSV.zip').read_bytes()


def text(dataset):
    return collectors.zip_text(dataset, blob(dataset))


def rezip(dataset, body):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr(f'{dataset}.csv', body)
    return out.getvalue()


def test_parse_five_factors_as_received():
    rows = collectors.parse_french_csv(FF5, text(FF5), NOW)
    assert len(rows) == 6 * 6
    by = {(r[1], r[2]): r for r in rows}
    assert by[('Mkt-RF', '1963-07-01')] == (FF5, 'Mkt-RF', '1963-07-01', -0.67, '202609', NOW)
    assert by[('HML', '2026-09-30')][3] == -0.88 and by[('RF', '2026-09-30')][3] == 0.01
    assert {r[1] for r in rows} == {'Mkt-RF', 'SMB', 'HML', 'RMW', 'CMA', 'RF'}


def test_parse_momentum_and_layout_changes_fail():
    rows = collectors.parse_french_csv(MOM, text(MOM), NOW)
    assert [(r[2], r[3]) for r in rows][:2] == [('1926-11-03', 0.55), ('1926-11-04', -0.51)]
    assert len(rows) == 6 and {r[1] for r in rows} == {'Mom'} and rows[0][4] == '202609'
    t = text(FF5)
    with pytest.raises(ValueError, match='header'):
        collectors.parse_french_csv(FF5, t.replace(',RMW,CMA,RF', ',RMW,CMA,RF,XYZ'), NOW)
    with pytest.raises(ValueError, match='values'):
        collectors.parse_french_csv(FF5, t.replace('0.19,    0.01', '0.19'), NOW)
    with pytest.raises(ValueError):  # a non-numeric value
        collectors.parse_french_csv(FF5, t.replace('-0.67', 'n/a'), NOW)
    with pytest.raises(ValueError, match='no header'):
        collectors.parse_french_csv(MOM, 'moved\r\n', NOW)
    with pytest.raises(ValueError, match='expected'):
        collectors.zip_text(FF5, rezip('other', 'x'))


@pytest.fixture
def lake(tmp_path):
    try:
        lk = Lake(tmp_path / 'lake')
    except duckdb.Error as exc:
        pytest.skip(f'ducklake unavailable: {exc}')
    yield lk
    lk.close()


def test_handler_loads_silver_and_gold(monkeypatch, lake):
    files = {collectors.FRENCH_URL.format(d): blob(d) for d in collectors.FF_FILES}
    # A missing momentum value as French marks it: kept in bronze, left out of silver, NULL in gold.
    files[collectors.FRENCH_URL.format(MOM)] = rezip(MOM, text(MOM).replace('20260929,  -0.31', '20260929,-99.99'))
    monkeypatch.setattr(collectors, 'http_get', lambda url, **k: types.SimpleNamespace(content=files[url]))
    monkeypatch.setattr(collectors, 'archive', lambda *a, **k: None)
    assert collectors.h_ff_factors({}, 'ff_factors:2026-12-06', lake, NOW) == 36 + 6
    assert collectors.h_ff_factors({}, 'ff_factors:2026-12-06', lake, NOW) == 42  # a rerun upserts the same keys
    q = lambda sql: lake.db.execute(sql).fetchall()  # noqa: E731
    assert q('SELECT count(*) FROM lake.factor_returns') == [(42,)]
    assert q("SELECT count(*) FROM lake.silver.factor_returns WHERE factor = 'mom'") == [(5,)]
    assert q("SELECT DISTINCT factor FROM lake.silver.factor_returns ORDER BY 1") == [
        ('cma',), ('hml',), ('mkt_rf',), ('mom',), ('rf',), ('rmw',), ('smb',)]
    lake.sync_views()
    got = q("SELECT trade_date::VARCHAR, mkt_rf, smb, hml, rmw, cma, rf, mom, crsp_vintage "
            "FROM lake.factor_returns_daily ORDER BY 1")
    assert len(got) == 8  # 1926-11-03/04: momentum only
    assert got[0] == ('1926-11-03', None, None, None, None, None, None, 0.0055, '202609')
    by = {r[0]: r for r in got}
    assert by['1963-07-01'][1:8] == (-0.0067, 0.0, -0.0033, -0.0001, 0.0016, 0.0001, -0.0023)
    assert by['2026-09-29'][1] == -0.0021 and by['2026-09-29'][7] is None
