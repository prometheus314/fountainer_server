# Protocol and admin functions

## Implemented messages

Server side of the WebSocket protocol v2.2. "signed" = HMAC-SHA256
(scope=`control`); the golden test vector in `tests/test_auth_golden.py`
ensures byte-level interoperability with the device firmware.

| Direction | Message | Auth | Implementation |
|-----------|---------|------|----------------|
| Handshake | `hello` / `hello_ack` | – | negotiation (protocol, HMAC scope, nonces), bearer check on upgrade |
| c2s | `ota_check` (session proof) | signed | verification; reply `ota_available`/`ota_none` |
| s2c | `ota_available` | signed | server-attested `size`/`crc32`/`sha256` + URL |
| s2c | `ota_none` | – | no update |
| s2c | `command` | signed | `command()` → waits for `command_result` |
| s2c | `command` = `script_put` / `script_get` | signed | transfer a device script in Base64 chunks (384 B) (`fountain_proto/script_transfer.py`) |
| c2s | `command_result` | – | reply correlation (`in_reply_to`) |
| s2c | `dp_write` | signed | `dp_write()` → waits for `dp_write_result` |
| c2s | `dp_write_result` | – | reply correlation |
| s2c | `dp_read` | – | `dp_read()` → waits for `dp_report` |
| c2s | `dp_report` | – | telemetry (cyclic / on-change / reply) |
| c2s | `heartbeat` | – | liveness |
| c2s | `device_alert` | – | unsolicited alert |
| c2s | `ota_status` | – | OTA progress/result |
| s2c | `ota_cancel` | signed | aborts a running OTA |
| s2c | `log_read` / `log_read_prev` / `log_ack_prev` | signed | pull the device log (current/previous boot) |
| c2s | `log_batch` / `log_ack_result` | – | log records + bookkeeping |
| s2c | `history_read` | signed | pull the 1 Hz pressure history (`since_seq` cursor) |
| c2s | `history_batch` | – | samples `[seq, ts_ms, mbar, status]` |

## Server pull: device log and pressure history

Two pollers run in `server/app.py` per connected device:

- **Log poller** (`_poll_logs`): pulls the device log incrementally and stores
  it as JSONL under `DEVICE_LOGS/<device_id>/<boot_id>.jsonl`; after a
  reboot the log of the previous boot is recovered.
- **History poller** (`_poll_history`): pulls the pressure history after the
  connect and then every 30 s, and fills connection gaps in the chart.

## Admin web API

All `/api/*` calls require a login (session cookie), otherwise 401.
Error mapping: device not connected → 409, no reply → 504, script step
rejected by the device → 422.

| Method | Path | Function |
|--------|------|----------|
| GET/POST | `/login` | login page / sign in |
| GET | `/logout` | sign out |
| GET | `/` | dashboard |
| GET | `/health` | status without login |
| GET | `/api/devices` | devices, status, shadow, logs |
| GET | `/api/history` | pressure history (`device_id`, `since_i`) |
| POST | `/api/command` | `set_state`, `restart`, `turn_on_duration`, … |
| POST | `/api/dp_write` | write config datapoints |
| POST | `/api/dp_read` | request a snapshot |
| POST | `/api/ota_cancel` | cancel OTA |
| POST | `/api/script_put` / `/api/script_get` / `/api/script_command` | upload/download, save, activate, stop a device script |
