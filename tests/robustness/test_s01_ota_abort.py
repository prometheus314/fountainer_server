# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""S1 / S12 / S15 — Verbindungsabbruch waehrend OTA, OTA-Sonderfaelle,
Firmware-HTTP-Robustheit."""
import asyncio
import socket
import time
import urllib.request

import pytest

from robustness.conftest import Testbed, DID, run_async, wait_for
import server.http_firmware as hf


async def _s1_ws_abort_after_downloading():
    async with Testbed(fw_image=True) as tb:
        dev = tb.make_dev(ota_abort="after_downloading")
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await asyncio.wait_for(dev.ota_downloading.wait(), 5)
        # Geraet bricht die WS-Verbindung mitten im Download ab.
        await tb.wait_offline(timeout=5)
        st = tb.state()
        assert st.get("ota_status", {}).get("state") == "downloading", st.get("ota_status")
        task.cancel()
        # Reconnect als "wiederbelebtes" Geraet (alte Version): Server bietet
        # erneut an, Download laeuft diesmal durch -> applied, Version 2.0.0.
        dev2 = tb.make_dev()
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        await asyncio.wait_for(dev2.ota_done.wait(), 10)
        assert dev2.ota_result["ok"] and dev2.fw_version == "2.0.0"
        await wait_for(lambda: tb.state().get("ota_status", {}).get("state") == "applied", 3,
                       what="ota_status applied")
        assert dev2.counters.get("ota_available") == 1
        stop2.set(); t2.cancel()


def test_s1_ws_abort_during_download_then_reoffer():
    run_async(_s1_ws_abort_after_downloading())


async def _s1_stale_downloading_blocks_pollers():
    async with Testbed(fw_image=True, log_poll=0.2, hist_poll=0.2) as tb:
        dev = tb.make_dev(ota_abort="after_downloading")
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await asyncio.wait_for(dev.ota_downloading.wait(), 5)
        await tb.wait_offline(timeout=5)
        task.cancel()
        # Reconnect, aber das Geraet ignoriert das erneute ota_available
        # (z. B. Firmware verweigert nach Fehlversuch). Der Schatten haelt
        # noch "downloading" aus der ALTEN Session -> Log-/Historien-Poller
        # pausieren, obwohl kein Download laeuft.
        dev2 = tb.make_dev(ota_ignore=True)
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        # Die Poller starten erst nach dem Connect-Burst (3 s bzw. 4 s), ohne
        # Fix pausieren sie danach endlos in der 2-s-Schleife.
        try:
            await wait_for(lambda: dev2.counters.get("log_read", 0) >= 1 and
                           dev2.counters.get("history_read", 0) >= 1, 8,
                           what="log/history poll nach Reconnect "
                                "(Poller pausieren wegen veraltetem ota_status=downloading?)")
            assert tb.state().get("ota_status") is None       # Schatten bereinigt
        finally:
            stop2.set(); t2.cancel()


# Behoben: S-01b (siehe FINDINGS.md)
def test_s1_stale_downloading_blocks_pollers_after_reconnect():
    run_async(_s1_stale_downloading_blocks_pollers())


async def _s1_http_partial_download():
    async with Testbed(fw_image=True, fw_size=512 * 1024) as tb:
        dev = tb.make_dev(ota_abort="partial", ota_partial_bytes=4096)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await asyncio.wait_for(dev.ota_done.wait(), 10)
        assert dev.ota_result["partial"] == 4096
        await wait_for(lambda: tb.state().get("ota_status", {}).get("state") == "failed", 3,
                       what="ota_status failed")
        # Der Firmware-HTTP-Server lebt weiter und liefert das Image komplett.
        url = tb.app.firmware_url("firmware-2.0.0.bin")
        body = await asyncio.get_event_loop().run_in_executor(
            None, lambda: urllib.request.urlopen(url, timeout=5).read())
        assert len(body) == 512 * 1024
        assert tb.app.http._thread.is_alive()
        # Session ist unberuehrt: ein Kommando geht durch.
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        assert res["status"] == "applied"
        stop.set(); task.cancel()


def test_s1_http_download_aborted_midstream_server_keeps_serving():
    run_async(_s1_http_partial_download())


async def _s12_ota_cancel_ignored_and_hold():
    async with Testbed(fw_image=True) as tb:
        dev = tb.make_dev(ota_ignore=True)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await wait_for(lambda: dev.counters.get("ota_available") == 1, 3, what="offer")
        # ota_cancel (signiert) -> Geraet quittiert nicht; Server-Schatten bleibt.
        await tb.app.sessions[DID].send("ota_cancel", {"reason": "admin"})
        await wait_for(lambda: dev.counters.get("ota_cancel") == 1, 3, what="cancel rx")
        await asyncio.sleep(0.3)
        assert "ota_status" not in tb.state()          # nichts gemeldet
        res = await tb.app.command(DID, "set_state", target_state="Off")
        assert res["status"] == "applied"               # Session intakt
        stop.set(); task.cancel()
        # ota_hold: kein Angebot trotz neuerem Image.
        tb.app.registry.get(DID).ota_hold = True
        dev2 = tb.make_dev()
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        await wait_for(lambda: dev2.counters.get("ota_none") == 1, 3, what="ota_none")
        assert dev2.counters.get("ota_available", 0) == 0
        stop2.set(); t2.cancel()


def test_s12_ota_cancel_is_fire_and_forget_and_hold_blocks_offer():
    run_async(_s12_ota_cancel_ignored_and_hold())


async def _s15_http_slow_loris_and_no_range(monkeypatch):
    monkeypatch.setattr(hf._QuietHandler, "timeout", 1)
    async with Testbed(fw_image=True, fw_size=64 * 1024) as tb:
        port = tb.app.http.bound_port
        # Slow-Loris: verbinden, nichts senden. Handler-Timeout (1 s) raeumt auf.
        loris = socket.create_connection(("127.0.0.1", port))
        t0 = time.monotonic()
        loop = asyncio.get_event_loop()
        loris.settimeout(5)
        closed = await loop.run_in_executor(None, loris.recv, 16)
        assert closed == b"" and time.monotonic() - t0 < 3.0, "stalled client not reaped"
        loris.close()
        # Danach normaler Download: 200 + volle Groesse.
        url = tb.app.firmware_url("firmware-2.0.0.bin")
        body = await loop.run_in_executor(None, lambda: urllib.request.urlopen(url, timeout=5).read())
        assert len(body) == 64 * 1024
        # Kein Range-Support (kein Resume): Range-Header -> 200 mit vollem Body.
        req = urllib.request.Request(url, headers={"Range": "bytes=0-99"})
        resp = await loop.run_in_executor(None, lambda: urllib.request.urlopen(req, timeout=5))
        assert resp.status == 200 and len(resp.read()) == 64 * 1024


def test_s15_firmware_http_slow_loris_reaped_and_no_resume(monkeypatch):
    run_async(_s15_http_slow_loris_and_no_range(monkeypatch))
