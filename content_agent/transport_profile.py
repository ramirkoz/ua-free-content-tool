"""Read-only machine provisioning and conservative transport capabilities.

A signed installer/administrator owns HKLM configuration; applications never
write it, accept VPN terms, alter routing, or acquire privileges. An absent or
invalid profile is DIRECT only. No generic proxy capability is inferred from
an open port. Managed WARP is limited to metadata. Qualified external transport is optional.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from .https_gateway import valid_gateway_url, valid_credential_path
import os
import time

REGISTRY_PATH = r"SOFTWARE\UA FREE\AdaptiveNetwork"
APPROVAL_ENV = "UA_FREE_APPROVED_LOCAL_PROXY"
MANAGED_ENV = "UA_FREE_MANAGED_WARP"


@dataclass(frozen=True)
class TransportProfile:
    kind: str = "DIRECT"
    max_request_seconds: int = 0
    source: str = "default"
    reason: str = "NOT_PROVISIONED"
    qualified_until: int = 0
    gateway_url: str = field(default='', repr=False)
    gateway_cert: str = field(default='', repr=False)
    gateway_key: str = field(default='', repr=False)

    @property
    def approved(self) -> bool:
        return self.kind in {"WARP_LOCAL", "EXTERNAL_LOCAL", "EXTERNAL_QUALIFIED", "HTTPS_GATEWAY"}

    @property
    def managed(self) -> bool:
        return self.kind == "WARP_LOCAL"

    def supports(self, *, is_completion: bool, timeout: float) -> bool:
        if not self.approved or not 0 < timeout <= self.max_request_seconds:
            return False
        if self.kind in ("EXTERNAL_QUALIFIED", "HTTPS_GATEWAY"):
            return time.time() < self.qualified_until
        return not is_completion


def parse_profile(values: dict) -> TransportProfile:
    if (type(values.get("Schema")) is not int or values["Schema"] not in (1, 2, 3)
            or type(values.get("Enabled")) is not int or values["Enabled"] != 1
            or type(values.get("Port")) is not int):
        return TransportProfile(source="machine", reason="PROFILE_INVALID_OR_DISABLED")
    kind = values.get("Transport")
    if values["Port"] != (443 if kind == "HTTPS_GATEWAY" else 40000):
        return TransportProfile(source="machine", reason="PROFILE_PORT_INVALID")
    if kind == "HTTPS_GATEWAY":
        duration, until = values.get("MaxRequestSeconds"), values.get("QualifiedUntilUtc")
        now = time.time()
        endpoint = values.get("GatewayUrl")
        cert, key = values.get("GatewayClientCertificate"), values.get("GatewayClientKey")
        if (values["Schema"] != 3 or type(duration) is not int or not 30 <= duration <= 600
                or type(until) is not int or not now < until <= now + 30 * 86400
                or not valid_gateway_url(endpoint) or not valid_credential_path(cert)
                or not valid_credential_path(key) or cert == key):
            return TransportProfile(source="machine", reason="GATEWAY_NOT_QUALIFIED")
        return TransportProfile(kind, duration, "machine", "ADMIN_QUALIFIED", until,
                                endpoint, cert, key)
    if kind == "EXTERNAL_QUALIFIED":
        duration = values.get("MaxRequestSeconds")
        until = values.get("QualifiedUntilUtc")
        now = time.time()
        # Only a privileged deployment profile can assert measured capability.
        # This is administrator evidence, not a claim that the app tested it.
        if (values["Schema"] != 2 or type(duration) is not int
                or not 30 <= duration <= 600 or type(until) is not int
                or not now < until <= now + 30 * 86400):
            return TransportProfile(source="machine", reason="QUALIFICATION_INVALID_OR_EXPIRED")
        return TransportProfile(kind, duration, "machine", "ADMIN_QUALIFIED", until)
    if values["Schema"] != 1 or kind not in ("WARP_LOCAL", "EXTERNAL_LOCAL"):
        return TransportProfile(source="machine", reason="PROFILE_TRANSPORT_UNSUPPORTED")
    return TransportProfile(kind, 10, "machine", "METADATA_ONLY")


def _read_machine_values():
    if os.name != "nt":
        return None
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REGISTRY_PATH,
                            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            values = {}
            for name in ("Schema", "Enabled", "Port", "Transport"):
                try:
                    value, kind = winreg.QueryValueEx(key, name)
                    required = winreg.REG_SZ if name == "Transport" else winreg.REG_DWORD
                    if kind != required:
                        return {}
                    values[name] = value
                except OSError:
                    return {}
            if values["Transport"] in ("EXTERNAL_QUALIFIED", "HTTPS_GATEWAY"):
                for name in ("MaxRequestSeconds", "QualifiedUntilUtc"):
                    try:
                        value, kind = winreg.QueryValueEx(key, name)
                        if kind != winreg.REG_DWORD:
                            return {}
                        values[name] = value
                    except OSError:
                        return {}
            if values["Transport"] == "HTTPS_GATEWAY":
                for name in ("GatewayUrl", "GatewayClientCertificate", "GatewayClientKey"):
                    try:
                        value, kind = winreg.QueryValueEx(key, name)
                        if kind != winreg.REG_SZ:
                            return {}
                        values[name] = value
                    except OSError:
                        return {}
            return values
    except FileNotFoundError:
        return None
    except OSError:
        return {}


def machine_profile() -> TransportProfile:
    values = _read_machine_values()
    if values is not None:
        # An explicit machine profile (including disabled or malformed)
        # takes precedence over legacy per-process flags.
        return parse_profile(values)
    if os.environ.get(APPROVAL_ENV) == "1":
        kind = "WARP_LOCAL" if os.environ.get(MANAGED_ENV) == "1" else "EXTERNAL_LOCAL"
        return TransportProfile(kind, 10, "legacy_env", "METADATA_ONLY")
    return TransportProfile()


def transport_snapshot() -> dict:
    p = machine_profile()
    return {"kind": p.kind, "source": p.source, "reason": p.reason,
            "max_request_seconds": p.max_request_seconds,
            "paid_completion_qualified": p.supports(is_completion=True, timeout=30),
            "qualification_source": "administrator" if p.kind in ("EXTERNAL_QUALIFIED", "HTTPS_GATEWAY") else "none",
            "qualified_until_utc": p.qualified_until or None}
