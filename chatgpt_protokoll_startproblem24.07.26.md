# Startproblem vom 24.07.2026

## Ausgangslage

Nach einem Neustart des Hosts war der ESP32-S3 in der Admin-Oberfläche offline.
Der Docker-Servercontainer war zwar aktiv, die Verbindungsversuche des ESP32
wurden jedoch im Serverlog ungefähr alle 15 Sekunden mit `HTTP 400 Bad Request`
abgewiesen.

## Ursache

Der per `docker compose up --build -d` gestartete Container lief ohne TLS:

- keine Umgebungsvariablen `TLS_CERT`, `TLS_KEY` und `TLS_CLIENT_CA`
- kein Mount der Testbed-PKI aus `../CA`
- der WebSocket-Endpunkt war daher nur als `ws://…:8443/ws` aktiv

Der ESP32 war hingegen für WSS mit gegenseitiger TLS-Authentisierung provisioniert.
Ein TLS-Handshake (`wss://`) gegen den Klartext-WebSocket-Port führte zu den
protokollierten HTTP-400-Fehlern, noch vor der Bearer- und HMAC-Prüfung.

Zusätzlich war `FOUNTAIN_PUBLIC_HOST` noch auf `192.168.7.184` gesetzt, obwohl
der Host aktuell die Adresse `192.168.1.12` besitzt. Dies betrifft OTA-URLs,
nicht den WebSocket-Handshake selbst.

## Wiederherstellung

Die vorhandene Testbed-PKI wurde geprüft:

- Serverzertifikat: gültig bis 2040, SAN enthält `192.168.1.12`
- ESP32-Clientzertifikat: gültig und durch dieselbe Root-CA signiert
- registrierte Geräte-ID: `esp32-a1b2c3d4e5f6`

Der Container `fountain_server` wurde anschließend mit folgenden Eigenschaften
neu erstellt:

- Ports: 8443 (WSS), 8080 (HTTPS-Firmware), 8010 (Admin-UI)
- schreibgeschützter PKI-Mount: `../CA:/ca:ro`
- `TLS_CERT=/ca/server/server.crt.pem`
- `TLS_KEY=/ca/server/server.key.pem`
- `TLS_CLIENT_CA=/ca/root/certs/ca.crt.pem`
- `FOUNTAIN_PUBLIC_HOST=192.168.1.12`
- Docker-Restart-Richtlinie: `unless-stopped`

## Ergebnis

Der Server meldet wieder `wss://0.0.0.0:8443/ws`. Der ESP32-S3 hat sich danach
erfolgreich verbunden; die HMAC-Session wurde validiert und Telemetrie sowie ein
Konfigurations-Snapshot wurden empfangen.

Relevante Logmeldungen:

```text
device esp32-a1b2c3d4e5f6 connected
session proof valid (device=esp32-a1b2c3d4e5f6, kid=1)
```

## Hinweis

Die aktuelle `docker-compose.yml` enthält die TLS/mTLS-Parameter noch nicht,
weil die lokale Bearbeitungs-Sandbox während der Diagnose nicht verfügbar war.
Der laufende Container enthält die funktionierende Konfiguration dauerhaft und
wird nach einem Docker-/Host-Neustart automatisch erneut gestartet. Für eine
spätere manuelle Neuerstellung mit Docker Compose müssen PKI-Mount und die oben
genannten TLS-Variablen in die Compose-Datei übernommen werden.
