"""Regression of the RC72 lost-first-relay error and ordinary-user routes."""
import unittest
from types import SimpleNamespace
from content_agent import free_vpn as vpn
from content_agent import free_vpn_transport as transport

NAME = "UA_FREE_TEMP_" + "a" * 32
URL = "https://openrouter.ai/api/v1/key"

class ProfileRouteAdmission(unittest.TestCase):
    def test_only_fixed_public_host_prefixes(self):
        targets = (("example.com", ("93.184.216.34",)), ("openrouter.ai", ("1.1.1.1",)))
        command = vpn._profile_route_script(NAME, targets)
        self.assertIn("Add-VpnConnectionRoute", command)
        self.assertIn("93.184.216.34/32", command)
        self.assertIn("1.1.1.1/32", command)
        self.assertNotIn("0.0.0.0/0", command)
        self.assertNotIn("New-NetRoute", command)
        self.assertNotIn("AllUserConnection", command)
        with self.assertRaises(vpn.FreeVPNError):
            vpn._profile_route_script("foreign", targets)
        with self.assertRaises(vpn.FreeVPNError):
            vpn._profile_route_script(NAME, (("example.com", ("127.0.0.1",)), ("openrouter.ai", ("1.1.1.1",))))

    def test_verify_exact_routes_and_no_default(self):
        targets = (("example.com", ("93.184.216.34",)), ("openrouter.ai", ("1.1.1.1",)))
        self.assertTrue(vpn._profile_routes_present(7, NAME, targets, lambda s:'["93.184.216.34/32","1.1.1.1/32"]'))
        self.assertFalse(vpn._profile_routes_present(7, NAME, targets, lambda s:'["93.184.216.34/32"]'))
        self.assertFalse(vpn._profile_routes_present(7, NAME, targets, lambda s:'["93.184.216.34/32","1.1.1.1/32","0.0.0.0/0"]'))

    def test_actual_rc72_failure_recovers_after_first_probe_fails(self):
        clients = []
        class Client:
            def __init__(self):
                self.closed = False
                clients.append(self)
            def connect(self, relay, **kwargs):
                return vpn.Interface(len(clients), "10.0.0.2")
            def close(self):
                self.closed = True
        relays = [vpn.Relay(f"vpn{i}.opengw.net", "8.8.8.8", "JP", 10, 10) for i in range(1,4)]
        def probe(interface, *a, **k):
            if interface.index == 1:
                raise vpn.FreeVPNError("FIRST_RELAY_NEUTRAL_TIMEOUT")
            return 200
        result = vpn.connect_available(directory=lambda:relays, factory=Client, probe=probe)
        self.assertIs(result, clients[1])
        self.assertTrue(clients[0].closed)
        self.assertEqual(result.admission_failures, ("attempt 1: FIRST_RELAY_NEUTRAL_TIMEOUT",))
        result.close()

    def test_all_reasons_preserved_after_exhaustion(self):
        class Client:
            def connect(self, relay, **kwargs):
                raise vpn.FreeVPNError("FIRST" if relay.ping == 1 else "SECOND")
            def close(self):
                pass
        relays = [vpn.Relay(f"vpn{i}.opengw.net", "8.8.8.8", "JP", i, 10) for i in range(1,3)]
        with self.assertRaises(vpn.RelayAdmissionError) as caught:
            vpn.connect_available(directory=lambda:relays, factory=Client)
        self.assertEqual(caught.exception.failures, ("attempt 1: FIRST", "attempt 2: SECOND"))

    def test_transport_keeps_all_attempts_on_failure(self):
        def connector():
            raise vpn.RelayAdmissionError(("attempt 1: PROFILE_ROUTES", "attempt 2: CONNECT"))
        instance = transport.NativeVPNTransport(lambda *a,**k: SimpleNamespace(status=403),
            enabled=lambda:True,connector=connector,clock=lambda:10)
        instance.fetch(URL,max_redirects=0)
        self.assertEqual(instance.snapshot()["admission_failures"], ["attempt 1: PROFILE_ROUTES","attempt 2: CONNECT"])

class TransportTelemetry(unittest.TestCase):
    def test_route_failure_is_not_cancellation_or_repeated_modal(self):
        calls = []
        def connect():
            calls.append("connect")
            raise vpn.NativePermissionError("route missing", reason="UAC_ROUTE_NOT_PRESENT")
        instance = transport.NativeVPNTransport(lambda *a, **kw: SimpleNamespace(status=403),
                 enabled=lambda: True, connector=connect, clock=lambda: 999)
        for _ in range(4):
            self.assertEqual(instance.fetch(URL, max_redirects=0).status, 403)
        self.assertEqual(calls, ["connect"])
        state = instance.snapshot()
        self.assertEqual(state["state"], "VPN_ROUTE_SETUP_FAILED")
        self.assertEqual(state["reason"], "UAC_ROUTE_NOT_PRESENT")
        self.assertTrue(state["automatic_reconnect_suppressed"])
        self.assertEqual(state["last_vpn_http_status"], 0)
        instance.close()

    def test_ready_vpn_records_actual_status(self):
        session = SimpleNamespace(interface=object(), close=lambda: None)
        instance = transport.NativeVPNTransport(lambda *a, **kw: self.fail("unexpected direct"),
            enabled=lambda: True, connector=lambda: session,
            fetch=lambda *a, **kw: SimpleNamespace(status=200))
        self.assertEqual(instance.fetch(URL, max_redirects=0).status, 200)
        self.assertEqual(instance.snapshot()["last_vpn_http_status"], 200)
        instance.close()

if __name__ == "__main__":
    unittest.main()
