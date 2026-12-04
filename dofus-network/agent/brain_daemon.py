"""One process, many instances: the shared brain daemon.

Control surface (stdlib-only):
  POST /brain/start   {"instances": ["dofus-01"], "goals": ["do all the quests"], ...}
  POST /brain/stop    {"instance": "dofus-01"} or {"all": true}
  GET  /brain/status  per-instance state, step count and last log line
  GET  /brain/health  liveness

One process and one model copy; each instance runs a blocking Autopilot loop on
its own thread. The HTTP control plane stays responsive.
"""

from __future__ import annotations

import argparse, json, logging, os, subprocess, sys, threading, time, traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from agent.autopilot import (
    COMMAND_SHADOW_MODEL,
    MEMORY_PATH as DEFAULT_MEMORY_PATH,
    Autopilot,
    _build_policy,
)
from agent.bridge import state_dir
from agent.console_guard import status as console_status
from agent.executor import ToolExecutor
from agent.learning_services import LearningServices, save_learning
from agent.recorder import TrajectoryRecorder
from agent.runtime import AgentRuntime

logger = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = state_dir()
# Moment this module was imported: files newer than this are invisible to this process.
PROCESS_START = time.time()
DEFAULT_RECORDER_DIR = REPO_ROOT / "trajectories"
INGEST_ON_STOP = True
INGEST_MIN_INTERVAL_S = 60.0
# Finished rows are tiny but unbounded over days; cap them (pilot is released on finish).
MAX_FINISHED_RECORDS = 64
_PILOT_COUNTERS = ("_step_total", "_waits", "_recoveries", "_dialog_stalls")


def stale_modules(start: Optional[float] = None,
                  modules: Optional[Dict[str, Any]] = None,
                  root: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Repo modules whose file is newer than this process's import moment."""
    started = PROCESS_START if start is None else start
    table = sys.modules if modules is None else modules
    base = (REPO_ROOT if root is None else root).resolve()
    out: List[Dict[str, Any]] = []
    for name, mod in list(table.items()):
        path = getattr(mod, "__file__", None)
        if not path or not str(path).endswith(".py"):
            continue
        try:
            resolved = Path(path).resolve()
            mtime = resolved.stat().st_mtime
            resolved.relative_to(base)
        except (OSError, ValueError):
            continue
        if mtime > started + 1.0:
            out.append({"module": name, "path": str(resolved),
                        "edited_after_start_s": round(mtime - started, 1)})
    out.sort(key=lambda row: -row["edited_after_start_s"])
    return out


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
    """Autopilot that does not own the shared autopilot.lock (daemon owns it)."""

    def _write_lock(self) -> None:
        return

    def _clear_lock(self) -> None:
        return


class BrainInstance:
    def __init__(self, instance: str, goals: List[str], log_path: Path,
                 stop_path: Path, pilot: Optional[Autopilot]) -> None:
        self.instance = instance
        self.goals = goals
        self.log_path = log_path
        self.stop_path = stop_path
        self.pilot = pilot
        self.thread: Optional[threading.Thread] = None
        self.state = "starting"
        self.error: Optional[str] = None
        self.traceback: Optional[str] = None
        self.summary: Optional[Dict[str, Any]] = None
        self.counters: Dict[str, Any] = {}
        self.started_at = time.time()
        self.finished_at: Optional[float] = None

    def alive(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def status(self) -> Dict[str, Any]:
        row: Dict[str, Any] = {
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
        last = _last_step_line(self.log_path)
        if last:
            row["last_step"] = last
        if self.error:
            row["error"] = self.error
        if self.summary:
            row["summary"] = self.summary
        return row
