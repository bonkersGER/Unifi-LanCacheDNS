"""Meldungen, die auch im WebUI erscheinen.

Im Code und auf der Kommandozeile sind alle Texte Englisch. Das WebUI kann sie auf
Deutsch anfordern. `t()` merkt sich dafür Vorlage und Werte, `localize()` übersetzt.
"""

from __future__ import annotations


class Text(str):
    """Fertiger englischer Text, der seine Vorlage noch kennt."""

    template: str
    params: dict[str, object]

    def __new__(cls, template: str, /, **params: object) -> Text:
        text = super().__new__(cls, template.format(**params))
        text.template = template
        text.params = params
        return text

    def __deepcopy__(self, _memo: dict) -> Text:
        return self  # unveränderlich, dataclasses.asdict() darf die Vorlage nicht verlieren


t = Text


def localize(value: object, lang: str) -> object:
    """Übersetzt Texte, auch innerhalb von Listen und Dictionaries."""
    if isinstance(value, Text):
        if lang != "de":
            return str(value)
        params = {k: localize(v, lang) for k, v in value.params.items()}
        return GERMAN.get(value.template, value.template).format(**params)
    if isinstance(value, dict):
        return {k: localize(v, lang) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [localize(v, lang) for v in value]
    return value


GERMAN = {
    # Einstellungen
    "Missing settings: {names}": "Es fehlt: {names}",
    "The address must be an IP or host name without a path, e.g. 192.168.1.1": (
        "Die Adresse muss eine IP oder ein Hostname ohne Pfad sein, z. B. 192.168.1.1"
    ),
    "The address must use https://, otherwise the login would be sent unencrypted": (
        "Die Adresse muss https:// verwenden, sonst würden die Zugangsdaten unverschlüsselt gesendet"
    ),
    "With http://, the login is sent unencrypted. Allow HTTP explicitly (TARGET_ALLOW_HTTP) or use https://": (
        "Mit http:// werden die Zugangsdaten unverschlüsselt gesendet. HTTP ausdrücklich erlauben (TARGET_ALLOW_HTTP) oder https:// nutzen"
    ),
    "Unknown DNS server: {name}. Available: {available}": "Unbekannter DNS-Server: {name}. Verfügbar: {available}",
    "The fingerprint must be a SHA-256 value with 64 hexadecimal digits": (
        "Der Fingerabdruck muss ein SHA-256-Wert mit 64 Hexadezimalziffern sein"
    ),
    "LanCache IP": "LanCache-IP",
    "{label} is not a valid IPv4 address: {value}": "{label} ist keine gültige IPv4-Adresse: {value}",
    "{label} cannot be used on the network: {value}": "{label} ist im Netzwerk nicht erreichbar: {value}",
    "Invalid yes/no value: {value}": "Ungültiger Ja/Nein-Wert: {value}",
    "RECORD_TTL is not a number: {value}": "RECORD_TTL ist keine Zahl: {value}",
    "RECORD_TTL must be between 1 and 86400 seconds": "RECORD_TTL muss zwischen 1 und 86400 Sekunden liegen",
    "AUTO_UPDATE_HOURS must be a whole number between 0 (off) and 720: {value}": (
        "AUTO_UPDATE_HOURS muss eine ganze Zahl zwischen 0 (aus) und 720 sein: {value}"
    ),
    "The API key contains invalid characters": "Der API-Key enthält ungültige Zeichen",
    "Cannot read {path}: {error}": "{path} ist nicht lesbar: {error}",
    "{path} has an unexpected format": "{path} hat ein unerwartetes Format",
    # Dienste
    "Unknown service: {names}. Available: {available}": "Unbekannter Dienst: {names}. Verfügbar: {available}",
    "The domain list could not be loaded from GitHub": "Die Domainliste ließ sich nicht von GitHub laden",
    # DNS-Server
    "The certificate of the DNS server has not been confirmed yet. Fingerprint: {seen}": (
        "Das Zertifikat des DNS-Servers ist noch nicht bestätigt. Fingerabdruck: {seen}"
    ),
    "The DNS server presents a different certificate than the confirmed one. Fingerprint: {seen}": (
        "Der DNS-Server zeigt ein anderes Zertifikat als das bestätigte. Fingerabdruck: {seen}"
    ),
    "DNS server not reachable: {error}": "DNS-Server nicht erreichbar: {error}",
    "The DNS server rejects the API key or login (invalid or missing permissions)": (
        "Der DNS-Server lehnt den API-Key oder die Anmeldung ab (ungültig oder ohne Rechte)"
    ),
    "Unexpected response. Is this the address of the DNS server?": (
        "Unerwartete Antwort. Ist das die Adresse des DNS-Servers?"
    ),
    "DNS server reports: {message}": "DNS-Server meldet: {message}",
    "The DNS server returned an incomplete list": "Der DNS-Server liefert eine unvollständige Liste",
    "UniFi Network {version} is too old, 10.1 or later is required": (
        "UniFi Network {version} ist zu alt, nötig ist mindestens 10.1"
    ),
    'Site "{site}" not found. Available: {available}': "Site „{site}“ nicht gefunden. Vorhanden: {available}",
    "AdGuard Home {version} is too old, 0.107.68 or later is required": (
        "AdGuard Home {version} ist zu alt, nötig ist mindestens 0.107.68"
    ),
    "DNS rewrites are switched off in AdGuard Home. Please switch them on.": (
        "DNS-Umschreibungen sind in AdGuard Home ausgeschaltet. Bitte einschalten."
    ),
    "This OPNsense version is too old: its host overrides have no TTL": (
        "Diese OPNsense-Version ist zu alt: Ihre Host-Overrides haben keine TTL"
    ),
    "Unbound is not running on OPNsense (status: {status})": "Unbound läuft auf OPNsense nicht (Status: {status})",
    # Funktionstest
    "the DNS server did not answer in time": "der DNS-Server hat nicht rechtzeitig geantwortet",
    "not reachable ({error})": "nicht erreichbar ({error})",
    "port 80 answers, but it is not a LanCache": "Port 80 antwortet, aber es ist kein LanCache",
    "Cannot resolve the DNS server {host}": "DNS-Server {host} ist nicht auflösbar",
    # WebUI
    "Request rejected": "Anfrage abgelehnt",
    "Please log in": "Bitte anmelden",
    "Wrong password": "Falsches Passwort",
    "Too many attempts. Please try again in 5 minutes.": "Zu viele Versuche. Bitte in 5 Minuten erneut probieren.",
    "Another operation is still running": "Es läuft bereits ein Vorgang",
    "New address: please enter the API key or password again": (
        "Neue Adresse: Bitte den API-Key oder das Passwort erneut eingeben"
    ),
    "The records on the DNS server have changed. Please reload the preview.": (
        "Der Stand auf dem DNS-Server hat sich geändert. Bitte die Vorschau neu laden."
    ),
    "The fingerprint is set by {name} and can only be changed there": (
        "Der Fingerabdruck ist durch {name} gesetzt und lässt sich nur dort ändern"
    ),
    "The certificate has changed again. Please check the new fingerprint.": (
        "Das Zertifikat hat sich erneut geändert. Bitte den neuen Fingerabdruck prüfen."
    ),
    "The records are saved but not active yet: {error}": (
        "Die Einträge sind gespeichert, aber noch nicht aktiv: {error}"
    ),
    "Operation aborted: {error}": "Vorgang abgebrochen: {error}",
}
