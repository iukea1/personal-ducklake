"""Ken French Data Library (Dartmouth): daily Fama-French factor returns (bronze lake.factor_returns, one row per
dataset, factor and trade_date).

One stage, `ff_factors` (source group `french`): each job fetches the two daily zips in FF_FILES (5 factors 2x3 from
1963-07-01, momentum from 1926-11-03), parses both, then loads the whole history (~122k rows) in one upsert on the key.
French revises history with each CRSP vintage, so every run replaces every row; the weekly job runs it.
Values are stored as received: percent per day ('-0.67' = -0.67 %), French's column names ('Mkt-RF', 'SMB', ...,
'Mom'), the missing-value markers -99.99 / -999 kept (silver rejects them). The data lag ~2 months behind CRSP:
the file of 2026-12-06 ends 2026-09-30 ('created by using the 202609 CRSP database').
Requests carry http_get's generic User-Agent; 2 requests a run.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date
from typing import TYPE_CHECKING, Any

from .. import collectors

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

FRENCH_URL = 'https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{}_CSV.zip'
# dataset (the CSV inside the zip, without .csv) -> the factor columns its header must have, in order
FF_FILES = {
    'F-F_Research_Data_5_Factors_2x3_daily': ('Mkt-RF', 'SMB', 'HML', 'RMW', 'CMA', 'RF'),
    'F-F_Momentum_Factor_daily': ('Mom',),
}
FRENCH_PAUSE = 1.0  # seconds after each request (no published limit; stay polite)
_VINTAGE = re.compile(r'created by using the (\d{6}) CRSP database')


def zip_text(dataset: str, blob: bytes):
    """The CSV text of a French zip: its single member <dataset>.csv (case-insensitive). Raises otherwise."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = [n for n in z.namelist() if n.lower() == f'{dataset.lower()}.csv']
        if len(names) != 1:
            raise ValueError(f'{dataset}: expected {dataset}.csv in the zip, got {z.namelist()[:5]}')
        return z.read(names[0]).decode('latin-1')


def parse_french_csv(dataset: str, text: str, now: str):
    """A French daily CSV (description lines, a header ',<factor>,...', 'YYYYMMDD, v, ...' rows in percent, a blank
    line and a copyright line) -> factor_returns rows (dataset, factor, trade_date, return_pct, crsp_vintage,
    retrieved_at), one per date and factor. Reads the first data block only. Raises when the header is not
    FF_FILES[dataset], a row has the wrong width or a non-numeric value, or there are no rows: a layout change must
    fail the job before anything loads."""
    want = FF_FILES[dataset]
    m = _VINTAGE.search(text)
    vintage = m.group(1) if m else None
    header, rows = None, []
    for rec in csv.reader(io.StringIO(text.lstrip('﻿'))):
        cells = [c.strip() for c in rec]
        if header is None:
            if len(cells) > 1 and cells[0] == '' and any(cells[1:]):
                header = tuple(cells[1:])
                if header != want:
                    raise ValueError(f'{dataset}: header {header}, expected {want}')
            continue
        if not cells or not cells[0]:
            if rows:  # end of the daily block (a monthly file would start its annual block after this)
                break
            continue
        if not re.fullmatch(r'\d{8}', cells[0]):
            if rows:
                break
            raise ValueError(f'{dataset}: unexpected line after the header: {rec[:3]}')
        if len(cells) != len(want) + 1:
            raise ValueError(f'{dataset} {cells[0]}: {len(cells) - 1} values, expected {len(want)}')
        day = date(int(cells[0][:4]), int(cells[0][4:6]), int(cells[0][6:])).isoformat()
        rows += [(dataset, f, day, float(v), vintage, now) for f, v in zip(want, cells[1:])]
    if header is None:
        raise ValueError(f'{dataset}: no header line')
    if not rows:
        raise ValueError(f'{dataset}: no rows')
    return rows


def h_ff_factors(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Both FF_FILES zips (one request each), parsed before anything loads, then the whole history in one upsert."""
    rows, raw = [], {}
    for dataset in FF_FILES:
        blob = collectors.http_get(FRENCH_URL.format(dataset), pause=FRENCH_PAUSE).content
        raw[dataset] = zip_text(dataset, blob)
        rows += parse_french_csv(dataset, raw[dataset], now)
    collectors.archive('ff_factors', key, raw)
    return lake.load('factor_returns', rows)
