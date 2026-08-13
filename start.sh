#!/usr/bin/env bash
# start.sh — startet den kompletten Fountainer-Server-Stack (Docker):
#   WSS :8443 (mTLS) | Firmware-HTTPS :8080 | Admin-Web :8010
#
# Idempotent: laeuft der Stack bereits, wird er gestoppt und neu gestartet.
# Prueft vorab alles, was der ESP32 zum Verbinden braucht (PKI, .env,
# Host-IP 192.168.1.12) und wartet am Ende auf die Geraeteverbindung.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

CA_DIR="../DO_NOT_COMMIT/CA"
DEVICE_EXPECTED_IP="192.168.1.12"   # SERVER_HOST in der ESP32-Firmware + SAN im Server-Zertifikat

fail() { echo "FEHLER: $*" >&2; exit 1; }
info() { echo "[start] $*"; }

# ---------- Vorabpruefungen -------------------------------------------------
command -v docker >/dev/null || fail "docker ist nicht installiert."
timeout 15 docker info >/dev/null 2>&1 \
    || fail "Docker-Daemon antwortet nicht (laeuft der Dienst? Gruppe 'docker'?)."

for f in server/server.crt.pem server/server.key.pem root/certs/ca.crt.pem; do
    [ -f "$CA_DIR/$f" ] || fail "PKI unvollstaendig: $CA_DIR/$f fehlt."
done
[ -f devices.json ] || fail "devices.json fehlt (Geraete-Registry)."
grep -q '^TLS_KEY_PASSWORD=' .env 2>/dev/null \
    || fail ".env fehlt oder enthaelt kein TLS_KEY_PASSWORD (Passphrase des Server-Keys)."

if ! ip -br addr show | grep -q "$DEVICE_EXPECTED_IP"; then
    echo "WARNUNG: Host hat die IP $DEVICE_EXPECTED_IP nicht — der ESP32 verbindet"
    echo "         sich auf genau diese Adresse und wird den Server NICHT erreichen."
    echo "         Abhilfe: sudo ip addr add $DEVICE_EXPECTED_IP/24 dev enp0s3"
fi

# ---------- Stack (neu) starten --------------------------------------------
if [ -n "$(docker compose ps -q 2>/dev/null)" ]; then
    info "Stack laeuft bereits — wird neu gestartet."
fi
docker compose down --remove-orphans --timeout 20 >/dev/null 2>&1 || true
info "Baue Image und starte Container ..."
docker compose up -d --build

# ---------- Warten bis der Server bereit ist --------------------------------
info "Warte auf Serverstart (wss://) ..."
for i in $(seq 1 30); do
    if docker logs fountain_server 2>&1 | grep -q 'wss://0.0.0.0:8443/ws'; then
        break
    fi
    if [ "$i" -eq 30 ]; then
        docker logs --tail 20 fountain_server >&2 || true
        fail "Server meldet nach 30 s kein wss:// — Log-Auszug siehe oben."
    fi
    sleep 1
done
info "WebSocket-Server bereit: wss://$DEVICE_EXPECTED_IP:8443/ws"

# Admin-Weboberflaeche erreichbar?
for i in $(seq 1 15); do
    code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8010/login || true)
    [ "$code" = "200" ] && break
    [ "$i" -eq 15 ] && fail "Admin-Web antwortet nicht (HTTP $code statt 200)."
    sleep 1
done
info "Admin-Web bereit: http://localhost:8010 (auch http://$DEVICE_EXPECTED_IP:8010)"

# Firmware-Download-Endpunkt inkl. mTLS pruefen (wie ihn der ESP32 nutzt).
fw_bin=$(ls FIRMWARE_UPDATES/*.bin 2>/dev/null | head -1 || true)
if [ -n "$fw_bin" ] && [ -f "$CA_DIR/esp32/esp32.crt.pem" ]; then
    code=$(curl -s -o /dev/null -w '%{http_code}' \
        --cacert "$CA_DIR/root/certs/ca.crt.pem" \
        --cert   "$CA_DIR/esp32/esp32.crt.pem" \
        --key    "$CA_DIR/esp32/esp32.key.plain.pem" \
        "https://127.0.0.1:8080/$(basename "$fw_bin")" || true)
    [ "$code" = "200" ] || fail "Firmware-HTTPS/mTLS-Test fehlgeschlagen (HTTP $code)."
    info "Firmware-HTTPS (mTLS) bereit: https://$DEVICE_EXPECTED_IP:8080"
fi

# ---------- Auf die Verbindung des Fountainers warten -----------------------
info "Warte auf den Fountainer (Reconnect-Takt des Geraets: ~15 s) ..."
for i in $(seq 1 75); do
    if docker logs fountain_server 2>&1 | grep -q 'session proof valid'; then
        dev=$(docker logs fountain_server 2>&1 \
              | grep -o 'session proof valid (device=[^,]*' | head -1 | cut -d= -f2)
        info "Fountainer verbunden und authentisiert: $dev"
        info "Fertig — Stack laeuft vollstaendig."
        exit 0
    fi
    sleep 1
done
echo "WARNUNG: Server laeuft, aber der Fountainer hat sich nach 75 s noch nicht"
echo "         verbunden. Geraet eingeschaltet und im WLAN? Log verfolgen mit:"
echo "         docker logs -f fountain_server"
exit 0
