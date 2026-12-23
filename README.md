# LanCache DNS Sync for UniFi

Adds the DNS records for a [LanCache](https://lancache.net/) to a UniFi gateway, such as a UDM Pro, through the official UniFi API. The domains come from [uklans/cache-domains](https://github.com/uklans/cache-domains). You can use it in the browser or headless from the command line.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.png">
  <img src="docs/images/overview.png" alt="Web UI with the list of services, their status and the buttons to create, update and delete records">
</picture>

The web UI is password-protected, available in English and German, and follows the light or dark mode of your system.

## Screenshots

| Login | Preview before writing | Test |
|---|---|---|
| [![Login page asking for the password](docs/images/login.png)](docs/images/login.png) | [![Preview listing the records that will be created](docs/images/preview.png)](docs/images/preview.png) | [![Test result showing which domains point to the LanCache](docs/images/test.png)](docs/images/test.png) |

## Requirements

- UniFi Network **10.1 or later** (tested with 11.1.61 on a UDM Pro)
- A running LanCache with a private IP address. Its `UPSTREAM_DNS` setting must not point to the UniFi gateway, otherwise it ends up querying itself.
- Clients that use the UniFi gateway as their DNS server
- Docker

**Create an API key:** In UniFi Network, go to Settings > Integrations and create a key. This requires the Super Admin role.

## Getting started with the web UI

1. Create a folder on your Docker host and download the two files you need:

   ```bash
   mkdir lancache-dns-sync && cd lancache-dns-sync
   curl -O https://raw.githubusercontent.com/bonkersGER/Unifi-LanCacheDNS/main/compose.yaml
   curl -o .env https://raw.githubusercontent.com/bonkersGER/Unifi-LanCacheDNS/main/.env.example
   ```

2. Open `.env` and fill in the address of your gateway, the API key, the IP address of your LanCache and a password for the web UI.

3. Start the container:

   ```bash
   docker compose up -d
   ```

4. Open `http://<docker-host>:8080` and log in with your `UI_PASSWORD`.

5. Confirm the certificate of your gateway, see [Gateway certificate](#gateway-certificate).

The web UI always requires a password. If `UI_PASSWORD` is not set, the container generates a new one on every start and writes it to the log (`docker logs lancache-dns-sync`). After eight failed attempts, logins from that address are blocked for up to five minutes.

Select the services, then click **Create**, **Update** or **Delete**. You always see a preview before anything is written. **Run test** queries the gateway directly and checks that the LanCache responds.

The web UI starts in the language of your browser. Use **EN** and **DE** at the top to switch; the browser remembers your choice.

To install a newer version later, run `docker compose pull && docker compose up -d` in the same folder.

## Gateway certificate

The API key is only sent over HTTPS, and only to a gateway whose certificate you have confirmed. UniFi gateways usually have a self-signed certificate, so the tool remembers its SHA-256 fingerprint, much like SSH does with known hosts. Otherwise, another device on the network could pose as the gateway and steal the API key.

<img src="docs/images/certificate.png" width="720" alt="Dialog showing the certificate fingerprint of the gateway with a button to confirm it">

- **Web UI:** The fingerprint appears on the first connection. Compare it with the certificate details in your browser, then click **Confirm and connect**.
- **Headless:** Run `fingerprint` to display it, then add the line it prints to your `.env`. Alternatively, `fingerprint --save` stores it in the `/data` volume.

When the gateway gets a new certificate, the tool stops before sending the API key. Confirm the new certificate in the web UI, or update `UNIFI_TLS_FINGERPRINT` if you set it there. Self-signed certificates expire too, so check the connection in time before a LAN party.

If your gateway has a certificate from a public authority that matches its host name, set `UNIFI_VERIFY_TLS=true` instead. No fingerprint is needed then.

## Headless

Confirm the [gateway certificate](#gateway-certificate) first. Each command runs once and exits:

```bash
IMAGE=ghcr.io/bonkersger/unifi-lancachedns:latest
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE add --services steam,epicgames
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE add --all --exclude wsus
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE update
docker run --rm --env-file .env -v lancache-dns-sync:/data $IMAGE remove --all
```

If the web UI container is already running, this is shorter and shares its state: `docker exec lancache-dns-sync lancache-dns-sync status`

| Command | Action |
|---|---|
| `services` | list the available services |
| `status` | show the current state on the gateway |
| `add` | create and correct the records for the selected services |
| `update` | bring services that are already set up in line with the current domain list and IP |
| `remove` | delete the records of the selected services |
| `verify` | check the DNS answers and the LanCache; `--wait 45` waits for new records |
| `probe` | use two test records to check whether the gateway supports wildcards, then clean up |
| `fingerprint` | show the certificate fingerprint of the gateway; `--save` confirms and stores it |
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
| `UNIFI_HOST` | – | address of the gateway, HTTPS only |
| `UNIFI_API_KEY` | – | API key |
| `LANCACHE_IP` | – | IP address of the LanCache |
| `UI_PASSWORD` | random | password for the web UI |
| `SERVICES` | – | services for headless mode, or `all` |
| `EXCLUDE` | – | services that `add` skips when all services are selected |
| `RECORD_TTL` | `60` | TTL of the records in seconds |
| `UNIFI_SITE` | `default` | UniFi site |
| `UNIFI_TLS_FINGERPRINT` | – | confirmed SHA-256 fingerprint of the gateway's certificate |
| `UNIFI_VERIFY_TLS` | `false` | `true` checks the certificate against public authorities and the host name instead of the fingerprint |
| `DNS_SERVER` | gateway | DNS server used by `verify` and the test in the web UI |
| `UI_PORT` | `8080` | port of the web UI inside the container |
| `CACHE_DOMAINS_REPO`, `CACHE_DOMAINS_BRANCH` | `uklans/cache-domains`, `master` | your own fork of the domain list |

## Good to know

- **Set it up before the LAN party.** The gateway restarts its DNS service when records are written. In a test with five changes, there were two outages of 0.8 and 2.8 seconds. All services together need 137 records, Steam needs only one.
- **Your own records stay untouched.** The tool only changes or deletes A records whose domain is listed in cache-domains or that it created itself, and only if they point to a known LanCache IP. Everything else is reported as a conflict.
- **Changing the IP:** With the `/data` volume, the tool remembers the old IP. Without the volume, pass `--previous-ip`.
- **IPv6:** If a domain also has an IPv6 address, clients can bypass the cache. The test in the web UI and `verify` warn about this.
- **Security:** The API key can manage your gateway. The web UI sends the password unencrypted over HTTP, so use it from a network without guests if possible.

## Development

Requires Python 3.12 or later.

```bash
git clone https://github.com/bonkersGER/Unifi-LanCacheDNS.git
cd Unifi-LanCacheDNS
pip install -e ".[dev]"
pytest
python tests/fake_udm.py   # simulated gateway to try things out
```

GitHub Actions tests every push to `main`, builds the image for amd64 and arm64 and publishes it to ghcr.io. A tag such as `v1.0.0` creates a versioned image.

## License

[MIT](LICENSE). The bundled copy of the domain list comes from [uklans/cache-domains](https://github.com/uklans/cache-domains), also under the [MIT license](src/lancache_dns_sync/snapshot/LICENSE).
