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

# -- preflight ---------------------------------------------------------------
# Fail here rather than at launch time with a blank window.
PREFLIGHT_FAIL=0

# Read the loader cache once: `ldconfig -p | grep -q` returns 141 under
# `pipefail` (grep exits early and SIGPIPEs ldconfig), which would report the
# library missing on machines that have it.
LDCACHE="$(ldconfig -p 2>/dev/null || true)"
if [[ "$LDCACHE" != *libwebkit2gtk-4.1.so* ]]; then
    echo "[ERROR] libwebkit2gtk-4.1 is not installed; the desktop window cannot be created."
    echo "        Arch/CachyOS: sudo pacman -S webkit2gtk-4.1"
    echo "        Debian/Ubuntu: sudo apt-get install libwebkit2gtk-4.1-0"
    echo "        Fedora: sudo dnf install webkit2gtk4.1"
    PREFLIGHT_FAIL=1
fi

if ! command -v node >/dev/null 2>&1; then
    echo "[ERROR] node is not on PATH; the client bundle server cannot run."
    PREFLIGHT_FAIL=1
fi

if ! command -v git-lfs >/dev/null 2>&1; then
    echo "[WARN] git-lfs is not installed. The build does not need it, but every"
    echo "       'git status' / 'git add' in this repo will fail on the LFS filters"
    echo "       (*.jsonl, *.db, *.pkl, *.pt, ...). Install it and run 'git lfs install'."
fi

if [[ $PREFLIGHT_FAIL -ne 0 ]]; then
    echo
    echo "Fix the errors above (./scripts/setup-linux.sh can install them) and re-run."
    exit 1
fi

if command -v go >/dev/null 2>&1; then
    echo "[1/4] Building dofus-net-proxy from scripts/cmd/dofus-net-proxy..."
    (cd scripts && go build -ldflags "-s -w" -o ../dofus-net-proxy ./cmd/dofus-net-proxy)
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
    # Publish into a clean directory so a personal file left in an old build
    # cannot be copied into this installation.
    PUBLISH_DIR="$(mktemp -d)"
    trap 'rm -rf -- "$PUBLISH_DIR"' EXIT
    dotnet publish "$ROOT_DIR/desktop/DofusFarm.Desktop.csproj" \
        -f net10.0 -c Release -r linux-x64 --self-contained true \
        -p:PublishSingleFile=true \
        -o "$PUBLISH_DIR"
    mkdir -p "$ROOT_DIR/dist/linux"
    cp -a "$PUBLISH_DIR/." "$ROOT_DIR/dist/linux/"
else
    echo "[ERROR] dotnet is not on PATH."
    exit 1
fi

echo "[4/4] Installing binary, icon, and desktop entry..."
mkdir -p "$INSTALL_DIR" "$HOME/.local/bin" "$ICON_DIR" "$HOME/.local/share/applications" "$HOME/.config/dofus-rig"
cp -a "$PUBLISH_DIR/." "$INSTALL_DIR/"

BIN_PATH="$INSTALL_DIR/DofusFarm"

# Persist repo root for launches from outside the repo (terminal from ~, etc.)
printf '%s\n' "$ROOT_DIR" > "$HOME/.config/dofus-rig/repo_root"

# Wrapper so CLI launches always know the repo root.
#
# `> "$BIN_LINK"` follows symlinks. When ~/.local/bin/dofus-rig was a symlink
# to the installed binary (which an earlier install method left behind), this
# redirect wrote the 129-byte wrapper *over* the 99 MB app, and every launch
# then silently re-executed the wrapper forever. Delete the link first and
# verify the binary survived.
rm -f "$BIN_LINK"
cat << WRAPPER > "$BIN_LINK"
#!/usr/bin/env bash
export DOFUS_RIG_ROOT="$ROOT_DIR"
exec "$BIN_PATH" "\$@"
WRAPPER
chmod +x "$BIN_LINK"

if [[ ! -x "$BIN_PATH" || ! -s "$BIN_PATH" ]]; then
    echo "[ERROR] $BIN_PATH is missing or empty after install."
    exit 1
fi
BIN_SIZE=$(stat -c %s "$BIN_PATH")
if [[ "$BIN_SIZE" -lt 1000000 ]]; then
    echo "[ERROR] $BIN_PATH is only ${BIN_SIZE} bytes; the published binary did not land."
    echo "        Check that dist/linux/DofusFarm is the published app, then re-run."
    exit 1
fi

ICON_SRC="$ROOT_DIR/icon.png"
if [[ ! -f "$ICON_SRC" ]]; then
    ICON_SRC="$(find "$ROOT_DIR" -maxdepth 4 -iname "*icon*.png" | head -n 1 || true)"
fi
# The repo ships .ico files but no PNG. Convert one if a converter is present;
# a missing icon is cosmetic, so it never fails the build.
if [[ -z "${ICON_SRC:-}" || ! -f "$ICON_SRC" ]]; then
    for conv in magick convert; do
        if command -v "$conv" >/dev/null 2>&1 && [[ -f "$ROOT_DIR/app_icon.ico" ]]; then
            if "$conv" "$ROOT_DIR/app_icon.ico[0]" "$ICON_DIR/$APP_ID.png" 2>/dev/null; then
                ICON_SRC="$ICON_DIR/$APP_ID.png"
                echo "[icon] converted app_icon.ico -> $APP_ID.png"
            fi
            break
        fi
    done
fi
if [[ -n "${ICON_SRC:-}" && -f "$ICON_SRC" && "$ICON_SRC" != "$ICON_DIR/$APP_ID.png" ]]; then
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
echo
echo "Installed to: $INSTALL_DIR"
echo "Repo root (client bundle + Python brain are read from here): $ROOT_DIR"
echo "If you move or delete that folder, re-run ./compile.sh to re-point the launcher."
