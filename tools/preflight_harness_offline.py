#!/usr/bin/env python3
"""Offline preflight for QuestAdvanceProbe, MeasuredTrajectoryLogger, select_action.

Reads a trajectory JSONL, feeds _messageType frames through a minimal offline
event loop, exercises probe/logger/select_action defensively, and prints a
summary. Intended as a pre-live harness check.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# Make dofus-network packages importable (agent.*, etc.)
for p in (ROOT / "dofus-network", ROOT):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from agent.policy_loop import DecisionResult, select_action  # noqa: E402
from agent.predicates import mask_candidates  # noqa: E402
from agent.quest_probe import QuestAdvanceProbe  # noqa: E402
from agent.state_seeker import state_seeking_fallback  # noqa: E402
from agent.measured_logger import MeasuredTrajectoryLogger  # noqa: E402


def iter_jsonl(path: Path):
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                yield i, json.loads(line), None
            except Exception as e:
                yield i, None, e


def extract_message_frames(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract dicts that look like protocol frames carrying _messageType."""
    frames: list[dict[str, Any]] = []
    seen: set[int] = set()

    def walk(x: Any):
        if isinstance(x, dict):
            oid = id(x)
            if oid in seen:
                return
            seen.add(oid)
            mt = x.get("_messageType")
            if isinstance(mt, str) and mt:
                # Heuristic: accept if it looks like a message frame (has _messageType)
                # Avoid treating metadata schemas as frames; keep it defensive.
                frames.append(x)
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(row)
    # Deduplicate by object identity already handled; also remove obvious non-frame
    # cases where _messageType is just a key listing artifact? Those won't appear as
    # dict values with _messageType key; they appeared as strings in keys arrays.
    return frames


def is_quest_advance_event(row: dict[str, Any]) -> bool:
    """Detect quest.advance-like events in trajectory rows."""
    try:
        # direct tool/action
        tool = row.get("tool") or (row.get("action") or {}).get("tool")
        if tool == "quest.advance":
            return True
        # play_dofus console directive shape
        ev = row.get("event")
        if isinstance(ev, dict):
            text = ev.get("text")
            if isinstance(text, str) and "quest.advance" in text:
                return True
            if ev.get("tool") == "quest.advance":
                return True
            args = ev.get("args")
            if isinstance(args, dict) and args.get("tool") == "quest.advance":
                return True
        # nested
        blob = json.dumps(row, ensure_ascii=False)
        return '"tool":"quest.advance"' in blob or '"tool": "quest.advance"' in blob
    except Exception:
        return False


def synthetic_obs(row: dict[str, Any]) -> dict[str, Any]:
    """Build a synthetic obs dict from a trajectory row, defensively."""
    obs: dict[str, Any] = {}
    if not isinstance(row, dict):
        return obs
    # direct observation
    for key in ("observation", "obs", "state"):
        v = row.get(key)
        if isinstance(v, dict):
            # Merge but keep nested dicts; prefer observation-like keys.
            obs.update(v)
            break
    # common top-level fields
    for k in ("map_id", "in_fight", "open_windows", "npcs", "resources", "interactives",
              "dialog_open", "ui", "quest_active", "settling", "connected"):
        if k in row and k not in obs:
            obs[k] = row[k]
    # derive from play_dofus event recv frames
    ev = row.get("event")
    if isinstance(ev, dict):
        args = ev.get("args")
        if isinstance(args, dict):
            mt = args.get("_messageType")
            if mt == "NpcDialogCreationMessage":
                obs.setdefault("ui", {})
                if isinstance(obs["ui"], dict):
                    obs["ui"]["dialog_open"] = True
                obs["dialog_open"] = True
            if mt == "DialogLeaveMessage":
                obs.setdefault("ui", {})
                if isinstance(obs["ui"], dict):
                    obs["ui"]["dialog_open"] = False
                obs["dialog_open"] = False
            if "mapId" in args and "map_id" not in obs:
                obs["map_id"] = args.get("mapId")
            if "npcId" in args:
                obs.setdefault("npcs", [{"id": args.get("npcId")}])
    # ensure types are sane
    if not isinstance(obs.get("ui"), dict):
        if "ui" in obs:
            obs["ui"] = {}
    return obs


def default_candidates(obs: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"tool": "state.snapshot", "args": {}},
        {"tool": "quest.advance", "args": {}},
        {"tool": "nav.goto", "args": {"map_id": obs.get("map_id") or 0}},
        {"tool": "ui.close_window", "args": {}},
    ]


def make_decision_result(chosen: dict[str, Any], obs: dict[str, Any]) -> DecisionResult:
    legal, annotated = mask_candidates(default_candidates(obs), obs)
    return DecisionResult(
        chosen=chosen,
        confidence=1.0,
        source="state_seeking_fallback",
        relational_features={"synthetic": True},
        all_annotated=annotated,
        mask_only_top=None,
        mask_only_scores=None,
    )


def verify_logger_output(path: Path) -> dict[str, Any]:
    report: dict[str, Any] = {"path": str(path), "exists": path.exists()}
    if not path.exists():
        report["ok"] = False
        report["error"] = "missing file"
        return report
    rows = []
    parse_errors = []
    for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception as e:
            parse_errors.append({"line": i, "error": str(e)})
    report["rows"] = len(rows)
    report["parse_errors"] = parse_errors
    # Apply verify_corpus-like checks where applicable
    try:
        from tools.verify_corpus import load_allowed_tools, verify_lane  # type: ignore
        allowed = load_allowed_tools()
        lane_report = verify_lane(rows, "measured", allowed_tools=allowed)
        report["verify_lane_measured"] = lane_report
        report["allowed_tools_loaded"] = allowed is not None
        report["ok"] = len(parse_errors) == 0 and lane_report.get("ok", False)
    except Exception as e:
        report["verify_lane_measured"] = {"ok": False, "error": str(e), "trace": traceback.format_exc(limit=3)}
        report["ok"] = len(parse_errors) == 0
    # basic schema sanity
    required = {"decision_id", "provenance", "build", "verifier_verdict", "candidate", "is_legal", "executed", "id"}
    missing = []
    for idx, r in enumerate(rows):
        miss = sorted(required - set(r.keys()))
        if miss:
            missing.append({"index": idx, "missing": miss})
    report["missing_required"] = missing[:10]
    if missing:
        report["ok"] = False
    return report


def pick_default_trajectory() -> Path:
    candidates = [
        ROOT / "dofus-network/trajectories/play_dofus-04.jsonl",
        ROOT / "dofus-network/trajectories/play_dofus-05.jsonl",
        ROOT / "dofus-network/trajectories/dofus-02.jsonl",
        ROOT / "dofus-network/trajectories/dofus-01.jsonl",
    ]
    for c in candidates:
        if c.exists():
            return c
    # fallback: any jsonl with _messageType
    for p in sorted((ROOT / "dofus-network/trajectories").glob("*.jsonl")):
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        if "_messageType" in txt:
            return p
    raise FileNotFoundError("No trajectory with _messageType found")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--trajectory", type=Path, default=None)
    ap.add_argument("--max-rows", type=int, default=4000)
    ap.add_argument("--logger-out", type=Path, default=Path("/tmp/opencode/preflight_trajectory.jsonl"))
    ap.add_argument("--report-out", type=Path, default=ROOT / "recon" / "preflight_harness.md")
    args = ap.parse_args()

    traj = args.trajectory or pick_default_trajectory()
    traj = traj.resolve()
    args.logger_out.parent.mkdir(parents=True, exist_ok=True)
    args.report_out.parent.mkdir(parents=True, exist_ok=True)
    # clean scratch logger output
    if args.logger_out.exists():
        args.logger_out.unlink()

    summary: dict[str, Any] = {
        "trajectory": str(traj),
        "rows_read": 0,
        "rows_parse_errors": 0,
        "message_frames_extracted": 0,
        "quest_advance_events": 0,
        "probes_opened": 0,
        "probes_closed": 0,
        "probe_classifications": [],
        "probe_errors": [],
        "select_action_calls": 0,
        "select_action_errors": [],
        "select_action_sources": {},
        "logger_rows_written": 0,
        "logger_errors": [],
        "verify_corpus": None,
        "notes": [],
    }

    logger = MeasuredTrajectoryLogger(args.logger_out, build_hash="preflight-offline")

    probes: list[QuestAdvanceProbe] = []
    active_probe: QuestAdvanceProbe | None = None
    t0 = time.monotonic()

    # Dummy ranker that must not be called when ranker_disabled=True
    ranker_calls = {"n": 0}

    def dummy_ranker(rel_feats, legal):
        ranker_calls["n"] += 1
        return [(c, 0.0) for c in legal]

    for line_no, row, err in iter_jsonl(traj):
        if summary["rows_read"] >= args.max_rows:
            summary["notes"].append(f"stopped at max_rows={args.max_rows}")
            break
        summary["rows_read"] += 1
        if err is not None:
            summary["rows_parse_errors"] += 1
            continue
        if not isinstance(row, dict):
            summary["rows_parse_errors"] += 1
            continue

        # 1) QuestAdvanceProbe event loop
        try:
            if is_quest_advance_event(row):
                summary["quest_advance_events"] += 1
                # close previous probe if still open
                if active_probe is not None and not active_probe.is_complete():
                    active_probe.closed = True
                    try:
                        cls = active_probe.classify(socket_live=False, last_frame_age_s=999.0)
                    except Exception as e:
                        cls = f"ERROR:{e}"
                        summary["probe_errors"].append({"line": line_no, "phase": "classify_replaced", "error": str(e)})
                    summary["probe_classifications"].append({
                        "decision_id": active_probe.decision_id,
                        "classification": cls,
                        "frames": len(active_probe.frames),
                        "replaced_by": line_no,
                    })
                    summary["probes_closed"] += 1
                active_probe = QuestAdvanceProbe(
                    decision_id=f"preflight-{line_no}",
                    t_dispatch=time.monotonic(),
                    pre_dialog_open=bool(((row.get("observation") or {}).get("dialog") or {}).get("open")) if isinstance(row.get("observation"), dict) else None,
                )
                probes.append(active_probe)
                summary["probes_opened"] += 1

            frames = extract_message_frames(row)
            summary["message_frames_extracted"] += len(frames)
            if active_probe is not None and not active_probe.is_complete():
                for fr in frames:
                    try:
                        active_probe.on_message(fr, t_recv=time.monotonic())
                    except Exception as e:
                        summary["probe_errors"].append({"line": line_no, "phase": "on_message", "error": str(e)})
                        break
                if active_probe.is_complete():
                    try:
                        cls = active_probe.classify(socket_live=False, last_frame_age_s=999.0)
                    except Exception as e:
                        cls = f"ERROR:{e}"
                        summary["probe_errors"].append({"line": line_no, "phase": "classify", "error": str(e)})
                    summary["probe_classifications"].append({
                        "decision_id": active_probe.decision_id,
                        "classification": cls,
                        "frames": len(active_probe.frames),
                    })
                    summary["probes_closed"] += 1
                    active_probe = None
        except Exception as e:
            summary["probe_errors"].append({"line": line_no, "phase": "loop", "error": str(e), "trace": traceback.format_exc(limit=2)})

        # 2) select_action with ranker_disabled=True on synthetic obs
        try:
            obs = synthetic_obs(row)
            # Only call when we have some signal; but still call periodically to exercise path.
            if obs or (summary["rows_read"] % 25 == 1):
                target = {"kind": "quest", "map_id": obs.get("map_id"), "npc_id": None}
                candidates = default_candidates(obs)
                res = select_action(
                    obs=obs,
                    target=target,
                    candidates=candidates,
                    ranker_fn=dummy_ranker,
                    fallback_fn=state_seeking_fallback,
                    ranker_disabled=True,
                )
                summary["select_action_calls"] += 1
                src = res.source
                summary["select_action_sources"][src] = summary["select_action_sources"].get(src, 0) + 1
                # 3) MeasuredTrajectoryLogger - log a small sample to keep output bounded
                if summary["select_action_calls"] <= 20 or summary["select_action_calls"] % 200 == 0:
                    try:
                        dec_id = f"preflight-sa-{summary['select_action_calls']}"
                        state = {
                            "map_id": obs.get("map_id"),
                            "in_fight": bool(obs.get("in_fight")),
                            "dialog_open": bool(obs.get("dialog_open") or ((obs.get("ui") or {}).get("dialog_open") if isinstance(obs.get("ui"), dict) else False)),
                        }
                        written = logger.log_step(
                            decision_id=dec_id,
                            state=state,
                            decision_result=res,
                            verifier_verdict="no_change",
                            delta={},
                            failure_class="none",
                            inbound_replies=[],
                            activity="preflight",
                        )
                        summary["logger_rows_written"] += len(written)
                    except Exception as e:
                        summary["logger_errors"].append({"line": line_no, "phase": "log_step", "error": str(e), "trace": traceback.format_exc(limit=2)})
        except Exception as e:
            summary["select_action_errors"].append({"line": line_no, "error": str(e), "trace": traceback.format_exc(limit=2)})

    # close dangling probe
    if active_probe is not None and not active_probe.is_complete():
        active_probe.closed = True
    if active_probe is not None and active_probe.closed:
        try:
            cls = active_probe.classify(socket_live=False, last_frame_age_s=999.0)
        except Exception as e:
            cls = f"ERROR:{e}"
            summary["probe_errors"].append({"phase": "final_classify", "error": str(e)})
        # only record if not already recorded
        if not any(c["decision_id"] == active_probe.decision_id for c in summary["probe_classifications"]):
            summary["probe_classifications"].append({
                "decision_id": active_probe.decision_id,
                "classification": cls,
                "frames": len(active_probe.frames),
                "final": True,
            })
            summary["probes_closed"] += 1

    summary["ranker_called_with_disabled_true"] = ranker_calls["n"]
    summary["elapsed_s"] = round(time.monotonic() - t0, 3)

    # Verify logger output
    summary["verify_corpus"] = verify_logger_output(args.logger_out)

    # Write report
    report_path = args.report_out
    lines = []
    lines.append("# Preflight Harness Offline")
    lines.append("")
    lines.append(f"- trajectory: `{traj}`")
    lines.append(f"- logger_out: `{args.logger_out}`")
    lines.append(f"- rows_read: {summary['rows_read']}")
    lines.append(f"- rows_parse_errors: {summary['rows_parse_errors']}")
    lines.append(f"- message_frames_extracted: {summary['message_frames_extracted']}")
    lines.append(f"- quest_advance_events: {summary['quest_advance_events']}")
    lines.append(f"- probes_opened: {summary['probes_opened']}")
    lines.append(f"- probes_closed/classified: {summary['probes_closed']}")
    lines.append(f"- select_action_calls: {summary['select_action_calls']}")
    lines.append(f"- select_action_errors: {len(summary['select_action_errors'])}")
    lines.append(f"- ranker_called_with_disabled_true: {summary['ranker_called_with_disabled_true']}")
    lines.append(f"- logger_rows_written: {summary['logger_rows_written']}")
    lines.append(f"- logger_errors: {len(summary['logger_errors'])}")
    vc = summary["verify_corpus"] or {}
    lines.append(f"- verify_corpus_ok: {vc.get('ok')}")
    lines.append(f"- elapsed_s: {summary['elapsed_s']}")
    lines.append("")
    lines.append("## Probe classifications")
    lines.append("")
    if summary["probe_classifications"]:
        for c in summary["probe_classifications"][:50]:
            lines.append(f"- {c}")
    else:
        lines.append("- (none)")
    lines.append("")
    lines.append("## select_action sources")
    lines.append("")
    for k, v in sorted(summary["select_action_sources"].items()):
        lines.append(f"- {k}: {v}")
    if not summary["select_action_sources"]:
        lines.append("- (none)")
    lines.append("")
    lines.append("## Errors / Notes")
    lines.append("")
    for e in summary["probe_errors"][:20]:
        lines.append(f"- probe_error: {e}")
    for e in summary["select_action_errors"][:20]:
        lines.append(f"- select_action_error: {e}")
    for e in summary["logger_errors"][:20]:
        lines.append(f"- logger_error: {e}")
    for n in summary["notes"]:
        lines.append(f"- note: {n}")
    if vc.get("parse_errors"):
        lines.append(f"- verify_parse_errors: {vc['parse_errors'][:10]}")
    if vc.get("missing_required"):
        lines.append(f"- verify_missing_required: {vc['missing_required'][:10]}")
    if isinstance(vc.get("verify_lane_measured"), dict):
        vl = vc["verify_lane_measured"]
        lines.append(f"- verify_lane_measured.ok: {vl.get('ok')}")
        if vl.get("errors"):
            lines.append(f"- verify_lane_measured.errors: {vl['errors'][:10]}")
        if vl.get("warnings"):
            lines.append(f"- verify_lane_measured.warnings: {vl['warnings'][:10]}")
    lines.append("")
    lines.append("## Verdict")
    lines.append("")
    ok = (
        summary["rows_read"] > 0
        and summary["select_action_errors"] == []
        and summary["logger_errors"] == []
        and summary["ranker_called_with_disabled_true"] == 0
        and bool(vc.get("ok"))
    )
    # probe errors are notable but don't necessarily fail the whole preflight if frames were unexpected
    lines.append(f"- overall: {'PASS' if ok else 'PARTIAL/FAIL'}")
    lines.append(f"- probe_errors_count: {len(summary['probe_errors'])}")
    if summary["probe_errors"] and ok:
        lines.append("- note: probe errors occurred but were contained; inspect classifications/errors.")
    lines.append("")
    lines.append("## Raw summary (JSON)")
    lines.append("")
    lines.append("```json")
    lines.append(json.dumps(summary, indent=2, ensure_ascii=False, default=str))
    lines.append("```")
    lines.append("")
    report_path.write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({
        "trajectory": str(traj),
        "rows_read": summary["rows_read"],
        "probes_opened": summary["probes_opened"],
        "probes_closed": summary["probes_closed"],
        "select_action_calls": summary["select_action_calls"],
        "select_action_errors": len(summary["select_action_errors"]),
        "ranker_called_with_disabled_true": summary["ranker_called_with_disabled_true"],
        "logger_rows_written": summary["logger_rows_written"],
        "verify_corpus_ok": vc.get("ok"),
        "report": str(report_path),
    }, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
