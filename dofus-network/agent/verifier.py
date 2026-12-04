"""The second agent: verify what the first agent did.

Deliberately model-optional: rules always available, optional ONNX/JSON model,
human labels win over both. Emits per-step verdicts (advanced|noop|failed|blocked),
residual, drift, ambient. `advanced` is attributed (only keys the tool can cause);
ambient-only change is `noop` with keys recorded.

Human-in-the-loop:
    python -m agent.verifier --label <session> <index> <verdict> [note]
    python -m agent.verifier --stats
"""

from __future__ import annotations

import json
import logging
import math
import os
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from agent.schema import TOOLS

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_APP_DATA = Path(os.environ.get("DOFUS_APP_DATA_ROOT") or os.environ.get("LOCALAPPDATA", str(Path.home()))) / "DofusFarm"
DEFAULT_HUMAN = DEFAULT_APP_DATA / "verdicts_human.jsonl"
_DEFAULT_CONFIDENCE_HUMAN = float(os.environ.get("DOFUS_CONFIDENCE_HUMAN", "1.0"))
_DEFAULT_MODEL_MIN_CONF = float(os.environ.get("DOFUS_MODEL_MIN_CONFIDENCE", "0.5"))
_DEFAULT_VETO_THRESHOLD = float(os.environ.get("DOFUS_VETO_THRESHOLD", "0.0"))
_DEFAULT_LATENCY_THRESHOLD_MS = float(os.environ.get("DOFUS_VERIFIER_LATENCY_MS", "2500"))

VERDICTS = ("advanced", "noop", "failed", "blocked")
STATE_KEYS = ("cell", "map_id", "mapId", "kamas", "xp", "hp", "inventory_size",
              "in_dialog", "dialog_message", "dialog_replies", "in_fight",
              "ready_objectives", "objectives_completed",
              "quests_active", "quests_finished", "quest_steps")

READ_ONLY_TOOLS = frozenset(s.name for s in TOOLS if s.read_only)
MOVE_TOOLS = tuple(s.name for s in TOOLS if s.moves)
SNAPSHOT_TOOLS = frozenset({"state.snapshot"})

_ATTRIBUTION_OVERRIDES: Dict[str, frozenset] = {
    "nav.goto": frozenset({"cell", "map_id", "mapId"}),
    "nav.follow": frozenset({"cell", "map_id", "mapId"}),
    "quest.advance": frozenset({"ready_objectives", "objectives_completed", "quests_active", "quests_finished", "quest_steps", "in_dialog", "dialog_message", "dialog_replies", "in_fight", "hp"}),
    "farm.start": frozenset({"xp", "inventory_size", "kamas", "hp", "in_fight"}),
    "tap.interactive": frozenset({"xp", "inventory_size", "kamas"}),
    "farm.stop": frozenset({"in_fight"}),
    "fight.join": frozenset({"in_fight"}),
    "fight.pass": frozenset({"hp", "in_fight", "xp"}),
    "inv.sell": frozenset({"kamas", "inventory_size"}),
    "hdv.list": frozenset({"kamas", "inventory_size"}),
    "hdv.buy": frozenset({"kamas", "inventory_size"}),
    "inv.equip": frozenset({"hp", "inventory_size"}),
    "chat.say": frozenset(),
    "safe.stop": frozenset(),
}


def attributed_keys(tool: str) -> frozenset:
    """State keys `tool` may attribute to itself. Empty for a pure query."""
    claimed = _ATTRIBUTION_OVERRIDES.get(tool)
    if claimed is not None:
        return claimed
    spec = next((s for s in TOOLS if s.name == tool), None)
    if spec is None:
        return frozenset(STATE_KEYS)
    if spec.read_only:
        return frozenset()
    if spec.moves:
        return frozenset({"cell", "map_id", "mapId"})
    return frozenset()


def split_attribution(tool: str, changed: Iterable[str]) -> Tuple[list[str], list[str]]:
    """Split changed keys into (attributable to this decision, ambient)."""
    claim = attributed_keys(tool)
    attributed, ambient = [], []
    for k in changed:
        (attributed if k in claim else ambient).append(k)
    return attributed, ambient


VERDICT_TO_LABEL: Dict[str, Tuple[str, Optional[str]]] = {
    "advanced": ("moved", None),
    "noop": ("no_change", None),
    "failed": ("no_change", "failed"),
    "blocked": ("no_change", "blocked"),
}
_LABEL_TO_LABEL: Dict[str, Tuple[str, Optional[str]]] = {
    "moved": ("moved", None), "world_changed": ("moved", None),
    "no_change": ("no_change", None), "rejected": ("no_change", "rejected"),
    "blocked": ("no_change", "blocked"), "failed": ("no_change", "failed"),
    "timeout": ("no_change", "timeout"),
}


def verdict_to_label(verdict: Any) -> Dict[str, Optional[str]]:
    """Map a verdict (or an already-normalised label) to `{label, failure_class}`."""
    if isinstance(verdict, dict):
        base = verdict_to_label(verdict.get("verdict") or verdict.get("label"))
        return {"label": base["label"], "failure_class": verdict.get("failure_class") or base["failure_class"]}
    key = str(verdict or "").strip().lower()
    mapped = VERDICT_TO_LABEL.get(key) or _LABEL_TO_LABEL.get(key)
    if mapped is None:
        raise ValueError(f"unknown verdict/label: {verdict!r}")
    label, failure_class = mapped
    return {"label": label, "failure_class": failure_class}


LISTING_TOOLS = frozenset(s.name for s in TOOLS if s.lists)
TOOL_ORDER = ("knowledge.search", "nav.goto", "nav.follow", "quest.list", "quest.advance",
              "farm.start", "farm.stop", "fight.join", "fight.pass", "inv.list", "inv.sell",
              "hdv.scan", "hdv.list", "chat.say", "state.snapshot", "safe.stop")
_TOOL_INDEX: Dict[str, int] = {name: i for i, name in enumerate(TOOL_ORDER)}
_TOOL_ORDER_LEN: int = len(TOOL_ORDER)


def features(tool: str, ok: bool, error: Optional[str],
             before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]],
             latency_ms: float = 0.0) -> list[float]:
    """The verifier's input vector (pure Python). Shared by trainer and runtime."""
    b = before if isinstance(before, dict) else {}
    a = after if isinstance(after, dict) else {}

    def num(d: Dict[str, Any], k: str) -> float:
        try:
            return float(d.get(k))
        except (TypeError, ValueError):
            return 0.0

    err = str(error or "")
    idx = _TOOL_INDEX.get(tool, _TOOL_ORDER_LEN)
    vec: list[float] = [0.0] * (_TOOL_ORDER_LEN + 1)
    vec[idx] = 1.0
    vec.extend([
        1.0 if ok else 0.0,
        1.0 if err else 0.0,
        1.0 if "not_mapped" in err else 0.0,
        1.0 if ("timeout" in err.lower() or "reset" in err.lower()) else 0.0,
        math.log1p(max(0.0, float(latency_ms or 0.0))),
        1.0 if (latency_ms or 0) > _DEFAULT_LATENCY_THRESHOLD_MS else 0.0,
    ])
    cell_d = num(a, "cell") - num(b, "cell") if ("cell" in b and "cell" in a) else 0.0
    map_d = 1.0 if (b.get("map_id") is not None and a.get("map_id") is not None and b.get("map_id") != a.get("map_id")) else 0.0
    kamas_d = num(a, "kamas") - num(b, "kamas") if ("kamas" in b and "kamas" in a) else 0.0
    xp_d = num(a, "xp") - num(b, "xp") if ("xp" in b and "xp" in a) else 0.0
    hp_d = num(a, "hp") - num(b, "hp") if ("hp" in b and "hp" in a) else 0.0
    inv_d = num(a, "inventory_size") - num(b, "inventory_size") if ("inventory_size" in b and "inventory_size" in a) else 0.0
    vec.extend([
        1.0 if cell_d != 0 else 0.0, 1.0 if cell_d > 0 else 0.0, map_d,
        1.0 if kamas_d > 0 else 0.0, 1.0 if kamas_d < 0 else 0.0,
        1.0 if xp_d > 0 else 0.0, 1.0 if hp_d < 0 else 0.0,
        1.0 if inv_d != 0 else 0.0, 1.0 if (not b or not a) else 0.0,
    ])
    changed = sum(1 for k in STATE_KEYS if k in b or k in a if b.get(k) != a.get(k))
    vec.append(min(changed, 6) / 6.0)
    return vec


@dataclass
class Verdict:
    verdict: str
    confidence: float
    residual_s: Optional[float] = None
    drift: bool = False
    source: str = "rule"
    reasons: Tuple[str, ...] = ()
    ambient: Tuple[str, ...] = ()

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


NESTED_ALIASES = {
    "map_id": ("position", "map_id"), "mapId": ("position", "map_id"),
    "cell": ("position", "cell"), "hp": ("hp", "life"),
    "inventory_size": ("inventory", "items"),
    "dialog_message": ("dialog", "message"), "dialog_replies": ("dialog", "replies"),
}


def _get(obs: Optional[Dict[str, Any]], key: str) -> Any:
    """Read a flat state key, following the nested snapshot shape when present."""
    if not isinstance(obs, dict):
        return None
    if key in obs:
        return obs.get(key)
    path = NESTED_ALIASES.get(key)
    if path is None:
        return None
    cur: Any = obs
    for part in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    if key == "dialog_replies":
        if isinstance(cur, list):
            return tuple((r.get("text") or r.get("reply_id") or r.get("id")) if isinstance(r, dict) else str(r) for r in cur)
        return ()
    return len(cur) if isinstance(cur, list) else cur


def _changed(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> list[str]:
    out = []
    for k in STATE_KEYS:
        b, a = _get(before, k), _get(after, k)
        if (b is not None or a is not None) and b != a:
            out.append(k)
    return out


def promise_state(tool: str, args: Optional[Dict[str, Any]],
                  before: Optional[Dict[str, Any]],
                  after: Optional[Dict[str, Any]]) -> str:
    """Did the crossing this call promised actually happen? met|unmet|unknown|na."""
    if tool != "nav.goto":
        return "na"
    asked = args or {}
    here, there = _get(before, "map_id"), _get(after, "map_id")
    if not isinstance(there, int):
        return "unknown"
    want = asked.get("map_id")
    if isinstance(want, int):
        return "met" if there == want else "unmet"
    if asked.get("direction"):
        return "met" if isinstance(here, int) and there != here else ("unknown" if not isinstance(here, int) else "unmet")
    return "na"


def changed_keys(before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]]) -> list[str]:
    """Which state keys moved between two observations."""
    return _changed(before, after)


def _int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


class HumanLabels:
    """Hand-written verdicts, keyed by (session, step index). Append-only JSONL."""

    def __init__(self, path: Path = DEFAULT_HUMAN) -> None:
        self.path = Path(path)
        self._cache: Dict[Tuple[str, int], Verdict] = {}
        self._loaded_mtime: float = -1.0

    def _reload_if_changed(self) -> None:
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return
        if mtime == self._loaded_mtime:
            return
        self._loaded_mtime = mtime
        self._cache.clear()
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            logger.debug("[verifier] human labels read failed: %s", exc)
            return
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            verdict = row.get("verdict")
            if verdict not in VERDICTS:
                continue
            key = (str(row.get("session", "")), int(row.get("index", -1)))
            note = row.get("note")
            self._cache[key] = Verdict(verdict, _DEFAULT_CONFIDENCE_HUMAN, None, False, "human",
                                       (("human:" + str(note),) if note else ("human",)))

    def get(self, session: str, index: int) -> Optional[Verdict]:
        self._reload_if_changed()
        return self._cache.get((session, index))

    def add(self, session: str, index: int, verdict: str, note: str = "") -> None:
        if verdict not in VERDICTS:
            raise ValueError("verdict must be one of %s" % (VERDICTS,))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = {"session": session, "index": int(index), "verdict": verdict, "note": note, "at": time.time()}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._loaded_mtime = -1.0
        self._reload_if_changed()

    def count(self) -> int:
        self._reload_if_changed()
        return len(self._cache)


class Verifier:
    """Rules now, model when it exists, human always on top."""

    def __init__(self, model_path: Optional[Path] = None, human_path: Path = DEFAULT_HUMAN,
                 veto_threshold: Optional[float] = None) -> None:
        self.human = HumanLabels(human_path)
        self.veto_threshold = float(veto_threshold) if veto_threshold is not None else _DEFAULT_VETO_THRESHOLD
        self._session: Any = None
        self._baseline: Optional[Dict[str, Any]] = None
        self._onnx_input = "features"
        self.model_min_confidence = _DEFAULT_MODEL_MIN_CONF
        self.model_error = ""
        self._model_note = "no verifier model (rules only)"
        if model_path:
            self._session = self._load_model(Path(model_path))

    def _load_model(self, path: Path) -> Any:
        """Load .json baseline or .onnx head; degrade to rules on failure."""
        self._baseline = None
        try:
            if path.suffix.lower() == ".json":
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("kind") != "verifier-baseline":
                    self._model_note = "%s is not a verifier baseline (rules only)" % path.name
                    return None
                self._baseline = data
                val = ((data.get("metrics") or {}).get("val") or {})
                self._model_note = "baseline %s (val acc %s)" % (path.name, val.get("accuracy", "untrained"))
                return "baseline"
            from agent.model_cache import onnx_session
            if not path.exists():
                self._model_note = "model not found: %s (rules only)" % path
                return None
            session = onnx_session(str(path))
            self._onnx_input = session.get_inputs()[0].name
            self._model_note = "onnx %s (%d features)" % (path.name, session.get_inputs()[0].shape[-1])
            return session
        except Exception as exc:  # noqa: BLE001
            self._model_note = "model unavailable (%s); rules only" % exc
            return None

    @property
    def model_note(self) -> str:
        return self._model_note

    def _model_label(self, tool: str, ok: bool, error: Optional[str],
                     before: Optional[Dict[str, Any]], after: Optional[Dict[str, Any]],
                     latency_ms: float) -> Optional[Verdict]:
        """Model opinion, or None when absent/unsure (rules remain baseline)."""
        if self._session is not None and hasattr(self._session, "run"):
            try:
                import numpy as np
                x = np.asarray([features(tool, ok, error, before, after, latency_ms)], dtype="float32")
                logits = self._session.run(None, {self._onnx_input: x})[0][0]
                m = float(max(logits))
                ex = [math.exp(float(z) - m) for z in logits]
                total = sum(ex) or 1.0
                probs = [e / total for e in ex]
                best = max(range(len(probs)), key=lambda i: probs[i])
                if probs[best] < self.model_min_confidence:
                    return None
                return Verdict(VERDICTS[best], round(probs[best], 3), None, False, "model", ("onnx p=%.2f" % probs[best],))
            except Exception:
                return None
        if self._baseline is None:
            return None
        try:
            x = features(tool, ok, error, before, after, latency_ms)
            w, b = self._baseline["w"], self._baseline["b"]
            classes = self._baseline.get("classes") or list(VERDICTS)
            logits = [sum(wi * xi for wi, xi in zip(row, x)) + bi for row, bi in zip(w, b)]
            m = max(logits)
            ex = [math.exp(z - m) for z in logits]
            total = sum(ex) or 1.0
            probs = [e / total for e in ex]
            best = max(range(len(probs)), key=lambda i: probs[i])
            conf = probs[best]
            if conf < self.model_min_confidence:
                return None
            return Verdict(classes[best], round(conf, 3), None, False, "model", ("model p=%.2f" % conf,))
        except Exception as exc:
            self.model_error = repr(exc)
            return None

    def label(self, tool: str, args: Optional[Dict[str, Any]], ok: bool,
              error: Optional[str], before: Optional[Dict[str, Any]],
              after: Optional[Dict[str, Any]], latency_ms: float = 0.0,
              expected_s: Optional[float] = None,
              session: str = "", index: int = -1) -> Verdict:
        human = self.human.get(session, index) if session and index >= 0 else None
        if human is not None:
            return human
        if not ok:
            return self._rule(tool, args, ok, error, before, after, latency_ms, expected_s)
        if tool not in READ_ONLY_TOOLS:
            model = self._model_label(tool, ok, error, before, after, latency_ms)
            if model is not None:
                return model
        return self._rule(tool, args, ok, error, before, after, latency_ms, expected_s)

    def _rule(self, tool: str, args: Optional[Dict[str, Any]], ok: bool,
              error: Optional[str], before: Optional[Dict[str, Any]],
              after: Optional[Dict[str, Any]], latency_ms: float,
              expected_s: Optional[float]) -> Verdict:
        residual = round(latency_ms / 1000.0 - float(expected_s), 2) if (expected_s is not None and latency_ms > 0) else None
        if not ok:
            err = str(error or "")
            if "not_mapped" in err:
                return Verdict("blocked", 0.9, residual, False, "rule", ("tool not mapped to a client message",))
            return Verdict("failed", 0.85, residual, False, "rule", (err[:120] or "call returned not-ok",))
        if tool in SNAPSHOT_TOOLS:
            changed = _changed(before, after)
            return Verdict("noop", 0.9, residual, bool(changed), "rule", ("snapshot read: no attributable state change",), tuple(changed))
        if tool in READ_ONLY_TOOLS:
            return Verdict("advanced", 0.9, residual, False, "rule", ("query answered: " + tool,))
        changed = _changed(before, after)
        attributed, ambient = split_attribution(tool, changed)
        drift, why = self._drift(tool, before, after, changed)
        if attributed:
            return Verdict("advanced", 0.8, residual, drift, "rule", ("changed: " + ", ".join(attributed),) + why, tuple(ambient))
        if ambient:
            return Verdict("noop", 0.7, residual, True, "rule", ("ambient-only change: " + ", ".join(ambient),) + why, tuple(ambient))
        return Verdict("noop", 0.6, residual, drift, "rule", ("call succeeded but no observable state changed",) + why)

    def _drift(self, tool: str, before: Optional[Dict[str, Any]],
               after: Optional[Dict[str, Any]], changed: Iterable[str]) -> Tuple[bool, Tuple[str, ...]]:
        """Cheap contradictions only. Each one explainable to a human."""
        if not isinstance(before, dict) or not isinstance(after, dict):
            return False, ()
        reasons: list[str] = []
        missing = [k for k in STATE_KEYS if k in before and k not in after]
        if missing:
            reasons.append("observation lost: " + ", ".join(missing))
        if tool not in ("hdv.buy",) and _int(_get(before, "kamas"), -1) > _int(_get(after, "kamas"), -1) >= 0:
            reasons.append("kamas dropped without a purchase")
        if tool not in MOVE_TOOLS and _get(before, "map_id") is not None and _get(after, "map_id") is not None and _get(before, "map_id") != _get(after, "map_id"):
            reasons.append("map changed on a non-movement tool")
        return (len(reasons) > 0), tuple(reasons)

    def preflight(self, tool: str, args: Optional[Dict[str, Any]],
                  obs: Optional[Dict[str, Any]]) -> Optional[Verdict]:
        """Model-only veto before the call is sent. No model => None."""
        if self._session is None or self.veto_threshold <= 0:
            return None
        guess = self._model_label(tool, True, None, obs, None, 0.0)
        if guess is None:
            return None
        if guess.verdict in ("failed", "blocked") and guess.confidence >= self.veto_threshold:
            return guess
        return None
