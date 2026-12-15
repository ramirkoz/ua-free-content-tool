"""Phase 2: approved per-origin route selection; no request replay.

Provisioning is deliberately separate from traffic routing. An installer or
administrator must explicitly approve the local proxy before this adapter uses
it. No global VPN changes, process launch, DNS override, TLS weakening or key
storage. The route probe contains no article or credential.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit

from .adaptive_network import AdaptiveNetworkCore, Outcome, Route
from .transport_profile import machine_profile, transport_snapshot

APPROVAL_ENV = "UA_FREE_APPROVED_LOCAL_PROXY"
SERVICE = "openrouter"
MODELS_URL = "https://openrouter.ai/api/v1/models"
PATHS = {"/api/v1/models", "/api/v1/key", "/api/v1/chat/completions"}


def approved_local_proxy() -> bool:
    # Deployment-level authorization, not automatic consent or a user setting.
    return machine_profile().approved


def eligible(url: str, redirects: int) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.netloc == "openrouter.ai"
                and parts.path in PATHS and not parts.query
                and not parts.fragment and redirects == 0)
    except ValueError:
        return False


class AdaptiveTransport:
    def __init__(self, fetch, connectivity_error, unavailable_error,
                 *, approved=approved_local_proxy, clock=None, lifecycle=None, profile=None):
        self._fetch = fetch
        self._connectivity_error = connectivity_error
        self._unavailable_error = unavailable_error
        self._approved = approved
        self._lifecycle = lifecycle
        self._profile = profile
        kwargs = {} if clock is None else {"clock": clock}
        self._core = AdaptiveNetworkCore(self._probe, lambda _: self._approved(), **kwargs)
        self._direct_only = AdaptiveNetworkCore(self._probe, lambda _: False, **kwargs)

    def _probe(self, service, route):
        if route == Route.SECURE and self._lifecycle is not None:
            if not self._lifecycle.ensure_ready().ready:
                return Outcome.NETWORK
        try:
            response = self._fetch(
                MODELS_URL, method="GET", headers={"Accept": "application/json"},
                timeout=8, max_bytes=12 * 1024 * 1024,
                max_redirects=0, allow_http_errors=True,
                openrouter_local_proxy=route == Route.SECURE,
            )
        except self._connectivity_error:
            return Outcome.NETWORK
        except Exception:
            return Outcome.UNKNOWN
        status = response.status
        if status in (401, 403):
            return Outcome.DENIED
        if status in (402, 429):
            return Outcome.QUOTA
        if status >= 500:
            return Outcome.UPSTREAM
        if status != 200:
            return Outcome.UNKNOWN
        try:
            data = response.json()
            if isinstance(data, dict) and isinstance(data.get("data"), list) and data["data"]:
                return Outcome.OK
        except Exception:
            pass
        return Outcome.UNKNOWN

    def fetch(self, url, **kwargs):
        if (kwargs.get("openrouter_local_proxy") or not self._approved()
                or not eligible(url, kwargs.get("max_redirects", 4))):
            return self._fetch(url, **kwargs)
        if self._profile is not None:
            profile = self._profile()
            if not profile.supports(
                    is_completion=urlsplit(url).path == "/api/v1/chat/completions",
                    timeout=float(kwargs.get("timeout", 30))):
                # Probe direct only, never activate an unqualified secure route.
                direct = self._direct_only.decide(SERVICE)
                if direct.direct == Outcome.NETWORK:
                    raise self._unavailable_error("Authorized local transport is not qualified for this request")
                return self._fetch(url, **kwargs)
        decision = self._core.decide(SERVICE)
        if decision.route == Route.SECURE and self._approved():
            if self._lifecycle is not None and not self._lifecycle.ensure_ready().ready:
                self._core.invalidate(SERVICE)
                raise self._unavailable_error("Authorized local transport no longer ready")
            if self._profile is not None and not self._profile().supports(
                    is_completion=urlsplit(url).path == "/api/v1/chat/completions",
                    timeout=float(kwargs.get("timeout", 30))):
                raise self._unavailable_error("Authorized transport capability changed")
            kwargs["openrouter_local_proxy"] = True
        elif decision.direct == Outcome.NETWORK:
            # No proven route. Do not send the application request.
            raise self._unavailable_error("OpenRouter: no verified authorized route")
        # A non-network metadata failure does not prove inference is blocked.
        # Preserve existing direct provider semantics, never switch on refusal.
        # Exactly one actual request; no automatic replay even after timeout.
        try:
            return self._fetch(url, **kwargs)
        except self._connectivity_error:
            self._core.invalidate(SERVICE)
            raise

    def snapshot(self):
        return {"approved": self._approved(), "routes": self._core.snapshot(),
                "lifecycle": self._lifecycle.snapshot() if self._lifecycle is not None else None,
                "direct_only_routes": self._direct_only.snapshot(),
                "profile": transport_snapshot() if self._profile is not None else None}

    def invalidate(self):
        self._core.invalidate(SERVICE)
        self._direct_only.invalidate(SERVICE)
