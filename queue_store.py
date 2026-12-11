"""Moved to stock_lake/ingest/queue_store.py. This alias keeps `import queue_store` working (ROADMAP phase 4 removes it)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stock_lake._alias import alias  # noqa: E402

alias(__name__, 'stock_lake.ingest.queue_store')
