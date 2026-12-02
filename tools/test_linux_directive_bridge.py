#!/usr/bin/env python3
"""Real Chromium integration: Linux capture must serve the autopilot bridge.

Run manually with python3 tools/test_linux_directive_bridge.py. Uses only temp
state/ports and a not-logged-in page; it never sends a game action beyond the
read-only state.snapshot directive.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request(url: str, token: str, payload: dict | None = None, timeout: float = 10.0):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Authorization": "Bearer " + token}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as response:
        return response.status, json.loads(response.read().decode("utf-8"))


def main() -> int:
    if not any(shutil.which(c) for c in ("chromium", "chromium-browser", "google-chrome-stable", "google-chrome")):
        print("SKIP: no Chromium/Chrome installed")
        return 0
    state = Path(tempfile.mkdtemp(prefix="gate3-bridge-", dir="/tmp/opencode"))
    web, collector, cdp = free_port(), free_port(), free_port()
    bridge_base = free_port()
    env = os.environ.copy()
    env.update({
        "LOCALAPPDATA": str(state),
        "RANKER_DISABLED": "1",
        "GATE3_MEASURED": "1",
        "DOFUS_BRIDGE_PORTS": f"{bridge_base}-{bridge_base + 4}",
        "DOFUS_GOAL": "state.snapshot",
    })
    log_path = state / "capture.log"
    with log_path.open("w") as log:
        proc = subprocess.Popen([
            sys.executable, str(ROOT / "capture" / "run.py"),
            "--instance", "bridge_test",
            "--web-port", str(web), "--collector-port", str(collector), "--cdp-port", str(cdp),
            "--duration", "40", "--goal", "state.snapshot",
        ], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            dofus_state = state / "DofusFarm"
            port_file = dofus_state / "bridge_port.txt"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and not port_file.exists():
                if proc.poll() is not None:
                    raise RuntimeError(f"capture exited early rc={proc.returncode}: {log_path.read_text()[-3000:]}")
                time.sleep(0.25)
            if not port_file.exists():
                raise RuntimeError("bridge_port.txt was not published: " + log_path.read_text()[-3000:])
            port = int(port_file.read_text().strip())
            token = (dofus_state / "local_secret").read_text().strip()
            status, health = request(f"http://127.0.0.1:{port}/agent/health", token)
            assert status == 200 and health["status"] == "ok" and health["instances"] == 1, health
            status, answer = request(f"http://127.0.0.1:{port}/directive", token, {
                "id": "linux-bridge-test-1", "ts": 1, "directive": "state.snapshot",
                "tool": "state.snapshot", "args": {}, "source": "live",
                "target_instance": "bridge_test",
            })
            assert status == 200 and answer.get("ok") is True, answer
            snapshot = answer.get("snapshot") or {}
            result = answer.get("result") or {}
            data = result.get("data") or {}
            assert snapshot.get("in_world") is False or data.get("in_world") is False, answer
            print(json.dumps({
                "ok": True,
                "bridge_port": port,
                "health": health,
                "directive": "state.snapshot",
                "connected": data.get("connected"),
                "in_world": data.get("in_world", snapshot.get("in_world")),
                "agent_build": data.get("agent_build", snapshot.get("agent_build")),
                "log": str(log_path),
            }, indent=2))
            return 0
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=12)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
