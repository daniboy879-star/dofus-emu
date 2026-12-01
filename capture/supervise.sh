#!/usr/bin/env bash
# Keep capture/run.py alive across kill -9. Start with:
#   nohup ./capture/supervise.sh >/dev/null 2>&1 &
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTANCE="${DOFUS_INSTANCE:-default}"
LOCK_DIR="/tmp/opencode"
LOCK="$LOCK_DIR/dofus-capture-${INSTANCE}.lock"
LOG_DIR="$ROOT_DIR/capture/logs"
LOG_FILE="$LOG_DIR/supervise.log"

mkdir -p "$LOCK_DIR" "$LOG_DIR"

exec 9>"$LOCK"
if ! flock -n 9; then
    echo "capture supervisor already running for $INSTANCE" >&2
    exit 1
fi

cd "$ROOT_DIR" || exit 1

for cmd in python3 node; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "[supervise] missing required command: $cmd" >&2
        exit 1
    fi
done

if [ -z "${DOFUS_CHROME:-}" ]; then
    for c in chromium chromium-browser google-chrome-stable google-chrome; do
        if command -v "$c" >/dev/null 2>&1; then
            export DOFUS_CHROME="$c"
            break
        fi
    done
fi

if [ -z "${DOFUS_CHROME:-}" ] && [ ! -x /usr/bin/chromium ]; then
    echo "[supervise] warning: no chromium/chrome binary found; capture/driver.js may fail (set DOFUS_CHROME)" >&2
fi

# capture/driver.js launches Chromium with --headless=new; xvfb-run is normally
# unnecessary. If headless fails on a minimal host, run under xvfb-run manually.

trap 'kill -TERM "${CHILD:-}" 2>/dev/null || true; wait 2>/dev/null || true; exit 0' INT TERM

while true; do
    python3 "$ROOT_DIR/capture/run.py" --instance "$INSTANCE" &
    CHILD=$!
    wait "$CHILD"
    echo "[supervise] run.py exited $(date -Is); restarting in 2s" >>"$LOG_FILE"
    sleep 2
done
