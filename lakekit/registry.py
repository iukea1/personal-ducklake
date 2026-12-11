"""Domain registry: every data domain (catalog) installed in this environment, by name.

A package declares its domain as an entry point in the group "lakekit.domains" (pyproject.toml):

    [project.entry-points."lakekit.domains"]
    markets = "stock_lake.domain:MARKETS"
    web = "web_lake.domain:WEB"

Entry points live in the installed package metadata, which only `uv sync` (host .venv) or an image rebuild writes. A
venv installed before the group existed has none, so BUILTIN, the same list written out, fills in every name the
metadata lacks: an un-reinstalled venv sees exactly the same domains. Entry points win over BUILTIN for the same name
and may add new ones. Nothing is imported until domains() / get() is called.

    domains(seed=None)  {name: Domain}, BUILTIN order first, then the extra entry points by name
    get(name)           one Domain (KeyError lists the known names)
    names()             registered names, without importing any domain module
    specs()             {name: 'module:attr'}: what would be loaded

seed: {name: Domain} already built by the caller, used as-is. stock_lake.domain passes {'markets': MARKETS} while it
is still importing, so the registry never re-imports a half-initialised module.
"""
import importlib
from importlib.metadata import entry_points

from lakekit.domain import Domain

GROUP = 'lakekit.domains'

# Must match [project.entry-points."lakekit.domains"] in pyproject.toml (tests/lakekit/test_registry.py checks it).
BUILTIN = {
    'markets': 'stock_lake.domain:MARKETS',
    'web': 'web_lake.domain:WEB',
}


def _entry_points():
    return {ep.name: ep.value for ep in entry_points(group=GROUP)}


def specs():
    """{name: 'module:attr'}: BUILTIN (in its order) overlaid by the installed entry points, extras sorted by name."""
    found = _entry_points()
    out = {name: found.get(name, spec) for name, spec in BUILTIN.items()}
    out.update({name: found[name] for name in sorted(found) if name not in out})
    return out


def names():
    return list(specs())


def _load(name, spec):
    module, _, attr = spec.partition(':')
    obj = importlib.import_module(module.strip())
    for part in (attr.strip() or 'DOMAIN').split('.'):
        obj = getattr(obj, part)
    if not isinstance(obj, Domain):
        raise TypeError(f'{GROUP} entry {name!r} = {spec!r} is a {type(obj).__name__}, not a lakekit.Domain')
    if obj.name != name:
        raise ValueError(f'{GROUP} entry {name!r} = {spec!r} loads Domain named {obj.name!r}')
    return obj


def domains(seed=None):
    """A new {name: Domain} dict of every registered domain (callers may mutate their copy)."""
    seed = seed or {}
    out = {name: seed[name] if name in seed else _load(name, spec) for name, spec in specs().items()}
    out.update({name: d for name, d in seed.items() if name not in out})
    aliases = {}
    for d in out.values():
        if d.alias in aliases:
            raise ValueError(f'domains {aliases[d.alias]!r} and {d.name!r} share the catalog alias {d.alias!r}')
        aliases[d.alias] = d.name
    return out


def get(name):
    spec = specs().get(name)
    if spec is None:
        raise KeyError(f'no domain {name!r}; registered: {", ".join(names())}')
    return _load(name, spec)
