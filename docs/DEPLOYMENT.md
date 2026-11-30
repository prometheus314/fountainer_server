# Deployment

## Running with Docker Compose

```bash
cp .env.example .env        # set TLS_KEY_PASSWORD, FOUNTAIN_PUBLIC_HOST, admin password
docker compose up -d --build
docker logs -f fountain_server
docker compose down         # stop
```

Alternatively, `bash start.sh` first checks the PKI, `devices.json`, `.env` and
the host address, starts (or restarts) the stack and tests admin web and
firmware download; `bash stop.sh` shuts the stack down. Adapt the device
address stored in `start.sh` (`DEVICE_EXPECTED_IP`) and the
`FOUNTAIN_PUBLIC_HOST` default in `docker-compose.yml` to your own
environment.

## Ports

| Port | Protocol | Service |
|------|----------|---------|
| 8443 | WSS (mTLS + HMAC), path `/ws` | Device server |
| 8080 | HTTPS (mTLS) | Firmware download for OTA |
| 8010 | HTTP | Admin web UI (run only on an internal network or behind a reverse proxy with TLS) |

## Volumes

| Host | Container | Content |
|------|-----------|---------|
| `./FIRMWARE_UPDATES` | `/app/FIRMWARE_UPDATES` (rw) | OTA images |
| `./DEVICE_LOGS` | `/app/DEVICE_LOGS` (rw) | pulled device logs (`<device_id>/<boot_id>.jsonl`) |
| `./devices.json` | `/app/devices.json` (ro) | device registry |
| `../DO_NOT_COMMIT/CA` | `/ca` (ro) | PKI (server certificate, root CA) |

Without the PKI mount and the `TLS_*` variables the server runs in plaintext;
real devices then fail at the handshake (server log: `HTTP 400 Bad Request`).

## Firmware updates (OTA)

Copy images as `*.bin` to `FIRMWARE_UPDATES/`; the version is part of the
file name (details: [FIRMWARE_UPDATES/README.md](../FIRMWARE_UPDATES/README.md)).
On `ota_check` the server offers the newest image if it is newer than the
device version; the check data (`size`, `crc32`, `sha256`) is sent to the
device signed, the URL is `https://<FOUNTAIN_PUBLIC_HOST>:<FOUNTAIN_PUBLIC_PORT>/<file>.bin`.
The directory is rescanned on every request, no restart is needed.
Devices with `"ota_hold": true` in `devices.json` receive no offer.

## Admin UI

`http://<server-host>:8010/` – log in with `FOUNTAIN_ADMIN_USER`/`FOUNTAIN_ADMIN_PASSWORD`.
Shows status, telemetry, pressure history, logs and OTA status per device and
triggers the protocol RPCs (overview: [PROTOCOL.md](PROTOCOL.md)). `/health` is
reachable without login and is suitable for monitoring.

## Adding devices

Add an entry to `devices.json` (format: [INSTALL.md](INSTALL.md)) and restart
the server (`bash start.sh` or `docker compose restart`), since the registry
is only read at startup.

## Update procedure

```bash
git pull
bash build.sh --no-docker     # tests must be green
docker compose up -d --build  # new image, container is replaced
docker logs -f fountain_server
```

Device logs, firmware images and the registry live in volumes and are kept.
The devices reconnect on their own after the restart.
