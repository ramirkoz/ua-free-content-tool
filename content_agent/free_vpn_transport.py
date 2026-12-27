"""Application dispatch for the optional, release-qualified native VPN route.

The product can distribute one launch-only Portable with the route enabled by
its build. No end-user settings or paid service. A normal, already established
VPN connection is selected before the API call, based on neutral connectivity.
Never replay a paid call or rotate relays because of an API rejection.

A link that worked and then dropped is reconnected inside the request that finds
it dead: nothing of that request was sent, so sending it afterwards is no replay.
"""
from __future__ import annotations

import atexit
import json
import logging
import os
from dataclasses import dataclass
from math import ceil
from pathlib import Path
from threading import RLock, local
from time import monotonic
from urllib.parse import urlsplit

from .free_vpn import BoundHTTPSConnection, FreeVPNError, NativePermissionError, RelayAdmissionError, connect_available

METHODS = {"/api/v1/models": "GET", "/api/v1/key": "GET", "/api/v1/chat/completions": "POST"}
HEADERS = {"authorization", "accept", "content-type", "user-agent", "http-referer", "x-title"}
# Pause after a dropped link while even the relay directory does not answer: the
# PC itself is offline, usually for seconds, and asking again costs little.
OUTAGE_PAUSE = 15

logger = logging.getLogger(__name__)


def release_enabled():
    # Only the native build pipeline can include this marker after qualification.
    # There is no per-PC setting, credential or external VPN installation.
    return os.name == "nt" and (Path(__file__).resolve().parent.parent / "FREE_VPN_QUALIFIED").is_file()


def eligible(url, kwargs):
    try:
        p = urlsplit(url)
        return (p.scheme == "https" and p.netloc == "openrouter.ai"
                and p.path in METHODS and METHODS[p.path] == str(kwargs.get("method", "GET")).upper()
                and not p.query and not p.fragment and kwargs.get("max_redirects", 4) == 0
                and not kwargs.get("openrouter_local_proxy"))
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class NativeResponse:
    status: int
    headers: dict
    body: bytes
    final_url: str

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class NativeRequestError(RuntimeError):
    def __init__(self, message, *, request_sent):
        super().__init__(message)
        self.request_sent = request_sent


def fetch_via_interface(interface, url, *, method="GET", headers=None, body=None,
                        timeout=30.0, max_bytes=5 * 1024 * 1024,
                        max_redirects=0, allow_http_errors=False,
                        allowed_content_types=None, openrouter_local_proxy=False,
                        _connection=BoundHTTPSConnection, **_extra):
    """One normal official API request over the already selected VPN interface."""
    method = method.upper()
    if not eligible(url, {"method": method, "max_redirects": max_redirects,
                          "openrouter_local_proxy": openrouter_local_proxy}):
        raise NativeRequestError("Invalid native VPN destination", request_sent=False)
    if not 0 < timeout <= 600 or not 0 < max_bytes <= 12 * 1024 * 1024:
        raise NativeRequestError("Invalid native VPN request limits", request_sent=False)
    if (method == "GET" and body is not None) or (method == "POST" and not isinstance(body, bytes)):
        raise NativeRequestError("Invalid native VPN request body", request_sent=False)
    outgoing = {str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() in HEADERS}
    outgoing["Accept-Encoding"] = "identity"
    conn = _connection("openrouter.ai", interface, timeout=timeout)
    sent = False
    try:
        conn.connect()
        sent = True
        conn.request(method, urlsplit(url).path, body=body, headers=outgoing)
        with conn.getresponse() as response:
            status = response.status
            h = {str(k).lower(): str(v) for k, v in response.getheaders()}
            if 300 <= status < 400:
                raise NativeRequestError("Unexpected provider redirect", request_sent=True)
            if h.get("content-encoding", "identity").lower() not in ("", "identity"):
                raise NativeRequestError("Unexpected content encoding", request_sent=True)
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise NativeRequestError("Native VPN response exceeds limit", request_sent=True)
            if status >= 400 and not allow_http_errors:
                raise NativeRequestError(f"Provider HTTP {status}", request_sent=True)
            if allowed_content_types:
                actual = h.get("content-type", "").split(";", 1)[0].strip().lower()
                if actual not in {v.lower() for v in allowed_content_types}:
                    raise NativeRequestError("Unexpected provider content type", request_sent=True)
            return NativeResponse(status, h, data, url)
    except NativeRequestError:
        raise
    except Exception as exc:
        # A sanitized low-level TLS failure matters for field diagnosis.
        detail = str(exc)[:420] if isinstance(exc, FreeVPNError) else type(exc).__name__
        raise NativeRequestError("Native VPN request failed: " + detail, request_sent=sent) from None
    finally:
        conn.close()


class NativeVPNTransport:
    def __init__(self, fallback, *, enabled=release_enabled, connector=connect_available,
                 fetch=fetch_via_interface, clock=monotonic, cooldown=90):
        self._fallback, self._enabled, self._connector, self._fetch = fallback, enabled, connector, fetch
        self._clock, self._cooldown = clock, cooldown
        self._lock = RLock()
        self._session = None
        self._worked = False
        self._retry_at = 0.0
        self._direct = local()
        self._state = "NOT_RELEASE_QUALIFIED"
        self._reason = ""
        self._last_http_status = 0
        self._admission_failures = ()
        self._neutral_checks = ()
        atexit.register(self.close)

    def fetch(self, url, **kwargs):
        self._direct.retry_at = None
        if not self._enabled() or not eligible(url, kwargs):
            return self._fallback(url, **kwargs)
        with self._lock:
            if not self._enabled():
                return self._fallback(url, **kwargs)
            if self._session is not None:
                try:
                    return self._send(url, **kwargs)
                except NativeRequestError as exc:
                    # Never repeat a sent request, and never open a second
                    # profile before removal of the first one is confirmed.
                    if exc.request_sent or self._session is not None:
                        raise
                    logger.warning("Free VPN link dropped, reconnecting: %s", self._reason)
                    self._retry_at = self._clock()
            if self._clock() >= self._retry_at:
                self._connect()
            if self._session is None:
                # No application bytes have been sent; the ordinary direct
                # transport remains available. Do not change writing provider.
                self._direct.retry_at = self._retry_at
                return self._fallback(url, **kwargs)
            try:
                return self._send(url, **kwargs)
            except NativeRequestError as exc:
                if not exc.request_sent:
                    self._retry_at = self._clock() + self._cooldown
                raise

    def _connect(self):
        started = self._clock()
        try:
            self._state = "VPN_CONNECTING"
            self._reason = ""
            self._admission_failures = ()
            self._neutral_checks = ()
            self._session = self._connector()
            self._admission_failures = getattr(self._session, "admission_failures", ())
            self._neutral_checks = getattr(self._session, "neutral_checks", ())
            self._state = "VPN_READY"
            self._worked = True
        except NativePermissionError as exc:
            self._reason = exc.reason
            self._state = "VPN_PERMISSION_DECLINED" if exc.reason == "UAC_CANCELLED" else "VPN_ROUTE_SETUP_FAILED"
            # Do not loop through modal elevation prompts in the background.
            self._retry_at = float("inf")
        except Exception as exc:
            relays_tried = isinstance(exc, RelayAdmissionError)
            self._state = "VPN_UNAVAILABLE"
            # Only internal, sanitized stage errors from the connector.
            self._admission_failures = exc.failures if relays_tried else ()
            self._reason = str(exc)[:220] if isinstance(exc, FreeVPNError) else type(exc).__name__
            outage = self._worked and not relays_tried
            self._retry_at = self._clock() + (min(OUTAGE_PAUSE, self._cooldown) if outage else self._cooldown)
        logger.info("Free VPN state=%s seconds=%.0f reason=%s", self._state, self._clock() - started, self._reason)

    def _send(self, url, **kwargs):
        """One request over the current session; close a session that is already dead."""
        if self._session.interface is None:
            self.close()
            raise NativeRequestError("Native VPN interface unavailable", request_sent=False)
        # Do not pick a different relay based on any HTTP response.
        try:
            response = self._fetch(self._session.interface, url, **kwargs)
            self._last_http_status = int(response.status)
            return response
        except NativeRequestError as exc:
            self._reason = str(exc)[:420]
            if not exc.request_sent:
                self.close()
            raise

    def direct_refusal_wait(self, response):
        """Seconds to the next VPN attempt, if only the missing VPN explains this refusal.

        It must answer this thread's last request, which went directly because the
        VPN was down, with a 403 that is not the API's own error object. In every
        other case None: the refusal keeps its normal meaning.
        """
        retry_at = getattr(self._direct, "retry_at", None)
        if retry_at is None or retry_at == float("inf") or response.status != 403:
            return None
        try:
            if isinstance(json.loads(response.body)["error"], dict):
                return None
        except (TypeError, ValueError, KeyError):
            pass
        return max(1, ceil(retry_at - self._clock()))

    def snapshot(self):
        # Do not acquire the request lock; supervisor status must not block.
        return {"state": self._state, "release_enabled": bool(self._enabled()),
                "reason": self._reason, "last_vpn_http_status": self._last_http_status,
                "admission_failures": list(self._admission_failures),
                "neutral_checks": list(self._neutral_checks),
                "route_mode": "PER_USER_PROFILE_HOST_ROUTES",
                "automatic_reconnect_suppressed": self._retry_at == float("inf")}

    def close(self):
        with self._lock:
            if self._session is not None:
                self._session.close()
                if getattr(self._session, "_owned", False):
                    self._state = "VPN_CLEANUP_PENDING"
                    return
                self._session = None
            self._state = "VPN_CLOSED"
