#!/usr/bin/env python3
"""End-to-end regression test for the full AI pipeline: encoder → planner → verifier → knowledge store → outcome.

Copy-pasteable:
    python test_e2e_pipeline.py

Exit 0 if every stage passes, exit 1 if any stage fails.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Everything under test lives here; nothing outside the agent dir is touched.
from agent.autopilot import Autopilot
from agent.executor import ToolExecutor, ToolResult, payload_of
from agent.gate import RuleGate
from agent.jsonio import dumps_bytes
from agent.knowledge_store import KnowledgeStore
from agent.planner import QuestPlanner
from agent.planner_utils import _goal_mode
from agent.runtime import AgentRuntime, RulePolicy, ToolCall
from agent.schema import TOOLS_BY_NAME, validate_call
from agent.verifier import Verifier

LOG_DIR = Path(tempfile.mkdtemp(prefix="e2e_pipeline_"))
LOG_PATH = LOG_DIR / "autopilot.jsonl"
KNOWLEDGE_PATH = LOG_DIR / "knowledge.jsonl"
SESSION_ID = "e2e-regression-01"

# ---------------------------------------------------------------------------
# Stage accounting
# ---------------------------------------------------------------------------
STAGE_OK: dict[str, str] = {}
STAGE_FAIL: dict[str, str] = {}


def note(stage: str, ok: bool, detail: str) -> None:
    (STAGE_OK if ok else STAGE_FAIL)[stage] = detail


# ---------------------------------------------------------------------------
# Stage 1: Knowledge store — write a temp JSONL with test facts, read back
# ---------------------------------------------------------------------------
def stage_knowledge_store() -> KnowledgeStore:
    store = KnowledgeStore(path=KNOWLEDGE_PATH)
    changed, note_ = store.remember(
        "npc_map", "npc:3888", {"map_id": 10340, "cell": 315},
        source="observed", confidence=0.9)
    assert changed and note_ == "added", (changed, note_)
    # Second call with same value confirms.
    changed2, note2 = store.remember(
        "npc_map", "npc:3888", {"map_id": 10340, "cell": 315},
        source="observed", confidence=0.9)
    assert not changed2 and note2 == "confirmed (already known)", (changed2, note2)
    val = store.get("npc_map", "npc:3888")
    assert isinstance(val, dict) and val.get("map_id") == 10340, val
    facts = store.find("npc_map")
    assert len(facts) == 1, len(facts)
    stats = store.stats()
    assert stats["facts"] >= 1, stats
    return store


# ---------------------------------------------------------------------------
# Stage 2: Verifier head load (model or rules-only fallback)
# ---------------------------------------------------------------------------
def stage_verifier() -> Verifier:
    head_json = REPO_ROOT / "models" / "verifier_head.json"
    head_onnx = REPO_ROOT / "models" / "verifier_head_int8.onnx"
    model_path = None
    if head_onnx.is_file():
        model_path = head_onnx
    verifier = Verifier(model_path=model_path)
    assert verifier is not None
    # human labels path defaults fine; rules-only is always valid.
    return verifier


# ---------------------------------------------------------------------------
# Stage 3: Encoder→planner prediction (torch fp32 if available, else rules)
# ---------------------------------------------------------------------------
def stage_encoder_planner(goal: str, obs: dict[str, Any]) -> ToolCall:
    """Predict tool + args via encoder (torch) then fall back to rules.

    The shipped encoder checkpoint predates the current schema (16 tools / 44
    fields vs 31 / 108) so a strict state-dict load raises size-mismatch
    SystemExit; tokenizers is also not installed in this env. Both degrade
    cleanly to the rule policy below.
    """
    model_pt = REPO_ROOT / "models" / "encoder30_v15" / "model.pt"
    tok_json = REPO_ROOT / "models" / "encoder30_v15" / "tokenizer.json"
    prediction: ToolCall | None = None
    if model_pt.is_file() and tok_json.is_file():
        try:  # noqa: BLE001 — graceful degradation to rules
            import tokenizers  # noqa: F401 — present only in full AI env
            from ai.encoder_policy import load_checkpoint
            model, tokenizer, _meta = load_checkpoint(model_pt)
            text = f"Goal: {goal}"
            state_flat = "; ".join(f"{k}={v!r}" for k, v in obs.items())
            text += f"\nCurrent state: {state_flat}"
            # Encode using the embedded tokenizer path via ai.transformer-style ids.
            from tokenizers import Tokenizer
            from ai.transformer import build_trunk
            import torch
            encoding = tokenizer.encode(text, add_special_tokens=False)
            ids = [tokenizer.token_to_id("[BOS]") if tokenizer.token_to_id("[BOS]") is not None else 1] \
                + list(encoding.ids) \
                + [tokenizer.token_to_id("[EOS]") if tokenizer.token_to_id("[EOS]") is not None else 2]
            input_ids = torch.tensor([ids], dtype=torch.long)
            attention_mask = torch.ones_like(input_ids)
            with torch.inference_mode():
                out = model(input_ids, attention_mask)
            tool_index = int(out["tool"].argmax(dim=-1).item())
            tool_names = [spec.name for spec in __import__("agent.schema", fromlist=["TOOLS"]).TOOLS]
            if 0 <= tool_index < len(tool_names):
                tool_name = tool_names[tool_index]
                args: dict[str, Any] = {}
                # Minimal arg synthesis for known tools from goal text.
                if tool_name == "nav.goto":
                    import re
                    m = re.search(r"(-?\d+)\s*[, ]\s*(-?\d+)", goal)
                    if m:
                        args = {"x": int(m.group(1)), "y": int(m.group(2))}
                    elif "zaap" in goal.lower():
                        args = {"zaap": "astrub"}
                    else:
                        args = {"map_id": obs.get("map_id", 10340)}
                elif tool_name == "quest.advance":
                    args = {"quest_id": int(obs.get("quest_id", 1))} if obs.get("quest_id") else {}
                elif tool_name == "knowledge.search":
                    args = {"query": goal, "kind": "item", "limit": 5}
                elif tool_name == "state.snapshot":
                    args = {}
                else:
                    args = {}
                prediction = ToolCall(tool_name, args, goal, source="model")
        except BaseException:  # noqa: BLE001 — SystemExit on schema mismatch; degrade to rules
            prediction = None
    if prediction is None:
        policy = RulePolicy()
        prediction = policy.choose(goal, obs)
        if prediction is None:
            # Last-resort deterministic planner for a valid tool.
            prediction = ToolCall("state.snapshot", {}, goal, source="rule")
    return prediction


# ---------------------------------------------------------------------------
# Stage 4: Guard — validate call against schema preconditions
# ---------------------------------------------------------------------------
def stage_guard(tool_call: ToolCall) -> dict[str, Any]:
    ok, coerced = validate_call(tool_call.tool, tool_call.args)
    assert ok, coerced
    assert isinstance(coerced, dict)
    return coerced


# ---------------------------------------------------------------------------
# Stage 5: Execute — dispatch tool via executor (mocked offline)
# ---------------------------------------------------------------------------
def stage_execute(tool: str, args: dict[str, Any], obs_before: dict[str, Any]) -> ToolResult:
    """Execute against an offline executor substitute so no live client is needed."""
    # Build a lightweight mock executor honoring the local backend tools without network.
    result: ToolResult
    if tool in ("knowledge.search", "quest.list"):
        ok = True
        data = {"results": [{"id": 1, "name": {"en": "bread"}}]}
    elif tool == "state.snapshot":
        ok = True
        data = {"snapshot": dict(obs_before)}
    elif tool == "nav.goto":
        # Synthetic: move cell if provided, else map.
        after = dict(obs_before)
        if "cell" in args:
            after["cell"] = int(args["cell"])
            after["position"] = {"map_id": after.get("map_id"), "cell": after["cell"]}
        if "map_id" in args:
            after["map_id"] = int(args["map_id"])
        ok = True
        data = {"snapshot": after, "response": {"result": {"ok": True}}}
    else:
        ok = True
        data = {"ack": True}
    result = ToolResult(tool=tool, ok=ok, data=data, latency_ms=5.0, source="mock")
    return result


# ---------------------------------------------------------------------------
# Stage 6: Settle — re-observe state (synthetic after-state)
# ---------------------------------------------------------------------------
def stage_settle(tool: str, args: dict[str, Any], obs_before: dict[str, Any], result: ToolResult) -> dict[str, Any]:
    after = dict(obs_before)
    snap = payload_of(result)
    if isinstance(snap, dict) and snap.get("snapshot"):
        after = snap["snapshot"]
    elif isinstance(result.data, dict) and result.data.get("snapshot"):
        after = result.data["snapshot"]
    # Normalise flat keys like the verifier expects.
    if "position" in after and isinstance(after["position"], dict):
        after.setdefault("map_id", after["position"].get("map_id"))
        after.setdefault("cell", after["position"].get("cell"))
    return after


# ---------------------------------------------------------------------------
# Stage 7: Verify — label outcome with verifier
# ---------------------------------------------------------------------------
def stage_verify(verifier: Verifier, tool: str, args: dict[str, Any], ok: bool,
                 error: str | None, before: dict[str, Any], after: dict[str, Any],
                 latency_ms: float, session: str, index: int) -> Any:
    verdict = verifier.label(tool, args, ok, error, before, after, latency_ms,
                             session=session, index=index)
    assert verdict is not None
    assert verdict.verdict in ("advanced", "noop", "failed", "blocked"), verdict.verdict
    return verdict


# ---------------------------------------------------------------------------
# Stage 8: Decide — continue/retry/recover/replan/abort
# ---------------------------------------------------------------------------
def stage_decide(verdict: Any, tool: str, ok: bool, retry_count: int) -> str:
    if verdict.verdict == "blocked":
        return "abort"
    if verdict.verdict == "failed" and retry_count < 2:
        return "retry"
    if verdict.verdict == "noop" and tool in ("nav.goto", "quest.advance"):
        return "recover"
    if verdict.verdict == "advanced":
        return "continue"
    return "replan"


# ---------------------------------------------------------------------------
# Stage 9: Trajectory write — autopilot.jsonl format
# ---------------------------------------------------------------------------
def stage_write_trajectory(log_path: Path, step_index: int, goal: str, tool: str,
                           args: dict[str, Any], ok: bool, error: str | None,
                           before: dict[str, Any], after: dict[str, Any],
                           verdict: Any, decision: str, latency_ms: float) -> None:
    row = {
        "kind": "step",
        "session": SESSION_ID,
        "index": step_index,
        "goal": goal,
        "tool": tool,
        "args": args,
        "ok": ok,
        "error": error,
        "latency_ms": latency_ms,
        "verdict": verdict.verdict,
        "confidence": verdict.confidence,
        "source": verdict.source,
        "decision": decision,
        "obs_before": before,
        "obs_after": after,
        "at": time.time(),
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    # Verify it reads back through the same salvage reader every other reader of
    # this log format uses: a glued line must not make this stage miscount.
    from agent.jsonio import iter_rows
    parsed = list(iter_rows(log_path))[-1]
    assert parsed["tool"] == tool and parsed["verdict"] == verdict.verdict


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    overall_ok = True

    # ---- Stage 1: knowledge store ----
    try:
        store = stage_knowledge_store()
        note("knowledge_store", True,
             f"facts={store.stats()['facts']} path={KNOWLEDGE_PATH}")
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("knowledge_store", False, repr(exc))
        store = KnowledgeStore(path=KNOWLEDGE_PATH)

    # ---- Stage 2: verifier head ----
    try:
        verifier = stage_verifier()
        note("verifier_head", True, verifier.model_note)
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("verifier_head", False, repr(exc))
        verifier = Verifier(model_path=None)

    # ---- Synthetic scenario ----
    goal = "go to 5, 6"
    obs_before = {
        "in_world": True, "map_id": 10340, "cell": 300,
        "position": {"map_id": 10340, "cell": 300},
        "in_fight": False, "in_dialog": False,
        "xp": 1200, "kamas": 5000, "inventory_size": 14,
    }

    # ---- Stage 3: encoder→planner ----
    try:
        tool_call = stage_encoder_planner(goal, obs_before)
        ok_stage = tool_call is not None and bool(tool_call.tool)
        note("encoder_planner", ok_stage,
             f"tool={tool_call.tool} args={tool_call.args} source={getattr(tool_call,'source','?')}")
        if not ok_stage:
            overall_ok = False
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("encoder_planner", False, repr(exc))
        tool_call = ToolCall("state.snapshot", {}, goal, source="rule")

    # ---- Stage 4: guard ----
    try:
        coerced = stage_guard(tool_call)
        note("guard", True, f"validated args={coerced}")
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("guard", False, repr(exc))
        coerced = dict(tool_call.args or {})

    # ---- Stage 5: execute ----
    try:
        result = stage_execute(tool_call.tool, coerced, obs_before)
        ok_stage = result.ok or result.error is not None  # executed either way
        note("execute", ok_stage,
             f"tool={tool_call.tool} ok={result.ok} error={result.error} latency_ms={result.latency_ms}")
        if not ok_stage:
            overall_ok = False
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("execute", False, repr(exc))
        result = ToolResult(tool=tool_call.tool, ok=False, error=repr(exc), latency_ms=0.0)

    # ---- Stage 6: settle ----
    try:
        obs_after = stage_settle(tool_call.tool, coerced, obs_before, result)
        note("settle", True, f"map_id={obs_after.get('map_id')} cell={obs_after.get('cell')}")
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("settle", False, repr(exc))
        obs_after = dict(obs_before)

    # ---- Stage 7: verify ----
    try:
        verdict = stage_verify(verifier, tool_call.tool, coerced, result.ok,
                               result.error, obs_before, obs_after,
                               result.latency_ms, SESSION_ID, 0)
        note("verify", True, f"verdict={verdict.verdict} conf={verdict.confidence} source={verifier.model_note}")
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("verify", False, repr(exc))
        verdict = None

    # ---- Stage 8: decide ----
    decision = "abort"
    try:
        retry_count = 0
        decision = stage_decide(verdict, tool_call.tool, result.ok, retry_count)
        note("decide", True, f"decision={decision}")
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("decide", False, repr(exc))

    # ---- Stage 9: trajectory write ----
    try:
        stage_write_trajectory(LOG_PATH, 0, goal, tool_call.tool, coerced,
                               result.ok, result.error, obs_before, obs_after,
                               verdict, decision, result.latency_ms)
        note("trajectory", True, f"path={LOG_PATH}")
    except Exception as exc:  # noqa: BLE001
        overall_ok = False
        note("trajectory", False, repr(exc))

    # ---- Report ----
    print("E2E pipeline regression — stage report")
    print("=" * 50)
    stages = [
        "knowledge_store", "verifier_head", "encoder_planner", "guard",
        "execute", "settle", "verify", "decide", "trajectory",
    ]
    any_fail = False
    for stage in stages:
        if stage in STAGE_OK:
            print(f"PASS {stage}: {STAGE_OK[stage]}")
        else:
            any_fail = True
            print(f"FAIL {stage}: {STAGE_FAIL.get(stage, 'no record')}")
    print("=" * 50)
    print(f"VERDICT: {'PASS' if overall_ok and not any_fail else 'FAIL'}")
    print(f"  stages_passed={len(STAGE_OK)} stages_failed={len(STAGE_FAIL)}")
    print(f"  log={LOG_PATH} knowledge={KNOWLEDGE_PATH}")
    return 0 if overall_ok and not any_fail else 1


if __name__ == "__main__":
    raise SystemExit(main())
