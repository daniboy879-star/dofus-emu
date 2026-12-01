#!/usr/bin/env python3
"""Continuously decode wire captures and refresh playtime for an instance."""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", required=True)
    ap.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args()
    while True:
        subprocess.run([sys.executable, str(ROOT / "proto" / "decode.py"), "--instance", args.instance], cwd=ROOT)
        subprocess.run([sys.executable, str(ROOT / "capture" / "playtime.py"), "--instance", args.instance], cwd=ROOT)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
