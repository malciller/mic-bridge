"""Phone-as-microphone: stream the phone's mic as a real PulseAudio input."""

import os
import secrets
import socket
import subprocess
import tempfile
import threading
import time

from .util import log, run_cmd

DESCRIPTION = "Mic Bridge"
MIC_PREFIX = "mic_bridge_mic"
MIC_RATE = 48000
MIC_STALE_SECONDS = 10

MIC_LOCK = threading.Lock()
MIC_SESSION = None


class MicBusy(Exception):
    pass


def pactl(*args, timeout=5):
    res = run_cmd(["pactl", *args], timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(f"pactl {' '.join(args)}: {res.stderr.strip()[:160]}")
    return res.stdout.strip()


def _new_names():
    suffix = f"{os.getpid()}_{secrets.token_hex(3)}"
    sink = f"{MIC_PREFIX}_{suffix}"
    return sink, f"{sink}_src"


class MicSession:
    """One live phone-mic stream: null sink + remapped source + paplay feed."""

    def __init__(self):
        self.sink, self.source = _new_names()
        self.stopped = threading.Event()
        self._io_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self.started = time.time()
        self.last_rx = time.time()
        self.bytes = 0
        self.modules = []
        self.prev_source = None
        self.fifo_fd = None
        self.fifo_file = None
        self.fifo_path = None
        self.proc = None
        self.socket = None

    def start(self):
        dirpath = tempfile.mkdtemp(prefix="mic-bridge-")
        self.fifo_path = os.path.join(dirpath, "audio.fifo")
        os.mkfifo(self.fifo_path)
        mid = pactl(
            "load-module", "module-null-sink",
            f"sink_name={self.sink}",
            f"""sink_properties='device.description="{DESCRIPTION}"'""",
        )
        self.modules.append(mid)
        mid = pactl(
            "load-module", "module-remap-source",
            f"master={self.sink}.monitor",
            f"source_name={self.source}",
            f"""source_properties='device.description="{DESCRIPTION}"'""",
        )
        self.modules.append(mid)
        # FIFO opened read-write: always succeeds immediately and avoids the
        # ENXIO race against paplay startup. Non-blocking makes the write
        # loop's backpressure deadline meaningful.
        self.fifo_fd = os.open(self.fifo_path, os.O_RDWR | os.O_NONBLOCK)
        self.fifo_file = os.fdopen(self.fifo_fd, "rb")
        self.proc = subprocess.Popen(
            ["paplay", "--raw", f"--rate={MIC_RATE}", "--channels=1",
             "--format=s16le", f"--stream-name={DESCRIPTION}", "-d", self.sink],
            stdin=self.fifo_file,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            self.prev_source = pactl("get-default-source") or None
        except RuntimeError:
            self.prev_source = None
        pactl("set-default-source", self.source)

    def write(self, data):
        with self._io_lock:
            if self.stopped.is_set():
                raise RuntimeError("mic session stopped")
            if self.proc is None or self.proc.poll() is not None:
                raise RuntimeError("paplay exited")
            self.last_rx = time.time()
            self.bytes += len(data)
            view = memoryview(data)
            deadline = time.time() + 2.0
            while view:
                if self.stopped.is_set():
                    raise RuntimeError("mic session stopped")
                try:
                    view = view[os.write(self.fifo_fd, view):]
                except BlockingIOError:
                    if time.time() > deadline:
                        raise RuntimeError("audio pipe backed up")
                    time.sleep(0.005)
                except (OSError, ValueError) as exc:
                    raise RuntimeError(f"audio pipe write failed: {exc}") from None

    def stop(self):
        with self._stop_lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            if self.socket is not None:
                try:
                    self.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            with self._io_lock:
                try:
                    if self.fifo_file is not None:
                        self.fifo_file.close()
                        self.fifo_file = None
                        self.fifo_fd = None
                except OSError:
                    pass
            if self.proc is not None:
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                self.proc = None
            for mid in reversed(self.modules):
                try:
                    pactl("unload-module", mid)
                except RuntimeError:
                    pass
            self.modules = []
            if self.prev_source:
                try:
                    pactl("set-default-source", self.prev_source)
                except RuntimeError:
                    pass
            if self.fifo_path is not None:
                try:
                    os.unlink(self.fifo_path)
                except OSError:
                    pass
                try:
                    os.rmdir(os.path.dirname(self.fifo_path))
                except OSError:
                    pass
                self.fifo_path = None


def _mic_watchdog(session):
    # A live page streams continuously; silence this long means the stream died.
    while not session.stopped.is_set():
        if session.stopped.wait(2):
            break
        if time.time() - session.last_rx > MIC_STALE_SECONDS:
            log(f"mic stale (no audio for {MIC_STALE_SECONDS}s); closing")
            mic_stop(session)


def mic_start():
    global MIC_SESSION
    with MIC_LOCK:
        if MIC_SESSION is not None and not MIC_SESSION.stopped.is_set():
            raise MicBusy("mic already live")
        session = MicSession()
        try:
            session.start()
        except Exception:
            session.stop()
            raise
        MIC_SESSION = session
        threading.Thread(target=_mic_watchdog, args=(session,), daemon=True).start()
        log(f"mic live (source={session.source} set as default)")
        return session


def mic_stop(session=None):
    """Stop a session (or the live one); returns whether anything was live."""
    global MIC_SESSION
    with MIC_LOCK:
        target = session if session is not None else MIC_SESSION
        was = target is not None and not target.stopped.is_set()
        if target is not None:
            target.stop()
        if session is None or MIC_SESSION is session:
            MIC_SESSION = None
        if was:
            log(f"mic stopped bytes={target.bytes} "
                f"seconds={int(time.time() - target.started)}")
        return was


def mic_snapshot():
    with MIC_LOCK:
        session = MIC_SESSION
        live = session is not None and not session.stopped.is_set()
        seconds = int(time.time() - session.started) if live else 0
    return {"live": live, "seconds": seconds}
