#!/usr/bin/env python3
# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
"""local_maintenance_client.py — Wartungszugang zum LOKALEN WSS-Server eines
Fountainer-Geraets (firmware_server.md; Umsetzungsplan AP7).

    python3 local_maintenance_client.py --host <geraete-ip> [--read Name ...]
    python3 local_maintenance_client.py --host <ip> --full        # Voll-Snapshot
    python3 local_maintenance_client.py --host <ip> --write K=V   # Read-only: "rejected"
    python3 local_maintenance_client.py --host <ip> --script-put pump_scenarios.js --activate
    python3 local_maintenance_client.py --host <ip> --log-read --script-log   # PASS/FAIL-Zeilen

Rollen: Transport-CLIENT (websockets.connect), aber Fountain-SERVER — die
bestehende fountain_proto.DeviceSession macht den kompletten Handshake
(hello -> hello_ack -> ota_check-Proof verifizieren -> ota_none) unveraendert.

Abweichungen vom Cloud-Server (dokumentiert im Umsetzungsplan):
- Port 4443, KEIN Bearer-Header, keine device_id-Query (Identitaet via mTLS
  + hello des Geraets).
- CA-Pinning, aber KEINE Hostname-Verifikation (Geraete-IP ist DHCP-
  dynamisch; SAN traegt nur den optionalen mDNS-Namen <device_id>.local).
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
    ctx.check_hostname = False           # CA-Pinning statt Hostname (s. o.)
    ctx.load_cert_chain(str(cert), str(key))
    return ctx


async def recv_loop(ws, sess: DeviceSession):
    """Wie FountainServer._recv_loop — loest die _pending-Futures auf."""
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            await sess._dispatch(msg)
    except websockets.ConnectionClosed:
        pass


# Scripting-Ereignisse (logging.h LOG_EVT_SCRIPT_*), Modul 10.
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
                    help="benannte Datenpunkte lesen")
    ap.add_argument("--full", action="store_true", help="Voll-Snapshot lesen")
    ap.add_argument("--write", metavar="K=V", help="dp_write (Read-only: rejected)")
    ap.add_argument("--command", metavar="NAME", help="command (Read-only: rejected)")
    ap.add_argument("--history", nargs="?", const=0, type=int, metavar="SINCE_SEQ",
                    help="Druck-Historie lesen (1-Hz-Samples ab SINCE_SEQ)")
    ap.add_argument("--script-put", metavar="DATEI",
                    help="JavaScript-Datei in script_put-Chunks uebertragen + speichern")
    ap.add_argument("--activate", action="store_true",
                    help="nach --script-put aktivieren (Script_Command 2)")
    ap.add_argument("--script-get", nargs="?", const="-", metavar="DATEI",
                    help="gespeichertes Script laden (in DATEI oder auf stdout)")
    ap.add_argument("--script-command", type=int, choices=(1, 2, 3, 4), metavar="N",
                    help="Script_Command: 1 speichern, 2 aktivieren, 3 zuruecksetzen, 4 stoppen")
    ap.add_argument("--log-read", nargs="?", const=0, type=int, metavar="SINCE_SEQ",
                    help="Geraetelog (log_read) ab SINCE_SEQ komplett lesen und ausgeben")
    ap.add_argument("--script-log", action="store_true",
                    help="mit --log-read: nur Scripting-Records (Modul script: saved/activated/"
                         "error/fault + log()-Zeilen, z. B. PASS/FAIL von pump_scenarios.js)")
    args = ap.parse_args()

    device = DeviceRegistry.from_json(args.registry).get(args.device)
    if device is None:
        print(f"FEHLER: {args.device} nicht in {args.registry}", file=sys.stderr)
        return 2

    uri = f"wss://{args.host}:{args.port}/ws"
    ctx = tls_context(Path(args.ca), Path(args.cert), Path(args.key))
    async with websockets.connect(uri, subprotocols=["fountain"], ssl=ctx,
                                  max_size=65536, open_timeout=30) as ws:
        sess = DeviceSession(ws, device)
        if not await sess.handshake():
            print("FEHLER: Fountain-Handshake fehlgeschlagen", file=sys.stderr)
            return 1
        print(f"verbunden: {args.device} @ {uri} (Session running)")
        loop_task = asyncio.create_task(recv_loop(ws, sess))
        try:
            if args.read is not None:
                rep = await sess.dp_read(args.read)
                print(json.dumps(rep.get("dp", {}), indent=2, sort_keys=True))
            if args.full:
                rep = await sess.dp_read([])
                dp = rep.get("dp", {})
                print(f"Voll-Snapshot: {len(dp)} Datenpunkte")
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
                print(f"script_put: {res['size']} B in {res['chunks']} Chunks, "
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
                print(f"log_read: {total} Records")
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
