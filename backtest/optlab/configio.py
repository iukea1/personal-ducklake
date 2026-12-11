"""One JSON format for any Optlab backtest: read, validate, resolve, export, run and check against expectations.

Format (version 1), documented in docs/DEBUGGING.md §10 and printed as a JSON Schema by `optlab schema`:

    {"version": 1, "kind": "options" | "portfolio",
     "name"?: str, "label"?: str, "description"?: str, "tags"?: [str],
     "options"?: {engine.Config fields} | null,          # options run: the strategy; portfolio run: the overlay
     "portfolio"?: {portfolio.PortfolioConfig fields},   # portfolio runs only
     "expect"?: {stat: value | {"value": v, "abs"?: a, "rel"?: r}},
     "source"?: {...}}                                    # informational (run id, snapshot); never read

Partial configs fill from the defaults exactly as the web API does: parsing and validation are the API's own
functions (webapp.api.config_kwargs / portfolio_kwargs / _coerce, Config.problems(), PortfolioConfig.problems(),
options_only_problems(), portfolio.overlay_config() and check_covered()), imported, never re-implemented. On top of
the API this module rejects unknown fields (the API tolerates them) and names the field.

Also read: a full run JSON saved or exported by the web app (its `config`), and the API request bodies
({"config": {...}} for /api/backtest, {"portfolio": {...}, "options": {...}} for /api/portfolio/backtest).
"""
from __future__ import annotations

import difflib
import inspect
import json
import math
import re
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import pandas as pd

from . import engine, portfolio
from .engine import Config
from .portfolio import PortfolioConfig

VERSION = 1
KINDS = ('options', 'portfolio')
TOP_KEYS = ('version', 'kind', 'name', 'label', 'description', 'tags', 'options', 'portfolio', 'expect', 'source',
            '$schema')
# Fields a saved run can lack because they were added to the engine after it ran. Filling them with the value that
# reproduces the behaviour before the field existed keeps old runs reproducible (a bare config gets today's default).
LEGACY_MISSING = {'cc_reenter_after_rebuy': False}
REBUY_CHANGED = '2026-11-09T07:21:00'   # called_away 'rebuy' meant today's 'rebuy_margin' before about this time


def _api():
    """webapp.api, imported lazily: its parsers, presets, payload builders and save_run (no server is started)."""
    from webapp import api
    return api


class ConfigError(ValueError):
    def __init__(self, errors: list[str], warnings: list[str] | None = None):
        self.errors, self.warnings = list(errors), list(warnings or [])
        super().__init__('; '.join(self.errors))


@dataclass
class Spec:
    """A config document as read (still partial)."""
    kind: str
    options: dict | None
    portfolio: dict | None
    name: str | None = None
    label: str | None = None
    description: str | None = None
    tags: list = field(default_factory=list)
    expect: dict = field(default_factory=dict)
    source: dict = field(default_factory=dict)
    origin: str = 'config'            # config | run | api_body | flat
    warnings: list = field(default_factory=list)


@dataclass
class Resolved:
    """A validated spec: full dataclasses, every field explicit."""
    spec: Spec
    options: Config | None
    portfolio: PortfolioConfig | None
    warnings: list

    @property
    def kind(self) -> str:
        return self.spec.kind

    def doc(self, expect: dict | None = None) -> dict:
        """The fully resolved config JSON: re-running it reproduces the run exactly."""
        s = self.spec
        out: dict[str, Any] = {'version': VERSION, 'kind': s.kind}
        for k in ('name', 'label', 'description'):
            if getattr(s, k):
                out[k] = getattr(s, k)
        if s.tags:
            out['tags'] = list(s.tags)
        if s.kind == 'portfolio':
            out['portfolio'] = asdict(self.portfolio)
        out['options'] = asdict(self.options) if self.options is not None else None
        exp = s.expect if expect is None else expect
        if exp:
            out['expect'] = exp
        if s.source:
            out['source'] = s.source
        return out


# ------------------------------------------------------------------------------------------- reading

def read_json(path: str | Path) -> Any:
    p = Path(path)
    try:
        return json.loads(p.read_text())
    except FileNotFoundError as e:
        raise ConfigError([f'{p}: no such file']) from e
    except json.JSONDecodeError as e:
        raise ConfigError([f'{p}: not valid JSON ({e.msg} at line {e.lineno}, column {e.colno})']) from e


def _is_run(d: dict) -> bool:
    return isinstance(d.get('config'), dict) and 'id' in d and ('stats' in d or 'created_at' in d)


def parse(doc: Any) -> Spec:
    """Any accepted shape -> Spec (no defaults filled yet). ConfigError on an unrecognised shape."""
    if not isinstance(doc, dict):
        raise ConfigError(['a config must be a JSON object'])
    if _is_run(doc):
        return _parse_run(doc)
    if 'version' in doc or 'kind' in doc:
        return _parse_native(doc)
    keys = set(doc)
    body = {'label', 'as_of', 'param', 'values'}
    if isinstance(doc.get('config'), dict) and keys <= {'config'} | body:
        return Spec('options', doc['config'], None, label=doc.get('label'), origin='api_body',
                    warnings=_body_warnings(doc))
    if 'portfolio' in doc and keys <= {'portfolio', 'options'} | body:
        return Spec('portfolio', doc.get('options'), doc['portfolio'] or {}, label=doc.get('label'),
                    origin='api_body', warnings=_body_warnings(doc))
    api = _api()
    if keys <= set(api.FIELD_TYPES):
        return Spec('options', dict(doc), None, origin='flat',
                    warnings=['bare options settings without "version"/"kind": read as an options run'])
    if keys <= set(api.PFIELD_TYPES) | {'holdings'}:
        return Spec('portfolio', None, dict(doc), origin='flat',
                    warnings=['bare portfolio settings without "version"/"kind": read as a portfolio run, no overlay'])
    raise ConfigError(['not a recognised config: expected {"version": 1, "kind": ...}, a saved run JSON, an API '
                       'request body, or bare settings; unknown key(s): '
                       + ', '.join(sorted(keys - set(api.FIELD_TYPES) - set(api.PFIELD_TYPES) - {'holdings'}))])


def _body_warnings(doc: dict) -> list[str]:
    return [f'"{k}" is a request-only key and is ignored' for k in ('as_of', 'param', 'values') if k in doc]


def _parse_native(doc: dict) -> Spec:
    errs, warns = [], []
    for k in doc:
        if k not in TOP_KEYS:
            errs.append(f'{k}: unknown top-level field{_hint(k, TOP_KEYS)} (allowed: {", ".join(TOP_KEYS[:-1])})')
    v = doc.get('version')
    if v is None:
        warns.append('"version" missing: read as version 1')
    elif v != VERSION:
        errs.append(f'version: {v!r} is not supported (this reader knows version {VERSION})')
    kind = doc.get('kind')
    if kind not in KINDS:
        errs.append(f'kind: must be one of: {", ".join(KINDS)} (got {kind!r})')
    opts, pf = doc.get('options'), doc.get('portfolio')
    if opts is not None and not isinstance(opts, dict):
        errs.append('options: must be an object or null')
    if pf is not None and not isinstance(pf, dict):
        errs.append('portfolio: must be an object')
    if kind == 'options' and pf is not None:
        errs.append('portfolio: only a "portfolio" run has portfolio settings (use kind "portfolio")')
    for k in ('name', 'label', 'description'):
        if doc.get(k) is not None and not isinstance(doc[k], str):
            errs.append(f'{k}: must be a string')
    tags = doc.get('tags') or []
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        errs.append('tags: must be a list of strings')
    exp = doc.get('expect') or {}
    errs += expect_problems(exp)
    if errs:
        raise ConfigError(errs, warns)
    if kind == 'options' and opts is None:
        opts = {}
    return Spec(kind, opts, (pf or {}) if kind == 'portfolio' else None, name=doc.get('name'), label=doc.get('label'),
                description=doc.get('description'), tags=tags, expect=exp, source=doc.get('source') or {},
                warnings=warns)


def _parse_run(doc: dict) -> Spec:
    """A saved/exported run: its config is complete as of the day it ran."""
    kind = doc.get('kind') or 'options'
    c = doc['config']
    src = {k: doc.get(k) for k in ('id', 'created_at', 'lake_snapshot') if doc.get(k) is not None}
    st = doc.get('stats') or {}
    src['final_equity'] = st.get('final_equity')
    src['trades'] = st.get('trades')
    if kind == 'portfolio':
        sp = Spec('portfolio', c.get('options'), c.get('portfolio') or {}, label=doc.get('label'), origin='run',
                  source=src)
    else:
        sp = Spec('options', c, None, label=doc.get('label'), origin='run', source=src)
    return sp


def _hint(k: str, valid) -> str:
    m = difflib.get_close_matches(k, list(valid), n=1, cutoff=0.6)
    return f' (did you mean {m[0]!r}?)' if m else ''


# ------------------------------------------------------------------------------------------- resolving

def resolve(spec: Spec) -> Resolved:
    """Fill defaults and validate with the API's own rules. ConfigError lists every problem, by field."""
    api = _api()
    errs, warns = [], list(spec.warnings)
    opts = None if spec.options is None else dict(spec.options)
    pf = None if spec.portfolio is None else dict(spec.portfolio)

    def unknown(d: dict, valid, scope: str):
        bad = [k for k in d if k not in valid]
        for k in bad:
            msg = f'{scope}.{k}: unknown field{_hint(k, valid)}'
            if spec.origin == 'run':      # the engine wrote it, so the field was removed since: drop it
                warns.append(msg + ' (dropped: the engine no longer has it)')
                d.pop(k)
            else:                         # an error; drop it so the other fields are still checked
                errs.append(msg + ' (see `optlab schema`)')
                d.pop(k)

    if opts is not None:
        unknown(opts, api.FIELD_TYPES, 'options')
        if spec.origin == 'run':
            for k, v in LEGACY_MISSING.items():
                if k not in opts and k in api.FIELD_TYPES:
                    opts[k] = v
                    if opts.get('structure') in engine.COVERED:
                        warns.append(f'options.{k}: missing from this run (it predates the field); set to {v!r}, the '
                                     'behaviour when it ran')
            ca = opts.get('called_away')
            if ca == 'rebuy' and opts.get('structure') in engine.COVERED and \
                    str(spec.source.get('created_at', '9999')) < REBUY_CHANGED:
                warns.append("options.called_away: 'rebuy' changed meaning on 2026-11-09 (free cash only); a run "
                             "saved before ~07:21 UTC that day used today's 'rebuy_margin'")
    if pf is not None:
        unknown(pf, set(api.PFIELD_TYPES) | {'holdings'}, 'portfolio')

    # A field that fails to coerce keeps its default (the API's config_kwargs), so the dataclass can still be built
    # and problems() still checked: every error is reported in one pass.
    pc = cfg = None
    if spec.kind == 'portfolio':
        kw, e = api.portfolio_kwargs(pf)
        errs += [f'portfolio: {x}' for x in e]
        pc = PortfolioConfig(**kw)
        errs += [f'portfolio: {x}' for x in pc.problems()]
        if opts is not None:
            kw, e = api.config_kwargs(opts)
            errs += [f'options: {x}' for x in e]
            for k in ('start', 'end', 'capital', 'margin_model', 'pm_move', 'margin_call', 'interest_on_cash'):
                try:
                    if k in opts and api._coerce(k, opts[k]) != getattr(pc, k):
                        warns.append(f'options.{k} ({opts[k]!r}) is ignored: the overlay uses portfolio.{k} '
                                     f'({getattr(pc, k)!r})')
                except ValueError:
                    pass
            try:
                cfg = portfolio.overlay_config(Config(**kw), pc)
            except Exception as x:  # noqa: BLE001 - a bad combination the dataclass cannot hold
                errs.append(f'options: {x}')
            if cfg is not None:
                errs += [f'options: {x}' for x in cfg.problems()]
                try:
                    portfolio.check_covered(pc, cfg)
                except ValueError as x:
                    errs.append(f'options: {x}')
    else:
        kw, e = api.config_kwargs(opts)
        errs += [f'options: {x}' for x in e]
        cfg = Config(**kw)
        errs += [f'options: {x}' for x in cfg.problems() + api.options_only_problems(cfg)]
    if errs:
        raise ConfigError(errs, warns)
    if cfg is not None and pc is None and engine.stx.american_note(cfg):   # box on American options (portfolio:
        warns.append('options: ' + engine.stx.american_note(cfg))           # warnings_for() says it)
    if cfg is not None and cfg.structure in engine.COVERED:
        if opts is not None and 'called_away' not in opts and spec.origin != 'run':
            warns.append(f"options.called_away not set: today's default {cfg.called_away!r} is used (a default that "
                         'changed on 2026-11-09; pin it for a stable result)')
        if opts is not None and 'cc_reenter_after_rebuy' not in opts and spec.origin != 'run' \
                and 'cc_reenter_after_rebuy' in api.FIELD_TYPES:
            warns.append(f'options.cc_reenter_after_rebuy not set: default {cfg.cc_reenter_after_rebuy!r} is used')
    return Resolved(spec, cfg, pc, warns)


def load(path_or_doc) -> Resolved:
    doc = read_json(path_or_doc) if isinstance(path_or_doc, (str, Path)) else path_or_doc
    return resolve(parse(doc))


def validate(doc: Any, data_warnings: bool = True) -> tuple[list[str], list[str]]:
    """(errors, warnings) as the API reports them; data_warnings adds the run warnings that need the lake's
    price ranges (portfolio.warnings_for: late listings, delistings, prices ending, overlay data start)."""
    try:
        r = resolve(parse(doc))
    except ConfigError as e:
        return e.errors, e.warnings
    warns = list(r.warnings)
    if r.kind == 'portfolio':
        if data_warnings:
            try:
                warns += portfolio.warnings_for(r.portfolio, portfolio.load(r.portfolio), r.options)
            except ValueError as e:           # no prices for a symbol: the run would fail the same way
                return [f'portfolio: {e}'], warns
    elif data_warnings:
        try:
            st = _api().get_store(r.options.ticker)
            if r.options.quotes is not None:      # quote mode: the quote table's span, not option_bars'
                from . import quotes
                if pd.Timestamp(r.options.end) < pd.Timestamp(quotes.FIRST) or \
                        pd.Timestamp(r.options.start) > pd.Timestamp(quotes.LAST):
                    warns.append(f'quotes {r.options.quotes}: quotes span {quotes.FIRST}..{quotes.LAST} (no 2014, no '
                                 '2021-01..06): no trades in this window')
                elif pd.Timestamp(r.options.end) > pd.Timestamp(quotes.LAST):
                    warns.append(f'quotes {r.options.quotes}: quotes end {quotes.LAST}: no entries after that')
            elif pd.Timestamp(r.options.start) < pd.Timestamp(st.options_start):
                warns.append(f'{r.options.ticker} option data starts {st.options_start}: no trades before then')
        except Exception as e:  # noqa: BLE001 - HTTPException(404) for an unknown ticker
            return [f'options: ticker: {getattr(e, "detail", e)}'], warns
    return [], warns


# ------------------------------------------------------------------------------------------- expectations

def expect_problems(exp: Any) -> list[str]:
    if not isinstance(exp, dict):
        return ['expect: must be an object of stat -> value']
    out = []
    for k, v in exp.items():
        if isinstance(v, dict):
            bad = set(v) - {'value', 'abs', 'rel'}
            if 'value' not in v or bad:
                out.append(f'expect.{k}: an object needs "value" and optional "abs"/"rel"'
                           + (f' (unknown: {", ".join(sorted(bad))})' if bad else ''))
            v = v.get('value')
        if not (v is None or isinstance(v, (int, float, bool, str))):
            out.append(f'expect.{k}: value must be a number, string, boolean or null')
    return out


def _decimals(x: float) -> int:
    s = repr(float(x))
    if 'e' in s or 'E' in s:
        m, e = s.lower().split('e')
        return max(len(m.split('.')[1]) if '.' in m else 0, 0) - int(e)
    return len(s.split('.')[1].rstrip('0')) if '.' in s else 0


def tolerance(want: Any, spec: Any) -> tuple[float, str]:
    """(absolute tolerance, how it was set). Default: half a unit in the expected value's last decimal place,
    so 162277.38 is exact to the cent, -0.1971 to 4 places, and an integer (a count) is exact."""
    if isinstance(spec, dict) and ('abs' in spec or 'rel' in spec):
        a = float(spec.get('abs') or 0.0)
        r = float(spec.get('rel') or 0.0) * abs(float(want))
        return max(a, r), 'abs' if a >= r else 'rel'
    if isinstance(want, bool) or not isinstance(want, (int, float)):
        return 0.0, 'exact'
    if isinstance(want, int):
        return 0.0, 'exact'
    return 0.5 * 10 ** -_decimals(want) + 1e-9, 'decimals'


def compare(expect: dict, got: dict) -> list[dict]:
    """One row per expected stat: name, want, got, diff, tol, ok."""
    rows = []
    for k, spec in expect.items():
        want = spec['value'] if isinstance(spec, dict) else spec
        if k not in got:
            rows.append({'stat': k, 'want': want, 'got': None, 'diff': None, 'tol': None, 'ok': False,
                         'note': 'unknown stat'})
            continue
        g = got[k]
        tol, _ = tolerance(want, spec)
        if isinstance(want, (int, float)) and not isinstance(want, bool) and isinstance(g, (int, float)) \
                and not isinstance(g, bool):
            g = float(g)
            diff = g - float(want) if math.isfinite(g) else math.nan
            ok = math.isfinite(diff) and abs(diff) <= tol
        else:
            diff, ok = None, g == want
        rows.append({'stat': k, 'want': want, 'got': g, 'diff': diff, 'tol': tol, 'ok': ok})
    return rows


# ------------------------------------------------------------------------------------------- running

@dataclass
class Outcome:
    resolved: Resolved
    payload: dict          # the API's run JSON (clean), not saved
    stats: dict            # every stat the engine returned (a superset of payload['stats']) plus derived values
    seconds: float
    result: Any = None     # the engine Result (its audit journal: result.journal / result.account)


def _derived(res, payload: dict, stats: dict, capital: float) -> dict:
    ev = res.events
    out = {'skipped_entries': int((ev.type == 'entry skipped').sum()) if len(ev) else 0,
           'calls_uncovered_events': int((ev.type == 'calls uncovered').sum()) if len(ev) else 0,
           'warnings': len(payload.get('warnings') or []),
           'data_warnings': len(payload.get('data_warnings') or []),
           'lake_snapshot': payload.get('lake_snapshot')}
    for w in payload.get('data_warnings') or []:      # data_warnings.<kind>: count (optlab/coverage.py)
        out[f"data_warnings.{w['kind']}"] = out.get(f"data_warnings.{w['kind']}", 0) + 1
    js = payload.get('journal_summary')
    if js:      # the audit journal's reconciliation (optlab/journal.py); the check suite asserts each is <= a cent
        out.update({'journal_cash_residual': js['cash_residual_max'],
                    'journal_cash_residual_cum': js['cash_residual_cum'],
                    'journal_equity_residual': js['equity_residual_max'],
                    'journal_trade_pnl_residual': js['trade_pnl_residual_max'],
                    'journal_rows': js['rows']})
    att = payload.get('attribution')
    if att:
        out['attribution_residual'] = sum(v for v in att.values() if v is not None) - (stats['final_equity'] - capital)
        out.update({f'attribution.{k}': v for k, v in att.items()})
    for row in payload.get('cc_holdings') or []:
        for k, v in row.items():
            if k != 'symbol' and isinstance(v, (int, float)) and not isinstance(v, bool):
                out[f"cc.{row['symbol']}.{k}"] = v
    for row in payload.get('options_monthly') or []:     # om.<YYYY-MM>.<realized|cash|economic|...>
        for k, v in row.items():
            if k != 'month' and isinstance(v, (int, float)) and not isinstance(v, bool):
                out[f"om.{row['month']}.{k}"] = v
    return out


def execute(r: Resolved, label: str | None = None) -> Outcome:
    """Run a resolved config the way the API does and build the API's run JSON (without saving it)."""
    api = _api()
    from fastapi import HTTPException
    label = label or r.spec.label
    t0 = time.perf_counter()
    try:
        if r.kind == 'options':
            store = api.get_store(r.options.ticker)
            res = engine.run(r.options, store)
            secs = time.perf_counter() - t0
            if res.daily.empty:
                raise ConfigError([f'No {r.options.ticker} sessions between {r.options.start} and {r.options.end}.'])
            payload = api.clean(api.run_payload(r.options, res, store, label, secs))
            stats, capital = dict(res.stats), r.options.capital
        else:
            pr = api.run_portfolio(r.portfolio, r.options)
            secs = time.perf_counter() - t0
            res = pr.res
            payload = api.clean(api.portfolio_payload(r.portfolio, r.options, pr, label, secs,
                                                      res.data_quality.get('lake_snapshot')))
            stats, capital = dict(pr.stats), r.portfolio.capital
    except HTTPException as e:
        raise ConfigError([str(e.detail)]) from e
    stats.setdefault('trades', 0)
    stats = {k: v for k, v in api.clean(stats).items()}
    stats.update(_derived(res, payload, stats, capital))
    return Outcome(r, payload, stats, secs, res)


def save(payload: dict, result=None) -> str:
    """Store a run JSON exactly as the API does (results/webapp/<id>.json, index.json, analysis store, and the
    audit journal sidecar when `result` (the engine Result) is given)."""
    _api().save_run(payload, result)
    return payload['id']


# ------------------------------------------------------------------------------------------- presets

def _slug(s: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', s.replace('Δ', 'd').lower()).strip('-')


def presets() -> list[dict]:
    """Every web-app preset (options presets, then portfolio presets) as a resolved config doc."""
    api = _api()
    out = []
    for name, desc, kw in api.PRESETS:
        r = resolve(Spec('options', dict(kw), None, name=f'options-{_slug(name)}', label=name, description=desc,
                         tags=['preset']))
        out.append(r.doc())
    pdefs = asdict(PortfolioConfig())
    for name, desc, kw, okw in api.P_PRESETS:
        pc = PortfolioConfig(**{**pdefs, **kw})
        r = resolve(Spec('portfolio', api._preset_options(pc, okw), asdict(pc), name=f'portfolio-{_slug(name)}',
                         label=name, description=desc, tags=['preset']))
        out.append(r.doc())
    return out


# ------------------------------------------------------------------------------------------- JSON Schema

def _field_notes(cls) -> dict[str, str]:
    """Field comments from the dataclass source (`name: type = default  # note`, continuation lines indented)."""
    notes, cur = {}, None
    try:
        src = inspect.getsource(cls).splitlines()
    except (OSError, TypeError):
        return notes
    for line in src:
        m = re.match(r'^ {4}(\w+): [^=]+=.*?(?:#\s*(.*))?$', line)
        if m:
            cur = m.group(1)
            if m.group(2):
                notes[cur] = m.group(2).strip()
            continue
        c = re.match(r'^ {8,}#\s*(.*)$', line)
        if c and cur in notes:
            notes[cur] += ' ' + c.group(1).strip()
        elif line.strip() and not c:
            cur = None
    return notes


_NUM = {'type': 'number'}
_NUM_NULL = {'anyOf': [_NUM, {'type': 'null'}]}
EXT_SCHEMA = {      # engine.Config JSON-object fields (normalized by engine.EXT_NORMALIZERS)
    'vix_steps': {'type': 'array', 'minItems': 1, 'items': {'type': 'array', 'prefixItems': [_NUM_NULL, _NUM],
                                                            'minItems': 2, 'maxItems': 2}},
    'after_loss': {'type': 'object', 'additionalProperties': False, 'properties': {
        'mode': {'enum': engine.AFTER_LOSS_MODES}, 'factor': _NUM, 'reset': {'enum': engine.AFTER_LOSS_RESETS},
        'cap_bp': _NUM_NULL, 'max_steps': {'anyOf': [{'type': 'integer', 'minimum': 1}, {'type': 'null'}]}}},
    'roll': {'type': 'object', 'additionalProperties': False, 'properties': {
        'at_dte': {'type': 'integer'}, 'when': {'enum': engine.ROLL_WHEN}, 'target_dte': {'type': 'integer'},
        'dte_range': {'type': 'array', 'items': {'type': 'integer'}, 'minItems': 2, 'maxItems': 2},
        'same_strike': {'type': 'boolean'}, 'max_rolls': {'anyOf': [{'type': 'integer', 'minimum': 1}, {'type': 'null'}]}}},
    'pm_grid': {'type': 'object', 'additionalProperties': False, 'properties': {
        'moves': {'anyOf': [{'type': 'array', 'items': _NUM, 'minItems': 1}, {'type': 'null'}]},
        'vol_shifts': {'type': 'array', 'items': _NUM, 'minItems': 1}, 'min_per_contract': _NUM,
        'house_move': _NUM_NULL}},
}


def _prop(name: str, typ: str, default: Any, choices: dict, note: str | None) -> dict:
    nullable = '| None' in typ
    base = typ.replace('| None', '').strip()
    if name == 'avoid_events':
        p = {'type': 'array', 'items': {'enum': list(engine.EVENT_KINDS)}, 'uniqueItems': True}
    elif name == 'event_window':
        p = {'oneOf': [{'const': 'before_expiry'}, {'type': 'integer', 'minimum': 1, 'maximum': 252}]}
    elif name == 'cc_underlyings':
        p = {'oneOf': [{'const': 'all'}, {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}}]}
    elif name == 'put_underlyings':
        p = {'oneOf': [{'enum': ['none', 'all']}, {'type': 'array', 'minItems': 1, 'items': {'type': 'string'}}]}
    elif name == 'universe':
        from optlab import universe
        return dict(universe.SCHEMA)
    elif name in EXT_SCHEMA:
        p = dict(EXT_SCHEMA[name])
    elif name in choices:
        p = {'enum': list(choices[name])}
    elif name in ('start', 'end'):
        p = {'type': 'string', 'format': 'date'}
    else:
        p = {'type': {'float': 'number', 'int': 'integer', 'bool': 'boolean', 'str': 'string'}.get(base, 'string')}
    if nullable:
        p = {'anyOf': [p, {'type': 'null'}]}
    p['default'] = default
    if note:
        p['description'] = note
    return p


def schema() -> dict:
    """JSON Schema (draft 2020-12) generated from engine.Config, portfolio.PortfolioConfig and the API's CHOICES."""
    api = _api()
    on, pn = _field_notes(Config), _field_notes(PortfolioConfig)
    cdef, pdef = asdict(Config()), asdict(PortfolioConfig())
    opts = {'type': 'object', 'additionalProperties': False,
            'description': 'engine.Config. Omitted fields take the defaults. In a portfolio run start, end, capital, '
                           'margin_model, pm_move, margin_call and interest_on_cash come from the portfolio.',
            'properties': {f.name: _prop(f.name, api.FIELD_TYPES[f.name], cdef[f.name], api.CHOICES, on.get(f.name))
                           for f in fields(Config)}}
    pprops = {'holdings': {'type': 'array', 'default': pdef['holdings'],
                           'description': 'weights are fractions of equity; their sum ≤ 1, the rest is cash',
                           'items': {'type': 'object', 'additionalProperties': False, 'required': ['symbol', 'weight'],
                                     'properties': {'symbol': {'type': 'string', 'pattern': '^[A-Za-z][A-Za-z0-9.\\-]{0,9}$'},
                                                    'weight': {'type': 'number', 'minimum': 0}}}}}
    pprops.update({f.name: _prop(f.name, api.PFIELD_TYPES[f.name], pdef[f.name], api.PCHOICES, pn.get(f.name))
                   for f in fields(PortfolioConfig) if f.name != 'holdings'})
    num = {'type': ['number', 'string', 'boolean', 'null']}
    return {
        '$schema': 'https://json-schema.org/draft/2020-12/schema',
        '$id': 'optlab-config-v1',
        'title': 'Optlab backtest config',
        'type': 'object', 'additionalProperties': False, 'required': ['version', 'kind'],
        'properties': {
            '$schema': {'type': 'string'},
            'version': {'const': VERSION},
            'kind': {'enum': list(KINDS)},
            'name': {'type': 'string', 'description': 'case id in a check suite (`optlab check -k`)'},
            'label': {'type': 'string', 'description': 'run label shown in the web app'},
            'description': {'type': 'string'},
            'tags': {'type': 'array', 'items': {'type': 'string'}},
            'options': {'anyOf': [{'$ref': '#/$defs/options'}, {'type': 'null'}],
                        'description': 'options run: the strategy; portfolio run: the overlay (null = none)'},
            'portfolio': {'$ref': '#/$defs/portfolio'},
            'expect': {'type': 'object', 'description':
                       'stat -> expected value; a bare number is exact to its last decimal place (counts exact); '
                       'or {"value", "abs", "rel"}. Stats: any engine stat (final_equity, trades, max_drawdown, '
                       'cc_called_away, ...), derived: skipped_entries, calls_uncovered_events, warnings, '
                       'attribution_residual, attribution.<part>, cc.<SYMBOL|TOTAL>.<column>',
                       'additionalProperties': {'anyOf': [num, {
                           'type': 'object', 'additionalProperties': False, 'required': ['value'],
                           'properties': {'value': num, 'abs': {'type': 'number', 'minimum': 0},
                                          'rel': {'type': 'number', 'minimum': 0}}}]}},
            'source': {'type': 'object', 'description': 'informational: where an export came from'},
        },
        'allOf': [{'if': {'properties': {'kind': {'const': 'options'}}},
                   'then': {'not': {'required': ['portfolio']}}}],
        '$defs': {'options': opts, 'portfolio': {'type': 'object', 'additionalProperties': False,
                                                 'description': 'portfolio.PortfolioConfig. Omitted fields take the '
                                                                'defaults.', 'properties': pprops}},
    }
