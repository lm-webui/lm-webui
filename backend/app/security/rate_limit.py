"""Tiny in-memory sliding-window limiter for auth brute-force protection.

ponytail: process-local state, single uvicorn worker (matches the current dev/prod
scripts). Move to a shared store (Redis/SQLite) if the backend ever runs multi-worker.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class SlidingWindowLimiter:
    def __init__(self, max_events: int, window_seconds: int):
        self.max_events = max_events
        self.window = window_seconds
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque:
        q = self._events[key]
        cutoff = now - self.window
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    def retry_after(self, key: str) -> int:
        """Seconds until `key` is allowed again; 0 when under the limit."""
        now = time.monotonic()
        with self._lock:
            q = self._prune(key, now)
            if len(q) < self.max_events:
                return 0
            return max(1, int(q[0] + self.window - now))

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            q = self._prune(key, now)
            q.append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._events.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._events.clear()


# 5 failed logins per email+ip in 15 min, plus a broader per-IP spraying ceiling.
login_attempts = SlidingWindowLimiter(max_events=5, window_seconds=15 * 60)
login_ip_attempts = SlidingWindowLimiter(max_events=20, window_seconds=15 * 60)
pairing_attempts = SlidingWindowLimiter(max_events=10, window_seconds=15 * 60)
