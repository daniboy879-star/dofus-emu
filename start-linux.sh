#!/usr/bin/env bash
# start-linux.sh - dev runner: relay + static client server, no GUI host.
#
# This is the quick "look at the client in a browser" path. It is NOT the
# installed app: `./compile.sh` builds and installs that.
#
#   ./start-linux.sh          # relay on 8880, client on 8765
#   DOFUS_WEB_PORT=9000 ./start-linux.sh
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

PROXY_PORT="${DOFUS_PROXY_PORT:-8880}"
WEB_PORT="${DOFUS_WEB_PORT:-8765}"

PIDS=()
cleanup() {
    local pid
    for pid in "${PIDS[@]+"${PIDS[@]}"}"; do
        kill "$pid" 2>/dev/null || true
    done
}
trap cleanup EXIT INT TERM

fail() { echo "[ERROR] $*" >&2; exit 1; }

# -- preconditions ----------------------------------------------------------
command -v node >/dev/null 2>&1 || fail "node is not on PATH (install nodejs, or run ./scripts/setup-linux.sh)"
[[ -f tools/linux-web-server.js ]] || fail "tools/linux-web-server.js is missing"
[[ -f client/www/standalone.html ]] || fail "client/www/standalone.html is missing; the client bundle was never built"

port_busy() {
    # Bash's /dev/tcp is enough here and needs no extra tooling.
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}

# -- relay ------------------------------------------------------------------
# Build only the relay. The old script ran the whole compile.sh (dotnet publish
# + install into ~/.local/share) just to obtain this one binary.
if [[ ! -x ./dofus-net-proxy ]]; then
    command -v go >/dev/null 2>&1 || fail "dofus-net-proxy is missing and go is not on PATH (run ./scripts/setup-linux.sh)"
    echo "[1/3] Building dofus-net-proxy..."
    ( cd scripts && go build -ldflags "-s -w" -o ../dofus-net-proxy ./cmd/dofus-net-proxy )
fi

if port_busy "$PROXY_PORT"; then
    echo "[1/3] relay already listening on 127.0.0.1:${PROXY_PORT}"
else
    echo "[1/3] Starting dofus-net-proxy on 127.0.0.1:${PROXY_PORT}..."
    ./dofus-net-proxy -host 127.0.0.1 -port "$PROXY_PORT" -quiet &
    PIDS+=($!)
fi

# -- web server -------------------------------------------------------------
if port_busy "$WEB_PORT"; then
    echo "[2/3] web server already listening on 127.0.0.1:${WEB_PORT}"
else
    echo "[2/3] Serving client/www on http://127.0.0.1:${WEB_PORT}/standalone.html..."
    DOFUS_WEB_PORT="$WEB_PORT" DOFUS_PROXY_PORT="$PROXY_PORT" node "$ROOT_DIR/tools/linux-web-server.js" &
    PIDS+=($!)
fi

# -- readiness --------------------------------------------------------------
# Announce only once the page actually answers. The old script printed "Ready"
# immediately after backgrounding node, which is before node has bound the port.
echo "[3/3] Waiting for the client page..."
ready=0
for _ in $(seq 1 100); do
    if command -v curl >/dev/null 2>&1; then
        if curl -fsS -m 2 "http://127.0.0.1:${WEB_PORT}/standalone.html" >/dev/null 2>&1; then
            ready=1; break
        fi
    elif port_busy "$WEB_PORT"; then
        ready=1; break
    fi
    sleep 0.1
done

if [[ $ready -eq 0 ]]; then
    fail "the web server did not answer on :${WEB_PORT} within 10 s"
fi

echo
echo "Ready: http://127.0.0.1:${WEB_PORT}/standalone.html"
echo "Proxy: 127.0.0.1:${PROXY_PORT} (point a browser or the host at it)"
echo "Press Ctrl+C to stop."
wait
