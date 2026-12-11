"""Old top-level module names (`import lake`) as aliases of their new homes (`stock_lake.core.lake`).

Each moved module leaves a shim at its old path that calls `alias(__name__, 'stock_lake.<sub>.<name>')`. Both names
are registered BEFORE the module body runs, so the import cycles the code already has (lake -> lake_views ->
contracts -> `from lake import TABLES`) see the same partly built module, as they did before the move. Both names
are always one module object, so monkeypatching either reaches the code. ROADMAP phase 4 removes the shims.
"""

from __future__ import annotations

import importlib.util
import sys


def alias(old: str, new: str):
    mod = sys.modules.get(new)
    if mod is None:
        spec = importlib.util.find_spec(new)          # imports the parent packages
        mod = importlib.util.module_from_spec(spec)
        parent, _, child = new.rpartition('.')
        sys.modules[old] = sys.modules[new] = mod
        setattr(sys.modules[parent], child, mod)
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            sys.modules.pop(old, None)
            sys.modules.pop(new, None)
            raise
    sys.modules[old] = mod
    return mod
