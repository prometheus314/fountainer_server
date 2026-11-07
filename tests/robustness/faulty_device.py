# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""FaultyDevice — SimulatedDevice mit Fehler-Hooks fuer die Robustheitstests.

Erbt das komplette v2.2-Verhalten (Handshake, Session-Proof, Telemetrie,
signierte Antworten) und erlaubt gezielte Abweichungen:

  * ota_abort="after_downloading"  WS nach ota_status=downloading hart trennen
  * ota_abort="partial"            nur die ersten ota_partial_bytes laden, dann
                                   TCP trennen (Download-Abbruch Richtung HTTP)
  * ota_ignore=True                ota_available nicht beantworten (Geraet
                                   bleibt stumm, z. B. nach fehlgeschlagener OTA)
  * silent=True                    keine Heartbeats/dp_reports senden
  * clock_skew_ms                  ts aller Nachrichten verschieben
  * proof_seq                      seq des Session-Proofs (Replay: 0 / negativ)
  * proof_bad_mac / proof_bad_kid  Session-Proof absichtlich falsch signieren
  * log_records                    eigener Log-Ring (Liste von Records)
  * hist_samples                   eigene Druck-Historie [[seq, ts, mbar, st], ...]
  * boot_id                        boot_id fuer log_batch/history_batch
  * close_on=<type>                WS direkt NACH dem Senden einer Antwort
                                   dieses Typs trennen (Abbruch bei log_batch,
                                   history_batch, dp_report, command_result)
  * drop_on=<type>                 beim EMPFANG dieses Typs sofort trennen,
                                   ohne zu antworten (RPC bleibt offen)
  * raw_send(text)                 beliebigen Frame senden (kaputtes JSON,
                                   falsche Typen, ueberlange Frames)

Beobachtbarkeit: counters[<type>] zaehlt empfangene s2c-Nachrichten je Typ,
closed_code/closed_reason halten den letzten Close-Code des Servers.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import time
import urllib.parse
from typing import Optional

import websockets

from esp_client_simulator import SimulatedDevice, _now_ms
from fountain_proto import auth


class FaultyDevice(SimulatedDevice):
    def __init__(self, uri: str, **kw):
        self.ota_abort: Optional[str] = kw.pop("ota_abort", None)
        self.ota_partial_bytes: int = kw.pop("ota_partial_bytes", 1024)
        self.ota_ignore: bool = kw.pop("ota_ignore", False)
        self.silent: bool = kw.pop("silent", False)
        self.clock_skew_ms: int = kw.pop("clock_skew_ms", 0)
        self.proof_seq: Optional[int] = kw.pop("proof_seq", None)
        self.proof_bad_mac: bool = kw.pop("proof_bad_mac", False)
        self.proof_bad_kid: bool = kw.pop("proof_bad_kid", False)
        self.close_on: Optional[str] = kw.pop("close_on", None)
        self.drop_on: Optional[str] = kw.pop("drop_on", None)
        self.boot_id: int = kw.pop("boot_id", 0xC0FFEE)
        log_records = kw.pop("log_records", None)
        hist_samples = kw.pop("hist_samples", None)
        super().__init__(uri, **kw)
        if log_records is not None:
            self._log_records = log_records
            self._log_boot_id = self.boot_id
        if hist_samples is not None:
            self._hist_samples = hist_samples
        self.ws = None
        self.counters: dict[str, int] = {}
        self.closed_code: Optional[int] = None
        self.closed_reason: Optional[str] = None
        self.connected = asyncio.Event()
        self.ota_downloading = asyncio.Event()

    # ---- Hilfen ---------------------------------------------------------------
    def _ts(self) -> int:
        return _now_ms() + self.clock_skew_ms

    async def _send(self, ws, msg: dict) -> None:
        # Skew nur auf UNSIGNIERTE Nachrichten anwenden: signierte (Session-
        # Proof) tragen ts bereits aus _ts() und ts geht in die MAC ein — ein
        # erneutes Stempeln nach einem Millisekunden-Tick ergab mac_mismatch
        # (Flake in test_s14_clock_skew_*).
        if "ts" in msg and self.clock_skew_ms and "auth" not in msg:
            msg["ts"] = self._ts()
        await ws.send(json.dumps(msg))
        if self.close_on and msg.get("type") == self.close_on:
            await asyncio.sleep(0)
            self.hard_close()

    async def raw_send(self, text: str) -> None:
        await self.ws.send(text)

    def hard_close(self) -> None:
        """TCP sofort abbrechen (kein Close-Frame) — wie Stromausfall/Funkloch."""
        if self.ws is not None:
            try:
                self.ws.transport.abort()
            except Exception:
                pass

    # ---- Handshake mit Fehler-Hooks -------------------------------------------
    async def _handshake(self, ws) -> bool:
        self.ws = ws
        # Wie die Firmware: Anti-Replay-Zaehler und c2s-seq sind SESSION-lokal
        # (der Server beginnt je Verbindung bei seq 1). Ein wiederverwendetes
        # Geraeteobjekt darf sonst nach dem Reconnect keine signierte s2c-
        # Nachricht mehr akzeptieren.
        self._s2c_replay = auth.AntiReplay()
        self._c2s_seq = 0
        import base64, secrets
        self.client_nonce = base64.b64encode(secrets.token_bytes(16)).decode()
        await self._send(ws, {
            "v": 1, "type": "hello", "ts": self._ts(), "msg_id": "hello-1",
            "serial": self.serial, "device_id": self.device_id,
            "protocol_version": 2, "fw_version": self.fw_version,
            "auth_schemes": ["hmac-sha256"], "auth_kids": [self.kid],
            "client_nonce": self.client_nonce})
        ack = json.loads(await ws.recv())
        if not ack.get("accepted"):
            return False
        self.server_nonce = ack["server_nonce"]
        self.neg_kid = ack["auth_kid"]
        self._c2s_seq += 1
        seq = self.proof_seq if self.proof_seq is not None else self._c2s_seq
        otacheck = {"v": 2, "type": "ota_check", "ts": self._ts(), "msg_id": "chk-1",
                    "serial": self.serial, "current_version": self.fw_version}
        auth.sign(otacheck, auth_key=self.key, kid=self.neg_kid, seq=seq,
                  direction="c2s", device_id=self.device_id,
                  server_nonce=self.server_nonce, client_nonce=self.client_nonce)
        if self.proof_bad_mac:
            otacheck["auth"]["mac"] = "AAAAAAAAAAAAAAAAAAAAAA=="
        if self.proof_bad_kid:
            otacheck["auth"]["kid"] = "99"
        await self._send(ws, otacheck)
        self.connected.set()
        return True

    # ---- OTA mit Fehler-Hooks --------------------------------------------------
    def _download_partial(self, url: str) -> int:
        """Rohes HTTP GET, liest nur ota_partial_bytes und bricht den TCP ab."""
        u = urllib.parse.urlsplit(url)
        s = socket.create_connection((u.hostname, u.port), timeout=5)
        s.sendall(f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}\r\nConnection: close\r\n\r\n".encode())
        got = 0
        while got < self.ota_partial_bytes:
            chunk = s.recv(min(4096, self.ota_partial_bytes - got))
            if not chunk:
                break
            got += len(chunk)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
        s.close()
        return got

    async def _handle_ota_available(self, ws, msg: dict) -> None:
        if self.ota_ignore:
            return
        if not self._verify_s2c(msg):          # genau EINMAL pruefen (Anti-Replay!)
            return
        target = msg.get("target_version")
        await self._send(ws, self._ota_status(target, "downloading", progress=10))
        self.ota_downloading.set()
        loop = asyncio.get_event_loop()
        if self.ota_abort == "after_downloading":
            await asyncio.sleep(0.05)
            self.hard_close()
            return
        if self.ota_abort == "partial":
            got = await loop.run_in_executor(None, self._download_partial, msg["url"])
            self.ota_result = {"partial": got}
            await self._send(ws, self._ota_status(target, "failed", error="download_aborted"))
            self.ota_done.set()
            return
        res = await loop.run_in_executor(None, self._download_and_verify, msg)
        self.ota_result = res
        if res["ok"]:
            await self._send(ws, self._ota_status(target, "applied", progress=100))
            self.fw_version = target
        else:
            await self._send(ws, self._ota_status(target, "failed", error="verification_failed"))
        self.ota_done.set()

    # ---- Historie/Log mit eigenem boot_id ---------------------------------------
    async def _handle_history_read(self, ws, msg: dict) -> None:
        if not self._verify_s2c(msg):
            return
        self._hist_seed()
        since = int(msg.get("since_seq") or 0)
        limit = int(msg.get("max_samples") or 100)
        samples = [s for s in self._hist_samples if s[0] > since][:limit]
        await self._send(ws, {
            "v": 2, "type": "history_batch", "ts": self._ts(),
            "serial": self.serial, "in_reply_to": msg.get("msg_id"),
            "boot_id": self.boot_id, "now_ms": self._hist_samples[-1][1],
            "sample_interval_ms": 1000,
            "next_seq": self._hist_samples[-1][0] + 1,
            "first_seq_available": self._hist_samples[0][0],
            "overwritten": 0, "high_watermark": len(self._hist_samples),
            "samples": samples})

    def _log_seed(self) -> None:
        super()._log_seed()
        self._log_boot_id = self.boot_id

    # ---- Empfang: Zaehler + Close-Code -----------------------------------------
    async def _rx_loop(self, ws, stop: asyncio.Event) -> None:
        handlers = {
            "ota_available": self._handle_ota_available,
            "ota_none": lambda w, m: self._noop("no update"),
            "command": self._handle_command,
            "dp_write": self._handle_dp_write,
            "dp_read": self._handle_dp_read,
            "log_read": self._handle_log_read,
            "log_read_prev": self._handle_log_read_prev,
            "history_read": self._handle_history_read,
            "log_ack_prev": self._handle_log_ack_prev,
            "ota_cancel": lambda w, m: self._noop("ota_cancel"),
        }
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                t = msg.get("type")
                self.counters[t] = self.counters.get(t, 0) + 1
                if self.drop_on and t == self.drop_on:
                    self.hard_close()
                    continue
                h = handlers.get(t)
                if h is None:
                    continue
                res = h(ws, msg)
                if asyncio.iscoroutine(res):
                    await res
        except websockets.ConnectionClosed as e:
            self.closed_code = e.rcvd.code if e.rcvd else None
            self.closed_reason = e.rcvd.reason if e.rcvd else None
        finally:
            stop.set()

    async def _telemetry_loop(self, ws, stop: asyncio.Event) -> None:
        if self.silent:
            await stop.wait()
            return
        await super()._telemetry_loop(ws, stop)

    async def run(self, *, stop: Optional[asyncio.Event] = None,
                  run_telemetry: bool = True) -> None:
        stop = stop or asyncio.Event()
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            async with websockets.connect(self.uri, subprotocols=["fountain"],
                                          extra_headers=headers, max_size=1 << 20,
                                          ssl=self.ssl_context, open_timeout=10,
                                          close_timeout=1) as ws:
                self.ws = ws
                if not await self._handshake(ws):
                    return
                tasks = [asyncio.create_task(self._rx_loop(ws, stop))]
                if run_telemetry:
                    tasks.append(asyncio.create_task(self._telemetry_loop(ws, stop)))
                try:
                    await stop.wait()
                finally:
                    for t in tasks:
                        t.cancel()
        except websockets.ConnectionClosed as e:
            self.closed_code = e.rcvd.code if e.rcvd else None
            self.closed_reason = e.rcvd.reason if e.rcvd else None
            raise
        finally:
            self.connected.clear()


async def reconnect_forever(dev: FaultyDevice, stop: asyncio.Event, *,
                            backoff_s: float = 0.2, on_attempt=None) -> int:
    """Reconnect-Schleife wie die Firmware (kurzer Backoff fuer Tests).
    Jeder Lauf bekommt ein eigenes Stop-Event (run() setzt es selbst beim
    Verbindungsende); das aeussere stop beendet die Schleife.
    Liefert die Zahl der Verbindungsversuche."""
    attempts = 0
    while not stop.is_set():
        attempts += 1
        if on_attempt:
            on_attempt(attempts)
        run_stop = asyncio.Event()

        async def _relay():
            await stop.wait()
            run_stop.set()
        relay = asyncio.create_task(_relay())
        try:
            await dev.run(stop=run_stop)
        except Exception:  # noqa: BLE001 — alles ausser Stop ist ein Reconnect-Grund
            pass
        finally:
            relay.cancel()
        if not stop.is_set():
            await asyncio.sleep(backoff_s)
    return attempts
