"""Fragt den DNS-Server direkt ab und prüft, ob der LanCache antwortet."""

from __future__ import annotations

import secrets
import socket
import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import dns.exception
import dns.message
import dns.query
import dns.rdatatype
import httpx

from .i18n import t

TIMEOUT = 2.0
WORKERS = 8


@dataclass(frozen=True)
class Check:
    domain: str
    ok: bool
    answers: tuple[str, ...]
    ipv6: bool
    error: str = ""


def query_name(domain: str) -> str:
    """Wildcards lassen sich nur über einen beliebigen Namen darunter prüfen."""
    return f"lcds-{secrets.token_hex(3)}{domain[1:]}" if domain.startswith("*.") else domain


def resolve(
    server: str,
    name: str,
    rdtype: str = "A",
    port: int = 53,
    timeout: float = TIMEOUT,
    attempts: int = 2,
    tcp: bool = False,
) -> list[str]:
    kind = dns.rdatatype.from_text(rdtype)
    request = dns.message.make_query(name, kind)
    for attempt in range(1, attempts + 1):
        try:
            if tcp:
                response = dns.query.tcp(request, server, timeout=timeout, port=port)
            else:
                response, _ = dns.query.udp_with_fallback(request, server, timeout=timeout, port=port)
            break
        except dns.exception.Timeout:
            if attempt == attempts:
                raise
    return sorted(item.to_text() for rrset in response.answer if rrset.rdtype == kind for item in rrset)


def server_address(host: str) -> str:
    return socket.getaddrinfo(host, 53, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]


def check_domains(server: str, domains: Iterable[str], ip: str, port: int = 53) -> list[Check]:
    address = server_address(server)
    limited = threading.Event()

    def ask(name: str, rdtype: str) -> list[str]:
        """AdGuard Home verwirft ab 20 UDP-Anfragen pro Sekunde alles Weitere, aber nicht bei TCP."""
        if not limited.is_set():
            try:
                return resolve(address, name, rdtype, port, attempts=1)
            except dns.exception.Timeout:
                limited.set()
        try:
            return resolve(address, name, rdtype, port, attempts=1, tcp=True)
        except (dns.exception.DNSException, OSError, EOFError):
            return resolve(address, name, rdtype, port, attempts=1)  # TCP kann gesperrt sein

    def one(domain: str) -> Check:
        name = query_name(domain)
        try:
            answers = ask(name, "A")
            ipv6 = bool(ask(name, "AAAA"))
        except dns.exception.Timeout:
            return Check(domain, False, (), False, t("the DNS server did not answer in time"))
        except (dns.exception.DNSException, OSError) as exc:
            return Check(domain, False, (), False, str(exc) or type(exc).__name__)
        return Check(domain, answers == [ip], tuple(answers), ipv6)

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(one, domains))


def check_cache(ip: str) -> tuple[bool, str]:
    """monolithic beantwortet /lancache-heartbeat mit einem eigenen Header."""
    try:
        response = httpx.get(f"http://{ip}/lancache-heartbeat", timeout=3, trust_env=False)
    except httpx.HTTPError as exc:
        return False, t("not reachable ({error})", error=type(exc).__name__)
    name = response.headers.get("X-LanCache-Processed-By")
    if not name:
        return False, t("port 80 answers, but it is not a LanCache")
    return True, name
