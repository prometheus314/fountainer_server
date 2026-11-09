# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""DeviceSession — one WebSocket connection to a device.

Responsible for: handshake + protocol/auth negotiation, session-proof
verification, signing of outgoing control/write messages (scope=control),
verification of incoming auth, request/response correlation (msg_id -> Future) and
dispatch of unsolicited messages to callbacks.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
from typing import Any, Awaitable, Callable, Optional

from websockets.exceptions import ConnectionClosed

from . import _messages as M
from . import script_transfer as ST
from . import auth
from .devices import Device
from .envelope import build_message, now_ms

LOG = logging.getLogger("fountain.session")

# Optional wire tap (conformance test): write every sent/received message as
# JSONL {dir, msg} when FOUNTAIN_WIRELOG is set.
_WIRELOG = os.environ.get("FOUNTAIN_WIRELOG")


def _wire(direction: str, msg: dict) -> None:
    if not _WIRELOG:
        return
    try:
        with open(_WIRELOG, "a") as f:
            f.write(json.dumps({"dir": direction, "msg": msg}) + "\n")
    except Exception:
        pass

# Callback signature: (session, body_dict) -> None | awaitable
Callback = Callable[["DeviceSession", dict], Any]


class AuthError(Exception):
    pass


class DeviceSession:
    def __init__(self, ws, device: Device, *, auth_scope: str = "control",
                 callbacks: Optional[dict[str, Callback]] = None):
        self.ws = ws
        self.device = device
        self.device_id = device.device_id
        self.auth_scope = auth_scope
        self.callbacks = callbacks or {}

        self.server_nonce = base64.b64encode(secrets.token_bytes(16)).decode()
        self.client_nonce: Optional[str] = None
        self.kid: Optional[str] = None
        self.auth_key: Optional[bytes] = None

        self._replay = auth.AntiReplay()      # incoming c2s
        self._s2c_seq = 0                      # outgoing signed s2c
        self._msg_seq = 0                      # msg_id counter
        self._pending: dict[str, asyncio.Future] = {}
        self.negotiated = False
        # Timestamp of the last received message (for the server's heartbeat
        # watchdog: if data/heartbeats stop -> device is considered offline).
        self.last_rx_ms = now_ms()

    # ---- Sending -----------------------------------------------------------
    def _next_msg_id(self) -> str:
        self._msg_seq += 1
        return f"s-{self._msg_seq}"

    async def _raw_send(self, msg: dict) -> None:
        _wire("s2c", msg)
        await self.ws.send(json.dumps(msg))
        signed = " [signed seq=%d]" % msg["auth"]["seq"] if "auth" in msg else ""
        LOG.debug("→ %s%s", msg["type"], signed)

    def _sign_if_needed(self, name: str, msg: dict) -> None:
        if M.META[name]["auth"] == "control":
            self._s2c_seq += 1
            auth.sign(msg, auth_key=self.auth_key, kid=self.kid, seq=self._s2c_seq,
                      direction="s2c", device_id=self.device_id,
                      server_nonce=self.server_nonce, client_nonce=self.client_nonce)

    async def send(self, name: str, body: Optional[dict] = None, *,
                   in_reply_to: Optional[str] = None) -> None:
        """Fires off a message (without waiting for a response)."""
        msg = build_message(name, body, in_reply_to=in_reply_to)
        self._sign_if_needed(name, msg)
        await self._raw_send(msg)

    async def request(self, name: str, body: Optional[dict] = None, *,
                      timeout: float = 5.0) -> dict:
        """Sends a request and waits for the correlated response (via in_reply_to)."""
        msg_id = self._next_msg_id()
        msg = build_message(name, body, msg_id=msg_id)
        self._sign_if_needed(name, msg)
        fut: asyncio.Future = asyncio.get_event_loop().create_future()
        self._pending[msg_id] = fut
        try:
            await self._raw_send(msg)
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(msg_id, None)

    # ---- Convenience API ---------------------------------------------------
    async def dp_read(self, names: list[str]) -> dict:
        return await self.request("dp_read", {"names": names})

    async def dp_write(self, dp: dict) -> dict:
        # Canonicalization guard: the firmware re-prints the received body
        # with cJSON before verifying the MAC, and cJSON renders integral
        # doubles WITHOUT the fraction ("10", not "10.0"). Send integral
        # floats as ints so frame, our MAC base and the device's re-print
        # agree (a 10.0 would otherwise be rejected as mac_mismatch).
        dp = {k: (int(v) if isinstance(v, float) and v.is_integer() else v)
              for k, v in dp.items()}
        return await self.request("dp_write", {"dp": dp})

    async def command(self, command: str, **kw) -> dict:
        body = {"command": command, **kw}
        return await self.request("command", body)

    # ---- Script transfer (firmware DOKU/Scripting.md §10) -------------------
    async def script_put(self, source, *, save: bool = True,
                         activate: bool = False) -> dict:
        """Upload a device script in signed script_put chunks, then persist it
        with Script_Command 1 (save) and optionally start it with 2
        (activate). Returns {"size", "crc", "chunks", "staged", "saved",
        "activated", "dp_result"}; raises ScriptTransferError on a rejected
        chunk, ValueError for an empty/oversized script."""
        chunks = ST.make_chunks(source)
        last: dict = {}
        for c in chunks:
            last = await self.request("command", {"command": "script_put", **c})
            if last.get("status") != "applied":
                raise ST.ScriptTransferError(
                    f"chunk {c['seq']}/{c['total']} rejected: {last.get('error')}")
        out = {"size": chunks[0]["size"], "crc": chunks[0]["crc"], "chunks": len(chunks),
               "staged": bool(last.get("staged")), "saved": False, "activated": False,
               "dp_result": None}
        if save:
            res = await self.dp_write({"Script_Command": ST.SCRIPT_CMD_SAVE})
            out["dp_result"] = res
            if res.get("status") != "applied":
                raise ST.ScriptTransferError(f"save rejected: {res.get('error')}")
            out["saved"] = True
            if activate:
                res = await self.dp_write({"Script_Command": ST.SCRIPT_CMD_ACTIVATE})
                out["dp_result"] = res
                if res.get("status") != "applied":
                    raise ST.ScriptTransferError(f"activate rejected: {res.get('error')}")
                out["activated"] = True
        return out

    async def script_get(self) -> dict:
        """Download the stored script via script_get chunks. Returns
        {"size", "crc", "source" (str)}; raises ScriptTransferError when the
        device has no script or the chunks do not assemble."""
        first = await self.request("command", {"command": "script_get", "seq": 0})
        if first.get("status") != "applied":
            raise ST.ScriptTransferError(f"script_get rejected: {first.get('error')}")
        parts = [first]
        for seq in range(1, int(first.get("total", 1))):
            res = await self.request("command", {"command": "script_get", "seq": seq})
            if res.get("status") != "applied":
                raise ST.ScriptTransferError(f"script_get seq {seq} rejected: {res.get('error')}")
            parts.append(res)
        body = ST.assemble(parts)
        return {"size": len(body), "crc": first["crc"],
                "source": body.decode("utf-8", errors="replace")}

    async def script_command(self, cmd: int) -> dict:
        """Script_Command 1 save / 2 activate / 3 reset / 4 stop (signed dp_write)."""
        return await self.dp_write({"Script_Command": int(cmd)})

    # Logging pull (Logging_v1.md): read the device's RAM log ring / the
    # previous-boot log; ack releases the previous-boot flash slot.
    async def log_read(self, since_seq: int = 0, *, min_level: int = 0,
                       max_records: int = 64) -> dict:
        return await self.request("log_read", {
            "since_seq": since_seq, "min_level": min_level,
            "max_records": max_records}, timeout=10.0)

    async def log_read_prev(self, *, min_level: int = 0,
                            max_records: int = 128) -> dict:
        return await self.request("log_read_prev", {
            "min_level": min_level, "max_records": max_records}, timeout=10.0)

    async def log_ack_prev(self, boot_id: int) -> dict:
        return await self.request("log_ack_prev", {"boot_id": boot_id})

    # Druck-Historie (drucksensor_datenstruktur.md): 1-Hz-Samples mit
    # seq > since_seq nachlesen. Nur ganze Zahlen im Body (cJSON/MAC-Falle,
    # siehe request()-Docstring).
    async def history_read(self, since_seq: int = 0, *,
                           max_samples: int = 100) -> dict:
        return await self.request("history_read", {
            "since_seq": int(since_seq),
            "max_samples": int(max_samples)}, timeout=10.0)

    # ---- Receive auth ------------------------------------------------------
    def _verify_c2s(self, msg: dict) -> None:
        try:
            ok, reason = auth.verify(
                msg, auth_key=self.auth_key, expected_kid=self.kid, direction="c2s",
                device_id=self.device_id, server_nonce=self.server_nonce,
                client_nonce=self.client_nonce)
        except Exception as e:  # noqa: BLE001 — kaputte Envelope ist ein Auth-Fehler, kein 1011
            raise AuthError(f"malformed ({type(e).__name__})") from None
        if not ok:
            raise AuthError(reason)
        if not self._replay.check(msg["auth"]["seq"]):
            raise AuthError("replay")

    @staticmethod
    def _parse_object(raw) -> Optional[dict]:
        """JSON-Text -> dict; None bei kaputtem JSON oder Nicht-Objekt."""
        try:
            msg = json.loads(raw)
        except (json.JSONDecodeError, TypeError, ValueError):
            return None
        return msg if isinstance(msg, dict) else None

    def fail_pending(self, reason: str = "session closed") -> int:
        """S-11: offene Request-Futures beim Verbindungsende sofort mit
        ConnectionError abschliessen, statt den RPC-Timeout abzuwarten.
        Liefert die Anzahl der abgebrochenen Requests."""
        n = 0
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError(reason))
                n += 1
        self._pending.clear()
        return n

    # ---- Handshake ---------------------------------------------------------
    # A connection that completes TCP/TLS/WS upgrade but then goes SILENT
    # (half-open leftovers after a device power loss) must not park the
    # handler until the sluggish WS ping timeout (~120 s): the server-side
    # heartbeat watchdog only starts AFTER the handshake, so the two recv()
    # below get their own deadline. A healthy device sends hello + the
    # session proof within well under a second.
    HANDSHAKE_TIMEOUT_S = 15.0

    async def handshake(self) -> bool:
        try:
            raw = await asyncio.wait_for(self.ws.recv(), self.HANDSHAKE_TIMEOUT_S)
        except asyncio.TimeoutError:
            LOG.warning("handshake timeout (%s): no hello", self.device_id)
            await self.ws.close(4000, "handshake timeout")
            return False
        # S-07d/e: kaputtes JSON oder Nicht-Objekt als erste Nachricht ist
        # ein Protokollfehler des Clients (4000), kein interner Fehler (1011).
        hello = self._parse_object(raw)
        if hello is None or hello.get("type") != "hello":
            LOG.warning("handshake (%s): expected hello, got %s",
                        self.device_id, "non-object" if hello is None else hello.get("type"))
            await self.ws.close(4000, "expected hello")
            return False

        _wire("c2s", hello)
        self.client_nonce = hello.get("client_nonce")
        kids = hello.get("auth_kids")
        schemes = hello.get("auth_schemes")
        chosen = self.device.pick_kid(kids if isinstance(kids, list) else [])
        if not isinstance(schemes, list):
            schemes = []
        if M.AUTH_SCHEME not in schemes or chosen is None:
            await self._raw_send(build_message(
                "hello_ack", {"accepted": False, "reason": "auth_required",
                              "supported_protocols": [1, 2], "server_ts": now_ms()},
                in_reply_to=hello.get("msg_id")))
            await self.ws.close(4004, "auth_required")
            return False

        self.kid = chosen
        self.auth_key = self.device.key_for(chosen)
        await self._raw_send(build_message(
            "hello_ack",
            {"accepted": True, "supported_protocols": [1, 2], "server_ts": now_ms(),
             "auth_required": True, "auth_scheme": M.AUTH_SCHEME,
             "auth_scope": self.auth_scope, "auth_kid": self.kid,
             "server_nonce": self.server_nonce},
            in_reply_to=hello.get("msg_id")))

        # Session proof: the first c2s message (ota_check) must carry valid auth.
        try:
            first = self._parse_object(await asyncio.wait_for(self.ws.recv(),
                                                              self.HANDSHAKE_TIMEOUT_S))
        except asyncio.TimeoutError:
            LOG.warning("handshake timeout (%s): no session proof", self.device_id)
            await self.ws.close(4000, "handshake timeout")
            return False
        if first is None:
            LOG.warning("Session-Proof (%s): kein JSON-Objekt", self.device_id)
            await self.ws.close(4004, "auth_failed")
            return False
        _wire("c2s", first)
        try:
            self._verify_c2s(first)
        except AuthError as e:
            LOG.warning("Session-Proof fehlgeschlagen (%s): %s", self.device_id, e)
            await self.ws.close(4004, "auth_failed")
            return False
        self.negotiated = True
        LOG.info("session proof valid (device=%s, kid=%s)", self.device_id, self.kid)

        if first.get("type") == "ota_check":
            # OTA hook (analogous to __connect__): allows the application to
            # respond to the session proof (ota_check) with ota_available OR
            # ota_none. Without a hook the default behavior (ota_none) remains.
            ota_cb = self.callbacks.get("__ota_check__")
            if ota_cb is not None:
                res = ota_cb(self, first)
                if asyncio.iscoroutine(res):
                    await res
            else:
                await self.send("ota_none", in_reply_to=first.get("msg_id"))
        else:
            await self._dispatch(first)
        self.last_rx_ms = now_ms()       # fresh at watchdog start
        return True

    # ---- Receive loop ------------------------------------------------------
    async def run(self) -> None:
        if not await self.handshake():
            return
        async for raw in self.ws:
            msg = self._parse_object(raw)
            if msg is None:
                LOG.warning("<- invalid JSON / non-object discarded")
                continue
            await self._dispatch(msg)

    async def _dispatch(self, msg: dict) -> None:
        self.last_rx_ms = now_ms()      # sign of life for the heartbeat watchdog
        if not isinstance(msg, dict):   # S-07a: JSON-Array o. ae. nach dem Handshake
            LOG.warning("<- non-object message discarded (%s)", self.device_id)
            return
        _wire("c2s", msg)
        irt = msg.get("in_reply_to")
        if isinstance(irt, str) and irt:        # S-07c: nur hashbare Ids
            fut = self._pending.get(irt)
            if fut is not None:
                if not fut.done():
                    fut.set_result(msg)
                return
        elif irt is not None and not isinstance(irt, str):
            LOG.warning("<- in_reply_to with bad type discarded (%s)", self.device_id)
            return
        name = msg.get("type", "")
        cb = self.callbacks.get(name if isinstance(name, str) else "")
        if cb is None:
            LOG.debug("<- %s (no callback)", name)
            return
        # S-07b: ein Fehler im Anwendungs-Callback (z. B. falscher Feldtyp)
        # darf die Session nicht beenden; Verbindungsfehler laufen durch.
        try:
            res = cb(self, msg)
            if asyncio.iscoroutine(res):
                await res
        except ConnectionClosed:
            raise
        except Exception:  # noqa: BLE001
            LOG.exception("callback for %s failed (%s) — message discarded",
                          name, self.device_id)
