import json
import unittest
from unittest import mock

from mic_bridge import tailscale


STATUS = {
    "Self": {
        "UserID": 123,
        "DNSName": "node.tail123.ts.net.",
        "TailscaleIPs": ["100.64.0.1", "fd7a:115c:a1e0::1"],
    },
    "CertDomains": ["node.tail123.ts.net"],
}

WHOIS_OK = {
    "Node": {"User": 123},
    "UserProfile": {"ID": 123, "LoginName": "me@example.com"},
}

WHOIS_OTHER = {
    "Node": {"User": 999},
    "UserProfile": {"ID": 999, "LoginName": "other@example.com"},
}


class TestTailscale(unittest.TestCase):
    def test_status_info(self):
        with mock.patch.object(tailscale, "_run", return_value=json.dumps(STATUS)):
            info = tailscale.status_info()
        self.assertEqual(info["user_id"], 123)
        self.assertEqual(info["dns_name"], "node.tail123.ts.net")
        self.assertEqual(info["ipv4"], "100.64.0.1")
        self.assertEqual(info["ipv6"], "fd7a:115c:a1e0::1")
        self.assertEqual(info["cert_domains"], ["node.tail123.ts.net"])

    def test_trusted_peer(self):
        def fake_run(args, timeout=3):
            if args[0] == "status":
                return json.dumps(STATUS)
            if args[0] == "whois" and args[-1] == "100.64.0.2":
                return json.dumps(WHOIS_OK)
            if args[0] == "whois" and args[-1] == "100.64.0.3":
                return json.dumps(WHOIS_OTHER)
            return None

        with mock.patch.object(tailscale, "_run", side_effect=fake_run):
            self.assertTrue(tailscale.is_trusted_peer("100.64.0.2"))
            self.assertFalse(tailscale.is_trusted_peer("100.64.0.3"))
            self.assertFalse(tailscale.is_trusted_peer("192.168.1.5"))

    def test_peer_info(self):
        raw = {
            "Node": {
                "ComputedName": "cals-z-fold7",
                "StableID": "stable-1",
                "Name": "cals-z-fold7.tail.ts.net.",
                "Hostinfo": {"OS": "android", "Hostname": "Cal's Z Fold7"},
            },
            "UserProfile": {"ID": 123},
        }
        with mock.patch.object(tailscale, "_run", return_value=json.dumps(raw)):
            info = tailscale.peer_info("100.64.0.2")
        self.assertEqual(info["user_id"], 123)
        self.assertEqual(info["name"], "cals-z-fold7")
        self.assertEqual(info["kind"], "android")
        self.assertEqual(info["stable_id"], "stable-1")
        self.assertEqual(info["dns_name"], "cals-z-fold7.tail.ts.net")

    def test_missing_or_malformed(self):
        with mock.patch.object(tailscale, "_run", return_value=None):
            self.assertIsNone(tailscale.status_info())
            self.assertIsNone(tailscale.peer_user_id("1.2.3.4"))
            self.assertFalse(tailscale.is_trusted_peer("1.2.3.4"))
        with mock.patch.object(tailscale, "_run", return_value="not json"):
            self.assertIsNone(tailscale.status_info())
            self.assertIsNone(tailscale.peer_user_id("1.2.3.4"))


if __name__ == "__main__":
    unittest.main()
