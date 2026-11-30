# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda

"""S1 / S12 / S15 - connection abort during OTA, OTA special cases,
firmware HTTP robustness."""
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
        # Device aborts the WS connection in the middle of the download.
        await tb.wait_offline(timeout=5)
        st = tb.state()
        assert st.get("ota_status", {}).get("state") == "downloading", st.get("ota_status")
        task.cancel()
        # Reconnect as a "revived" device (old version): server offers again,
        # this time the download completes -> applied, version 2.0.0.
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
        # Reconnect, but the device ignores the renewed ota_available
        # (e.g. firmware refuses after a failed attempt). The shadow still
        # holds "downloading" from the OLD session -> log/history pollers
        # pause although no download is running.
        dev2 = tb.make_dev(ota_ignore=True)
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        # The pollers only start after the connect burst (3 s / 4 s); without
        # the fix they then pause forever in the 2 s loop.
        try:
            await wait_for(lambda: dev2.counters.get("log_read", 0) >= 1 and
                           dev2.counters.get("history_read", 0) >= 1, 8,
                           what="log/history poll after reconnect "
                                "(pollers paused due to stale ota_status=downloading?)")
            assert tb.state().get("ota_status") is None       # shadow cleaned up
        finally:
            stop2.set(); t2.cancel()


# Fixed: S-01b (see FINDINGS.md)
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
        # The firmware HTTP server stays alive and serves the complete image.
        url = tb.app.firmware_url("firmware-2.0.0.bin")
        body = await asyncio.get_event_loop().run_in_executor(
            None, lambda: urllib.request.urlopen(url, timeout=5).read())
        assert len(body) == 512 * 1024
        assert tb.app.http._thread.is_alive()
        # Session is unaffected: a command goes through.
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
        # ota_cancel (signed) -> device does not acknowledge; server shadow stays.
        await tb.app.sessions[DID].send("ota_cancel", {"reason": "admin"})
        await wait_for(lambda: dev.counters.get("ota_cancel") == 1, 3, what="cancel rx")
        await asyncio.sleep(0.3)
        assert "ota_status" not in tb.state()          # nothing reported
        res = await tb.app.command(DID, "set_state", target_state="Off")
        assert res["status"] == "applied"               # session intact
        stop.set(); task.cancel()
        # ota_hold: no offer despite a newer image.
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
        # Slow loris: connect, send nothing. Handler timeout (1 s) cleans up.
        loris = socket.create_connection(("127.0.0.1", port))
        t0 = time.monotonic()
        loop = asyncio.get_event_loop()
        loris.settimeout(5)
        closed = await loop.run_in_executor(None, loris.recv, 16)
        assert closed == b"" and time.monotonic() - t0 < 3.0, "stalled client not reaped"
        loris.close()
        # Afterwards a normal download: 200 + full size.
        url = tb.app.firmware_url("firmware-2.0.0.bin")
        body = await loop.run_in_executor(None, lambda: urllib.request.urlopen(url, timeout=5).read())
        assert len(body) == 64 * 1024
        # No Range support (no resume): Range header -> 200 with the full body.
        req = urllib.request.Request(url, headers={"Range": "bytes=0-99"})
        resp = await loop.run_in_executor(None, lambda: urllib.request.urlopen(req, timeout=5))
        assert resp.status == 200 and len(resp.read()) == 64 * 1024


def test_s15_firmware_http_slow_loris_reaped_and_no_resume(monkeypatch):
    run_async(_s15_http_slow_loris_and_no_range(monkeypatch))
