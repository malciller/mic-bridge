"""Publish the LAN hostname alias over mDNS via Avahi (no router DNS config)."""

import shutil
import subprocess
import time

from .util import log


class MdnsPublisher:
    def __init__(self, alias, address):
        self.alias = alias
        self.address = address
        self.proc = None

    def start(self):
        exe = shutil.which("avahi-publish") or shutil.which("avahi-publish-address")
        if not exe:
            log(f"mdns: avahi-publish not found; {self.alias} not published")
            return False
        try:
            self.proc = subprocess.Popen(
                [exe, "-a", "-R", self.alias, self.address],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            log(f"mdns: failed to start avahi-publish: {exc}")
            self.proc = None
            return False
        time.sleep(0.2)
        if self.proc.poll() is not None:
            log(f"mdns: could not publish {self.alias} -> {self.address}")
            self.proc = None
            return False
        log(f"mdns: {self.alias} -> {self.address}")
        return True

    def stop(self):
        if self.proc is None:
            return
        try:
            self.proc.terminate()
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        except OSError:
            pass
        self.proc = None
