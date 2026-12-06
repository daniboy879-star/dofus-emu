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

import argparse, hashlib, json, logging, math, os, re, subprocess, sys, tempfile
import threading, time, traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

from agent.autopilot import (
    COMMAND_SHADOW_MODEL,
    MEMORY_PATH as DEFAULT_MEMORY_PATH,
    Autopilot,
    _build_policy,
)
from agent.paths import app_data_root
from agent.console_guard import status as console_status
from agent.controller import Controller
from agent.executor import ToolExecutor
from agent.features import LEARNED_TOOLS
from agent.learning_services import LearningServices, save_learning
from agent.local_policy import MAX_SNAPSHOT_BYTES, LocalPolicy, encode_snapshot
from agent.recorder import TrajectoryRecorder
from agent.runtime import AgentRuntime

REPO_ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)
DEFAULT_LOG_DIR = app_data_root()
# Moment this module was imported: files newer than this are invisible to this process.
PROCESS_START = time.time()
DEFAULT_RECORDER_DIR = REPO_ROOT / "trajectories"
INGEST_ON_STOP = True
INGEST_MIN_INTERVAL_S = 60.0
# Finished rows are tiny but unbounded over days; cap them (pilot is released on finish).
MAX_FINISHED_RECORDS = 64
_PILOT_COUNTERS = ("_step_total", "_waits", "_recoveries", "_dialog_stalls")
# Everything `/brain/start` understands. A key outside this set is a typo or a setting
# the caller expected to matter, and both used to be accepted and silently ignored.
START_KEYS = frozenset({
    "instances", "goals", "steps", "steps_per_goal", "interval", "minutes",
    "policy", "level_hint", "ensemble", "model_dir", "explore_objectives",
    "explore_seed", "dry_run", "veto_threshold", "fight_boards", "brain",
    "command_shadow", "command_shadow_model", "verifier_model", "memory",
    "memory_path", "memory_replay", "snapshots",
})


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
    """Autopilot that does not own the shared autopilot.lock (daemon owns it)."""

    _write_lock = _clear_lock = lambda self: None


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
        for attempt in range(9):
            try:
                os.replace(temporary, path)
                return
            except PermissionError as error:
                # Windows may deny replacing an open report. A concurrent replay
                # can already have published the exact bytes we need.
                if getattr(error, "winerror", None) not in (5, 32, 33):
                    raise
                try:
                    published = path.read_bytes()
                except (FileNotFoundError, PermissionError):
                    published = None
                if published is not None and published == temporary.read_bytes():
                    return
                if attempt == 8:
                    raise
                time.sleep(0.05)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _valid_name(name: Any) -> bool:
    return (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", name) is not None
            and not re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[1-9]", name, re.IGNORECASE))


def _replay_settings(config: dict) -> Dict[str, Any]:
    """Validate a replay start config without touching the filesystem.

    Split from the worker so `/brain/start` can refuse a bad request *before* it
    creates a directory, a controller or a thread.
    """
    if config.get("dry_run", True) is not True:
        raise ValueError("This worker only supports offline snapshot replay.")
    allowed = {"instances", "goals", "steps", "steps_per_goal", "dry_run",
               "explore_objectives", "policy", "snapshots"}
    if config.keys() - allowed:
        raise ValueError("Unknown replay settings. Supply snapshots directly in the JSON input.")
    max_steps = config.get("steps", 0)
    steps_per_goal = config.get("steps_per_goal", max_steps or 8)
    if (type(max_steps) is not int or max_steps < 0
            or type(steps_per_goal) is not int or steps_per_goal < 1):
        raise ValueError("steps must be nonnegative and steps_per_goal must be positive.")
    goals = config.get("goals", ["Replay saved snapshots"])
    if not isinstance(goals, list) or not all(isinstance(goal, str) for goal in goals):
        raise ValueError("goals must be a list of names.")
    snapshots = config.get("snapshots", [])
    if not isinstance(snapshots, list):
        raise ValueError("snapshots must be an array.")
    fields = {"objective", "state", "obs", "quest_level", "step_index", "history", "context", "expected_tool"}
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            raise ValueError("Each snapshot must be an object.")
        encode_snapshot(snapshot)
        if snapshot.keys() - fields:
            raise ValueError("Unexpected snapshot field. Replay input accepts saved model fields and expected_tool.")
        label = snapshot.get("expected_tool")
        if label is not None and label not in LEARNED_TOOLS:
            raise ValueError("expected_tool must be one of the policy's tool labels.")
    explore = config.get("explore_objectives", 0.0)
    if type(explore) not in (int, float) or not math.isfinite(explore) or not 0 <= explore <= 1:
        raise ValueError("explore_objectives must be a number between zero and one.")
    return {"max_steps": max_steps, "steps_per_goal": steps_per_goal, "goals": goals,
            "snapshots": snapshots, "explore": explore}


class _ReplayWorker(Autopilot):
    """Offline snapshot worker: its only input is a list of owned snapshots.

    It deliberately never constructs a game runtime, executor, or client. A start
    config carrying `snapshots` selects this worker; everything else is the live
    multi-instance controller below.
    """

    def __init__(self, name: str, config: dict, directory: Path, policy: LocalPolicy):
        settings = _replay_settings(config)
        self.max_steps = settings["max_steps"]
        self.steps_per_goal = settings["steps_per_goal"]
        self.goals = settings["goals"]
        self.snapshots = settings["snapshots"]
        explore = settings["explore"]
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


class BrainDaemon:
    def __init__(
        self,
        log_dir: Optional[Path] = None,
        recorder_dir: Optional[Path] = None,
        # Same rule as serve.py's --brain-policy: the default must be a policy that can act on
        # the default goal ("do all the quests"), and RulePolicy cannot. Anything constructed in
        # code -- tests, tools, a future orchestrator step -- inherits this, so the broken value
        # has to live nowhere.
        default_policy: str = "planner",
    ) -> None:
        self.log_dir = Path(log_dir or DEFAULT_LOG_DIR)
        self.recorder_dir = Path(recorder_dir or DEFAULT_RECORDER_DIR)
        self.default_policy = default_policy
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._instances: Dict[str, BrainInstance] = {}
        self._lock = threading.RLock()
        self._lock_path = self.log_dir / "brain.lock"
        self._ingest_lock = threading.Lock()
        self._ingest_last = 0.0
        self._ingest_thread: Optional[threading.Thread] = None
        # One synchronized posterior store for all pilot threads. Each pilot
        # keeps its own objective ledger and schedule state.
        self._learning = LearningServices(self.log_dir, isolate_schedule=True)
        # Self-reload: this process runs the code it imported at start, and a
        # stale daemon silently keeps serving old behaviour through every app
        # restart (measured repeatedly: /brain/health `code_stale` non-empty
        # while the run behaved like the previous build). When its modules are
        # older than the files on disk AND no instance is running, re-exec so the
        # next /brain/start uses current code. Idle-only: it never cuts a run.
        if str(os.environ.get("DOFUS_BRAIN_AUTORELOAD", "on")).strip().lower() \
                not in ("0", "off", "false", "no"):
            threading.Thread(target=self._reload_watch, daemon=True,
                             name="stale-reload").start()

    # -- live ingest ---------------------------------------------------------

    def _ingest_commands(self) -> List[Tuple[str, List[str]]]:
        """One job, ordered: the derived dataset, then the client knowledge index.

        The index is what `knowledge_context` prefers over the downloaded store, so
        a session that captured new objectives must rebuild it before the next run
        asks for one. The rebuild is atomic and readers pick the new file up by
        mtime, so a run in another instance keeps reading a whole index throughout.
        """
        return [
            ("dataset", [sys.executable,
                         str(REPO_ROOT / "tools" / "refresh_live_dataset.py"), "--json"]),
            # The same rows cut by time: train ends where the last days begin, so a
            # model can be scored on a fold a live run would actually face.
            ("temporal", [sys.executable,
                          str(REPO_ROOT / "tools" / "refresh_live_dataset.py"),
                          "--out", str(REPO_ROOT / "data" / "transitions_temporal"),
                          "--split", "temporal", "--json"]),
            ("index", [sys.executable,
                       str(REPO_ROOT / "tools" / "knowledge_index.py"), "--write"]),
        ]

    def _ingest_live(self) -> bool:
        """Rebuild the live-outcome dataset after a run: one job, debounced.

        Called from the runner's `finally`, which runs after the recorder has
        written the last row, so the finished session is included. The ingest is
        a separate process: the builder reads every trajectory (100 MB+) and the
        daemon must not block its HTTP loop on it.
        """
        if not INGEST_ON_STOP:
            return False
        with self._ingest_lock:
            if self._ingest_thread is not None and self._ingest_thread.is_alive():
                return False
            if time.time() - self._ingest_last < INGEST_MIN_INTERVAL_S:
                return False
            self._ingest_last = time.time()
            thread = threading.Thread(target=self._ingest_live_job, daemon=True,
                                      name="live-ingest")
            self._ingest_thread = thread
        thread.start()
        return True

    def _ingest_live_job(self) -> None:
        for label, command in self._ingest_commands():
            try:
                proc = subprocess.run(command, capture_output=True,
                                      text=True, timeout=1800, encoding="utf-8",
                                      errors="replace")
                if proc.returncode != 0:
                    logging.warning("live ingest %s failed (%d): %s", label,
                                    proc.returncode, (proc.stderr or "")[-300:])
            except Exception as exc:  # noqa: BLE001 - an ingest must never kill the daemon
                logging.warning("live ingest %s raised: %s", label, exc)

    # The entrypoints that *are* the service. `run_brain.py` is the one the host
    # actually starts (`docs`: "run_brain.py -> agent.serve --brain"); `serve.py`
    # and `brain_daemon.py` cover `python -m` and a direct run. Anything else that
    # constructs a daemon -- a test harness, a notebook, an ad-hoc script -- is
    # somebody else's process, and re-exec would replace it with a copy of itself.
    SERVICE_ENTRYPOINTS = ("run_brain.py", "serve.py", "brain_daemon.py")

    def _owns_this_process(self) -> bool:
        """Whether re-exec would replace the daemon, or somebody else's process.

        ``os.execv(sys.executable, [sys.executable] + sys.argv)`` does not restart
        the daemon -- it restarts *the process that constructed this object*.
        That is the service when one of `SERVICE_ENTRYPOINTS` owns it, and it is a
        hijack when a test harness, a notebook or the GUI's main thread owns it.

        Measured 2026-11-10: ``agent.regression``'s ``test_brain_scaling_40``
        constructs a ``BrainDaemon`` to check the 40-instance cap, which armed the
        watcher; a later suite rewrote a source file and restored it, bumping its
        mtime past ``PROCESS_START``, so fifteen seconds later the harness
        re-exec'd itself. The run died at 55 lines and exited **0** -- a truncated
        gate reporting success, which is the one failure mode a gate must never
        have. Nothing in that run was the daemon's to replace.
        """
        entry = getattr(sys.modules.get("__main__"), "__file__", None) or ""
        return Path(entry).name in self.SERVICE_ENTRYPOINTS

    def _reload_watch(self) -> None:
        """Re-exec this daemon when its code is stale and nothing is running.

        The host reuses a live daemon across app restarts, so an edit on disk is
        invisible until the process is replaced. This replaces it itself rather
        than trusting an operator to notice `code_stale` in /brain/health.
        """
        while True:
            time.sleep(15.0)
            try:
                stale = stale_modules()
            except Exception:  # noqa: BLE001 - a broken scan is not a reason to die
                stale = []
            if not stale:
                continue
            with self._lock:
                busy = any(item.alive() for item in self._instances.values())
            if busy:
                continue
            names = ", ".join(row["module"] for row in stale[:6])
            if not self._owns_this_process():
                # Say what is true: this process is not reloading, and telling the
                # log that it did would hide the reason the edits never landed.
                logging.warning(
                    "brain daemon code is stale (%s) but this process is %s, not "
                    "the daemon; it will not re-exec",
                    names,
                    getattr(sys.modules.get("__main__"), "__file__", "<unknown>"))
                return
            logging.warning(
                "brain daemon code is stale (%s) and no instance is running; "
                "reloading to pick up the edits", names)
            try:
                os.execv(sys.executable, [sys.executable] + list(sys.argv))
            except Exception as exc:  # noqa: BLE001 - fall back to staying up
                logging.warning("self-reload failed (restart DofusFarm to load "
                                "the edits): %s", exc)
                return

    # -- lifecycle -----------------------------------------------------------

    def _write_daemon_lock(self) -> None:
        # Cleanup still owns the instance, including after a pilot error.
        active = [name for name, item in self._instances.items()
                  if item.alive() and item.finished_at is None]
        payload = {
            "session": "brain-daemon",
            "pid": os.getpid(),
            "instances": active,
            "updated": time.time(),
        }
        try:
            self._lock_path.write_text(json.dumps(payload), encoding="utf-8")
            # The idle trainer reads this historical path. Keep it truthful while
            # at least one loop is alive, and remove it only when none is.
            legacy = self.log_dir / "autopilot.lock"
            if active:
                legacy.write_text(json.dumps(payload), encoding="utf-8")
            else:
                legacy.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("[brain_daemon] Legacy config write failed, using in-memory config: %s", exc)

    def _policy(self, config: Dict[str, Any]):
        ns = argparse.Namespace(
            policy=str(config.get("policy") or self.default_policy),
            level_hint=int(config.get("level_hint") or 60),
            ensemble=str(config.get("ensemble") or "act"),
            explore_objectives=float(config.get("explore_objectives") or 0.0),
            explore_seed=config.get("explore_seed"),
            model_dir=str(config.get("model_dir")
                          or (REPO_ROOT / "models" / "encoder30_v15")),
        )
        return _build_policy(ns)

    def _make_pilot(self, instance: str, config: Dict[str, Any]) -> Autopilot:
        if "snapshots" in config:
            # An offline replay carries its own input and never touches a client, so it
            # replaces the live pilot rather than being driven by one.
            return _ReplayWorker(instance, config, self.log_dir, LocalPolicy())
        policy = self._policy(config)
        recorder = TrajectoryRecorder(root=self.recorder_dir, instance=instance)
        executor = ToolExecutor(recorder=recorder)
        runtime = AgentRuntime(
            executor=executor,
            recorder=recorder,
            policy=policy,
            instance=instance,
        )
        if hasattr(policy, "store") and getattr(policy, "store", None) is None:
            try:
                policy.store = executor.store
            except Exception as exc:
                logger.debug("ignored %s", exc, exc_info=True)
        log_path = self.log_dir / ("autopilot.%s.jsonl" % instance)
        stop_path = self.log_dir / ("AUTOPILOT_STOP.%s" % instance)
        try:
            stop_path.unlink(missing_ok=True)
        except OSError as exc:
            logger.debug("[brain_daemon] stop_path unlink failed: %s", exc)
        goals = config.get("goals") or ["do all the quests"]
        if isinstance(goals, str):
            goals = [line.strip() for line in goals.splitlines() if line.strip()]
        verifier = config.get("verifier_model") or None
        # The host names a *total* (`steps` in aipanel.cs) and never a per-goal slice,
        # so `or 8` silently quartered every request: `/brain/start {"steps": 40}` ran
        # 8 directives and exited "goals exhausted" (measured live 2026-12-12, session
        # 75e47da4: 12 step rows -- 4 refusals and 8 directives -- for a 40-step
        # request). The run-wide ceiling still applies, so giving one goal the whole
        # budget cannot overspend a multi-goal start.
        steps_total = int(config.get("steps") or 0)
        pilot = _DaemonAutopilot(
            runtime=runtime,
            goals=list(goals),
            log_path=log_path,
            stop_file=stop_path,
            max_steps=steps_total,
            minutes=float(config.get("minutes") or 0.0),
            interval=float(config.get("interval") or 0.0),
            steps_per_goal=int(config.get("steps_per_goal") or steps_total or 8),
            dry_run=bool(config.get("dry_run")),
            verifier_model=Path(verifier) if verifier else None,
            veto_threshold=float(config.get("veto_threshold") or 0.0),
            explore=float(config.get("explore_objectives") or 0.0),
            fight_boards=bool(config.get("fight_boards", True)),
            brain=str(config.get("brain") or "auto"),
            command_shadow=str(config.get("command_shadow") or "off"),
            command_shadow_model=Path(config.get("command_shadow_model"))
            if config.get("command_shadow_model") else COMMAND_SHADOW_MODEL,
            # The daemon is the long-lived path, so it is the one that must keep what
            # it learns. A config with `memory: false` still gets a clean run.
            memory_path=(Path(config.get("memory_path") or DEFAULT_MEMORY_PATH)
                         if config.get("memory", True) else None),
            # Same switch as the CLI, so the app can be put in the control arm without
            # a rebuild: AUTOPILOT_MEMORY_REPLAY=off in the environment that starts it.
            memory_replay=bool(config.get(
                "memory_replay",
                os.environ.get("AUTOPILOT_MEMORY_REPLAY", "").lower() != "off")),
        )
        self._learning.attach(pilot)
        return pilot

    def start(self, config: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(config, dict):
            return {"ok": False, "error": "the start request must be an object"}
        instances = config.get("instances") or []
        if isinstance(instances, str):
            instances = [instances]
        instances = [str(item).strip() for item in instances if str(item).strip()]
        if not instances:
            return {"ok": False, "error": "no instances selected"}
        # A name becomes a file name under log_dir, so it is validated before anything
        # is created: "../outside" or a reserved device name must never reach the disk.
        invalid = [name for name in instances if not _valid_name(name)]
        if invalid:
            return {"ok": False, "error": "instance names must be 1-80 letters, digits, "
                                          "dashes or underscores: %s" % ", ".join(invalid[:5])}
        unknown = sorted(set(config) - START_KEYS)
        if unknown:
            return {"ok": False, "error": "unknown start settings: %s" % ", ".join(unknown[:5])}
        if "snapshots" in config:
            # Refuse a bad replay before any directory, controller or thread exists.
            try:
                _replay_settings(config)
            except (ValueError, TypeError, KeyError) as exc:
                return {"ok": False, "error": str(exc)}
        started: List[Dict[str, Any]] = []
        with self._lock:
            for instance in instances:
                current = self._instances.get(instance)
                if current is not None and current.alive():
                    started.append(current.status())
                    continue
                try:
                    pilot = self._make_pilot(instance, config)
                except Exception as exc:  # noqa: BLE001 - report, do not take the daemon down
                    self._instances[instance] = BrainInstance(
                        instance, [], self.log_dir / ("autopilot.%s.jsonl" % instance),
                        self.log_dir / ("AUTOPILOT_STOP.%s" % instance), None)  # type: ignore[arg-type]
                    self._instances[instance].state = "error"
                    self._instances[instance].error = "%s: %s" % (type(exc).__name__, exc)
                    self._instances[instance].traceback = traceback.format_exc()
                    # Terminal from birth: without a finished_at this record would never
                    # be eligible for pruning, so a pilot that cannot be built would
                    # accumulate one row per attempted name for the daemon's lifetime.
                    self._instances[instance].finished_at = time.time()
                    started.append(self._instances[instance].status())
                    continue
                item = BrainInstance(
                    instance=instance,
                    goals=list(pilot.goals),
                    log_path=pilot.log_path,
                    stop_path=pilot.stop_file,
                    pilot=pilot,
                )
                self._instances[instance] = item
                thread = threading.Thread(
                    target=self._run_instance,
                    args=(item,),
                    name="brain-" + instance,
                    daemon=True,
                )
                item.thread = thread
                thread.start()
                started.append(item.status())
            self._write_daemon_lock()
        return {"ok": True, "instances": started}

    def _release_pilot(self, item: BrainInstance) -> None:
        """Drop the Autopilot as soon as its loop has ended.

        A finished instance used to keep its pilot -- controller, planner, recorder and
        learning store -- alive inside `_instances` for the rest of the daemon's life,
        because nothing ever removed the entry. Measured 2026-11-07: 40 completed runs
        retained 41.9 MB of pilots, growing linearly, in a process meant to run for days.
        The counters the status row still needs are copied out first, so a stopped
        instance keeps reporting its step count.

        Caller holds `_lock`.
        """
        pilot = item.pilot
        if pilot is None:
            return
        for attr in _PILOT_COUNTERS:
            if hasattr(pilot, attr):
                item.counters[attr.lstrip("_")] = getattr(pilot, attr)
        item.pilot = None

    def _prune_finished(self) -> None:
        """Keep the completed-instance table bounded, dropping the oldest rows first.

        Only records whose loop has ended are eligible: an instance that is starting,
        running or stopping is never removed, whatever the table size. The instance
        that is finishing right now is still inside its own thread, so the table settles
        at `MAX_FINISHED_RECORDS` plus that one row until the next completion.

        Caller holds `_lock`.
        """
        finished = [(item.finished_at, name)
                    for name, item in self._instances.items()
                    if item.finished_at is not None and not item.alive()]
        excess = len(finished) - MAX_FINISHED_RECORDS
        if excess <= 0:
            return
        for _, name in sorted(finished)[:excess]:
            self._instances.pop(name, None)

    def _run_instance(self, item: BrainInstance) -> None:
        # An offline replay reads saved snapshots and leaves no live data behind, so it
        # must not trigger the dataset rebuild a real run's stop does.
        offline = isinstance(item.pilot, _ReplayWorker)
        with self._lock:
            should_run = item.state != "stopping"
            if should_run:
                item.state = "running"
        completed = False
        try:
            if should_run:
                summary = item.pilot.run()
                item.summary = summary if isinstance(summary, dict) else {"result": summary}
                completed = True
        except BaseException as exc:  # noqa: BLE001 - SystemExit is a preflight outcome too
            item.error = "%s: %s" % (type(exc).__name__, exc)
            item.traceback = traceback.format_exc()
            item.state = "error"
            try:
                traceback.print_exc()
            except Exception as exc:
                logger.debug("ignored %s", exc, exc_info=True)
        finally:
            try:
                item.pilot.stop_client()
            except Exception as exc:
                logger.debug("ignored %s", exc, exc_info=True)
            # A checkpoint that could not be written is a lost run, not a footnote: the
            # status row has to say so, or the next start silently repeats the work.
            if not save_learning(item.pilot):
                item.error = ((item.error + "; ") if item.error else "") + \
                    "A local learning checkpoint could not be saved."
                item.state = "error"
            with self._lock:
                if item.state == "running":
                    item.state = "finished" if completed else "exited"
                elif item.state == "stopping":
                    item.state = "stopped"
                item.finished_at = time.time()
                # Order matters: copy the counters out while the pilot is still here,
                # then free it, then trim the table that was holding it.
                self._release_pilot(item)
                self._prune_finished()
                self._write_daemon_lock()
            if not offline:
                self._ingest_live()

    def stop(self, instance: Optional[str] = None, stop_all: bool = False,
             why: str = "stopped by the host") -> Dict[str, Any]:
        with self._lock:
            names = list(self._instances) if stop_all else ([instance] if instance else [])
            stopped: List[Dict[str, Any]] = []
            for name in names:
                item = self._instances.get(name)
                if item is None:
                    continue
                if item.alive() and item.state in ("starting", "running", "stopping"):
                    item.state = "stopping"
                    try:
                        item.stop_path.write_text(why + " at " + time.strftime("%H:%M:%S"),
                                                  encoding="utf-8")
                    except OSError as exc:
                        logger.debug("[brain_daemon] stop_path write failed: %s", exc)
                stopped.append(item.status())
            self._write_daemon_lock()
        return {"ok": True, "stopped": stopped}

    def status(self) -> Dict[str, Any]:
        with self._lock:
            active = [name for name, item in self._instances.items() if item.alive()]
            return {
                "ok": True,
                "pid": os.getpid(),
                "active": active,
                "instances": [item.status() for item in self._instances.values()],
            }

    def health(self) -> Dict[str, Any]:
        with self._lock:
            active = [name for name, item in self._instances.items() if item.alive()]
        stale = stale_modules()
        if stale and not getattr(self, "_stale_reported", False):
            self._stale_reported = True
            logging.warning(
                "brain daemon is running code older than the files on disk: %s "
                "(pid %d started before those edits; restart to load them)",
                ", ".join("%s (+%ss)" % (row["module"], row["edited_after_start_s"])
                          for row in stale[:6]),
                os.getpid())
        return {
            "status": "ok",
            "service": "dofus-brain",
            "pid": os.getpid(),
            "active": active,
            "instances": len(self._instances),
            # The host attaches to whatever answers this endpoint, so liveness is
            # not enough: a stale daemon answers exactly like a fresh one.
            "code_stale": [row["module"] for row in stale],
            "loaded_s": round(time.time() - PROCESS_START, 1),
            # A daemon whose stdout pipe died (the host that opened it exited)
            # still runs, still answers, and used to fail every start inside a
            # startup print. Reporting it here is the difference between "no
            # steps and no reason" and a line the operator can act on.
            "console": console_status(),
        }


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
    destination = app_data_root() / "replays" / (identifier + ".json")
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


