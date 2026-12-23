# LanCache DNS Sync für UniFi

Trägt die DNS-Einträge für einen [LanCache](https://lancache.net/) über die offizielle UniFi-API in ein UniFi-Gateway ein, etwa eine UDM Pro. Die Domains kommen aus [uklans/cache-domains](https://github.com/uklans/cache-domains). Bedienen lässt es sich im Browser oder ohne Oberfläche per Kommandozeile.

## Voraussetzungen

- UniFi Network **10.1 oder neuer** (getestet mit 11.1.61 auf einer UDM Pro)
- Ein laufender LanCache mit privater IP. Seine Einstellung `UPSTREAM_DNS` darf nicht auf das UniFi-Gateway zeigen, sonst fragt er sich selbst.
- Die Clients nutzen das UniFi-Gateway als DNS-Server.
- Docker

**API-Key anlegen:** In UniFi Network unter Einstellungen > Integrations einen Key erstellen. Dafür brauchst du die Rolle Super Admin.

## Start mit WebUI

1. `.env.example` nach `.env` kopieren und ausfüllen.

2. Solange das Repository privat ist, einmalig an der Registry anmelden. Als Passwort dient ein GitHub-Token (classic) mit dem Recht `read:packages`:

   ```bash
   docker login ghcr.io
   ```

3. Starten:

   ```bash
   docker compose up -d
   ```

4. `http://<docker-host>:8080` öffnen und mit `UI_PASSWORD` anmelden.

Ohne `UI_PASSWORD` erzeugt der Container bei jedem Start ein neues Passwort und schreibt es ins Log (`docker logs lancache-dns-sync`).

Dienste auswählen, dann **Erstellen**, **Aktualisieren** oder **Löschen**. Vor jedem Schreiben erscheint eine Vorschau. Der **Funktionstest** fragt das Gateway direkt ab und prüft, ob der LanCache antwortet.

## Headless

Jeder Befehl läuft einmal durch und beendet sich:

```bash
IMAGE=ghcr.io/bonkersger/unifi-lancachedns:latest
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE add --services steam,epicgames
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE add --all --exclude wsus
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE update
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE remove --all
```

Läuft der Container mit WebUI schon, geht es kürzer und mit gemeinsamem Zustand: `docker exec lancache-dns-sync lancache-dns-sync status`

| Befehl | Wirkung |
|---|---|
| `services` | verfügbare Dienste auflisten |
| `status` | Zustand auf dem Gateway zeigen |
| `add` | Einträge für die gewählten Dienste erstellen und korrigieren |
| `update` | eingerichtete Dienste an aktuelle Domainliste und IP anpassen |
| `remove` | Einträge der gewählten Dienste löschen |
| `verify` | DNS-Antworten und LanCache prüfen, mit `--wait 45` auf neue Einträge warten |
| `probe` | mit zwei Testeinträgen prüfen, ob das Gateway Wildcards kann, danach aufräumen |
| `serve` | WebUI starten (Standard) |

Nützliche Parameter: `--ip`, `--ttl`, `--dry-run` (nur anzeigen), `--json`, `--previous-ip` (frühere LanCache-IP) und `--force` (fremde A-Einträge überschreiben). Alle zeigt `add --help`.

| Exit-Code | Bedeutung |
|---|---|
| 0 | alles in Ordnung |
| 1 | Fehler beim Verbinden, Schreiben oder Prüfen |
| 2 | falsche Parameter oder Einstellungen |
| 3 | Konflikte vorhanden, oder `status` meldet Abweichungen |

## Einstellungen

Parameter haben Vorrang vor Umgebungsvariablen, diese vor den im WebUI gespeicherten Werten.

| Variable | Standard | Bedeutung |
|---|---|---|
| `UNIFI_HOST` | – | Adresse des Gateways |
| `UNIFI_API_KEY` | – | API-Key |
| `LANCACHE_IP` | – | IP des LanCache |
| `UI_PASSWORD` | zufällig | Passwort für das WebUI |
| `SERVICES` | – | Dienste für den Headless-Modus oder `all` |
| `EXCLUDE` | – | Dienste, die `add` bei „alle“ auslässt |
| `RECORD_TTL` | `60` | TTL der Einträge in Sekunden |
| `UNIFI_SITE` | `default` | UniFi-Site |
| `UNIFI_VERIFY_TLS` | `false` | Zertifikat des Gateways prüfen |
| `DNS_SERVER` | Gateway | DNS-Server für `verify` und den Funktionstest |
| `UI_PORT` | `8080` | Port des WebUI im Container |
| `CACHE_DOMAINS_REPO`, `CACHE_DOMAINS_BRANCH` | `uklans/cache-domains`, `master` | eigener Fork der Domainliste |

## Gut zu wissen

- **Vor der LAN-Party einrichten.** Das Gateway startet beim Schreiben seinen DNS-Dienst neu. Im Test gab es bei fünf Änderungen zwei Aussetzer von 0,8 und 2,8 Sekunden. Bei allen Diensten sind es 137 Einträge, bei Steam nur einer.
- **Eigene Einträge bleiben unberührt.** Geändert und gelöscht werden nur A-Einträge, deren Domain in cache-domains steht oder die dieses Tool angelegt hat, und nur wenn sie auf eine bekannte LanCache-IP zeigen. Alles andere erscheint als Konflikt.
- **IP-Wechsel:** Mit dem Volume `/data` merkt sich das Tool die alte IP. Ohne Volume `--previous-ip` angeben.
- **IPv6:** Hat eine Domain zusätzlich eine IPv6-Adresse, können Clients den Cache umgehen. Der Funktionstest warnt davor.
- **Sicherheit:** Der API-Key kann das Gateway verwalten. Das WebUI überträgt das Passwort unverschlüsselt per HTTP, also am besten aus einem Netz bedienen, in dem keine Gäste sind.

## Entwicklung

```bash
pip install -e ".[dev]"
pytest
python tests/fake_udm.py   # simuliertes Gateway zum Ausprobieren
```

GitHub Actions testet jeden Push auf `main`, baut das Image für amd64 und arm64 und veröffentlicht es auf ghcr.io. Ein Tag wie `v1.0.0` erzeugt eine Version.

Die mitgelieferte Kopie der Domainliste stammt von uklans/cache-domains (MIT-Lizenz, siehe `src/lancache_dns_sync/snapshot/LICENSE`).
