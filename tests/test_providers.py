"""Verhalten, das für jeden DNS-Server gleich sein muss, und die Eigenheiten der einzelnen."""

from __future__ import annotations

import json
import socketserver
import threading
from unittest.mock import Mock

import pytest
from conftest import IP
from fake_others import SECRET, USER, FakeAdGuard, FakeOpnsense
from fake_udm import API_KEY
from fastapi.testclient import TestClient
from test_web import finish

from lancache_dns_sync import domains, probe, sync, verify
from lancache_dns_sync.cli import DEVIATION, FAILED, OK, USAGE, main
from lancache_dns_sync.config import ConfigError, Settings, SettingsStore
from lancache_dns_sync.domains import Catalog, Service
from lancache_dns_sync.providers import CertificateError, ProviderError, connect
from lancache_dns_sync.providers.opnsense import MARK
from lancache_dns_sync.web.app import create_app

STEAM = "lancache.steamcontent.com"
ALL = ["*.cdn.blizzard.com", "*.windowsupdate.com", "cdn.blizzard.com", "dist.blizzard.com", STEAM, "officecdn.microsoft.com"]


def settings(server, **changes):
    values = dict(
        provider=server.provider,
        host=server.url,
        user=USER,
        secret=SECRET,
        tls_fingerprint=server.fingerprint,
        allow_http=True,
        lancache_ip=IP,
    )
    return Settings(**{**values, **changes})


@pytest.fixture
def adguard():
    server = FakeAdGuard()
    yield server
    server.close()


@pytest.fixture
def opnsense():
    server = FakeOpnsense()
    yield server
    server.close()


@pytest.fixture(params=["adguard", "opnsense"])
def server(request, monkeypatch):
    found = request.getfixturevalue(request.param)
    use(monkeypatch, found)
    return found


def use(monkeypatch, server):
    monkeypatch.setenv("DNS_PROVIDER", server.provider)
    monkeypatch.setenv("TARGET_HOST", server.url)
    monkeypatch.setenv("TARGET_USER", USER)
    monkeypatch.setenv("TARGET_SECRET", SECRET)
    monkeypatch.setenv("TARGET_ALLOW_HTTP", "true")
    monkeypatch.setenv("TARGET_TLS_FINGERPRINT", server.fingerprint)
    monkeypatch.setenv("LANCACHE_IP", IP)


def run(server, catalog, tmp_path, action="add", ip=IP, names=None, **kwargs):
    with connect(settings(server)) as client:
        client.check()
        engine = sync.prepare(client, catalog, tmp_path, ip, 60, **kwargs)
        plan = engine.plan(action, engine.catalog.select(names) if names else engine.catalog.services)
        return plan, sync.apply(plan, client, engine.state, ip, 60)


def states(server, catalog, tmp_path, ip=IP):
    with connect(settings(server)) as client:
        return {s.name: s.state for s in sync.prepare(client, catalog, tmp_path, ip, 60).status()}


# --- Gemeinsames Verhalten ------------------------------------------------


def test_add_resolves_and_second_run_writes_nothing(server, catalog, tmp_path):
    _, result = run(server, catalog, tmp_path)
    assert len(result.done) == 6 and not result.failed and not result.commit_error
    assert [d for d, _ in server.content()] == sorted(ALL)
    checks = verify.check_domains("127.0.0.1", ALL, IP, server.dns_port)
    assert all(c.ok for c in checks), checks
    assert set(states(server, catalog, tmp_path).values()) == {"active"}
    plan, _ = run(server, catalog, tmp_path)
    assert plan.actions == [] and len(server.writes) == 6


def test_foreign_records_survive_everything(server, catalog, tmp_path):
    server.seed("nas.home.lan", "192.168.1.20")
    server.seed("lancache.home.lan", IP)
    server.seed("dist.blizzard.com", "10.9.9.9")
    before = server.content()
    plan, _ = run(server, catalog, tmp_path)
    assert [(c.domain, c.value) for c in plan.conflicts] == [("dist.blizzard.com", "10.9.9.9")]
    run(server, catalog, tmp_path, "update")
    run(server, catalog, tmp_path, "remove")
    assert server.content() == before


def test_ip_change_and_force(server, catalog, tmp_path):
    run(server, catalog, tmp_path)
    assert states(server, catalog, tmp_path, "10.0.0.4")["steam"] == "outdated"
    plan, _ = run(server, catalog, tmp_path, "update", ip="10.0.0.4")
    assert {a.kind for a in plan.actions} == {"update"} and len(plan.actions) == 6
    assert {ip for _, ip in server.content()} == {"10.0.0.4"}
    assert all(c.ok for c in verify.check_domains("127.0.0.1", ALL, "10.0.0.4", server.dns_port))
    run(server, catalog, tmp_path, "remove", ip="10.0.0.4")
    server.seed(STEAM, "10.9.9.9")
    run(server, catalog, tmp_path, names=["steam"], force=True)
    assert server.content() == [(STEAM, IP)]


def test_disabled_record_is_enabled_again(server, catalog, tmp_path):
    server.seed(STEAM, IP, enabled=False)
    plan, _ = run(server, catalog, tmp_path, names=["steam"])
    assert [a.kind for a in plan.actions] == ["update"]
    assert states(server, catalog, tmp_path)["steam"] == "active"


def test_single_failure_does_not_stop_the_rest(server, catalog, tmp_path):
    server.fail["dist.blizzard.com"] = (400, "abgelehnt")
    _, result = run(server, catalog, tmp_path)
    assert [(a.domain, "abgelehnt" in e) for a, e in result.failed] == [("dist.blizzard.com", True)]
    assert len(result.done) == 5
    assert "dist.blizzard.com" not in sync.State(tmp_path, server.provider).records


def test_wrong_login(server, capsys, monkeypatch):
    monkeypatch.setenv("TARGET_SECRET", "streng-geheim-123")
    assert main(["status"]) == FAILED
    out = capsys.readouterr()
    assert "rejects" in out.err and "streng-geheim-123" not in out.out + out.err


def test_command_line(server, capsys):
    assert main(["add", "--all"]) == OK
    assert main(["status"]) == OK
    assert main(["remove", "--all"]) == OK
    assert server.content() == []


def test_probe(server, monkeypatch):
    monkeypatch.setattr(probe, "OutageMeter", lambda *args: Mock(outages=[]))
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    server.seed("nas.home.lan", "192.168.1.20")
    lines: list[str] = []
    with connect(settings(server)) as client:
        assert probe.run(client, "127.0.0.1", lines.append, port=server.dns_port), lines
    assert server.content() == [("nas.home.lan", "192.168.1.20")]


def test_web_switches_between_servers(server, env, monkeypatch, tmp_path):
    """Vom gespeicherten UniFi zu einem anderen System: Key und Fingerabdruck wandern nicht mit."""
    for name in (
        "DNS_PROVIDER TARGET_HOST TARGET_USER TARGET_SECRET TARGET_ALLOW_HTTP TARGET_TLS_FINGERPRINT "
        "UNIFI_HOST UNIFI_API_KEY UNIFI_TLS_FINGERPRINT LANCACHE_IP"
    ).split():
        monkeypatch.delenv(name)
    SettingsStore(tmp_path).save({"host": env.url, "secret": API_KEY, "tls_fingerprint": env.fingerprint})
    with TestClient(create_app("geheim"), headers={"X-Requested-By": "lcds"}) as web:
        web.post("/api/login", json={"password": "geheim"})
        body = {"provider": server.provider, "host": server.url, "user": USER, "lancache_ip": IP, "allow_http": True}
        assert web.put("/api/settings", json=body).status_code == 422
        saved = web.put("/api/settings", json={**body, "secret": SECRET})
        assert saved.status_code == 200 and saved.json()["complete"] and SECRET not in saved.text
        assert saved.json()["values"]["tls_fingerprint"] == ""
        if server.url.startswith("https"):
            shown = web.get("/api/overview").json()["certificate"]
            assert shown["variable"] == "TARGET_TLS_FINGERPRINT" and server.requests == 0
            web.post("/api/certificate", json={"fingerprint": shown["fingerprint"]})
        overview = web.get("/api/overview").json()
        assert overview["error"] == "" and overview["server"]["effect"] in ("none", "reload")
        target = {"action": "add", "services": ["steam"]}
        digest = web.post("/api/plan", json=target).json()["digest"]
        web.post("/api/apply", json={**target, "digest": digest})
        job = finish(web)
        assert job["done"] == 1 and job["error"] == ""
    assert server.content() == [(STEAM, IP)] and env.writes == []


# --- AdGuard Home ---------------------------------------------------------


def test_adguard_duplicates_keep_one_record(adguard, catalog, tmp_path):
    adguard.seed(STEAM, IP)
    adguard.seed(STEAM, IP)
    plan, _ = run(adguard, catalog, tmp_path, names=["steam"])
    assert plan.actions == [] and adguard.answers(STEAM)
    run(adguard, catalog, tmp_path, "update", ip="10.0.0.4")
    assert adguard.content() == [(STEAM, "10.0.0.4")]


def test_adguard_special_answers_are_conflicts(adguard, catalog, tmp_path):
    adguard.seed(STEAM, "A")
    adguard.seed("officecdn.microsoft.com", "proxy.home.lan")
    plan, _ = run(adguard, catalog, tmp_path)
    assert {c.domain for c in plan.conflicts} == {STEAM, "officecdn.microsoft.com"}


def test_adguard_refuses_old_versions_and_disabled_rewrites(adguard):
    with connect(settings(adguard)) as client:
        adguard.enabled = False
        with pytest.raises(ProviderError, match="switched off"):
            client.check()
        adguard.version = "v0.107.67"
        with pytest.raises(ProviderError, match="too old"):
            client.check()


def test_http_only_for_adguard_and_only_if_allowed(tmp_path):
    store = SettingsStore(tmp_path)
    with pytest.raises(ConfigError, match="TARGET_ALLOW_HTTP"):
        store.load(provider="adguard", host="http://10.0.0.2")
    assert store.load(provider="adguard", host="http://10.0.0.2", allow_http=True).host == "http://10.0.0.2"
    for provider in ("unifi", "opnsense"):
        with pytest.raises(ConfigError, match="https"):
            store.load(provider=provider, host="http://10.0.0.2", allow_http=True)


def test_verify_switches_to_tcp_when_udp_is_limited(adguard, catalog, tmp_path):
    class Dns(socketserver.StreamRequestHandler):
        def handle(self):
            answer = adguard.dns_answer(self.rfile.read(int.from_bytes(self.rfile.read(2))))
            self.wfile.write(len(answer).to_bytes(2) + answer)

    run(adguard, catalog, tmp_path)
    adguard.udp_limit = 3
    with socketserver.ThreadingTCPServer(("127.0.0.1", adguard.dns_port), Dns) as tcp:
        threading.Thread(target=tcp.serve_forever, args=(0.02,), daemon=True).start()
        checks = verify.check_domains("127.0.0.1", ALL, IP, adguard.dns_port)
        tcp.shutdown()
    assert all(c.ok for c in checks), checks


def test_adguard_over_https_checks_the_certificate():
    server = FakeAdGuard(tls=True)
    try:
        with connect(settings(server, tls_fingerprint="")) as client, pytest.raises(CertificateError):
            client.check()
        assert server.requests == 0
        with connect(settings(server)) as client:
            assert client.check()["version"] == "0.107.68"
    finally:
        server.close()


# --- OPNsense -------------------------------------------------------------


def test_opnsense_reloads_once_and_sets_no_ptr(opnsense, catalog, tmp_path):
    run(opnsense, catalog, tmp_path)
    assert opnsense.reloads == 1
    assert {(h["addptr"], h["description"]) for h in opnsense.hosts.values()} == {("0", MARK)}
    run(opnsense, catalog, tmp_path)
    assert opnsense.reloads == 1


@pytest.mark.parametrize(
    ("domain", "value"),
    [("wsus.windowsupdate.com", "10.9.9.9"), ("windowsupdate.com", "10.9.9.9"), ("*.blizzard.com", "10.9.9.9")],
)
def test_opnsense_never_creates_a_broken_zone(opnsense, catalog, tmp_path, domain, value):
    opnsense.seed(domain, value)
    plan, result = run(opnsense, catalog, tmp_path)
    assert plan.conflicts and all(domain in c.value for c in plan.conflicts)
    assert not result.commit_error and opnsense.status == "running"
    assert (domain, value) in opnsense.content()


def test_opnsense_other_types_below_a_wildcard_are_conflicts(opnsense, catalog, tmp_path):
    opnsense.seed("txt.windowsupdate.com", "", rr="TXT")
    plan, result = run(opnsense, catalog, tmp_path)
    assert [c.domain for c in plan.conflicts] == ["*.windowsupdate.com"] and not result.commit_error


@pytest.mark.parametrize("order", [["wide", "narrow"], ["narrow", "wide"], None])
def test_opnsense_wildcard_covers_names_of_other_services(opnsense, catalog, tmp_path, order):
    services = (Service("wide", "", ("*.cdn.test",)), Service("narrow", "", ("a.cdn.test", "b.test")))
    overlapping = Catalog(services, "github", catalog.loaded_at)
    for names in [[n] for n in order] if order else [None]:
        _, result = run(opnsense, overlapping, tmp_path, names=names)
        assert not result.commit_error and opnsense.status == "running"
    if order != ["narrow", "wide"]:
        assert opnsense.content() == [("*.cdn.test", IP), ("b.test", IP)]
        assert set(states(opnsense, overlapping, tmp_path).values()) == {"active"}


def test_opnsense_real_list_gives_a_valid_configuration(opnsense, tmp_path):
    real = Catalog(domains._bundled(), "github", 0)
    plan, result = run(opnsense, real, tmp_path)
    assert not plan.conflicts and not result.failed and not result.commit_error
    assert set(states(opnsense, real, tmp_path).values()) == {"active"}


def test_opnsense_aliases_stay_untouched(opnsense, catalog, tmp_path):
    parent = opnsense.seed("officecdn.microsoft.com", IP)
    opnsense.seed_alias(parent, "lancache", "steamcontent.com")
    plan, _ = run(opnsense, catalog, tmp_path)
    assert {(c.domain, c.type) for c in plan.conflicts} == {(STEAM, "ALIAS"), ("officecdn.microsoft.com", "ALIAS")}
    run(opnsense, catalog, tmp_path, "remove", force=True)
    assert list(opnsense.hosts) == [parent]


def test_opnsense_mark_replaces_the_lost_state(opnsense, catalog, tmp_path):
    opnsense.seed(STEAM, "10.0.0.9", description=MARK)
    plan, _ = run(opnsense, catalog, tmp_path, names=["steam"])
    assert [a.kind for a in plan.actions] == ["update"]


def test_opnsense_failed_activation_is_repeated(opnsense, monkeypatch, capsys):
    use(monkeypatch, opnsense)
    opnsense.fail_reload = True
    assert main(["add", "--all"]) == FAILED
    assert "not active yet" in capsys.readouterr().err
    assert opnsense.active == [] and len(opnsense.hosts) == 6
    opnsense.fail_reload = False
    assert main(["add", "--all"]) == OK
    assert "Activated" in capsys.readouterr().out
    assert len(opnsense.active) == 6 and len(opnsense.writes) == 6
    main(["add", "--all"])
    assert opnsense.reloads == 2


def test_opnsense_requires_ttl_and_a_running_unbound(opnsense):
    with connect(settings(opnsense)) as client:
        opnsense.status = "disabled"
        with pytest.raises(ProviderError, match="not running.*disabled"):
            client.check()
        del opnsense.form["ttl"]
        with pytest.raises(ProviderError, match="too old"):
            client.check()


def test_opnsense_incomplete_list_is_an_error(opnsense):
    opnsense.seed(STEAM, IP)
    opnsense.truncate = True
    with connect(settings(opnsense)) as client, pytest.raises(ProviderError, match="incomplete list"):
        client.records()


# --- Einstellungen und State ------------------------------------------------


def test_old_files_keep_working(tmp_path):
    (tmp_path / "settings.json").write_text(
        json.dumps({"unifi_host": "https://10.0.0.1", "unifi_api_key": "k", "unifi_site": "haus", "lancache_ip": IP})
    )
    (tmp_path / "state.json").write_text(json.dumps({"records": {STEAM: {"service": "steam", "ip": IP}}}))
    store = SettingsStore(tmp_path)
    loaded = store.load()
    assert (loaded.provider, loaded.host, loaded.secret, loaded.site) == ("unifi", "https://10.0.0.1", "k", "haus")
    store.save({"lancache_ip": "10.0.0.4"})
    assert store.load().secret == "k"
    assert sync.State(tmp_path, "adguard").records == {}
    sync.State(tmp_path, "adguard").set("x.test", "x", IP)
    assert set(sync.State(tmp_path).records) == {STEAM}
    assert set(sync.State(tmp_path, "adguard").records) == {"x.test"}


def test_unifi_variables_never_reach_another_server(env, monkeypatch, tmp_path):
    monkeypatch.setenv("DNS_PROVIDER", "adguard")
    loaded = SettingsStore(tmp_path).load()
    assert (loaded.host, loaded.secret, loaded.tls_fingerprint) == ("", "", "")
    assert main(["status"]) == USAGE
    monkeypatch.setenv("DNS_PROVIDER", "pihole")
    assert main(["status"]) == USAGE


def test_general_variables_work_for_unifi(udm, monkeypatch):
    monkeypatch.setenv("TARGET_HOST", udm.url)
    monkeypatch.setenv("TARGET_SECRET", API_KEY)
    monkeypatch.setenv("TARGET_TLS_FINGERPRINT", udm.fingerprint)
    monkeypatch.setenv("LANCACHE_IP", IP)
    assert main(["add", "--services", "steam"]) == OK
    udm.records[next(iter(udm.records))]["ipv4Address"] = "10.9.9.9"
    assert main(["status"]) == DEVIATION


def test_fingerprint_is_not_saved_for_another_server(env, opnsense):
    args = ["fingerprint", "--save", "--provider", "opnsense", "--host", opnsense.url]
    assert main(args) == USAGE
