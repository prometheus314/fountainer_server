#!/usr/bin/env bash
# Copyright (c) 2026 Melowsyne Unipessoal Lda, All Rights Reserved.
#
# Fountainer Server: Umgebung + ALLE Tests bei jedem Build (Arbeitspaket
# 07.11.26, Aufgabe 4).
#
#   ./build.sh            venv anlegen/aktualisieren, pytest (tests/ inkl.
#                         tests/robustness/), Docker-Image bauen (wenn docker da)
#   ./build.sh --no-docker   ohne Docker-Image
#   ./build.sh --no-tests    nur venv + Docker
#   ./build.sh -k S7         pytest-Ausdruck durchreichen (hier: nur S7-Tests)
#
# venv liegt AUSSERHALB des Repos (SHARE ist noexec):
#   ${FOUNTAINER_BUILD_DIR:-~/.cache/fountainer_build}/server_venv
# mit requirements.txt (websockets==12.0, aiohttp, pytest) + pytest-timeout.
# Die Robustheitstests dokumentieren bekannte Schwachstellen als
# xfail(strict=True) -> der Build bleibt gruen, die Liste steht im Report
# und in tests/robustness/FINDINGS.md. Wird eine Schwachstelle behoben,
# schlaegt der strikte xfail an und erinnert daran, den Marker zu entfernen.
# Nichts hier verbindet sich mit einem echten Geraet oder mit pi002.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

VENV="${FOUNTAINER_BUILD_DIR:-$HOME/.cache/fountainer_build}/server_venv"
RUN_TESTS=1; RUN_DOCKER=1; PYTEST_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --no-tests)  RUN_TESTS=0 ;;
        --no-docker) RUN_DOCKER=0 ;;
        -h|--help)   sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)           PYTEST_ARGS+=("$1") ;;
    esac
    shift
done

echo "==> [1] Python-Umgebung ($VENV)"
if [ ! -x "$VENV/bin/python" ]; then
    python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install -q --disable-pip-version-check -r requirements.txt pytest-timeout
"$VENV/bin/python" - <<'PY'
import websockets, pytest, aiohttp, sys
print(f"    python {sys.version.split()[0]}, websockets {websockets.__version__}, "
      f"pytest {pytest.__version__}, aiohttp {aiohttp.__version__}")
assert websockets.__version__.startswith("12."), "websockets 12 erwartet (requirements.txt)"
PY

if [ "$RUN_TESTS" = 1 ]; then
    echo "==> [2] Tests (tests/ + tests/robustness/)"
    "$VENV/bin/python" -m pytest -q -rxX -p no:cacheprovider "${PYTEST_ARGS[@]}"
fi

if [ "$RUN_DOCKER" = 1 ]; then
    if command -v docker >/dev/null && timeout 10 docker info >/dev/null 2>&1; then
        echo "==> [3] Docker-Image fountainer_server:build"
        docker build -q -t fountainer_server:build . >/dev/null
        echo "    OK: docker image fountainer_server:build"
    else
        echo "==> [3] Docker nicht verfuegbar — Image uebersprungen"
    fi
fi
echo "==> FERTIG."
