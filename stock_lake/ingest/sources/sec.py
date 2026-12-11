"""SEC EDGAR per-CIK stages: ticker map, submissions (+ 8-K item codes), XBRL company facts, Form 4/5 insider filings
(+ reporting owners)."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any

from .. import collectors

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake


def normalize_companyfacts(cik: str, body: dict[str, Any], now: str):
    rows = []
    for taxonomy, concepts in (body.get('facts') or {}).items():
        for concept, definition in concepts.items():
            for unit, facts in (definition.get('units') or {}).items():
                for item in facts:
                    if item.get('val') is None or not item.get('end'):
                        continue
                    key = (cik, taxonomy, concept, unit, item.get('start'), item['end'], item.get('accn'), item.get('frame'))
                    rows.append((hashlib.sha256(json.dumps(key).encode()).hexdigest(), cik, taxonomy, concept, unit,
                                 item.get('start'), item['end'], item.get('fy'), item.get('fp') or None, item['val'],
                                 item.get('form'), item.get('filed'), item.get('accn'), item.get('frame') or '', now))
    return rows


def normalize_submissions(cik: str, body: dict[str, Any], now: str):
    recent = (body.get('filings') or {}).get('recent') or {}
    n = len(recent.get('accessionNumber') or [])
    col = lambda k: recent.get(k) or [None] * n
    rows = []
    for acc, form, filed, report, accepted, doc in zip(col('accessionNumber'), col('form'), col('filingDate'),
                                                      col('reportDate'), col('acceptanceDateTime'), col('primaryDocument')):
        if not acc:
            continue
        url = f'{collectors.SEC_ARCHIVES}/{int(cik)}/{acc.replace("-", "")}/{doc}' if doc else None
        rows.append((cik, acc, form, filed, report or None, accepted or None, url, now))
    return rows


def normalize_submission_items(cik: str, body: dict[str, Any], now: str):
    """Submissions JSON -> sec_filing_items rows: (cik, accession, form, items) for filings with 8-K item codes."""
    recent = (body.get('filings') or {}).get('recent') or {}
    n = len(recent.get('accessionNumber') or [])
    col = lambda k: recent.get(k) or [None] * n
    return [(cik, acc, form, items.strip(), now) for acc, form, items in zip(col('accessionNumber'), col('form'), col('items'))
            if acc and items and items.strip()]


def _xmlval(element: ET.Element, path: str):
    found = element.find(path)
    return found.text.strip() if found is not None and found.text else None


def parse_ownership_xml(xml_bytes: bytes, cik: str, accession: str, now: str):
    """Form 4/5 ownership XML -> transactions. Multi-owner filings use the first owner."""
    root = ET.fromstring(xml_bytes)
    if collectors.local(root.tag) != 'OWNERSHIPDOCUMENT':
        return []
    owners = [v for n in root.findall('.//reportingOwnerId') if (v := _xmlval(n, 'rptOwnerCik'))]
    issuer = _xmlval(root, './/issuer/issuerCik') or cik
    rows = []
    for kind, path in (('non_derivative', './/nonDerivativeTransaction'), ('derivative', './/derivativeTransaction')):
        for i, tx in enumerate(root.findall(path)):
            tx_date = _xmlval(tx, './/transactionDate/value')
            if tx_date:
                rows.append((issuer, accession, kind, i, owners[0] if owners else None, tx_date,
                             _xmlval(tx, './/transactionCoding/transactionCode'),
                             _xmlval(tx, './/transactionShares/value'),
                             _xmlval(tx, './/transactionPricePerShare/value'),
                             _xmlval(tx, './/transactionAcquiredDisposedCode/value'),
                             _xmlval(tx, './/directOrIndirectOwnership/value'), now))
    return rows


def _xmlflag(element: ET.Element, path: str):
    """XML boolean ('1', 'true', '0', 'false') -> bool; None when absent or unreadable."""
    text = (_xmlval(element, path) or '').lower()
    return {'1': True, 'true': True, '0': False, 'false': False}.get(text)


def parse_ownership_owners(xml_bytes: bytes, cik: str, accession: str, now: str):
    """Form 3/4/5 ownership XML -> insider_owners rows: every reporting owner with its role flags and title, and the
    filing's Rule 10b5-1 box (aff10b5One, on forms since 2023-04; None when absent)."""
    root = ET.fromstring(xml_bytes)
    if collectors.local(root.tag) != 'OWNERSHIPDOCUMENT':
        return []
    issuer = collectors.cik10(_xmlval(root, './/issuer/issuerCik') or cik)
    plan = _xmlflag(root, 'aff10b5One')
    rows, seen = [], set()
    for i, owner in enumerate(root.findall('.//reportingOwner')):
        owner_cik = _xmlval(owner, './/reportingOwnerId/rptOwnerCik')
        if not owner_cik or owner_cik in seen:
            continue
        seen.add(owner_cik)
        rel = owner.find('.//reportingOwnerRelationship')
        flag = lambda tag: bool(_xmlflag(rel, tag)) if rel is not None else False
        rows.append((issuer, accession, owner_cik, i, _xmlval(owner, './/reportingOwnerId/rptOwnerName'),
                     flag('isDirector'), flag('isOfficer'), flag('isTenPercentOwner'), flag('isOther'),
                     _xmlval(rel, 'officerTitle') if rel is not None else None,
                     _xmlval(rel, 'otherText') if rel is not None else None, plan, now))
    return rows


def h_sec_tickers(p: dict[str, Any], key: str, lake: Lake, now: str):
    body = collectors.sec('https://www.sec.gov/files/company_tickers.json').json()
    collectors.archive('sec_tickers', key, body)
    values = body.values() if isinstance(body, dict) else body
    return lake.load('issuer_ticker_map', [(collectors.cik10(x['cik_str']), x['ticker'].upper(), x.get('title'), now)
                                           for x in values if x.get('cik_str') is not None and x.get('ticker')])


def h_sec_financials(p: dict[str, Any], key: str, lake: Lake, now: str):
    cik = collectors.cik10(p['cik'])
    body = collectors.sec(f'{collectors.SEC_DATA}/api/xbrl/companyfacts/CIK{cik}.json').json()
    collectors.archive('sec_financials', key, body)
    return lake.load('financial_facts', normalize_companyfacts(cik, body, now))


def h_sec_filings(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Recent submissions plus every historical shard; the recent block alone is not full history."""
    cik = collectors.cik10(p['cik'])
    body = collectors.sec(f'{collectors.SEC_DATA}/submissions/CIK{cik}.json').json()
    collectors.archive('sec_filings', key, body)
    rows, items = normalize_submissions(cik, body, now), normalize_submission_items(cik, body, now)
    for shard in (body.get('filings') or {}).get('files') or []:
        if shard.get('name'):
            history = collectors.sec(f"{collectors.SEC_DATA}/submissions/{shard['name']}").json()
            collectors.archive('sec_filing_shards', f"{key}:{shard['name']}", history)
            rows += normalize_submissions(cik, {'filings': {'recent': history}}, now)
            items += normalize_submission_items(cik, {'filings': {'recent': history}}, now)
    return lake.load('sec_filings', rows) + lake.load('sec_filing_items', items)


def h_insider_filings(p: dict[str, Any], key: str, lake: Lake, now: str):
    """Form 4/5 XML for filings already in lake.sec_filings. Run sec_filings first."""
    cik = collectors.cik10(p['cik'])
    fresh = lake.db.execute('SELECT max(retrieved_at)::DATE FROM lake.sec_filings WHERE issuer_cik = ?', [cik]).fetchone()[0]
    if fresh is None or str(fresh) < p['end']:
        # Fail (no coverage) rather than mark a window covered from a stale filing list.
        raise RuntimeError(f"sec_filings for {cik} is older than {p['end']}; run sec_filings for this CIK first")
    accessions = [r[0] for r in lake.db.execute(
        f"""SELECT accession_number FROM lake.sec_filings WHERE issuer_cik = ?
            AND form IN ({','.join('?' * len(collectors.INSIDER_FORMS))}) AND filing_date BETWEEN ? AND ?""",
        [cik, *collectors.INSIDER_FORMS, p['start'], p['end']]).fetchall()]
    rows, owners = [], []
    for acc in accessions:
        folder = f'{collectors.SEC_ARCHIVES}/{int(cik)}/{acc.replace("-", "")}'
        listing = collectors.sec(folder + '/index.json').json()
        collectors.archive('insider_index', f'{key}:{acc}', listing)
        names = [x['name'] for x in (listing.get('directory') or {}).get('item') or []
                 if x.get('name', '').lower().endswith('.xml')
                 and not x['name'].lower().startswith(('filingsummary', 'r'))]
        for name in names:
            raw = collectors.sec(f'{folder}/{name}').content
            try:
                parsed = parse_ownership_xml(raw, cik, acc, now)
            except ET.ParseError:
                continue
            if parsed:
                collectors.archive('insider_xml', f'{key}:{acc}:{name}', {'url': f'{folder}/{name}', 'xml': raw.decode('utf-8', 'replace')})
                rows += parsed
                owners += parse_ownership_owners(raw, cik, acc, now)
                break
    return lake.load('insider_transactions', rows) + lake.load('insider_owners', owners)
