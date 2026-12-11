"""Moved to stock_lake/ingest/pipeline.py. This alias keeps `import pipeline` and `python pipeline.py ...` working (ROADMAP phase 4 removes it)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == '__main__':
    import runpy
    runpy.run_module('stock_lake.ingest.pipeline', run_name='__main__', alter_sys=True)
else:
    from stock_lake._alias import alias
    alias(__name__, 'stock_lake.ingest.pipeline')
