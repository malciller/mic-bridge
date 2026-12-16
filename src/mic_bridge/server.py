from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import hmac
import json
import os
import signal
import ssl
import tempfile
import threading
import time
import urllib.parse

from . import tailscale
from .auth import COOKIE_NAME, COOKIE_TTL, issue_session, session_device, verify_session
from .config import ConfigError
from .devices import DeviceStore
from .inject import paste_text
from .mdns import MdnsPublisher
from .mic import MicBusy, mic_snapshot, mic_start, mic_stop
from .onboarding import OnboardingServer
from .pairing import DEFAULT_TTL as PAIR_TTL_DEFAULT, PairingStore
from .transcribe import AUDIO_EXT, transcribe_audio
from .util import log
from .websocket import ws_accept, ws_read_frame, ws_send

STATIC_FILES = {
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8"),
    "/icon.png": ("icon.png", "image/png"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/mic-bridge-helper.apk": ("mic-bridge-helper.apk", "application/vnd.android.package-archive"),
}


def static_bytes(name):
    return (files("mic_bridge") / "static" / name).read_bytes()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "mic-bridge/1"

    def log_message(self, fmt, *args):
        pass

    def _token(self):
        return self.server.bridge_token

    def _token_matches(self, candidate):
        if not isinstance(candidate, str):
            return False
        try:
            return hmac.compare_digest(candidate, self._token())
        except TypeError:
            return False

    def _cookie_device_id(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except CookieError:
            return None
        morsel = jar.get(COOKIE_NAME)
        if not morsel:
            return None
        return session_device(self._token(), morsel.value)

    def _cookie_authorized(self):
        device_id = self._cookie_device_id()
        return bool(device_id) and self.server.devices.get(device_id) is not None

    def _touch_cookie_device(self):
        device_id = self._cookie_device_id()
        if device_id:
            self.server.devices.touch(device_id)
        return device_id

    def _ua_device(self):
        ua = (self.headers.get("User-Agent") or "")[:300]
        low = ua.lower()
        if "android" in low:
            return "Android phone", "android"
        if "ipad" in low:
            return "iPad", "ios"
        if "iphone" in low:
            return "iPhone", "ios"
        return "Phone", ""

    def _record_ua_device(self, method):
        name, kind = self._ua_device()
        return self.server.devices.record(
            name=name,
            kind=kind,
            method=method,
            ip=self.client_address[0],
            user_agent=(self.headers.get("User-Agent") or "")[:300],
        )

    def _bearer_authorized(self):
        auth = self.headers.get("Authorization", "")
        try:
            return hmac.compare_digest(auth, f"Bearer {self._token()}")
        except TypeError:
            return False

    def _authorized(self):
        return self._bearer_authorized() or self._cookie_authorized()

    def _send_bytes(self, code, content_type, body, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code, obj, headers=None):
        self._send_bytes(code, "application/json", json.dumps(obj), headers=headers)

    def _session_cookie_headers(self, device_id=""):
        value = issue_session(self._token(), device_id)
        cookie = (
            f"{COOKIE_NAME}={value}; Max-Age={COOKIE_TTL}; Path=/; "
            "HttpOnly; Secure; SameSite=Lax"
        )
        return {"Set-Cookie": cookie}

    def _consume_pending_unlock(self):
        ip = self.client_address[0]
        now = time.time()
        with self.server.pending_lock:
            entry = self.server.pending_unlocks.get(ip)
            if entry is None:
                return False
            device_id, exp = entry
            del self.server.pending_unlocks[ip]
        if exp <= now or self.server.devices.get(device_id) is None:
            return False
        self.server.devices.touch(device_id)
        self._send_bytes(
            200, "text/html; charset=utf-8", static_bytes("index.html"),
            headers=self._session_cookie_headers(device_id),
        )
        return True

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        self._touch_cookie_device()
        if path == "/":
            if self._authorized():
                device_id = self._cookie_device_id()
                headers = self._session_cookie_headers(device_id) if device_id else None
                self._send_bytes(
                    200, "text/html; charset=utf-8", static_bytes("index.html"),
                    headers=headers,
                )
            elif self._consume_pending_unlock():
                return
            elif tailscale.is_trusted_peer(self.client_address[0]):
                info = tailscale.peer_info(self.client_address[0]) or {}
                device = self.server.devices.record(
                    name=info.get("name") or "Tailscale device",
                    kind=info.get("kind") or "tailscale",
                    method="tailscale",
                    ip=self.client_address[0],
                    user_agent=(self.headers.get("User-Agent") or "")[:300],
                    stable_key=info.get("stable_id"),
                )
                self._send_bytes(
                    200, "text/html; charset=utf-8", static_bytes("index.html"),
                    headers=self._session_cookie_headers(device["id"]),
                )
            else:
                self._send_bytes(200, "text/html; charset=utf-8", static_bytes("unlock.html"))
            return
        if path in STATIC_FILES:
            name, content_type = STATIC_FILES[path]
            try:
                data = static_bytes(name)
            except OSError:
                self._send_bytes(404, "text/plain", "not available")
                return
            self._send_bytes(200, content_type, data)
            return
        if path == "/mic/ws":
            self._handle_mic_ws()
            return
        if path == "/api/mic/state":
            if not self._authorized():
                self._send_bytes(401, "text/plain", "unauthorized")
                return
            self._send_json(200, mic_snapshot())
            return
        if path == "/api/devices":
            if not self._authorized():
                self._send_bytes(401, "text/plain", "unauthorized")
                return
            self._send_json(200, {"devices": self.server.devices.list()})
            return
        if path == "/api/pair/status":
            if not self._authorized():
                self._send_bytes(401, "text/plain", "unauthorized")
                return
            query = urllib.parse.parse_qs(parsed.query)
            code = query.get("code", [""])[0]
            if not code:
                self._send_bytes(400, "text/plain", "missing code")
                return
            result = self.server.pairing.status(code)
            device = None
            if result.get("status") == "used" and result.get("device_id"):
                device = self.server.devices.get(result["device_id"])
            self._send_json(200, {
                "status": result.get("status", "unknown"),
                "device": device,
            })
            return
        if path == "/health":
            self._send_json(200, {"ok": True})
            return
        if path == "/ca.crt":
            try:
                with open(self.server.config.ca_cert_path, "rb") as f:
                    self._send_bytes(200, "application/x-x509-ca-cert", f.read())
            except OSError:
                self._send_bytes(404, "text/plain", "no ca")
            return
        self._send_bytes(404, "text/plain", "not found")

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        self._touch_cookie_device()
        if parsed.path == "/api/unlock":
            self._handle_unlock()
            return
        if parsed.path == "/api/pair/new":
            self._handle_pair_new()
            return
        if parsed.path == "/api/pair/cancel":
            self._handle_pair_cancel()
            return
        if parsed.path == "/api/devices/forget":
            self._handle_forget_device()
            return
        if parsed.path == "/api/mic/stop":
            # This endpoint does not read a request body; close so an
            # unexpected body can't be parsed as the next keep-alive request.
            self.close_connection = True
            if not self._authorized():
                self._send_bytes(401, "text/plain", "unauthorized")
                return
            was_live = mic_stop()
            self._send_json(200, {"ok": True, "was_live": was_live})
            return
        if parsed.path != "/api/send":
            self.close_connection = True
            self._send_bytes(404, "text/plain", "not found")
            return
        if not self._authorized():
            self.close_connection = True
            self._send_bytes(401, "text/plain", "unauthorized")
            return
        length = self.headers.get("Content-Length")
        if length is None:
            self.close_connection = True
            self._send_bytes(411, "text/plain", "length required")
            return
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            self._send_bytes(400, "text/plain", "bad length")
            return
        query = urllib.parse.parse_qs(parsed.query)
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype.startswith("audio/"):
            self._handle_audio(ctype, n, query)
            return
        if n < 0 or n > 64 * 1024:
            self.close_connection = True
            self._send_bytes(413, "text/plain", "too large")
            return
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            self._send_bytes(400, "text/plain", "bad json")
            return
        if not isinstance(data, dict):
            self._send_bytes(400, "text/plain", "bad json")
            return
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            self._send_bytes(400, "text/plain", "empty text")
            return
        text = text.strip()
        terminal = bool(data.get("terminal", False))
        send_enter = bool(data.get("enter", False))
        dry = query.get("dry") == ["1"]
        try:
            if dry:
                chord = "ctrl+shift+v" if terminal else "ctrl+v"
            else:
                chord = paste_text(text, terminal=terminal, send_enter=send_enter)
            log(f"sent chars={len(text)} chord={chord} enter={send_enter} dry={dry}")
            self._send_json(200, {"ok": True, "chord": chord, "enter": send_enter})
        except Exception as exc:
            log(f"inject error: {exc}")
            self._send_bytes(500, "text/plain", str(exc))

    def _handle_unlock(self):
        length = self.headers.get("Content-Length")
        if length is None:
            self.close_connection = True
            self._send_bytes(411, "text/plain", "length required")
            return
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            self._send_bytes(400, "text/plain", "bad length")
            return
        if n < 0 or n > 4096:
            self.close_connection = True
            self._send_bytes(413, "text/plain", "too large")
            return
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            self._send_bytes(400, "text/plain", "bad json")
            return
        candidate = data.get("token") if isinstance(data, dict) else None
        if self._token_matches(candidate):
            device = self._record_ua_device("token")
        elif self.server.pairing.consume(candidate):
            device = self._record_ua_device("pairing code")
            self.server.pairing.attach_device(candidate, device["id"])
        else:
            time.sleep(0.2)
            self._send_bytes(401, "text/plain", "unauthorized")
            return
        self._send_json(
            200, {"ok": True},
            headers=self._session_cookie_headers(device["id"]),
        )

    def _handle_pair_new(self):
        if not self._authorized():
            self.close_connection = True
            self._send_bytes(401, "text/plain", "unauthorized")
            return
        length = self.headers.get("Content-Length")
        if length is None:
            self.close_connection = True
            self._send_bytes(411, "text/plain", "length required")
            return
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            self._send_bytes(400, "text/plain", "bad length")
            return
        if n < 0 or n > 4096:
            self.close_connection = True
            self._send_bytes(413, "text/plain", "too large")
            return
        ttl = PAIR_TTL_DEFAULT
        if n:
            try:
                data = json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                self._send_bytes(400, "text/plain", "bad json")
                return
            if data is not None and not isinstance(data, dict):
                self._send_bytes(400, "text/plain", "bad json")
                return
            if isinstance(data, dict) and "ttl" in data:
                ttl = data["ttl"]
                if isinstance(ttl, bool) or not isinstance(ttl, int) or not 30 <= ttl <= 600:
                    self._send_bytes(400, "text/plain", "ttl must be 30..600")
                    return
        code, _ = self.server.pairing.create(ttl=ttl)
        self._send_json(200, {"code": code, "expires_in": ttl})

    def _handle_pair_cancel(self):
        if not self._authorized():
            self.close_connection = True
            self._send_bytes(401, "text/plain", "unauthorized")
            return
        length = self.headers.get("Content-Length")
        if length is None:
            self.close_connection = True
            self._send_bytes(411, "text/plain", "length required")
            return
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            self._send_bytes(400, "text/plain", "bad length")
            return
        if n < 0 or n > 4096:
            self.close_connection = True
            self._send_bytes(413, "text/plain", "too large")
            return
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            self._send_bytes(400, "text/plain", "bad json")
            return
        code = data.get("code") if isinstance(data, dict) else None
        if not isinstance(code, str) or not code:
            self._send_bytes(400, "text/plain", "missing code")
            return
        cancelled = self.server.pairing.cancel(code)
        self._send_json(200, {"ok": True, "cancelled": cancelled})

    def _handle_forget_device(self):
        if not self._authorized():
            self.close_connection = True
            self._send_bytes(401, "text/plain", "unauthorized")
            return
        length = self.headers.get("Content-Length")
        if length is None:
            self.close_connection = True
            self._send_bytes(411, "text/plain", "length required")
            return
        try:
            n = int(length)
        except ValueError:
            self.close_connection = True
            self._send_bytes(400, "text/plain", "bad length")
            return
        if n < 0 or n > 4096:
            self.close_connection = True
            self._send_bytes(413, "text/plain", "too large")
            return
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
        except Exception:
            self._send_bytes(400, "text/plain", "bad json")
            return
        device_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(device_id, str) or not device_id:
            self._send_bytes(400, "text/plain", "missing id")
            return
        removed = self.server.devices.remove(device_id)
        self._send_json(200, {"ok": True, "removed": removed})

    def _handle_audio(self, ctype, n, query):
        """Receive a phone recording, transcribe it with Hex, paste it."""
        if n <= 0:
            self._send_bytes(400, "text/plain", "empty audio")
            return
        if n > 16 * 1024 * 1024:
            self.close_connection = True
            self._send_bytes(413, "text/plain", "too large")
            return
        terminal = query.get("terminal", ["0"])[0] in ("1", "true", "yes")
        send_enter = query.get("enter", ["0"])[0] in ("1", "true", "yes")
        dry = query.get("dry") == ["1"]
        ext = AUDIO_EXT.get(ctype, ".webm")
        fd, path = tempfile.mkstemp(prefix="mic-bridge-", suffix=ext)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(self.rfile.read(n))
            log(f"audio received bytes={n} type={ctype} terminal={terminal} enter={send_enter} dry={dry}")
            if dry:
                self._send_json(
                    200,
                    {"ok": True, "dry": True, "terminal": terminal, "enter": send_enter},
                )
                return
            text = transcribe_audio(path)
            chord = paste_text(text, terminal=terminal, send_enter=send_enter)
            log(f"transcribed chars={len(text)} chord={chord} enter={send_enter}")
            self._send_json(
                200,
                {"ok": True, "text": text, "chord": chord, "enter": send_enter},
            )
        except Exception as exc:
            log(f"audio send error: {exc}")
            self._send_bytes(500, "text/plain", str(exc))
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _handle_mic_ws(self):
        """Upgrade to a websocket and pump the phone's PCM into the mic session."""
        if not self._authorized():
            self._send_bytes(401, "text/plain", "unauthorized")
            return
        if (self.headers.get("Upgrade") or "").lower() != "websocket" or not self.headers.get(
            "Sec-WebSocket-Key"
        ):
            self._send_bytes(400, "text/plain", "websocket upgrade required")
            return
        try:
            session = mic_start()
        except MicBusy as exc:
            self._send_bytes(409, "text/plain", str(exc))
            return
        except Exception as exc:
            log(f"mic start failed: {exc}")
            self._send_bytes(500, "text/plain", str(exc))
            return
        session.socket = self.connection
        try:
            accept = ws_accept(self.headers["Sec-WebSocket-Key"])
            self.close_connection = True
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            self.end_headers()
            log("mic websocket connected")
            ws_send(self.wfile, 0x1, json.dumps({"type": "ready", "rate": 48000}).encode())
            while not session.stopped.is_set():
                frame = ws_read_frame(self.rfile)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:
                    break
                if opcode == 0x9:
                    ws_send(self.wfile, 0xA, payload)
                elif opcode == 0x2 and payload:
                    try:
                        session.write(payload)
                    except RuntimeError as exc:
                        log(f"mic write failed: {exc}")
                        break
        except (ConnectionError, OSError) as exc:
            log(f"mic websocket gone: {exc}")
        finally:
            mic_stop(session)


class BridgeHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, config):
        super().__init__(server_address, Handler)
        self.config = config
        self.bridge_token = config.token
        self.pairing = PairingStore()
        self.devices = DeviceStore(config.config_dir / "devices.json")
        self.pending_unlocks = {}
        self.pending_lock = threading.Lock()


def bind_retry(host, port, config):
    # Tailscale may come up after the user service starts; retry binding.
    while True:
        try:
            return BridgeHTTPServer((host, port), config)
        except OSError as err:
            log(f"waiting to bind {host}:{port}: {err}")
            time.sleep(5)


def serve(config):
    if not config.cert_path.exists() or not config.key_path.exists():
        raise ConfigError(
            f"tls cert/key missing in {config.config_dir} (run mic-bridge tls init)"
        )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(config.cert_path), str(config.key_path))
    server = bind_retry(config.host, config.https_port, config)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    onboarding = None
    if config.onboarding_port:
        try:
            onboarding = OnboardingServer(
                (config.host, config.onboarding_port), config
            )
            onboarding.bridge_server = server
            threading.Thread(target=onboarding.serve_forever, daemon=True).start()
            log(f"onboarding on http://{config.host}:{config.onboarding_port}/")
        except OSError as exc:
            log(f"onboarding listener off: {exc}")
            onboarding = None
    mdns_publisher = None
    mdns_alias = next(
        (name for name in config.tls_dns if name.endswith(".local") and name != "localhost"),
        None,
    )
    if mdns_alias:
        address = config.host
        if address in ("0.0.0.0", "::"):
            from .setup import detect_lan_ip
            address = detect_lan_ip() or ""
        if address and address not in ("127.0.0.1", "::1"):
            mdns_publisher = MdnsPublisher(mdns_alias, address)
            mdns_publisher.start()
    log(f"listening on https://{config.host}:{config.https_port}/")

    def _terminate(signum, frame):
        raise SystemExit(0)

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _terminate)
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        mic_stop()
        if mdns_publisher is not None:
            mdns_publisher.stop()
        if onboarding is not None:
            onboarding.shutdown()
            onboarding.server_close()
        server.server_close()
        log("stopped")
