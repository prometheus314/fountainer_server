# Fountain v2.2 — Linux-Server

Serverseitige Umsetzung des **WebSocket-Protokolls v2.2** (Fountain) auf Basis des
Frameworks `serverside_protocol` (hier eingebunden als Paket `fountain_proto/`).
Der Server terminiert den WebSocket-Handshake, handelt die HMAC-Authentisierung
(scope=`control`) aus, verifiziert/signiert Nachrichten und implementiert die im
Protokoll beschriebenen RPCs sowie **OTA-Firmware-Updates**.

> Die Gegenstelle (ESP32-S3-Firmware) liegt im Schwester-Repo `../fountainer_firmware`;
> der goldene Auth-Testvektor in `tests/test_auth_golden.py` sichert die
> byteweise Interoperabilität beider Seiten.

## Architektur

```
start.sh / stop.sh          Stack per Docker starten/neustarten bzw. sauber beenden
run_server.py                Einstiegspunkt (liest ENV, startet alles)
server/
  app.py        FountainAppServer  – verdrahtet Protokoll + OTA + Telemetrie + Steuer-API
  web.py        AdminWeb            – Admin-Weboberflaeche (Login + RPC-Buttons), aiohttp
  static/       index.html / login.html – Dashboard & Login
  ota.py        FirmwareStore       – scannt FIRMWARE_UPDATES, size/crc32/sha256, Versionswahl
  http_firmware.py  FirmwareHTTPServer – liefert die *.bin per HTTP (OTA-Download)
fountain_proto/             eingebundenes Framework (Envelope, Auth, Session, Server, Katalog)
devices.json                Geräte-Registry: device_id -> Bearer-Token + Auth-Keys (kid)
FIRMWARE_UPDATES/           OTA-Images (*.bin)
DEVICE_LOGS/                per Log-Poller gezogene Gerätelogs (JSONL, pro boot_id)
esp_client_simulator.py     echter v2.2-Geräte-Simulator (für Tests/manuell)
local_maintenance_client.py Wartungszugang zum lokalen WSS-Server der Firmware
                            (Port 4443, mTLS): --read/--full/--write/--command/--history,
                            --script-put DATEI [--activate] / --script-get [DATEI] / --script-command N,
                            --log-read [SEQ] [--script-log] (Gerätelog, nur Scripting-Records)
tests/                      pytest: goldener Vektor, Integration, OTA, Log-Pull, Historie
../DO_NOT_COMMIT/CA/        Testbed-PKI (Root-CA, Server-/Geräte-Zertifikate) — nicht im Repo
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
| s2c | `command` = `script_put` / `script_get` | **signiert** | `script_put()` / `script_get()` — Geräte-Script in Base64-Chunks (384 B) hoch-/herunterladen, Speichern/Aktivieren über `Script_Command` (`script_command()`); Helfer `fountain_proto/script_transfer.py` |
| c2s | `command_result` | – | Antwortkorrelation (in_reply_to) |
| s2c | `dp_write` | **signiert** | `dp_write()` → wartet auf `dp_write_result` |
| c2s | `dp_write_result` | – | Antwortkorrelation |
| s2c | `dp_read` | – | `dp_read()` → wartet auf `dp_report` |
| c2s | `dp_report` | – | Telemetrie (zyklisch / on-change / Antwort) |
| c2s | `heartbeat` | – | Liveness, im Geräte-Schatten gespeichert |
| c2s | `device_alert` | – | unaufgeforderter Alert |
| c2s | `ota_status` | – | OTA-Fortschritt/Ergebnis |
| s2c | `ota_cancel` | **signiert** | (vom Server sendbar) |
| s2c | `log_read` / `log_read_prev` / `log_ack_prev` | **signiert** | strukturiertes Gerätelog ziehen (aktueller/vorheriger Boot) |
| c2s | `log_batch` / `log_ack_result` | – | Log-Records + Bookkeeping (boot_id, Seq-Fenster, Drops) |
| s2c | `history_read` | **signiert** | 1-Hz-Druck-Historie des Geräts ziehen (`since_seq`-Cursor) |
| c2s | `history_batch` | – | Samples `[seq, ts_ms, mbar, status]` + Ring-Metadaten |

Authentisierung folgt bytegenau `AUTH-CONTRACT.md`; der **goldene Testvektor** wird
in `tests/test_auth_golden.py` reproduziert und garantiert Interoperabilität mit der
ESP32-Seite (`esp_firmware`).

## Server-Pull: Gerätelog & Druck-Historie

Pro verbundenem Gerät starten zwei Poller-Tasks:

* **Log-Poller** (`_poll_logs`): zieht das strukturierte Gerätelog inkrementell
  per `log_read` (2 s-Takt in der ersten Minute, danach 60 s), speichert die
  Records als JSONL unter `DEVICE_LOGS/<device_id>/<boot_id>.jsonl` und in den
  UI-Schatten. Nach einem Crash/Watchdog-Reboot wird das Log des vorherigen
  Boots per `log_read_prev`/`log_ack_prev` geborgen. Die Firmware speichert
  **alle Loglevel** (auch DEBUG/TRACE); gefiltert wird beim Abruf (`min_level`).
* **Historie-Poller** (`_poll_history`): zieht die 1-Hz-Druck-Historie sofort
  nach Connect und dann alle 30 s (Geräte-Ring: 100 Samples ≈ 100 s Horizont).
  Der `since_seq`-Cursor liegt im Device-State und überlebt Reconnects; ein
  boot_id-Wechsel setzt ihn zurück. Samples werden per seq dedupliziert, von
  mbar in bar umgerechnet, über einen Wanduhr-Anker (`t = jetzt − (now_ms −
  ts_ms)`) auf Serverzeit gemappt und **nach t einsortiert in die
  Chart-Historie nachgetragen** — die Grafik füllt Verbindungslücken bis
  ~100 s lückenlos auf. Es werden alle Samples geplottet (auch mit
  Sensorfehler-Status), damit jedes Gerät dieselbe durchgehende Kurve zeigt;
  der Status bleibt am Sample erhalten. Das Web-UI pollt `/api/history`
  mit dem Insertion-ID-Filter `?since_i=`, sodass auch nachgetragene ältere
  Samples ankommen. Alte Firmware ohne `history_read` ignoriert die Anfrage —
  der Poller endet dann per Timeout (abwärtskompatibel).

## Schnellstart (Produktiv-/Testbed-Betrieb, Docker + mTLS)

```bash
bash start.sh   # baut das Image, startet den Container, prüft alle Endpunkte
                # und wartet, bis sich der Fountainer verbunden hat.
bash stop.sh    # beendet Container + Netz sauber (danach kein Autostart mehr)
```

`start.sh` ist idempotent: läuft der Stack schon, wird er neu gestartet.
Voraussetzungen (werden vom Script geprüft): Testbed-PKI unter
`../DO_NOT_COMMIT/CA`, `.env` mit `TLS_KEY_PASSWORD`, und der Host braucht die
IP **192.168.1.12** — auf genau diese Adresse ist der ESP32 provisioniert
(`SERVER_HOST` in der Firmware, SAN im Server-Zertifikat).

## Entwicklung ohne Docker (Klartext-WS, nur lokal)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt

# Server starten (Klartext-WS auf :8443, Web-UI auf :8010, Firmware-HTTP auf :8080)
python run_server.py
```

In einem zweiten Terminal den Geräte-Simulator starten:

```bash
# Klartext (lokaler Dev-Server):
python esp_client_simulator.py --uri ws://127.0.0.1:8443/ws

# Gegen den Docker-Stack (wss:// + mTLS wie das echte Gerät):
CA=../DO_NOT_COMMIT/CA
python esp_client_simulator.py --uri wss://127.0.0.1:8443/ws \
  --ca $CA/root/certs/ca.crt.pem \
  --cert $CA/esp32/esp32.crt.pem --key $CA/esp32/esp32.key.plain.pem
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
| Seite **Script**: Upload & save / Upload & activate | `command` `script_put` ×n + `dp_write` `Script_Command` 1 (/2) | JavaScript aus Textarea oder Datei (max 16384 B; 4096 B ohne Script-Partition) in Chunks zum Gerät, speichern bzw. aktivieren; zeigt `Script_State/_Size/_CRC/_Error`, Ticks |
| Seite **Script**: Download / Activate / Stop / Reset | `command` `script_get` ×n · `dp_write` `Script_Command` 2 / 4 / 3 | gespeichertes Script zurückholen bzw. Engine steuern |
| Seite **Script**: Script-Log | `log_read` (Log-Poller) | Scripting-Records des Gerätelogs (Modul `script`, Ereignisse 1000–1008: saved/activated/stopped/error/fault und die `log()`-Zeilen des Scripts) als eigener Feed, `FAIL`-Zeilen rot — Ergebnisse eines gerätegetriebenen Tests wie `pump_scenarios.js`; `/api/devices` liefert sie als `script_logs` (letzte 100) |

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

### Per Docker (manuell, statt start.sh)

```bash
cp .env.example .env        # TLS_KEY_PASSWORD pruefen; PUBLIC_HOST ggf. anpassen
docker compose up --build -d
# WSS: :8443, Web-UI: :8010, Firmware-HTTPS: :8080, Images aus ./FIRMWARE_UPDATES
```

Die TLS-/mTLS-Konfiguration (PKI-Mount `../DO_NOT_COMMIT/CA` → `/ca` und die
`TLS_*`-Variablen) steckt bereits in `docker-compose.yml`.

## Tests

```bash
./build.sh                 # venv (websockets 12) + ALLE Tests + Docker-Image
./build.sh --no-docker     # nur venv + Tests
./build.sh -k S7           # pytest-Ausdruck durchreichen
```

`build.sh` legt die Umgebung ausserhalb des Repos an
(`${FOUNTAINER_BUILD_DIR:-~/.cache/fountainer_build}/server_venv`) und fuehrt
bei jedem Build `tests/` komplett aus. Manuell: `python -m pytest tests/ -q`.

`tests/` deckt ab: goldener Auth-Vektor + Sign/Verify/Tamper + Anti-Replay; vollständiger
Handshake mit signiertem `command`/`dp_write` und `dp_read`/`dp_report`; abgewiesener
Bearer-Token; **OTA end-to-end** (Angebot → HTTP-Download → Hash-Prüfung → `applied`)
sowie „kein Update bei gleicher Version"; **Log-Pull end-to-end** (Poller,
JSONL, Dedup, Previous-Boot-Bergung), **Druck-Historie end-to-end**
(Backfill, seq-Dedup, Wanduhr-Anker, `?since_i=`-Filter) und **Script-Transfer**
(`tests/test_script.py`: Chunk-Helfer + CRC-Vektor, Script-Log-Schatten, Upload/Download/
Script_Command gegen den Simulator inkl. abgewiesener Chunks, Admin-API
`/api/script_put|script_get|script_command`).

**`tests/robustness/`** (Arbeitspaket 07.11.26, Aufgabe 4): Protokoll-
Robustheit gegen Verbindungsabbrueche und Fehlverhalten, mit dem TCP-
Stoerproxy `chaos_proxy.py` (Latenz, Jitter, Drosselung, Chunking, Funkloch,
Flapping) und dem Fehler-Simulator `faulty_device.py`. Szenarien S1–S15:
Abbruch waehrend OTA (WS und HTTP), waehrend `dp_report`/`log_batch`/
`history_batch`, schlechte Verbindung und Wiederaufnahme, Flapping,
Offline-Verhalten (REST 409, keine Pufferung, Historien-Nachlieferung),
Doppel-Connect, kaputte Nachrichten, ueberlange Frames, Slow-Loris, Replay/
MAC/kid/Bearer, Server-Neustart, offene RPCs, OTA-Sonderfaelle, Reconnect-
Sturm mit 20 Geraeten, Clock-Skew, Firmware-HTTP. Befunde tragen die
Referenz `S-xx`; `tests/robustness/FINDINGS.md` listet sie mit Ursache und
Fix (die elf Befunde des ersten Durchlaufs sind behoben, die Tests laufen
als Regressionstests). Ein neuer Befund wird als `xfail(strict=True)` mit
Referenz markiert, bis er behoben ist. Die Tests sprechen nie ein echtes
Geraet oder den Produktivserver an.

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

Neue Seriengeräte werden aus dem Firmware-Repo per
`tools/register_server_devices.py --serial FNT-xxxxxx` ergänzt (strikt
additiv; `device_id`-Schema **`esp32-<wifi-sta-mac>`**). Die Registry wird
nur beim Serverstart gelesen — danach `bash start.sh`.

## TLS / mTLS

`TLS_CERT`/`TLS_KEY` setzen → WebSocket-Server und Firmware-Download sprechen
`wss://` bzw. `https://`. Mit `TLS_CLIENT_CA` wird zusätzlich ein gültiges
**Client-Zertifikat erzwungen (mTLS)** — der ESP32 authentisiert sich mit
seinem Gerätezertifikat. Die Testbed-PKI (Dummy-Zertifikate, später tauschen)
liegt unter `../DO_NOT_COMMIT/CA`; Passphrasen siehe dort `PASSWORDS.md`.
Die Authentizität der OTA-Metadaten ist unabhängig davon durch das
**signierte `ota_available`** gesichert.

## Troubleshooting

* **Gerät offline, Serverlog zeigt alle ~15 s `HTTP 400 Bad Request`** →
  Container läuft ohne TLS (PKI-Mount/`TLS_*`-Variablen fehlen). Der ESP32
  spricht immer `wss://` mit Client-Zertifikat; gegen einen Klartext-Port
  scheitert schon der Handshake (Vorfall 24.07.2026). `bash start.sh` prüft
  das vorab.
* **Gerät offline, Serverlog zeigt gar keine Verbindungsversuche** → der Host
  hat die IP `192.168.1.12` nicht (Gerät funkt eine Adresse an, hinter der
  niemand antwortet). Prüfen mit `ip addr`, beheben mit
  `sudo ip addr add 192.168.1.12/24 dev enp0s3` (Vorfall 12.08.2026).
* Log live verfolgen: `docker logs -f fountain_server`

## Kompatibilität

Dieses Repo enthält jetzt nur noch den v2.2-Server, der mit der aktuellen
ESP32-Firmware kompatibel ist. Erwarteter Geräte-Endpunkt ist
`wss://192.168.1.12:8443/ws` (mTLS) mit `hello`/`hello_ack`/`ota_check` und HMAC-Auth.
Die Admin-Weboberfläche läuft separat auf `http://<server>:8010/`.

## License

This project is proprietary and not open source.

Copyright (c) 2026  Melowsyne Unipessoal Lda. All rights reserved.
No use, copying, modification, distribution, or sublicensing is permitted
without prior written permission.
