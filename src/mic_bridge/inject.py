import subprocess
import time

from .util import log, run_cmd

CLIPBOARD_PREFERRED_TYPES = (
    "text/plain;charset=utf-8",
    "UTF8_STRING",
    "text/plain",
    "STRING",
    "text/html",
    "image/png",
)


def read_clipboard():
    """Capture the current clipboard's best available representation, if any."""
    try:
        types_res = subprocess.run(
            ["wl-paste", "--list-types"],
            capture_output=True,
            timeout=3,
            check=False,
        )
        if types_res.returncode != 0:
            return None
        types = types_res.stdout.decode("utf-8", "replace").splitlines()
        if not types:
            return None
        chosen = None
        for pref in CLIPBOARD_PREFERRED_TYPES:
            if pref in types:
                chosen = pref
                break
        if chosen is None:
            chosen = types[0]
        data_res = subprocess.run(
            ["wl-paste", "--no-newline", "--type", chosen],
            capture_output=True,
            timeout=3,
            check=False,
        )
        if data_res.returncode != 0:
            return None
        return chosen, data_res.stdout
    except Exception as exc:
        log(f"could not preserve clipboard: {exc}")
        return None


def write_clipboard(data, mime=None):
    args = ["wl-copy"]
    if mime:
        args += ["--type", mime]
    # wl-copy forks a helper that keeps serving the selection and inherits its
    # stdio; use DEVNULL so subprocess.run() doesn't wait on the helper's pipes.
    res = subprocess.run(
        args,
        input=data,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError("wl-copy failed")


def restore_clipboard(saved):
    try:
        if saved is None:
            subprocess.run(["wl-copy", "--clear"], capture_output=True, timeout=3, check=False)
        else:
            mime, data = saved
            write_clipboard(data, mime)
        log("clipboard restored")
    except Exception as exc:
        log(f"clipboard restore failed: {exc}")


def paste_text(text, terminal=False, send_enter=False):
    """Temporarily put text on the clipboard, send paste (+ optional Enter), restore clipboard."""
    chord = "ctrl+shift+v" if terminal else "ctrl+v"
    saved_clipboard = read_clipboard()
    log(
        f"inject chars={len(text)} terminal={terminal} chord={chord} "
        f"enter={send_enter} clipboard_saved={bool(saved_clipboard)}"
    )

    write_clipboard(text.encode("utf-8"))
    time.sleep(0.15)

    # KEY_LEFTCTRL=29, KEY_LEFTSHIFT=42, KEY_V=47, KEY_ENTER=28
    if terminal:
        keys = ["29:1", "42:1", "47:1", "47:0", "42:0", "29:0"]
    else:
        keys = ["29:1", "47:1", "47:0", "29:0"]
    try:
        res = run_cmd(["ydotool", "key", "-d", "5", *keys], timeout=5)
        if res.returncode != 0:
            raise RuntimeError(f"ydotool failed: {res.stderr.strip()}")
        if send_enter:
            time.sleep(0.15)
            res = run_cmd(["ydotool", "key", "-d", "5", "28:1", "28:0"], timeout=5)
            if res.returncode != 0:
                raise RuntimeError(f"ydotool enter failed: {res.stderr.strip()}")
        # Give the focused app time to request the clipboard contents, then put
        # the user's previous clipboard back.
        time.sleep(0.45)
    finally:
        restore_clipboard(saved_clipboard)
    return chord
