"""Parameter grid sweep, robustness summary, entry-timing jitter and walk-forward for Optlab configs.

    cd backtest && uv run python -m optlab.cli sweep CFG --grid options.put_delta=0.10:0.25:0.05 \
        --grid options.target_dte=30,45,60 --link "options.dte_min=options.target_dte-9" \
        --target sharpe --constraint "max_drawdown > -0.55" [--jitter 10] [--wf-splits 2] [-j 6] [--out DIR]

Every run goes through configio exactly as `optlab.cli run` does (parse -> resolve -> execute), so a 1x1 grid of a
config reproduces `run` bit for bit. Runs fan out to `-j` spawned worker processes; each worker keeps the
process-level caches (webapp.api._stores per ticker, data._gmemo), so later runs in a worker skip the lake reads.
Nothing is written to the lake. docs/CLI.md (syntax) and docs/DEBUGGING.md §10b (checks, baselines).
"""
from __future__ import annotations

import ast
import copy
import csv
import json
import math
import multiprocessing as mp
import operator
import os
import random
import re
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from decimal import Decimal
from html import escape
from itertools import product
from pathlib import Path
from typing import Any

from optlab import configio as C

WORKER_MEMORY = '3GB'          # DuckDB memory_limit per worker unless DUCKDB_MEMORY_LIMIT is set
MINIMIZE = {'volatility', 'ulcer_index', 'longest_dd_days', 'interest_paid', 'fees', 'margin_calls', 'drawdown',
            'max_loan', 'max_gross_leverage', 'cvar_95_abs'}
# sharpe = rf 0 (QuantStats); sharpe_excess = net of the mean 1M T-bill over the run (= report.metrics.sharpe)
ALIASES = {'equity': 'final_equity', 'maxdd': 'max_drawdown', 'dd': 'max_drawdown', 'sharpe_rf0': 'sharpe',
           'sharpe_rf': 'sharpe_excess', 'excess_sharpe': 'sharpe_excess'}
OPS = {'<': operator.lt, '<=': operator.le, '>': operator.gt, '>=': operator.ge, '==': operator.eq,
       '!=': operator.ne}


# ------------------------------------------------------------------------------------------- parsing

def parse_value(s: str) -> Any:
    t = s.strip()
    lo = t.lower()
    if lo in ('null', 'none'):
        return None
    if lo in ('true', 'false'):
        return lo == 'true'
    if re.fullmatch(r'[+-]?\d+', t):
        return int(t)
    try:
        return float(t)
    except ValueError:
        return t.strip('"\'')


_RANGE = re.compile(r'^([+-]?[\d.]+):([+-]?[\d.]+):([+-]?[\d.]+)$')


def parse_values(spec: str) -> list:
    """'0.1,0.2,null' and ranges 'lo:hi:step' (inclusive, exact decimal steps)."""
    out = []
    for tok in spec.split(','):
        tok = tok.strip()
        if not tok:
            continue
        m = _RANGE.match(tok)
        if m:
            lo, hi, st = (Decimal(x) for x in m.groups())
            if st <= 0:
                raise ValueError(f'{tok}: step must be > 0')
            ints = all('.' not in x for x in m.groups())
            v = lo
            while v <= hi:
                out.append(int(v) if ints else float(v))
                v += st
        else:
            out.append(parse_value(tok))
    if not out:
        raise ValueError(f'{spec!r}: no values')
    return out


def parse_grid(items: list[str]) -> list[tuple[str, list]]:
    dims = []
    for it in items or []:
        path, eq, vals = it.partition('=')
        if not eq or not path.strip():
            raise ValueError(f'--grid {it!r}: expected path=v1,v2,... (e.g. options.put_delta=0.1,0.15)')
        dims.append((path.strip(), parse_values(vals)))
    paths = [p for p, _ in dims]
    if len(set(paths)) != len(paths):
        raise ValueError('--grid: a path is given twice')
    return dims


def parse_link(items: list[str]) -> list[tuple[str, str, ast.Expression]]:
    out = []
    for it in items or []:
        path, eq, expr = it.partition('=')
        if not eq:
            raise ValueError(f'--link {it!r}: expected path=expression (e.g. options.dte_min=options.target_dte-9)')
        try:
            tree = ast.parse(expr.strip(), mode='eval')
        except SyntaxError as e:
            raise ValueError(f'--link {it!r}: {e.msg}') from e
        out.append((path.strip(), expr.strip(), tree))
    return out


def parse_constraint(s: str) -> tuple[str, str, Any]:
    m = re.match(r'^\s*([\w.]+)\s*(<=|>=|==|!=|<|>)\s*(\S+)\s*$', s)
    if not m:
        raise ValueError(f'--constraint {s!r}: expected "<stat> <op> <number>", e.g. "max_drawdown > -0.5"')
    return m.group(1), m.group(2), parse_value(m.group(3))


# ------------------------------------------------------------------------------------------- config paths

def _seg(container, k: str):
    return int(k) if isinstance(container, list) else k


def get_path(doc: dict, path: str) -> Any:
    cur = doc
    for k in path.split('.'):
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        elif isinstance(cur, list) and k.isdigit() and int(k) < len(cur):
            cur = cur[int(k)]
        else:
            raise KeyError(path)
    return cur


def set_path(doc: dict, path: str, v: Any) -> None:
    parts = path.split('.')
    cur = doc
    for k in parts[:-1]:
        nxt = cur[_seg(cur, k)] if (isinstance(cur, list) or k in cur) else None
        if nxt is None:
            raise KeyError(f'{path}: {k} is missing or null in the config')
        cur = nxt
    cur[_seg(cur, parts[-1])] = v


_FUNCS = {'min': min, 'max': max, 'round': round, 'int': int, 'float': float, 'abs': abs}
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}


def eval_expr(node, doc: dict) -> Any:
    """Arithmetic over numbers and dotted config paths (options.target_dte), plus min/max/round/int/float/abs."""
    if isinstance(node, ast.Expression):
        return eval_expr(node.body, doc)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, type(None))):
        return node.value
    if isinstance(node, (ast.Name, ast.Attribute)):
        parts = []
        while isinstance(node, ast.Attribute):
            parts.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            raise ValueError('bad reference')
        parts.append(node.id)
        return get_path(doc, '.'.join(reversed(parts)))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        return _BIN[type(node.op)](eval_expr(node.left, doc), eval_expr(node.right, doc))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        v = eval_expr(node.operand, doc)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        return _FUNCS[node.func.id](*(eval_expr(a, doc) for a in node.args))
    raise ValueError(f'unsupported expression: {ast.unparse(node)}')


def base_doc(path: str) -> dict:
    """The config, fully resolved (every field explicit), without name/description/tags/expect."""
    r = C.load(path)
    d = r.doc(expect={})
    for k in ('name', 'description', 'tags', 'expect', 'source'):
        d.pop(k, None)
    return d, r


def window_target(doc: dict) -> dict:
    return doc['portfolio'] if doc['kind'] == 'portfolio' else doc['options']


def with_window(doc: dict, start: str | None = None, end: str | None = None) -> dict:
    """doc with start/end replaced (the portfolio's, and the overlay's copy so it doesn't warn)."""
    d = copy.deepcopy(doc)
    for tgt in (window_target(d), d.get('options') if d['kind'] == 'portfolio' else None):
        if tgt is None:
            continue
        if start:
            tgt['start'] = start
        if end:
            tgt['end'] = end
    return d


def cell_doc(base: dict, params: dict, links) -> dict:
    d = copy.deepcopy(base)
    for p, v in params.items():
        set_path(d, p, v)
    for p, _, tree in links:
        set_path(d, p, eval_expr(tree, d))
    return d


# ------------------------------------------------------------------------------------------- workers

def _init_worker(mem: str) -> None:
    os.environ.setdefault('DUCKDB_MEMORY_LIMIT', mem)
    import warnings
    warnings.simplefilter('ignore')


def run_one(job: dict) -> dict:
    """One config run in this process (configio, like `optlab.cli run`); never raises."""
    t0 = time.perf_counter()
    out = {k: v for k, v in job.items() if k != 'doc'}
    try:
        r = C.resolve(C.parse(job['doc']))
        o = C.execute(r)
        out['stats'] = {k: v for k, v in o.stats.items() if v is None or isinstance(v, (int, float, str, bool))}
        rep = o.payload.get('report') or {}
        out['report'] = {k: v for k, v in (rep.get('metrics') or {}).items() if isinstance(v, (int, float))}
        out['warnings'] = o.payload.get('warnings') or []
        out['error'] = None
    except C.ConfigError as e:
        out.update(stats={}, report={}, warnings=[], error='; '.join(e.errors))
    except Exception as e:  # noqa: BLE001 - one broken cell must not stop the sweep
        out.update(stats={}, report={}, warnings=[], error=f'{type(e).__name__}: {e}')
    out['seconds'] = time.perf_counter() - t0
    out['pid'] = os.getpid()
    return out


class Runner:
    def __init__(self, j: int, quiet: bool = False):
        self.j, self.quiet, self.n_done = j, quiet, 0
        self.ex = None
        if j > 1:
            self.ex = ProcessPoolExecutor(max_workers=j, mp_context=mp.get_context('spawn'),
                                          initializer=_init_worker, initargs=(WORKER_MEMORY,))
        else:
            _init_worker(WORKER_MEMORY)

    def run(self, jobs: list[dict], target: str) -> list[dict]:
        if not jobs:
            return []
        t0 = time.perf_counter()
        res: dict[int, dict] = {}
        if self.ex is None:
            it = ((i, run_one(jb)) for i, jb in enumerate(jobs))
        else:
            futs = {self.ex.submit(run_one, jb): i for i, jb in enumerate(jobs)}
            it = ((futs[f], f.result()) for f in as_completed(futs))
        for i, row in it:
            res[i] = row
            if not self.quiet:
                v = metric(row, target)
                print(f"  [{len(res):>3}/{len(jobs)}] {row['phase']:<9} {row.get('desc', ''):<48} "
                      + (f"ERROR {row['error'][:60]}" if row['error'] else f"{target} {_num(v)}")
                      + f"  ({row['seconds']:.1f} s, {time.perf_counter() - t0:.0f} s)", file=sys.stderr)
        return [res[i] for i in range(len(jobs))]

    def close(self):
        if self.ex is not None:
            self.ex.shutdown(cancel_futures=True)


# ------------------------------------------------------------------------------------------- metrics

def metric(row: dict, key: str) -> float | None:
    """A stat (engine stats first, then report.metrics; `report.<k>` forces the QuantStats one); None if missing."""
    if not row or row.get('error'):
        return None
    key = ALIASES.get(key, key)
    st, rep = row.get('stats') or {}, row.get('report') or {}
    if key == 'drawdown':                       # LEAN-style positive drawdown
        v = st.get('max_drawdown')
        v = None if v is None else -v
    elif key.startswith(('report.', 'qs.')):
        v = rep.get(key.split('.', 1)[1])
    else:
        v = st.get(key)
        if v is None:
            v = rep.get(key)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def bench_value(row: dict, key: str) -> float | None:
    """The run's own benchmark (bench_<key> in the engine stats: SPY for a portfolio, the underlying for options)."""
    key = ALIASES.get(key, key)
    st = row.get('stats') or {}
    if key == 'final_equity' and st.get('bench_total_return') is not None and st.get('total_return') is not None:
        cap = st['final_equity'] / (1 + st['total_return'])
        return cap * (1 + st['bench_total_return'])
    return metric({'stats': {key: st.get(f'bench_{key}')}}, key)


def check(row: dict, cons) -> list[str]:
    fails = []
    if row.get('phase') not in ('buyhold', 'wf_bh') and (row.get('stats') or {}).get('trades') == 0:
        fails.append('no trades')       # a cash-only cell (e.g. an impossible filter) is not a strategy result
    for k, op, v in cons:
        got = metric(row, k)
        if got is None or v is None or not OPS[op](got, v):
            fails.append(f'{k} {op} {v} ({_num(got)})')
    return fails


def better(a, b, maximize: bool) -> bool:
    return (a > b) if maximize else (a < b)


def rank_key(row: dict, target: str, maximize: bool):
    v = metric(row, target)
    err = 2 if row.get('error') else 1 if v is None else 0
    return (err, 0 if row.get('ok') else 1, 0 if v is None else (-v if maximize else v))


def _q(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * p
    f = math.floor(k)
    c = min(f + 1, len(xs) - 1)
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def disp(vals: list[float]) -> dict:
    if not vals:
        return {}
    out = {'n': len(vals), 'mean': statistics.fmean(vals), 'median': statistics.median(vals),
           'min': min(vals), 'max': max(vals), 'q25': _q(vals, 0.25), 'q75': _q(vals, 0.75)}
    out['iqr'] = out['q75'] - out['q25']
    out['std'] = statistics.stdev(vals) if len(vals) > 1 else 0.0
    out['range'] = out['max'] - out['min']
    return out


# ------------------------------------------------------------------------------------------- formatting

def _num(v, kind: str = '') -> str:
    if v is None:
        return '-'
    if isinstance(v, str):
        return v
    if kind == 'money' or abs(v) >= 1000:
        return f'{v:,.2f}'
    if kind == 'pct':
        return f'{v * 100:+.2f}%'
    return f'{v:.4f}'


def _pv(v) -> str:
    return 'null' if v is None else f'{v:g}' if isinstance(v, float) else str(v)


def short_names(paths: list[str]) -> dict[str, str]:
    last = [p.split('.')[-1] for p in paths]
    return {p: (s if last.count(s) == 1 else p) for p, s in zip(paths, last)}


def table(rows: list[list[str]], head: list[str], right: set[int]) -> list[str]:
    w = [max(len(str(r[i])) for r in rows + [head]) for i in range(len(head))]
    fmt = lambda r: '  '.join(str(c).rjust(w[i]) if i in right else str(c).ljust(w[i]) for i, c in enumerate(r))
    return [fmt(head), '  '.join('-' * n for n in w)] + [fmt(r) for r in rows]


# ------------------------------------------------------------------------------------------- analysis

def robustness(rows: list[dict], dims, target: str, maximize: bool, base_cell) -> dict:
    """Best cell, target median/IQR over the grid, the best cell's ±1-step neighbours, benchmark beat share."""
    good = [r for r in rows if metric(r, target) is not None and 'no trades' not in (r.get('fails') or [])]
    vals = [metric(r, target) for r in good]
    out: dict = {'target': target, 'direction': 'maximize' if maximize else 'minimize',
                 'cells': len(rows), 'ok_cells': sum(1 for r in rows if r.get('ok')),
                 'errors': sum(1 for r in rows if r.get('error')), 'distribution': disp(vals)}
    if not good:
        return out
    pool = [r for r in good if r.get('ok')] or good
    out['best_from'] = 'cells passing the constraints' if any(r.get('ok') for r in good) else \
        'all cells (none passed the constraints)'
    best = min(pool, key=lambda r: rank_key(r, target, maximize))
    bv = metric(best, target)
    out['best'] = {'params': best['params'], 'cell': best['cell'], 'target': bv}
    by_cell = {tuple(r['cell']): r for r in rows}
    nbs = []
    for d, (path, values) in enumerate(dims):
        for step in (-1, 1):
            c = list(best['cell'])
            c[d] += step
            if 0 <= c[d] < len(values):
                r = by_cell.get(tuple(c))
                v = metric(r, target) if r else None
                drop = None if v is None else (bv - v if maximize else v - bv)
                nbs.append({'param': path, 'value': values[c[d]], 'target': v, 'drop': drop,
                            'drop_pct': None if drop is None or not bv else drop / abs(bv), 'ok': bool(r and r.get('ok')),
                            'sampled': r is not None})
    out['neighbours'] = nbs
    drops = [n['drop'] for n in nbs if n['drop'] is not None]
    iqr = out['distribution'].get('iqr') or 0.0
    if drops:
        med = statistics.median(drops)
        out['neighbour_drop'] = {'median': med, 'max': max(drops), 'mean': statistics.fmean(drops),
                                 'median_in_iqr': med / iqr if iqr else None}
        r_ = med / iqr if iqr else 0.0
        out['verdict'] = ('plateau' if r_ <= 0.5 and max(drops) <= iqr else 'spike' if r_ >= 1.0 else 'ridge')
    # smoothed: mean of each cell and its ±1 neighbours (the robust choice, not the luckiest)
    sm = []
    for r in pool:
        vs = [metric(r, target)]
        for d, (_, values) in enumerate(dims):
            for step in (-1, 1):
                c = list(r['cell'])
                c[d] += step
                n = by_cell.get(tuple(c))
                if n is not None and metric(n, target) is not None:
                    vs.append(metric(n, target))
        sm.append((statistics.fmean(vs), r))
    sv, sr = (max if maximize else min)(sm, key=lambda x: x[0])
    out['best_smoothed'] = {'params': sr['params'], 'neighbourhood_mean': sv, 'target': metric(sr, target)}
    ranked = sorted(rows, key=lambda r: rank_key(r, target, maximize))
    if base_cell is not None and tuple(base_cell) in by_cell:
        br = by_cell[tuple(base_cell)]
        out['base'] = {'params': br['params'], 'target': metric(br, target), 'ok': br.get('ok'),
                       'rank': ranked.index(br) + 1, 'of': len(rows),
                       'percentile': sum(1 for v in vals if not better(v, metric(br, target) or 0, maximize))
                       / len(vals) if metric(br, target) is not None else None}
    bench = [(metric(r, target), bench_value(r, target)) for r in good]
    bench = [(v, b) for v, b in bench if b is not None]
    if bench:
        out['beat_bench'] = {'share': sum(1 for v, b in bench if better(v, b, maximize)) / len(bench),
                             'bench': statistics.median(b for _, b in bench), 'n': len(bench)}
    return out


def find_base_cell(dims, base: dict):
    cell = []
    for path, values in dims:
        try:
            bv = get_path(base, path)
        except KeyError:
            return None
        for i, v in enumerate(values):
            if v == bv or (isinstance(v, (int, float)) and isinstance(bv, (int, float)) and
                           not isinstance(v, bool) and math.isclose(v, bv, rel_tol=1e-12, abs_tol=1e-12)):
                cell.append(i)
                break
        else:
            return None
    return cell


def sample_cells(dims, n: int, seed: int) -> list[tuple]:
    """`n` distinct cells of the grid drawn uniformly with random.Random(seed), in grid order (all of them when
    n >= the grid size). Cells are decoded from flat indices, so the full product is never built."""
    sizes = [len(v) for _, v in dims]
    total = math.prod(sizes)
    if n >= total:
        return list(product(*[range(k) for k in sizes]))
    out = []
    for flat in sorted(random.Random(seed).sample(range(total), n)):
        c = []
        for k in reversed(sizes):
            flat, r = divmod(flat, k)
            c.append(r)
        out.append(tuple(reversed(c)))
    return out


def halving_window(base: dict, frac: float) -> tuple[str, str]:
    """The first `frac` of the base window's sessions: successive halving's short screening window."""
    w = window_target(base)
    ss = sessions_between(w['start'], w.get('end'))
    k = max(2, min(len(ss), round(len(ss) * frac)))
    return ss[0], ss[k - 1]


def sessions_between(start: str, end: str | None) -> list[str]:
    from optlab import data
    s = data.sessions()
    d = s.trade_date
    m = d >= start
    if end:
        m &= d <= end
    return [f'{x:%Y-%m-%d}' for x in d[m]]


def wf_folds(a, base: dict) -> list[dict]:
    folds = []
    for spec in a.walk_forward or []:
        for f in re.split(r'[;]', spec):
            f = f.strip()
            if not f:
                continue
            parts = [p.strip() for p in f.split(',')]
            if len(parts) != 2 or any(p.count(':') != 1 for p in parts):
                raise ValueError(f'--walk-forward {f!r}: expected TRAIN_START:TRAIN_END,TEST_START:TEST_END')
            (a0, a1), (b0, b1) = (p.split(':') for p in parts)
            folds.append({'train': (a0, a1), 'test': (b0, b1)})
    if a.wf_splits:
        w = window_target(base)
        ss = sessions_between(w['start'], w.get('end'))
        k = a.wf_splits
        n = len(ss)
        cuts = [round(i * n / (k + 1)) for i in range(k + 2)]
        chunks = [ss[cuts[i]:cuts[i + 1]] for i in range(k + 1)]
        for i in range(1, k + 1):
            tr = chunks[0:i] if a.wf_mode == 'anchored' else chunks[i - 1:i]
            folds.append({'train': (tr[0][0], tr[-1][-1]), 'test': (chunks[i][0], chunks[i][-1])})
    return folds


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3:
        return None

    def rk(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(o):
            j = i
            while j + 1 < len(o) and v[o[j + 1]] == v[o[i]]:
                j += 1
            for t in range(i, j + 1):
                r[o[t]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = rk(xs), rk(ys)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else None


# ------------------------------------------------------------------------------------------- command

MAIN_COLS = [('final_equity', 'final equity', 'money'), ('cagr', 'CAGR', 'pct'), ('max_drawdown', 'maxDD', 'pct'),
             ('sharpe_excess', 'Sharpe xs', ''), ('sharpe', 'Sharpe rf0', ''), ('options_pnl', 'opt P&L', 'money'),
             ('trades', 'trades', 'int'), ('put_assignments', 'assign', 'int'),
             ('cc_called_away', 'called', 'int'), ('margin_calls', 'mcalls', 'int')]


def _cols(rows: list[dict], target: str) -> list[tuple[str, str, str]]:
    cols = [c for c in MAIN_COLS if any(metric(r, c[0]) is not None for r in rows)]
    if ALIASES.get(target, target) not in [c[0] for c in cols]:
        cols.append((target, target, ''))
    return cols


def _cell_str(v, kind):
    if v is None:
        return '-'
    if kind == 'int':
        return f'{int(v):,}'
    return _num(v, kind)


def summarize_rows(rows: list[dict], params: list[str], target: str) -> list[dict]:
    """Flat records (params, main stats, ok, fails) for JSON/CSV."""
    out = []
    for r in rows:
        rec = {'phase': r['phase'], **{p: r['params'].get(p) for p in params}}
        rec.update({k: v for k, v in (r.get('window') or {}).items()})
        rec['target'] = metric(r, target)
        rec['ok'] = r.get('ok')
        rec['fails'] = '; '.join(r.get('fails') or [])
        rec['error'] = r.get('error')
        rec['seconds'] = round(r['seconds'], 2)
        rec.update(r.get('stats') or {})
        rec.update({f'qs_{k}': v for k, v in (r.get('report') or {}).items()})
        out.append(rec)
    return out


def cmd_sweep(a) -> int:
    t_start = time.perf_counter()
    try:
        dims = parse_grid(a.grid)
        links = parse_link(a.link)
        cons = [parse_constraint(s) for s in a.constraint or []]
        base, r0 = base_doc(a.config)
    except (ValueError, C.ConfigError) as e:
        for m in getattr(e, 'errors', [str(e)]):
            print(f'error: {m}', file=sys.stderr)
        return 1
    for w in r0.warnings:
        print(f'warning: {w}', file=sys.stderr)
    target = ALIASES.get(a.target, a.target)
    maximize = a.maximize if a.maximize is not None else target not in MINIMIZE
    paths = [p for p, _ in dims]
    names = short_names(paths)
    for p in paths + [p for p, _, _ in links]:
        try:
            get_path(base, p)
        except KeyError:
            print(f'error: {p}: no such field in the resolved config (see `optlab.cli export {a.config}`)',
                  file=sys.stderr)
            return 1

    def mk(phase, params, cell, start=None, end=None, doc=None):
        d = doc if doc is not None else cell_doc(base, params, links)
        if start or end:
            d = with_window(d, start, end)
        desc = ' '.join(f'{names[p]}={_pv(v)}' for p, v in params.items()) or 'base'
        if start or end:
            desc += f' [{start or ""}..{end or ""}]'
        return {'phase': phase, 'params': params, 'cell': cell, 'doc': d, 'desc': desc,
                'window': {'start': start, 'end': end} if (start or end) else None}

    # --search: grid = every cell; random = --samples cells drawn with --seed; halving = those samples on the first
    # --halving-frac of the window, then the best 1/--eta of them on the full window (successive halving, 2 rungs)
    search = getattr(a, 'search', None) or 'grid'
    space = math.prod(len(v) for _, v in dims) if dims else 1
    if dims and search in ('random', 'halving'):
        if not a.samples or a.samples < 1:
            print(f'error: --search {search} needs --samples N', file=sys.stderr)
            return 1
        cells = sample_cells(dims, a.samples, a.seed)
    else:
        cells = list(product(*[range(len(v)) for _, v in dims])) if dims else [()]
    cell_params = [({p: dims[d][1][c[d]] for d, (p, _) in enumerate(dims)}, list(c)) for c in cells]
    search_info = {'mode': search, 'space': space, 'cells': len(cells)} if dims else None
    if search_info and search != 'grid':
        search_info.update(samples=a.samples, seed=a.seed)
    # fail early on an invalid first cell (a typo would fail every cell)
    try:
        C.resolve(C.parse(cell_doc(base, cell_params[0][0], links)))
    except (C.ConfigError, KeyError, ValueError, TypeError) as e:
        for m in getattr(e, 'errors', [str(e)]):
            print(f'error: first cell {cell_params[0][0]}: {m}', file=sys.stderr)
        return 1
    try:
        folds = wf_folds(a, base)
    except ValueError as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    if folds and not dims:
        print('error: walk-forward needs a --grid to choose from', file=sys.stderr)
        return 1
    bh_ok = base['kind'] == 'portfolio' and not a.no_buyhold

    def bh_doc(start=None, end=None):
        d = copy.deepcopy(base)
        d['options'] = None
        d['portfolio']['rebalance'] = d['portfolio'].get('rebalance') or 'none'
        return with_window(d, start, end) if (start or end) else d

    runner, halving_rows = None, []
    if dims and search == 'halving' and len(cell_params) > 1:
        h0, h1 = halving_window(base, a.halving_frac)
        hj = [mk('halving', p, c, h0, h1) for p, c in cell_params]
        jh = max(1, min(a.j or min(os.cpu_count() or 1, 6), len(hj)))
        print(f'sweep: halving rung 0: {len(hj)} sampled cells on {h0}..{h1}, -j {jh}', file=sys.stderr)
        runner = Runner(jh, quiet=a.quiet)
        try:
            halving_rows = runner.run(hj, target)
        except KeyboardInterrupt:
            runner.close()
            print('interrupted', file=sys.stderr)
            return 130
        for r in halving_rows:
            r['fails'] = check(r, cons) if not r['error'] else ['error']
            r['ok'] = not r['fails']
        keep = max(1, math.ceil(len(halving_rows) / a.eta))
        top = sorted(halving_rows, key=lambda r: rank_key(r, target, maximize))[:keep]
        cell_params = [(r['params'], r['cell']) for r in sorted(top, key=lambda r: r['cell'])]
        search_info.update(eta=a.eta, rung0_window=[h0, h1], rung0_cells=len(halving_rows),
                           survivors=len(cell_params))
    jobs = []
    if dims or not (a.jitter or folds):
        jobs += [mk('grid', p, c) for p, c in cell_params]
    if bh_ok and (dims or not (a.jitter or folds)):
        jobs.append(mk('buyhold', {}, None, doc=bh_doc()))
    if a.jitter and a.jitter > 0:
        w = window_target(base)
        ss = sessions_between(w['start'], w.get('end'))[:a.jitter]
        for i, s in enumerate(ss):
            jb = mk('jitter', {}, None, start=s, doc=with_window(base, s))
            jb['shift'] = i
            jobs.append(jb)
    for fi, f in enumerate(folds):
        for p, c in cell_params:
            jb = mk('wf_train', p, c, *f['train'])
            jb['fold'] = fi
            jobs.append(jb)
        for ph, doc in (('wf_base', base), ('wf_bh', bh_doc() if bh_ok else None)):
            if doc is None:
                continue
            jb = mk(ph, {}, None, *f['test'], doc=with_window(doc, *f['test']))
            jb['fold'] = fi
            jobs.append(jb)
        if a.wf_test_grid:
            for p, c in cell_params:
                jb = mk('wf_test', p, c, *f['test'])
                jb['fold'] = fi
                jobs.append(jb)
    j = a.j or min(os.cpu_count() or 1, 6)
    j = max(1, min(j, len(jobs)))
    print(f'sweep: {len(cell_params) if dims else 0} cells, {len(jobs)} runs (jitter {a.jitter or 0}, '
          f'{len(folds)} walk-forward folds), -j {j}; target {target} ({"max" if maximize else "min"}imize)',
          file=sys.stderr)
    if runner is None:
        runner = Runner(j, quiet=a.quiet)
    try:
        res = runner.run(jobs, target)
        for r in res:
            r['fails'] = check(r, cons) if not r['error'] else ['error']
            r['ok'] = not r['fails']
        # walk-forward: the best train cell per fold, run on the test window
        wf_best = []
        for fi, f in enumerate(folds):
            tr = [r for r in res if r['phase'] == 'wf_train' and r['fold'] == fi]
            pool = [r for r in tr if r['ok'] and metric(r, target) is not None] or \
                [r for r in tr if metric(r, target) is not None]
            if not pool:
                continue
            b = min(pool, key=lambda r: rank_key(r, target, maximize))
            tt = [r for r in res if r['phase'] == 'wf_test' and r['fold'] == fi and r['cell'] == b['cell']]
            if not tt:
                jb = mk('wf_best', b['params'], b['cell'], *f['test'])
                jb['fold'] = fi
                wf_best.append(jb)
        extra = runner.run(wf_best, target) if wf_best else []
        for r in extra:
            r['fails'] = check(r, cons) if not r['error'] else ['error']
            r['ok'] = not r['fails']
        res += extra
    except KeyboardInterrupt:
        runner.close()
        print('interrupted', file=sys.stderr)
        return 130
    finally:
        runner.close()
    wall = time.perf_counter() - t_start

    grid_rows = [r for r in res if r['phase'] == 'grid']
    bh = next((r for r in res if r['phase'] == 'buyhold'), None)
    base_cell = find_base_cell(dims, base)
    rob = robustness(grid_rows, dims, target, maximize, base_cell) if grid_rows and dims else None
    if rob is not None and bh is not None and metric(bh, target) is not None:
        vals = [metric(r, target) for r in grid_rows if metric(r, target) is not None]
        rob['beat_buyhold'] = {'share': sum(1 for v in vals if better(v, metric(bh, target), maximize)) / len(vals),
                               'buyhold': metric(bh, target), 'n': len(vals)}
    jit = None
    jrows = sorted([r for r in res if r['phase'] == 'jitter'], key=lambda r: r['shift'])
    if jrows:
        jit = {'runs': [{'shift': r['shift'], 'start': r['window']['start'], 'target': metric(r, target),
                         'final_equity': metric(r, 'final_equity'), 'cagr': metric(r, 'cagr'),
                         'max_drawdown': metric(r, 'max_drawdown'), 'sharpe': metric(r, 'sharpe'),
                         'sharpe_excess': metric(r, 'sharpe_excess'),
                         'trades': metric(r, 'trades'), 'error': r['error']} for r in jrows],
               'target': disp([metric(r, target) for r in jrows if metric(r, target) is not None]),
               'final_equity': disp([metric(r, 'final_equity') for r in jrows if metric(r, 'final_equity') is not None])}
    wf = None
    if folds:
        wf = {'folds': []}
        for fi, f in enumerate(folds):
            tr = [r for r in res if r['phase'] == 'wf_train' and r['fold'] == fi]
            pool = [r for r in tr if r['ok'] and metric(r, target) is not None] or \
                [r for r in tr if metric(r, target) is not None]
            if not pool:
                wf['folds'].append({'fold': fi + 1, 'train': f['train'], 'test': f['test'], 'error': 'no train cell ran'})
                continue
            b = min(pool, key=lambda r: rank_key(r, target, maximize))
            te = [r for r in res if r['phase'] in ('wf_best', 'wf_test') and r['fold'] == fi and r['cell'] == b['cell']]
            te = te[0] if te else None
            bt = next((r for r in res if r['phase'] == 'wf_base' and r['fold'] == fi), None)
            bht = next((r for r in res if r['phase'] == 'wf_bh' and r['fold'] == fi), None)
            btr = next((r for r in tr if base_cell is not None and r['cell'] == base_cell), None)
            ranked = sorted(tr, key=lambda r: rank_key(r, target, maximize))
            row = {'fold': fi + 1, 'train': f['train'], 'test': f['test'], 'chosen': b['params'],
                   'is': {k: metric(b, k) for k in ('final_equity', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', target)},
                   'oos': {k: metric(te, k) for k in ('final_equity', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', target)}
                   if te else None,
                   'oos_ok': te.get('ok') if te else None,
                   'base_is': {k: metric(btr, k) for k in ('final_equity', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', target)}
                   if btr else None,
                   'base_is_rank': ranked.index(btr) + 1 if btr else None, 'cells': len(tr),
                   'base_oos': {k: metric(bt, k) for k in ('final_equity', 'cagr', 'max_drawdown', 'sharpe', 'sharpe_excess', target)}
                   if bt else None,
                   'buyhold_oos': metric(bht, target) if bht else None}
            tg = [r for r in res if r['phase'] == 'wf_test' and r['fold'] == fi]
            if tg:
                byc = {tuple(r['cell']): r for r in tg}
                xs, ys = [], []
                for r in tr:
                    o = byc.get(tuple(r['cell']))
                    if o is not None and metric(r, target) is not None and metric(o, target) is not None:
                        xs.append(metric(r, target))
                        ys.append(metric(o, target))
                row['is_oos_rank_corr'] = spearman(xs, ys)
                rk = sorted(tg, key=lambda r: rank_key(r, target, maximize))
                row['chosen_oos_rank'] = next((i + 1 for i, r in enumerate(rk) if r['cell'] == b['cell']), None)
            wf['folds'].append(row)
        ok_f = [x for x in wf['folds'] if x.get('oos') and x['oos'].get(target) is not None]
        if ok_f:
            m_is = statistics.fmean(x['is'][target] for x in ok_f)
            m_oos = statistics.fmean(x['oos'][target] for x in ok_f)
            bo = [x['base_oos'][target] for x in ok_f if x.get('base_oos') and x['base_oos'].get(target) is not None]
            wf['summary'] = {'mean_is': m_is, 'mean_oos': m_oos,
                             'efficiency': m_oos / m_is if m_is else None,
                             'mean_base_oos': statistics.fmean(bo) if bo else None,
                             'chosen_beats_base_oos': sum(1 for x in ok_f if x.get('base_oos') and
                                                          x['base_oos'].get(target) is not None and
                                                          better(x['oos'][target], x['base_oos'][target], maximize)),
                             'folds': len(ok_f)}

    doc_out = {'config': str(a.config), 'target': target, 'direction': 'maximize' if maximize else 'minimize',
               'constraints': [f'{k} {op} {v}' for k, op, v in cons],
               'grid': [{'path': p, 'values': v} for p, v in dims], 'links': [f'{p}={e}' for p, e, _ in links],
               'runs': len(res) + len(halving_rows), 'workers': j, 'wall_seconds': round(wall, 1),
               'run_seconds': round(sum(r['seconds'] for r in res + halving_rows), 1),
               'lake_snapshot': sorted({r['stats'].get('lake_snapshot') for r in res if r.get('stats', {}).get('lake_snapshot')}),
               'rows': summarize_rows(sorted(grid_rows, key=lambda r: rank_key(r, target, maximize)), paths, target),
               'buyhold': summarize_rows([bh], [], target)[0] if bh else None,
               'robustness': rob, 'jitter': jit, 'walk_forward': wf, 'search': search_info}
    if halving_rows:
        hr = sorted(halving_rows, key=lambda r: rank_key(r, target, maximize))
        doc_out['halving_rung0'] = summarize_rows(hr, paths, target)
        full = {tuple(r['cell']): metric(r, target) for r in grid_rows}
        xs = [(metric(r, target), full[tuple(r['cell'])]) for r in hr
              if tuple(r['cell']) in full and metric(r, target) is not None and full[tuple(r['cell'])] is not None]
        search_info['rung0_full_rank_corr'] = spearman([x for x, _ in xs], [y for _, y in xs])
    if a.out:
        write_outputs(Path(a.out), doc_out, res, paths, names, target, dims, rob, base_cell, maximize)
    if a.json:
        print(json.dumps(C._api().clean(doc_out), allow_nan=False))
    else:
        print('\n'.join(text_report(doc_out, grid_rows, bh, paths, names, target, maximize, cons, a.top)))
        if a.out:
            print(f"\n  wrote {Path(a.out) / 'sweep.html'}, sweep.csv, sweep.json")
    return 0


# ------------------------------------------------------------------------------------------- text output

def text_report(doc, grid_rows, bh, paths, names, target, maximize, cons, top) -> list[str]:
    out = []
    if grid_rows:
        ranked = sorted(grid_rows, key=lambda r: rank_key(r, target, maximize))
        cols = _cols(grid_rows + ([bh] if bh else []), target)
        head = ['#'] + [names[p] for p in paths] + [c[1] for c in cols] + ['ok']
        rows = []
        for i, r in enumerate(ranked[:top] if top else ranked):
            rows.append([str(i + 1)] + [_pv(r['params'][p]) for p in paths]
                        + [_cell_str(metric(r, c[0]), c[2]) for c in cols]
                        + ['ERROR ' + r['error'][:50] if r['error'] else 'pass' if r['ok'] else
                           'FAIL ' + '; '.join(r['fails'])])
        if bh:
            rows.append(['bh'] + ['' for _ in paths] + [_cell_str(metric(bh, c[0]), c[2]) for c in cols]
                        + ['buy & hold, no options'])
        right = set(range(len(head) - 1))
        out += table(rows, head, right)
        if top and len(ranked) > top:
            out.append(f'  ... {len(ranked) - top} more (all rows: --out or --json)')
    rob = doc.get('robustness')
    si = doc.get('search')
    if si and si['mode'] != 'grid':
        hv = ''
        if si['mode'] == 'halving' and si.get('rung0_window'):
            hv = (f"; rung 0 on {si['rung0_window'][0]}..{si['rung0_window'][1]}, the best {si['survivors']} "
                  f"(1/{si['eta']:g}) re-run on the full window")
            if si.get('rung0_full_rank_corr') is not None:
                hv += f", rung-0 vs full-window rank corr {_num(si['rung0_full_rank_corr'])}"
        out += ['', f"search {si['mode']}: {si['cells']} of {si['space']:,} grid cells sampled (seed {si['seed']})"
                + hv + '. Neighbours below are sampled cells only.']
    if rob and rob.get('best'):
        ds = rob['distribution']
        f = lambda p: ' '.join(f'{names.get(k, k)}={_pv(v)}' for k, v in p.items())
        out += ['', f"robustness ({target}, {rob['direction']}; {rob['cells']} cells, {rob['ok_cells']} pass"
                    + (f", constraints: {', '.join(doc['constraints'])}" if doc['constraints'] else '')
                    + (f", {rob['errors']} errors" if rob['errors'] else '') + ')',
                f"  best           {f(rob['best']['params'])}: {_num(rob['best']['target'])}  (from {rob['best_from']})",
                f"  grid           median {_num(ds['median'])}, IQR {_num(ds['q25'])} .. {_num(ds['q75'])} "
                f"({_num(ds['iqr'])}), min {_num(ds['min'])}, max {_num(ds['max'])}"]
        if rob.get('base'):
            b = rob['base']
            out.append(f"  your config    {f(b['params'])}: {_num(b['target'])}, rank {b['rank']}/{b['of']}"
                       + (f", beats {b['percentile']:.0%} of cells" if b.get('percentile') is not None else '')
                       + ('' if b.get('ok') else ' (fails a constraint)'))
        if rob.get('neighbours'):
            out.append('  neighbours of the best (±1 step):')
            for n in rob['neighbours']:
                nv = f"{names.get(n['param'], n['param'])}={_pv(n['value'])}"
                out.append(f"    {nv:<28} {_num(n['target']):>10}  "
                           f"drop {_num(n['drop'])}" + (f" ({n['drop_pct']:+.1%})" if n['drop_pct'] is not None else '')
                           + ('' if n['ok'] else '  [not sampled]' if not n.get('sampled', True) else
                              '  [fails constraint]'))
            nd = rob.get('neighbour_drop')
            if nd:
                out.append(f"  verdict        {rob['verdict'].upper()}: median neighbour drop {_num(nd['median'])}"
                           + (f" = {nd['median_in_iqr']:.2f} x grid IQR" if nd.get('median_in_iqr') is not None else '')
                           + f", worst {_num(nd['max'])}  (plateau <= 0.5 IQR, spike >= 1 IQR)")
        sm = rob.get('best_smoothed')
        if sm:
            out.append(f"  most robust    {f(sm['params'])}: {_num(sm['target'])} (mean with neighbours "
                       f"{_num(sm['neighbourhood_mean'])})")
        if rob.get('beat_bench'):
            bb = rob['beat_bench']
            out.append(f"  vs benchmark   {bb['share']:.0%} of cells beat the run's benchmark {target} "
                       f"(median {_num(bb['bench'])}; SPY total return for a portfolio)")
        if rob.get('beat_buyhold'):
            bb = rob['beat_buyhold']
            out.append(f"  vs buy & hold  {bb['share']:.0%} of cells beat buy & hold of the holdings "
                       f"({_num(bb['buyhold'])})")
    jit = doc.get('jitter')
    if jit:
        out += ['', f"entry-timing jitter (base config, start shifted 0..{len(jit['runs']) - 1} sessions)"]
        rows = [[str(x['shift']), x['start'], _num(x['target']), _cell_str(x['final_equity'], 'money'),
                 _cell_str(x['cagr'], 'pct'), _cell_str(x['max_drawdown'], 'pct'),
                 _cell_str(x.get('sharpe_excess'), ''), _cell_str(x['sharpe'], ''),
                 _cell_str(x['trades'], 'int')] for x in jit['runs']]
        out += ['  ' + s for s in table(rows, ['shift', 'start', target, 'final equity', 'CAGR', 'maxDD', 'Sharpe xs',
                                               'Sharpe rf0', 'trades'], {0, 2, 3, 4, 5, 6, 7, 8})]
        t, fe = jit['target'], jit['final_equity']
        if t:
            out.append(f"  {target}: mean {_num(t['mean'])}, std {_num(t['std'])}, min {_num(t['min'])}, "
                       f"max {_num(t['max'])}, range {_num(t['range'])}")
        if fe:
            out.append(f"  final equity: mean {_num(fe['mean'], 'money')}, std {_num(fe['std'], 'money')} "
                       f"({fe['std'] / fe['mean']:.1%}), min {_num(fe['min'], 'money')}, max {_num(fe['max'], 'money')}")
    wf = doc.get('walk_forward')
    if wf:
        out += ['', f'walk-forward ({target}; chosen = best train cell'
                    + (' passing the constraints' if doc['constraints'] else '') + ')']
        rows = []
        for x in wf['folds']:
            if x.get('error'):
                rows.append([str(x['fold']), '..'.join(x['train']), '..'.join(x['test']), x['error']] + [''] * 6)
                continue
            g = lambda d, k: _num((d or {}).get(k)) if d else '-'
            rows.append([str(x['fold']), '..'.join(x['train']), '..'.join(x['test']),
                         ' '.join(f'{names.get(k, k)}={_pv(v)}' for k, v in x['chosen'].items()),
                         g(x['is'], target), g(x['oos'], target),
                         g(x['base_is'], target) + (f" (#{x['base_is_rank']})" if x.get('base_is_rank') else ''),
                         g(x['base_oos'], target), _num(x.get('buyhold_oos')),
                         (f"#{x['chosen_oos_rank']}, rho {_num(x.get('is_oos_rank_corr'))}"
                          if x.get('chosen_oos_rank') else '')])
        out += ['  ' + s for s in table(rows, ['fold', 'train', 'test', 'chosen', 'IS', 'OOS', 'base IS (rank)',
                                               'base OOS', 'B&H OOS', 'OOS rank'], {0, 4, 5, 6, 7, 8})]
        s = wf.get('summary')
        if s:
            out.append(f"  mean IS {_num(s['mean_is'])} -> mean OOS {_num(s['mean_oos'])} (efficiency "
                       f"{_num(s['efficiency'])}); fixed config OOS {_num(s['mean_base_oos'])}; chosen beat the fixed "
                       f"config OOS in {s['chosen_beats_base_oos']}/{s['folds']} folds")
        for x in wf['folds']:
            if x.get('oos'):
                o, b = x['oos'], x.get('base_oos') or {}
                out.append(f"  fold {x['fold']} OOS chosen: equity {_cell_str(o['final_equity'], 'money')}, CAGR "
                           f"{_cell_str(o['cagr'], 'pct')}, maxDD {_cell_str(o['max_drawdown'], 'pct')}, Sharpe xs "
                           f"{_num(o.get('sharpe_excess'))} (rf0 {_num(o['sharpe'])}) | fixed: equity "
                           f"{_cell_str(b.get('final_equity'), 'money')}, CAGR "
                           f"{_cell_str(b.get('cagr'), 'pct')}, maxDD {_cell_str(b.get('max_drawdown'), 'pct')}, "
                           f"Sharpe xs {_num(b.get('sharpe_excess'))} (rf0 {_num(b.get('sharpe'))})" + ('' if x.get('oos_ok') else '  [OOS fails a constraint]'))
    out.append(f"\n{doc['runs']} runs, {doc['wall_seconds']:.0f} s wall (-j {doc['workers']}, "
               f"{doc['run_seconds']:.0f} s of runs); lake snapshot {', '.join(map(str, doc['lake_snapshot']))}")
    return out


# ------------------------------------------------------------------------------------------- files

def write_outputs(d: Path, doc: dict, res, paths, names, target, dims, rob, base_cell, maximize) -> None:
    d.mkdir(parents=True, exist_ok=True)
    api = C._api()
    (d / 'sweep.json').write_text(json.dumps(api.clean(doc), indent=1, allow_nan=False))
    recs = summarize_rows(res, paths, target)
    keys = list(dict.fromkeys(k for r in recs for k in r))
    with open(d / 'sweep.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        for r in recs:
            w.writerow({k: ('' if r.get(k) is None else r.get(k)) for k in keys})
    (d / 'sweep.html').write_text(html_page(doc, [r for r in res if r['phase'] == 'grid'], paths, names, target,
                                            dims, base_cell, maximize))


def _color(v, lo, mid, hi, maximize) -> str:
    if v is None:
        return 'transparent'
    if not maximize:
        v, lo, hi = -v, -hi, -lo
        mid = -mid
    if v >= mid:
        t = (v - mid) / (hi - mid) if hi > mid else 0
        return f'rgba(37,99,235,{0.10 + 0.6 * t:.2f})'
    t = (mid - v) / (mid - lo) if mid > lo else 0
    return f'rgba(234,88,12,{0.10 + 0.6 * t:.2f})'


def html_page(doc, grid_rows, paths, names, target, dims, base_cell, maximize) -> str:
    vals = [metric(r, target) for r in grid_rows if metric(r, target) is not None]
    lo, hi = (min(vals), max(vals)) if vals else (0, 0)
    mid = statistics.median(vals) if vals else 0
    parts = []
    # heatmap over the first two dims, others by median
    if len(dims) >= 1 and vals:
        p0, v0 = dims[0]
        p1, v1 = dims[1] if len(dims) > 1 else (None, [None])
        best = (doc.get('robustness') or {}).get('best', {}).get('cell')
        hm = ['<table class="hm"><tr><th>' + escape(names[p0]) + (' \\ ' + escape(names[p1]) if p1 else '') + '</th>'
              + ''.join(f'<th>{escape(_pv(x))}</th>' for x in v1) + '</tr>']
        for i, x0 in enumerate(v0):
            tds = []
            for k, x1 in enumerate(v1):
                cs = [r for r in grid_rows if r['cell'][0] == i and (p1 is None or r['cell'][1] == k)]
                vs = [metric(r, target) for r in cs if metric(r, target) is not None]
                ok = sum(1 for r in cs if r.get('ok'))
                m = statistics.median(vs) if vs else None
                mark = ''
                if best and best[0] == i and (p1 is None or best[1] == k):
                    mark += ' best'
                if base_cell and base_cell[0] == i and (p1 is None or base_cell[1] == k):
                    mark += ' base'
                tds.append(f'<td class="{mark.strip()}" style="background:{_color(m, lo, mid, hi, maximize)}" '
                           f'title="{len(vs)} cells, {ok} pass">{_num(m)}<small>{ok}/{len(cs)} pass</small></td>')
            hm.append(f'<tr><th>{escape(_pv(x0))}</th>{"".join(tds)}</tr>')
        hm.append('</table>')
        other = [names[p] for p, _ in dims[2:]]
        parts.append(f'<h2>{escape(target)}: {escape(names[p0])}' + (f' × {escape(names[p1])}' if p1 else '')
                     + '</h2><p class="note">' + (f'median over {", ".join(map(escape, other))}; ' if other else '')
                     + 'blue = above the grid median, orange = below; outlined = best cell\'s slice, dashed = your '
                     'config\'s slice.</p>' + ''.join(hm))
    cols = _cols(grid_rows, target)
    head = ''.join(f'<th>{escape(names[p])}</th>' for p in paths) + ''.join(f'<th>{escape(c[1])}</th>' for c in cols) \
        + '<th>ok</th>'
    body = []
    for i, r in enumerate(sorted(grid_rows, key=lambda r: rank_key(r, target, maximize))):
        tds = ''.join(f'<td data-v="{"" if r["params"][p] is None else r["params"][p]}">{escape(_pv(r["params"][p]))}</td>'
                      for p in paths)
        for c in cols:
            v = metric(r, c[0])
            sty = f' style="background:{_color(v, lo, mid, hi, maximize)}"' if c[0] == target else ''
            tds += f'<td data-v="{"" if v is None else v}"{sty}>{escape(_cell_str(v, c[2]))}</td>'
        okt = 'ERROR' if r['error'] else 'pass' if r['ok'] else 'FAIL'
        tds += f'<td title="{escape("; ".join(r["fails"]) if not r["error"] else r["error"])}">{okt}</td>'
        isb = base_cell is not None and list(r['cell']) == list(base_cell)
        body.append(f'<tr class="{okt.lower()}{" baserow" if isb else ""}"><td data-v="{i + 1}">{i + 1}</td>{tds}</tr>')
    parts.append('<h2>All cells</h2><p class="note">Click a header to sort. Bold row = your config.</p>'
                 f'<table class="rows sortable"><thead><tr><th>#</th>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>')
    txt = text_report({**doc, 'rows': None}, [], None, paths, names, target, maximize, [], 0)
    parts.append('<h2>Summary</h2><pre>' + escape('\n'.join(txt).strip()) + '</pre>')
    title = f"Optlab sweep: {Path(doc['config']).stem}"
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title><style>
:root{{--bg:#fff;--fg:#1a1a1a;--mut:#666;--line:#ddd;--hd:#f4f4f5}}
@media (prefers-color-scheme:dark){{:root{{--bg:#16171a;--fg:#e6e6e6;--mut:#9a9a9a;--line:#333;--hd:#222327}}}}
body{{background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;margin:0;padding:16px;max-width:1200px}}
h1{{font-size:20px;margin:0 0 4px}} h2{{font-size:16px;margin:24px 0 6px}} .note{{color:var(--mut);font-size:12px;margin:2px 0 8px}}
table{{border-collapse:collapse;font-variant-numeric:tabular-nums}} th,td{{border:1px solid var(--line);padding:3px 8px;text-align:right}}
th{{background:var(--hd);cursor:pointer;white-space:nowrap}} .hm td{{min-width:84px;text-align:center}} .hm small{{display:block;color:var(--mut);font-size:10px}}
.hm td.best{{outline:2px solid var(--fg);outline-offset:-2px}} .hm td.base{{box-shadow:inset 0 0 0 2px var(--mut);border-style:dashed}}
tr.fail td,tr.error td{{color:var(--mut)}} tr.baserow td{{font-weight:700}} pre{{background:var(--hd);padding:10px;overflow-x:auto;font-size:12px}}
.wrap{{overflow-x:auto}}
</style></head><body><h1>{escape(title)}</h1>
<p class="note">{escape(doc['config'])} · target {escape(target)} ({escape(doc['direction'])}) · constraints: {escape(', '.join(doc['constraints']) or 'none')}
· links: {escape(', '.join(doc['links']) or 'none')} · {doc['runs']} runs, {doc['wall_seconds']:.0f} s wall, -j {doc['workers']} · lake snapshot {escape(', '.join(map(str, doc['lake_snapshot'])))}</p>
<div class="wrap">{''.join(parts)}</div>
<script>
document.querySelectorAll('table.sortable th').forEach((th,i)=>th.addEventListener('click',()=>{{
 const tb=th.closest('table').tBodies[0],rows=[...tb.rows],asc=th.dataset.asc!=='1';th.dataset.asc=asc?'1':'0';
 const val=r=>{{const c=r.cells[i],v=c.dataset.v;return v!==undefined&&v!==''&&!isNaN(+v)?+v:(v===''?-Infinity:c.textContent)}};
 rows.sort((a,b)=>{{const x=val(a),y=val(b);return (x<y?-1:x>y?1:0)*(asc?1:-1)}});rows.forEach(r=>tb.appendChild(r));}}));
</script></body></html>"""
