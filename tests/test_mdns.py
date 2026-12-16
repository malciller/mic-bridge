import subprocess
import unittest
from unittest import mock

from mic_bridge.mdns import MdnsPublisher


class TestMdns(unittest.TestCase):
    def test_publish_with_avahi(self):
        class FakeProc:
            def __init__(self):
                self.returncode = None
                self.terminated = False

            def poll(self):
                return self.returncode

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def wait(self, timeout=None):
                return 0

        proc = FakeProc()
        with mock.patch("mic_bridge.mdns.shutil.which", side_effect=lambda n: "/usr/bin/avahi-publish" if n == "avahi-publish" else None), \
             mock.patch("mic_bridge.mdns.subprocess.Popen", return_value=proc) as popen, \
             mock.patch("mic_bridge.mdns.time.sleep"):
            pub = MdnsPublisher("mic.bridge.local", "192.168.1.50")
            self.assertTrue(pub.start())
        args = popen.call_args.args[0]
        self.assertEqual(args[:4], ["/usr/bin/avahi-publish", "-a", "-R", "mic.bridge.local"])
        self.assertEqual(args[4], "192.168.1.50")
        pub.stop()
        self.assertTrue(proc.terminated)
        self.assertIsNone(pub.proc)

    def test_missing_avahi(self):
        with mock.patch("mic_bridge.mdns.shutil.which", return_value=None):
            pub = MdnsPublisher("mic.bridge.local", "192.168.1.50")
            self.assertFalse(pub.start())
            self.assertIsNone(pub.proc)

    def test_early_exit_reports_failure(self):
        class DeadProc:
            def poll(self):
                return 1

        with mock.patch("mic_bridge.mdns.shutil.which", return_value="/usr/bin/avahi-publish"), \
             mock.patch("mic_bridge.mdns.subprocess.Popen", return_value=DeadProc()), \
             mock.patch("mic_bridge.mdns.time.sleep"):
            pub = MdnsPublisher("mic.bridge.local", "192.168.1.50")
            self.assertFalse(pub.start())
            self.assertIsNone(pub.proc)

    def test_popen_oserror(self):
        with mock.patch("mic_bridge.mdns.shutil.which", return_value="/usr/bin/avahi-publish"), \
             mock.patch("mic_bridge.mdns.subprocess.Popen", side_effect=OSError("nope")):
            pub = MdnsPublisher("mic.bridge.local", "192.168.1.50")
            self.assertFalse(pub.start())


if __name__ == "__main__":
    unittest.main()
