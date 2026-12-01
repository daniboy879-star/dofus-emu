#!/usr/bin/env bash
# Keep capture/run.py alive across kill -9. Start with:
#   nohup /home/sao/Documents/dofus-emu/capture/supervise.sh >/dev/null 2>&1 &
set -u
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTANCE="${DOFUS_INSTANCE:-default}"
LOCK="/tmp/opencode/dofus-capture-${INSTANCE}.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
    echo "capture supervisor already running for $INSTANCE" >&2
    exit 1
fi
cd "$ROOT_DIR" || exit 1
trap 'kill -TERM "${CHILD:-}" 2>/dev/null || true; wait 2>/dev/null || true; exit 0' INT TERM
while true; do
    python3 "$ROOT_DIR/capture/run.py" --instance "$INSTANCE" &
    CHILD=$!
    wait "$CHILD"
    echo "[supervise] run.py exited $(date -Is); restarting in 2s" >>"$ROOT_DIR/capture/logs/supervise.log"
    sleep 2
done
