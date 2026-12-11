"""Moved to stock_lake/ops/load_macro_events.py. This shim keeps `python scripts/load_macro_events.py ...` working (ROADMAP phase 4 removes it).

Run as a script it runs the module as __main__ (same command line, so pgrep patterns still match). Loaded by path
(tests use spec_from_file_location) it executes the real source in this namespace, so attributes and monkeypatching
behave as before.
"""
import runpy
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT))
if __name__ == '__main__':
    runpy.run_module('stock_lake.ops.load_macro_events', run_name='__main__')
else:
    __file__ = str(_ROOT / 'stock_lake' / 'ops' / 'load_macro_events.py')
    exec(compile(Path(__file__).read_text(), __file__, 'exec'))
