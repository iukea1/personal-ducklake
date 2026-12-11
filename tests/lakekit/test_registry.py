"""lakekit.registry: domains from the "lakekit.domains" entry points, with BUILTIN filling in for an old venv."""
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from lakekit import registry
from lakekit.testing import make_domain

ROOT = Path(__file__).resolve().parents[2]


def _fake_eps(monkeypatch, eps):
    monkeypatch.setattr(registry, 'entry_points',
                        lambda group: [SimpleNamespace(name=n, value=v) for n, v in eps.items()]
                        if group == registry.GROUP else [])


def test_builtin_matches_pyproject():
    eps = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['entry-points'][registry.GROUP]
    assert eps == registry.BUILTIN


def test_fallback_without_metadata(monkeypatch):
    """An un-reinstalled venv has no entry points: BUILTIN gives the same domains."""
    _fake_eps(monkeypatch, {})
    from stock_lake.domain import MARKETS
    from web_lake import WEB
    got = registry.domains()
    assert list(got) == ['markets', 'web'] and got['markets'] is MARKETS and got['web'] is WEB
    assert registry.get('web') is WEB


def test_stock_lake_domains_is_the_registry():
    from stock_lake.domain import DOMAINS, MARKETS
    from web_lake import WEB
    assert DOMAINS == {'markets': MARKETS, 'web': WEB}
    assert DOMAINS is not registry.domains()  # each caller gets its own dict (tests setitem into DOMAINS)


def test_entry_points_add_and_override(monkeypatch):
    mod = SimpleNamespace(TINY=make_domain('tiny'), OTHER=make_domain('other'))
    monkeypatch.setitem(sys.modules, 'fake_domains', mod)
    _fake_eps(monkeypatch, {'tiny': 'fake_domains:TINY', 'web': 'web_lake.domain:WEB'})
    assert registry.names() == ['markets', 'web', 'tiny']
    assert registry.domains()['tiny'] is mod.TINY
    _fake_eps(monkeypatch, {'tiny': 'fake_domains:OTHER'})
    with pytest.raises(ValueError, match="named 'other'"):
        registry.domains()
    _fake_eps(monkeypatch, {'tiny': 'fake_domains'})  # no attr: module.DOMAIN
    with pytest.raises(AttributeError):
        registry.get('tiny')


def test_rejects_non_domain_and_alias_clash(monkeypatch):
    mod = SimpleNamespace(X=object(), CLASH=make_domain('clash', alias='web'))
    monkeypatch.setitem(sys.modules, 'fake_domains', mod)
    _fake_eps(monkeypatch, {'x': 'fake_domains:X'})
    with pytest.raises(TypeError, match='not a lakekit.Domain'):
        registry.domains()
    _fake_eps(monkeypatch, {'clash': 'fake_domains:CLASH'})
    with pytest.raises(ValueError, match="share the catalog alias 'web'"):
        registry.domains()
    with pytest.raises(KeyError, match='registered: markets, web'):
        registry.get('nope')


def test_seed_is_used_as_is(monkeypatch):
    _fake_eps(monkeypatch, {})
    fake = make_domain('markets', alias='lake', env_prefix='')
    assert registry.domains(seed={'markets': fake})['markets'] is fake
