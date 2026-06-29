# FIRMWARE_UPDATES

Ablageort der OTA-Firmware-Images für den Fountain-Server.

* Dateien als `*.bin` ablegen; die Version wird aus dem Dateinamen gelesen
  (erste dotted-Version), z.B. `fountain-2.1.0.bin`, `firmware-2.1.0.bin`,
  `esp32-2.1.0.bin` oder `2.1.0.bin`.
* Der Server wählt automatisch das **neuste** Image (semantischer Vergleich) und
  bietet es einem Gerät an, dessen `current_version` älter ist (`ota_check`).
* Für jedes Image berechnet der Server `size`, `crc32` und `sha256` und sendet
  sie **signiert** (`ota_available`, scope=control) — damit sind die Prüfdaten
  server-attestiert (Addendum Abschnitt H).
* Das Binary wird per HTTP unter `http://<PUBLIC_HOST>:<PUBLIC_PORT>/<datei>.bin`
  ausgeliefert.

Beispiel:

```bash
cp build/fountain-2.1.0.bin FIRMWARE_UPDATES/
```
