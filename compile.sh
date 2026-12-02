#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT_DIR"

APP_ID="dofus-rig"
APP_NAME="Dofus Rig"
INSTALL_DIR="$HOME/.local/share/$APP_ID"
BIN_LINK="$HOME/.local/bin/$APP_ID"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
DESKTOP_FILE="$HOME/.local/share/applications/$APP_ID.desktop"

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -rf "$INSTALL_DIR" "$BIN_LINK" "$ICON_DIR/$APP_ID.png" "$DESKTOP_FILE" "$HOME/Desktop/$APP_ID.desktop"
    update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
    echo "Uninstalled $APP_NAME."
    exit 0
fi

echo "=========================================================="
echo "   DOFUS TOUCH FARM LINUX BUILD & INSTALL"
echo "=========================================================="
echo

if command -v go >/dev/null 2>&1; then
    echo "[1/4] Building dofus-net-proxy from scripts/dofus-net-proxy.go..."
    (cd scripts && go build -ldflags "-s -w" -o ../dofus-net-proxy dofus-net-proxy.go contracts_gen.go)
else
    echo "[WARN] go is not on PATH; skipping dofus-net-proxy build."
fi

if command -v node >/dev/null 2>&1; then
    echo "[2/4] Running client patch-engine and JS stability checks..."
    node tools/patch-engine.js
    if [ -f desktop/client/www/build/script.js ] && [ -d client/www/build ]; then
        cp desktop/client/www/build/script.js client/www/build/script.js
    fi
    npm test
else
    echo "[ERROR] node is not on PATH."
    exit 1
fi

if command -v dotnet >/dev/null 2>&1; then
    echo "[3/4] Building Linux desktop binary (net10.0)..."
    dotnet publish "$ROOT_DIR/desktop/DofusFarm.Desktop.csproj" \
        -f net10.0 -c Release -r linux-x64 --self-contained true \
        -p:PublishSingleFile=true \
        -o "$ROOT_DIR/dist/linux"
else
    echo "[ERROR] dotnet is not on PATH."
    exit 1
fi

echo "[4/4] Installing binary, icon, and desktop entry..."
mkdir -p "$INSTALL_DIR" "$HOME/.local/bin" "$ICON_DIR" "$HOME/.local/share/applications" "$HOME/.config/dofus-rig"
cp -rf "$ROOT_DIR/dist/linux/." "$INSTALL_DIR/"

BIN_PATH="$INSTALL_DIR/DofusFarm"

# Persist repo root for launches from outside the repo (terminal from ~, etc.)
printf '%s\n' "$ROOT_DIR" > "$HOME/.config/dofus-rig/repo_root"

# Wrapper so CLI launches always know the repo root.
cat << WRAPPER > "$BIN_LINK"
#!/usr/bin/env bash
export DOFUS_RIG_ROOT="$ROOT_DIR"
exec "$BIN_PATH" "\$@"
WRAPPER
chmod +x "$BIN_LINK"

ICON_SRC="$ROOT_DIR/icon.png"
if [[ ! -f "$ICON_SRC" ]]; then
    ICON_SRC="$(find "$ROOT_DIR" -maxdepth 4 -iname "*icon*.png" | head -n 1 || true)"
fi
if [[ -n "${ICON_SRC:-}" && -f "$ICON_SRC" ]]; then
    cp -f "$ICON_SRC" "$ICON_DIR/$APP_ID.png"
fi

cat << DESKTOP > "$DESKTOP_FILE"
[Desktop Entry]
Type=Application
Name=$APP_NAME
Comment=Dofus Touch Farm Desktop Runner
Path=$ROOT_DIR
Exec=$BIN_LINK
Icon=$APP_ID
Terminal=false
Categories=Game;Utility;
DESKTOP
chmod +x "$DESKTOP_FILE"

update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

echo "Linux build and install finished! Launch '$APP_NAME' from your app menu or run: $APP_ID"
