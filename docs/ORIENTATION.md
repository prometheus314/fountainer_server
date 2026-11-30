# Orientation

## Directory layout

```
run_server.py               entry point: reads ENV, builds TLS context, starts FountainAppServer
server/                     application layer
  app.py                    FountainAppServer: protocol + OTA + telemetry shadow + control API + pollers
  web.py                    AdminWeb (aiohttp): login, pages, /api/*
  static/                   index.html (dashboard), login.html, datapoints_meta.json (display metadata)
  ota.py                    FirmwareStore: scan images, version, checksums
  http_firmware.py          FirmwareHTTPServer: serves the *.bin files
fountain_proto/             reusable protocol framework
  server.py                 FountainServer: WS endpoint /ws, bearer, watchdog, callbacks
  session.py                DeviceSession: handshake, signing/verification, RPC correlation
  auth.py                   HMAC-SHA256, canonical body
  envelope.py               builds wire messages
  _messages.py              message dataclasses and metadata (generated, partly extended)
  catalog.py                datapoint catalog
  devices.py                DeviceRegistry (devices.json)
  script_transfer.py        chunking/CRC for device scripts
esp_client_simulator.py     device simulator (tests, manual use)
local_maintenance_client.py maintenance client for a device's local WSS server
tests/                      pytest (tests/robustness/: robustness tests)
FIRMWARE_UPDATES/           OTA images
DEVICE_LOGS/                pulled device logs (git-ignored)
docs/                       documentation, architecture/workspace.dsl (diagrams)
build.sh, start.sh, stop.sh build+tests, start/stop the Docker stack
Dockerfile, docker-compose.yml
```

## Entry points

- Server: `run_server.py` → `server.FountainAppServer.run_forever()`
- Protocol callbacks: `FountainAppServer.__init__` registers `_on_*` handlers
  via `FountainServer.on(...)`
- Admin routes: `AdminWeb._build()` in `server/web.py`
- Tests: `bash build.sh`

## Typical changes

### New message

1. Add type and fields in `fountain_proto/_messages.py` (`MsgType`,
   dataclass, `META` with wire version and signature requirement).
2. Outgoing (s2c): method in `DeviceSession` (`send`/`request`), pass it
   through in `FountainServer` and `FountainAppServer` if needed.
3. Incoming (c2s): register a handler `_on_<name>` in `server/app.py`.
4. Extend the simulator (`esp_client_simulator.py`) and write a test.
5. Align the counterpart in the firmware (the golden vector stays unchanged).

### New admin endpoint

1. Handler `api_<name>` in `server/web.py`, control calls via `self._invoke(...)`
   (returns 409/504/422/500 uniformly).
2. Add the route in `AdminWeb._build()` (login protection applies automatically to `/api/*`).
3. Button/call in `server/static/index.html`.
4. Test in `tests/test_web_endpoints.py` or similar.

### New datapoint

`fountain_proto/catalog.py` (type, access, limits) and, for display,
`server/static/datapoints_meta.json`.

### Configuration option

Read it in `run_server.py` (ENV), default in `.env.example`, pass it through
in `docker-compose.yml` if needed, table in [INSTALL.md](INSTALL.md).
