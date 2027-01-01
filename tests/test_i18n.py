from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
from conftest import IP
from fastapi.testclient import TestClient

import lancache_dns_sync
from lancache_dns_sync.cli import build_parser, main
from lancache_dns_sync.i18n import GERMAN, localize, t
from lancache_dns_sync.web.app import create_app

ROOT = Path(lancache_dns_sync.__file__).parent
STATIC = ROOT / "web" / "static"
GERMAN_WORDS = re.compile(r"[äöüßÄÖÜ„“]|\b(der|die|das|und|nicht|Einträge?|Dienste?|Fehler)\b")


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


def texts(lang: str) -> dict[str, str]:
    return json.loads((STATIC / "lang" / f"{lang}.json").read_text(encoding="utf-8"))


def test_every_server_message_has_a_german_text():
    used = set()
    for path in ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "t":
                used.add(node.args[0].value)
    assert used == set(GERMAN)
    for english, german in GERMAN.items():
        assert placeholders(english) == placeholders(german)


def test_web_texts_are_complete():
    english, german = texts("en"), texts("de")
    assert english.keys() == german.keys()
    for key in english:
        assert placeholders(english[key]) == placeholders(german[key]), key
        assert not GERMAN_WORDS.search(english[key]), key

    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8") + (STATIC / "i18n.js").read_text(encoding="utf-8")
    used = set(re.findall(r'data-t(?:-label|-placeholder)?="([^"]+)"', html))
    literals = set(re.findall(r'"([a-z_.0-9]+)"', script))
    prefixes = tuple(re.findall(r"tr\(`([a-z]+\.)\$", script))
    assert used <= english.keys()
    assert set(re.findall(r'tr\("([^"]+)"', script)) <= english.keys()
    assert [k for k in english if k not in used | literals and not k.startswith(prefixes)] == []


def test_localize_translates_nested_texts():
    message = t("{label} is not a valid IPv4 address: {value}", label=t("LanCache IP"), value="{x}")
    assert message == "LanCache IP is not a valid IPv4 address: {x}"
    assert localize({"a": [message, 1]}, "de") == {"a": ["LanCache-IP ist keine gültige IPv4-Adresse: {x}", 1]}
    assert localize(message, "en") == str(message)


def test_command_line_is_english(env, capsys):
    env.seed("lancache.steamcontent.com", "10.9.9.9")
    env.seed("cdn.blizzard.com", "10.0.0.9")
    env.fail["*.cdn.blizzard.com"] = (400, "rejected")
    output = build_parser().format_help()
    for command in build_parser()._subparsers._group_actions[0].choices.values():
        output += command.format_help()
    for args in (
        ["add", "--all", "--dry-run"],
        ["add", "--all", "--previous-ip", "10.0.0.9"],
        ["status"],
        ["add"],
        ["add", "--services", "nope"],
        ["add", "--all", "--ip", "1.2"],
        ["remove", "--all"],
        ["remove", "--all"],
    ):
        main(args)
    env.version = "9.0.0"
    main(["status"])
    captured = capsys.readouterr()
    output += captured.out + captured.err
    assert "Conflict" in output and "FAILED" in output and "too old" in output
    assert GERMAN_WORDS.findall(output) == []


@pytest.mark.parametrize(
    ("lang", "login", "missing"),
    [("de", "Falsches Passwort", "Es fehlt: UNIFI_HOST"), ("en", "Wrong password", "Missing settings: UNIFI_HOST")],
)
def test_web_answers_in_the_requested_language(lang, login, missing):
    with TestClient(create_app("geheim"), headers={"X-Requested-By": "lcds", "X-Lang": lang}) as web:
        assert web.post("/api/login", json={"password": "x"}).json()["detail"] == login
        web.post("/api/login", json={"password": "geheim"})
        assert web.get("/api/overview").json()["error"].startswith(missing)
        assert web.post("/api/plan", json={"action": "add", "services": []}).json()["detail"].startswith(missing)


def test_job_errors_follow_the_language(env):
    env.fail["lancache.steamcontent.com"] = (400, "nope")
    headers = {"X-Requested-By": "lcds"}
    with TestClient(create_app("geheim"), headers=headers) as web:
        web.post("/api/login", json={"password": "geheim"})
        target = {"action": "add", "services": ["steam"]}
        digest = web.post("/api/plan", json=target).json()["digest"]
        web.post("/api/apply", json={**target, "digest": digest})
        while web.get("/api/job").json()["running"]:
            pass
        assert web.get("/api/job").json()["failed"][0]["error"] == "DNS server reports: nope"
        assert web.get("/api/job", headers={"X-Lang": "de"}).json()["failed"][0]["error"] == "DNS-Server meldet: nope"
    assert IP not in env.a_records().values()
