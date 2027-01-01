"""Client für die Host-Overrides von Unbound auf OPNsense."""

from __future__ import annotations

import httpx

from ..config import Settings
from ..i18n import t
from .base import Provider, ProviderError, Record

MARK = "Managed by LanCache DNS Sync"
RELOAD_TIMEOUT = 120


class OpnsenseClient(Provider):
    name = "opnsense"
    title = "OPNsense"
    effect = "reload"
    wildcard_is_zone = True  # OPNsense schreibt Wildcards als "local-zone ... redirect"

    def __init__(self, settings: Settings):
        super().__init__(settings, "/api/unbound", auth=httpx.BasicAuth(settings.user, settings.secret))

    def check(self) -> dict:
        # Ohne ID liefert der Aufruf ein leeres Formular, daran zeigt sich der Funktionsumfang.
        form = self._object("GET", "/settings/get_host_override").get("host")
        if not isinstance(form, dict):
            raise self._unexpected()
        if not {"ttl", "addptr"} <= form.keys():
            raise ProviderError(t("This OPNsense version is too old: its host overrides have no TTL"), fatal=True)
        self._require_running()
        return {"version": "", "site": ""}

    def _require_running(self) -> None:
        status = str(self._object("GET", "/service/status").get("status") or "unknown")
        if status != "running":
            raise ProviderError(t("Unbound is not running on OPNsense (status: {status})", status=status), fatal=True)

    def records(self) -> list[Record]:
        body = self._object("GET", "/settings/search_host_override", params={"current": 1, "rowCount": -1})
        rows, total = body.get("rows"), body.get("total")
        if not isinstance(rows, list) or not isinstance(total, int) or len(rows) < total:
            raise self._incomplete()
        found = []
        for row in rows:
            aliases = row.get("_children") or []
            # Mit dem Eintrag verschwänden auch seine Aliase. Deshalb bleibt er unberührt.
            found.append(self._record(row, editable=not aliases))
            for alias in aliases:
                # Leere Felder übernimmt ein Alias von seinem Eintrag.
                own = {k: alias.get(k) or row.get(k) for k in ("hostname", "domain")}
                enabled = "1" if str(row.get("enabled")) == str(alias.get("enabled")) == "1" else "0"
                found.append(self._record({**row, **own, "uuid": alias.get("uuid"), "enabled": enabled}, editable=False))
        return found

    @staticmethod
    def _record(row: dict, editable: bool) -> Record:
        kind = str(row.get("rr") or "A")
        name = ".".join(part for part in (str(row.get("hostname") or ""), str(row.get("domain") or "")) if part)
        ttl = str(row.get("ttl") or "")
        return Record(
            id=str(row["uuid"]),
            type="ALIAS" if kind == "A" and not editable else kind,
            domain=name.lower().rstrip("."),
            value=str(row.get("server") or row.get("mx") or row.get("txtdata") or ""),
            ttl=int(ttl) if ttl.isdigit() else None,
            enabled=str(row.get("enabled")) == "1",
            marked=editable and row.get("description") == MARK,
        )

    def _save(self, path: str, domain: str, ip: str, ttl: int) -> dict:
        hostname, _, rest = domain.partition(".")
        host = {
            "enabled": "1",
            "hostname": hostname,
            "domain": rest,
            "rr": "A",
            "server": ip,
            "ttl": str(ttl),
            "addptr": "0",  # sonst zeigt die Rückwärtsauflösung des LanCache auf eine CDN-Domain
            "description": MARK,
        }
        return self._done(self._object("POST", path, json={"host": host}), "saved")

    @staticmethod
    def _done(body: dict, expected: str) -> dict:
        """OPNsense meldet abgelehnte Eingaben mit Status 200."""
        if body.get("result") == expected:
            return body
        details = body.get("validations")
        reasons = details.values() if isinstance(details, dict) else [body.get("result") or "failed"]
        message = "; ".join(" ".join(map(str, r)) if isinstance(r, list) else str(r) for r in reasons)
        raise ProviderError(t("DNS server reports: {message}", message=message))

    def create(self, domain: str, ip: str, ttl: int) -> Record:
        body = self._save("/settings/add_host_override", domain, ip, ttl)
        return Record(str(body.get("uuid") or ""), "A", domain, ip, ttl, True, True)

    def update(self, record_id: str, domain: str, ip: str, ttl: int) -> Record:
        self._save(f"/settings/set_host_override/{record_id}", domain, ip, ttl)
        return Record(record_id, "A", domain, ip, ttl, True, True)

    def delete(self, record_id: str) -> None:
        # Ein leeres JSON-Objekt, weil OPNsense leere JSON-Anfragen ablehnt.
        self._done(self._object("POST", f"/settings/del_host_override/{record_id}", json={}), "deleted")

    def commit(self) -> None:
        body = self._object("POST", "/service/reconfigure", json={}, timeout=RELOAD_TIMEOUT)
        if body.get("status") != "ok":
            message = str(body.get("status_msg") or body.get("status") or "failed")
            raise ProviderError(t("DNS server reports: {message}", message=message), fatal=True)
        self._require_running()
