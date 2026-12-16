"""Regression for operator-approved UAC that RC71 misclassified as declined."""
import unittest
from types import SimpleNamespace
from content_agent import free_vpn as vpn
from content_agent import free_vpn_transport as transport

NAME = "UA_FREE_TEMP_" + "a" * 32
URL = "https://openrouter.ai/api/v1/key"

class ElevationReadback(unittest.TestCase):
    def test_route_present_despite_unavailable_child_exit_code(self):
        calls = []
        checks = iter([False, True])
        vpn._elevated_route(7, NAME, launcher=lambda *a: calls.append(a) or None,
                            verify=lambda *a: next(checks))
        self.assertEqual(len(calls), 1)
        self.assertIn("-WindowStyle Hidden -EncodedCommand", calls[0][1])

    def test_route_present_despite_launch_status_exception(self):
        checks = iter([False, True])
        def launcher(*a):
            raise vpn.NativePermissionError("handle unavailable", reason="UAC_LAUNCH_FAILED")
        vpn._elevated_route(7, NAME, launcher=launcher, verify=lambda *a: next(checks))

    def test_success_exit_without_route_is_not_success(self):
        with self.assertRaises(vpn.NativePermissionError) as caught:
            vpn._elevated_route(7, NAME, launcher=lambda *a: 0, verify=lambda *a: False)
        self.assertEqual(caught.exception.reason, "UAC_ROUTE_NOT_PRESENT")

    def test_cancel_and_child_failure_are_distinct(self):
        def cancelled(*a):
            raise vpn.NativePermissionError("cancelled", reason="UAC_CANCELLED")
        with self.assertRaises(vpn.NativePermissionError) as caught:
            vpn._elevated_route(7, NAME, launcher=cancelled, verify=lambda *a: False)
        self.assertEqual(caught.exception.reason, "UAC_CANCELLED")
        with self.assertRaises(vpn.NativePermissionError) as caught:
            vpn._elevated_route(7, NAME, launcher=lambda *a: 21, verify=lambda *a: False)
        self.assertEqual(caught.exception.reason, "UAC_CHILD_ROUTE_FAILED")

    def test_existing_route_needs_no_prompt(self):
        vpn._elevated_route(7, NAME, launcher=lambda *a: self.fail("unexpected prompt"),
                            verify=lambda *a: True)

    def test_wrong_interface_name_rejected_before_launch(self):
        with self.assertRaises(vpn.FreeVPNError):
            vpn._elevated_route(7, "other", launcher=lambda *a: self.fail("unexpected prompt"),
                                verify=lambda *a: True)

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
