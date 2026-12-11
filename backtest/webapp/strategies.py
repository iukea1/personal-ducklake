"""Saved strategies: named starting points for the builder (contract: webapp/API.md, "Saved strategies").

One JSON file per strategy in results/webapp/strategies/<id>.json. The id is made here (never from the client), so
a name like '../../x' is only a display string. Configs go through the run endpoints' own parsing (make_config,
make_portfolio, make_overlay), so a strategy that saves is one that runs.
"""
from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from webapp import api

STRAT_DIR = api.RUNS_DIR / 'strategies'
STRAT_ID_RE = re.compile(r'^s-\d{8}-\d{6}-[0-9a-f]{6}$')
MAX_NAME = 80
MAX_DESC = 1000
MAX_STRATEGIES = 500
_lock = threading.Lock()

router = APIRouter()


class StrategyBody(BaseModel):
    name: str
    description: str = ''
    kind: Literal['options', 'portfolio']
    config: dict[str, Any]
    source_run: str | None = None


class StrategyPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    config: dict[str, Any] | None = None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _clean_name(name: str) -> str:
    n = ' '.join(str(name).split())            # collapse whitespace and control characters
    n = ''.join(ch for ch in n if ch.isprintable())
    if not n:
        raise HTTPException(400, 'name must not be empty')
    if len(n) > MAX_NAME:
        raise HTTPException(400, f'name: at most {MAX_NAME} characters')
    return n


def _clean_desc(d: str | None) -> str:
    d = (d or '').strip()
    if len(d) > MAX_DESC:
        raise HTTPException(400, f'description: at most {MAX_DESC} characters')
    return d


def normalize(kind: str, config: dict) -> dict:
    """The config as the run endpoints would parse it; HTTP 400 when they would refuse it.

    options: the Config dict (POST /api/backtest body `config`); portfolio: {"portfolio", "options"} (the
    POST /api/portfolio/backtest body without its label)."""
    if not isinstance(config, dict):
        raise HTTPException(400, 'config must be an object')
    if kind == 'options':
        return api.clean(asdict(api.make_config(config)))
    pc = api.make_portfolio(config.get('portfolio'))
    raw_ov = config.get('options')
    if raw_ov is not None and not isinstance(raw_ov, dict):
        raise HTTPException(400, 'options must be an object or null')
    api.make_overlay(raw_ov, pc)                # validates the overlay on the portfolio's account rules
    ov = None if raw_ov is None else asdict(api.make_config(raw_ov, check=False))
    return api.clean({'portfolio': asdict(pc), 'options': ov})


def _path(sid: str) -> Path:
    if not STRAT_ID_RE.match(sid):
        raise HTTPException(404, f'no saved strategy {sid!r}')
    p = STRAT_DIR / f'{sid}.json'
    if not p.exists():
        raise HTTPException(404, f'no saved strategy {sid!r}')
    return p


def _all() -> list[dict]:
    out = []
    if STRAT_DIR.exists():
        for p in STRAT_DIR.glob('s-*.json'):
            if not STRAT_ID_RE.match(p.stem):
                continue
            try:
                out.append(json.loads(p.read_text()))
            except (OSError, ValueError):
                continue
    return sorted(out, key=lambda s: s.get('updated_at') or '', reverse=True)


def _name_taken(name: str, kind: str, but: str | None = None) -> bool:
    return any(s['name'].casefold() == name.casefold() and s.get('kind') == kind and s['id'] != but for s in _all())


@router.get('/api/strategies')
def list_strategies(kind: str | None = None):
    rows = _all()
    if kind:
        rows = [s for s in rows if s.get('kind') == kind]
    return api.ok(rows)


@router.get('/api/strategies/{sid}')
def get_strategy(sid: str):
    return api.ok(json.loads(_path(sid).read_text()))


@router.post('/api/strategies')
def create_strategy(body: StrategyBody):
    name = _clean_name(body.name)
    desc = _clean_desc(body.description)
    if body.source_run is not None and not api.RUN_ID_RE.match(body.source_run):
        raise HTTPException(400, f'source_run: not a run id: {body.source_run!r}')
    cfg = normalize(body.kind, body.config)
    with _lock:
        if len(_all()) >= MAX_STRATEGIES:
            raise HTTPException(400, f'at most {MAX_STRATEGIES} saved strategies: delete some first')
        if _name_taken(name, body.kind):
            raise HTTPException(409, f'a {body.kind} strategy named {name!r} already exists')
        STRAT_DIR.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        sid = f"s-{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        s = {'id': sid, 'name': name, 'description': desc, 'kind': body.kind, 'config': cfg,
             'source_run': body.source_run, 'created_at': _now(), 'updated_at': _now()}
        api._write_json(STRAT_DIR / f'{sid}.json', s)
    return api.ok(s)


@router.put('/api/strategies/{sid}')
def update_strategy(sid: str, body: StrategyPatch):
    with _lock:
        p = _path(sid)
        s = json.loads(p.read_text())
        if body.name is not None:
            name = _clean_name(body.name)
            if _name_taken(name, s['kind'], but=sid):
                raise HTTPException(409, f"a {s['kind']} strategy named {name!r} already exists")
            s['name'] = name
        if body.description is not None:
            s['description'] = _clean_desc(body.description)
        if body.config is not None:
            s['config'] = normalize(s['kind'], body.config)
        s['updated_at'] = _now()
        api._write_json(p, s)
    return api.ok(s)


@router.delete('/api/strategies/{sid}')
def delete_strategy(sid: str):
    with _lock:
        _path(sid).unlink(missing_ok=True)
    return api.ok({'ok': True})


api.mount(router)
