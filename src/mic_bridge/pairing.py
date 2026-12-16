"""Short-lived, single-use pairing codes for unlocking a phone."""

import re
import secrets
import threading
import time

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
DEFAULT_TTL = 120
MAX_CODES = 32
KEEP_USED_SECONDS = 3600


def normalize_code(code):
    if not isinstance(code, str):
        return ""
    return re.sub(r"[^A-Za-z0-9]", "", code).upper()


def format_code(raw):
    return f"{raw[:4]}-{raw[4:]}"


def generate_code():
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))


class PairingStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._codes = {}

    def create(self, ttl=DEFAULT_TTL, now=None):
        ts = time.time() if now is None else now
        ttl = int(ttl)
        with self._lock:
            for key, entry in list(self._codes.items()):
                if entry["exp"] + KEEP_USED_SECONDS <= ts:
                    del self._codes[key]
            pending = [
                (key, entry) for key, entry in self._codes.items()
                if entry["status"] == "pending" and entry["exp"] > ts
            ]
            while len(pending) >= MAX_CODES:
                oldest = min(pending, key=lambda item: item[1]["exp"])[0]
                del self._codes[oldest]
                pending = [item for item in pending if item[0] != oldest]
            while True:
                raw = generate_code()
                if raw not in self._codes:
                    break
            exp = ts + ttl
            self._codes[raw] = {
                "exp": exp,
                "status": "pending",
                "device_id": None,
            }
        return format_code(raw), exp

    def consume(self, code, now=None):
        key = normalize_code(code)
        if len(key) != CODE_LEN:
            return False
        ts = time.time() if now is None else now
        with self._lock:
            entry = self._codes.get(key)
            if not entry:
                return False
            if entry["status"] != "pending" or entry["exp"] <= ts:
                return False
            entry["status"] = "used"
            entry["used_at"] = ts
            return True

    def attach_device(self, code, device_id):
        key = normalize_code(code)
        with self._lock:
            entry = self._codes.get(key)
            if entry is not None and entry["status"] == "used":
                entry["device_id"] = device_id

    def status(self, code, now=None):
        key = normalize_code(code)
        ts = time.time() if now is None else now
        with self._lock:
            entry = self._codes.get(key)
            if not entry:
                return {"status": "unknown", "device_id": None}
            if entry["status"] == "used":
                return {"status": "used", "device_id": entry.get("device_id")}
            if entry["exp"] <= ts:
                return {"status": "expired", "device_id": None}
            return {"status": "pending", "device_id": None}

    def cancel(self, code):
        key = normalize_code(code)
        with self._lock:
            entry = self._codes.get(key)
            if entry is not None and entry["status"] == "pending":
                del self._codes[key]
                return True
        return False
