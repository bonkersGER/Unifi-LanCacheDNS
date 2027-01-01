"""Manage LanCache DNS records on UniFi, AdGuard Home or OPNsense. Starts the web UI if no command is given."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import asdict
from pathlib import Path

from . import __version__, probe, sync, tls, verify
from .config import CONNECTION_FIELDS, ConfigError, Settings, SettingsStore, data_dir, is_rfc1918, load_env_file, normalize_ip
from .domains import CatalogError, CatalogLoader, Service
from .i18n import t
from .providers import CertificateError, Provider, ProviderError, connect

OK, FAILED, USAGE, DEVIATION = 0, 1, 2, 3


def _split(values: list[str] | None) -> list[str]:
    return [part for value in values or [] for part in value.replace(",", " ").split()]


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--provider", choices=list(CONNECTION_FIELDS), help="type of the DNS server (DNS_PROVIDER, default: unifi)")
    common.add_argument("--host", help="address of the DNS server (TARGET_HOST or UNIFI_HOST)")
    common.add_argument("--user", help="AdGuard Home user or OPNsense API key (TARGET_USER)")
    common.add_argument(
        "--secret",
        "--api-key",
        help="UniFi API key, AdGuard Home password or OPNsense API secret, better set via TARGET_SECRET or UNIFI_API_KEY",
    )
    common.add_argument(
        "--allow-http", action="store_true", default=None, help="allow http:// for AdGuard Home (TARGET_ALLOW_HTTP)"
    )
    common.add_argument(
        "--fingerprint",
        dest="tls_fingerprint",
        metavar="SHA256",
        help="confirmed certificate fingerprint (TARGET_TLS_FINGERPRINT or UNIFI_TLS_FINGERPRINT)",
    )
    common.add_argument("--site", help="UniFi site (UNIFI_SITE, default: default)")
    common.add_argument("--env-file", type=Path, help="read a file with KEY=VALUE lines")
    common.add_argument("--json", action="store_true", help="print JSON")
    common.add_argument("-v", "--verbose", action="store_true", help="print debug messages")

    target = argparse.ArgumentParser(add_help=False)
    target.add_argument("--ip", dest="lancache_ip", help="IP of the LanCache server (LANCACHE_IP)")
    target.add_argument("--ttl", dest="record_ttl", type=int, help="TTL of the records in seconds (RECORD_TTL)")
    target.add_argument("--previous-ip", action="append", metavar="IP", help="former LanCache IP whose records should be managed too")
    target.add_argument("--services", action="append", metavar="NAMES", help="comma-separated services (SERVICES)")
    target.add_argument("--all", action="store_true", help="all services")
    target.add_argument("--exclude", action="append", metavar="NAMES", help="services to skip")

    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("--dry-run", action="store_true", help="only show the changes, write nothing")

    parser = argparse.ArgumentParser(prog="lancache-dns-sync", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    serve = commands.add_parser("serve", parents=[common], help="start the web UI (default)")
    serve.add_argument("--listen", default=os.environ.get("UI_LISTEN") or "0.0.0.0")
    serve.add_argument("--port", type=int, default=int(os.environ.get("UI_PORT") or 8080))
    commands.add_parser("services", parents=[common], help="list the available services")
    commands.add_parser("status", parents=[common, target], help="show the state of the records on the DNS server")
    add = commands.add_parser("add", parents=[common, target, write], help="create records")
    add.add_argument("--force", action="store_true", help="overwrite existing A records that this tool does not manage")
    commands.add_parser("update", parents=[common, target, write], help="update services that are already set up")
    commands.add_parser("remove", parents=[common, target, write], help="delete records")
    check = commands.add_parser("verify", parents=[common, target], help="check the answers of the DNS server")
    check.add_argument("--wait", type=int, default=0, metavar="SEC", help="wait up to this long for new records")
    commands.add_parser("probe", parents=[common], help="use test records to check whether the DNS server supports wildcards")
    pin = commands.add_parser("fingerprint", parents=[common], help="show the certificate fingerprint of the DNS server")
    pin.add_argument("--save", action="store_true", help="confirm the certificate and save it in the data directory")
    return parser


def _wanted(args: argparse.Namespace) -> list[str] | None:
    """Gewünschte Dienste, None steht für alle."""
    names = _split(args.services)
    if args.all and names:
        raise ConfigError("--all and --services cannot be combined")
    if args.all:
        return None
    names = names or _split([os.environ.get("SERVICES", "")])
    if [n.lower() for n in names] == ["all"]:
        return None
    if not names and args.command in ("add", "remove"):
        raise ConfigError("Please specify --services NAMES or --all")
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
    names = (
        "provider",
        "host",
        "user",
        "secret",
        "tls_fingerprint",
        "allow_http",
        "site",
        "lancache_ip",
        "record_ttl",
    )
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
    with connect(settings) as client:
        return OK if probe.run(client, settings.dns_host, lambda text: print(text, flush=True)) else FAILED


def _fingerprint(args: argparse.Namespace) -> int:
    settings = _settings(args)
    settings.require("host")
    store = SettingsStore(data_dir())
    if args.save and "tls_fingerprint" in store.from_env(settings.provider):
        raise ConfigError(
            t("The fingerprint is set by {name} and can only be changed there", name=settings.env_name("tls_fingerprint"))
        )
    if args.save and settings.provider != store.provider():
        raise ConfigError("--save only works for the configured DNS server, please set DNS_PROVIDER instead of --provider")
    seen = tls.read_fingerprint(settings.host)
    if args.save:
        store.save({"provider": settings.provider, "tls_fingerprint": seen})
    expected = seen if args.save else settings.tls_fingerprint
    state = "confirmed" if seen == expected else "different from the confirmed one" if expected else "not confirmed"
    if args.json:
        _print_json({"host": settings.host, "fingerprint": seen, "confirmed": seen == expected})
    else:
        print(f"Certificate of {settings.host}: {state}")
        print(f"{settings.env_name('tls_fingerprint')}={seen}")
    return DEVIATION if expected and seen != expected else OK


def _target(args: argparse.Namespace) -> int:
    settings = _settings(args)
    settings.require(*settings.connection_fields, "lancache_ip")
    _wanted(args)  # Parameterfehler melden, bevor etwas geladen wird
    if not is_rfc1918(settings.lancache_ip):
        print("Warning: Steam, EA and Riot only use the cache if it has a private IP.", file=sys.stderr)
    catalog = CatalogLoader(data_dir()).load()
    with connect(settings) as client:
        client.check()
        engine = sync.prepare(
            client,
            catalog,
            data_dir(),
            settings.lancache_ip,
            settings.record_ttl,
            [normalize_ip(ip, "Previous IP") for ip in _split(args.previous_ip)],
            getattr(args, "force", False),
        )
        services = _choose(args, engine)
        if args.command == "status":
            return _status(args, engine, services)
        if args.command == "verify":
            return _verify(args, settings, engine, services)
        return _write(args, settings, client, engine, services)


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
                    (s.outdated, "outdated"),
                    (s.missing if s.state != "off" else 0, "missing"),
                    (s.orphaned, "no longer listed"),
                    (s.conflicts, "in conflict"),
                )
                if count
            ]
            print(f"{s.name:<14}{s.state:<10}{s.ok:>3}/{s.total:<4}{', '.join(notes)}".rstrip())
    return DEVIATION if any(s.state in ("outdated", "conflict") for s in rows) else OK


def _write(
    args: argparse.Namespace,
    settings: Settings,
    client: Provider,
    engine: sync.Sync,
    services: list[Service],
) -> int:
    plan = engine.plan(args.command, services)

    def line(action: sync.Action) -> str:
        change = {"create": action.ip, "update": f"{action.old_ip} -> {action.ip}", "delete": action.old_ip}
        return f"{action.kind:<8} {action.domain} ({change[action.kind]})"

    def progress(action: sync.Action, error: str | None) -> None:
        if not args.json:
            print(line(action) + (f"  FAILED: {error}" if error else ""), flush=True)

    result = sync.Result()
    if args.dry_run:
        for action in plan.actions:
            progress(action, None)
    else:
        result = sync.apply(plan, client, engine.state, settings.lancache_ip, settings.record_ttl, progress)

    if args.json:
        _print_json(
            {
                "dry_run": args.dry_run,
                "planned": [asdict(a) for a in plan.actions],
                "done": len(result.done),
                "failed": [{**asdict(a), "error": e} for a, e in result.failed],
                "skipped": result.skipped,
                "commit_error": result.commit_error,
                "conflicts": [asdict(c) for c in plan.conflicts],
            }
        )
    else:
        for c in plan.conflicts:
            print(f"Conflict {c.domain}: existing {c.type} {c.value} stays unchanged", file=sys.stderr)
        if args.dry_run:
            print(f"Dry run: {len(plan.actions)} changes, nothing written")
        elif plan.actions:
            print(f"Done: {len(result.done)} changed, {len(result.failed)} failed, {result.skipped} not attempted")
        elif plan.pending and not result.commit_error:
            print("Activated the changes of an earlier run")
        elif not plan.pending:
            print("Nothing to do")
        if result.commit_error:
            print(f"Error: The records are saved but not active yet: {result.commit_error}", file=sys.stderr)
            print("Run the command again to activate them.", file=sys.stderr)
    if result.failed or result.commit_error:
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
        print(f"LanCache {settings.lancache_ip}: {'OK' if cache_ok else 'FAILED'} ({cache_note})")
        for domain in bad:
            check = checks[domain]
            print(f"FAILED {domain}: {check.error or ', '.join(check.answers) or 'no answer'}")
        print(f"DNS: {len(checks) - len(bad)} of {len(checks)} records correct")
        if ipv6:
            print(f"Warning: {len(ipv6)} domains also have an IPv6 answer, clients may bypass the cache")
    return OK if cache_ok and not bad else FAILED


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv or ["serve"])
    if not args.command:
        parser.error("Please specify a command")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        if args.env_file:
            load_env_file(args.env_file)
        if args.command == "serve":
            from .web.app import serve

            return serve(args.listen, args.port)
        return {"services": _services, "probe": _probe, "fingerprint": _fingerprint}.get(args.command, _target)(args)
    except (ConfigError, CatalogError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return USAGE
    except CertificateError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print("Your credentials were not sent. If this is your DNS server, set this and run the command again:", file=sys.stderr)
        print(f"{exc.variable}={exc.seen}", file=sys.stderr)
        return FAILED
    except (ProviderError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        return 130
