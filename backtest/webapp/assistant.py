"""Optlab's AI assistant: a low-token hybrid (contract: webapp/API.md, "AI assistant: low-token hybrid design").

Everything is code and DuckDB except three small, stateless, schema-bound Claude calls (parse, ideas, explain) on
claude-haiku-5-5 with thinking disabled and effort low. There is no agent loop, no tool use and no conversation.

  - Gap filling: REQUIRED (per mode) and QUESTIONS (per field) are fixed here; answers set fields directly.
  - Improve: a playbook built in code from the baseline config runs up to ASSISTANT_MAX_VARIANTS backtests, all
    indexed into the analysis store; ranking and robustness come from the variant_compare / split_halves views.
  - The only data the ideas / explain calls see is Markdown rendered by the DuckDB CLI from fixed SQL templates.
"""
from __future__ import annotations

import json
import logging
import math
import os
import queue
import secrets
import threading
import time
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from typing import Any, Literal, Optional, Union

import pandas as pd
from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, ValidationError, create_model

from optlab import engine, fieldmeta, portfolio
from optlab.engine import Config
from optlab.portfolio import PortfolioConfig
from webapp import analysis
from webapp import api as A

log = logging.getLogger('uvicorn.error')
router = APIRouter(prefix='/api/assistant')

ENV_FILE = A.ROOT / '.env'
ASSISTANT_DIR = A.RUNS_DIR / 'assistant'
USAGE_FILE = ASSISTANT_DIR / 'usage.json'
SETS_DIR = ASSISTANT_DIR / 'sets'
MAX_TOKENS = {'parse': 800, 'ideas': 600, 'explain': 500}
MAX_PAYLOAD = 3000            # chars of rendered Markdown per ideas / explain call
MAX_TEXT = 2000               # chars of a description
MAX_IDEAS = 2
RATIONALE_CHARS = 200
# Haiku 5.5 list prices per token (prompts <= 100K tokens): input, output, cache read 0.1x, 5-min cache write 1.25x
PRICE = {'input': 0.10e-6, 'output': 0.50e-6, 'cache_read': 0.01e-6, 'cache_write': 0.125e-6}


def _env(name: str, default: str | None = None) -> str | None:
    """A setting from the process environment, else backtest/.env (re-read each time; values are never logged)."""
    v = os.environ.get(name)
    if v:
        return v
    try:
        return dotenv_values(ENV_FILE).get(name) or default
    except OSError:
        return default


def model_name() -> str:
    return _env('ASSISTANT_MODEL', 'claude-haiku-5-5')


def max_variants() -> int:
    try:
        return max(1, min(int(_env('ASSISTANT_MAX_VARIANTS', '16')), 16))
    except ValueError:
        return 16


def daily_tokens() -> int:
    try:
        return int(_env('ASSISTANT_DAILY_TOKENS', '500000'))
    except ValueError:
        return 500_000


# ------------------------------------------------------------------------------------------- field guide
# The frozen system prompt prefix shared by all three calls: the compact field list and the allowed values.

# one copy of the field help: optlab/fieldmeta.py (also the web builder's tooltips)
OPTION_HELP = fieldmeta.option_help()
PORTFOLIO_HELP = {**fieldmeta.portfolio_help(),
                  'overlay': 'true = also run the options strategy (the options fields) in the same margin account'}
PARSE_SKIP = {'trigger', 'mark_missing', 'margin_call', 'pm_move', 'min_volume', 'max_delta_miss',
              'vix_steps', 'vix_tranche', 'after_loss', 'roll', 'pm_grid', 'quotes', 'quote_series'}   # JSON objects: set in configs only
P_PARSE_SKIP = {'pm_move', 'margin_call', 'universe'}   # universe: an object, set in JSON configs only


def _type_text(t: str, choices: list | None, name: str = '') -> str:
    if name == 'put_underlyings':
        return "'none', 'all' or list of symbols"
    if t == 'str | list[str]':
        return "'all' or list of symbols"
    if choices:
        return '|'.join(choices)
    base = t.replace('| None', '').strip()
    return base + (' or null' if '| None' in t else '')


def _field_guide() -> str:
    lines = ['OPTIONS FIELDS (options.<field>; in portfolio mode they describe the overlay):']
    for f, t in A.FIELD_TYPES.items():
        if f in PARSE_SKIP:
            continue
        lines.append(f'- {f} ({_type_text(t, A.CHOICES.get(f), f)}; default {json.dumps(getattr(Config(), f))}): '
                     f'{OPTION_HELP.get(f, "")}')
    lines.append('PORTFOLIO FIELDS (portfolio.<field>):')
    pdef = PortfolioConfig()
    for f in ['holdings', *A.PFIELD_TYPES, 'overlay']:
        if f in P_PARSE_SKIP:
            continue
        t = A.PFIELD_TYPES.get(f, 'list' if f == 'holdings' else 'bool')
        d = getattr(pdef, f, False)
        lines.append(f'- {f} ({_type_text(t, A.PCHOICES.get(f))}; default {json.dumps(d)}): {PORTFOLIO_HELP.get(f, "")}')
    return '\n'.join(lines)


FIELD_GUIDE = _field_guide()

SYSTEM_PARSE = f"""You turn a plain-English backtest description into settings for Optlab, an options and portfolio \
backtester over US stocks, ETFs and their options.

Modes: "options" = an options strategy alone on a margin account. "portfolio" = a long stock/ETF portfolio, \
optionally with an options overlay in the same account. Pick "portfolio" when the text describes holding stocks \
or ETFs (allocations, weights, rebalancing, buy and hold); otherwise keep the current mode.

Rules:
- Fill only fields the text actually states or clearly implies. Leave every other field null. Never fill a field \
just to restate its default.
- Deltas are fractions: "30 delta" or "30Δ" = 0.30. bp_pct, risk_pct, max_bp_util and weights are fractions: \
"30% of buying power" = 0.30. take_profit_pct, stop_loss_pct and dd_pause_pct are percents: "50% take profit" = 50.
- "Close at 21 DTE" = exit_at_dte 21. "Hold to expiry" = exit_sessions_before_expiry 0.
- Dates are YYYY-MM-DD; a bare year means its first or last trading day. Symbols are uppercase tickers.
- In portfolio mode set portfolio.overlay true when an options strategy is described, false when the text says \
there is none.
- List anything you could not map to a field in "unclear", as short phrases. Do not ask questions.

{FIELD_GUIDE}"""

SYSTEM_IDEAS = f"""You suggest at most 2 new backtest variants for Optlab, an options and portfolio backtester. \
The goal is to beat SPY's total return over the same dates, robustly (in both halves of the range).

You get the baseline's diagnostics and the best variants already tested, as Markdown tables. Fractions such as \
0.0403 mean 4.03%. excess = strategy minus SPY. h1/h2 = the first and second half of the range. changes lists \
what each variant changed from the baseline.

Rules:
- Each idea changes 1 to 3 fields, given as options.<field> or portfolio.<field>, using only the fields and \
allowed values below. Do not change ticker, start, end or capital.
- Do not repeat a change that was already tested. Prefer ideas that fix a weak spot shown in the diagnostics.
- title: at most 8 words. rationale: one sentence, at most 200 characters, citing the weak spot it targets.

{FIELD_GUIDE}"""

SYSTEM_EXPLAIN = f"""You explain the result of an Optlab improve run to a trader in 3 to 5 plain sentences.

You get one Markdown table: every tested variant ranked by excess CAGR over SPY (rank 1 is the winner), with \
Sharpe and max drawdown as tie-breakers. Fractions such as 0.0403 mean 4.03%. h1_excess and h2_excess are the \
excess return over SPY in the first and second half of the date range; robust = true only when the variant beat \
SPY in both halves. source is baseline, playbook or ideas.

Say why the winner ranks first compared with the baseline, whether it beats SPY, and give the robustness \
verdict. Use only numbers that appear in the table, written as they appear or as the same value in percent. \
Never invent, estimate or compute other numbers. No lists, no headings, no advice to trade.

Field meanings, for reading the variant titles:
{FIELD_GUIDE}"""


# ------------------------------------------------------------------------------------------- output schemas

SPECIAL_TYPES = {'avoid_events': list[Literal[tuple(engine.EVENT_KINDS)]],
                 'event_window': Union[Literal['before_expiry'], int],
                 'cc_underlyings': Union[Literal['all'], list[str]],
                 'put_underlyings': Union[Literal['none', 'all'], list[str]]}


def _partial_model(name: str, types: dict, choices: dict, skip: set, extra: dict | None = None):
    pytypes = {'float': float, 'int': int, 'bool': bool, 'str': str}
    fields_ = {}
    for f, t in types.items():
        if f in skip:
            continue
        py = SPECIAL_TYPES[f] if f in SPECIAL_TYPES and types is A.FIELD_TYPES else \
            Literal[tuple(choices[f])] if f in choices else pytypes[t.replace('| None', '').strip()]
        fields_[f] = (Optional[py], None)
    fields_.update(extra or {})
    return create_model(name, __config__=ConfigDict(extra='forbid'), **fields_)


class Holding(BaseModel):
    model_config = ConfigDict(extra='forbid')
    symbol: str
    weight: float


OptionsFields = _partial_model('OptionsFields', A.FIELD_TYPES, A.CHOICES, PARSE_SKIP)
PortfolioFields = _partial_model('PortfolioFields', A.PFIELD_TYPES, A.PCHOICES, P_PARSE_SKIP,
                                 {'holdings': (Optional[list[Holding]], None), 'overlay': (Optional[bool], None)})


class ParseOut(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['options', 'portfolio']
    options: OptionsFields
    portfolio: PortfolioFields
    unclear: list[str]


IDEA_OPTION_FIELDS = ['structure', 'put_delta', 'call_delta', 'wing_mode', 'wing_width', 'wing_delta', 'entry_freq',
                      'target_dte', 'dte_min', 'dte_max', 'monthly_only', 'take_profit_pct', 'stop_loss_pct',
                      'exit_sessions_before_expiry', 'exit_at_dte', 'max_hold_days', 'exit_on_breach', 'sizing',
                      'bp_pct', 'risk_pct', 'fixed_qty', 'max_bp_util', 'max_open', 'min_credit', 'iv_min', 'iv_max',
                      'trend_sma', 'avoid_earnings', 'dd_pause_pct', 'vix_min', 'vix_max', 'require_contango',
                      'vix_pct_max', 'iv_rank_min', 'iv_rank_max', 'avoid_events', 'event_window']
IDEA_PORTFOLIO_FIELDS = ['overlay', 'rebalance', 'drift_pct', 'leverage']
IDEA_FIELDS = [f'options.{f}' for f in IDEA_OPTION_FIELDS] + [f'portfolio.{f}' for f in IDEA_PORTFOLIO_FIELDS]


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid')
    field: Literal[tuple(IDEA_FIELDS)]
    value: float | bool | str | None


class Idea(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str
    rationale: str
    changes: list[Change]


class IdeasOut(BaseModel):
    model_config = ConfigDict(extra='forbid')
    ideas: list[Idea]


class ExplainOut(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sentences: list[str]


# ------------------------------------------------------------------------------------------- usage and the cap

_usage_lock = threading.Lock()
USAGE_KEYS = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens', 'calls')


def _today() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%d')


def _read_usage() -> dict:
    try:
        return json.loads(USAGE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _cost(u: dict) -> float:
    uncached = u.get('input_tokens', 0) - u.get('cache_read_input_tokens', 0) - u.get('cache_creation_input_tokens', 0)
    return round(max(uncached, 0) * PRICE['input'] + u.get('output_tokens', 0) * PRICE['output'] +
                 u.get('cache_read_input_tokens', 0) * PRICE['cache_read'] +
                 u.get('cache_creation_input_tokens', 0) * PRICE['cache_write'], 6)


def usage_today() -> dict:
    u = {k: 0 for k in USAGE_KEYS} | _read_usage().get(_today(), {})
    return {**{k: u[k] for k in USAGE_KEYS}, 'est_cost_usd': _cost(u)}


def _record(u: dict) -> None:
    """Add one call's usage to today's totals (input_tokens counts cached input too); keeps 31 days."""
    with _usage_lock:
        allu = _read_usage()
        day = {k: 0 for k in USAGE_KEYS} | allu.get(_today(), {})
        for k in USAGE_KEYS:
            day[k] += u.get(k, 0)
        allu[_today()] = day
        allu = dict(sorted(allu.items())[-31:])
        ASSISTANT_DIR.mkdir(parents=True, exist_ok=True)
        A._write_json(USAGE_FILE, allu)


def _over_cap() -> bool:
    u = usage_today()
    return u['input_tokens'] + u['output_tokens'] >= daily_tokens()


# ------------------------------------------------------------------------------------------- the LLM calls

def availability() -> tuple[bool, str | None]:
    """(available, reason). Credentials: ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN in the env or backtest/.env."""
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False, 'the anthropic SDK is not installed (cd backtest && uv add anthropic)'
    if not (_env('ANTHROPIC_API_KEY') or _env('ANTHROPIC_AUTH_TOKEN')):
        return False, 'no Anthropic credential: add ANTHROPIC_API_KEY to backtest/.env'
    if _over_cap():
        return False, f'the daily token cap ({daily_tokens():,}) is used up; deterministic features still work'
    return True, None


def _client():
    import anthropic
    for name in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN'):
        if not os.environ.get(name):
            v = _env(name)
            if v:
                os.environ[name] = v            # added to backtest/.env after start: the SDK reads the env
    return anthropic.Anthropic(max_retries=2, timeout=60.0)


def _gate() -> None:
    ok_, reason = availability()
    if not ok_:
        raise HTTPException(429 if _over_cap() else 503, reason)


def _compact(x):
    """The schema without titles and the '{default: None}' descriptions transform_schema adds (fewer tokens)."""
    if isinstance(x, dict):
        return {k: _compact(v) for k, v in x.items()
                if k != 'title' and not (k == 'description' and str(v).startswith('{default'))}
    if isinstance(x, list):
        return [_compact(v) for v in x]
    return x


def llm(kind: str, system: str, user: str, schema: type[BaseModel]) -> tuple[BaseModel, dict]:
    """One stateless, schema-bound call. Returns (parsed output, this call's usage).

    stop_reason is checked before the content: refusal -> 422 with a friendly message (Haiku 5.5 has no server-side
    fallback); max_tokens -> one retry, then 502. Uses messages.create() with the pydantic schema converted by
    anthropic.transform_schema (what messages.parse() sends), then validates with the same pydantic model, because
    parse() validates before stop_reason can be read."""
    _gate()
    import anthropic
    client = _client()
    fmt = {'type': 'json_schema', 'schema': _compact(anthropic.transform_schema(schema.model_json_schema()))}
    total = {k: 0 for k in USAGE_KEYS}
    for attempt in range(2):
        try:
            msg = client.messages.create(
                model=model_name(), max_tokens=MAX_TOKENS[kind], thinking={'type': 'disabled'},
                output_config={'effort': 'low', 'format': fmt},
                system=[{'type': 'text', 'text': system, 'cache_control': {'type': 'ephemeral'}}],
                messages=[{'role': 'user', 'content': user}])
        except anthropic.AuthenticationError as e:
            raise HTTPException(503, 'the Anthropic credential was rejected (check ANTHROPIC_API_KEY)') from e
        except anthropic.PermissionDeniedError as e:
            raise HTTPException(503, f'the Anthropic credential lacks access to {model_name()}') from e
        except anthropic.RateLimitError as e:
            raise HTTPException(429, 'Anthropic rate limit: try again in a minute') from e
        except anthropic.APIConnectionError as e:
            raise HTTPException(503, 'cannot reach the Anthropic API') from e
        except anthropic.APIStatusError as e:
            raise HTTPException(502, f'Anthropic API error {e.status_code}') from e
        u = msg.usage
        cr, cw = u.cache_read_input_tokens or 0, u.cache_creation_input_tokens or 0
        call = {'input_tokens': u.input_tokens + cr + cw, 'output_tokens': u.output_tokens,
                'cache_read_input_tokens': cr, 'cache_creation_input_tokens': cw, 'calls': 1}
        _record(call)
        for k in USAGE_KEYS:
            total[k] += call[k]
        if msg.stop_reason == 'refusal':
            raise HTTPException(422, 'The assistant declined this request. Try rephrasing it as a plain backtest '
                                     'description.')
        if msg.stop_reason == 'max_tokens':
            if attempt == 0:
                continue
            raise HTTPException(502, f'The assistant ran past its {MAX_TOKENS[kind]}-token limit twice.')
        text = next((b.text for b in msg.content if b.type == 'text'), '')
        try:
            out = schema.model_validate_json(text)
        except ValidationError as e:
            raise HTTPException(502, 'The assistant returned an answer that does not fit the schema.') from e
        return out, {**total, 'est_cost_usd': _cost(total)}
    raise HTTPException(502, 'no answer')                       # unreachable


# ------------------------------------------------------------------------------------------- gap filling

DEFAULT = Config()
PDEFAULT = PortfolioConfig()
_END = pd.Timestamp(DEFAULT.end)
RANGE_CHOICES = [
    {'label': f'Last 2 years ({DEFAULT.start} to {DEFAULT.end})', 'value': {'start': DEFAULT.start, 'end': DEFAULT.end}},
    {'label': f'All option data (2024-02-01 to {DEFAULT.end})', 'value': {'start': '2024-02-01', 'end': DEFAULT.end}},
    {'label': 'Last 12 months', 'value': {'start': (_END - pd.DateOffset(years=1)).strftime('%Y-%m-%d'),
                                          'end': DEFAULT.end}},
]
HOLDINGS_CHOICES = [{'label': n, 'value': kw['holdings']} for n, _, kw, okw in A.P_PRESETS if okw is None]


def _delta_q(kind: str) -> dict:
    return {'question': f'Which {kind} delta should the main {kind} leg target?',
            'options': [{'label': f'{d * 100:.0f}Δ', 'value': d} for d in (0.16, 0.20, 0.30)],
            'default': 0.30}


QUESTIONS = {
    'options.ticker': {'question': 'Which underlying should the options trade on?',
                       'options': [{'label': t, 'value': t} for t in ('SPY', 'QQQ', 'IWM', 'AAPL')], 'default': 'SPY'},
    'options.structure': {'question': 'Which option structure?',
                          'options': [{'label': s, 'value': s} for s in
                                      ('Short put', 'Short strangle', 'Iron condor', 'Put credit spread')],
                          'default': DEFAULT.structure},
    'options.put_delta': _delta_q('put'),
    'options.call_delta': _delta_q('call'),
    'options.target_dte': {'question': 'How far out should each trade expire?',
                           'options': [{'label': f'{d} days', 'value': d} for d in (30, 45, 60)],
                           'default': DEFAULT.target_dte},
    'options.sizing': {'question': 'How should each trade be sized?',
                       'options': [{'label': '% of buying power', 'value': 'bp_pct'},
                                   {'label': '% of equity at risk', 'value': 'risk_pct'},
                                   {'label': 'Fixed contracts', 'value': 'fixed'}], 'default': DEFAULT.sizing},
    'options.bp_pct': {'question': 'What share of buying power per trade?',
                       'options': [{'label': f'{v:.0%}', 'value': v} for v in (0.10, 0.20, 0.30, 0.50)],
                       'default': DEFAULT.bp_pct},
    'options.risk_pct': {'question': 'What share of equity at risk per trade (max loss)?',
                         'options': [{'label': f'{v:.0%}', 'value': v} for v in (0.01, 0.02, 0.05)],
                         'default': DEFAULT.risk_pct},
    'options.fixed_qty': {'question': 'How many contracts per trade?',
                          'options': [{'label': str(v), 'value': v} for v in (1, 2, 5)], 'default': DEFAULT.fixed_qty},
    'options.capital': {'question': 'Starting capital?',
                        'options': [{'label': f'${v / 1000:.0f}k', 'value': v} for v in
                                    (50_000.0, 100_000.0, 150_000.0, 250_000.0)], 'default': DEFAULT.capital},
    'options.range': {'question': 'Which date range?', 'options': RANGE_CHOICES, 'default': RANGE_CHOICES[0]['value']},
    'portfolio.holdings': {'question': 'What should the portfolio hold?', 'options': HOLDINGS_CHOICES,
                           'default': PDEFAULT.holdings},
    'portfolio.rebalance': {'question': 'How often should it rebalance?',
                            'options': [{'label': r.capitalize(), 'value': r} for r in
                                        ('quarterly', 'monthly', 'yearly', 'none')], 'default': PDEFAULT.rebalance},
    'portfolio.leverage': {'question': 'How much leverage on the stock?',
                           'options': [{'label': f'{v:g}×', 'value': v} for v in (1.0, 1.2, 1.5)],
                           'default': PDEFAULT.leverage},
    'portfolio.overlay': {'question': 'Add an options overlay in the same margin account?',
                          'options': [{'label': 'No overlay', 'value': False},
                                      {'label': 'Yes, sell options on the margin excess', 'value': True}],
                          'default': False},
}
AMOUNT = {'bp_pct': 'options.bp_pct', 'risk_pct': 'options.risk_pct', 'fixed': 'options.fixed_qty'}
# fields worth showing as "assumed" (defaults the user did not set), per mode
ASSUMED = {'options': ['options.entry_freq', 'options.exit_sessions_before_expiry', 'options.take_profit_pct',
                       'options.stop_loss_pct', 'options.margin_model', 'options.fee_pct'],
           'portfolio': ['portfolio.range', 'portfolio.capital', 'portfolio.margin_model',
                         'portfolio.interest_on_cash', 'portfolio.cost_bps']}
OVERLAY_ASSUMED = ['options.target_dte', 'options.entry_freq', 'options.sizing', 'options.bp_pct',
                   'options.exit_sessions_before_expiry']
PSEUDO = {'options.range', 'portfolio.range', 'portfolio.overlay'}


def _delta_fields(structure: str) -> list[str]:
    legs = engine.STRUCTURES.get(structure, [])
    if structure == 'Calendar spread' or structure.endswith('box spread'):   # calendar: ATM by default; box: by width
        return []
    out = []
    if any(k == 'P' and r == 'main' for k, _, r in legs):
        out.append('options.put_delta')
    if any(k == 'C' and r == 'main' for k, _, r in legs):
        out.append('options.call_delta')
    return out


def required(mode: str, opts: dict | None) -> list[str]:
    """REQUIRED: the fields that change a strategy's meaning, for this mode and the draft so far."""
    if mode == 'options':
        return ['options.ticker', 'options.structure', *_delta_fields(opts['structure']), 'options.target_dte',
                'options.sizing', AMOUNT[opts['sizing']], 'options.capital', 'options.range']
    r = ['portfolio.holdings', 'portfolio.rebalance', 'portfolio.leverage', 'portfolio.overlay']
    if opts is not None:
        r += ['options.structure', *_delta_fields(opts['structure'])]
    return r


REQUIRED = {'options': ['options.ticker', 'options.structure', 'options.put_delta|options.call_delta',
                        'options.target_dte', 'options.sizing', 'options.bp_pct|options.risk_pct|options.fixed_qty',
                        'options.capital', 'options.range'],
            'portfolio': ['portfolio.holdings', 'portfolio.rebalance', 'portfolio.leverage', 'portfolio.overlay',
                          'options.structure (overlay on)', 'options.put_delta|options.call_delta (overlay on)']}


def _split(values: dict) -> tuple[dict, dict, bool | None]:
    """Qualified values -> (options raw, portfolio raw, overlay flag)."""
    o, p, overlay = {}, {}, None
    for k, v in values.items():
        scope, _, f = k.partition('.')
        if k == 'portfolio.overlay':
            overlay = bool(v)
        elif f == 'range':
            v = v if isinstance(v, dict) else {}
            (o if scope == 'options' else p).update({x: v[x] for x in ('start', 'end') if x in v})
        elif scope == 'options':
            o[f] = v
        elif scope == 'portfolio':
            p[f] = v
    return o, p, overlay


def _widen(kw: dict, raw: dict) -> None:
    """target_dte widens [dte_min, dte_max] unless those were set; exit_at_dte drops the session-count exit."""
    t = kw['target_dte']
    if 'dte_min' not in raw:
        kw['dte_min'] = min(kw['dte_min'], t)
    if 'dte_max' not in raw:
        kw['dte_max'] = max(kw['dte_max'], t)
    if raw.get('exit_at_dte') is not None and 'exit_sessions_before_expiry' not in raw:
        kw['exit_sessions_before_expiry'] = 0
    if kw.get('structure') in engine.COVERED and 'exit_sessions_before_expiry' not in raw:
        kw['exit_sessions_before_expiry'] = 0       # a covered call holds to expiry so shares can be called away


def _bad_fields(raw: dict, errs: list[str], scope: str) -> set[str]:
    """Qualified names of the raw fields named in the coercion errors (they keep their defaults)."""
    named = {e.split(' ', 1)[0].rstrip(':') for e in errs}       # _coerce messages start with the field name
    bad = {f'{scope}.{k}' for k in raw if k in named}
    if 'holdings' in raw and any(k not in raw for k in named):      # holdings messages name a symbol instead
        bad.add(f'{scope}.holdings')
    return bad


def draft_response(mode: str, values: dict, unclear: list[str] | None = None, usage: dict | None = None) -> dict:
    """The draft = defaults <- parsed <- answers, validated; the filled / assumed fields and the open questions."""
    o_raw, p_raw, overlay = _split(values)
    problems = list(unclear or [])
    filled = set(values)
    if 'ticker' in o_raw and not (isinstance(o_raw['ticker'], str) and
                                  A.data.TICKER_RE.match(o_raw['ticker'].strip().upper())):
        problems.append(f"ticker: not a symbol: {o_raw.pop('ticker')!r}")
        filled.discard('options.ticker')
    okw, oerr = A.config_kwargs(o_raw)
    _widen(okw, o_raw)
    problems += oerr
    filled -= _bad_fields(o_raw, oerr, 'options')
    if mode == 'portfolio':
        pkw, perr = A.portfolio_kwargs(p_raw)
        problems += perr
        filled -= _bad_fields(p_raw, perr, 'portfolio')
        if overlay is None and o_raw:                       # an options strategy was described: overlay on
            overlay = True
            filled.add('portfolio.overlay')
        pc = PortfolioConfig(**pkw)
        problems += pc.problems()
        cfg = portfolio.overlay_config(Config(**okw), pc) if overlay else None
        if cfg is not None:
            problems += [f'options: {x}' for x in cfg.problems()]
        draft = {'options': asdict(cfg) if cfg is not None else None, 'portfolio': asdict(pc)}
        opts = draft['options']
    else:
        cfg = Config(**okw)
        problems += cfg.problems()
        draft = {'options': asdict(cfg), 'portfolio': None}
        opts = draft['options']
    if 'options.start' in filled or 'options.end' in filled:
        filled.add('options.range')
    if 'portfolio.start' in filled or 'portfolio.end' in filled:
        filled.add('portfolio.range')
    req = required(mode, opts)
    questions = []
    for f in req:
        if f in filled:
            continue
        q = dict(QUESTIONS[f], field=f)
        questions.append(q)
    shown = ASSUMED[mode] + (OVERLAY_ASSUMED if mode == 'portfolio' and opts is not None else [])
    assumed = [f for f in shown if f not in filled and f not in req]
    order = {f: i for i, f in enumerate(req)}
    return A.clean({'mode': mode, 'draft': draft,
                    'filled': sorted(filled, key=lambda f: (order.get(f, 99), f)),
                    'assumed': assumed, 'questions': questions, 'problems': problems,
                    'ready': not questions and not [p for p in problems if p not in (unclear or [])],
                    'unclear': list(unclear or []), 'usage': usage})


def _values_from_draft(mode: str, draft: dict, filled: list[str] | None) -> dict:
    """Recover the explicitly set values from a returned draft and its `filled` list (or, without one, the fields
    that differ from the defaults)."""
    o = (draft or {}).get('options')
    p = (draft or {}).get('portfolio')
    vals = {}
    if filled is None:
        dflt_o, dflt_p = asdict(DEFAULT), asdict(PDEFAULT)
        if isinstance(o, dict):
            vals.update({f'options.{k}': v for k, v in o.items() if k in dflt_o and v != dflt_o[k]})
        if mode == 'portfolio' and isinstance(p, dict):
            vals.update({f'portfolio.{k}': v for k, v in p.items() if k in dflt_p and v != dflt_p[k]})
            vals['portfolio.overlay'] = o is not None
            for k in ('options.start', 'options.end', 'options.capital', 'options.margin_model', 'options.pm_move',
                      'options.margin_call', 'options.interest_on_cash'):
                vals.pop(k, None)                         # overlay copies of the portfolio's account fields
        return vals
    for f in filled:
        scope, _, k = f.partition('.')
        src = o if scope == 'options' else p
        if f == 'portfolio.overlay':
            vals[f] = o is not None
        elif k == 'range':
            if isinstance(src, dict):
                vals[f] = {'start': src.get('start'), 'end': src.get('end')}
        elif isinstance(src, dict) and k in src:
            vals[f] = src[k]
    return vals


# ------------------------------------------------------------------------------------------- variants

@dataclass
class Spec:
    mode: str                               # options | portfolio
    cfg: Config | None                      # the options strategy (options mode) or the overlay (None = none)
    pc: PortfolioConfig | None


def spec_of_run(run: dict) -> Spec:
    c = run.get('config') or {}
    if run.get('kind') == 'portfolio':
        pc = A.make_portfolio(c.get('portfolio'))
        return Spec('portfolio', A.make_overlay(c.get('options'), pc, check=False), pc)
    return Spec('options', A.make_config(c, check=False), None)


def apply_changes(base: Spec, changes: dict) -> Spec:
    """base + {"options.<f>"/"portfolio.<f>": value}; ValueError with the reason when the result is invalid.

    portfolio.* keys on an options baseline turn it into a portfolio (the baseline's dates and capital, 100% SPY
    unless holdings are given) with the baseline strategy as the overlay. portfolio.overlay true/false adds (the
    default SPY 30-delta put) or removes the overlay."""
    o_raw = {k[8:]: v for k, v in changes.items() if k.startswith('options.')}
    p_raw = {k[10:]: v for k, v in changes.items() if k.startswith('portfolio.')}
    unknown = [k for k in changes if not k.startswith(('options.', 'portfolio.'))]
    if unknown:
        raise ValueError(f'unknown field(s): {", ".join(unknown)}')
    overlay_flag = p_raw.pop('overlay', None)
    mode, cfg = base.mode, base.cfg
    if base.mode == 'options':
        if p_raw or overlay_flag:
            mode = 'portfolio'
            pc_raw = {'start': cfg.start, 'end': cfg.end, 'capital': cfg.capital, **p_raw}
        else:
            pc_raw = None
    else:
        pc_raw = {**asdict(base.pc), **p_raw}
    if mode == 'portfolio':
        if overlay_flag is False:
            if o_raw:
                raise ValueError('options changes with the overlay turned off')
            cfg = None
        elif cfg is None and (overlay_flag or o_raw):
            cfg = Config()
    try:
        if mode == 'options':
            raw = {**asdict(cfg), **o_raw}
            kw, errs = A.config_kwargs(raw)
            if errs:
                raise ValueError('; '.join(errs))
            _widen(kw, o_raw)
            new = Config(**kw)
            probs = new.problems()
            if probs:
                raise ValueError(' '.join(probs))
            return Spec('options', new, None)
        pc = A.make_portfolio(pc_raw)
        if cfg is None:
            return Spec('portfolio', None, pc)
        kw, errs = A.config_kwargs({**asdict(cfg), **o_raw})
        if errs:
            raise ValueError('; '.join(errs))
        _widen(kw, o_raw)
        return Spec('portfolio', A.make_overlay(kw, pc), pc)
    except HTTPException as e:
        raise ValueError(str(e.detail)) from e


def _same(a: Spec, b: Spec) -> bool:
    return a.mode == b.mode and (asdict(a.cfg) if a.cfg else None) == (asdict(b.cfg) if b.cfg else None) and \
        (asdict(a.pc) if a.pc else None) == (asdict(b.pc) if b.pc else None)


def playbook(base: Spec) -> list[tuple[str, dict]]:
    """The deterministic Improve variants (title, changes), capped at ASSISTANT_MAX_VARIANTS. Each lever applies
    only where it fits the structure or mode; levers that would not change the config are left out."""
    out: list[tuple[str, dict]] = []
    cfg, pc = base.cfg, base.pc
    if base.mode == 'options':
        out.append(('100% SPY + this strategy as an overlay on margin excess',
                    {'portfolio.holdings': [{'symbol': 'SPY', 'weight': 1.0}]}))
    elif cfg is None:
        out.append(('Add the SPY 30Δ put overlay on margin excess', {'portfolio.overlay': True}))
    if base.mode == 'portfolio' and pc.leverage != 1.2:
        out.append(('Leverage 1.2×', {'portfolio.leverage': 1.2}))
    if cfg is not None:
        sell = engine.STRUCTURES[cfg.structure][0][1] < 0
        deltas = [(f, getattr(cfg, f.split('.')[1])) for f in _delta_fields(cfg.structure)]

        def delta_moves(step):
            for f, d in deltas:
                for sgn in (-1, 1):
                    v = round(d + sgn * step, 2)
                    if 0.05 <= v <= 0.60:
                        out.append((f"{'Put' if 'put' in f else 'Call'} Δ {v:.2f}", {f: v}))
        delta_moves(0.05)
        for d in (30, 45):
            if cfg.target_dte != d:
                out.append((f'Target {d} DTE', {'options.target_dte': d}))
        if cfg.take_profit_pct != 50:
            out.append(('Take profit at 50%', {'options.take_profit_pct': 50.0}))
        if sell and cfg.stop_loss_pct != 200:
            out.append(('Stop loss at 200%', {'options.stop_loss_pct': 200.0}))
        if cfg.exit_at_dte != 21 and cfg.target_dte > 21:
            out.append(('Close at 21 DTE', {'options.exit_at_dte': 21}))
        # market-regime guard rails, ahead of the size and ±0.10 delta levers so the cap trims those first
        if cfg.vix_min is None or cfg.vix_min < 15:
            out.append(('Only enter with VIX ≥ 15', {'options.vix_min': 15.0}))
        if not cfg.require_contango:
            out.append(('Only enter in VIX contango', {'options.require_contango': True}))
        if not ({'FOMC', 'CPI'} <= set(cfg.avoid_events) and cfg.event_window == 'before_expiry'):
            out.append(('Avoid FOMC/CPI before expiry', {'options.avoid_events': ['FOMC', 'CPI'],
                                                         'options.event_window': 'before_expiry'}))
        if cfg.iv_rank_min is None or cfg.iv_rank_min < 30:
            out.append(('Only enter with IV rank ≥ 30', {'options.iv_rank_min': 30.0}))
        if cfg.sizing in ('bp_pct', 'risk_pct'):
            f = cfg.sizing
            for m in (0.5, 1.5):
                v = round(getattr(cfg, f) * m, 4)
                what = 'buying power' if f == 'bp_pct' else 'equity at risk'
                out.append((f'Size {v:.1%} of {what} (×{m:g})', {f'options.{f}': v}))
        delta_moves(0.10)
    return out[:max_variants()]


def execute(spec: Spec, label: str, extra: dict) -> dict:
    if spec.mode == 'options':
        return A.execute_options(spec.cfg, label, extra)
    return A.execute_portfolio(spec.pc, spec.cfg, label, extra)


# ------------------------------------------------------------------------------------------- rendering (LLM input)

def _sql_id(x: str, kind: str) -> str:
    rx = analysis.SET_ID_RE if kind == 'set' else analysis.RUN_ID_RE
    if not rx.match(x or ''):
        raise HTTPException(404, f'no {kind} {x!r}')
    return x


DIAG_SQL = "SELECT * EXCLUDE (run_id, max_gross_leverage) FROM diagnostics WHERE run_id = '{run}'"
TOP_SQL = ("SELECT rank, title, source, cagr, excess_cagr, sharpe, max_dd, h1_excess, h2_excess, robust, changes "
           "FROM variant_compare WHERE set_id = '{set}' AND (rank <= {n} OR source = 'baseline') ORDER BY rank")
EXPLAIN_SQL = ("SELECT rank, title, source, cagr, spy_cagr, excess_cagr, sharpe, max_dd, h1_excess, h2_excess, robust "
               "FROM variant_compare WHERE set_id = '{set}' AND (rank <= {n} OR source = 'baseline') ORDER BY rank")


def _fit(build, ns=(18, 12, 10, 7, 5, 3, 1)) -> str:
    """The first payload that fits MAX_PAYLOAD, shrinking the row count."""
    for n in ns:
        s = build(n)
        if len(s) <= MAX_PAYLOAD:
            return s
    return s[:MAX_PAYLOAD]


def ideas_payload(set_id: str, baseline_run_id: str) -> str:
    diag = analysis.render(DIAG_SQL.format(run=_sql_id(baseline_run_id, 'run')))
    return _fit(lambda n: 'Baseline diagnostics:\n' + diag + '\n\nBest variants tested so far:\n' +
                analysis.render(TOP_SQL.format(set=_sql_id(set_id, 'set'), n=n)), ns=(5, 4, 3, 2, 1))


def explain_payload(set_id: str) -> str:
    return _fit(lambda n: 'Improve result, ranked:\n' +
                analysis.render(EXPLAIN_SQL.format(set=_sql_id(set_id, 'set'), n=n)))


# ------------------------------------------------------------------------------------------- improve job

_job_lock = threading.Lock()
_job_state: dict = {}


def _set_path(set_id: str):
    return SETS_DIR / f'{_sql_id(set_id, "set")}.json'


def result_of(set_id: str, baseline_run_id: str, extra: dict) -> dict:
    ranking = analysis.query('SELECT * EXCLUDE (set_id) FROM variant_compare WHERE set_id = ? ORDER BY rank',
                             [set_id])
    for r in ranking:
        try:
            r['changes'] = json.loads(r['changes'] or '{}')
        except ValueError:
            pass
    diag = analysis.query('SELECT * FROM diagnostics WHERE run_id = ?', [baseline_run_id])
    win = ranking[0] if ranking else {}
    return A.clean({'set_id': set_id, 'baseline_run_id': baseline_run_id, 'ranking': ranking,
                    'winner_run_id': win.get('run_id'), 'robust': bool(win.get('robust')),
                    'beats_spy': bool(win.get('beats_spy')), 'diagnostics': diag[0] if diag else {}, **extra})


def _improve(set_id: str, base_run: dict, use_ideas: bool, emit) -> None:
    t0 = time.perf_counter()
    created = datetime.now(timezone.utc).isoformat(timespec='seconds')
    bid = base_run['id']
    usage = {k: 0 for k in USAGE_KEYS}
    try:
        if not analysis.has_run(bid):
            analysis.index_run(base_run)
        base = spec_of_run(base_run)
        plays = playbook(base)
        total = len(plays) + (MAX_IDEAS if use_ideas else 0)
        analysis.add_set_row(set_id, 0, bid, bid, 'Baseline', 'baseline', {}, created)
        seq, done = 0, 0
        emit('status', {'text': f'Running {len(plays)} playbook variants', 'done': 0, 'total': total})

        def run_one(title, source, changes, rationale=None):
            nonlocal seq, done
            seq += 1
            item = {'title': title, 'source': source, 'changes': changes}
            if rationale:
                item['rationale'] = rationale
            try:
                spec = apply_changes(base, changes)
                if _same(spec, base):
                    raise ValueError('no change from the baseline')
                run = execute(spec, f'AI: {title}', {'origin': 'assistant', 'improve_set': set_id})
                analysis.add_set_row(set_id, seq, bid, run['id'], title, source, changes, created)
                item.update(run_id=run['id'], stats=run['stats'])
            except (ValueError, HTTPException) as e:
                item.update(run_id=None, error=str(getattr(e, 'detail', e)))
            done += 1
            emit('variant', item)
            emit('status', {'text': f'{done} of {total}: {title}', 'done': done, 'total': total})

        for title, changes in plays:
            run_one(title, 'playbook', changes)

        ideas_info = {'status': 'off', 'reason': 'ideas=false', 'count': 0}
        if use_ideas:
            ok_, reason = availability()
            if not ok_:
                ideas_info = {'status': 'skipped', 'reason': reason, 'count': 0}
                emit('status', {'text': f'Ideas skipped: {reason}', 'done': done, 'total': len(plays)})
            else:
                emit('status', {'text': 'Asking for up to 2 ideas', 'done': done, 'total': total})
                try:
                    out, u = llm('ideas', SYSTEM_IDEAS, ideas_payload(set_id, bid), IdeasOut)
                    usage = {k: usage[k] + u[k] for k in USAGE_KEYS}
                    ideas = out.ideas[:MAX_IDEAS]
                    ideas_info = {'status': 'ran', 'reason': None, 'count': len(ideas)}
                    total = len(plays) + len(ideas)
                    for idea in ideas:
                        ch = {c.field: c.value for c in idea.changes}
                        run_one(idea.title.strip()[:80] or 'Idea', 'ideas', ch, idea.rationale.strip()[:RATIONALE_CHARS])
                except HTTPException as e:
                    ideas_info = {'status': 'skipped', 'reason': str(e.detail), 'count': 0}
                    emit('status', {'text': f'Ideas skipped: {e.detail}', 'done': done, 'total': len(plays)})
        secs = round(time.perf_counter() - t0, 1)
        res = result_of(set_id, bid, {'ideas': ideas_info, 'seconds': secs, 'created_at': created,
                                      'usage': {**usage, 'est_cost_usd': _cost(usage)}})
        SETS_DIR.mkdir(parents=True, exist_ok=True)
        A._write_json(_set_path(set_id), res)
        emit('result', res)
        emit('done', {'usage': {**usage, 'est_cost_usd': _cost(usage)}, 'seconds': secs})
    except Exception as e:  # noqa: BLE001 - the stream must end with an event, whatever happened
        log.exception('improve %s failed', set_id)
        emit('error', {'detail': f'{type(e).__name__}: {getattr(e, "detail", e)}'})
    finally:
        _job_state.clear()
        _job_lock.release()


def _sse(event: str, data: Any) -> str:
    return f'event: {event}\ndata: {json.dumps(A.clean(data), separators=(",", ":"))}\n\n'


# ------------------------------------------------------------------------------------------- endpoints

class ParseBody(BaseModel):
    text: str
    mode: Literal['options', 'portfolio'] | None = None


class AnswerBody(BaseModel):
    mode: Literal['options', 'portfolio']
    draft: dict[str, Any] = {}
    answers: dict[str, Any] = {}
    filled: list[str] | None = None


class ImproveBody(BaseModel):
    run_id: str
    ideas: bool = True


class ExplainBody(BaseModel):
    set_id: str
    refresh: bool = False


@router.get('/status')
def status():
    ok_, reason = availability()
    return A.ok({'available': ok_, 'model': model_name(), 'reason': reason, 'usage_today': usage_today(),
                 'improve_running': _job_lock.locked(), 'improve_set': _job_state.get('set_id'),
                 'limits': {'daily_tokens': daily_tokens(), 'max_tokens': MAX_TOKENS, 'payload_chars': MAX_PAYLOAD,
                            'description_chars': MAX_TEXT, 'max_variants': max_variants(), 'max_ideas': MAX_IDEAS,
                            'improve_concurrency': 1}})


@router.post('/parse')
def parse(body: ParseBody):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, 'describe the backtest')
    if len(text) > MAX_TEXT:
        raise HTTPException(400, f'the description is {len(text)} characters; the limit is {MAX_TEXT}')
    mode = body.mode or 'options'
    out, usage = llm('parse', SYSTEM_PARSE, f'Current mode: {mode}\n\nDescription:\n{text}', ParseOut)
    vals = {f'options.{k}': v for k, v in out.options.model_dump(exclude_none=True).items()}
    pvals = out.portfolio.model_dump(exclude_none=True)
    if out.mode == 'portfolio':
        vals.update({f'portfolio.{k}': v for k, v in pvals.items()})
    return A.ok(draft_response(out.mode, vals, [u.strip()[:200] for u in out.unclear[:10] if u.strip()], usage))


@router.post('/answer')
def answer(body: AnswerBody):
    vals = _values_from_draft(body.mode, body.draft, body.filled)
    for f, v in body.answers.items():
        scope, _, k = f.partition('.')
        known = (A.FIELD_TYPES if scope == 'options' else A.PFIELD_TYPES if scope == 'portfolio' else {})
        if f not in PSEUDO and k not in known and f != 'portfolio.holdings':
            raise HTTPException(400, f'unknown field {f!r} (use options.<field> or portfolio.<field>)')
        if body.mode == 'options' and scope == 'portfolio':
            raise HTTPException(400, f'{f}: not a field in options mode')
        vals[f] = v
    if body.mode == 'portfolio' and vals.get('portfolio.overlay') is False:
        vals = {k: v for k, v in vals.items() if not k.startswith('options.')}
    return A.ok(draft_response(body.mode, vals))


@router.post('/improve')
def improve(body: ImproveBody):
    run = A.load_run(_sql_id(body.run_id, 'run'))
    if not _job_lock.acquire(blocking=False):
        raise HTTPException(409, f"an improve job is already running ({_job_state.get('set_id')})")
    try:
        set_id = 's' + A._new_id()[0]
        _job_state.update(set_id=set_id, run_id=run['id'])
        q: queue.Queue = queue.Queue()
        threading.Thread(target=_improve, args=(set_id, run, body.ideas, lambda e, d: q.put((e, d))),
                         daemon=True, name=f'improve-{set_id}').start()
    except BaseException:
        _job_state.clear()
        _job_lock.release()
        raise

    def stream():
        yield _sse('status', {'text': f'Improve set {set_id} for run {run["id"]}', 'done': 0, 'total': None,
                              'set_id': set_id})
        while True:
            try:
                ev, data = q.get(timeout=15)
            except queue.Empty:
                yield ': keep-alive\n\n'
                continue
            yield _sse(ev, data)
            if ev in ('done', 'error'):
                return

    return StreamingResponse(stream(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@router.get('/improve/{set_id}')
def improve_get(set_id: str):
    p = _set_path(set_id)
    if not p.exists():
        raise HTTPException(404, f'no improve set {set_id!r}')
    return JSONResponse(json.loads(p.read_text()))


@router.post('/explain')
def explain(body: ExplainBody):
    p = _set_path(body.set_id)
    if not p.exists():
        raise HTTPException(404, f'no improve set {body.set_id!r}')
    res = json.loads(p.read_text())
    if res.get('explanation') and not body.refresh:
        return A.ok({'text': res['explanation'], 'usage': None, 'cached': True})
    _gate()
    out, usage = llm('explain', SYSTEM_EXPLAIN, explain_payload(body.set_id), ExplainOut)
    text = ' '.join(s.strip() for s in out.sentences[:5] if s.strip())
    res['explanation'] = text
    A._write_json(p, res)
    return A.ok({'text': text, 'usage': usage, 'cached': False})


A.mount(router)
