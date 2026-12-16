import os
import shutil
import ssl
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from mic_bridge.config import Config, load_config, save_config
from mic_bridge.tls import (
    cert_covers,
    cert_valid_beyond,
    ensure_ca,
    ensure_tls,
    issue_leaf,
    renew_if_due,
)


@unittest.skipUnless(shutil.which("openssl"), "openssl required")
class TestTLS(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Config(
            path=Path(self.tmp.name) / "cfg" / "config.json",
            host="127.0.0.1",
            https_port=8443,
            token="tok",
            tls_dns=["mic.test", "localhost"],
            tls_ips=["127.0.0.1"],
        )
        save_config(self.cfg)

    def test_ensure_ca_idempotent(self):
        self.assertTrue(ensure_ca(self.cfg))
        self.assertFalse(ensure_ca(self.cfg))
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg.ca_key_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg.ca_cert_path).st_mode), 0o644)

    def test_ensure_ca_preserves_existing_config_dir_mode(self):
        os.chmod(self.cfg.config_dir, 0o755)
        ensure_ca(self.cfg)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg.config_dir).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg.ca_cert_path.parent).st_mode), 0o700)

    def test_issue_leaf_and_renew(self):
        self.assertTrue(issue_leaf(self.cfg, dns=self.cfg.tls_dns, ips=self.cfg.tls_ips, force=True))
        self.assertTrue(self.cfg.cert_path.exists())
        self.assertTrue(self.cfg.key_path.exists())
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg.key_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg.cert_path).st_mode), 0o644)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(self.cfg.cert_path), str(self.cfg.key_path))
        self.assertTrue(cert_valid_beyond(self.cfg.cert_path, 86400))
        self.assertFalse(renew_if_due(self.cfg))
        self.assertTrue(renew_if_due(self.cfg, force=True))
        out = subprocess.run(
            ["openssl", "x509", "-in", str(self.cfg.cert_path), "-noout", "-text"],
            text=True, capture_output=True, check=True,
        ).stdout
        self.assertIn("DNS:mic.test", out)
        self.assertIn("DNS:localhost", out)
        self.assertIn("IP Address:127.0.0.1", out)

    def test_renew_issues_missing_leaf(self):
        self.assertTrue(renew_if_due(self.cfg))
        self.assertTrue(self.cfg.cert_path.exists())
        self.assertTrue(self.cfg.ca_cert_path.exists())

    def test_ensure_tls_is_idempotent_and_checks_names(self):
        issue_leaf(self.cfg, dns=self.cfg.tls_dns, ips=self.cfg.tls_ips, force=True)
        self.assertTrue(cert_covers(self.cfg.cert_path, ["mic.test", "localhost"], ["127.0.0.1"]))
        self.assertFalse(cert_covers(self.cfg.cert_path, ["other.test"], []))
        serial = subprocess.run(
            ["openssl", "x509", "-in", str(self.cfg.cert_path), "-noout", "-serial"],
            text=True, capture_output=True, check=True,
        ).stdout
        self.assertEqual(ensure_tls(self.cfg), "unchanged")
        self.assertEqual(ensure_tls(self.cfg), "unchanged")
        serial2 = subprocess.run(
            ["openssl", "x509", "-in", str(self.cfg.cert_path), "-noout", "-serial"],
            text=True, capture_output=True, check=True,
        ).stdout
        self.assertEqual(serial, serial2)
        self.assertEqual(ensure_tls(self.cfg, force=True), "renewed:local")

    def test_ensure_tls_tailscale_success_and_fallback(self):
        self.cfg.tls_source = "tailscale"
        self.cfg.tls_dns = ["localhost"]
        self.cfg.tls_ips = []
        save_config(self.cfg)
        from unittest import mock
        with mock.patch("mic_bridge.tls.issue_tailscale_cert", return_value=True):
            self.assertEqual(ensure_tls(self.cfg, force=True), "renewed:tailscale")
        self.assertEqual(load_config(self.cfg.path).tls_source, "tailscale")
        with mock.patch("mic_bridge.tls.issue_tailscale_cert", return_value=False):
            self.assertEqual(ensure_tls(self.cfg, force=True), "renewed:local")
        self.assertEqual(load_config(self.cfg.path).tls_source, "local")
        self.assertTrue(self.cfg.cert_path.exists())


if __name__ == "__main__":
    unittest.main()
