"""Client für die DNS-Umschreibungen von AdGuard Home (ab 0.107.68)."""

from __future__ import annotations

import ipaddress
import re

import httpx

from ..config import Settings
from ..i18n import t
from .base import Provider, ProviderError, Record

MIN_VERSION = (0, 107, 68)  # seitdem lassen sich Umschreibungen per API aktivieren


def _type(answer: str) -> str:
    if answer == "AAAA":
        return "AAAA"
    try:
        return "A" if ipaddress.ip_address(answer).version == 4 else "AAAA"
    except ValueError:
        return "CNAME"  # auch der Sonderwert "A": Er lässt die Antwort des Upstreams durch


class AdGuardClient(Provider):
    name = "adguard"
    title = "AdGuard Home"
    has_ttl = False

    def __init__(self, settings: Settings):
        super().__init__(settings, "/control", auth=httpx.BasicAuth(settings.user, settings.secret))
        self._duplicates: set[str] = set()

    def check(self) -> dict:
        version = str(self._object("GET", "/status").get("version") or "")
        numbers = tuple(int(n) for n in re.findall(r"\d+", version)[:3])
        if numbers and numbers < MIN_VERSION:
            raise ProviderError(
                t("AdGuard Home {version} is too old, 0.107.68 or later is required", version=version), fatal=True
            )
        if self._object("GET", "/rewrite/settings").get("enabled") is False:
            raise ProviderError(t("DNS rewrites are switched off in AdGuard Home. Please switch them on."), fatal=True)
        return {"version": version.removeprefix("v"), "site": ""}

    def records(self) -> list[Record]:
        rows = self._request("GET", "/rewrite/list")
        if not isinstance(rows, list):
            raise self._incomplete()
        # Gleiche Einträge zusammenfassen: AdGuard kann sie nur gemeinsam löschen.
        found: dict[str, Record] = {}
        for raw in rows:
            domain, answer = str(raw["domain"]), str(raw["answer"])
            key = f"{domain} {answer}"
            enabled = raw.get("enabled", True) is not False
            if key in found:
                self._duplicates.add(key)
                enabled = enabled or found[key].enabled
            found[key] = Record(key, _type(answer), domain.lower().rstrip("."), answer, None, enabled)
        return list(found.values())

    def create(self, domain: str, ip: str, ttl: int) -> Record:
        self._request("POST", "/rewrite/add", json={"domain": domain, "answer": ip, "enabled": True})
        return Record(f"{domain} {ip}", "A", domain, ip, None, True)

    def update(self, record_id: str, domain: str, ip: str, ttl: int) -> Record:
        new = {"domain": domain, "answer": ip, "enabled": True}
        self._request("PUT", "/rewrite/update", json={"target": self._entry(record_id), "update": new})
        if record_id in self._duplicates and record_id != f"{domain} {ip}":
            self.delete(record_id)  # AdGuard ändert nur den ersten von mehreren gleichen Einträgen
        return Record(f"{domain} {ip}", "A", domain, ip, None, True)

    def delete(self, record_id: str) -> None:
        self._request("POST", "/rewrite/delete", json=self._entry(record_id))

    @staticmethod
    def _entry(record_id: str) -> dict:
        domain, answer = record_id.split(" ", 1)
        return {"domain": domain, "answer": answer}
