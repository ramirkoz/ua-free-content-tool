from __future__ import annotations
import json
import threading
import time
from types import SimpleNamespace

import pytest
from content_agent import ai_router as router
from content_agent.v2.ai import service
from content_agent.v2.ai.settings import AIBackendSettings


def test_status_never_waits_for_active_router_execution(monkeypatch):
    """Regression: UI polling while Gemini owns the execution lock."""
    monkeypatch.setattr(service, 'load_backend_settings', lambda: AIBackendSettings())
    monkeypatch.setattr(service.OpenRouterBackend, 'configured', lambda self: False)
    monkeypatch.setattr(router, 'provider_health_rows', lambda: [{'configured': True, 'available_slots': 1, 'last_outcome': 'running'}])
    monkeypatch.setattr(service, 'recent_events', lambda _limit: [])
    from content_agent.v2.ai import usage
    monkeypatch.setattr(usage, 'usage_summary', lambda **kw: {})
    done = threading.Event()
    results = []
    def read():
        results.append(service.backend_status())
        done.set()
    with service._ROUTER_EXECUTION_LOCK:
        t = threading.Thread(target=read, daemon=True)
        t.start()
        completed_while_locked = done.wait(1)
    t.join(2)
    assert completed_while_locked, 'status waited for the AI execution lock'
    assert results[0]['router']['available_providers'] == 1


def test_status_read_only_and_no_codex_process(monkeypatch):
    monkeypatch.setattr(router, 'load_provider_secrets', lambda: router.AIProviderSecrets(gemini_api_key='test', codex_enabled=True))
    monkeypatch.setattr(router, 'load_router_state', lambda: router.AIRouterState())
    def forbidden(*args, **kwargs):
        pytest.fail('passive status attempted state mutation or live probe')
    monkeypatch.setattr(router, '_normalize_state', forbidden)
    monkeypatch.setattr(router, 'save_router_state', forbidden)
    monkeypatch.setattr(router, 'inspect_codex_cached', forbidden)
    monkeypatch.setattr(router, 'peek_codex_status_cache', lambda: None)
    rows = router.provider_health_rows()
    assert next(r for r in rows if r['provider'] == 'gemini')['configured']
    assert not next(r for r in rows if r['provider'] == 'codex')['configured']
    assert router.router_overview_cached()


def test_previous_process_running_is_interrupted_not_live(monkeypatch, tmp_path):
    p = tmp_path / 'router.json'
    monkeypatch.setattr(router, '_state_path', lambda: p)
    monkeypatch.setattr(router, '_ROUTER_PROCESS_STARTED_AT', 100.0)
    slots = [slot for slot in router.MODEL_SLOTS if slot.provider in ('gemini','nvidia')]
    old, new = map(router._slot_key, slots[:2])
    original = json.dumps({'model_health': {old: {'outcome': 'running', 'last_attempt_at': 99}, new: {'outcome': 'running', 'last_attempt_at': 101}}})
    p.write_text(original)
    state = router.load_router_state()
    assert state.model_health[old]['outcome'] == 'interrupted'
    assert state.model_health[new]['outcome'] == 'running'
    assert p.read_text() == original


def test_nonmodal_async_completion_failure_keeps_error_visible(monkeypatch):
    from content_agent.ui.main_window import MainWindow
    statuses, finished = [], []
    w = SimpleNamespace(set_status=statuses.append, _finish_operation=lambda detail, **kw: finished.append((detail,kw)))
    w._show_error = lambda error: pytest.fail('modal dialog opened')
    def fail(_):
        raise RuntimeError('save failed')
    MainWindow._async_success(w, None, fail, modal_errors=False)
    assert statuses[-1] == 'Помилка: save failed'
    assert finished[-1] == ('save failed', {'error': True})


def test_nonmodal_provider_error_keeps_operation_detail():
    from content_agent.ui.main_window import MainWindow
    statuses, finished = [], []
    w = SimpleNamespace(_operation_is_active=lambda _: True, set_status=statuses.append, _finish_operation=lambda detail, **kw: finished.append((detail,kw)))
    w._show_error = lambda error: pytest.fail('modal dialog opened')
    MainWindow._async_error_for_operation(w, 1, RuntimeError('HTTP 403'), modal=False)
    assert statuses[-1] == 'Помилка: HTTP 403'
    assert finished[-1] == ('HTTP 403', {'error': True})


def test_active_rewrite_and_probe_do_not_request_modal_errors():
    import inspect
    from content_agent.ui.v1_3_window import MainWindow as RewriteWindow
    from content_agent.v2.ui.window import MainWindow as V2Window
    from content_agent.main import MainWindow
    assert RewriteWindow in MainWindow.__mro__
    for fn in (RewriteWindow.rewrite_current, V2Window.test_v2_openrouter):
        source = inspect.getsource(fn)
        assert 'modal_errors=False' in source and 'modal_timeout=False' in source


def test_tk_event_loop_remains_responsive_during_active_router(monkeypatch):
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip('Tk display unavailable')
    root.withdraw()
    monkeypatch.setattr(service, 'load_backend_settings', lambda: AIBackendSettings())
    monkeypatch.setattr(service.OpenRouterBackend, 'configured', lambda self: False)
    monkeypatch.setattr(router, 'provider_health_rows', lambda: [])
    monkeypatch.setattr(service, 'recent_events', lambda _limit: [])
    from content_agent.v2.ai import usage
    monkeypatch.setattr(usage, 'usage_summary', lambda **kw: {})
    held, release = threading.Event(), threading.Event()
    def generation():
        with service._ROUTER_EXECUTION_LOCK:
            held.set()
            release.wait(3)
    t = threading.Thread(target=generation, daemon=True)
    t.start(); assert held.wait(1)
    observed = []
    def poll():
        service.backend_status('router')
        observed.append(not release.is_set() and t.is_alive())
        root.after(1, root.quit)
    # The old code stalls until the 3-second worker timeout. A genuinely active
    # execution must still be running when the GUI finishes its status refresh.
    root.after(1,poll)
    root.after(4000,root.quit)
    try:
        root.mainloop()
        assert observed == [True]
    finally:
        release.set(); t.join(2); root.destroy()
