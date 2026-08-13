#!/usr/bin/env bash
# stop.sh — beendet den Fountainer-Server-Stack sauber:
# stoppt den Container (SIGTERM, 20 s Frist) und raeumt Container + Netz weg.
# Danach startet der Stack auch nach einem Host-Reboot NICHT mehr automatisch;
# erneut starten mit ./start.sh
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

if [ -z "$(docker compose ps -q 2>/dev/null)" ]; then
    echo "[stop] Stack laeuft nicht — nichts zu tun."
    exit 0
fi

echo "[stop] Beende Container (bis zu 20 s fuer sauberes Herunterfahren) ..."
docker compose down --remove-orphans --timeout 20
echo "[stop] Stack beendet. Web-UI, WSS und Firmware-HTTPS sind aus."
