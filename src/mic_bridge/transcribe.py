import json
import subprocess

from .util import run_cmd

AUDIO_EXT = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/x-pn-wav": ".wav",
    "audio/flac": ".flac",
}


def transcribe_audio(path, timeout=180):
    try:
        res = run_cmd(["hex", "transcribe", "--json", path], timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError("transcribe failed: hex not found on PATH") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("transcribe failed: hex timed out") from None
    out = res.stdout.strip()
    try:
        data = json.loads(out)
    except Exception:
        detail = (res.stderr or out or "no output").strip()
        raise RuntimeError(f"transcribe failed: {detail[:200]}")
    if res.returncode != 0 or data.get("status") != "transcript":
        detail = (data.get("error") or res.stderr or data.get("status") or "?").strip()
        raise RuntimeError(f"transcribe: {detail[:200]}")
    text = (data.get("text") or "").strip()
    if not text:
        raise RuntimeError("transcribe: empty transcript")
    return text
