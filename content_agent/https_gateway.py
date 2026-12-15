"""Approved HTTPS CONNECT transport. No OS VPN or general-purpose proxy API."""
from __future__ import annotations

from dataclasses import dataclass
import json
import ssl
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

METHODS = {"/api/v1/models": "GET", "/api/v1/key": "GET",
           "/api/v1/chat/completions": "POST"}
HEADERS = {"authorization", "accept", "content-type", "user-agent",
           "http-referer", "x-title"}


class GatewayError(RuntimeError):
    def __init__(self, message, *, request_sent=False):
        super().__init__(message)
        self.request_sent = request_sent


def valid_gateway_url(url):
    try:
        u = urlsplit(url)
        host = u.hostname or ""
        # A named TLS endpoint, not a credential-bearing URL or arbitrary path.
        import re
        return (u.scheme == "https" and u.netloc in {host, host + ":443"}
                and u.port in (None, 443) and u.path in ("", "/")
                and not u.query and not u.fragment
                and len(host) <= 253 and "." in host
                and not host.endswith((".local", ".localhost", ".internal"))
                and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
                        for x in host.split("."))
                and host.split(".")[-1].isalpha()
                and host != "openrouter.ai")
    except (TypeError, ValueError):
        return False


def valid_credential_path(value):
    if not isinstance(value, str) or not value or len(value) > 1024:
        return False
    p = PureWindowsPath(value)
    return (p.is_absolute() and len(p.drive) == 2 and p.drive[1] == ":"
            and ".." not in p.parts and ":" not in str(p)[2:]
            and p.suffix.lower() == ".pem")


@dataclass(frozen=True)
class GatewayResponse:
    status: int
    headers: dict
    body: bytes
    final_url: str

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def fetch_via_gateway(profile, url, *, method="GET", headers=None, body=None,
                      timeout=30.0, max_bytes=5*1024*1024,
                      max_redirects=0, allow_http_errors=False,
                      allowed_content_types=None, openrouter_local_proxy=False,
                      _manager=None, _context=ssl.create_default_context):
    """One admitted request over independently verified gateway/origin TLS.

    Gateway uses client mTLS authentication. CONNECT payload stays encrypted
    end-to-end to the provider. Neither certificate material nor origin key
    is logged. No HTTP forwarding, redirects, retries or direct fallback.
    """
    try:
        u = urlsplit(url)
        method = method.upper()
        if (u.scheme != "https" or u.netloc != "openrouter.ai"
                or u.path not in METHODS or METHODS[u.path] != method
                or u.query or u.fragment or max_redirects != 0
                or openrouter_local_proxy):
            raise GatewayError("Gateway destination or method not allowed")
        if (profile.kind != "HTTPS_GATEWAY"
                or not profile.supports(is_completion=method == "POST", timeout=float(timeout))
                or not valid_gateway_url(profile.gateway_url)
                or not valid_credential_path(profile.gateway_cert)
                or not valid_credential_path(profile.gateway_key)):
            raise GatewayError("Gateway authorization or capability unavailable")
        if not 0 < max_bytes <= 12*1024*1024:
            raise GatewayError("Gateway response limit invalid")
        if (method == "GET" and body is not None) or (
                method == "POST" and (not isinstance(body, bytes) or len(body) > 8*1024*1024)):
            raise GatewayError("Gateway request body invalid")
        # TLS contexts are deliberately distinct. Client identity is only
        # offered to the gateway; origin uses normal system CA validation.
        proxy_tls = _context()
        origin_tls = _context()
        for ctx in (proxy_tls, origin_tls):
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.check_hostname = True
            ctx.verify_mode = ssl.CERT_REQUIRED
        proxy_tls.load_cert_chain(profile.gateway_cert, profile.gateway_key,
                                  password=lambda: "")
        import urllib3
        factory = _manager or urllib3.ProxyManager
        manager = factory(profile.gateway_url, proxy_ssl_context=proxy_tls,
                          ssl_context=origin_tls, cert_reqs=ssl.CERT_REQUIRED,
                          use_forwarding_for_https=False, num_pools=1,
                          maxsize=1, block=True)
    except GatewayError:
        raise
    except Exception:
        raise GatewayError("Gateway TLS configuration unavailable") from None

    reply = None
    started = False
    try:
        safe_headers = {str(k): str(v) for k, v in (headers or {}).items()
                        if str(k).lower() in HEADERS}
        safe_headers["Accept-Encoding"] = "identity"
        started = True
        reply = manager.request(method, url, body=body, headers=safe_headers,
                                retries=False, redirect=False, preload_content=False,
                                timeout=urllib3.Timeout(connect=min(8.0, timeout),
                                                        read=timeout, total=timeout))
        status = int(reply.status)
        response_headers = {str(k).lower(): str(v) for k, v in reply.headers.items()}
        if 300 <= status < 400:
            raise GatewayError("Gateway redirects prohibited", request_sent=True)
        if response_headers.get("content-encoding", "identity").lower() not in ("", "identity"):
            raise GatewayError("Unexpected gateway content encoding", request_sent=True)
        data = reply.read(max_bytes + 1, decode_content=False)
        if len(data) > max_bytes:
            raise GatewayError("Gateway response exceeds limit", request_sent=True)
        if status >= 400 and not allow_http_errors:
            raise GatewayError(f"Provider HTTP {status}", request_sent=True)
        if allowed_content_types:
            actual = response_headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if actual not in {v.lower() for v in allowed_content_types}:
                raise GatewayError("Unexpected provider content type", request_sent=True)
        return GatewayResponse(status, response_headers, data, url)
    except GatewayError:
        raise
    except Exception:
        raise GatewayError("Gateway request failed", request_sent=started) from None
    finally:
        if reply is not None:
            try:
                reply.close()
            finally:
                reply.release_conn()
        manager.clear()
