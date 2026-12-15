"""Regression for the actual V2 supervisor, not its unused base run_once."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from content_agent.v2.supervisor import resilient_runtime as runtime


@pytest.mark.parametrize("backend,expected", [
    ("openrouter", "fixture-key"),
    ("router", ""),
    ("agent", ""),
])
def test_active_backend_network_health(monkeypatch, backend, expected):
    schedule = Mock()
    key = Mock(return_value="fixture-key")
    monkeypatch.setattr(runtime, "load_backend_settings",
                        lambda: SimpleNamespace(active_backend=backend))
    monkeypatch.setattr(runtime, "load_openrouter_api_key", key)
    monkeypatch.setattr(runtime, "schedule_network_selftest", schedule)
    supervisor = runtime.ResilientSupervisorRuntime.__new__(runtime.ResilientSupervisorRuntime)
    supervisor._schedule_active_network_check()
    schedule.assert_called_once_with(expected)
    assert key.call_count == int(backend == "openrouter")


def test_actual_run_once_schedules_before_collecting(monkeypatch):
    supervisor = runtime.ResilientSupervisorRuntime.__new__(runtime.ResilientSupervisorRuntime)
    supervisor._schedule_active_network_check = Mock()
    class StopCollection(Exception):
        pass
    def collect(*args, **kwargs):
        supervisor._schedule_active_network_check.assert_called_once_with()
        raise StopCollection()
    supervisor.window = supervisor.database = None
    supervisor.version = "fixture"
    monkeypatch.setattr(runtime, "collect_status", collect)
    with pytest.raises(StopCollection):
        supervisor.run_once()
