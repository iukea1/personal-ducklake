"""Moved to stock_lake/gold/option_successors.py. This alias keeps `import option_successors` working (ROADMAP phase 4 removes it)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stock_lake._alias import alias  # noqa: E402

alias(__name__, 'stock_lake.gold.option_successors')
