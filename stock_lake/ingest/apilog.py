"""Outbound API request log for the /api traffic page in duckpond.

Every HTTP request a worker sends to a data source (and every rate-limit give-up) is appended as one
JSON line to data/apilog/<pid>-<YYYYmmddHH>[-n].jsonl. One file per process means no locking across
workers: each process appends only to its own file. Files rotate every hour or at ROTATE_BYTES, and
files older than KEEP_SECONDS are pruned on rotation. Logging never raises into the request path.

Record (one line):
  {"ts": 1794100000.123, "source": "alpaca", "endpoint": "/v2/stocks/bars", "batch_size": 100,
   "items": 9876, "status": 200, "outcome": "ok", "latency_ms": 412.5, "bytes": 1234567,
   "pid": 4242, "stage": "prices", "attempt": 0}
outcome: ok | rate_limit (429 / SEC 403 block / Yahoo throttle) | server_error (5xx) |
         http_error (other 4xx) | network_error | error (library exception) |
         gave_up (RateLimited raised to the worker; a marker, not a request)
"""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DIR = None  # override (tests); default is $DATA_DIR/apilog
ROTATE_BYTES = 8 << 20
KEEP_SECONDS = 24 * 3600
STAGE = None  # set by collectors.handle() while a job runs
LOCAL = threading.local()  # .stage: the same per thread (pipeline worker --threads)

_lock = threading.Lock()
_state = {'pid': None, 'fh': None, 'hour': None, 'size': 0}


def log_dir():
    return Path(DIR) if DIR else Path(os.getenv('DATA_DIR', 'data')).resolve() / 'apilog'


def enabled():
    # Tests use fake responses; keep them out of the real log unless a test points DIR somewhere.
    return DIR is not None or 'PYTEST_CURRENT_TEST' not in os.environ


def source_of(url: str):
    host = urlparse(url).hostname or ''
    return ('alpaca' if host.endswith('alpaca.markets') else 'sec' if host.endswith('sec.gov')
            else 'treasury' if host.endswith('treasury.gov') else 'yfinance' if 'yahoo' in host else host)


_CIK = re.compile(r'CIK\d+')


def endpoint(url: str):
    """Short path label with ids folded, so per-symbol/per-CIK URLs group together."""
    path = urlparse(url).path or '/'
    parts = path.strip('/').split('/')
    out = []
    for i, seg in enumerate(parts):
        prev = out[-1] if out else ''
        if _CIK.match(seg):
            seg = re.sub(r'-submissions-\d+', '-submissions-{n}', _CIK.sub('CIK{cik}', seg))
        elif re.match(r'\d{4}q\d', seg):  # Form 345 quarterly zips
            seg = re.sub(r'^\d{4}q\d', '{quarter}', seg)
        elif prev in ('assets', 'snapshots', 'quoteSummary') and seg:
            seg = '{symbol}'
        elif prev == 'data' and seg.isdigit():  # /Archives/edgar/data/{cik}/{accession}/...
            seg = '{cik}'
        elif prev == '{cik}' and seg.isdigit():
            seg = '{accession}'
        elif i == len(parts) - 1 and '{accession}' in out and seg != 'index.json':
            seg = '{file}' + (os.path.splitext(seg)[1] or '')
        elif seg.startswith('CIK') or (any(c.isdigit() for c in seg) and len(seg) > 12 and '.' not in seg):
            seg = '{id}'
        out.append(seg)
    return '/' + '/'.join(out)


def batch_of(params: dict[str, Any] | None):
    """Ids in one request: the symbols list for Alpaca bars/quotes, else 1."""
    try:
        for k in ('symbols', 'underlying_symbols'):
            v = (params or {}).get(k)
            if v:
                return len(v) if isinstance(v, (list, tuple)) else str(v).count(',') + 1
    except Exception:
        pass
    return 1


def count_items(body: Any):
    """Records in a parsed page, when cheap: bars, news, contracts, snapshots, assets, actions."""
    try:
        if isinstance(body, list):
            return len(body)
        if not isinstance(body, dict):
            return None
        for k in ('bars', 'news', 'option_contracts', 'snapshots', 'corporate_actions', 'trades', 'quotes'):
            v = body.get(k)
            if isinstance(v, list):
                return len(v)
            if isinstance(v, dict):  # {symbol: [bars]} / {type: [actions]} / {contract: snapshot}
                return sum(len(x) if isinstance(x, list) else 1 for x in v.values())
    except Exception:
        pass
    return None


def file_size(path: str | os.PathLike[str]):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


HOST = re.sub(r'[^A-Za-z0-9_.]', '_', socket.gethostname()) or 'host'  # no '-': it separates the name fields
NAME = re.compile(r'^(?:(?P<host>[^-]+)-)?(?P<pid>\d+)-(?P<hour>\d{10})(?:-(?P<n>\d+))?\.jsonl$')


def parse_name(name: str | os.PathLike[str]):
    """Split a log file name, new '<host>-<pid>-<hour>[-n].jsonl' or old '<pid>-<hour>[-n].jsonl':
    {'host': str|None, 'pid': int, 'hour': str, 'n': int}, or None if it isn't one."""
    m = NAME.match(Path(name).name)
    return m and {'host': m['host'], 'pid': int(m['pid']), 'hour': m['hour'], 'n': int(m['n'] or 0)}


def _open(now: float):
    d = log_dir()
    d.mkdir(parents=True, exist_ok=True)
    hour = time.strftime('%Y%m%d%H', time.gmtime(now))
    pid = os.getpid()
    n, path = 0, d / f'{HOST}-{pid}-{hour}.jsonl'
    while path.exists() and path.stat().st_size >= ROTATE_BYTES:
        n += 1
        path = d / f'{HOST}-{pid}-{hour}-{n}.jsonl'
    if _state['fh']:
        try:
            _state['fh'].close()
        except OSError:
            pass
    _state.update(pid=pid, fh=open(path, 'a', encoding='utf-8'), hour=hour,
                  size=path.stat().st_size if path.exists() else 0)
    prune(d, now)


def prune(d: Path | None = None, now: float | None = None):
    d, now = d or log_dir(), now or time.time()
    for f in d.glob('*.jsonl'):
        try:
            if now - f.stat().st_mtime > KEEP_SECONDS:
                f.unlink()
        except OSError:
            pass


def write(rec: dict[str, Any]):
    """Append one record. Never raises."""
    if not enabled():
        return
    try:
        now = rec.setdefault('ts', time.time())
        rec.setdefault('pid', os.getpid())
        rec.setdefault('stage', getattr(LOCAL, 'stage', None) or STAGE)
        line = json.dumps(rec, separators=(',', ':'), default=str) + '\n'
        with _lock:
            if (_state['fh'] is None or _state['pid'] != os.getpid() or _state['size'] >= ROTATE_BYTES
                    or _state['hour'] != time.strftime('%Y%m%d%H', time.gmtime(now))):
                _open(now)
            _state['fh'].write(line)  # one write per line, line-sized: readers only take whole lines
            _state['fh'].flush()
            _state['size'] += len(line)
    except Exception:
        pass


def record(url: str, params: dict[str, Any] | None = None, t0: float | None = None, resp: Any = None,
           outcome: str = 'ok', attempt: int = 0, error: Any = None, defer: bool = False, **extra: Any):
    """One HTTP attempt. With defer=True the record is attached to resp (resp.apilog) for finish()
    to add the page's item count and write it; otherwise it is written now. Never raises."""
    try:
        rec = {'ts': time.time(), 'source': source_of(url), 'endpoint': endpoint(url),
               'batch_size': batch_of(params), 'status': getattr(resp, 'status_code', None), 'outcome': outcome,
               'latency_ms': round((time.monotonic() - t0) * 1000, 1) if t0 is not None else None,
               'bytes': None, 'attempt': attempt}
        if resp is not None:
            try:
                content = getattr(resp, '_content', None)  # already downloaded (not streamed)
                rec['bytes'] = len(content) if isinstance(content, (bytes, bytearray)) else None
            except Exception:
                pass
        if error:
            rec['error'] = str(error)[:200]
        rec.update(extra)
        if defer and resp is not None:
            try:
                resp.apilog = rec
                return
            except Exception:
                pass
        write(rec)
    except Exception:
        pass


def finish(resp: Any, body: Any = None):
    """Write a deferred record, adding the number of items in the parsed body. Never raises."""
    try:
        rec = getattr(resp, 'apilog', None)
        if rec is None:
            return
        resp.apilog = None
        if body is not None:
            rec['items'] = count_items(body)
        write(rec)
    except Exception:
        pass


def call(source: str, label: str | None, t0: float | None, outcome: str = 'ok', batch_size: int = 1,
         error: Any = None, **extra: Any):
    """A request made inside a client library (yfinance; Alpaca goes through record()). Never raises."""
    try:
        rec = {'ts': time.time(), 'source': source, 'endpoint': label, 'batch_size': batch_size, 'status': None,
               'outcome': outcome, 'latency_ms': round((time.monotonic() - t0) * 1000, 1) if t0 is not None else None,
               'bytes': None}
        if error:
            rec['error'] = str(error)[:200]
        rec.update(extra)
        write(rec)
    except Exception:
        pass


def gave_up(source: str, wait: float | None, label: str | None = None):
    """RateLimited raised to the worker: the job is deferred. A marker, not a request."""
    write({'source': source, 'endpoint': label, 'batch_size': None, 'status': None, 'outcome': 'gave_up',
           'latency_ms': None, 'bytes': None, 'wait_s': round(float(wait or 0), 1)})
