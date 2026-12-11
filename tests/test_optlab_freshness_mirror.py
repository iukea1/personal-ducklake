"""backtest/optlab/market_panels.py mirrors contracts.FRESHNESS / FRESHNESS_NEWEST for the tables behind the Market
tabs' freshness badges (backtest/ never imports stock-lake code). Fail when the copy drifts from the source."""
import ast
from pathlib import Path

from stock_lake.core import contracts

PANELS = Path(__file__).resolve().parents[1] / 'backtest' / 'optlab' / 'market_panels.py'


def _literal(name):
    for node in ast.parse(PANELS.read_text()).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f'{name} not found in {PANELS}')


def _norm(sql):
    return ' '.join(sql.split())


def test_freshness_mirror_matches_contracts():
    mirror = _literal('FRESHNESS')
    for table, spec in mirror.items():
        assert table in contracts.FRESHNESS, f'{table}: not in contracts.FRESHNESS'
        assert tuple(spec) == tuple(contracts.FRESHNESS[table]), f'{table}: {spec} != {contracts.FRESHNESS[table]}'


def test_freshness_newest_mirror_matches_contracts():
    mirror = _literal('FRESHNESS_NEWEST')
    for table in _literal('FRESHNESS'):
        want = contracts.FRESHNESS_NEWEST.get(table)
        got = mirror.get(table)
        assert (want and _norm(want)) == (got and _norm(got)), f'{table}: FRESHNESS_NEWEST differs'
