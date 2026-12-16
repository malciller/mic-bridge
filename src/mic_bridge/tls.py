import hashlib
import os
import re
import ssl
import subprocess

from .config import ConfigError, save_config


def _openssl(args, cwd=None):
    try:
        res = subprocess.run(
            ["openssl", *args],
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except FileNotFoundError:
        raise ConfigError("openssl not found on PATH") from None
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "openssl failed").strip()
        raise ConfigError(detail[:300])


def _ensure_dir(path):
    created = not path.exists()
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if created:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass


def ensure_ca(config, force=False):
    ca_dir = config.ca_cert_path.parent
    _ensure_dir(config.config_dir)
    _ensure_dir(ca_dir)
    if not force and config.ca_cert_path.exists() and config.ca_key_path.exists():
        return False
    key_tmp = ca_dir / ".ca.key.tmp"
    cert_tmp = ca_dir / ".ca.crt.tmp"
    try:
        _openssl([
            "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key_tmp), "-out", str(cert_tmp),
            "-days", "3650", "-subj", "/CN=mic-bridge local CA",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            "-addext", "subjectKeyIdentifier=hash",
            "-addext", "authorityKeyIdentifier=keyid:always",
        ], cwd=ca_dir)
        os.chmod(key_tmp, 0o600)
        os.chmod(cert_tmp, 0o644)
        os.replace(key_tmp, config.ca_key_path)
        os.replace(cert_tmp, config.ca_cert_path)
        try:
            config.ca_serial_path.unlink()
        except FileNotFoundError:
            pass
    finally:
        for p in (key_tmp, cert_tmp):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
    return True


def cert_valid_beyond(path, seconds):
    if not path.exists():
        return False
    try:
        res = subprocess.run(
            ["openssl", "x509", "-in", str(path), "-noout", "-checkend", str(int(seconds))],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def cert_fingerprint_sha256(path):
    try:
        pem = path.read_text(encoding="utf-8")
        der = ssl.PEM_cert_to_DER_cert(pem)
    except (OSError, ValueError, ssl.SSLError):
        return ""
    digest = hashlib.sha256(der).digest()
    return ":".join(f"{b:02X}" for b in digest)


def cert_covers(path, dns_names, ips):
    if not path.exists():
        return False
    try:
        res = subprocess.run(
            ["openssl", "x509", "-in", str(path), "-noout", "-ext", "subjectAltName"],
            text=True, capture_output=True, timeout=10, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    if res.returncode != 0:
        return False
    found_dns = set(re.findall(r"DNS:([^,\s]+)", res.stdout))
    found_ips = set(re.findall(r"IP Address:([^,\s]+)", res.stdout))
    return set(dns_names) <= found_dns and set(ips) <= found_ips


def tailscale_cert_domain(config):
    from . import tailscale
    info = tailscale.status_info()
    if not info:
        return None
    domains = set(info.get("cert_domains") or [])
    if len(config.tls_dns) == 1 and not config.tls_ips and config.tls_dns[0] in domains:
        return config.tls_dns[0]
    return None


def issue_tailscale_cert(config, timeout=60):
    domain = tailscale_cert_domain(config)
    if not domain:
        return False
    _ensure_dir(config.config_dir)
    cert_tmp = config.config_dir / ".tls.tailscale.crt.tmp"
    key_tmp = config.config_dir / ".tls.tailscale.key.tmp"
    try:
        try:
            res = subprocess.run(
                [
                    "tailscale", "cert",
                    "--cert-file", str(cert_tmp),
                    "--key-file", str(key_tmp),
                    domain,
                ],
                text=True, capture_output=True, timeout=timeout, check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return False
        if res.returncode != 0 or not cert_tmp.exists() or not key_tmp.exists():
            return False
        os.chmod(key_tmp, 0o600)
        os.chmod(cert_tmp, 0o644)
        os.replace(key_tmp, config.key_path)
        os.replace(cert_tmp, config.cert_path)
        return True
    finally:
        for p in (cert_tmp, key_tmp):
            try:
                p.unlink()
            except FileNotFoundError:
                pass


def ensure_tls(config, check_days=30, valid_days=365, force=False):
    """Idempotently ensure the cert exists, covers the configured names, and is not near expiry."""
    if not force and config.cert_path.exists() and config.key_path.exists():
        if cert_valid_beyond(config.cert_path, check_days * 86400) and cert_covers(
            config.cert_path, config.tls_dns, config.tls_ips
        ):
            return "unchanged"
    source_switched = False
    if config.tls_source == "tailscale":
        if issue_tailscale_cert(config):
            return "renewed:tailscale"
        config.tls_source = "local"
        source_switched = True
    ensure_ca(config)
    issue_leaf(
        config,
        dns=config.tls_dns,
        ips=config.tls_ips,
        days=valid_days,
        force=True,
    )
    if source_switched:
        save_config(config)
    return "renewed:local"


def issue_leaf(config, dns=None, ips=None, days=365, force=False):
    dns = list(config.tls_dns if dns is None else dns)
    ips = list(config.tls_ips if ips is None else ips)
    if not dns and not ips:
        raise ConfigError("tls needs at least one dns name or ip")
    ensure_ca(config)
    _ensure_dir(config.config_dir)
    if not force and config.cert_path.exists() and config.key_path.exists():
        if cert_valid_beyond(config.cert_path, days * 86400):
            return False
    key_tmp = config.config_dir / ".tls.key.tmp"
    csr_tmp = config.config_dir / ".tls.csr.tmp"
    cert_tmp = config.config_dir / ".tls.crt.tmp"
    ext_tmp = config.config_dir / ".tls.ext.tmp"
    cn = dns[0] if dns else ips[0]
    sans = [f"DNS:{name}" for name in dns] + [f"IP:{addr}" for addr in ips]
    ext = (
        f"subjectAltName={','.join(sans)}\n"
        "basicConstraints=CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid,issuer\n"
    )
    try:
        ext_tmp.write_text(ext, encoding="utf-8")
        _openssl([
            "req", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key_tmp), "-out", str(csr_tmp),
            "-subj", f"/CN={cn}",
        ], cwd=config.config_dir)
        _openssl([
            "x509", "-req", "-in", str(csr_tmp),
            "-CA", str(config.ca_cert_path), "-CAkey", str(config.ca_key_path),
            "-CAserial", str(config.ca_serial_path), "-CAcreateserial",
            "-out", str(cert_tmp), "-days", str(int(days)),
            "-extfile", str(ext_tmp),
        ], cwd=config.config_dir)
        os.chmod(key_tmp, 0o600)
        os.chmod(cert_tmp, 0o644)
        os.replace(key_tmp, config.key_path)
        os.replace(cert_tmp, config.cert_path)
    finally:
        for p in (key_tmp, csr_tmp, cert_tmp, ext_tmp):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
    return True


def renew_if_due(config, check_days=30, valid_days=365, force=False):
    return ensure_tls(
        config,
        check_days=check_days,
        valid_days=valid_days,
        force=force,
    ) != "unchanged"
