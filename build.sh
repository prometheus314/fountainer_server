#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 Melowsyne Unipessoal Lda
#
# Fountainer Server: environment + ALL tests on every build.
#
#   bash build.sh            create/update venv, pytest (tests/ incl.
#                         tests/robustness/), build Docker image (if docker exists)
#   bash build.sh --no-docker   without Docker image
#   bash build.sh --no-tests    venv + Docker only
#   bash build.sh -k S7         pass a pytest expression through (here: S7 tests only)
#
# The venv lives OUTSIDE the repo (the repo may be on a noexec file system):
#   ${FOUNTAINER_BUILD_DIR:-~/.cache/fountainer_build}/server_venv
# with requirements.txt (websockets==12.0, aiohttp, pytest) + pytest-timeout.
# The robustness tests document known weaknesses as xfail(strict=True) -> the
# build stays green, the list is in the report and in
# tests/robustness/FINDINGS.md. Once a weakness is fixed, the strict xfail
# fails and reminds you to remove the marker.
# Nothing here connects to a real device or to a production server.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

VENV="${FOUNTAINER_BUILD_DIR:-$HOME/.cache/fountainer_build}/server_venv"
RUN_TESTS=1; RUN_DOCKER=1; PYTEST_ARGS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --no-tests)  RUN_TESTS=0 ;;
        --no-docker) RUN_DOCKER=0 ;;
        -h|--help)   sed -n '5,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)           PYTEST_ARGS+=("$1") ;;
    esac
    shift
done

echo "==> [1] Python environment ($VENV)"
if [ ! -x "$VENV/bin/python" ]; then
    python3 -m venv "$VENV"
fi
"$VENV/bin/pip" install -q --disable-pip-version-check -r requirements.txt pytest-timeout
"$VENV/bin/python" - <<'PY'
import websockets, pytest, aiohttp, sys
print(f"    python {sys.version.split()[0]}, websockets {websockets.__version__}, "
      f"pytest {pytest.__version__}, aiohttp {aiohttp.__version__}")
assert websockets.__version__.startswith("12."), "websockets 12 expected (requirements.txt)"
PY

if [ "$RUN_TESTS" = 1 ]; then
    echo "==> [2] Tests (tests/ + tests/robustness/)"
    "$VENV/bin/python" -m pytest -q -rxX -p no:cacheprovider "${PYTEST_ARGS[@]}"
fi

if [ "$RUN_DOCKER" = 1 ]; then
    if command -v docker >/dev/null && timeout 10 docker info >/dev/null 2>&1; then
        echo "==> [3] Docker image fountainer_server:build"
        docker build -q -t fountainer_server:build . >/dev/null
        echo "    OK: docker image fountainer_server:build"
    else
        echo "==> [3] Docker not available — image skipped"
    fi
fi
echo "==> DONE."
