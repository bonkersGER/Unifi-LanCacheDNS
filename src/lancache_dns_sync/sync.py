"""Vergleicht Soll und Ist und schreibt nur die Unterschiede.

UniFi-Einträge haben kein Feld zum Markieren. Als eigener Eintrag gilt deshalb nur ein
A-Eintrag, dessen Domain in cache-domains steht (oder den dieses Tool angelegt hat) und
der auf die aktuelle, eine frühere oder die gespeicherte LanCache-IP zeigt. Alles andere
bleibt unberührt und wird als Konflikt gemeldet.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .config import read_json, write_json
from .domains import Catalog, Service
from .unifi import Record, UnifiClient, UnifiError

log = logging.getLogger(__name__)

MAX_FAILURES = 3


class State:
    """Merkt sich, welche Domain dieses Tool für welchen Dienst und welche IP angelegt hat."""

    def __init__(self, directory: Path):
        self.path = directory / "state.json"
        self.records: dict[str, dict[str, str]] = dict(read_json(self.path).get("records") or {})

    def set(self, domain: str, service: str, ip: str) -> None:
        self.adopt({domain: service}, ip)

    def adopt(self, domains: dict[str, str], ip: str) -> None:
        new = {d: {"service": s, "ip": ip} for d, s in domains.items()}
        if any(self.records.get(d) != info for d, info in new.items()):
            self.records.update(new)
            self._save()

    def drop(self, domain: str) -> None:
        if self.records.pop(domain, None) is not None:
            self._save()

    def _save(self) -> None:
        try:
            write_json(self.path, {"records": self.records})
        except OSError as exc:  # ohne beschreibbares Volume läuft der Headless-Modus trotzdem
            log.warning("Could not save the state: %s", exc)


@dataclass(frozen=True)
class Action:
    kind: str  # create | update | delete
    service: str
    domain: str
    ip: str  # IP nach der Aktion, leer wenn die Domain keinen eigenen Eintrag mehr hat
    record_id: str = ""
    old_ip: str = ""


@dataclass(frozen=True)
class Conflict:
    service: str
    domain: str
    type: str
    value: str


@dataclass
class ServiceStatus:
    name: str
    title: str
    total: int
    ok: int = 0
    outdated: int = 0
    missing: int = 0
    orphaned: int = 0
    conflicts: int = 0

    @property
    def state(self) -> str:
        if self.conflicts:
            return "conflict"
        if not self.ok and not self.outdated and not self.orphaned:
            return "off"
        return "active" if self.ok == self.total and not self.orphaned else "outdated"


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    unchanged: dict[str, str] = field(default_factory=dict)  # Domain -> Dienst, schon korrekt

    @property
    def digest(self) -> str:
        """Kennung der Vorschau. Ändert sich der Stand auf der UDM, ändert sie sich mit."""
        raw = json.dumps([asdict(a) for a in self.actions], sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class Result:
    done: list[Action] = field(default_factory=list)
    failed: list[tuple[Action, str]] = field(default_factory=list)
    skipped: int = 0


@dataclass
class _Entry:
    """Ist-Zustand einer Domain."""

    own: list[Record]
    foreign: list[Record]


class Sync:
    def __init__(
        self,
        catalog: Catalog,
        records: Iterable[Record],
        state: State,
        ip: str,
        ttl: int,
        previous_ips: Iterable[str] = (),
        force: bool = False,
    ):
        # Dienste, die cache-domains gestrichen hat, bleiben über den State löschbar.
        gone = {info.get("service", "") for info in state.records.values()} - set(catalog.names())
        self.catalog = replace(
            catalog, services=catalog.services + tuple(Service(name, "", ()) for name in sorted(gone))
        )
        self._listed = {domain for service in catalog.services for domain in service.domains}
        self.state = state
        self.ip = ip
        self.ttl = ttl
        self.force = force
        self._own_ips = {ip, *previous_ips}
        self._by_domain: dict[str, list[Record]] = {}
        for record in records:
            self._by_domain.setdefault(record.domain, []).append(record)

    def _entry(self, domain: str) -> _Entry:
        own, foreign = [], []
        known_ip = self.state.records.get(domain, {}).get("ip")
        for record in self._by_domain.get(domain, []):
            if record.type == "A_RECORD" and (self.force or record.value in self._own_ips or record.value == known_ip):
                own.append(record)
            elif record.type in ("A_RECORD", "CNAME_RECORD") and record.enabled:
                foreign.append(record)
        return _Entry(own, foreign)

    def _matches(self, record: Record) -> bool:
        return record.enabled and record.value == self.ip and record.ttl == self.ttl

    def _orphans(self, service: Service) -> list[tuple[str, Record]]:
        """Von uns angelegte Einträge, die cache-domains nicht mehr führt."""
        found = []
        for domain, info in self.state.records.items():
            if info.get("service") == service.name and domain not in self._listed:
                found += [(domain, r) for r in self._entry(domain).own]
        return found

    def status(self) -> list[ServiceStatus]:
        result = []
        for service in self.catalog.services:
            status = ServiceStatus(service.name, service.title, len(service.domains))
            for domain in service.domains:
                entry = self._entry(domain)
                if entry.foreign:
                    status.conflicts += 1
                if len(entry.own) == 1 and self._matches(entry.own[0]):
                    status.ok += 1
                elif entry.own:
                    status.outdated += 1
                elif not entry.foreign:
                    status.missing += 1
            if self.catalog.is_current:
                status.orphaned = len(self._orphans(service))
            result.append(status)
        return result

    def plan_add(self, services: Iterable[Service]) -> Plan:
        plan = Plan()
        creates = []
        for service in services:
            for domain in service.domains:
                entry = self._entry(domain)
                if entry.foreign:
                    plan.conflicts += [Conflict(service.name, domain, r.type, r.value) for r in entry.foreign]
                    continue
                if not entry.own:
                    creates.append(Action("create", service.name, domain, self.ip))
                    continue
                keep = next((r for r in entry.own if self._matches(r)), entry.own[0])
                if not self._matches(keep):
                    plan.actions.append(Action("update", service.name, domain, self.ip, keep.id, keep.value))
                else:
                    plan.unchanged[domain] = service.name
                plan.actions += [
                    Action("delete", service.name, domain, self.ip, r.id, r.value) for r in entry.own if r is not keep
                ]
            # Nur mit frischer Liste aufräumen: Eine ältere Kopie kennt neue Domains nicht.
            if self.catalog.is_current:
                plan.actions += [
                    Action("delete", service.name, domain, "", r.id, r.value) for domain, r in self._orphans(service)
                ]
        plan.actions += creates
        return plan

    def plan_update(self, services: Iterable[Service]) -> Plan:
        return self.plan_add([s for s in services if self._is_set_up(s)])

    def plan_remove(self, services: Iterable[Service]) -> Plan:
        plan = Plan()
        for service in services:
            found = [(d, r) for d in service.domains for r in self._entry(d).own] + self._orphans(service)
            plan.actions += [Action("delete", service.name, d, "", r.id, r.value) for d, r in found]
        return plan

    def _is_set_up(self, service: Service) -> bool:
        return any(self._entry(d).own for d in service.domains) or bool(self._orphans(service))

    def plan(self, action: str, services: Iterable[Service]) -> Plan:
        return {"add": self.plan_add, "update": self.plan_update, "remove": self.plan_remove}[action](services)


def apply(
    plan: Plan,
    client: UnifiClient,
    state: State,
    ip: str,
    ttl: int,
    progress: Callable[[Action, str | None], None] = lambda action, error: None,
) -> Result:
    result = Result()
    state.adopt(plan.unchanged, ip)
    streak = 0
    for index, action in enumerate(plan.actions):
        try:
            if action.kind == "create":
                client.create(action.domain, action.ip, ttl)
            elif action.kind == "update":
                client.update(action.record_id, action.domain, action.ip, ttl)
            else:
                client.delete(action.record_id)
        except UnifiError as exc:
            message = exc.args[0]
            result.failed.append((action, message))
            progress(action, message)
            streak += 1
            if exc.fatal or streak >= MAX_FAILURES:
                result.skipped = len(plan.actions) - index - 1
                return result
            continue
        streak = 0
        if action.ip:
            state.set(action.domain, action.service, action.ip)
        else:
            state.drop(action.domain)
        result.done.append(action)
        progress(action, None)
    return result
