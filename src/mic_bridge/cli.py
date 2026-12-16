import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__, client
from .config import (
    Config,
    ConfigError,
    default_config_path,
    derive_sans,
    generate_token,
    load_config,
    public_host,
    save_config,
)
from .server import serve
from .setup import ensure_setup
from .tls import (
    cert_covers,
    cert_fingerprint_sha256,
    cert_valid_beyond,
    ensure_ca,
    ensure_tls,
    issue_leaf,
)

REQUIRED_COMMANDS = ("hex", "ydotool", "wl-copy", "wl-paste", "pactl", "paplay", "openssl")


def _resolve_path(explicit):
    if explicit:
        return Path(explicit).expanduser()
    return default_config_path()


def _dedupe(items):
    out = []
    for item in items:
        if item not in out:
            out.append(item)
    return out


def cmd_init(args):
    path = _resolve_path(args.config)
    if path.exists() and not args.force:
        print(f"config already exists: {path} (use --force to overwrite)", file=sys.stderr)
        return 1
    dns, ips = derive_sans(args.host)
    dns = _dedupe(dns + list(args.dns or []))
    ips = _dedupe(ips + list(args.ip or []))
    cfg = Config(
        path=path,
        host=args.host,
        https_port=args.https_port,
        token=generate_token(),
        tls_dns=dns,
        tls_ips=ips,
    )
    try:
        save_config(cfg)
        ensure_ca(cfg, force=args.force)
        issue_leaf(cfg, dns=dns, ips=ips, force=True)
    except ConfigError as exc:
        print(f"init failed: {exc}", file=sys.stderr)
        return 1
    print(f"config: {cfg.path}")
    print(f"url: https://{cfg.host}:{cfg.https_port}/")
    print(f"cert: {cfg.cert_path}")
    print(f"token: {cfg.token}")
    return 0


def cmd_setup(args):
    try:
        cfg, created, tls_action = ensure_setup(_resolve_path(args.config))
    except ConfigError as exc:
        print(f"setup failed: {exc}", file=sys.stderr)
        return 1
    port = "" if cfg.https_port == 443 else f":{cfg.https_port}"
    print(f"config: {cfg.path} ({'created' if created else 'existing'})")
    print(f"tls: {tls_action}")
    print(f"url: https://{public_host(cfg)}{port}/")
    if cfg.onboarding_port:
        on_port = "" if cfg.onboarding_port == 80 else f":{cfg.onboarding_port}"
        print(f"onboarding: http://{public_host(cfg)}{on_port}/")
    return 0


def cmd_serve(args):
    path = _resolve_path(args.config)
    try:
        cfg, created, tls_action = ensure_setup(path)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"setup: config {'created' if created else 'existing'}; tls {tls_action}",
        flush=True,
    )
    try:
        serve(cfg)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_pair(args):
    try:
        cfg = load_config(_resolve_path(args.config))
        data = client.pair_new(cfg, args.ttl)
        code = data["code"]
        expires = int(data["expires_in"])
    except (ConfigError, client.ClientError) as exc:
        print(f"pair failed: {exc}", file=sys.stderr)
        return 1
    except Exception:
        print("pair failed: invalid server response", file=sys.stderr)
        return 1
    qr_url, https_url, fallback_url = client.pair_urls(cfg, code, args.url)
    print(f"pairing code: {code}  (expires in {expires}s, single use)")
    if qr_url != https_url:
        print(f"onboarding url: {qr_url}")
        print(f"app url: {https_url}")
        if fallback_url:
            print(f"fallback onboarding url: {fallback_url}")
    else:
        print(f"url: {https_url}")
    if cfg.tls_source == "local" and cfg.ca_cert_path.exists():
        fingerprint = cert_fingerprint_sha256(cfg.ca_cert_path)
        if fingerprint:
            print(f"ca sha256: {fingerprint}")
    if not args.no_qr and shutil.which("qrencode"):
        qr = subprocess.run(
            ["qrencode", "-t", "ANSIUTF8", "-m", "1", qr_url],
            text=True, capture_output=True, check=False,
        )
        if qr.returncode == 0 and qr.stdout:
            print(qr.stdout)
    return 0


def cmd_tls_init(args):
    try:
        cfg = load_config(_resolve_path(args.config))
        changed = cfg.tls_source != "local"
        cfg.tls_source = "local"
        if args.dns:
            cfg.tls_dns = _dedupe(args.dns)
            changed = True
        if args.ip:
            cfg.tls_ips = _dedupe(args.ip)
            changed = True
        if not cfg.tls_dns and not cfg.tls_ips:
            cfg.tls_dns, cfg.tls_ips = derive_sans(cfg.host)
            changed = True
        if changed:
            save_config(cfg)
        ensure_ca(cfg, force=args.force)
        issued = issue_leaf(
            cfg, dns=cfg.tls_dns, ips=cfg.tls_ips, force=args.force or changed
        )
    except ConfigError as exc:
        print(f"tls init failed: {exc}", file=sys.stderr)
        return 1
    print(f"cert: {cfg.cert_path} ({'issued' if issued else 'already valid'})")
    print(f"sans: dns={','.join(cfg.tls_dns) or '-'} ip={','.join(cfg.tls_ips) or '-'}")
    return 0


def cmd_tls_renew(args):
    try:
        cfg = load_config(_resolve_path(args.config))
        action = ensure_tls(
            cfg,
            check_days=args.days_check,
            valid_days=args.days_valid,
            force=args.force,
        )
    except ConfigError as exc:
        print(f"tls renew failed: {exc}", file=sys.stderr)
        return 1
    if action == "unchanged":
        print("cert still valid; nothing to do")
        return 0
    print(f"renewed: {cfg.cert_path} ({action})")
    if args.restart:
        res = subprocess.run(
            ["systemctl", "--user", "try-restart", "mic-bridge.service"],
            check=False,
        )
        if res.returncode != 0:
            print("warning: systemctl try-restart failed", file=sys.stderr)
    return 0


def cmd_tray(args):
    try:
        from .tray import run_tray
        cfg = load_config(_resolve_path(args.config))
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        return run_tray(cfg)
    except RuntimeError as exc:
        print(f"tray unavailable: {exc}", file=sys.stderr)
        return 1


def cmd_doctor(args):
    path = _resolve_path(args.config)
    ok = True
    for cmd in REQUIRED_COMMANDS:
        found = shutil.which(cmd)
        if found:
            print(f"ok: {cmd} -> {found}")
        else:
            print(f"missing: {cmd}")
            ok = False
    try:
        cfg = load_config(path)
        print(f"ok: config -> {cfg.path}")
    except ConfigError as exc:
        print(f"bad: config -> {exc}")
        return 1
    try:
        mode = os.stat(cfg.path).st_mode & 0o077
        if mode:
            print(f"warn: config permissions are too open (chmod 600 {cfg.path})")
    except OSError:
        pass
    if not cfg.cert_path.exists() or not cfg.key_path.exists():
        print(f"bad: tls cert/key missing in {cfg.config_dir}")
        ok = False
    elif not cert_valid_beyond(cfg.cert_path, 30 * 86400):
        print("warn: tls cert expires within 30 days (run mic-bridge tls renew)")
    elif not cert_covers(cfg.cert_path, cfg.tls_dns, cfg.tls_ips):
        print("warn: tls cert does not cover configured dns/ip names (run mic-bridge tls renew)")
    else:
        print(f"ok: tls cert -> {cfg.cert_path}")
    print(f"info: url -> https://{cfg.host}:{cfg.https_port}/")
    return 0 if ok else 1


def build_parser():
    parser = argparse.ArgumentParser(prog="mic-bridge")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--config", default=None, help="config path (default: $MIC_BRIDGE_CONFIG or ~/.config/mic-bridge/config.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="run the HTTPS server (auto-initializes config/tls if missing)")
    p_serve.set_defaults(func=cmd_serve)

    p_setup = sub.add_parser("setup", help="idempotently create config and ensure a valid cert")
    p_setup.set_defaults(func=cmd_setup)

    p_tray = sub.add_parser("tray", help="run the taskbar tray UI for pairing and devices")
    p_tray.set_defaults(func=cmd_tray)

    p_pair = sub.add_parser("pair", help="create a short-lived pairing code/QR to unlock a phone")
    p_pair.add_argument("--url", default=None, help="public base URL for the QR link (default: config host/port)")
    p_pair.add_argument("--ttl", type=int, default=120, help="code lifetime in seconds (30..600)")
    p_pair.add_argument("--no-qr", action="store_true", help="do not render a terminal QR")
    p_pair.set_defaults(func=cmd_pair)

    p_init = sub.add_parser("init", help="create config, token, CA and leaf certificate")
    p_init.add_argument("--host", default="127.0.0.1")
    p_init.add_argument("--https-port", type=int, default=8443)
    p_init.add_argument("--dns", action="append", default=[])
    p_init.add_argument("--ip", action="append", default=[])
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_tls = sub.add_parser("tls", help="manage the local CA and leaf certificate")
    tls_sub = p_tls.add_subparsers(dest="tls_command", required=True)
    p_tls_init = tls_sub.add_parser("init", help="create CA and issue leaf certificate")
    p_tls_init.add_argument("--dns", action="append", default=[])
    p_tls_init.add_argument("--ip", action="append", default=[])
    p_tls_init.add_argument("--force", action="store_true")
    p_tls_init.set_defaults(func=cmd_tls_init)
    p_tls_renew = tls_sub.add_parser("renew", help="renew leaf certificate when near expiry")
    p_tls_renew.add_argument("--days-check", type=int, default=30)
    p_tls_renew.add_argument("--days-valid", type=int, default=365)
    p_tls_renew.add_argument("--force", action="store_true")
    p_tls_renew.add_argument("--restart", action="store_true")
    p_tls_renew.set_defaults(func=cmd_tls_renew)

    p_doctor = sub.add_parser("doctor", help="check dependencies, config and tls state")
    p_doctor.set_defaults(func=cmd_doctor)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)
