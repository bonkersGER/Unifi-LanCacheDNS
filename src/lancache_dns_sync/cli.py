"""Kommandozeile. Ohne Befehl startet das WebUI."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from . import __version__, probe, sync, verify
from .config import ConfigError, Settings, SettingsStore, data_dir, is_rfc1918, load_env_file, normalize_ip
from .domains import CatalogError, CatalogLoader, Service
from .unifi import UnifiClient, UnifiError

OK, FAILED, USAGE, DEVIATION = 0, 1, 2, 3
STATE_LABELS = {"active": "aktiv", "outdated": "veraltet", "off": "aus", "conflict": "Konflikt"}
KIND_LABELS = {"create": "neu", "update": "ändern", "delete": "löschen"}


def _split(values: list[str] | None) -> list[str]:
    return [part for value in values or [] for part in value.replace(",", " ").split()]


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--host", dest="unifi_host", help="Adresse der UDM (UNIFI_HOST)")
    common.add_argument("--api-key", dest="unifi_api_key", help="API-Key, besser über UNIFI_API_KEY setzen")
    common.add_argument("--site", dest="unifi_site", help="UniFi-Site (UNIFI_SITE, Standard: default)")
    common.add_argument("--env-file", type=Path, help="Datei mit KEY=VALUE-Zeilen einlesen")
    common.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    common.add_argument("-v", "--verbose", action="store_true")

    target = argparse.ArgumentParser(add_help=False)
    target.add_argument("--ip", dest="lancache_ip", help="IP des LanCache-Servers (LANCACHE_IP)")
    target.add_argument("--ttl", dest="record_ttl", type=int, help="TTL der Einträge in Sekunden (RECORD_TTL)")
    target.add_argument("--previous-ip", action="append", metavar="IP", help="frühere LanCache-IP, deren Einträge mitzählen")
    target.add_argument("--services", action="append", metavar="NAMEN", help="Dienste, mit Komma getrennt (SERVICES)")
    target.add_argument("--all", action="store_true", help="alle Dienste")
    target.add_argument("--exclude", action="append", metavar="NAMEN", help="Dienste auslassen")

    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts ändern")

    parser = argparse.ArgumentParser(prog="lancache-dns-sync", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", metavar="BEFEHL")

    serve = commands.add_parser("serve", parents=[common], help="WebUI starten")
    serve.add_argument("--listen", default=os.environ.get("UI_LISTEN") or "0.0.0.0")
    serve.add_argument("--port", type=int, default=int(os.environ.get("UI_PORT") or 8080))
    commands.add_parser("services", parents=[common], help="verfügbare Dienste auflisten")
    commands.add_parser("status", parents=[common, target], help="Zustand der Einträge auf der UDM zeigen")
    add = commands.add_parser("add", parents=[common, target, write], help="Einträge erstellen")
    add.add_argument("--force", action="store_true", help="fremde A-Einträge derselben Domains übernehmen")
    commands.add_parser("update", parents=[common, target, write], help="eingerichtete Dienste aktualisieren")
    commands.add_parser("remove", parents=[common, target, write], help="Einträge löschen")
    check = commands.add_parser("verify", parents=[common, target], help="DNS-Antworten der UDM prüfen")
    check.add_argument("--wait", type=int, default=0, metavar="SEK", help="so lange auf neue Einträge warten")
    commands.add_parser("probe", parents=[common], help="mit Testeinträgen prüfen, ob die UDM Wildcards kann")
    return parser


def _wanted(args: argparse.Namespace) -> list[str] | None:
    """Gewünschte Dienste, None steht für alle."""
    names = _split(args.services)
    if args.all and names:
        raise ConfigError("--all und --services schließen sich aus")
    if args.all:
        return None
    names = names or _split([os.environ.get("SERVICES", "")])
    if [n.lower() for n in names] == ["all"]:
        return None
    if not names and args.command in ("add", "remove"):
        raise ConfigError("Bitte --services NAMEN oder --all angeben")
    return names or None


def _choose(args: argparse.Namespace, engine: sync.Sync) -> list[Service]:
    names = _wanted(args)
    chosen = list(engine.catalog.services) if names is None else engine.catalog.select(names)
    exclude = _split(args.exclude)
    if args.command == "add" and names is None:
        exclude += _split([os.environ.get("EXCLUDE", "")])
    dropped = {s.name for s in engine.catalog.select(exclude)} if exclude else set()
    return [s for s in chosen if s.name not in dropped]


def _settings(args: argparse.Namespace) -> Settings:
    names = ("unifi_host", "unifi_api_key", "unifi_site", "lancache_ip", "record_ttl")
    return SettingsStore(data_dir()).load(**{n: getattr(args, n, None) for n in names})


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _services(args: argparse.Namespace) -> int:
    catalog = CatalogLoader(data_dir()).load()
    if args.json:
        _print_json([{"name": s.name, "title": s.title, "domains": s.domains} for s in catalog.services])
        return OK
    for service in catalog.services:
        print(f"{service.name:<14}{len(service.domains):>4}  {service.title}")
    return OK


def _probe(args: argparse.Namespace) -> int:
    settings = _settings(args)
    with UnifiClient(settings) as client:
        return OK if probe.run(client, settings.dns_host, lambda text: print(text, flush=True)) else FAILED


def _target(args: argparse.Namespace) -> int:
    settings = _settings(args)
    settings.require("unifi_host", "unifi_api_key", "lancache_ip")
    _wanted(args)  # Parameterfehler melden, bevor etwas geladen wird
    if not is_rfc1918(settings.lancache_ip):
        print("Warnung: Steam, EA und Riot nutzen den Cache nur mit einer privaten IP.", file=sys.stderr)
    catalog = CatalogLoader(data_dir()).load()
    state = sync.State(data_dir())
    with UnifiClient(settings) as client:
        client.check()
        engine = sync.Sync(
            catalog,
            client.records(),
            state,
            settings.lancache_ip,
            settings.record_ttl,
            [normalize_ip(ip, "Frühere IP") for ip in _split(args.previous_ip)],
            getattr(args, "force", False),
        )
        services = _choose(args, engine)
        if args.command == "status":
            return _status(args, engine, services)
        if args.command == "verify":
            return _verify(args, settings, engine, services)
        return _write(args, settings, client, state, engine, services)


def _status(args: argparse.Namespace, engine: sync.Sync, services: list[Service]) -> int:
    names = {s.name for s in services}
    rows = [s for s in engine.status() if s.name in names]
    if args.json:
        _print_json([{**asdict(s), "state": s.state} for s in rows])
    else:
        for s in rows:
            notes = [
                f"{count} {label}"
                for count, label in (
                    (s.outdated, "veraltet"),
                    (s.missing if s.state != "off" else 0, "fehlen"),
                    (s.orphaned, "nicht mehr gelistet"),
                    (s.conflicts, "Konflikt"),
                )
                if count
            ]
            print(f"{s.name:<14}{STATE_LABELS[s.state]:<10}{s.ok:>3}/{s.total:<4}{', '.join(notes)}".rstrip())
    return DEVIATION if any(s.state in ("outdated", "conflict") for s in rows) else OK


def _write(
    args: argparse.Namespace,
    settings: Settings,
    client: UnifiClient,
    state: sync.State,
    engine: sync.Sync,
    services: list[Service],
) -> int:
    plan = engine.plan(args.command, services)

    def line(action: sync.Action) -> str:
        change = {"create": action.ip, "update": f"{action.old_ip} -> {action.ip}", "delete": action.old_ip}
        return f"{KIND_LABELS[action.kind]:<8} {action.domain} ({change[action.kind]})"

    def progress(action: sync.Action, error: str | None) -> None:
        if not args.json:
            print(line(action) + (f"  FEHLER: {error}" if error else ""), flush=True)

    result = sync.Result()
    if args.dry_run:
        for action in plan.actions:
            progress(action, None)
    else:
        result = sync.apply(plan, client, state, settings.lancache_ip, settings.record_ttl, progress)

    if args.json:
        _print_json(
            {
                "dry_run": args.dry_run,
                "planned": [asdict(a) for a in plan.actions],
                "done": len(result.done),
                "failed": [{**asdict(a), "error": e} for a, e in result.failed],
                "skipped": result.skipped,
                "conflicts": [asdict(c) for c in plan.conflicts],
            }
        )
    else:
        for c in plan.conflicts:
            print(f"Konflikt {c.domain}: vorhandener Eintrag {c.type} {c.value} bleibt unverändert", file=sys.stderr)
        if args.dry_run:
            print(f"Vorschau: {len(plan.actions)} Änderungen, nichts geschrieben")
        elif not plan.actions:
            print("Nichts zu tun")
        else:
            print(f"Fertig: {len(result.done)} geändert, {len(result.failed)} Fehler, {result.skipped} nicht versucht")
    if result.failed:
        return FAILED
    return DEVIATION if plan.conflicts else OK


def _verify(args: argparse.Namespace, settings: Settings, engine: sync.Sync, services: list[Service]) -> int:
    active = {s.name for s in engine.status() if s.state != "off"}
    domains = [d for s in services if s.name in active for d in s.domains]
    cache_ok, cache_note = verify.check_cache(settings.lancache_ip)
    deadline = time.monotonic() + args.wait
    checks = {c.domain: c for c in verify.check_domains(settings.dns_host, domains, settings.lancache_ip)}
    while (bad := [d for d, c in checks.items() if not c.ok]) and time.monotonic() < deadline:
        time.sleep(3)
        checks.update({c.domain: c for c in verify.check_domains(settings.dns_host, bad, settings.lancache_ip)})
    ipv6 = [c.domain for c in checks.values() if c.ipv6]
    if args.json:
        _print_json(
            {"cache": {"ok": cache_ok, "note": cache_note}, "domains": [asdict(c) for c in checks.values()]}
        )
    else:
        print(f"LanCache {settings.lancache_ip}: {'OK' if cache_ok else 'FEHLER'} ({cache_note})")
        for domain in bad:
            check = checks[domain]
            print(f"FEHLER {domain}: {check.error or ', '.join(check.answers) or 'keine Antwort'}")
        print(f"DNS: {len(checks) - len(bad)} von {len(checks)} Einträgen richtig")
        if ipv6:
            print(f"Warnung: {len(ipv6)} Domains haben zusätzlich eine IPv6-Antwort und umgehen damit evtl. den Cache")
    return OK if cache_ok and not bad else FAILED


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv or ["serve"])
    if not args.command:
        parser.error("Bitte einen Befehl angeben")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        if args.env_file:
            load_env_file(args.env_file)
        if args.command == "serve":
            from .web.app import serve

            return serve(args.listen, args.port)
        return {"services": _services, "probe": _probe}.get(args.command, _target)(args)
    except (ConfigError, CatalogError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return USAGE
    except (UnifiError, OSError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        return 130
