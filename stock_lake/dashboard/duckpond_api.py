"""API traffic for duckpond's /api page: requests per source, batch sizes, latency and rate limits.

Workers append one JSON line per outbound request to data/apilog/<pid>-<hour>.jsonl (apilog.py).
Traffic tails those files incrementally (it remembers each file's inode and offset, so a poll reads
only new lines), keeps the last WINDOW seconds in memory, and aggregates on request.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import json
import math
import os
import threading
import time
from collections import defaultdict
from pathlib import Path

from stock_lake.ingest import apilog

if TYPE_CHECKING:
    from collections.abc import Sequence

WINDOW = 900  # seconds kept and charted
BUCKET = 5  # seconds per chart bucket
FIRST_READ_MAX = 4 << 20  # on first sight of a big file, read only its tail
SCATTER_MAX = 400  # batch-size points per source
SOURCES = ('alpaca', 'sec', 'treasury', 'yfinance')
ERRORS = ('server_error', 'http_error', 'network_error', 'error')


def limits():
    """Requests/min each source tolerates, and where the number comes from."""
    pause = float(os.getenv('YF_PAUSE_SECONDS', '1.0'))
    return {
        'alpaca': {'rpm': 200, 'note': '200 req/min, shared by every Alpaca worker'},
        'sec': {'rpm': 600, 'note': 'SEC fair access: 10 req/s; a breach blocks for ~10 min'},
        'yfinance': {'rpm': None, 'per_worker_rpm': round(60 / max(0.05, 1.5 * pause), 1),
                     'note': f'no published limit; each worker pauses YF_PAUSE_SECONDS={pause:g} s '
                             f'+ up to {pause:g} s jitter per call'},
        'treasury': {'rpm': None, 'note': 'no known limit'},
    }


def pct(values: Sequence[float], q: float):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))], 1)


class Traffic:
    def __init__(self, folder: str | Path | None = None, window: int = WINDOW):
        self.folder, self.window = folder, window
        self.files = {}  # path -> (inode, offset of the next unread byte)
        self.recs = []
        self.lock = threading.Lock()

    def _dir(self):
        return Path(self.folder) if self.folder else apilog.log_dir()

    def _scan(self, now: float):
        d, seen, fresh = self._dir(), set(), []
        try:
            paths = list(d.glob('*.jsonl'))
        except OSError:
            paths = []
        for path in paths:
            try:
                st = path.stat()
            except OSError:
                continue
            known = self.files.get(path)
            if known is None and now - st.st_mtime > self.window:
                continue  # nothing in the window; don't read old files at all
            seen.add(path)
            ino, off = known or (st.st_ino, max(0, st.st_size - FIRST_READ_MAX))
            if ino != st.st_ino or st.st_size < off:
                ino, off = st.st_ino, 0  # replaced or truncated: start over
            if st.st_size <= off:
                self.files[path] = (ino, off)
                continue
            try:
                with open(path, 'rb') as f:
                    f.seek(off)
                    data = f.read(st.st_size - off)
            except OSError:
                continue
            if known is None and off:  # started mid-file: skip the partial first line
                cut = data.find(b'\n')
                data, off = (data[cut + 1:], off + cut + 1) if cut >= 0 else (b'', off)
            end = data.rfind(b'\n')
            if end < 0:  # only a partial line so far
                self.files[path] = (ino, off)
                continue
            for line in data[:end].split(b'\n'):
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get('ts'), (int, float)):
                    fresh.append(r)
            self.files[path] = (ino, off + end + 1)
        for path in list(self.files):
            if path not in seen and not path.exists():
                del self.files[path]
        cutoff = now - self.window
        self.recs = sorted([r for r in self.recs if r['ts'] >= cutoff] + [r for r in fresh if r['ts'] >= cutoff],
                           key=lambda r: r['ts'])

    def snapshot(self, now: float | None = None):
        now = now or time.time()
        with self.lock:
            self._scan(now)
            return aggregate(self.recs, now, self.window, len(self.files), self._dir())


def cooldowns(now: float):
    out = {}
    for s in SOURCES:
        try:
            left = float((apilog.log_dir().parent / 'ratelimit' / s).read_text() or 0) - now
        except (OSError, ValueError):
            left = 0
        if left > 0:
            out[s] = round(left)
    return out


def aggregate(recs: list[dict[str, Any]], now: float, window: int = WINDOW, files: int = 0, folder: str | Path | None = None):
    n = window // BUCKET
    start = (int(now) // BUCKET) * BUCKET - (n - 1) * BUCKET
    lim = limits()
    sources = list(SOURCES) + sorted({r.get('source') or '?' for r in recs} - set(SOURCES))
    series = {s: {'n': [0] * n, 'rl': [0] * n, 'err': [0] * n} for s in sources}
    per = {s: defaultdict(list) for s in sources}
    eps = {}
    scatter = {s: [] for s in sources}
    for r in recs:
        s = r.get('source') or '?'
        out = r.get('outcome') or 'ok'
        b = (int(r['ts']) - start) // BUCKET
        if out == 'gave_up':
            per[s]['gave_up'].append(r['ts'])
            continue
        if 0 <= b < n:
            series[s]['n'][b] += 1
            if out == 'rate_limit':
                series[s]['rl'][b] += 1
            elif out in ERRORS:
                series[s]['err'][b] += 1
        p = per[s]
        p['ts'].append(r['ts'])
        p['out'].append(out)
        if r.get('pid') is not None and now - r['ts'] <= 60:
            p['pids'].append(r['pid'])
        if out == 'ok' and r.get('latency_ms') is not None:
            p['lat'].append(r['latency_ms'])
        if isinstance(r.get('batch_size'), (int, float)):
            p['batch'].append(r['batch_size'])
        if isinstance(r.get('bytes'), (int, float)):
            p['bytes'].append(r['bytes'])
        key = (s, r.get('endpoint') or '?')
        e = eps.setdefault(key, {'source': s, 'endpoint': key[1], 'requests': 0, 'last_60s': 0, 'ok': 0,
                                 'rate_limits': 0, 'errors': 0, 'batch': [], 'items': [], 'lat': [],
                                 'stages': set(), 'last_ts': 0})
        e['requests'] += 1
        e['last_60s'] += now - r['ts'] <= 60
        e['ok'] += out == 'ok'
        e['rate_limits'] += out == 'rate_limit'
        e['errors'] += out in ERRORS
        if isinstance(r.get('batch_size'), (int, float)):
            e['batch'].append(r['batch_size'])
        if isinstance(r.get('items'), (int, float)):
            e['items'].append(r['items'])
        if out == 'ok' and r.get('latency_ms') is not None:
            e['lat'].append(r['latency_ms'])
        if r.get('stage'):
            e['stages'].add(r['stage'])
        e['last_ts'] = max(e['last_ts'], r['ts'])
        if isinstance(r.get('batch_size'), (int, float)):
            scatter[s].append([round(r['ts'], 1), r['batch_size'], key[1], r.get('items'), out])
    summary = {}
    for s in sources:
        p, ts, outs = per[s], per[s]['ts'], per[s]['out']
        last60 = [i for i, t in enumerate(ts) if now - t <= 60]
        workers = len(set(p['pids']))
        limit = dict(lim.get(s, {'rpm': None, 'note': ''}))
        if limit.get('per_worker_rpm'):
            limit['rpm'] = round(limit['per_worker_rpm'] * max(1, workers), 1)
            limit['note'] += f'; ceiling shown for {max(1, workers)} active worker(s)'
        summary[s] = {
            'rpm': len(last60), 'limit_rpm': limit['rpm'], 'limit_note': limit['note'],
            'requests': len(ts), 'ok': outs.count('ok'),
            'errors': sum(outs.count(o) for o in ERRORS), 'rate_limits': outs.count('rate_limit'),
            'rate_limits_60s': sum(outs[i] == 'rate_limit' for i in last60),
            'gave_up': len(p['gave_up']), 'workers': workers,
            'p50_ms': pct(p['lat'], .5), 'p95_ms': pct(p['lat'], .95),
            'batch_latest': p['batch'][-1] if p['batch'] else None,
            'batch_avg': round(sum(p['batch']) / len(p['batch']), 1) if p['batch'] else None,
            'batch_max': max(p['batch']) if p['batch'] else None,
            'bytes': sum(p['bytes']), 'last_ts': ts[-1] if ts else None,
            'peak_bucket': max(series[s]['n']) if series[s]['n'] else 0,
        }
    endpoints = []
    for e in eps.values():
        b, it = e.pop('batch'), e.pop('items')
        lat = e.pop('lat')
        endpoints.append({**e, 'stages': sorted(e['stages']),
                          'batch_latest': b[-1] if b else None, 'batch_avg': round(sum(b) / len(b), 1) if b else None,
                          'batch_max': max(b) if b else None, 'items_avg': round(sum(it) / len(it), 1) if it else None,
                          'items_total': sum(it) if it else None, 'p50_ms': pct(lat, .5), 'p95_ms': pct(lat, .95)})
    endpoints.sort(key=lambda e: (-e['requests'], e['source'], e['endpoint']))
    return {'now': now, 'window_s': window, 'bucket_s': BUCKET, 'start': start, 'sources': sources,
            'summary': summary, 'series': series, 'endpoints': endpoints,
            'scatter': {s: v[-SCATTER_MAX:] for s, v in scatter.items()},
            'recent': [{k: r.get(k) for k in ('ts', 'source', 'endpoint', 'batch_size', 'items', 'status', 'outcome',
                                              'latency_ms', 'bytes', 'pid', 'stage', 'error', 'wait_s')}
                       for r in recs[-40:]][::-1],
            'cooldowns': cooldowns(now), 'files': files, 'folder': str(folder or ''),
            'total': len(recs)}


PAGE = r'''<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>API Traffic</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>📡</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--good:#1a9e3a;--bad:#c0392b;--warn:#d98a00;--grid:#2b235022;--track:#ece6d2;
 --alpaca:#d99a00;--sec:#2f7fd1;--treasury:#2e9e3a;--yfinance:#8a4fd6;--other:#888}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 45%);min-height:100vh;overflow-x:hidden}
header{text-align:center;padding:16px 16px 0}
h1{margin:0;font-size:clamp(26px,5.5vw,44px);text-shadow:3px 3px 0 #ffd23f}
.tag{color:var(--muted);margin:4px auto 0;max-width:820px}
nav{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:8px}
nav a{background:var(--card);border:3px solid var(--line);border-radius:14px;padding:2px 12px;text-decoration:none;font-weight:600;box-shadow:3px 3px 0 var(--line);color:var(--ink)}
.wrap{max-width:1240px;margin:0 auto;padding:0 16px 40px}
h2{margin:22px 0 8px}h2 small{font-weight:400;color:var(--muted);font-size:14px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);min-width:0}
.muted{color:var(--muted);font-size:12px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:12px 0 0}
.pill{background:var(--card);border:3px solid var(--line);border-radius:14px;padding:2px 10px;font-size:13px}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:5px;vertical-align:middle;background:#aaa}
.dot.on{background:var(--good);animation:ping 1.6s infinite}.dot.warn{background:var(--warn)}.dot.bad{background:var(--bad)}
@keyframes ping{0%{box-shadow:0 0 0 0 #1a9e3a88}70%{box-shadow:0 0 0 7px #1a9e3a00}}
button{font:inherit;font-weight:600;background:#ffd23f;border:3px solid var(--line);border-radius:12px;padding:0 10px;cursor:pointer;box-shadow:2px 3px 0 var(--line);color:#2b2350;font-size:12px}
button.off{background:#eee;color:#888}
.gauges{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:14px;margin-top:12px}
.gauge h3{margin:0;display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:17px}
.gauge svg{display:block;width:100%;max-width:240px;margin:2px auto 0}
.gauge .val{font-size:30px;font-weight:700;fill:var(--ink)}
.gauge .unit{font-size:12px;fill:var(--muted)}
.gauge.cool{animation:cool 1s ease-in-out infinite}
@keyframes cool{50%{box-shadow:4px 5px 0 var(--bad)}}
.chips{display:flex;flex-wrap:wrap;gap:4px;margin-top:6px;justify-content:center}
.c{font-size:11px;background:#ffffffb0;border:2px solid var(--line);border-radius:8px;padding:0 6px;white-space:nowrap;color:#2b2350}
.c.warn{background:#ffe0a8}.c.bad{background:#ffc9c9}.c.good{background:#c8f5c8}
.chip{font-size:11px;padding:0 7px;border-radius:99px;border:2px solid var(--line);color:#2b2350;white-space:nowrap}
.chip.alpaca{background:#ffe066}.chip.sec{background:#9ad0ff}.chip.treasury{background:#a6f0a0}.chip.yfinance{background:#d9b8ff}.chip.other{background:#eee}
.chart{position:relative}
.chart svg{display:block;width:100%;overflow:visible}
.chart text{font-size:11px;fill:var(--muted);font-family:Fredoka,system-ui,sans-serif}
.legend{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px}
.tip{position:absolute;pointer-events:none;background:var(--card);border:2px solid var(--line);border-radius:10px;padding:3px 8px;font-size:12px;box-shadow:2px 2px 0 var(--line);display:none;z-index:5;white-space:nowrap}
.two{display:grid;grid-template-columns:minmax(0,1fr);gap:14px}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:4px 7px;text-align:right;border-bottom:2px dashed var(--grid);white-space:nowrap}
th{font-weight:600;color:var(--muted);font-size:12px}
th.l,td.l{text-align:left}
td code{font-size:12px}
td .spark{display:inline-block;height:8px;border-radius:4px;vertical-align:middle;margin-left:5px;min-width:2px}
tr.rl td{background:#ffe3e322}
.recent{max-height:360px;overflow:auto}
.ok{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.empty{background:#fff1b8;border:2px solid var(--line);border-radius:12px;padding:8px 12px;margin-top:12px;color:#2b2350}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:26px}
@media (prefers-color-scheme:dark){:root{--sky1:#0f1636;--sky2:#2a2350;--ink:#f3eeff;--card:#2b2650;--line:#0b0820;--muted:#b8b0e0;--grid:#ffffff1c;--track:#1b1638;
 --alpaca:#ffd23f;--sec:#6fb4ff;--treasury:#6fdc6f;--yfinance:#c49bff}
 .empty{background:#5a4b14;color:#f3eeff}button.off{background:#1b1638;color:#b8b0e0}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:0s!important;animation-iteration-count:1!important}}
</style></head>
<body>
<header><h1>📡 API traffic, live</h1>
<div class="tag">Every request the workers send to <b>Alpaca</b>, <b>SEC EDGAR</b>, <b>Treasury</b> and <b>Yahoo</b>: how fast, against which limit, and how many symbols each one carries. Read from the per-worker request logs in <code>data/apilog/</code>.</div>
<nav><a href="./">🦆 the pond</a><a href="lake">🔬 under the pond</a><a href="stack">🏗️ the whole stack</a><a href="issues">🩺 data issues</a></nav></header>
<div class="wrap">
  <div class="bar" id="status"></div>
  <div id="empty"></div>
  <div class="gauges" id="gauges"></div>

  <h2>📈 Requests per 5 s <small>last 15 minutes · dashed line = the source's limit · ✕ = rate-limited</small></h2>
  <div class="card chart"><div class="legend" id="legend"></div><div id="rate"></div><div class="tip" id="tip"></div></div>

  <h2>📦 Batch size per request <small>ids in each request (symbols, contracts, CIKs); log scale</small></h2>
  <div class="card chart"><div id="batch"></div><div class="tip" id="tip2"></div></div>

  <h2>🧾 By endpoint <small>last 15 minutes</small></h2>
  <div class="card scroll"><table id="eps"></table></div>

  <h2>🕑 Latest requests</h2>
  <div class="card scroll recent"><table id="recent"></table></div>
  <footer>read-only · polls every 2 s · <span id="ts"></span></footer>
</div>
<script>
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=n=>n==null?'—':Number(n).toLocaleString(undefined,{maximumFractionDigits:1});
const bytes=b=>b==null?'—':b<1024?Math.round(b)+' B':b<1048576?(b/1024).toFixed(1)+' KB':b<1073741824?(b/1048576).toFixed(1)+' MB':(b/1073741824).toFixed(2)+' GB';
const ms=x=>x==null?'—':x<1000?Math.round(x)+' ms':(x/1000).toFixed(1)+' s';
const ago=t=>{const s=Math.max(0,Date.now()/1000-t);return s<60?Math.round(s)+'s ago':s<3600?Math.round(s/60)+'m ago':(s/3600).toFixed(1)+'h ago'};
const NAME={alpaca:'🦙 Alpaca',sec:'🏛️ SEC EDGAR',treasury:'🏦 Treasury',yfinance:'🟣 Yahoo'};
const col=s=>getComputedStyle(document.documentElement).getPropertyValue('--'+(['alpaca','sec','treasury','yfinance'].includes(s)?s:'other')).trim();
const hidden=new Set();let D=null;

function gauge(s,v){
  const lim=v.limit_rpm, scale=lim||Math.max(10,Math.ceil(Math.max(v.rpm,v.peak_bucket*12)*1.25/10)*10);
  const f=Math.min(1,v.rpm/scale), R=80, cx=100, cy=96;
  const pt=a=>[cx+R*Math.cos(Math.PI*(1-a)),cy-R*Math.sin(Math.PI*(1-a))];
  const [x0,y0]=pt(0),[x1,y1]=pt(f),[xe,ye]=pt(1);
  const c=!lim?col(s):f>=.9?'var(--bad)':f>=.6?'var(--warn)':'var(--good)';
  const ticks=[0,.25,.5,.75,1].map(a=>{const [a1,b1]=[cx+(R+8)*Math.cos(Math.PI*(1-a)),cy-(R+8)*Math.sin(Math.PI*(1-a))],[a2,b2]=[cx+(R+14)*Math.cos(Math.PI*(1-a)),cy-(R+14)*Math.sin(Math.PI*(1-a))];
    return `<line x1="${a1}" y1="${b1}" x2="${a2}" y2="${b2}" stroke="var(--muted)" stroke-width="2"/>`}).join('');
  return `<svg viewBox="0 0 200 112" role="img" aria-label="${esc(NAME[s]||s)} ${v.rpm} requests per minute">
    <path d="M${x0},${y0} A${R},${R} 0 0 1 ${xe},${ye}" fill="none" stroke="var(--track)" stroke-width="16" stroke-linecap="round"/>
    ${f>0?`<path d="M${x0},${y0} A${R},${R} 0 0 1 ${x1},${y1}" fill="none" stroke="${c}" stroke-width="16" stroke-linecap="round"/>`:''}
    ${ticks}<text x="${cx}" y="${cy-14}" text-anchor="middle" class="val">${fmt(v.rpm)}</text>
    <text x="${cx}" y="${cy+4}" text-anchor="middle" class="unit">req/min · last 60 s</text>
    <text x="${x0}" y="${cy+14}" text-anchor="middle" class="unit">0</text><text x="${xe}" y="${cy+14}" text-anchor="middle" class="unit">${lim?fmt(lim):'~'+fmt(scale)}</text></svg>`}

function renderGauges(d){
  $('gauges').innerHTML=d.sources.filter(s=>['alpaca','sec','treasury','yfinance'].includes(s)||d.summary[s].requests).map(s=>{const v=d.summary[s],cool=d.cooldowns[s];
    const lim=v.limit_rpm?`${Math.round(v.rpm/v.limit_rpm*100)}% of ${fmt(v.limit_rpm)}/min`:'no fixed limit';
    return `<div class="card gauge ${cool?'cool':''}" title="${esc(v.limit_note)}"><h3><span>${esc(NAME[s]||s)}</span><span class="muted">${lim}</span></h3>${gauge(s,v)}
      <div class="chips">${cool?`<span class="c bad">🧊 cooling down ${cool}s</span>`:''}
        <span class="c">🐥 ${v.workers} worker${v.workers===1?'':'s'}</span>
        <span class="c">p50 ${ms(v.p50_ms)} · p95 ${ms(v.p95_ms)}</span>
        <span class="c" title="ids per request, last 15 min">📦 batch ${fmt(v.batch_latest)} · avg ${fmt(v.batch_avg)} · max ${fmt(v.batch_max)}</span>
        <span class="c ${v.rate_limits?'bad':''}" title="429s / SEC 403 blocks / Yahoo throttles, last 15 min (${v.rate_limits_60s} in the last minute)">🚦 ${fmt(v.rate_limits)} rate-limited${v.gave_up?` · ${v.gave_up} deferred`:''}</span>
        <span class="c ${v.errors?'warn':''}">⚠️ ${fmt(v.errors)} error${v.errors===1?'':'s'}</span>
        <span class="c">${fmt(v.requests)} req · ${bytes(v.bytes)} / 15 min</span></div>
      <div class="muted" style="text-align:center;margin-top:4px">${esc(v.limit_note)}${v.last_ts?` · last ${ago(v.last_ts)}`:''}</div></div>`}).join('')}

function svgSize(el,h){const w=Math.max(280,el.clientWidth||600);return[w,h]}
function niceMax(x){if(x<=4)return 4;const p=10**Math.floor(Math.log10(x)),m=x/p;return(m<=2?2:m<=4?4:m<=8?8:20)*p}  /* quarters stay round */
function xAxis(d,W,H,L,R,B){let h='';for(let m=15;m>=0;m-=2.5){const x=L+(W-L-R)*(1-m*60/d.window_s);h+=`<line x1="${x}" y1="${10}" x2="${x}" y2="${H-B}" stroke="var(--grid)"/><text x="${x}" y="${H-B+14}" text-anchor="middle">${m?'-'+m+'m':'now'}</text>`}return h}

function renderRate(d){
  const el=$('rate'),[W,H]=svgSize(el,240),L=34,R=10,B=20,T=10,n=d.series[d.sources[0]].n.length;
  const show=d.sources.filter(s=>!hidden.has(s)&&(d.summary[s].requests||['alpaca','sec','treasury','yfinance'].includes(s)));
  const lim5=s=>d.summary[s].limit_rpm?d.summary[s].limit_rpm*d.bucket_s/60:null;
  const peak=Math.max(1,...show.map(s=>Math.max(...d.series[s].n)));
  /* scale to the traffic; a limit line is drawn when it is within 4x of the peak, else noted as off-scale */
  const lims=show.filter(s=>d.summary[s].requests&&lim5(s));
  let mx=niceMax(Math.max(peak*1.2,...lims.map(s=>lim5(s)).filter(l=>l<=peak*4).map(l=>l*1.1)));
  const X=i=>L+(W-L-R)*(i+.5)/n,Y=v=>T+(H-T-B)*(1-v/mx);
  let h=xAxis(d,W,H,L,R,B);
  for(let k=0;k<=4;k++){const v=mx*k/4,y=Y(v);h+=`<line x1="${L}" y1="${y}" x2="${W-R}" y2="${y}" stroke="var(--grid)"/><text x="${L-5}" y="${y+4}" text-anchor="end">${fmt(v)}</text>`}
  show.forEach(s=>{const c=col(s),a=d.series[s];
    const l=lim5(s);if(l&&l<=mx&&d.summary[s].requests)h+=`<line x1="${L}" y1="${Y(l)}" x2="${W-R}" y2="${Y(l)}" stroke="${c}" stroke-dasharray="6 5" stroke-width="2" opacity=".8"/><text x="${W-R}" y="${Y(l)-4}" text-anchor="end" style="fill:${c}">${esc(s)} limit ${fmt(l)}/5s</text>`;
    h+=`<path d="M${a.n.map((v,i)=>X(i).toFixed(1)+','+Y(v).toFixed(1)).join('L')}" fill="none" stroke="${c}" stroke-width="2.5" stroke-linejoin="round"/>`;
    a.rl.forEach((v,i)=>{if(v)h+=`<text x="${X(i)}" y="${Y(a.n[i])-6}" text-anchor="middle" style="fill:var(--bad);font-weight:700">✕</text>`})});
  h+=`<line id="cross" x1="0" x2="0" y1="${T}" y2="${H-B}" stroke="var(--muted)" stroke-dasharray="3 3" style="display:none"/>`;
  const off=lims.filter(s=>lim5(s)>mx).map(s=>`${esc(NAME[s]||s)} limit ${fmt(lim5(s))}/5 s`);
  el.innerHTML=`<svg viewBox="0 0 ${W} ${H}" height="${H}">${h}</svg>`+(off.length?`<div class="muted">off the scale (plenty of headroom): ${off.join(' · ')}</div>`:'');
  const svg=el.firstChild,tip=$('tip');
  svg.onmousemove=e=>{const r=svg.getBoundingClientRect(),x=(e.clientX-r.left)*W/r.width,i=Math.max(0,Math.min(n-1,Math.floor((x-L)/((W-L-R)/n))));
    const cr=svg.querySelector('#cross');cr.setAttribute('x1',X(i));cr.setAttribute('x2',X(i));cr.style.display='';
    const t=new Date((d.start+i*d.bucket_s)*1000).toLocaleTimeString();
    tip.innerHTML=`<b>${t}</b><br>`+show.map(s=>`<span style="color:${col(s)}">■</span> ${esc(s)}: ${d.series[s].n[i]}${d.series[s].rl[i]?` (<span class="bad">${d.series[s].rl[i]} limited</span>)`:''}${d.series[s].err[i]?` (${d.series[s].err[i]} err)`:''}`).join('<br>');
    tip.style.display='block';tip.style.left=Math.min(e.clientX-r.left+14,r.width-160)+'px';tip.style.top=(e.clientY-r.top+20)+'px'};
  svg.onmouseleave=()=>{tip.style.display='none';svg.querySelector('#cross').style.display='none'};
}

function renderBatch(d){
  const el=$('batch'),[W,H]=svgSize(el,220),L=40,R=10,B=20,T=10;
  const show=d.sources.filter(s=>!hidden.has(s));
  const pts=show.flatMap(s=>d.scatter[s].map(p=>[s,...p]));
  const mx=Math.max(10,...pts.map(p=>p[2]||1)),top=10**Math.ceil(Math.log10(mx));
  const X=t=>L+(W-L-R)*(1-(d.now-t)/d.window_s),Y=v=>T+(H-T-B)*(1-Math.log10(Math.max(1,v))/Math.log10(top));
  let h=xAxis(d,W,H,L,R,B);
  for(let v=1;v<=top;v*=10){h+=`<line x1="${L}" y1="${Y(v)}" x2="${W-R}" y2="${Y(v)}" stroke="var(--grid)"/><text x="${L-5}" y="${Y(v)+4}" text-anchor="end">${fmt(v)}</text>`}
  const jit=p=>((p[1]*997)%7-3);
  h+=pts.map((p,k)=>`<circle cx="${X(p[1]).toFixed(1)}" cy="${(Y(p[2])+jit(p)).toFixed(1)}" r="3.5" fill="${col(p[0])}" fill-opacity=".75" stroke="${p[5]==='ok'?'none':'var(--bad)'}" stroke-width="2" data-k="${k}"/>`).join('');
  el.innerHTML=`<svg viewBox="0 0 ${W} ${H}" height="${H}">${h}</svg>`+(pts.length?'':'<div class="muted">no requests in the window</div>');
  const svg=el.firstChild,tip=$('tip2');
  svg.onmousemove=e=>{const k=e.target.dataset?.k;if(k==null){tip.style.display='none';return}const p=pts[+k],r=svg.getBoundingClientRect();
    tip.innerHTML=`<b>${esc(p[0])}</b> ${esc(p[3])}<br>batch ${fmt(p[2])}${p[4]!=null?` · ${fmt(p[4])} items back`:''} · ${esc(p[5])}<br>${new Date(p[1]*1000).toLocaleTimeString()}`;
    tip.style.display='block';tip.style.left=Math.min(e.clientX-r.left+14,r.width-200)+'px';tip.style.top=(e.clientY-r.top+16)+'px'};
  svg.onmouseleave=()=>tip.style.display='none';
}

function renderLegend(d){
  $('legend').innerHTML=d.sources.filter(s=>d.summary[s].requests||['alpaca','sec','treasury','yfinance'].includes(s)).map(s=>
    `<button data-s="${esc(s)}" class="${hidden.has(s)?'off':''}"><span style="color:${col(s)}">■</span> ${esc(NAME[s]||s)} · ${fmt(d.summary[s].rpm)}/min</button>`).join('')}

function renderTables(d){
  const mxr=Math.max(1,...d.endpoints.map(e=>e.requests));
  $('eps').innerHTML=`<tr><th class="l">source</th><th class="l">endpoint</th><th class="l">stage</th><th>requests</th><th>last 60 s</th><th>batch latest</th><th>batch avg</th><th>batch max</th><th>items / req</th><th>p50</th><th>p95</th><th>rate-limited</th><th>errors</th><th>last</th></tr>`+
    (d.endpoints.map(e=>`<tr class="${e.rate_limits?'rl':''}"><td class="l"><span class="chip ${['alpaca','sec','treasury','yfinance'].includes(e.source)?e.source:'other'}">${esc(e.source)}</span></td><td class="l"><code>${esc(e.endpoint)}</code></td><td class="l muted">${esc(e.stages.join(', '))}</td>
      <td>${fmt(e.requests)}<span class="spark" style="width:${Math.round(50*e.requests/mxr)}px;background:${col(e.source)}"></span></td><td>${fmt(e.last_60s)}</td>
      <td>${fmt(e.batch_latest)}</td><td>${fmt(e.batch_avg)}</td><td>${fmt(e.batch_max)}</td><td>${fmt(e.items_avg)}</td><td>${ms(e.p50_ms)}</td><td>${ms(e.p95_ms)}</td>
      <td class="${e.rate_limits?'bad':''}">${fmt(e.rate_limits)}</td><td class="${e.errors?'warn':''}">${fmt(e.errors)}</td><td class="muted">${ago(e.last_ts)}</td></tr>`).join('')||'<tr><td class="l muted" colspan="14">no requests in the last 15 minutes</td></tr>');
  const oc=o=>o==='ok'?'ok':o==='rate_limit'||o==='gave_up'?'bad':'warn';
  $('recent').innerHTML=`<tr><th class="l">time</th><th class="l">source</th><th class="l">endpoint</th><th class="l">stage</th><th>batch</th><th>items</th><th>status</th><th>latency</th><th>bytes</th><th>pid</th></tr>`+
    (d.recent.map(r=>`<tr><td class="l muted">${new Date(r.ts*1000).toLocaleTimeString()}</td><td class="l"><span class="chip ${['alpaca','sec','treasury','yfinance'].includes(r.source)?r.source:'other'}">${esc(r.source)}</span></td>
      <td class="l"><code>${esc(r.endpoint||'')}</code></td><td class="l muted">${esc(r.stage||'')}</td><td>${fmt(r.batch_size)}</td><td>${fmt(r.items)}</td>
      <td class="${oc(r.outcome)}" title="${esc(r.error||'')}">${r.status??''} ${r.outcome==='ok'?'':esc(r.outcome)}${r.wait_s?` (${fmt(r.wait_s)}s)`:''}</td><td>${ms(r.latency_ms)}</td><td>${bytes(r.bytes)}</td><td class="muted">${r.pid??''}</td></tr>`).join('')||'<tr><td class="l muted" colspan="10">nothing logged yet</td></tr>');
}

function render(d){
  D=d;
  const live=d.sources.some(s=>d.summary[s].last_ts&&d.now-d.summary[s].last_ts<60);
  const tot=d.sources.reduce((a,s)=>a+d.summary[s].rpm,0);
  $('status').innerHTML=`<span class="pill"><span class="dot ${live?'on':''}"></span>${live?'traffic flowing':'quiet'}</span><span class="pill">📡 ${fmt(tot)} req/min across all sources</span><span class="pill">🗂️ ${d.files} log file${d.files===1?'':'s'} tailed · ${fmt(d.total)} requests in 15 min</span>`+
    Object.entries(d.cooldowns).map(([s,t])=>`<span class="pill" style="border-color:var(--bad)">🧊 ${esc(s)} cooling down ${t}s</span>`).join('');
  $('empty').innerHTML=d.total?'':`<div class="empty">No requests logged in the last 15 minutes. Workers write <code>${esc(d.folder)}/&lt;pid&gt;-&lt;hour&gt;.jsonl</code> once they run the instrumented <code>collectors.py</code>; a worker started before that change logs nothing until it restarts.</div>`;
  renderGauges(d);renderLegend(d);renderRate(d);renderBatch(d);renderTables(d);
  $('ts').textContent='updated '+new Date().toLocaleTimeString();
}
document.addEventListener('click',e=>{const b=e.target.closest('[data-s]');if(!b)return;const s=b.dataset.s;hidden.has(s)?hidden.delete(s):hidden.add(s);if(D)render(D)});
window.addEventListener('resize',()=>{if(D){renderRate(D);renderBatch(D)}});
let busy=false;
async function tick(){if(busy)return;busy=true;try{const r=await fetch('api/traffic');const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);render(j)}
  catch(e){$('status').innerHTML=`<span class="pill"><span class="dot bad"></span>${esc(e.message)}</span>`}finally{busy=false}}
tick();setInterval(tick,2000);
</script></body></html>'''
