"""Canonical per-user paths shared by the host and Python processes."""

from __future__ import annotations

import os
from pathlib import Path


def app_data_root() -> Path:
    """Resolve DofusFarm's shared app-data directory on every platform.

    ``DOFUS_APP_DATA_ROOT`` wins. Otherwise use Windows ``LOCALAPPDATA`` or
    the XDG data directory (falling back to ``~/.local/share``) on Linux.
    """
    explicit = os.environ.get("DOFUS_APP_DATA_ROOT", "").strip()
    if explicit:
        return Path(explicit)
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / "DofusFarm"
    if os.name == "nt":
        return Path.home() / "AppData" / "Local" / "DofusFarm"
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "DofusFarm"
