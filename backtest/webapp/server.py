"""Run the Optlab web app (API + built SPA).

    cd backtest && uv run python -m webapp.server --port 8600 --host 0.0.0.0 [--preload SPY]
"""
from __future__ import annotations

import argparse
import logging
import threading
import time

import uvicorn


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='0.0.0.0')
    ap.add_argument('--port', type=int, default=8600)
    ap.add_argument('--preload', default='SPY', help="tickers to load in the background at start ('' = none)")
    ap.add_argument('--log-level', default='info')
    a = ap.parse_args()

    from webapp import api
    log = logging.getLogger('uvicorn.error')

    def warm():
        try:
            from optlab import report
            report.qs()                             # QuantStats + matplotlib (~1.5 s), used by every run's stats
        except Exception as e:  # noqa: BLE001
            log.warning('quantstats import failed: %s', e)
        for t in filter(None, (x.strip().upper() for x in a.preload.split(','))):
            t0 = time.time()
            try:
                api.get_store(t)
                log.info('preloaded %s in %.1fs', t, time.time() - t0)
            except Exception as e:  # noqa: BLE001 - a failed warm-up must not stop the server
                log.warning('preload %s failed: %s', t, e)

    def index():
        from webapp import analysis
        try:
            analysis.ensure_ready()                 # create the analysis store and backfill saved runs
        except Exception as e:  # noqa: BLE001
            log.warning('analysis store backfill failed: %s', e)

    def warm_market():
        from optlab import market_tabs
        t0 = time.time()
        try:
            market_tabs.prebuild()                  # Market tabs, overview first (each memoized for 15 min)
            log.info('market tabs built in %.1fs', time.time() - t0)
        except Exception as e:  # noqa: BLE001
            log.warning('market warm-up failed: %s', e)

    threading.Thread(target=warm, daemon=True, name='preload').start()
    threading.Thread(target=warm_market, daemon=True, name='market-warm').start()
    threading.Thread(target=index, daemon=True, name='analysis-backfill').start()
    uvicorn.run(api.app, host=a.host, port=a.port, log_level=a.log_level, timeout_keep_alive=30)


if __name__ == '__main__':
    main()
