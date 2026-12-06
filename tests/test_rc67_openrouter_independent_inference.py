import json,pytest
from content_agent.v2.ai import openrouter_backend as ob
from content_agent.v2.ai.settings import AIBackendSettings
from content_agent.network import HttpResponse
from content_agent.v2.ai.contracts import AITask
from content_agent.v2.supervisor.diagnostics import detect_incidents
@pytest.fixture
def setup(monkeypatch,tmp_path):
 import content_agent.v2.ai.usage as usage
 monkeypatch.setattr(ob,'data_dir',lambda:tmp_path);monkeypatch.setattr(usage,'data_dir',lambda:tmp_path)
 for k,v in {'_CATALOG':(),'_CATALOG_AT':0.,'_CATALOG_KEY':'','_DIRECT_KEY':'','_DIRECT_UNTIL':0.,'_DIRECT_ERROR':None,'_DEAD_MODELS':None}.items():monkeypatch.setattr(ob,k,v)
 monkeypatch.setattr(ob,'load_openrouter_api_key',lambda:'test-key')
 return ob.OpenRouterBackend(AIBackendSettings(active_backend='openrouter',openrouter_monthly_budget_usd=20))
def mock(monkeypatch,key=200,catalog=403,probe=200,actual=200):
 calls=[]
 def fetch(url,**kw):
  ep=url.rsplit('/',1)[-1];body=json.loads(kw['body']) if kw.get('body') else None;calls.append((ep,body));assert kw['headers']['Authorization']=='Bearer test-key'
  if ep=='models':status=catalog;data={'data':[{'id':'openai/gpt-oss-120b','name':'GPT OSS 120B','context_length':131072,'pricing':{'prompt':'0.00000003','completion':'0.00000015'}}]}
  elif ep=='key':status=key;data={'data':{}}
  else:
   isprobe=body['messages'][0]['content']=='Reply with exactly OK.';status=probe if isprobe else actual;data={'model':'openai/gpt-oss-120b','choices':[{'message':{'content':'OK' if isprobe else 'Результат'},'finish_reason':'stop'}],'usage':{'prompt_tokens':4,'completion_tokens':1,'cost':0.000001}}
  return HttpResponse(status,{'content-type':'application/json'},json.dumps(data).encode(),url)
 monkeypatch.setattr(ob,'fetch_url',fetch);return calls
def test_rewrite(setup,monkeypatch):
 c=mock(monkeypatch);seen=[];assert setup.run('рерайт',task=AITask.REWRITE,validator=seen.append).text=='Результат';assert seen==['Результат'];assert [x[0] for x in c]==['models','key','completions','completions']
 for _,b in c[2:]:assert b['provider']['data_collection']=='deny' and b['provider']['max_price']=={'prompt':.15,'completion':.60} and not b['provider']['allow_fallbacks']
 assert setup.run('другий рерайт',task=AITask.REWRITE).text=='Результат';assert len(c)==5;assert ob.usage_summary(backend='openrouter')['today_requests']==3
@pytest.mark.parametrize('status',[401,403,429])
@pytest.mark.parametrize('stage,n',[('key',2),('probe',3),('actual',4)])
def test_denied(setup,monkeypatch,status,stage,n):
 c=mock(monkeypatch,**{stage:status})
 for _ in range(2):
  with pytest.raises(ob.OpenRouterError):setup.run('рерайт',task=AITask.REWRITE)
 assert len(c)==n
@pytest.mark.parametrize('status',[401,429])
def test_catalog_denied(setup,monkeypatch,status):
 c=mock(monkeypatch,catalog=status)
 with pytest.raises(ob.OpenRouterError):setup.run('рерайт',task=AITask.REWRITE)
 assert len(c)==1
def test_normal(setup,monkeypatch):
 c=mock(monkeypatch,catalog=200);assert setup.run('рерайт',task=AITask.REWRITE).text=='Результат';assert [x[0] for x in c]==['models','completions'];assert 'max_price' not in c[-1][1]['provider']
def test_probe(setup,monkeypatch):
 c=mock(monkeypatch);assert 'Обмежений режим' in setup.probe();assert all(b is None or b['messages'][0]['content']=='Reply with exactly OK.' for _,b in c)
def test_qa(setup,monkeypatch):
 c=mock(monkeypatch)
 def reject(_):raise ValueError('invalid')
 with pytest.raises(ob.OpenRouterError):setup.run('рерайт',task=AITask.REWRITE,validator=reject)
 assert len(c)==4
def test_budget(setup,monkeypatch):
 c=mock(monkeypatch);monkeypatch.setattr(ob,'usage_summary',lambda **kw:{'month_cost':20})
 with pytest.raises(ob.OpenRouterError):setup.run('рерайт',task=AITask.REWRITE)
 assert not c
@pytest.mark.parametrize('probe,expected',[(200,'OPENROUTER_CATALOG_DEGRADED'),(403,'OPENROUTER_ACCESS_DENIED')])
def test_telemetry(setup,monkeypatch,probe,expected):
 mock(monkeypatch,probe=probe)
 try:setup.run('рерайт',task=AITask.REWRITE)
 except ob.OpenRouterError:pass
 status={'ai':{'active_backend':'openrouter','openrouter_configured':True,'openrouter_recent_events':ob.recent_events()},'database':{'ok':True}}
 assert expected in {x['code'] for x in detect_incidents(status)}
