"""Client für die DNS-Policies der offiziellen UniFi Network API (ab Network 10.1)."""

from __future__ import annotations

import re

from ..config import Settings
from ..i18n import t
from .base import Provider, ProviderError, Record

PAGE = 200
MIN_VERSION = (10, 1)


def _record(raw: dict) -> Record:
    value = raw.get("ipv4Address") or raw.get("ipv6Address") or raw.get("targetDomain") or raw.get("ipAddress") or ""
    return Record(
        id=str(raw["id"]),
        type=str(raw["type"]).removesuffix("_RECORD"),
        domain=str(raw.get("domain") or "").lower().rstrip("."),
        value=str(value),
        ttl=raw.get("ttlSeconds"),
        enabled=bool(raw.get("enabled", True)),
    )


class UnifiClient(Provider):
    name = "unifi"
    title = "UniFi"
    effect = "restarts"

    def __init__(self, settings: Settings):
        super().__init__(
            settings,
            "/proxy/network/integration/v1",
            headers={"X-API-KEY": settings.secret, "Accept": "application/json"},
        )
        self._site_name = settings.site or "default"
        self._site_id = ""

    def _pages(self, path: str) -> list[dict]:
        """Liest alle Seiten. Eine unvollständige Liste ist ein Fehler, sonst
        würden vorhandene Einträge als fehlend gelten und doppelt angelegt."""
        items: list[dict] = []
        while True:
            body = self._object("GET", path, params={"offset": len(items), "limit": PAGE})
            data, total = body.get("data"), body.get("totalCount")
            if not isinstance(data, list) or not isinstance(total, int):
                raise self._incomplete()
            items += data
            if len(items) >= total:
                return items
            if not data:
                raise self._incomplete()

    def version(self) -> str:
        return str(self._object("GET", "/info").get("applicationVersion") or "")

    def check(self) -> dict:
        version = self.version()
        numbers = tuple(int(n) for n in re.findall(r"\d+", version)[:2])
        if numbers and numbers < MIN_VERSION:
            raise ProviderError(
                t("UniFi Network {version} is too old, 10.1 or later is required", version=version), fatal=True
            )
        return {"version": version, "site": self._site()["name"]}

    def _site(self) -> dict:
        sites = self._pages("/sites")
        wanted = self._site_name.lower()
        for site in sites:
            if wanted in (str(site.get(k, "")).lower() for k in ("internalReference", "id", "name")):
                self._site_id = str(site["id"])
                return {"id": self._site_id, "name": str(site.get("name") or self._site_name)}
        names = ", ".join(str(s.get("internalReference")) for s in sites) or "-"
        raise ProviderError(
            t('Site "{site}" not found. Available: {available}', site=self._site_name, available=names), fatal=True
        )

    @property
    def _policies(self) -> str:
        if not self._site_id:
            self._site()
        return f"/sites/{self._site_id}/dns/policies"

    def records(self) -> list[Record]:
        return [_record(raw) for raw in self._pages(self._policies)]

    @staticmethod
    def _body(domain: str, ip: str, ttl: int) -> dict:
        return {"type": "A_RECORD", "enabled": True, "domain": domain, "ipv4Address": ip, "ttlSeconds": ttl}

    def create(self, domain: str, ip: str, ttl: int) -> Record:
        return _record(self._object("POST", self._policies, json=self._body(domain, ip, ttl)))

    def update(self, record_id: str, domain: str, ip: str, ttl: int) -> Record:
        return _record(self._object("PUT", f"{self._policies}/{record_id}", json=self._body(domain, ip, ttl)))

    def delete(self, record_id: str) -> None:
        self._object("DELETE", f"{self._policies}/{record_id}")
