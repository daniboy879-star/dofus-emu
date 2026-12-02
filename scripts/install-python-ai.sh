#!/usr/bin/env bash
# install-python-ai.sh - install the Python tiers on Linux.
#
# Twin of install-python-ai.bat. On Windows `setup.exe` installs requirements.txt
# and install-python-ai.bat adds requirements-ai.txt on top. Linux has neither,
# so this script does both by hand:
#
#   ./scripts/install-python-ai.sh            # runtime tier, then AI tier
#   ./scripts/install-python-ai.sh --runtime  # runtime tier only (numba, numpy, requests)
#   ./scripts/install-python-ai.sh --check    # report what is importable, change nothing
#   ./scripts/install-python-ai.sh --python /usr/bin/python3   # pin the interpreter
#
# Pin the interpreter when `python3` on PATH is not the one you mean. This is
# common on a machine with a tool-managed or pyenv Python ahead of the system
# one: without --python the tiers would be installed into whatever PATH happens
# to resolve first.
#
# Where the packages land matters. When the interpreter is PEP 668 "externally
# managed" (Debian/Ubuntu, and anything shipping the marker), pip refuses to
# write to it. Rather than pass --break-system-packages and mutate the distro's
# Python, this creates a repo-local .venv. desktop/PlatformPaths.cs already
# looks for .venv/bin/python after the bundled runtime, so the host picks it up
# with no further wiring and nothing outside this directory is touched.
#
# The venv is created with --system-site-packages on purpose: a machine that
# already has torch and scipy system-wide should not re-download 600 MB to
# satisfy a tier that is mostly present. Packages pip installs into the venv
# still take precedence over the system copies.
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

RUNTIME_ONLY=0
CHECK_ONLY=0
PINNED_PY=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --runtime) RUNTIME_ONLY=1 ;;
        --check)   CHECK_ONLY=1 ;;
        --python)  shift; PINNED_PY="${1:-}" ;;
        --python=*) PINNED_PY="${1#--python=}" ;;
        -h|--help) awk 'NR>1 && /^set -/ {exit} NR>1 {sub(/^# ?/,""); print}' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

# What each tier is supposed to make importable. Typed here rather than derived
# from the requirements files, because this is a preflight: it has to fail
# loudly when a tier "installed" but did not land where the host looks.
RUNTIME_MODULES=(numba numpy requests)
AI_MODULES=(onnxruntime torch transformers tokenizers scikit-learn joblib safetensors scipy)

have() { command -v "$1" >/dev/null 2>&1; }

find_python() {
    local c
    for c in runtimes/python/bin/python3 runtimes/python/bin/python \
             .venv/bin/python venv/bin/python python/bin/python3; do
        [[ -x "$c" ]] && { printf '%s' "$c"; return 0; }
    done
    if have python3; then printf 'python3'; return 0; fi
    if have python;  then printf 'python';  return 0; fi
    return 1
}

# True when pip will refuse to write to this interpreter (PEP 668).
#
# A venv is always writable, and it inherits the marker through sysconfig:
# inside a venv, sysconfig.get_path("stdlib") still points at the base
# interpreter's directory, so testing the marker alone reports every venv as
# externally managed. sys.prefix != sys.base_prefix is the standard way to tell.
externally_managed() {
    "$1" - >/dev/null 2>&1 <<'PYCODE'
import os, sys, sysconfig
if sys.prefix != sys.base_prefix:
    raise SystemExit(1)
stdlib = sysconfig.get_path("stdlib") or ""
raise SystemExit(0 if os.path.exists(os.path.join(stdlib, "EXTERNALLY-MANAGED")) else 1)
PYCODE
}

# Print the modules from the given list that $1 cannot import.
missing_from() {
    local py="$1"; shift
    local out=() m
    for m in "$@"; do
        "$py" -c "import $m" >/dev/null 2>&1 || out+=("$m")
    done
    printf '%s' "${out[*]:-}"
}

PY=""
if [[ -n "$PINNED_PY" ]]; then
    PY="$PINNED_PY"
    [[ -x "$PY" ]] || PY="$(command -v "$PINNED_PY" 2>/dev/null || true)"
    [[ -n "$PY" ]] || { echo "[ERROR] --python '$PINNED_PY' is not executable"; exit 1; }
else
    PY="$(find_python)" || { echo "[ERROR] no Python interpreter found (need python3)"; exit 1; }
    # Resolve to an absolute path: `python3` may be a shim on PATH, and the
    # check has to report the interpreter it actually measured, not the name.
    PY="$(command -v "$PY" 2>/dev/null || echo "$PY")"
fi

if [[ $CHECK_ONLY -eq 1 ]]; then
    PYVER="$("$PY" -c 'import sys; print(sys.version.split()[0])' 2>/dev/null || echo '?')"
    echo "=========================================================="
    echo "   Python tiers on $PYVER via $PY"
    echo "=========================================================="
    R_MISS="$(missing_from "$PY" "${RUNTIME_MODULES[@]}")"
    A_MISS="$(missing_from "$PY" "${AI_MODULES[@]}")"
    [[ -z "$R_MISS" ]] \
        && echo "  [ok] runtime tier: ${RUNTIME_MODULES[*]}" \
        || echo "  [MISSING] runtime tier: $R_MISS"
    [[ -z "$A_MISS" ]] \
        && echo "  [ok] AI tier: ${AI_MODULES[*]}" \
        || echo "  [OPTIONAL] AI tier: $A_MISS"
    if externally_managed "$PY"; then
        echo
        echo "  $PY is externally managed (PEP 668): an install will use .venv."
    fi

    # The runtime tier is what the product drives with, so its absence fails the
    # check. The AI tier only sharpens the planner -- planner_nn falls back to the
    # deterministic planner without it -- so it is reported and not counted.
    if [[ -z "$R_MISS" ]]; then
        [[ -z "$A_MISS" ]] || { echo; echo "Install the optional AI tier with:  $0"; }
        exit 0
    fi
    echo
    echo "Run without --check to install the missing tiers."
    exit 1
fi

# --- pick the interpreter pip is allowed to write to -------------------------
TARGET="$PY"
if externally_managed "$PY"; then
    if [[ ! -x .venv/bin/python ]]; then
        echo "[..] $PY is externally managed; creating .venv (system site-packages visible)"
        "$PY" -m venv --system-site-packages .venv \
            || { echo "[ERROR] could not create .venv. Install python3-venv and re-run."; exit 1; }
    fi
    TARGET=".venv/bin/python"
    echo "[ok] installing into .venv, which the desktop host discovers automatically"
fi
echo "[ok] interpreter: $TARGET"

# --- tier 1: what the product drives with -----------------------------------
echo
echo "[1/2] Runtime tier (requirements.txt)"
"$TARGET" -m pip install -r requirements.txt --no-warn-script-location -q
if [[ $? -ne 0 ]]; then
    echo "[ERROR] The runtime tier failed to install. Nothing else here will work; check the"
    echo "        network connection or the proxy settings in network.ini and run this again."
    exit 1
fi

# --- tier 2: the opt-in AI stack --------------------------------------------
if [[ $RUNTIME_ONLY -eq 0 ]]; then
    echo "[2/2] AI tier (requirements-ai.txt) -- torch and friends, several hundred MB"
    "$TARGET" -m pip install -r requirements-ai.txt --no-warn-script-location
    if [[ $? -ne 0 ]]; then
        echo "[ERROR] The AI tier failed to install. Training/export and the optional torch"
        echo "        policies will not run; the Sentinel and the rest of the product do."
        exit 1
    fi
else
    echo "[2/2] skipped (--runtime)"
fi

# --- preflight: did it land where the host will look? ------------------------
echo
echo "Verifying imports with $TARGET ..."
R_MISS="$(missing_from "$TARGET" "${RUNTIME_MODULES[@]}")"
if [[ -n "$R_MISS" ]]; then
    echo "[ERROR] still not importable after install: $R_MISS"
    exit 1
fi
echo "  [ok] ${RUNTIME_MODULES[*]}"

if [[ $RUNTIME_ONLY -eq 0 ]]; then
    A_MISS="$(missing_from "$TARGET" "${AI_MODULES[@]}")"
    if [[ -n "$A_MISS" ]]; then
        echo "[WARN] AI tier installed but these are still not importable: $A_MISS"
        echo "       The product degrades gracefully (planner_nn falls back to the"
        echo "       deterministic planner), so this is not fatal -- but the learned"
        echo "       policy will not run."
    else
        echo "  [ok] ${AI_MODULES[*]}"
    fi
fi

echo
echo "[SUCCESS] Python tiers installed."
echo "Note: the encoder and learned-command paths also need their weight files, and"
echo "those are not shipped -- copy them in from the repo, as install-python-ai.bat says."
