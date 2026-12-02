#!/usr/bin/env python3
"""Start the passive Dofus Touch capture rig and keep it alive.

Everything is resumable: the collector appends to wire/<instance>/*, the page
sequence is read back from capture/state/<instance>.json, and each browser
restart gets a new generation id. No human input is needed after a kill -9.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAPTURE = ROOT / "capture"


def client_version() -> dict:
    bundle = ROOT / "client" / "www" / "build" / "script.js"
    raw = bundle.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8", errors="ignore")
    import re
    def grab(patterns, default=""):
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                return m.group(1)
        return default
    build_version = os.environ.get("DOFUS_BUILD_VERSION") or grab([
        r'window\.buildVersion\s*=\s*["\']([0-9.]+)["\']',
        r'buildVersion["\']?\s*[:=]\s*["\']([0-9.]+)["\']',
    ], "unknown")
    app_version = os.environ.get("DOFUS_APP_VERSION") or grab([
        r'window\.appVersion\s*=\s*["\']([0-9.]+)["\']',
        r'appVersion["\']?\s*[:=]\s*["\']([0-9.]+)["\']',
    ], "3.14.3")
    version_code = os.environ.get("DOFUS_VERSION_CODE") or grab([
        r'window\.versionCode\s*=\s*["\']([0-9]+)["\']',
        r'versionCode["\']?\s*[:=]\s*["\']([0-9]+)["\']',
    ], "3014003")
    return {
        "appVersion": app_version,
        "buildVersion": build_version,
        "versionCode": version_code,
        "bundle_sha256": digest,
        "bundle_bytes": bundle.stat().st_size,
        "version_id": digest[:12],
    }


def read_state(instance: str) -> dict:
    p = CAPTURE / "state" / (instance + ".json")
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return {"seq": 0, "pageSeq": 0, "frames": 0, "generation": None}


def healthy(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _parse_sync_report(stdout: str) -> dict | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    # Fallback: try last JSON-looking line/object.
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
    return None


def _static_drift_detected(report: dict | None) -> bool:
    if not isinstance(report, dict):
        return False
    for key in ("staticDataVersion_drift", "static_drift", "static_changed", "staticDataChanged"):
        v = report.get(key)
        if v is True:
            return True
        if isinstance(v, str) and v.lower() in ("true", "1", "yes", "changed", "drift"):
            return True
    # Heuristic: compare old/new fields if present.
    for key in ("staticDataVersion", "static_data_version"):
        cur = report.get(key)
        old = report.get(f"old_{key}") or report.get(f"expected_{key}")
        new = report.get(f"new_{key}") or report.get(f"current_{key}")
        if cur is not None and old is not None and cur != old:
            return True
        if old is not None and new is not None and old != new:
            return True
    changed = report.get("changed")
    if isinstance(changed, (list, tuple, set)):
        if any("static" in str(x).lower() for x in changed):
            return True
    return False


def _assets_drift_detected(report: dict | None) -> bool:
    if not isinstance(report, dict):
        return False
    for key in ("assetsVersion_drift", "assets_drift", "assets_changed", "assetsVersionChanged"):
        v = report.get(key)
        if v is True:
            return True
        if isinstance(v, str) and v.lower() in ("true", "1", "yes", "changed", "drift"):
            return True
    for key in ("assetsVersion", "assets_version"):
        cur = report.get(key)
        old = report.get(f"old_{key}") or report.get(f"expected_{key}")
        new = report.get(f"new_{key}") or report.get(f"current_{key}")
        if cur is not None and old is not None and cur != old:
            return True
        if old is not None and new is not None and old != new:
            return True
    changed = report.get("changed")
    if isinstance(changed, (list, tuple, set)):
        if any("assets" in str(x).lower() for x in changed):
            return True
    return False


def run_preflight(args: argparse.Namespace) -> int:
    if os.environ.get("DOFUS_SKIP_PREFLIGHT") == "1":
        print("[run] preflight skipped (DOFUS_SKIP_PREFLIGHT=1)", flush=True)
        return 0
    sync_script = ROOT / "tools" / "sync_client_build.py"
    cmd = [sys.executable, str(sync_script.relative_to(ROOT))]
    if not args.auto_sync:
        cmd.append("--check-only")
    if not sync_script.exists():
        print(f"[run] preflight failed: missing {sync_script}", file=sys.stderr, flush=True)
        return 1
    print(f"[run] preflight: {' '.join(cmd)}", flush=True)
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if proc.stdout:
        print(proc.stdout.rstrip(), flush=True)
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr, flush=True)
    report = _parse_sync_report(proc.stdout)

    if proc.returncode == 2:
        print("[run] Client build drift detected. Re-run with --auto-sync (or run tools/sync_client_build.py)", file=sys.stderr, flush=True)
        return 2
    if proc.returncode == 3:
        print("[run] ALERT: cell_bits changed (sync_client_build.py exit 3). Capture refused; review/rebuild cell_bits before proceeding.", file=sys.stderr, flush=True)
        return 3
    if proc.returncode != 0:
        print(f"[run] preflight failed: tools/sync_client_build.py exited {proc.returncode}", file=sys.stderr, flush=True)
        return proc.returncode

    if _static_drift_detected(report) and not args.allow_stale_static:
        print(
            "[run] staticDataVersion drift detected. Refusing capture with stale static data. "
            "Run dump_static.py + build_text_join.py + build_static_dbs.py, "
            "or pass --allow-stale-static to proceed anyway.",
            file=sys.stderr,
            flush=True,
        )
        return 1
    if _static_drift_detected(report) and args.allow_stale_static:
        print("[run] WARNING: staticDataVersion drift detected but continuing due to --allow-stale-static", flush=True)

    if _assets_drift_detected(report):
        print("[run] WARNING: assetsVersion drift detected; capture will continue but assets may be stale.", flush=True)

    print("[run] preflight ok", flush=True)
    return 0


def ensure_run_token(env: dict) -> str:
    """Share one loopback bearer between driver and autopilot (never logged)."""
    import secrets
    existing = env.get("DOFUS_RUN_TOKEN", "").strip()
    if existing:
        return existing
    state = Path(env.get("LOCALAPPDATA", str(Path.home()))) / "DofusFarm"
    path = state / "local_secret"
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            env["DOFUS_RUN_TOKEN"] = token
            return token
    except OSError:
        pass
    token = secrets.token_hex(32)
    state.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, (token + "\n").encode("ascii"))
        finally:
            os.close(fd)
    except FileExistsError:
        token = path.read_text(encoding="utf-8").strip()
    env["DOFUS_RUN_TOKEN"] = token
    return token


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", default="default")
    ap.add_argument("--web-port", type=int, default=8765)
    ap.add_argument("--collector-port", type=int, default=8766)
    ap.add_argument("--cdp-port", type=int, default=9223)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--duration", type=int, default=0, help="seconds; 0 = forever")
    ap.add_argument("--auto-sync", action="store_true", help="run tools/sync_client_build.py without --check-only before capture")
    ap.add_argument("--allow-stale-static", action="store_true", help="allow capture to continue when staticDataVersion drift is detected")
    ap.add_argument("--autopilot", action="store_true", help="launch dofus-network autopilot alongside capture (also auto-enabled by RANKER_DISABLED=1 or GATE3_MEASURED=1)")
    ap.add_argument("--headed", action="store_true", help="set DOFUS_HEADED=1 for driver.js")
    ap.add_argument("--goal", action="append", help="autopilot goal (repeatable); defaults to DOFUS_GOAL or active-quest progression")
    ap.add_argument("--goals-file", help="autopilot goals file, one goal per line")
    args = ap.parse_args()

    import shutil
    for cmd in ["node", sys.executable]:
        if shutil.which(cmd) is None and not Path(cmd).exists():
            print(f"[run] missing required command: {cmd}", file=sys.stderr)
            return 1
    if not args.no_browser:
        chrome = os.environ.get("DOFUS_CHROME")
        if chrome:
            if not Path(chrome).exists() and shutil.which(chrome) is None:
                print(f"[run] DOFUS_CHROME not found: {chrome}", file=sys.stderr)
                return 1
        else:
            found = any(shutil.which(c) for c in ["chromium", "chromium-browser", "google-chrome-stable", "google-chrome"])
            if not found:
                print("[run] no Chromium/Chrome found; set DOFUS_CHROME or install chromium, or use --no-browser", file=sys.stderr)
                return 1
    version = client_version()
    (CAPTURE / "version.json").write_text(json.dumps(version, indent=2) + "\n")
    env = os.environ.copy()
    env.update({
        "DOFUS_INSTANCE": args.instance,
        "DOFUS_CLIENT_VERSION": version["version_id"],
        "DOFUS_WEB_PORT": str(args.web_port),
        "DOFUS_CAPTURE_PORT": str(args.collector_port),
        "DOFUS_CAPTURE_URL": f"http://127.0.0.1:{args.collector_port}",
        "DOFUS_CDP_PORT": str(args.cdp_port),
    })

    autopilot_enabled = bool(args.autopilot or os.environ.get("RANKER_DISABLED") == "1" or os.environ.get("GATE3_MEASURED") == "1")
    if autopilot_enabled:
        ensure_run_token(env)
        env["DOFUS_AGENT_BRIDGE"] = "1"

    children: list[subprocess.Popen] = []
    stopping = False

    def stop_children():
        for c in children:
            if c.poll() is None:
                c.terminate()
        for c in children:
            try:
                c.wait(timeout=5)
            except subprocess.TimeoutExpired:
                c.kill()

    def on_signal(_signum, _frame):
        nonlocal stopping
        stopping = True
        stop_children()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    def wait_healthy(url: str, timeout_s: float = 15.0) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if healthy(url):
                return True
            time.sleep(0.2)
        return False

    collector_url = f"http://127.0.0.1:{args.collector_port}/__health"
    if not healthy(collector_url):
        env["DOFUS_GENERATION"] = "collector-boot"
        children.append(subprocess.Popen(["node", str(CAPTURE / "collector.js")], cwd=ROOT, env=env))
        if not wait_healthy(collector_url):
            print(f"[run] collector failed to become healthy: {collector_url}", file=sys.stderr)
            stop_children()
            return 1

    web_url = f"http://127.0.0.1:{args.web_port}/standalone.html"
    if not healthy(web_url):
        env["DOFUS_GENERATION"] = "web-boot"
        children.append(subprocess.Popen(
            ["node", str(ROOT / "tools" / "linux-web-server.js")], cwd=ROOT, env=env))
        if not wait_healthy(web_url):
            print(f"[run] web server failed to become healthy: {web_url}", file=sys.stderr)
            stop_children()
            return 1

    if args.headed:
        env["DOFUS_HEADED"] = "1"

    preflight_rc = run_preflight(args)
    if preflight_rc != 0:
        stop_children()
        return preflight_rc

    if autopilot_enabled:
        ensure_run_token(env)
        env["DOFUS_AGENT_BRIDGE"] = "1"
        autopilot_log = CAPTURE / "logs" / f"autopilot-{args.instance}.log"
        autopilot_log.parent.mkdir(parents=True, exist_ok=True)
        gate3_measured = os.environ.get("GATE3_MEASURED") == "1" or os.environ.get("RANKER_DISABLED") == "1" or bool(args.autopilot)
        measured_out = ROOT / "corpus" / "measured" / "transitions.jsonl"
        measured_out.parent.mkdir(parents=True, exist_ok=True)
        autopilot_cmd = [
            sys.executable,
            str(ROOT / "dofus-network" / "run_autopilot.py"),
            "--instance", args.instance,
            "--log", str(autopilot_log),
        ]
        goals = list(args.goal or [])
        if not goals and not args.goals_file:
            goals = [os.environ.get("DOFUS_GOAL") or "advance the active quest and seek productive farm/fight actions"]
        for goal in goals:
            autopilot_cmd += ["--goal", goal]
        if args.goals_file:
            autopilot_cmd += ["--goals-file", args.goals_file]
        autopilot_env = env.copy()
        autopilot_env["RANKER_DISABLED"] = os.environ.get("RANKER_DISABLED", "1")
        autopilot_env["AUTOPILOT_BRIDGE_WAIT_S"] = os.environ.get("AUTOPILOT_BRIDGE_WAIT_S", "75")
        if gate3_measured:
            autopilot_env["GATE3_MEASURED"] = "1"
            autopilot_cmd += ["--gate3-measured", "--ranker-disabled", "--measured-out", str(measured_out)]
        children.append(subprocess.Popen(autopilot_cmd, cwd=ROOT, env=autopilot_env))
        print(f"[run] autopilot enabled: {' '.join(autopilot_cmd)}", flush=True)
        print(f"[run] autopilot log: {autopilot_log}", flush=True)
        print("[run] autopilot attached: agent.autopilot; RANKER_DISABLED=" + autopilot_env.get("RANKER_DISABLED", "1"), flush=True)
        if gate3_measured:
            print(f"[run] gate3 measured: --gate3-measured --ranker-disabled --measured-out {measured_out}", flush=True)
            print("[run] measured hooks: MeasuredTrajectoryLogger + QuestAdvanceProbe + TargetEnricher + select_action(ranker_disabled=True) (autopilot CLI-wired; verify offline replay before live).", flush=True)
        else:
            print("[run] gate3 measured hooks not enabled; set GATE3_MEASURED=1 or pass --autopilot for measured capture.", flush=True)

    children.append(subprocess.Popen(
        [sys.executable, str(CAPTURE / "decode_loop.py"), "--instance", args.instance],
        cwd=ROOT, env=env))

    deadline = time.time() + args.duration if args.duration else None
    generation = 0
    while not stopping:
        if deadline and time.time() >= deadline:
            break
        if args.no_browser:
            time.sleep(1)
            continue
        state = read_state(args.instance)
        env["DOFUS_GENERATION"] = f"g{generation}-{int(time.time())}"
        env["DOFUS_PAGE_FROM"] = str(state.get("pageSeq", 0))
        env["DOFUS_PROFILE"] = str(CAPTURE / "profile" / args.instance)
        from urllib.parse import urlencode
        params = urlencode({
            "capture": "1",
            "hook": "cdp",
            "appVersion": version["appVersion"],
            "buildVersion": version["buildVersion"],
            "versionCode": version["versionCode"],
            "instance": args.instance,
            "generation": env["DOFUS_GENERATION"],
            "clientVersion": version["version_id"],
            "pageFrom": env["DOFUS_PAGE_FROM"],
            **({"agent": "1"} if autopilot_enabled else {}),
        })
        env["DOFUS_PAGE_URL"] = f"http://127.0.0.1:{args.web_port}/standalone.html?{params}"
        proc = subprocess.Popen(["node", str(CAPTURE / "driver.js")], cwd=ROOT, env=env)
        children.append(proc)
        try:
            proc.wait(timeout=max(1, int(deadline - time.time())) if deadline else None)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait()
        children.remove(proc)
        generation += 1
        if not stopping:
            print(f"[run] browser exited, restarting as generation {generation}", flush=True)
            time.sleep(2)

    stop_children()
    return 0


if __name__ == "__main__":
    sys.exit(main())
