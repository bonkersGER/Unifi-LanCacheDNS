"""Gemeinsame Basis: HTTP, Zertifikatsprüfung und die Schnittstelle für den Abgleich."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import ClassVar

import httpx

from ..config import Settings
from ..i18n import t
from ..tls import PinnedContext


class ProviderError(Exception):
    """Fehler des DNS-Servers. `fatal` heißt: weitere Schreibzugriffe sind zwecklos."""

    def __init__(self, message: str, *, code: str = "", fatal: bool = False):
        super().__init__(message)
        self.code = code
        self.fatal = fatal


class CertificateError(ProviderError):
    """Das Zertifikat ist unbekannt oder ein anderes als das bestätigte."""

    def __init__(self, seen: str, expected: str, variable: str = ""):
        template = (
            t("The DNS server presents a different certificate than the confirmed one. Fingerprint: {seen}", seen=seen)
            if expected
            else t("The certificate of the DNS server has not been confirmed yet. Fingerprint: {seen}", seen=seen)
        )
        super().__init__(template, fatal=True)
        self.seen = seen
        self.expected = expected
        self.variable = variable  # Umgebungsvariable für den Fingerabdruck


@dataclass(frozen=True)
class Record:
    id: str
    type: str  # A, AAAA, CNAME, ... oder ALIAS für einen A-Eintrag, den das Tool nicht ändern kann
    domain: str
    value: str
    ttl: int | None
    enabled: bool
    marked: bool = False  # trägt die Markierung dieses Tools


class Provider:
    """Ein DNS-Server, dessen Einträge das Tool verwaltet."""

    name: ClassVar[str]
    title: ClassVar[str]
    has_ttl: ClassVar[bool] = True
    # "restarts": jeder Schreibvorgang kann DNS unterbrechen, "reload": nur commit(), "none": gar nicht
    effect: ClassVar[str] = "none"
    # Eine Wildcard übernimmt die ganze Zone samt Hauptnamen, einzelne Einträge darunter sind ungültig.
    wildcard_is_zone: ClassVar[bool] = False

    def __init__(self, settings: Settings, base: str, **options: object):
        settings.require(*settings.connection_fields)
        self._variable = settings.env_name("tls_fingerprint")
        # Ohne bestätigten Fingerabdruck lehnt der Kontext jedes Zertifikat ab.
        self._pin = None if settings.verify_tls else PinnedContext.create(settings.tls_fingerprint)
        self._http = httpx.Client(
            base_url=settings.host + base,
            verify=self._pin or True,
            timeout=httpx.Timeout(20, connect=6),
            follow_redirects=False,  # die Zugangsdaten dürfen nicht an ein anderes Ziel gehen
            trust_env=False,
            **options,
        )

    def __enter__(self) -> Provider:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    # --- Schnittstelle --------------------------------------------------

    def check(self) -> dict:
        """Prüft Adresse, Zugangsdaten und Version. Liefert `version` und `site`, notfalls leer."""
        raise NotImplementedError

    def records(self) -> list[Record]:
        raise NotImplementedError

    def create(self, domain: str, ip: str, ttl: int) -> Record:
        raise NotImplementedError

    def update(self, record_id: str, domain: str, ip: str, ttl: int) -> Record:
        raise NotImplementedError

    def delete(self, record_id: str) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        """Aktiviert geschriebene Änderungen, falls der DNS-Server das nicht selbst tut."""

    # --- HTTP -----------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs: object) -> object:
        attempts = 3
        for attempt in range(1, attempts + 1):
            last = attempt == attempts
            try:
                response = self._http.request(method, path, **kwargs)
            except httpx.HTTPError as exc:
                if self._pin and self._pin.rejected:
                    raise CertificateError(self._pin.seen, self._pin.expected, self._variable) from exc
                # Schreibzugriffe nie wiederholen: Sie könnten trotzdem angekommen sein.
                if method == "GET" and not last:
                    time.sleep(attempt)
                    continue
                error = str(exc) or type(exc).__name__
                raise ProviderError(t("DNS server not reachable: {error}", error=error), fatal=True) from exc
            if response.status_code == 429 and not last:
                time.sleep(self._retry_after(response, attempt))
                continue
            if response.status_code >= 500 and method == "GET" and not last:
                time.sleep(attempt)
                continue
            return self._decode(response)
        raise AssertionError("unreachable")

    def _object(self, method: str, path: str, **kwargs: object) -> dict:
        body = self._request(method, path, **kwargs)
        if not isinstance(body, dict):
            raise self._unexpected()
        return body

    @staticmethod
    def _retry_after(response: httpx.Response, attempt: int) -> float:
        try:
            return min(max(float(response.headers.get("Retry-After", "")), 0.5), 30)
        except ValueError:
            return attempt * 2

    @staticmethod
    def _unexpected() -> ProviderError:
        return ProviderError(t("Unexpected response. Is this the address of the DNS server?"), fatal=True)

    @staticmethod
    def _incomplete() -> ProviderError:
        return ProviderError(t("The DNS server returned an incomplete list"), fatal=True)

    @classmethod
    def _decode(cls, response: httpx.Response) -> object:
        try:
            body = response.json() if response.content else {}
        except ValueError:
            body = None
        if response.is_success and body is not None:
            return body
        status = response.status_code
        info = body if isinstance(body, dict) else {}
        code = str(info.get("code") or "")
        if status in (401, 403):
            raise ProviderError(
                t("The DNS server rejects the API key or login (invalid or missing permissions)"), code=code, fatal=True
            )
        if response.is_success or response.is_redirect:
            raise cls._unexpected()
        plain = response.text.strip() if response.headers.get("Content-Type", "").startswith("text/plain") else ""
        message = str(info.get("message") or plain[:200] or f"HTTP {status}")
        raise ProviderError(
            t("DNS server reports: {message}", message=message), code=code, fatal=status == 429 or status >= 500
        )
