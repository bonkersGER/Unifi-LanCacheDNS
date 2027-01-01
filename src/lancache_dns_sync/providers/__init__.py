"""Die unterstützten DNS-Server."""

from __future__ import annotations

from ..config import Settings
from .adguard import AdGuardClient
from .base import CertificateError, Provider, ProviderError, Record
from .opnsense import OpnsenseClient
from .unifi import UnifiClient

PROVIDERS: dict[str, type[Provider]] = {p.name: p for p in (UnifiClient, AdGuardClient, OpnsenseClient)}

__all__ = ["PROVIDERS", "CertificateError", "Provider", "ProviderError", "Record", "connect"]


def connect(settings: Settings) -> Provider:
    return PROVIDERS[settings.provider](settings)
