import json
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from mic_bridge.transcribe import transcribe_audio


def result(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


class TestTranscribe(unittest.TestCase):
    def test_success(self):
        payload = json.dumps({"status": "transcript", "text": "  hello world  "})
        with mock.patch("mic_bridge.transcribe.run_cmd", return_value=result(stdout=payload)) as run:
            text = transcribe_audio("/tmp/a.webm")
        self.assertEqual(text, "hello world")
        self.assertEqual(run.call_args.args[0], ["hex", "transcribe", "--json", "/tmp/a.webm"])

    def test_error_status(self):
        payload = json.dumps({"status": "error", "error": "no model"})
        with mock.patch("mic_bridge.transcribe.run_cmd", return_value=result(returncode=1, stdout=payload)):
            with self.assertRaises(RuntimeError) as ctx:
                transcribe_audio("/tmp/a.webm")
        self.assertIn("transcribe: no model", str(ctx.exception))

    def test_invalid_json_and_empty_text(self):
        with mock.patch("mic_bridge.transcribe.run_cmd", return_value=result(stdout="not json", stderr="bad")):
            with self.assertRaises(RuntimeError):
                transcribe_audio("/tmp/a.webm")
        empty = json.dumps({"status": "transcript", "text": "   "})
        with mock.patch("mic_bridge.transcribe.run_cmd", return_value=result(stdout=empty)):
            with self.assertRaises(RuntimeError) as ctx:
                transcribe_audio("/tmp/a.webm")
        self.assertIn("empty transcript", str(ctx.exception))

    def test_missing_hex_and_timeout(self):
        with mock.patch("mic_bridge.transcribe.run_cmd", side_effect=FileNotFoundError):
            with self.assertRaises(RuntimeError) as ctx:
                transcribe_audio("/tmp/a.webm")
        self.assertIn("hex not found", str(ctx.exception))
        with mock.patch("mic_bridge.transcribe.run_cmd", side_effect=subprocess.TimeoutExpired("hex", 1)):
            with self.assertRaises(RuntimeError) as ctx:
                transcribe_audio("/tmp/a.webm")
        self.assertIn("timed out", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
