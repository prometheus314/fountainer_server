# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# This source code is proprietary. No license is granted to use, copy,
# modify, merge, publish, distribute, sublicense, and/or sell copies of
# this software without prior written permission from the copyright holder.
#
# For licensing inquiries, contact: info@melowsyne.com

"""Chunked script transfer (firmware DOKU/Scripting.md §10).

A device script (UTF-8 JavaScript, <= MAX_BYTES; 4 kB on devices without
the script partition) travels inside the signed
`command` message as `script_put` chunks of CHUNK_RAW bytes, Base64-encoded,
so every frame stays below the device's 1-kB WebSocket buffer. The last
chunk stages the body on the device; `Script_Command` 1 (dp_write) then
persists it, 2 activates it. `script_get` returns the stored script the
same way. Pure helpers here (host-side mirror of script_chunks.c); the
session methods in session.py drive the exchange.
"""
from __future__ import annotations

import base64
import zlib

CHUNK_RAW = 384                  # bytes per chunk (512 Base64 chars)
MAX_BYTES = 16384                # SCRIPT_MAX_BYTES (partition tier); devices without the
                                 # "script" partition accept 4096 and answer too_large above
CHUNK_B64 = CHUNK_RAW // 3 * 4

SCRIPT_CMD_SAVE, SCRIPT_CMD_ACTIVATE, SCRIPT_CMD_RESET, SCRIPT_CMD_STOP = 1, 2, 3, 4


class ScriptTransferError(Exception):
    """Device rejected a chunk or the assembled download is inconsistent."""


def crc32(data: bytes) -> int:
    """Reflected CRC-32 (poly 0xEDB88320) — identical to the firmware's
    script_crc32 ("123456789" -> 0xCBF43926)."""
    return zlib.crc32(data) & 0xFFFFFFFF


def to_bytes(source) -> bytes:
    return source.encode("utf-8") if isinstance(source, str) else bytes(source)


def chunk_count(size: int) -> int:
    return (size + CHUNK_RAW - 1) // CHUNK_RAW


def make_chunks(source) -> list[dict]:
    """script_put bodies for `source` (str or bytes), in order."""
    body = to_bytes(source)
    if not body:
        raise ValueError("empty script")
    if len(body) > MAX_BYTES:
        raise ValueError(f"script too large: {len(body)} > {MAX_BYTES} bytes")
    total, crc = chunk_count(len(body)), crc32(body)
    return [{"seq": i, "total": total, "size": len(body), "crc": crc,
             "data": base64.b64encode(body[i * CHUNK_RAW:(i + 1) * CHUNK_RAW]).decode("ascii")}
            for i in range(total)]


def assemble(parts: list[dict]) -> bytes:
    """Body from script_get results (any order); validates seq set, size, CRC."""
    if not parts:
        raise ScriptTransferError("no chunks")
    total, size, crc = parts[0]["total"], parts[0]["size"], parts[0]["crc"]
    by_seq = {}
    for p in parts:
        if (p["total"], p["size"], p["crc"]) != (total, size, crc):
            raise ScriptTransferError("chunk header mismatch")
        by_seq[int(p["seq"])] = base64.b64decode(p["data"], validate=True)
    if sorted(by_seq) != list(range(total)):
        raise ScriptTransferError(f"chunks missing: have {sorted(by_seq)}, need 0..{total - 1}")
    body = b"".join(by_seq[i] for i in range(total))
    if len(body) != size:
        raise ScriptTransferError(f"size mismatch: {len(body)} != {size}")
    if crc32(body) != crc:
        raise ScriptTransferError("crc mismatch")
    return body
