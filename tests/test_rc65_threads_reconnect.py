from dataclasses import replace
from types import SimpleNamespace

import pytest
from content_agent.config import AppConfig
from content_agent import connection_diagnostics as d
from content_agent.platform_setup import ThreadsProfile, PlatformSetupError
from content_agent.destinations_v1_4 import DestinationSpec, destination_ready
from content_agent.donation_settings_v1_3_1_rc8 import DonationSettings
from content_agent.ui import main_window as legacy, rc14_window as rc14
from content_agent.ui import v1_4_window as v14
from content_agent.v2.ui.manual_topics_window_rc44 import MainWindow


class Var:
    def __init__(self, value=False): self.value = value
    def get(self): return self.value
    def set(self, value): self.value = value


class Check:
    def __init__(self, parent, **kwargs):
        self.options = kwargs
        self.parent = parent
        parent.children.append(self)
    def destroy(self): self.parent.children.remove(self)
    def instate(self, states): return self.options['state'] == 'disabled' and 'disabled' in states


class Row:
    def __init__(self): self.children = []
    def winfo_children(self): return list(self.children)


def report(valid=True, limited=True):
    return d.ConnectionDiagnosticsReport(items=(
        d.ConnectionDiagnostic('threads','Threads',d.STATUS_OK if valid else d.STATUS_REPLACE,'test'),
        d.ConnectionDiagnostic('threads_trends','Threads trends',d.STATUS_LIMITED if limited else d.STATUS_OK,'test'),
    ), threads_profile=ThreadsProfile('123','example','Example') if valid else None)


@pytest.fixture
def window(monkeypatch):
    w = object.__new__(MainWindow)
    w.config = AppConfig(threads_enabled=False, threads_token='new-token', threads_user_id='123', threads_profile_name='Example', linkedin_enabled=True, linkedin_token='li-token', linkedin_author_urn='urn:li:person:123')
    w.settings_dirty = False
    w.publisher_factory = SimpleNamespace(config=w.config)
    w.target_vars = {'linkedin': Var(True), 'threads': Var(False)}
    w.targets_row = Row()
    w._donation_settings = DonationSettings(targets=['linkedin'])
    w._destination_specs = lambda: [DestinationSpec('threads','Threads','threads'),DestinationSpec('linkedin','LinkedIn','linkedin')]
    w._layout_target_controls = lambda: None
    w._update_selected_targets_summary = lambda: None
    w._refresh_donation_status = lambda: None
    w._donation_target_toggled = lambda key: None
    w._default_telegram_key = lambda: None
    saved = []
    monkeypatch.setattr(legacy, 'save_config', lambda cfg: saved.append(replace(cfg)))
    monkeypatch.setattr(v14.tk, 'BooleanVar', Var)
    monkeypatch.setattr(v14.ttk, 'Checkbutton', Check)
    w._rebuild_target_controls()
    return w, saved


def test_diagnostics_repairs_real_destination_controls(window):
    w, saved = window
    assert w.target_checks['threads'].instate(['disabled'])
    assert w.donation_checks['threads'].instate(['disabled'])
    w._persist_diagnostic_metadata(report(), replace(w.config))
    assert saved and saved[-1].threads_enabled
    assert destination_ready(w.config, 'threads')
    assert not w.target_checks['threads'].instate(['disabled'])
    assert not w.donation_checks['threads'].instate(['disabled'])
    assert w.target_vars['linkedin'].get()
    assert w.donation_vars['linkedin'].get()
    assert not w.target_vars['threads'].get()
    assert w.publisher_factory.config is w.config


@pytest.mark.parametrize('mode',['stale','dirty','disconnected','invalid'])
def test_reconciliation_does_not_enable_unverified_or_disconnected(window, mode):
    w, saved = window
    snapshot=replace(w.config)
    if mode=='stale': snapshot.threads_token='old-token'
    elif mode=='dirty': w.settings_dirty=True
    elif mode=='disconnected': snapshot.threads_token=w.config.threads_token=''
    w._persist_diagnostic_metadata(report(valid=mode!='invalid'),snapshot)
    assert not w.config.threads_enabled
    assert w.target_checks['threads'].instate(['disabled'])
    assert not saved


def test_valid_metadata_refreshes_stale_controls_without_write(window):
    w,saved=window
    w.config.threads_enabled=True
    w._persist_diagnostic_metadata(report(),replace(w.config))
    assert not w.target_checks['threads'].instate(['disabled'])
    assert not saved


def test_active_reconnect_sets_enabled_only_after_success(window, monkeypatch):
    w,saved=window
    assert MainWindow.connect_threads is rc14.MainWindow.connect_threads
    w.settings_vars={'threads_token':Var('new-token')}
    w.threads_status_var=Var('')
    w.root=SimpleNamespace()
    w.worker=SimpleNamespace(clear_auth_blocks=lambda *_:None)
    w._persist_connected_config=lambda *_: (saved.append(replace(w.config)),w._update_target_availability())
    w.run_async=lambda action,success,**kw: success(action())
    w._post_ui=lambda callback: callback()
    monkeypatch.setattr(legacy, 'refresh_threads_long_lived_token', lambda _: (_ for _ in ()).throw(PlatformSetupError('cannot refresh')))
    monkeypatch.setattr(legacy, 'inspect_threads_token', lambda _: (_ for _ in ()).throw(PlatformSetupError('invalid token')))
    with pytest.raises(PlatformSetupError): w.connect_threads()
    assert not w.config.threads_enabled and not saved
    monkeypatch.setattr(legacy, 'inspect_threads_token', lambda _: ThreadsProfile('123','example','Example'))
    monkeypatch.setattr(legacy.messagebox,'showinfo',lambda *a,**k:None)
    w.connect_threads()
    assert saved[-1].threads_enabled
    assert not w.target_checks['threads'].instate(['disabled'])
