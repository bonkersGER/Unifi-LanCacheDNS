# LanCache DNS Sync for UniFi, AdGuard Home and OPNsense

Adds the DNS records for a [LanCache](https://lancache.net/) to your DNS server: a UniFi gateway such as a UDM Pro, AdGuard Home, or Unbound on OPNsense. The domains come from [uklans/cache-domains](https://github.com/uklans/cache-domains). You can use it in the browser or headless from the command line.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img src="docs/images/overview.png" alt="Web UI with the list of services, their status and the buttons to create, update and delete records">
</picture>

The web UI is password-protected, available in English and German, and follows the light or dark mode of your system.

> [!NOTE]
> **AI disclaimer:** This project was created with AI coding tools. It comes without any warranty, so check the preview before you write records, and back up the configuration of your DNS server first.

## Screenshots

| Login | Settings | Preview before writing | Test |
|---|---|---|---|
| [![Login page asking for the password](docs/images/login.png)](docs/images/login.png) | [![Settings with OPNsense selected as the DNS server](docs/images/settings.png)](docs/images/settings.png) | [![Preview listing the records that will be created](docs/images/preview.png)](docs/images/preview.png) | [![Test result showing which domains point to the LanCache](docs/images/test.png)](docs/images/test.png) |

## Requirements

- One of these DNS servers:

  | DNS server | Version | Status |
  |---|---|---|
  | UniFi Network | **10.1 or later** | tested with 11.1.61 on a UDM Pro |
  | AdGuard Home | **0.107.68 or later** | tested with 1.0.3 |
  | OPNsense with Unbound | host overrides must have a TTL field | tested with 26.7 |

- A running LanCache with a private IP address. Its `UPSTREAM_DNS` setting must not point to this DNS server, otherwise it ends up querying itself.
- Clients that use this DNS server. If they ask AdGuard Home and it forwards to OPNsense, set up AdGuard Home.
- Docker

**Get the credentials:**

- **UniFi:** In UniFi Network, go to Settings > Integrations and create an API key. This requires the Super Admin role.
- **AdGuard Home:** Use the user name and password of its web interface.
- **OPNsense:** Create a user with only the privilege *Services: Unbound* under System > Access > Users, then create an API key for it. You get a key and a secret.

## Getting started with the web UI

1. Create a folder on your Docker host and download the two files you need:

   ```bash
   mkdir lancache-dns-sync && cd lancache-dns-sync
   curl -O https://raw.githubusercontent.com/bonkersGER/lancache-dns-sync/main/compose.yaml
   curl -o .env https://raw.githubusercontent.com/bonkersGER/lancache-dns-sync/main/.env.example
   ```

2. Open `.env` and fill in the address and credentials of your DNS server, the IP address of your LanCache and a password for the web UI.

3. Start the container:

   ```bash
   docker compose up -d
   ```

4. Open `http://<docker-host>:8080` and log in with your `UI_PASSWORD`.

5. Confirm the certificate of your DNS server, see [Certificate](#certificate).

For AdGuard Home or OPNsense, remove the `UNIFI_` lines from `.env` and use the block at the end of the file:

```bash
# opnsense or adguard
DNS_PROVIDER=opnsense
TARGET_HOST=https://192.168.1.1
# OPNsense: API key and API secret. AdGuard Home: user name and password.
TARGET_USER=
TARGET_SECRET=
```

You can also leave these out and choose the DNS server in the settings of the web UI.

The web UI always requires a password. If `UI_PASSWORD` is not set, the container generates a new one on every start and writes it to the log (`docker logs lancache-dns-sync`). After eight failed attempts, logins from that address are blocked for up to five minutes.

Select the services, then click **Create**, **Update** or **Delete**. You always see a preview before anything is written. **Run test** queries the DNS server directly and checks that the LanCache responds.

The web UI starts in the language of your browser. Use **EN** and **DE** at the top to switch; the browser remembers your choice.

To install a newer version later, run `docker compose pull && docker compose up -d` in the same folder. The old image `ghcr.io/bonkersger/unifi-lancachedns` no longer exists. If your `compose.yaml` still uses it, change the name to `ghcr.io/bonkersger/lancache-dns-sync` first. Your settings and data are kept.

## Automatic update

The domain list on GitHub changes from time to time. The web UI container can check it for you and update the services that are already active. Under **Settings**, choose how often it checks: every hour, every 6 or 12 hours, daily or weekly. You can also set `AUTO_UPDATE_HOURS`. It is off by default.

- **Only on changes:** If the list is the same as last time, the tool does not contact your DNS server at all. Otherwise, it writes only the differences. The first check after you turn it on always compares your records with the list.
- **Only active services:** Services you have not set up stay off. Domains that were removed from the list are deleted if this tool created them. Conflicts are left alone and written to the log.
- **No preview:** The records are written right away. A UniFi gateway or OPNsense then restarts its DNS service, so you may want to turn this off during a LAN party.
- **Errors:** If a check fails, the tool tries again after an hour. The web UI shows the last check and the last error.

Without the web UI, run the `update` command from a scheduler such as cron instead.

## Certificate

Your credentials are only sent over HTTPS, and only to a DNS server whose certificate you have confirmed. Gateways usually have a self-signed certificate, so the tool remembers its SHA-256 fingerprint, much like SSH does with known hosts. Otherwise, another device on the network could pose as your DNS server and steal the credentials.

AdGuard Home often runs without HTTPS. You can allow that with `TARGET_ALLOW_HTTP=true` or in the web UI, but then anyone on the network can read the password. Turn on HTTPS in AdGuard Home if you can.

<img src="docs/images/certificate.png" width="720" alt="Dialog showing the certificate fingerprint of the DNS server with a button to confirm it">

- **Web UI:** The fingerprint appears on the first connection. Compare it with the certificate details in your browser, then click **Confirm and connect**.
- **Headless:** Run `fingerprint` to display it, then add the line it prints to your `.env`. Alternatively, `fingerprint --save` stores it in the `/data` volume.

When the DNS server gets a new certificate, the tool stops before sending the credentials. Confirm the new certificate in the web UI, or update `UNIFI_TLS_FINGERPRINT` or `TARGET_TLS_FINGERPRINT` if you set it there. Self-signed certificates expire too, so check the connection in time before a LAN party.

If your DNS server has a certificate from a public authority that matches its host name, set `UNIFI_VERIFY_TLS=true` or `TARGET_VERIFY_TLS=true` instead. No fingerprint is needed then.

## Headless

Confirm the [certificate](#certificate) first. Each command runs once and exits:

```bash
IMAGE=ghcr.io/bonkersger/lancache-dns-sync:latest
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE add --services steam,epicgames
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE add --all --exclude wsus
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE update
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE remove --all
```

If the web UI container is already running, this is shorter and shares its state: `docker exec lancache-dns-sync lancache-dns-sync status`

| Command | Action |
|---|---|
| `services` | list the available services |
| `status` | show the current state on the DNS server |
| `add` | create and correct the records for the selected services |
| `update` | bring services that are already set up in line with the current domain list and IP |
| `remove` | delete the records of the selected services |
| `verify` | check the DNS answers and the LanCache; `--wait 45` waits for new records |
| `probe` | use two test records to check whether the DNS server supports wildcards, then clean up |
| `fingerprint` | show the certificate fingerprint of the DNS server; `--save` confirms and stores it |
| `serve` | start the web UI (default) |

Useful options: `--ip`, `--ttl`, `--dry-run` (preview only), `--json`, `--previous-ip` (a former LanCache IP) and `--force` (overwrite existing A records that this tool does not manage). Run `add --help` to see them all.

| Exit code | Meaning |
|---|---|
| 0 | everything is fine |
| 1 | connecting, writing or checking failed |
| 2 | invalid options or settings |
| 3 | there are conflicts, `status` found differences, or `fingerprint` found an unconfirmed certificate |

## Settings

Command line options take precedence over environment variables, which take precedence over values saved in the web UI.

| Variable | Default | Description |
|---|---|---|
| `DNS_PROVIDER` | `unifi` | `unifi`, `adguard` or `opnsense` |
| `TARGET_HOST` | – | address of the DNS server |
| `TARGET_USER` | – | AdGuard Home user name or OPNsense API key |
| `TARGET_SECRET` | – | AdGuard Home password or OPNsense API secret |
| `TARGET_TLS_FINGERPRINT`, `TARGET_VERIFY_TLS` | –, `false` | like the `UNIFI_` variables below |
| `TARGET_ALLOW_HTTP` | `false` | `true` allows `http://` for AdGuard Home |
| `UNIFI_HOST` | – | address of the gateway, HTTPS only |
| `UNIFI_API_KEY` | – | API key |
| `LANCACHE_IP` | – | IP address of the LanCache |
| `UI_PASSWORD` | random | password for the web UI |
| `SERVICES` | – | services for headless mode, or `all` |
| `EXCLUDE` | – | services that `add` skips when all services are selected |
| `RECORD_TTL` | `60` | TTL of the records in seconds, not used by AdGuard Home |
| `AUTO_UPDATE_HOURS` | `0` | hours between two checks for the [automatic update](#automatic-update), up to 720; `0` turns it off |
| `UNIFI_SITE` | `default` | UniFi site |
| `UNIFI_TLS_FINGERPRINT` | – | confirmed SHA-256 fingerprint of the gateway's certificate |
| `UNIFI_VERIFY_TLS` | `false` | `true` checks the certificate against public authorities and the host name instead of the fingerprint |
| `DNS_SERVER` | `TARGET_HOST` or `UNIFI_HOST` | DNS server used by `verify` and the test in the web UI |
| `UI_PORT` | `8080` | port of the web UI inside the container |
| `CACHE_DOMAINS_REPO`, `CACHE_DOMAINS_BRANCH` | `uklans/cache-domains`, `master` | your own fork of the domain list |

The `UNIFI_` variables only apply to UniFi, so a UniFi key is never sent to another DNS server. The `TARGET_` variables work for all of them and take precedence.

## Good to know

- **Set it up before the LAN party.** A UniFi gateway restarts its DNS service when records are written. In a test with five changes, there were two outages of 0.8 and 2.8 seconds. OPNsense restarts Unbound once at the end, AdGuard Home does not restart. All services together need 137 records, Steam needs only one.
- **Your own records stay untouched.** The tool only changes or deletes A records whose domain is listed in cache-domains or that it created itself, and only if they point to a known LanCache IP. Everything else is reported as a conflict. On OPNsense, it also recognizes its records by the description *Managed by LanCache DNS Sync*.
- **AdGuard Home:** By default, it only answers 20 UDP queries per second for a whole /24 network and drops the rest. That is little for a LAN party, so raise the rate limit in the DNS settings or set it to 0.
- **OPNsense:**
  - A wildcard such as `*.example.com` takes over the whole zone, including `example.com` itself. Other records inside that zone would stop Unbound from starting, so the tool reports them as a conflict instead of writing.
  - Activating the records also activates other Unbound changes you have saved but not applied.
  - Every record is saved individually and adds an entry to the configuration history, which only kept the last 100 in our test. Setting up all services therefore pushes out every older entry. Download a backup before you set up many services.
- **Changing the IP:** With the `/data` volume, the tool remembers the old IP. Without the volume, pass `--previous-ip`.
- **IPv6:** If a domain also has an IPv6 address, clients can bypass the cache. The test in the web UI and `verify` warn about this.
- **Security:** The credentials can manage your DNS server. The web UI sends the password unencrypted over HTTP, so use it from a network without guests if possible.

## Development

Requires Python 3.12 or later.

```bash
git clone https://github.com/bonkersGER/lancache-dns-sync.git
cd lancache-dns-sync
pip install -e ".[dev]"
pytest
python tests/fake_udm.py              # simulated gateway to try things out
python tests/fake_others.py adguard   # the same for AdGuard Home or opnsense
```

GitHub Actions tests every push to `main`, builds the image for amd64 and arm64 and publishes it to ghcr.io. A tag such as `v1.0.0` creates a versioned image.

## License

[MIT](LICENSE). The bundled copy of the domain list comes from [uklans/cache-domains](https://github.com/uklans/cache-domains), also under the [MIT license](src/lancache_dns_sync/snapshot/LICENSE).
