import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mic_bridge import cli, client
from mic_bridge.config import Config, load_config, save_config


@unittest.skipUnless(shutil.which("openssl"), "openssl required")
class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = Path(self.tmp.name) / "cfg" / "config.json"

    def run_cli(self, argv):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_init_creates_config_tls_and_prints_token(self):
        rc, out, err = self.run_cli([
            "--config", str(self.cfg_path), "init",
            "--host", "127.0.0.1", "--https-port", "8443", "--dns", "mic.test",
        ])
        self.assertEqual(rc, 0, err)
        self.assertIn("token:", out)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg_path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg_path.parent).st_mode), 0o700)
        cfg = load_config(self.cfg_path)
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertEqual(cfg.https_port, 8443)
        self.assertIn("mic.test", cfg.tls_dns)
        self.assertIn("localhost", cfg.tls_dns)
        self.assertIn("127.0.0.1", cfg.tls_ips)
        self.assertIn(cfg.token, out)
        self.assertTrue(cfg.cert_path.exists())
        self.assertTrue(cfg.key_path.exists())
        rc2, out2, err2 = self.run_cli(["--config", str(self.cfg_path), "init"])
        self.assertEqual(rc2, 1)
        self.assertIn("already exists", err2)

    def test_tls_init_and_renew(self):
        rc, out, err = self.run_cli([
            "--config", str(self.cfg_path), "init",
            "--host", "127.0.0.1", "--https-port", "8443",
        ])
        self.assertEqual(rc, 0, err)
        rc, out, err = self.run_cli(["--config", str(self.cfg_path), "tls", "init", "--force"])
        self.assertEqual(rc, 0, err)
        self.assertIn("issued", out)
        rc, out, err = self.run_cli(["--config", str(self.cfg_path), "tls", "renew"])
        self.assertEqual(rc, 0, err)
        self.assertIn("nothing to do", out)

    def test_setup_creates_and_skips_on_second_run(self):
        with mock.patch("mic_bridge.setup.tailscale.status_info", return_value=None), \
             mock.patch("mic_bridge.setup.detect_lan_ip", return_value=None):
            rc, out, err = self.run_cli(["--config", str(self.cfg_path), "setup"])
        self.assertEqual(rc, 0, err)
        self.assertIn("created", out)
        self.assertIn("tls: renewed:local", out)
        self.assertIn("url: https://127.0.0.1:8443/", out)
        cfg = load_config(self.cfg_path)
        self.assertEqual(cfg.tls_source, "local")
        serial = subprocess.run(
            ["openssl", "x509", "-in", str(cfg.cert_path), "-noout", "-serial"],
            text=True, capture_output=True, check=True,
        ).stdout
        with mock.patch("mic_bridge.setup.tailscale.status_info", return_value=None), \
             mock.patch("mic_bridge.setup.detect_lan_ip", return_value=None):
            rc, out, err = self.run_cli(["--config", str(self.cfg_path), "setup"])
        self.assertEqual(rc, 0, err)
        self.assertIn("existing", out)
        self.assertIn("tls: unchanged", out)
        cfg2 = load_config(self.cfg_path)
        self.assertEqual(cfg2.token, cfg.token)
        serial2 = subprocess.run(
            ["openssl", "x509", "-in", str(cfg2.cert_path), "-noout", "-serial"],
            text=True, capture_output=True, check=True,
        ).stdout
        self.assertEqual(serial, serial2)

    def test_pair_prints_code_url_and_calls_admin_endpoint(self):
        cfg = Config(
            path=self.cfg_path, host="127.0.0.1", https_port=8443,
            token="tok", tls_dns=["localhost"], tls_ips=["127.0.0.1"],
        )
        save_config(cfg)

        class FakeResp:
            status = 200

            def read(self):
                return b'{"code": "ABCD-EFGH", "expires_in": 120}'

        class FakeConn:
            def __init__(self, host, port, context=None, timeout=10):
                self.host = host
                self.port = port
                self.req = None
                self.closed = False

            def request(self, method, path, body=None, headers=None):
                self.req = (method, path, body, headers)

            def getresponse(self):
                return FakeResp()

            def close(self):
                self.closed = True

        fake = FakeConn("127.0.0.1", 8443)
        with mock.patch("mic_bridge.client.http.client.HTTPSConnection", return_value=fake):
            rc, out, err = self.run_cli([
                "--config", str(self.cfg_path), "pair",
                "--url", "https://mic-bridge.example", "--no-qr",
            ])
        self.assertEqual(rc, 0, err)
        self.assertIn("pairing code: ABCD-EFGH", out)
        self.assertIn("url: https://mic-bridge.example/#pair=ABCD-EFGH", out)
        method, path, body, headers = fake.req
        self.assertEqual((method, path), ("POST", "/api/pair/new"))
        self.assertEqual(headers["Authorization"], "Bearer tok")
        self.assertEqual(json.loads(body), {"ttl": 120})
        self.assertTrue(fake.closed)

    def test_pair_local_onboarding_urls(self):
        cfg = Config(
            path=self.cfg_path, host="192.168.1.50", https_port=443,
            token="tok", tls_dns=["localhost"], tls_ips=["192.168.1.50", "127.0.0.1"],
            tls_source="local", onboarding_port=80,
        )
        save_config(cfg)

        class FakeResp:
            status = 200

            def read(self):
                return b'{"code": "WXYZ-2345", "expires_in": 120}'

        class FakeConn:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return FakeResp()

            def close(self):
                pass

        with mock.patch("mic_bridge.client.http.client.HTTPSConnection", return_value=FakeConn()):
            rc, out, err = self.run_cli([
                "--config", str(self.cfg_path), "pair", "--no-qr",
            ])
        self.assertEqual(rc, 0, err)
        self.assertIn("onboarding url: http://192.168.1.50/#pair=WXYZ-2345", out)
        self.assertIn("app url: https://192.168.1.50/#pair=WXYZ-2345", out)

    def test_pair_wildcard_onboarding_uses_lan_ip(self):
        cfg = Config(
            path=self.cfg_path, host="0.0.0.0", https_port=443,
            token="tok", tls_dns=["mic-bridge.example", "localhost"],
            tls_ips=["192.168.1.50", "127.0.0.1"],
            tls_source="local", onboarding_port=80,
        )
        save_config(cfg)
        with mock.patch("mic_bridge.setup.detect_lan_ip", return_value="192.168.1.50"):
            qr_url, https_url, fallback = client.pair_urls(cfg, "WXYZ-2345")
        self.assertEqual(qr_url, "http://192.168.1.50/#pair=WXYZ-2345")
        self.assertEqual(https_url, "https://mic-bridge.example/#pair=WXYZ-2345")
        self.assertIsNone(fallback)

    def test_pair_unreachable_server(self):
        cfg = Config(
            path=self.cfg_path, host="127.0.0.1", https_port=8443,
            token="tok", tls_dns=["localhost"], tls_ips=["127.0.0.1"],
        )
        save_config(cfg)
        with mock.patch("mic_bridge.client.http.client.HTTPSConnection", side_effect=OSError("down")):
            rc, out, err = self.run_cli(["--config", str(self.cfg_path), "pair", "--no-qr"])
        self.assertEqual(rc, 1)
        self.assertIn("could not reach", err)


if __name__ == "__main__":
    unittest.main()
