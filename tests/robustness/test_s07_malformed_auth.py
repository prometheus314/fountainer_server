# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""S6 / S7 / S8 / S9 / S14 — Doppel-Connect, kaputte Nachrichten, ueberlange
Frames, Slow-Loris im Handshake, Replay/MAC/kid/Bearer, Clock-Skew.

Die Faelle, die eine bekannte Luecke nachweisen, sind xfail(strict=True) mit
Referenz S-xx (siehe FINDINGS.md): der Build bleibt gruen, die Luecke bleibt
sichtbar, und ein Fix laesst den strikten xfail anschlagen."""
import asyncio
import json

import pytest
import websockets

from robustness.conftest import Testbed, DID, TOKEN, run_async, wait_for


async def _dev_session(tb, **kw):
    """Verbundenes FaultyDevice ohne Telemetrie (fuer Roh-Frames)."""
    dev = tb.make_dev(via_proxy=False, **kw)
    stop = asyncio.Event()
    task = asyncio.create_task(dev.run(stop=stop, run_telemetry=False))
    await tb.wait_online()
    return dev, stop, task


async def _alive(tb, dev) -> bool:
    """Session noch nutzbar? (Kommando-Roundtrip)"""
    try:
        res = await asyncio.wait_for(tb.app.command(DID, "set_state", target_state="Auto"), 3)
        return res["status"] == "applied"
    except Exception:  # noqa: BLE001
        return False


async def _raw_after_handshake(frame, *, expect_alive=True):
    async with Testbed() as tb:
        dev, stop, task = await _dev_session(tb)
        await dev.raw_send(frame)
        await asyncio.sleep(0.3)
        alive = await _alive(tb, dev)
        still = DID in tb.app.sessions
        stop.set(); task.cancel()
        assert alive == expect_alive and still == expect_alive, \
            f"alive={alive} in_sessions={still} closed={dev.closed_code}"


# ---- S7: Nachrichten nach dem Handshake --------------------------------------
def test_s7_invalid_json_is_ignored():
    run_async(_raw_after_handshake("{this is not json"))


def test_s7_object_without_type_is_ignored():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "ts": 1})))


def test_s7_unknown_type_is_ignored():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "format_disk", "ts": 1})))


def test_s7_heartbeat_wrong_types_tolerated():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "heartbeat", "ts": "now",
                                               "uptime_s": "soon", "fw_version": 7})))


def test_s7_dp_report_dp_null_tolerated():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "dp_report", "ts": 1, "dp": None})))


def test_s7_ota_status_wrong_types_tolerated():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "ota_status", "ts": 1,
                                               "state": ["x"], "progress_pct": "lots"})))


def test_s7_device_alert_missing_fields_tolerated():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "device_alert", "ts": 1})))


@pytest.mark.xfail(strict=True, reason="S-07a: JSON-Array statt Objekt -> AttributeError in "
                   "DeviceSession._dispatch (msg.get) beendet die Session (fountain_proto/session.py)")
def test_s7_json_array_does_not_kill_session():
    run_async(_raw_after_handshake("[1, 2, 3]"))


@pytest.mark.xfail(strict=True, reason="S-07b: dp_report mit dp als Liste -> TypeError in "
                   "FountainAppServer._dp_merge (dict.update) beendet die Session (server/app.py)")
def test_s7_dp_report_dp_as_list_does_not_kill_session():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "dp_report", "ts": 1, "dp": [1, 2]})))


@pytest.mark.xfail(strict=True, reason="S-07c: in_reply_to als Liste -> TypeError (unhashable) "
                   "in DeviceSession._dispatch beendet die Session")
def test_s7_in_reply_to_unhashable_does_not_kill_session():
    run_async(_raw_after_handshake(json.dumps({"v": 2, "type": "command_result", "ts": 1,
                                               "in_reply_to": ["s-1"], "status": "applied"})))


# ---- S7/S8: vor bzw. im Handshake -------------------------------------------------
async def _raw_pre_handshake(frames, *, expect_code, timeout=5.0, hello_first=False):
    """Roh-WS-Client: optional gueltiges hello, dann frames; liefert den Close-Code."""
    async with Testbed() as tb:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        async with websockets.connect(f"{tb.direct_uri}?device_id={DID}", subprotocols=["fountain"],
                                      extra_headers=headers, close_timeout=1) as ws:
            if hello_first:
                await ws.send(json.dumps({"v": 1, "type": "hello", "ts": 1, "msg_id": "h",
                                          "serial": "FNT-000002", "device_id": DID,
                                          "protocol_version": 2, "fw_version": "1.0.0",
                                          "auth_schemes": ["hmac-sha256"], "auth_kids": ["1"],
                                          "client_nonce": "AAAAAAAAAAAAAAAAAAAAAA=="}))
                ack = json.loads(await ws.recv())
                assert ack["accepted"]
            for f in frames:
                await ws.send(f)
            code = None
            try:
                while True:
                    await asyncio.wait_for(ws.recv(), timeout)
            except websockets.ConnectionClosed as e:
                code = e.rcvd.code if e.rcvd else None
            except asyncio.TimeoutError:
                code = "timeout"
        assert code == expect_code, f"close code {code}, expected {expect_code}"


def test_s8_slow_loris_no_hello_closed_4000():
    run_async(_raw_pre_handshake([], expect_code=4000))


def test_s8_hello_then_no_proof_closed_4000():
    run_async(_raw_pre_handshake([], expect_code=4000, hello_first=True))


def test_s7_wrong_first_message_closed_4000():
    run_async(_raw_pre_handshake([json.dumps({"v": 2, "type": "heartbeat", "ts": 1})], expect_code=4000))


def test_s7_hello_without_auth_scheme_closed_4004():
    run_async(_raw_pre_handshake([json.dumps({"v": 1, "type": "hello", "ts": 1, "device_id": DID,
                                              "auth_schemes": ["none"], "auth_kids": ["1"]})],
                                 expect_code=4004))


def test_s9_proof_missing_auth_closed_4004():
    run_async(_raw_pre_handshake([json.dumps({"v": 2, "type": "ota_check", "ts": 1, "msg_id": "c",
                                              "current_version": "1.0.0"})],
                                 expect_code=4004, hello_first=True))


@pytest.mark.xfail(strict=True, reason="S-07d: kaputtes JSON als hello -> JSONDecodeError in "
                   "DeviceSession.handshake unbehandelt -> Verbindung endet mit 1011 statt 4000")
def test_s7_garbage_hello_closed_4000():
    run_async(_raw_pre_handshake(["{garbage"], expect_code=4000))


@pytest.mark.xfail(strict=True, reason="S-07e: hello als JSON-Array -> AttributeError im Handshake "
                   "-> 1011 statt 4000")
def test_s7_array_hello_closed_4000():
    run_async(_raw_pre_handshake(["[]"], expect_code=4000))


@pytest.mark.xfail(strict=True, reason="S-07f: hello mit auth_kids als Zahl -> TypeError in "
                   "Device.pick_kid -> 1011 statt 4004")
def test_s7_hello_auth_kids_not_list_closed_4004():
    run_async(_raw_pre_handshake([json.dumps({"v": 1, "type": "hello", "ts": 1, "device_id": DID,
                                              "auth_schemes": ["hmac-sha256"], "auth_kids": 1})],
                                 expect_code=4004))


@pytest.mark.xfail(strict=True, reason="S-07g: Session-Proof ohne 'v'/'ts' -> KeyError in "
                   "auth.mac_input -> 1011 statt 4004")
def test_s9_proof_missing_envelope_fields_closed_4004():
    run_async(_raw_pre_handshake([json.dumps({"type": "ota_check", "msg_id": "c",
                                              "current_version": "1.0.0",
                                              "auth": {"kid": "1", "seq": 1, "mac": "AAAA"}})],
                                 expect_code=4004, hello_first=True))


# ---- S8: ueberlange Frames -----------------------------------------------------------
async def _s8_oversize_frame():
    async with Testbed() as tb:
        dev, stop, task = await _dev_session(tb)
        big = json.dumps({"v": 2, "type": "dp_report", "ts": 1, "dp": {"X": "a" * 70_000}})
        await dev.raw_send(big)
        await wait_for(lambda: dev.closed_code is not None, 5, what="close")
        assert dev.closed_code == 1009, dev.closed_code
        await tb.wait_offline()
        task.cancel()
        # Server stabil: normaler Reconnect funktioniert.
        dev2 = tb.make_dev(via_proxy=False)
        s2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=s2))
        await tb.wait_online()
        assert await _alive(tb, dev2)
        s2.set(); t2.cancel()


def test_s8_frame_over_64kib_closed_1009_server_stable():
    run_async(_s8_oversize_frame())


# ---- S9: Auth ---------------------------------------------------------------------------
async def _proof_rejected(**kw):
    async with Testbed() as tb:
        dev = tb.make_dev(via_proxy=False, **kw)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await wait_for(lambda: dev.closed_code is not None, 5, what="close")
        task.cancel()
        assert dev.closed_code == 4004, dev.closed_code
        assert DID not in tb.app.sessions
        assert not tb.state().get("online")


def test_s9_replay_seq_zero_closed_4004():
    run_async(_proof_rejected(proof_seq=0))


def test_s9_bad_mac_closed_4004():
    run_async(_proof_rejected(proof_bad_mac=True))


def test_s9_bad_kid_closed_4004():
    run_async(_proof_rejected(proof_bad_kid=True))


async def _bearer_rejected(did, token):
    async with Testbed() as tb:
        headers = {"Authorization": f"Bearer {token}"}
        with pytest.raises(websockets.InvalidStatusCode) as ei:
            async with websockets.connect(f"{tb.direct_uri}?device_id={did}", subprotocols=["fountain"],
                                          extra_headers=headers):
                pass
        assert ei.value.status_code == 401


def test_s9_wrong_bearer_401():
    run_async(_bearer_rejected(DID, "nope"))


def test_s9_unknown_device_401():
    run_async(_bearer_rejected("esp32-000000000000", TOKEN))


def test_s9_production_pump_id_not_in_test_registry():
    run_async(_bearer_rejected("esp32-a1b2c3d4e5f6", TOKEN))


async def _replayed_proof_after_session_ignored():
    async with Testbed() as tb:
        dev, stop, task = await _dev_session(tb)
        # Denselben (bereits akzeptierten) signierten ota_check erneut senden:
        # nach dem Handshake werden c2s-Nachrichten nicht mehr verifiziert
        # (scope=control schuetzt nur s2c); der Replay wird ignoriert.
        from fountain_proto import auth
        replay = {"v": 2, "type": "ota_check", "ts": 1, "msg_id": "chk-1",
                  "serial": dev.serial, "current_version": dev.fw_version}
        auth.sign(replay, auth_key=dev.key, kid=dev.neg_kid, seq=1, direction="c2s",
                  device_id=DID, server_nonce=dev.server_nonce, client_nonce=dev.client_nonce)
        await dev.raw_send(json.dumps(replay))
        await asyncio.sleep(0.3)
        assert dev.counters.get("ota_none", 0) == 1 and dev.counters.get("ota_available", 0) == 0
        assert await _alive(tb, dev)
        stop.set(); task.cancel()


def test_s9_replayed_session_proof_after_handshake_is_ignored():
    run_async(_replayed_proof_after_session_ignored())


# ---- S14: Clock-Skew ------------------------------------------------------------------------
async def _clock_skew(ms):
    async with Testbed() as tb:
        dev, stop, task = await _dev_session(tb, clock_skew_ms=ms)
        assert tb.app.sessions[DID].negotiated
        assert await _alive(tb, dev)
        stop.set(); task.cancel()


def test_s14_clock_skew_plus_1h_accepted():
    """Dokumentiert: ts geht in die MAC ein, wird aber nicht gegen die Serverzeit
    geprueft (kein Zeitfenster) — Replay-Schutz ist allein der seq-Zaehler."""
    run_async(_clock_skew(3_600_000))


def test_s14_clock_skew_minus_1h_accepted():
    run_async(_clock_skew(-3_600_000))


# ---- S6: Doppel-Connect ---------------------------------------------------------------------
async def _double_connect():
    async with Testbed() as tb:
        a = tb.make_dev(via_proxy=False)
        sa = asyncio.Event()
        ta = asyncio.create_task(a.run(stop=sa))
        await tb.wait_online()
        first = tb.app.sessions[DID]
        b = tb.make_dev(via_proxy=False)
        sb = asyncio.Event()
        tb_ = asyncio.create_task(b.run(stop=sb))
        await wait_for(lambda: a.closed_code is not None, 5, what="old closed")
        assert a.closed_code == 4002, a.closed_code
        await wait_for(lambda: (s := tb.app.sessions.get(DID)) and s is not first and s.negotiated, 5)
        assert tb.state()["online"] is True
        assert await _alive(tb, b) and b.counters.get("command") == 1 and a.counters.get("command", 0) == 0
        ta.cancel(); sb.set(); tb_.cancel()


def test_s6_double_connect_replaces_old_session_4002():
    run_async(_double_connect())
