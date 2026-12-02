"""Measured-lane trajectory logger joining DecisionResult, QuestAdvanceProbe, and verifier."""
import hashlib
import json
from pathlib import Path
from typing import Any

from agent.verifier import verdict_to_label

VOLATILE_KEYS = {"t_dispatch", "t_recv", "session_id", "timestamp"}


def canonical_id(record: dict[str, Any]) -> str:
    clean = {k: v for k, v in record.items() if k not in VOLATILE_KEYS}
    blob = json.dumps(clean, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


class MeasuredTrajectoryLogger:
    def __init__(self, out_path: Path, build_hash: str) -> None:
        self.out_path = out_path
        self.build_hash = build_hash
        verifier = Path(__file__).resolve().parent / "verifier.py"
        self.verifier_path = "dofus-network/agent/verifier.py"
        self.verifier_build = hashlib.sha256(verifier.read_bytes()).hexdigest()[:12]
        self.out_path.parent.mkdir(parents=True, exist_ok=True)

    def log_step(
        self,
        decision_id: str,
        state: dict[str, Any],
        decision_result: Any,
        verifier_verdict: str,
        delta: dict[str, Any],
        failure_class: str = "none",
        inbound_replies: list[dict[str, Any]] | None = None,
        activity: str = "default",
    ) -> list[dict[str, Any]]:
        """Emit 1 executed record + N masked-out near-miss records for the same state."""
        written = []
        chosen = decision_result.chosen
        # Normalise here, not downstream: the log is the label source, and a raw
        # `advanced` under a field the corpus reads as `moved` made every successful
        # step a near-miss (and every `failed` row an unlabelled negative).
        mapped = verdict_to_label(verifier_verdict)
        label = mapped["label"]
        if failure_class in ("", "none") and mapped["failure_class"]:
            failure_class = mapped["failure_class"]

        candidates = []
        for cand in [chosen, *list(decision_result.all_annotated)]:
            entry = {
                "tool": cand.get("tool", ""),
                "args": cand.get("args", {}) if isinstance(cand.get("args"), dict) else {},
                "pre_vector": cand.get("pre_vector", {}),
                "is_legal": bool(cand.get("is_legal", True)),
                "blocked": cand.get("blocked"),
            }
            if not any((c["tool"], c["args"]) == (entry["tool"], entry["args"]) for c in candidates):
                candidates.append(entry)

        exec_rec = {
            "schema": "measured-decision-v1",
            "decision_id": decision_id,
            "decision": {"decision_id": decision_id, "tool": chosen["tool"], "args": chosen.get("args", {})},
            "obs": state,
            "candidates": candidates,
            "verdict": {
                "label": label,
                "verifier": self.verifier_path,
                "verifier_build": self.verifier_build,
                "failure_class": failure_class,
                "delta": delta,
                "raw": str(verifier_verdict),
            },
            "provenance": "measured",
            "build": self.build_hash,
            "activity": activity,
            "state": state,
            "relational_features": decision_result.relational_features,
            "candidate": {"tool": chosen["tool"], "args": chosen.get("args", {})},
            "pre": chosen.get("pre_vector", {}),
            "pre_vector": chosen.get("pre_vector", {}),
            "is_legal": chosen.get("is_legal", True),
            "executed": True,
            "source": decision_result.source,
            "pred_prob": decision_result.confidence,
            "verifier_verdict": label,
            "verifier_verdict_raw": str(verifier_verdict),
            "delta": delta,
            "failure_class": failure_class,
            "inbound_replies": inbound_replies or [],
            "near_miss": label != "moved",
        }
        exec_rec["id"] = canonical_id(exec_rec)
        written.append(exec_rec)

        for cand in decision_result.all_annotated:
            if cand.get("is_legal", True):
                continue
            nm_rec = {
                "schema": "measured-decision-v1",
                "decision_id": decision_id,
                "decision": {"decision_id": decision_id, "tool": cand["tool"], "args": cand.get("args", {})},
                "obs": state,
                "candidates": candidates,
                "verdict": {
                    "label": "no_change",
                    "verifier": self.verifier_path,
                    "verifier_build": self.verifier_build,
                    "failure_class": f"blocked:{cand.get('blocked', 'unknown')}",
                    "delta": {},
                    "raw": "rejected",
                },
                "provenance": "measured",
                "build": self.build_hash,
                "activity": activity,
                "state": state,
                "relational_features": decision_result.relational_features,
                "candidate": {"tool": cand["tool"], "args": cand.get("args", {})},
                "pre": cand.get("pre_vector", {}),
                "pre_vector": cand.get("pre_vector", {}),
                "is_legal": False,
                "blocked": cand.get("blocked"),
                "executed": False,
                "source": "masked_out",
                "pred_prob": 0.0,
                "verifier_verdict": "rejected",
                "delta": {},
                "failure_class": f"blocked:{cand.get('blocked', 'unknown')}",
                "inbound_replies": [],
                "near_miss": True,
            }
            nm_rec["id"] = canonical_id(nm_rec)
            written.append(nm_rec)

        with self.out_path.open("a", encoding="utf-8") as f:
            for rec in written:
                f.write(json.dumps(rec, sort_keys=True) + "\n")

        return written
