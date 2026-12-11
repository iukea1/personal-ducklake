"""Optlab command line: run, validate, export and check backtests from config JSON (see optlab/configio.py).

    cd backtest && uv run python -m optlab.cli <command> ...

    run <config.json> [--json [--journal]] [--save] [--label L]   run it; compact summary (or the API's run JSON with
                                                       --json; --journal adds the audit journal rows + account)
    journal <run_id | config.json> [--date D | --start D --end D] [--kind K] [--symbol S] [--csv]
                                                       one day's (or a range's) audit journal: account strip + rows
    validate <config.json> [--no-data]                 errors and warnings, as the API reports them
    export <run_id | run.json | config.json> [-o F]    the fully resolved config (every field explicit)
    report <run_id | run.json | config.json> [-o F]    QuantStats HTML tear sheet + extended metrics, top drawdowns
    schema                                             the JSON Schema of the config format
    presets [--export DIR]                             every web-app preset as config JSON
    check [--suite F|DIR] [-k NAME] [-j N]             run the baseline suite; exit 1 on any failure
    sweep <config.json> --grid PATH=V1,V2 [...]         grid / robustness / jitter / walk-forward (optlab/sweep.py)
    calibrate [--from D --to D --underlyings A,B --class C]  suggested slippage_pct / impact_coef from lake data

Exit codes: 0 ok, 1 a check failed or the config is invalid, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # backtest/
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from optlab import configio as C  # noqa: E402

DEFAULT_SUITE = ROOT / 'checks' / 'baselines'
RUNS_DIR = ROOT / 'results' / 'webapp'


def _dump(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False)


def _err(msgs, warns=()) -> None:
    for w in warns:
        print(f'warning: {w}', file=sys.stderr)
    for m in msgs:
        print(f'error: {m}', file=sys.stderr)


def _fmt(v, stat: str = '', decimals: int | None = None) -> str:
    if v is None:
        return '-'
    if isinstance(v, bool) or isinstance(v, str):
        return str(v)
    if isinstance(v, int):
        return f'{v:,}'
    if not math.isfinite(v):
        return str(v)
    if decimals is not None:
        return f'{v:,.{decimals}f}'
    if abs(v) >= 1000 or stat.endswith(('equity', 'premium', 'pnl')):
        return f'{v:,.2f}'
    return f'{v:.6g}'


def _fmt_pair(want, got, stat: str) -> tuple[str, str]:
    """expected as written; got to the same decimals (at least 2 for money)."""
    if isinstance(want, float) and math.isfinite(want) and isinstance(got, (int, float)) and not isinstance(got, bool):
        d = C._decimals(want)
        d = max(d, 2) if abs(want) >= 1000 or stat.endswith(('equity', 'premium', 'pnl')) else d
        return _fmt(want, stat, d), _fmt(float(got), stat, d)
    return _fmt(want, stat), _fmt(got, stat)


def _pct(v) -> str:
    return '-' if v is None else f'{v * 100:+.2f}%'


# ------------------------------------------------------------------------------------------- run

def _sharpe_text(st: dict) -> str:
    """Sharpe net of the T-bill first (what to compare), then the rf = 0 one the index's `sharpe` keeps."""
    x, z, rf = st.get('sharpe_excess'), st.get('sharpe'), st.get('rf')
    zt = '-' if z is None else f'{z:.3f}'
    if x is None:
        return f'Sharpe {zt} (rf=0)'
    return f"Sharpe {x:.3f} net of T-bill (rf {rf * 100:.2f}%; {zt} at rf=0)"


def summary_lines(o: C.Outcome) -> list[str]:
    st, p, r = o.stats, o.payload, o.resolved
    what = (f'{r.options.ticker} {r.options.structure}' if r.kind == 'options' else
            p.get('label') or 'portfolio')
    out = [f"{p.get('label') or what}  [{r.kind}, lake snapshot {p.get('lake_snapshot')}, {o.seconds:.1f} s]",
           f"  final equity  {st['final_equity']:,.2f}   total {_pct(st.get('total_return'))}   "
           f"CAGR {_pct(st.get('cagr'))}   max DD {_pct(st.get('max_drawdown'))}   "
           + _sharpe_text(st),
           f"  trades {st.get('trades', 0)}   premium {_fmt(st.get('premium') or 0.0, 'premium')}"
           + (f"   options P&L {_fmt(st.get('options_pnl'), 'pnl')}" if 'options_pnl' in st else '')
           + (f"   call-aways {st.get('cc_called_away')}" if st.get('cc_called_away') is not None else '')
           + (f"   contracts {st.get('cc_contracts_sold')}" if st.get('cc_contracts_sold') is not None else '')
           + (f"   put assignments {st.get('put_assignments')} ({st.get('put_shares_assigned'):,.0f} shares)"
              if st.get('put_assignments') is not None else '')
           + (f"   rolls {st.get('rolls')} ({st.get('rolls_for_credit')} for credit, {st.get('rolls_skipped')} "
              f"skipped, chain P&L {_fmt(st.get('chain_pnl'), 'pnl')})" if st.get('rolls') is not None else '')]
    if r.kind == 'portfolio':
        out.append(f"  dividends {_fmt(st.get('dividends_received'), 'pnl')}   max loan {_fmt(st.get('max_loan'))}   "
                   f"interest paid {_fmt(st.get('interest_paid'))}   margin calls {st.get('margin_calls')}")
    capa = (p.get('report') or {}).get('capacity')
    if capa and 'median' in capa:
        from optlab import report as R
        out.append('  ' + R.capacity_text(capa))
    if p.get('universe'):
        u = p['universe']
        out.append(f"  universe {u['label']}: {u['reconstitutions']} reconstitutions, {len(u['symbols'])} names over "
                   f"the run, {u['turnover_names']} adds after the first")
    ext = [f'{k} {st[k]:,.0f}' if isinstance(st.get(k), float) else f'{k} {st[k]}' for k in
           ('vix_sized_entries', 'vix_target_skips', 'loss_streak_max', 'after_loss_scaled_entries', 'rolls_partial',
            'rolls_no_room', 'rolls_failed', 'rolls_strike_changed', 'roll_credits') if st.get(k) is not None]
    if ext or (p.get('options_monthly') and st.get('margin_calls') is not None):
        out.append('  ' + '   '.join(ext + ([f"margin calls {st['margin_calls']}"]
                                           if st.get('margin_calls') is not None and r.kind == 'options' else [])))
    if st.get('am_settlements') is not None:     # quotes 'optionsdx'
        out.append(f"  quotes: spread paid {st['quote_spread_cost']:,.0f}   exits deferred {st['quote_exits_deferred']}   "
                   f"missing leg-days {st['quote_missing_leg_days']}   stale fills {st['quote_stale_fills']}   no-bid skips "
                   f"{st['quote_no_bid_skips']}   settlements AM {st['am_settlements']} (no SET {st['am_settle_proxy']}) / PM "
                   f"{st['pm_settlements']}   gap sessions {st['quote_gap_sessions']}"
                   + (f"   sessions after the data {st['quote_sessions_after_data']}"
                      if st.get('quote_sessions_after_data') else ''))
    om = p.get('options_monthly')
    if om:      # vix_steps / after_loss / roll / pm_grid runs: the three monthly views of the option book
        out.append('  month     realized       cash   economic  roll credit  rolls  rolled liab.')
        for x in om:
            out.append(f"  {x['month']}  {x['realized']:>9,.0f}  {x['cash']:>9,.0f}  {x['economic']:>9,.0f}  "
                       f"{x['roll_credit']:>11,.0f}  {x['rolls']:>5}  {x['rolled_liability_end']:>12,.0f}")
        n = len(om)
        out.append(f"  mean     {sum(x['realized'] for x in om) / n:>9,.0f}  {sum(x['cash'] for x in om) / n:>9,.0f}  "
                   f"{sum(x['economic'] for x in om) / n:>9,.0f}   ({n} months)")
    for w in p.get('warnings') or []:
        out.append(f'  WARNING: {w}')
    from optlab import coverage
    out += coverage.text_block(p.get('data_warnings') or [])
    return out


def cmd_run(a) -> int:
    try:
        r = C.load(a.config)
    except C.ConfigError as e:
        _err(e.errors, e.warnings)
        return 1
    for w in r.warnings:
        print(f'warning: {w}', file=sys.stderr)
    try:
        o = C.execute(r, a.label)
    except C.ConfigError as e:
        _err(e.errors)
        return 1
    if a.save:
        C.save(o.payload, o.result)
    if a.json:
        out = o.payload
        if a.journal and o.result is not None and o.result.journal is not None:
            from optlab import journal as JR
            out = {**o.payload, 'journal': JR.records(o.result.journal),
                   'account': JR.records(o.result.account)}
        print(json.dumps(out, allow_nan=False))
    else:
        print('\n'.join(summary_lines(o)))
        if a.save:
            print(f"  saved as run {o.payload['id']} (results/webapp/{o.payload['id']}.json; in the web app's Runs)")
    if a.report is not None:
        out = Path(a.report) if a.report else (RUNS_DIR / f"{o.payload['id']}.tearsheet.html" if a.save else
                                               Path(a.config).with_suffix('.tearsheet.html'))
        from optlab import report as R
        R.tearsheet_html(o.payload, out)
        print(f'  tear sheet: {out}', file=sys.stderr if a.json else sys.stdout)
    if r.spec.expect:
        rows = C.compare(r.spec.expect, o.stats)
        bad = [x for x in rows if not x['ok']]
        out = sys.stderr if a.json else sys.stdout
        print(f"expect: {len(rows) - len(bad)}/{len(rows)} ok", file=out)
        for x in bad:
            print(f"  FAIL {x['stat']}: want {_fmt(x['want'], x['stat'])} got {_fmt(x['got'], x['stat'])}"
                  + (f" (diff {x['diff']:+.6g})" if isinstance(x['diff'], float) else '') + (f" {x.get('note')}" if x.get('note') else ''),
                  file=out)
        return 1 if bad else 0
    return 0


# ------------------------------------------------------------------------------------------- validate / export

def cmd_validate(a) -> int:
    try:
        doc = C.read_json(a.config)
    except C.ConfigError as e:
        _err(e.errors)
        return 1
    errs, warns = C.validate(doc, data_warnings=not a.no_data)
    if a.json:
        print(_dump({'ok': not errs, 'errors': errs, 'warnings': warns}))
    else:
        for w in warns:
            print(f'warning: {w}')
        for e in errs:
            print(f'error: {e}')
        print('valid' if not errs else f'invalid: {len(errs)} error(s)')
    return 1 if errs else 0


def _find_run(ref: str) -> Path:
    p = Path(ref)
    if p.exists():
        return p
    q = RUNS_DIR / f'{ref}.json'
    if q.exists():
        return q
    raise C.ConfigError([f'{ref}: neither a file nor a saved run id under results/webapp/'])


def cmd_export(a) -> int:
    try:
        doc = C.read_json(_find_run(a.ref))
        spec = C.parse(doc)
        r = C.resolve(spec)
    except C.ConfigError as e:
        _err(e.errors, e.warnings)
        return 1
    for w in r.warnings:
        print(f'warning: {w}', file=sys.stderr)
    exp = None
    if spec.origin == 'run' and not a.no_expect and spec.source.get('final_equity') is not None:
        exp = {'final_equity': round(spec.source['final_equity'], 2), 'trades': spec.source.get('trades') or 0}
    text = _dump(r.doc(exp)) + '\n'
    if a.output:
        Path(a.output).write_text(text)
        print(f'wrote {a.output}', file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


# ------------------------------------------------------------------------------------------- report

REPORT_KEYS = [  # (label, Optlab stats key or None, report metrics key, kind)
    ('Total return', 'total_return', 'total_return', 'pct'), ('CAGR', 'cagr', 'cagr', 'pct'),
    ('Volatility (ann.)', 'volatility', 'volatility', 'pct'), ('Sharpe (rf=0)', 'sharpe', 'sharpe_rf0', 'num'),
    ('Sharpe (rf)', 'sharpe_excess', 'sharpe', 'num'), ('Sortino (rf=0)', 'sortino', 'sortino_rf0', 'num'),
    ('Sortino (rf)', None, 'sortino', 'num'), ('Prob. Sharpe', None, 'prob_sharpe', 'num'),
    ('Calmar', 'calmar', 'calmar', 'num'), ('Max drawdown', 'max_drawdown', 'max_drawdown', 'pct'),
    ('Longest DD (days)', None, 'longest_dd_days', 'int'), ('Ulcer index', None, 'ulcer_index', 'num'),
    ('Recovery factor', None, 'recovery_factor', 'num'), ('Daily VaR 95%', None, 'var_95', 'pct'),
    ('Daily CVaR 95%', None, 'cvar_95', 'pct'), ('Skew', None, 'skew', 'num'), ('Kurtosis', None, 'kurtosis', 'num'),
    ('Best / worst day', None, ('best_day', 'worst_day'), 'pct'),
    ('Best / worst month', None, ('best_month', 'worst_month'), 'pct'),
    ('Win rate day / month', None, ('win_rate_day', 'win_rate_month'), 'pct'),
    ('Alpha (ann.) / beta', None, ('alpha', 'beta'), 'num'), ('R²', None, 'r_squared', 'num'),
    ('Information ratio', None, 'information_ratio', 'num'),
    ('Benchmark total / Sharpe', None, ('bench_total_return', 'bench_sharpe'), 'num')]


def _rv(v, kind: str) -> str:
    if v is None:
        return '-'
    if isinstance(v, tuple):
        return ' / '.join(_rv(x, kind) for x in v)
    return _pct(v) if kind == 'pct' else f'{int(v):,}' if kind == 'int' else f'{v:.3f}'


def report_lines(run: dict, rep: dict, top: int = 5) -> list[str]:
    st, m = run.get('stats') or {}, rep.get('metrics') or {}
    out = [f"{run.get('label') or run.get('id')}  [{run.get('kind', 'options')}, {m.get('start')} .. {m.get('end')}, "
           f"{m.get('sessions')} sessions]",
           f"  {rep['library']}, {rep['periods_per_year']} periods/yr; rf {rep['rf']:.4%}: {rep['rf_source']}",
           f"  benchmark: {rep.get('benchmark') or '-'}",
           f"  options P&L (option positions only, after fees; excludes cash interest): "
           f"{_fmt(st.get('options_pnl'), 'pnl') if st.get('options_pnl') is not None else '-'}", '',
           f"  {'metric':<26}{'Optlab':>14}{'QuantStats':>24}"]
    for label, ours, key, kind in REPORT_KEYS:
        qv = tuple(m.get(k) for k in key) if isinstance(key, tuple) else m.get(key)
        if qv is None or (isinstance(qv, tuple) and all(x is None for x in qv)):
            continue
        out.append(f"  {label:<26}{_rv(st.get(ours), kind) if ours else '':>14}{_rv(qv, kind):>24}")
    out += ['', f'  top {top} drawdowns (QuantStats, on daily closes)',
            f"  {'start':<12}{'valley':<12}{'end':<12}{'days':>6}{'max DD':>10}"]
    for d in (rep.get('drawdowns') or [])[:top]:
        out.append(f"  {d['start']:<12}{d['valley']:<12}{d['end'] + ('' if d['recovered'] else '*'):<12}"
                   f"{d['days']:>6}{d['max_drawdown'] * 100:>9.2f}%")
    if any(not d['recovered'] for d in (rep.get('drawdowns') or [])[:top]):
        out.append('  * still open at the last session')
    capa = rep.get('capacity')
    if capa and 'median' in capa:
        from optlab import report as R
        out += ['', '  ' + R.capacity_text(capa),
                f"  {capa['trades']} trades, {capa['fills']} leg fills ({capa['fills_no_volume']} without a bar); "
                f"participation at ${capa['capital']:,.0f}: median {capa['participation_median']:.2%}, "
                f"max {capa['participation_max']:.2%}"]
    return out


def cmd_report(a) -> int:
    from optlab import report as R
    try:
        path = _find_run(a.ref)
        doc = C.read_json(path)
        if isinstance(doc, dict) and isinstance(doc.get('series'), dict) and doc['series'].get('equity'):
            run = doc                                      # a saved / exported run: its own series, no re-run
        else:
            r = C.resolve(C.parse(doc))
            for w in r.warnings:
                print(f'warning: {w}', file=sys.stderr)
            run = C.execute(r).payload
    except C.ConfigError as e:
        _err(e.errors, e.warnings)
        return 1
    if a.output:
        out = Path(a.output)
    elif path.parent.resolve() == RUNS_DIR.resolve() and run.get('id') == path.stem:
        out = RUNS_DIR / f'{path.stem}.tearsheet.html'     # the web app's cache for GET /api/runs/<id>/tearsheet
    else:
        out = path.with_suffix('.tearsheet.html')
    rep = R.tearsheet_html(run, out, rf=a.rf)
    if a.json:
        print(_dump({'tearsheet': str(out), 'id': run.get('id'), 'label': run.get('label'),
                     'optlab': {k: (run.get('stats') or {}).get(k) for k in
                                ('total_return', 'cagr', 'volatility', 'sharpe', 'sharpe_excess', 'options_pnl',
                                 'sortino', 'calmar', 'max_drawdown')},
                     **C._api().clean(rep)}))
    else:
        print('\n'.join(report_lines(run, rep)))
        print(f'\n  tear sheet: {out} ({out.stat().st_size / 1024:,.0f} KB)')
    return 0


def cmd_schema(a) -> int:
    print(_dump(C.schema()))
    return 0


def cmd_presets(a) -> int:
    docs = C.presets()
    if a.export:
        d = Path(a.export)
        d.mkdir(parents=True, exist_ok=True)
        for doc in docs:
            (d / f"{doc['name']}.json").write_text(_dump(doc) + '\n')
        print(f'wrote {len(docs)} presets to {d}/')
        return 0
    for doc in docs:
        o = doc.get('options') or {}
        what = (f"{o.get('ticker')} {o.get('structure')}" if doc['kind'] == 'options' else
                ', '.join(f"{h['symbol']} {h['weight']:.0%}" for h in doc['portfolio']['holdings'])
                + (f" + {o.get('structure')}" if o else ''))
        print(f"{doc['name']:<58} {doc['kind']:<9} {what}")
    return 0


# ------------------------------------------------------------------------------------------- check

def load_suite(path: Path) -> list[dict]:
    files = sorted(path.glob('*.json')) if path.is_dir() else [path]
    cases = []
    for f in files:
        doc = C.read_json(f)
        items = doc.get('cases') if isinstance(doc, dict) and 'cases' in doc else doc if isinstance(doc, list) else [doc]
        for i, c in enumerate(items):
            c = dict(c)
            c.setdefault('name', f'{f.stem}-{i}')
            cases.append(c)
    names = [c['name'] for c in cases]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise C.ConfigError([f'duplicate case name(s): {", ".join(dup)}'])
    return cases


JOURNAL_CHECKS = ('journal_cash_residual', 'journal_cash_residual_cum', 'journal_equity_residual',
                  'journal_trade_pnl_residual')


def journal_rows(stats: dict) -> list[dict]:
    """The audit journal's reconciliation, asserted for every case (not written in the baselines' expect): the
    largest daily cash residual, the cumulative one, equity vs cash + stock + options, and each closed position's
    option rows vs trades[].pnl, all within a cent (optlab/journal.py TOL). Skipped with OPTLAB_JOURNAL=0."""
    from optlab import journal as JR
    if not JR.enabled():
        return []
    out = []
    for k in JOURNAL_CHECKS:
        g = stats.get(k)
        ok = isinstance(g, (int, float)) and math.isfinite(g) and abs(g) <= JR.TOL
        out.append({'stat': k, 'want': 0.0, 'got': g, 'diff': g, 'tol': JR.TOL, 'ok': ok,
                    'note': 'journal reconciliation (every case)'})
    return out


def _run_case(doc: dict) -> dict:
    t0 = time.perf_counter()
    try:
        r = C.resolve(C.parse(doc))
        o = C.execute(r)
        rows = C.compare(doc.get('expect') or {}, o.stats) + journal_rows(o.stats)
        return {'name': doc['name'], 'rows': rows, 'seconds': time.perf_counter() - t0,
                'snapshot': o.payload.get('lake_snapshot'), 'error': None, 'xfail': 'xfail' in (doc.get('tags') or [])}
    except C.ConfigError as e:
        err = '; '.join(e.errors)
    except Exception as e:  # noqa: BLE001 - one broken case must not stop the suite
        err = f'{type(e).__name__}: {e}'
    return {'name': doc['name'], 'rows': [], 'seconds': time.perf_counter() - t0, 'error': err, 'xfail': False}


def status(res: dict) -> str:
    """pass | FAIL | xfail (a case tagged 'xfail' that fails as known) | XPASS (tagged 'xfail' but passing now)."""
    ok = not res['error'] and all(x['ok'] for x in res['rows'])
    if res.get('xfail'):
        return 'XPASS' if ok else 'xfail'
    return 'pass' if ok else 'FAIL'


def cmd_check(a) -> int:
    from . import fieldmeta
    if fieldmeta.problems():   # a Config / PortfolioConfig field the web builder doesn't know about
        _err(['field metadata (optlab/fieldmeta.py): ' + x for x in fieldmeta.problems()])
        return 2
    suite = Path(a.suite) if a.suite else DEFAULT_SUITE
    try:
        cases = load_suite(suite)
    except C.ConfigError as e:
        _err(e.errors)
        return 2
    if a.k:
        cases = [c for c in cases if any(k.lower() in c['name'].lower() for k in a.k)]
    if not cases:
        print('no cases selected', file=sys.stderr)
        return 2
    t0 = time.perf_counter()
    order = {c['name']: i for i, c in enumerate(cases)}
    results, lock = [], threading.Lock()
    with ThreadPoolExecutor(max_workers=max(1, a.j)) as ex:
        futs = [ex.submit(_run_case, c) for c in cases]
        for f in as_completed(futs):
            res = f.result()
            res['status'] = status(res)
            with lock:
                results.append(res)
                if not a.json:
                    print(f"  {res['status']:<5}  {res['name']}  ({res['seconds']:.1f} s)", file=sys.stderr)
    results.sort(key=lambda x: order[x['name']])
    total = time.perf_counter() - t0
    n_fail = sum(1 for x in results if x['status'] == 'FAIL')
    n_x = {k: sum(1 for x in results if x['status'] == k) for k in ('xfail', 'XPASS')}
    if a.json:
        print(_dump({'cases': results, 'failed': n_fail, 'seconds': round(total, 1)}))
        return 1 if n_fail else 0
    print_table(results, a.verbose)
    snaps = sorted({x.get('snapshot') for x in results if x.get('snapshot') is not None})
    print(f"\n{sum(1 for x in results if x['status'] == 'pass')}/{len(results)} cases passed, {n_fail} failed"
          + ''.join(f', {v} {k}' for k, v in n_x.items() if v) + '; '
          f"{sum(len(x['rows']) for x in results)} stats; {total:.1f} s wall (-j {a.j}); "
          f"lake snapshot {', '.join(map(str, snaps))}")
    return 1 if n_fail else 0


def print_table(results: list[dict], verbose: bool) -> None:
    head = ('case', 'stat', 'expected', 'got', 'diff', '')
    rows = []
    for x in results:
        if x['error']:
            rows.append((x['name'], 'ERROR', '', x['error'][:90], '', x['status']))
            continue
        ok_all = x['status'] in ('pass', 'XPASS')
        for i, r in enumerate(x['rows']):
            if ok_all and not verbose and i:
                continue
            d = r['diff']
            fw, fg = _fmt_pair(r['want'], r['got'], r['stat'])
            rows.append((x['name'] if i == 0 or not ok_all or verbose else '', r['stat'], fw, fg,
                         '' if d is None else f'{d:+.4g}' if d else '0',
                         ('ok' if r['ok'] else 'xfail' if x['status'] == 'xfail' else 'FAIL')
                         + (' (XPASS)' if x['status'] == 'XPASS' and i == 0 else '')))
        if ok_all and not verbose and x['rows']:
            n = len(x['rows'])
            name, stat, *rest = rows[-1]
            rows[-1] = (name, f'{stat} (+{n - 1} more ok)' if n > 1 else stat, *rest)
    w = [max(len(str(r[i])) for r in rows + [head]) for i in range(len(head))]
    line = lambda r: '  '.join(str(c).ljust(w[i]) if i in (0, 1, 5) else str(c).rjust(w[i]) for i, c in enumerate(r))
    print(line(head))
    print('  '.join('-' * n for n in w))
    for r in rows:
        print(line(r))


def cmd_journal(a) -> int:
    """Print one day's (or a date range's) audit journal of a saved run, or of a config run now."""
    from optlab import journal as JR
    p = Path(a.ref)
    if p.suffix == '.json' and p.exists() and not C._is_run(C.read_json(p)):
        try:
            o = C.execute(C.load(a.ref))
        except C.ConfigError as e:
            _err(e.errors, e.warnings)
            return 1
        if o.result is None or o.result.journal is None:
            _err(['the journal is off (OPTLAB_JOURNAL=0)'])
            return 1
        rows, acct, summ = o.result.journal, o.result.account, o.payload.get('journal_summary')
    else:
        rid = p.stem if p.exists() else a.ref
        j = JR.read(RUNS_DIR, rid)
        if j is None:
            _err([f'{a.ref}: no journal sidecar under {RUNS_DIR / "journals"} (run saved before journals existed, or '
                  'not a saved run id); pass the config JSON to run it now'])
            return 1
        rows, acct = j
        try:
            summ = json.loads((RUNS_DIR / f'{rid}.json').read_text()).get('journal_summary')
        except (OSError, ValueError):
            summ = None
    f = JR.filter_rows(rows, a.start, a.end, a.kind, a.symbol, a.pid, a.date)
    if a.csv:
        sys.stdout.write(f.assign(date=f.date.astype(str).str[:10]).to_csv(index=False))
        return 0
    if summ and not a.date:
        print(f"journal: {summ['rows']:,} rows over {summ['days']:,} sessions; cash residual max "
              f"{summ['cash_residual_max']:.2e} (cum {summ['cash_residual_cum']:.2e}), trade P&L residual max "
              f"{summ['trade_pnl_residual_max']:.2e} over {summ['trades_checked']} trades: "
              f"{'OK' if summ['ok'] else 'FAILED'}")
    if a.date and len(acct):
        x = acct[acct.date == pd_ts(a.date)]
        if len(x):
            x = x.iloc[0]
            print(f"{a.date}  equity {x.equity:,.2f}  cash {x.cash:,.2f}  stock {x.get('stock_value') or 0:,.2f}  "
                  f"options {x.options_value:,.2f}  requirement {x.bp_used:,.2f}  BP available {x.bp_available:,.2f}  "
                  f"loan {x.loan:,.2f}  open {int(x.open)}  cash flow {x.cash_flow:+,.2f}  residual "
                  f"{x.cash_residual:.2e}")
            for m in json.loads(x.marks) if isinstance(x.marks, str) else []:
                print(f"    mark {m['contract']} {m['side']:+d} x {m['qty']} @ {m['mark']:.4f} ({m['how']}"
                      + (f", bar {m['bar_date']}" if m['how'] != 'bar' and m.get('bar_date') else '') + ')')
        else:
            print(f'{a.date}: not a session of this run')
    if f.empty:
        print('no journal rows match')
        return 0
    f = f.astype(object).where(f.notna(), None)     # pandas' string NaN -> None
    for r in f.itertuples():
        what = r.contract or r.symbol or ''
        if r.kind == 'decision':
            line = f"[{r.reason}] {r.detail}"
        else:
            q = '' if r.qty is None else f'{r.qty:,.4g} '
            line = f"{r.action or r.reason or ''} {q}{what}".strip() + (f' @ {r.price:,.4f}' if r.price is not None and
                                                                    r.kind not in ('interest',) else '')
            line += f'  [{r.rule}]' if r.rule else ''
        print(f"{str(r.date)[:10]} {r.seq:>3} {r.kind:<15} {r.cash_delta:>+14,.2f}  {line}")
        if a.verbose:
            for k in ('evidence', 'source'):
                v = getattr(r, k)
                if v:
                    print(f'{"":>36}{k}: {v}')
    return 0


def pd_ts(x):
    import pandas as pd
    return pd.Timestamp(x)


def cmd_sweep(a) -> int:
    from optlab import sweep
    return sweep.cmd_sweep(a)


def cmd_calibrate(a) -> int:
    from optlab import calibrate
    return calibrate.cmd_calibrate(a)


# ------------------------------------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='optlab', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('run', help='run a config JSON')
    p.add_argument('config')
    p.add_argument('--json', action='store_true', help="print the full run JSON (the API's shape)")
    p.add_argument('--save', action='store_true', help="save it as a run (shows in the web app's Runs drawer)")
    p.add_argument('--label', help='run label (default: the config label, else the API default)')
    p.add_argument('--report', nargs='?', const='', metavar='FILE',
                   help='also write the QuantStats HTML tear sheet (default: <config>.tearsheet.html, or next to '
                        'the saved run with --save)')
    p.set_defaults(fn=cmd_run)
    p.add_argument('--journal', action='store_true', help='with --json: add the audit journal (journal, account)')
    p = sub.add_parser('journal', help="print a run's audit journal (one day, a range, filtered)")
    p.add_argument('ref', help='a saved run id / run JSON (reads its sidecar) or a config JSON (runs it now)')
    p.add_argument('--date', help='one session, YYYY-MM-DD (also prints that day\'s account strip and marks)')
    p.add_argument('--start')
    p.add_argument('--end')
    p.add_argument('--kind', help="row kinds, comma-separated; 'option', 'stock' or 'decision:<reason>'")
    p.add_argument('--symbol', help='underlyings or contracts, comma-separated')
    p.add_argument('--pid', type=int, help="one position's rows (trades[].id)")
    p.add_argument('--csv', action='store_true', help='CSV of the matching rows')
    p.add_argument('-v', '--verbose', action='store_true', help='also print evidence and source per row')
    p.set_defaults(fn=cmd_journal)
    p = sub.add_parser('validate', help='errors and warnings for a config JSON')
    p.add_argument('config')
    p.add_argument('--no-data', action='store_true', help='skip the warnings that need lake prices')
    p.add_argument('--json', action='store_true')
    p.set_defaults(fn=cmd_validate)
    p = sub.add_parser('export', help='write the fully resolved config of a run or config')
    p.add_argument('ref', help='a saved run id (results/webapp/<id>.json), a run JSON file or a config JSON')
    p.add_argument('-o', '--output')
    p.add_argument('--no-expect', action='store_true', help="don't add the run's final equity/trades as expect")
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser('report', help='QuantStats tear sheet (HTML) and extended metrics for a run or config')
    p.add_argument('ref', help='a saved run id, a run JSON file (uses its series) or a config JSON (runs it)')
    p.add_argument('-o', '--output', help='HTML path (default: results/webapp/<id>.tearsheet.html for a saved run, '
                                          'else <ref>.tearsheet.html)')
    p.add_argument('--json', action='store_true', help='print the metrics, drawdowns and rf as JSON')
    p.add_argument('--rf', type=float, help='annual risk-free rate as a fraction (default: mean T-bill from the lake)')
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser('schema', help='print the JSON Schema')
    p.set_defaults(fn=cmd_schema)
    p = sub.add_parser('presets', help='list (or --export) the web-app presets as config JSON')
    p.add_argument('--export', metavar='DIR')
    p.set_defaults(fn=cmd_presets)
    p = sub.add_parser('check', help='run the baseline suite')
    p.add_argument('--suite', help=f'a suite file or a directory of them (default {DEFAULT_SUITE.relative_to(ROOT)})')
    p.add_argument('-k', action='append', help='only cases whose name contains this (repeatable)')
    p.add_argument('-j', type=int, default=4, help='cases in parallel (threads; default 4)')
    p.add_argument('-v', '--verbose', action='store_true', help='one row per stat, also for passing cases')
    p.add_argument('--json', action='store_true')
    p.set_defaults(fn=cmd_check)
    p = sub.add_parser('sweep', help='parameter grid, robustness, entry-timing jitter and walk-forward',
                       description='Run a config over a parameter grid (each run exactly as `run`), rank the cells by '
                                   'a target under constraints, and report how robust the best cell is.')
    p.add_argument('config')
    p.add_argument('--grid', action='append', metavar='PATH=V1,V2|LO:HI:STEP',
                   help='dotted config path and its values, e.g. options.put_delta=0.10:0.25:0.05 or '
                        'options.take_profit_pct=50,70,null (repeatable: the grid is the product)')
    p.add_argument('--link', action='append', metavar='PATH=EXPR',
                   help='a field computed per cell from others, e.g. "options.dte_min=options.target_dte-9" '
                        '(+ - * / // %%, min/max/round/int/abs; applied in order after --grid)')
    p.add_argument('--target', default='sharpe',
                   help='stat to rank by: any engine stat (sharpe = rf 0, sharpe_excess = net of the T-bill, '
                        'options_pnl, cagr, max_drawdown, final_equity, calmar, ...), '
                        'else a report.metrics key (sortino_rf0, prob_sharpe, ulcer_index; force with report.<k>); '
                        '"drawdown" = -max_drawdown (default sharpe)')
    g = p.add_mutually_exclusive_group()
    g.add_argument('--maximize', dest='maximize', action='store_true', default=None)
    g.add_argument('--minimize', dest='maximize', action='store_false')
    p.add_argument('--constraint', action='append', metavar='"STAT OP N"',
                   help='e.g. "max_drawdown > -0.5" or "margin_calls == 0" (repeatable); failing cells stay, flagged')
    p.add_argument('-j', type=int, default=0, help='worker processes (default min(cpus, 6); ~2 GB RSS each)')
    p.add_argument('--jitter', type=int, default=0, metavar='N',
                   help='also run the base config with its start shifted 0..N-1 sessions (path dependence)')
    p.add_argument('--walk-forward', action='append', metavar='TS:TE,ES:EE',
                   help='a fold: train start:end, test start:end (repeatable, or ";"-separated)')
    p.add_argument('--wf-splits', type=int, default=0, metavar='K',
                   help='K folds from the base window split into K+1 equal session blocks')
    p.add_argument('--wf-mode', choices=('anchored', 'rolling'), default='anchored',
                   help='anchored: train on all blocks before the test block; rolling: only the previous one')
    p.add_argument('--wf-test-grid', action='store_true',
                   help='also run every cell on each test window (OOS rank of the chosen cell, IS/OOS rank corr)')
    p.add_argument('--no-buyhold', action='store_true', help="skip the portfolio's buy & hold comparison run")
    p.add_argument('--search', choices=('grid', 'random', 'halving'), default='grid',
                   help='grid: every cell (default); random: --samples cells drawn uniformly from the same --grid '
                        '(--seed); halving: those samples on the first --halving-frac of the window, then the best '
                        '1/--eta of them on the full window')
    p.add_argument('--samples', type=int, default=0, metavar='N', help='cells to draw for --search random|halving')
    p.add_argument('--seed', type=int, default=0, help='random seed for --search (default 0)')
    p.add_argument('--halving-frac', type=float, default=0.5, metavar='F',
                   help='halving: share of the window (its first sessions) for rung 0 (default 0.5)')
    p.add_argument('--eta', type=float, default=3.0, help='halving: keep the best 1/eta of rung 0 (default 3)')
    p.add_argument('--top', type=int, default=0, help='print only the top N rows (default all)')
    p.add_argument('--out', metavar='DIR', help='write sweep.csv (every run), sweep.json and sweep.html')
    p.add_argument('--json', action='store_true', help='print the result as JSON')
    p.add_argument('-q', '--quiet', action='store_true', help='no per-run progress on stderr')
    p.set_defaults(fn=cmd_sweep)
    p = sub.add_parser('calibrate', help='suggested slippage_pct / impact_coef per class from quotes and minute bars',
                       description='Estimate option half-spreads (options_eod quotes when present, else Roll and '
                                   'Abdi-Ranaldo on option_bars_1m) and a square-root impact coefficient; prints a '
                                   'report and SUGGESTED overrides, writes cache/calibration/*.json. Never changes '
                                   'defaults. Method: docs/DEBUGGING.md §4m.')
    p.add_argument('--from', dest='from_', metavar='YYYY-MM-DD', help='first session (default 2026-08-03)')
    p.add_argument('--to', metavar='YYYY-MM-DD', help='last session (default today)')
    p.add_argument('--underlyings', metavar='A,B', help='tickers (default: 11 equities, 6 ETFs, SPX)')
    p.add_argument('--class', dest='klass', choices=('equity', 'etf', 'index'), help='only this class')
    p.add_argument('--sample', type=int, default=4, metavar='N', help='keep 1/N of contracts (hash; default 4)')
    p.add_argument('--boot', type=int, default=300, help='bootstrap draws over contract-days (default 300)')
    p.add_argument('--out', metavar='FILE', help='JSON path (default cache/calibration/calibrate-<from>-<to>.json)')
    p.add_argument('--json', action='store_true', help='print the result JSON instead of the report')
    p.add_argument('-q', '--quiet', action='store_true', help='no per-underlying progress on stderr')
    p.set_defaults(fn=cmd_calibrate)
    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == '__main__':
    sys.exit(main())
