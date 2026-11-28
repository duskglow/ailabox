"""In-process login throttling.

Keyed by user name and by client address. This protects a single API process; a
multi-process deployment behind a load balancer should also rate-limit at the proxy.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class _Entry:
    failures: int = 0
    locked_until: float = 0.0
    first_failure: float = field(default_factory=time.monotonic)


class LoginThrottle:
    def __init__(self, max_failures: int, lockout_seconds: int, window_seconds: int = 900):
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self.window_seconds = window_seconds
        self._entries: dict[str, _Entry] = {}

    def _keys(self, username: str, ip: str | None) -> list[str]:
        keys = [f"u:{username.lower()}"]
        if ip:
            keys.append(f"ip:{ip}")
        return keys

    def retry_after(self, username: str, ip: str | None) -> int:
        """Seconds until a login may be attempted, 0 if allowed now."""
        now = time.monotonic()
        wait = 0.0
        for key in self._keys(username, ip):
            entry = self._entries.get(key)
            if entry and entry.locked_until > now:
                wait = max(wait, entry.locked_until - now)
        return int(wait) + (1 if wait else 0)

    def failure(self, username: str, ip: str | None) -> None:
        now = time.monotonic()
        for key in self._keys(username, ip):
            entry = self._entries.get(key)
            if entry is None or now - entry.first_failure > self.window_seconds:
                entry = self._entries[key] = _Entry(first_failure=now)
            entry.failures += 1
            # An address is shared by every user behind it, so allow it more attempts.
            limit = self.max_failures * (4 if key.startswith("ip:") else 1)
            if entry.failures >= limit:
                entry.locked_until = now + self.lockout_seconds
                entry.failures = 0
                entry.first_failure = now
        if len(self._entries) > 10_000:
            self._prune(now)

    def success(self, username: str, ip: str | None) -> None:
        self._entries.pop(f"u:{username.lower()}", None)

    def _prune(self, now: float) -> None:
        for key in [
            k
            for k, e in self._entries.items()
            if e.locked_until < now and now - e.first_failure > self.window_seconds
        ]:
            del self._entries[key]
