from __future__ import annotations

import errno
import http.client
from functools import wraps
import ipaddress
import json
import queue
import socket
import ssl
import threading
from dataclasses import dataclass
from typing import Callable, Iterable
from urllib.parse import urljoin, urlsplit

from .security import redact_url


class NetworkError(RuntimeError):
    pass


# RC22: network resource lifecycle must be explicit on Windows.  The collector
# performs hundreds of HTTPS requests per hour; relying on HTTPResponse/SSLContext
# finalizers made process handle growth observable during long unattended runs.
# A single client TLS context is safe to reuse across independent HTTPS connections
# and avoids repeatedly opening the Windows certificate infrastructure.
_TLS_CONTEXT = ssl.create_default_context()
_NETWORK_STATS_LOCK = threading.Lock()
_NETWORK_STATS = {
    "connections_opened": 0,
    "connections_closed": 0,
    "responses_opened": 0,
    "responses_closed": 0,
    "active_connections": 0,
    "active_responses": 0,
    "connect_failures": 0,
}


def _network_stat(key: str, delta: int = 1) -> None:
    with _NETWORK_STATS_LOCK:
        _NETWORK_STATS[key] = int(_NETWORK_STATS.get(key, 0)) + int(delta)


def network_resource_stats() -> dict[str, int]:
    with _NETWORK_STATS_LOCK:
        return {str(k): int(v) for k, v in _NETWORK_STATS.items()}


@dataclass(slots=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    final_url: str

    def json(self) -> object:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NetworkError("Remote endpoint returned invalid JSON.") from exc


def _is_public_ip(value: str) -> bool:
    # is_global also rejects shared CGNAT space (100.64.0.0/10),
    # documentation ranges and other non-routable special-use networks.
    return ipaddress.ip_address(value).is_global


class RouteConnectivityError(NetworkError):
    """Confirmed pre-request reachability failure, never a TLS/HTTP refusal."""


def _reachability_error(exc: BaseException) -> bool:
    return isinstance(exc, (TimeoutError, ConnectionRefusedError)) or (
        isinstance(exc, OSError) and not isinstance(exc, ssl.SSLError)
        and getattr(exc, "errno", None) in {
            errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT,
            errno.ECONNREFUSED, 10051, 10060, 10061, 10065,
        }
    )


def resolve_public(host: str, port: int) -> list[str]:
    try:
        rows = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if exc.errno == getattr(socket, "EAI_AGAIN", -3):
            raise RouteConnectivityError(f"Temporary DNS failure for {host}.") from exc
        raise NetworkError(f"DNS resolution failed for {host}.") from exc
    addresses: list[str] = []
    for row in rows:
        address = row[4][0]
        if not _is_public_ip(address):
            raise NetworkError(f"Blocked non-public address for {host}.")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise NetworkError(f"No usable public address for {host}.")
    return addresses

@dataclass(slots=True)
class _DNSRequest:
    resolver: Callable[[str, int], list[str]]
    host: str
    port: int
    done: threading.Event
    result: list[str] | None = None
    error: BaseException | None = None


_DNS_QUEUE: queue.Queue[_DNSRequest] = queue.Queue(maxsize=32)
_DNS_WORKERS_LOCK = threading.Lock()
_DNS_WORKERS_STARTED = False
_DNS_WORKER_COUNT = 4
_DNS_STATS_LOCK = threading.Lock()
_DNS_TIMEOUTS = 0
_DNS_REJECTIONS = 0
_DNS_SUBMITTED = 0
_DNS_COMPLETED = 0


def _dns_worker() -> None:
    while True:
        request = _DNS_QUEUE.get()
        try:
            try:
                request.result = request.resolver(request.host, request.port)
            except BaseException as exc:
                request.error = exc
            finally:
                request.done.set()
                global _DNS_COMPLETED
                with _DNS_STATS_LOCK:
                    _DNS_COMPLETED += 1
        finally:
            _DNS_QUEUE.task_done()


def _ensure_dns_workers() -> None:
    global _DNS_WORKERS_STARTED
    if _DNS_WORKERS_STARTED:
        return
    with _DNS_WORKERS_LOCK:
        if _DNS_WORKERS_STARTED:
            return
        for index in range(_DNS_WORKER_COUNT):
            threading.Thread(
                target=_dns_worker,
                name=f"dns-worker-{index + 1}",
                daemon=True,
            ).start()
        _DNS_WORKERS_STARTED = True


def dns_resolver_stats() -> dict[str, int]:
    with _DNS_STATS_LOCK:
        return {
            "workers": _DNS_WORKER_COUNT if _DNS_WORKERS_STARTED else 0,
            "queued": _DNS_QUEUE.qsize(),
            "timeouts": _DNS_TIMEOUTS,
            "rejections": _DNS_REJECTIONS,
            "submitted": _DNS_SUBMITTED,
            "completed": _DNS_COMPLETED,
            "inflight": max(0, _DNS_SUBMITTED - _DNS_COMPLETED - _DNS_QUEUE.qsize()),
        }


def _resolve_with_timeout(
    resolver: Callable[[str, int], list[str]],
    host: str,
    port: int,
    timeout: float,
) -> list[str]:
    """Bound DNS without creating one abandoned thread per timed-out lookup.

    Windows ``getaddrinfo`` cannot be cancelled portably. RC5 spawned an
    unbounded daemon thread for every lookup, so pathological resolver stalls
    could accumulate native thread/handle resources. RC6 uses four fixed daemon
    workers and a bounded queue. At worst DNS service degrades; the process no
    longer creates an unlimited number of resolver threads.
    """
    global _DNS_TIMEOUTS, _DNS_REJECTIONS, _DNS_SUBMITTED
    _ensure_dns_workers()
    request = _DNSRequest(resolver=resolver, host=host, port=port, done=threading.Event())
    try:
        _DNS_QUEUE.put(request, timeout=0.1)
        with _DNS_STATS_LOCK:
            _DNS_SUBMITTED += 1
    except queue.Full as exc:
        with _DNS_STATS_LOCK:
            _DNS_REJECTIONS += 1
        raise NetworkError(f"DNS resolver busy for {host}; bounded queue is full.") from exc

    dns_timeout = max(0.05, min(float(timeout), 12.0))
    if not request.done.wait(dns_timeout):
        with _DNS_STATS_LOCK:
            _DNS_TIMEOUTS += 1
        raise RouteConnectivityError(f"DNS resolution timed out for {host} after {dns_timeout:.0f} seconds.")
    if request.error is not None:
        error = request.error
        if isinstance(error, NetworkError):
            raise error
        if isinstance(error, OSError) and getattr(error, "errno", None) == 24:
            raise NetworkError("Local resource exhaustion: too many open files.") from error
        raise NetworkError(f"DNS resolution failed for {host}.") from error
    if not request.result:
        raise NetworkError(f"No DNS result for {host}.")
    return request.result


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, pinned_ip: str, port: int, timeout: float):
        super().__init__(host=host, port=port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, pinned_ip: str, port: int, timeout: float):
        super().__init__(host=host, port=port, timeout=timeout, context=_TLS_CONTEXT)
        self._pinned_ip = pinned_ip
        self._server_hostname = host

    def connect(self) -> None:
        raw = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        self.sock = self._context.wrap_socket(raw, server_hostname=self._server_hostname)


def _content_type(headers: dict[str, str]) -> str:
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()


def _fetch_url_raw(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 30.0,
    max_bytes: int = 5 * 1024 * 1024,
    allowed_content_types: Iterable[str] | None = None,
    max_redirects: int = 4,
    allow_http_errors: bool = False,
    resolver: Callable[[str, int], list[str]] = resolve_public,
    openrouter_local_proxy: bool = False,
) -> HttpResponse:
    current = url
    request_headers = {"User-Agent": "UAFreeContentTool-Stabilization/2026.07.24", "Accept": "*/*"}
    if headers:
        request_headers.update(headers)

    for redirect_index in range(max_redirects + 1):
        try:
            parts = urlsplit(current)
        except ValueError as exc:
            raise NetworkError("Invalid URL.") from exc
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise NetworkError("Only absolute HTTP/HTTPS URLs are allowed.")
        if parts.username or parts.password or parts.fragment:
            raise NetworkError("URL credentials and fragments are not allowed.")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if port not in {80, 443}:
            raise NetworkError("Only ports 80 and 443 are allowed.")
        host = parts.hostname.lower().rstrip(".")
        if openrouter_local_proxy:
            # Explicit opt-in: only the official OpenRouter API, never collectors,
            # Drive or arbitrary destinations. TLS remains end-to-end verified.
            if (parts.scheme != "https" or parts.netloc != "openrouter.ai" or port != 443
                    or parts.path not in {"/api/v1/key", "/api/v1/models", "/api/v1/chat/completions"}
                    or parts.query or max_redirects != 0):
                raise NetworkError("Local proxy is restricted to official OpenRouter API endpoints.")
            addresses = ["127.0.0.1"]
        else:
            addresses = _resolve_with_timeout(resolver, host, port, timeout)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        host_header = host if port in {80, 443} else f"{host}:{port}"
        outgoing_headers = dict(request_headers)
        outgoing_headers["Host"] = host_header

        # Do not pin the whole request to only the first DNS answer. Google and
        # other large endpoints often return both IPv6 and IPv4 addresses; a
        # Windows host may have IPv6 DNS answers while the actual route is broken.
        # Connect to the first reachable public address *before* sending the HTTP
        # request. Once any bytes may have been sent, we deliberately do not retry
        # another address here because POST uploads must not be duplicated after an
        # ambiguous transport failure.
        connection: http.client.HTTPConnection | None = None
        connect_errors: list[BaseException] = []
        for pinned_ip in addresses:
            if openrouter_local_proxy:
                candidate = http.client.HTTPSConnection("127.0.0.1", 40000, timeout=timeout, context=_TLS_CONTEXT)
                candidate.set_tunnel("openrouter.ai", 443)
            elif parts.scheme == "https":
                candidate: http.client.HTTPConnection = _PinnedHTTPSConnection(host, pinned_ip, port, timeout)
            else:
                candidate = _PinnedHTTPConnection(host, pinned_ip, port, timeout)
            try:
                candidate.connect()
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                connect_errors.append(exc)
                _network_stat("connect_failures")
                candidate.close()
                continue
            connection = candidate
            _network_stat("connections_opened")
            _network_stat("active_connections")
            break
        if connection is None:
            if not openrouter_local_proxy and connect_errors and all(_reachability_error(exc) for exc in connect_errors):
                raise RouteConnectivityError(f"No reachable address for {host}.") from connect_errors[-1]
            if openrouter_local_proxy:
                raise NetworkError("OpenRouter local proxy unavailable at 127.0.0.1:40000; no direct fallback.") from None
            raise NetworkError(
                f"Network connection failed for {host}: no reachable address among {len(addresses)} DNS result(s)."
            ) from (connect_errors[-1] if connect_errors else None)
        response: http.client.HTTPResponse | None = None
        try:
            connection.request(method, path, body=body, headers=outgoing_headers)
            response = connection.getresponse()
            _network_stat("responses_opened")
            _network_stat("active_responses")
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            if response.status in {301, 302, 303, 307, 308}:
                location = response_headers.get("location")
                response.read(8192)
                if not location:
                    raise NetworkError("Redirect response has no Location header.")
                if redirect_index >= max_redirects:
                    raise NetworkError("Too many redirects.")
                current = urljoin(current, location)
                if response.status == 303:
                    method, body = "GET", None
                continue
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise NetworkError("Remote response exceeds the configured size limit.")
            if response.status >= 400 and not allow_http_errors:
                raise NetworkError(f"Remote request failed with HTTP {response.status}: {redact_url(current)}")
            if allowed_content_types:
                actual = _content_type(response_headers)
                normalized = {value.lower() for value in allowed_content_types}
                if actual not in normalized:
                    raise NetworkError(f"Unexpected content type: {actual or '<missing>'}.")
            return HttpResponse(response.status, response_headers, data, current)
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            if isinstance(exc, OSError) and getattr(exc, "errno", None) == 24:
                raise NetworkError("Local resource exhaustion: too many open files.") from exc
            raise NetworkError(f"Network request failed: {redact_url(current)}") from exc
        finally:
            if response is not None:
                try:
                    response.close()
                finally:
                    _network_stat("responses_closed")
                    _network_stat("active_responses", -1)
            try:
                connection.close()
            finally:
                _network_stat("connections_closed")
                _network_stat("active_connections", -1)
    raise NetworkError("Unreachable redirect state.")


from .adaptive_transport import AdaptiveTransport
from .tunnel_lifecycle import TunnelLifecycle
from .transport_profile import machine_profile
from .network_selftest import DirectSelfTest
from .free_vpn_transport import NativeVPNTransport, NativeRequestError

_adaptive_transport = AdaptiveTransport(lambda url, **kwargs: _fetch_url_raw(url, **kwargs), RouteConnectivityError, NetworkError, lifecycle=TunnelLifecycle(), profile=machine_profile)
_native_vpn_transport = NativeVPNTransport(lambda url, **kwargs: _adaptive_transport.fetch(url, **kwargs))


@wraps(_fetch_url_raw)
def fetch_url(url: str, **kwargs) -> HttpResponse:
    try:
        return _native_vpn_transport.fetch(url, **kwargs)
    except NativeRequestError as exc:
        error = NetworkError(str(exc))
        error.request_sent = exc.request_sent
        raise error from None


_direct_selftest = DirectSelfTest(lambda url, **kwargs: _fetch_url_raw(url, **kwargs), RouteConnectivityError)


def schedule_network_selftest(api_key: str) -> None:
    _direct_selftest.schedule(api_key)


def adaptive_network_status() -> dict:
    return {**_adaptive_transport.snapshot(), "direct_key_selftest": _direct_selftest.snapshot(),
            "native_free_vpn": _native_vpn_transport.snapshot()}


def free_vpn_connecting() -> bool:
    return _native_vpn_transport.snapshot()["state"] == "VPN_CONNECTING"


def free_vpn_refusal_wait(response: HttpResponse) -> int | None:
    """Seconds to the next VPN attempt, if only the missing VPN explains this refusal."""
    return _native_vpn_transport.direct_refusal_wait(response)


def invalidate_adaptive_network() -> None:
    _native_vpn_transport.close()
    _adaptive_transport.invalidate()
