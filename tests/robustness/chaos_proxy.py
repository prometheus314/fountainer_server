# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""ChaosProxy — asyncio-TCP-Proxy zwischen Geraet(-Simulator) und Server.

Simuliert die Funkstrecke eines Fountainers deterministisch (Seed):
  * Latenz + Jitter je Richtung
  * Bandbreitendrosselung (Bytes/s, Token-Bucket)
  * Paket-Teilung (Chunking in n-Byte-Stuecke)
  * harte Trennung: sofort, nach n Bytes einer Richtung, nach t Sekunden
  * Blackhole: Verbindung offen halten, Daten zurueckhalten und nach dem
    Funkloch in Reihenfolge nachliefern (TCP-Retransmit-Verhalten)
  * Flapping: alle t Sekunden alle Verbindungen trennen

Alle Parameter sind zur Laufzeit per set() aenderbar und wirken auf
bestehende UND neue Verbindungen. stats zaehlt Verbindungen und Bytes.

    proxy = ChaosProxy("127.0.0.1", server_port)
    await proxy.start()
    sim = SimulatedDevice(f"ws://127.0.0.1:{proxy.port}/ws", ...)
    proxy.set(latency_s=2.0)
    proxy.cut_all()
    await proxy.stop()
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ProxyStats:
    connections: int = 0
    active: int = 0
    c2s_bytes: int = 0
    s2c_bytes: int = 0
    cuts: int = 0


@dataclass
class _Conn:
    client_r: asyncio.StreamReader
    client_w: asyncio.StreamWriter
    server_r: asyncio.StreamReader
    server_w: asyncio.StreamWriter
    tasks: list = field(default_factory=list)
    closed: bool = False


class ChaosProxy:
    def __init__(self, target_host: str, target_port: int, *,
                 listen_host: str = "127.0.0.1", listen_port: int = 0, seed: int = 1):
        self.target = (target_host, target_port)
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.rng = random.Random(seed)
        self.stats = ProxyStats()
        self._server: Optional[asyncio.AbstractServer] = None
        self._conns: list[_Conn] = []
        self._flap_task: Optional[asyncio.Task] = None
        # Stoerparameter (0/None = aus)
        self.latency_s = 0.0
        self.jitter_s = 0.0
        self.bandwidth_bps = 0            # 0 = unbegrenzt
        self.chunk = 0                    # 0 = unveraendert
        self.blackhole = False            # True = beide, "c2s"/"s2c" = eine Richtung
        self.cut_after_bytes = {"c2s": 0, "s2c": 0}
        self.cut_after_s = 0.0
        self._accept = True

    # ---- Lebenszyklus ----------------------------------------------------
    async def start(self) -> "ChaosProxy":
        self._server = await asyncio.start_server(self._on_client, self.listen_host,
                                                  self.listen_port)
        self.listen_port = self._server.sockets[0].getsockname()[1]
        return self

    @property
    def port(self) -> int:
        return self.listen_port

    async def stop(self) -> None:
        if self._flap_task:
            self._flap_task.cancel()
            self._flap_task = None
        self.cut_all()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        await asyncio.sleep(0)

    # ---- Steuerung ---------------------------------------------------------
    def set(self, *, latency_s=None, jitter_s=None, bandwidth_bps=None, chunk=None,
            blackhole=None, cut_after_s=None, accept=None) -> None:
        if latency_s is not None: self.latency_s = latency_s
        if jitter_s is not None: self.jitter_s = jitter_s
        if bandwidth_bps is not None: self.bandwidth_bps = bandwidth_bps
        if chunk is not None: self.chunk = chunk
        if blackhole is not None: self.blackhole = blackhole
        if cut_after_s is not None: self.cut_after_s = cut_after_s
        if accept is not None: self._accept = accept

    def cut_after(self, direction: str, nbytes: int) -> None:
        """Naechste Verbindung nach nbytes in Richtung 'c2s'/'s2c' trennen."""
        self.cut_after_bytes[direction] = nbytes

    def cut_all(self) -> None:
        """Alle aktiven Verbindungen sofort hart trennen (TCP RST-aehnlich)."""
        for c in list(self._conns):
            self._close(c)

    def flap(self, interval_s: float) -> None:
        """Alle interval_s Sekunden alle Verbindungen trennen (0 = aus)."""
        if self._flap_task:
            self._flap_task.cancel()
            self._flap_task = None
        if interval_s > 0:
            self._flap_task = asyncio.create_task(self._flap_loop(interval_s))

    async def _flap_loop(self, interval_s: float) -> None:
        while True:
            await asyncio.sleep(interval_s)
            self.cut_all()

    # ---- Intern --------------------------------------------------------------
    def _close(self, c: _Conn) -> None:
        if c.closed:
            return
        c.closed = True
        self.stats.cuts += 1
        for w in (c.client_w, c.server_w):
            try:
                w.transport.abort()
            except Exception:
                pass
        for t in c.tasks:
            t.cancel()
        if c in self._conns:
            self._conns.remove(c)
            self.stats.active -= 1

    async def _on_client(self, client_r, client_w) -> None:
        if not self._accept:
            client_w.transport.abort()
            return
        try:
            server_r, server_w = await asyncio.open_connection(*self.target)
        except OSError:
            client_w.transport.abort()
            return
        c = _Conn(client_r, client_w, server_r, server_w)
        self._conns.append(c)
        self.stats.connections += 1
        self.stats.active += 1
        c.tasks = [asyncio.create_task(self._pump(c, "c2s", client_r, server_w)),
                   asyncio.create_task(self._pump(c, "s2c", server_r, client_w))]
        if self.cut_after_s > 0:
            c.tasks.append(asyncio.create_task(self._cut_later(c, self.cut_after_s)))

    async def _cut_later(self, c: _Conn, delay: float) -> None:
        await asyncio.sleep(delay)
        self._close(c)

    async def _pump(self, c: _Conn, direction: str, reader, writer) -> None:
        sent = 0
        bucket = 0.0
        last = time.monotonic()
        try:
            while not c.closed:
                data = await reader.read(4096)
                if not data:
                    break
                # Funkloch: wie bei einem WLAN-Ausfall haelt TCP die Daten
                # zurueck und liefert sie nach Rueckkehr des Links in Reihenfolge
                # nach (Retransmit). Frames zu VERWERFEN waere unrealistisch:
                # permessage-deflate (Context-Takeover) desynchronisiert dann
                # und der Empfaenger beendet mit 1002.
                while (self.blackhole is True or self.blackhole == direction) and not c.closed:
                    await asyncio.sleep(0.05)
                if c.closed:
                    break
                limit = self.cut_after_bytes.get(direction, 0)
                if limit and sent + len(data) >= limit:
                    data = data[: max(0, limit - sent)]
                    if data:
                        writer.write(data)
                        await writer.drain()
                    self.cut_after_bytes[direction] = 0
                    self._close(c)
                    return
                if self.latency_s or self.jitter_s:
                    await asyncio.sleep(self.latency_s + self.rng.uniform(0, self.jitter_s))
                chunks = [data]
                if self.chunk:
                    chunks = [data[i:i + self.chunk] for i in range(0, len(data), self.chunk)]
                for ch in chunks:
                    if self.bandwidth_bps:
                        now = time.monotonic()
                        bucket = min(self.bandwidth_bps, bucket + (now - last) * self.bandwidth_bps)
                        last = now
                        if bucket < len(ch):
                            await asyncio.sleep((len(ch) - bucket) / self.bandwidth_bps)
                            bucket = 0.0
                        else:
                            bucket -= len(ch)
                    writer.write(ch)
                    await writer.drain()
                    if self.chunk:
                        await asyncio.sleep(0)
                sent += len(data)
                if direction == "c2s":
                    self.stats.c2s_bytes += len(data)
                else:
                    self.stats.s2c_bytes += len(data)
        except (asyncio.CancelledError, ConnectionError, OSError):
            pass
        finally:
            self._close(c)
