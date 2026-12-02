"""Phase 0c.A: quest.advance inbound instrumentation & failure classifier.

Correlation is keyed by decision_id. Precondition-derived classes are decided from
the pre-dispatch vector, not from inbound frames. Unresolved cases are persisted to
recon/quest_unresolved/.
"""
from dataclasses import dataclass, field
import json
import os
import time
from pathlib import Path
from typing import Any

FAILURE_CLASSES = (
    "objective_validated",
    "objective_already_done",
    "wrong_step",
    "no_reply",
    "npc_not_found",
    "dialog_not_open",
    "other",
)

WHITELIST = {
    "QuestStepValidatedMessage", "QuestObjectiveValidatedMessage",
    "QuestStartedMessage", "QuestStepFinishedMessage", "QuestCompletedMessage",
    "QuestStepInfoMessage", "QuestObjectiveValidationMessage",
    "NpcDialogCreationMessage", "NpcDialogQuestionMessage", "DialogLeaveMessage",
}


@dataclass
class InboundFrame:
    message_type: str
    t_recv: float
    summary: dict[str, Any] = field(default_factory=dict)


@dataclass
class QuestAdvanceProbe:
    decision_id: str
    t_dispatch: float
    expected_quest_id: int | None = None
    expected_objective_id: int | None = None
    pre_dialog_open: bool | None = None
    pre_npc_in_area: bool | None = None
    pre_objective_done: bool | None = None
    max_frames: int = 12
    timeout_s: float = 1.5
    frames: list[InboundFrame] = field(default_factory=list)
    closed: bool = False

    def is_complete(self, now: float | None = None) -> bool:
        now = now or time.monotonic()
        return self.closed or len(self.frames) >= self.max_frames or (now - self.t_dispatch) >= self.timeout_s

    def on_message(self, msg: dict[str, Any], t_recv: float | None = None) -> None:
        if self.closed or len(self.frames) >= self.max_frames:
            return
        mtype = msg.get("_messageType", "UNKNOWN")
        summary = {
            k: msg[k]
            for k in ("questId", "stepId", "objectiveId", "dialogType", "npcId", "errorId")
            if k in msg
        }
        self.frames.append(InboundFrame(mtype, t_recv or time.monotonic(), summary))
        if mtype in WHITELIST or len(self.frames) >= self.max_frames:
            self.closed = True

    def classify(self, socket_live: bool = True, last_frame_age_s: float = 0.0) -> str:
        # precedence: client-side/precondition classes first
        if self.pre_npc_in_area is False:
            return "npc_not_found"
        if self.pre_dialog_open is False:
            return "dialog_not_open"

        types = [f.message_type for f in self.frames]
        payloads = [f.summary for f in self.frames]
        for t, p in zip(types, payloads):
            if t in ("QuestObjectiveValidatedMessage", "QuestStepValidatedMessage", "QuestValidatedMessage"):
                obj = p.get("objectiveId")
                if self.expected_objective_id is not None and obj == self.expected_objective_id:
                    return "objective_validated"
                if self.pre_objective_done is True:
                    return "objective_already_done"
                if self.expected_objective_id is not None and obj is not None and obj != self.expected_objective_id:
                    return "wrong_step"
                return "objective_validated"

        if "QuestObjectiveValidationMessage" in types and "QuestStepInfoMessage" in types:
            if self.pre_objective_done is True:
                return "objective_already_done"
            return "wrong_step"

        if not self.frames and socket_live and last_frame_age_s < 10:
            return "no_reply"
        return "other"

    def persist_unresolved(self, root: str | Path, classification: str) -> Path | None:
        if classification not in ("other", "no_reply"):
            return None
        out_dir = Path(root) / "recon" / "quest_unresolved"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{self.decision_id}.json"
        rec = {
            "decision_id": self.decision_id,
            "t_dispatch": self.t_dispatch,
            "expected_quest_id": self.expected_quest_id,
            "expected_objective_id": self.expected_objective_id,
            "pre": {
                "dialog_open": self.pre_dialog_open,
                "npc_in_area": self.pre_npc_in_area,
                "objective_done": self.pre_objective_done,
            },
            "classification": classification,
            "frames": [
                {"dt": f.t_recv - self.t_dispatch, "type": f.message_type, "summary": f.summary}
                for f in self.frames
            ],
        }
        path.write_text(json.dumps(rec, indent=2, ensure_ascii=False),
                        encoding="utf-8")
        return path


def classify_quest_advance(frames: list[InboundFrame], pre_dialog_open: bool) -> str:
    """Back-compat wrapper; prefer QuestAdvanceProbe.classify()."""
    probe = QuestAdvanceProbe(
        decision_id="legacy",
        t_dispatch=frames[0].t_recv if frames else time.monotonic(),
        pre_dialog_open=pre_dialog_open,
        frames=list(frames),
        closed=True,
    )
    return probe.classify(socket_live=True, last_frame_age_s=0.0)

