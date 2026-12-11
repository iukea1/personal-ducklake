"""Per-key token bucket (in process; one collector replica)."""
from __future__ import annotations

import time


class TokenBuckets:
    def __init__(self, rate: float, burst: float, clock=time.monotonic):
        self.rate, self.burst, self.clock = rate, burst, clock
        self._state: dict[str, tuple[float, float]] = {}      # key -> (tokens, last)

    def take(self, key: str) -> float:
        """Take one token. Returns 0 when allowed, else the seconds until a token is available."""
        now = self.clock()
        tokens, last = self._state.get(key, (self.burst, now))
        tokens = min(self.burst, tokens + (now - last) * self.rate)
        if tokens >= 1:
            self._state[key] = (tokens - 1, now)
            return 0.0
        self._state[key] = (tokens, now)
        return (1 - tokens) / self.rate
