"""Isolated regression of the embedded client, no network/certificates."""
import ssl
from importlib import import_module
import pytest

g = import_module("content_agent" + ".https_gateway")
p = import_module("content_agent" + ".transport_profile")
a = import_module("content_agent" + ".adaptive_transport")


def profile(monkeypatch, **overrides):
    monkeypatch.setattr(p.time, "time", lambda: 1000)
    values = {"Schema": 3, "Enabled": 1, "Port": 443, "Transport": "HTTPS_GATEWAY",
              "MaxRequestSeconds": 120, "QualifiedUntilUtc": 2000,
              "GatewayUrl": "https://gateway.example.com",
              "GatewayClientCertificate": r"C:\Provisioned\client.pem",
              "GatewayClientKey": r"C:\Provisioned\client-key.pem"}
    values.update(overrides)
    return p.parse_profile(values)


class FakeContext:
    def __init__(self):
        self.client = None
    def load_cert_chain(self, cert, key, password=None):
        self.client = (cert, key)


class Reply:
    status = 200
    headers = {"Content-Type": "application/json"}
    def __init__(self, data=b'{"data":[{}]}'):
        self.data = data
        self.closed = False
        self.released = False
    def read(self, limit, decode_content=False):
        return self.data[:limit]
    def close(self):
        self.closed = True
    def release_conn(self):
        self.released = True
    def json(self):
        import json
        return json.loads(self.data)


class Manager:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.cleared = False
    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.reply
    def clear(self):
        self.cleared = True


def test_gateway_uses_distinct_tls_and_no_forwarding(monkeypatch):
    pf = profile(monkeypatch)
    reply = Reply()
    mgr = Manager(reply)
    def factory(url, **kwargs):
        assert url == pf.gateway_url
        assert kwargs["use_forwarding_for_https"] is False
        proxy, origin = kwargs["proxy_ssl_context"], kwargs["ssl_context"]
        assert proxy is not origin
        assert proxy.client == (pf.gateway_cert, pf.gateway_key)
        assert origin.client is None
        assert proxy.check_hostname and origin.check_hostname
        assert proxy.verify_mode == origin.verify_mode == ssl.CERT_REQUIRED
        return mgr
    result = g.fetch_via_gateway(pf, "https://openrouter.ai/api/v1/chat/completions",
        method="POST", body=b"{}", headers={"Authorization":"Bearer fixture",
        "Proxy-Authorization":"forbidden","Host":"wrong"}, timeout=120,
        _manager=factory, _context=FakeContext)
    assert result.status == 200
    assert len(mgr.calls) == 1
    _, kw = mgr.calls[0]
    assert kw["retries"] is False and kw["redirect"] is False
    assert kw["headers"]["Authorization"] == "Bearer fixture"
    assert "Proxy-Authorization" not in kw["headers"]
    assert "Host" not in kw["headers"]
    assert reply.closed and reply.released and mgr.cleared


@pytest.mark.parametrize("override", [
    {"GatewayUrl":"http://gateway.example.com"},
    {"GatewayUrl":"https://user:pass@gateway.example.com"},
    {"GatewayUrl":"https://gateway.example.com/redirect"},
    {"GatewayUrl":"https://127.0.0.1"},
    {"GatewayClientKey":"relative.pem"},
    {"QualifiedUntilUtc":999},
    {"Schema":2},
    {"Port":40000},
])
def test_invalid_gateway_profile(monkeypatch,override):
    assert not profile(monkeypatch,**override).approved


@pytest.mark.parametrize("url", ["https://example.com/api/v1/models",
    "https://openrouter.ai/api/v1/models?x=1", "https://openrouter.ai/api/v1/models#x",
    "https://openrouter.ai:443/api/v1/models"])
def test_no_arbitrary_destination(monkeypatch,url):
    pf=profile(monkeypatch)
    with pytest.raises(g.GatewayError):
        g.fetch_via_gateway(pf,url,_context=FakeContext)


def test_body_limit_and_no_retry(monkeypatch):
    pf=profile(monkeypatch)
    r=Reply(b"0123456789")
    m=Manager(r)
    with pytest.raises(g.GatewayError) as exc:
        g.fetch_via_gateway(pf,"https://openrouter.ai/api/v1/models",
            max_bytes=3,_manager=lambda *a,**kw:m,_context=FakeContext)
    assert exc.value.request_sent and len(m.calls)==1 and m.cleared


class NetworkFailure(RuntimeError): pass
class Unavailable(RuntimeError): pass


def test_direct_denial_does_not_use_gateway(monkeypatch):
    pf=profile(monkeypatch)
    calls=[]
    def direct(url,**kw):
        calls.append(url)
        r=Reply()
        r.status=403
        return r
    def forbidden(*args,**kw):
        pytest.fail("gateway must not be used on HTTP denial")
    c=a.AdaptiveTransport(direct,NetworkFailure,Unavailable,approved=lambda:True,
        profile=lambda:pf,gateway_fetch=forbidden)
    assert c.fetch(a.MODELS_URL,max_redirects=0,timeout=8).status==403
    assert len(calls)==2


def test_admitted_gateway_no_local_lifecycle(monkeypatch):
    pf=profile(monkeypatch)
    calls=[]
    def direct(url,**kw):
        raise NetworkFailure()
    class NoLocal:
        def ensure_ready(self):
            pytest.fail("gateway must not start local transport")
    def secure(pf2,url,**kw):
        assert pf2==pf
        assert not kw.get("openrouter_local_proxy")
        calls.append((url,kw.get("body")))
        if url.endswith("/key"):
            return Reply(b'{"data":{"label":"fixture"}}')
        return Reply()
    c=a.AdaptiveTransport(direct,NetworkFailure,Unavailable,approved=lambda:True,
        profile=lambda:pf,gateway_fetch=secure,lifecycle=NoLocal())
    result=c.fetch("https://openrouter.ai/api/v1/chat/completions",method="POST",
        max_redirects=0,timeout=120,body=b"{}",headers={"Authorization":"Bearer fixture"})
    assert result.status==200
    assert [v for v in calls if v[1] is not None]==[
        ("https://openrouter.ai/api/v1/chat/completions",b"{}")]
