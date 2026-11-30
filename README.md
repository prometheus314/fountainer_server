# Fountainer Server

> AI-assisted project: code, tests and documentation were developed with the help of AI tools.

[![CI](https://github.com/prometheus314/fountainer_server/actions/workflows/ci.yml/badge.svg)](https://github.com/prometheus314/fountainer_server/actions/workflows/ci.yml)

Server-side implementation of the Fountainer WebSocket protocol v2.2 in Python
(websockets 12 + aiohttp). The server accepts the connections of the
Fountainer devices (WSS with mTLS and HMAC-signed messages), collects
telemetry, device logs and pressure history, distributes firmware updates (OTA)
and provides an admin web UI for control.

## Architecture

![System context](docs/architecture/images/SystemContext.svg)

*Figure 1 – System context: administrators operate the Fountainer server through the admin web UI, the devices connect via WSS (mTLS + HMAC) and download firmware via HTTPS; service technicians use the maintenance client to access a device's local WSS server directly.*

![Container](docs/architecture/images/Container.svg)

*Figure 2 – Containers: the device server (WSS :8443), firmware server (HTTPS :8080) and admin web (HTTP :8010) run in one process inside the Docker container; the cylinders are the file stores devices.json, DEVICE_LOGS and FIRMWARE_UPDATES.*

![Components](docs/architecture/images/Components.svg)

*Figure 3 – Components of the device server: the application layer `server.app` uses the protocol framework `fountain_proto` (server, session, auth, envelope, devices, catalog, script_transfer); admin web and firmware server attach to `server.app`.*

The diagrams are generated from [`docs/architecture/workspace.dsl`](docs/architecture/workspace.dsl)
(Structurizr DSL); re-render with the Structurizr CLI (`export -f mermaid`) and
then Mermaid → SVG, e.g. with `@mermaid-js/mermaid-cli`.

## Quick start

Requirements: Python ≥ 3.12, optionally Docker with the Compose plugin.

```bash
python3 -m venv ~/.venvs/fountainer && . ~/.venvs/fountainer/bin/activate
pip install -r requirements.txt
python run_server.py                       # plaintext WS :8443, admin web :8010, firmware HTTP :8080
python esp_client_simulator.py --uri ws://127.0.0.1:8443/ws   # second terminal: device simulator
bash build.sh --no-docker                  # venv + all tests (without --no-docker also the Docker image)
```

The server reads the devices from `devices.json` (git-ignored; template
`devices.example.json`, format and simulator entry:
[docs/INSTALL.md](docs/INSTALL.md), [docs/TESTS.md](docs/TESTS.md)). Operation
with TLS/mTLS via Docker: see [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Documentation

- [docs/INSTALL.md](docs/INSTALL.md) – requirements, installation, certificates, configuration, `devices.json`
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) – Docker Compose operation, ports, volumes, OTA, admin UI, updates
- [docs/TESTS.md](docs/TESTS.md) – test types, how to run them, simulator, maintenance client
- [docs/ORIENTATION.md](docs/ORIENTATION.md) – directory layout, modules, typical changes
- [docs/PROTOCOL.md](docs/PROTOCOL.md) – implemented messages and admin buttons
- [FIRMWARE_UPDATES/README.md](FIRMWARE_UPDATES/README.md) – where the OTA images go
- [tests/robustness/FINDINGS.md](tests/robustness/FINDINGS.md) – findings of the robustness tests

## License

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). The software
is provided without warranty; "Melowsyne" and "Fountainer" are names of
Melowsyne Unipessoal Lda, for which the license grants no trademark rights.
