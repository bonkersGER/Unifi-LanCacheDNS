"""Einstellungen: Parameter > Umgebungsvariable > gespeicherte Datei > Standard."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path
from urllib.parse import urlsplit

from .i18n import t
from .tls import parse_fingerprint

RFC1918 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]

ENV_NAMES = {
    "unifi_host": "UNIFI_HOST",
    "unifi_api_key": "UNIFI_API_KEY",
    "unifi_site": "UNIFI_SITE",
    "unifi_tls_fingerprint": "UNIFI_TLS_FINGERPRINT",
    "unifi_verify_tls": "UNIFI_VERIFY_TLS",
    "lancache_ip": "LANCACHE_IP",
    "record_ttl": "RECORD_TTL",
    "dns_server": "DNS_SERVER",
}


class ConfigError(Exception):
    """Fehlende oder ungültige Einstellung."""


@dataclass(frozen=True)
class Settings:
    unifi_host: str = ""
    unifi_api_key: str = ""
    unifi_site: str = "default"
    unifi_tls_fingerprint: str = ""
    unifi_verify_tls: bool = False
    lancache_ip: str = ""
    record_ttl: int = 60
    dns_server: str = ""

    def require(self, *names: str) -> None:
        missing = [ENV_NAMES[n] for n in names if not getattr(self, n)]
        if missing:
            raise ConfigError(t("Missing settings: {names}", names=", ".join(missing)))

    @property
    def dns_host(self) -> str:
        return self.dns_server or urlsplit(self.unifi_host).hostname or ""

    def __repr__(self) -> str:  # der API-Key darf nie in einem Log landen
        return f"Settings(unifi_host={self.unifi_host!r}, lancache_ip={self.lancache_ip!r})"


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "data")


def normalize_host(value: str) -> str:
    value = value.strip().rstrip("/")
    if not value:
        return ""
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    if parts.scheme == "http":
        raise ConfigError(
            t("The gateway address must use https://, otherwise the API key would be sent unencrypted")
        )
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (
        parts.scheme != "https"
        or not parts.hostname
        or port == -1
        or parts.path
        or parts.query
        or parts.fragment
        or parts.username
        or re.search(r"\s", value)
    ):
        raise ConfigError(t("The gateway address must be an IP or host name without a path, e.g. 192.168.1.1"))
    return value


def normalize_ip(value: str, label: str = t("LanCache IP")) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        address = ipaddress.IPv4Address(value)
    except ValueError:
        raise ConfigError(t("{label} is not a valid IPv4 address: {value}", label=label, value=value)) from None
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_link_local:
        raise ConfigError(t("{label} cannot be used on the network: {value}", label=label, value=value))
    return str(address)


def is_rfc1918(ip: str) -> bool:
    return any(ipaddress.ip_address(ip) in net for net in RFC1918)


def _bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "ja"):
        return True
    if text in ("0", "false", "no", "off", "nein", ""):
        return False
    raise ConfigError(t("Invalid yes/no value: {value}", value=value))


def _clean(name: str, value: object) -> object:
    if name == "unifi_host":
        return normalize_host(str(value))
    if name == "lancache_ip":
        return normalize_ip(str(value))
    if name == "unifi_tls_fingerprint":
        fingerprint = parse_fingerprint(str(value)) if str(value).strip() else ""
        if fingerprint is None:
            raise ConfigError(t("The fingerprint must be a SHA-256 value with 64 hexadecimal digits"))
        return fingerprint
    if name == "unifi_verify_tls":
        return _bool(value)
    if name == "record_ttl":
        try:
            ttl = int(str(value))
        except ValueError:
            raise ConfigError(t("RECORD_TTL is not a number: {value}", value=value)) from None
        if not 1 <= ttl <= 86400:
            raise ConfigError(t("RECORD_TTL must be between 1 and 86400 seconds"))
        return ttl
    text = str(value).strip()
    if name == "unifi_api_key" and text and not re.fullmatch(r"[\x21-\x7e]+", text):
        raise ConfigError(t("The API key contains invalid characters"))
    return text


def write_json(path: Path, data: object) -> None:
    """Schreibt atomar, damit ein Abbruch keine halbe Datei hinterlässt."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
        os.replace(tmp, path)  # mkstemp legt mit Rechten 0600 an
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ConfigError(t("Cannot read {path}: {error}", path=path, error=exc)) from exc
    if not isinstance(data, dict):
        raise ConfigError(t("{path} has an unexpected format", path=path))
    return data


def load_env_file(path: Path) -> None:
    """Liest KEY=VALUE-Zeilen. Bereits gesetzte Variablen haben Vorrang."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ConfigError(t("Cannot read {path}: {error}", path=path, error=exc)) from exc
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), value)


class SettingsStore:
    def __init__(self, directory: Path):
        self.path = directory / "settings.json"

    def from_env(self) -> dict[str, str]:
        return {n: os.environ[e] for n, e in ENV_NAMES.items() if os.environ.get(e, "").strip()}

    def stored(self) -> dict:
        known = {f.name for f in fields(Settings)}
        return {k: v for k, v in read_json(self.path).items() if k in known}

    def load(self, **overrides: object) -> Settings:
        merged: dict[str, object] = {**self.stored(), **self.from_env()}
        merged.update({k: v for k, v in overrides.items() if v is not None})
        return Settings(**{k: _clean(k, v) for k, v in merged.items()})

    def save(self, changes: dict[str, object]) -> None:
        env = self.from_env()
        data = self.stored()
        data.update({k: _clean(k, v) for k, v in changes.items() if k not in env})
        write_json(self.path, data)
