import pytest
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module

core = import_module("content_agent" + ".adaptive_network")
Outcome, Route = core.Outcome, core.Route
AdaptiveNetworkCore = core.AdaptiveNetworkCore


def make(direct, secure=Outcome.OK, allowed=True):
    calls, now = [], [0.0]
    def probe(service, route):
        calls.append((service, route))
        return direct[0] if route == Route.DIRECT else secure
    return AdaptiveNetworkCore(probe, lambda _: allowed, clock=lambda: now[0]), calls, now


def test_direct_preferred_and_cached():
    c, calls, _ = make([Outcome.OK])
    assert c.decide("openrouter").route == Route.DIRECT
    assert c.decide("openrouter").route == Route.DIRECT
    assert calls == [("openrouter", Route.DIRECT)]


@pytest.mark.parametrize("outcome", [Outcome.DENIED, Outcome.QUOTA, Outcome.SECURITY, Outcome.UPSTREAM, Outcome.UNKNOWN])
def test_non_network_never_uses_secure(outcome):
    c, calls, _ = make([outcome])
    assert c.decide("openrouter").route == Route.HOLD
    assert len(calls) == 1


def test_authorized_network_recovery_and_direct_return():
    direct = [Outcome.NETWORK]
    c, calls, now = make(direct)
    assert c.decide("openrouter").route == Route.SECURE
    direct[0] = Outcome.OK
    assert c.decide("openrouter").route == Route.SECURE
    now[0] = 121.0
    assert c.decide("openrouter").route == Route.DIRECT
    assert len(calls) == 3


def test_no_permission_no_secure():
    c, calls, _ = make([Outcome.NETWORK], allowed=False)
    assert c.decide("openrouter").route == Route.HOLD
    assert len(calls) == 1


def test_failed_secure_hold_and_bounded_retry():
    c, calls, now = make([Outcome.NETWORK], secure=Outcome.NETWORK)
    assert c.decide("openrouter").route == Route.HOLD
    for _ in range(100):
        assert c.decide("openrouter").route == Route.HOLD
    assert len(calls) == 2
    now[0] = 61
    c.decide("openrouter")
    assert len(calls) == 4


def test_independent_services_and_invalidation():
    direct = [Outcome.NETWORK]
    c, calls, _ = make(direct)
    assert c.decide("openrouter").route == Route.SECURE
    direct[0] = Outcome.OK
    assert c.decide("groq").route == Route.DIRECT
    c.invalidate("openrouter")
    assert c.decide("openrouter").route == Route.DIRECT
    assert c.snapshot()["groq"]["route"] == "DIRECT"


def test_parallel_probe_coalesced():
    c, calls, _ = make([Outcome.NETWORK])
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: c.decide("openrouter").route, range(40)))
    assert results == [Route.SECURE] * 40
    assert len(calls) == 2


def test_unknown_exception_is_fail_closed():
    def broken(service, route):
        raise RuntimeError("unclassified")
    c = AdaptiveNetworkCore(broken, lambda _: True)
    assert c.decide("openrouter").direct == Outcome.UNKNOWN
    assert c.decide("openrouter").route == Route.HOLD


def test_revoked_permission_invalidates_cached_secure():
    allowed = [True]
    c = AdaptiveNetworkCore(lambda s, r: Outcome.NETWORK if r == Route.DIRECT else Outcome.OK,
                            lambda s: allowed[0])
    assert c.decide("openrouter").route == Route.SECURE
    allowed[0] = False
    assert c.decide("openrouter").route == Route.HOLD
