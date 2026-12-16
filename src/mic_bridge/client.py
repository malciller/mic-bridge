"""Client helpers shared by the CLI and tray UI."""

import http.client
import json
import shutil
import ssl
import subprocess
import urllib.parse

from .config import public_host


class ClientError(RuntimeError):
    pass


def _connection(config):
    host = config.host
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    try:
        ctx = ssl.create_default_context(cafile=str(config.ca_cert_path))
    except OSError:
        ctx = ssl.create_default_context()
    return http.client.HTTPSConnection(host, config.https_port, context=ctx, timeout=10)


def api(config, method, path, body=None, timeout=10):
    conn = None
    try:
        conn = _connection(config)
        headers = {"Authorization": f"Bearer {config.token}"}
        data = None
        if body is not None:
            data = json.dumps(body)
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=data, headers=headers)
        res = conn.getresponse()
        raw = res.read()
        status = res.status
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        raise ClientError(
            f"could not reach https://{config.host}:{config.https_port}/ ({exc})"
        ) from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    if status != 200:
        detail = raw.decode("utf-8", "replace").strip()[:200]
        raise ClientError(f"HTTP {status}: {detail}")
    try:
        return json.loads(raw)
    except Exception:
        raise ClientError("invalid server response") from None


def pair_new(config, ttl=120):
    return api(config, "POST", "/api/pair/new", {"ttl": int(ttl)})


def pair_status(config, code):
    return api(config, "GET", "/api/pair/status?code=" + urllib.parse.quote(code))


def pair_cancel(config, code):
    return api(config, "POST", "/api/pair/cancel", {"code": code})


def devices(config):
    return api(config, "GET", "/api/devices").get("devices", [])


def forget_device(config, device_id):
    return api(config, "POST", "/api/devices/forget", {"id": device_id})


def _onboarding_host(config):
    host = config.host
    if host in ("0.0.0.0", "::", "", "127.0.0.1", "::1"):
        from .setup import detect_lan_ip
        return detect_lan_ip() or "127.0.0.1"
    return host


def pair_urls(config, code, override=None):
    if override:
        base = override.strip()
        if not base.endswith("/"):
            base += "/"
        url = base + "#pair=" + code
        return url, url, None
    host = public_host(config)
    port = "" if config.https_port == 443 else f":{config.https_port}"
    https_url = f"https://{host}{port}/#pair={code}"
    if config.onboarding_port and config.tls_source == "local":
        on_host = _onboarding_host(config)
        on_port = "" if config.onboarding_port == 80 else f":{config.onboarding_port}"
        onboarding_url = f"http://{on_host}{on_port}/#pair={code}"
        return onboarding_url, https_url, None
    return https_url, https_url, None


def qr_png(url):
    exe = shutil.which("qrencode")
    if not exe:
        raise ClientError("qrencode not found")
    res = subprocess.run(
        [exe, "-t", "PNG", "-o", "-", url],
        capture_output=True, check=False,
    )
    if res.returncode != 0 or not res.stdout:
        raise ClientError("qr generation failed")
    return res.stdout
