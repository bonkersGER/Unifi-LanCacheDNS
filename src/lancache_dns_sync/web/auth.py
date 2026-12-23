"""Anmeldung am WebUI. Auf einer LAN-Party sitzen die Gäste im selben Netz."""

from __future__ import annotations

import secrets
import threading
import time

from ..i18n import t

COOKIE = "lcds_session"
SESSION_SECONDS = 12 * 3600
MAX_ATTEMPTS = 8
WINDOW_SECONDS = 300


class Auth:
    def __init__(self, password: str):
        self._password = password.encode()
        self._sessions: dict[str, float] = {}
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def login(self, password: str, client: str) -> str | None:
        """Liefert ein Sitzungstoken, None bei falschem Passwort."""
        now = time.monotonic()
        with self._lock:
            recent = [at for at in self._attempts.get(client, []) if now - at < WINDOW_SECONDS]
            if len(recent) >= MAX_ATTEMPTS:
                raise PermissionError(t("Too many attempts. Please try again in 5 minutes."))
            if not secrets.compare_digest(password.encode(), self._password):
                self._attempts[client] = [*recent, now]
                return None
            self._attempts.pop(client, None)
            self._sessions = {key: end for key, end in self._sessions.items() if end > now}
            token = secrets.token_urlsafe(32)
            self._sessions[token] = now + SESSION_SECONDS
            return token

    def valid(self, token: str | None) -> bool:
        with self._lock:
            return bool(token) and self._sessions.get(token, 0) > time.monotonic()

    def logout(self, token: str | None) -> None:
        with self._lock:
            self._sessions.pop(token or "", None)
