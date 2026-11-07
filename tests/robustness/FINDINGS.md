# Befunde der Protokoll-Robustheitstests (Arbeitspaket 07.11.26, Aufgabe 4)

Stand: 2026-11-07. Alle Tests laufen gegen den lokalen `FountainAppServer`
(freie Ports, ohne TLS) mit dem Simulator `esp_client_simulator.SimulatedDevice`
bzw. dessen Fehler-Ableitung `tests/robustness/faulty_device.py` und dem
TCP-Stoerproxy `tests/robustness/chaos_proxy.py`. Kein Test spricht ein
echtes Geraet oder den Produktivserver pi002 an.

Die elf Befunde des ersten Durchlaufs (Server-Stand `dd95284`) wurden am
selben Tag behoben; die zugehoerigen Tests laufen seitdem ohne xfail-Marker
und sichern das korrigierte Verhalten (Regressionstests).

## Behobene Schwachstellen

| Ref | Test | Befund (vorher) | Fix |
|-----|------|-----------------|-----|
| S-01b | `test_s1_stale_downloading_blocks_pollers_after_reconnect` | `ota_status=downloading` der alten Session blieb nach dem Reconnect stehen, `_poll_logs`/`_poll_history` pausierten dauerhaft. | `server/app.py` `_on_connect`: ein `downloading` aus der vorigen Verbindung wird verworfen (Warnung + UI-Event). Laeuft der Download wirklich (weiter), meldet das Geraet in der neuen Session erneut `downloading`. |
| S-02b | `test_s2_log_records_not_duplicated_after_reconnect` | Log-Cursor war session-lokal; nach jedem Reconnect mit gleichem `boot_id` wurden alle Ring-Records erneut in `DEVICE_LOGS/<id>/<boot>.jsonl` geschrieben. | `server/app.py` `_poll_logs`: Cursor `log_seq`/`log_boot` im `device_state` (ueberlebt Reconnects, Reset bei `boot_id`-Wechsel). `_log_store` dedupliziert zusaetzlich je `(boot_id, s)` gegen die hoechste bereits in der Datei gespeicherte seq (einmal pro Boot gelesen) — wirkt auch nach einem Server-Neustart (S-10). |
| S-03d | `test_s3_blackhole_pollers_resume_after_link_recovers` | Ein RPC-Timeout beendete die Poller bis zum naechsten Reconnect. | Beide Poller fangen `TimeoutError` ab, loggen und versuchen es im Raster erneut, solange die Session die aktuelle ist (`_session_current`); nur `ConnectionError`/Ersetzung beendet sie. |
| S-07a | `test_s7_json_array_does_not_kill_session` | JSON-Array nach dem Handshake -> `AttributeError` -> Session-Ende. | `session.py` `_parse_object` (nur `dict` passiert) in `run()`/`server._recv_loop`; `_dispatch` verwirft Nicht-Objekte. |
| S-07b | `test_s7_dp_report_dp_as_list_does_not_kill_session` | `dp` als Liste -> `TypeError` in `_dp_merge` -> Session-Ende. | `app.py` `_on_dp_report`/`_dp_merge` pruefen `isinstance(dp, dict)`; zusaetzlich faengt `_dispatch` Ausnahmen aus Anwendungs-Callbacks (`LOG.exception`, Nachricht verworfen, `ConnectionClosed` laeuft durch). |
| S-07c | `test_s7_in_reply_to_unhashable_does_not_kill_session` | `in_reply_to` als Liste -> `TypeError`. | `_dispatch`: nur `str` wird als Antwort-Korrelation akzeptiert, andere Typen werden verworfen. |
| S-07d | `test_s7_garbage_hello_closed_4000` | Kaputtes JSON als hello -> 1011. | `handshake()`: `_parse_object`; kein Objekt oder kein `hello` -> `close(4000, "expected hello")`. |
| S-07e | `test_s7_array_hello_closed_4000` | hello als Array -> 1011. | ebd. |
| S-07f | `test_s7_hello_auth_kids_not_list_closed_4004` | `auth_kids` als Zahl -> `TypeError` -> 1011. | `handshake()` und `Device.pick_kid` behandeln Nicht-Listen wie "keine kids" -> `auth_required` (4004); `auth_schemes` ebenso. |
| S-07g | `test_s9_proof_missing_envelope_fields_closed_4004` | Proof ohne `v`/`ts` -> `KeyError` -> 1011. | `auth.verify` prueft Pflichtfelder/Typen der Envelope (`missing_field`/`bad_field`); `_verify_c2s` wandelt jede Ausnahme in `AuthError` -> 4004. Nicht-Objekt als Proof -> 4004. |
| S-11 | `test_s11_pending_rpc_fails_fast_on_disconnect` | Offene Request-Futures warteten den vollen RPC-Timeout ab. | `DeviceSession.fail_pending()` schliesst alle offenen Futures mit `ConnectionError("session closed")`; aufgerufen im `finally` des Server-Handlers (auch bei Ersetzung). `FountainServer.command/dp_write` werfen damit sofort, REST antwortet ohne Wartezeit. |

Nebenbefund am Werkzeug: das urspruengliche Blackhole des Stoerproxys
VERWARF Daten. Das ist fuer TCP unrealistisch (ein WLAN-Ausfall verzoegert,
TCP liefert per Retransmit nach) und desynchronisiert bei WebSockets den
permessage-deflate-Kontext, worauf der Empfaenger mit 1002 schliesst. Das
Blackhole haelt die Daten jetzt zurueck und liefert sie nach Rueckkehr des
Links in Reihenfolge nach.

Hinweis zu S-07d..g: 1011 war aus Sicht des Geraets ein "interner
Serverfehler"; die Firmware behandelt 1011 und 4000/4004 gleichermassen als
Reconnect-Grund, der Unterschied ist diagnostisch (Server-Log, Close-Code).

## Dokumentiertes Verhalten (Tests gruen, kein Befund)

| Ref | Test | Verhalten |
|-----|------|-----------|
| S-01 | `test_s1_ws_abort_during_download_then_reoffer` | WS-Abbruch nach `downloading`: Watchdog meldet offline, Schatten haelt `downloading`; nach Reconnect wird erneut angeboten, Download und `applied` laufen durch. Kein Resume (Download beginnt bei 0). |
| S-01c | `test_s1_http_download_aborted_midstream_server_keeps_serving` | TCP-Abbruch mitten im HTTP-Download: Handler-Thread endet still, der naechste Download liefert das volle Image, Session unberuehrt. |
| S-02 | `test_s2_abort_after_*` | Abbruch direkt nach `log_batch`/`history_batch`/`dp_report`: Server stabil, Historien-Cursor im `device_state` verhindert doppelte Samples, Schatten wird nach Reconnect geleert und neu gefuellt. |
| S-03 | `test_s3_latency_*`, `test_s3_packet_splitting_*` | 1 s Latenz je Richtung: Handshake, Kommando (RTT ~2 s) und dp_write ok, Watchdog ruhig. 3 s Latenz: RPC-Timeout nach 5 s, die verspaetete Antwort wird verworfen, Session bleibt. 7-Byte-Chunks + 20 kB/s: kompletter Ablauf inkl. 64 Log-Records. |
| S-03c | `test_s3_total_blackhole_detected_by_heartbeat_watchdog` | Funkloch beide Richtungen: Heartbeat-Watchdog meldet offline innerhalb des Fensters (nicht erst nach dem WS-Ping-Timeout). |
| S-04 | `test_s4_flapping_every_second_recovers_without_leaks` | Trennung jede Sekunde ueber 8 s: jede neue Verbindung ersetzt die alte, danach genau eine Session, Kommando geht durch, keine Task-Leaks gegenueber einer stabilen Session. |
| S-05 | `test_s5_offline_rest_409_and_no_buffering` | Offline: `command`/`dp_write` werfen `KeyError`, REST `/api/*` antwortet 409, nichts wird gepuffert oder nachgeliefert. |
| S-05b | `test_s5_history_backfill_and_boot_id_reset` | Historie wird nach Reconnect ab dem gespeicherten Cursor nachgeladen (6..8), kein Doppelabruf; neuer `boot_id` setzt den Cursor zurueck. |
| S-06 | `test_s6_double_connect_replaces_old_session_4002` | Zweite Verbindung derselben `device_id`: alte Session 4002, neue aktiv, kein falsches "offline". |
| S-07 | `test_s7_*_tolerated/ignored` | Ungueltiges JSON, Objekt ohne/mit unbekanntem `type`, falsche Feldtypen in `heartbeat`/`ota_status`/`device_alert`, `dp: null` werden toleriert. |
| S-08 | `test_s8_*` | Frame > 64 KiB: 1009, Server stabil, Reconnect ok. Slow-Loris ohne `hello` bzw. ohne Session-Proof: 4000 nach `HANDSHAKE_TIMEOUT_S`. |
| S-09 | `test_s9_*` | Replay (seq 0), falsche MAC, falscher kid: 4004. Falscher Bearer / unbekannte `device_id` (auch die Produktions-Id, die nicht in der Test-Registry steht): HTTP 401. Ein erneut gesendeter Session-Proof nach dem Handshake wird ignoriert (c2s wird nach dem Proof nicht mehr verifiziert, scope=control schuetzt nur s2c). |
| S-10 | `test_s10_server_restart_device_reconnects_and_backfills` | Server-Neustart: Geraet verbindet neu, der Historien-Cursor ist weg (nur im Speicher) -> Ring wird ab 1 nachgeladen; da der Chart-Puffer ebenfalls neu ist, entstehen keine Duplikate. Fuer DEVICE_LOGS dedupliziert `_log_store` seit dem S-02b-Fix gegen die Datei, auch nach Neustart. |
| S-12 | `test_s12_ota_cancel_is_fire_and_forget_and_hold_blocks_offer` | `ota_cancel` wird vom Simulator (wie von der Firmware) nur zur Kenntnis genommen; `ota_hold` verhindert das Angebot. |
| S-13 | `test_s13_reconnect_storm_20_devices` | 20 Geraete mit je 4 harten Trennungen und Reconnects: alle online, jeder RPC beantwortet. |
| S-14 | `test_s14_clock_skew_*` | `ts` +/- 1 h wird akzeptiert: `ts` geht in die MAC ein, es gibt kein Zeitfenster; Replay-Schutz ist allein der `seq`-Zaehler je Session. Bewusst so (Geraete ohne RTC vor NTP), hier nur dokumentiert. |
| S-15 | `test_s15_firmware_http_slow_loris_reaped_and_no_resume` | Stiller Client auf dem Firmware-Port wird nach dem Handler-Timeout abgeraeumt; `Range`-Header wird ignoriert (200 + voller Body, kein Resume). |

## Werkzeuge

- `chaos_proxy.py`: Latenz/Jitter, Bandbreite, Chunking, Blackhole (gesamt oder je Richtung; haelt Daten zurueck und liefert sie nach, wie TCP-Retransmit), Cut nach Bytes/Zeit, Flapping; deterministisch per Seed.
- `faulty_device.py`: `FaultyDevice(SimulatedDevice)` mit `ota_abort`, `ota_ignore`, `silent`, `clock_skew_ms`, `proof_seq`/`proof_bad_mac`/`proof_bad_kid`, `close_on`, `drop_on`, `raw_send`, `hard_close`, eigenem `boot_id`/Log-Ring/Historie; `reconnect_forever()` als Firmware-aehnliche Reconnect-Schleife.
- `conftest.py`: `Testbed` (Server auf freien Ports, verkuerzte Watchdog-/Handshake-Konstanten, Dummy-Firmware, optional Proxy/Admin-Web), `wait_for`, `run_async`.

Nicht abgedeckt (bewusst): Beobachtungstests gegen das Devkit am
Produktivserver pi002 (keine Eingriffe in den laufenden Server), TLS/mTLS
(siehe `tests/test_tls.py`).
