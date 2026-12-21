"""Enrolment codes, invite tokens, their keyed hashes, and the enrolment attempt limit."""

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable

from ..config import settings
from ..core import not_configured

# Data Models v5 and the domain-2 contract: 5 attempts per install_id per 15 minutes.
ATTEMPTS = 5
WINDOW_SECONDS = 15 * 60


def provide_secret() -> str:
    """The server secret the keyed hashes use. Without it no code or token can be issued or checked."""
    secret = settings().code_secret
    if not secret:
        raise not_configured("secret")
    return secret


def keyed_hash(secret: str, value: str) -> str:
    """HMAC-SHA256, lower-case hex. Only this reaches the database."""
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def new_enrolment_code() -> str:
    """6 digits from the operating system's cryptographic generator."""
    return f"{secrets.randbelow(10**6):06d}"


def new_invite_token() -> str:
    return secrets.token_urlsafe(32)


class AttemptLimiter:
    """At most `limit` attempts per key in a sliding window.

    Kept in this process's memory: with more than one API instance each instance counts on its
    own, so the count must move to a shared store (for example Redis) before scaling out.
    """

    def __init__(self, limit: int = ATTEMPTS, window: float = WINDOW_SECONDS, clock: Callable[[], float] = time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self._seen: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> int | None:
        """Counts one attempt. Returns None when allowed, else the seconds to wait (Retry-After)."""
        now = self.clock()
        with self._lock:
            times = self._seen.setdefault(key, deque())
            while times and times[0] <= now - self.window:
                times.popleft()
            if len(times) >= self.limit:
                return max(1, int(times[0] + self.window - now) + 1)
            times.append(now)
            if len(self._seen) > 100_000:  # bounds memory: forget keys with no recent attempt
                for stale in [k for k, t in self._seen.items() if not t or t[-1] <= now - self.window]:
                    del self._seen[stale]
            return None

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()


enrolment_attempts = AttemptLimiter()
