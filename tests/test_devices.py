import tempfile
import unittest
from pathlib import Path

from mic_bridge.devices import DeviceStore


class TestDevices(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "cfg" / "devices.json"

    def test_record_list_persist_and_online(self):
        store = DeviceStore(self.path)
        d1 = store.record(
            name="Android phone", kind="android", method="pairing code",
            ip="192.168.1.50", user_agent="UA", now=1000,
        )
        self.assertTrue(d1["id"])
        self.assertTrue(self.path.exists())
        listed = store.list(now=1100)
        self.assertEqual(len(listed), 1)
        self.assertTrue(listed[0]["online"])
        self.assertFalse(store.list(now=2000)[0]["online"])
        store2 = DeviceStore(self.path)
        self.assertEqual(store2.list(now=1100)[0]["name"], "Android phone")

    def test_stable_key_dedupes_and_touch(self):
        store = DeviceStore(self.path)
        a = store.record(name="cals-z-fold7", kind="android", method="tailscale",
                         ip="100.64.0.2", stable_key="node-1", now=1000)
        b = store.record(name="cals-z-fold7", kind="android", method="tailscale",
                         ip="100.64.0.2", stable_key="node-1", now=1050)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(store.list(now=1050)), 1)
        self.assertIsNone(store.touch("nope"))
        touched = store.touch(a["id"], now=1200)
        self.assertEqual(touched["last_seen"], 1200)
        self.assertTrue(store.remove(a["id"]))
        self.assertFalse(store.remove(a["id"]))
        self.assertEqual(store.list(now=1200), [])

    def test_malformed_file_ignored(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("not json")
        store = DeviceStore(self.path)
        self.assertEqual(store.list(), [])


if __name__ == "__main__":
    unittest.main()
