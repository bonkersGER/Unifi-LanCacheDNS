from __future__ import annotations

import time

import pytest
from conftest import IP
from fake_udm import API_KEY
from fastapi.testclient import TestClient

from lancache_dns_sync import verify
from lancache_dns_sync.web.app import create_app

STEAM = "lancache.steamcontent.com"
HEADERS = {"X-Requested-By": "lcds"}


@pytest.fixture
def anonymous():
    with TestClient(create_app("geheim"), headers=HEADERS) as client:
        yield client


@pytest.fixture
def web(anonymous):
    assert anonymous.post("/api/login", json={"password": "geheim"}).status_code == 200
    return anonymous


def finish(web):
    for _ in range(200):
        job = web.get("/api/job").json()
        if not job["running"]:
            return job
        time.sleep(0.02)
    raise AssertionError("Vorgang endet nicht")


def run(web, action, services, force=False):
    target = {"action": action, "services": services, "force": force}
    plan = web.post("/api/plan", json=target).json()
    assert web.post("/api/apply", json={**target, "digest": plan["digest"]}).status_code == 200
    return plan, finish(web)


def test_everything_needs_login(anonymous):
    for path in ("settings", "overview", "job"):
        assert anonymous.get(f"/api/{path}").status_code == 401
    for path in ("plan", "apply", "verify"):
        assert anonymous.post(f"/api/{path}", json={}).status_code == 401
    assert anonymous.put("/api/settings", json={}).status_code == 401
    assert anonymous.get("/healthz").status_code == 200
    assert "script-src" not in anonymous.get("/").headers["content-security-policy"]


def test_login_logout_and_lockout(anonymous):
    assert anonymous.post("/api/login", json={"password": "geheim"}).status_code == 200
    assert anonymous.post("/api/logout").status_code == 200
    assert anonymous.get("/api/settings").status_code == 401
    for _ in range(8):
        assert anonymous.post("/api/login", json={"password": "falsch"}).status_code == 401
    assert anonymous.post("/api/login", json={"password": "geheim"}).status_code == 429


def test_foreign_site_cannot_write(env, web):
    response = web.post("/api/plan", json={"action": "add", "services": []}, headers={"X-Requested-By": ""})
    assert response.status_code == 403


def test_create_update_remove(env, web):
    plan, job = run(web, "add", ["steam", "blizzard"])
    assert len(plan["actions"]) == 4 and job["done"] == 4 and not job["failed"]
    rows = {s["name"]: s for s in web.get("/api/overview").json()["services"]}
    assert rows["steam"]["state"] == "active" and rows["wsus"]["state"] == "off"
    assert run(web, "update", ["steam", "blizzard"])[0]["actions"] == []
    run(web, "remove", ["steam"])
    assert STEAM not in env.a_records() and len(env.records) == 3


def test_stale_preview_is_refused(env, web):
    target = {"action": "add", "services": ["steam"]}
    digest = web.post("/api/plan", json=target).json()["digest"]
    env.seed(STEAM, IP)
    assert web.post("/api/apply", json={**target, "digest": digest}).status_code == 409
    assert env.writes == []
    run(web, "remove", ["steam"])  # die Sperre ist wieder frei


def test_force_never_applies_to_remove(env, web):
    env.seed(STEAM, "10.9.9.9")
    plan, _ = run(web, "remove", ["steam"], force=True)
    assert plan["actions"] == [] and len(env.records) == 1
    run(web, "add", ["steam"], force=True)
    assert env.a_records() == {STEAM: IP}


def test_settings_keep_the_key_secret(udm, web):
    body = {"unifi_host": udm.url, "unifi_api_key": API_KEY, "unifi_site": "default", "lancache_ip": IP, "record_ttl": 60}
    response = web.put("/api/settings", json=body)
    assert response.status_code == 200 and response.json()["api_key_set"]
    assert web.post("/api/certificate", json={"fingerprint": udm.fingerprint}).status_code == 200
    assert API_KEY not in response.text and API_KEY not in web.get("/api/settings").text
    assert web.get("/api/overview").json()["udm"]["version"] == "11.1.61"
    # ohne Key darf sich die Adresse nicht ändern, alles andere schon
    assert web.put("/api/settings", json={**body, "unifi_api_key": "", "unifi_host": "10.6.6.6"}).status_code == 422
    assert web.put("/api/settings", json={**body, "unifi_api_key": "", "lancache_ip": "10.0.0.8"}).status_code == 200
    assert web.put("/api/settings", json={**body, "lancache_ip": "quatsch"}).status_code == 422


def test_overview_without_configuration(web):
    data = web.get("/api/overview").json()
    assert "UNIFI_HOST" in data["error"]
    assert {s["state"] for s in data["services"]} == {"unknown"}


def test_verify(env, web, monkeypatch):
    env.seed(STEAM, IP)
    check = verify.check_domains
    monkeypatch.setattr(verify, "check_domains", lambda host, domains, ip: check(host, domains, ip, env.dns_port))
    monkeypatch.setattr(verify, "check_cache", lambda ip: (True, "fake"))
    data = web.post("/api/verify", json={"services": ["steam", "wsus"]}).json()
    assert data["total"] == 3
    assert {f["domain"] for f in data["failed"]} == {"*.windowsupdate.com", "officecdn.microsoft.com"}
