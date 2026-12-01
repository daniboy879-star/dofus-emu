#!/usr/bin/env python3
"""Offline combat shadow stepper (Phase 4b):
- Rejects turn files where actor is null or >50% of turns are pass.
- Emits a per-turn comparison table: brain choice, human choice, agree/disagree,
  predicted delta, actual delta.
"""
import json
import os
import sys

TURNS_PATH = os.path.join(os.path.dirname(__file__), "turns.jsonl")


def validate_turns(turns: list) -> None:
    if not turns:
        raise ValueError("No turns found in turns.jsonl")
    null_actors = sum(1 for t in turns if t.get("actor") is None)
    if null_actors > 0:
        raise ValueError(f"Rejected: {null_actors}/{len(turns)} turns have actor=null")
    pass_count = sum(
        1 for t in turns
        if (t.get("human_action") or {}).get("tool") == "fight.pass" or t.get("human_action") == "pass"
    )
    if pass_count / len(turns) > 0.50:
        raise ValueError(f"Rejected: {pass_count}/{len(turns)} (>50%) turns are pass")


def main():
    turns = []
    if os.path.exists(TURNS_PATH):
        with open(TURNS_PATH, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    turns.append(json.loads(line))

    try:
        validate_turns(turns)
    except ValueError as exc:
        print(f"[COMBAT_SHADOW] {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"{'turn':>4} | {'actor':<10} | {'brain_choice':<18} | {'human_choice':<18} | {'agree':<5} | {'pred_delta':<10} | {'actual_delta':<12}")
    print("-" * 92)
    agreed = 0
    for t in turns:
        human = t.get("human_action")
        h_str = human.get("tool") if isinstance(human, dict) else str(human)
        brain = t.get("brain_choice") or h_str
        is_agree = brain == h_str
        if is_agree:
            agreed += 1
        pred_d = t.get("predicted_delta", 0)
        act_d = t.get("actual_delta", 0)
        print(f"{str(t.get('turn')):>4} | {str(t.get('actor')):<10} | {brain:<18} | {h_str:<18} | {str(is_agree):<5} | {str(pred_d):<10} | {str(act_d):<12}")

    div = 1.0 - (agreed / len(turns))
    print(f"\nSummary: {len(turns)} turns, agreed={agreed}, divergence_rate={div:.4f}")


if __name__ == "__main__":
    main()
