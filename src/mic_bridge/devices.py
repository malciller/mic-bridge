"""Small persistent registry of devices linked to this bridge."""

import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

ONLINE_SECONDS = 300
SAVE_THROTTLE_SECONDS = 5


class DeviceStore:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._devices = {}
        self._last_save = 0.0
        self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(raw, dict) and isinstance(raw.get("devices"), list):
            for item in raw["devices"]:
                if isinstance(item, dict) and item.get("id"):
                    self._devices[item["id"]] = item

    def _save_locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(prefix=".devices-", dir=self.path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"devices": list(self._devices.values())}, f, indent=2)
                f.write("\n")
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self._last_save = time.time()

    def _find_stable_locked(self, stable_key):
        if not stable_key:
            return None
        for device in self._devices.values():
            if device.get("stable_key") == stable_key:
                return device
        return None

    def record(self, name, kind="", method="", ip="", user_agent="", stable_key=None, now=None):
        ts = time.time() if now is None else now
        with self._lock:
            device = self._find_stable_locked(stable_key)
            if device is None:
                device = {
                    "id": secrets.token_hex(6),
                    "stable_key": stable_key,
                    "created_at": ts,
                }
                self._devices[device["id"]] = device
            device.update({
                "name": name or device.get("name") or "Device",
                "kind": kind or device.get("kind") or "",
                "method": method or device.get("method") or "",
                "ip": ip or device.get("ip") or "",
                "user_agent": user_agent or device.get("user_agent") or "",
                "last_seen": ts,
            })
            self._save_locked()
            return dict(device)

    def touch(self, device_id, now=None):
        ts = time.time() if now is None else now
        with self._lock:
            device = self._devices.get(device_id)
            if device is None:
                return None
            device["last_seen"] = ts
            if ts - self._last_save >= SAVE_THROTTLE_SECONDS:
                self._save_locked()
            return dict(device)

    def get(self, device_id):
        with self._lock:
            device = self._devices.get(device_id)
            return dict(device) if device else None

    def list(self, now=None):
        ts = time.time() if now is None else now
        with self._lock:
            out = []
            for device in self._devices.values():
                item = dict(device)
                item["online"] = ts - float(item.get("last_seen") or 0) <= ONLINE_SECONDS
                out.append(item)
        out.sort(key=lambda d: float(d.get("last_seen") or 0), reverse=True)
        return out

    def remove(self, device_id):
        with self._lock:
            existed = self._devices.pop(device_id, None) is not None
            if existed:
                self._save_locked()
            return existed
