import hashlib
import hmac
import time

COOKIE_NAME = "mic_bridge_auth"
COOKIE_TTL = 30 * 24 * 3600


def _sign(token, device_id, exp):
    msg = f"mic-bridge-session:{device_id}:{exp}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def issue_session(token, device_id="", ttl=COOKIE_TTL, now=None):
    ts = int(time.time() if now is None else now)
    exp = ts + int(ttl)
    return f"{device_id}.{exp}.{_sign(token, device_id, exp)}"


def session_device(token, value, now=None):
    if not isinstance(value, str):
        return None
    parts = value.split(".", 2)
    if len(parts) != 3:
        return None
    device_id, exp_s, sig = parts
    try:
        exp = int(exp_s)
    except ValueError:
        return None
    ts = int(time.time() if now is None else now)
    if exp < ts:
        return None
    if not hmac.compare_digest(sig, _sign(token, device_id, exp)):
        return None
    return device_id


def verify_session(token, value, now=None):
    return session_device(token, value, now=now) is not None
