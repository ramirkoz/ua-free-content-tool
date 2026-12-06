from content_agent.config import AppConfig
from content_agent import connection_diagnostics as d, trends
from content_agent.network import HttpResponse
from content_agent.platform_setup import ThreadsProfile, PlatformSetupError

DENIAL = 'Application does not have permission for this action'

def test_profile_valid_despite_permission_denial(monkeypatch):
    cfg = AppConfig(threads_token='rc64-token', threads_trend_search_enabled=True)
    monkeypatch.setattr(d, 'inspect_threads_token', lambda token: ThreadsProfile('1', 'ramirkz', 'Profile'))
    monkeypatch.setattr(d, 'check_threads_keyword_access', lambda token: (False, DENIAL))
    report = d.diagnose_connections(cfg)
    rows = {r.key:r for r in report.items}
    assert rows['threads'].status == d.STATUS_OK
    assert rows['threads_trends'].status == d.STATUS_LIMITED
    assert not rows['threads_trends'].requires_user_action
    assert report.threads_profile.id == '1'
    assert rows['threads_trends'] in report.limited_items
    assert cfg.threads_token == 'rc64-token'

def test_invalid_profile_is_still_actionable(monkeypatch):
    def invalid(token):
        raise PlatformSetupError('Error validating access token: session has been invalidated', code=190, http_status=401)
    monkeypatch.setattr(d, 'inspect_threads_token', invalid)
    assert d._probe_threads(AppConfig(threads_token='bad')).item.status == d.STATUS_REPLACE

def test_disabled_search_no_request(monkeypatch):
    monkeypatch.setattr(d, 'check_threads_keyword_access', lambda token: (_ for _ in ()).throw(AssertionError('unexpected API call')))
    row = d._probe_threads_trends(AppConfig(threads_token='valid', threads_trend_search_enabled=False)).item
    assert row.status == d.STATUS_NOT_CONFIGURED

def test_search_network_failure_does_not_invalidate_token(monkeypatch):
    monkeypatch.setattr(d, 'check_threads_keyword_access', lambda token: (False, 'DNS resolution failed'))
    assert d._probe_threads_trends(AppConfig(threads_token='valid')).item.status == d.STATUS_TEMPORARY

def test_denial_stops_search_burst_and_manual_recheck_recovers(monkeypatch):
    calls = []
    monkeypatch.setattr(trends, '_keyword_denials', {})
    def deny(*a, **kw):
        calls.append(1)
        return HttpResponse(403, {}, b'{"error":{"message":"Application does not have permission for this action"}}', a[0])
    monkeypatch.setattr(trends, 'fetch_url', deny)
    assert trends.threads_keyword_sample('valid', ['a', 'b']).count is None
    assert len(calls) == 1
    assert trends.threads_keyword_sample('valid', ['a']).count is None
    assert len(calls) == 1
    def allow(*a, **kw):
        calls.append(1)
        return HttpResponse(200, {}, b'{"data":[]}', a[0])
    monkeypatch.setattr(trends, 'fetch_url', allow)
    assert trends.check_threads_keyword_access('valid')[0]
    assert trends.threads_keyword_sample('valid', ['a']).count == 0
    assert len(calls) == 4

def test_cache_is_per_token_and_expires(monkeypatch):
    monkeypatch.setattr(trends, '_keyword_denials', {})
    monkeypatch.setattr(trends.time, 'monotonic', lambda: 100.0)
    trends._record_keyword_denial('one', DENIAL)
    assert trends._cached_keyword_denial('one') == DENIAL
    assert not trends._cached_keyword_denial('two')
    monkeypatch.setattr(trends.time, 'monotonic', lambda: 1001.0)
    assert not trends._cached_keyword_denial('one')


def test_general_ui_does_not_warn_or_block_on_optional_denial(monkeypatch):
    from types import SimpleNamespace
    from content_agent.ui.main_window import MainWindow
    import content_agent.ui.main_window as mw
    window = MainWindow.__new__(MainWindow)
    window.root = SimpleNamespace()
    window.config = AppConfig(threads_token='valid')
    window.connection_diagnostics_running = True
    window._persist_diagnostic_metadata = lambda *_: None
    window._schedule_connection_diagnostics = lambda: None
    messages, cleared, summaries = [], [], []
    window.set_status = summaries.append
    window.worker = SimpleNamespace(clear_auth_blocks=cleared.append)
    monkeypatch.setattr(mw.messagebox, 'showwarning', lambda *a, **k: messages.append(('warning', a)))
    monkeypatch.setattr(mw.messagebox, 'showinfo', lambda *a, **k: messages.append(('info', a)))
    report = d.ConnectionDiagnosticsReport(items=(
        d.ConnectionDiagnostic('threads','Threads',d.STATUS_OK,'Profile confirmed'),
        d.ConnectionDiagnostic('threads_trends','Threads · пошук трендів',d.STATUS_LIMITED,DENIAL),
    ))
    window._connection_diagnostics_completed(report, window.config, True)
    assert messages == [] and cleared == ['threads']
    assert 'Окремі функції обмежено' in summaries[-1]
    window._connection_diagnostics_completed(report, window.config, False)
    assert messages[0][0] == 'info' and len(messages) == 1
    assert DENIAL in messages[0][1][1]
    assert window.config.threads_token == 'valid'


def test_manual_keyword_denial_does_not_replace_token(monkeypatch):
    from types import SimpleNamespace
    import content_agent.ui.main_window as mw
    window = mw.MainWindow.__new__(mw.MainWindow)
    window.root = SimpleNamespace()
    window.config = AppConfig(threads_token='valid')
    window.settings_vars = {'threads_token': SimpleNamespace(get=lambda: 'valid')}
    states, messages = [], []
    window.threads_search_status_var = SimpleNamespace(set=states.append)
    window._persist_connected_config = lambda *_: (_ for _ in ()).throw(AssertionError('unexpected write'))
    window.run_async = lambda action, success, **kw: success(action())
    monkeypatch.setattr(mw, 'check_threads_keyword_access', lambda token: (False, DENIAL))
    monkeypatch.setattr(mw.messagebox, 'showwarning', lambda *a, **k: messages.append('warning'))
    monkeypatch.setattr(mw.messagebox, 'showinfo', lambda *a, **k: messages.append('info'))
    window.check_threads_trends()
    assert messages == ['info'] and 'обмежено Meta' in states[-1]
    assert window.config.threads_token == 'valid'
