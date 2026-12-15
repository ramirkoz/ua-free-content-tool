"""Read-only machine provisioning and conservative transport capabilities.

A signed installer/administrator owns HKLM configuration; applications never
write it, accept VPN terms, alter routing, or acquire privileges. An absent or
invalid profile is DIRECT only. No generic proxy capability is inferred from
an open port. Managed WARP is limited to metadata in this candidate.
"""
from __future__ import annotations

from dataclasses import dataclass
import os

REGISTRY_PATH = r"SOFTWARE\UA FREE\AdaptiveNetwork"
APPROVAL_ENV = "UA_FREE_APPROVED_LOCAL_PROXY"
MANAGED_ENV = "UA_FREE_MANAGED_WARP"


@dataclass(frozen=True)
class TransportProfile:
    kind: str = "DIRECT"
    max_request_seconds: int = 0
    source: str = "default"
    reason: str = "NOT_PROVISIONED"

    @property
    def approved(self) -> bool:
        return self.kind in {"WARP_LOCAL", "EXTERNAL_LOCAL"}

    @property
    def managed(self) -> bool:
        return self.kind == "WARP_LOCAL"

    def supports(self, *, is_completion: bool, timeout: float) -> bool:
        # No live qualification of a long-running transport yet. Do not
        # submit paid completions via the 10-second WARP/unknown route.
        return (self.approved and not is_completion
                and 0 < timeout <= self.max_request_seconds)


def parse_profile(values: dict) -> TransportProfile:
    if (type(values.get("Schema")) is not int or values["Schema"] != 1
            or type(values.get("Enabled")) is not int or values["Enabled"] != 1
            or type(values.get("Port")) is not int or values["Port"] != 40000):
        return TransportProfile(source="machine", reason="PROFILE_INVALID_OR_DISABLED")
    kind = values.get("Transport")
    if kind not in ("WARP_LOCAL", "EXTERNAL_LOCAL"):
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
            "paid_completion_qualified": False}
