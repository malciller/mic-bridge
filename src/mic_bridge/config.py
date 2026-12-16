import ipaddress
import json
import os
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(RuntimeError):
    pass


def default_config_path():
    env = os.environ.get("MIC_BRIDGE_CONFIG")
    if env:
        return Path(env).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    if base:
        return Path(base).expanduser() / "mic-bridge" / "config.json"
    return Path.home() / ".config" / "mic-bridge" / "config.json"


def generate_token():
    return secrets.token_urlsafe(24)


def derive_sans(host):
    dns = []
    ips = []
    try:
        ipaddress.ip_address(host)
        ips.append(host)
    except ValueError:
        dns.append(host)
    if "localhost" not in dns:
        dns.append("localhost")
    if "127.0.0.1" not in ips:
        ips.append("127.0.0.1")
    return dns, ips


@dataclass
class Config:
    path: Path
    host: str = "127.0.0.1"
    https_port: int = 8443
    token: str = ""
    tls_dns: list[str] = field(default_factory=list)
    tls_ips: list[str] = field(default_factory=list)
    tls_source: str = "local"
    onboarding_port: int = 0

    @property
    def config_dir(self):
        return self.path.parent

    @property
    def cert_path(self):
        return self.config_dir / "tls.crt"

    @property
    def key_path(self):
        return self.config_dir / "tls.key"

    @property
    def ca_cert_path(self):
        return self.config_dir / "ca" / "ca.crt"

    @property
    def ca_key_path(self):
        return self.config_dir / "ca" / "ca.key"

    @property
    def ca_serial_path(self):
        return self.config_dir / "ca" / "ca.srl"


def load_config(path=None):
    path = Path(path).expanduser() if path is not None else default_config_path()
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise ConfigError(f"config not found: {path} (run mic-bridge init)") from None
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from None
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid json in {path}: {exc}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"config must be a json object: {path}")
    host = raw.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host.strip():
        raise ConfigError("config: host must be a non-empty string")
    try:
        https_port = int(raw.get("https_port", 8443))
    except (TypeError, ValueError):
        raise ConfigError("config: https_port must be an integer") from None
    if not 1 <= https_port <= 65535:
        raise ConfigError("config: https_port out of range")
    try:
        onboarding_port = int(raw.get("onboarding_port", 0))
    except (TypeError, ValueError):
        raise ConfigError("config: onboarding_port must be an integer") from None
    if not 0 <= onboarding_port <= 65535:
        raise ConfigError("config: onboarding_port out of range")
    token = raw.get("token")
    if not isinstance(token, str) or not token:
        raise ConfigError("config: token must be a non-empty string")
    tls = raw.get("tls")
    default_dns, default_ips = derive_sans(host)
    tls_source = "local"
    if tls is None:
        tls_dns, tls_ips = default_dns, default_ips
    elif isinstance(tls, dict):
        tls_dns = tls.get("dns", default_dns)
        tls_ips = tls.get("ip", default_ips)
        tls_source = tls.get("source", "local")
        if not isinstance(tls_dns, list) or not all(isinstance(x, str) and x for x in tls_dns):
            raise ConfigError("config: tls.dns must be a list of strings")
        if not isinstance(tls_ips, list) or not all(isinstance(x, str) and x for x in tls_ips):
            raise ConfigError("config: tls.ip must be a list of strings")
        if not tls_dns and not tls_ips:
            raise ConfigError("config: tls needs at least one dns name or ip")
        if tls_source not in ("local", "tailscale"):
            raise ConfigError("config: tls.source must be local or tailscale")
    else:
        raise ConfigError("config: tls must be an object")
    return Config(
        path=path,
        host=host.strip(),
        https_port=https_port,
        token=token,
        tls_dns=list(tls_dns),
        tls_ips=list(tls_ips),
        tls_source=tls_source,
        onboarding_port=onboarding_port,
    )


def public_host(config):
    for name in config.tls_dns:
        if name not in ("localhost", "127.0.0.1"):
            return name
    return config.host


def config_to_dict(config):
    data = {
        "host": config.host,
        "https_port": config.https_port,
        "token": config.token,
        "tls": {
            "dns": list(config.tls_dns),
            "ip": list(config.tls_ips),
            "source": config.tls_source,
        },
    }
    if config.onboarding_port:
        data["onboarding_port"] = config.onboarding_port
    return data


def save_config(config):
    path = Path(config.path).expanduser()
    parent = path.parent
    created = not parent.exists()
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if created:
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass
    fd, tmp_path = tempfile.mkstemp(prefix=".config-", dir=parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config_to_dict(config), f, indent=2)
            f.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)
