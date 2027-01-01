"""Simuliertes AdGuard Home und OPNsense, aufgebaut auf der simulierten UDM.

Zum Ausprobieren des WebUI: python tests/fake_others.py adguard (oder opnsense)
"""

from __future__ import annotations

import base64
import sys
import threading
import uuid
from urllib.parse import urlsplit

from fake_udm import FakeUdm

USER, SECRET = "admin", "test-secret"
LOGIN = "Basic " + base64.b64encode(f"{USER}:{SECRET}".encode()).decode()


class FakeAdGuard(FakeUdm):
    """Umschreibungen ohne ID. Löschen trifft wie im Original alle gleichen Einträge."""

    provider = "adguard"

    def __init__(self, port: int = 0, dns_port: int = 0, tls: bool = False):
        self.rewrites: list[dict] = []
        self.enabled = True
        super().__init__(port, dns_port, tls)
        self.version = "v0.107.68"

    def seed(self, domain: str, value: str, enabled: bool = True) -> None:
        self.rewrites.append({"domain": domain, "answer": value, "enabled": enabled})

    def content(self) -> list[tuple[str, str]]:
        return sorted((r["domain"], r["answer"]) for r in self.rewrites)

    def handle(self, method: str, target: str, key: str | None, body: dict | None) -> tuple[int, object]:
        self.requests += 1
        if key != LOGIN:
            return 401, {}
        path = urlsplit(target).path.removeprefix("/control")
        if (method, path) == ("GET", "/status"):
            return 200, {"version": self.version, "running": True}
        if (method, path) == ("GET", "/rewrite/settings"):
            return 200, {"enabled": self.enabled}
        if (method, path) == ("GET", "/rewrite/list"):
            return 200, self.rewrites
        entry = (body or {}).get("update") or body or {}
        if entry.get("domain") in self.fail:
            status, message = self.fail[entry["domain"]]
            return status, {"message": message}
        self.writes.append((method, entry.get("domain", "")))
        same = lambda r, e: (r["domain"], r["answer"]) == (e["domain"], e["answer"])  # noqa: E731
        if (method, path) == ("POST", "/rewrite/add"):
            self.rewrites.append({"enabled": True, **body})
        elif (method, path) == ("POST", "/rewrite/delete"):
            self.rewrites = [r for r in self.rewrites if not same(r, body)]
        elif (method, path) == ("PUT", "/rewrite/update"):
            for i, r in enumerate(self.rewrites):
                if same(r, body["target"]):
                    self.rewrites[i] = {"enabled": r["enabled"], **body["update"]}
                    break
            else:
                return 400, {"message": "target rule not found"}
        else:
            return 404, {}
        return 200, {}

    def answers(self, name: str) -> list[str]:
        on = [r for r in self.rewrites if r["enabled"]]
        exact = [r["answer"] for r in on if r["domain"] == name]
        return exact or [r["answer"] for r in on if self._covers(r["domain"], name)][:1]


class FakeOpnsense(FakeUdm):
    """Host-Overrides. Erst `reconfigure` aktiviert sie, und Unbound prüft dabei die Zonen."""

    provider = "opnsense"

    def __init__(self, port: int = 0, dns_port: int = 0, tls: bool = True):
        self.hosts: dict[str, dict] = {}
        self.aliases: list[dict] = []
        self.active: list[dict] = []
        self.status = "running"
        self.reloads = 0
        self.fail_reload = False
        self.form = {"enabled": "1", "ttl": "", "addptr": "1"}
        super().__init__(port, dns_port, tls)

    def seed(self, domain: str, value: str, enabled: bool = True, rr: str = "A", description: str = "") -> str:
        record_id = str(uuid.uuid4())
        hostname, _, rest = domain.partition(".")
        self.hosts[record_id] = {
            "enabled": "1" if enabled else "0",
            "hostname": hostname,
            "domain": rest,
            "rr": rr,
            "%rr": f"{rr} (Beschreibung)",
            "server": value,
            "ttl": "60",
            "addptr": "0",
            "description": description,
        }
        self._activate()
        return record_id

    def seed_alias(self, parent: str, hostname: str, domain: str) -> None:
        alias = {"uuid": str(uuid.uuid4()), "enabled": "1", "hostname": hostname, "domain": domain, "description": ""}
        self.aliases.append({**alias, "host": parent})

    def content(self) -> list[tuple[str, str]]:
        return sorted((f"{h['hostname']}.{h['domain']}", h["server"]) for h in self.hosts.values())

    def _activate(self) -> bool:
        on = [h for h in self.hosts.values() if h["enabled"] == "1"]
        zones = {h["domain"] for h in on if h["hostname"] == "*"}
        for h in on:
            if h["hostname"] == "*":
                continue
            parts = f"{h['hostname']}.{h['domain']}".split(".")
            enclosing = [z for i in range(len(parts)) if (z := ".".join(parts[i:])) in zones]
            if enclosing and enclosing[0] != ".".join(parts):
                self.active, self.status = [], "stopped"  # local-data in redirect zone must reside at top of zone
                return False
        self.active, self.status = [dict(h) for h in on], "running"
        return True

    def handle(self, method: str, target: str, key: str | None, body: dict | None) -> tuple[int, object]:
        self.requests += 1
        if key != LOGIN:
            return 401, {"status": 401, "message": "Authentication Failed"}
        _, _, _, area, command, *rest = urlsplit(target).path.split("/")
        record_id = rest[0] if rest else ""
        if method == "GET":
            if command == "status":
                return 200, {"status": self.status}
            if command == "get_host_override":
                return 200, {"host": self.form}
            if command == "search_host_override":
                rows = []
                for uid, host in self.hosts.items():
                    children = [{**host, **a, "isAlias": True} for a in self.aliases if a["host"] == uid]
                    rows.append({"uuid": uid, **host, **({"_children": children} if children else {})})
                shown = rows[:-1] if self.truncate else rows
                return 200, {"rows": shown, "rowCount": len(shown), "total": len(rows), "current": 1}
            return 404, {}
        if body is None:
            return 400, {"status": 400, "message": "Invalid JSON syntax"}
        if command == "reconfigure":
            self.reloads += 1
            if self.fail_reload or not self._activate():
                return 200, {"status": "failed", "status_msg": 'Service "unbound" failed to start.'}
            return 200, {"status": "ok"}
        if command == "del_host_override":
            found = self.hosts.pop(record_id, None)
            self.writes.append((command, record_id))
            return 200, {"result": "deleted" if found else "not found"}
        host = body["host"]
        name = f"{host['hostname']}.{host['domain']}"
        if name in self.fail:
            return 200, {"result": "failed", "validations": {"host.domain": self.fail[name][1]}}
        if command == "set_host_override" and record_id not in self.hosts:
            return 200, {"result": "failed"}
        self.writes.append((command, name))
        record_id = record_id or str(uuid.uuid4())
        self.hosts[record_id] = {**self.hosts.get(record_id, {}), **host}
        return 200, {"result": "saved", "uuid": record_id}

    def answers(self, name: str) -> list[str]:
        if self.status != "running":
            return []
        return sorted(
            {
                h["server"]
                for h in self.active
                if h["rr"] == "A"
                and (name == f"{h['hostname']}.{h['domain']}" or (h["hostname"] == "*" and f".{name}".endswith(f".{h['domain']}")))
            }
        )


if __name__ == "__main__":
    server = {"adguard": FakeAdGuard, "opnsense": FakeOpnsense}[sys.argv[1]](port=9444, dns_port=9054)
    server.seed("nas.home.lan", "192.168.1.20")
    server.seed("lancache.steamcontent.com", "10.0.0.3")
    server.seed("download.epicgames.com", "10.0.0.99")
    print(f"{server.url}  user: {USER}  secret: {SECRET}  DNS port: {server.dns_port}", flush=True)
    print(f"TARGET_TLS_FINGERPRINT={server.fingerprint}", flush=True)
    threading.Event().wait()
