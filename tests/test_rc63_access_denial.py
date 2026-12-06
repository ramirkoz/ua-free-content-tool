from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
import pytest
from content_agent import global_duplicates_v1_2_2_rc7 as dup
from content_agent.v2.ai import openrouter_backend as ob, service
from content_agent.v2.ai.contracts import AIErrorKind, AITask
from content_agent.v2.ai.settings import AIBackendSettings
from content_agent.v2.supervisor import analyzer
from content_agent.network import HttpResponse
from test_v1_2_rc7_duplicate_search import _group
from test_rc61_safe_stability import _prepare_backend


def groups():
    return [_group(1, 'Пожежа на складі у Києві', 'Рятувальники локалізували пожежу на складі в Києві.'),
            _group(2, 'У Києві пожежа на складі', 'Рятувальники локалізували пожежу на складі в Києві.')]

@pytest.mark.parametrize('kind', [AIErrorKind.ACCESS_DENIED, AIErrorKind.AUTH, AIErrorKind.BUDGET, AIErrorKind.QUOTA, AIErrorKind.CONFIGURATION])
def test_v2_terminal_failure_keeps_manual_candidates(monkeypatch, kind):
    attempts = []
    def deny(*a, **k):
        attempts.append(1)
        raise service.AIServiceError('denied', kind=kind)
    monkeypatch.setattr(dup, 'run_ai', deny)
    monkeypatch.setattr(dup, '_build_ai_batches', lambda *a: [groups()] * 6)
    result = dup.find_global_duplicate_clusters(groups())
    assert attempts == [1]
    assert any(set(c.group_ids) == {1,2} and c.confidence < 90 for c in result)
    assert 'ручне підтвердження' in dup.last_duplicate_search_label()


def test_403_in_real_service_path_keeps_candidates(monkeypatch):
    backend = _prepare_backend(monkeypatch)
    monkeypatch.setattr(ob, 'load_openrouter_api_key', lambda: 'test-only')
    attempts = []
    def deny(url, **kwargs):
        attempts.append(kwargs)
        return HttpResponse(403, {'content-type':'application/json'}, b'{"error":{"message":"Access denied by security policy."}}', url)
    monkeypatch.setattr(ob, 'fetch_url', deny)
    monkeypatch.setattr(service, 'load_backend_settings', lambda: AIBackendSettings(active_backend='openrouter'))
    monkeypatch.setattr(service, 'OpenRouterBackend', lambda settings: backend)
    result = dup.find_global_duplicate_clusters(groups())
    assert len(attempts) == 1
    assert any(set(c.group_ids) == {1,2} for c in result)
    assert '403' in dup.last_duplicate_search_label()

@pytest.mark.parametrize('status,kind,ctype,body', [(401,'auth','application/json',b'{"error":{"message":"secret-marker"}}'), (403,'access_denied','application/json',b'{"error":{"message":"secret-marker"}}'), (403,'access_denied','text/html',b'<html>secret-marker</html>')])
def test_denial_status_sanitized_no_model_retry(monkeypatch,status,kind,ctype,body):
    backend = _prepare_backend(monkeypatch)
    monkeypatch.setattr(ob,'load_openrouter_api_key',lambda:'test-key')
    calls=[]
    def reply(url,**kw):
        calls.append(kw)
        return HttpResponse(status,{'content-type':ctype},body,url)
    monkeypatch.setattr(ob,'fetch_url',reply)
    with pytest.raises(ob.OpenRouterError) as exc:
        backend.run('duplicate search',task=AITask.DUPLICATE,max_output_tokens=96)
    assert len(calls)==1 and exc.value.kind==kind
    assert 'secret-marker' not in str(exc.value)
    assert calls[0]['max_redirects']==0


def test_cancel_does_not_return_merge_proposals(monkeypatch):
    def fail(*a,**k):
        raise service.AIServiceError('cancelled',kind=AIErrorKind.CANCELLED)
    monkeypatch.setattr(dup,'run_ai',fail)
    with pytest.raises(dup.DuplicateSearchCancelled):
        dup.find_global_duplicate_clusters(groups())


def test_completed_ai_candidates_survive_later_denial(monkeypatch):
    batch=groups(); calls=[]
    monkeypatch.setattr(dup,'_build_ai_batches',lambda *a:[batch,batch])
    def run(*a,**k):
        calls.append(1)
        if len(calls)>1: raise service.AIServiceError('denied',kind=AIErrorKind.ACCESS_DENIED)
        return SimpleNamespace(text='MERGE 1,2 | 95 | same event',provider='openrouter',model='test')
    monkeypatch.setattr(dup,'run_ai',run)
    result=dup.find_global_duplicate_clusters(batch)
    assert len(calls)==2 and result and result[0].confidence==95
    assert '403' in dup.last_duplicate_search_label()


def test_supervisor_denial_suppression_and_recovery(monkeypatch):
    now=datetime.now(timezone.utc)
    row={'timestamp':now.isoformat(),'kind':'access_denied','outcome':'failed'}
    status={'ai':{'openrouter_recent_events':[row]}}
    monkeypatch.setattr(analyzer,'OpenRouterBackend',lambda *a:pytest.fail('background AI must not run'))
    assert 'локальний звіт' in analyzer.analyze_with_openrouter(status,[],event='INCIDENT')
    assert analyzer._recent_access_denial(status,now=now+timedelta(minutes=1))
    assert not analyzer._recent_access_denial(status,now=now+timedelta(minutes=16))
    status['ai']['openrouter_recent_events'].append({'timestamp':(now+timedelta(seconds=1)).isoformat(),'outcome':'ok'})
    assert not analyzer._recent_access_denial(status,now=now+timedelta(seconds=2))


def test_ui_probe_calls_existing_method():
    from pathlib import Path
    source=Path('content_agent/v2/ui/window.py').read_text(encoding='utf-8')
    assert 'return backend.probe()' in source and 'return backend.test_connection()' not in source
