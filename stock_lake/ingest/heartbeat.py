"""check_data.py heartbeat: data/check_data_last.json, rewritten at the end of every run (scripts/check_data.py),
read by duckpond (/ and /issues badge) and the lake-ops status script. A run that stops happening (morning.sh broken,
cron gone) is otherwise silent: check_data only reports when it runs.

    {"finished_at": UTC ISO, "mode": "quick" | "full", "exit_code": 0 | 1 | 2, "errors": n, "warnings": n,
     "failing": [error check names], "seconds": s}

exit_code 2 = the run itself crashed. Stale when older than 26 h, or 74 h on Saturday, Sunday and Monday (ET):
morning.sh runs it weekdays at ~09:05 ET, so Friday's run must last until Monday's.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
FILE = 'check_data_last.json'


def path(root: str | Path | None = None):
    return Path(root or os.getenv('DATA_DIR', 'data')).resolve() / FILE


def write(data: dict[str, Any], root: str | Path | None = None):
    """Write the heartbeat atomically (tmp + rename) so a reader never sees half a file."""
    p = path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps({'finished_at': datetime.now(timezone.utc).isoformat(timespec='seconds'), **data},
                              indent=1))
    tmp.replace(p)


def max_age_hours(now: datetime):
    return 74 if now.astimezone(ET).weekday() in (5, 6, 0) else 26


def status(root: str | Path | None = None, now: datetime | None = None):
    """{'ok', 'reason', 'age_hours', 'max_hours', **file}. Not ok when the file is missing or unreadable, older
    than max_age_hours(), or the last run exited non-zero."""
    now = now or datetime.now(timezone.utc)
    limit = max_age_hours(now)
    try:
        d = json.loads(path(root).read_text())
        age = (now - datetime.fromisoformat(d['finished_at'])).total_seconds() / 3600
    except FileNotFoundError:
        return {'ok': False, 'reason': f'no heartbeat ({FILE} missing): check_data.py has not run', 'max_hours': limit}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {'ok': False, 'reason': f'unreadable heartbeat: {exc}', 'max_hours': limit}
    out = {**d, 'age_hours': round(age, 1), 'max_hours': limit, 'ok': True, 'reason': None}
    if age > limit:
        out.update(ok=False, reason=f'check_data last ran {age:.0f} h ago (limit {limit} h)')
    elif d.get('exit_code'):
        out.update(ok=False, reason=f"check_data last run exited {d['exit_code']} "
                                    f"({d.get('errors', '?')} failing error checks)")
    return out
