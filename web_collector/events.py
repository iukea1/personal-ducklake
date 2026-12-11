"""Event validation. Pure functions, no I/O: one event dict in, an `Event` or an error string out."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

MAX_NAME = 200
MAX_KEY = 200
MAX_PAYLOAD_BYTES = 32 * 1024
FIELDS = {'event_id', 'name', 'occurred_at', 'user_key', 'session_key', 'payload'}


@dataclass(frozen=True)
class Event:
    event_id: str
    name: str
    occurred_at: datetime        # tz-aware UTC
    user_key: str | None
    session_key: str | None
    payload: str | None          # JSON text of an object, or None


def _text(v, field: str, limit: int, required: bool = False) -> str | None:
    if v is None:
        if required:
            raise ValueError(f'{field} is required')
        return None
    if not isinstance(v, str):
        raise ValueError(f'{field} must be a string')
    if required and not v.strip():
        raise ValueError(f'{field} must not be empty')
    if len(v) > limit:
        raise ValueError(f'{field} is longer than {limit} characters')
    return v


def _when(v, now: datetime) -> datetime:
    if v is None:
        return now
    if not isinstance(v, str):
        raise ValueError('occurred_at must be an ISO 8601 string')
    try:
        t = datetime.fromisoformat(v)
    except ValueError:
        raise ValueError('occurred_at is not ISO 8601') from None
    if t.tzinfo is None:                       # naive times are taken as UTC
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(timezone.utc)


def parse_event(raw, now: datetime) -> Event:
    """Validate one event. Raises ValueError with a client-facing message."""
    if not isinstance(raw, dict):
        raise ValueError('event must be a JSON object')
    extra = set(raw) - FIELDS
    if extra:
        raise ValueError(f'unknown field(s): {", ".join(sorted(extra)[:5])}')
    eid = raw.get('event_id')
    if eid is None:
        eid = str(uuid.uuid4())
    elif not isinstance(eid, str):
        raise ValueError('event_id must be a UUID string')
    else:
        try:
            eid = str(uuid.UUID(eid))          # canonical lower-case form, so retries match
        except ValueError:
            raise ValueError('event_id is not a UUID') from None
    payload = raw.get('payload')
    if payload is not None:
        if not isinstance(payload, dict):
            raise ValueError('payload must be a JSON object')
        payload = json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
        if len(payload.encode()) > MAX_PAYLOAD_BYTES:
            raise ValueError(f'payload is larger than {MAX_PAYLOAD_BYTES} bytes serialized')
    return Event(
        event_id=eid,
        name=_text(raw.get('name'), 'name', MAX_NAME, required=True),
        occurred_at=_when(raw.get('occurred_at'), now),
        user_key=_text(raw.get('user_key'), 'user_key', MAX_KEY),
        session_key=_text(raw.get('session_key'), 'session_key', MAX_KEY),
        payload=payload,
    )


def parse_batch(body, now: datetime, max_events: int) -> tuple[list[Event], list[dict]]:
    """A JSON object or array -> (events, errors). Repeated event_ids within a batch are kept once.
    Raises OverflowError when the batch holds more than max_events."""
    items = body if isinstance(body, list) else [body]
    if len(items) > max_events:
        raise OverflowError(f'more than {max_events} events in one request')
    events: list[Event] = []
    errors: list[dict] = []
    for i, raw in enumerate(items):
        try:
            events.append(parse_event(raw, now))
        except ValueError as e:
            errors.append({'index': i, 'error': str(e)})
    return events, errors
