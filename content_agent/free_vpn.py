"""Zero-subscription VPN transport for Windows.

Uses the operating system's SSTP client, not an installed third-party VPN app.
Only the official volunteer relay directory is consumed. The temporary per-user
connection is split-tunnel, with a high-metric route; only sockets explicitly
bound to its interface are used by this module. Do not use it to retry a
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
import struct
import subprocess
import threading
import uuid
from dataclasses import dataclass
from io import StringIO
from urllib.parse import urlsplit

DIRECTORY = "https://www.vpngate.net/api/iphone/"
MAX_DIRECTORY_BYTES = 8 * 1024 * 1024
HOST = re.compile(r"(?:vpn[0-9]+|public-vpn-[0-9]+)\.opengw\.net$", re.I)
# Relay selection considers advertised country and quality, not a destination's
# access-control response. UA country labels are not region-level evidence.
EUROPE = frozenset("UA PL SK CZ RO HU DE AT NL FR BE FI SE DK EE LV LT IE PT ES IT SI HR BG GR NO CH GB IS".split())


class FreeVPNError(RuntimeError):
    pass


@dataclass(frozen=True)
class Relay:
    host: str
    address: str
    country: str
    ping: int
    score: int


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


def discover(*, timeout=12.0) -> list[Relay]:
    """Fetch one official directory over verified TLS, no redirects or proxy env."""
    conn = http.client.HTTPSConnection("www.vpngate.net", 443, timeout=timeout,
                                       context=ssl.create_default_context())
    try:
        conn.request("GET", "/api/iphone/", headers={"Accept": "text/plain,text/csv", "Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            if response.status != 200 or response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise FreeVPNError("VPN directory unavailable")
            relays = parse_directory(response.read(MAX_DIRECTORY_BYTES + 1))
            if not relays:
                raise FreeVPNError("VPN directory contains no supported relay")
            return relays
    except (OSError, http.client.HTTPException) as exc:
        raise FreeVPNError("VPN directory connection failed") from exc
    finally:
        conn.close()


@dataclass(frozen=True)
class Interface:
    index: int
    source: str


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


class WindowsSSTP:
    """Own one uniquely named native connection. Never touches other profiles."""
    def __init__(self, *, runner=_run, powershell=_ps, best_default=_best_default_index):
        self._run, self._ps, self._best_default = runner, powershell, best_default
        self._lock = threading.RLock()
        self._name = "UA_FREE_TEMP_" + uuid.uuid4().hex
        self._owned = False
        self.interface: Interface | None = None
        atexit.register(self.close)

    def connect(self, relay: Relay, *, timeout=45) -> Interface:
        if os.name != "nt":
            raise FreeVPNError("Native VPN requires Windows")
        if not HOST.fullmatch(relay.host):
            raise FreeVPNError("Relay hostname is not an official directory hostname")
        if not 1 <= timeout <= 90:
            raise ValueError("invalid connection timeout")
        with self._lock:
            if self._owned:
                raise FreeVPNError("Connection already owned")
            baseline = self._best_default()
            name = self._name
            # All interpolated values are generated hexadecimal or allowlisted DNS.
            # Never change machine certificates, firewall, drivers or user profiles.
            # Do not save even the volunteer directory's public credentials.
            self._owned = True
            stage = "PROFILE"
            try:
                self._ps(f"Add-VpnConnection -Name '{name}' -ServerAddress '{relay.host}' "
                         "-TunnelType Sstp -EncryptionLevel Required -AuthenticationMethod MSChapv2 "
                         "-SplitTunneling -Force | Out-Null; "
                         f"Add-VpnConnectionRoute -ConnectionName '{name}' -DestinationPrefix '0.0.0.0/0' "
                         "-RouteMetric 9999 | Out-Null")
                stage = "CONNECT"
                self._run([_windows_exe("rasdial.exe"), name, "vpn", "vpn"], timeout)
                stage = "INTERFACE"
                data = json.loads(self._ps(f"Get-NetIPAddress -InterfaceAlias '{name}' -AddressFamily IPv4 | "
                                          "Select-Object -First 1 InterfaceIndex,IPAddress | ConvertTo-Json -Compress"))
                index, source = int(data["InterfaceIndex"]), str(ipaddress.IPv4Address(data["IPAddress"]))
                stage = "ROUTE_GUARD"
                if index <= 0 or index == baseline or self._best_default() != baseline:
                    raise FreeVPNError("VPN unexpectedly changed the default route")
                self.interface = Interface(index, source)
                return self.interface
            except Exception:
                self.close()
                raise FreeVPNError(f"Native VPN connection failed: {stage}") from None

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
                self._ps(f"Remove-VpnConnection -Name '{self._name}' -Force -ErrorAction Stop | Out-Null")
            except Exception:
                # Preserve ownership if cleanup must be attempted again at exit.
                return
            self._owned = False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class BoundHTTPSConnection(http.client.HTTPSConnection):
    """Use WinSock IP_UNICAST_IF and bind the VPN IP; no direct fallback."""
    def __init__(self, host, interface: Interface, *, timeout=20):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self.interface = interface

    def connect(self):
        if os.name != "nt":
            raise FreeVPNError("Native interface binding requires Windows")
        rows = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
        for row in rows:
            address = row[4]
            if not ipaddress.ip_address(address[0]).is_global:
                continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.settimeout(self.timeout)
                # WinSock IP_UNICAST_IF takes an interface index in network order.
                sock.setsockopt(socket.IPPROTO_IP, 31, struct.pack("!I", self.interface.index))
                sock.bind((self.interface.source, 0))
                sock.connect(address)
                if sock.getsockname()[0] != self.interface.source:
                    raise FreeVPNError("VPN socket source mismatch")
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                return
            except ssl.SSLError:
                sock.close()
                raise
            except (OSError, FreeVPNError):
                sock.close()
        raise FreeVPNError("No reachable address on the selected VPN interface")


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


def connect_available(*, directory=discover, factory=WindowsSSTP, probe=probe_https,
                      attempts=3, connect_timeout=45):
    """Discover and connect automatically; qualify ordinary TLS reachability.

    Only admission failures before the application sends any request may cause
    another relay to be considered. No service response participates in ranking.
    The returned connection remains owned by the caller and must be closed.
    """
    if not 1 <= attempts <= 5:
        raise ValueError("invalid attempt count")
    failures = []
    for relay in directory()[:attempts]:
        client = factory()
        try:
            interface = client.connect(relay, timeout=connect_timeout)
            if probe(interface, "https://example.com/", timeout=12) != 200:
                raise FreeVPNError("Neutral HTTPS qualification failed")
            return client
        except Exception as exc:
            failures.append(str(exc) if isinstance(exc, FreeVPNError) else type(exc).__name__)
            client.close()
            if getattr(client, "_owned", False):
                raise FreeVPNError("Previous VPN cleanup not confirmed") from None
    raise FreeVPNError("No free relay qualified: " + "; ".join(failures))
