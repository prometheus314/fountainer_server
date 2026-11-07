# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""S5 / S10 — Verhalten waehrend das Geraet offline ist (REST/Kommandos,
keine Pufferung), Nachlieferung der Historie beim Reconnect, Server-Neustart."""
import asyncio

import aiohttp
import pytest

from robustness.conftest import Testbed, DID, run_async, wait_for, free_port
from robustness.faulty_device import reconnect_forever

HIST = [[seq, 1000 * seq, 2400 + seq, 1] for seq in range(1, 6)]


async def _s5_offline_commands_not_buffered():
    async with Testbed(web=True) as tb:
        # Nie verbunden: KeyError (-> REST 409), nichts wird gepuffert.
        with pytest.raises(KeyError):
            await tb.app.command(DID, "set_state", target_state="Auto")
        with pytest.raises(KeyError):
            await tb.app.dp_write(DID, {"Fon_Max_On_Time": 1})
        base = f"http://127.0.0.1:{tb.web_port}"
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            async with s.post(f"{base}/login", data={"username": "admin", "password": "admin"},
                              allow_redirects=False) as r:
                assert r.status in (302, 303, 200)
            async with s.post(f"{base}/api/command",
                              json={"device_id": DID, "command": "set_state", "target_state": "On"}) as r:
                assert r.status == 409, await r.text()
            async with s.get(f"{base}/api/devices") as r:
                assert r.status == 200
                devs = await r.json()
                row = next(d for d in devs["devices"] if d["device_id"] == DID) if isinstance(devs, dict) else None
                assert row is None or not row.get("online")
        # Verbinden: das Geraet bekommt KEIN nachgeliefertes Kommando.
        dev = tb.make_dev()
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await asyncio.sleep(0.8)
        assert dev.counters.get("command", 0) == 0 and dev.counters.get("dp_write", 0) == 0
        # Offline nach Trennung: 409 ebenfalls, Schatten zeigt online=False.
        dev.hard_close(); task.cancel()
        await tb.wait_offline()
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
            async with s.post(f"{base}/login", data={"username": "admin", "password": "admin"},
                              allow_redirects=False):
                pass
            async with s.post(f"{base}/api/dp_read", json={"device_id": DID, "names": []}) as r:
                assert r.status == 409


def test_s5_offline_rest_409_and_no_buffering():
    run_async(_s5_offline_commands_not_buffered())


async def _s5_history_backfill_after_reconnect():
    async with Testbed(hist_poll=0.2) as tb:
        dev = tb.make_dev(hist_samples=list(HIST))
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await wait_for(lambda: tb.state().get("hist_seq") == 5, 6, what="cursor 5")
        dev.hard_close(); task.cancel()
        await tb.wait_offline()
        # Waehrend offline sammelt das Geraet weiter (6..8); gleicher boot_id.
        dev2 = tb.make_dev(hist_samples=HIST + [[s, 1000 * s, 2400 + s, 1] for s in (6, 7, 8)])
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        await wait_for(lambda: tb.state().get("hist_seq") == 8, 6, what="cursor 8")
        seqs = [h["seq"] for h in tb.state()["hist"] if "seq" in h]
        assert seqs == [1, 2, 3, 4, 5, 6, 7, 8], seqs
        # Der erste history_read nach dem Reconnect fragte ab seq 5 (kein Doppelabruf).
        stop2.set(); t2.cancel()
        # Neuer boot_id (Geraet rebootet): Cursor zurueck, Ring ab 1 erneut.
        dev3 = tb.make_dev(hist_samples=[[s, 1000 * s, 2000 + s, 1] for s in (1, 2, 3)], boot_id=0xBEEF)
        stop3 = asyncio.Event()
        t3 = asyncio.create_task(dev3.run(stop=stop3))
        await tb.wait_online()
        await wait_for(lambda: tb.state().get("hist_boot") == 0xBEEF and tb.state().get("hist_seq") == 3, 6,
                       what="new boot cursor")
        assert len([h for h in tb.state()["hist"] if "seq" in h]) == 11
        stop3.set(); t3.cancel()


def test_s5_history_backfill_and_boot_id_reset():
    run_async(_s5_history_backfill_after_reconnect())


async def _s10_server_restart():
    port = free_port()
    dev = None
    stop = asyncio.Event()
    async with Testbed(ws_port=port, hist_poll=0.2, cancel_pending=False) as tb:
        dev = tb.make_dev(hist_samples=list(HIST))
        loop_task = asyncio.create_task(reconnect_forever(dev, stop, backoff_s=0.3))
        await tb.wait_online()
        await wait_for(lambda: tb.state().get("hist_seq") == 5, 6, what="cursor 5")
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        assert res["status"] == "applied"
    # Server weg: Geraet sieht die Trennung und versucht weiter.
    await asyncio.sleep(1.0)
    async with Testbed(ws_port=port, hist_poll=0.2) as tb2:
        await tb2.wait_online(timeout=8)
        # Neuer Prozess hat keinen Cursor -> Historie wird ab 1 nachgeladen,
        # Server-seitig ohne Duplikate, da der Chart-Puffer ebenfalls neu ist.
        await wait_for(lambda: tb2.state().get("hist_seq") == 5, 12, what="cursor 5 again")
        assert [h["seq"] for h in tb2.state()["hist"] if "seq" in h] == [1, 2, 3, 4, 5]
        res = await tb2.app.command(DID, "set_state", target_state="Off")
        assert res["status"] == "applied"
        stop.set(); dev.hard_close()
        await asyncio.wait_for(loop_task, 5)


def test_s10_server_restart_device_reconnects_and_backfills():
    run_async(_s10_server_restart())
