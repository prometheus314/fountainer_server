# FIRMWARE_UPDATES

Storage location of the OTA firmware images for the Fountainer server.

* Put files here as `*.bin`; the version is read from the file name
  (first dotted version), e.g. `fountain-2.1.0.bin`, `firmware-2.1.0.bin`,
  `esp32-2.1.0.bin` or `2.1.0.bin`.
* The server automatically picks the **newest** image (semantic comparison) and
  offers it to a device whose `current_version` is older (`ota_check`).
  Devices with `"ota_hold": true` in `devices.json` receive no offer.
* For each image the server computes `size`, `crc32` and `sha256` and sends
  them **signed** (`ota_available`, scope=control) — so the check data is
  server-attested.
* The binary is served at `https://<FOUNTAIN_PUBLIC_HOST>:<FOUNTAIN_PUBLIC_PORT>/<file>.bin`
  (`http://` without TLS configuration).
* The folder is rescanned on every `ota_check`; no restart is needed.
  `*.bin` files are git-ignored and not part of the Docker image (volume).

Example:

```bash
cp build/fountain-2.1.0.bin FIRMWARE_UPDATES/
```
