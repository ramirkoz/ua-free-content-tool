"""UA FREE Adaptive Network Core v1: route policy, no OS mutation.

The host adapter owns transport provisioning and authorized route policy.
Never retry application payloads here. Probes carry no user content.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from threading import RLock
from time import monotonic
from typing import Callable

CORE_VERSION = "1.0.0-alpha.1"


class Outcome(str, Enum):
    OK = "OK"
    NETWORK = "NETWORK"
    DENIED = "DENIED"
    QUOTA = "QUOTA"
    UPSTREAM = "UPSTREAM"
    SECURITY = "SECURITY"
    UNKNOWN = "UNKNOWN"


class Route(str, Enum):
    DIRECT = "DIRECT"
    SECURE = "SECURE"
    HOLD = "HOLD"


@dataclass(frozen=True)
class Decision:
    route: Route
    direct: Outcome
    secure: Outcome | None
    retry_at: float
    reason: str


Probe = Callable[[str, Route], Outcome]
Authorized = Callable[[str], bool]


class AdaptiveNetworkCore:
    """Independent per-service policy; adapter callbacks must be bounded.

    Only an explicitly approved service may use a secure route, and only
    following a genuine transport failure. HTTP refusals, TLS violations and
    ambiguous outcomes never trigger route switching. All probes are serialized
    per service; separate services never share a route decision.
    """

    def __init__(
        self,
        probe: Probe,
        authorized: Authorized,
        *,
        clock: Callable[[], float] = monotonic,
        recovery_seconds: float = 120.0,
        failure_seconds: float = 60.0,
    ):
        if recovery_seconds <= 0 or failure_seconds <= 0:
            raise ValueError("positive probe intervals required")
        self._probe = probe
        self._authorized = authorized
        self._clock = clock
        self._recovery = recovery_seconds
        self._failure = failure_seconds
        self._lock = RLock()
        self._locks: dict[str, RLock] = {}
        self._states: dict[str, Decision] = {}

    def _service_lock(self, service: str):
        if not service:
            raise ValueError("service must be nonempty")
        with self._lock:
            return self._locks.setdefault(service, RLock())

    def _check(self, service: str, route: Route) -> Outcome:
        try:
            result = self._probe(service, route)
            return result if isinstance(result, Outcome) else Outcome.UNKNOWN
        except Exception:
            # Unclassified errors are not evidence of a network failure.
            return Outcome.UNKNOWN

    def _allowed(self, service: str) -> bool:
        try:
            return self._authorized(service) is True
        except Exception:
            return False

    def decide(self, service: str) -> Decision:
        with self._service_lock(service):
            old = self._states.get(service)
            now = self._clock()
            if old and now < old.retry_at:
                if old.route != Route.SECURE or self._allowed(service):
                    return old
                # Revoked authorization invalidates cached secure decisions.
            direct = self._check(service, Route.DIRECT)
            secure = None
            if direct == Outcome.OK:
                route, reason = Route.DIRECT, "DIRECT_OK"
            elif direct == Outcome.NETWORK and self._allowed(service):
                secure = self._check(service, Route.SECURE)
                if secure == Outcome.OK and self._allowed(service):
                    route, reason = Route.SECURE, "AUTHORIZED_SECURE_OK"
                else:
                    route, reason = Route.HOLD, "SECURE_UNAVAILABLE"
            else:
                route, reason = Route.HOLD, "DIRECT_" + direct.value
            delay = self._recovery if route != Route.HOLD else self._failure
            decision = Decision(route, direct, secure, self._clock() + delay, reason)
            with self._lock:
                self._states[service] = decision
            return decision

    def invalidate(self, service: str) -> None:
        """Adapter calls on network change or a failed real request; no replay."""
        with self._service_lock(service):
            with self._lock:
                self._states.pop(service, None)

    def snapshot(self) -> dict[str, dict]:
        """No IPs, API keys, request bodies or proxy credentials in telemetry."""
        with self._lock:
            return {
                service: {
                    "route": value.route.value,
                    "direct": value.direct.value,
                    "secure": value.secure.value if value.secure else None,
                    "reason": value.reason,
                    "retry_in_seconds": max(0.0, value.retry_at - self._clock()),
                }
                for service, value in self._states.items()
            }
