# Befunde der Protokoll-Robustheitstests (Arbeitspaket 07.11.26, Aufgabe 4)

Stand: 2026-11-07, Server-Stand `dd95284` + diese Tests. Alle Tests laufen
gegen den lokalen `FountainAppServer` (freie Ports, ohne TLS) mit dem
Simulator `esp_client_simulator.SimulatedDevice` bzw. dessen Fehler-Ableitung
`tests/robustness/faulty_device.py` und dem TCP-Stoerproxy
`tests/robustness/chaos_proxy.py`. Kein Test spricht ein echtes Geraet oder
den Produktivserver pi002 an.

Jeder Befund ist durch einen Test mit `xfail(strict=True)` und der Referenz
`S-xx` belegt: der Build bleibt gruen, der Report listet die Befunde als
XFAIL. Wird ein Befund behoben, schlaegt der strikte xfail an (XPASS ->
FAILED) und erinnert daran, den Marker zu entfernen.

## Schwachstellen (xfail strict)

| Ref | Test | Befund | Ort | Vorschlag |
|-----|------|--------|-----|-----------|
| S-01b | `test_s1_stale_downloading_blocks_pollers_after_reconnect` | Bricht ein Geraet die WS-Verbindung waehrend `ota_status=downloading` ab und meldet nach dem Reconnect keinen neuen Status (z. B. Firmware ignoriert das erneute Angebot), bleibt der Schatten auf `downloading`. `_poll_logs` und `_poll_history` pausieren deshalb dauerhaft (2-s-Schleife), Logs und Historie werden nicht mehr abgeholt. | `server/app.py` `_on_connect` (setzt `dp`, `dp_ts`, `config` zurueck, nicht `ota_status`), Poller-Schleifen | `ota_status` in `_on_connect` loeschen oder mit Zeitstempel versehen und nach z. B. 10 min ignorieren. |
| S-02b | `test_s2_log_records_not_duplicated_after_reconnect` | Der Log-Cursor (`last_seq`, `boot_id`) lebt in `_poll_logs` je Session. Nach jedem Reconnect mit gleichem `boot_id` werden alle Records des RAM-Rings erneut gelesen und erneut in `DEVICE_LOGS/<id>/<boot>.jsonl` sowie den UI-Puffer geschrieben (Duplikate). Bei Flapping (S4) vervielfacht sich die Datei. | `server/app.py` `_poll_logs` | Cursor wie bei der Historie im `device_state` halten (`log_seq`/`log_boot`) und nur bei `boot_id`-Wechsel zuruecksetzen; beim Schreiben nach `(boot_id, s)` deduplizieren. |
| S-03d | `test_s3_blackhole_pollers_resume_after_link_recovers` | Ein einzelner RPC-Timeout (10 s Funkloch Richtung Geraet, Session bleibt dank Telemetrie bestehen) beendet `_poll_logs`/`_poll_history` mit `return`. Bis zum naechsten Reconnect werden weder Logs noch Historie abgeholt, obwohl der Link wieder gut ist. | `server/app.py` beide Poller (`except Exception: return`) | Nur bei geschlossener Verbindung (`ConnectionClosed`/Session ersetzt) beenden; bei `TimeoutError` weiterschlafen und erneut versuchen. |
| S-07a | `test_s7_json_array_does_not_kill_session` | Ein JSON-Array statt Objekt nach dem Handshake -> `AttributeError` (`msg.get`) in `DeviceSession._dispatch` -> Session endet, Geraet gilt als offline. | `fountain_proto/session.py` `_dispatch`, `server.py` `_recv_loop` | In `_recv_loop` nur `dict` zulassen, alles andere verwerfen und loggen. |
| S-07b | `test_s7_dp_report_dp_as_list_does_not_kill_session` | `dp_report` mit `dp` als Liste -> `TypeError` in `_dp_merge` (`dict.update`) -> Session endet. | `server/app.py` `_on_dp_report`/`_dp_merge` | `isinstance(dp, dict)` pruefen; Callback-Ausnahmen in `_dispatch` abfangen und loggen. |
| S-07c | `test_s7_in_reply_to_unhashable_does_not_kill_session` | `in_reply_to` als Liste -> `TypeError` (unhashable) bei `irt in self._pending` -> Session endet. | `fountain_proto/session.py` `_dispatch` | `isinstance(irt, str)` pruefen. |
| S-07d | `test_s7_garbage_hello_closed_4000` | Kaputtes JSON als erste Nachricht -> `JSONDecodeError` in `handshake()` unbehandelt -> Verbindung endet mit 1011 (interner Fehler) statt 4000. | `fountain_proto/session.py` `handshake` | `json.loads` kapseln, bei Fehler `close(4000, "expected hello")`. |
| S-07e | `test_s7_array_hello_closed_4000` | `hello` als JSON-Array -> `AttributeError` -> 1011 statt 4000. | ebd. | Typpruefung `dict`. |
| S-07f | `test_s7_hello_auth_kids_not_list_closed_4004` | `auth_kids` als Zahl -> `TypeError` in `Device.pick_kid` -> 1011 statt 4004. | `fountain_proto/devices.py` `pick_kid` | `isinstance(offered, list)` pruefen. |
| S-07g | `test_s9_proof_missing_envelope_fields_closed_4004` | Session-Proof ohne `v`/`ts` -> `KeyError` in `auth.mac_input` -> 1011 statt 4004. | `fountain_proto/auth.py` `verify`, `session.py` `_verify_c2s` | `msg.get` mit Default bzw. Pflichtfelder vor der MAC-Berechnung pruefen -> `missing_field`. |
| S-11 | `test_s11_pending_rpc_fails_fast_on_disconnect` | Offene Request-Futures werden beim Verbindungsende nicht abgebrochen: `app.command()` wartet den vollen RPC-Timeout (5 s, `log_read` 10 s) ab, obwohl die Session laengst offline ist. REST-Aufrufe liefern erst dann 504 statt sofort 409. | `fountain_proto/session.py` `request`/`_pending`, `server.py` `_handler` finally | Beim Session-Ende alle `_pending`-Futures mit `ConnectionError` abschliessen. |

Nicht als Luecke gewertet, aber in den Tests nachgewiesen: 1011 ist bei
S-07d..g aus Sicht des Geraets ein "interner Serverfehler"; die Firmware
behandelt beides als Reconnect-Grund, der Unterschied ist diagnostisch.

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
| S-10 | `test_s10_server_restart_device_reconnects_and_backfills` | Server-Neustart: Geraet verbindet neu, der Historien-Cursor ist weg (nur im Speicher) -> Ring wird ab 1 nachgeladen; da der Chart-Puffer ebenfalls neu ist, entstehen keine Duplikate. Persistenz der Cursor waere fuer DEVICE_LOGS relevant (siehe S-02b). |
| S-12 | `test_s12_ota_cancel_is_fire_and_forget_and_hold_blocks_offer` | `ota_cancel` wird vom Simulator (wie von der Firmware) nur zur Kenntnis genommen; `ota_hold` verhindert das Angebot. |
| S-13 | `test_s13_reconnect_storm_20_devices` | 20 Geraete mit je 4 harten Trennungen und Reconnects: alle online, jeder RPC beantwortet. |
| S-14 | `test_s14_clock_skew_*` | `ts` +/- 1 h wird akzeptiert: `ts` geht in die MAC ein, es gibt kein Zeitfenster; Replay-Schutz ist allein der `seq`-Zaehler je Session. Bewusst so (Geraete ohne RTC vor NTP), hier nur dokumentiert. |
| S-15 | `test_s15_firmware_http_slow_loris_reaped_and_no_resume` | Stiller Client auf dem Firmware-Port wird nach dem Handler-Timeout abgeraeumt; `Range`-Header wird ignoriert (200 + voller Body, kein Resume). |

## Werkzeuge

- `chaos_proxy.py`: Latenz/Jitter, Bandbreite, Chunking, Blackhole (gesamt oder je Richtung), Cut nach Bytes/Zeit, Flapping; deterministisch per Seed.
- `faulty_device.py`: `FaultyDevice(SimulatedDevice)` mit `ota_abort`, `ota_ignore`, `silent`, `clock_skew_ms`, `proof_seq`/`proof_bad_mac`/`proof_bad_kid`, `close_on`, `drop_on`, `raw_send`, `hard_close`, eigenem `boot_id`/Log-Ring/Historie; `reconnect_forever()` als Firmware-aehnliche Reconnect-Schleife.
- `conftest.py`: `Testbed` (Server auf freien Ports, verkuerzte Watchdog-/Handshake-Konstanten, Dummy-Firmware, optional Proxy/Admin-Web), `wait_for`, `run_async`.

Nicht abgedeckt (bewusst): Beobachtungstests gegen das Devkit am
Produktivserver pi002 (keine Eingriffe in den laufenden Server), TLS/mTLS
(siehe `tests/test_tls.py`).
