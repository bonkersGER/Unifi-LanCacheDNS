from __future__ import annotations

from dataclasses import replace

import pytest
from conftest import IP
from fake_udm import API_KEY

from lancache_dns_sync import sync
from lancache_dns_sync.config import Settings
from lancache_dns_sync.domains import Service
from lancache_dns_sync.providers import ProviderError
from lancache_dns_sync.providers.unifi import UnifiClient

STEAM = "lancache.steamcontent.com"


def connect(udm, key=API_KEY, **kwargs):
    return UnifiClient(
        Settings(host=udm.url, secret=key, tls_fingerprint=udm.fingerprint, **kwargs)
    )


@pytest.fixture
def client(udm):
    with connect(udm) as c:
        yield c


def engine(client, catalog, tmp_path, ip=IP, ttl=60, **kwargs):
    return sync.Sync(catalog, client.records(), sync.State(tmp_path), ip, ttl, **kwargs)


def execute(client, catalog, tmp_path, action, names=None, ip=IP, ttl=60, **kwargs):
    e = engine(client, catalog, tmp_path, ip, ttl, **kwargs)
    services = e.catalog.select(names) if names else e.catalog.services
    plan = e.plan(action, services)
    return plan, sync.apply(plan, client, e.state, ip, ttl)


def states(client, catalog, tmp_path, **kwargs):
    return {s.name: s.state for s in engine(client, catalog, tmp_path, **kwargs).status()}


def test_add_creates_only_selected_service(udm, client, catalog, tmp_path):
    _, result = execute(client, catalog, tmp_path, "add", ["steam"])
    assert udm.a_records() == {STEAM: IP}
    assert not result.failed
    assert states(client, catalog, tmp_path) == {"steam": "active", "blizzard": "off", "wsus": "off"}


def test_second_run_writes_nothing(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add")
    assert len(udm.writes) == 6
    plan, _ = execute(client, catalog, tmp_path, "add")
    assert plan.actions == []
    assert len(udm.writes) == 6


def test_foreign_records_survive_everything(udm, client, catalog, tmp_path):
    udm.seed("nas.home.lan", "192.168.1.20")
    udm.seed("lancache.home.lan", IP)  # zeigt auf den LanCache, steht aber nicht in cache-domains
    udm.seed("dist.blizzard.com", "10.9.9.9")
    udm.seed("officecdn.microsoft.com", "proxy.home.lan", type="CNAME_RECORD")
    before = dict(udm.records)
    plan, _ = execute(client, catalog, tmp_path, "add")
    assert {(c.domain, c.value) for c in plan.conflicts} == {
        ("dist.blizzard.com", "10.9.9.9"),
        ("officecdn.microsoft.com", "proxy.home.lan"),
    }
    assert states(client, catalog, tmp_path)["blizzard"] == "conflict"
    execute(client, catalog, tmp_path, "update")
    execute(client, catalog, tmp_path, "remove")
    assert udm.records == before


def test_ip_change_updates_in_place(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add", ["blizzard"])
    ids = set(udm.records)
    assert states(client, catalog, tmp_path, ip="10.0.0.4")["blizzard"] == "outdated"
    plan, _ = execute(client, catalog, tmp_path, "update", ip="10.0.0.4")
    assert {a.kind for a in plan.actions} == {"update"}
    assert set(udm.records) == ids
    assert set(udm.a_records().values()) == {"10.0.0.4"}


def test_ip_change_without_state_needs_previous_ip(udm, client, catalog, tmp_path):
    udm.seed(STEAM, "10.0.0.9")
    plan, _ = execute(client, catalog, tmp_path, "add", ["steam"])
    assert plan.actions == [] and len(plan.conflicts) == 1
    execute(client, catalog, tmp_path, "add", ["steam"], previous_ips=["10.0.0.9"])
    assert udm.a_records() == {STEAM: IP}


def test_force_takes_over_foreign_a_record(udm, client, catalog, tmp_path):
    udm.seed(STEAM, "10.9.9.9")
    execute(client, catalog, tmp_path, "add", ["steam"], force=True)
    assert udm.a_records() == {STEAM: IP}
    assert len(udm.records) == 1


def test_adopted_records_are_remembered(udm, client, catalog, tmp_path):
    """Von Hand angelegte, passende Einträge lassen sich nach einem IP-Wechsel weiter pflegen."""
    udm.seed(STEAM, IP)
    execute(client, catalog, tmp_path, "add", ["steam"])
    assert udm.writes == []
    execute(client, catalog, tmp_path, "update", ip="10.0.0.4")
    assert udm.a_records() == {STEAM: "10.0.0.4"}


def test_update_only_touches_services_in_use(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add", ["steam"])
    plan, _ = execute(client, catalog, tmp_path, "update")
    assert plan.actions == []
    assert udm.a_records() == {STEAM: IP}


def test_update_follows_upstream_list(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add")
    changed = Service("blizzard", "CDN for Blizzard/Battle.net", ("cdn.blizzard.com", "neu.blizzard.com"))
    newer = replace(catalog, services=(catalog.services[0], changed, catalog.services[2]))
    assert states(client, newer, tmp_path)["blizzard"] == "outdated"
    execute(client, newer, tmp_path, "update")
    assert {d for d in udm.a_records() if "blizzard" in d} == {"cdn.blizzard.com", "neu.blizzard.com"}
    assert states(client, newer, tmp_path)["blizzard"] == "active"


def test_old_list_copy_never_deletes(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add")
    older = replace(catalog, source="image", services=(Service("steam", "", (STEAM,)),))
    plan, _ = execute(client, older, tmp_path, "update")
    assert plan.actions == []
    assert len(udm.records) == 6


def test_domain_moving_between_services_is_kept(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add")
    steam, blizzard, wsus = catalog.services
    moved = replace(
        catalog,
        services=(
            Service("steam", "", (*steam.domains, "dist.blizzard.com")),
            Service("blizzard", "", blizzard.domains[:2]),
            wsus,
        ),
    )
    plan, _ = execute(client, moved, tmp_path, "update")
    assert plan.actions == []


def test_service_dropped_upstream_can_be_removed(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add")
    without = replace(catalog, services=catalog.services[:2])
    execute(client, without, tmp_path, "remove", ["wsus"])
    assert len(udm.records) == 4


def test_duplicates_are_reduced_to_one(udm, client, catalog, tmp_path):
    udm.seed(STEAM, "10.0.0.9")
    keep = udm.seed(STEAM, IP)
    execute(client, catalog, tmp_path, "add", ["steam"], previous_ips=["10.0.0.9"])
    assert list(udm.records) == [keep]
    assert STEAM in sync.State(tmp_path).records


def test_disabled_and_wrong_ttl_are_repaired(udm, client, catalog, tmp_path):
    udm.seed(STEAM, IP, enabled=False)
    udm.seed("officecdn.microsoft.com", IP, ttl=3600)
    execute(client, catalog, tmp_path, "update")
    records = {r["domain"]: r for r in udm.records.values()}
    assert records[STEAM]["enabled"] is True
    assert records["officecdn.microsoft.com"]["ttlSeconds"] == 60


def test_remove_deletes_only_selected(udm, client, catalog, tmp_path):
    execute(client, catalog, tmp_path, "add")
    execute(client, catalog, tmp_path, "remove", ["wsus"])
    assert len(udm.records) == 4
    execute(client, catalog, tmp_path, "remove")
    assert udm.records == {}
    assert sync.State(tmp_path).records == {}


def test_single_failure_does_not_stop_the_rest(udm, client, catalog, tmp_path):
    udm.fail["dist.blizzard.com"] = (400, "domain must be valid domain")
    _, result = execute(client, catalog, tmp_path, "add")
    assert [a.domain for a, _ in result.failed] == ["dist.blizzard.com"]
    assert "domain must be valid domain" in result.failed[0][1]
    assert len(result.done) == 5
    assert "dist.blizzard.com" not in sync.State(tmp_path).records


def test_server_error_stops_writing(udm, client, catalog, tmp_path):
    udm.fail["*.cdn.blizzard.com"] = (500, "kaputt")
    _, result = execute(client, catalog, tmp_path, "add", ["blizzard"])
    assert len(result.failed) == 1 and result.skipped == 2
    assert udm.records == {}


def test_digest_changes_with_udm_state(udm, client, catalog, tmp_path):
    first = engine(client, catalog, tmp_path).plan_add(catalog.services).digest
    assert first == engine(client, catalog, tmp_path).plan_add(catalog.services).digest
    udm.seed(STEAM, IP)
    assert first != engine(client, catalog, tmp_path).plan_add(catalog.services).digest


# --- Client -------------------------------------------------------------


def test_reads_all_pages(udm, client):
    for i in range(450):
        udm.seed(f"host{i}.home.lan", "192.168.1.1")
    assert len(client.records()) == 450


def test_incomplete_list_is_an_error(udm, client):
    udm.seed(STEAM, IP)
    udm.truncate = True
    with pytest.raises(ProviderError, match="incomplete list"):
        client.records()


def test_retries_reads_but_not_writes(udm, client):
    udm.queue = [500, 429, 200]
    assert client.version() == "11.1.61"
    client.records()
    udm.queue = [500]
    with pytest.raises(ProviderError):
        client.create(STEAM, IP, 60)
    assert udm.records == {}
    udm.queue = [429]  # abgelehnt, also sicher nicht ausgeführt
    client.create(STEAM, IP, 60)
    assert len(udm.records) == 1


def test_wrong_key_old_version_and_unknown_site(udm, client):
    with connect(udm, "falsch") as bad:
        with pytest.raises(ProviderError, match="API key"):
            bad.check()
    with connect(udm, site="keller") as bad:
        with pytest.raises(ProviderError, match="keller.*default"):
            bad.check()
    udm.version = "9.5.21"
    with pytest.raises(ProviderError, match="too old"):
        client.check()
