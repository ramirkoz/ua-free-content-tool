"""Bounded, credential-scoped, direct OpenRouter metadata self-test.

No paid request, no model prompt, no proxy activation, no logging of key/body.
The supervisor schedules at most one daemon worker per application.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from threading import Lock, Thread
from time import monotonic

KEY_URL = "https://openrouter.ai/api/v1/key"


@dataclass(frozen=True)
class Health:
    state: str = "NOT_TESTED"
    http_status: int = 0
    checked: bool = False


def check_key(fetch, key, connectivity_error):
    try:
        response = fetch(KEY_URL, method="GET",
                         headers={"Authorization": "Bearer " + key,
                                  "Accept": "application/json"},
                         timeout=8, max_bytes=128 * 1024,
                         max_redirects=0, allow_http_errors=True,
                         openrouter_local_proxy=False)
        status = int(response.status)
        if status == 200:
            data = response.json()
            return Health("AUTHENTICATED" if isinstance(data, dict)
                          and isinstance(data.get("data"), dict)
                          else "INVALID_RESPONSE", status, True)
        if status in (401, 403):
            return Health("ACCESS_DENIED", status, True)
        if status in (402, 429):
            return Health("QUOTA_OR_LIMIT", status, True)
        return Health("UPSTREAM" if status >= 500 else "UNKNOWN_RESPONSE", status, True)
    except connectivity_error:
        return Health("NETWORK_UNREACHABLE", checked=True)
    except Exception:
        return Health("UNCLASSIFIED_FAILURE", checked=True)


class DirectSelfTest:
    def __init__(self, fetch, connectivity_error, *, clock=monotonic, thread=Thread):
        self._fetch = fetch
        self._connectivity_error = connectivity_error
        self._clock = clock
        self._thread = thread
        self._lock = Lock()
        self._identity = None
        self._generation = 0
        self._running = False
        self._next = 0.0
        self._last = Health()

    def schedule(self, key):
        key = str(key or "").strip()
        identity = sha256(key.encode()).digest() if key else None
        with self._lock:
            if identity != self._identity:
                self._identity = identity
                self._generation += 1
                self._next = 0.0
                self._last = Health()
            if not key:
                self._last = Health("NOT_CONFIGURED")
                return
            if self._running or self._clock() < self._next:
                return
            self._running = True
            generation = self._generation
            try:
                self._thread(target=self._run, args=(key, generation),
                             daemon=True, name="adaptive-direct-selftest").start()
            except Exception:
                self._running = False
                self._next = self._clock() + 60
                self._last = Health("SELFTEST_UNAVAILABLE")

    def _run(self, key, generation):
        result = check_key(self._fetch, key, self._connectivity_error)
        with self._lock:
            self._running = False
            if generation == self._generation:
                self._last = result
                delay = 900 if result.state in ("ACCESS_DENIED", "QUOTA_OR_LIMIT") else 300
                self._next = self._clock() + delay

    def snapshot(self):
        with self._lock:
            return {"state": self._last.state, "http_status": self._last.http_status,
                    "checked": self._last.checked, "running": self._running,
                    "retry_in_seconds": max(0, int(self._next - self._clock()))}
