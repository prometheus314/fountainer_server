# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""Fixtures der Robustheitstests (Arbeitspaket 07.11.26, Aufgabe 4).

  app       FountainAppServer auf freien Ports (WS + Firmware-HTTP), ohne
            Admin-Web, mit kurzen Poll-Intervallen; Watchdog-Konstanten
            und Handshake-Timeout per Monkeypatch verkuerzt.
  fwdir     FIRMWARE_UPDATES mit einem Dummy-Image firmware-2.0.0.bin (256 KiB)
  proxy     ChaosProxy vor dem WS-Port des Servers
  make_dev  Factory fuer FaultyDevice (ueber den Proxy, wenn gewuenscht)

Jeder Test laeuft in einem eigenen Event-Loop (asyncio.run in der Testfunktion
oder ueber run_async), damit haengende Tasks nicht in den naechsten Test
bluten. pytest-timeout begrenzt jeden Test (pytest.ini / Marker).
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from conftest import free_port  # noqa: E402  (tests/conftest.py)
from fountain_proto import Device, DeviceRegistry  # noqa: E402
import fountain_proto.server as fpsrv  # noqa: E402
import fountain_proto.session as fpsess  # noqa: E402
import server.app as sapp  # noqa: E402
from server import FountainAppServer  # noqa: E402

DID = "esp32-441bf6cef784"            # Devkit-Id (kein Produktionsgeraet)
SERIAL = "FNT-000002"
TOKEN = "robustness-token"
KEY_HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"


def registry(n: int = 1) -> DeviceRegistry:
    devs = {}
    for i in range(n):
        did = DID if i == 0 else f"esp32-{i:012x}"
        devs[did] = Device(did, f"FNT-{i:06d}", TOKEN, {"1": bytes.fromhex(KEY_HEX)})
    return DeviceRegistry(devs)


def device_ids(n: int) -> list[str]:
    return [DID if i == 0 else f"esp32-{i:012x}" for i in range(n)]


async def wait_for(cond, timeout: float = 5.0, step: float = 0.02, what: str = "condition"):
    """Polling-Wait fuer ein Praedikat (sync oder async)."""
    loop = asyncio.get_event_loop()
    deadline = loop.time() + timeout
    while True:
        r = cond()
        if asyncio.iscoroutine(r):
            r = await r
        if r:
            return r
        if loop.time() >= deadline:
            raise AssertionError(f"timeout waiting for {what}")
        await asyncio.sleep(step)


def run_async(coro, timeout: float = 60.0):
    """Jeden Test in einem frischen Loop fahren, mit hartem Gesamt-Timeout."""
    async def _wrapped():
        return await asyncio.wait_for(coro, timeout)
    return asyncio.run(_wrapped())


class Testbed:
    __test__ = False          # pytest: keine Test-Klasse
    """Server + Firmware-Verzeichnis + optional ChaosProxy fuer einen Test."""

    def __init__(self, *, n_devices: int = 1, fw_image: bool = False,
                 fw_size: int = 256 * 1024, with_proxy: bool = False,
                 log_poll: float = 0.2, hist_poll: float = 0.2, web: bool = False,
                 heartbeat_timeout_ms: int = 1500, watchdog_interval_s: float = 0.2,
                 handshake_timeout_s: float = 1.5, ws_port: int = 0,
                 cancel_pending: bool = True):
        self.n_devices = n_devices
        self.fw_image = fw_image
        self.fw_size = fw_size
        self.with_proxy = with_proxy
        self.log_poll = log_poll
        self.hist_poll = hist_poll
        self.web = web
        self.heartbeat_timeout_ms = heartbeat_timeout_ms
        self.watchdog_interval_s = watchdog_interval_s
        self.handshake_timeout_s = handshake_timeout_s
        self.app = None
        self.proxy = None
        self.ws_port = ws_port
        self.cancel_pending = cancel_pending
        self.web_port = 0
        self._saved = {}

    async def __aenter__(self):
        from robustness.chaos_proxy import ChaosProxy
        self._saved = {"hb": fpsrv.HEARTBEAT_TIMEOUT_MS, "wd": fpsrv.WATCHDOG_INTERVAL_S,
                       "hs": fpsess.DeviceSession.HANDSHAKE_TIMEOUT_S, "slow": sapp.IDLE_TIMEOUT_SLOW_MS}
        # Der Simulator meldet keine System_Power_Mode/Net_Link_State-Punkte ->
        # die App faellt auf das "langsame" Fenster zurueck; fuer die Tests
        # beide Fenster gleich kurz setzen.
        fpsrv.HEARTBEAT_TIMEOUT_MS = self.heartbeat_timeout_ms
        sapp.IDLE_TIMEOUT_SLOW_MS = self.heartbeat_timeout_ms
        fpsrv.WATCHDOG_INTERVAL_S = self.watchdog_interval_s
        fpsess.DeviceSession.HANDSHAKE_TIMEOUT_S = self.handshake_timeout_s
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.fwdir = root / "fw"; self.fwdir.mkdir()
        self.logdir = root / "logs"; self.logdir.mkdir()
        if self.fw_image:
            (self.fwdir / "firmware-2.0.0.bin").write_bytes(os.urandom(self.fw_size))
        self.ws_port = self.ws_port or free_port()
        self.web_port = free_port() if self.web else 0
        self.app = FountainAppServer(registry(self.n_devices), self.fwdir,
                                     ws_host="127.0.0.1", ws_port=self.ws_port,
                                     http_host="127.0.0.1", http_port=0,
                                     public_host="127.0.0.1", web_enabled=self.web,
                                     web_host="127.0.0.1", web_port=self.web_port,
                                     device_log_dir=self.logdir,
                                     log_poll_fast_s=self.log_poll, log_poll_slow_s=self.log_poll,
                                     history_poll_s=self.hist_poll)
        self._serve = self.app.serve()
        await self._serve.__aenter__()
        if self.with_proxy:
            self.proxy = await ChaosProxy("127.0.0.1", self.ws_port).start()
        return self

    async def __aexit__(self, *exc):
        if self.proxy:
            await self.proxy.stop()
        await self._serve.__aexit__(None, None, None)
        fpsrv.HEARTBEAT_TIMEOUT_MS = self._saved["hb"]
        fpsrv.WATCHDOG_INTERVAL_S = self._saved["wd"]
        fpsess.DeviceSession.HANDSHAKE_TIMEOUT_S = self._saved["hs"]
        sapp.IDLE_TIMEOUT_SLOW_MS = self._saved["slow"]
        self._tmp.cleanup()
        # Restliche Tasks (Poller/Close-Tasks) sauber beenden.
        if not self.cancel_pending:
            return
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    @property
    def uri(self) -> str:
        port = self.proxy.port if self.proxy else self.ws_port
        return f"ws://127.0.0.1:{port}/ws"

    @property
    def direct_uri(self) -> str:
        return f"ws://127.0.0.1:{self.ws_port}/ws"

    def make_dev(self, did: str = DID, *, via_proxy: bool = True, **kw):
        from robustness.faulty_device import FaultyDevice
        uri = self.uri if via_proxy else self.direct_uri
        serial = SERIAL if did == DID else f"FNT-{device_ids(self.n_devices).index(did):06d}"
        kw.setdefault("report_interval", 0.3)
        kw.setdefault("fw_version", "1.0.0")
        return FaultyDevice(uri, device_id=did, serial=serial, token=TOKEN,
                            key_hex=KEY_HEX, **kw)

    async def wait_online(self, did: str = DID, timeout: float = 5.0):
        return await wait_for(lambda: (s := self.app.sessions.get(did)) and s.negotiated,
                              timeout, what=f"{did} online")

    async def wait_offline(self, did: str = DID, timeout: float = 5.0):
        return await wait_for(lambda: did not in self.app.sessions and
                              self.app.device_state.get(did, {}).get("online") is False,
                              timeout, what=f"{did} offline")

    def state(self, did: str = DID) -> dict:
        return self.app.device_state.get(did, {})

    def task_count(self) -> int:
        return len([t for t in asyncio.all_tasks() if not t.done()])

    def task_names(self) -> list[str]:
        out = []
        for t in asyncio.all_tasks():
            if t.done():
                continue
            try:
                out.append(t.get_coro().__qualname__)
            except Exception:  # noqa: BLE001
                out.append(repr(t))
        return sorted(out)


@pytest.fixture
def testbed():
    return Testbed
