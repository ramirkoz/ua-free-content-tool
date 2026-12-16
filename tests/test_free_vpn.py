import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from content_agent import free_vpn as vpn


def directory(rows):
    return ('*vpn_servers\n#HostName,IP,Score,Ping,CountryShort,OpenVPN_ConfigData_Base64\n'
            + '\n'.join(rows) + '\n*\n').encode()


class DirectoryTests(unittest.TestCase):
    def test_preferences_and_invalid_rows(self):
        relays = vpn.parse_directory(directory([
            'vpn123.opengw.net,8.8.8.8,900,30,JP,',
            'vpn456,1.1.1.1,800,80,UA,',
            'vpn123.opengw.net,8.8.8.8,900,10,JP,',
            'vpn789.opengw.net,9.9.9.9,100,20,PL,',
            'vpn666.opengw.net,127.0.0.1,999,1,UA,',
            'example.com,2.2.2.2,999,1,UA,',
            'vpn9.opengw.net,8.8.4.4,999,broken,UA,',
        ]))
        self.assertEqual([r.country for r in relays], ['UA', 'PL', 'JP'])
        self.assertEqual(relays[0].host, 'vpn456.opengw.net')

    def test_sstp_advertisement_and_port(self):
        html = b"<div>SSTP Hostname : <b>vpn456.opengw.net:992</b></div><p>SSTP Hostname : vpn789.opengw.net</p><p>SSTP Hostname : example.org</p>"
        meta = [vpn.Relay("vpn456.opengw.net", "8.8.8.8", "UA", 20, 30)]
        result = vpn.parse_sstp_html(html, meta)
        self.assertEqual([(r.host, r.port, r.country) for r in result], [("vpn456.opengw.net", 992, "UA"), ("vpn789.opengw.net", 443, "ZZ")])

    def test_bad_document(self):
        with self.assertRaises(vpn.FreeVPNError):
            vpn.parse_directory(b'<html>not a catalog</html>')


TARGETS = (("example.com", ("93.184.216.34",)), ("www.google.com", ("8.8.4.4",)), ("openrouter.ai", ("1.1.1.1", "1.0.0.1")))


class NativeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.ps_calls = []
        self.relay = vpn.Relay('vpn123.opengw.net', '8.8.8.8', 'UA', 20, 30)

    def runner(self, args, timeout):
        self.commands.append(args)
        return SimpleNamespace(stdout='')

    def ps(self, script):
        self.ps_calls.append(script)
        if 'Get-NetIPAddress' in script:
            return json.dumps({'InterfaceIndex': 11, 'IPAddress': '10.1.1.2'})
        if 'Select-Object -ExpandProperty DestinationPrefix' in script:
            return json.dumps([address + '/32' for _, addresses in TARGETS for address in addresses])
        return ''

    def test_native_connection_and_cleanup(self):
        with patch.object(vpn, 'os', SimpleNamespace(name='nt', environ={}, path=vpn.os.path)):
            c = vpn.WindowsSSTP(runner=self.runner, powershell=self.ps, best_default=lambda: 1, guardian_factory=lambda *a: object(), guardian_stop=lambda *a: None, target_resolver=lambda: TARGETS)
            i = c.connect(self.relay)
            self.assertEqual(i, vpn.Interface(11, '10.1.1.2', TARGETS))
            self.assertIn('-SplitTunneling', self.ps_calls[0])
            self.assertTrue(any('-RouteMetric 9999' in s for s in self.ps_calls))
            self.assertEqual(self.commands[0][-2:], ['vpn', 'vpn'])
            c.close()
            self.assertEqual(self.commands[-1][-1], '/disconnect')
            self.assertIn('Remove-VpnConnection', self.ps_calls[-1])
            self.assertFalse(c._owned)

    def test_changed_default_route_rolls_back(self):
        indices = iter([1, 11])
        with patch.object(vpn, 'os', SimpleNamespace(name='nt', environ={}, path=vpn.os.path)):
            c = vpn.WindowsSSTP(runner=self.runner, powershell=self.ps, best_default=lambda: next(indices), guardian_factory=lambda *a: object(), guardian_stop=lambda *a: None, target_resolver=lambda: TARGETS)
            with self.assertRaises(vpn.FreeVPNError):
                c.connect(self.relay)
            self.assertFalse(c._owned)
            self.assertIsNone(c.interface)
            self.assertIn('Remove-VpnConnection', self.ps_calls[-1])

    def test_profile_route_failure_cleans_up_without_elevation(self):
        def denied_ps(script):
            if "Add-VpnConnectionRoute" in script:
                raise subprocess.CalledProcessError(1, "route", stderr="WIN32 5, Access is denied")
            return self.ps(script)
        with patch.object(vpn, 'os', SimpleNamespace(name='nt', environ={}, path=vpn.os.path)):
            c = vpn.WindowsSSTP(runner=self.runner, powershell=denied_ps, best_default=lambda: 1,
                                guardian_factory=lambda *a: object(), guardian_stop=lambda *a: None,
                                target_resolver=lambda: TARGETS)
            with self.assertRaisesRegex(vpn.FreeVPNError, "PROFILE_ROUTES"):
                c.connect(self.relay)
            self.assertFalse(c._owned)
            self.assertIn("Remove-VpnConnection", self.ps_calls[-1])
            self.assertFalse(any("New-NetRoute" in s for s in self.ps_calls))

    def test_missing_profile_route_readback_fails_before_tls(self):
        with patch.object(vpn, 'os', SimpleNamespace(name='nt', environ={}, path=vpn.os.path)):
            c = vpn.WindowsSSTP(runner=self.runner, powershell=self.ps, best_default=lambda: 1,
                                guardian_factory=lambda *a: object(), guardian_stop=lambda *a: None,
                                target_resolver=lambda: TARGETS, route_check=lambda *a: False,
                                sleep=lambda x: None)
            with self.assertRaisesRegex(vpn.FreeVPNError, "PROFILE_ROUTE_READBACK"):
                c.connect(self.relay)
            self.assertFalse(c._owned)

    def test_invalid_hostname_never_executes(self):
        with patch.object(vpn, 'os', SimpleNamespace(name='nt', environ={}, path=vpn.os.path)):
            c = vpn.WindowsSSTP(runner=self.runner, powershell=self.ps, best_default=lambda: 1, guardian_factory=lambda *a: object(), guardian_stop=lambda *a: None, target_resolver=lambda: TARGETS)
            with self.assertRaises(vpn.FreeVPNError):
                c.connect(vpn.Relay('bad.example', '8.8.8.8', 'UA', 1, 1))
            self.assertEqual(self.commands, [])


class DiscoveryAndConnectTests(unittest.TestCase):
    def test_retry_only_pre_application_connection_failure(self):
        clients = []
        class Client:
            def __init__(self):
                self.closed = False
                clients.append(self)
            def connect(self, relay, **kwargs):
                if relay.host.startswith('vpn1.'):
                    raise vpn.FreeVPNError('unavailable')
                return vpn.Interface(2, '10.2.3.4')
            def close(self):
                self.closed = True
        relays = [vpn.Relay(f'vpn{i}.opengw.net', '8.8.8.8', 'UA', 20, 10) for i in range(1, 4)]
        calls = []
        result = vpn.connect_available(directory=lambda: relays, factory=Client,
                                       probe=lambda i, url, **kw: calls.append(url) or 200)
        self.assertIs(result, clients[1])
        self.assertTrue(clients[0].closed)
        self.assertEqual(len(clients), 2)
        self.assertEqual(calls, ['https://example.com/'])
        result.close()


if __name__ == '__main__':
    unittest.main()
