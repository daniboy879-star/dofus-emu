#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

echo "=========================================================="
echo "   DOFUS TOUCH FARM LINUX BUILD"
echo "=========================================================="
echo

if command -v go >/dev/null 2>&1; then
    echo "[1/3] Building dofus-net-proxy from scripts/dofus-net-proxy.go..."
    (cd scripts && go build -ldflags "-s -w" -o ../dofus-net-proxy dofus-net-proxy.go contracts_gen.go)
else
    echo "[WARN] go is not on PATH; skipping dofus-net-proxy build."
fi

if command -v node >/dev/null 2>&1; then
    echo "[2/3] Running client patch-engine and JS stability checks..."
    node tools/patch-engine.js
    if [ -f desktop/client/www/build/script.js ] && [ -d client/www/build ]; then
        cp desktop/client/www/build/script.js client/www/build/script.js
    fi
    npm test
else
    echo "[ERROR] node is not on PATH."
    exit 1
fi

echo "[3/3] Linux build finished successfully!"
