# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda

"""Admin web: endpoints not covered by test_web.py.

/health without login, redirects without login, wrong password, /logout
(session becomes invalid) and /api/ota_cancel (online -> sent,
offline -> 409).
"""
import asyncio
import tempfile

import aiohttp
from yarl import URL

from conftest import free_port
from fountain_proto import Device, DeviceRegistry
from server import FountainAppServer
from esp_client_simulator import SimulatedDevice

DID = "esp32-0123456789ab"
SERIAL = "0000000000000001"
TOKEN = "tok"
KEY_HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"


def _registry():
    return DeviceRegistry({DID: Device(DID, SERIAL, TOKEN, {"1": bytes.fromhex(KEY_HEX)})})


def _app(fwdir, ws_port, web_port):
    return FountainAppServer(_registry(), fwdir, ws_host="127.0.0.1", ws_port=ws_port,
                             http_host="127.0.0.1", http_port=0, public_host="127.0.0.1",
                             web_host="127.0.0.1", web_port=web_port,
                             admin_user="admin", admin_password="s3cret")


def _jar():
    # unsafe=True: the default CookieJar rejects cookies for IP hosts.
    return aiohttp.CookieJar(unsafe=True)


async def _wait_negotiated(app, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        s = app.sessions.get(DID)
        if s and s.negotiated:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("not negotiated")


async def _public_and_login():
    ws_port, web_port = free_port(), free_port()
    base = f"http://127.0.0.1:{web_port}"
    with tempfile.TemporaryDirectory() as fwdir:
        async with _app(fwdir, ws_port, web_port).serve():
            async with aiohttp.ClientSession(cookie_jar=_jar()) as s:
                # /health is reachable without login
                async with s.get(f"{base}/health") as r:
                    assert r.status == 200
                    assert await r.json() == {"status": "ok", "devices_online": 0}

                # Pages without login -> redirect to /login
                async with s.get(f"{base}/", allow_redirects=False) as r:
                    assert r.status == 302 and r.headers["Location"] == "/login"
                async with s.get(f"{base}/login") as r:
                    assert r.status == 200 and "password" in await r.text()

                # Wrong password -> back to /login?error=1, no session
                async with s.post(f"{base}/login", allow_redirects=False,
                                  data={"username": "admin", "password": "wrong"}) as r:
                    assert r.status == 302 and r.headers["Location"] == "/login?error=1"
                async with s.get(f"{base}/api/devices") as r:
                    assert r.status == 401

                # Login -> API reachable; when logged in, /login redirects to /
                await s.post(f"{base}/login", data={"username": "admin", "password": "s3cret"})
                async with s.get(f"{base}/api/devices") as r:
                    assert r.status == 200
                async with s.get(f"{base}/login", allow_redirects=False) as r:
                    assert r.status == 302 and r.headers["Location"] == "/"
                cookie = s.cookie_jar.filter_cookies(URL(base))["session"].value

                # ota_cancel to a device that is not connected -> 409
                async with s.post(f"{base}/api/ota_cancel", json={"device_id": DID}) as r:
                    assert r.status == 409

                # Logout -> redirect to /login, old session invalid
                async with s.get(f"{base}/logout", allow_redirects=False) as r:
                    assert r.status == 302 and r.headers["Location"] == "/login"
            async with aiohttp.ClientSession(cookies={"session": cookie}) as s2:
                async with s2.get(f"{base}/api/devices") as r:
                    assert r.status == 401


def test_public_endpoints_login_logout():
    asyncio.run(_public_and_login())


async def _ota_cancel_online():
    ws_port, web_port = free_port(), free_port()
    base = f"http://127.0.0.1:{web_port}"
    with tempfile.TemporaryDirectory() as fwdir:
        app = _app(fwdir, ws_port, web_port)
        async with app.serve():
            sim = SimulatedDevice(f"ws://127.0.0.1:{ws_port}/ws", device_id=DID, serial=SERIAL,
                                  token=TOKEN, key_hex=KEY_HEX, fw_version="1.0.0",
                                  report_interval=0.3)
            stop = asyncio.Event()
            task = asyncio.create_task(sim.run(stop=stop))
            try:
                await _wait_negotiated(app)
                async with aiohttp.ClientSession(cookie_jar=_jar()) as s:
                    await s.post(f"{base}/login",
                                 data={"username": "admin", "password": "s3cret"})
                    async with s.post(f"{base}/api/ota_cancel",
                                      json={"device_id": DID, "reason": "test"}) as r:
                        assert r.status == 200
                        assert await r.json() == {"ok": True, "result": {"status": "sent"}}
                    async with s.get(f"{base}/health") as r:
                        assert (await r.json())["devices_online"] == 1
            finally:
                stop.set()
                task.cancel()


def test_ota_cancel_online_device():
    asyncio.run(_ota_cancel_online())
