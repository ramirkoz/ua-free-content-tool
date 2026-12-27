"""2.0.0-rc76: a rewrite that finds the VPN link dead brings the VPN back and is answered.

Only sockets, relays and the clock are faked; the path from the OpenRouter backend
through network.fetch_url to the VPN transport is the real one.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from content_agent import free_vpn_transport as native, network
from content_agent.free_vpn import RelayAdmissionError
from content_agent.i18n import tr
from content_agent.ui import main_window
from content_agent.v2.ai import openrouter_backend as ob, service
from content_agent.v2.ai.contracts import AIErrorKind, AITask
from test_rc61_safe_stability import _prepare_backend, _text_model

EDGE_REFUSAL = b'{"error":"Access denied by security policy."}'
ANSWER = json.dumps({
    "usage": {"prompt_tokens": 10, "completion_tokens": 1, "cost": 0.00001},
    "choices": [{"finish_reason": "stop", "message": {"content": "OK"}}],
}).encode()


class Link:
    def __init__(self) -> None:
        self.interface, self._owned = "vpn", True

    def close(self) -> None:
        self.interface, self._owned = None, False


@pytest.fixture
def vpn(monkeypatch):
    state = SimpleNamespace(now=0, alive=False, relays=True, refusal=EDGE_REFUSAL, sent=[], direct=[], connecting=[])

    def connect():
        state.connecting.append(network.free_vpn_connecting())
        if not state.relays:
            raise RelayAdmissionError(("attempt 1: CONNECT / RAS_809",))
        state.alive = True
        return Link()

    def send(_interface, url, **kwargs):
        if not state.alive:
            raise native.NativeRequestError("VPN_TLS openrouter.ai ip1:OSError", request_sent=False)
        state.sent.append(json.loads(kwargs["body"])["model"])
        return native.NativeResponse(200, {"content-type": "application/json"}, ANSWER, url)

    def direct(url, **_kwargs):
        state.direct.append(url)
        return network.HttpResponse(403, {"content-type": "application/json"}, state.refusal, url)

    transport = native.NativeVPNTransport(
        direct, enabled=lambda: True, connector=connect, fetch=send, clock=lambda: state.now)
    monkeypatch.setattr(network, "_native_vpn_transport", transport)
    monkeypatch.setattr(ob, "load_openrouter_api_key", lambda: "test-only")
    monkeypatch.delenv("UA_FREE_OPENROUTER_WARP", raising=False)
    yield state
    transport.close()


def _ask(backend):
    return backend.run("Supervisor status.", task=AITask.SUPERVISOR, max_output_tokens=96)


def test_request_after_a_drop_is_answered_over_a_new_link(monkeypatch, vpn) -> None:
    backend = _prepare_backend(monkeypatch)
    assert _ask(backend).text == "OK"
    vpn.alive = False
    assert _ask(backend).text == "OK"
    assert vpn.sent == ["one/model", "one/model"]  # the same model, each request sent once
    assert vpn.direct == []
    assert vpn.connecting == [True, True] and not network.free_vpn_connecting()


def test_vpn_that_is_not_back_yet_is_named_and_no_other_model_is_tried(monkeypatch, vpn) -> None:
    backend = _prepare_backend(monkeypatch)
    _ask(backend)
    vpn.alive = vpn.relays = False
    with pytest.raises(ob.OpenRouterError) as error:
        _ask(backend)
    text = "VPN для OpenRouter ще не підключився. Спробуйте ще раз за 90 с."
    assert (error.value.kind, str(error.value)) == ("vpn_down", text)
    assert tr(text, "en") == "The VPN for OpenRouter is not connected yet. Try again in 90 s."
    assert service._error_kind(error.value) is AIErrorKind.TEMPORARY
    assert len(vpn.direct) == 1
    vpn.now, vpn.relays = 90, True
    assert _ask(backend).text == "OK"


def test_refusal_by_the_api_itself_keeps_its_meaning(monkeypatch, vpn) -> None:
    backend = _prepare_backend(monkeypatch)
    vpn.relays, vpn.refusal = False, b'{"error":{"message":"Key is disabled","code":403}}'
    with pytest.raises(ob.OpenRouterError) as error:
        _ask(backend)
    assert error.value.kind == "access_denied"
    assert len(vpn.direct) == 1


def test_known_catalog_stays_in_use_while_the_vpn_is_down(monkeypatch, vpn, isolated_data) -> None:
    known = (_text_model("one/model"),)
    monkeypatch.setattr(ob, "_CATALOG", known)
    monkeypatch.setattr(ob, "_CATALOG_AT", 0.0)
    monkeypatch.setattr(ob, "_CATALOG_KEY", hashlib.sha256(b"test-only").hexdigest())
    vpn.relays = False
    assert ob.model_catalog() == known
    assert ob.recent_events()[-1]["kind"] == "vpn_down"


def test_running_operation_says_that_the_vpn_is_connecting(monkeypatch) -> None:
    window = main_window.MainWindow.__new__(main_window.MainWindow)
    shown: list[str] = []
    window.operation_running = True
    window.operation_started_at = datetime.now()
    window.operation_detail_var = SimpleNamespace(set=shown.append)
    window.root = SimpleNamespace(after=lambda _delay, _callback: "timer")
    for connecting in (True, False):
        monkeypatch.setattr(main_window, "free_vpn_connecting", lambda value=connecting: value)
        window._operation_tick()
    assert [text.split(". ", 1)[1] for text in shown] == ["VPN підключається, зачекайте.", "Не закривайте програму."]
    assert tr("Виконується 00:07. VPN підключається, зачекайте.", "en") == "Running 00:07. The VPN is connecting, please wait."
