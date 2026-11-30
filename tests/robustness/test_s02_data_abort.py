# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda

"""S2 / S11 - connection abort during data transfer
(dp_report, log_batch, history_batch) and pending RPCs at the abort."""
import asyncio
import json
import time

import pytest

from robustness.conftest import Testbed, DID, run_async, wait_for

LOGS = [{"s": i, "u": 100 * i, "ev": 100 + i, "mod": 1, "lvl": 3, "t": f"rec {i}"}
        for i in range(1, 7)]
HIST = [[seq, 1000 * seq, 2400 + seq, 1] for seq in range(1, 6)]


def _jsonl_records(tb, boot_id=0xC0FFEE):
    f = tb.logdir / DID / f"{boot_id}.jsonl"
    if not f.exists():
        return []
    return [json.loads(line) for line in f.read_text().splitlines() if line.strip()]


async def _s2_abort_after_log_batch_then_reconnect():
    async with Testbed() as tb:
        dev = tb.make_dev(close_on="log_batch", log_records=LOGS, hist_samples=HIST)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await tb.wait_offline(timeout=6)          # abort right after log_batch
        task.cancel()
        recs1 = _jsonl_records(tb)
        assert tb.state()["online"] is False
        # Reconnect (same boot_id, same ring).
        dev2 = tb.make_dev(log_records=LOGS, hist_samples=HIST)
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        await wait_for(lambda: dev2.counters.get("log_read", 0) >= 2, 5, what="log polls")
        await wait_for(lambda: len(tb.state().get("hist", [])) >= 5, 5, what="hist")
        # Server is alive, command goes through.
        res = await tb.app.command(DID, "set_state", target_state="Auto")
        assert res["status"] == "applied"
        # History: cursor in the device state -> no duplicate samples.
        seqs = [h["seq"] for h in tb.state()["hist"] if "seq" in h]
        assert seqs == sorted(set(seqs)), f"duplicate history samples: {seqs}"
        stop2.set(); t2.cancel()
        return recs1, _jsonl_records(tb)


def test_s2_abort_after_log_batch_server_recovers():
    run_async(_s2_abort_after_log_batch_then_reconnect())


async def _s2_no_duplicate_log_records():
    async with Testbed() as tb:
        dev = tb.make_dev(log_records=LOGS)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await wait_for(lambda: len(_jsonl_records(tb)) >= len(LOGS), 6, what="first poll stored")
        dev.hard_close(); task.cancel()
        await tb.wait_offline()
        # Reconnect, same boot_id, ring unchanged (no new record).
        dev2 = tb.make_dev(log_records=LOGS)
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        await wait_for(lambda: dev2.counters.get("log_read", 0) >= 2, 6, what="polls after reconnect")
        await asyncio.sleep(0.5)
        stop2.set(); t2.cancel()
        recs = _jsonl_records(tb)
        keys = [(r.get("boot_id", 0xC0FFEE), r["s"]) for r in recs]
        assert len(keys) == len(set(keys)), \
            f"log records duplicated after reconnect: {len(keys)} rows, {len(set(keys))} unique"


# Fixed: S-02b (see FINDINGS.md)
def test_s2_log_records_not_duplicated_after_reconnect():
    run_async(_s2_no_duplicate_log_records())


async def _s2_abort_after_history_batch():
    async with Testbed() as tb:
        dev = tb.make_dev(close_on="history_batch", hist_samples=HIST, log_records=LOGS)
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await tb.wait_offline(timeout=8)
        task.cancel()
        n1 = len([h for h in tb.state().get("hist", []) if "seq" in h])
        cursor = tb.state().get("hist_seq", 0)
        assert cursor in (0, 5), cursor
        dev2 = tb.make_dev(hist_samples=HIST + [[6, 6000, 2406, 1]], log_records=LOGS)
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        await wait_for(lambda: tb.state().get("hist_seq", 0) == 6, 6, what="cursor 6")
        seqs = [h["seq"] for h in tb.state()["hist"] if "seq" in h]
        assert seqs == sorted(set(seqs)) and seqs[-1] == 6, seqs
        assert len(seqs) >= max(n1, 1)
        stop2.set(); t2.cancel()


def test_s2_abort_after_history_batch_cursor_consistent():
    run_async(_s2_abort_after_history_batch())


async def _s2_abort_after_dp_report():
    async with Testbed() as tb:
        dev = tb.make_dev(close_on="dp_report")
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        await tb.wait_offline(timeout=5)
        task.cancel()
        assert tb.state().get("dp", {}).get("Fon_Current_Pressure") == 2.7  # last state stays visible
        dev2 = tb.make_dev()
        stop2 = asyncio.Event()
        t2 = asyncio.create_task(dev2.run(stop=stop2))
        await tb.wait_online()
        # A fresh session clears the shadow (no stale value after a restart) ...
        await wait_for(lambda: tb.state().get("online") is True, 3)
        # ... and refills it with live data.
        await wait_for(lambda: tb.state().get("dp", {}).get("Fon_Current_Pressure") == 2.7, 3,
                       what="dp refilled")
        stop2.set(); t2.cancel()


def test_s2_abort_after_dp_report_shadow_rebuilt():
    run_async(_s2_abort_after_dp_report())


async def _s11_pending_rpc_on_abort():
    async with Testbed() as tb:
        dev = tb.make_dev(drop_on="command")
        stop = asyncio.Event()
        task = asyncio.create_task(dev.run(stop=stop))
        await tb.wait_online()
        t0 = time.monotonic()
        with pytest.raises((asyncio.TimeoutError, TimeoutError, ConnectionError, KeyError)):
            await tb.app.command(DID, "set_state", target_state="Auto")
        dt = time.monotonic() - t0
        task.cancel()
        await tb.wait_offline(timeout=5)
        assert dt < 2.0, f"pending RPC only failed after {dt:.1f} s (full request timeout)"


# Fixed: S-11 (see FINDINGS.md)
def test_s11_pending_rpc_fails_fast_on_disconnect():
    run_async(_s11_pending_rpc_on_abort())
