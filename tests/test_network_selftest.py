import pytest
from importlib import import_module
from threading import Event

m = import_module("content_agent.network_selftest")
p = import_module("content_agent.transport_profile")

class NetworkFailure(RuntimeError):
    pass

class Response:
    def __init__(self, status): self.status = status
    def json(self): return {"data": {"label": "private"}}

@pytest.mark.parametrize("status,state", [(200,"AUTHENTICATED"),(401,"ACCESS_DENIED"),(403,"ACCESS_DENIED"),(429,"QUOTA_OR_LIMIT"),(503,"UPSTREAM")])
def test_direct_key_check(status,state):
    def raw(url,**kw):
        assert url == m.KEY_URL and kw["method"] == "GET"
        assert kw["openrouter_local_proxy"] is False
        assert "body" not in kw
        return Response(status)
    r = m.check_key(raw,"secret",NetworkFailure)
    assert r.state == state and r.http_status == status

def test_single_worker_and_no_secret_in_snapshot():
    entered, release, done = Event(),Event(),Event()
    calls = []
    def raw(url, **kw):
        calls.append(url); entered.set(); release.wait(3)
        return Response(403)
    from threading import Thread
    class Worker(Thread):
        def run(self):
            try: super().run()
            finally: done.set()
    c = m.DirectSelfTest(raw,NetworkFailure,thread=Worker)
    c.schedule("secret-one")
    assert entered.wait(3)
    c.schedule("secret-one")
    c.schedule("secret-two")
    release.set()
    assert done.wait(3)
    assert len(calls) == 1
    assert c.snapshot()["state"] == "NOT_TESTED"
    assert "secret" not in str(c.snapshot())

def test_qualified_external_profile_expires(monkeypatch):
    monkeypatch.setattr(p.time,"time",lambda:1000.)
    v={"Schema":2,"Enabled":1,"Port":40000,"Transport":"EXTERNAL_QUALIFIED","MaxRequestSeconds":120,"QualifiedUntilUtc":2000}
    x=p.parse_profile(v)
    assert x.approved and not x.managed
    assert x.supports(is_completion=True,timeout=120)
    assert not x.supports(is_completion=True,timeout=121)
    monkeypatch.setattr(p.time,"time",lambda:2001.)
    assert not x.supports(is_completion=True,timeout=120)
    assert not p.parse_profile(v).approved
