# Installation

## Requirements

- Linux host with Python ≥ 3.12 (the Docker image uses `python:3.12-slim`)
- For container operation: Docker with the Compose plugin (`docker compose`)
- For TLS/mTLS: your own PKI (root CA, server certificate, device certificates)

## Dependencies

`requirements.txt`: `websockets==12.0` (pinned, the framework uses the legacy
server API of version 12), `aiohttp` (admin web), `pytest` and
`pytest-timeout` (tests only). HMAC and firmware HTTP use only the standard
library.

## Python environment (venv)

Create the venv outside the repo (e.g. if the repo is on a `noexec`
file system):

```bash
python3 -m venv ~/.venvs/fountainer
~/.venvs/fountainer/bin/pip install -r requirements.txt
~/.venvs/fountainer/bin/python run_server.py
```

`bash build.sh` handles venv and tests automatically (see [TESTS.md](TESTS.md)).

## Docker image

```bash
docker build -t fountainer_server .
```

`.dockerignore` keeps runtime data (`devices.json`, `DEVICE_LOGS/`,
`FIRMWARE_UPDATES/*.bin`, `.env`, admin sessions) out of the image; it is
mounted as volumes (see [DEPLOYMENT.md](DEPLOYMENT.md)).

## Certificates (PKI)

Without `TLS_CERT`/`TLS_KEY` the server speaks plaintext (`ws://`, `http://`) –
for local development only. Real devices require TLS with a client certificate
(mTLS). `docker-compose.yml` expects the PKI under `../DO_NOT_COMMIT/CA`
(next to the repo, never commit it) with this layout:

```
<pki>/root/certs/ca.crt.pem      root CA (verifies the devices' client certificates)
<pki>/server/server.crt.pem      server certificate (SAN = IP/DNS the device connects to)
<pki>/server/server.key.pem      private key (passphrase in TLS_KEY_PASSWORD)
<pki>/esp32/esp32.crt.pem        device certificate (simulator, mTLS test)
<pki>/esp32/esp32.key.plain.pem  matching key without passphrase
<pki>/clients/service-tool-01.*  client certificate of the maintenance client
```

The server certificate must contain the address under which the devices reach
the server (e.g. `192.0.2.10` or `<server-host>`).

## Configuration (environment variables)

`run_server.py` reads its configuration from the environment; the template is
`.env.example` (copy it to `.env`, `.env` is git-ignored).

| Variable | Default | Meaning |
|----------|---------|---------|
| `FOUNTAIN_WS_HOST` / `FOUNTAIN_WS_PORT` | `0.0.0.0` / `8443` | WebSocket server (path `/ws`) |
| `FOUNTAIN_HTTP_HOST` / `FOUNTAIN_HTTP_PORT` | `0.0.0.0` / `8080` | Firmware download |
| `FOUNTAIN_PUBLIC_HOST` / `FOUNTAIN_PUBLIC_PORT` | `127.0.0.1` / HTTP port | Address in the OTA URLs (reachable from the device) |
| `FOUNTAIN_DEVICES` | `./devices.json` | Device registry |
| `FOUNTAIN_FIRMWARE_DIR` | `./FIRMWARE_UPDATES` | OTA images |
| `FOUNTAIN_OTA_MANDATORY` | `0` | `1` → `ota_available.mandatory=true` |
| `FOUNTAIN_WEB_ENABLED` | `1` | Admin web on/off |
| `FOUNTAIN_WEB_HOST` / `FOUNTAIN_WEB_PORT` | `0.0.0.0` / `8010` | Admin web |
| `FOUNTAIN_ADMIN_USER` / `FOUNTAIN_ADMIN_PASSWORD` | `admin` / `admin` | Admin web login (be sure to change it) |
| `FOUNTAIN_LOG` | `INFO` | Log level |
| `FOUNTAIN_HEARTBEAT_TIMEOUT_MS` | `20000` | Offline watchdog in normal operation |
| `FOUNTAIN_HEARTBEAT_TIMEOUT_SLOW_MS` | `150000` | Offline watchdog in power-save/POOR-link mode |
| `FOUNTAIN_HIST_MAX_SAMPLES` | `3600` | Chart samples per device kept in memory |
| `FOUNTAIN_SESSION_FILE` | `.admin_sessions.json` | Persistent admin sessions |
| `FOUNTAIN_WIRELOG` | – | Path: record all WS messages as JSONL (debug) |
| `TLS_CERT` / `TLS_KEY` | – | Server certificate/key (enables `wss://` and `https://`) |
| `TLS_KEY_PASSWORD` | – | Passphrase of the server key |
| `TLS_CLIENT_CA` | – | CA for client certificates; set → mTLS enforced |

`docker-compose.yml` passes only the variables listed there into the
container.

## Device registry (`devices.json`)

Only read at startup. Per device one bearer token (protects the WebSocket
upgrade) and a 32-byte HMAC key per `kid` (rotation via additional `kid`s).
The `device_id` follows the scheme `esp32-<wifi-sta-mac>`.
Example (placeholders, no real keys):

```json
{
  "esp32-XXXXXXXXXXXX": {
    "serial": "0000000000000001",
    "bearer_token": "<random-token>",
    "auth_keys": { "1": "<64 hex characters = 32 bytes>" },
    "ota_hold": false
  }
}
```

`ota_hold: true` blocks OTA offers for this device. Generate keys e.g. with
`python3 -c "import secrets; print(secrets.token_hex(32))"`; the same values
must be provisioned in the device. `devices.json` contains secrets, is git-ignored and does
not belong in a repository. Start from the template:
`cp devices.example.json devices.json` (the first entry is the testbed identity
of the simulator with publicly known dummy values — remove it in production).
