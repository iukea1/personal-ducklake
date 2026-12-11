"""Bulk sources: one download replaces thousands of per-company requests.

- sec_bulk_financials: SEC nightly companyfacts.zip -> financial_facts (all XBRL filers)
- sec_bulk_filings:    SEC nightly submissions.zip  -> sec_filings + sec_filing_items (every entity, incl. history
                       shards; items = 8-K item codes)
- sec_entities:        SEC nightly submissions.zip  -> sec_entities (name, former names, tickers per CIK)
- insider_bulk:        SEC quarterly Form 345 data sets -> insider_transactions + insider_owners (roles, 10b5-1)

Each zip is downloaded once per host (a lock file coordinates workers) and kept in data/cache as
the raw archive. The SEC zips are split into `parts` jobs by a stable hash of the CIK, so several
workers can load them in parallel and each job stays well inside its lease.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import time
import zipfile
import zlib
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import apilog
from .collectors import (ROOT, SEC_BLOCK_SECONDS, RateLimited, back_off, cik10, classify, jitter,
                        normalize_companyfacts, normalize_submissions, requests, sec_headers, wait_cooldown)
from .sources.sec import normalize_submission_items

if TYPE_CHECKING:
    from stock_lake.core.lake import Lake

CACHE = ROOT / 'cache'
COMPANYFACTS_ZIP = 'https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip'
SUBMISSIONS_ZIP = 'https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip'
FORM345_PAGE = 'https://www.sec.gov/data-research/sec-markets-data/insider-transactions-data-sets'
FLUSH_ROWS = int(os.getenv('BULK_FLUSH_ROWS', '50000'))  # rows per lake commit; bounds worker memory
LOCK_STALE_SECONDS = 1800


def in_part(cik: str, part: int, parts: int):
    return zlib.crc32(cik.encode()) % parts == part


def download(url: str, dest: Path, attempts: int = 8):
    """Fetch url to dest once per host. Other workers wait for the owner's download."""
    if dest.exists():
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    lock = dest.with_name(dest.name + '.lock')
    try:
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL))
    except FileExistsError:
        waited = time.time()
        while not dest.exists():
            try:
                stale = time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS
            except FileNotFoundError:
                return download(url, dest, attempts)  # owner gave up; take over
            if stale:
                lock.unlink(missing_ok=True)
                return download(url, dest, attempts)
            if time.time() - waited > 1500:
                raise RateLimited('sec', 120)  # defer; still downloading elsewhere
            time.sleep(10)
        return dest
    try:
        for i in range(attempts):
            wait_cooldown('sec')
            t0 = time.monotonic()
            with requests.get(url, headers=sec_headers(), stream=True, timeout=300) as r:
                outcome = classify(r, 'sec')
                if outcome != 'ok':  # a success is logged once the body is on disk
                    apilog.record(url, None, t0, r, outcome, attempt=i, bulk=True)
                if outcome == 'rate_limit':
                    back_off(r, 'sec', jitter(i, 5, 300), ' on bulk download')
                    continue
                if outcome == 'server_error':  # any 5xx
                    time.sleep(jitter(i, 5, 120))
                    continue
                r.raise_for_status()
                part = dest.with_name(dest.name + '.part')
                with open(part, 'wb') as f:
                    for k, chunk in enumerate(r.iter_content(1 << 20)):
                        f.write(chunk)
                        if k % 64 == 0:
                            os.utime(lock)  # heartbeat so waiters don't treat us as stale
                part.replace(dest)
                apilog.record(url, None, t0, r, attempt=i, bulk=True, bytes=apilog.file_size(dest))
                return dest
        apilog.gave_up('sec', SEC_BLOCK_SECONDS, apilog.endpoint(url))
        raise RateLimited('sec', SEC_BLOCK_SECONDS)
    finally:
        lock.unlink(missing_ok=True)


BULK_KIND = {'sec_bulk_financials': 'companyfacts', 'sec_bulk_filings': 'submissions', 'sec_entities': 'submissions'}


def prune_cache(referenced: Collection[tuple[str, str]], cache: Path | None = None):
    """Delete superseded nightly SEC zips and abandoned partial downloads.

    Keeps the newest zip of each kind (the raw archive) and any (kind, as_of) still referenced by
    queued jobs. Returns the deleted file names."""
    folder = (cache or CACHE) / 'sec'
    if not folder.exists():
        return []
    dated = [(f, f.stem[:-11], f.stem[-10:]) for f in folder.glob('*-????-??-??.zip')]
    newest = {}
    for _, kind, as_of in dated:
        newest[kind] = max(newest.get(kind, ''), as_of)
    removed = []
    for f, kind, as_of in dated:
        if as_of < newest[kind] and (kind, as_of) not in referenced:
            f.unlink(missing_ok=True)
            removed.append(f.name)
    for f in folder.glob('*.part'):
        lock = f.with_name(f.name[:-len('.part')] + '.lock')
        if not lock.exists() and time.time() - f.stat().st_mtime > LOCK_STALE_SECONDS:
            f.unlink(missing_ok=True)
            removed.append(f.name)
    return removed


class Loader:
    """Accumulate rows and commit every FLUSH_ROWS, so huge jobs stay memory-bounded.

    Bulk jobs first delete everything they own (delete_where_in), so every flush is a pure
    append: no per-flush scan of the whole table for existing keys, and appends from parallel
    shards don't conflict with each other."""
    def __init__(self, lake: Lake, table: str, append: bool = True):
        self.lake, self.table, self.append, self.rows, self.n = lake, table, append, [], 0

    def add(self, rows: list[Any]):
        self.rows += rows
        if len(self.rows) >= FLUSH_ROWS:
            self.flush()

    def flush(self):
        if self.rows:
            self.n += self.lake.load(self.table, self.rows, append=self.append)
            self.rows = []
        return self.n


def h_sec_bulk_financials(p: dict[str, Any], key: str, lake: Lake, now: str):
    path = download(COMPANYFACTS_ZIP, CACHE / 'sec' / f"companyfacts-{p['as_of']}.zip")
    with zipfile.ZipFile(path) as z:
        mine = [(m[1], name) for name in z.namelist()
                if (m := re.fullmatch(r'CIK(\d{10})\.json', name)) and in_part(m[1], p['part'], p['parts'])]
        lake.delete_where_in('financial_facts', 'issuer_cik', [cik for cik, _ in mine])  # replace this shard
        out = Loader(lake, 'financial_facts')
        for cik, name in mine:
            out.add(normalize_companyfacts(cik, json.loads(z.read(name)), now))
    return out.flush()


def h_sec_bulk_filings(p: dict[str, Any], key: str, lake: Lake, now: str):
    path = download(SUBMISSIONS_ZIP, CACHE / 'sec' / f"submissions-{p['as_of']}.zip")
    with zipfile.ZipFile(path) as z:
        mine = [(m[1], m[2], name) for name in z.namelist()
                if (m := re.fullmatch(r'CIK(\d{10})(-submissions-\d+)?\.json', name))
                and in_part(m[1], p['part'], p['parts'])]
        for table in ('sec_filings', 'sec_filing_items'):  # replace this shard
            lake.delete_where_in(table, 'issuer_cik', [cik for cik, _, _ in mine])
        by_cik = {}
        for cik, shard, name in mine:
            by_cik.setdefault(cik, []).append((shard, name))
        out, items = Loader(lake, 'sec_filings'), Loader(lake, 'sec_filing_items')
        for cik, files in sorted(by_cik.items()):
            rows, item_rows = [], []  # one add per CIK: main + history files land in one flush and dedupe there
            for shard, name in files:
                body = json.loads(z.read(name))
                # Main file has filings.recent; history shards are the 'recent' block on their own.
                body = body if not shard else {'filings': {'recent': body}}
                rows += normalize_submissions(cik, body, now)
                item_rows += normalize_submission_items(cik, body, now)
            out.add(rows)
            items.add(item_rows)
    return out.flush() + items.flush()


def entity_row(cik: str, body: dict[str, Any], now: str):
    """Main submissions file -> sec_entities row. Former-name dates are trimmed to YYYY-MM-DD."""
    former = [{'name': f.get('name'), 'from': (f.get('from') or '')[:10] or None, 'to': (f.get('to') or '')[:10] or None}
              for f in body.get('formerNames') or [] if f.get('name')]
    text = lambda xs: ','.join(str(x or '') for x in xs or []) or None  # keep positions: exchanges[i] is tickers[i]'s
    return (cik, body.get('name'), json.dumps(former) if former else None, text(body.get('tickers')),
            text(body.get('exchanges')), body.get('sic') or None, now)


def h_sec_entities(p: dict[str, Any], key: str, lake: Lake, now: str):
    path = download(SUBMISSIONS_ZIP, CACHE / 'sec' / f"submissions-{p['as_of']}.zip")
    with zipfile.ZipFile(path) as z:  # main files only: the -submissions-N shards hold just older filings
        mine = [(m[1], name) for name in z.namelist()
                if (m := re.fullmatch(r'CIK(\d{10})\.json', name)) and in_part(m[1], p['part'], p['parts'])]
        lake.delete_where_in('sec_entities', 'issuer_cik', [cik for cik, _ in mine])  # replace this shard
        out = Loader(lake, 'sec_entities')
        for cik, name in mine:
            out.add([entity_row(cik, json.loads(z.read(name)), now)])
    return out.flush()


def tsv(z: zipfile.ZipFile, member: str):
    with z.open(member) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding='utf-8', errors='replace'),
                                  delimiter='\t', quoting=csv.QUOTE_NONE)


def sec_date(text: str | None):
    """Form 345 data sets use DD-MON-YYYY."""
    try:
        return datetime.strptime(text.strip(), '%d-%b-%Y').date().isoformat() if text and text.strip() else None
    except ValueError:
        return None


def form345_rows(z: zipfile.ZipFile, now: str):
    """Form 345 data set zip -> insider_transactions rows, matching parse_ownership_xml's shape."""
    issuer = {r['ACCESSION_NUMBER']: r['ISSUERCIK'] for r in tsv(z, 'SUBMISSION.tsv') if r.get('ISSUERCIK')}
    owner = {}
    for r in tsv(z, 'REPORTINGOWNER.tsv'):  # multi-owner filings: first owner, like the XML parser
        owner.setdefault(r['ACCESSION_NUMBER'], r.get('RPTOWNERCIK') or None)
    v = lambda x: (x or '').strip() or None
    rows = []
    for kind, member, sk in (('non_derivative', 'NONDERIV_TRANS.tsv', 'NONDERIV_TRANS_SK'),
                             ('derivative', 'DERIV_TRANS.tsv', 'DERIV_TRANS_SK')):
        by_acc = {}
        for r in tsv(z, member):
            by_acc.setdefault(r['ACCESSION_NUMBER'], []).append(r)
        for acc, txs in by_acc.items():
            if acc not in issuer:
                continue
            # Surrogate keys follow document order, so their rank is the transaction index.
            for i, r in enumerate(sorted(txs, key=lambda r: int(r[sk] or 0))):
                tx_date = sec_date(r.get('TRANS_DATE'))
                if tx_date:
                    rows.append((cik10(issuer[acc]), acc, kind, i, owner.get(acc), tx_date, v(r.get('TRANS_CODE')),
                                 v(r.get('TRANS_SHARES')), v(r.get('TRANS_PRICEPERSHARE')),
                                 v(r.get('TRANS_ACQUIRED_DISP_CD')), v(r.get('DIRECT_INDIRECT_OWNERSHIP')), now))
    return rows


def form345_owners(z: zipfile.ZipFile, now: str):
    """Form 345 data set zip -> insider_owners rows, matching parse_ownership_owners' shape: every reporting owner of
    every filing in SUBMISSION.tsv, its RPTOWNER_RELATIONSHIP list ('Director,Officer') as flags, RPTOWNER_TITLE,
    RPTOWNER_TXT and the filing's AFF10B5ONE (a SUBMISSION column in the 2023 sets on; None when absent or empty)."""
    plan = {'true': True, '1': True, 'false': False, '0': False}
    issuer = {r['ACCESSION_NUMBER']: (r['ISSUERCIK'], plan.get((r.get('AFF10B5ONE') or '').strip().lower()))
              for r in tsv(z, 'SUBMISSION.tsv') if r.get('ISSUERCIK')}
    v = lambda x: (x or '').strip() or None
    rows, seen, index = [], set(), {}
    for r in tsv(z, 'REPORTINGOWNER.tsv'):  # file order = filing order; the first owner is insider_transactions'
        acc, owner = r['ACCESSION_NUMBER'], v(r.get('RPTOWNERCIK'))
        if acc not in issuer or not owner or (acc, owner) in seen:
            continue
        seen.add((acc, owner))
        i = index[acc] = index.get(acc, -1) + 1
        rel = {x.strip().lower() for x in (r.get('RPTOWNER_RELATIONSHIP') or '').split(',')}
        rows.append((cik10(issuer[acc][0]), acc, owner, i, v(r.get('RPTOWNERNAME')), 'director' in rel,
                     'officer' in rel, 'tenpercentowner' in rel, 'other' in rel, v(r.get('RPTOWNER_TITLE')),
                     v(r.get('RPTOWNER_TXT')), issuer[acc][1], now))
    return rows


def h_insider_bulk(p: dict[str, Any], key: str, lake: Lake, now: str):
    path = download(p['url'], CACHE / 'form345' / p['url'].rsplit('/', 1)[-1])
    with zipfile.ZipFile(path) as z:
        rows, owners = form345_rows(z, now), form345_owners(z, now)
    lake.delete_where_in('insider_transactions', 'accession_number', [r[1] for r in rows])  # replace quarter
    lake.delete_where_in('insider_owners', 'accession_number', [r[1] for r in owners])
    out, own = Loader(lake, 'insider_transactions'), Loader(lake, 'insider_owners')
    out.add(rows)
    own.add(owners)
    return out.flush() + own.flush()


def form345_links(html: str):
    """(quarter, absolute url) for every quarterly data set linked from the SEC page."""
    out = {}
    for href in re.findall(r'href="([^"]+/(\d{4}q[1-4])_form345\.zip)"', html):
        out[href[1]] = href[0] if href[0].startswith('http') else 'https://www.sec.gov' + href[0]
    return sorted(out.items())


BULK_HANDLERS = {
    'sec_bulk_financials': h_sec_bulk_financials,
    'sec_bulk_filings': h_sec_bulk_filings,
    'sec_entities': h_sec_entities,
    'insider_bulk': h_insider_bulk,
}
