# Tests

## Test types

| Area | Files | Content |
|------|-------|---------|
| Authentication | `tests/test_auth_golden.py` | golden HMAC vector, sign/verify, tampering, anti-replay |
| Integration | `tests/test_integration.py` | handshake, signed `command`/`dp_write`, `dp_read`, rejected bearer |
| OTA | `tests/test_ota.py` | offer → HTTP download → hash check → `applied`, no update for the same version |
| Device log | `tests/test_logging.py` | log poller, JSONL, dedup, recovery of the previous boot |
| History | `tests/test_history.py` | backfill, seq dedup, time anchor, `?since_i=` |
| Script transfer | `tests/test_script.py` | chunks, CRC, upload/download, `Script_Command`, admin API |
| Admin web | `tests/test_web.py`, `tests/test_web_endpoints.py` | login, RPC endpoints, `/health`, `/logout`, `/api/ota_cancel`, 401/409 |
| TLS | `tests/test_tls.py` | `wss://` with enforced client certificate; skipped if no PKI is available (`FOUNTAIN_TEST_CA`, default `../DO_NOT_COMMIT/CA`) |
| Robustness | `tests/robustness/` | connection drops, bad links, offline behaviour, broken messages, replay, reconnect storm; findings in [FINDINGS.md](../tests/robustness/FINDINGS.md) |

All tests start the server locally on free ports and use the simulator; no
test talks to a real device or a production server.

## Running

```bash
bash build.sh                 # venv + all tests + Docker image (if Docker is available)
bash build.sh --no-docker     # venv + tests only
bash build.sh -k script       # pass a pytest expression through
python -m pytest tests/ -q    # manually in the activated venv
```

`build.sh` creates the venv under `${FOUNTAINER_BUILD_DIR:-~/.cache/fountainer_build}/server_venv`
and runs the complete test suite on every call (runtime about 3 min, mostly
robustness tests). A new robustness finding is marked as
`xfail(strict=True)` with a reference `S-xx` until it is fixed.

## Device simulator (`esp_client_simulator.py`)

Speaks the real protocol v2.2 like the firmware (handshake, session proof,
OTA download with verification, heartbeat/`dp_report`, signed RPCs, script transfer).

```bash
python esp_client_simulator.py --uri ws://127.0.0.1:8443/ws \
  --device esp32-XXXXXXXXXXXX --serial 0000000000000001 --token <bearer-token>
# test OTA: report an older version, save the download
python esp_client_simulator.py --uri ws://127.0.0.1:8443/ws --fw 1.0.0 --save-dir /tmp/dl
# against TLS/mTLS
python esp_client_simulator.py --uri wss://127.0.0.1:8443/ws \
  --ca <pki>/root/certs/ca.crt.pem --cert <pki>/esp32/esp32.crt.pem --key <pki>/esp32/esp32.key.plain.pem
```

The simulator signs with the public test key of the golden vector
(kid `1`, `000102…1e1f`, see `KEY_HEX` in `esp_client_simulator.py`); the
entry for its `device_id` in `devices.json` must carry this key and the
token. Further options: `--help` or the `SIM_*` environment variables.

## Maintenance client (`local_maintenance_client.py`)

Does not connect to the server but directly to a device's local WSS server
(port 4443, mTLS, no bearer), using the server side of `fountain_proto`.
For manual tests and service work:

```bash
python local_maintenance_client.py --host <device-ip> --device esp32-XXXXXXXXXXXX --full
python local_maintenance_client.py --host <device-ip> --read Fon_Current_Pressure
python local_maintenance_client.py --host <device-ip> --script-put script.js --activate
python local_maintenance_client.py --host <device-ip> --log-read --script-log
```

Certificates via `--ca/--cert/--key`, registry via `--registry` (default:
`devices.json` and the PKI under `../DO_NOT_COMMIT/CA`).
