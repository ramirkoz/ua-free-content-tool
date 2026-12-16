from contextlib import contextmanager
from importlib import import_module

m = import_module("content_agent" + ".tunnel_lifecycle")


class Driver:
    def __init__(self, mode="local_proxy", state="disconnected"):
        self.mode, self.state = mode, state
        self.starts = 0

    def inspect(self):
        return self.mode, self.state

    def connect(self):
        self.starts += 1
        self.state = "connected"
        return True


@contextmanager
def lock():
    yield


def lifecycle(driver, **kw):
    return m.TunnelLifecycle(driver=driver, lock=lock,
        ready=lambda: driver.state == "connected",
        approved=kw.pop("approved", lambda: True),
        managed=kw.pop("managed", lambda: True), **kw)


def test_strict_parser():
    assert m.local_mode("(admin set) Mode: WarpProxy on port 40000")
    assert not m.local_mode("Mode: WarpWithDnsOverHttps")
    assert not m.local_mode("Mode: WarpProxy on port 12345")
    assert not m.local_mode("Mode: WarpProxy on port 40000\nMode: TunnelOnly")
    assert m.connection_state("Status update: Connected") == "connected"
    assert m.connection_state("unknown Connected") == "unknown"


def test_approved_disconnected_starts_once():
    d = Driver()
    c = lifecycle(d)
    assert c.ensure_ready().ready
    assert c.ensure_ready().ready
    assert d.starts == 1


def test_existing_connected_never_restarted():
    d = Driver(state="connected")
    assert lifecycle(d).ensure_ready().ready
    assert d.starts == 0


def test_global_mode_never_started():
    d = Driver(mode="global")
    assert not lifecycle(d).ensure_ready().ready
    assert d.starts == 0


def test_external_or_unapproved_not_mutated():
    d = Driver()
    assert not lifecycle(d, managed=lambda: False).ensure_ready().ready
    assert not lifecycle(d, approved=lambda: False).ensure_ready().ready
    assert d.starts == 0


def test_unknown_state_and_lock_failure():
    d = Driver(state="unknown")
    assert not lifecycle(d).ensure_ready().ready
    assert d.starts == 0
    @contextmanager
    def busy():
        raise TimeoutError()
        yield
    c = m.TunnelLifecycle(driver=d, lock=busy, ready=lambda: True,
        approved=lambda: True, managed=lambda: True)
    assert not c.ensure_ready().ready
    assert d.starts == 0


def test_failed_attempt_cooldown():
    d = Driver(mode="global")
    now = [0.]
    c = lifecycle(d, clock=lambda: now[0])
    assert not c.ensure_ready().ready
    d.mode = "local_proxy"
    assert not c.ensure_ready().ready
    now[0] = 61
    assert c.ensure_ready().ready
    assert d.starts == 1
