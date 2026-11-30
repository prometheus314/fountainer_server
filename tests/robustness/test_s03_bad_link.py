# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda

"""S3 / S4 / S13 - bad link (latency, jitter, throttling, packet
splitting, outage), flapping, reconnect storm. All of it via the
ChaosProxy between device and server."""
import asyncio
import random
import time

import pytest

from robustness.conftest import Testbed, DID, device_ids, run_async, wait_for
from robustness.faulty_device import reconnect_forever

LOGS = [{"s": i, "u": 100 * i, "ev": 100 + i, "mod": 1, "lvl": 3, "t": "x" * 40}
        for i in range(1, 65)]


async def _s3_latency_ok():
    # Watchdog window as in production (20 s): the first telemetry only
    # arrives one latency after the handshake.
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
        await asyncio.sleep(2.5)                     # watchdog must not trip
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
        assert 4.5 <= dt <= 6.5, dt                 # RPC timeout 5 s
        # The (late) reply arrives later and is discarded, the session
        # stays up.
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
        # 64 records (~5 KiB) arrive fragmented and throttled.
        await wait_for(lambda: len(tb.state().get("logs", [])) >= 64, 15, what="64 log records")
        stop.set(); task.cancel()


def test_s3_packet_splitting_and_throttle_full_flow():
    run_async(_s3_chunking_and_throttle())


async def _s3_blackhole_s2c_then_recover():
    # Outage only in direction server->device: telemetry keeps flowing
    # (watchdog happy), but log_read/history_read do not reach the device ->
    # RPC timeout 10 s. Afterwards the link is good again.
    async with Testbed(with_proxy=True, heartbeat_timeout_ms=30_000, log_poll=0.2, hist_poll=0.2) as tb:
        dev = tb.make_dev(log_records=LOGS[:4])
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await wait_for(lambda: dev.counters.get("log_read", 0) >= 1 and
                       dev.counters.get("history_read", 0) >= 1, 5, what="first polls")
        tb.proxy.set(blackhole="s2c")
        await asyncio.sleep(11.0)                   # > log_read/history_read timeout
        tb.proxy.set(blackhole=False)
        assert DID in tb.app.sessions and tb.state()["online"] is True, "watchdog kicked a device that kept sending"
        n_log = dev.counters.get("log_read", 0)
        n_hist = dev.counters.get("history_read", 0)
        # The retry poll sent during the outage is stuck for up to a full
        # RPC timeout (10 s); after that both pollers must deliver again.
        # Without the fix the counters stay put permanently.
        try:
            await wait_for(lambda: dev.counters.get("log_read", 0) > n_log and
                           dev.counters.get("history_read", 0) > n_hist, 13,
                           what="log/history pollers active again after RPC timeout")
        finally:
            stop.set(); task.cancel()


# Fixed: S-03d (see FINDINGS.md)
def test_s3_blackhole_pollers_resume_after_link_recovers():
    run_async(_s3_blackhole_s2c_then_recover())


async def _s3_blackhole_both_watchdog():
    async with Testbed(with_proxy=True) as tb:
        dev = tb.make_dev()
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        tb.proxy.set(blackhole=True)                # outage in both directions
        t0 = time.monotonic()
        await tb.wait_offline(timeout=6)            # watchdog (1.5 s window) instead of ping timeout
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
        await asyncio.sleep(3.0)                    # wait out the connect burst (config fetch, first polls)
        baseline_tasks = tb.task_count()            # footprint of ONE stable session
        tb.proxy.flap(1.0)
        await asyncio.sleep(8.0)                    # ~8 disconnects
        tb.proxy.flap(0)
        await tb.wait_online(timeout=5)
        await asyncio.sleep(3.5)                    # let old pollers/config fetches run out
        assert len(disconnects) >= 4, disconnects
        assert tb.proxy.stats.connections >= 5
        assert len(tb.app.sessions) == 1 and tb.state()["online"] is True
        # Command goes through after the flapping.
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        assert res["status"] == "applied"
        # No task leaks: per session exactly pollers/watchdog, no leftovers.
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
            # 4 rounds: connect, hold briefly, hard-cut; the 5th round stays.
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
        # Every device still answers an RPC.
        results = await asyncio.gather(*(tb.app.command(d, "set_state", target_state="Auto") for d in ids))
        assert all(r["status"] == "applied" for r in results)
        for s in stops.values():
            s.set()


def test_s13_reconnect_storm_20_devices():
    run_async(_s13_reconnect_storm(), timeout=90)
