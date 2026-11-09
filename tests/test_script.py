# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""Script transfer (script_put / script_get chunks, Script_Command).

Pure helpers (chunking, CRC vector, assembly) plus end-to-end against the
v2.2 simulator: upload in 3 chunks -> staged -> saved -> downloaded back
identical; rejected chunks (CRC, order, size) surface as ScriptTransferError;
the admin web API drives the same path.
"""
import asyncio
import base64
import tempfile

import aiohttp
import pytest

from conftest import free_port
from fountain_proto import Device, DeviceRegistry
from fountain_proto import script_transfer as ST
from server import FountainAppServer
from esp_client_simulator import SimulatedDevice

DID = "esp32-a1b2c3d4e5f6"
SERIAL = "000001C0C01FA82A"
TOKEN = "tok"
KEY_HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"

_HEAD = "var n = 0;\nfunction tick() { n++; }\n/*"
SCRIPT_1000 = (_HEAD + "".join(chr(ord("a") + (i * 7 + i // 13) % 26) for i in range(1000))
               )[:997] + "*/\n"          # exactly 1000 bytes -> 3 chunks (384/384/232)


def _registry():
    return DeviceRegistry({DID: Device(DID, SERIAL, TOKEN, {"1": bytes.fromhex(KEY_HEX)})})


async def _wait_negotiated(app, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        s = app.sessions.get(DID)
        if s and s.negotiated:
            return s
        await asyncio.sleep(0.02)
    raise AssertionError("not negotiated")


# ---- pure helpers ------------------------------------------------------------
def test_crc32_matches_firmware_vector():
    assert ST.crc32(b"123456789") == 0xCBF43926


def test_make_chunks_layout():
    body = SCRIPT_1000.encode()
    assert len(body) == 1000
    chunks = ST.make_chunks(SCRIPT_1000)
    assert [c["seq"] for c in chunks] == [0, 1, 2]
    assert all(c["total"] == 3 and c["size"] == 1000 and c["crc"] == ST.crc32(body)
               for c in chunks)
    assert [len(base64.b64decode(c["data"])) for c in chunks] == [384, 384, 232]
    assert all(len(c["data"]) <= ST.CHUNK_B64 == 512 for c in chunks)
    # Assembly accepts any order and verifies size + CRC.
    assert ST.assemble(list(reversed(chunks))) == body
    bad = [dict(c) for c in chunks]
    bad[1]["data"] = base64.b64encode(b"x" * 384).decode()
    with pytest.raises(ST.ScriptTransferError, match="crc"):
        ST.assemble(bad)
    with pytest.raises(ST.ScriptTransferError, match="missing"):
        ST.assemble(chunks[:2])
    assert len(ST.make_chunks("x" * 4096)) == 11
    assert len(ST.make_chunks("x" * 16384)) == 43
    with pytest.raises(ValueError):
        ST.make_chunks("x" * 16385)
    with pytest.raises(ValueError):
        ST.make_chunks("")


# ---- end-to-end with the simulator -------------------------------------------
async def _scenario():
    ws_port = free_port()
    with tempfile.TemporaryDirectory() as fwdir:
        app = FountainAppServer(_registry(), fwdir, ws_host="127.0.0.1", ws_port=ws_port,
                                http_host="127.0.0.1", http_port=0, public_host="127.0.0.1",
                                web_enabled=False)
        async with app.serve():
            sim = SimulatedDevice(f"ws://127.0.0.1:{ws_port}/ws", device_id=DID, serial=SERIAL,
                                  token=TOKEN, key_hex=KEY_HEX, fw_version="4.43.0",
                                  report_interval=0.3)
            stop = asyncio.Event()
            task = asyncio.create_task(sim.run(stop=stop))
            try:
                sess = await _wait_negotiated(app)

                # No script yet -> script_get rejected.
                with pytest.raises(ST.ScriptTransferError, match="no_script"):
                    await sess.script_get()

                # Upload 1000 B (3 chunks), save only.
                res = await app.script_put(DID, SCRIPT_1000)
                assert res["chunks"] == 3 and res["size"] == 1000 and res["staged"]
                assert res["saved"] and not res["activated"]
                assert sim.script == SCRIPT_1000.encode() and sim.script_state == 1

                # Download back: identical.
                got = await app.script_get(DID)
                assert got["source"] == SCRIPT_1000 and got["size"] == 1000
                assert got["crc"] == ST.crc32(SCRIPT_1000.encode())

                # Upload + activate.
                res = await app.script_put(DID, "function tick() {}", activate=True)
                assert res["chunks"] == 1 and res["activated"]
                assert sim.script_state == 2
                # Script_Command stop / reset via the session helper.
                assert (await app.script_command(DID, 4))["status"] == "applied"
                assert sim.script_state == 4
                assert (await app.script_command(DID, 3))["status"] == "applied"
                assert sim.script is None and sim.script_state == 0

                # Activate without tick() -> device reports the load error.
                with pytest.raises(ST.ScriptTransferError, match="tick"):
                    await sess.script_put("var x = 1;", activate=True)
                assert sim.script_state == 3

                # Hand-rolled bad chunks: wrong CRC on the last chunk, gap, size.
                chunks = ST.make_chunks(SCRIPT_1000)
                for c in chunks[:2]:
                    r = await sess.command("script_put", **c)
                    assert r["status"] == "applied" and r["received"] == 384 * (c["seq"] + 1)
                last = dict(chunks[2]); last["crc"] ^= 1
                r = await sess.command("script_put", **last)
                assert r["status"] == "rejected" and r["error"] == "seq_mismatch"  # header differs
                for c in chunks[:2]:
                    await sess.command("script_put", **c)
                bad = [dict(c) for c in chunks]
                for c in bad:
                    c["crc"] ^= 1
                await sess.command("script_put", **bad[0])
                await sess.command("script_put", **bad[1])
                r = await sess.command("script_put", **bad[2])
                assert r["status"] == "rejected" and r["error"] == "crc_mismatch"
                r = await sess.command("script_put", **chunks[1])
                assert r["error"] == "seq_mismatch"           # no transfer open
                r = await sess.command("script_put", **{**chunks[0], "size": 20000, "total": 53})
                assert r["error"] == "too_large"
                r = await sess.command("script_put", **{**chunks[0], "data": "Zm9v"})
                assert r["error"] == "chunk_size"
                # Save without a completed upload -> no_upload.
                r = await sess.script_command(ST.SCRIPT_CMD_SAVE)
                assert r["status"] == "rejected" and r["error"] == "no_upload"
            finally:
                stop.set()
                task.cancel()


def test_script_transfer_end_to_end():
    asyncio.run(_scenario())


# ---- admin web API -----------------------------------------------------------
async def _web_scenario():
    ws_port, web_port = free_port(), free_port()
    with tempfile.TemporaryDirectory() as fwdir:
        app = FountainAppServer(_registry(), fwdir, ws_host="127.0.0.1", ws_port=ws_port,
                                http_host="127.0.0.1", http_port=0, public_host="127.0.0.1",
                                web_host="127.0.0.1", web_port=web_port,
                                admin_user="admin", admin_password="s3cret")
        base = f"http://127.0.0.1:{web_port}"
        async with app.serve():
            sim = SimulatedDevice(f"ws://127.0.0.1:{ws_port}/ws", device_id=DID, serial=SERIAL,
                                  token=TOKEN, key_hex=KEY_HEX, fw_version="4.43.0",
                                  report_interval=0.3)
            stop = asyncio.Event()
            task = asyncio.create_task(sim.run(stop=stop))
            try:
                await _wait_negotiated(app)
                async with aiohttp.ClientSession(
                        cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
                    async with s.post(f"{base}/api/script_put",
                                      json={"device_id": DID, "script": "x"}) as r:
                        assert r.status == 401                     # login required
                    await s.post(f"{base}/login", data={"username": "admin", "password": "s3cret"})

                    async with s.post(f"{base}/api/script_put",
                                      json={"device_id": DID, "script": "   "}) as r:
                        assert r.status == 400
                    async with s.post(f"{base}/api/script_put",
                                      json={"device_id": DID, "script": "x" * 16385}) as r:
                        assert r.status == 400

                    async with s.post(f"{base}/api/script_put",
                                      json={"device_id": DID, "script": SCRIPT_1000,
                                            "activate": True}) as r:
                        assert r.status == 200
                        j = await r.json()
                        assert j["ok"] and j["result"]["chunks"] == 3 and j["result"]["activated"]
                    assert sim.script == SCRIPT_1000.encode() and sim.script_state == 2

                    async with s.post(f"{base}/api/script_get",
                                      json={"device_id": DID}) as r:
                        j = await r.json()
                        assert j["ok"] and j["result"]["source"] == SCRIPT_1000

                    async with s.post(f"{base}/api/script_command",
                                      json={"device_id": DID, "command": 4}) as r:
                        assert (await r.json())["ok"]
                    assert sim.script_state == 4
                    async with s.post(f"{base}/api/script_command",
                                      json={"device_id": DID, "command": 9}) as r:
                        assert r.status == 400
                    # Device-side rejection travels as ok=false (500 from _invoke).
                    async with s.post(f"{base}/api/script_put",
                                      json={"device_id": DID, "script": "var noFunction = 1;",
                                            "activate": True}) as r:
                        j = await r.json()
                        assert not j["ok"] and "tick" in j["error"]
                    # Offline device -> 409.
                    async with s.post(f"{base}/api/script_get",
                                      json={"device_id": "esp32-000000000000"}) as r:
                        assert r.status == 409
                    # Events mention the upload.
                    async with s.get(f"{base}/api/devices") as r:
                        d = next(x for x in (await r.json())["devices"] if x["device_id"] == DID)
                        assert any("script_put" in e["text"] for e in d["events"])
            finally:
                stop.set()
                task.cancel()


def test_script_web_api():
    asyncio.run(_web_scenario())


# ---- script log shadow (device log records of module script) -----------------
async def _script_log_scenario():
    ws_port, web_port = free_port(), free_port()
    with tempfile.TemporaryDirectory() as fwdir, tempfile.TemporaryDirectory() as logdir:
        app = FountainAppServer(_registry(), fwdir, ws_host="127.0.0.1", ws_port=ws_port,
                                http_host="127.0.0.1", http_port=0, public_host="127.0.0.1",
                                web_host="127.0.0.1", web_port=web_port,
                                admin_user="admin", admin_password="s3cret",
                                device_log_dir=logdir,
                                log_poll_fast_s=0.2, log_poll_slow_s=0.3)
        base = f"http://127.0.0.1:{web_port}"
        async with app.serve():
            sim = SimulatedDevice(f"ws://127.0.0.1:{ws_port}/ws", device_id=DID, serial=SERIAL,
                                  token=TOKEN, key_hex=KEY_HEX, fw_version="4.44.0",
                                  report_interval=0.3)
            stop = asyncio.Event()
            task = asyncio.create_task(sim.run(stop=stop))
            try:
                sess = await _wait_negotiated(app)
                res = await sess.script_put(SCRIPT_1000, activate=True)
                assert res["activated"]
                # Simulator mirrors the firmware: SCRIPT_SAVED, SCRIPT_ACTIVATED and
                # one SCRIPT_LOG line land in its log ring ...
                evs = [r["ev"] for r in sim._log_records]
                assert evs[-3:] == [1000, 1001, 1007]
                # ... and the log poller (3 s connect grace + fast cadence) sorts
                # them into the script_logs shadow next to the full log.
                st = app.device_state[DID]
                for _ in range(400):
                    if any(r.get("ev") == 1007 for r in st.get("script_logs", [])):
                        break
                    await asyncio.sleep(0.02)
                sl = st["script_logs"]
                assert [r["ev"] for r in sl] == [1000, 1001, 1007]
                assert all(r["mod"] == 10 for r in sl)
                assert sl[-1]["t"] == "simulated script started"
                assert all(1000 <= r["ev"] <= 1099 for r in sl)      # only module script
                assert any(r["ev"] == 100 for r in st["logs"])        # full log keeps boot etc.
                # Exposed to the admin page.
                async with aiohttp.ClientSession(
                        cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
                    await s.post(f"{base}/login", data={"username": "admin", "password": "s3cret"})
                    async with s.get(f"{base}/api/devices") as r:
                        d = next(x for x in (await r.json())["devices"] if x["device_id"] == DID)
                        assert [x["ev"] for x in d["script_logs"]] == [1000, 1001, 1007]
                        assert d["script_logs"][-1]["t"] == "simulated script started"
                # A stop adds SCRIPT_STOPPED; the shadow stays bounded (100).
                await sess.script_command(4)
                for _ in range(400):
                    if any(r.get("ev") == 1003 for r in st["script_logs"]):
                        break
                    await asyncio.sleep(0.02)
                assert st["script_logs"][-1]["ev"] == 1003 and len(st["script_logs"]) <= 100
            finally:
                stop.set()
                task.cancel()


def test_script_log_shadow():
    asyncio.run(_script_log_scenario())
