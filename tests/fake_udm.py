"""Simulierte UDM: DNS-Policies-API plus DNS-Server und LanCache-Heartbeat.

Zum Ausprobieren des WebUI ohne echte UDM: python tests/fake_udm.py
"""

from __future__ import annotations

import datetime
import json
import socket
import ssl
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import dns.flags
import dns.message
import dns.rcode
import dns.rrset
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

API_KEY = "test-key"
SITE = "11111111-2222-3333-4444-555555555555"
BASE = "/proxy/network/integration/v1"


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        pass  # abgebrochene Verbindungen gehören zu den Tests


def self_signed(context: ssl.SSLContext, expired: bool = False) -> str:
    """Lädt ein neues, selbst signiertes Zertifikat und liefert dessen Fingerabdruck."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "unifi.local")])
    now = datetime.datetime.now(datetime.UTC)
    end = now + datetime.timedelta(days=-1 if expired else 30)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=60))
        .not_valid_after(end)
        .sign(key, hashes.SHA256())
    )
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "udm.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
            + certificate.public_bytes(serialization.Encoding.PEM)
        )
        context.load_cert_chain(path)
    return certificate.fingerprint(hashes.SHA256()).hex(":").upper()


class FakeUdm:
    def __init__(self, port: int = 0, dns_port: int = 0, tls: bool = True):
        self.records: dict[str, dict] = {}
        self.version = "11.1.61"
        self.writes: list[tuple[str, str]] = []
        self.fail: dict[str, tuple[int, str]] = {}  # Domain -> (Status, Meldung)
        self.queue: list[int] = []  # Statuscodes für die nächsten Anfragen
        self.truncate = False
        self.udp_limit: int | None = None  # so viele DNS-Anfragen beantwortet der Server noch per UDP
        self.requests = 0  # angekommene API-Anfragen, egal ob erfolgreich
        self.lock = threading.Lock()
        self.http = QuietServer(("127.0.0.1", port), self._handler())
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.fingerprint = self_signed(self.tls)
        if tls:
            self.http.socket = self.tls.wrap_socket(self.http.socket, server_side=True, do_handshake_on_connect=False)
        self.cache = QuietServer(("127.0.0.1", 0), self._handler())  # LanCache, wie im Original ohne TLS
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", dns_port))
        self.url = f"{'https' if tls else 'http'}://127.0.0.1:{self.http.server_port}"
        self.cache_address = f"127.0.0.1:{self.cache.server_port}"
        self.dns_port = self.udp.getsockname()[1]
        for server in (self.http, self.cache):
            threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        threading.Thread(target=self._dns, daemon=True).start()

    def close(self) -> None:
        for server in (self.http, self.cache):
            server.shutdown()
            server.server_close()
        self.udp.close()

    def renew_certificate(self, expired: bool = False) -> str:
        self.fingerprint = self_signed(self.tls, expired)
        return self.fingerprint

    def seed(self, domain: str, value: str, ttl: int = 60, enabled: bool = True, type: str = "A_RECORD") -> str:
        record_id = str(uuid.uuid4())
        key = "targetDomain" if type == "CNAME_RECORD" else "ipv4Address"
        self.records[record_id] = {
            "id": record_id,
            "type": type,
            "domain": domain,
            key: value,
            "ttlSeconds": ttl,
            "enabled": enabled,
            "metadata": {"origin": "USER_DEFINED"},
        }
        return record_id

    def a_records(self) -> dict[str, str]:
        return {r["domain"]: r["ipv4Address"] for r in self.records.values() if r["type"] == "A_RECORD"}

    # --- API ------------------------------------------------------------

    def handle(self, method: str, target: str, key: str | None, body: dict | None) -> tuple[int, dict]:
        url = urlsplit(target)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/lancache-heartbeat":
            return 204, {}
        self.requests += 1
        if key != API_KEY:
            return 401, {"code": "api.authentication.missing-credentials", "message": "Missing credentials"}
        if self.queue and (status := self.queue.pop(0)) != 200:
            return status, {"message": f"Simulierter Fehler {status}"}
        path = url.path.removeprefix(BASE)
        if path == "/info":
            return 200, {"applicationVersion": self.version}
        if path == "/sites":
            return 200, self._page([{"id": SITE, "internalReference": "default", "name": "Default"}], query)
        prefix = f"/sites/{SITE}/dns/policies"
        if not path.startswith(prefix):
            return 404, {"message": "Not found"}
        record_id = path[len(prefix) :].strip("/")
        if method == "GET":
            return 200, self._page(list(self.records.values()), query)
        if method in ("PUT", "DELETE") and record_id not in self.records:
            return 404, {"message": "DNS policy not found"}
        domain = (body or self.records.get(record_id, {})).get("domain", "")
        if domain in self.fail:
            status, message = self.fail[domain]
            return status, {"message": message, "code": "api.test"}
        self.writes.append((method, domain))
        if method == "DELETE":
            del self.records[record_id]
            return 200, {}
        expected = {"type", "enabled", "domain", "ipv4Address", "ttlSeconds"}
        if set(body or {}) != expected:
            return 400, {"code": "api.request.unknown-property", "message": "Unknown request body property"}
        if method == "POST":
            for r in self.records.values():
                if (r["type"], r["domain"], r.get("ipv4Address")) == ("A_RECORD", domain, body["ipv4Address"]):
                    return 400, {
                        "code": "api.dns.policy.validation.record-already-exists",
                        "message": "Record already exists",
                    }
            record_id = str(uuid.uuid4())
        self.records[record_id] = {**body, "id": record_id, "metadata": {"origin": "USER_DEFINED"}}
        return (201 if method == "POST" else 200), self.records[record_id]

    def _page(self, items: list[dict], query: dict[str, str]) -> dict:
        offset, limit = int(query.get("offset", 0)), min(int(query.get("limit", 25)), 200)
        data = [] if self.truncate and offset else items[offset : offset + limit]
        total = len(items) + (1 if self.truncate else 0)
        return {"offset": offset, "limit": limit, "count": len(data), "totalCount": total, "data": data}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        udm = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def _serve(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                with udm.lock:
                    key = self.headers.get("X-API-KEY") or self.headers.get("Authorization")
                    status, data = udm.handle(self.command, self.path, key, body)
                payload = b"" if status == 204 else json.dumps(data).encode()
                self.send_response(status)
                if status == 204:
                    self.send_header("X-LanCache-Processed-By", "fake-lancache")
                elif status == 429:
                    self.send_header("Retry-After", "0")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

            def log_message(self, *_: object) -> None:
                pass

        return Handler

    # --- DNS ------------------------------------------------------------

    def _dns(self) -> None:
        while True:
            try:
                data, peer = self.udp.recvfrom(4096)
            except ConnectionResetError:
                continue
            except OSError:
                return
            if self.udp_limit is not None:
                if self.udp_limit <= 0:
                    continue
                self.udp_limit -= 1
            self.udp.sendto(self.dns_answer(data), peer)

    def dns_answer(self, data: bytes) -> bytes:
        query = dns.message.from_wire(data)
        question = query.question[0]
        name = question.name.to_text(omit_final_dot=True).lower()
        response = dns.message.make_response(query)
        response.flags |= dns.flags.RA
        with self.lock:
            hits = self.answers(name)
        if hits and question.rdtype == 1:
            response.answer.append(dns.rrset.from_text(question.name, 60, "IN", "A", *hits))
        elif not hits:
            response.set_rcode(dns.rcode.NXDOMAIN)
        return response.to_wire()

    def answers(self, name: str) -> list[str]:
        return [
            r["ipv4Address"]
            for r in self.records.values()
            if r["type"] == "A_RECORD" and r["enabled"] and self._covers(r["domain"], name)
        ]

    @staticmethod
    def _covers(domain: str, name: str) -> bool:
        return name.endswith(domain[1:]) if domain.startswith("*.") else name == domain


if __name__ == "__main__":
    udm = FakeUdm(port=9443, dns_port=9053)
    udm.seed("nas.home.lan", "192.168.1.20")
    udm.seed("lancache.steamcontent.com", "10.0.0.3")
    udm.seed("download.epicgames.com", "10.0.0.99")
    print(f"Gateway: {udm.url}  API key: {API_KEY}  DNS port: {udm.dns_port}", flush=True)
    print(f"UNIFI_TLS_FINGERPRINT={udm.fingerprint}", flush=True)
    threading.Event().wait()
