"""Stage handlers by source. stock_lake.ingest.collectors re-exports every name here and registers the handlers in
HANDLERS; the handlers reach shared plumbing through `collectors.<name>`, so monkeypatching collectors.<name>
reaches them too. Loading collectors first means importing a source module directly can't hit a half-built cycle."""
from .. import collectors  # noqa: F401
