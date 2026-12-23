"""Client für die DNS-Policies der offiziellen UniFi Network API (ab Network 10.1)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import httpx

from .config import Settings
from .i18n import t
from .tls import PinnedContext

BASE = "/proxy/network/integration/v1"
PAGE = 200
MIN_VERSION = (10, 1)


class UnifiError(Exception):
    """Fehler der UDM. `fatal` heißt: weitere Schreibzugriffe sind zwecklos."""

    def __init__(self, message: str, *, code: str = "", fatal: bool = False):
        super().__init__(message)
        self.code = code
        self.fatal = fatal


class CertificateError(UnifiError):
    """Das Zertifikat ist unbekannt oder ein anderes als das bestätigte."""

    def __init__(self, seen: str, expected: str):
        template = (
            t("The gateway presents a different certificate than the confirmed one. Fingerprint: {seen}", seen=seen)
            if expected
            else t("The certificate of the gateway has not been confirmed yet. Fingerprint: {seen}", seen=seen)
        )
        super().__init__(template, fatal=True)
        self.seen = seen
        self.expected = expected


@dataclass(frozen=True)
class Record:
    id: str
    type: str
    domain: str
    value: str
    ttl: int | None
    enabled: bool


def _record(raw: dict) -> Record:
    value = raw.get("ipv4Address") or raw.get("ipv6Address") or raw.get("targetDomain") or raw.get("ipAddress") or ""
    return Record(
        id=str(raw["id"]),
        type=str(raw["type"]),
        domain=str(raw.get("domain") or "").lower().rstrip("."),
        value=str(value),
        ttl=raw.get("ttlSeconds"),
        enabled=bool(raw.get("enabled", True)),
    )


class UnifiClient:
    def __init__(self, settings: Settings):
        settings.require("unifi_host", "unifi_api_key")
        self._site_name = settings.unifi_site or "default"
        self._site_id = ""
        # Ohne bestätigten Fingerabdruck lehnt der Kontext jedes Zertifikat ab.
        self._pin = None if settings.unifi_verify_tls else PinnedContext.create(settings.unifi_tls_fingerprint)
        self._http = httpx.Client(
            base_url=settings.unifi_host + BASE,
            headers={"X-API-KEY": settings.unifi_api_key, "Accept": "application/json"},
            verify=self._pin or True,
            timeout=httpx.Timeout(20, connect=6),
            follow_redirects=False,  # der API-Key darf nicht an ein anderes Ziel gehen
            trust_env=False,
        )

    def __enter__(self) -> UnifiClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # --- HTTP -----------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: object) -> dict:
        attempts = 3
        for attempt in range(1, attempts + 1):
            last = attempt == attempts
            try:
                response = self._http.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                if self._pin and self._pin.rejected:
                    raise CertificateError(self._pin.seen, self._pin.expected) from exc
                # Schreibzugriffe nie wiederholen: Sie könnten trotzdem angekommen sein.
                if method == "GET" and not last:
                    time.sleep(attempt)
                    continue
                error = str(exc) or type(exc).__name__
                raise UnifiError(t("Gateway not reachable: {error}", error=error), fatal=True) from exc
            if response.status_code == 429 and not last:
                time.sleep(self._retry_after(response, attempt))
                continue
            if response.status_code >= 500 and method == "GET" and not last:
                time.sleep(attempt)
                continue
            return self._decode(response)
        raise AssertionError("unreachable")

    @staticmethod
    def _retry_after(response: httpx.Response, attempt: int) -> float:
        try:
            return min(max(float(response.headers.get("Retry-After", "")), 0.5), 30)
        except ValueError:
            return attempt * 2

    @staticmethod
    def _decode(response: httpx.Response) -> dict:
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = None
        if response.is_success and isinstance(body, dict):
            return body
        status = response.status_code
        info = body if isinstance(body, dict) else {}
        code = str(info.get("code") or "")
        if status in (401, 403):
            raise UnifiError(
                t("The gateway rejects the API key (invalid or missing permissions)"), code=code, fatal=True
            )
        if response.is_success or response.is_redirect:
            raise UnifiError(t("Unexpected response. Is this the address of the gateway?"), fatal=True)
        message = str(info.get("message") or f"HTTP {status}")
        raise UnifiError(
            t("Gateway reports: {message}", message=message), code=code, fatal=status == 429 or status >= 500
        )

    def _pages(self, path: str) -> list[dict]:
        """Liest alle Seiten. Eine unvollständige Liste ist ein Fehler, sonst
        würden vorhandene Einträge als fehlend gelten und doppelt angelegt."""
        items: list[dict] = []
        while True:
            body = self._request("GET", path, params={"offset": len(items), "limit": PAGE})
            data, total = body.get("data"), body.get("totalCount")
            if not isinstance(data, list) or not isinstance(total, int):
                raise UnifiError(t("The gateway returned an incomplete list"), fatal=True)
            items += data
            if len(items) >= total:
                return items
            if not data:
                raise UnifiError(t("The gateway returned an incomplete list"), fatal=True)

    # --- API ------------------------------------------------------------

    def version(self) -> str:
        return str(self._request("GET", "/info").get("applicationVersion") or "")

    def check(self) -> dict:
        """Prüft Adresse, API-Key, Version und Site."""
        version = self.version()
        numbers = tuple(int(n) for n in re.findall(r"\d+", version)[:2])
        if numbers and numbers < MIN_VERSION:
            raise UnifiError(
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
        raise UnifiError(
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
        return _record(self._request("POST", self._policies, json=self._body(domain, ip, ttl)))

    def update(self, record_id: str, domain: str, ip: str, ttl: int) -> Record:
        return _record(self._request("PUT", f"{self._policies}/{record_id}", json=self._body(domain, ip, ttl)))

    def delete(self, record_id: str) -> None:
        self._request("DELETE", f"{self._policies}/{record_id}")
