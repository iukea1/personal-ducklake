"""The Market tab registry: GET /api/market/<tab> dispatches here (webapp/api.py `market_tab`).

Each tab is a module optlab/market_<tab>.py exposing `build(q) -> dict`, where `q(sql, **frames) -> DataFrame` is
optlab.data.q (READ_ONLY lake). All nine tabs are registered below, so adding a panel to a tab touches only its
module (plus its frontend file) and never this file or api.py. `today` (the default tab: regime, changes, Signals
box from optlab/signals.py) and `ideas` (trade cards for the holdings screener) were added 2026-12-06. The payload is memoized per tab under
('market_tab', <tab>) for 15 minutes (optlab.market.memo); ?refresh=true calls market.invalidate() first, which
makes every tab and shared query stale. The server prebuilds the tabs in TABS order (today first)
(prebuild(), started by webapp/server.py).
Each payload also carries `panels`: per-panel freshness and study-verdict badges from the module's PANELS
(optlab/market_panels.py).
"""
from __future__ import annotations

import importlib
import logging
import time

from optlab import data, market, market_panels

TABS = ('today', 'overview', 'ideas', 'equities', 'breadth', 'volatility', 'options', 'events', 'sentiment')
log = logging.getLogger('uvicorn.error')


def get(tab: str, refresh: bool = False) -> dict:
    """The tab's memoized payload. KeyError for an unknown tab."""
    if tab not in TABS:
        raise KeyError(tab)
    if refresh:
        market.invalidate()
    mod = importlib.import_module(f'optlab.market_{tab}')
    panels = getattr(mod, 'PANELS', {})
    return market.memo(('market_tab', tab), lambda: {'tab': tab, **mod.build(data.q),
                                                       'panels': market_panels.meta(panels, data.q)})


def prebuild() -> None:
    """Build every tab once (in TABS order: today first), so the first click on each is a memo hit."""
    for tab in TABS:
        t0 = time.time()
        try:
            get(tab)
            log.info('market tab %s built in %.1fs', tab, time.time() - t0)
        except Exception as e:  # noqa: BLE001 - one failing tab must not stop the others
            log.warning('market tab %s prebuild failed: %s', tab, e)
