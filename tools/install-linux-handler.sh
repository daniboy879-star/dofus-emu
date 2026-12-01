#!/usr/bin/env bash
set -euo pipefail

WEB_PORT="${DOFUS_WEB_PORT:-8765}"
APP_DIR="${HOME}/.local/share/applications"
mkdir -p "$APP_DIR"

if ! command -v curl >/dev/null 2>&1; then
    echo "warning: curl not found; dofustouch:// handler requires curl" >&2
fi

DESKTOP_FILE="$APP_DIR/dofustouch-handler.desktop"
cat > "$DESKTOP_FILE" <<EOF
[Desktop Entry]
Name=Dofus Touch OAuth Handler
Exec=bash -c 'curl -sG --data-urlencode "url=\$1" "http://127.0.0.1:${WEB_PORT}/__oauth_callback" >/dev/null 2>&1' _ %u
Type=Application
Terminal=false
NoDisplay=true
MimeType=x-scheme-handler/dofustouch;
EOF

if command -v xdg-mime >/dev/null 2>&1; then
    xdg-mime default dofustouch-handler.desktop x-scheme-handler/dofustouch || true
fi
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi

echo "Registered dofustouch:// handler -> http://127.0.0.1:${WEB_PORT}/__oauth_callback"
