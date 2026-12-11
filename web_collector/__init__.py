"""Push collector for the web domain: personal apps POST activity events, which land in a Postgres buffer
(`ingest.events_buffer` in the `web_ingest` database) until the `load_web_events` job moves them into the lake.

Run: `python -m web_collector` (uvicorn on COLLECTOR_HOST:COLLECTOR_PORT, default 0.0.0.0:8780).
"""
