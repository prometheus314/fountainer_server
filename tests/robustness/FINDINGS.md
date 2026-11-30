# Findings of the protocol robustness tests

All tests run against the local `FountainAppServer` (free ports, no TLS)
with the simulator `esp_client_simulator.SimulatedDevice` or its
fault-injecting subclass `tests/robustness/faulty_device.py` and the TCP
chaos proxy `tests/robustness/chaos_proxy.py`. No test talks to a real
device or a production server.

The eleven findings of the first run were fixed right away; the associated
tests have been running without an xfail marker since then and pin down the
corrected behaviour (regression tests).

## Fixed weaknesses

| Ref | Test | Finding (before) | Fix |
|-----|------|------------------|-----|
| S-01b | `test_s1_stale_downloading_blocks_pollers_after_reconnect` | `ota_status=downloading` of the old session stayed in place after the reconnect, `_poll_logs`/`_poll_history` paused permanently. | `server/app.py` `_on_connect`: a `downloading` from the previous connection is discarded (warning + UI event). If the download really is (still) running, the device reports `downloading` again in the new session. |
| S-02b | `test_s2_log_records_not_duplicated_after_reconnect` | The log cursor was session-local; after every reconnect with the same `boot_id` all ring records were written to `DEVICE_LOGS/<id>/<boot>.jsonl` again. | `server/app.py` `_poll_logs`: cursor `log_seq`/`log_boot` in `device_state` (survives reconnects, reset on `boot_id` change). `_log_store` additionally deduplicates per `(boot_id, s)` against the highest seq already stored in the file (read once per boot) — also effective after a server restart (S-10). |
| S-03d | `test_s3_blackhole_pollers_resume_after_link_recovers` | An RPC timeout ended the pollers until the next reconnect. | Both pollers catch `TimeoutError`, log it and retry on their schedule as long as the session is the current one (`_session_current`); only `ConnectionError`/replacement ends them. |
| S-07a | `test_s7_json_array_does_not_kill_session` | JSON array after the handshake -> `AttributeError` -> end of session. | `session.py` `_parse_object` (only `dict` passes) in `run()`/`server._recv_loop`; `_dispatch` discards non-objects. |
| S-07b | `test_s7_dp_report_dp_as_list_does_not_kill_session` | `dp` as a list -> `TypeError` in `_dp_merge` -> end of session. | `app.py` `_on_dp_report`/`_dp_merge` check `isinstance(dp, dict)`; in addition `_dispatch` catches exceptions from application callbacks (`LOG.exception`, message discarded, `ConnectionClosed` passes through). |
| S-07c | `test_s7_in_reply_to_unhashable_does_not_kill_session` | `in_reply_to` as a list -> `TypeError`. | `_dispatch`: only `str` is accepted as reply correlation, other types are discarded. |
| S-07d | `test_s7_garbage_hello_closed_4000` | Broken JSON as hello -> 1011. | `handshake()`: `_parse_object`; no object or no `hello` -> `close(4000, "expected hello")`. |
| S-07e | `test_s7_array_hello_closed_4000` | hello as an array -> 1011. | ditto |
| S-07f | `test_s7_hello_auth_kids_not_list_closed_4004` | `auth_kids` as a number -> `TypeError` -> 1011. | `handshake()` and `Device.pick_kid` treat non-lists like "no kids" -> `auth_required` (4004); likewise `auth_schemes`. |
| S-07g | `test_s9_proof_missing_envelope_fields_closed_4004` | Proof without `v`/`ts` -> `KeyError` -> 1011. | `auth.verify` checks mandatory fields/types of the envelope (`missing_field`/`bad_field`); `_verify_c2s` turns every exception into `AuthError` -> 4004. Non-object as proof -> 4004. |
| S-11 | `test_s11_pending_rpc_fails_fast_on_disconnect` | Pending request futures waited for the full RPC timeout. | `DeviceSession.fail_pending()` completes all pending futures with `ConnectionError("session closed")`; called in the `finally` of the server handler (also on replacement). `FountainServer.command/dp_write` thus raise immediately, REST answers without delay. |

Side finding in the tooling: the original blackhole of the chaos proxy
DROPPED data. That is unrealistic for TCP (a Wi-Fi outage delays, TCP
delivers later via retransmit) and with WebSockets it desynchronises the
permessage-deflate context, whereupon the receiver closes with 1002. The
blackhole now holds the data back and delivers it in order once the link
returns.

Note on S-07d..g: from the device's point of view 1011 was an "internal
server error"; the firmware treats 1011 and 4000/4004 alike as a reason to
reconnect, the difference is diagnostic (server log, close code).

## Documented behaviour (tests green, no finding)

| Ref | Test | Behaviour |
|-----|------|-----------|
| S-01 | `test_s1_ws_abort_during_download_then_reoffer` | WS abort after `downloading`: watchdog reports offline, shadow keeps `downloading`; after the reconnect the image is offered again, download and `applied` complete. No resume (download starts at 0). |
| S-01c | `test_s1_http_download_aborted_midstream_server_keeps_serving` | TCP abort in the middle of the HTTP download: handler thread ends silently, the next download delivers the full image, session unaffected. |
| S-02 | `test_s2_abort_after_*` | Abort right after `log_batch`/`history_batch`/`dp_report`: server stable, history cursor in `device_state` prevents duplicate samples, shadow is cleared and refilled after the reconnect. |
| S-03 | `test_s3_latency_*`, `test_s3_packet_splitting_*` | 1 s latency per direction: handshake, command (RTT ~2 s) and dp_write ok, watchdog quiet. 3 s latency: RPC timeout after 5 s, the late reply is discarded, session stays. 7-byte chunks + 20 kB/s: complete flow incl. 64 log records. |
| S-03c | `test_s3_total_blackhole_detected_by_heartbeat_watchdog` | Outage in both directions: heartbeat watchdog reports offline within the window (not only after the WS ping timeout). |
| S-04 | `test_s4_flapping_every_second_recovers_without_leaks` | Disconnect every second for 8 s: every new connection replaces the old one, afterwards exactly one session, command goes through, no task leaks compared to a stable session. |
| S-05 | `test_s5_offline_rest_409_and_no_buffering` | Offline: `command`/`dp_write` raise `KeyError`, REST `/api/*` answers 409, nothing is buffered or delivered later. |
| S-05b | `test_s5_history_backfill_and_boot_id_reset` | History is backfilled after the reconnect from the stored cursor (6..8), no double fetch; a new `boot_id` resets the cursor. |
| S-06 | `test_s6_double_connect_replaces_old_session_4002` | Second connection of the same `device_id`: old session 4002, new one active, no false "offline". |
| S-07 | `test_s7_*_tolerated/ignored` | Invalid JSON, object without/with unknown `type`, wrong field types in `heartbeat`/`ota_status`/`device_alert`, `dp: null` are tolerated. |
| S-08 | `test_s8_*` | Frame > 64 KiB: 1009, server stable, reconnect ok. Slow loris without `hello` or without session proof: 4000 after `HANDSHAKE_TIMEOUT_S`. |
| S-09 | `test_s9_*` | Replay (seq 0), wrong MAC, wrong kid: 4004. Wrong bearer / unknown `device_id` (also the production id, which is not in the test registry): HTTP 401. A session proof sent again after the handshake is ignored (c2s is no longer verified after the proof, scope=control protects s2c only). |
| S-10 | `test_s10_server_restart_device_reconnects_and_backfills` | Server restart: device reconnects, the history cursor is gone (in memory only) -> ring is backfilled from 1; as the chart buffer is new as well, no duplicates arise. For DEVICE_LOGS `_log_store` deduplicates against the file since the S-02b fix, also after a restart. |
| S-12 | `test_s12_ota_cancel_is_fire_and_forget_and_hold_blocks_offer` | `ota_cancel` is merely noted by the simulator (as by the firmware); `ota_hold` prevents the offer. |
| S-13 | `test_s13_reconnect_storm_20_devices` | 20 devices with 4 hard disconnects and reconnects each: all online, every RPC answered. |
| S-14 | `test_s14_clock_skew_*` | `ts` +/- 1 h is accepted: `ts` goes into the MAC, there is no time window; replay protection is solely the `seq` counter per session. Deliberately so (devices without RTC before NTP), only documented here. |
| S-15 | `test_s15_firmware_http_slow_loris_reaped_and_no_resume` | Silent client on the firmware port is reaped after the handler timeout; `Range` header is ignored (200 + full body, no resume). |

## Tools

- `chaos_proxy.py`: latency/jitter, bandwidth, chunking, blackhole (total or per direction; holds data back and delivers it later, like a TCP retransmit), cut after bytes/time, flapping; deterministic via seed.
- `faulty_device.py`: `FaultyDevice(SimulatedDevice)` with `ota_abort`, `ota_ignore`, `silent`, `clock_skew_ms`, `proof_seq`/`proof_bad_mac`/`proof_bad_kid`, `close_on`, `drop_on`, `raw_send`, `hard_close`, its own `boot_id`/log ring/history; `reconnect_forever()` as a firmware-like reconnect loop.
- `conftest.py`: `Testbed` (server on free ports, shortened watchdog/handshake constants, dummy firmware, optional proxy/admin web), `wait_for`, `run_async`.

Not covered (deliberately): observation tests against the devkit on the
production server (no interference with the running server), TLS/mTLS
(see `tests/test_tls.py`).
