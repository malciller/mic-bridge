"""Idempotent first-run setup helpers."""

import socket

from . import tailscale
from .config import Config, generate_token, load_config, save_config
from .tls import ensure_tls


def detect_lan_ip():
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
        finally:
            sock.close()
    except OSError:
        return None
    if not ip or ip.startswith("127."):
        return None
    return ip


def auto_config(path):
    info = tailscale.status_info()
    if info and info.get("ipv4") and info.get("dns_name"):
        host = info["ipv4"]
        dns_name = info["dns_name"]
        if dns_name in set(info.get("cert_domains") or []):
            return Config(
                path=path,
                host=host,
                https_port=443,
                token=generate_token(),
                tls_dns=[dns_name],
                tls_ips=[],
                tls_source="tailscale",
            )
        return Config(
            path=path,
            host=host,
            https_port=443,
            token=generate_token(),
            tls_dns=[dns_name, "localhost"],
            tls_ips=[host, "127.0.0.1"],
            tls_source="local",
        )
    lan_ip = detect_lan_ip()
    if lan_ip:
        return Config(
            path=path,
            host=lan_ip,
            https_port=443,
            token=generate_token(),
            tls_dns=["mic.bridge.local", "localhost"],
            tls_ips=[lan_ip, "127.0.0.1"],
            tls_source="local",
            onboarding_port=80,
        )
    return Config(
        path=path,
        host="127.0.0.1",
        https_port=8443,
        token=generate_token(),
        tls_dns=["localhost"],
        tls_ips=["127.0.0.1"],
        tls_source="local",
    )


def ensure_setup(path):
    """Create config/token if missing, and ensure TLS is valid; skip steps already done."""
    created_config = False
    if not path.exists():
        cfg = auto_config(path)
        save_config(cfg)
        created_config = True
    else:
        cfg = load_config(path)
    tls_action = ensure_tls(cfg)
    return cfg, created_config, tls_action
