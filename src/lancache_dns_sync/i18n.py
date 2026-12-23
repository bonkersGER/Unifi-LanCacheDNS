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
    "The gateway address must be an IP or host name without a path, e.g. 192.168.1.1": (
        "Die UDM-Adresse muss eine IP oder ein Hostname ohne Pfad sein, z. B. 192.168.1.1"
    ),
    "The gateway address must use https://, otherwise the API key would be sent unencrypted": (
        "Die UDM-Adresse muss https:// verwenden, sonst würde der API-Key unverschlüsselt gesendet"
    ),
    "The fingerprint must be a SHA-256 value with 64 hexadecimal digits": (
        "Der Fingerabdruck muss ein SHA-256-Wert mit 64 Hexadezimalziffern sein"
    ),
    "LanCache IP": "LanCache-IP",
    "{label} is not a valid IPv4 address: {value}": "{label} ist keine gültige IPv4-Adresse: {value}",
    "{label} cannot be used on the network: {value}": "{label} ist im Netzwerk nicht erreichbar: {value}",
    "Invalid yes/no value: {value}": "Ungültiger Ja/Nein-Wert: {value}",
    "RECORD_TTL is not a number: {value}": "RECORD_TTL ist keine Zahl: {value}",
    "RECORD_TTL must be between 1 and 86400 seconds": "RECORD_TTL muss zwischen 1 und 86400 Sekunden liegen",
    "The API key contains invalid characters": "Der API-Key enthält ungültige Zeichen",
    "Cannot read {path}: {error}": "{path} ist nicht lesbar: {error}",
    "{path} has an unexpected format": "{path} hat ein unerwartetes Format",
    # Dienste
    "Unknown service: {names}. Available: {available}": "Unbekannter Dienst: {names}. Verfügbar: {available}",
    # UniFi
    "The certificate of the gateway has not been confirmed yet. Fingerprint: {seen}": (
        "Das Zertifikat der UDM ist noch nicht bestätigt. Fingerabdruck: {seen}"
    ),
    "The gateway presents a different certificate than the confirmed one. Fingerprint: {seen}": (
        "Die UDM zeigt ein anderes Zertifikat als das bestätigte. Fingerabdruck: {seen}"
    ),
    "Gateway not reachable: {error}": "UDM nicht erreichbar: {error}",
    "The gateway rejects the API key (invalid or missing permissions)": (
        "Die UDM lehnt den API-Key ab (ungültig oder ohne Rechte)"
    ),
    "Unexpected response. Is this the address of the gateway?": "Unerwartete Antwort. Ist das die Adresse der UDM?",
    "Gateway reports: {message}": "UDM meldet: {message}",
    "The gateway returned an incomplete list": "Die UDM liefert eine unvollständige Liste",
    "UniFi Network {version} is too old, 10.1 or later is required": (
        "UniFi Network {version} ist zu alt, nötig ist mindestens 10.1"
    ),
    'Site "{site}" not found. Available: {available}': "Site „{site}“ nicht gefunden. Vorhanden: {available}",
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
    "New gateway address: please enter the API key again": "Neue UDM-Adresse: Bitte den API-Key erneut eingeben",
    "The records on the gateway have changed. Please reload the preview.": (
        "Der Stand auf der UDM hat sich geändert. Bitte die Vorschau neu laden."
    ),
    "The fingerprint is set by UNIFI_TLS_FINGERPRINT and can only be changed there": (
        "Der Fingerabdruck ist durch UNIFI_TLS_FINGERPRINT gesetzt und lässt sich nur dort ändern"
    ),
    "The certificate has changed again. Please check the new fingerprint.": (
        "Das Zertifikat hat sich erneut geändert. Bitte den neuen Fingerabdruck prüfen."
    ),
    "Operation aborted: {error}": "Vorgang abgebrochen: {error}",
}
