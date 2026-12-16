import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mic_bridge.config import (
    Config,
    ConfigError,
    default_config_path,
    derive_sans,
    load_config,
    save_config,
)


class TestConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cfg" / "config.json"

    def test_save_load_roundtrip_and_perms(self):
        cfg = Config(
            path=self.path,
            host="100.64.0.10",
            https_port=443,
            token="tok-abc",
            tls_dns=["mic.test", "localhost"],
            tls_ips=["100.64.0.10", "127.0.0.1"],
        )
        save_config(cfg)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.path.parent).st_mode), 0o700)
        loaded = load_config(self.path)
        self.assertEqual(loaded.host, "100.64.0.10")
        self.assertEqual(loaded.https_port, 443)
        self.assertEqual(loaded.token, "tok-abc")
        self.assertEqual(loaded.tls_dns, ["mic.test", "localhost"])
        self.assertEqual(loaded.tls_ips, ["100.64.0.10", "127.0.0.1"])
        self.assertEqual(loaded.cert_path, self.path.parent / "tls.crt")
        self.assertEqual(loaded.key_path, self.path.parent / "tls.key")

    def test_save_config_preserves_existing_parent_mode(self):
        parent = Path(self.tmp.name) / "existing"
        parent.mkdir()
        os.chmod(parent, 0o755)
        cfg = Config(path=parent / "config.json", token="tok")
        save_config(cfg)
        self.assertEqual(stat.S_IMODE(os.stat(parent).st_mode), 0o755)
        self.assertEqual(stat.S_IMODE(os.stat(cfg.path).st_mode), 0o600)

    def test_missing_config_raises(self):
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_invalid_config_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"token": "", "https_port": 443}')
        with self.assertRaises(ConfigError):
            load_config(self.path)
        self.path.write_text('{"token": "x", "https_port": 99999}')
        with self.assertRaises(ConfigError):
            load_config(self.path)
        self.path.write_text("not json")
        with self.assertRaises(ConfigError):
            load_config(self.path)

    def test_tls_sans_default_to_host(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"host": "100.64.0.10", "https_port": 443, "token": "x"}')
        cfg = load_config(self.path)
        self.assertEqual(cfg.tls_dns, ["localhost"])
        self.assertEqual(cfg.tls_ips, ["100.64.0.10", "127.0.0.1"])

    def test_derive_sans(self):
        self.assertEqual(derive_sans("100.64.0.10"), (["localhost"], ["100.64.0.10", "127.0.0.1"]))
        self.assertEqual(
            derive_sans("mic.example.ts.net"),
            (["mic.example.ts.net", "localhost"], ["127.0.0.1"]),
        )

    def test_default_config_path_env(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            expected = Path.home() / ".config" / "mic-bridge" / "config.json"
            self.assertEqual(default_config_path(), expected)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/tmp/xdg"}, clear=True):
            self.assertEqual(default_config_path(), Path("/tmp/xdg/mic-bridge/config.json"))
        with mock.patch.dict(os.environ, {"MIC_BRIDGE_CONFIG": "/tmp/custom.json"}, clear=True):
            self.assertEqual(default_config_path(), Path("/tmp/custom.json"))


if __name__ == "__main__":
    unittest.main()
