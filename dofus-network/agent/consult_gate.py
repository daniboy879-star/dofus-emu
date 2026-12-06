"""The head steps aside when it is unsure -- a fitted rule, not a vibes threshold.

Measured 2026-11-04 on the episode-held-out split (3,719 rows, sha256 f1f76b0d86e8):
the shipped tool-policy head scores 0.9043. Deferring to the rule planner whenever the
head's top-2 logit margin falls below 0.75 scores 0.9099 -- 26 rows rescued against 5
broken, paired-sign p = 0.0002 -- while overriding with a *random* answer at exactly the
same gate scores 0.8884, below the incumbent. That control is the whole point: the gate
is not what helps, the second opinion is.

Why a gate at all, when the weight-space route was the plan: the head is at the linear
optimum of its own representation (a from-zero refit of its output layer reproduces
0.9043 to four decimals, and one full-batch gradient step from the incumbent makes it
worse at every learning rate tried), and its hidden layer induces the same 2,064-state
partition as the 42 raw inputs -- so no edit inside this architecture can separate what
the features already fuse. The reachable improvement is *when to ask someone else*.

Fail-open by design: no artifact, no gate. A missing measurement must not silently
change what the agent does.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

GATE_PATH = Path(__file__).resolve().parent.parent / "models" / "consult_gate.json"


def load(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    try:
        doc = json.loads(Path(path or GATE_PATH).read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def floor(path: Optional[Path] = None, doc: Optional[Dict[str, Any]] = None) -> Optional[float]:
    doc = load(path) if doc is None else doc
    try:
        v = float((doc or {}).get("floor"))
    except (TypeError, ValueError, AttributeError):
        return None
    return v if math.isfinite(v) and v > 0 else None


def margin(logits: Optional[Sequence[float]]) -> Optional[float]:
    """Top-2 gap of the raw logits -- the quantity the floor was fitted on.

    Compare against None explicitly: taking the truth value of a numpy array raises
    "ambiguous", and inside the encoder's try/except that surfaces as "the model is
    unusable" -- which would switch the head off in silence rather than gate it.
    """
    if logits is None:
        return None
    vals = sorted(float(v) for v in logits)
    return (vals[-1] - vals[-2]) if len(vals) > 1 else None


def should_defer(logits: Optional[Sequence[float]] = None,
                 gap: Optional[float] = None,
                 gate: Optional[Dict[str, Any]] = None) -> bool:
    """True when the rule planner should make this call instead of the head."""
    if gap is None:
        gap = margin(logits)
    if gap is None:
        return False
    f = floor(doc=gate) if gate is not None else floor()
    return f is not None and gap < f


def applies_to(model_sha256: Optional[str], arch: str = "mlp",
               path: Optional[Path] = None) -> bool:
    """Is this gate fitted for the model that is actually loaded?

    A margin threshold is a property of one model's logit scale, not a constant of
    the task. Carrying 0.75 from the 42-wide head onto a different architecture means
    deferring on a quantity nobody measured -- either never (the gate quietly stops
    existing) or always (the head quietly stops deciding). So an artifact that names
    a model applies only to that model; an older artifact without the field keeps the
    behaviour it was written for.
    """
    doc = load(path)
    if not doc:
        return False
    pinned = doc.get("model_sha256")
    if not pinned:
        return arch == "mlp"
    return bool(model_sha256) and str(pinned) == str(model_sha256)
