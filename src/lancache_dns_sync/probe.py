"""Testet am echten DNS-Server, ob A- und Wildcard-Einträge funktionieren.

Legt zwei Einträge unter lcds-probe.test an, ändert einen und löscht beide wieder.
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable

import dns.exception

from .providers import Provider, ProviderError
from .verify import resolve, server_address

IP_1, IP_2 = "192.0.2.10", "192.0.2.11"  # reservierte Dokumentationsadressen
TTL = 60


class OutageMeter(threading.Thread):
    """Fragt laufend den DNS ab und misst, wie lange er nicht antwortet."""

    INTERVAL = 0.25

    def __init__(self, server: str, port: int):
        super().__init__(daemon=True)
        self._server, self._port = server, port
        self._halt = threading.Event()
        self.outages: list[float] = []

    def run(self) -> None:
        last_ok = time.monotonic()
        down = False
        while not self._halt.wait(self.INTERVAL):
            try:
                resolve(self._server, "unifi", port=self._port, timeout=0.5, attempts=1)
            except (dns.exception.DNSException, OSError):
                down = True
                continue
            now = time.monotonic()
            if down:
                self.outages.append(now - last_ok)
            last_ok, down = now, False

    def stop(self) -> None:
        self._halt.set()
        self.join(3)


def _wait(server: str, port: int, name: str, expected: list[str], limit: float) -> tuple[float | None, list[str]]:
    start = time.monotonic()
    answers: list[str] = []
    while time.monotonic() - start < limit:
        try:
            answers = resolve(server, name, port=port, timeout=1, attempts=1)
            if answers == expected:
                return time.monotonic() - start, answers
        except (dns.exception.DNSException, OSError):
            pass
        time.sleep(0.5)
    return None, answers


def run(client: Provider, dns_host: str, say: Callable[[str], None], limit: float = 50, port: int = 53) -> bool:
    info = client.check()
    before = client.records()
    site = f", site '{info['site']}'" if info["site"] else ""
    say(f"Connected: {client.title} {info['version']}".rstrip() + f"{site}, {len(before)} DNS records found")

    server = server_address(dns_host)
    tag = f"p{secrets.token_hex(3)}"
    exact, wildcard = f"{tag}.lcds-probe.test", f"*.{tag}w.lcds-probe.test"
    below, apex = f"anything.{tag}w.lcds-probe.test", f"{tag}w.lcds-probe.test"

    meter = OutageMeter(server, port)
    meter.start()
    ok = True

    def report(label: str, seconds: float | None, answers: list[str]) -> bool:
        if seconds is None:
            say(f"FAIL   {label}: wrong answer after {limit:.0f} s ({', '.join(answers) or 'none'})")
            return False
        say(f"OK     {label}: after {seconds:.0f} s")
        return True

    try:
        created = client.create(exact, IP_1, TTL)
        if (created.domain, created.value, created.ttl, created.enabled) != (
            exact,
            IP_1,
            TTL if client.has_ttl else None,
            True,
        ):
            say(f"FAIL   The DNS server stored the record differently: {created}")
            ok = False
        try:
            client.create(wildcard, IP_1, TTL)
            wildcard_saved = True
        except ProviderError as exc:
            say(f"FAIL   Wildcard record rejected: {exc}")
            wildcard_saved = ok = False
        client.commit()
        ok &= report("Regular record", *_wait(server, port, exact, [IP_1], limit))
        if wildcard_saved:
            ok &= report("Wildcard record", *_wait(server, port, below, [IP_1], limit))
            _, answers = _wait(server, port, apex, [IP_1], 1)
            say(f"Info   The wildcard {'also covers' if answers else 'does not cover'} the name without a subdomain")
        client.update(created.id, exact, IP_2, TTL)
        client.commit()
        ok &= report("Changed IP", *_wait(server, port, exact, [IP_2], limit))
    finally:
        # Nach Namen statt nach ID aufräumen: findet auch Einträge, deren Antwort verloren ging.
        for record in client.records():
            if record.domain in (exact, wildcard):
                client.delete(record.id)
        client.commit()
        left = [r.domain for r in client.records() if r.domain in (exact, wildcard)]
        if left:
            ok = False
            say("FAIL   Please delete manually: " + ", ".join(left))
    after = client.records()
    if {r.id for r in after} != {r.id for r in before}:
        say("Info   Other records changed during the test")
    say(f"OK     Cleaned up, {len(after)} DNS records found")
    time.sleep(8)  # der letzte Neustart des DNS-Dienstes kommt verzögert
    meter.stop()
    if meter.outages:
        times = ", ".join(f"{s:.1f} s" for s in meter.outages)
        say(f"Info   DNS outages during 5 writes: {len(meter.outages)} ({times})")
    else:
        say("Info   No DNS outages measured during 5 writes")
    return ok
