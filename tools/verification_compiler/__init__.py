"""Verification compiler: adversarial case descriptors and artifact checks.

This package holds small, explicit adversarial-case descriptors and a minimal
compiler/runner that evaluates them against current repository artifacts when
those artifacts are present.

The ``compiler`` module (``VerificationCompiler``, ``VerificationCase``,
``CaseResult``, ``load_cases``) is not yet implemented in this tree; importing
it here raised ``ImportError``. When `tools/verification_compiler/compiler.py`
is added, re-export it here and restore ``__all__``.
"""

__all__ = []
