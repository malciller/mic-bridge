# mic-bridge

Use a phone as a microphone for a Linux desktop, and send phone dictation to the
focused window. One HTTPS page, two modes:

- **Dictate**: record audio, run it through `hex transcribe --json`, paste the
  text into the focused window with `ydotool`. Terminal chip uses
  `ctrl+shift+v`; Enter chip appends a newline. Clipboard is saved and restored.
- **Mic**: stream raw PCM from the phone over a websocket. The server feeds a
  FIFO with `paplay --raw` into a PulseAudio null sink, exposes the monitor as
  a remapped source via `module-remap-source`, and makes it the default source
  until toggled off. A stale-stream watchdog closes the session after 10s
  without audio.

HTTPS is required. There is no plain HTTP listener; phone microphone capture
needs a secure context.

## how it works

```text
phone browser (HTTPS/WSS)
├─ dictate: POST /api/send (audio/webm) -> hex transcribe -> wl-copy -> ydotool
└─ mic:     WS /mic/ws (s16le mono 48k) -> FIFO -> paplay -> null sink
                                                             └─ remap-source (Mic Bridge)
```

Auth: on Tailscale, a phone/node owned by the same tailnet user is auto-linked
on `GET /`: the server verifies the TCP peer with `tailscale whois --json`
against its own `tailscale status --json` user ID and sets an
`HttpOnly; Secure; SameSite=Lax` session cookie. No token, code, or phone
setup step is needed. Off-tailnet/LAN peers get an unlock page; `POST
/api/unlock` accepts the config token or a short-lived pairing code and sets
the same HMAC cookie. API clients can use `Authorization: Bearer <token>`.
Tokens are never put in HTML, websocket URLs, or logs. Pairing codes are 8
characters, single-use, and expire after 120s by default.

First-run setup is idempotent: `serve` / `setup` auto-create the config and
token if absent, generate a local CA/leaf if needed, and check cert expiry and
SAN coverage. Existing valid setup is left untouched (no token/cert churn). If
the only TLS name is the node's Tailscale FQDN and `tailscale cert` is allowed
(`sudo tailscale set --operator=$USER` once), a publicly trusted Let's Encrypt
cert is provisioned/refreshed automatically; otherwise it falls back to the
local CA/leaf. On a LAN without Tailscale, auto-setup detects the primary LAN
IPv4, binds HTTPS `:443` with a local cert covering that IP, localhost, and
`mic.bridge.local`, and enables the HTTP onboarding page on `:80`. It tries to
publish `mic.bridge.local` with `avahi-publish` (mDNS); that only helps mDNS-
capable clients and is not reliable on all Android browsers. Stock phone
Wi-Fi resolvers query the router/ISP and will not resolve an arbitrary
`mic-bridge.example` name without a DNS path that knows the host (router/DHCP DNS,
phone DNS/VPN profile, Tailscale split DNS, or a public domain + tunnel). Use
the printed LAN-IP onboarding URL as the universal fallback, or install the PWA
from it once so the phone has a home-screen entry.

## tailscale: add a custom hostname URL

One-time in the Tailscale admin console, for a custom hostname such as `mic-bridge.example`:

1. Open `https://login.tailscale.com/admin/dns` (MagicDNS/Tailscale DNS enabled).
2. Nameservers -> **Add nameserver** -> **Custom**.
3. Enter the DNS server that returns the host's Tailscale IP (for example a
   dnsmasq instance on your network).
4. Turn on **Restrict to domain** and enter `mic-bridge.example`. Save.
5. On the phone with Tailscale connected, open `https://mic-bridge.example/`; a node
   owned by the same tailnet user auto-links.

This is a control-plane setting; no local `tailscale` CLI command can set
split DNS. Zero-admin alternative: skip the custom name and use the node's
MagicDNS FQDN `https://<node>.<tailnet>.ts.net/` (auto-selected on fresh
installs; `tailscale cert` supplies a publicly trusted cert).

Live mic sink/source names are generated per session (`mic_bridge_mic_<pid>_<hex>`
and `_src`) so stale modules or a second instance don't collide. Both show up
in apps as `Mic Bridge`.

## requirements

Linux desktop with Wayland and PulseAudio (or PipeWire's Pulse compatibility):

- Python >= 3.11
- `hex` (Hex app CLI; dictation backend), `openssl`
- `wl-copy`, `wl-paste` (wl-clipboard)
- `ydotool` with uinput access, and its user service
- `pactl`, `paplay`
- Tailscale (recommended; gives zero-touch auto-link and optional public cert)
  or LAN HTTPS reachability from the phone (auto LAN config + CA onboarding page)
- `avahi-daemon` + `avahi-utils` (`avahi-publish`) optional for the automatic
  LAN `mic.bridge.local` mDNS alias; LAN IP fallback works without it
- `qrencode` optional for terminal pairing output; needed for tray QR display
- system `python-gobject`, `gtk3`, `libayatana-appindicator` optional for the
  taskbar tray UI (`mic-bridge tray`)

## install

```sh
python3 -m venv --system-site-packages ~/.local/share/mic-bridge/venv
~/.local/share/mic-bridge/venv/bin/pip install .
```

`--system-site-packages` exposes the system GTK/AppIndicator bindings to the
tray UI; the server/CLI need nothing beyond the stdlib.

### config + tls

```sh
M=~/.local/share/mic-bridge/venv/bin/mic-bridge
$M setup
```

`serve` runs the same idempotent setup automatically before listening. Missing
config -> auto-detected Tailscale IP/FQDN config with a fresh token (0600) and
TLS material; existing config/token is never rewritten; valid cert covering the
configured names with >30 days left is reused as-is. Override the config path
with `--config` or `MIC_BRIDGE_CONFIG`.

Manual config if you want custom hostnames/local-CA mode:

```sh
$M init --host 100.64.0.10 --https-port 443 \
    --dns mic.example.ts.net --dns localhost \
    --ip 100.64.0.10
```

Config shape:

```json
{
  "host": "100.64.0.10",
  "https_port": 443,
  "token": "...",
  "tls": {
    "dns": ["mic.example.ts.net", "localhost"],
    "ip": ["100.64.0.10", "127.0.0.1"],
    "source": "local"
  },
  "onboarding_port": 80
}
```

`tls.source` is `local` (private CA/leaf) or `tailscale` (public cert via
`tailscale cert` for a single tailnet FQDN; fallback to local if unavailable).
`onboarding_port` is optional (omitted/0 = disabled); the LAN auto-config sets
it to 80.

Pairing a phone (only needed when Tailscale auto-link is unavailable; server
must be running):

```sh
$M pair
# prints an 8-char single-use code, URL, and terminal QR (if qrencode exists)
```

Scan the QR with the phone camera, or open the URL and enter the code. The URL
fragment (`#pair=CODE`) is stripped by the page before unlocking; the code
expires after 120s and is consumed on first use. Use `--ttl 30..600`,
`--no-qr`, or `--url` to override the QR base URL.

With `onboarding_port` enabled (LAN/local-CA mode), the QR/onboarding URL is
`http://mic.bridge.local/#pair=CODE` (not the app), with a printed
`fallback onboarding url` on the LAN IP. `mic.bridge.local` is best-effort
mDNS; use the LAN-IP fallback on phones that don't resolve `.local`. That page offers:
- Android: download the locally built helper APK (`/mic-bridge-helper-<version>.apk`);
  the current CA is embedded in it at build time, so opening the helper installs
  the certificate without returning to the browser.
- iPhone/iPad: install `/onboarding.mobileconfig` and enable the root cert.
Then tap **open mic-bridge**, which navigates to `https://<lan-ip>/#pair=CODE`
and auto-unlocks. The CLI also prints the CA SHA-256 fingerprint shown on the
page. OS trust confirmation is a one-time manual step that no webpage can
bypass.

TLS check/renewal:

```sh
$M setup                            # idempotent check, no-op when valid
$M tls init  [--dns host] [--ip addr] [--force]
$M tls renew [--force] [--restart]  # renews when <30 days or SANs changed
$M doctor                           # check commands, config, cert
```

### systemd user units

```sh
install -Dm644 packaging/systemd/mic-bridge.service ~/.config/systemd/user/
install -Dm644 packaging/systemd/mic-bridge-tray.service ~/.config/systemd/user/
install -Dm644 packaging/systemd/mic-bridge-tls-renew.service ~/.config/systemd/user/
install -Dm644 packaging/systemd/mic-bridge-tls-renew.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now mic-bridge.service mic-bridge-tray.service mic-bridge-tls-renew.timer
```

### tray UI

`mic-bridge tray` (enabled by `mic-bridge-tray.service`) adds a taskbar icon:

- **Pair new phone…**: creates a one-time code, shows a QR + URLs + countdown,
  polls `/api/pair/status`, and cancels the code on close/expiry.
- **Devices**: linked device profiles (name, OS/kind, auth method, IP, online /
  last seen), auto-refreshed, with a **Forget** button that removes the profile
  and revokes that device's session cookie.
- **Open mic-bridge**, **Quit**.

Devices are recorded in `~/.config/mic-bridge/devices.json` (0600) when a phone
links via Tailscale auto-link, pairing code, or token.

`mic-bridge.service` expects the venv at `~/.local/share/mic-bridge/venv`.
If paste or clipboard fails inside the service, export the graphical session
environment into the user manager and restart it, e.g.
`systemctl --user import-environment WAYLAND_DISPLAY DISPLAY XDG_RUNTIME_DIR`.
Run `$M doctor` to verify dependencies.

### phone setup

1. Tailscale + public cert (`tls.source=tailscale`): no CA install needed; open
   the Tailscale HTTPS URL and the same-user phone auto-links straight into the
   app.
2. Tailscale with local CA / custom names: trust the CA once from
   `/ca.crt`, then open the HTTPS URL or `mic-bridge pair` QR.
3. LAN without Tailscale (auto config): run `mic-bridge pair` on the desktop
   and scan the QR. It opens the HTTP onboarding page at `mic.bridge.local`
   (or use the printed LAN-IP fallback), install the CA/profile once (Android
   helper APK, iOS `/onboarding.mobileconfig`), then tap open mic-bridge to land
   on HTTPS with `#pair=CODE` and auto-unlock.
4. Dictate: pick Dictate, tap the hex button to record and tap again to stop.
   Mic: pick Mic, tap to go live, tap again to stop. Add to home screen for PWA.

## api

All except `/health`, `/api/unlock`, `/ca.crt` and static assets require auth.
`GET /` auto-sets a session cookie for a same-user Tailscale peer.

- `POST /api/unlock` `{"token": "..."}` -> session cookie (token or pairing code)
- `POST /api/pair/new` Bearer auth, `{"ttl": 120}` -> `{"code": "XXXX-XXXX", "expires_in": 120}`
- `GET /api/pair/status?code=...` -> `{"status": "pending|used|expired|unknown", "device": {...}|null}`
- `POST /api/pair/cancel` `{"code": "..."}` -> cancels a pending code
- `GET /api/devices` -> `{"devices": [...]}` linked device profiles
- `POST /api/devices/forget` `{"id": "..."}` -> removes profile and revokes its cookie
- `POST /api/send?terminal=0|1&enter=0|1&dry=1` with `audio/*` or
  `{"text": "...", "terminal": false, "enter": false}`
- `GET /api/mic/state`, `POST /api/mic/stop`
- `GET /mic/ws` websocket (binary s16le mono 48k PCM -> mic)
- `GET /health`, `GET /ca.crt`, `GET /manifest.webmanifest`, `GET /sw.js`,
  `GET /icon.png`, `GET /app.js`, `GET /style.css`, `GET /mic-bridge-helper.apk`
  (and `/mic-bridge-helper-<version>.apk`)

## security notes

- Bind to a Tailscale/LAN address; do not expose to the public internet.
- Tailscale auto-link compares the TCP peer's `whois` user ID with the local
  node's user ID; it does not trust forwarding headers.
- `config.json` and `devices.json` are 0600; CA key and leaf key are 0600 in a
  0700 dir.
- `/ca.crt` is the public CA certificate only.
- Pairing codes live in server memory only, are single-use, and expire; restart
  invalidates them.
- The onboarding HTTP listener (when `onboarding_port` is set) serves only
  static instructions, the public CA cert, the CA profile, and the helper APK if
  built locally. It accepts `POST /pair-pending` to validate a QR pairing code
  and register a short-lived pending device unlock for that phone IP; it does
  not expose the config token, app/API/mic routes, or arbitrary auth endpoints.
  Use it only on a trusted LAN; the CLI/page show the CA SHA-256 fingerprint for
  comparison.
- On Android 13+/16, browsers may require the OS "Nearby devices" / local
  network permission to reach a LAN IP, and sideloaded helpers require one-time
  Restricted settings plus Accessibility consent. The onboarding page serves a
  tiny native helper APK (`/mic-bridge-helper-<version>.apk`, source in
  `android-helper/`), built locally with the current CA and app URL embedded:
  it installs the CA through Settings, asks for Accessibility, then walks
  through only the missing browser permissions (Nearby devices; microphone is
  prompted by the browser when first used). The built APK is generated per
  system and is not committed to the repository. Build it with:
  `ANDROID_HOME=<sdk> MIC_BRIDGE_CA=/path/to/ca.crt MIC_BRIDGE_URL=https://<host>/ android-helper/build.sh`
  (CA defaults to `~/.config/mic-bridge/ca/ca.crt`, and the URL is derived from
  `~/.config/mic-bridge/config.json` when not set). iOS needs no helper; Safari
  uses the `.mobileconfig` CA/profile consent flow.
- LAN mDNS publishes only the local `.local` alias and LAN IP via Avahi; it
  does not change router/DHCP/DNS settings or touch Tailscale DNS.
- Mic only exists while toggled live; stop unloads modules and restores the
  previous default source.

## dev

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## credits

Built for [Hex](https://github.com/anomalyco/hex) by
[Christopher Langton](https://github.com/kitlangton) and the
[Anomaly](https://github.com/anomalyco) team. Dictation uses the Hex CLI;
colors and hex keycap styling are adapted from Hex's theme. Hex is MIT
licensed; see [CREDITS.md](CREDITS.md).

## license

MIT. See [LICENSE](LICENSE).
