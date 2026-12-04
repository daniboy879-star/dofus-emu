"""Shared helpers for command-log tools."""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterator, List

ROOT = Path(__file__).resolve().parent.parent


def default_command_logs() -> List[Path]:
    patterns = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        patterns.append(str(Path(local) / "DofusFarm" / "autopilot*.jsonl"))
    patterns.append(str(ROOT / "trajectories" / "autopilot*.jsonl"))
    paths: List[Path] = []
    for pattern in patterns:
        paths.extend(Path(match) for match in glob.glob(pattern))
    return sorted({path for path in paths if path.is_file()})


def iter_jsonl_dicts(path: Path) -> Iterator[Dict[str, Any]]:
    """Yield dict rows from a JSONL file. Malformed lines and OSError are skipped."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            row = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(row, dict):
            yield row
