"""Versioned rollback for single-file learned artifacts.

Before replacing an existing artifact, keep old bytes as `<name>.previous.json`.
`restore_previous` puts them back. Rollback is a reversible file copy, not policy.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any


def previous_path(path: Path) -> Path:
    p = Path(path)
    return p.with_name(f"{p.stem}.previous{p.suffix}")


def _atomic_copy(source: Path, target: Path) -> None:
    t = Path(target)
    t.parent.mkdir(parents=True, exist_ok=True)
    tmp = t.with_name(t.name + ".tmp")
    shutil.copyfile(source, tmp)
    os.replace(tmp, t)


def archive_previous(path: Path) -> Path | None:
    p = Path(path)
    if not p.is_file():
        return None
    prev = previous_path(p)
    _atomic_copy(p, prev)
    return prev


def publish(source: Path, target: Path) -> Path:
    t = Path(target)
    archive_previous(t)
    _atomic_copy(source, t)
    return t


def restore_previous(path: Path) -> dict[str, Any]:
    p = Path(path)
    prev = previous_path(p)
    if not prev.is_file():
        return {"restored": False, "reason": "no_previous", "artifact": str(p)}
    _atomic_copy(prev, p)
    return {"restored": True, "artifact": str(p), "previous": str(prev)}
