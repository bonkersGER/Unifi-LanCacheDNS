from __future__ import annotations

import json
from unittest.mock import Mock

import httpx
import pytest
from conftest import IP, SERVICES
from fake_udm import API_KEY

from lancache_dns_sync import domains, probe, verify
from lancache_dns_sync.cli import DEVIATION, FAILED, OK, USAGE, main
from lancache_dns_sync.config import ConfigError, Settings, SettingsStore, normalize_host, normalize_ip
from lancache_dns_sync.unifi import UnifiClient

STEAM = "lancache.steamcontent.com"


def test_add_status_remove(env, capsys):
    assert main(["add", "--services", "steam,wsus"]) == OK
    assert set(env.a_records()) == {STEAM, "*.windowsupdate.com", "officecdn.microsoft.com"}
    assert main(["status"]) == OK
    assert main(["remove", "--all"]) == OK
    assert env.records == {}


def test_everything_by_parameter(udm):
    gateway = ["--host", udm.url, "--api-key", API_KEY, "--fingerprint", udm.fingerprint]
    assert main(["add", *gateway, "--ip", "10.1.1.1", "--ttl", "30", "--all", "--exclude", "wsus"]) == OK
    assert len(udm.records) == 4
    assert {(r["ipv4Address"], r["ttlSeconds"]) for r in udm.records.values()} == {("10.1.1.1", 30)}


def test_services_from_environment(env, monkeypatch):
    monkeypatch.setenv("SERVICES", "all")
    monkeypatch.setenv("EXCLUDE", "wsus")
    assert main(["add"]) == OK
    assert len(env.records) == 4


def test_dry_run_writes_nothing(env, capsys):
    assert main(["add", "--all", "--dry-run"]) == OK
    assert env.writes == []
    assert "6 changes, nothing written" in capsys.readouterr().out


def test_json_output_and_conflict_exit_code(env, capsys):
    env.seed(STEAM, "10.9.9.9")
    assert main(["add", "--services", "steam", "--json"]) == DEVIATION
    data = json.loads(capsys.readouterr().out)
    assert data["done"] == 0 and data["conflicts"][0]["value"] == "10.9.9.9"


@pytest.mark.parametrize(
    "args",
    [
        ["add"],
        ["remove"],
        ["add", "--all", "--services", "steam"],
        ["add", "--services", "gibtsnicht"],
        ["add", "--all", "--ip", "10.0.0"],
    ],
)
def test_usage_errors(env, args):
    assert main(args) == USAGE
    assert env.writes == []


def test_api_key_never_printed(env, monkeypatch, capsys):
    monkeypatch.setenv("UNIFI_API_KEY", "streng-geheim-123")
    assert main(["status", "-v"]) == FAILED
    out = capsys.readouterr()
    assert "streng-geheim-123" not in out.out + out.err
    assert "streng-geheim-123" not in repr(Settings(unifi_api_key="streng-geheim-123"))


def test_failed_write_is_reported(env, capsys):
    env.fail[STEAM] = (400, "abgelehnt")
    assert main(["add", "--services", "steam"]) == FAILED
    assert "abgelehnt" in capsys.readouterr().out


# --- DNS-Prüfung ---------------------------------------------------------


def test_verify_checks_wildcards_and_wrong_answers(udm):
    udm.seed("*.windowsupdate.com", IP)
    udm.seed("officecdn.microsoft.com", "10.9.9.9")
    checks = verify.check_domains(
        "127.0.0.1", ["*.windowsupdate.com", "officecdn.microsoft.com", STEAM], IP, udm.dns_port
    )
    assert [(c.ok, c.answers) for c in checks] == [(True, (IP,)), (False, ("10.9.9.9",)), (False, ())]


def test_cache_heartbeat(udm):
    assert verify.check_cache(udm.cache_address) == (True, "fake-lancache")


def test_probe_cleans_up(udm, monkeypatch):
    monkeypatch.setattr(probe, "OutageMeter", lambda *args: Mock(outages=[]))
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    udm.seed("nas.home.lan", "192.168.1.20")
    lines: list[str] = []
    settings = Settings(unifi_host=udm.url, unifi_api_key=API_KEY, unifi_tls_fingerprint=udm.fingerprint)
    with UnifiClient(settings) as client:
        assert probe.run(client, "127.0.0.1", lines.append, port=udm.dns_port)
    assert udm.a_records() == {"nas.home.lan": "192.168.1.20"}
    assert any("Wildcard record: after" in line for line in lines)


# --- Einstellungen und Domainliste ----------------------------------------


def test_host_and_ip_validation():
    assert normalize_host("192.168.1.1/") == "https://192.168.1.1"
    assert normalize_host("https://unifi.lan:8443") == "https://unifi.lan:8443"
    for bad in ("https://udm/network", "http://udm", "HTTP://192.168.1.1", "ftp://udm", "https://a@b", "https://udm:abc", "a b"):
        with pytest.raises(ConfigError):
            normalize_host(bad)
    for bad in ("10.0.0", "127.0.0.1", "0.0.0.0", "fd00::1", "lancache"):
        with pytest.raises(ConfigError):
            normalize_ip(bad)


def test_environment_wins_over_saved_settings(tmp_path, monkeypatch):
    store = SettingsStore(tmp_path)
    store.save({"lancache_ip": "10.0.0.5", "unifi_host": "192.168.1.1"})
    monkeypatch.setenv("LANCACHE_IP", "10.0.0.6")
    assert store.load().lancache_ip == "10.0.0.6"
    assert store.load().unifi_host == "https://192.168.1.1"
    store.save({"lancache_ip": "10.0.0.7"})  # durch die Umgebung gesetzt, bleibt ungespeichert
    monkeypatch.delenv("LANCACHE_IP")
    assert store.load().lancache_ip == "10.0.0.5"


def test_parse_real_list():
    services = {s.name: s for s in domains._bundled()}
    assert len(services) == 27
    assert sum(len(s.domains) for s in services.values()) == 137
    assert services["nintendo"].domains[-1] == "*.cdn.shop.wii.com"  # letzte Zeile ohne Umbruch
    assert services["wsus"].title == "Windows Updates"


def test_broken_list_is_rejected():
    files = {"cache_domains.json": '{"cache_domains":[{"name":"a","domain_files":["a.txt"]}]}', "a.txt": "# leer\n"}
    with pytest.raises(domains.CatalogError):
        domains.parse_catalog(files.__getitem__)
    del files["a.txt"]
    with pytest.raises(domains.CatalogError):
        domains.parse_catalog(files.__getitem__)
    assert domains.parse_domains("*.ok.com\n*bad.com\nhttp://x.de/\nA.B.com # Notiz\n", "x") == ["*.ok.com", "a.b.com"]


def test_falls_back_to_last_copy_then_image(tmp_path, monkeypatch):
    assert domains.CatalogLoader(tmp_path).load().source == "github"

    def offline(repo, branch):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(domains, "_download", offline)
    cached = domains.CatalogLoader(tmp_path).load()
    assert cached.source == "cache" and cached.services == SERVICES
    (tmp_path / "cache-domains.json").write_text("{kaputt")
    assert domains.CatalogLoader(tmp_path).load().source == "image"
