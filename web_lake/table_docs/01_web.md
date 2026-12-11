# Web domain tables

## bronze.events
App events as the collector received them (POST /v1/events), moved here from the Postgres buffer
ingest.events_buffer by web_lake.loader every 10 minutes. One row per event_id: a re-sent event replaces the row.
Read web.silver.events instead (typed, deduplicated, bad rows in web.silver.quarantine).

- event_id: Client-made unique id of the event (the natural key); a retry with the same id is the same event.
- app: App that sent the event, as sent (silver lower-cases and trims it).
- received_at: When the collector received the event (UTC, server clock).
- occurred_at: When the event happened, by the client's clock (UTC); NULL when the client sent none.
- user_key: Opaque user identifier from the app (no names or emails); NULL for anonymous events.
- session_key: Opaque session identifier from the app; NULL when the app has no sessions.
- name: Event name, e.g. page_view, run_backtest.
- payload: The event's properties as JSON text, as received; NULL when none were sent.
- loaded_at: When web_lake.loader wrote the row (UTC; one value per batch). The gold watermark: an event that
  sat in the buffer has an old received_at but a new loaded_at.

## gold.sessions
One row per (app, session_key): the session's span, size, entry and exit event, from web.silver.events (events
without a session_key are left out). Event time is coalesce(occurred_at, received_at). Built incrementally by
web_lake.gold: every session with an event loaded after the watermark (max(max_loaded_at)) minus one hour is
recomputed from all its events.

- app: App (lower-case).
- session_key: Session identifier from the app.
- user_key: The session's last non-NULL user_key (a user who logs in mid-session counts as that user).
- started_at: Event time of the session's first event (UTC).
- ended_at: Event time of the session's last event (UTC).
- duration_seconds: ended_at - started_at in seconds; 0 for a one-event session.
- events: Events in the session.
- entry_name: Name of the session's first event.
- exit_name: Name of the session's last event.
- max_received_at: Newest received_at among the session's events.
- max_loaded_at: Newest loaded_at among the session's events; the incremental watermark is its max.
- logic_version: @WEB_VERSION
- derived_at: @WEB_DERIVED

## gold.daily_active
One row per (UTC date, app): distinct users, sessions and events that day, from web.silver.events. Event time is
coalesce(occurred_at, received_at). Built incrementally like gold.sessions: every (date, app) with an event loaded
after the watermark minus one hour is recomputed.

- activity_date: UTC date of the event time.
- app: App (lower-case).
- users: Distinct non-NULL user_key values.
- sessions: Distinct non-NULL session_key values.
- events: Events.
- max_received_at: Newest received_at among the day's events.
- max_loaded_at: Newest loaded_at among the day's events; the incremental watermark is its max.
- logic_version: @WEB_VERSION
- derived_at: @WEB_DERIVED

## lake_releases
The web catalog's release log: one row per `lake deploy --domain web` that changed the deployed views or comments.

- content_hash: release_hash() of the views and docs deployed.
- git_sha: Code identity (image release or git HEAD) that deployed them.
- deployed_at: When (UTC).
- deployed_by: Host that ran the deploy.
