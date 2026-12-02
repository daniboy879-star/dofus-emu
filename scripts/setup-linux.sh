#!/usr/bin/env bash
# setup-linux.sh - install everything the Linux host and the repo tooling need.
#
# Run once after cloning (or after migrating the tree from Windows):
#
#   ./scripts/setup-linux.sh            # check, then install what is missing
#   ./scripts/setup-linux.sh --check    # report only, change nothing
#   ./scripts/setup-linux.sh --ai       # also install the optional Python AI tier
#
# It installs packages and enables git-lfs for this clone. It does not touch
# your data, your git history, or anything outside the package manager and
# `git config --local`. With --ai it additionally runs
# scripts/install-python-ai.sh, which installs Python packages into .venv
# rather than the distro interpreter when that interpreter is PEP 668 managed.
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

CHECK_ONLY=0
WITH_AI=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --check) CHECK_ONLY=1 ;;
        --ai)    WITH_AI=1 ;;
        -h|--help) awk 'NR>1 && /^set -/ {exit} NR>1 {sub(/^# ?/,""); print}' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

have() { command -v "$1" >/dev/null 2>&1; }

# The shared library the Linux webview needs. Photino.NET 4.x links against
# WebKitGTK 4.1; without it the GUI window cannot be created at all.
# Read the cache into a variable first: `ldconfig -p | grep -q` returns 141
# under `pipefail` because grep exits early and SIGPIPEs ldconfig, which made
# this check report "missing" on machines where the library was installed.
have_webkit() {
    local cache
    cache="$(ldconfig -p 2>/dev/null)" || return 1
    [[ "$cache" == *libwebkit2gtk-4.1.so* ]]
}

# WebKitGTK decodes audio through GStreamer, and every distro here packages
# gst-plugins-good as an *optional* dependency of webkit2gtk-4.1 -- so a correct
# install of the webview can still have no `deinterleave`. The first sound the
# client plays then logs "GStreamer element deinterleave not found" followed by a
# cascade of GObject criticals from the null element. Audio only: the window, the
# game and the agent bridge all work without it.
have_gst_element() {
    command -v gst-inspect-1.0 >/dev/null 2>&1 || return 1
    gst-inspect-1.0 "$1" >/dev/null 2>&1
}

detect_pm() {
    if have pacman; then echo pacman
    elif have apt-get; then echo apt
    elif have dnf; then echo dnf
    else echo ""; fi
}

PM="$(detect_pm)"

# Package names per manager, in the order they are checked.
pkg_for() {
    local key="$1"
    case "$PM" in
        pacman)
            case "$key" in
                dotnet) echo "dotnet-sdk" ;;
                node)   echo "nodejs" ;;
                go)     echo "go" ;;
                python) echo "python" ;;
                lfs)    echo "git-lfs" ;;
                webkit) echo "webkit2gtk-4.1" ;;
                gtk)    echo "gtk3" ;;
                xdg)    echo "xdg-utils" ;;
                media)  echo "gst-plugins-good" ;;
            esac ;;
        apt)
            case "$key" in
                dotnet) echo "dotnet-sdk-10.0" ;;
                node)   echo "nodejs" ;;
                go)     echo "golang-go" ;;
                python) echo "python3" ;;
                lfs)    echo "git-lfs" ;;
                webkit) echo "libwebkit2gtk-4.1-0" ;;
                gtk)    echo "libgtk-3-0" ;;
                xdg)    echo "xdg-utils" ;;
                media)  echo "gstreamer1.0-plugins-good" ;;
            esac ;;
        dnf)
            case "$key" in
                dotnet) echo "dotnet-sdk-10.0" ;;
                node)   echo "nodejs" ;;
                go)     echo "golang" ;;
                python) echo "python3" ;;
                lfs)    echo "git-lfs" ;;
                webkit) echo "webkit2gtk4.1" ;;
                gtk)    echo "gtk3" ;;
                xdg)    echo "xdg-utils" ;;
                media)  echo "gstreamer1-plugins-good" ;;
            esac ;;
    esac
}

MISSING=()
add_missing() {
    local key="$1" label="$2" pkg
    pkg="$(pkg_for "$key")"
    [[ -z "$pkg" ]] && pkg="$label"
    MISSING+=("$pkg")
    echo "  [MISSING] $label  ->  package '$pkg'"
}

echo "=========================================================="
echo "   DofusFarm Linux environment check"
echo "   package manager: ${PM:-<none detected>}"
echo "=========================================================="

have dotnet  && echo "  [ok] dotnet $(dotnet --version 2>/dev/null)"        || add_missing dotnet "dotnet SDK 10"
have node    && echo "  [ok] node $(node --version 2>/dev/null)"            || add_missing node   "node"
have go      && echo "  [ok] go $(go version 2>/dev/null | cut -d' ' -f3)"  || add_missing go     "go"
have python3 && echo "  [ok] python3 $(python3 --version 2>/dev/null)"      || add_missing python "python3"
have git-lfs && echo "  [ok] git-lfs $(git-lfs version 2>/dev/null | cut -d' ' -f1)" || add_missing lfs "git-lfs"
have_webkit  && echo "  [ok] libwebkit2gtk-4.1 present"                     || add_missing webkit "webkit2gtk-4.1"
have_gst_element deinterleave && echo "  [ok] gst-plugins-good (webview audio)" || add_missing media "gst-plugins-good"
have xdg-open && echo "  [ok] xdg-open present"                             || add_missing xdg "xdg-utils"

# git-lfs matters even when the binary is installed: the filters only run when
# `git lfs install` has registered them for this user.
if have git-lfs; then
    if ! git config --get filter.lfs.clean >/dev/null 2>&1; then
        if [[ $CHECK_ONLY -eq 0 ]]; then
            git lfs install >/dev/null 2>&1 && echo "  [fixed] git-lfs filters registered for this user"
        else
            echo "  [TODO] git lfs install (filters are not registered)"
        fi
    fi
fi

PKGS_OK=1
do_install() {
    case "$PM" in
        pacman) sudo pacman -S --needed --noconfirm "${MISSING[@]}" ;;
        apt)    sudo apt-get update && sudo apt-get install -y "${MISSING[@]}" ;;
        dnf)    sudo dnf install -y "${MISSING[@]}" ;;
        *)      return 1 ;;
    esac
}

if [[ ${#MISSING[@]} -ne 0 ]]; then
    PKGS_OK=0
    if [[ $CHECK_ONLY -eq 1 ]]; then
        echo
        echo "Run without --check to install the missing packages."
    elif [[ -z "$PM" ]]; then
        echo
        echo "No supported package manager found. Install manually: ${MISSING[*]}"
        exit 1
    else
        echo
        echo "Installing: ${MISSING[*]}"
        if ! do_install; then
            echo
            echo "[ERROR] install failed. Run your package manager for: ${MISSING[*]}"
            echo "        then re-run this script."
            exit 1
        fi
        if have git-lfs; then
            git lfs install >/dev/null 2>&1 && echo "[ok] git-lfs filters registered"
        fi
        # Re-check from the top so the report reflects what the install changed.
        # The AI tier flag has to survive the re-entry or --ai would be lost.
        if [[ $WITH_AI -eq 1 ]]; then
            exec "$0" --check --ai
        else
            exec "$0" --check
        fi
    fi
fi

# ---------------------------------------------------------------------------
# Python tiers. On Windows these come from setup.exe (runtime tier) and
# install-python-ai.bat (AI tier); Linux has neither, so install-python-ai.sh is
# where they come from. The runtime tier is what the product actually drives
# with, so its absence is reported as a problem; the AI tier is optional and its
# absence only degrades the learned planner.
# ---------------------------------------------------------------------------
echo
PY_TIERS_OK=1
if [[ -x scripts/install-python-ai.sh ]]; then
    if [[ $WITH_AI -eq 1 && $CHECK_ONLY -eq 0 ]]; then
        echo "Installing the Python tiers..."
        scripts/install-python-ai.sh || exit 1
    else
        scripts/install-python-ai.sh --check || PY_TIERS_OK=0
    fi
else
    echo "  [WARN] scripts/install-python-ai.sh is missing; cannot check the Python tiers"
fi

if [[ $PKGS_OK -eq 1 && $PY_TIERS_OK -eq 1 ]]; then
    echo
    echo "Everything required is installed."
    exit 0
fi

echo
if [[ $PY_TIERS_OK -eq 0 ]]; then
    echo "Python packages are missing. Install them with:  ./scripts/setup-linux.sh --ai"
fi
exit 1
