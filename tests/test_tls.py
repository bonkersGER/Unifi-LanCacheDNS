from __future__ import annotations

import pytest
from conftest import IP
from fake_udm import API_KEY
from fastapi.testclient import TestClient

from lancache_dns_sync.cli import DEVIATION, FAILED, OK, USAGE, main
from lancache_dns_sync.config import Settings
from lancache_dns_sync.tls import parse_fingerprint, read_fingerprint
from lancache_dns_sync.providers import CertificateError, ProviderError
from lancache_dns_sync.providers.unifi import UnifiClient
from lancache_dns_sync.web.app import create_app

STEAM = "lancache.steamcontent.com"
OTHER = ":".join(["AB"] * 32)


def connect(udm, fingerprint, **kwargs):
    return UnifiClient(
        Settings(host=udm.url, secret=API_KEY, tls_fingerprint=fingerprint, **kwargs)
    )


@pytest.mark.parametrize("expected", ["", OTHER])
def test_nothing_is_sent_to_an_unconfirmed_gateway(udm, expected):
    with connect(udm, expected) as client, pytest.raises(CertificateError) as caught:
        client.check()
    assert (caught.value.seen, caught.value.expected) == (udm.fingerprint, expected)
    assert udm.requests == 0


def test_confirmed_certificate_is_accepted(udm):
    with connect(udm, udm.fingerprint) as client:
        assert client.version() == "11.1.61"


def test_expired_certificate_still_counts_if_confirmed(udm):
    with connect(udm, udm.renew_certificate(expired=True)) as client:
        assert client.version() == "11.1.61"


def test_change_between_two_connections_is_noticed(udm):
    old = udm.fingerprint
    with connect(udm, old) as client:
        client.version()
        sent = udm.requests
        udm.renew_certificate()
        client._http._transport.close()  # erzwingt eine neue Verbindung
        with pytest.raises(CertificateError):
            client.create(STEAM, IP, 60)
    assert udm.requests == sent and udm.records == {}


def test_public_ca_mode_rejects_self_signed(udm):
    with connect(udm, udm.fingerprint, verify_tls=True) as client, pytest.raises(ProviderError, match="not reachable"):
        client.version()
    assert udm.requests == 0


def test_reading_the_fingerprint_sends_no_request(udm):
    assert read_fingerprint(udm.url) == udm.fingerprint
    assert udm.requests == 0


def test_fingerprint_spellings():
    plain = "ab" * 32
    for text in (OTHER, plain, f"sha256 Fingerprint={OTHER}", f"SHA-256: {OTHER.lower()}", f" {plain[:32]} {plain[32:]} "):
        assert parse_fingerprint(text) == OTHER
    for text in ("", "AB:CD", plain + "0", "zz" * 32):
        assert parse_fingerprint(text) is None


# --- Kommandozeile ---------------------------------------------------------


def test_cli_shows_and_saves_the_fingerprint(udm, monkeypatch, capsys):
    monkeypatch.setenv("UNIFI_HOST", udm.url)
    monkeypatch.setenv("UNIFI_API_KEY", API_KEY)
    monkeypatch.setenv("LANCACHE_IP", IP)
    assert main(["status"]) == FAILED
    assert f"UNIFI_TLS_FINGERPRINT={udm.fingerprint}" in capsys.readouterr().err
    assert main(["fingerprint"]) == OK
    assert "not confirmed" in capsys.readouterr().out
    assert udm.requests == 0
    assert main(["fingerprint", "--save"]) == OK
    assert main(["status"]) == OK
    udm.renew_certificate()
    assert main(["fingerprint"]) == DEVIATION
    assert main(["status"]) == FAILED


def test_cli_does_not_save_over_the_environment(env):
    assert main(["fingerprint", "--save"]) == USAGE


def test_http_address_is_refused(env, monkeypatch, capsys):
    monkeypatch.setenv("UNIFI_HOST", env.url.replace("https", "http"))
    assert main(["status"]) == USAGE
    assert "https://" in capsys.readouterr().err
    assert env.requests == 0


# --- WebUI -----------------------------------------------------------------


@pytest.fixture
def web():
    with TestClient(create_app("geheim"), headers={"X-Requested-By": "lcds"}) as client:
        assert client.post("/api/certificate", json={"fingerprint": OTHER}).status_code == 401
        client.post("/api/login", json={"password": "geheim"})
        yield client


def save(web, udm, **changes):
    body = {"host": udm.url, "secret": API_KEY, "site": "default", "lancache_ip": IP, "record_ttl": 60}
    return web.put("/api/settings", json={**body, **changes})


def test_web_confirms_first_and_changed_certificate(udm, web):
    save(web, udm)
    shown = web.get("/api/overview").json()["certificate"]
    assert shown == {"host": udm.url, "fingerprint": udm.fingerprint, "expected": "", "from_env": False, "variable": "UNIFI_TLS_FINGERPRINT"}
    assert udm.requests == 0
    assert web.post("/api/certificate", json={"fingerprint": shown["fingerprint"]}).status_code == 200
    data = web.get("/api/overview").json()
    assert data["server"]["version"] == "11.1.61" and data["certificate"] is None

    old, sent = udm.fingerprint, udm.requests
    udm.renew_certificate()
    response = web.post("/api/plan", json={"action": "add", "services": ["steam"]})
    assert response.status_code == 502
    assert response.json()["certificate"]["expected"] == old
    assert udm.requests == sent
    web.post("/api/certificate", json={"fingerprint": udm.fingerprint})
    assert web.post("/api/plan", json={"action": "add", "services": ["steam"]}).status_code == 200


def test_web_saves_only_the_certificate_that_was_shown(udm, web):
    save(web, udm)
    shown = web.get("/api/overview").json()["certificate"]["fingerprint"]
    udm.renew_certificate()
    assert web.post("/api/certificate", json={"fingerprint": shown}).status_code == 409
    assert web.get("/api/settings").json()["values"]["tls_fingerprint"] == ""


def test_new_address_needs_a_new_confirmation(udm, web):
    save(web, udm)
    web.post("/api/certificate", json={"fingerprint": udm.fingerprint})
    save(web, udm, lancache_ip="10.0.0.9", secret="")
    assert web.get("/api/settings").json()["values"]["tls_fingerprint"] == udm.fingerprint
    save(web, udm, host=udm.url.replace("127.0.0.1", "localhost"))
    assert web.get("/api/settings").json()["values"]["tls_fingerprint"] == ""
    assert save(web, udm, host="http://192.168.1.1").status_code == 422


def test_web_respects_fingerprint_from_environment(env, web):
    env.renew_certificate()
    assert web.get("/api/overview").json()["certificate"]["from_env"] is True
    assert web.post("/api/certificate", json={"fingerprint": env.fingerprint}).status_code == 409
