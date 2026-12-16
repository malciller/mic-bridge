import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mic_bridge import setup


class TestSetup(unittest.TestCase):
    def test_auto_config_tailscale_cert(self):
        info = {
            "user_id": 1, "ipv4": "100.64.0.10", "ipv6": None,
            "dns_name": "node.tail123.ts.net", "cert_domains": ["node.tail123.ts.net"],
        }
        with mock.patch.object(setup.tailscale, "status_info", return_value=info):
            cfg = setup.auto_config(Path("/tmp/x/config.json"))
        self.assertEqual(cfg.host, "100.64.0.10")
        self.assertEqual(cfg.https_port, 443)
        self.assertEqual(cfg.tls_dns, ["node.tail123.ts.net"])
        self.assertEqual(cfg.tls_ips, [])
        self.assertEqual(cfg.tls_source, "tailscale")
        self.assertEqual(cfg.onboarding_port, 0)
        self.assertTrue(cfg.token)

    def test_auto_config_tailscale_without_cert_domain(self):
        info = {
            "user_id": 1, "ipv4": "100.64.0.10", "ipv6": None,
            "dns_name": "node.tail123.ts.net", "cert_domains": [],
        }
        with mock.patch.object(setup.tailscale, "status_info", return_value=info):
            cfg = setup.auto_config(Path("/tmp/x/config.json"))
        self.assertEqual(cfg.host, "100.64.0.10")
        self.assertEqual(cfg.tls_source, "local")
        self.assertEqual(cfg.tls_dns, ["node.tail123.ts.net", "localhost"])
        self.assertEqual(cfg.tls_ips, ["100.64.0.10", "127.0.0.1"])
        self.assertEqual(cfg.onboarding_port, 0)

    def test_auto_config_lan(self):
        with mock.patch.object(setup.tailscale, "status_info", return_value=None), \
             mock.patch.object(setup, "detect_lan_ip", return_value="192.168.1.50"):
            cfg = setup.auto_config(Path("/tmp/x/config.json"))
        self.assertEqual(cfg.host, "192.168.1.50")
        self.assertEqual(cfg.https_port, 443)
        self.assertEqual(cfg.tls_dns, ["mic.bridge.local", "localhost"])
        self.assertEqual(cfg.tls_ips, ["192.168.1.50", "127.0.0.1"])
        self.assertEqual(cfg.tls_source, "local")
        self.assertEqual(cfg.onboarding_port, 80)

    def test_auto_config_loopback_fallback(self):
        with mock.patch.object(setup.tailscale, "status_info", return_value=None), \
             mock.patch.object(setup, "detect_lan_ip", return_value=None):
            cfg = setup.auto_config(Path("/tmp/x/config.json"))
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.https_port, 8443)
        self.assertEqual(cfg.onboarding_port, 0)

    def test_detect_lan_ip(self):
        fake = mock.Mock()
        fake.getsockname.return_value = ("192.168.1.50", 12345)
        with mock.patch.object(setup.socket, "socket", return_value=fake):
            self.assertEqual(setup.detect_lan_ip(), "192.168.1.50")
        fake.connect.assert_called_once()
        fake.close.assert_called_once()
        with mock.patch.object(setup.socket, "socket", side_effect=socket.error("no net")):
            self.assertIsNone(setup.detect_lan_ip())
        fake2 = mock.Mock()
        fake2.getsockname.return_value = ("127.0.0.1", 12345)
        with mock.patch.object(setup.socket, "socket", return_value=fake2):
            self.assertIsNone(setup.detect_lan_ip())


if __name__ == "__main__":
    unittest.main()
