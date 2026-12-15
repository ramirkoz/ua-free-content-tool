import unittest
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

if __name__ == '__main__':
    unittest.main()
