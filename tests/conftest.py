# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda

"""Test setup: put the linux_server root on the import path + helpers."""
import os
import socket
import sys
import tempfile
from pathlib import Path

# Persist the tests' admin web sessions in a temporary file instead of
# ./.admin_sessions.json (working directory).
os.environ.setdefault("FOUNTAIN_SESSION_FILE",
                      os.path.join(tempfile.mkdtemp(prefix="fountain_test_"),
                                   "admin_sessions.json"))

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def free_port() -> int:
    """Determine a free TCP port (best-effort, for local test servers)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port
