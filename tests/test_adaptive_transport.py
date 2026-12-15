import pytest
from importlib import import_module
a = import_module("content_agent" + ".adaptive_transport")


class ConnectError(RuntimeError):
    pass


class Unavailable(RuntimeError):
    pass


class Reply:
    def __init__(self, status=200):
        self.status = status
    def json(self):
        return {"data": [{"id": "test"}]}


def build(direct, secure=200, approved=True):
    calls = []
    def raw(url, **kwargs):
        proxy = kwargs.get("openrouter_local_proxy", False)
        calls.append((url, proxy, kwargs.get("body"), kwargs.get("headers", {})))
        if url == a.MODELS_URL:
            result = secure if proxy else direct[0]
            if isinstance(result, Exception):
                raise result
            return Reply(result)
        return Reply()
    return a.AdaptiveTransport(raw, ConnectError, Unavailable, approved=lambda: approved), calls


URL = "https://openrouter.ai/api/v1/chat/completions"


def test_direct_no_secure_and_no_probe_key():
    c, calls = build([200])
    c.fetch(URL, max_redirects=0, body=b"payload", headers={"Authorization":"secret"})
    assert [(x[0], x[1]) for x in calls] == [(a.MODELS_URL, False), (URL, False)]
    assert calls[0][2] is None and "Authorization" not in calls[0][3]


def test_authorized_transport_only_for_network_failure():
    c, calls = build([ConnectError()])
    c.fetch(URL, max_redirects=0, body=b"payload")
    assert [(x[0], x[1]) for x in calls] == [(a.MODELS_URL, False), (a.MODELS_URL, True), (URL, True)]
    assert c.snapshot()["routes"]["openrouter"]["route"] == "SECURE"


@pytest.mark.parametrize("failure", [401, 403, 402, 429, 500, RuntimeError("TLS/unknown")])
def test_denial_or_unknown_never_switches(failure):
    c, calls = build([failure])
    c.fetch(URL, max_redirects=0, body=b"payload")
    assert not any(x[1] for x in calls)


def test_no_authorization_no_probe_or_switch():
    c, calls = build([ConnectError()], approved=False)
    c.fetch(URL, max_redirects=0)
    assert len(calls) == 1 and not calls[0][1]


def test_no_verified_route_no_payload():
    c, calls = build([ConnectError()], secure=403)
    with pytest.raises(Unavailable):
        c.fetch(URL, max_redirects=0, body=b"payload")
    assert len(calls) == 2 and all(x[2] is None for x in calls)


@pytest.mark.parametrize("url", ["https://other.example/api/v1/key", "https://openrouter.ai:443/api/v1/key", "https://openrouter.ai/api/v1/key?x=1", "http://openrouter.ai/api/v1/key"])
def test_scope(url):
    c, calls = build([ConnectError()])
    c.fetch(url, max_redirects=0)
    assert len(calls) == 1 and not calls[0][1]


def test_actual_request_exception_never_replayed():
    calls = []
    def raw(url, **kwargs):
        calls.append(url)
        if url == a.MODELS_URL:
            return Reply()
        raise TimeoutError("ambiguous send")
    c = a.AdaptiveTransport(raw, ConnectError, Unavailable, approved=lambda: True)
    with pytest.raises(TimeoutError):
        c.fetch(URL, max_redirects=0, body=b"payload")
    assert calls == [a.MODELS_URL, URL]


def test_redirects_ineligible():
    c, calls = build([ConnectError()])
    c.fetch(URL, max_redirects=1)
    assert len(calls) == 1 and not calls[0][1]


@pytest.mark.parametrize("kind", ["WARP_LOCAL", "EXTERNAL_LOCAL"])
@pytest.mark.parametrize("timeout", [8, 120])
def test_capability_gate_never_sends_paid_completion(kind, timeout):
    p = import_module("content_agent.transport_profile")
    c, calls = build([ConnectError()])
    c._profile = lambda: p.parse_profile({"Schema":1,"Enabled":1,"Port":40000,
                                          "Transport":kind})
    with pytest.raises(Unavailable, match="not qualified"):
        c.fetch(URL, method="POST", max_redirects=0, timeout=timeout, body=b"payload")
    assert len(calls) == 1
    assert calls[0][0] == a.MODELS_URL and not calls[0][1]
