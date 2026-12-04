"""CLI entry point for combat tools.

Provides ``run_main`` used by ``combat.duel_benchmark`` and other combat
scripts that need a standard argument-parser → run → exit-code flow.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any, Callable, Optional


def run_main(
    build_parser: Callable[[], argparse.ArgumentParser],
    run: Callable[[argparse.Namespace], int],
    argv: Optional[list[str]] = None,
) -> int:
    """Build a parser, parse argv, call run, return its exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    return run(args)


def main(argv: Optional[list[str]] = None) -> int:
    """Standalone main for testing."""
    from combat.duel_benchmark import build_parser, run
    return run_main(build_parser, run, argv)


if __name__ == "__main__":
    sys.exit(main())
