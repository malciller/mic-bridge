import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from mic_bridge import mic as mic_mod
from mic_bridge.mic import MicBusy, MicSession, _mic_watchdog


class FakeProc:
    def __init__(self):
        self.returncode = None
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def kill(self):
        self.killed = True
        self.returncode = -9


class FakePactl:
    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on

    def __call__(self, *args, timeout=5):
        self.calls.append(args)
        if self.fail_on and args[:2] == self.fail_on:
            raise RuntimeError("boom")
        if args[0] == "load-module":
            return "mod-0" if args[1] == "module-null-sink" else "mod-1"
        if args[0] == "get-default-source":
            return "alsa_output.default"
        return ""


class TestMic(unittest.TestCase):
    def setUp(self):
        mic_mod.MIC_SESSION = None

    def tearDown(self):
        mic_mod.MIC_SESSION = None

    def test_session_start_write_stop(self):
        fake = FakePactl()
        proc = FakeProc()
        with mock.patch.object(mic_mod, "pactl", side_effect=fake), \
             mock.patch.object(mic_mod.subprocess, "Popen", return_value=proc) as popen:
            session = MicSession()
            session.start()
            self.assertTrue(session.sink.startswith("mic_bridge_mic_"))
            self.assertEqual(session.source, f"{session.sink}_src")
            load_calls = [c for c in fake.calls if c[0] == "load-module"]
            self.assertEqual(load_calls[0][1], "module-null-sink")
            self.assertIn(f"sink_name={session.sink}", load_calls[0])
            self.assertIn("""sink_properties='device.description="Mic Bridge"'""", load_calls[0])
            self.assertEqual(load_calls[1][1], "module-remap-source")
            self.assertIn(f"master={session.sink}.monitor", load_calls[1])
            self.assertIn(f"source_name={session.source}", load_calls[1])
            self.assertIn("""source_properties='device.description="Mic Bridge"'""", load_calls[1])
            self.assertIn(("set-default-source", session.source), fake.calls)
            pa_args = popen.call_args.args[0]
            self.assertEqual(pa_args[0], "paplay")
            self.assertIn("--format=s16le", pa_args)
            self.assertIn("--stream-name=Mic Bridge", pa_args)
            self.assertEqual(pa_args[-2:], ["-d", session.sink])
            self.assertEqual(popen.call_args.kwargs["stdin"], session.fifo_file)
            fifo_path = session.fifo_path
            fifo_dir = os.path.dirname(fifo_path)
            self.assertTrue(os.path.exists(fifo_path))
            session.write(b"\x00\x01" * 100)
            self.assertEqual(session.bytes, 200)
            session.stop()
            self.assertTrue(session.stopped.is_set())
            self.assertFalse(os.path.exists(fifo_path))
            self.assertFalse(os.path.exists(fifo_dir))
            self.assertIn(("unload-module", "mod-1"), fake.calls)
            self.assertIn(("unload-module", "mod-0"), fake.calls)
            self.assertEqual(fake.calls[-1], ("set-default-source", "alsa_output.default"))
            unload_idx = [i for i, c in enumerate(fake.calls) if c[0] == "unload-module"]
            self.assertLess(unload_idx[0], unload_idx[1])
            self.assertEqual(proc.returncode, 0)
            session.stop()  # idempotent

    def test_names_are_unique_per_session(self):
        a = MicSession()
        b = MicSession()
        self.assertNotEqual(a.sink, b.sink)
        self.assertNotEqual(a.source, b.source)

    def test_mic_start_busy_and_snapshot(self):
        fake = FakePactl()
        with mock.patch.object(mic_mod, "pactl", side_effect=fake), \
             mock.patch.object(mic_mod.subprocess, "Popen", return_value=FakeProc()):
            s1 = mic_mod.mic_start()
            self.assertEqual(mic_mod.mic_snapshot()["live"], True)
            with self.assertRaises(MicBusy):
                mic_mod.mic_start()
            self.assertTrue(mic_mod.mic_stop(s1))
            self.assertEqual(mic_mod.mic_snapshot(), {"live": False, "seconds": 0})
            self.assertIsNone(mic_mod.MIC_SESSION)
            s2 = mic_mod.mic_start()
            self.assertNotEqual(s1.sink, s2.sink)
            mic_mod.mic_stop(s2)

    def test_start_failure_unloads_partial_modules(self):
        fake = FakePactl(fail_on=("load-module", "module-remap-source"))
        with mock.patch.object(mic_mod, "pactl", side_effect=fake), \
             mock.patch.object(mic_mod.subprocess, "Popen", return_value=FakeProc()):
            with self.assertRaises(RuntimeError):
                mic_mod.mic_start()
        self.assertIsNone(mic_mod.MIC_SESSION)
        self.assertIn(("unload-module", "mod-0"), fake.calls)

    def test_write_oserror_becomes_runtime_error(self):
        fake = FakePactl()
        with mock.patch.object(mic_mod, "pactl", side_effect=fake), \
             mock.patch.object(mic_mod.subprocess, "Popen", return_value=FakeProc()):
            session = MicSession()
            session.start()
            try:
                with mock.patch.object(mic_mod.os, "write", side_effect=OSError("bad fd")):
                    with self.assertRaises(RuntimeError) as ctx:
                        session.write(b"\x00\x00")
                self.assertIn("audio pipe write failed", str(ctx.exception))
            finally:
                session.stop()

    def test_mkfifo_failure_removes_temp_dir(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        dirpath = os.path.join(base.name, "mic-bridge-test")
        os.mkdir(dirpath)
        with mock.patch.object(mic_mod.tempfile, "mkdtemp", return_value=dirpath), \
             mock.patch.object(mic_mod.os, "mkfifo", side_effect=OSError("no fifo")):
            with self.assertRaises(OSError):
                mic_mod.mic_start()
        self.assertFalse(os.path.exists(dirpath))
        self.assertIsNone(mic_mod.MIC_SESSION)

    def test_watchdog_stops_stale_session(self):
        class FakeEvent:
            def __init__(self):
                self.flag = False

            def is_set(self):
                return self.flag

            def wait(self, timeout):
                return self.flag

            def set(self):
                self.flag = True

        class FakeSession:
            def __init__(self):
                self.stopped = FakeEvent()
                self.last_rx = time.time() - (mic_mod.MIC_STALE_SECONDS + 5)
                self.stop_calls = 0
                self.bytes = 0
                self.started = time.time()

            def stop(self):
                self.stop_calls += 1
                self.stopped.set()

        session = FakeSession()
        _mic_watchdog(session)
        self.assertEqual(session.stop_calls, 1)
        self.assertTrue(session.stopped.is_set())

    def test_watchdog_leaves_fresh_session(self):
        class FakeSession:
            def __init__(self):
                self.stopped = threading.Event()
                self.last_rx = time.time()
                self.stop_calls = 0
                self.waits = 0

            def stop(self):
                self.stop_calls += 1
                self.stopped.set()

        session = FakeSession()
        orig_wait = session.stopped.wait

        def wait(timeout):
            session.waits += 1
            if session.waits >= 2:
                session.stopped.set()
            return session.stopped.is_set()

        session.stopped.wait = wait
        _mic_watchdog(session)
        self.assertEqual(session.stop_calls, 0)
        self.assertIsNotNone(orig_wait)


if __name__ == "__main__":
    unittest.main()
