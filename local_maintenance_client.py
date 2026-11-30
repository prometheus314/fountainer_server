#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda
"""local_maintenance_client.py — maintenance access to the LOCAL WSS server of a
Fountainer device (firmware_server.md).

    python3 local_maintenance_client.py --host <device-ip> [--read Name ...]
    python3 local_maintenance_client.py --host <ip> --full        # full snapshot
    python3 local_maintenance_client.py --host <ip> --write K=V   # read-only: "rejected"
    python3 local_maintenance_client.py --host <ip> --script-put pump_scenarios.js --activate
    python3 local_maintenance_client.py --host <ip> --log-read --script-log   # PASS/FAIL lines

Roles: transport CLIENT (websockets.connect), but Fountain SERVER — the
existing fountain_proto.DeviceSession performs the complete handshake
(hello -> hello_ack -> verify ota_check proof -> ota_none) unchanged.

Differences from the cloud server:
- Port 4443, NO bearer header, no device_id query (identity via mTLS
  + the device's hello).
- CA pinning, but NO hostname verification (the device IP is assigned by
  DHCP; the SAN only carries the optional mDNS name <device_id>.local).
"""
import argparse
import asyncio
import json
import ssl
import sys
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fountain_proto.devices import DeviceRegistry            # noqa: E402
from fountain_proto.session import DeviceSession             # noqa: E402

ROOT = Path(__file__).resolve().parent
CA_DIR = ROOT.parent / "DO_NOT_COMMIT" / "CA"


def tls_context(ca: Path, cert: Path, key: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(ca))
    ctx.check_hostname = False           # CA pinning instead of hostname (see above)
    ctx.load_cert_chain(str(cert), str(key))
    return ctx


async def recv_loop(ws, sess: DeviceSession):
    """Like FountainServer._recv_loop — resolves the _pending futures."""
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            await sess._dispatch(msg)
    except websockets.ConnectionClosed:
        pass


# Scripting events (logging.h LOG_EVT_SCRIPT_*), module 10.
SCRIPT_EVENTS = {1000: "script saved", 1001: "script activated", 1002: "script reset",
                 1003: "script stopped", 1004: "script error", 1005: "script started",
                 1006: "script fault", 1007: "script log", 1008: "script engine"}


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=4443)
    ap.add_argument("--device", default="esp32-441bf6cef784")
    ap.add_argument("--registry", default=str(ROOT / "devices.json"))
    ap.add_argument("--ca", default=str(CA_DIR / "root" / "certs" / "ca.crt.pem"))
    ap.add_argument("--cert", default=str(CA_DIR / "clients" / "service-tool-01.crt"))
    ap.add_argument("--key", default=str(CA_DIR / "clients" / "service-tool-01.key"))
    ap.add_argument("--read", nargs="*", metavar="NAME",
                    help="read named datapoints")
    ap.add_argument("--full", action="store_true", help="read a full snapshot")
    ap.add_argument("--write", metavar="K=V", help="dp_write (read-only: rejected)")
    ap.add_argument("--command", metavar="NAME", help="command (read-only: rejected)")
    ap.add_argument("--history", nargs="?", const=0, type=int, metavar="SINCE_SEQ",
                    help="read the pressure history (1 Hz samples from SINCE_SEQ)")
    ap.add_argument("--script-put", metavar="FILE",
                    help="transfer a JavaScript file in script_put chunks + save it")
    ap.add_argument("--activate", action="store_true",
                    help="activate after --script-put (Script_Command 2)")
    ap.add_argument("--script-get", nargs="?", const="-", metavar="FILE",
                    help="download the stored script (to FILE or stdout)")
    ap.add_argument("--script-command", type=int, choices=(1, 2, 3, 4), metavar="N",
                    help="Script_Command: 1 save, 2 activate, 3 reset, 4 stop")
    ap.add_argument("--log-read", nargs="?", const=0, type=int, metavar="SINCE_SEQ",
                    help="read and print the whole device log (log_read) from SINCE_SEQ")
    ap.add_argument("--script-log", action="store_true",
                    help="with --log-read: scripting records only (module script: saved/activated/"
                         "error/fault + log() lines, e.g. PASS/FAIL of pump_scenarios.js)")
    args = ap.parse_args()

    device = DeviceRegistry.from_json(args.registry).get(args.device)
    if device is None:
        print(f"ERROR: {args.device} not in {args.registry}", file=sys.stderr)
        return 2

    uri = f"wss://{args.host}:{args.port}/ws"
    ctx = tls_context(Path(args.ca), Path(args.cert), Path(args.key))
    async with websockets.connect(uri, subprotocols=["fountain"], ssl=ctx,
                                  max_size=65536, open_timeout=30) as ws:
        sess = DeviceSession(ws, device)
        if not await sess.handshake():
            print("ERROR: Fountain handshake failed", file=sys.stderr)
            return 1
        print(f"connected: {args.device} @ {uri} (session running)")
        loop_task = asyncio.create_task(recv_loop(ws, sess))
        try:
            if args.read is not None:
                rep = await sess.dp_read(args.read)
                print(json.dumps(rep.get("dp", {}), indent=2, sort_keys=True))
            if args.full:
                rep = await sess.dp_read([])
                dp = rep.get("dp", {})
                print(f"full snapshot: {len(dp)} datapoints")
                print(json.dumps(dp, indent=2, sort_keys=True))
            if args.write:
                k, _, v = args.write.partition("=")
                try:
                    val = json.loads(v)
                except json.JSONDecodeError:
                    val = v
                res = await sess.dp_write({k: val})
                print("dp_write:", res.get("status"), res.get("error", ""))
            if args.command:
                res = await sess.command(args.command)
                print("command:", res.get("status"), res.get("error", ""))
            if args.script_put:
                src = Path(args.script_put).read_text(encoding="utf-8")
                res = await sess.script_put(src, activate=args.activate)
                print(f"script_put: {res['size']} B in {res['chunks']} chunks, "
                      f"crc 0x{res['crc']:08x}, saved={res['saved']} activated={res['activated']}")
            if args.script_command is not None:
                res = await sess.script_command(args.script_command)
                print("Script_Command", args.script_command, ":", res.get("status"), res.get("error", ""))
            if args.script_get is not None:
                res = await sess.script_get()
                if args.script_get == "-":
                    print(f"# script_get: {res['size']} B, crc 0x{res['crc']:08x}")
                    print(res["source"], end="" if res["source"].endswith("\n") else "\n")
                else:
                    Path(args.script_get).write_text(res["source"], encoding="utf-8")
                    print(f"script_get: {res['size']} B -> {args.script_get}")
            if args.log_read is not None:
                since, total = args.log_read, 0
                while True:
                    rep = await sess.log_read(since, max_records=64)
                    recs = rep.get("records") or []
                    if total == 0:
                        print(f"log_read: boot_id={rep.get('boot_id')} "
                              f"first_avail={rep.get('first_seq_available')} "
                              f"next_seq={rep.get('next_seq')} dropped={rep.get('dropped_count')} "
                              f"overflow={rep.get('overflow')}")
                    for r in recs:
                        ev = int(r.get("ev") or 0)
                        if args.script_log and not 1000 <= ev <= 1099:
                            continue
                        name = SCRIPT_EVENTS.get(ev, f"ev{ev}")
                        args_s = f" {r['a']}" if r.get("a") else ""
                        print(f"  seq={r.get('s'):>6} up={int(r.get('u') or 0) / 1000.0:9.1f}s "
                              f"L{r.get('lvl')} {name}: {r.get('t', '')}{args_s}")
                    total += len(recs)
                    nxt = int(rep.get("next_seq") or 0)
                    if not recs or nxt <= since:
                        break
                    since = nxt - 1 if recs[-1].get("s") is None else int(recs[-1]["s"])
                print(f"log_read: {total} records")
            if args.history is not None:
                rep = await sess.history_read(args.history)
                samples = rep.get("samples") or []
                print(f"history: next_seq={rep.get('next_seq')} "
                      f"first_avail={rep.get('first_seq_available')} "
                      f"overwritten={rep.get('overwritten')} "
                      f"highwater={rep.get('high_watermark')} n={len(samples)}")
                for s in samples:
                    print(f"  seq={s[0]:>8} ts={s[1]:>10} ms "
                          f"p={s[2] / 1000.0:6.3f} bar status=0x{s[3]:04x}")
        finally:
            loop_task.cancel()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
