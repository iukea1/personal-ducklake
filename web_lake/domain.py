"""WEB: the web events domain (catalog alias `web`, env WEB_DUCKLAKE_PG / WEB_DUCKLAKE_DATA_PATH / WEB_PGPASSWORD,
S3 keys WEB_S3_* falling back to the unprefixed S3_*). Provisioned by `deploy/provision_domain.sh web`.

Schemas: bronze (as received from the buffer), silver (views: typed, deduplicated, rejects in silver.quarantine),
gold (incremental tables, web_lake.gold). main holds only lake_releases.
"""
from pathlib import Path

from lakekit import RELEASES, RELEASES_TABLE, Domain

DOCS_DIR = Path(__file__).resolve().parent / 'table_docs'

EVENTS = 'bronze.events'
GOLD_TABLES = ('gold.sessions', 'gold.daily_active')

# {table: (natural key columns, DDL)}. payload is the event's JSON object as text (lakekit's typed loading has no
# JSON type); silver.events casts it to JSON after rejecting invalid text.
TABLES = {
    EVENTS: ('event_id', 'event_id VARCHAR, app VARCHAR, received_at TIMESTAMPTZ, occurred_at TIMESTAMPTZ, '
                         'user_key VARCHAR, session_key VARCHAR, name VARCHAR, payload VARCHAR, loaded_at TIMESTAMPTZ'),
    'gold.sessions': ('app,session_key', 'app VARCHAR, session_key VARCHAR, user_key VARCHAR, started_at TIMESTAMPTZ, '
                                         'ended_at TIMESTAMPTZ, duration_seconds DOUBLE, events BIGINT, '
                                         'entry_name VARCHAR, exit_name VARCHAR, max_received_at TIMESTAMPTZ, '
                                         'max_loaded_at TIMESTAMPTZ, logic_version INTEGER, derived_at TIMESTAMPTZ'),
    'gold.daily_active': ('activity_date,app', 'activity_date DATE, app VARCHAR, users BIGINT, sessions BIGINT, '
                                               'events BIGINT, max_received_at TIMESTAMPTZ, max_loaded_at TIMESTAMPTZ, '
                                               'logic_version INTEGER, derived_at TIMESTAMPTZ'),
    RELEASES_TABLE: RELEASES,
}

SORTED_BY = {
    EVENTS: ('received_at',),
    'gold.sessions': ('started_at',),
    'gold.daily_active': ('activity_date',),
}

DEPTH = {EVENTS: 'received_at', 'gold.daily_active': 'activity_date'}


def derived_tables():
    """Tables a build step fills: a view reading one waits until it has rows (lakekit requires guard)."""
    return GOLD_TABLES


def _views():
    from web_lake.silver import VIEWS
    return VIEWS


def _docs():
    from lakekit.docs import load_docs
    return load_docs(DOCS_DIR)


WEB = Domain(
    name='web', alias='web', env_prefix='WEB_',
    tables=TABLES, sorted_by=SORTED_BY, views=_views, docs=_docs, derived_tables=derived_tables,
    schemas=('main', 'bronze', 'silver', 'gold'), depth=DEPTH,
    code_paths=('lakekit/', 'web_lake/'),
)
