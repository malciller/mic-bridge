import unittest
from types import SimpleNamespace
from unittest import mock

from mic_bridge import inject


class TestInject(unittest.TestCase):
    def test_paste_terminal_enter_restores_clipboard(self):
        saved = ("text/plain", b"old")
        writes = []
        cmds = []

        def fake_write(data, mime=None):
            writes.append((data, mime))

        def fake_run_cmd(args, timeout=5, input_text=None):
            cmds.append(args)
            return SimpleNamespace(returncode=0, stderr="")

        with mock.patch.object(inject, "read_clipboard", return_value=saved), \
             mock.patch.object(inject, "write_clipboard", side_effect=fake_write), \
             mock.patch.object(inject, "run_cmd", side_effect=fake_run_cmd), \
             mock.patch.object(inject.time, "sleep"):
            chord = inject.paste_text("hello", terminal=True, send_enter=True)
        self.assertEqual(chord, "ctrl+shift+v")
        self.assertEqual(writes, [(b"hello", None), (b"old", "text/plain")])
        self.assertEqual(
            cmds[0],
            ["ydotool", "key", "-d", "5", "29:1", "42:1", "47:1", "47:0", "42:0", "29:0"],
        )
        self.assertEqual(cmds[1], ["ydotool", "key", "-d", "5", "28:1", "28:0"])

    def test_paste_normal_clears_clipboard_when_none_saved(self):
        cmds = []
        run = mock.Mock(return_value=SimpleNamespace(returncode=0, stderr=""))

        def fake_run_cmd(args, timeout=5, input_text=None):
            cmds.append(args)
            return SimpleNamespace(returncode=0, stderr="")

        with mock.patch.object(inject, "read_clipboard", return_value=None), \
             mock.patch.object(inject, "write_clipboard") as wc, \
             mock.patch.object(inject, "run_cmd", side_effect=fake_run_cmd), \
             mock.patch.object(inject.subprocess, "run", run), \
             mock.patch.object(inject.time, "sleep"):
            chord = inject.paste_text("hi")
        self.assertEqual(chord, "ctrl+v")
        self.assertEqual(cmds, [["ydotool", "key", "-d", "5", "29:1", "47:1", "47:0", "29:0"]])
        wc.assert_called_once_with(b"hi")
        self.assertEqual(run.call_args.args[0], ["wl-copy", "--clear"])

    def test_paste_error_still_restores(self):
        saved = ("text/plain", b"old")
        writes = []

        def fake_write(data, mime=None):
            writes.append((data, mime))

        with mock.patch.object(inject, "read_clipboard", return_value=saved), \
             mock.patch.object(inject, "write_clipboard", side_effect=fake_write), \
             mock.patch.object(inject, "run_cmd", return_value=SimpleNamespace(returncode=1, stderr="nope")), \
             mock.patch.object(inject.time, "sleep"):
            with self.assertRaises(RuntimeError) as ctx:
                inject.paste_text("hi")
        self.assertIn("ydotool failed", str(ctx.exception))
        self.assertEqual(writes[-1], (b"old", "text/plain"))

    def test_write_clipboard_failure(self):
        with mock.patch.object(inject.subprocess, "run", return_value=SimpleNamespace(returncode=1)):
            with self.assertRaises(RuntimeError):
                inject.write_clipboard(b"x")


if __name__ == "__main__":
    unittest.main()
