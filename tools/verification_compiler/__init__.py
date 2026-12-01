"""Verification compiler: adversarial case descriptors and artifact checks.

This package holds small, explicit adversarial-case descriptors and a minimal
compiler/runner that evaluates them against current repository artifacts when
those artifacts are present.
"""

from .compiler import (
    CaseResult,
    VerificationCase,
    VerificationCompiler,
    load_cases,
)

__all__ = [
    "CaseResult",
    "VerificationCase",
    "VerificationCompiler",
    "load_cases",
]
