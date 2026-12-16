"""Zero-subscription VPN transport for Windows.

Uses the operating system's SSTP client, not an installed third-party VPN app.
Only the official volunteer relay directory is consumed. The temporary per-user
connection is split-tunnel. Only the public IPv4 addresses of the fixed
neutral test and API hosts are added to its own per-user profile. No global
default route, administrator privileges or post-dial route mutation. The
app binds its TLS sockets to the matching VPN interface. The temporary host
routes are system-visible while connected and removed with the profile. Do not use it to retry a
rejected provider request or circumvent a provider's model restrictions.
"""
from __future__ import annotations

import atexit
import csv
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl

import certifi
import struct
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from io import StringIO
from html.parser import HTMLParser
from urllib.parse import urlsplit

DIRECTORY = "https://www.vpngate.net/api/iphone/"
MAX_DIRECTORY_BYTES = 8 * 1024 * 1024
HOST = re.compile(r"(?:vpn[0-9]+|public-vpn-[0-9]+)\.opengw\.net$", re.I)
# Relay selection considers advertised country and quality, not a destination's
# access-control response. UA country labels are not region-level evidence.
EUROPE = frozenset("UA PL SK CZ RO HU DE AT NL FR BE FI SE DK EE LV LT IE PT ES IT SI HR BG GR NO CH GB IS".split())


class FreeVPNError(RuntimeError):
    pass


class RelayAdmissionError(FreeVPNError):
    def __init__(self, failures):
        self.failures = tuple(failures)
        super().__init__("No free relay qualified: " + "; ".join(self.failures))


class NativePermissionError(FreeVPNError):
    """Elevation or owned-route admission failed; never assume cancellation."""
    def __init__(self, message, *, reason="UAC_ROUTE_FAILED"):
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class Relay:
    host: str
    address: str
    country: str
    ping: int
    score: int
    port: int = 443


def parse_directory(raw: bytes) -> list[Relay]:
    if len(raw) > MAX_DIRECTORY_BYTES:
        raise FreeVPNError("VPN directory too large")
    try:
        lines = raw.decode("utf-8-sig").splitlines()
        header = next(i for i, line in enumerate(lines) if line.startswith("#HostName,"))
        data = [lines[header][1:]] + [line for line in lines[header + 1:] if line and not line.startswith("*")]
        rows = csv.DictReader(StringIO("\n".join(data)))
    except (UnicodeError, StopIteration):
        raise FreeVPNError("Invalid VPN directory") from None
    result = {}
    for row in rows:
        try:
            host = row["HostName"].strip().lower()
            if re.fullmatch(r"(?:vpn[0-9]+|public-vpn-[0-9]+)", host):
                host += ".opengw.net"
            addr = ipaddress.ip_address(row["IP"])
            country = row["CountryShort"].strip().upper()
            ping = int(row["Ping"])
            score = int(row["Score"])
            if (not HOST.fullmatch(host) or addr.version != 4 or not addr.is_global
                    or not re.fullmatch(r"[A-Z]{2}", country) or not 0 <= ping <= 10000
                    or not 0 <= score <= 10**12):
                continue
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        result.setdefault(host, Relay(host, str(addr), country, ping, score))
    return sorted(result.values(), key=lambda r: (r.country != "UA", r.country not in EUROPE, r.ping or 10001, -r.score, r.host))


class _DirectoryText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def parse_sstp_html(raw: bytes, metadata=()) -> list[Relay]:
    """The official HTML directory expressly advertises SSTP hosts and ports.

    CSV provides quality metadata but does not specify SSTP port availability.
    Never treat a listed OpenVPN port as an SSTP port.
    """
    if len(raw) > MAX_DIRECTORY_BYTES:
        raise FreeVPNError("VPN directory too large")
    parser = _DirectoryText()
    parser.feed(raw.decode("utf-8", errors="replace"))
    text = " ".join(parser.parts)
    known = {item.host: item for item in metadata}
    out = {}
    for match in re.finditer(r"SSTP\s+Hostname\s*:\s*((?:vpn[0-9]+|public-vpn-[0-9]+)\.opengw\.net)\s*(?::\s*([0-9]{1,5}))?", text, re.I):
        host = match.group(1).lower()
        port = int(match.group(2) or 443)
        if not 1 <= port <= 65535:
            continue
        meta = known.get(host, Relay(host, "", "ZZ", 10000, 0))
        out.setdefault((host, port), Relay(host, meta.address, meta.country, meta.ping, meta.score, port))
    return sorted(out.values(), key=lambda r: (r.country != "UA", r.country not in EUROPE,
                                               r.port != 443, r.ping or 10001, -r.score, r.host))


def _directory_get(path, *, timeout):
    if path not in ("/api/iphone/", "/en/"):
        raise ValueError("Unapproved directory path")
    conn = http.client.HTTPSConnection("www.vpngate.net", 443, timeout=timeout,
                                       context=ssl.create_default_context())
    try:
        conn.request("GET", path, headers={"Accept": "*/*", "Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            if response.status != 200 or response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise FreeVPNError("VPN directory unavailable")
            data = response.read(MAX_DIRECTORY_BYTES + 1)
            if len(data) > MAX_DIRECTORY_BYTES:
                raise FreeVPNError("VPN directory too large")
            return data
    except (OSError, http.client.HTTPException) as exc:
        raise FreeVPNError("VPN directory connection failed") from exc
    finally:
        conn.close()


def discover(*, timeout=12.0) -> list[Relay]:
    """Use official advertisement only, verified TLS, no proxy environment."""
    try:
        metadata = parse_directory(_directory_get("/api/iphone/", timeout=timeout))
    except FreeVPNError:
        metadata = []
    try:
        relays = parse_sstp_html(_directory_get("/en/", timeout=timeout), metadata)
    except FreeVPNError:
        relays = []
    if relays:
        return relays
    if metadata:
        return metadata
    raise FreeVPNError("VPN directory contains no supported relay")


@dataclass(frozen=True)
class Interface:
    index: int
    source: str
    targets: tuple = ()


# Route only known public service destinations. DNS names and TLS SNI are not
# changed; pin the exact resolved IP family set for this short-lived profile.
NEUTRAL_PROBES = (("https://example.com/", 200),
                  ("https://www.google.com/generate_204", 204))
TARGET_HOSTS = ("example.com", "www.google.com", "openrouter.ai")


def _public_tls_context():
    # Independent, maintained public CA bundle; never trust a relay's private
    # issuer, ignore certificate errors, or disable hostname verification.
    return ssl.create_default_context(cafile=certifi.where())


def _tls_failure(exc):
    if isinstance(exc, ssl.SSLCertVerificationError):
        code = getattr(exc, "verify_code", None)
        label = {9: "NOT_YET_VALID", 10: "EXPIRED", 18: "SELF_SIGNED",
                 19: "SELF_SIGNED_CHAIN", 20: "ISSUER_MISSING",
                 21: "CHAIN_UNVERIFIED", 23: "REVOKED",
                 62: "HOSTNAME_MISMATCH", 64: "IP_MISMATCH"}.get(code, "OTHER")
        return f"TLS_CERT_{code if isinstance(code, int) else 'UNKNOWN'}_{label}"
    if isinstance(exc, ssl.SSLError):
        return "TLS_HANDSHAKE_FAILED"
    if isinstance(exc, FreeVPNError):
        return str(exc)[:140]
    return type(exc).__name__


def _resolve_targets(resolver=socket.getaddrinfo):
    targets = []
    for host in TARGET_HOSTS:
        try:
            rows = resolver(host, 443, socket.AF_INET, socket.SOCK_STREAM)
            addresses = sorted({str(ipaddress.IPv4Address(row[4][0])) for row in rows
                                if ipaddress.IPv4Address(row[4][0]).is_global})
        except (OSError, ValueError, TypeError, IndexError):
            addresses = []
        if len(addresses) > 16:
            addresses = addresses[:16]
        targets.append((host, tuple(addresses)))
    _target_addresses(tuple(targets))
    return tuple(targets)


def _target_addresses(targets):
    if tuple(host for host, _ in targets) != TARGET_HOSTS:
        raise FreeVPNError("Unexpected VPN route destinations")
    if not targets[-1][1] or not any(addresses for _, addresses in targets[:-1]):
        raise FreeVPNError("Public API or both neutral DNS destinations unavailable")
    all_addresses = set()
    for _, addresses in targets:
        if len(addresses) > 16:
            raise FreeVPNError("Invalid VPN destination count")
        for address in addresses:
            value = ipaddress.IPv4Address(address)
            if not value.is_global:
                raise FreeVPNError("Non-public VPN destination rejected")
            all_addresses.add(str(value))
    return sorted(all_addresses)


def _profile_route_script(name, targets):
    if not re.fullmatch(r"UA_FREE_TEMP_[0-9a-f]{32}", name):
        raise FreeVPNError("Invalid VPN profile ownership")
    return "; ".join(
        f"Add-VpnConnectionRoute -ConnectionName '{name}' "
        f"-DestinationPrefix '{address}/32' -RouteMetric 9999 | Out-Null"
        for address in _target_addresses(targets))


def _profile_routes_present(index, name, targets, powershell):
    if not 0 < int(index) < 2**31 or not re.fullmatch(r"UA_FREE_TEMP_[0-9a-f]{32}", name):
        raise FreeVPNError("Invalid VPN interface ownership")
    prefixes = {address + "/32" for address in _target_addresses(targets)}
    output = powershell(
        f"$i=Get-NetIPInterface -AddressFamily IPv4 -InterfaceIndex {int(index)}; "
        f"if ($i.InterfaceAlias -ne '{name}' -or $i.ConnectionState -ne 'Connected') "
        "{ Write-Output '[]'; return }; "
        f"$r=@(Get-NetRoute -AddressFamily IPv4 -InterfaceIndex {int(index)} "
        "-PolicyStore ActiveStore | Where-Object {$_.State -eq 'Alive'} | "
        "Select-Object -ExpandProperty DestinationPrefix); "
        "ConvertTo-Json -InputObject $r -Compress")
    routes = json.loads(output)
    if not isinstance(routes, list):
        return False
    # A default route or an unexpected route covering arbitrary public
    # destinations violates ordinary system routing. RAS may install its own
    # endpoint/private/loopback routes. Only require our exact public hosts.
    return "0.0.0.0/0" not in routes and prefixes.issubset(set(routes))


def _windows_exe(name):
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(root, "System32", name)


def _run(args, timeout):
    return subprocess.run(args, capture_output=True, text=True, errors="replace",
                          timeout=timeout, check=True, shell=False,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _ps(script, timeout=15):
    return _run([_windows_exe(r"WindowsPowerShell\v1.0\powershell.exe"), "-NoLogo", "-NoProfile",
                 "-NonInteractive", "-Command", "$ErrorActionPreference='Stop'; " + script], timeout).stdout


def _best_default_index():
    # Compare effective route + interface metric; no credentials or IP logging.
    s = _ps("$r=Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' | "
            "Where-Object {$_.State -eq 'Alive'} | ForEach-Object { "
            "$i=Get-NetIPInterface -AddressFamily IPv4 -InterfaceIndex $_.InterfaceIndex; "
            "[pscustomobject]@{Index=$_.InterfaceIndex;Metric=([long]$_.RouteMetric+[long]$i.InterfaceMetric)} }; "
            "$r | Sort-Object Metric,Index | Select-Object -First 1 | ConvertTo-Json -Compress")
    result = json.loads(s)
    return int(result["Index"])


def _start_guardian(name, baseline):
    """Windows-owned cleanup worker; acknowledged before a profile is created.

    It waits on the actual parent process handle, not on a polling PID. No
    elevation, external client, credentials or network calls. The guardian
    removes only its exact random profile if the parent is killed or the
    ordinary default route changes unexpectedly.
    """
    if not re.fullmatch(r"UA_FREE_TEMP_[0-9a-f]{32}", name) or not 0 < int(baseline) < 2**31:
        raise FreeVPNError("Invalid VPN guardian ownership")
    script = (
        "$ErrorActionPreference='Stop'; "
        f"$name='{name}'; $parent=Get-Process -Id {os.getpid()}; $baseline={int(baseline)}; "
        "[Console]::WriteLine('READY'); [Console]::Out.Flush(); "
        "try { while (-not $parent.WaitForExit(5000)) { "
        "$r=Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' | "
        "Where-Object {$_.State -eq 'Alive'} | ForEach-Object { "
        "$i=Get-NetIPInterface -AddressFamily IPv4 -InterfaceIndex $_.InterfaceIndex; "
        "[pscustomobject]@{Index=$_.InterfaceIndex;Metric=([long]$_.RouteMetric+[long]$i.InterfaceMetric)} }; "
        "$best=$r | Sort-Object Metric,Index | Select-Object -First 1; "
        "if (-not $best -or $best.Index -ne $baseline) { break } "
        "} } finally { "
        "& (Join-Path $env:SystemRoot 'System32\\rasdial.exe') $name /disconnect 2>$null | Out-Null; "
        "if (Get-VpnConnection | Where-Object {$_.Name -eq $name}) { "
        "Remove-VpnConnection -Name $name -Force | Out-Null } }"
    )
    process = subprocess.Popen([_windows_exe(r"WindowsPowerShell\v1.0\powershell.exe"),
                                "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               text=True, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    signal = threading.Event()
    response = []
    def read_ready():
        try:
            response.append(process.stdout.readline().strip())
        finally:
            signal.set()
    threading.Thread(target=read_ready, daemon=True, name="ua-free-vpn-guardian-start").start()
    if not signal.wait(8) or response != ["READY"] or process.poll() is not None:
        _stop_guardian(process)
        raise FreeVPNError("Native VPN guardian could not start")
    return process


def _stop_guardian(process):
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)
    except Exception:
        try:
            process.kill()
            process.wait(timeout=5)
        except Exception:
            pass
    finally:
        if process.stdout is not None:
            process.stdout.close()


class WindowsSSTP:
    """Own one uniquely named native connection. Never touches other profiles."""
    def __init__(self, *, runner=_run, powershell=_ps, best_default=_best_default_index,
                 guardian_factory=_start_guardian, guardian_stop=_stop_guardian,
                 target_resolver=_resolve_targets, route_check=_profile_routes_present, sleep=time.sleep):
        self._run, self._ps, self._best_default = runner, powershell, best_default
        self._guardian_factory, self._guardian_stop = guardian_factory, guardian_stop
        self._target_resolver, self._route_check, self._sleep = target_resolver, route_check, sleep
        self._guardian = None
        self._lock = threading.RLock()
        self._name = "UA_FREE_TEMP_" + uuid.uuid4().hex
        self._owned = False
        self.interface: Interface | None = None
        atexit.register(self.close)

    def connect(self, relay: Relay, *, timeout=45) -> Interface:
        if os.name != "nt":
            raise FreeVPNError("Native VPN requires Windows")
        if not HOST.fullmatch(relay.host) or not 1 <= relay.port <= 65535:
            raise FreeVPNError("Relay hostname is not an official directory hostname")
        if not 1 <= timeout <= 90:
            raise ValueError("invalid connection timeout")
        with self._lock:
            if self._owned:
                raise FreeVPNError("Connection already owned")
            baseline = self._best_default()
            targets = self._target_resolver()
            addresses = _target_addresses(targets)
            if relay.address and relay.address in addresses:
                raise FreeVPNError("VPN relay overlaps a destination route")
            name = self._name
            endpoint = relay.host if relay.port == 443 else f"{relay.host}:{relay.port}"
            # All interpolated values are generated hexadecimal or allowlisted DNS.
            # Never change machine certificates, firewall, drivers or user profiles.
            # Do not save even the volunteer directory's public credentials.
            try:
                self._guardian = self._guardian_factory(name, baseline)
            except Exception:
                raise FreeVPNError("Native VPN guardian could not start") from None
            self._owned = True
            stage = "PROFILE_CREATE"
            try:
                self._ps(f"Add-VpnConnection -Name '{name}' -ServerAddress '{endpoint}' "
                         "-TunnelType Sstp -EncryptionLevel Required -AuthenticationMethod MSChapv2 "
                         "-SplitTunneling -Force | Out-Null")
                stage = "PROFILE_ROUTES"
                # The OS installs these routes itself when dialing our profile.
                # No New-NetRoute, RunAs, admin token or global route changes.
                self._ps(_profile_route_script(name, targets))
                stage = "CONNECT"
                self._run([_windows_exe("rasdial.exe"), name, "vpn", "vpn"], timeout)
                stage = "INTERFACE"
                data = json.loads(self._ps(f"Get-NetIPAddress -InterfaceAlias '{name}' -AddressFamily IPv4 | "
                                          "Select-Object -First 1 InterfaceIndex,IPAddress | ConvertTo-Json -Compress"))
                index, source = int(data["InterfaceIndex"]), str(ipaddress.IPv4Address(data["IPAddress"]))
                stage = "ROUTE_GUARD"
                if index <= 0 or index == baseline or self._best_default() != baseline:
                    raise FreeVPNError("Unexpected initial VPN default route")
                stage = "PROFILE_ROUTE_READBACK"
                for attempt in range(4):
                    if self._route_check(index, name, targets, self._ps):
                        break
                    if attempt < 3:
                        self._sleep(0.5)
                else:
                    raise FreeVPNError("VPN profile routes absent after dial")
                stage = "ROUTE_GUARD"
                if self._best_default() != baseline:
                    raise FreeVPNError("VPN unexpectedly changed the default route")
                self.interface = Interface(index, source, targets)
                return self.interface
            except Exception as exc:
                detail = " / " + str(exc)[:120] if isinstance(exc, FreeVPNError) else ""
                if isinstance(exc, subprocess.CalledProcessError):
                    # Native error ID only; do not log endpoint, profile or command.
                    match = re.search(r"FullyQualifiedErrorId\s*:\s*([A-Za-z0-9_.:, -]+)", exc.stderr or "")
                    if match:
                        detail = " / " + match.group(1)[:120]
                    else:
                        remote_error = re.search(r"Remote Access error\s+(\d+)", exc.stdout or "", re.I)
                        if remote_error:
                            detail = " / RAS_" + remote_error.group(1)
                self.close()
                raise FreeVPNError(f"Native VPN connection failed: {stage}{detail}") from None

    def close(self):
        with self._lock:
            self.interface = None
            if not self._owned:
                return
            try:
                self._run([_windows_exe("rasdial.exe"), self._name, "/disconnect"], 12)
            except Exception:
                pass
            try:
                self._ps(f"if (Get-VpnConnection | Where-Object {{$_.Name -eq '{self._name}'}}) "
                         f"{{ Remove-VpnConnection -Name '{self._name}' -Force -ErrorAction Stop | Out-Null }}")
            except Exception:
                # Preserve ownership if cleanup must be attempted again at exit.
                return
            self._owned = False
            self._guardian_stop(self._guardian)
            self._guardian = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class BoundHTTPSConnection(http.client.HTTPSConnection):
    """Use WinSock IP_UNICAST_IF and bind the VPN IP; no direct fallback."""
    def __init__(self, host, interface: Interface, *, timeout=20):
        super().__init__(host, 443, timeout=timeout, context=_public_tls_context())
        self.interface = interface

    def connect(self):
        if os.name != "nt":
            raise FreeVPNError("Native interface binding requires Windows")
        # Use only the previously admitted host's pinned public IPv4 set.
        # DNS churn cannot silently escape the installed routes.
        addresses = dict(self.interface.targets).get(self.host, ())
        if not addresses:
            raise FreeVPNError("VPN destination not admitted")
        deadline = time.monotonic() + float(self.timeout)
        failures = []
        for number, ip in enumerate(addresses, 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            address = (str(ipaddress.IPv4Address(ip)), self.port)
            if not ipaddress.ip_address(address[0]).is_global:
                continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.settimeout(min(remaining, 6.0))
                # WinSock IP_UNICAST_IF takes an interface index in network order.
                sock.setsockopt(socket.IPPROTO_IP, 31, struct.pack("!I", self.interface.index))
                sock.bind((self.interface.source, 0))
                sock.connect(address)
                if sock.getsockname()[0] != self.interface.source:
                    raise FreeVPNError("VPN socket source mismatch")
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                self.sock.settimeout(self.timeout)
                return
            except (ssl.SSLError, OSError, FreeVPNError) as exc:
                # A failed certificate means this endpoint is rejected. Try
                # only other already-admitted IPs of the SAME TLS hostname,
                # before sending any HTTP headers/credentials/body.
                failures.append(f"ip{number}:{_tls_failure(exc)}")
                sock.close()
        raise FreeVPNError("VPN_TLS " + self.host + " " + ",".join(failures[:8]))


def probe_https(interface: Interface, url: str, *, timeout=20):
    """Single, unauthenticated ordinary HTTPS GET; return status, never rotate on refusal."""
    target = urlsplit(url)
    if target.scheme != "https" or not target.hostname or target.port not in (None, 443) or target.username or target.password or target.fragment:
        raise ValueError("HTTPS URL required")
    connection = BoundHTTPSConnection(target.hostname, interface, timeout=timeout)
    try:
        connection.request("GET", target.path or "/", headers={"Accept-Encoding": "identity"})
        with connection.getresponse() as response:
            response.read(8192)
            return response.status
    finally:
        connection.close()


def _qualify_neutral(interface, probe):
    checks = []
    for url, expected in NEUTRAL_PROBES:
        host = urlsplit(url).hostname
        if interface.targets and not dict(interface.targets).get(host):
            checks.append(f"{host}:DNS_UNAVAILABLE")
            continue
        try:
            status = probe(interface, url, timeout=8)
            checks.append(f"{host}:HTTP_{status}")
            if status == expected:
                return tuple(checks)
        except Exception as exc:
            checks.append(f"{host}:{_tls_failure(exc)}")
    raise FreeVPNError("NEUTRAL_TLS " + "; ".join(checks))


def connect_available(*, directory=discover, factory=WindowsSSTP, probe=probe_https,
                      attempts=5, connect_timeout=25):
    """Discover and connect automatically; qualify ordinary TLS reachability.

    Only admission failures before the application sends any request may cause
    another relay to be considered. No service response participates in ranking.
    The returned connection remains owned by the caller and must be closed.
    """
    if not 1 <= attempts <= 5:
        raise ValueError("invalid attempt count")
    failures = []
    for number, relay in enumerate(directory()[:attempts], 1):
        client = factory()
        try:
            interface = client.connect(relay, timeout=connect_timeout)
            client.neutral_checks = _qualify_neutral(interface, probe)
            # Preserve failed attempts even when a later relay succeeds.
            client.admission_failures = tuple(failures)
            return client
        except Exception as exc:
            detail = str(exc) if isinstance(exc, FreeVPNError) else type(exc).__name__
            failures.append(f"attempt {number}: {detail[:420]}")
            client.close()
            if getattr(client, "_owned", False):
                failures.append("Previous VPN cleanup not confirmed")
                raise RelayAdmissionError(failures) from None
    if not failures:
        failures.append("No advertised candidate")
    raise RelayAdmissionError(failures)
