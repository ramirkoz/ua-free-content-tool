"""Managed local transport lifecycle, independent of product Data.

Only an explicitly provisioned, signed client in verified local proxy mode may
be connected. Never change client mode, enroll a device, accept terms, elevate,
or disconnect a transport that other software could be using.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from threading import Lock

from .transport_profile import MANAGED_ENV, APPROVAL_ENV, machine_profile
PORT = 40000
_MUTEX = r"Global\UA_FREE_Adaptive_Local_Transport_v1"


@dataclass(frozen=True)
class Readiness:
    ready: bool
    reason: str


@contextmanager
def host_lock(timeout=3.0):
    """Windows kernel releases abandoned mutexes if a process crashes."""
    if os.name != "nt":
        raise RuntimeError("Windows transport management unavailable")
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.ReleaseMutex.argtypes = [wintypes.HANDLE]
    k.ReleaseMutex.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    h = k.CreateMutexW(None, False, _MUTEX)
    if not h:
        raise OSError("Transport coordination unavailable")
    acquired = False
    try:
        code = k.WaitForSingleObject(h, int(max(0, timeout) * 1000))
        acquired = code in (0, 0x80)
        if not acquired:
            raise TimeoutError("Transport coordination busy")
        yield
    finally:
        if acquired:
            k.ReleaseMutex(h)
        k.CloseHandle(h)


def local_mode(settings: str) -> bool:
    # Unknown or conflicting client output is deliberately not accepted.
    modes = re.findall(r"(?im)^\s*(?:\([^)\r\n]*\)\s*)?(?:Service\s+)?Mode\s*:\s*([^\r\n]+)\s*$", settings)
    return len(modes) == 1 and modes[0].strip() == "WarpProxy on port 40000"


def connection_state(status: str) -> str:
    rows = re.findall(r"(?im)^\s*Status update:\s*(Connected|Disconnected|Connecting)\s*$", status)
    return rows[0].lower() if len(rows) == 1 else "unknown"


def _port_ready():
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
            return True
    except OSError:
        return False


class WindowsWarpDriver:
    """Strict adapter; no shell, PATH discovery, mode changes or auto-enrollment."""
    def __init__(self):
        self._path = None

    def _trusted_cli(self):
        if os.name != "nt":
            return None
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Windows\CurrentVersion",
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            root = Path(winreg.QueryValueEx(key, "ProgramFilesDir")[0]).resolve()
        p = root / "Cloudflare" / "Cloudflare WARP" / "warp-cli.exe"
        if not p.is_file() or p.resolve() != p:
            return None
        # Get the system directory from the OS, not user-controlled PATH.
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        if not ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)):
            return None
        ps = Path(buf.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        literal = str(p).replace("'", "''")
        script = ("$s=Get-AuthenticodeSignature -LiteralPath '" + literal
                  + "'; if ($s.Status -eq 'Valid' -and $s.SignerCertificate.Subject "
                  + "-match '(?i)(^|,\\s*)CN=Cloudflare,? Inc\\.?(,|$)') "
                  + "{ [Console]::WriteLine('TRUSTED') }")
        output = self._run(ps, "-NoProfile", "-NonInteractive", "-Command", script)
        return p if output.strip() == "TRUSTED" else None

    @staticmethod
    def _run(path, *args):
        result = subprocess.run([str(path), *args], shell=False,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=5, text=True, errors="replace",
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode != 0:
            raise RuntimeError("Transport command failed")
        return result.stdout

    def inspect(self):
        self._path = self._trusted_cli()
        if self._path is None:
            return "untrusted", "unknown"
        settings = self._run(self._path, "settings")
        if not local_mode(settings):
            return "unverified_mode", "unknown"
        return "local_proxy", connection_state(self._run(self._path, "status"))

    def connect(self):
        # Re-verify immediately before the single allowed mutation.
        mode, state = self.inspect()
        if mode != "local_proxy" or state != "disconnected":
            return False
        self._run(self._path, "connect")
        return True


class TunnelLifecycle:
    def __init__(self, *, driver=None, lock=host_lock, ready=_port_ready,
                 approved=None, managed=None, clock=time.monotonic, sleep=time.sleep):
        self._driver = driver or WindowsWarpDriver()
        self._lock = lock
        self._ready = ready
        self._approved = approved or (lambda: machine_profile().approved)
        self._managed = managed or (lambda: machine_profile().managed)
        self._clock = clock
        self._sleep = sleep
        self._state_lock = Lock()
        self._last = Readiness(False, "NOT_REQUESTED")
        self._retry_at = 0.0

    def _record(self, ready, reason):
        self._last = Readiness(ready, reason)
        self._retry_at = self._clock() + (5 if ready else 60)
        return self._last

    def ensure_ready(self):
        with self._state_lock:
            if not self._approved():
                return self._record(False, "NOT_AUTHORIZED")
            if not self._managed():
                # Existing approved externally managed proxy: never mutate it.
                return self._record(self._ready(), "EXTERNAL_PROXY")
            if self._clock() < self._retry_at and not self._last.ready:
                return self._last
            try:
                with self._lock():
                    if not self._approved() or not self._managed():
                        return self._record(False, "AUTHORIZATION_CHANGED")
                    mode, state = self._driver.inspect()
                    if mode != "local_proxy":
                        return self._record(False, "LOCAL_MODE_NOT_VERIFIED")
                    if state == "connected":
                        return self._record(self._ready(), "CONNECTED")
                    if state == "disconnected":
                        if not self._driver.connect():
                            return self._record(False, "CONNECT_NOT_ADMITTED")
                    elif state != "connecting":
                        return self._record(False, "STATE_UNKNOWN")
                    deadline = self._clock() + 8
                    # Bounded readiness; a port is not proof of API health.
                    for _ in range(16):
                        if self._ready():
                            mode, state = self._driver.inspect()
                            return self._record(mode == "local_proxy" and state == "connected",
                                                "POST_CONNECT_CHECK")
                        if self._clock() >= deadline:
                            break
                        self._sleep(0.5)
                    return self._record(False, "PROXY_NOT_READY")
            except Exception:
                return self._record(False, "LIFECYCLE_UNAVAILABLE")

    def snapshot(self):
        last = self._last  # immutable snapshot; no wait on CLI/network operations
        return {"ready": last.ready, "reason": last.reason,
                "managed": self._managed(), "approved": self._approved()}
