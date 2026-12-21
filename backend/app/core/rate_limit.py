"""A small in-process sliding-window rate limiter (TDD §9 abuse controls).

In-process is enough while the API runs as one process. With several API
replicas each would allow the limit separately; the limit would then move to
PostgreSQL or a shared store. The interface stays the same.
"""

import time
from collections import deque
from collections.abc import Callable, Hashable


class SlidingWindowLimiter:
    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._hits: dict[Hashable, deque[float]] = {}

    def check(self, key: Hashable) -> float | None:
        """Record an attempt. Returns None if allowed, else seconds until one is."""
        now = self._clock()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if len(hits) >= self._limit:
            return hits[0] + self._window - now
        hits.append(now)
        # Bounded memory: drop keys with no recent attempts.
        if len(self._hits) > 10_000:
            self._hits = {k: v for k, v in self._hits.items() if v and v[-1] > now - self._window}
        return None
