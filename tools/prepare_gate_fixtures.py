"""Install the small, pinned real-data fixtures needed by the offline gate.

Run this explicitly on a clean checkout before the gate. Runtime data stays
ignored; a fixture is never silently substituted into a different installed
dataset. Model weights and LFS corpora require their own verified provisioning.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import shutil


ROOT = Path(__file__).resolve().parent.parent
MAP_SHA256 = "c7488cc91894c686ee3490b3e51e25777a843a6e54071449ad27ad73e3f77104"


def prepare(root: Path = ROOT) -> None:
    source = root / "dofus-network/tests/fixtures/maps/100139008.json"
    target = root / "dofus-network/data/maps/100139008.json"
    payload = source.read_bytes()
    if hashlib.sha256(payload).hexdigest() != MAP_SHA256:
        raise ValueError("the pinned gate map fixture has changed")
    if target.exists() and target.read_bytes() != payload:
        raise FileExistsError(
            "refusing to replace existing runtime map data: %s; run the gate in a clean checkout" % target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        shutil.copyfile(source, target)
    print("Prepared verified gate map 100139008 (%d bytes)" % len(payload))


if __name__ == "__main__":
    prepare()
