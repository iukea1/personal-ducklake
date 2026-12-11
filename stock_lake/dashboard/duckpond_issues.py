"""Issue queue: the data-quality issues in lake.data_issues and the bronze rows in lake.silver.quarantine,
served by duckpond.py at /issues.

    summary(cur)          tiles, counts by issue_type x severity, quarantine counts and sample rows
    issues(cur, q)        the filtered issue list (status, severity, issue_type, symbol, new in 24 h)

Both read through duckpond_lake.Inspector.run (the same read-only Lake as /lake). Everything is
aggregated or LIMITed in SQL, and every filter value is a bound parameter.

Quarantine counts come from lake.quarantine_summary, which every scripts/derive.py run rewrites (a tiny table,
read on each page load). It leaves out option_bars and financial_facts. silver.quarantine is a view: counting
it scans every bronze table that has reject rules (option_bars ~183M rows, ~30 s cold). So the sample rows, the
counts of the tables the summary leaves out, and every count while the summary is missing or empty (before the
first derive.py run after a deploy) come from that view, in a background thread on its own cursor, cached for
QUARANTINE_TTL seconds; a page load never waits for that scan.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any
import threading
import time
from datetime import datetime, timezone

import duckdb

from stock_lake.core import contracts

if TYPE_CHECKING:
    from collections.abc import Sequence

STATUSES = ('open', 'auto_applied', 'overridden', 'resolved')
SEVERITIES = ('error', 'warn', 'info')
MAX_ROWS = 500
SEV_RANK = "CASE severity WHEN 'error' THEN 0 WHEN 'warn' THEN 1 WHEN 'info' THEN 2 ELSE 3 END"
QUARANTINE_TTL = 600
_Q = {'data': None, 'at': 0.0, 'running': False, 'error': None}
_Q_LOCK = threading.Lock()
QUARANTINE_SQL = '''SELECT table_name, rule, count(*) AS n,
    arg_min(struct_pack(row_key := row_key, row_json := left(row_json, 300), row_len := length(row_json)), row_key, 5)
      AS sample
  FROM lake.silver.quarantine GROUP BY ALL ORDER BY n DESC, table_name, rule LIMIT 200'''
# Bronze tables with reject rules: the tables silver.quarantine covers.
REJECT_TABLES = sorted({r.table for r in contracts.RULES if r.action == 'reject' and '.' not in r.table})


def _present(cur: duckdb.DuckDBPyConnection):
    """{'data_issues', 'quarantine_summary', 'quarantine'} for the objects that exist (tables in lake.main, a view
    in lake.silver)."""
    out = {r[0] for r in cur.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name = 'lake' AND schema_name = 'main' "
        "AND table_name IN ('data_issues', 'quarantine_summary')").fetchall()}
    if cur.execute("SELECT 1 FROM duckdb_views() WHERE database_name = 'lake' AND schema_name = 'silver' "
                   "AND view_name = 'quarantine'").fetchone():
        out.add('quarantine')
    return out


def _summary_counts(cur: duckdb.DuckDBPyConnection):
    """Reject counts from lake.quarantine_summary (rows > 0), when and which bronze tables it left out; None while
    the table is empty."""
    rows = _dicts(cur, "SELECT table_name, rule, rows AS n, derived_at FROM lake.quarantine_summary "
                       "WHERE action = 'reject' ORDER BY n DESC, table_name, rule")
    if not rows:
        return None
    counted = {r['table_name'] for r in rows}  # 0-row rules included: the table was scanned
    return {'counts': [{k: r[k] for k in ('table_name', 'rule', 'n')} for r in rows if r['n']],
            'derived_at': max(r['derived_at'] for r in rows).isoformat(timespec='seconds'),
            'not_counted': [t for t in REJECT_TABLES if t not in counted]}


def _count_quarantine(cur: duckdb.DuckDBPyConnection):
    try:
        rows = _dicts(cur, QUARANTINE_SQL)
        latest = [{'table_name': r['table_name'], 'rule': r['rule'], **s} for r in rows for s in r['sample']][:20]
        data = {'counts': [{k: r[k] for k in ('table_name', 'rule', 'n')} for r in rows], 'latest': latest,
                'computed_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}
        with _Q_LOCK:
            _Q.update(data=data, at=time.time(), error=None)
    except duckdb.Error as exc:
        with _Q_LOCK:
            _Q.update(at=time.time(), error=str(exc).splitlines()[0][:300])
    finally:
        with _Q_LOCK:
            _Q['running'] = False
        try:
            cur.close()
        except Exception:
            pass


def quarantine(cur: duckdb.DuckDBPyConnection):
    """Cached quarantine counts; starts a background recount (own cursor) when the cache is older than the TTL."""
    with _Q_LOCK:
        stale = time.time() - _Q['at'] > QUARANTINE_TTL
        if stale and not _Q['running']:
            _Q['running'] = True
            threading.Thread(target=_count_quarantine, args=(cur.cursor(),), daemon=True).start()
        data = dict(_Q['data'] or {'counts': None, 'latest': [], 'computed_at': None})
        return {**data, 'pending': _Q['running'], 'error': _Q['error'], 'ttl_s': QUARANTINE_TTL}


def _dicts(cur: duckdb.DuckDBPyConnection, sql: str, params: Sequence[Any] = ()):
    res = cur.execute(sql, list(params))
    cols = [d[0] for d in res.description]
    return [dict(zip(cols, r)) for r in res.fetchall()]


def summary(cur: duckdb.DuckDBPyConnection):
    present = _present(cur)
    out = {'present': sorted(present), 'tiles': None, 'by_type': [], 'quarantine': None}
    if 'data_issues' in present:
        out['tiles'] = _dicts(cur, '''SELECT
              count(*) AS total,
              count(*) FILTER (WHERE status = 'open') AS open,
              count(*) FILTER (WHERE status = 'open' AND severity = 'error') AS open_error,
              count(*) FILTER (WHERE status = 'open' AND severity = 'warn') AS open_warn,
              count(*) FILTER (WHERE status = 'open' AND severity = 'info') AS open_info,
              count(*) FILTER (WHERE first_seen >= now() - INTERVAL 24 HOUR) AS new_24h,
              count(*) FILTER (WHERE status = 'auto_applied') AS auto_applied,
              count(*) FILTER (WHERE status = 'overridden') AS overridden,
              count(*) FILTER (WHERE status = 'resolved' AND resolved_at >= now() - INTERVAL 7 DAY) AS resolved_7d,
              max(last_seen) AS last_seen
            FROM lake.data_issues''')[0]
        out['by_type'] = _dicts(cur, f'''SELECT issue_type, severity,
              count(*) FILTER (WHERE status = 'open') AS open, count(*) AS total,
              count(*) FILTER (WHERE first_seen >= now() - INTERVAL 24 HOUR) AS new_24h
            FROM lake.data_issues GROUP BY issue_type, severity ORDER BY issue_type, {SEV_RANK}''')
    if 'quarantine' in present:
        out['quarantine'] = q = quarantine(cur)  # view scan: samples, and every count until the summary has rows
        s = _summary_counts(cur) if 'quarantine_summary' in present else None
        if s:  # counts from the summary now; the view's counts only for the tables it leaves out
            live = [{**r, 'live': True} for r in q['counts'] or [] if r['table_name'] in s['not_counted']]
            q.update(counts=sorted(s['counts'] + live, key=lambda r: -r['n']), summary_at=s['derived_at'],
                     not_counted=s['not_counted'])
    return out


def issues(cur: duckdb.DuckDBPyConnection, q: dict[str, list[str]]):
    arg = lambda k: (q.get(k) or [''])[0].strip()
    if 'data_issues' not in _present(cur):
        return {'present': False, 'rows': [], 'matched': 0, 'limit': MAX_ROWS}
    where, params = [], []
    status = arg('status') or 'open'
    if status != 'any':
        if status not in STATUSES:
            raise ValueError(f'status must be one of {STATUSES + ("any",)}')
        where.append('status = ?')
        params.append(status)
    if sev := arg('severity'):
        if sev not in SEVERITIES:
            raise ValueError(f'severity must be one of {SEVERITIES}')
        where.append('severity = ?')
        params.append(sev)
    if itype := arg('type'):
        where.append('issue_type = ?')
        params.append(itype)
    if sym := arg('symbol'):
        where.append("symbol ILIKE ? ESCAPE '\\'")
        params.append('%' + sym.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%')
    if arg('new') in ('1', 'true', '24h'):
        where.append('first_seen >= now() - INTERVAL 24 HOUR')
    limit = min(int(arg('limit')) if arg('limit').isdigit() else MAX_ROWS, MAX_ROWS)
    rows = _dicts(cur, f'''SELECT issue_id, severity, issue_type, symbol, event_date, table_name,
              left(details, 20000) AS details, suggested_override, status, first_seen, last_seen, resolved_at,
              count(*) OVER () AS matched
            FROM lake.data_issues {('WHERE ' + ' AND '.join(where)) if where else ''}
            ORDER BY {SEV_RANK}, last_seen DESC NULLS LAST, symbol, issue_id LIMIT {limit}''', params)
    matched = rows[0]['matched'] if rows else 0
    for r in rows:
        del r['matched']
    return {'present': True, 'rows': rows, 'matched': matched, 'limit': limit}


PAGE = r'''<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pond Inspector</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns=%22http://www.w3.org/2000/svg%22 viewBox=%220 0 100 100%22><text y=%22.9em%22 font-size=%2290%22>🩺</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Fredoka:wght@400;600;700&display=swap" rel="stylesheet">
<style>
:root{--sky1:#bfe9ff;--sky2:#fff6d6;--ink:#2b2350;--card:#fffdf5;--line:#2b2350;--muted:#6b6490;--good:#1a9e3a;--bad:#c0392b;--hl:#fff1b8;
  --err:#ff9a8a;--warn:#ffd23f;--info:#9ad0ff;--code:#f4efe0}
*{box-sizing:border-box}
body{margin:0;font-family:Fredoka,system-ui,sans-serif;color:var(--ink);background:linear-gradient(var(--sky1),var(--sky2) 50%);min-height:100vh;overflow-x:hidden}
a{color:inherit}
header{text-align:center;padding:18px 16px 4px}
h1{margin:0;font-size:clamp(26px,5.5vw,46px);text-shadow:3px 3px 0 #ffd23f}
.tag{color:var(--muted);margin:6px auto 0;max-width:760px}
.back{display:inline-block;margin-top:8px;background:var(--card);border:3px solid var(--line);border-radius:14px;padding:3px 12px;text-decoration:none;font-weight:600;box-shadow:3px 3px 0 var(--line)}
.wrap{max-width:1100px;margin:0 auto;padding:0 16px 40px}
h2{margin:28px 0 8px}
h2 small{font-weight:400;color:var(--muted);font-size:14px}
.card{background:var(--card);border:3px solid var(--line);border-radius:18px;padding:12px 14px;box-shadow:4px 5px 0 var(--line);min-width:0}
.muted{color:var(--muted);font-size:13px}
.err{color:var(--bad);font-size:13px}
.hb{border:3px solid var(--bad);background:#ffe3e3;font-size:15px;margin-bottom:12px}
.chip{font-size:11px;padding:1px 8px;border-radius:99px;border:2px solid var(--line);display:inline-block;color:#2b2350;white-space:nowrap;background:#eee}
.chip.error{background:var(--err)}.chip.warn{background:var(--warn)}.chip.info{background:var(--info)}
.chip.open{background:#ffd9a8}.chip.auto_applied{background:#a6f0a0}.chip.overridden{background:#d9b8ff}.chip.resolved{background:#e4e4e4}
.tiles{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:10px}
@media (max-width:860px){.tiles{grid-template-columns:repeat(3,minmax(0,1fr))}}
@media (max-width:480px){.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}}
.tile{background:var(--card);border:3px solid var(--line);border-radius:16px;padding:8px 10px;box-shadow:3px 4px 0 var(--line);cursor:pointer;min-width:0}
.tile:hover{transform:translateY(-2px)}
.tile .k{font-size:13px;color:var(--muted)}
.tile b{display:block;font-size:30px;line-height:1.1;font-variant-numeric:tabular-nums}
.tile.error{background:var(--err);color:#2b2350}.tile.warn{background:var(--warn);color:#2b2350}.tile.info{background:var(--info);color:#2b2350}
.tile.error .k,.tile.warn .k,.tile.info .k{color:#2b2350b0}
.tile.tick b{animation:tick .5s}
@keyframes tick{40%{transform:scale(1.25)}}
.empty{text-align:center;padding:26px 14px;font-size:16px}
.empty .big{font-size:56px;display:block;animation:bob 2s ease-in-out infinite}
@keyframes bob{50%{transform:translateY(-6px)}}
.scroll{overflow-x:auto;max-width:100%}
table.data{border-collapse:collapse;font-size:12px;width:100%}
table.data th,table.data td{padding:3px 7px;border-bottom:1px solid #2b235022;text-align:left;white-space:nowrap;max-width:300px;overflow:hidden;text-overflow:ellipsis}
table.data th{position:sticky;top:0;background:var(--card);border-bottom:2px solid var(--line);z-index:1}
table.data td.num,table.data th.num{text-align:right;font-variant-numeric:tabular-nums}
table.data tr.click{cursor:pointer}
table.data tr.click:hover td{background:#ffe3a0}
table.data tr.open td{background:var(--hl)}
table.data td.zero{color:var(--muted);opacity:.5}
table.data td.cell{cursor:pointer}
table.data td.cell:hover{outline:2px solid var(--line);outline-offset:-2px}
table.data tr.more td{white-space:normal;max-width:none;background:var(--hl);padding:8px 10px}
.tall{max-height:640px;overflow:auto}
.controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:4px 0 10px}
select,input{font:inherit;border:3px solid var(--line);border-radius:12px;padding:3px 10px;background:#fff;color:#2b2350;min-width:0}
input[type=search]{width:min(200px,100%)}
label.cb{display:inline-flex;gap:4px;align-items:center;font-size:14px}
button{font:inherit;font-weight:600;border:3px solid var(--line);border-radius:12px;padding:2px 10px;background:#ffd23f;color:#2b2350;cursor:pointer;box-shadow:2px 2px 0 var(--line)}
button:active{transform:translate(2px,2px);box-shadow:none}
pre{margin:4px 0;background:var(--code);border:2px solid #2b235033;border-radius:10px;padding:8px;font-size:12px;overflow:auto;max-height:340px;white-space:pre-wrap;overflow-wrap:anywhere}
.ov{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px}
.ov code{flex:1 1 300px;background:var(--code);border:2px solid #2b235033;border-radius:10px;padding:4px 8px;font-size:12px;overflow-wrap:anywhere}
.mono{font-family:ui-monospace,monospace}
.two{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.6fr);gap:12px}
@media (max-width:760px){.two{grid-template-columns:minmax(0,1fr)}}
footer{text-align:center;color:var(--muted);font-size:12px;margin-top:30px}
@media (prefers-color-scheme:dark){:root{--sky1:#0f1636;--sky2:#2a2350;--ink:#f3eeff;--card:#2b2650;--line:#0b0820;--muted:#b8b0e0;--hl:#3f3566;--code:#1b1638}
  select,input{background:#1b1638;color:#f3eeff}table.data tr.click:hover td{background:#4a3f2a}pre,.ov code{border-color:#ffffff22}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:0s!important;animation-iteration-count:1!important}}
</style></head>
<body>
<header><h1>🩺 The Pond Inspector</h1>
<div class="tag">Every data anomaly the daily event resolution found, plus the bronze rows a reject rule keeps out of silver.</div>
<a class="back" href="./">← back to the pond</a> <a class="back" href="lake">🔬 under the pond</a> <a class="back" href="stack">🏗️ the whole stack</a> <a class="back" href="api">📡 API traffic</a></header>
<div class="wrap">
  <div id="banner"></div>
  <h2>📋 At a glance <small id="sub"></small></h2>
  <div class="tiles" id="tiles"></div>

  <h2>🧮 By type and severity <small>open issues · click a number to filter the list</small></h2>
  <div class="card" id="matrix"><span class="muted">loading…</span></div>

  <h2>🔎 Issues <small id="listsub"></small></h2>
  <div class="card">
    <div class="controls">
      <select id="fstatus" aria-label="status"><option value="open">open</option><option value="auto_applied">auto_applied</option><option value="overridden">overridden</option><option value="resolved">resolved</option><option value="any">any status</option></select>
      <select id="fsev" aria-label="severity"><option value="">any severity</option><option>error</option><option>warn</option><option>info</option></select>
      <select id="ftype" aria-label="issue type"><option value="">any type</option></select>
      <input id="fsym" type="search" placeholder="symbol" aria-label="symbol">
      <label class="cb"><input type="checkbox" id="fnew"> new in 24 h</label>
      <button id="freset">reset</button>
    </div>
    <div id="list"><span class="muted">loading…</span></div>
  </div>

  <h2>🚧 Quarantine <small id="qsub">bronze rows a reject rule (contracts.py) keeps out of their lake.silver view</small></h2>
  <div class="two">
    <div class="card" id="qcounts"><span class="muted">loading…</span></div>
    <div class="card" id="qlatest"><span class="muted">loading…</span></div>
  </div>
  <footer>read-only · refreshes every 60 s · <span id="ts"></span></footer>
</div>
<script>
const $=id=>document.getElementById(id);
const fmt=n=>n==null?'—':Number(n).toLocaleString();
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function get(u){const r=await fetch(u);const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j}
function ago(t){if(!t)return '—';const d=(Date.now()-new Date(String(t).replace(' ','T')))/1000;if(isNaN(d))return esc(t);
  if(d<90)return 'just now';if(d<5400)return Math.round(d/60)+' min ago';if(d<129600)return Math.round(d/3600)+' h ago';return Math.round(d/86400)+' d ago'}
const day=t=>t?String(t).slice(0,10):'';
function parse(s){try{return JSON.parse(s)}catch(e){return null}}
function shortDetails(s){const j=parse(s);if(j&&typeof j==='object'&&!Array.isArray(j))
  return Object.entries(j).slice(0,4).map(([k,v])=>`${k}=${typeof v==='object'&&v!==null?JSON.stringify(v):v}`).join(' · ').slice(0,160);
  return String(s??'').slice(0,160)}
function pretty(s){const j=parse(s);return j==null?String(s??''):JSON.stringify(j,null,2)}
let expanded=new Set(), rowsById={}, lastTiles={}, timer=null;
const F={status:$('fstatus'),severity:$('fsev'),type:$('ftype'),symbol:$('fsym'),new:$('fnew')};
function setFilters(o){for(const[k,v]of Object.entries(o)){if(k==='new')F.new.checked=!!v;else F[k].value=v}loadList()}

function tile(key,label,val,cls,filt){const changed=lastTiles[key]!=null&&lastTiles[key]!==val;lastTiles[key]=val;
  return `<div class="tile ${cls||''} ${changed?'tick':''}" data-f='${esc(JSON.stringify(filt||{}))}' title="show these"><span class="k">${label}</span><b>${fmt(val)}</b></div>`}
function emptyState(icon,html){return `<div class="empty"><span class="big">${icon}</span>${html}</div>`}

async function loadSummary(){
  let s;
  try{s=await get('api/issues/summary');const h=s.check_data;
    $('banner').innerHTML=h&&!h.ok?`<div class="card err hb">🚨 <b>check_data heartbeat:</b> ${esc(h.reason)} <span class="muted">(data/check_data_last.json; morning.sh runs scripts/check_data.py --quick on weekdays)</span></div>`:''}
  catch(e){$('banner').innerHTML=`<div class="card err">Couldn't read the lake: ${esc(e.message)}</div>`;return}
  const t=s.tiles;
  if(!t){$('tiles').innerHTML='';$('sub').textContent='';
    $('matrix').innerHTML=emptyState('🥚','The <b>data_issues</b> table doesn\'t exist in this lake yet.<div class="muted">A writer creates it on its next start; the daily resolution pass in scripts/derive.py fills it.</div>')}
  else{
    $('sub').textContent=(t.total?`${fmt(t.total)} issues tracked · last seen ${ago(t.last_seen)}`:'')
      +(s.check_data&&s.check_data.ok?` · check_data ${s.check_data.mode} ${ago(s.check_data.finished_at)}, exit 0`:'');
    $('tiles').innerHTML=tile('e','open errors',t.open_error,'error',{status:'open',severity:'error'})+tile('w','open warnings',t.open_warn,'warn',{status:'open',severity:'warn'})
      +tile('i','open info',t.open_info,'info',{status:'open',severity:'info'})+tile('n','new in 24 h',t.new_24h,'',{status:'any',severity:'',new:1})
      +tile('a','auto-applied',t.auto_applied,'',{status:'auto_applied',severity:''})+tile('r','resolved in 7 d',t.resolved_7d,'',{status:'resolved',severity:''});
    document.querySelectorAll('.tile').forEach(el=>el.onclick=()=>setFilters({type:'',symbol:'',new:0,...JSON.parse(el.dataset.f)}));
    if(!t.total)$('matrix').innerHTML=emptyState('🦆','All quiet: no issues recorded yet.<div class="muted">The daily resolution pass (scripts/derive.py) fills this queue; until it first runs the table stays empty.</div>');
    else renderMatrix(s.by_type);
    const cur=F.type.value, types=[...new Set(s.by_type.map(r=>r.issue_type))];
    F.type.innerHTML='<option value="">any type</option>'+types.map(x=>`<option${x===cur?' selected':''}>${esc(x)}</option>`).join('')+(cur&&!types.includes(cur)?`<option selected>${esc(cur)}</option>`:'');
  }
  renderQuarantine(s.quarantine);
}
function renderMatrix(rows){
  const types={};rows.forEach(r=>{(types[r.issue_type]??={error:0,warn:0,info:0,total:0,new_24h:0,open:0});const x=types[r.issue_type];
    if(r.severity in x)x[r.severity]+=r.open;x.open+=r.open;x.total+=r.total;x.new_24h+=r.new_24h});
  const names=Object.keys(types).sort((a,b)=>types[b].open-types[a].open||a.localeCompare(b));
  const cell=(ty,sev,n)=>`<td class="num cell ${n?'':'zero'}" data-t="${esc(ty)}" data-s="${sev}">${n?`<span class="chip ${sev}">${fmt(n)}</span>`:'·'}</td>`;
  $('matrix').innerHTML=`<div class="scroll"><table class="data"><tr><th>issue_type</th><th class="num">error</th><th class="num">warn</th><th class="num">info</th><th class="num">open</th><th class="num">new 24 h</th><th class="num">all statuses</th></tr>`
    +names.map(n=>{const x=types[n];return `<tr><td><b>${esc(n)}</b></td>${cell(n,'error',x.error)}${cell(n,'warn',x.warn)}${cell(n,'info',x.info)}${cell(n,'',x.open)}<td class="num">${fmt(x.new_24h)}</td><td class="num cell" data-t="${esc(n)}" data-s="" data-any="1">${fmt(x.total)}</td></tr>`}).join('')+'</table></div>';
  $('matrix').querySelectorAll('td.cell').forEach(td=>td.onclick=()=>setFilters({status:td.dataset.any?'any':'open',severity:td.dataset.s,type:td.dataset.t,symbol:'',new:0}));
}
function renderQuarantine(q){
  if(!q){$('qcounts').innerHTML=emptyState('🥚','No <b>silver.quarantine</b> view in this lake yet.<div class="muted">A writer creates it on its next start (lake_views.py).</div>');$('qlatest').innerHTML='';return}
  const scan=q.computed_at?`counted ${ago(q.computed_at)} · cached ${Math.round(q.ttl_s/60)} min (a full bronze scan)`:'';
  const when=q.summary_at?`counted by scripts/derive.py ${ago(q.summary_at)} (lake.quarantine_summary)`
    +(q.not_counted.length?` · ${q.not_counted.join(', ')} from the view${q.computed_at?' '+ago(q.computed_at):''}`:''):scan;
  $('qsub').textContent='bronze rows a reject rule (contracts.py) keeps out of their lake.silver view'+(when?' · '+when:'')+(q.pending?' · scanning the view…':'');
  if(q.error&&!q.counts){$('qcounts').innerHTML=`<div class="err">Couldn't count silver.quarantine: ${esc(q.error)}</div>`;$('qlatest').innerHTML='';return}
  if(!q.counts){$('qcounts').innerHTML=emptyState('⏳','Counting quarantined rows…<div class="muted">silver.quarantine is a view over every bronze table with rules; the first count takes ~30 s.</div>');$('qlatest').innerHTML='';return}
  if(!q.counts.length){$('qcounts').innerHTML=emptyState('🧼','Nothing quarantined.<div class="muted">Every bronze row passes the reject rules, so silver has them all.</div>');$('qlatest').innerHTML='<span class="muted">no rows</span>';return}
  $('qcounts').innerHTML=`<div class="muted">rows by table and rule</div><div class="scroll"><table class="data"><tr><th>table_name</th><th>rule</th><th class="num">rows</th></tr>`
    +q.counts.map(r=>`<tr><td>${esc(r.table_name)}${r.live?' <span class="muted">(view)</span>':''}</td><td>${esc(r.rule)}</td><td class="num">${fmt(r.n)}</td></tr>`).join('')+'</table></div>';
  if(!q.latest.length){$('qlatest').innerHTML=q.error?`<div class="err">Couldn't scan silver.quarantine for samples: ${esc(q.error)}</div>`
    :emptyState('⏳',q.pending?'Loading sample rows…<div class="muted">a scan of silver.quarantine, ~30 s the first time.</div>':'No sample rows yet.');return}
  $('qlatest').innerHTML=`<div class="muted">sample rows (up to 5 per rule, lowest row_key first)</div><div class="scroll"><table class="data"><tr><th>table_name</th><th>rule</th><th>row_key</th><th>row_json</th></tr>`
    +q.latest.map(r=>`<tr><td>${esc(r.table_name)}</td><td>${esc(r.rule)}</td><td class="mono">${esc(r.row_key)}</td><td class="mono" title="${esc(r.row_json)}">${esc(r.row_json)}${r.row_len>300?'…':''}</td></tr>`).join('')+'</table></div>';
}

async function loadList(){
  const p=new URLSearchParams({status:F.status.value,severity:F.severity.value,type:F.type.value,symbol:F.symbol.value.trim()});
  if(F.new.checked)p.set('new','1');
  let d;
  try{d=await get('api/issues/list?'+p)}catch(e){$('list').innerHTML=`<div class="err">${esc(e.message)}</div>`;return}
  if(!d.present){$('list').innerHTML='<span class="muted">No data_issues table yet.</span>';$('listsub').textContent='';return}
  $('listsub').textContent=d.matched>d.rows.length?`showing ${fmt(d.rows.length)} of ${fmt(d.matched)} · narrow the filters to see the rest`:`${fmt(d.matched)} matching`;
  if(!d.rows.length){$('list').innerHTML=emptyState('🌿','No issues match these filters.');return}
  rowsById={};d.rows.forEach(r=>rowsById[r.issue_id]=r);
  $('list').innerHTML=`<div class="scroll tall"><table class="data"><tr><th>severity</th><th>issue_type</th><th>symbol</th><th>event_date</th><th>table_name</th><th>details</th><th>first_seen</th><th>last_seen</th><th>status</th></tr>`
    +d.rows.map(r=>row(r)).join('')+'</table></div>';
  $('list').querySelectorAll('tr.click').forEach(tr=>tr.onclick=()=>{const id=tr.dataset.id;expanded.has(id)?expanded.delete(id):expanded.add(id);
    const next=tr.nextElementSibling;if(next&&next.classList.contains('more')){next.remove();tr.classList.remove('open')}else{tr.insertAdjacentHTML('afterend',more(rowsById[id]));tr.classList.add('open');wireCopy(tr.nextElementSibling)}});
  $('list').querySelectorAll('tr.more').forEach(wireCopy);
}
function row(r){const open=expanded.has(r.issue_id);
  return `<tr class="click ${open?'open':''}" data-id="${esc(r.issue_id)}"><td><span class="chip ${esc(r.severity)}">${esc(r.severity)}</span></td><td>${esc(r.issue_type)}</td><td><b>${esc(r.symbol)}</b></td><td>${esc(day(r.event_date))}</td><td>${esc(r.table_name)}</td><td title="${esc(r.details)}">${esc(shortDetails(r.details))}</td><td title="${esc(r.first_seen)}">${ago(r.first_seen)}</td><td title="${esc(r.last_seen)}">${ago(r.last_seen)}</td><td><span class="chip ${esc(r.status)}">${esc(r.status)}</span></td></tr>`+(open?more(r):'')}
function more(r){
  return `<tr class="more"><td colspan="9"><div class="muted">issue_id <span class="mono">${esc(r.issue_id)}</span>${r.resolved_at?` · resolved ${esc(r.resolved_at)}`:''}</div><pre>${esc(pretty(r.details))}</pre>`
   +(r.suggested_override?`<div class="ov"><span class="muted">suggested override (overrides/corporate_events.csv)</span><code>${esc(r.suggested_override)}</code><button class="copy" data-v="${esc(r.suggested_override)}">📋 copy</button></div>`:'<div class="muted">no suggested override</div>')+'</td></tr>'}
function wireCopy(tr){tr.querySelectorAll('button.copy').forEach(b=>b.onclick=async e=>{e.stopPropagation();const v=b.dataset.v;
  try{await navigator.clipboard.writeText(v)}catch(_){const ta=document.createElement('textarea');ta.value=v;document.body.appendChild(ta);ta.select();document.execCommand('copy');ta.remove()}
  b.textContent='✅ copied';setTimeout(()=>b.textContent='📋 copy',1500)})}

let symTimer=null;
F.status.onchange=F.severity.onchange=F.type.onchange=F.new.onchange=loadList;
F.symbol.oninput=()=>{clearTimeout(symTimer);symTimer=setTimeout(loadList,300)};
$('freset').onclick=()=>setFilters({status:'open',severity:'',type:'',symbol:'',new:0});
async function refresh(){await Promise.all([loadSummary(),loadList()]);$('ts').textContent='updated '+new Date().toLocaleTimeString()}
refresh();setInterval(refresh,60000);
</script>
</body></html>
'''
