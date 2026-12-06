import pytest
from content_agent import network as n
from content_agent.v2.ai import openrouter_backend as o

class Response:
    status=200
    def getheaders(self):return [('Content-Type','application/json')]
    def read(self,*a):return b'{"data":{}}'
    def close(self):pass

@pytest.mark.parametrize('path', ['key','models','chat/completions'])
def test_proxy_only_official_host(monkeypatch,path):
    calls=[]
    class Conn:
        def __init__(self,host,port,**kwargs):
            calls.append(('socket',host,port));assert kwargs['context'] is n._TLS_CONTEXT
        def set_tunnel(self,host,port):calls.append(('tunnel',host,port))
        def connect(self):calls.append(('connect',))
        def request(self,method,path,body,headers):calls.append(('request',path,headers['Host'],headers['Authorization']))
        def getresponse(self):return Response()
        def close(self):calls.append(('close',))
    monkeypatch.setattr(n.http.client,'HTTPSConnection',Conn)
    monkeypatch.setattr(n,'_resolve_with_timeout',lambda *a: pytest.fail('direct DNS invoked'))
    r=n.fetch_url('https://openrouter.ai/api/v1/'+path,headers={'Authorization':'Bearer fake-key'},max_redirects=0,openrouter_local_proxy=True)
    assert r.status==200
    assert calls[:3]==[('socket','127.0.0.1',40000),('tunnel','openrouter.ai',443),('connect',)]
    assert calls[3]==('request','/api/v1/'+path,'openrouter.ai','Bearer fake-key')
    assert n.network_resource_stats()['active_connections']==0

@pytest.mark.parametrize('url', ['https://example.com/api/v1/key','http://openrouter.ai/api/v1/key','https://openrouter.ai:443/api/v1/key','https://openrouter.ai/api/v1/key?token=foo','https://openrouter.ai/api/v1/other','https://user@openrouter.ai/api/v1/key'])
def test_proxy_rejects_nonallowlisted(url):
    with pytest.raises(n.NetworkError):n.fetch_url(url,max_redirects=0,openrouter_local_proxy=True)

def test_no_fallback(monkeypatch):
    class Conn:
        def __init__(self,*a,**k):pass
        def set_tunnel(self,*a):pass
        def connect(self):raise OSError('unavailable')
        def close(self):pass
    monkeypatch.setattr(n.http.client,'HTTPSConnection',Conn)
    monkeypatch.setattr(n,'_resolve_with_timeout',lambda *a:pytest.fail('direct fallback'))
    with pytest.raises(n.NetworkError,match='no direct fallback'):n.fetch_url('https://openrouter.ai/api/v1/key',max_redirects=0,openrouter_local_proxy=True)

def test_opt_in(monkeypatch):
    calls=[]
    monkeypatch.setattr(o,'fetch_url',lambda url,**kw:calls.append(kw))
    monkeypatch.delenv('UA_FREE_OPENROUTER_WARP',raising=False)
    o._openrouter_fetch('x');assert calls[-1]=={}
    monkeypatch.setenv('UA_FREE_OPENROUTER_WARP','1');o._openrouter_fetch('x');assert calls[-1]=={'openrouter_local_proxy':True}

def test_denial_message_redacted():
    response=n.HttpResponse(403,{},b'{"error":"Access denied by security policy.","other":"secret"}','')
    assert o._security_policy_suffix(response)==' [Access denied by security policy.]'
    response=n.HttpResponse(403,{},b'{"error":"secret"}','')
    assert o._security_policy_suffix(response)==''
