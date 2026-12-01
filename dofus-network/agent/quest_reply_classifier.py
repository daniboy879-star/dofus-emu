"""Phase 0c.A-impl: Buffer next 3 inbound server messages on quest.advance
and classify _messageType -> failure class.
"""
from typing import Any, Dict, List

MSG_CLASS_MAP = {
    "QuestStepValidatedMessage": "objective_validated",
    "QuestValidatedMessage": "objective_validated",
    "QuestObjectiveValidatedMessage": "objective_validated",
    "QuestStepInfoMessage": "objective_already_done",
    "NpcDialogCreationMessage": "dialog_open",
    "LeaveDialogMessage": "dialog_not_open",
    "TextInformationMessage": "wrong_step",
}


def classify_inbound_replies(messages: List[Dict[str, Any]]) -> str:
    if not messages:
        return "no_reply"
    for m in messages[:3]:
        mtype = str(m.get("_messageType") or "")
        if mtype in MSG_CLASS_MAP:
            return MSG_CLASS_MAP[mtype]
        if "Npc" in mtype and "NotFound" in mtype:
            return "npc_not_found"
    return "other"


class QuestReplyBuffer:
    """Buffers up to 3 inbound messages with _messageType and t_recv."""

    def __init__(self) -> None:
        self.active = False
        self.buffer: List[Dict[str, Any]] = []

    def start(self) -> None:
        self.active = True
        self.buffer = []

    def push(self, msg: Dict[str, Any], t_recv_ms: int) -> None:
        if not self.active or len(self.buffer) >= 3:
            return
        self.buffer.append({
            "_messageType": msg.get("_messageType"),
            "t_recv": t_recv_ms,
        })
        if len(self.buffer) >= 3:
            self.active = False

    def flush(self) -> Dict[str, Any]:
        self.active = False
        replies = list(self.buffer)
        self.buffer = []
        return {
            "inbound_replies": replies,
            "reply_class": classify_inbound_replies(replies),
        }
