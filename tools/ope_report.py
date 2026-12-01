"""Off-policy evaluation (OPE) report skeleton.

Grounded in the repo's existing OPE/probe surface:
- ``dofus-network/tools/ope_probe.py`` measures propensity overlap, SNIPS, ESS,
  weight tails, and clustered power before trusting an off-policy claim.
- ``dofus-network/agent/policy.py`` / decision logs carry behavior actions and
  observation context; live corpora are observational.

This module defines a doubly-robust (DR) OPE placeholder interface with explicit
required inputs and TODOs. It does **not** produce causal estimates until the
TODOs are implemented and the overlap/power checks pass.

Required inputs (minimum):
- Logged rows with context x, behavior action a, observed outcome/reward y.
- Behavior propensity pi_b(a|x) (logged or estimated/cross-fitted out-of-fold).
- Target policy probability pi_t(a|x) for the logged action, or a target policy.
- Optional outcome model Q_hat(x,a) for DR; required for low-variance DR.

Doubly-robust estimator (placeholder target):
    V_DR = 1/n * sum_i [ Q_hat(x_i, pi_t) + w_i * (y_i - Q_hat(x_i, a_i)) ]
    w_i = pi_t(a_i|x_i) / pi_b(a_i|x_i)

TODOs before trusting output:
- [ ] Define reward/outcome mapping per decision type (moved/progress/quest delta/value).
- [ ] Cross-fit behavior propensity model by segment/session; no in-fold scoring.
- [ ] Implement/plug target policy pi_t(a|x) from the candidate policy artifact.
- [ ] Fit outcome model Q_hat(x,a) with cross-fitting (or justify direct method).
- [ ] Add weight clipping/self-normalization policy and report sensitivity.
- [ ] Add segment-cluster bootstrap confidence intervals.
- [ ] Gate estimates on ESS/overlap/power thresholds from ope_probe.py.

Usage:
    python tools/ope_report.py --data data/transitions_v2 --json
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = REPO_ROOT / "data" / "transitions_v2"


@dataclass
class OPEInputs:
    """Required inputs for an OPE run.

    TODO: Replace loose dict rows with a typed schema once the decision log format
    is stabilized for policy evaluation.
    """

    context_key: str = "x"
    action_key: str = "tool"
    reward_key: str = "moved"  # TODO: define task-specific reward.
    behavior_prob_key: str = "pi_b"  # TODO: log or estimate propensities.
    target_prob_key: str = "pi_t"  # TODO: compute from target policy.
    q_hat_key: str = "q_hat"  # TODO: optional direct-method prediction.
    segment_key: str = "segment"


@dataclass
class OPEEstimate:
    estimator: str
    value: Optional[float]
    n: int
    ess: Optional[float] = None
    ess_pct: Optional[float] = None
    ci95: Optional[List[float]] = None
    status: str = "todo"
    notes: List[str] = field(default_factory=list)
    diagnostics: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _iter_rows(path: Path) -> Iterable[Dict[str, Any]]:
    if not path.is_file():
        return
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def load_rows(data: Path) -> List[Dict[str, Any]]:
    if data.is_file():
        return list(_iter_rows(data))
    rows: List[Dict[str, Any]] = []
    for name in ("train.jsonl", "val.jsonl", "test.jsonl"):
        rows.extend(_iter_rows(data / name))
    if not rows:
        rows.extend(_iter_rows(data))
    return rows


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return float(int(value))
    if isinstance(value, (int, float)):
        return float(value)
    return None


def check_inputs(rows: Sequence[Dict[str, Any]], inputs: OPEInputs) -> Dict[str, Any]:
    present = {
        "context": 0,
        "action": 0,
        "reward": 0,
        "pi_b": 0,
        "pi_t": 0,
        "q_hat": 0,
        "segment": 0,
    }
    for row in rows:
        present["context"] += int(inputs.context_key in row)
        present["action"] += int(inputs.action_key in row)
        present["reward"] += int(_as_float(row.get(inputs.reward_key)) is not None)
        present["pi_b"] += int(_as_float(row.get(inputs.behavior_prob_key)) is not None)
        present["pi_t"] += int(_as_float(row.get(inputs.target_prob_key)) is not None)
        present["q_hat"] += int(_as_float(row.get(inputs.q_hat_key)) is not None)
        present["segment"] += int(inputs.segment_key in row)
    missing = [k for k, v in present.items() if k in {"context", "action", "reward"} and v == 0]
    return {
        "rows": len(rows),
        "present": present,
        "missing_required": missing,
        "ready_for_dr": len(rows) > 0 and not missing and present["pi_b"] > 0 and present["pi_t"] > 0,
        "has_outcome_model": present["q_hat"] > 0,
    }


def estimate_ips(rows: Sequence[Dict[str, Any]], inputs: OPEInputs) -> OPEEstimate:
    """IPS/SNIPS placeholder. TODO: implement with clipping, self-normalization, CIs."""
    est = OPEEstimate(estimator="ips_snips", value=None, n=len(rows))
    est.notes.append("TODO: implement IPS/SNIPS with logged or cross-fitted pi_b and target pi_t.")
    est.notes.append("TODO: report ESS, max weight, clipped/unclipped sensitivity, and segment bootstrap CI.")
    est.diagnostics["required"] = [inputs.behavior_prob_key, inputs.target_prob_key, inputs.reward_key]
    return est


def estimate_direct_method(rows: Sequence[Dict[str, Any]], inputs: OPEInputs) -> OPEEstimate:
    """Direct method placeholder. TODO: fit/evaluate Q_hat(x,a)."""
    est = OPEEstimate(estimator="direct_method", value=None, n=len(rows))
    est.notes.append("TODO: implement Q_hat(x,a) outcome model and evaluate E_x[E_{a~pi_t} Q_hat(x,a)].")
    est.notes.append("TODO: cross-fit Q_hat to avoid optimistic bias.")
    est.diagnostics["required"] = [inputs.context_key, inputs.q_hat_key]
    return est


def estimate_doubly_robust(rows: Sequence[Dict[str, Any]], inputs: OPEInputs) -> OPEEstimate:
    """Doubly-robust placeholder. TODO: combine DM and IPS with cross-fitting."""
    est = OPEEstimate(estimator="doubly_robust", value=None, n=len(rows))
    est.notes.append("TODO: implement DR: V_DR = mean(Q_hat(x,pi_t) + w*(y - Q_hat(x,a))).")
    est.notes.append("TODO: cross-fit both pi_b and Q_hat by segment/session; never score in-fold.")
    est.notes.append("TODO: compute pi_t(a|x) from the candidate policy for logged actions.")
    est.notes.append("TODO: report ESS/max-weight/tail diagnostics; refuse high-variance estimates.")
    est.notes.append("TODO: add segment-cluster bootstrap CI and sensitivity to clipping.")
    est.diagnostics["required"] = [
        inputs.context_key,
        inputs.action_key,
        inputs.reward_key,
        inputs.behavior_prob_key,
        inputs.target_prob_key,
        inputs.q_hat_key,
    ]
    est.diagnostics["formula"] = "V_DR = (1/n) * sum(Q_hat(x_i,pi_t) + (pi_t(a_i|x_i)/pi_b(a_i|x_i)) * (y_i - Q_hat(x_i,a_i)))"
    return est


def build_report(rows: Sequence[Dict[str, Any]], inputs: OPEInputs) -> Dict[str, Any]:
    checks = check_inputs(rows, inputs)
    estimates = [
        estimate_direct_method(rows, inputs).to_dict(),
        estimate_ips(rows, inputs).to_dict(),
        estimate_doubly_robust(rows, inputs).to_dict(),
    ]
    return {
        "status": "placeholder",
        "inputs": asdict(inputs),
        "input_check": checks,
        "estimates": estimates,
        "gates": {
            "overlap": "TODO: reuse ope_probe.py ESS/max-weight/confident-share diagnostics.",
            "power": "TODO: reuse ope_probe.py cluster-effective sample/MDE diagnostics.",
            "reward": "TODO: define and validate outcome/reward semantics for the target decision.",
        },
        "notes": [
            "This is a skeleton. No OPE estimate is computed.",
            "Grounding: see dofus-network/tools/ope_probe.py for SNIPS/ESS/power measurement.",
        ],
    }


def render_text(report: Dict[str, Any]) -> str:
    lines = ["== OPE report (placeholder)"]
    checks = report.get("input_check", {})
    lines.append(f"rows={checks.get('rows')} missing_required={checks.get('missing_required')} ready_for_dr={checks.get('ready_for_dr')}")
    present = checks.get("present", {})
    lines.append("present: " + ", ".join(f"{k}={v}" for k, v in present.items()))
    for est in report.get("estimates", []):
        lines.append(f"[{est['estimator']}] status={est['status']} value={est['value']}")
        for note in est.get("notes", []):
            lines.append(f"  - {note}")
    for note in report.get("notes", []):
        lines.append(f"note: {note}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data", default=str(DEFAULT_DATA), help="JSONL file or directory with train/val/test.jsonl")
    p.add_argument("--reward", default="moved", help="Reward/outcome field name")
    p.add_argument("--action", default="tool", help="Action field name")
    p.add_argument("--context", default="x", help="Context/feature field name")
    p.add_argument("--behavior-prob", default="pi_b", help="Behavior propensity field name")
    p.add_argument("--target-prob", default="pi_t", help="Target policy probability field name")
    p.add_argument("--q-hat", default="q_hat", help="Outcome model prediction field name")
    p.add_argument("--segment", default="segment", help="Segment/cluster field for bootstrap/CV")
    p.add_argument("--json", action="store_true", help="Emit JSON report")
    p.add_argument("--out", default=None, help="Write JSON report to file")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    inputs = OPEInputs(
        context_key=args.context,
        action_key=args.action,
        reward_key=args.reward,
        behavior_prob_key=args.behavior_prob,
        target_prob_key=args.target_prob,
        q_hat_key=args.q_hat,
        segment_key=args.segment,
    )
    rows = load_rows(Path(args.data))
    report = build_report(rows, inputs)
    report["data"] = str(args.data)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
