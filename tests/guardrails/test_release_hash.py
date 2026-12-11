"""Guardrail: every domain's release_hash() is byte-identical to the golden in release_hashes.json.

The hash covers the views, table docs and column docs a writer deploys; prod writers compare it with the newest
lake_releases row, so a Python-only refactor must leave it unchanged (markets' golden = prod's deployed hash on
2026-12-02). Regenerate only for an intended view/doc change: `python -m tests.guardrails.update --i-mean-it`.
Offline: release_hash() renders SQL and docs only, it never attaches a lake.
"""
import json
from pathlib import Path

import pytest

GOLDEN_FILE = Path(__file__).parent / 'release_hashes.json'
GOLDEN = json.loads(GOLDEN_FILE.read_text()) if GOLDEN_FILE.exists() else {}


def domains():
    from stock_lake.domain import MARKETS
    from web_lake.domain import WEB
    return {'markets': MARKETS, 'web': WEB}


@pytest.mark.parametrize('name', sorted(GOLDEN))
def test_release_hash_matches_golden(name):
    assert domains()[name].release_hash() == GOLDEN[name]


def test_every_domain_has_a_golden():
    assert GOLDEN_FILE.exists()
    assert set(domains()) == set(GOLDEN)
