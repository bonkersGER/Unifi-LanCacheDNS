"""Prüft regelmäßig, ob sich cache-domains geändert hat, und bringt dann die aktiven Dienste auf den neuen Stand."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from pathlib import Path

from . import sync
from .config import ConfigError, Settings, SettingsStore, read_json, write_json
from .domains import Catalog, CatalogError, CatalogLoader
from .i18n import t
from .providers import ProviderError, connect

log = logging.getLogger(__name__)

TICK = 30  # so schnell wirken geänderte Einstellungen
RETRY = 3600  # nach einem Fehler, auch wenn das Intervall länger ist


def _signature(catalog: Catalog, settings: Settings) -> str:
    """Ändert sich mit der Domainliste. Der DNS-Server gehört dazu, weil ein neuer noch nichts davon kennt."""
    domains = sorted([s.name, sorted(s.domains)] for s in catalog.services)
    return hashlib.sha256(json.dumps([settings.provider, settings.host, domains]).encode()).hexdigest()


class AutoUpdate:
    def __init__(self, store: SettingsStore, loader: CatalogLoader, directory: Path, lock: threading.Lock):
        self.path = directory / "auto-update.json"
        self.busy = False
        self._store = store
        self._loader = loader
        self._directory = directory
        self._lock = lock  # teilt sich die Sperre mit den Vorgängen aus dem WebUI
        self._error = ""
        self._retry_at = 0.0
        try:
            self._data = read_json(self.path)
        except ConfigError as exc:  # dann wird eben einmal zu viel verglichen
            log.warning("%s", exc)
            self._data = {}

    def start(self) -> None:
        threading.Thread(target=self._run, name="auto-update", daemon=True).start()

    def _run(self) -> None:
        while True:
            self.tick()
            time.sleep(TICK)

    def retry(self) -> None:
        """Nach geänderten Einstellungen nicht erst die Wartezeit nach einem Fehler abwarten."""
        self._retry_at = 0.0

    def view(self, hours: int) -> dict:
        return {
            "hours": hours,
            "checked_at": self._data.get("checked_at", 0),
            "updated_at": self._data.get("updated_at", 0),
            "records": self._data.get("records", 0),
            "error": self._error,
        }

    def _due(self, hours: int) -> bool:
        now = time.time()
        if self._retry_at:
            return now >= self._retry_at
        checked = self._data.get("checked_at", 0)
        return now >= checked + hours * 3600 or checked > now  # die Uhr wurde zurückgestellt

    def tick(self) -> None:
        """Prüft, falls es Zeit ist. Fehler landen im Log und im WebUI und beenden den Thread nie."""
        try:
            settings = self._store.load()
        except ConfigError:
            return  # meldet schon das WebUI
        configured = all(getattr(settings, n) for n in (*settings.connection_fields, "lancache_ip"))
        if not settings.auto_update or not configured or not self._due(settings.auto_update):
            return
        if not self._lock.acquire(blocking=False):
            return  # es läuft ein Vorgang, gleich noch einmal
        self.busy = True
        try:
            self._check(self._store.load())
            self._error, self._retry_at = "", 0.0
        except (ProviderError, ConfigError, CatalogError) as exc:
            self._fail(exc.args[0])
        except Exception as exc:
            log.exception("Automatic update aborted")
            self._fail(t("Operation aborted: {error}", error=type(exc).__name__))
        finally:
            self.busy = False
            self._lock.release()

    def _fail(self, message: str) -> None:
        log.warning("Automatic update failed: %s", message)
        self._error, self._retry_at = message, time.time() + RETRY

    def _check(self, settings: Settings) -> None:
        catalog = self._loader.load(refresh=True)
        if not catalog.is_current:
            raise CatalogError(t("The domain list could not be loaded from GitHub"))
        signature = _signature(catalog, settings)
        if signature != self._data.get("signature"):
            self._update(catalog, settings)
        else:
            log.info("Automatic update: the domain list has not changed")
        # Erst nach einem vollständigen Lauf merken, sonst fehlte der Rest bis zur nächsten Änderung.
        self._save(signature=signature, checked_at=time.time())

    def _update(self, catalog: Catalog, settings: Settings) -> None:
        with connect(settings) as client:
            client.check()
            current = sync.prepare(client, catalog, self._directory, settings.lancache_ip, settings.record_ttl)
            plan = current.plan("update", current.catalog.services)
            for conflict in plan.conflicts:
                log.warning("Automatic update: conflict, %s stays unchanged (%s)", conflict.domain, conflict.value)
            result = sync.apply(plan, client, current.state, current.ip, settings.record_ttl)
        for action in result.done:
            log.info("Automatic update: %s %s", action.kind, action.domain)
        log.info("Automatic update: %d records changed", len(result.done))
        if result.done:
            self._save(updated_at=time.time(), records=len(result.done))
        if result.failed:
            raise ProviderError(result.failed[0][1])
        if result.commit_error:
            raise ProviderError(t("The records are saved but not active yet: {error}", error=result.commit_error))

    def _save(self, **changes: object) -> None:
        self._data = {**self._data, **changes}
        try:
            write_json(self.path, self._data)
        except OSError as exc:
            log.warning("Could not save the state: %s", exc)
