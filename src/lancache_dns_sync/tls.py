"""Zertifikatsprüfung per Fingerabdruck, wie bei bekannten SSH-Servern.

Gateways und DNS-Server haben im Heimnetz meist ein selbst signiertes Zertifikat. Statt darauf zu vertrauen,
dass schon das richtige Gerät antwortet, wird genau ein bestätigtes Zertifikat akzeptiert.
"""

from __future__ import annotations

import hashlib
import re
import socket
import ssl
from urllib.parse import urlsplit


def format_fingerprint(certificate: bytes) -> str:
    return _colons(hashlib.sha256(certificate).hexdigest())


def _colons(digest: str) -> str:
    digest = digest.upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def parse_fingerprint(value: str) -> str | None:
    """Nimmt die Schreibweisen von OpenSSL und Browsern an. None heißt ungültig."""
    text = re.sub(r"^(sha-?256\s*)?(fingerprint\s*)?[=:]?\s*", "", value.strip(), flags=re.IGNORECASE)
    digest = re.sub(r"[:\s]", "", text)
    return _colons(digest) if re.fullmatch(r"[0-9A-Fa-f]{64}", digest) else None


class PinnedContext(ssl.SSLContext):
    """Akzeptiert nur das Zertifikat mit dem erwarteten Fingerabdruck.

    Geprüft wird direkt nach dem Handshake, also bevor HTTP-Daten gesendet werden. Der
    Handshake selbst beweist, dass die Gegenseite den privaten Schlüssel besitzt.
    """

    expected: str
    seen: str

    @classmethod
    def create(cls, expected: str) -> PinnedContext:
        context = cls(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        context.expected = expected
        context.seen = ""
        return context

    @property
    def rejected(self) -> bool:
        return bool(self.seen) and self.seen != self.expected

    def wrap_socket(self, *args: object, **kwargs: object) -> ssl.SSLSocket:
        connection = super().wrap_socket(*args, **kwargs)
        self.seen = format_fingerprint(connection.getpeercert(binary_form=True) or b"")
        if self.rejected:
            connection.close()
            raise ssl.SSLCertVerificationError("certificate fingerprint does not match")
        return connection

    def wrap_bio(self, *args: object, **kwargs: object) -> ssl.SSLObject:
        raise NotImplementedError("wrap_bio would bypass the fingerprint check")


def read_fingerprint(url: str, timeout: float = 6) -> str:
    """Liest das aktuelle Zertifikat, ohne sonst etwas zu senden."""
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise OSError("the address does not use HTTPS")
    context = PinnedContext.create("")
    with socket.create_connection((parts.hostname, parts.port or 443), timeout) as raw:
        try:
            context.wrap_socket(raw, server_hostname=parts.hostname)
        except ssl.SSLCertVerificationError:
            if not context.seen:
                raise
    return context.seen
