"""web_lake: the web data domain (catalog alias `web`, env prefix WEB_).

App events posted to the collector (web_collector/, an always-on service) wait in the Postgres buffer table
ingest.events_buffer; web_lake.loader moves them into web.bronze.events and builds gold; web_lake.orchestration is
the Dagster code location `web`.

    web_lake.domain         WEB = Domain(...): tables, silver views, docs (web_lake/table_docs/)
    web_lake.silver         reject rules and the silver.events / silver.quarantine views
    web_lake.gold           incremental gold.sessions and gold.daily_active (loaded_at watermark)
    web_lake.loader         buffer -> bronze, then gold: `python -m web_lake.loader [load|gold|all]`
    web_lake.orchestration  Dagster location `web` (load_web_events, maintain_web)

The domain is registered as the entry point `web = "web_lake.domain:WEB"` (group lakekit.domains, with the same line
in lakekit.registry.BUILTIN), so `lake deploy --domain web` and `maintain_lake.py --domain web` find it. DOMAINS_EXTRA
stays for old imports. Nothing here imports stock_lake.
"""
from web_lake.domain import WEB

DOMAINS_EXTRA = {WEB.name: WEB}

__all__ = ['WEB', 'DOMAINS_EXTRA']
