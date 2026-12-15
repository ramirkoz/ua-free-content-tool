from importlib import import_module
import pytest

p = import_module("content_agent.transport_profile")


def profile(kind="WARP_LOCAL"):
    return {"Schema": 1, "Enabled": 1, "Port": 40000, "Transport": kind}


@pytest.mark.parametrize("kind", ["WARP_LOCAL", "EXTERNAL_LOCAL"])
def test_metadata_only_capability(kind):
    x = p.parse_profile(profile(kind))
    assert x.approved
    assert x.managed == (kind == "WARP_LOCAL")
    assert x.supports(is_completion=False, timeout=8)
    assert not x.supports(is_completion=False, timeout=11)
    assert not x.supports(is_completion=True, timeout=8)
    assert not x.supports(is_completion=True, timeout=120)


@pytest.mark.parametrize("change", [{"Schema": True}, {"Enabled": 0},
    {"Port": 12345}, {"Transport": "GLOBAL_VPN"}, {"Schema": 2}])
def test_invalid_machine_profile_fails_closed(change):
    v = profile()
    v.update(change)
    assert not p.parse_profile(v).approved


def test_machine_disable_overrides_legacy_flags(monkeypatch):
    monkeypatch.setattr(p, "_read_machine_values", lambda: {})
    monkeypatch.setenv(p.APPROVAL_ENV, "1")
    monkeypatch.setenv(p.MANAGED_ENV, "1")
    assert not p.machine_profile().approved


def test_independent_app_reads_machine_profile_without_env(monkeypatch):
    monkeypatch.setattr(p, "_read_machine_values", lambda: profile())
    monkeypatch.delenv(p.APPROVAL_ENV, raising=False)
    monkeypatch.delenv(p.MANAGED_ENV, raising=False)
    assert p.machine_profile().managed
    assert p.transport_snapshot()["source"] == "machine"


def test_no_provisioning_direct(monkeypatch):
    monkeypatch.setattr(p, "_read_machine_values", lambda: None)
    monkeypatch.delenv(p.APPROVAL_ENV, raising=False)
    assert not p.machine_profile().approved
