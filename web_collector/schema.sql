-- Push-collector buffer (web_collector). Idempotent: applied at collector start and by `python -m web_collector.migrate`.
-- Rows wait here until the `load_web_events` job copies them into web.bronze.events (upsert on event_id) and deletes
-- them after the DuckLake commit.
CREATE SCHEMA IF NOT EXISTS ingest;

CREATE TABLE IF NOT EXISTS ingest.events_buffer (
    id          BIGSERIAL PRIMARY KEY,
    event_id    TEXT UNIQUE NOT NULL,
    app         TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    user_key    TEXT,
    session_key TEXT,
    name        TEXT NOT NULL,
    payload     JSONB
);

CREATE INDEX IF NOT EXISTS events_buffer_received_at ON ingest.events_buffer (received_at);
