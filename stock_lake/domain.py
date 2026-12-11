"""MARKETS: the markets data domain (catalog alias `lake`, bucket `lake`, env DUCKLAKE_PG / DUCKLAKE_DATA_PATH / S3_*).

Its registries are the existing objects themselves (lake.TABLES, SORTED_BY, PARTITIONED_BY, LAKE_OPTIONS, DEPTH), so
in-place edits (tests' setitem on TABLES, VIEWS probes) reach every Lake. Views and docs are loaded on first use:
lake_views imports contracts, which reads lake.TABLES, so stock_lake.core.lake can't import them at load.
stock_lake.core.lake.Lake defaults to this domain."""
from lakekit import Domain
from stock_lake.core import lake as _lake
from stock_lake.core.lake_docs import COLUMN_DOCS, TABLE_DOCS

assert set(TABLE_DOCS) == set(_lake.TABLES), 'lake_docs.py must document every table in TABLES'


def _views():
    from stock_lake.core.lake_views import VIEWS
    return VIEWS


def _docs():
    return TABLE_DOCS, COLUMN_DOCS


MARKETS = Domain(
    name='markets', alias='lake', env_prefix='',
    tables=_lake.TABLES, sorted_by=_lake.SORTED_BY, partitioned_by=_lake.PARTITIONED_BY, options=_lake.LAKE_OPTIONS,
    views=_views, docs=_docs, derived_tables=_lake.derived_tables, schemas=_lake.SCHEMAS, depth=_lake.DEPTH,
    code_paths=_lake.CODE_PATHS,
    tiered_tables=('option_bars_1m', 'stock_bars_1m'),  # small maintenance passes compact them in tiers
)

from lakekit import registry  # noqa: E402

# Every registered domain (entry points "lakekit.domains", else lakekit.registry.BUILTIN). Seeded with MARKETS so the
# registry doesn't re-import this half-initialised module.
DOMAINS = registry.domains(seed={MARKETS.name: MARKETS})
