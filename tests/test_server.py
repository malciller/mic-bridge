import base64
import http.client
import json
import os
import re
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from mic_bridge.config import Config, save_config
from mic_bridge.server import BridgeHTTPServer
from mic_bridge.websocket import ws_accept, ws_read_frame


def masked_frame(opcode, payload, mask=b"\x11\x22\x33\x44"):
    n = len(payload)
    if n < 126:
        head = bytes([0x80 | opcode, 0x80 | n])
    elif n < 65536:
        head = bytes([0x80 | opcode, 0x80 | 126]) + struct.pack("!H", n)
    else:
        head = bytes([0x80 | opcode, 0x80 | 127]) + struct.pack("!Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + masked


class TestServer(unittest.TestCase):
    TOKEN = "test-secret-token-123"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Config(
            path=Path(self.tmp.name) / "cfg" / "config.json",
            host="127.0.0.1",
            https_port=0,
            token=self.TOKEN,
            tls_dns=["localhost"],
            tls_ips=["127.0.0.1"],
        )
        save_config(self.cfg)
        self.tailscale_patch = mock.patch(
            "mic_bridge.server.tailscale.is_trusted_peer", return_value=False
        )
        self.trusted_peer = self.tailscale_patch.start()
        self.addCleanup(self.tailscale_patch.stop)
        self.server = BridgeHTTPServer(("127.0.0.1", 0), self.cfg)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn.request(method, path, body=body, headers=headers or {})
        res = conn.getresponse()
        data = res.read()
        hdrs = {k.lower(): v for k, v in res.getheaders()}
        status = res.status
        conn.close()
        return status, hdrs, data

    def unlock_cookie(self):
        status, headers, _ = self.request(
            "POST", "/api/unlock",
            json.dumps({"token": self.TOKEN}),
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        set_cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Secure", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        return set_cookie.split(";", 1)[0]

    def auth_headers(self):
        return {"Authorization": f"Bearer {self.TOKEN}"}

    def test_health_and_static(self):
        status, _, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        for path in (
            "/app.js", "/style.css", "/manifest.webmanifest", "/sw.js",
            "/icon.png", "/icon.svg",
        ):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body, path)
        status, _, body = self.request("GET", "/mic-bridge-helper.apk")
        self.assertIn(status, (200, 404))
        if status == 200:
            self.assertTrue(body.startswith(b"PK"))
        status, _, _ = self.request("GET", "/nope")
        self.assertEqual(status, 404)

    def test_root_serves_unlock_without_token(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("id=\"form\"", text)
        self.assertIn("unlock", text)
        self.assertNotIn(self.TOKEN, text)
        self.assertNotIn("/app.js", text)

    def test_unlock_wrong_and_right_token(self):
        status, headers, _ = self.request(
            "POST", "/api/unlock", json.dumps({"token": "wrong"}),
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", headers)
        cookie = self.unlock_cookie()
        status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("/app.js", text)
        self.assertIn("mic-bridge", text)
        self.assertNotIn(self.TOKEN, text)

    def test_tailscale_peer_auto_auth(self):
        peer = {"name": "cals-z-fold7", "kind": "android", "stable_id": "node-stable"}
        with mock.patch("mic_bridge.server.tailscale.is_trusted_peer", return_value=True) as trusted, \
             mock.patch("mic_bridge.server.tailscale.peer_info", return_value=peer):
            status, headers, body = self.request(
                "GET", "/", headers={"User-Agent": "Android Chrome"}
            )
        self.assertEqual(status, 200)
        self.assertIn("/app.js", body.decode())
        self.assertNotIn('id="form"', body.decode())
        set_cookie = headers["set-cookie"]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Secure", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        trusted.assert_called_once_with("127.0.0.1")
        cookie = set_cookie.split(";", 1)[0]
        with mock.patch("mic_bridge.server.tailscale.is_trusted_peer", return_value=False) as again:
            status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn("/app.js", body.decode())
        again.assert_not_called()
        with mock.patch("mic_bridge.server.tailscale.is_trusted_peer", return_value=True), \
             mock.patch("mic_bridge.server.tailscale.peer_info", return_value=peer):
            status, _, _ = self.request("GET", "/")
        self.assertEqual(status, 200)
        status, _, body = self.request("GET", "/api/devices", headers=self.auth_headers())
        self.assertEqual(status, 200)
        devices = json.loads(body)["devices"]
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["name"], "cals-z-fold7")
        self.assertEqual(devices[0]["method"], "tailscale")
        self.assertEqual(devices[0]["kind"], "android")
        self.assertTrue(devices[0]["online"])

    def test_pair_code_flow(self):
        status, _, _ = self.request(
            "POST", "/api/pair/new", "{}",
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 401)
        status, _, body = self.request(
            "POST", "/api/pair/new", json.dumps({"ttl": 120}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["expires_in"], 120)
        code = data["code"]
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        status, _, body = self.request(
            "GET", f"/api/pair/status?code={code}", headers=self.auth_headers()
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "pending", "device": None})
        messy = code.replace("-", "").lower()
        status, headers, _ = self.request(
            "POST", "/api/unlock", json.dumps({"token": messy}),
            {"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (Linux; Android 16)"},
        )
        self.assertEqual(status, 200)
        self.assertIn("set-cookie", headers)
        status, _, body = self.request(
            "GET", f"/api/pair/status?code={code}", headers=self.auth_headers()
        )
        self.assertEqual(status, 200)
        result = json.loads(body)
        self.assertEqual(result["status"], "used")
        self.assertEqual(result["device"]["name"], "Android phone")
        self.assertEqual(result["device"]["method"], "pairing code")
        status, _, _ = self.request(
            "POST", "/api/unlock", json.dumps({"token": code}),
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 401)
        status, _, body = self.request("GET", "/api/devices", headers=self.auth_headers())
        self.assertEqual(status, 200)
        devices = json.loads(body)["devices"]
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["name"], "Android phone")
        status, _, body = self.request(
            "POST", "/api/pair/new", json.dumps({}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["expires_in"], 120)
        for bad in ({"ttl": 29}, {"ttl": 601}, {"ttl": True}, {"ttl": "120"}):
            status, _, _ = self.request(
                "POST", "/api/pair/new", json.dumps(bad),
                {**self.auth_headers(), "Content-Type": "application/json"},
            )
            self.assertEqual(status, 400, bad)
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("#pair=", body.decode())

    def test_forget_device_revokes_cookie(self):
        status, _, _ = self.request(
            "POST", "/api/devices/forget", '{"id":"nope"}',
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 401)
        cookie = self.unlock_cookie()
        status, _, body = self.request("GET", "/api/devices", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        devices = json.loads(body)["devices"]
        self.assertEqual(len(devices), 1)
        device_id = devices[0]["id"]
        status, _, body = self.request(
            "POST", "/api/devices/forget", json.dumps({"id": device_id}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "removed": True})
        status, _, body = self.request("GET", "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn('id="form"', body.decode())
        status, _, body = self.request("GET", "/api/devices", headers={"Cookie": cookie})
        self.assertEqual(status, 401)
        status, _, body = self.request(
            "POST", "/api/devices/forget", json.dumps({"id": device_id}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(json.loads(body), {"ok": True, "removed": False})

    def test_devices_auth_and_pair_cancel(self):
        status, _, _ = self.request("GET", "/api/devices")
        self.assertEqual(status, 401)
        status, _, _ = self.request("GET", "/api/pair/status?code=ABCD-EFGH")
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/pair/cancel", '{"code":"ABCD-EFGH"}')
        self.assertEqual(status, 401)
        status, _, body = self.request(
            "POST", "/api/pair/new", json.dumps({"ttl": 120}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        code = json.loads(body)["code"]
        status, _, _ = self.request(
            "GET", "/api/pair/status", headers=self.auth_headers()
        )
        self.assertEqual(status, 400)
        status, _, body = self.request(
            "POST", "/api/pair/cancel", json.dumps({"code": code}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "cancelled": True})
        status, _, body = self.request(
            "GET", f"/api/pair/status?code={code}", headers=self.auth_headers()
        )
        self.assertEqual(json.loads(body), {"status": "unknown", "device": None})

    def test_cookie_tamper_rejected(self):
        cookie = self.unlock_cookie()
        name, value = cookie.split("=", 1)
        tampered = f"{name}={value[:-1]}{'0' if value[-1] != '0' else '1'}"
        status, _, body = self.request("GET", "/", headers={"Cookie": tampered})
        self.assertEqual(status, 200)
        self.assertNotIn("/app.js", body.decode())
        self.assertIn("id=\"form\"", body.decode())

    def test_api_requires_auth(self):
        status, _, _ = self.request("GET", "/api/mic/state")
        self.assertEqual(status, 401)
        status, headers, _ = self.request("POST", "/api/send", '{"text": "x"}')
        self.assertEqual(status, 401)
        self.assertEqual(headers.get("connection"), "close")
        status, _, _ = self.request("POST", "/api/mic/stop")
        self.assertEqual(status, 401)

    def test_state_with_bearer_and_cookie(self):
        with mock.patch("mic_bridge.server.mic_snapshot", return_value={"live": True, "seconds": 7}):
            status, _, body = self.request("GET", "/api/mic/state", headers=self.auth_headers())
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"live": True, "seconds": 7})
            cookie = self.unlock_cookie()
            status, _, body = self.request("GET", "/api/mic/state", headers={"Cookie": cookie})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["live"], True)

    def test_send_json_dry_and_real(self):
        status, _, body = self.request(
            "POST", "/api/send?dry=1",
            json.dumps({"text": " hello ", "terminal": True, "enter": True}),
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True, "chord": "ctrl+shift+v", "enter": True})
        with mock.patch("mic_bridge.server.paste_text", return_value="ctrl+shift+v") as paste:
            status, _, body = self.request(
                "POST", "/api/send",
                json.dumps({"text": "hello", "terminal": True, "enter": True}),
                {**self.auth_headers(), "Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            paste.assert_called_once_with("hello", terminal=True, send_enter=True)
        status, _, _ = self.request(
            "POST", "/api/send", '{"text": "  "}',
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        status, _, _ = self.request(
            "POST", "/api/send", "not json",
            {**self.auth_headers(), "Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

    def test_send_audio_dry_and_real(self):
        status, _, body = self.request(
            "POST", "/api/send?terminal=1&dry=1", b"webm-bytes",
            {**self.auth_headers(), "Content-Type": "audio/webm"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            json.loads(body),
            {"ok": True, "dry": True, "terminal": True, "enter": False},
        )
        seen = {}

        def fake_transcribe(path):
            self.assertTrue(os.path.exists(path))
            self.assertTrue(path.endswith(".ogg"))
            seen["path"] = path
            return "done text"

        with mock.patch("mic_bridge.server.transcribe_audio", side_effect=fake_transcribe), \
             mock.patch("mic_bridge.server.paste_text", return_value="ctrl+v") as paste:
            status, _, body = self.request(
                "POST", "/api/send?enter=1", b"ogg-bytes",
                {**self.auth_headers(), "Content-Type": "audio/ogg; codecs=opus"},
            )
            self.assertEqual(status, 200)
            self.assertEqual(
                json.loads(body),
                {"ok": True, "text": "done text", "chord": "ctrl+v", "enter": True},
            )
            paste.assert_called_once_with("done text", terminal=False, send_enter=True)
        self.assertFalse(os.path.exists(seen["path"]))

    def test_ca_crt_public(self):
        status, _, _ = self.request("GET", "/ca.crt")
        self.assertEqual(status, 404)
        self.cfg.ca_cert_path.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.ca_cert_path.write_bytes(b"CA-PUBLIC")
        status, headers, body = self.request("GET", "/ca.crt")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"CA-PUBLIC")
        self.assertEqual(headers["content-type"], "application/x-x509-ca-cert")

    def test_mic_ws_handshake_and_pcm(self):
        class FakeSession:
            def __init__(self):
                self.stopped = threading.Event()
                self.chunks = []
                self.socket = None

            def write(self, data):
                self.chunks.append(data)

        fake_session = FakeSession()
        with mock.patch("mic_bridge.server.mic_start", return_value=fake_session) as start, \
             mock.patch("mic_bridge.server.mic_stop", return_value=True) as stop:
            status, _, _ = self.request("GET", "/mic/ws")
            self.assertEqual(status, 401)
            cookie = self.unlock_cookie()
            status, _, _ = self.request("GET", "/mic/ws", headers={"Cookie": cookie})
            self.assertEqual(status, 400)
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            add = self.addCleanup
            add(sock.close)
            f = sock.makefile("rb")
            add(f.close)
            key = base64.b64encode(b"0123456789abcdef").decode()
            req = (
                "GET /mic/ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"Cookie: {cookie}\r\n\r\n"
            )
            sock.sendall(req.encode())
            status_line = f.readline().decode()
            self.assertIn("101", status_line)
            headers = {}
            while True:
                line = f.readline().decode()
                if line in ("\r\n", "\n", ""):
                    break
                k, v = line.split(":", 1)
                headers[k.lower()] = v.strip()
            self.assertEqual(headers["sec-websocket-accept"], ws_accept(key))
            ready = ws_read_frame(f)
            self.assertIsNotNone(ready)
            self.assertEqual(json.loads(ready[1]), {"type": "ready", "rate": 48000})
            pcm = b"\x01\x00" * 960
            sock.sendall(masked_frame(0x2, pcm))
            deadline = time.time() + 2
            while not fake_session.chunks and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(fake_session.chunks, [pcm])
            sock.sendall(masked_frame(0x8, b""))
            deadline = time.time() + 2
            while not stop.called and time.time() < deadline:
                time.sleep(0.01)
            stop.assert_called_with(fake_session)
            start.assert_called_once()
            # The audio socket was connected with the cookie, never a token query.
            self.assertNotIn("token=", req)

    def test_mic_ws_ready_failure_still_stops_session(self):
        class FakeSession:
            def __init__(self):
                self.stopped = threading.Event()
                self.socket = None

        fake_session = FakeSession()
        cookie = self.unlock_cookie()
        with mock.patch("mic_bridge.server.mic_start", return_value=fake_session), \
             mock.patch("mic_bridge.server.mic_stop", return_value=True) as stop, \
             mock.patch("mic_bridge.server.ws_send", side_effect=OSError("write failed")):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
            self.addCleanup(sock.close)
            key = base64.b64encode(b"0123456789abcdef").decode()
            req = (
                "GET /mic/ws HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                f"Cookie: {cookie}\r\n\r\n"
            )
            sock.sendall(req.encode())
            deadline = time.time() + 2
            while not stop.called and time.time() < deadline:
                time.sleep(0.01)
            stop.assert_called_with(fake_session)


if __name__ == "__main__":
    unittest.main()
