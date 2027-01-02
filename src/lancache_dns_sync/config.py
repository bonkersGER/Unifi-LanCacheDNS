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

DEFAULT_PROVIDER = "unifi"
CONNECTION_FIELDS = {  # nötige Angaben je DNS-Server
    "unifi": ("host", "secret"),
    "adguard": ("host", "user", "secret"),
    "opnsense": ("host", "user", "secret"),
}
HTTP_ALLOWED = {"adguard"}

ENV_NAMES = {
    "provider": "DNS_PROVIDER",
    "host": "TARGET_HOST",
    "user": "TARGET_USER",
    "secret": "TARGET_SECRET",
    "tls_fingerprint": "TARGET_TLS_FINGERPRINT",
    "verify_tls": "TARGET_VERIFY_TLS",
    "allow_http": "TARGET_ALLOW_HTTP",
    "lancache_ip": "LANCACHE_IP",
    "record_ttl": "RECORD_TTL",
    "dns_server": "DNS_SERVER",
    "auto_update": "AUTO_UPDATE_HOURS",
}
# Gelten nur für UniFi, damit ein UniFi-Key nie an einen anderen DNS-Server geht.
UNIFI_ENV_NAMES = {
    "host": "UNIFI_HOST",
    "secret": "UNIFI_API_KEY",
    "site": "UNIFI_SITE",
    "tls_fingerprint": "UNIFI_TLS_FINGERPRINT",
    "verify_tls": "UNIFI_VERIFY_TLS",
}
GENERAL = ("lancache_ip", "record_ttl", "auto_update")  # gelten für jeden DNS-Server
OLD_NAMES = {  # settings.json bis 0.1
    "unifi_host": "host",
    "unifi_api_key": "secret",
    "unifi_site": "site",
    "unifi_tls_fingerprint": "tls_fingerprint",
    "unifi_verify_tls": "verify_tls",
}


def env_name(field: str, provider: str) -> str:
    """Die Variable, die Meldungen für eine Einstellung nennen."""
    return (UNIFI_ENV_NAMES.get(field) if provider == "unifi" else None) or ENV_NAMES[field]


class ConfigError(Exception):
    """Fehlende oder ungültige Einstellung."""


@dataclass(frozen=True)
class Settings:
    provider: str = DEFAULT_PROVIDER
    host: str = ""
    user: str = ""
    secret: str = ""
    site: str = "default"
    tls_fingerprint: str = ""
    verify_tls: bool = False
    allow_http: bool = False
    lancache_ip: str = ""
    record_ttl: int = 60
    dns_server: str = ""
    auto_update: int = 0  # Stunden zwischen zwei Prüfungen, 0 = aus

    def require(self, *names: str) -> None:
        missing = [self.env_name(n) for n in names if not getattr(self, n)]
        if missing:
            raise ConfigError(t("Missing settings: {names}", names=", ".join(missing)))

    def env_name(self, field: str) -> str:
        return env_name(field, self.provider)

    @property
    def connection_fields(self) -> tuple[str, ...]:
        return CONNECTION_FIELDS[self.provider]

    @property
    def dns_host(self) -> str:
        return self.dns_server or urlsplit(self.host).hostname or ""

    def __repr__(self) -> str:  # Zugangsdaten dürfen nie in einem Log landen
        return f"Settings(provider={self.provider!r}, host={self.host!r}, lancache_ip={self.lancache_ip!r})"


def data_dir() -> Path:
    return Path(os.environ.get("DATA_DIR") or "data")


def normalize_host(value: str, provider: str = DEFAULT_PROVIDER, allow_http: bool = False) -> str:
    value = value.strip().rstrip("/")
    if not value:
        return ""
    if "://" not in value:
        value = "https://" + value
    parts = urlsplit(value)
    http_possible = provider in HTTP_ALLOWED
    if parts.scheme == "http" and not (http_possible and allow_http):
        if http_possible:
            raise ConfigError(
                t("With http://, the login is sent unencrypted. Allow HTTP explicitly (TARGET_ALLOW_HTTP) or use https://")
            )
        raise ConfigError(
            t("The address must use https://, otherwise the login would be sent unencrypted")
        )
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (
        parts.scheme not in ("https", "http")
        or not parts.hostname
        or port == -1
        or parts.path
        or parts.query
        or parts.fragment
        or parts.username
        or re.search(r"\s", value)
    ):
        raise ConfigError(t("The address must be an IP or host name without a path, e.g. 192.168.1.1"))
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
    if name == "provider":
        provider = str(value).strip().lower()
        if provider not in CONNECTION_FIELDS:
            raise ConfigError(
                t("Unknown DNS server: {name}. Available: {available}", name=value, available=", ".join(CONNECTION_FIELDS))
            )
        return provider
    if name == "lancache_ip":
        return normalize_ip(str(value))
    if name == "tls_fingerprint":
        fingerprint = parse_fingerprint(str(value)) if str(value).strip() else ""
        if fingerprint is None:
            raise ConfigError(t("The fingerprint must be a SHA-256 value with 64 hexadecimal digits"))
        return fingerprint
    if name in ("verify_tls", "allow_http"):
        return _bool(value)
    if name == "record_ttl":
        try:
            ttl = int(str(value))
        except ValueError:
            raise ConfigError(t("RECORD_TTL is not a number: {value}", value=value)) from None
        if not 1 <= ttl <= 86400:
            raise ConfigError(t("RECORD_TTL must be between 1 and 86400 seconds"))
        return ttl
    if name == "auto_update":
        try:
            hours = int(str(value))
        except ValueError:
            hours = -1
        if not 0 <= hours <= 720:
            raise ConfigError(t("AUTO_UPDATE_HOURS must be a whole number between 0 (off) and 720: {value}", value=value))
        return hours
    text = str(value).strip()
    return text


def _clean_all(values: dict[str, object]) -> dict[str, object]:
    """Prüft alle Werte. Adresse und Zugangsdaten hängen vom DNS-Server ab."""
    cleaned = {k: _clean(k, v) for k, v in values.items() if k != "host"}
    provider = str(cleaned.get("provider") or DEFAULT_PROVIDER)
    if "host" in values:
        cleaned["host"] = normalize_host(str(values["host"]), provider, bool(cleaned.get("allow_http")))
    secret = str(cleaned.get("secret") or "")
    if provider != "adguard" and secret and not re.fullmatch(r"[\x21-\x7e]+", secret):  # Passwörter dürfen alles enthalten
        raise ConfigError(t("The API key contains invalid characters"))
    return cleaned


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

    def provider(self, override: object = None) -> str:
        value = override or os.environ.get("DNS_PROVIDER", "").strip() or self.stored().get("provider")
        return str(_clean("provider", value or DEFAULT_PROVIDER))

    def from_env(self, provider: str | None = None) -> dict[str, str]:
        provider = provider or self.provider()
        names = [UNIFI_ENV_NAMES] if provider == "unifi" else []
        names.append(ENV_NAMES)  # die allgemeinen Namen haben Vorrang
        return {n: os.environ[e] for group in names for n, e in group.items() if os.environ.get(e, "").strip()}

    def stored(self) -> dict:
        known = {f.name for f in fields(Settings)}
        data = read_json(self.path)
        old = {OLD_NAMES[k]: v for k, v in data.items() if k in OLD_NAMES}
        return {**old, **{k: v for k, v in data.items() if k in known}}

    def load(self, **overrides: object) -> Settings:
        provider = self.provider(overrides.get("provider"))
        stored = self.stored()
        if _clean("provider", stored.get("provider") or DEFAULT_PROVIDER) != provider:
            # Die gespeicherte Verbindung gehört zu einem anderen DNS-Server.
            stored = {k: v for k, v in stored.items() if k in GENERAL}
        merged: dict[str, object] = {**stored, **self.from_env(provider)}
        merged.update({k: v for k, v in overrides.items() if v is not None})
        merged["provider"] = provider
        return Settings(**_clean_all(merged))

    def preview(self, changes: dict[str, object]) -> Settings:
        """Die Einstellungen, wie sie nach `save(changes)` gelten würden."""
        return Settings(**_clean_all({**self._merge(changes), **self.from_env(str(self._merge(changes)["provider"]))}))

    def save(self, changes: dict[str, object]) -> None:
        data = self._merge(changes)
        env = self.from_env(str(data["provider"]))
        checked = _clean_all({**data, **({"allow_http": env["allow_http"]} if "allow_http" in env else {})})
        write_json(self.path, {k: checked[k] for k in data})

    def _merge(self, changes: dict[str, object]) -> dict[str, object]:
        provider = self.provider(None if os.environ.get("DNS_PROVIDER", "").strip() else changes.get("provider"))
        env = self.from_env(provider)
        data = self.stored()
        if str(data.get("provider") or DEFAULT_PROVIDER) != provider:
            data = {k: v for k, v in data.items() if k in GENERAL}
        data.update({k: v for k, v in changes.items() if k not in env})
        # Auch bei einer Vorgabe per Umgebungsvariable: Die Verbindung gehört zu diesem DNS-Server.
        data["provider"] = provider
        return data
