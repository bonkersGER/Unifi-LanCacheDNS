"""Lädt die Domainlisten von uklans/cache-domains."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import tarfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import httpx

from .config import read_json, write_json
from .i18n import t

log = logging.getLogger(__name__)

DEFAULT_REPO = "uklans/cache-domains"
DEFAULT_BRANCH = "master"
MAX_BYTES = 5 * 1024 * 1024
DOMAIN = re.compile(r"(\*\.)?([a-z0-9_]([a-z0-9_-]*[a-z0-9_])?\.)+[a-z0-9]([a-z0-9-]*[a-z0-9])?")


class CatalogError(Exception):
    """Die Liste fehlt oder ist unvollständig."""


@dataclass(frozen=True)
class Service:
    name: str
    description: str
    domains: tuple[str, ...]

    @property
    def title(self) -> str:
        text = re.sub(r"^.*?CDN for ", "", self.description).strip()
        return text.split(", recommended")[0] or self.name


@dataclass(frozen=True)
class Catalog:
    services: tuple[Service, ...]
    source: str  # "github", "cache" oder "image"
    loaded_at: float

    @property
    def is_current(self) -> bool:
        return self.source == "github"

    def names(self) -> list[str]:
        return [s.name for s in self.services]

    def select(self, names: list[str]) -> list[Service]:
        by_name = {s.name.lower(): s for s in self.services}
        unknown = [n for n in names if n.lower() not in by_name]
        if unknown:
            raise CatalogError(
                t(
                    "Unknown service: {names}. Available: {available}",
                    names=", ".join(unknown),
                    available=", ".join(self.names()),
                )
            )
        wanted = {n.lower() for n in names}
        return [s for s in self.services if s.name.lower() in wanted]


def parse_domains(text: str, filename: str) -> list[str]:
    found: dict[str, None] = {}
    for line in text.splitlines():
        entry = line.split("#", 1)[0].strip().lower()
        if not entry:
            continue
        if len(entry) > 127 or not DOMAIN.fullmatch(entry):
            log.warning("%s: skipped invalid entry: %r", filename, entry)
            continue
        found[entry] = None
    return list(found)


def parse_catalog(read: Callable[[str], str]) -> tuple[Service, ...]:
    """Baut die Dienste auf. Eine fehlende oder leere Datei macht die ganze Liste ungültig,
    weil sonst funktionierende Einträge als veraltet gelten und gelöscht würden."""
    try:
        entries = json.loads(read("cache_domains.json"))["cache_domains"]
        services = []
        for entry in entries:
            domains: dict[str, None] = {}
            for filename in entry["domain_files"]:
                if not re.fullmatch(r"[0-9A-Za-z._-]+\.txt", filename):
                    raise CatalogError(f"Unexpected file name: {filename!r}")
                domains.update(dict.fromkeys(parse_domains(read(filename), filename)))
            if not domains:
                raise CatalogError(f"Service {entry['name']} has no domains")
            services.append(Service(str(entry["name"]), str(entry.get("description", "")), tuple(domains)))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise CatalogError(f"cache-domains is incomplete: {exc!r}") from exc
    if not services:
        raise CatalogError("cache-domains has no services")
    return tuple(services)


def _download(repo: str, branch: str) -> tuple[Service, ...]:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[\w./-]+", branch):
        raise CatalogError("CACHE_DOMAINS_REPO must have the form owner/name")
    url = f"https://codeload.github.com/{repo}/tar.gz/refs/heads/{branch}"
    data = bytearray()
    with httpx.stream("GET", url, timeout=15, follow_redirects=True) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data += chunk
            if len(data) > MAX_BYTES:
                raise CatalogError("The cache-domains archive is unexpectedly large")
    files: dict[str, str] = {}
    # Nur im Speicher lesen, nichts auf die Platte entpacken.
    with tarfile.open(fileobj=io.BytesIO(bytes(data)), mode="r:gz") as archive:
        for member in archive:
            parts = member.name.split("/")
            if member.isfile() and len(parts) == 2 and member.size < 1024 * 1024:
                if parts[1].endswith((".txt", ".json")):
                    files[parts[1]] = archive.extractfile(member).read().decode("utf-8-sig")
    return parse_catalog(files.__getitem__)


def _bundled() -> tuple[Service, ...]:
    root = resources.files(__package__) / "snapshot"
    return parse_catalog(lambda name: (root / name).read_text(encoding="utf-8-sig"))


class CatalogLoader:
    """GitHub, sonst die zuletzt geladene Liste, sonst die Kopie im Image."""

    MAX_AGE = 3600

    def __init__(self, directory: Path):
        self.path = directory / "cache-domains.json"
        self._catalog: Catalog | None = None
        self._lock = threading.Lock()

    def load(self, refresh: bool = False) -> Catalog:
        with self._lock:
            cached = self._catalog
            max_age = self.MAX_AGE if cached and cached.is_current else 60
            if cached and not refresh and time.time() - cached.loaded_at < max_age:
                return cached
            self._catalog = self._load()
            return self._catalog

    def _load(self) -> Catalog:
        now = time.time()
        try:
            services = _download(
                os.environ.get("CACHE_DOMAINS_REPO") or DEFAULT_REPO,
                os.environ.get("CACHE_DOMAINS_BRANCH") or DEFAULT_BRANCH,
            )
        except (httpx.HTTPError, tarfile.TarError, CatalogError, EOFError, OSError, ValueError) as exc:
            log.warning("Could not download cache-domains (%s), using the last copy", exc)
        else:
            try:
                write_json(self.path, {"services": [[s.name, s.description, list(s.domains)] for s in services]})
            except OSError as exc:
                log.debug("Could not save a copy of cache-domains: %s", exc)
            return Catalog(services, "github", now)
        try:
            stored = read_json(self.path).get("services")
            if stored:
                return Catalog(tuple(Service(n, d, tuple(x)) for n, d, x in stored), "cache", now)
        except Exception as exc:  # eine defekte Kopie darf den Start nicht verhindern
            log.warning("The saved copy of cache-domains is unusable: %s", exc)
        return Catalog(_bundled(), "image", now)
