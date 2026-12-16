"""Zero-subscription VPN transport for Windows.

Uses the operating system's SSTP client, not an installed third-party VPN app.
Only the official volunteer relay directory is consumed. The temporary per-user
connection is split-tunnel, with a high-metric route; only sockets explicitly
bound to its interface are used by this module. Do not use it to retry a
rejected provider request or circumvent a provider's model restrictions.
"""
from __future__ import annotations

import atexit
import base64
import csv
import ctypes
from ctypes import wintypes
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


def _route_script(index, name):
    if not 0 < int(index) < 2**31 or not re.fullmatch(r"UA_FREE_TEMP_[0-9a-f]{32}", name):
        raise FreeVPNError("Invalid network route ownership")
    return (f"$i=Get-NetIPInterface -AddressFamily IPv4 -InterfaceIndex {int(index)}; "
            f"if ($i.InterfaceAlias -ne '{name}' -or $i.ConnectionState -ne 'Connected') "
            "{ throw 'The owned VPN interface is not connected' }; "
            f"New-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex {int(index)} "
            "-NextHop '0.0.0.0' -RouteMetric 9999 -PolicyStore ActiveStore | Out-Null")


def _owned_route_present(index, name, *, powershell=_ps):
    # This readback is deliberately unprivileged and independent of child exit
    # codes. The connected interface, exact name, next hop and metric must match.
    _route_script(index, name)  # validates both values before interpolation
    result = powershell(
        f"$i=Get-NetIPInterface -AddressFamily IPv4 -InterfaceIndex {int(index)}; "
        f"if ($i.InterfaceAlias -ne '{name}' -or $i.ConnectionState -ne 'Connected') "
        "{ Write-Output 'MISSING'; return }; "
        f"$r=@(Get-NetRoute -AddressFamily IPv4 -InterfaceIndex {int(index)} "
        "-DestinationPrefix '0.0.0.0/0' -PolicyStore ActiveStore -ErrorAction SilentlyContinue | "
        "Where-Object {$_.NextHop -eq '0.0.0.0' -and $_.RouteMetric -eq 9999 -and $_.State -eq 'Alive'}); "
        "if ($r.Count -gt 0) { Write-Output 'READY' } else { Write-Output 'MISSING' }")
    return result.strip() == "READY"


def _launch_elevated_native(exe, parameters, *, timeout_ms=90000):
    """Standard visible UAC consent, with a hidden fixed-purpose child.

    Unlike Start-Process -PassThru, this uses the actual shell process handle.
    Even an unavailable exit code is not treated as operator cancellation.
    """
    if os.name != "nt":
        raise NativePermissionError("Native elevation requires Windows", reason="UAC_NOT_WINDOWS")

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND), ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell = ctypes.WinDLL("shell32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ole = ctypes.OleDLL("ole32")
    # ShellExecuteEx documentation recommends initialization on calling thread.
    initialized = False
    try:
        ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        initialized = True
    except OSError:
        # A worker already initialized for another apartment can use the shell.
        pass
    shell.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell.ShellExecuteExW.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = exe
    info.lpParameters = parameters
    info.lpDirectory = os.path.dirname(exe)
    info.nShow = 0  # SW_HIDE hides child console, not the OS consent dialog
    try:
        if not shell.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.get_last_error()
            reason = "UAC_CANCELLED" if error == 1223 else ("UAC_ACCESS_DENIED" if error == 5 else "UAC_LAUNCH_FAILED")
            raise NativePermissionError("Windows elevation did not start", reason=reason)
        if not info.hProcess:
            return None
        wait = kernel.WaitForSingleObject(info.hProcess, timeout_ms)
        if wait == 0x102:
            raise NativePermissionError("Windows elevated operation timed out", reason="UAC_TIMEOUT")
        if wait != 0:
            # The process handle may be inaccessible to a non-administrator.
            # Owned route readback in the caller is authoritative.
            return None
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            return None
        return int(code.value)
    finally:
        if info.hProcess:
            kernel.CloseHandle(info.hProcess)
        if initialized:
            ole.CoUninitialize()


def _elevated_route(index, name, *, launcher=_launch_elevated_native,
                    verify=_owned_route_present):
    """Request one legitimate UAC consent and verify the resulting exact route."""
    command = _route_script(index, name)
    try:
        if verify(index, name):
            return
    except Exception:
        raise NativePermissionError('Could not inspect the owned VPN route', reason='ROUTE_READBACK_FAILED') from None
    # The only elevated action is this validated, constant route operation.
    # Do not load arbitrary scripts from writable locations.
    script = ("$ErrorActionPreference='Stop'; try { "
              "$env:PSModulePath=Join-Path $PSHOME 'Modules'; "
              "Import-Module (Join-Path $PSHOME 'Modules\\NetTCPIP\\NetTCPIP.psd1') -Force; "
              + command + "; exit 0 } catch { "
              "if ($_.Exception.Message -eq 'The owned VPN interface is not connected') { exit 22 }; "
              "if ($_.FullyQualifiedErrorId -match 'WIN32\\s+5|0x80070005') { exit 23 }; "
              "exit 21 }")
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    exe = _windows_exe(r"WindowsPowerShell\v1.0\powershell.exe")
    error = None
    code = None
    try:
        code = launcher(exe, "-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand " + encoded)
    except NativePermissionError as exc:
        error = exc
    except Exception:
        error = NativePermissionError("Windows elevation failed", reason="UAC_LAUNCH_FAILED")
    try:
        ready = verify(index, name)
    except Exception:
        raise NativePermissionError("Could not verify the owned VPN route", reason="ROUTE_READBACK_FAILED") from None
    if ready:
        return
    if error is not None:
        raise error
    reason = {21: "UAC_CHILD_ROUTE_FAILED", 22: "UAC_INTERFACE_MISMATCH", 23: "UAC_CHILD_ACCESS_DENIED"}.get(code, "UAC_CHILD_FAILED" if code not in (None, 0) else "UAC_ROUTE_NOT_PRESENT")
    raise NativePermissionError("Elevated operation did not create the owned VPN route", reason=reason)


class WindowsSSTP:
    """Own one uniquely named native connection. Never touches other profiles."""
    def __init__(self, *, runner=_run, powershell=_ps, best_default=_best_default_index,
                 guardian_factory=_start_guardian, guardian_stop=_stop_guardian, elevated_route=_elevated_route):
        self._run, self._ps, self._best_default = runner, powershell, best_default
        self._guardian_factory, self._guardian_stop = guardian_factory, guardian_stop
        self._elevated_route = elevated_route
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
                stage = "CONNECT"
                self._run([_windows_exe("rasdial.exe"), name, "vpn", "vpn"], timeout)
                stage = "INTERFACE"
                data = json.loads(self._ps(f"Get-NetIPAddress -InterfaceAlias '{name}' -AddressFamily IPv4 | "
                                          "Select-Object -First 1 InterfaceIndex,IPAddress | ConvertTo-Json -Compress"))
                index, source = int(data["InterfaceIndex"]), str(ipaddress.IPv4Address(data["IPAddress"]))
                stage = "ROUTE_GUARD"
                if index <= 0 or index == baseline or self._best_default() != baseline:
                    raise FreeVPNError("Unexpected initial VPN default route")
                stage = "INTERFACE_ROUTE"
                # The VPN profile API rejects a split-tunnel default route on
                # some builds. Add an active, high-metric route only on the
                # connected VPN interface; disconnect removes that interface.
                try:
                    self._ps(_route_script(index, name))
                except subprocess.CalledProcessError as exc:
                    if not re.search(r"(?:WIN32\s+5\b|0x80070005|access is denied|access denied)", exc.stderr or "", re.I):
                        raise
                    self._elevated_route(index, name)
                stage = "ROUTE_GUARD"
                if self._best_default() != baseline:
                    raise FreeVPNError("VPN unexpectedly changed the default route")
                self.interface = Interface(index, source)
                return self.interface
            except Exception as exc:
                if isinstance(exc, NativePermissionError):
                    self.close()
                    raise
                detail = ""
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
    # One consent per discovery cycle; do not repeatedly prompt across relays.
    consent_requested = False
    def elevate_once(index, name):
        nonlocal consent_requested
        if consent_requested:
            raise NativePermissionError('Another relay would require another elevation', reason='UAC_REPEAT_SUPPRESSED')
        consent_requested = True
        return _elevated_route(index, name)
    for relay in directory()[:attempts]:
        client = factory(elevated_route=elevate_once) if factory is WindowsSSTP else factory()
        try:
            interface = client.connect(relay, timeout=connect_timeout)
            if probe(interface, "https://example.com/", timeout=12) != 200:
                raise FreeVPNError("Neutral HTTPS qualification failed")
            return client
        except Exception as exc:
            if isinstance(exc, NativePermissionError):
                client.close()
                raise
            failures.append(str(exc) if isinstance(exc, FreeVPNError) else type(exc).__name__)
            client.close()
            if getattr(client, "_owned", False):
                raise FreeVPNError("Previous VPN cleanup not confirmed") from None
    raise FreeVPNError("No free relay qualified: " + "; ".join(failures))
