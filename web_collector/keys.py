"""API keys: one per app, stored only as SHA-256 hex in env COLLECTOR_KEYS = `app1:sha256hex,app2:sha256hex`.

    python -m web_collector.keys new APP     # prints a fresh key ONCE, plus the COLLECTOR_KEYS entry to append
    python -m web_collector.keys hash        # reads a key on stdin, prints its sha256 (to rebuild an entry)
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sys

APP_RE = re.compile(r'^[a-z][a-z0-9_-]{0,63}$')
_HEX64 = re.compile(r'^[0-9a-f]{64}$')


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def parse_keys(spec: str | None) -> dict[str, str]:
    """`app:sha256hex,...` -> {sha256hex: app}. Raises ValueError on a malformed entry (never echoes a hash)."""
    out: dict[str, str] = {}
    for i, entry in enumerate(e.strip() for e in (spec or '').split(',')):
        if not entry:
            continue
        app, sep, h = entry.partition(':')
        app, h = app.strip(), h.strip().lower()
        if not sep or not APP_RE.match(app) or not _HEX64.match(h):
            raise ValueError(f'COLLECTOR_KEYS entry {i} is not app:sha256hex (app must match {APP_RE.pattern})')
        out[h] = app
    return out


class KeyRing:
    """Maps a presented bearer key to its app. Every stored hash is compared in constant time."""

    def __init__(self, hashes: dict[str, str]):
        self._items = [(bytes.fromhex(h), app) for h, app in hashes.items()]

    @classmethod
    def from_spec(cls, spec: str | None) -> 'KeyRing':
        return cls(parse_keys(spec))

    def __len__(self) -> int:
        return len(self._items)

    def app_for(self, key: str) -> str | None:
        d = hashlib.sha256(key.encode()).digest()
        found = None
        for h, app in self._items:          # no early exit: timing doesn't depend on which entry matched
            if hmac.compare_digest(d, h):
                found = app
        return found


def new_key(app: str) -> tuple[str, str]:
    if not APP_RE.match(app):
        raise ValueError(f'app must match {APP_RE.pattern}')
    key = 'wc_' + secrets.token_urlsafe(32)
    return key, f'{app}:{digest(key)}'


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] == 'new':
        try:
            key, entry = new_key(argv[1])
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        print(f'key (shown once; give it to the app, store it nowhere else):\n  {key}')
        print(f'append to COLLECTOR_KEYS in deploy/.env (comma-separated), then restart web-collector:\n  {entry}')
        return 0
    if argv == ['hash']:
        print(digest(sys.stdin.readline().strip()))
        return 0
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
