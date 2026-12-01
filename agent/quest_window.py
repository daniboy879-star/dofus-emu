import time
from collections import defaultdict

WHITELIST = {
    "QuestStepValidatedMessage", "QuestObjectiveValidatedMessage",
    "QuestStartedMessage", "QuestStepFinishedMessage", "QuestCompletedMessage",
    "NpcDialogMessage", "DialogQuestionMessage", "DialogLeaveMessage",
}
TIMEOUT_MS, CAP = 1500, 12


class QuestWindow:
    def __init__(self):
        self.open = {}          # decision_id -> window
        self.log = []           # every frame, matched or not
        self.by_type = defaultdict(int)

    def begin(self, decision_id, expected_quest_id=None, expected_objective_id=None,
              pre_dialog_open=None, pre_npc_in_area=None, pre_objective_done=None):
        self.open[decision_id] = {
            "t0": time.monotonic(), "frames": [],
            "q": expected_quest_id, "o": expected_objective_id,
            "pre": {
                "dialog_open": pre_dialog_open,
                "npc_in_area": pre_npc_in_area,
                "objective_done": pre_objective_done,
            },
            "closed": False,
        }

    def feed(self, msg_type, payload):
        self.by_type[msg_type] += 1
        self.log.append((time.monotonic(), msg_type, payload))
        for w in self.open.values():
            if w["closed"]:
                continue
            w["frames"].append((time.monotonic() - w["t0"], msg_type, payload))
            if len(w["frames"]) >= CAP:
                w["closed"] = True
            # close on first whitelisted quest/dialog type
            if msg_type in WHITELIST:
                w["closed"] = True

    def close(self, decision_id, socket_live=True, last_frame_age_s=0.0):
        w = self.open.get(decision_id)
        if not w:
            return None
        if not w["closed"] and (time.monotonic() - w["t0"]) > TIMEOUT_MS / 1000:
            w["closed"] = True
        w["timed_out"] = not any(f[1] in WHITELIST for f in w["frames"])
        w["socket_live"] = socket_live
        w["last_frame_age_s"] = last_frame_age_s
        w["classification"] = classify(w)
        return w


def classify(w):
    pre = w.get("pre", {})
    frames = w.get("frames", [])
    types = [f[1] for f in frames]
    payloads = [f[2] for f in frames]

    # 1. client-side/precondition classes first
    if pre.get("npc_in_area") is False:
        return "npc_not_found"
    if pre.get("dialog_open") is False:
        # only if we expected dialog interaction; keep as precondition class
        return "dialog_not_open"

    # 2. wire classes in fixed order
    expected_obj = w.get("o")
    for msg_type, payload in zip(types, payloads):
        if msg_type in ("QuestObjectiveValidatedMessage", "QuestStepValidatedMessage", "QuestValidatedMessage", "QuestStepFinishedMessage", "QuestCompletedMessage"):
            obj = payload.get("objectiveId") if isinstance(payload, dict) else None
            if expected_obj is not None and obj is not None and obj == expected_obj:
                return "objective_validated"
            if pre.get("objective_done") is True:
                return "objective_already_done"
            if expected_obj is not None and obj is not None and obj != expected_obj:
                return "wrong_step"
            return "objective_validated"
    if "QuestObjectiveValidationMessage" in types and "QuestStepInfoMessage" in types:
        if pre.get("objective_done") is True:
            return "objective_already_done"
        return "wrong_step"

    # 3. no_reply only if socket live and recent frame
    if len(frames) == 0 and w.get("socket_live") and w.get("last_frame_age_s", 999) < 10:
        return "no_reply"

    # 4. other retains raw type list
    return "other"
