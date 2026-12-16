import http.client
import plistlib
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from mic_bridge.config import Config, save_config
from mic_bridge.onboarding import OnboardingServer, mobileconfig_bytes
from mic_bridge.tls import cert_fingerprint_sha256, ensure_ca


@unittest.skipUnless(shutil.which("openssl"), "openssl required")
class TestOnboarding(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Config(
            path=Path(self.tmp.name) / "cfg" / "config.json",
            host="127.0.0.1",
            https_port=8443,
            token="secret-token",
            tls_dns=["localhost"],
            tls_ips=["127.0.0.1"],
            tls_source="local",
            onboarding_port=80,
        )
        save_config(self.cfg)
        ensure_ca(self.cfg)
        self.server = OnboardingServer(("127.0.0.1", 0), self.cfg)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
        headers = {k.lower(): v for k, v in r.getheaders()}
        status = r.status
        c.close()
        return status, headers, body

    def test_index_page(self):
        status, headers, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        text = body.decode()
        self.assertIn("httpsPort = \"8443\"", text)
        self.assertIn("/mic-bridge-helper-", text)
        self.assertIn(".apk", text)
        self.assertIn("/onboarding.mobileconfig", text)
        self.assertNotIn(self.cfg.token, text)
        self.assertNotIn("__HTTPS_PORT__", text)
        self.assertNotIn("__HELPER_VERSION__", text)
        self.assertIn("package=dev.micbridge.helper", text)
        self.assertIn("S.browser_fallback_url=", text)
        self.assertNotIn("data=package:", text)

    def test_ca_download(self):
        status, headers, body = self.request("/ca.crt")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/x-x509-ca-cert")
        self.assertEqual(body, self.cfg.ca_cert_path.read_bytes())

    def test_mobileconfig(self):
        data = mobileconfig_bytes(self.cfg)
        profile = plistlib.loads(data)
        self.assertEqual(profile["PayloadType"], "Configuration")
        payload = profile["PayloadContent"][0]
        self.assertEqual(payload["PayloadType"], "com.apple.security.root")
        self.assertIsInstance(payload["PayloadCertificate"], bytes)
        status, headers, body = self.request("/onboarding.mobileconfig")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/x-apple-aspen-config")
        self.assertEqual(body, data)

    def test_ca_der_download(self):
        import ssl
        status, headers, body = self.request("/ca.der")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/pkix-cert")
        expected = ssl.PEM_cert_to_DER_cert(self.cfg.ca_cert_path.read_text())
        self.assertEqual(body, expected)

    def test_helper_apk_download(self):
        from importlib.resources import files
        apk = files("mic_bridge") / "static" / "mic-bridge-helper.apk"
        status, headers, body = self.request("/mic-bridge-helper.apk")
        if not apk.is_file():
            self.assertEqual(status, 404)
            return
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/vnd.android.package-archive")
        self.assertTrue(body.startswith(b"PK"))

    def test_unknown_path(self):
        status, _, _ = self.request("/api/send")
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
