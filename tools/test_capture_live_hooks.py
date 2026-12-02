#!/usr/bin/env python3
"""Static/live checks for capture hook wiring and agent bridge readiness.

Covers only capture/run.py, capture/driver.js, scripts/mobile-disguise.js.
No WAF bypass. Real browser smoke is optional (CAPTURE_LIVE_SMOKE=1).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "run": ROOT / "capture" / "run.py",
    "driver": ROOT / "capture" / "driver.js",
    "disguise": ROOT / "scripts" / "mobile-disguise.js",
}


def run(cmd: list[str], *, cwd: Path = ROOT, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout)


def check_node_syntax() -> list[str]:
    errors: list[str] = []
    for name in ("driver", "disguise"):
        path = FILES[name]
        proc = run(["node", "--check", str(path.relative_to(ROOT))])
        print(f"$ node --check {path.relative_to(ROOT)}")
        if proc.stdout:
            print(proc.stdout.rstrip())
        if proc.stderr:
            print(proc.stderr.rstrip())
        print(f"[exit {proc.returncode}]")
        if proc.returncode != 0:
            errors.append(f"node --check failed for {path}")
    return errors


def check_run_py() -> list[str]:
    errors: list[str] = []
    src = FILES["run"].read_text(encoding="utf-8")
    required = [
        '"hook": "cdp"',
        '"agent": "1"',
        "autopilot_enabled",
        'DOFUS_AGENT_BRIDGE"] = "1"',
        "--autopilot",
        "RANKER_DISABLED",
        "GATE3_MEASURED",
    ]
    for needle in required:
        ok = needle in src
        print(f"[run.py] {'OK' if ok else 'MISS'} {needle!r}")
        if not ok:
            errors.append(f"capture/run.py missing {needle!r}")

    if '**({"agent": "1"} if autopilot_enabled else {})' not in src:
        errors.append("capture/run.py must emit agent=1 only when autopilot_enabled")
        print("[run.py] MISS conditional agent=1 emission")
    else:
        print("[run.py] OK conditional agent=1 emission")
    return errors


def check_driver_js() -> list[str]:
    errors: list[str] = []
    src = FILES["driver"].read_text(encoding="utf-8")
    required = [
        "Page.addScriptToEvaluateOnNewDocument",
        "DOFUS_AGENT_BRIDGE",
        "__agentDirectiveWithSnapshot",
        "waitForAgentBus",
        "startAgentBridge",
        "if (AGENT_BRIDGE)",
    ]
    for needle in required:
        ok = needle in src
        print(f"[driver.js] {'OK' if ok else 'MISS'} {needle!r}")
        if not ok:
            errors.append(f"capture/driver.js missing {needle!r}")

    if "if (AGENT_BRIDGE) {\n    await waitForAgentBus(cmd);\n    await startAgentBridge(cmd);\n  }" not in src:
        errors.append("driver.js must gate agent bus wait/bridge behind AGENT_BRIDGE")
        print("[driver.js] MISS AGENT_BRIDGE gate around wait/start bridge")
    else:
        print("[driver.js] OK AGENT_BRIDGE gate around wait/start bridge")
    return errors


def check_mobile_disguise() -> list[str]:
    errors: list[str] = []
    src = FILES["disguise"].read_text(encoding="utf-8")
    required = [
        "web_auth",
        "guest_registration",
        "__dfRegisterGuest",
        "_agentGuestRegister",
        "window.__agentDirectiveWithSnapshot",
        "'session.login': function(args)",
    ]
    for needle in required:
        ok = needle in src
        print(f"[mobile-disguise.js] {'OK' if ok else 'MISS'} {needle!r}")
        if not ok:
            errors.append(f"scripts/mobile-disguise.js missing {needle!r}")

    inspect_block_ok = "web_auth:" in src and "guest_registration:" in src and "if (inspectOnly) return _agentResult(true, out);" in src
    print(f"[mobile-disguise.js] {'OK' if inspect_block_ok else 'MISS'} inspect reports web_auth and guest_registration")
    if not inspect_block_ok:
        errors.append("session.login inspect must report web_auth and guest_registration")

    prefer_ok = "if (!saved && typeof window.__dfRegisterGuest === 'function')" in src
    print(f"[mobile-disguise.js] {'OK' if prefer_ok else 'MISS'} unsaved guest prefers __dfRegisterGuest")
    if not prefer_ok:
        errors.append("unsaved guest path must prefer __dfRegisterGuest")

    forbidden = ["invented_token", "Bearer fake", "FAKE_TOKEN"]
    for needle in forbidden:
        if needle in src:
            errors.append(f"mobile-disguise contains suspicious auth marker {needle!r}")
            print(f"[mobile-disguise.js] MISS suspicious {needle!r}")
    if "does not fabricate a token" not in src:
        errors.append("mobile-disguise should keep the no-fabricated-token guard comment")
        print("[mobile-disguise.js] MISS no-fabricated-token guard comment")
    else:
        print("[mobile-disguise.js] OK no-fabricated-token guard comment")
    return errors


def optional_live_smoke() -> tuple[bool, str]:
    if os.environ.get("CAPTURE_LIVE_SMOKE") != "1":
        msg = "SKIP live smoke (set CAPTURE_LIVE_SMOKE=1 to run tools/test_linux_directive_bridge.py)"
        print(msg)
        return True, msg

    cmd = [sys.executable, str(ROOT / "tools" / "test_linux_directive_bridge.py")]
    print("$ " + " ".join(cmd))
    try:
        proc = run(cmd, timeout=180)
    except subprocess.TimeoutExpired as e:
        out = ((e.stdout or "") + "\n" + (e.stderr or "")).strip()
        print(out[-4000:] if out else "[timeout]")
        return False, "live smoke timed out"
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip())
    print(f"[exit {proc.returncode}]")
    if proc.returncode != 0:
        return False, f"live smoke failed with exit {proc.returncode}"
    try:
        payload = json.loads(proc.stdout)
    except Exception:
        payload = {}
    if payload.get("ok") is not True:
        return False, "live smoke did not report ok=true"
    print("[live smoke] OK bridge/agent bus ready")
    return True, "live smoke ok"


def main() -> int:
    errors: list[str] = []
    errors += check_node_syntax()
    errors += check_run_py()
    errors += check_driver_js()
    errors += check_mobile_disguise()
    live_ok, live_msg = optional_live_smoke()

    print("\n== summary ==")
    if errors:
        for err in errors:
            print(f"ERROR: {err}")
    else:
        print("static checks: OK")
    print(f"live smoke: {live_msg}")
    if errors or not live_ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
