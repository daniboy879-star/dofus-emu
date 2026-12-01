#!/usr/bin/env python3
"""Convenience entrypoint for tools/run_verification_compiler.py."""

from __future__ import annotations

import runpy
from pathlib import Path


if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "tools" / "run_verification_compiler.py"
    runpy.run_path(str(target), run_name="__main__")
