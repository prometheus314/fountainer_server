# Fountain v2.2 — Linux-Server

Serverseitige Umsetzung des **WebSocket-Protokolls v2.2** (Fountain) auf Basis des
Frameworks `serverside_protocol` (hier eingebunden als Paket `fountain_proto/`).
Der Server terminiert den WebSocket-Handshake, handelt die HMAC-Authentisierung
(scope=`control`) aus, verifiziert/signiert Nachrichten und implementiert die im
Protokoll beschriebenen RPCs sowie **OTA-Firmware-Updates**.

> Quelle der Spezifikation: `../llm_base/protocol_fountain_wlan_v1/WEBSOCKET-PROTOCOL-v2_2-Auth-Addendum.md`
> und der MAC-/Auth-Vertrag `../llm_base/fountain_proto_schema/AUTH-CONTRACT.md`.

## Architektur

```
run_server.py                Einstiegspunkt (liest ENV, startet alles)
server/
  app.py        FountainAppServer  – verdrahtet Protokoll + OTA + Telemetrie + Steuer-API
  web.py        AdminWeb            – Admin-Weboberflaeche (Login + RPC-Buttons), aiohttp
  static/       index.html / login.html – Dashboard & Login
  ota.py        FirmwareStore       – scannt FIRMWARE_UPDATES, size/crc32/sha256, Versionswahl
  http_firmware.py  FirmwareHTTPServer – liefert die *.bin per HTTP (OTA-Download)
fountain_proto/             eingebundenes Framework (Envelope, Auth, Session, Server, Katalog)
devices.json                Geräte-Registry: device_id -> Bearer-Token + Auth-Keys (kid)
FIRMWARE_UPDATES/           OTA-Images (*.bin)  ← NEU
esp_client_simulator.py     echter v2.2-Geräte-Simulator (für Tests/manuell)
tests/                      pytest: goldener Vektor, Integration, OTA end-to-end
```

Der einzige Eingriff in das Framework ist ein additiver Hook `on_ota_check`
(analog zum vorhandenen `on_connect`), damit die Anwendung den Session-Proof
(`ota_check`) mit `ota_available` **oder** `ota_none` beantworten kann.

## Implementierte RPCs / Nachrichten

| Richtung | Nachricht | Auth | Umsetzung |
|----------|-----------|------|-----------|
| Handshake | `hello` / `hello_ack` | – | Aushandlung (Protokoll + HMAC-Scope + Nonces), Bearer-Prüfung beim Upgrade |
| c2s | `ota_check` (Session-Proof) | signiert | Verifikation; Antwort `ota_available`/`ota_none` |
| s2c | `ota_available` | **signiert** | server-attestierte `size`/`crc32`/`sha256` + URL |
| s2c | `ota_none` | – | kein Update |
| s2c | `command` | **signiert** | `command()` → wartet auf `command_result` |
| c2s | `command_result` | – | Antwortkorrelation (in_reply_to) |
| s2c | `dp_write` | **signiert** | `dp_write()` → wartet auf `dp_write_result` |
| c2s | `dp_write_result` | – | Antwortkorrelation |
| s2c | `dp_read` | – | `dp_read()` → wartet auf `dp_report` |
| c2s | `dp_report` | – | Telemetrie (zyklisch / on-change / Antwort) |
| c2s | `heartbeat` | – | Liveness, im Geräte-Schatten gespeichert |
| c2s | `device_alert` | – | unaufgeforderter Alert |
| c2s | `ota_status` | – | OTA-Fortschritt/Ergebnis |
| s2c | `ota_cancel` | **signiert** | (vom Server sendbar) |

Authentisierung folgt bytegenau `AUTH-CONTRACT.md`; der **goldene Testvektor** wird
in `tests/test_auth_golden.py` reproduziert und garantiert Interoperabilität mit der
ESP32-Seite (`esp_firmware`).

## Schnellstart

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

# Server starten (Klartext-WS auf :8443, Web-UI auf :8010, Firmware-HTTP auf :8080)
python run_server.py
```

In einem zweiten Terminal den Geräte-Simulator starten:

```bash
python esp_client_simulator.py --uri ws://127.0.0.1:8443/ws
```

### Admin-Weboberflaeche (Buttons für die RPCs)

Nach dem Start unter **http://localhost:8010** erreichbar (Login: `admin` / `admin`,
über `FOUNTAIN_ADMIN_USER`/`FOUNTAIN_ADMIN_PASSWORD` änderbar). Pro verbundenem
Gerät gibt es anklickbare Buttons, die genau die Protokoll-RPCs auslösen:

| Button | RPC (s2c) | Wirkung |
|--------|-----------|---------|
| Einschalten / Ausschalten / Automatik / Manuell | `command` (signiert) | `set_state` + `target_state` = `On` / `Off` / `Auto` / `Manual` |
| Neustart | `command` (signiert) | `restart` |
| Einschalten für Dauer (×30 s) | `command` (signiert) | `turn_on_duration` + `duration_steps` |
| Snapshot lesen | `dp_read` | fordert `dp_report` an, zeigt die Datenpunkte |
| dp_write (Feld + Wert) | `dp_write` (signiert) | schreibt einen Konfig-Datenpunkt, zeigt `readback` |
| ota_cancel | `ota_cancel` (signiert) | bricht ein laufendes OTA ab |

Die Seite zeigt außerdem online/authentisiert-Status, letzte Telemetrie
(`dp_report`/`heartbeat`), `ota_status`, Alerts und die Firmware in `FIRMWARE_UPDATES`
(Auto-Refresh alle 3 s). Alle Steuer-Aufrufe laufen über die signierte (scope=control)
Server→Gerät-Strecke; Antworten (`command_result`/`dp_write_result`) werden angezeigt.

### OTA testen

```bash
# Ein neueres Image bereitstellen (Version steckt im Dateinamen):
cp meine_firmware.bin FIRMWARE_UPDATES/fountain-2.1.0.bin

# Simulator mit älterer Version -> lädt, prüft size/crc32/sha256, meldet 'applied':
python esp_client_simulator.py --uri ws://127.0.0.1:8443/ws --fw 1.0.0 --save-dir /tmp/dl
```

### Per Docker

```bash
cp .env.example .env        # FOUNTAIN_PUBLIC_HOST auf die erreichbare Server-IP setzen!
docker compose up --build
# WS: :8443, Web-UI: :8010, Firmware-HTTP: :8080, Images aus ./FIRMWARE_UPDATES
```

## Tests

```bash
pip install -r requirements.txt
python -m pytest tests/ -q
```

Deckt ab: goldener Auth-Vektor + Sign/Verify/Tamper + Anti-Replay; vollständiger
Handshake mit signiertem `command`/`dp_write` und `dp_read`/`dp_report`; abgewiesener
Bearer-Token; **OTA end-to-end** (Angebot → HTTP-Download → Hash-Prüfung → `applied`)
sowie „kein Update bei gleicher Version".

## Geräte-Registry (`devices.json`)

```json
{
  "esp32-a1b2c3d4e5f6": {
    "serial": "000001C0C01FA82A",
    "bearer_token": "testbed-bearer-token-rotate-me",
    "auth_keys": { "1": "000102…1e1f" }
  }
}
```

`bearer_token` schützt den WebSocket-Upgrade; die 32-Byte-`auth_keys` (pro `kid`)
tragen die HMAC-Nachrichtenauthentisierung. Beide pro Gerät vergeben; Rotation über
zusätzliche `kid`s.

## TLS (Produktion)

`TLS_CERT`/`TLS_KEY` setzen → der WebSocket-Server spricht `wss://`. Den
Firmware-HTTP-Endpunkt in Produktion hinter einen TLS-Reverse-Proxy stellen; die
Authentizität der OTA-Metadaten ist durch das **signierte `ota_available`**
ohnehin gesichert (Addendum Abschnitt H).

## Kompatibilität

Dieses Repo enthält jetzt nur noch den v2.2-Server, der mit der aktuellen
ESP32-Firmware kompatibel ist. Erwarteter Geräte-Endpunkt ist
`ws://<server>:8443/ws` mit `hello`/`hello_ack`/`ota_check` und HMAC-Auth.
Die Admin-Weboberfläche läuft separat auf `http://<server>:8010/`.

## License

This project is proprietary and not open source.

Copyright (c) 2026  Melowsyne Unipessoal Lda. All rights reserved.
No use, copying, modification, distribution, or sublicensing is permitted
without prior written permission.
