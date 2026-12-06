"""Local saved-snapshot replay, worker lifecycle, and learning checkpoints.

Run `run_brain.py --replay FILE` with one preview snapshot or a JSON object
containing a `snapshots` array. An optional `expected_tool` on each snapshot
provides an independent reference label for the model's top prediction.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import os
import re
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from agent.autopilot import Autopilot
from agent.bridge import state_dir
from agent.console_guard import status as console_status
from agent.controller import Controller
from agent.features import LEARNED_TOOLS
from agent.learning_services import LearningServices, save_learning
from agent.local_policy import MAX_SNAPSHOT_BYTES, LocalPolicy, encode_snapshot

REPO_ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)
# Moment this module was imported: files newer than this are invisible to this process.
PROCESS_START = time.time()
# Finished rows are tiny but unbounded over days; cap them (pilot is released on finish).
MAX_FINISHED_RECORDS = 64
_PILOT_COUNTERS = ("_step_total", "_waits", "_recoveries", "_dialog_stalls")


def stale_modules(start: Optional[float] = None,
                  modules: Optional[Dict[str, Any]] = None,
                  root: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Repo modules whose file is newer than this process's import moment."""
    started = start if start is not None else PROCESS_START
    table = sys.modules if modules is None else modules
    base = root.resolve() if root is not None else REPO_ROOT.resolve()
    out: List[Dict[str, Any]] = []
    for name, mod in list(table.items()):
        path = getattr(mod, "__file__", None)
        if not path or not path.endswith(".py"):
            continue
        try:
            resolved = Path(path).resolve()
            resolved.relative_to(base)
            mtime = resolved.stat().st_mtime
        except (OSError, ValueError):
            continue
        if mtime > started + 1.0:
            out.append({"module": name, "path": str(resolved),
                        "edited_after_start_s": round(mtime - started, 1)})
    out.sort(key=lambda row: -row["edited_after_start_s"])
    return out


def process_diagnostics() -> dict:
    """Identity and load-time health consumed by the desktop attach check."""
    stale = stale_modules()
    return {
        "service": "dofus-brain", "pid": os.getpid(),
        "code_stale": [row["module"] for row in stale],
        "console": console_status(),
    }


def _last_step_line(path: Path) -> Optional[str]:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 65536))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("kind") in (None, "step"):
            return line
    return None


class _DaemonAutopilot(Autopilot):
    """Legacy dry-run worker type. Its only input is a list of owned snapshots.

    It deliberately never constructs a game runtime, executor, or client. The
    lifecycle retains the original type for callers that inspect dry-run workers.
    """

    def __init__(self, name: str, config: dict, directory: Path, policy: LocalPolicy):
        if config.get("dry_run", True) is not True:
            raise ValueError("This worker only supports offline snapshot replay.")
        allowed = {"instances", "goals", "steps", "steps_per_goal", "dry_run",
                   "explore_objectives", "policy", "snapshots"}
        if config.keys() - allowed:
            raise ValueError("Unknown replay settings. Supply snapshots directly in the JSON input.")
        self.max_steps = config.get("steps", 0)
        self.steps_per_goal = config.get("steps_per_goal", self.max_steps or 8)
        if (type(self.max_steps) is not int or self.max_steps < 0
                or type(self.steps_per_goal) is not int or self.steps_per_goal < 1):
            raise ValueError("steps must be nonnegative and steps_per_goal must be positive.")
        self.goals = config.get("goals", ["Replay saved snapshots"])
        if not isinstance(self.goals, list) or not all(isinstance(goal, str) for goal in self.goals):
            raise ValueError("goals must be a list of names.")
        self.snapshots = config.get("snapshots", [])
        if not isinstance(self.snapshots, list):
            raise ValueError("snapshots must be an array.")
        fields = {"objective", "state", "quest_level", "step_index", "history", "context", "expected_tool"}
        for snapshot in self.snapshots:
            encode_snapshot(snapshot)
            if snapshot.keys() - fields:
                raise ValueError("Unexpected snapshot field. Replay input accepts saved model fields and expected_tool.")
            label = snapshot.get("expected_tool")
            if label is not None and label not in LEARNED_TOOLS:
                raise ValueError("expected_tool must be one of the policy's tool labels.")
        explore = config.get("explore_objectives", 0.0)
        if type(explore) not in (int, float) or not math.isfinite(explore) or not 0 <= explore <= 1:
            raise ValueError("explore_objectives must be a number between zero and one.")
        self.runtime = SimpleNamespace(instance=name)
        self.controller = Controller(state_dir=directory / "controller", state_key=name, explore=explore)
        self.log_path = directory / ("replay.%s.jsonl" % name)
        self.stop_file = directory / ("REPLAY_STOP.%s" % name)
        self.policy = policy
        self._step_total = 0

    def run(self) -> Dict[str, Any]:
        matches = labelled = 0
        model_digest = None
        with self.log_path.open("w", encoding="utf-8") as log:
            for snapshot in self.snapshots:
                if self.stop_file.exists() or (self.max_steps and self._step_total >= self.max_steps):
                    break
                result = self.policy.preview(snapshot)
                model_digest = result["model_sha256"]
                prediction = result["predictions"][0]["tool"]
                actual = snapshot.get("expected_tool")
                if actual is not None:
                    labelled += 1
                    matches += int(prediction == actual)
                self._step_total += 1
                log.write(json.dumps({"kind": "step", "step": self._step_total,
                                      "prediction": prediction, "labelled": actual is not None}) + "\n")
        return {"source": "offline_snapshot_replay", "model_sha256": model_digest,
                "steps": self._step_total, "labelled": labelled, "top1_matches": matches,
                "top1_label_agreement": matches / labelled if labelled else None}

    def stop_client(self) -> None:
        """A replay owns no game client or network connections."""


class BrainInstance:
    def __init__(self, instance: str, goals: List[str], log_path: Path,
                 stop_path: Path, pilot: Optional[Autopilot]) -> None:
        self.instance, self.goals, self.log_path, self.stop_path, self.pilot = instance, goals, log_path, stop_path, pilot
        self.thread = None
        self.state = "starting"
        self.error = self.traceback = self.summary = None
        self.counters = {}
        self.started_at = time.time()
        self.finished_at = None

    def alive(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def status(self) -> Dict[str, Any]:
        row = {
            "instance": self.instance, "state": self.state, "alive": self.alive(),
            "started_at": self.started_at, "finished_at": self.finished_at,
            "log": str(self.log_path), "stop_file": str(self.stop_path),
            "traceback": self.traceback, "goals": self.goals,
        }
        pilot = self.pilot
        for attr in _PILOT_COUNTERS:
            name = attr.lstrip("_")
            if pilot is not None and hasattr(pilot, attr):
                row[name] = getattr(pilot, attr)
            elif name in self.counters:
                row[name] = self.counters[name]
        if last := _last_step_line(self.log_path):
            row["last_step"] = last
        if self.error:
            row["error"] = self.error
        if self.summary:
            row["summary"] = self.summary
        return row


def _save_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(document, stream, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _valid_name(name: Any) -> bool:
    return (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name) is not None
            and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", name, re.IGNORECASE))


class BrainDaemon:
    """Own local replay workers until their cleanup and learning saves finish."""

    SERVICE_ENTRYPOINTS = {"run_brain.py", "serve.py", "brain_daemon.py"}

    def __init__(self, log_dir: Optional[Path] = None, recorder_dir: Optional[Path] = None):
        self.log_dir = Path(log_dir) if log_dir is not None else state_dir() / "replays"
        self._learning = LearningServices(self.log_dir, isolate_schedule=True)
        self._policy = LocalPolicy()
        self._instances: dict[str, BrainInstance] = {}
        self._lock = threading.RLock()

    def _make_pilot(self, name: str, config: dict) -> _DaemonAutopilot:
        if not _valid_name(name):
            raise ValueError("Use a short alphanumeric replay name with optional dashes or underscores.")
        pilot = _DaemonAutopilot(name, config, self.log_dir, self._policy)
        self._learning.attach(pilot, enable_schedule=False)
        return pilot

    def _owns_this_process(self) -> bool:
        entry = getattr(sys.modules.get("__main__"), "__file__", "") or ""
        return Path(entry).name in self.SERVICE_ENTRYPOINTS

    def _reload_watch(self) -> None:
        """Report changed local modules after a quiet interval. Never replace the host."""
        time.sleep(1)
        changed = stale_modules()
        if changed:
            logging.warning("Local replay code has changed; restart to load it: %s",
                            ", ".join(row["module"] for row in changed))

    def _active(self) -> list[str]:
        return [name for name, item in self._instances.items() if item.finished_at is None]

    def _write_daemon_lock(self) -> None:
        _save_json(self.log_dir / "brain.lock", {"pid": os.getpid(), "instances": self._active()})

    def _release_pilot(self, item: BrainInstance) -> None:
        for attr in _PILOT_COUNTERS:
            if hasattr(item.pilot, attr):
                item.counters[attr.lstrip("_")] = getattr(item.pilot, attr)
        item.pilot = None

    def _prune_finished(self) -> None:
        finished = sorted((item.finished_at, name) for name, item in self._instances.items()
                          if item.finished_at is not None)
        for _, name in finished[:max(0, len(finished) - MAX_FINISHED_RECORDS)]:
            self._instances.pop(name, None)

    def _run_instance(self, item: BrainInstance) -> None:
        pilot = item.pilot
        error = stack = summary = None
        try:
            with self._lock:
                run = item.state != "stopping"
                if run:
                    item.state = "running"
            if run:
                summary = pilot.run()
        except Exception as exc:
            error, stack = str(exc), traceback.format_exc()
        finally:
            try:
                pilot.stop_client()
            except Exception as exc:
                if error is None:
                    error, stack = str(exc), traceback.format_exc()
            if not save_learning(pilot):
                error = (error + "; " if error else "") + "A local learning checkpoint could not be saved."
            with self._lock:
                item.summary, item.error, item.traceback = summary, error, stack
                if error is not None:
                    item.state = "error"
                elif item.state == "stopping":
                    item.state = "stopped"
                else:
                    item.state = "finished"
                item.finished_at = time.time()
                self._release_pilot(item)
                self._prune_finished()
                try:
                    self._write_daemon_lock()
                except OSError as exc:
                    item.state = "error"
                    item.error = (item.error + "; " if item.error else "") + "Replay status could not be saved."
                    logger.error("Could not write replay status: %s", exc)

    def start(self, config: dict) -> dict:
        names = config.get("instances") if isinstance(config, dict) else None
        if not isinstance(names, list) or not names or not all(_valid_name(name) for name in names):
            return {"ok": False, "error": "instances must contain valid local replay names."}
        ordered = list(dict.fromkeys(names))
        with self._lock:
            all_names = set(ordered) | self._instances.keys()
            if len({name.casefold() for name in all_names}) != len(all_names):
                return {"ok": False, "error": "Replay names must be distinct on a case-insensitive filesystem."}
            self.log_dir.mkdir(parents=True, exist_ok=True)
            pending = []
            try:
                for name in ordered:
                    existing = self._instances.get(name)
                    if existing is not None and existing.finished_at is None:
                        continue
                    pilot = self._make_pilot(name, config)
                    for path in (pilot.log_path, pilot.stop_file):
                        if Path(path).resolve().parent != self.log_dir.resolve():
                            raise ValueError("Replay worker files must stay inside its private directory.")
                    pending.append(BrainInstance(name, pilot.goals, pilot.log_path, pilot.stop_file, pilot))
            except (OSError, TypeError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            if pending:
                previous = dict(self._instances)
                try:
                    for item in pending:
                        item.stop_path.unlink(missing_ok=True)
                        item.thread = threading.Thread(target=self._run_instance, args=(item,), daemon=True)
                        self._instances[item.instance] = item
                    self._write_daemon_lock()
                except OSError as exc:
                    self._instances = previous
                    return {"ok": False, "error": str(exc)}
            errors = []
            for item in pending:
                try:
                    item.thread.start()
                except RuntimeError as exc:
                    item.state, item.error, item.finished_at = "error", str(exc), time.time()
                    self._release_pilot(item)
                    errors.append(str(exc))
            if errors:
                self._write_daemon_lock()
            result = {"ok": not errors, "instances": [self._instances[name].status() for name in ordered]}
            if errors:
                result["error"] = errors[0]
            return result

    def stop(self, instance: Optional[str] = None, *, stop_all: bool = False, why: str = "") -> dict:
        with self._lock:
            names = self._active() if stop_all else [instance]
            stopped = []
            for name in names:
                item = self._instances.get(name)
                if item is not None and item.finished_at is None:
                    _save_json(item.stop_path, {"stop": True})
                    item.state = "stopping"
                    stopped.append(item.status())
            return {"ok": True, "stopped": stopped}

    def health(self) -> dict:
        diagnostics = process_diagnostics()
        with self._lock:
            return {**diagnostics, "status": "ok", "mode": "offline_replay", "live_control": False,
                    "instances": len(self._instances), "active": self._active()}

    def status(self) -> dict:
        with self._lock:
            return {**self.health(), "instances": [item.status() for item in self._instances.values()]}


def replay_file(path: Path) -> dict:
    """Publish aggregate agreement only after a complete local replay."""
    if str(path).startswith(("//", "\\\\")) or not path.is_file():
        raise ValueError("Choose a regular local file containing saved snapshots.")
    with path.open("rb") as source:
        raw = source.read(MAX_SNAPSHOT_BYTES + 1)
    if len(raw) > MAX_SNAPSHOT_BYTES:
        raise ValueError("The replay file exceeds 8 MiB.")
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("Use a snapshot object or an object containing a snapshots array.")
    if "snapshots" in document and set(document) != {"snapshots"}:
        raise ValueError("A replay batch accepts only the snapshots array.")
    snapshots = document.get("snapshots", [document])
    if not isinstance(snapshots, list) or not snapshots:
        raise ValueError("The replay needs at least one saved snapshot.")
    # Isolate workers, locks and checkpoints between simultaneous launches. The
    # completed, content-addressed score is the only durable replay output.
    with tempfile.TemporaryDirectory(prefix="dofus-offline-replay-") as temporary:
        owner = BrainDaemon(log_dir=Path(temporary))
        started = owner.start({"instances": ["replay"], "snapshots": snapshots})
        if not started["ok"]:
            raise ValueError(started["error"])
        item = owner._instances["replay"]
        try:
            item.thread.join()
        except KeyboardInterrupt:
            owner.stop(instance="replay")
            item.thread.join()
            raise
        if item.state != "finished":
            raise RuntimeError(item.error or "Replay stopped before completion.")
        report = item.summary
    identifier = hashlib.sha256(raw + report["model_sha256"].encode("ascii")).hexdigest()
    destination = state_dir() / "replays" / (identifier + ".json")
    _save_json(destination, report)
    return {**report, "quality_report": str(destination)}


def replay_main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", required=True, type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    try:
        result = replay_file(args.replay)
    except (OSError, ValueError, RuntimeError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    print(json.dumps({"ok": True, **result}, allow_nan=False))
    return 0
