#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PROXY_PORT="${DOFUS_PROXY_PORT:-8880}"
WEB_PORT="${DOFUS_WEB_PORT:-8765}"

PIDS=()
cleanup() {
    for pid in "${PIDS[@]:-}"; do
        if kill -0 "$pid" 2>/dev/null; then
            kill "$pid" 2>/dev/null || true
        fi
    done
}
trap cleanup EXIT INT TERM

if [ ! -x ./dofus-net-proxy ]; then
    echo "[INFO] dofus-net-proxy not found; building..."
    ./compile.sh
fi

echo "[1/2] Starting dofus-net-proxy on 127.0.0.1:${PROXY_PORT}..."
./dofus-net-proxy -host 127.0.0.1 -port "$PROXY_PORT" -quiet &
PIDS+=($!)

echo "[2/2] Serving client/www on http://127.0.0.1:${WEB_PORT}/standalone.html..."
DOFUS_WEB_PORT="$WEB_PORT" node "$ROOT_DIR/tools/linux-web-server.js" >/dev/null 2>&1 &
PIDS+=($!)

echo "Ready: http://127.0.0.1:${WEB_PORT}/standalone.html (Proxy: 127.0.0.1:${PROXY_PORT})"
echo "Press Ctrl+C to stop."
wait
