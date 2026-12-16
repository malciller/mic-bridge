"""Plain-HTTP onboarding page for LAN-only installs.

Only serves the public local CA, an Apple root-cert profile, and a static
instruction page. The app, API, microphone and auth endpoints are HTTPS-only.
"""

import html
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
import plistlib
import ssl
import time
import urllib.parse
import uuid
from pathlib import Path

from .tls import cert_fingerprint_sha256
from .util import log


def helper_version():
    try:
        raw = (files("mic_bridge") / "static" / "mic-bridge-helper.version").read_text(
            encoding="utf-8"
        ).strip()
    except OSError:
        return "latest"
    clean = "".join(ch for ch in raw if ch.isalnum() or ch in "._-")
    return clean or "latest"


def onboard_html(config):
    template = (files("mic_bridge") / "static" / "onboard.html").read_text(encoding="utf-8")
    https_port = "" if config.https_port == 443 else str(config.https_port)
    fingerprint = cert_fingerprint_sha256(config.ca_cert_path)
    return (
        template.replace("__HTTPS_PORT__", https_port)
        .replace("__FINGERPRINT__", html.escape(fingerprint))
        .replace("__HELPER_VERSION__", helper_version())
        .encode("utf-8")
    )


def mobileconfig_bytes(config):
    pem = config.ca_cert_path.read_text(encoding="utf-8")
    der = ssl.PEM_cert_to_DER_cert(pem)
    cert_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"mic-bridge-ca-{config.ca_cert_path.stat().st_mtime_ns}")).upper()
    profile_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"mic-bridge-profile-{cert_uuid}")).upper()
    payload = {
        "PayloadContent": [{
            "PayloadCertificate": der,
            "PayloadCertificateFileName": "mic-bridge-ca.crt",
            "PayloadDescription": "mic-bridge local root CA",
            "PayloadDisplayName": "mic-bridge CA",
            "PayloadIdentifier": "local.mic-bridge.ca",
            "PayloadType": "com.apple.security.root",
            "PayloadUUID": cert_uuid,
            "PayloadVersion": 1,
        }],
        "PayloadDescription": "Trusts the mic-bridge local CA for the phone microphone PWA",
        "PayloadDisplayName": "mic-bridge CA",
        "PayloadIdentifier": "local.mic-bridge.profile",
        "PayloadOrganization": "mic-bridge",
        "PayloadRemovalDisallowed": False,
        "PayloadType": "Configuration",
        "PayloadUUID": profile_uuid,
        "PayloadVersion": 1,
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML)


class OnboardingHandler(BaseHTTPRequestHandler):
    server_version = "mic-bridge-onboarding/1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, content_type, body, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        config = self.server.config
        ua = (self.headers.get("User-Agent") or "")[:160]
        log(f"onboarding HTTP {self.client_address[0]} GET {path} ua={ua!r}")
        if path in ("/", "/index.html"):
            self._send(200, "text/html; charset=utf-8", onboard_html(config))
            return
        if path == "/ca.crt":
            try:
                data = Path(config.ca_cert_path).read_bytes()
            except OSError:
                self._send(404, "text/plain", "no ca")
                return
            self._send(
                200, "application/x-x509-ca-cert", data,
                {"Content-Disposition": 'attachment; filename="mic-bridge-ca.crt"'},
            )
            return
        if path == "/ca.der":
            try:
                pem = Path(config.ca_cert_path).read_text(encoding="utf-8")
                der = ssl.PEM_cert_to_DER_cert(pem)
            except (OSError, ValueError, ssl.SSLError):
                self._send(404, "text/plain", "no ca")
                return
            self._send(200, "application/pkix-cert", der)
            return
        if path == "/onboarding.mobileconfig":
            try:
                data = mobileconfig_bytes(config)
            except (OSError, ValueError):
                self._send(404, "text/plain", "no ca")
                return
            self._send(
                200, "application/x-apple-aspen-config", data,
                {"Content-Disposition": 'attachment; filename="mic-bridge.mobileconfig"'},
            )
            return
        if path == "/mic-bridge-helper.apk" or (
            path.startswith("/mic-bridge-helper-") and path.endswith(".apk")
        ):
            try:
                data = (files("mic_bridge") / "static" / "mic-bridge-helper.apk").read_bytes()
            except OSError:
                self._send(404, "text/plain", "no helper")
                return
            filename = f"mic-bridge-helper-{helper_version()}.apk"
            self._send(
                200, "application/vnd.android.package-archive", data,
                {"Content-Disposition": f'attachment; filename="{filename}"'},
            )
            return
        self._send(404, "text/plain", "not found")

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if path != "/pair-pending":
            self._send(404, "text/plain", "not found")
            return
        bridge = getattr(self.server, "bridge_server", None)
        if bridge is None:
            self._send(503, "application/json", '{"ok":false}')
            return
        if length <= 0 or length > 4096:
            self._send(400, "application/json", '{"ok":false}')
            return
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._send(400, "application/json", '{"ok":false}')
            return
        code = data.get("code") if isinstance(data, dict) else None
        status = bridge.pairing.status(code).get("status", "unknown") if isinstance(code, str) else "unknown"
        if status != "pending":
            self._send(
                401, "application/json",
                json.dumps({"ok": False, "status": status}),
            )
            return
        ua = (self.headers.get("User-Agent") or "")[:300]
        low = ua.lower()
        if "android" in low:
            name, kind = "Android phone", "android"
        elif "ipad" in low:
            name, kind = "iPad", "ios"
        elif "iphone" in low:
            name, kind = "iPhone", "ios"
        else:
            name, kind = "Phone", ""
        ip = self.client_address[0]
        now = time.time()
        with bridge.pending_lock:
            existing = bridge.pending_unlocks.get(ip)
            if existing is not None and existing[1] > now:
                device_id = existing[0]
            else:
                device_id = None
        if device_id is None:
            device = bridge.devices.record(
                name=name, kind=kind, method="pairing code",
                ip=ip, user_agent=ua,
            )
            device_id = device["id"]
        with bridge.pending_lock:
            bridge.pending_unlocks[ip] = (device_id, now + 1800)
        self._send(200, "application/json", json.dumps({"ok": True}))


class OnboardingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, config):
        super().__init__(server_address, OnboardingHandler)
        self.config = config
        self.bridge_server = None
