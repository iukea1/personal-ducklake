"""python -m web_collector: serve the collector with uvicorn (COLLECTOR_HOST, COLLECTOR_PORT, LOG_LEVEL)."""
import os

import uvicorn

from .app import app_from_env, setup_logging


def main() -> None:
    setup_logging(os.environ.get('LOG_LEVEL', 'INFO'))
    uvicorn.run(app_from_env(), host=os.environ.get('COLLECTOR_HOST', '0.0.0.0'),
                port=int(os.environ.get('COLLECTOR_PORT', 8780)), log_config=None, access_log=False,
                proxy_headers=False, server_header=False, date_header=True)


if __name__ == '__main__':
    main()
