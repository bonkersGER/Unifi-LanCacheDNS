from __future__ import annotations

import time

import pytest
from fake_udm import API_KEY, FakeUdm

from lancache_dns_sync import domains
from lancache_dns_sync.providers import base
from lancache_dns_sync.domains import Catalog, Service

IP = "10.0.0.3"

SERVICES = (
    Service("steam", "CDN for Steam", ("lancache.steamcontent.com",)),
    Service("blizzard", "CDN for Blizzard/Battle.net", ("*.cdn.blizzard.com", "cdn.blizzard.com", "dist.blizzard.com")),
    Service("wsus", "CDN for Windows Updates", ("*.windowsupdate.com", "officecdn.microsoft.com")),
)


@pytest.fixture
def catalog() -> Catalog:
    return Catalog(SERVICES, "github", time.time())


@pytest.fixture
def udm():
    fake = FakeUdm()
    yield fake
    fake.close()


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """Kein Test darf echte Zugangsdaten, das Netz oder das Datenverzeichnis nutzen."""
    for name in (
        "DNS_PROVIDER TARGET_HOST TARGET_USER TARGET_SECRET TARGET_TLS_FINGERPRINT TARGET_VERIFY_TLS TARGET_ALLOW_HTTP "
        "UNIFI_HOST UNIFI_API_KEY UNIFI_TLS_FINGERPRINT UNIFI_SITE UNIFI_VERIFY_TLS LANCACHE_IP RECORD_TTL DNS_SERVER AUTO_UPDATE_HOURS "
        "SERVICES EXCLUDE UI_PASSWORD CACHE_DOMAINS_REPO CACHE_DOMAINS_BRANCH"
    ).split():
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(domains, "_download", lambda repo, branch: SERVICES)
    monkeypatch.setattr(base.time, "sleep", lambda seconds: None)


@pytest.fixture
def env(monkeypatch, udm):
    monkeypatch.setenv("UNIFI_HOST", udm.url)
    monkeypatch.setenv("UNIFI_API_KEY", API_KEY)
    monkeypatch.setenv("UNIFI_TLS_FINGERPRINT", udm.fingerprint)
    monkeypatch.setenv("LANCACHE_IP", IP)
    return udm
