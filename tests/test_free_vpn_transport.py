import unittest
from threading import Thread
from types import SimpleNamespace
from content_agent import free_vpn_transport as t

URL = "https://openrouter.ai/api/v1/key"

class DispatchTests(unittest.TestCase):
    def test_qualified_route_selected_before_request_no_denial_replay(self):
        calls = []
        session = SimpleNamespace(interface=object(), close=lambda: None)
        def connect():
            calls.append('connect')
            return session
        def fetch(interface, url, **kwargs):
            self.assertIs(interface, session.interface)
            calls.append('vpn')
            return SimpleNamespace(status=403)
        x = t.NativeVPNTransport(lambda *a, **k: calls.append('direct'), enabled=lambda: True,
                                 connector=connect, fetch=fetch)
        self.assertEqual(x.fetch(URL, max_redirects=0).status, 403)
        self.assertEqual(calls, ['connect', 'vpn'])
        x.close()

    def test_ineligible_requests_unchanged(self):
        x = t.NativeVPNTransport(lambda *a, **k: 'legacy', enabled=lambda: True,
                                 connector=lambda: self.fail('unexpected VPN connection'))
        self.assertEqual(x.fetch('https://example.org/', max_redirects=0), 'legacy')
        self.assertEqual(x.fetch(URL), 'legacy')

    def test_unqualified_build_no_native_effect(self):
        x = t.NativeVPNTransport(lambda *a, **k: 'legacy', enabled=lambda: False,
                                 connector=lambda: self.fail('unexpected VPN connection'))
        self.assertEqual(x.fetch(URL, max_redirects=0), 'legacy')

    def test_connection_failure_falls_back_before_send_only(self):
        calls = []
        def connect():
            calls.append('connect')
            raise RuntimeError('not available')
        x = t.NativeVPNTransport(lambda *a, **k: calls.append('direct') or 'direct',
                                 connector=connect, enabled=lambda: True, clock=lambda: 0)
        self.assertEqual(x.fetch(URL, max_redirects=0), 'direct')
        self.assertEqual(x.fetch(URL, max_redirects=0), 'direct')
        self.assertEqual(calls, ['connect', 'direct', 'direct'])

    def test_paid_failure_never_falls_back(self):
        calls = []
        session = SimpleNamespace(interface=object(), close=lambda: None)
        def fetch(*a, **k):
            calls.append('vpn')
            raise t.NativeRequestError('timeout', request_sent=True)
        x = t.NativeVPNTransport(lambda *a, **k: self.fail('replayed'), enabled=lambda: True,
                                 connector=lambda: session, fetch=fetch)
        with self.assertRaises(t.NativeRequestError) as error:
            x.fetch('https://openrouter.ai/api/v1/chat/completions', method='POST', max_redirects=0, body=b'{}')
        self.assertTrue(error.exception.request_sent)
        self.assertEqual(calls, ['vpn'])
        x.close()

class Link:
    """A connected relay as the transport sees it: an interface and confirmed removal."""
    def __init__(self, name):
        self.interface, self._owned, self.removable = name, True, True

    def close(self):
        self.interface = None
        self._owned = not self.removable

class DroppedLinkTests(unittest.TestCase):
    """2026-12-27: the internet blinked, both VPN links died, and for 90 seconds
    every request went directly and was refused instead of reconnecting."""
    CHAT = "https://openrouter.ai/api/v1/chat/completions"
    EDGE = SimpleNamespace(status=403, body=b'{"error":"Access denied by security policy."}')

    def setUp(self):
        self.now, self.calls, self.dead, self.lost = 0, [], set(), set()

    def transport(self, *connections):
        waiting = list(connections)
        def connect():
            self.calls.append("connect")
            result = waiting.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        def send(interface, url, **kwargs):
            if interface in self.dead:
                self.calls.append("dead " + interface)
                raise t.NativeRequestError("VPN_TLS openrouter.ai ip1:OSError", request_sent=False)
            self.calls.append("sent " + interface)
            if interface in self.lost:
                raise t.NativeRequestError("ConnectionResetError", request_sent=True)
            return SimpleNamespace(status=200, body=b"{}")
        x = t.NativeVPNTransport(lambda *a, **k: self.calls.append("direct") or self.EDGE, enabled=lambda: True,
                                 connector=connect, fetch=send, clock=lambda: self.now)
        self.addCleanup(x.close)
        return x

    def ask(self, x):
        return x.fetch(self.CHAT, method="POST", max_redirects=0, body=b"{}")

    def test_dropped_link_reconnects_and_sends_the_request_once(self):
        first = Link("A")
        x = self.transport(first, Link("B"))
        self.ask(x)
        self.dead.add("A")
        answer = self.ask(x)
        self.assertEqual(answer.status, 200)
        self.assertEqual(self.calls, ["connect", "sent A", "dead A", "connect", "sent B"])
        self.assertFalse(first._owned)
        self.assertEqual(x.snapshot()["state"], "VPN_READY")
        self.assertIsNone(x.direct_refusal_wait(self.EDGE))

    def test_failed_reconnect_waits_and_tells_how_long(self):
        x = self.transport(Link("A"), t.RelayAdmissionError(("attempt 1: CONNECT / RAS_809",)), Link("B"))
        self.ask(x)
        self.dead.add("A")
        self.assertEqual(x.direct_refusal_wait(self.ask(x)), 90)
        self.now = 30
        self.assertEqual(x.direct_refusal_wait(self.ask(x)), 60)
        self.now = 90
        self.assertIsNone(x.direct_refusal_wait(self.ask(x)))
        self.assertEqual(self.calls, ["connect", "sent A", "dead A", "connect", "direct", "direct", "connect", "sent B"])

    def test_offline_computer_looks_again_soon_after_a_working_link(self):
        offline = t.FreeVPNError("VPN directory contains no supported relay")
        x = self.transport(Link("A"), offline, Link("B"))
        self.ask(x)
        self.dead.add("A")
        self.assertEqual(x.direct_refusal_wait(self.ask(x)), 15)
        self.now = 15
        self.assertEqual(self.ask(x).status, 200)
        # Where the VPN never worked, a blocked directory must not slow direct access down.
        never = self.transport(offline)
        self.assertEqual(never.direct_refusal_wait(self.ask(never)), 90)

    def test_new_link_that_fails_at_once_is_not_replaced_in_the_same_request(self):
        self.dead.add("A")
        x = self.transport(Link("A"))
        with self.assertRaises(t.NativeRequestError):
            self.ask(x)
        self.assertEqual(x.direct_refusal_wait(self.ask(x)), 90)
        self.assertEqual(self.calls, ["connect", "dead A", "direct"])

    def test_request_that_was_sent_is_never_repeated(self):
        x = self.transport(Link("A"), Link("B"))
        self.ask(x)
        self.lost.add("A")
        with self.assertRaises(t.NativeRequestError) as error:
            self.ask(x)
        self.assertTrue(error.exception.request_sent)
        self.assertEqual(self.calls, ["connect", "sent A", "sent A"])
        self.dead.add("A")
        self.assertEqual(self.ask(x).status, 200)
        self.assertEqual(self.calls[3:], ["dead A", "connect", "sent B"])

    def test_no_second_profile_while_the_first_is_not_removed(self):
        first = Link("A")
        x = self.transport(first, Link("B"))
        self.ask(x)
        self.dead.add("A")
        first.removable = False
        for _ in range(2):
            with self.assertRaises(t.NativeRequestError) as error:
                self.ask(x)
            self.assertFalse(error.exception.request_sent)
            self.assertEqual(x.snapshot()["state"], "VPN_CLEANUP_PENDING")
        self.assertEqual(self.calls, ["connect", "sent A", "dead A"])
        first.removable = True
        self.assertEqual(self.ask(x).status, 200)
        self.assertEqual(self.calls[3:], ["connect", "sent B"])

    def test_only_a_refusal_outside_the_api_is_blamed_on_the_missing_vpn(self):
        x = self.transport(RuntimeError("not available"))
        self.ask(x)
        for body in (self.EDGE.body, b"<html>blocked</html>", b"", b"[]"):
            self.assertEqual(x.direct_refusal_wait(SimpleNamespace(status=403, body=body)), 90, body)
        api = b'{"error":{"message":"Key is disabled","code":403}}'
        self.assertIsNone(x.direct_refusal_wait(SimpleNamespace(status=403, body=api)))
        self.assertIsNone(x.direct_refusal_wait(SimpleNamespace(status=401, body=self.EDGE.body)))
        # Another thread sent nothing here, so nothing explains its answers.
        seen = []
        other = Thread(target=lambda: seen.append(x.direct_refusal_wait(self.EDGE)))
        other.start()
        other.join()
        self.assertEqual(seen, [None])

if __name__ == '__main__':
    unittest.main()
