# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""S3 / S4 / S13 — schlechte Verbindung (Latenz, Jitter, Drosselung,
Paket-Teilung, Funkloch), Flapping, Reconnect-Sturm. Alles ueber den
ChaosProxy zwischen Geraet und Server."""
import asyncio
import random
import time

import pytest

from robustness.conftest import Testbed, DID, device_ids, run_async, wait_for
from robustness.faulty_device import reconnect_forever

LOGS = [{"s": i, "u": 100 * i, "ev": 100 + i, "mod": 1, "lvl": 3, "t": "x" * 40}
        for i in range(1, 65)]


async def _s3_latency_ok():
    # Watchdog-Fenster wie in Produktion (20 s): die erste Telemetrie kommt
    # erst eine Latenz nach dem Handshake an.
    async with Testbed(with_proxy=True, handshake_timeout_s=15, heartbeat_timeout_ms=20_000) as tb:
        tb.proxy.set(latency_s=1.0, jitter_s=0.2)
        dev = tb.make_dev()
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online(timeout=15)
        t0 = time.monotonic()
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        rtt = time.monotonic() - t0
        assert res["status"] == "applied" and 1.8 <= rtt <= 4.9, rtt
        res = await tb.app.dp_write(DID, {"Fon_Max_On_Time": 240})
        assert res["status"] == "applied"
        await asyncio.sleep(2.5)                     # Watchdog darf nicht kippen
        assert tb.state()["online"] is True and DID in tb.app.sessions
        stop.set(); task.cancel()


def test_s3_latency_1s_rpcs_succeed_watchdog_quiet():
    run_async(_s3_latency_ok())


async def _s3_latency_timeout():
    async with Testbed(with_proxy=True, handshake_timeout_s=15, heartbeat_timeout_ms=20_000) as tb:
        tb.proxy.set(latency_s=3.0)
        dev = tb.make_dev()
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online(timeout=20)
        t0 = time.monotonic()
        with pytest.raises((asyncio.TimeoutError, TimeoutError)):
            await tb.app.command(DID, "set_state", target_state="Auto")
        dt = time.monotonic() - t0
        assert 4.5 <= dt <= 6.5, dt                 # RPC-Timeout 5 s
        # Die (verspaetete) Antwort trifft spaeter ein und wird verworfen,
        # die Session bleibt bestehen.
        tb.proxy.set(latency_s=0.0)
        await asyncio.sleep(3.5)
        assert DID in tb.app.sessions and tb.state()["online"] is True
        res = await tb.app.command(DID, "set_state", target_state="Off")
        assert res["status"] == "applied"
        stop.set(); task.cancel()


def test_s3_latency_3s_rpc_times_out_session_survives():
    run_async(_s3_latency_timeout())


async def _s3_chunking_and_throttle():
    async with Testbed(with_proxy=True, handshake_timeout_s=15) as tb:
        tb.proxy.set(chunk=7, latency_s=0.02, bandwidth_bps=20_000)
        dev = tb.make_dev(log_records=LOGS)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online(timeout=15)
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        assert res["status"] == "applied"
        rep = await tb.app.dp_read(DID, [])
        assert rep["dp"]["Device_SW_Version"] == "1.0.0"
        # 64 Records (~5 KiB) kommen gestueckelt und gedrosselt an.
        await wait_for(lambda: len(tb.state().get("logs", [])) >= 64, 15, what="64 log records")
        stop.set(); task.cancel()


def test_s3_packet_splitting_and_throttle_full_flow():
    run_async(_s3_chunking_and_throttle())


async def _s3_blackhole_s2c_then_recover():
    # Funkloch nur Richtung Server->Geraet: Telemetrie fliesst weiter (Watchdog
    # zufrieden), aber log_read/history_read erreichen das Geraet nicht ->
    # RPC-Timeout 10 s. Danach ist der Link wieder gut.
    async with Testbed(with_proxy=True, heartbeat_timeout_ms=30_000, log_poll=0.2, hist_poll=0.2) as tb:
        dev = tb.make_dev(log_records=LOGS[:4])
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await wait_for(lambda: dev.counters.get("log_read", 0) >= 1 and
                       dev.counters.get("history_read", 0) >= 1, 5, what="first polls")
        tb.proxy.set(blackhole="s2c")
        await asyncio.sleep(11.0)                   # > log_read/history_read Timeout
        tb.proxy.set(blackhole=False)
        assert DID in tb.app.sessions and tb.state()["online"] is True, "watchdog kicked a device that kept sending"
        n_log = dev.counters.get("log_read", 0)
        n_hist = dev.counters.get("history_read", 0)
        await asyncio.sleep(2.0)
        try:
            assert dev.counters.get("log_read", 0) > n_log, "log poller dead after one RPC timeout"
            assert dev.counters.get("history_read", 0) > n_hist, "history poller dead after one RPC timeout"
        finally:
            stop.set(); task.cancel()


@pytest.mark.xfail(strict=True, reason="S-03d: ein einzelner RPC-Timeout (Funkloch 10 s) "
                   "beendet _poll_logs/_poll_history fuer die gesamte Session-Dauer; "
                   "Logs/Historie werden bis zum naechsten Reconnect nicht mehr abgeholt")
def test_s3_blackhole_pollers_resume_after_link_recovers():
    run_async(_s3_blackhole_s2c_then_recover())


async def _s3_blackhole_both_watchdog():
    async with Testbed(with_proxy=True) as tb:
        dev = tb.make_dev()
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        tb.proxy.set(blackhole=True)                # Funkloch beide Richtungen
        t0 = time.monotonic()
        await tb.wait_offline(timeout=6)            # Watchdog (1.5 s Fenster) statt Ping-Timeout
        assert time.monotonic() - t0 < 4.0
        tb.proxy.set(blackhole=False)
        task.cancel()
        stop.set()


def test_s3_total_blackhole_detected_by_heartbeat_watchdog():
    run_async(_s3_blackhole_both_watchdog())


async def _s4_flapping():
    async with Testbed(with_proxy=True) as tb:
        dev = tb.make_dev()
        stop = asyncio.Event()
        disconnects = []
        orig = tb.app._on_disconnect

        async def count_disc(session, msg):
            disconnects.append(time.monotonic())
            await orig(session, msg)
        tb.app.srv._callbacks["__disconnect__"] = count_disc
        loop_task = asyncio.create_task(reconnect_forever(dev, stop, backoff_s=0.2))
        await tb.wait_online()
        await asyncio.sleep(3.0)                    # Connect-Burst (Config-Fetch, erste Polls) abwarten
        baseline_tasks = tb.task_count()            # Fussabdruck EINER stabilen Session
        tb.proxy.flap(1.0)
        await asyncio.sleep(8.0)                    # ~8 Trennungen
        tb.proxy.flap(0)
        await tb.wait_online(timeout=5)
        await asyncio.sleep(3.5)                    # alte Poller/Config-Fetches auslaufen lassen
        assert len(disconnects) >= 4, disconnects
        assert tb.proxy.stats.connections >= 5
        assert len(tb.app.sessions) == 1 and tb.state()["online"] is True
        # Kommando geht nach dem Flapping durch.
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        assert res["status"] == "applied"
        # Keine Task-Leaks: pro Session genau Poller/Watchdog, keine Leichen.
        leaked = tb.task_count() - baseline_tasks
        assert leaked <= 1, f"{leaked} tasks more than one stable session after flapping: {tb.task_names()}"
        stop.set()
        dev.hard_close()
        await asyncio.wait_for(loop_task, 5)


def test_s4_flapping_every_second_recovers_without_leaks():
    run_async(_s4_flapping())


async def _s13_reconnect_storm():
    n = 20
    async with Testbed(n_devices=n, with_proxy=False) as tb:
        rng = random.Random(7)
        ids = device_ids(n)
        stops = {did: asyncio.Event() for did in ids}
        devs = {did: tb.make_dev(did, via_proxy=False) for did in ids}

        async def storm(did):
            # 4 Runden: verbinden, kurz halten, hart trennen; 5. Runde bleibt.
            for round_ in range(4):
                d = tb.make_dev(did, via_proxy=False)
                s = asyncio.Event()
                t = asyncio.create_task(d.run(stop=s))
                await wait_for(lambda: (ss := tb.app.sessions.get(did)) and ss.negotiated, 10)
                await asyncio.sleep(rng.uniform(0.05, 0.4))
                d.hard_close()
                t.cancel()
                await asyncio.sleep(rng.uniform(0.0, 0.2))
            asyncio.create_task(devs[did].run(stop=stops[did]))

        t0 = time.monotonic()
        await asyncio.gather(*(storm(d) for d in ids))
        await wait_for(lambda: len(tb.app.sessions) == n and
                       all(s.negotiated for s in tb.app.sessions.values()), 15, what="all online")
        dt = time.monotonic() - t0
        assert dt < 30, dt
        # Jedes Geraet antwortet noch auf einen RPC.
        results = await asyncio.gather(*(tb.app.command(d, "set_state", target_state="Auto") for d in ids))
        assert all(r["status"] == "applied" for r in results)
        for s in stops.values():
            s.set()


def test_s13_reconnect_storm_20_devices():
    run_async(_s13_reconnect_storm(), timeout=90)
