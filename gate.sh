#!/usr/bin/env bash
# gate.sh - one command that decides whether the tree is green. Exits nonzero on failure.
#
# Twin of gate.bat. gate.bat runs on the embedded interpreter (runtimes\python)
# because that is what ships; there is no embedded interpreter on Linux, so this
# prefers, in order: a bundled runtime, a repo-local .venv (which is where
# scripts/install-python-ai.sh puts the AI tier when the distro Python is
# externally managed), and finally PATH.
#
#   ./gate.sh                 # local gate; JAX/Kaggle training suites are skipped
#   ./gate.sh --training      # include those training suites (Kaggle/CI runs)
#   ./gate.sh --list          # what would run
#   ./gate.sh --only combat   # suites whose path matches
#   ./gate.sh --strict        # warnings are failures
#
# Every argument is passed through to dofus-network/tools/gate.py unchanged.
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR" || exit 1

PY=""
for candidate in runtimes/python/bin/python3 .venv/bin/python venv/bin/python python/bin/python3; do
    if [[ -x "$candidate" ]]; then PY="$candidate"; break; fi
done

if [[ -z "$PY" ]]; then
    if command -v python3 >/dev/null 2>&1; then
        PY=python3
    elif command -v python >/dev/null 2>&1; then
        PY=python
    else
        echo "[ERROR] no Python interpreter found; run ./scripts/setup-linux.sh first" >&2
        exit 1
    fi
fi

if [[ ! -f dofus-network/tools/gate.py ]]; then
    echo "[ERROR] dofus-network/tools/gate.py is missing; is this the repo root?" >&2
    exit 1
fi

exec "$PY" dofus-network/tools/gate.py "$@"
