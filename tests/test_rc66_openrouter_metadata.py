import json
from types import SimpleNamespace
import pytest
from content_agent.network import HttpResponse, NetworkError
from content_agent.v2.ai import openrouter_backend as ob
from content_agent.v2.ai.settings import AIBackendSettings

@pytest.fixture
def setup(monkeypatch, isolated_data):
    monkeypatch.setattr(ob, '_CATALOG', ())
    monkeypatch.setattr(ob, '_CATALOG_AT', 0.)
    monkeypatch.setattr(ob, '_CATALOG_KEY', '')
    monkeypatch.setattr(ob, '_DIRECT_KEY', '')
    monkeypatch.setattr(ob, '_DIRECT_UNTIL', 0.)
    monkeypatch.setattr(ob, '_DIRECT_ERROR', None)
    monkeypatch.setattr(ob, 'load_openrouter_api_key', lambda: 'fake-test-key')
    return isolated_data

def reply(url, data=None, status=200, html=False):
    return HttpResponse(status, {'content-type': 'text/html' if html else 'application/json'}, b'<html>private-test-marker</html>' if html else json.dumps(data).encode(), url)

def models():
    return {'data':[{'id':'mistralai/mistral-nemo','name':'Mistral Nemo','context_length':128000,'pricing':{'prompt':'0.0000001','completion':'0.0000002'}}]}

def test_clean_install_authenticated_catalog(monkeypatch, setup):
    calls=[]
    def fetch(url, **kw):
        calls.append((url,kw)); return reply(url, models())
    monkeypatch.setattr(ob,'fetch_url',fetch)
    assert ob.model_catalog()[0].id == 'mistralai/mistral-nemo'
    assert calls[0][1]['headers']['Authorization']=='Bearer fake-test-key'
    assert calls[0][1]['max_redirects']==0
    assert len(calls)==1
    assert ob.model_catalog()[0].id == 'mistralai/mistral-nemo'
    assert len(calls)==1
    assert ob._load_disk_catalog()
    assert 'fake-test-key' not in ob._catalog_cache_path().read_text()
    assert ob.recent_events()[-1]['task']=='catalog'

@pytest.mark.parametrize('status,kind',[(401,'auth'),(403,'access_denied'),(429,'quota')])
def test_catalog_denial_not_hidden_by_cache(monkeypatch,setup,status,kind):
    monkeypatch.setattr(ob,'fetch_url',lambda url,**kw:reply(url,models()))
    ob.model_catalog()
    monkeypatch.setattr(ob,'_CATALOG_AT',0.)
    monkeypatch.setattr(ob,'fetch_url',lambda url,**kw:reply(url,status=status,html=True))
    with pytest.raises(ob.OpenRouterError) as exc: ob.model_catalog()
    assert exc.value.kind==kind
    assert f'HTTP {status}' in str(exc.value)
    assert 'private-test-marker' not in str(exc.value)
    assert ob.recent_events()[-1]['kind']==kind
    assert not ob._CATALOG

def test_manual_probe_distinguishes_valid_key_and_catalog_denial(monkeypatch,setup):
    calls=[]
    def fetch(url,**kw):
        calls.append(url)
        assert kw['headers']['Authorization']=='Bearer fake-test-key'
        if url.endswith('/chat/completions'):
            body=json.loads(kw['body'])
            assert body['messages'][0]['content']=='Reply with exactly OK.'
            assert body['provider']['data_collection']=='deny'
            assert body['provider']['allow_fallbacks'] is False
        return reply(url,{'data':{'label':'private-test-marker'}}) if url.endswith('/key') else reply(url,status=403,html=True)
    monkeypatch.setattr(ob,'fetch_url',fetch)
    backend=ob.OpenRouterBackend(AIBackendSettings(active_backend='openrouter'))
    with pytest.raises(ob.OpenRouterError) as exc: backend.probe()
    assert 'HTTP 403' in str(exc.value)
    assert exc.value.kind=='access_denied'
    assert [u.rsplit('/',1)[-1] for u in calls]==['key','models','key','completions']
    assert [(x['task'],x['outcome']) for x in ob.recent_events()]==[('key_check','ok'),('catalog','failed'),('key_check','ok'),('generation_probe','failed')]
    from content_agent.v2.ai.contracts import AITask
    with pytest.raises(ob.OpenRouterError) as stopped:
        backend.run('Private article must not be sent',task=AITask.REWRITE)
    assert stopped.value.kind=='access_denied'
    assert len(calls)==4
    assert 'private-test-marker' not in str(ob.recent_events())

def test_key_rejection_stops_before_catalog(monkeypatch,setup):
    calls=[]
    def fetch(url,**kw): calls.append(url); return reply(url,status=401,html=True)
    monkeypatch.setattr(ob,'fetch_url',fetch)
    with pytest.raises(ob.OpenRouterError) as exc: ob.OpenRouterBackend(AIBackendSettings()).probe()
    assert exc.value.kind=='auth' and len(calls)==1
    assert calls[0].endswith('/key')

def test_manual_probe_end_to_end(monkeypatch,setup):
    calls=[]
    def fetch(url,**kw):
        calls.append(url)
        assert kw['headers']['Authorization']=='Bearer fake-test-key'
        if url.endswith('/key'):return reply(url,{'data':{}})
        if url.endswith('/models'):return reply(url,models())
        assert url.endswith('/chat/completions')
        return reply(url,{'model':'mistralai/mistral-nemo','choices':[{'message':{'content':'OK'},'finish_reason':'stop'}],'usage':{'prompt_tokens':4,'completion_tokens':1,'cost':0.000001}})
    monkeypatch.setattr(ob,'fetch_url',fetch)
    monkeypatch.setattr(ob,'record_usage',lambda event:None)
    backend=ob.OpenRouterBackend(AIBackendSettings(active_backend='openrouter'))
    monkeypatch.setattr(backend,'_ensure_budget',lambda:None)
    assert 'генерація підтверджені' in backend.probe()
    assert len(calls)==3

def test_transient_error_reuses_last_catalog_but_manual_check_reports_failure(monkeypatch,setup):
    monkeypatch.setattr(ob,'fetch_url',lambda url,**kw:reply(url,models()))
    first=ob.model_catalog()
    monkeypatch.setattr(ob,'_CATALOG_AT',0.)
    def fail(*args,**kwargs):raise NetworkError('private-test-marker')
    monkeypatch.setattr(ob,'fetch_url',fail)
    assert ob.model_catalog()==first
    assert ob.recent_events()[-1]['outcome']=='cached'
    with pytest.raises(ob.OpenRouterError) as exc: ob.model_catalog(force=True)
    assert exc.value.kind=='network'
    assert 'private-test-marker' not in str(exc.value)

def test_key_change_refreshes_memory_catalog(monkeypatch,setup):
    calls=[]
    def fetch(url,**kw): calls.append(kw['headers']['Authorization']); return reply(url,models())
    monkeypatch.setattr(ob,'fetch_url',fetch)
    ob.model_catalog()
    monkeypatch.setattr(ob,'load_openrouter_api_key',lambda:'another-test-key')
    ob.model_catalog()
    assert calls==['Bearer fake-test-key','Bearer another-test-key']
