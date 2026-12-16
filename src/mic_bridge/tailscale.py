"""Small helpers around the local tailscaled CLI."""

import json
import subprocess


def _run(args, timeout=3):
    try:
        res = subprocess.run(
            ["tailscale", *args],
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    return res.stdout


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def status_info():
    out = _run(["status", "--json"])
    if not out:
        return None
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return None
    self_node = data.get("Self") or {}
    ips = self_node.get("TailscaleIPs") or []
    ipv4 = next((ip for ip in ips if "." in ip), None)
    ipv6 = next((ip for ip in ips if ":" in ip), None)
    dns_name = (self_node.get("DNSName") or "").rstrip(".")
    cert_domains = data.get("CertDomains") or []
    return {
        "user_id": _as_int(self_node.get("UserID")),
        "dns_name": dns_name,
        "ipv4": ipv4,
        "ipv6": ipv6,
        "cert_domains": list(cert_domains),
    }


def peer_info(ip):
    out = _run(["whois", "--json", ip])
    if not out:
        return None
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return None
    node = data.get("Node") or {}
    profile = data.get("UserProfile") or {}
    hostinfo = node.get("Hostinfo") or {}
    uid = _as_int(profile.get("ID"))
    if uid is None:
        uid = _as_int(node.get("User"))
    name = (
        node.get("ComputedName")
        or hostinfo.get("Hostname")
        or (node.get("Name") or "").rstrip(".")
        or "Tailscale device"
    )
    return {
        "user_id": uid,
        "name": name,
        "kind": hostinfo.get("OS") or "tailscale",
        "stable_id": str(node.get("StableID") or node.get("ID") or "") or None,
        "dns_name": (node.get("Name") or "").rstrip("."),
    }


def peer_user_id(ip):
    info = peer_info(ip)
    return info["user_id"] if info else None


def is_trusted_peer(ip):
    """True when the TCP peer is a Tailscale node owned by the same tailnet user."""
    own = status_info()
    if not own or not own.get("user_id"):
        return False
    uid = peer_user_id(ip)
    return uid is not None and uid == own["user_id"]
