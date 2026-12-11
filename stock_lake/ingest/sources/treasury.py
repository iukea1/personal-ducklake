"""Treasury par yield curve (XML feed)."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from .. import collectors

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


def parse_treasury(xml_bytes: bytes, year: int, now: str):
    rows = []
    for entry in ET.fromstring(xml_bytes).iter():
        if collectors.local(entry.tag) != 'ENTRY':
            continue
        fields = {collectors.local(el.tag): el.text.strip() for el in entry.iter() if el.text and not list(el)}
        value = next((v for k, v in fields.items() if k in ('NEW_DATE', 'DATE')), None)
        if not value:
            continue
        try:
            day = date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            try:
                day = datetime.strptime(value[:10], '%m/%d/%Y').date().isoformat()
            except ValueError:
                continue
        if day[:4] != str(year):
            continue
        for key, tenor in collectors.TREASURY_TENORS.items():
            raw = fields.get(key)
            if raw and raw not in ('N/A', '.', '-'):
                rows.append((day, 'par_nominal', tenor, float(raw), 'us_treasury', now))
    return rows


def h_treasury(p: dict[str, Any], key: str, lake: Lake, now: str):
    rows = []
    for year in range(int(p['start'][:4]), int(p['end'][:4]) + 1):
        r = collectors.http_get(collectors.TREASURY_XML, {'data': 'daily_treasury_yield_curve', 'field_tdr_date_value': str(year)})
        collectors.archive('treasury', f'{key}:{year}', {'year': year, 'xml': r.text})
        rows += [x for x in parse_treasury(r.content, year, now) if p['start'] <= x[0] <= p['end']]
    return lake.load('treasury_yields', rows)
