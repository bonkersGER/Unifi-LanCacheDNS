"""Automatische Aktualisierung: nur bei geänderter Liste, nur aktive Dienste, nie doppelt."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from conftest import IP, SERVICES
from fake_others import SECRET, USER, FakeOpnsense
from fastapi.testclient import TestClient

from lancache_dns_sync import autoupdate, domains
from lancache_dns_sync.domains import Service
from lancache_dns_sync.web.app import create_app

STEAM = "lancache.steamcontent.com"
NEW = "new.steamcontent.com"
LONGER = (Service("steam", "CDN for Steam", (STEAM, NEW)), *SERVICES[1:])


class Clock:
    def __init__(self):
        self.now = time.time()

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    found = Clock()
    monkeypatch.setattr(autoupdate, "time", found)
    return found


@pytest.fixture
def web():
    with TestClient(create_app("geheim"), headers={"X-Requested-By": "lcds"}) as client:
        client.post("/api/login", json={"password": "geheim"})
        yield client


@pytest.fixture
def updater(env, monkeypatch, clock, web):
    monkeypatch.setenv("AUTO_UPDATE_HOURS", "6")
    return web.app.state.updater


def publish(monkeypatch, services):
    monkeypatch.setattr(domains, "_download", lambda repo, branch: services)


def offline(repo, branch):
    raise httpx.ConnectError("offline")


def test_off_by_default(env, web, monkeypatch):
    monkeypatch.setattr(domains, "_download", offline)
    env.seed(STEAM, IP)
    web.app.state.updater.tick()
    assert env.requests == 0 and not web.app.state.updater.path.exists()


def test_updates_active_services_only_when_the_list_changes(env, updater, clock, monkeypatch):
    env.seed(STEAM, IP)
    env.seed("nas.home.lan", "192.168.1.20")
    updater.tick()
    assert env.writes == [] and updater.view(6)["checked_at"] == clock.now

    requests = env.requests
    publish(monkeypatch, LONGER)
    clock.now += 5 * 3600
    updater.tick()
    assert env.requests == requests  # noch nicht fällig

    clock.now += 3600
    updater.tick()
    assert env.a_records() == {STEAM: IP, NEW: IP, "nas.home.lan": "192.168.1.20"}  # blizzard und wsus bleiben aus
    assert updater.view(6)["records"] == 1 and updater.view(6)["updated_at"] == clock.now

    requests = env.requests
    clock.now += 6 * 3600
    updater.tick()
    assert env.requests == requests  # gleiche Liste: kein Kontakt zum DNS-Server
    assert updater.view(6)["checked_at"] == clock.now


def test_removed_domain_is_deleted_but_foreign_records_stay(env, updater, clock, monkeypatch):
    publish(monkeypatch, LONGER)
    env.seed(STEAM, IP)
    updater.tick()
    assert NEW in env.a_records()
    env.seed("cdn.blizzard.com", "10.9.9.9")
    publish(monkeypatch, SERVICES)
    clock.now += 6 * 3600
    updater.tick()
    assert env.a_records() == {STEAM: IP, "cdn.blizzard.com": "10.9.9.9"}


def test_github_failure_changes_nothing_and_is_retried(env, updater, clock, monkeypatch):
    env.seed(STEAM, IP)
    monkeypatch.setattr(domains, "_download", offline)
    updater.tick()
    assert env.requests == 0 and "GitHub" in updater.view(6)["error"]
    publish(monkeypatch, LONGER)
    updater.tick()
    assert env.writes == []  # erst nach der Wartezeit
    clock.now += autoupdate.RETRY
    updater.tick()
    assert NEW in env.a_records() and updater.view(6)["error"] == ""


def test_failed_write_is_repeated(env, updater, clock, monkeypatch):
    publish(monkeypatch, LONGER)
    env.seed(STEAM, IP)
    env.fail[NEW] = (400, "nope")
    updater.tick()
    assert "nope" in updater.view(6)["error"] and not updater.view(6)["checked_at"]
    env.fail.clear()
    clock.now += autoupdate.RETRY
    updater.tick()
    assert NEW in env.a_records() and updater.view(6)["error"] == ""


def test_restart_keeps_the_schedule(env, updater, clock, monkeypatch):
    env.seed(STEAM, IP)
    updater.tick()
    publish(monkeypatch, LONGER)
    again = create_app("geheim").state.updater
    again.tick()
    assert env.writes == []
    clock.now += 6 * 3600
    again.tick()
    assert NEW in env.a_records()


def test_broken_state_file_does_not_stop_the_start(env, tmp_path):
    (tmp_path / "auto-update.json").write_text("{kaputt")
    assert create_app("geheim").state.updater.view(1)["checked_at"] == 0


def test_waits_for_a_running_operation(env, updater, monkeypatch):
    publish(monkeypatch, LONGER)
    env.seed(STEAM, IP)
    with updater._lock:
        updater.tick()
        assert env.requests == 0
    updater.tick()
    assert NEW in env.a_records() and not updater.busy and not updater._lock.locked()


def test_changed_certificate_blocks_the_credentials(env, updater, monkeypatch):
    env.seed(STEAM, IP)
    monkeypatch.setenv("UNIFI_TLS_FINGERPRINT", ":".join(["AA"] * 32))
    updater.tick()
    assert "certificate" in updater.view(6)["error"] and env.requests == 0


def test_opnsense_activates_once(web, clock, monkeypatch):
    server = FakeOpnsense()
    try:
        for name, value in {
            "DNS_PROVIDER": "opnsense",
            "TARGET_HOST": server.url,
            "TARGET_USER": USER,
            "TARGET_SECRET": SECRET,
            "TARGET_TLS_FINGERPRINT": server.fingerprint,
            "LANCACHE_IP": IP,
            "AUTO_UPDATE_HOURS": "1",
        }.items():
            monkeypatch.setenv(name, value)
        server.seed(STEAM, IP)
        publish(monkeypatch, LONGER)
        updater = web.app.state.updater
        server.fail_reload = True
        before = server.reloads
        updater.tick()
        assert updater.view(1)["error"] and server.reloads == before + 1
        server.fail_reload = False
        clock.now += autoupdate.RETRY
        updater.tick()  # die Einträge stehen schon, nur die Aktivierung fehlt
        assert server.reloads == before + 2 and server.answers(NEW) == [IP] and not updater.view(1)["error"]
        clock.now += 3600
        updater.tick()
        assert server.reloads == before + 2
    finally:
        server.close()


def test_interval_is_a_setting(udm, web, tmp_path, monkeypatch):
    body = {"host": udm.url, "secret": "k", "lancache_ip": IP}
    assert web.put("/api/settings", json={**body, "auto_update": 24}).json()["values"]["auto_update"] == 24
    assert web.put("/api/settings", json=body).json()["values"]["auto_update"] == 24  # fehlt = unverändert
    for wrong in (-1, 721):
        assert web.put("/api/settings", json={**body, "auto_update": wrong}).status_code == 422
    assert json.loads((tmp_path / "settings.json").read_text())["auto_update"] == 24
    assert web.get("/api/overview").json()["auto"]["hours"] == 24
    monkeypatch.setenv("AUTO_UPDATE_HOURS", "8")
    data = web.get("/api/settings").json()
    assert data["values"]["auto_update"] == 8 and "auto_update" in data["providers"][0]["from_env"]
